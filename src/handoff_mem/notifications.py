"""Event-driven notification state machine with SQLite transactional deduplication & calibration sampling.

Replaces legacy 15m/5-turn JSON cooldown polling:
- Emits ONLY on deterministic state transitions (GREEN->YELLOW, YELLOW->RED, first >=critical_pct per epoch,
  NEXT_STEP_OVERFLOW, new full compact event ID, new critical_fact_conflict, Freeze release with handoff due,
  or drift escalation to RESTORE/HANDOFF).
- Stays completely silent across sustained RED/YELLOW turns (even 100 turns or next day).
- Always persists `last_observed_zone` (including RED->GREEN recovery) inside a single `BEGIN IMMEDIATE`
  SQLite transaction so concurrent Hook processes never duplicate alerts.
- Supports per-session `snooze 2h` / `snooze 10t` and `mute on|off`.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import statistics
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from handoff_mem.models import Action, CompactionKind, PolicyDecision, Zone

_ZONE_RANK: Dict[str, int] = {
    Zone.UNKNOWN.value: 0,
    Zone.GREEN.value: 0,
    Zone.YELLOW.value: 1,
    Zone.BLOCKED.value: 2,
    Zone.RED.value: 3,
}

_DRIFT_RANK: Dict[str, int] = {
    "NONE": 0,
    "MODERATE": 1,
    "HIGH": 2,
}

_FULL_COMPACT_KINDS = frozenset(
    {
        CompactionKind.COMPACT_AUTO.value,
        CompactionKind.COMPACT_MANUAL.value,
        CompactionKind.COMPACT_UNKNOWN.value,
    }
)

_SNOOZE_DURATION_RE = re.compile(r"^\s*(\d+)\s*(s|m|h|d|t|turns?)\s*$", re.IGNORECASE)

NOTIFICATION_SCHEMA_SQL = """
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS notification_state (
    workspace_identity       TEXT NOT NULL,
    harness                  TEXT NOT NULL,
    stable_session_id        TEXT NOT NULL,
    last_observed_zone       TEXT NOT NULL DEFAULT 'UNKNOWN',
    last_notified_zone       TEXT NOT NULL DEFAULT 'GREEN',
    last_notified_epoch      INTEGER NOT NULL DEFAULT -1,
    critical_notified_epoch  INTEGER NOT NULL DEFAULT -1,
    overflow_notified_epoch  INTEGER NOT NULL DEFAULT -1,
    last_notified_compact_id TEXT NOT NULL DEFAULT '',
    last_notified_conflict   TEXT NOT NULL DEFAULT '',
    last_freeze_pending      INTEGER NOT NULL DEFAULT 0,
    last_notified_drift      TEXT NOT NULL DEFAULT 'NONE',
    snooze_until_epoch       REAL,
    snooze_until_turn        INTEGER,
    muted                    INTEGER NOT NULL DEFAULT 0,
    verified_compact_id      TEXT NOT NULL DEFAULT '',
    last_turns               INTEGER NOT NULL DEFAULT 0,
    updated_at               REAL NOT NULL DEFAULT 0,
    meta_json                TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (workspace_identity, harness, stable_session_id)
);

CREATE TABLE IF NOT EXISTS calibration_samples (
    harness                  TEXT NOT NULL,
    model_norm               TEXT NOT NULL,
    stable_session_id        TEXT NOT NULL,
    compact_event_id         TEXT NOT NULL,
    observed_tokens          INTEGER NOT NULL,
    workspace_identity       TEXT NOT NULL DEFAULT '',
    recorded_at              REAL NOT NULL,
    PRIMARY KEY (harness, model_norm, stable_session_id, compact_event_id)
);
"""


@dataclass
class NotificationDecision:
    """Result of evaluating the transactional notification state machine."""

    should_emit: bool
    triggers: List[str] = field(default_factory=list)
    suppressed_reason: str = ""
    muted: bool = False
    snoozed: bool = False
    snooze_until_epoch: Optional[float] = None
    snooze_until_turn: Optional[int] = None
    previous_observed_zone: str = Zone.UNKNOWN.value
    current_zone: str = Zone.UNKNOWN.value
    db_path: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def normalize_workspace_identity(workspace: Union[str, Path]) -> str:
    """Produce a canonical workspace identity key across Windows/POSIX casing."""
    try:
        resolved = str(Path(workspace).expanduser().resolve())
    except OSError:
        resolved = str(workspace)
    return resolved.lower() if os.name == "nt" else resolved


def resolve_notification_db_path(
    workspace: Optional[Union[str, Path]] = None,
    *,
    home_dir: Optional[Union[str, Path]] = None,
    explicit_db: Optional[Union[str, Path]] = None,
) -> Path:
    """Reuse workspace `.handoff-mem/memory.sqlite3` if initialized; otherwise fail-open to global runtime SQLite.

    Never creates `.handoff-mem/` inside an uninitialized user repository!
    """
    if explicit_db is not None:
        return Path(explicit_db).expanduser()
    if workspace is not None:
        ws_db = Path(workspace).expanduser().resolve() / ".handoff-mem" / "memory.sqlite3"
        if ws_db.exists():
            return ws_db
    base_home = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    return base_home / ".handoff-mem" / "runtime_state.sqlite3"


def _connect_state_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    conn.executescript(NOTIFICATION_SCHEMA_SQL)
    return conn


def _parse_snooze_spec(spec: str, *, now: float, current_turns: int) -> Tuple[Optional[float], Optional[int]]:
    """Parse `2h` / `30m` / `1d` / `10t` snooze durations into (snooze_until_epoch, snooze_until_turn)."""
    m = _SNOOZE_DURATION_RE.match(spec or "")
    if not m:
        raise ValueError(
            f"Invalid snooze duration {spec!r}. Expected formats like '30m', '2h', '1d', or '10t'."
        )
    qty = int(m.group(1))
    unit = m.group(2).lower()
    if qty <= 0:
        raise ValueError("Snooze duration must be positive.")
    if unit.startswith("t"):
        return None, int(current_turns) + qty
    mult = {"s": 1, "m": 60, "h": 3_600, "d": 86_400}[unit]
    return float(now) + float(qty * mult), None


class NotificationStore:
    """Transactional SQLite store for per-session notification state, snooze/mute, and calibration samples."""

    def __init__(self, db_path: Union[str, Path]) -> None:
        self.db_path = Path(db_path).expanduser()

    def get_session_state(
        self,
        *,
        workspace: Union[str, Path],
        harness: str,
        session_id: str,
    ) -> Optional[Dict[str, Any]]:
        if not self.db_path.exists():
            return None
        ws_id = normalize_workspace_identity(workspace)
        conn = _connect_state_db(self.db_path)
        try:
            row = conn.execute(
                """
                SELECT * FROM notification_state
                WHERE workspace_identity = ? AND harness = ? AND stable_session_id = ?
                """,
                (ws_id, harness, session_id),
            ).fetchone()
            return dict(row) if row is not None else None
        finally:
            conn.close()

    def set_snooze(
        self,
        *,
        workspace: Union[str, Path],
        harness: str,
        session_id: str,
        spec: str,
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        ref_now = time.time() if now is None else float(now)
        ws_id = normalize_workspace_identity(workspace)
        conn = _connect_state_db(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT last_turns FROM notification_state
                WHERE workspace_identity = ? AND harness = ? AND stable_session_id = ?
                """,
                (ws_id, harness, session_id),
            ).fetchone()
            cur_turns = int(row["last_turns"]) if row is not None else 0
            until_epoch, until_turn = _parse_snooze_spec(spec, now=ref_now, current_turns=cur_turns)
            conn.execute(
                """
                INSERT INTO notification_state (
                    workspace_identity, harness, stable_session_id,
                    snooze_until_epoch, snooze_until_turn, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(workspace_identity, harness, stable_session_id) DO UPDATE SET
                    snooze_until_epoch = excluded.snooze_until_epoch,
                    snooze_until_turn = excluded.snooze_until_turn,
                    updated_at = excluded.updated_at
                """,
                (ws_id, harness, session_id, until_epoch, until_turn, ref_now),
            )
            conn.execute("COMMIT")
            return {
                "workspace_identity": ws_id,
                "harness": harness,
                "session_id": session_id,
                "snooze_spec": spec,
                "snooze_until_epoch": until_epoch,
                "snooze_until_turn": until_turn,
                "db_path": str(self.db_path),
            }
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def set_mute(
        self,
        *,
        workspace: Union[str, Path],
        harness: str,
        session_id: str,
        muted: bool,
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        ref_now = time.time() if now is None else float(now)
        ws_id = normalize_workspace_identity(workspace)
        conn = _connect_state_db(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT INTO notification_state (
                    workspace_identity, harness, stable_session_id, muted, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(workspace_identity, harness, stable_session_id) DO UPDATE SET
                    muted = excluded.muted,
                    updated_at = excluded.updated_at
                """,
                (ws_id, harness, session_id, 1 if muted else 0, ref_now),
            )
            conn.execute("COMMIT")
            return {
                "workspace_identity": ws_id,
                "harness": harness,
                "session_id": session_id,
                "muted": bool(muted),
                "db_path": str(self.db_path),
            }
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def mark_compaction_verified(
        self,
        *,
        workspace: Union[str, Path],
        harness: str,
        session_id: str,
        compact_id: str,
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Record that the user/agent verified locked decisions & next step after a compaction."""
        ref_now = time.time() if now is None else float(now)
        ws_id = normalize_workspace_identity(workspace)
        conn = _connect_state_db(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT INTO notification_state (
                    workspace_identity, harness, stable_session_id, verified_compact_id, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(workspace_identity, harness, stable_session_id) DO UPDATE SET
                    verified_compact_id = excluded.verified_compact_id,
                    updated_at = excluded.updated_at
                """,
                (ws_id, harness, session_id, str(compact_id), ref_now),
            )
            conn.execute("COMMIT")
            return {
                "workspace_identity": ws_id,
                "harness": harness,
                "session_id": session_id,
                "verified_compact_id": str(compact_id),
            }
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def record_calibration_sample(
        self,
        *,
        harness: str,
        model_norm: str,
        session_id: str,
        compact_event_id: str,
        observed_tokens: int,
        workspace: Union[str, Path],
        now: Optional[float] = None,
    ) -> None:
        """Record a trusted COMPACT_AUTO sample for diagnostics calibration (never auto-rewrites windows)."""
        if not model_norm or not compact_event_id or observed_tokens <= 0:
            return
        ref_now = time.time() if now is None else float(now)
        ws_id = normalize_workspace_identity(workspace)
        conn = _connect_state_db(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT OR IGNORE INTO calibration_samples (
                    harness, model_norm, stable_session_id, compact_event_id,
                    observed_tokens, workspace_identity, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (harness, model_norm, session_id, compact_event_id, int(observed_tokens), ws_id, ref_now),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
        finally:
            conn.close()

    def get_calibration_suggestion(self, *, harness: str, model_norm: str) -> Optional[Dict[str, Any]]:
        """Return a diagnostic calibration suggestion once >= 3 distinct sessions recorded COMPACT_AUTO samples."""
        if not model_norm or not self.db_path.exists():
            return None
        conn = _connect_state_db(self.db_path)
        try:
            rows = conn.execute(
                """
                SELECT stable_session_id, observed_tokens
                FROM calibration_samples
                WHERE harness = ? AND model_norm = ?
                ORDER BY recorded_at DESC
                LIMIT 50
                """,
                (harness, model_norm),
            ).fetchall()
        finally:
            conn.close()
        distinct_sessions = {str(r["stable_session_id"]) for r in rows}
        if len(distinct_sessions) < 3:
            return None
        vals = [int(r["observed_tokens"]) for r in rows if int(r["observed_tokens"]) > 0]
        if len(vals) < 3:
            return None
        med = int(statistics.median(vals))
        return {
            "harness": harness,
            "model": model_norm,
            "distinct_sessions": len(distinct_sessions),
            "sample_count": len(vals),
            "median_compact_tokens": med,
            "min_tokens": min(vals),
            "max_tokens": max(vals),
            "suggestion": (
                f"Observed {len(vals)} auto-compacts across {len(distinct_sessions)} independent sessions "
                f"(median {med:,} tokens, range {min(vals):,}..{max(vals):,}). "
                f"You may optionally pin `handoff-mem config set context_window_tokens {med} --harness {harness} --model {model_norm}`."
            ),
        }

    def evaluate_and_commit(
        self,
        *,
        workspace: Union[str, Path],
        harness: str,
        session_id: str,
        decision: PolicyDecision,
        turns: int = 0,
        context_epoch: int = 0,
        critical_pct: float = 95.0,
        notifications_enabled: bool = True,
        force: bool = False,
        event_low: str = "",
        now: Optional[float] = None,
    ) -> NotificationDecision:
        """Atomically evaluate state transitions and commit observed/notified state under BEGIN IMMEDIATE."""
        ref_now = time.time() if now is None else float(now)
        ws_id = normalize_workspace_identity(workspace)
        cur_zone = decision.zone.value
        cur_rank = _ZONE_RANK.get(cur_zone, 0)
        cur_pct = decision.effective_context_pct
        comp_info = decision.compaction or {}
        last_cp_id = str(comp_info.get("last_compact_id") or "")
        last_cp_kind = str(comp_info.get("last_compact_kind") or "")
        is_full_compact = last_cp_kind in _FULL_COMPACT_KINDS and bool(last_cp_id)
        drift_info = decision.drift or {}
        drift_level = str(drift_info.get("level") or "NONE")
        conflict_sig = (
            "|".join(sorted(rc for rc in decision.reason_codes if rc in ("AUTHORITY_RECHECK", "STALE_VERSION_POLLUTION")))
            if ("AUTHORITY_RECHECK" in decision.reason_codes or "STALE_VERSION_POLLUTION" in decision.reason_codes)
            else ""
        )
        next_step_overflow = "NEXT_STEP_OVERFLOW" in decision.reason_codes
        is_precompact_blocked = event_low == "precompact" and (not decision.compact_guard.allowed)

        conn = _connect_state_db(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT * FROM notification_state
                WHERE workspace_identity = ? AND harness = ? AND stable_session_id = ?
                """,
                (ws_id, harness, session_id),
            ).fetchone()

            if row is None:
                prev_obs_zone = Zone.GREEN.value
                prev_notified_zone = Zone.GREEN.value
                prev_notified_epoch = -1
                prev_crit_epoch = -1
                prev_overflow_epoch = -1
                prev_cp_id = ""
                prev_conflict = ""
                prev_freeze_pending = 0
                prev_drift = "NONE"
                snooze_epoch: Optional[float] = None
                snooze_turn: Optional[int] = None
                muted = 0
                verified_cp_id = ""
                prev_meta: Dict[str, Any] = {}
            else:
                prev_obs_zone = str(row["last_observed_zone"])
                prev_notified_zone = str(row["last_notified_zone"])
                prev_notified_epoch = int(row["last_notified_epoch"])
                prev_crit_epoch = int(row["critical_notified_epoch"])
                prev_overflow_epoch = int(row["overflow_notified_epoch"])
                prev_cp_id = str(row["last_notified_compact_id"])
                prev_conflict = str(row["last_notified_conflict"])
                prev_freeze_pending = int(row["last_freeze_pending"])
                prev_drift = str(row["last_notified_drift"])
                snooze_epoch = float(row["snooze_until_epoch"]) if row["snooze_until_epoch"] is not None else None
                snooze_turn = int(row["snooze_until_turn"]) if row["snooze_until_turn"] is not None else None
                muted = int(row["muted"])
                verified_cp_id = str(row["verified_compact_id"])
                try:
                    loaded_meta = json.loads(str(row["meta_json"] or "{}"))
                    prev_meta = loaded_meta if isinstance(loaded_meta, dict) else {}
                except Exception:
                    prev_meta = {}

            drift_notified_epoch = int(prev_meta.get("drift_notified_epoch", -1))
            drift_notified_turns = int(prev_meta.get("drift_notified_turns", -1))
            advisory_notified_epoch = int(prev_meta.get("advisory_notified_epoch", -1))
            # Prevent sliding-window MODERATE -> NONE -> MODERATE jitter inside the same context_epoch:
            # only allow MODERATE drift watermark to reset after >= 4 new turns OR a new context_epoch.
            drift_debounce_cleared = (
                int(context_epoch) > drift_notified_epoch
                or drift_notified_epoch < 0
                or (int(turns) - drift_notified_turns) >= 4
            )

            # Recovery & downgrade watermark reset:
            # - If session recovered to GREEN or downgraded to a lower severity zone (e.g. RED -> YELLOW),
            #   lower the notification watermark so a subsequent re-escalation (RED -> YELLOW -> RED) alerts cleanly!
            # - If cur_zone is UNKNOWN (e.g. COMPACT_PENDING), preserve prior observed baseline without wiping hysteresis!
            if cur_zone == Zone.GREEN.value:
                effective_notified_zone = Zone.GREEN.value
            elif context_epoch > prev_notified_epoch and prev_notified_epoch >= 0:
                effective_notified_zone = Zone.GREEN.value
            elif cur_zone != Zone.UNKNOWN.value and cur_rank < _ZONE_RANK.get(prev_notified_zone, 0):
                effective_notified_zone = cur_zone
            else:
                effective_notified_zone = prev_notified_zone

            if context_epoch > prev_notified_epoch and prev_notified_epoch >= 0:
                effective_notified_drift = "NONE"
            elif drift_level == "NONE" and drift_debounce_cleared:
                effective_notified_drift = "NONE"
            else:
                effective_notified_drift = prev_drift

            triggers: List[str] = []
            notified_rank = _ZONE_RANK.get(effective_notified_zone, 0)

            # Prevent debounced DRIFT_MODERATE jitter from re-firing indirectly via ZONE_UP_YELLOW
            # when YELLOW is caused solely by DRIFT_MODERATE_RESTORE (no capacity/freshness/media/etc. yellow signal).
            _non_drift_yellow_codes = {
                "CAPACITY_YELLOW",
                "ADVISORY_COMPACT_NEAR",
                "FRESHNESS_YELLOW",
                "PAYLOAD_YELLOW",
                "COMPACT_CHAIN_UNVERIFIED",
                "PRICE_TIER_CROSSED",
                "QUALITY_SOFT_LIMIT",
                "COLD_CACHE_YELLOW_SWAP",
                "COMPACT_CHAIN_LIMIT",
            }
            drift_only_yellow = (
                cur_zone == Zone.YELLOW.value
                and drift_level == "MODERATE"
                and not any(rc in _non_drift_yellow_codes for rc in decision.reason_codes)
            )
            drift_moderate_debounced = (
                drift_only_yellow
                and _DRIFT_RANK.get(effective_notified_drift, 0) >= _DRIFT_RANK["MODERATE"]
            )
            advisory_compact_near = "ADVISORY_COMPACT_NEAR" in decision.reason_codes

            # 1. Zone upward transitions: GREEN->YELLOW, YELLOW->RED (or direct GREEN->RED)
            if (
                cur_zone == Zone.YELLOW.value
                and notified_rank < _ZONE_RANK[Zone.YELLOW.value]
                and not drift_moderate_debounced
                and not advisory_compact_near
            ):
                triggers.append("ZONE_UP_YELLOW")
            elif cur_zone == Zone.RED.value and notified_rank < _ZONE_RANK[Zone.RED.value]:
                triggers.append("ZONE_UP_RED")

            # 1b. First auto-compaction approaching advisory (once per context_epoch even if 70% YELLOW already fired!)
            if advisory_compact_near and advisory_notified_epoch != int(context_epoch):
                triggers.append("FIRST_COMPACT_ADVISORY")

            # 2. First crossing of critical_pct (e.g. 95%) in current context_epoch
            if (
                cur_pct is not None
                and cur_pct >= float(critical_pct)
                and prev_crit_epoch != int(context_epoch)
            ):
                triggers.append("CRITICAL_MILESTONE")

            # 3. Confirmed NEXT_STEP_OVERFLOW (once per epoch)
            if next_step_overflow and prev_overflow_epoch != int(context_epoch):
                triggers.append("NEXT_STEP_OVERFLOW")

            # 4. New full compaction event ID (never fires on CHECKPOINT_ONLY or MICRO_COMPACT)
            if is_full_compact and last_cp_id != prev_cp_id and last_cp_id != verified_cp_id:
                triggers.append("NEW_FULL_COMPACT")

            # 5. New critical fact conflict
            if conflict_sig and conflict_sig != prev_conflict:
                triggers.append("NEW_FACT_CONFLICT")

            # 6. Freeze Zone released while handoff is still due
            if prev_freeze_pending == 1 and (not decision.wait_for_safe_checkpoint) and decision.handoff_due:
                triggers.append("FREEZE_RELEASED_HANDOFF_DUE")

            # 7. PreCompact blocked by Compact Guard
            if is_precompact_blocked:
                triggers.append("PRECOMPACT_GUARD_BLOCKED")

            # 8. Drift escalation (NONE -> MODERATE RESTORE or -> HIGH HANDOFF)
            if _DRIFT_RANK.get(drift_level, 0) > _DRIFT_RANK.get(effective_notified_drift, 0):
                triggers.append(f"DRIFT_{drift_level}")

            # Evaluate suppression (snooze / mute / silent preset)
            is_snoozed = False
            if snooze_epoch is not None and ref_now < snooze_epoch:
                is_snoozed = True
            if snooze_turn is not None and int(turns) < snooze_turn:
                is_snoozed = True

            suppressed_reason = ""
            should_emit = False

            if force and (triggers or cur_zone in (Zone.YELLOW.value, Zone.RED.value, Zone.BLOCKED.value) or decision.action in (Action.HANDOFF, Action.RESTORE)):
                should_emit = True
                if not triggers:
                    triggers.append("FORCED_CHECK")
            elif not triggers:
                suppressed_reason = "no_state_transition"
            elif not notifications_enabled:
                suppressed_reason = "notifications_disabled"
            elif muted == 1:
                suppressed_reason = "muted"
            elif is_snoozed:
                suppressed_reason = "snoozed"
            else:
                should_emit = True

            # Compute next persisted columns (preserve last_observed_zone when cur_zone == UNKNOWN!)
            persisted_obs_zone = (
                prev_obs_zone
                if (cur_zone == Zone.UNKNOWN.value and prev_obs_zone != Zone.UNKNOWN.value)
                else cur_zone
            )
            new_notified_zone = effective_notified_zone
            new_notified_epoch = prev_notified_epoch
            new_crit_epoch = prev_crit_epoch
            new_overflow_epoch = prev_overflow_epoch
            new_cp_id = prev_cp_id
            new_conflict = prev_conflict if conflict_sig else ""
            new_drift = effective_notified_drift
            new_freeze_pending = 1 if (decision.wait_for_safe_checkpoint and decision.handoff_due) else 0

            new_advisory_epoch = advisory_notified_epoch
            if cur_zone == Zone.GREEN.value:
                new_notified_zone = Zone.GREEN.value
                new_advisory_epoch = -1
            elif cur_zone != Zone.UNKNOWN.value and cur_rank < _ZONE_RANK.get(new_notified_zone, 0):
                new_notified_zone = cur_zone

            new_drift_notified_epoch = drift_notified_epoch
            new_drift_notified_turns = drift_notified_turns
            if drift_level == "NONE" and drift_debounce_cleared:
                new_drift = "NONE"
            if should_emit:
                if cur_rank > _ZONE_RANK.get(new_notified_zone, 0):
                    new_notified_zone = cur_zone
                new_notified_epoch = int(context_epoch)
                if "FIRST_COMPACT_ADVISORY" in triggers:
                    new_advisory_epoch = int(context_epoch)
                if "CRITICAL_MILESTONE" in triggers:
                    new_crit_epoch = int(context_epoch)
                if "NEXT_STEP_OVERFLOW" in triggers:
                    new_overflow_epoch = int(context_epoch)
                if "NEW_FULL_COMPACT" in triggers:
                    new_cp_id = last_cp_id
                if "NEW_FACT_CONFLICT" in triggers:
                    new_conflict = conflict_sig
                if _DRIFT_RANK.get(drift_level, 0) > _DRIFT_RANK.get(new_drift, 0):
                    new_drift = drift_level
                    new_drift_notified_epoch = int(context_epoch)
                    new_drift_notified_turns = int(turns)

            # Clear expired snooze markers cleanly
            if snooze_epoch is not None and ref_now >= snooze_epoch:
                snooze_epoch = None
            if snooze_turn is not None and int(turns) >= snooze_turn:
                snooze_turn = None

            next_meta = {
                "last_triggers": triggers,
                "drift_notified_epoch": new_drift_notified_epoch,
                "drift_notified_turns": new_drift_notified_turns,
                "advisory_notified_epoch": new_advisory_epoch,
            }

            conn.execute(
                """
                INSERT INTO notification_state (
                    workspace_identity, harness, stable_session_id,
                    last_observed_zone, last_notified_zone, last_notified_epoch,
                    critical_notified_epoch, overflow_notified_epoch,
                    last_notified_compact_id, last_notified_conflict,
                    last_freeze_pending, last_notified_drift,
                    snooze_until_epoch, snooze_until_turn, muted,
                    verified_compact_id, last_turns, updated_at, meta_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(workspace_identity, harness, stable_session_id) DO UPDATE SET
                    last_observed_zone = excluded.last_observed_zone,
                    last_notified_zone = excluded.last_notified_zone,
                    last_notified_epoch = excluded.last_notified_epoch,
                    critical_notified_epoch = excluded.critical_notified_epoch,
                    overflow_notified_epoch = excluded.overflow_notified_epoch,
                    last_notified_compact_id = excluded.last_notified_compact_id,
                    last_notified_conflict = excluded.last_notified_conflict,
                    last_freeze_pending = excluded.last_freeze_pending,
                    last_notified_drift = excluded.last_notified_drift,
                    snooze_until_epoch = excluded.snooze_until_epoch,
                    snooze_until_turn = excluded.snooze_until_turn,
                    last_turns = excluded.last_turns,
                    updated_at = excluded.updated_at,
                    meta_json = excluded.meta_json
                """,
                (
                    ws_id,
                    harness,
                    session_id,
                    persisted_obs_zone,
                    new_notified_zone,
                    new_notified_epoch,
                    new_crit_epoch,
                    new_overflow_epoch,
                    new_cp_id,
                    new_conflict,
                    new_freeze_pending,
                    new_drift,
                    snooze_epoch,
                    snooze_turn,
                    muted,
                    verified_cp_id,
                    int(turns),
                    ref_now,
                    json.dumps(next_meta, ensure_ascii=False),
                ),
            )
            conn.execute("COMMIT")

            return NotificationDecision(
                should_emit=should_emit,
                triggers=triggers,
                suppressed_reason=suppressed_reason,
                muted=bool(muted),
                snoozed=is_snoozed,
                snooze_until_epoch=snooze_epoch,
                snooze_until_turn=snooze_turn,
                previous_observed_zone=prev_obs_zone,
                current_zone=cur_zone,
                db_path=str(self.db_path),
            )
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()

"""Unified v0.3.1 runtime evaluation pipeline shared across CLI `status`, Hook sentinel, and MCP `session_status`.

Guarantees 100% identical decisions for the same (telemetry + config + time) across all 3 entrypoints:
  scan -> read_host_config_limits -> resolve_effective_policy -> normalize_metrics
       -> evaluate_session (pure function) -> [optional] transactional NotificationStore commit.
"""

from __future__ import annotations

import os
import re
import shlex
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from handoff_mem.adapters.base import SessionScanResult
from handoff_mem.capabilities import read_host_config_limits
from handoff_mem.cold_db import ColdDB
from handoff_mem.config import ResolvedPolicy, resolve_effective_policy
from handoff_mem.drift import get_active_scopes, match_active_dead_ends
from handoff_mem.models import PolicyDecision, SessionMetrics
from handoff_mem.notifications import (
    NotificationDecision,
    NotificationStore,
    resolve_notification_db_path,
)
from handoff_mem.policy import evaluate_session

_WIN_PORTABLE_QUOTE_CHARS = set(" \t&|<>()^;'\"`!*?[]{}=,;$")


def _quote_portable_cli_arg(arg: str, *, platform_name: Optional[str] = None) -> str:
    """Quote an argument for direct copy-paste execution in PowerShell, cmd.exe, and POSIX shells.

    Never emits cmd.exe-only `call ` prefix or `^%` escapes that break PowerShell.
    """
    text = str(arg)
    if any(ch in text for ch in ("\r", "\n", "\x00")):
        raise ValueError("CLI argument must not contain control or newline characters.")
    plat = os.name if platform_name is None else platform_name
    if plat != "nt":
        return shlex.quote(text)
    if not text:
        return '""'
    if not any(ch in _WIN_PORTABLE_QUOTE_CHARS for ch in text):
        return text
    escaped = text.replace('"', '\\"')
    return f'"{escaped}"'


def build_spawn_command(
    snapshot_path: Union[str, Path],
    *,
    title: str = "",
    pin_mode: str = "auto",
    source_retire: str = "mark",
    model: str = "",
    cli_command: str = "handoff-mem",
    platform_name: Optional[str] = None,
) -> str:
    """Render a shell-safe `handoff-mem spawn ...` command compatible with PowerShell, cmd.exe, and POSIX sh."""
    tokens: List[str] = [cli_command, "spawn", "--snapshot", str(snapshot_path)]
    if title:
        tokens.extend(["--title", str(title)])
    if pin_mode and pin_mode != "auto":
        tokens.extend(["--pin", str(pin_mode)])
    if source_retire and source_retire != "mark":
        tokens.extend(["--retire", str(source_retire)])
    if model:
        tokens.extend(["--model", str(model)])
    return " ".join(_quote_portable_cli_arg(tok, platform_name=platform_name) for tok in tokens)


def _extract_frontmatter_binding(snapshot_path: Union[str, Path]) -> Optional[Dict[str, str]]:
    p = Path(snapshot_path).expanduser()
    if not p.exists() or not p.is_file():
        return None
    try:
        head = p.read_text(encoding="utf-8", errors="replace")[:2048]
    except OSError:
        return None
    out: Dict[str, str] = {}
    for key in ("handoff_id", "scope", "role", "task_id", "source_session"):
        m = re.search(rf"^\s*{key}\s*:\s*(\S+)", head, re.IGNORECASE | re.MULTILINE)
        if m:
            out[key] = m.group(1).strip()
    return out if out.get("handoff_id") else None


def _auto_bind_from_step0_if_detected(
    workspace: Path,
    session_id: str,
    scan: Optional[SessionScanResult],
    *,
    db_path: Optional[Union[str, Path]] = None,
) -> Optional[Dict[str, Any]]:
    """Auto-bind target_session in ColdDB when Step-0 transcript contains a `[handoff-mem]` pointer seed."""
    if not session_id or scan is None:
        return None
    hid = (scan.detected_handoff_id or "").strip()
    snap_raw = (scan.detected_handoff_snapshot or "").strip()
    if not hid and not snap_raw:
        return None
    candidate_db = (
        Path(db_path).expanduser()
        if db_path is not None
        else workspace / ".handoff-mem" / "memory.sqlite3"
    )
    if not candidate_db.exists():
        return None
    try:
        with ColdDB(candidate_db) as db:
            existing = db.get_session_binding(session_id, include_source_fallback=False)
            if existing is not None:
                return existing
            fm: Dict[str, str] = {}
            if snap_raw:
                snap_p = Path(snap_raw)
                if not snap_p.is_absolute():
                    snap_p = workspace / snap_p
                fm = _extract_frontmatter_binding(snap_p) or {}
            eff_hid = hid or fm.get("handoff_id", "")
            if not eff_hid:
                return None
            rec = db.get_handoff_record(eff_hid)
            if rec is None and not fm.get("scope"):
                return None
            eff_source = fm.get("source_session") or (rec["source_session"] if rec else "")
            # S1-2: Never auto-bind the originating source session to itself!
            if eff_source and session_id == eff_source:
                return None
            return db.bind_handoff_session(
                handoff_id=eff_hid,
                target_session=session_id,
                source_session=eff_source,
                workspace=str(workspace),
                scope=fm.get("scope") or (rec["scope"] if rec else ""),
                role=fm.get("role") or (rec["role"] if rec else ""),
                task_id=fm.get("task_id") or (rec["task_id"] if rec else ""),
            )
    except Exception:
        return None


def _lookup_drift_context(
    workspace: Path,
    recent_texts: List[str],
    *,
    db_path: Optional[Union[str, Path]] = None,
    scope: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], List[str], bool]:
    """Query ColdDB (only if already initialized) for D1 dead-end hits and scope-isolated decision anchors.

    Returns (dead_end_hits, drift_anchors, multi_scope_unbound).
    """
    candidate_db = (
        Path(db_path).expanduser()
        if db_path is not None
        else workspace / ".handoff-mem" / "memory.sqlite3"
    )
    if not candidate_db.exists():
        return [], [], False

    eff_scope = scope.strip() if (isinstance(scope, str) and scope.strip()) else None
    active_scopes = get_active_scopes(candidate_db)
    multi_scope_unbound = bool(eff_scope is None and len(active_scopes) > 1)

    hits = match_active_dead_ends(recent_texts, candidate_db, scope=eff_scope) if recent_texts else []
    if multi_scope_unbound:
        # Never stuff cross-project decisions into an unbound multi-scope workspace anchor card
        return hits, [], True

    anchors: List[str] = []
    try:
        with ColdDB(candidate_db) as db:
            decs = db.search(query="", scope=eff_scope, kinds=["decision"], include_history=False, limit=3)
            anchors = [f"#{d.id} [{d.scope}] {d.title}" for d in decs]
    except Exception:
        anchors = []
    return hits, anchors, False


def evaluate_runtime_session(
    *,
    scan: Optional[SessionScanResult] = None,
    workspace: Optional[Union[str, Path]] = None,
    home_dir: Optional[Union[str, Path]] = None,
    db_path: Optional[Union[str, Path]] = None,
    harness: Optional[str] = None,
    model_name: Optional[str] = None,
    mode: Optional[str] = None,
    provider: Optional[str] = None,
    session_id: Optional[str] = None,
    call_overrides: Optional[Dict[str, Any]] = None,
    metric_overrides: Optional[Dict[str, Any]] = None,
    commit_notification: bool = False,
    force_notification: bool = False,
    event_low: str = "",
    now: Optional[float] = None,
) -> Tuple[PolicyDecision, Optional[NotificationDecision], ResolvedPolicy]:
    """Single source of truth for evaluating session status across CLI, Hook, and MCP."""
    ref_now = time.time() if now is None else float(now)
    ws = Path(workspace).expanduser().resolve() if workspace is not None else Path.cwd().resolve()
    c_ov = {k: v for k, v in (call_overrides or {}).items() if v is not None}
    m_ov = {k: v for k, v in (metric_overrides or {}).items() if v is not None}

    eff_harness = (
        str(harness).strip()
        if harness
        else (scan.harness if scan is not None else str(m_ov.get("harness") or "antigravity"))
    )
    eff_model = (
        str(model_name).strip()
        if model_name
        else (scan.model_name if scan is not None else str(m_ov.get("model_name") or ""))
    )
    eff_mode = (
        str(mode).strip()
        if mode
        else (scan.mode if scan is not None else str(m_ov.get("mode") or ""))
    )
    eff_provider = (
        str(provider).strip()
        if provider
        else (scan.provider if scan is not None else str(m_ov.get("provider") or ""))
    )
    eff_session_id = (
        str(session_id).strip()
        if session_id
        else (scan.session_id if scan is not None else str(m_ov.get("session_id") or ""))
    )

    # P0-1: If Step-0 transcript carries a `[handoff-mem]` takeover pointer, auto-bind target_session before policy lookup!
    _auto_bind_from_step0_if_detected(ws, eff_session_id, scan, db_path=db_path)

    host_limits = read_host_config_limits(eff_harness, home_dir=home_dir)
    host_compact_limit = host_limits.get("host_config_compact_limit")

    policy = resolve_effective_policy(
        workspace=ws,
        home_dir=home_dir,
        db_path=db_path,
        harness=eff_harness,
        model_name=eff_model,
        mode=eff_mode,
        provider=eff_provider,
        session_id=eff_session_id,
        call_overrides=c_ov,
    )

    # Determine honest cache_ttl_source so global/workspace defaults never hijack implicit-cache hosts
    if "cache_ttl_sec" in m_ov or "cache_ttl_policy" in m_ov or "cache_ttl_sec" in c_ov or "cache_ttl_policy" in c_ov:
        eff_cache_ttl_source = "call_arg"
    else:
        eff_cache_ttl_source = policy.cache_ttl_source

    state_db_path = resolve_notification_db_path(ws, home_dir=home_dir, explicit_db=db_path)
    store = NotificationStore(state_db_path)
    prior_state: Optional[Dict[str, Any]] = None
    if eff_session_id:
        try:
            prior_state = store.get_session_state(
                workspace=ws, harness=eff_harness, session_id=eff_session_id
            )
        except Exception:
            prior_state = None

    previous_zone: Optional[str] = m_ov.get("previous_zone")
    if previous_zone is None and prior_state is not None:
        obs_z = str(prior_state.get("last_observed_zone") or "")
        if obs_z and obs_z != "UNKNOWN":
            previous_zone = obs_z

    compact_verified = bool(m_ov.get("compact_verified", False))
    if (
        not compact_verified
        and prior_state is not None
        and scan is not None
        and scan.last_compact_id
        and str(prior_state.get("verified_compact_id") or "") == scan.last_compact_id
    ):
        compact_verified = True

    eff_scope = str(m_ov.get("scope") or policy.scope or "").strip()

    if scan is not None:
        dead_end_hits = list(m_ov.get("dead_end_hits") or [])
        drift_anchors = list(m_ov.get("drift_anchors") or [])
        multi_scope_unbound = False
        if not dead_end_hits and scan.recent_texts:
            db_hits, db_anchors, multi_scope_unbound = _lookup_drift_context(
                ws, scan.recent_texts, db_path=db_path, scope=eff_scope or None
            )
            dead_end_hits = db_hits
            if not drift_anchors:
                drift_anchors = db_anchors
        elif not drift_anchors:
            _, db_anchors, multi_scope_unbound = _lookup_drift_context(
                ws, [], db_path=db_path, scope=eff_scope or None
            )
            drift_anchors = db_anchors

        manual_lim = m_ov.get("manual_context_limit")
        if manual_lim is None and m_ov.get("context_limit") is not None:
            manual_lim = int(m_ov["context_limit"])

        metrics = scan.to_metrics(
            role=policy.role,
            freeze=bool(m_ov.get("freeze", False)),
            compact_count=int(m_ov.get("compact_count", 0)),
            drift_count=int(m_ov.get("drift_count", 0)),
            cache_ttl_sec=m_ov.get("cache_ttl_sec", policy.cache_ttl_sec),
            cache_ttl_policy=str(m_ov.get("cache_ttl_policy") or policy.cache_ttl_policy or ""),
            cache_ttl_source=eff_cache_ttl_source,
            billing_mode=policy.billing_mode,
            preset_name=policy.preset,
            host_config_compact_limit=host_compact_limit,
            manual_context_limit=manual_lim,
            context_window_tokens=policy.context_window_tokens,
            auto_compact_tokens=policy.auto_compact_tokens,
            user_budget_tokens=policy.user_budget_tokens,
            api_price_tier_tokens=policy.api_price_tier_tokens,
            quality_soft_limit_tokens=policy.quality_soft_limit_tokens,
            quality_hard_limit_tokens=policy.quality_hard_limit_tokens,
            yellow_pct=policy.yellow_pct,
            red_pct=policy.red_pct,
            critical_pct=policy.critical_pct,
            hysteresis_pct=policy.hysteresis_pct,
            previous_zone=previous_zone,
            compact_verified=compact_verified,
            notifications_enabled=policy.notifications,
            notification_locale=policy.notification_locale,
            first_compact_advisory=m_ov.get("first_compact_advisory", policy.first_compact_advisory),
            next_step_delta_tokens=m_ov.get("next_step_delta_tokens"),
            measured_base_overhead_tokens=m_ov.get("measured_base_overhead_tokens"),
            dead_end_hits=dead_end_hits,
            drift_anchors=drift_anchors,
            scope=eff_scope,
            multi_scope_unbound=multi_scope_unbound,
        )
        if eff_model and not metrics.model_name:
            metrics.model_name = eff_model
        if eff_mode:
            metrics.mode = eff_mode
        if eff_provider and not metrics.provider:
            metrics.provider = eff_provider
        metrics.telemetry_as_of = ref_now

        direct_passthrough = (
            "context_tokens",
            "context_pct",
            "effective_turns",
            "idle_sec",
            "w5_mib",
            "b10_mib",
            "media_count",
            "media_equiv",
            "media_evidence_level",
            "freeze_reason",
            "prompt_cache_hit_ratio",
            "depends_on_dynamic_state",
            "state_age_sec",
            "authority_changed",
            "unverified_cross_day_state",
            "critical_fact_conflict",
            "confirmed_version_pollution",
            "revalidation_failed",
            "stale_history_not_isolatable",
            "confirmed_drift_after_recheck",
            "file_ref_verified",
            "media_preprocessed",
            "lossless_trim_possible",
            "is_pure_text",
            "facts_externalized",
            "params_externalized",
            "checkpoint_ready",
            "unconfirmed_external_ops",
            "has_remaining_work",
            "next_step_exceeds_capacity",
            "review_contaminated",
            "review_sealed",
            "required_signals_unknown",
            "cache_expires_at",
            "token_semantics",
            "last_input_tokens",
            "last_cache_read_tokens",
            "last_cache_write_tokens",
            "last_model_response_epoch",
            "repeated_edit_or_cmd_count",
            "recent_correction_count",
            "response_bloat_ratio",
        )
        for fname in direct_passthrough:
            if fname in m_ov:
                setattr(metrics, fname, m_ov[fname])
        if "context_tokens" in m_ov and "context_pct" not in m_ov:
            metrics.context_pct = None
            metrics.compaction_pending = False
    else:
        valid_fields = set(SessionMetrics.__dataclass_fields__.keys())
        kwargs: Dict[str, Any] = {k: v for k, v in m_ov.items() if k in valid_fields}
        kwargs["role"] = policy.role
        kwargs["harness"] = eff_harness
        if eff_model:
            kwargs.setdefault("model_name", eff_model)
        if eff_mode:
            kwargs.setdefault("mode", eff_mode)
        if eff_provider:
            kwargs.setdefault("provider", eff_provider)
        if eff_session_id:
            kwargs.setdefault("session_id", eff_session_id)
        if eff_scope:
            kwargs.setdefault("scope", eff_scope)
        kwargs.setdefault("billing_mode", policy.billing_mode)
        kwargs.setdefault("preset_name", policy.preset)
        kwargs.setdefault("yellow_pct", policy.yellow_pct)
        kwargs.setdefault("red_pct", policy.red_pct)
        kwargs.setdefault("critical_pct", policy.critical_pct)
        kwargs.setdefault("hysteresis_pct", policy.hysteresis_pct)
        kwargs.setdefault("notifications_enabled", policy.notifications)
        kwargs.setdefault("notification_locale", policy.notification_locale)
        kwargs.setdefault("first_compact_advisory", policy.first_compact_advisory)
        kwargs.setdefault("host_config_compact_limit", host_compact_limit)
        if policy.context_window_tokens is not None:
            kwargs.setdefault("context_window_tokens", policy.context_window_tokens)
        if policy.auto_compact_tokens is not None:
            kwargs.setdefault("auto_compact_tokens", policy.auto_compact_tokens)
        if policy.user_budget_tokens is not None:
            kwargs.setdefault("user_budget_tokens", policy.user_budget_tokens)
        if policy.api_price_tier_tokens is not None:
            kwargs.setdefault("api_price_tier_tokens", policy.api_price_tier_tokens)
        if policy.quality_soft_limit_tokens is not None:
            kwargs.setdefault("quality_soft_limit_tokens", policy.quality_soft_limit_tokens)
        if policy.quality_hard_limit_tokens is not None:
            kwargs.setdefault("quality_hard_limit_tokens", policy.quality_hard_limit_tokens)
        if policy.cache_ttl_policy:
            kwargs.setdefault("cache_ttl_policy", policy.cache_ttl_policy)
        if policy.cache_ttl_sec is not None:
            kwargs.setdefault("cache_ttl_sec", policy.cache_ttl_sec)
        kwargs.setdefault("cache_ttl_source", eff_cache_ttl_source)
        if previous_zone is not None:
            kwargs.setdefault("previous_zone", previous_zone)
        kwargs.setdefault("compact_verified", compact_verified)
        kwargs.setdefault("telemetry_as_of", ref_now)

        telemetry_keys = {
            "context_pct",
            "context_tokens",
            "effective_turns",
            "media_count",
            "w5_mib",
            "b10_mib",
            "next_step_exceeds_capacity",
            "next_step_delta_tokens",
            "depends_on_dynamic_state",
            "critical_fact_conflict",
            "confirmed_version_pollution",
            "review_contaminated",
            "review_sealed",
            "dead_end_hits",
            "repeated_edit_or_cmd_count",
            "last_input_tokens",
            "last_cache_read_tokens",
            "compact_count",
            "full_compact_count",
            "unverified_compacts",
            "compaction_pending",
        }
        if "has_telemetry" not in kwargs:
            kwargs["has_telemetry"] = any(k in m_ov for k in telemetry_keys)

        metrics = SessionMetrics(**kwargs)

    decision = evaluate_session(metrics)
    decision.resolved_policy = policy.to_dict()
    if host_limits.get("ignored_legacy_managed_limit"):
        decision.diagnostics["ignored_legacy_codex_managed_limit"] = True
    if host_limits.get("host_config_source"):
        decision.diagnostics["host_config_source"] = host_limits["host_config_source"]

    if commit_notification and scan is not None and scan.calibration_candidates:
        for cand in scan.calibration_candidates:
            try:
                store.record_calibration_sample(
                    harness=eff_harness,
                    model_norm=str(cand.get("model_norm") or ""),
                    session_id=eff_session_id or "default",
                    compact_event_id=str(cand.get("compact_event_id") or ""),
                    observed_tokens=int(cand.get("observed_tokens") or 0),
                    workspace=ws,
                    now=ref_now,
                )
            except Exception:
                pass

    model_norm = str((decision.window_resolution or {}).get("model_normalized") or "")
    if model_norm:
        try:
            cal_sugg = store.get_calibration_suggestion(harness=eff_harness, model_norm=model_norm)
            if cal_sugg is not None:
                decision.diagnostics["calibration_suggestion"] = cal_sugg
        except Exception:
            pass

    notif_decision: Optional[NotificationDecision] = None
    if commit_notification and eff_session_id:
        try:
            notif_decision = store.evaluate_and_commit(
                workspace=ws,
                harness=eff_harness,
                session_id=eff_session_id,
                decision=decision,
                turns=int(metrics.effective_turns),
                context_epoch=int(metrics.context_epoch),
                critical_pct=policy.critical_pct,
                notifications_enabled=policy.notifications,
                force=force_notification,
                event_low=event_low,
                now=ref_now,
            )
            decision.notification_state = notif_decision.to_dict()
        except Exception:
            notif_decision = None
    else:
        muted = bool(prior_state["muted"]) if prior_state is not None else False
        sn_ep = prior_state["snooze_until_epoch"] if prior_state is not None else None
        sn_turn = prior_state["snooze_until_turn"] if prior_state is not None else None
        snoozed = bool(
            (sn_ep is not None and ref_now < float(sn_ep))
            or (sn_turn is not None and int(metrics.effective_turns) < int(sn_turn))
        )
        decision.notification_state = {
            "muted": muted,
            "snoozed": snoozed,
            "snooze_until_epoch": sn_ep,
            "snooze_until_turn": sn_turn,
            "previous_observed_zone": str(prior_state["last_observed_zone"]) if prior_state is not None else "UNKNOWN",
            "last_notified_zone": str(prior_state["last_notified_zone"]) if prior_state is not None else "GREEN",
            "db_path": str(state_db_path),
            "read_only_query": True,
        }

    return decision, notif_decision, policy

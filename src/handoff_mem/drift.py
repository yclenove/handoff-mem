"""Zero-LLM deterministic local context drift detector (P1-3) for handoff-mem v0.3.0.

Scores strictly local, verifiable mutation/execution signals without calling any external LLM:
- D1 Dead-end relapse: matches ONLY actual mutating actions (whitelisted file-edit paths and
  executed shell commands, never chat prose or read-only tool outputs) against high-specificity
  technical specifiers extracted from active ColdDB `dead_end` records (weight 30).
- D2 Repeated edit/command loop in the last 8 steps (>= 3 times) (weight 25).
- D3 Unverified full compaction(s) (`unverified_compacts >= 1`) (weight 20).
- D4/D5 User short-correction spike & response bloat ratio: recorded in `diagnostics` ONLY (never push RED).

Actions (strict score thresholds, never short-circuited by keyword hits alone):
- score < 35        -> NONE (silent)
- 35 <= score <= 64 -> RESTORE (inject compact 5-line anchor card)
- score >= 65       -> HANDOFF
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union

from handoff_mem.cold_db import ColdDB

# Backtick-wrapped commands, paths, flags, or technical identifiers
_BACKTICK_SPEC_RE = re.compile(r"`([^`\r\n]{4,120})`")
# Path-like technical specifiers (contains at least one '/' after normalizing '\')
_PATH_SPEC_RE = re.compile(r"(?:[a-z]:)?(?:[a-z0-9_.-]+/)+[a-z0-9_.-]+", re.IGNORECASE)
# IPv4 / host:port technical specifiers
_IPV4_SPEC_RE = re.compile(r"(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?")
# Explicit CLI long flags (>= 6 chars total, e.g. --force-push)
_CLI_FLAG_SPEC_RE = re.compile(r"(?<![a-z0-9_-])--[a-z0-9][a-z0-9_-]{3,}(?![a-z0-9_-])", re.IGNORECASE)
# Compound technical identifiers containing '-', '_', or '.' (length >= 6, e.g. easytier-core, alpha-legacy-proxy)
_COMPOUND_TECH_RE = re.compile(r"(?<![a-z0-9_.-])[a-z0-9]+(?:[-_.][a-z0-9]+)+(?![a-z0-9_.-])", re.IGNORECASE)

# Generic filenames/words that must NEVER trigger D1 on their own
_GENERIC_SPEC_STOPLIST = frozenset(
    {
        "readme.md",
        "config.json",
        "settings.json",
        "hooks.json",
        "package.json",
        "pyproject.toml",
        "handoff-mem",
        "claude-code",
        "codex-cli",
        "webdav",
        "server",
        "client",
        "config",
        "source",
        "branch",
        "memory",
        "daemon",
        "script",
        "module",
        "worker",
        "engine",
        "system",
        "status",
        "python",
        "pytest",
    }
)
_PURE_VERSION_RE = re.compile(r"^v?\d+(?:\.\d+){1,3}$", re.IGNORECASE)


@dataclass
class DriftAssessment:
    """Structured zero-LLM drift assessment with optional 5-line RESTORE anchor card."""

    score: int = 0
    level: str = "NONE"  # NONE | MODERATE | HIGH
    recommended_action: Optional[str] = None  # None | RESTORE | HANDOFF
    signals: Dict[str, int] = field(default_factory=dict)
    dead_end_hits: List[Dict[str, Any]] = field(default_factory=list)
    repeated_edit_or_cmd_count: int = 0
    unverified_compacts: int = 0
    hard_dead_end_repeat: bool = False
    reason_codes: List[str] = field(default_factory=list)
    diagnostics: Dict[str, Any] = field(default_factory=dict)
    restore_card: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _normalize_action_str(text: str) -> str:
    s = (text or "").strip().lower().replace("\\", "/")
    if s.startswith("edit:"):
        s = s[5:].strip()
    elif s.startswith("cmd_fail:"):
        s = s[9:].strip()
    return s


def _extract_dead_end_specifiers(title: str, body: str) -> List[str]:
    """Extract high-specificity technical specifiers from a dead_end record.

    Accepts ONLY:
    1. Backtick-quoted commands/paths/flags/identifiers (>= 4 chars, not generic stoplist words);
    2. Explicit slash paths (>= 6 chars), IPv4/host:port literals, CLI --flags (>= 6 chars),
       or hyphen/underscore/dot compound technical identifiers (>= 6 chars, non-generic, non-version).

    Never extracts broad 2-char CJK words or generic single prose words (e.g. 'WebDAV', 'branch', 'source').
    """
    raw = f"{title or ''}\n{body or ''}"
    norm = raw.replace("\\", "/")
    specs: List[str] = []
    seen = set()

    def _add(cand: str) -> None:
        c = cand.strip().strip("\"'").lower()
        if not c or c in seen:
            return
        if c in _GENERIC_SPEC_STOPLIST or _PURE_VERSION_RE.match(c):
            return
        seen.add(c)
        specs.append(c)

    # 1. Backtick-quoted technical specifiers
    for m in _BACKTICK_SPEC_RE.findall(norm):
        c = re.sub(r"\s+", " ", m.strip()).lower()
        if len(c) >= 4 and c not in _GENERIC_SPEC_STOPLIST and not _PURE_VERSION_RE.match(c):
            # Reject single pure-CJK or plain alpha short prose word inside backticks unless >= 6 chars or has tech punctuation
            if any(ch in c for ch in ("/", "-", "_", ":", ".", " ")) or (c.isascii() and len(c) >= 6):
                _add(c)

    # 2. Explicit paths (>= 6 chars)
    for m in _PATH_SPEC_RE.findall(norm):
        if len(m) >= 6 and any(ch.isalpha() for ch in m):
            _add(m)

    # 3. IPv4 / IPv4:port
    for m in _IPV4_SPEC_RE.findall(norm):
        _add(m)

    # 4. Explicit CLI --flags (>= 6 chars)
    for m in _CLI_FLAG_SPEC_RE.findall(norm):
        if len(m) >= 6:
            _add(m)

    # 5. Compound technical identifiers (>= 6 chars, e.g. easytier-core, alpha-legacy-proxy, http_daemon.py)
    for m in _COMPOUND_TECH_RE.findall(norm):
        if len(m) >= 6 and any(ch.isalpha() for ch in m):
            _add(m)

    return specs


def _action_matches_specifier(action_norm: str, spec: str) -> bool:
    """Precisely check if a normalized mutating action (file edit path or shell command) hits `spec`."""
    if not action_norm or not spec:
        return False
    if "/" in spec or " " in spec or spec.startswith("--") or ":" in spec:
        return spec in action_norm
    # Token-boundary match for compound identifiers so `foo-bar` does not collide inside `xfoo-barz`
    pat = r"(?<![a-z0-9])" + re.escape(spec) + r"(?![a-z0-9])"
    return bool(re.search(pat, action_norm))


def get_active_scopes(db_path: Optional[Union[str, Path]]) -> List[str]:
    """Return sorted distinct active scope names present in a ColdDB vault."""
    if not db_path:
        return []
    path = Path(db_path).expanduser()
    if not path.exists():
        return []
    try:
        with ColdDB(path) as db:
            items = db.search(query="", include_history=False, limit=100)
            return sorted({str(it.scope or "default") for it in items})
    except Exception:
        return []


def match_active_dead_ends(
    recent_texts: Sequence[str],
    db_path: Optional[Union[str, Path]],
    *,
    scope: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Match recent mutating actions (edit paths & executed commands) against active `dead_end` records (zero LLM).

    S0-5: Only high-specificity technical specifiers (backtick commands/paths, explicit paths, IPv4,
    CLI flags, compound identifiers >= 6 chars) are matched against mutating actions.
    When a shared workspace vault contains multiple scopes and `scope` is unbound, restricts matching
    to `scope='default'` so project A dead ends never contaminate project B.
    """
    if not recent_texts or not db_path:
        return []
    path = Path(db_path).expanduser()
    if not path.exists():
        return []

    norm_actions = [_normalize_action_str(t) for t in recent_texts if isinstance(t, str) and t.strip()]
    norm_actions = [a for a in norm_actions if a]
    if not norm_actions:
        return []

    eff_scope = scope.strip() if (isinstance(scope, str) and scope.strip()) else None
    if eff_scope is None:
        scopes = get_active_scopes(path)
        if len(scopes) > 1:
            eff_scope = "default"

    try:
        with ColdDB(path) as db:
            dead_ends = db.search(
                query="",
                scope=eff_scope,
                kinds=["dead_end"],
                include_history=False,
                limit=30,
            )
    except Exception:
        return []

    hits: List[Dict[str, Any]] = []
    for item in dead_ends:
        specifiers = _extract_dead_end_specifiers(item.title, item.body)
        if not specifiers:
            continue
        matched_specs: List[str] = []
        for spec in specifiers:
            if any(_action_matches_specifier(act, spec) for act in norm_actions):
                matched_specs.append(spec)
                if len(matched_specs) >= 5:
                    break
        if matched_specs:
            hits.append(
                {
                    "id": item.id,
                    "title": item.display_title,
                    "scope": item.scope,
                    "matched": matched_specs,
                }
            )
    return hits


def build_restore_anchor_card(
    *,
    goal: str = "",
    locked_decisions: Sequence[str] = (),
    dead_ends: Sequence[str] = (),
    current_state: str = "",
    next_step: str = "",
) -> str:
    """Render a strict 5-line Context Equilibria RESTORE anchor card."""
    g = (goal or "Confirm the original user goal before editing further.").strip()
    dec = "; ".join(d.strip() for d in locked_decisions[:3] if d and d.strip()) or "Check active ColdDB decisions (`memory_search`)."
    de = "; ".join(d.strip() for d in dead_ends[:3] if d and d.strip()) or "Honor all active `[DEAD_END / 禁区]` entries."
    st = (current_state or "Drift detected — stop repeating failing edits/commands and re-verify live state.").strip()
    nxt = (next_step or "Verify authoritative state, then execute one clean minimal step.").strip()
    return "\n".join(
        [
            f"1. Goal: {g}",
            f"2. Locked Decisions: {dec}",
            f"3. Prohibitions / Dead Ends: {de}",
            f"4. Verified State: {st}",
            f"5. Single Next Step: {nxt}",
        ]
    )


def evaluate_drift(
    *,
    dead_end_hits: Sequence[Dict[str, Any]] = (),
    repeated_edit_or_cmd_count: int = 0,
    unverified_compacts: int = 0,
    recent_correction_count: int = 0,
    response_bloat_ratio: Optional[float] = None,
    drift_anchors: Sequence[str] = (),
    cold_db_path: Optional[Union[str, Path]] = None,
    recent_texts: Sequence[str] = (),
    scope: Optional[str] = None,
    multi_scope_unbound: bool = False,
) -> DriftAssessment:
    """Evaluate zero-LLM local drift signals D1-D3 (plus diagnostic-only D4-D5)."""
    hits = list(dead_end_hits)
    if not hits and recent_texts and cold_db_path:
        hits = match_active_dead_ends(recent_texts, cold_db_path, scope=scope)

    d1_score = 30 if len(hits) >= 1 else 0
    # S0-5: NEVER short-circuit to HIGH/HANDOFF on dead-end hit count alone; strictly honor the 65-point threshold!
    hard_dead_end_repeat = False
    d2_score = 25 if int(repeated_edit_or_cmd_count or 0) >= 3 else 0
    d3_score = 20 if int(unverified_compacts or 0) >= 1 else 0

    total = d1_score + d2_score + d3_score
    signals = {
        "d1_dead_end_relapse": d1_score,
        "d2_edit_or_cmd_loop": d2_score,
        "d3_unverified_compact": d3_score,
    }

    reason_codes: List[str] = []
    if d1_score > 0:
        reason_codes.append("DRIFT_DEAD_END_RELAPSE")
    if d2_score > 0:
        reason_codes.append("DRIFT_EDIT_CMD_LOOP")
    if d3_score > 0:
        reason_codes.append("DRIFT_UNVERIFIED_COMPACT")

    # D4 & D5 are strictly diagnostic-only in v0.3.0 (never inflate total score or push RED)
    diagnostics: Dict[str, Any] = {
        "d4_recent_correction_count": int(recent_correction_count or 0),
        "d5_response_bloat_ratio": response_bloat_ratio,
        "d4_d5_diagnostic_only": True,
    }

    level = "NONE"
    recommended_action: Optional[str] = None
    restore_card = ""

    if total >= 65:
        level = "HIGH"
        recommended_action = "HANDOFF"
        reason_codes.append("DRIFT_HIGH_HANDOFF")
    elif total >= 35:
        level = "MODERATE"
        recommended_action = "RESTORE"
        reason_codes.append("DRIFT_MODERATE_RESTORE")

    if recommended_action == "RESTORE":
        eff_scope = scope.strip() if (isinstance(scope, str) and scope.strip()) else None
        is_multi_unbound = multi_scope_unbound
        if not is_multi_unbound and eff_scope is None and cold_db_path and Path(cold_db_path).exists():
            is_multi_unbound = len(get_active_scopes(cold_db_path)) > 1

        locked_list: List[str] = []
        if is_multi_unbound and eff_scope is None:
            # Never stuff decisions from unrelated projects into an unbound shared-workspace anchor card!
            locked_list = [
                "Multiple scopes in shared vault; query `memory_search(scope=...)` for this session's locked decisions."
            ]
        else:
            locked_list = list(drift_anchors[:3])
            if not locked_list and cold_db_path and Path(cold_db_path).exists():
                try:
                    with ColdDB(cold_db_path) as db:
                        decs = db.search(
                            query="", scope=eff_scope, kinds=["decision"], include_history=False, limit=3
                        )
                        locked_list = [f"#{d.id} [{d.scope}] {d.title}" for d in decs]
                except Exception:
                    pass
        de_titles = [
            f"#{h.get('id', '?')} [{h.get('scope', 'default')}] {h.get('title', '')}".strip()
            for h in hits
        ]
        restore_card = build_restore_anchor_card(
            locked_decisions=locked_list,
            dead_ends=de_titles,
            current_state=(
                f"Local drift score={total}/75 (D1={d1_score}, D2={d2_score}, D3={d3_score})."
            ),
        )

    return DriftAssessment(
        score=total,
        level=level,
        recommended_action=recommended_action,
        signals=signals,
        dead_end_hits=hits,
        repeated_edit_or_cmd_count=int(repeated_edit_or_cmd_count or 0),
        unverified_compacts=int(unverified_compacts or 0),
        hard_dead_end_repeat=hard_dead_end_repeat,
        reason_codes=reason_codes,
        diagnostics=diagnostics,
        restore_card=restore_card,
    )

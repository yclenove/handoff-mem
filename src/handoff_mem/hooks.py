"""Cross-harness event-driven session sentinel and SessionStart cold-memory wakeup hook engine (v0.3.0).

Key guarantees:
- Strictly fail-open: any error or malformed input yields `{}` with exit code 0.
- Uses the unified `runtime.evaluate_runtime_session()` pipeline + transactional SQLite `NotificationStore`
  (no 15m/5-turn polling cooldown, no JSON race conditions, no cross-session Codex fallback).
- Emits ONLY on genuine state transitions (GREEN->YELLOW, YELLOW->RED, first >=95% per epoch,
  NEXT_STEP_OVERFLOW, new full compaction, new fact conflict, Freeze release, or drift escalation).
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from handoff_mem.adapters.antigravity import scan_antigravity_session
from handoff_mem.adapters.base import SessionScanResult
from handoff_mem.adapters.claude_code import (
    CLAUDE_HOOK_STDOUT_SAFE_CHARS,
    scan_claude_session,
)
from handoff_mem.adapters.codex_cli import (
    default_codex_sessions_dir,
    find_codex_session_by_id,
    scan_codex_session,
    scan_latest_codex_session,
)
from handoff_mem.cold_db import ColdDB
from handoff_mem.config import resolve_effective_policy
from handoff_mem.models import Action, Phase, PolicyDecision, Zone
from handoff_mem.notifications import NotificationDecision
from handoff_mem.runtime import evaluate_runtime_session

# Retained constants for CLI backwards compatibility (legacy flags accepted as deprecated no-ops)
DEFAULT_HOOK_COOLDOWN_SEC = 0
DEFAULT_HOOK_MIN_TURN_DELTA = 0
DEFAULT_ANTIGRAVITY_MAX_CHARS = 1_500
DEFAULT_OTHER_MAX_CHARS = 2_000

_HARNESS_MAP: Dict[str, str] = {
    "antigravity": "antigravity",
    "agy": "antigravity",
    "claude-code": "claude-code",
    "claude": "claude-code",
    "claude_code": "claude-code",
    "codex": "codex",
    "codex-cli": "codex",
    "codex_cli": "codex",
    "cursor": "cursor",
}


def _normalize_harness(harness: str) -> str:
    key = (harness or "").strip().lower()
    return _HARNESS_MAP.get(key, key or "antigravity")


def _infer_event(event: str, payload: Dict[str, Any]) -> str:
    if event and event.strip().lower() != "auto":
        return event.strip()
    for key in ("hookEventName", "hook_event_name", "event"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _infer_workspace(workspace: Optional[Union[str, Path]], payload: Dict[str, Any]) -> Path:
    if workspace:
        return Path(workspace).expanduser().resolve()
    ws_paths = payload.get("workspacePaths") or payload.get("workspace_paths")
    if isinstance(ws_paths, list) and ws_paths:
        first = ws_paths[0]
        if isinstance(first, str) and first.strip():
            return Path(first).expanduser().resolve()
    elif isinstance(ws_paths, str) and ws_paths.strip():
        return Path(ws_paths).expanduser().resolve()
    for key in ("workspace", "cwd"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return Path(val).expanduser().resolve()
    return Path.cwd().resolve()


def _is_truthy_flag(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    if isinstance(val, str):
        return val.strip().lower() in ("true", "1", "yes")
    return False


def _is_subagent_or_loop(harness: str, payload: Dict[str, Any]) -> bool:
    """Return True when hook should exit silently to avoid subagent noise or stop-hook infinite loops."""
    if harness == "antigravity":
        root_id = payload.get("rootConversationId") or payload.get("root_conversation_id")
        conv_id = payload.get("conversationId") or payload.get("conversation_id")
        if root_id and conv_id and str(conv_id) != str(root_id):
            return True
    elif harness == "claude-code":
        if _is_truthy_flag(payload.get("stop_hook_active")):
            return True
    elif harness == "codex":
        if _is_truthy_flag(payload.get("stop_hook_active")):
            return True
        if _is_truthy_flag(payload.get("is_subagent")) or _is_truthy_flag(payload.get("isSubagent")):
            return True
        parent_tid = payload.get("parent_thread_id") or payload.get("parentThreadId")
        tid = payload.get("thread_id") or payload.get("threadId")
        if parent_tid and (not tid or str(parent_tid) != str(tid)):
            return True
    elif harness == "cursor":
        try:
            if int(payload.get("loop_count") or 0) > 0:
                return True
        except (TypeError, ValueError):
            pass
    return False


def _default_max_chars(harness: str, explicit_max_chars: Optional[int]) -> int:
    if explicit_max_chars is not None and explicit_max_chars > 0:
        return int(explicit_max_chars)
    if harness == "antigravity":
        return DEFAULT_ANTIGRAVITY_MAX_CHARS
    if harness == "claude-code":
        return CLAUDE_HOOK_STDOUT_SAFE_CHARS
    return DEFAULT_OTHER_MAX_CHARS


def _truncate_text(text: str, max_chars: int) -> str:
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    if max_chars <= 3:
        return text[:max_chars]
    return text[: max_chars - 1].rstrip() + "…"


def _handle_session_start(
    harness: str,
    workspace: Path,
    max_chars: int,
    *,
    session_id: str = "",
    home_dir: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Wake up active locked decisions & [DEAD_END] prohibitions with [scope] tags without creating a DB if absent."""
    db_path = workspace / ".handoff-mem" / "memory.sqlite3"
    if not db_path.exists():
        return {}

    eff_scope: Optional[str] = None
    try:
        pol = resolve_effective_policy(
            workspace=workspace,
            home_dir=home_dir,
            harness=harness,
            session_id=session_id,
        )
        if pol.scope:
            eff_scope = pol.scope
    except Exception:
        eff_scope = None

    try:
        with ColdDB(db_path) as db:
            items = db.search(
                query="",
                scope=eff_scope,
                kinds=["decision", "dead_end"],
                include_history=False,
                limit=5,
            )
    except Exception:
        return {}

    if not items:
        return {}

    scope_note = f" (scope={eff_scope})" if eff_scope else ""
    header = f"[handoff-mem] Active Cold Memory Wakeup{scope_note} (locked decisions & dead-end red lines):"
    footer = "Use `memory_detail` / `memory_search` to inspect full context on demand."
    lines: List[str] = [header]
    for it in items:
        snippet = " ".join(it.body.split())
        if len(snippet) > 140:
            snippet = snippet[:137] + "..."
        line = f"- #{it.id} [{it.kind}][{it.scope}] {it.display_title}: {snippet}"
        candidate = "\n".join(lines + [line, footer])
        if len(candidate) > max_chars:
            if len(lines) == 1:
                lines.append(_truncate_text(line, max(40, max_chars - len(header) - len(footer) - 4)))
            break
        lines.append(line)
    lines.append(footer)
    context_text = _truncate_text("\n".join(lines), max_chars)

    if harness == "antigravity":
        return {"injectSteps": [{"systemMessage": {"systemMessage": context_text}}]}
    if harness == "claude-code":
        return {
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "additionalContext": context_text,
            }
        }
    return {"additionalContext": context_text}


def _resolve_antigravity_conv_dir(payload: Dict[str, Any]) -> Optional[Path]:
    art = payload.get("artifactDirectoryPath") or payload.get("artifact_directory_path")
    if isinstance(art, str) and art.strip():
        p = Path(art).expanduser()
        if p.exists():
            return p
    tp = payload.get("transcriptPath") or payload.get("transcript_path")
    if isinstance(tp, str) and tp.strip():
        tp_path = Path(tp).expanduser()
        if (
            len(tp_path.parents) >= 3
            and tp_path.parent.name.lower() == "logs"
            and tp_path.parents[1].name.lower() == ".system_generated"
        ):
            cand = tp_path.parents[2]
            if cand.exists():
                return cand
        if tp_path.parent.exists():
            return tp_path.parent
    return None


def _scan_session_for_hook(
    harness: str,
    payload: Dict[str, Any],
    *,
    now: Optional[float] = None,
    home_dir: Optional[Union[str, Path]] = None,
) -> Optional[SessionScanResult]:
    """Locate and scan the active session transcript for the invoking harness without cross-session fallback."""
    model_hint = str(payload.get("modelName") or payload.get("model") or "").strip()

    if harness == "antigravity":
        conv_dir = _resolve_antigravity_conv_dir(payload)
        if conv_dir is None:
            return None
        scan = scan_antigravity_session(conv_dir, now=now)
        if model_hint and not scan.model_name:
            scan.model_name = model_hint
        conv_id = str(payload.get("conversationId") or payload.get("conversation_id") or "").strip()
        if conv_id:
            scan.session_id = conv_id
        return scan

    if harness == "claude-code":
        tp = payload.get("transcript_path") or payload.get("transcriptPath")
        if not isinstance(tp, str) or not tp.strip():
            return None
        tp_path = Path(tp).expanduser()
        if not tp_path.exists():
            return None
        scan = scan_claude_session(tp_path, now=now)
        if model_hint and not scan.model_name:
            scan.model_name = model_hint
        sess_id = str(payload.get("session_id") or payload.get("sessionId") or "").strip()
        if sess_id:
            scan.session_id = sess_id
        return scan

    if harness == "codex":
        tp = payload.get("transcript_path") or payload.get("transcriptPath")
        if isinstance(tp, str) and tp.strip():
            tp_path = Path(tp).expanduser()
            if tp_path.exists():
                scan = scan_codex_session(tp_path, now=now)
                if model_hint and not scan.model_name:
                    scan.model_name = model_hint
                return scan
            return None
        sessions_dir = default_codex_sessions_dir(home_dir)
        sess_hint = str(
            payload.get("session_id")
            or payload.get("sessionId")
            or payload.get("thread_id")
            or payload.get("threadId")
            or ""
        ).strip()
        if sess_hint:
            # Bug #3 fix: if a specific Codex session_id/thread_id was given and not found, NEVER fall back!
            matched_path = find_codex_session_by_id(sess_hint, sessions_dir)
            if matched_path is None:
                return None
            scan = scan_codex_session(matched_path, now=now)
            scan.session_id = sess_hint
            if model_hint and not scan.model_name:
                scan.model_name = model_hint
            return scan
        return scan_latest_codex_session(sessions_dir, now=now)

    if harness == "cursor":
        tp = payload.get("transcript_path") or payload.get("transcriptPath")
        if not isinstance(tp, str) or not tp.strip():
            return None
        tp_path = Path(tp).expanduser()
        if not tp_path.exists():
            return None
        if tp_path.is_dir():
            scan = scan_antigravity_session(tp_path, now=now)
        else:
            scan = scan_claude_session(tp_path, now=now)
        scan.harness = "cursor"
        if model_hint and not scan.model_name:
            scan.model_name = model_hint
        return scan

    return None


def _build_alert_message(
    *,
    decision: PolicyDecision,
    notif: Optional[NotificationDecision],
    scan: SessionScanResult,
    event_low: str,
    max_chars: int,
) -> str:
    """Build an honest, concise, state-aligned alert message (S0-3: dispatch strictly by zone/action/phase/triggers)."""
    del scan  # Telemetry values come cleanly from unified PolicyDecision
    eff_lim = decision.effective_context_limit
    lim_txt = f"{eff_lim:,}" if eff_lim is not None else "UNKNOWN"
    tok_val = (decision.window_resolution or {}).get("used_tokens")
    tok_txt = f"{tok_val:,}/{lim_txt}" if tok_val is not None else f"pending/{lim_txt}"
    pct_txt = f"{decision.effective_context_pct:.1f}%" if decision.effective_context_pct is not None else "UNKNOWN"
    rem_txt = (
        f", {decision.remaining_tokens / 1000.0:.1f}K left"
        if decision.remaining_tokens is not None
        else ""
    )
    to_red_txt = (
        f", ~{max(0, decision.tokens_to_red) / 1000.0:.1f}K to RED"
        if (decision.zone == Zone.YELLOW and decision.tokens_to_red is not None)
        else ""
    )
    comp = decision.compaction or {}
    full_cp = int(comp.get("full_compact_count") or 0)
    unver_cp = int(comp.get("unverified_compacts") or 0)
    triggers = list(notif.triggers) if (notif and notif.triggers) else []
    trig_txt = ",".join(triggers) if triggers else decision.zone.value
    top_reasons = "; ".join(decision.reasons[:2]) if decision.reasons else "Session threshold transition."

    lines = [
        f"[handoff-mem] {decision.status_line}",
        f"State: {pct_txt} ({tok_txt}, src={decision.window_source}{rem_txt}{to_red_txt}) | "
        f"compacts={full_cp} (unverified={unver_cp}) | trigger={trig_txt}",
        f"Reason: {top_reasons}",
    ]

    stop_prefix = (
        "This turn is already complete — do NOT re-answer the user's previous question. "
        if event_low == "stop"
        else ""
    )

    # 7-branch ordered instruction dispatch (never induces handoff_create/spawn on GREEN/UNKNOWN/YELLOW/WAIT_SAFE/BLOCKED!)
    if decision.action == Action.RESTORE and decision.restore_card:
        lines.append(
            f"{stop_prefix}Action (RESTORE): Re-align in-place using the 5-line Restore Anchor Card below "
            "before considering a window switch:"
        )
        lines.append(decision.restore_card)
    elif event_low == "precompact":
        if not decision.compact_guard.allowed:
            failed = "; ".join(decision.compact_guard.failed_reasons[:3])
            lines.append(f"Compact Guard BLOCKED: {failed}")
        lines.append(
            "Action: Prefer calling `handoff_create` to publish a lossless <=150-line handoff brief "
            "instead of running lossy /compact."
        )
    elif decision.zone == Zone.BLOCKED:
        lines.append(
            f"{stop_prefix}Action (BLOCKED): Pause dependent mutations and verify live authoritative state first "
            "before taking further action."
        )
    elif decision.phase == Phase.WAIT_SAFE:
        lines.append(
            f"{stop_prefix}Action (WAIT_SAFE): Freeze Zone is active — do NOT cut mid-atom. "
            "Finish the current atomic step and record a safe checkpoint before handing off."
        )
    elif (
        decision.zone in (Zone.GREEN, Zone.UNKNOWN)
        and "NEW_FULL_COMPACT" in triggers
        and decision.action == Action.KEEP
    ):
        lines.append(
            f"{stop_prefix}Instruction: Answer the user's request normally, then add a brief 1-line note: "
            "1 full compaction was detected — please verify locked decisions, dead-end red lines, and the next step "
            "(once verified, run `handoff-mem status --verify-compact` to clear the unverified flag)."
        )
    elif decision.zone == Zone.YELLOW and decision.action != Action.HANDOFF:
        if event_low == "stop":
            lines.append(
                f"{stop_prefix}Share a single calm 1-line heads-up noting current capacity and remaining headroom "
                "(no need to switch windows yet)."
            )
        else:
            lines.append(
                "Instruction: Answer the user's current request normally first. At the end of your reply, "
                "add a single calm 1-line heads-up (no urgency) noting current capacity and remaining headroom."
            )
    else:
        # Only RED (non-WAIT_SAFE) or explicit Action.HANDOFF offers handoff_create + spawn!
        if event_low == "stop":
            lines.append(
                f"{stop_prefix}Share a brief 1-2 sentence handoff notice with the status bar above and ask whether to run "
                "`handoff_create` + `handoff-mem spawn` before opening a fresh window."
            )
        else:
            lines.append(
                "Instruction: Answer the user's current request normally first (never interrupt mid-task). "
                "At the end of your reply, add a brief 1-2 sentence notice showing the status bar above and ask "
                "whether to call `handoff_create` + `handoff-mem spawn` to open a clean takeover window."
            )
    return _truncate_text("\n".join(lines), max_chars)


def _format_alert_output(harness: str, event_low: str, message: str) -> Dict[str, Any]:
    if harness == "antigravity":
        if event_low in ("preinvocation", "postinvocation"):
            return {"injectSteps": [{"systemMessage": {"systemMessage": message}}]}
        return {}
    if harness == "claude-code":
        return {"systemMessage": message}
    if harness == "cursor":
        return {"followup_message": message}
    if harness == "codex":
        return {"systemMessage": message}
    return {"systemMessage": message}


def run_hook_event(
    harness: str,
    payload: Optional[Dict[str, Any]] = None,
    *,
    event: str = "auto",
    role: str = "auto",
    workspace: Optional[Union[str, Path]] = None,
    cooldown_sec: int = DEFAULT_HOOK_COOLDOWN_SEC,
    min_turn_delta: int = DEFAULT_HOOK_MIN_TURN_DELTA,
    max_chars: Optional[int] = None,
    no_cooldown: bool = False,
    home_dir: Optional[Union[str, Path]] = None,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Execute one cross-harness hook event in strict fail-open mode using event-driven SQLite dedup."""
    try:
        del cooldown_sec, min_turn_delta  # Deprecated v0.2 polling knobs superseded by v0.3 event state machine
        data = payload if isinstance(payload, dict) else {}
        norm_harness = _normalize_harness(harness)
        norm_event = _infer_event(event, data)
        event_low = norm_event.lower()
        if not event_low:
            return {}

        if _is_subagent_or_loop(norm_harness, data):
            return {}

        ws = _infer_workspace(workspace, data)
        budget = _default_max_chars(norm_harness, max_chars)

        if event_low == "sessionstart":
            sid_hint = str(
                data.get("conversationId")
                or data.get("conversation_id")
                or data.get("session_id")
                or data.get("sessionId")
                or data.get("thread_id")
                or data.get("threadId")
                or ""
            ).strip()
            return _handle_session_start(
                norm_harness,
                ws,
                budget,
                session_id=sid_hint,
                home_dir=home_dir,
            )

        if event_low not in ("preinvocation", "postinvocation", "stop", "precompact"):
            return {}

        # Antigravity rides on PreInvocation; Stop stays silent to avoid runaway continuation
        if norm_harness == "antigravity" and event_low == "stop":
            return {}

        env_force = os.environ.get("HANDOFF_MEM_HOOK_FORCE", "").strip().lower() in (
            "1",
            "true",
            "yes",
        )
        force = bool(no_cooldown or env_force)

        # Antigravity PreInvocation first-step filter: skip disk scan on tool-loop iterations (invocationNum > 1)
        if norm_harness == "antigravity" and event_low == "preinvocation" and not force:
            raw_inv = data.get("invocationNum")
            if raw_inv is None:
                raw_inv = data.get("invocation_num")
            if raw_inv is not None and not isinstance(raw_inv, bool):
                try:
                    if int(raw_inv) > 1:
                        return {}
                except (TypeError, ValueError):
                    pass

        ref_now = time.time() if now is None else float(now)
        scan = _scan_session_for_hook(norm_harness, data, now=ref_now, home_dir=home_dir)
        if scan is None:
            return {}

        call_overrides: Dict[str, Any] = {}
        if role and role.strip().lower() != "auto":
            call_overrides["role"] = role.strip()

        decision, notif, _ = evaluate_runtime_session(
            scan=scan,
            workspace=ws,
            home_dir=home_dir,
            harness=norm_harness,
            session_id=scan.session_id,
            call_overrides=call_overrides,
            commit_notification=True,
            force_notification=force,
            event_low=event_low,
            now=ref_now,
        )

        if notif is None or not notif.should_emit:
            return {}

        msg = _build_alert_message(
            decision=decision,
            notif=notif,
            scan=scan,
            event_low=event_low,
            max_chars=budget,
        )
        return _format_alert_output(norm_harness, event_low, msg)
    except Exception:
        return {}


def run_hook_from_stdin(
    harness: str,
    *,
    event: str = "auto",
    role: str = "auto",
    workspace: Optional[Union[str, Path]] = None,
    cooldown_sec: int = DEFAULT_HOOK_COOLDOWN_SEC,
    min_turn_delta: int = DEFAULT_HOOK_MIN_TURN_DELTA,
    max_chars: Optional[int] = None,
    no_cooldown: bool = False,
    home_dir: Optional[Union[str, Path]] = None,
) -> Tuple[int, Dict[str, Any]]:
    """Read JSON payload from stdin, run hook fail-open, and return (exit_code=0, output_dict)."""
    payload: Dict[str, Any] = {}
    try:
        if sys.stdin is not None and not sys.stdin.isatty():
            raw = sys.stdin.read()
            if raw and raw.strip():
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    payload = parsed
    except Exception:
        payload = {}

    out = run_hook_event(
        harness,
        payload,
        event=event,
        role=role,
        workspace=workspace,
        cooldown_sec=cooldown_sec,
        min_turn_delta=min_turn_delta,
        max_chars=max_chars,
        no_cooldown=no_cooldown,
        home_dir=home_dir,
    )
    return 0, out


def run_hook_self_test() -> Dict[str, Any]:
    """Run an isolated synthetic end-to-end v0.3.0 hook self-test for `handoff-mem doctor --test-hook`."""
    checks: Dict[str, bool] = {}
    details: Dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="handoff_mem_hook_test_") as tmp:
        root = Path(tmp)
        ws = root / "ws"
        ws.mkdir(parents=True)

        # 1. Antigravity 30 CHECKPOINT_ONLY + 289K/512K Neon (56.4%) -> GREEN & completely silent!
        agy_ok_dir = root / "brain" / "sess-neon-healthy"
        agy_ok_logs = agy_ok_dir / ".system_generated" / "logs"
        agy_ok_logs.mkdir(parents=True)
        ok_lines: List[str] = [
            json.dumps({"type": "CHECKPOINT", "created_at": f"2026-12-30T00:{i:02d}:00Z"})
            for i in range(30)
        ]
        ok_lines.append(
            json.dumps(
                {
                    "type": "PLANNER_RESPONSE",
                    "model": "gemini-4-neon-xhigh",
                    "input_tokens": 9_000,
                    "cache_read_tokens": 280_000,
                    "created_at": "2026-12-30T01:00:00Z",
                }
            )
        )
        with (agy_ok_logs / "transcript.jsonl").open("w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(ok_lines) + "\n")

        agy_green_out = run_hook_event(
            "antigravity",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "sess-neon-healthy",
                "rootConversationId": "sess-neon-healthy",
                "artifactDirectoryPath": str(agy_ok_dir),
                "workspacePaths": [str(ws)],
            },
            home_dir=root,
        )
        checks["antigravity_30_checkpoints_green_silent"] = agy_green_out == {}

        # 2. Antigravity Neon RED (460K / 512K = 89.8%) -> emits once, then sustained RED stays silent!
        agy_red_dir = root / "brain" / "sess-neon-red"
        agy_red_logs = agy_red_dir / ".system_generated" / "logs"
        agy_red_logs.mkdir(parents=True)
        red_lines = [
            json.dumps({"type": "USER_INPUT", "created_at": "2026-12-30T01:00:00Z"}),
            json.dumps(
                {
                    "type": "PLANNER_RESPONSE",
                    "model": "gemini-4-neon-xhigh",
                    "input_tokens": 10_000,
                    "cache_read_tokens": 450_000,
                    "created_at": "2026-12-30T01:00:10Z",
                }
            ),
        ]
        with (agy_red_logs / "transcript.jsonl").open("w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(red_lines) + "\n")

        agy_red_1 = run_hook_event(
            "antigravity",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "sess-neon-red",
                "rootConversationId": "sess-neon-red",
                "artifactDirectoryPath": str(agy_red_dir),
                "workspacePaths": [str(ws)],
            },
            home_dir=root,
        )
        agy_red_2 = run_hook_event(
            "antigravity",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "sess-neon-red",
                "rootConversationId": "sess-neon-red",
                "artifactDirectoryPath": str(agy_red_dir),
                "workspacePaths": [str(ws)],
            },
            home_dir=root,
        )
        agy_msg = ""
        try:
            agy_msg = agy_red_1["injectSteps"][0]["systemMessage"]["systemMessage"]
        except Exception:
            agy_msg = ""
        checks["antigravity_red_preinvocation"] = bool(agy_msg and "[RED]" in agy_msg)
        checks["antigravity_sustained_red_dedup_silent"] = agy_red_2 == {}
        details["antigravity_red_preview"] = agy_msg.splitlines()[0] if agy_msg else ""

        # 3. Antigravity subagent immunity -> {}
        agy_sub = run_hook_event(
            "antigravity",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "sub-child-1",
                "rootConversationId": "sess-neon-red",
                "artifactDirectoryPath": str(agy_red_dir),
                "workspacePaths": [str(ws)],
            },
            no_cooldown=True,
            home_dir=root,
        )
        checks["antigravity_subagent_silent"] = agy_sub == {}

        # 4. Claude Code RED session (360K / 400K = 90%) -> Stop emits systemMessage
        cc_jsonl = root / "cc_red.jsonl"
        cc_lines = [
            json.dumps({"type": "user", "message": {"role": "user", "content": "Continue"}}),
            json.dumps(
                {
                    "type": "assistant",
                    "timestamp": "2026-12-30T01:00:10Z",
                    "message": {
                        "role": "assistant",
                        "model": "claude-sonnet-4-5",
                        "usage": {
                            "input_tokens": 20_000,
                            "cache_creation_input_tokens": 20_000,
                            "cache_read_input_tokens": 320_000,
                        },
                        "content": [{"type": "text", "text": "Done"}],
                    },
                }
            ),
        ]
        with cc_jsonl.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(cc_lines) + "\n")

        cc_out = run_hook_event(
            "claude-code",
            {
                "hook_event_name": "Stop",
                "transcript_path": str(cc_jsonl),
                "cwd": str(ws),
                "stop_hook_active": False,
            },
            home_dir=root,
        )
        cc_msg = str(cc_out.get("systemMessage") or "")
        checks["claude_code_red_stop"] = bool(cc_msg and "[RED]" in cc_msg)
        details["claude_code_red_preview"] = cc_msg.splitlines()[0] if cc_msg else ""

        # 5. Claude Code stop_hook_active loop guard -> {}
        cc_loop = run_hook_event(
            "claude-code",
            {
                "hook_event_name": "Stop",
                "transcript_path": str(cc_jsonl),
                "cwd": str(ws),
                "stop_hook_active": True,
            },
            no_cooldown=True,
            home_dir=root,
        )
        checks["claude_code_loop_guard_silent"] = cc_loop == {}

    return {
        "passed": all(checks.values()),
        "checks": checks,
        "details": details,
    }

"""Cross-harness automatic session sentinel and SessionStart cold-memory wakeup hook engine.

All entry points are strictly fail-open: any error or malformed input yields `{}` with exit code 0
so the user's conversation is never interrupted or blocked.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from handoff_mem.adapters.antigravity import (
    DEFAULT_CONTEXT_LIMIT as ANTIGRAVITY_DEFAULT_CONTEXT_LIMIT,
    scan_antigravity_session,
)
from handoff_mem.adapters.base import SessionScanResult, infer_model_context_limit, safe_mtime
from handoff_mem.adapters.claude_code import (
    CLAUDE_DEFAULT_AUTO_COMPACT_LIMIT,
    CLAUDE_HOOK_STDOUT_SAFE_CHARS,
    scan_claude_session,
)
from handoff_mem.adapters.codex_cli import (
    CODEX_AUTO_COMPACT_TOKEN_LIMIT,
    default_codex_sessions_dir,
    scan_codex_session,
    scan_latest_codex_session,
)
from handoff_mem.cold_db import ColdDB
from handoff_mem.models import Action, PolicyDecision, Zone
from handoff_mem.policy import evaluate_session, resolve_role_name

DEFAULT_HOOK_COOLDOWN_SEC = 900
DEFAULT_HOOK_MIN_TURN_DELTA = 5
DEFAULT_ANTIGRAVITY_MAX_CHARS = 1_500
DEFAULT_OTHER_MAX_CHARS = 2_000
_MAX_STATE_ENTRIES = 64

_ZONE_RANK: Dict[str, int] = {
    Zone.GREEN.value: 0,
    Zone.UNKNOWN.value: 0,
    Zone.YELLOW.value: 1,
    Zone.BLOCKED.value: 2,
    Zone.RED.value: 3,
}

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


def _atomic_write_json(path: Path, data: Dict[str, Any]) -> None:
    """Atomically write JSON with UTF-8 LF encoding (tmp + fsync + os.replace)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(text)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(str(tmp_path), str(path))
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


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


def _infer_role(role: str, workspace: Path) -> str:
    if role and role.strip().lower() != "auto":
        try:
            return resolve_role_name(role)
        except ValueError:
            return "coding"
    cfg_path = workspace / ".handoff-mem" / "config.json"
    if cfg_path.exists():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(cfg, dict) and isinstance(cfg.get("default_role"), str):
                return resolve_role_name(cfg["default_role"])
        except Exception:
            pass
    return "coding"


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
) -> Dict[str, Any]:
    """Wake up active locked decisions & [DEAD_END] prohibitions without creating a DB if absent."""
    db_path = workspace / ".handoff-mem" / "memory.sqlite3"
    if not db_path.exists():
        return {}

    try:
        with ColdDB(db_path) as db:
            items = db.search(
                query="",
                kinds=["decision", "dead_end"],
                include_history=False,
                limit=5,
            )
    except Exception:
        return {}

    if not items:
        return {}

    header = "[handoff-mem] Active Cold Memory Wakeup (locked decisions & dead-end red lines):"
    footer = "Use `memory_detail` / `memory_search` to inspect full context on demand."
    lines: List[str] = [header]
    for it in items:
        snippet = " ".join(it.body.split())
        if len(snippet) > 140:
            snippet = snippet[:137] + "..."
        line = f"- #{it.id} [{it.kind}] {it.display_title}: {snippet}"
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
        # Standard layout: <brain>/<conv_id>/.system_generated/logs/transcript.jsonl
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
    """Locate and scan the active session transcript for the invoking harness."""
    model_hint = str(payload.get("modelName") or payload.get("model") or "").strip()

    if harness == "antigravity":
        conv_dir = _resolve_antigravity_conv_dir(payload)
        if conv_dir is None:
            return None
        ctx_limit = (
            infer_model_context_limit(model_hint, "antigravity", ANTIGRAVITY_DEFAULT_CONTEXT_LIMIT)
            if model_hint
            else None
        )
        return scan_antigravity_session(conv_dir, now=now, context_limit=ctx_limit)

    if harness == "claude-code":
        tp = payload.get("transcript_path") or payload.get("transcriptPath")
        if not isinstance(tp, str) or not tp.strip():
            return None
        tp_path = Path(tp).expanduser()
        if not tp_path.exists():
            return None
        ctx_limit = (
            infer_model_context_limit(model_hint, "claude-code", CLAUDE_DEFAULT_AUTO_COMPACT_LIMIT)
            if model_hint
            else None
        )
        return scan_claude_session(tp_path, now=now, context_limit=ctx_limit)

    if harness == "codex":
        ctx_limit = (
            infer_model_context_limit(model_hint, "codex", CODEX_AUTO_COMPACT_TOKEN_LIMIT)
            if model_hint
            else None
        )
        tp = payload.get("transcript_path") or payload.get("transcriptPath")
        if isinstance(tp, str) and tp.strip():
            tp_path = Path(tp).expanduser()
            if tp_path.exists():
                return scan_codex_session(tp_path, now=now, context_limit=ctx_limit)
            return None
        sessions_dir = default_codex_sessions_dir(home_dir)
        # Prefer matching the exact Codex rollout file by session_id / thread_id when available
        sess_hint = str(
            payload.get("session_id")
            or payload.get("sessionId")
            or payload.get("thread_id")
            or payload.get("threadId")
            or ""
        ).strip()
        if sess_hint and sessions_dir.exists():
            matched = [p for p in sessions_dir.rglob("*.jsonl") if sess_hint in p.name]
            if matched:
                matched.sort(key=safe_mtime, reverse=True)
                return scan_codex_session(matched[0], now=now, context_limit=ctx_limit)
        return scan_latest_codex_session(sessions_dir, now=now, context_limit=ctx_limit)

    if harness == "cursor":
        tp = payload.get("transcript_path") or payload.get("transcriptPath")
        if not isinstance(tp, str) or not tp.strip():
            return None
        tp_path = Path(tp).expanduser()
        if not tp_path.exists():
            return None
        ctx_limit = infer_model_context_limit(model_hint, "cursor", 200_000) if model_hint else 200_000
        if tp_path.is_dir():
            return scan_antigravity_session(tp_path, now=now, context_limit=ctx_limit)
        scan = scan_claude_session(tp_path, now=now, context_limit=ctx_limit)
        scan.harness = "cursor"
        return scan

    return None


def _hook_state_path(workspace: Path, home_dir: Optional[Union[str, Path]]) -> Path:
    ws_state_dir = workspace / ".handoff-mem"
    if ws_state_dir.exists() and ws_state_dir.is_dir():
        return ws_state_dir / "hook_state.json"
    base_home = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    return base_home / ".handoff-mem" / "hook_state.json"


def _load_hook_state(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _check_and_update_cooldown(
    *,
    state_path: Path,
    session_key: str,
    decision: PolicyDecision,
    scan: SessionScanResult,
    event_name: str,
    ref_now: float,
    cooldown_sec: int,
    min_turn_delta: int,
    force: bool,
) -> bool:
    """Return True if alert is allowed to emit (and persist state); False if suppressed by cooldown."""
    state = _load_hook_state(state_path)
    sessions = state.get("sessions")
    if not isinstance(sessions, dict):
        sessions = {}

    prev = sessions.get(session_key)
    if not force and isinstance(prev, dict):
        prev_zone = str(prev.get("zone", Zone.GREEN.value))
        cur_rank = _ZONE_RANK.get(decision.zone.value, 0)
        prev_rank = _ZONE_RANK.get(prev_zone, 0)
        upgraded_zone = cur_rank > prev_rank

        prev_compacts = int(prev.get("compact_count") or 0)
        compact_increased = scan.compact_count > prev_compacts

        elapsed = ref_now - float(prev.get("ts") or 0.0)
        turn_delta = abs(int(scan.estimated_turns) - int(prev.get("turns") or 0))

        if (
            not upgraded_zone
            and not compact_increased
            and elapsed < float(max(0, cooldown_sec))
            and turn_delta < max(0, min_turn_delta)
        ):
            return False

    sessions[session_key] = {
        "ts": round(ref_now, 2),
        "zone": decision.zone.value,
        "action": decision.action.value,
        "turns": int(scan.estimated_turns),
        "compact_count": int(scan.compact_count),
        "event": event_name,
    }
    # Bound state file growth to most recent _MAX_STATE_ENTRIES sessions
    if len(sessions) > _MAX_STATE_ENTRIES:
        ordered = sorted(
            sessions.items(),
            key=lambda kv: float(kv[1].get("ts") or 0.0) if isinstance(kv[1], dict) else 0.0,
            reverse=True,
        )
        sessions = dict(ordered[:_MAX_STATE_ENTRIES])

    try:
        _atomic_write_json(state_path, {"sessions": sessions})
    except Exception:
        # Never block alert or fail hook if state directory is read-only
        pass
    return True


def _build_alert_message(
    *,
    decision: PolicyDecision,
    scan: SessionScanResult,
    event_low: str,
    max_chars: int,
) -> str:
    """Build an event-tailored, concise reminder without inducing redundant re-answers on Stop."""
    tok_label = (
        f"{scan.estimated_context_tokens:,}/{scan.context_limit:,} ({scan.telemetry_confidence})"
    )
    top_reasons = "; ".join(decision.reasons[:2]) if decision.reasons else "Session health threshold crossed."

    lines = [
        f"[handoff-mem] {decision.status_line}",
        f"Telemetry: tokens={tok_label}, turns={scan.estimated_turns}, compacts={scan.compact_count}.",
        f"Reason: {top_reasons}",
    ]
    if event_low == "precompact":
        if not decision.compact_guard.allowed:
            failed = "; ".join(decision.compact_guard.failed_reasons[:3])
            lines.append(f"Compact Guard BLOCKED: {failed}")
        lines.append(
            "Action: Prefer calling `handoff_create` to publish a lossless <=150-line handoff brief "
            "instead of running lossy /compact."
        )
    elif event_low == "stop":
        lines.append(
            "Next step: This turn is already complete — do NOT re-answer the user's previous question. "
            "Share a brief 1-2 sentence handoff notice with the status bar above and ask whether to run "
            "`handoff_create` before opening a fresh window."
        )
    else:
        lines.append(
            "Instruction: Answer the user's current request normally first (never interrupt mid-task). "
            "At the end of your reply, add a brief 1-2 sentence gentle notice showing the status bar and reason above, "
            "and ask whether the user wants you to call `handoff_create` to generate a lossless <=150-line handoff brief "
            "before opening a fresh window."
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
    """Execute one cross-harness hook event in strict fail-open mode (never raises)."""
    try:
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
            return _handle_session_start(norm_harness, ws, budget)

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

        resolved_role = _infer_role(role, ws)
        metrics = scan.to_metrics(role=resolved_role)
        decision = evaluate_session(metrics)

        is_precompact_blocked = event_low == "precompact" and (not decision.compact_guard.allowed)
        should_alert = (
            decision.action == Action.HANDOFF
            or decision.zone == Zone.RED
            or is_precompact_blocked
        )
        if not should_alert:
            return {}

        state_path = _hook_state_path(ws, home_dir)
        session_key = f"{norm_harness}:{scan.session_id}"
        allowed = _check_and_update_cooldown(
            state_path=state_path,
            session_key=session_key,
            decision=decision,
            scan=scan,
            event_name=norm_event,
            ref_now=ref_now,
            cooldown_sec=cooldown_sec,
            min_turn_delta=min_turn_delta,
            force=force,
        )
        if not allowed:
            return {}

        msg = _build_alert_message(
            decision=decision,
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
    """Run an isolated synthetic end-to-end hook self-test for `handoff-mem doctor --test-hook`."""
    checks: Dict[str, bool] = {}
    details: Dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="handoff_mem_hook_test_") as tmp:
        root = Path(tmp)
        ws = root / "ws"
        ws.mkdir(parents=True)

        # 1. Antigravity RED session (30 CHECKPOINTs + 508K/1M exact tokens) -> PreInvocation emits injectSteps
        agy_dir = root / "brain" / "sess-red-agy"
        agy_logs = agy_dir / ".system_generated" / "logs"
        agy_logs.mkdir(parents=True)
        agy_lines: List[str] = []
        for i in range(30):
            agy_lines.append(
                json.dumps({"type": "CHECKPOINT", "created_at": f"2026-12-30T00:{i:02d}:00Z"})
            )
        agy_lines.append(json.dumps({"type": "USER_INPUT", "created_at": "2026-12-30T01:00:00Z"}))
        agy_lines.append(
            json.dumps(
                {
                    "type": "PLANNER_RESPONSE",
                    "model": "gemini-4-neon-xhigh",
                    "input_tokens": 8_000,
                    "cache_read_tokens": 500_000,
                    "output_tokens": 500,
                }
            )
        )
        with (agy_logs / "transcript.jsonl").open("w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(agy_lines) + "\n")

        agy_out = run_hook_event(
            "antigravity",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "sess-red-agy",
                "rootConversationId": "sess-red-agy",
                "artifactDirectoryPath": str(agy_dir),
                "workspacePaths": [str(ws)],
            },
            no_cooldown=True,
            home_dir=root,
        )
        agy_msg = ""
        try:
            agy_msg = agy_out["injectSteps"][0]["systemMessage"]["systemMessage"]
        except Exception:
            agy_msg = ""
        checks["antigravity_red_preinvocation"] = bool(agy_msg and "[RED]" in agy_msg)
        details["antigravity_red_preview"] = agy_msg.splitlines()[0] if agy_msg else ""

        # 2. Antigravity subagent immunity -> {}
        agy_sub = run_hook_event(
            "antigravity",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "sub-child-1",
                "rootConversationId": "sess-red-agy",
                "artifactDirectoryPath": str(agy_dir),
                "workspacePaths": [str(ws)],
            },
            no_cooldown=True,
            home_dir=root,
        )
        checks["antigravity_subagent_silent"] = agy_sub == {}

        # 3. Claude Code RED session (2 compact boundaries + exact usage) -> Stop emits systemMessage
        cc_jsonl = root / "cc_red.jsonl"
        cc_lines = [
            json.dumps({"type": "system", "subtype": "compact_boundary"}),
            json.dumps({"type": "system", "subtype": "compact_boundary"}),
            json.dumps({"type": "user", "message": {"role": "user", "content": "Continue"}}),
            json.dumps(
                {
                    "type": "assistant",
                    "message": {
                        "role": "assistant",
                        "model": "claude-sonnet-4-5",
                        "usage": {
                            "input_tokens": 5_000,
                            "cache_creation_input_tokens": 15_000,
                            "cache_read_input_tokens": 220_000,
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
            no_cooldown=True,
            home_dir=root,
        )
        cc_msg = str(cc_out.get("systemMessage") or "")
        checks["claude_code_red_stop"] = bool(cc_msg and "[RED]" in cc_msg)
        details["claude_code_red_preview"] = cc_msg.splitlines()[0] if cc_msg else ""

        # 4. Claude Code stop_hook_active loop guard -> {}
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

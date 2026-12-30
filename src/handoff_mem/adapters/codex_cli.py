"""Native adapter for Codex CLI (~/.codex/sessions/ and 272K auto-compact tier alignment)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from handoff_mem.adapters.base import (
    SessionScanResult,
    compute_idle_sec,
    format_hook_command,
    safe_mtime,
)

CODEX_AUTO_COMPACT_TOKEN_LIMIT = 272_000
CODEX_COMPACT_EVENT_TYPES = frozenset({"compact", "auto_compact", "context_compacted", "compact_boundary"})


def default_codex_sessions_dir(home_dir: Optional[Union[str, Path]] = None) -> Path:
    base = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    return base / ".codex" / "sessions"


def _extract_codex_usage_tokens(usage_obj: Any) -> Optional[int]:
    """Extract single-request context input tokens from a Codex usage dict without double-counting cached tokens."""
    if not isinstance(usage_obj, dict):
        return None
    try:
        inp = int(usage_obj.get("input_tokens") or 0)
        cached = int(usage_obj.get("cached_input_tokens") or 0)
        cache_write = int(usage_obj.get("cache_write_input_tokens") or 0)
    except (TypeError, ValueError):
        return None
    # OpenAI Responses API input_tokens already includes cached_input_tokens
    if inp > 0:
        return inp
    fallback_in = cached + cache_write
    return fallback_in if fallback_in > 0 else None


def scan_codex_session(
    jsonl_path: Union[str, Path],
    *,
    now: Optional[float] = None,
    context_limit: Optional[int] = None,
) -> SessionScanResult:
    """Scan a Codex CLI session JSONL file for exact token_usage_record/event_msg telemetry and 272K tier alignment."""
    path = Path(jsonl_path).expanduser()
    if not path.exists():
        raise FileNotFoundError(f"Codex session transcript not found: {path}")

    st = path.stat()
    size = int(st.st_size)
    resolved_limit = int(context_limit) if context_limit is not None else CODEX_AUTO_COMPACT_TOKEN_LIMIT

    response_turns = 0
    response_user_turns = 0
    event_turns = 0
    event_user_turns = 0
    compact_count = 0
    image_count = 0
    exact_tokens: Optional[int] = None
    model_name = ""

    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue

            rtype = str(obj.get("type", "")).lower()
            payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}

            if rtype == "turn_context":
                mdl = payload.get("model")
                if isinstance(mdl, str) and mdl.strip():
                    model_name = mdl.strip()
                continue

            if rtype == "token_usage_record":
                tok = _extract_codex_usage_tokens(payload.get("usage"))
                if tok is None:
                    tok = _extract_codex_usage_tokens(payload.get("turn_token_usage"))
                if tok is not None:
                    exact_tokens = tok
                continue

            if rtype == "event_msg":
                ptype = str(payload.get("type", "")).strip().lower()
                if ptype in CODEX_COMPACT_EVENT_TYPES:
                    compact_count += 1
                info = payload.get("info")
                if isinstance(info, dict):
                    tok = _extract_codex_usage_tokens(info.get("last_token_usage"))
                    if tok is not None:
                        exact_tokens = tok
                role = str(payload.get("role", "")).lower()
                if role == "user" or ptype == "user_message":
                    event_user_turns += 1
                    event_turns += 1
                elif role == "assistant" or ptype == "agent_message":
                    event_turns += 1
            elif rtype == "response_item":
                role = str(payload.get("role", "")).lower()
                if role == "user":
                    response_user_turns += 1
                    response_turns += 1
                elif role == "assistant":
                    response_turns += 1

            if rtype in ("response_item", "event_msg"):
                content = payload.get("content")
                if isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict) and "image" in str(block.get("type", "")).lower():
                            image_count += 1

    # Avoid double-counting turns when Codex logs both response_item(role=user) and event_msg(user_message)
    turns = response_turns if response_turns > 0 else event_turns
    total_user_turns = response_user_turns if response_user_turns > 0 else event_user_turns

    idle_sec = compute_idle_sec(st.st_mtime, now=now)
    if exact_tokens is not None:
        est_tokens = exact_tokens
        telemetry_confidence = "exact"
    else:
        est_tokens = (size // 4) + image_count * 1_600
        telemetry_confidence = "estimated"

    notes = [
        f"Aligned with Codex CLI 272K tier limit (model_auto_compact_token_limit = {resolved_limit}).",
    ]
    if telemetry_confidence == "exact":
        notes.append(
            f"Exact token telemetry from Codex usage record ({est_tokens:,} / {resolved_limit:,}"
            + (f", model={model_name}" if model_name else "")
            + ")."
        )
    if compact_count > 0:
        notes.append(f"Detected {compact_count} Codex compact event(s).")

    return SessionScanResult(
        harness="codex",
        session_id=path.stem,
        path=str(path),
        total_bytes=size,
        transcript_bytes=size,
        image_count=image_count,
        image_bytes=image_count * 256 * 1024,
        video_count=0,
        video_bytes=0,
        audio_count=0,
        audio_bytes=0,
        estimated_turns=turns,
        estimated_context_tokens=est_tokens,
        context_limit=resolved_limit,
        idle_sec=round(idle_sec, 2),
        last_modified_epoch=st.st_mtime,
        notes=notes,
        compact_count=compact_count,
        total_user_turns=total_user_turns,
        model_name=model_name,
        telemetry_confidence=telemetry_confidence,
    )


def scan_latest_codex_session(
    sessions_dir: Optional[Union[str, Path]] = None,
    *,
    now: Optional[float] = None,
    context_limit: Optional[int] = None,
) -> Optional[SessionScanResult]:
    """Locate and scan the latest Codex CLI session JSONL under ~/.codex/sessions/."""
    root = Path(sessions_dir).expanduser() if sessions_dir else default_codex_sessions_dir()
    if not root.exists():
        return None
    files = list(root.rglob("*.jsonl"))
    if not files:
        return None
    files.sort(key=safe_mtime, reverse=True)
    return scan_codex_session(files[0], now=now, context_limit=context_limit)


def generate_codex_config_toml(
    *,
    token_limit: int = CODEX_AUTO_COMPACT_TOKEN_LIMIT,
    mcp_command: str = "handoff-mem-mcp",
    db_path: Optional[str] = None,
    workspace: Optional[str] = None,
) -> str:
    """Generate .codex/config.toml snippet protecting the 272K context tier."""
    args: List[str] = []
    if workspace:
        args.extend(["--workspace", str(workspace)])
    if db_path:
        args.extend(["--db", str(db_path)])
    args_list = "[" + ", ".join(json.dumps(a) for a in args) + "]"
    return "\n".join(
        [
            "# handoff-mem: Codex CLI 272K tier protection & MCP server",
            f"model_auto_compact_token_limit = {int(token_limit)}",
            "",
            "[mcp_servers.handoff_mem]",
            f"command = {json.dumps(str(mcp_command))}",
            f"args = {args_list}",
            "",
        ]
    )


def generate_codex_hooks_config(
    *,
    cli_command: str = "handoff-mem",
    role: str = "auto",
    workspace: Optional[str] = None,
) -> Dict[str, Any]:
    """Generate ~/.codex/hooks.json snippet without disturbing user's notify settings."""
    ws_args = ["--workspace", str(workspace)] if workspace else []
    start_cmd = format_hook_command(
        cli_command,
        ["hook", "--harness", "codex", "--event", "SessionStart", "--role", role] + ws_args,
    )
    stop_cmd = format_hook_command(
        cli_command,
        ["hook", "--harness", "codex", "--event", "Stop", "--role", role] + ws_args,
    )
    return {
        "hooks": {
            "SessionStart": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": start_cmd,
                        }
                    ]
                }
            ],
            "Stop": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": stop_cmd,
                        }
                    ]
                }
            ],
        }
    }

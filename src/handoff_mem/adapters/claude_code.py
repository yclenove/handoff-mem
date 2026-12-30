"""Native adapter for Claude Code (~/.claude/projects/, Hooks, and 400K/1M auto-compact alignment)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from handoff_mem.adapters.base import (
    SessionScanResult,
    compute_idle_sec,
    format_hook_command,
    infer_model_context_limit,
    safe_mtime,
)

CLAUDE_DEFAULT_AUTO_COMPACT_LIMIT = 400_000
CLAUDE_HOOK_STDOUT_SAFE_CHARS = 9_000  # Stay safely under Claude Code's 10,000-char stdout cap
CLAUDE_MCP_ADD_COMMAND = "claude mcp add handoff-mem -- handoff-mem-mcp"
CLAUDE_COMPACT_SUBTYPES = frozenset(
    {"compact_boundary", "microcompact_boundary", "compact", "auto_compact"}
)


def default_claude_projects_dir(home_dir: Optional[Union[str, Path]] = None) -> Path:
    base = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    return base / ".claude" / "projects"


def scan_claude_session(
    jsonl_path: Union[str, Path],
    *,
    now: Optional[float] = None,
    context_limit: Optional[int] = None,
) -> SessionScanResult:
    """Scan a Claude Code session JSONL file for exact usage tokens, compacts, active media, and idle_sec."""
    path = Path(jsonl_path).expanduser()
    if not path.exists():
        raise FileNotFoundError(f"Claude Code transcript not found: {path}")

    st = path.stat()
    size = int(st.st_size)

    active_turns = 0
    total_user_turns = 0
    compact_count = 0
    active_image_count = 0
    active_image_bytes = 0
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
            if rtype == "system":
                subtype = str(obj.get("subtype", "")).strip().lower()
                if subtype in CLAUDE_COMPACT_SUBTYPES:
                    compact_count += 1
                    active_turns = 0
                    active_image_count = 0
                    active_image_bytes = 0
                continue

            msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
            is_synthetic = False
            if rtype == "assistant":
                mdl = msg.get("model")
                is_synthetic = isinstance(mdl, str) and mdl.strip().lower() == "<synthetic>"
                if isinstance(mdl, str) and mdl.strip() and not is_synthetic:
                    model_name = mdl.strip()
                usage = msg.get("usage")
                if isinstance(usage, dict) and not is_synthetic:
                    try:
                        inp = int(usage.get("input_tokens") or 0)
                        cc_create = int(usage.get("cache_creation_input_tokens") or 0)
                        cc_read = int(usage.get("cache_read_input_tokens") or 0)
                        total_in = inp + cc_create + cc_read
                        if total_in > 0:
                            exact_tokens = total_in
                    except (TypeError, ValueError):
                        pass

            if rtype == "user":
                total_user_turns += 1
                active_turns += 1
            elif rtype == "assistant" and not is_synthetic:
                active_turns += 1

            if rtype == "user" or (rtype == "assistant" and not is_synthetic):
                content = msg.get("content")
                if isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict) and block.get("type") == "image":
                            active_image_count += 1
                            src = block.get("source") if isinstance(block.get("source"), dict) else {}
                            data_str = str(src.get("data", ""))
                            active_image_bytes += (len(data_str) * 3) // 4 if data_str else 256 * 1024

    resolved_limit = (
        int(context_limit)
        if context_limit is not None
        else infer_model_context_limit(
            model_name, "claude-code", default=CLAUDE_DEFAULT_AUTO_COMPACT_LIMIT
        )
    )

    idle_sec = compute_idle_sec(st.st_mtime, now=now)
    if exact_tokens is not None:
        est_tokens = exact_tokens
        telemetry_confidence = "exact"
    else:
        est_tokens = max(0, (size - active_image_bytes) // 4) + active_image_count * 1_600
        telemetry_confidence = "estimated"

    notes = [
        f"Aligned with Claude Code auto-compact limit ({resolved_limit:,} tokens).",
        f"Hook stdout budget capped at {CLAUDE_HOOK_STDOUT_SAFE_CHARS} chars to avoid 10K truncation.",
    ]
    if telemetry_confidence == "exact":
        notes.append(
            f"Exact token telemetry from assistant message.usage ({est_tokens:,} / {resolved_limit:,}"
            + (f", model={model_name}" if model_name else "")
            + ")."
        )
    if compact_count > 0:
        notes.append(f"Detected {compact_count} compact boundary event(s).")

    return SessionScanResult(
        harness="claude-code",
        session_id=path.stem,
        path=str(path),
        total_bytes=size,
        transcript_bytes=size,
        image_count=active_image_count,
        image_bytes=active_image_bytes,
        video_count=0,
        video_bytes=0,
        audio_count=0,
        audio_bytes=0,
        estimated_turns=active_turns,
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


def scan_latest_claude_session(
    projects_dir: Optional[Union[str, Path]] = None,
    *,
    now: Optional[float] = None,
    context_limit: Optional[int] = None,
) -> Optional[SessionScanResult]:
    """Locate and scan the latest Claude Code JSONL under ~/.claude/projects/."""
    root = Path(projects_dir).expanduser() if projects_dir else default_claude_projects_dir()
    if not root.exists():
        return None
    files = list(root.rglob("*.jsonl"))
    if not files:
        return None
    files.sort(key=safe_mtime, reverse=True)
    return scan_claude_session(files[0], now=now, context_limit=context_limit)


def generate_claude_mcp_config(
    db_path: Optional[str] = None,
    *,
    mcp_command: str = "handoff-mem-mcp",
    workspace: Optional[str] = None,
) -> Dict[str, Any]:
    """Generate project-level .mcp.json entry for Claude Code (separate from ~/.claude/settings.json)."""
    args: List[str] = []
    if workspace:
        args.extend(["--workspace", str(workspace)])
    if db_path:
        args.extend(["--db", str(db_path)])
    return {
        "mcpServers": {
            "handoff-mem": {
                "command": mcp_command,
                "args": args,
            }
        }
    }


def generate_claude_hooks_config(
    *,
    cli_command: str = "handoff-mem",
    role: str = "auto",
    workspace: Optional[str] = None,
    max_chars: int = CLAUDE_HOOK_STDOUT_SAFE_CHARS,
) -> Dict[str, Any]:
    """Generate hooks-only PreCompact, Stop, and SessionStart snippet for ~/.claude/settings.json.

    Keeps mcpServers out of settings.json (use .mcp.json or `claude mcp add`),
    delegates live telemetry & cooldown filtering to `handoff-mem hook`,
    and never writes CLAUDE.md into project subdirs.
    """
    ws_args = ["--workspace", str(workspace)] if workspace else []
    pre_compact_cmd = format_hook_command(
        cli_command,
        ["hook", "--harness", "claude-code", "--event", "PreCompact", "--role", role] + ws_args,
    )
    stop_cmd = format_hook_command(
        cli_command,
        ["hook", "--harness", "claude-code", "--event", "Stop", "--role", role] + ws_args,
    )
    session_start_cmd = format_hook_command(
        cli_command,
        [
            "hook",
            "--harness",
            "claude-code",
            "--event",
            "SessionStart",
            "--role",
            role,
            "--max-chars",
            str(max_chars),
        ]
        + ws_args,
    )
    return {
        "hooks": {
            "PreCompact": [
                {
                    "matcher": "auto",
                    "hooks": [
                        {
                            "type": "command",
                            "command": pre_compact_cmd,
                        }
                    ],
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
            "SessionStart": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": session_start_cmd,
                        }
                    ]
                }
            ],
        }
    }

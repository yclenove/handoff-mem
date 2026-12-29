"""Native adapter for Claude Code (~/.claude/projects/, Hooks, and 400K auto-compact alignment)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from handoff_mem.adapters.base import SessionScanResult, compute_idle_sec

CLAUDE_DEFAULT_AUTO_COMPACT_LIMIT = 400_000
CLAUDE_HOOK_STDOUT_SAFE_CHARS = 9_000  # Stay safely under Claude Code's 10,000-char stdout cap
CLAUDE_MCP_ADD_COMMAND = "claude mcp add handoff-mem -- handoff-mem-mcp"


def default_claude_projects_dir() -> Path:
    return Path.home() / ".claude" / "projects"


def scan_claude_session(
    jsonl_path: Union[str, Path],
    *,
    now: Optional[float] = None,
    context_limit: int = CLAUDE_DEFAULT_AUTO_COMPACT_LIMIT,
) -> SessionScanResult:
    """Scan a Claude Code session JSONL file for turns, media markers, size, and idle_sec."""
    path = Path(jsonl_path).expanduser()
    if not path.exists():
        raise FileNotFoundError(f"Claude Code transcript not found: {path}")

    st = path.stat()
    size = int(st.st_size)
    turns = 0
    image_count = 0
    image_bytes = 0

    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            rtype = str(obj.get("type", "")).lower()
            if rtype in ("user", "assistant"):
                turns += 1
            msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
            content = msg.get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "image":
                        image_count += 1
                        src = block.get("source") if isinstance(block.get("source"), dict) else {}
                        data_str = str(src.get("data", ""))
                        image_bytes += (len(data_str) * 3) // 4 if data_str else 256 * 1024

    idle_sec = compute_idle_sec(st.st_mtime, now=now)
    est_tokens = max(0, (size - image_bytes) // 4) + image_count * 1_600
    notes = [
        f"Aligned with Claude Code default auto-compact limit ({context_limit:,} tokens).",
        f"Hook stdout budget capped at {CLAUDE_HOOK_STDOUT_SAFE_CHARS} chars to avoid 10K truncation.",
    ]

    return SessionScanResult(
        harness="claude-code",
        session_id=path.stem,
        path=str(path),
        total_bytes=size,
        transcript_bytes=size,
        image_count=image_count,
        image_bytes=image_bytes,
        video_count=0,
        video_bytes=0,
        audio_count=0,
        audio_bytes=0,
        estimated_turns=turns,
        estimated_context_tokens=est_tokens,
        context_limit=context_limit,
        idle_sec=round(idle_sec, 2),
        last_modified_epoch=st.st_mtime,
        notes=notes,
    )


def scan_latest_claude_session(
    projects_dir: Optional[Union[str, Path]] = None,
    *,
    now: Optional[float] = None,
) -> Optional[SessionScanResult]:
    """Locate and scan the latest Claude Code JSONL under ~/.claude/projects/."""
    root = Path(projects_dir).expanduser() if projects_dir else default_claude_projects_dir()
    if not root.exists():
        return None
    files = list(root.rglob("*.jsonl"))
    if not files:
        return None
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return scan_claude_session(files[0], now=now)


def generate_claude_mcp_config(db_path: Optional[str] = None) -> Dict[str, Any]:
    """Generate project-level .mcp.json entry for Claude Code (separate from ~/.claude/settings.json)."""
    args: List[str] = []
    if db_path:
        args.extend(["--db", str(db_path)])
    return {
        "mcpServers": {
            "handoff-mem": {
                "command": "handoff-mem-mcp",
                "args": args,
            }
        }
    }


def generate_claude_hooks_config(
    *,
    role: str = "coding",
    max_chars: int = CLAUDE_HOOK_STDOUT_SAFE_CHARS,
) -> Dict[str, Any]:
    """Generate hooks-only PreCompact, Stop, and SessionStart snippet for ~/.claude/settings.json.

    Keeps mcpServers out of settings.json (use .mcp.json or `claude mcp add`),
    passes --auto-scan for live telemetry, and never writes CLAUDE.md into project subdirs.
    """
    return {
        "hooks": {
            "PreCompact": [
                {
                    "matcher": "auto",
                    "hooks": [
                        {
                            "type": "command",
                            "command": f"handoff-mem status --harness claude-code --role {role} --auto-scan --compact-guard",
                        }
                    ],
                }
            ],
            "Stop": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": f"handoff-mem status --harness claude-code --role {role} --auto-scan --status-line",
                        }
                    ]
                }
            ],
            "SessionStart": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": f"handoff-mem search --limit 5 --max-chars {max_chars}",
                        }
                    ]
                }
            ],
        }
    }

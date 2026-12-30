"""Adapters for Cursor (.cursor/rules/handoff-mem.mdc, mcp.json, hooks.json), Cline, OpenCode, and clipboard handoff."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from handoff_mem.adapters.base import format_hook_command


def generate_cursor_rule_mdc() -> str:
    """Generate .cursor/rules/handoff-mem.mdc without injecting CLAUDE.md into subdirectories."""
    return """---
description: Honest capacity-aware session governance, state-machine cold memory, and verified handoffs
globs:
alwaysApply: true
---

# handoff-mem Session Governance (v0.3.0)

- Treat the active chat window as temporary working RAM, not long-term memory.
- Evaluate real effective window utilization (70% YELLOW / 85% RED / 95% Critical with 5% hysteresis), Freeze Zone protection, measured media payload, and honest cache evidence rather than fixed turn counts.
- Never interrupt an active Freeze Zone (mid-refactor / unconfirmed external ops); reach a recoverable checkpoint first.
- For moderate local drift (looping edits or dead-end relapse), apply a compact 5-line `RESTORE` anchor card before switching windows; hand off cleanly if drift escalates.
- Pack multi-image screenshots into a single contact sheet via `handoff-mem slim` before attaching.
- Use the 6 `handoff-mem` MCP tools (`session_status`, `memory_search`, `memory_detail`, `memory_record`, `receipt_search`, `handoff_create`) instead of pasting raw logs.
- Tune presets or silence a session via `handoff-mem config preset <strict|balanced|relaxed|silent>`, `handoff-mem config snooze 2h`, or `handoff-mem config mute on`.
- Never revive `[DEAD_END / 禁区]` approaches or `superseded` decisions.
"""


def generate_cursor_mcp_config(
    *,
    mcp_command: str = "handoff-mem-mcp",
    db_path: Optional[str] = None,
    workspace: Optional[str] = None,
) -> Dict[str, Any]:
    """Generate .cursor/mcp.json server entry for Cursor."""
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


def generate_cursor_hooks_config(
    *,
    cli_command: str = "handoff-mem",
    role: str = "auto",
    workspace: Optional[str] = None,
) -> Dict[str, Any]:
    """Generate official Cursor .cursor/hooks.json config (`version: 1`, `hooks.stop`)."""
    ws_args = ["--workspace", str(workspace)] if workspace else []
    stop_cmd = format_hook_command(
        cli_command,
        ["hook", "--harness", "cursor", "--event", "stop", "--role", role] + ws_args,
    )
    return {
        "version": 1,
        "hooks": {
            "stop": [
                {
                    "command": stop_cmd,
                }
            ]
        },
    }


def generate_cline_rule_markdown() -> str:
    """Generate Cline / OpenCode rule prompt snippet."""
    return """# handoff-mem Governance Rules (Cline / OpenCode)

1. Check `session_status` before risky long tasks or when approaching 70%/85% working window capacity.
2. Query `memory_search` (L1 index) then `memory_detail` (L2) on demand — never dump full history.
3. Verify quotes or past commands via `receipt_search` (`@receipt:...`) rather than guessing.
4. Record decisions and rejected dead ends via `memory_record` (use `supersedes_id` when replacing old decisions).
5. Before opening a new Task/window, run `handoff_create` to emit a <=150-line G1-G5 verified brief and paste its single-line pointer seed.
"""


def generate_opencode_config(
    db_path: Optional[str] = None,
    *,
    mcp_command: str = "handoff-mem-mcp",
    workspace: Optional[str] = None,
) -> Dict[str, Any]:
    """Generate OpenCode MCP server configuration snippet."""
    cmd = [mcp_command]
    if workspace:
        cmd.extend(["--workspace", str(workspace)])
    if db_path:
        cmd.extend(["--db", str(db_path)])
    return {
        "mcp": {
            "handoff-mem": {
                "type": "local",
                "command": cmd,
                "enabled": True,
            }
        }
    }


def build_clipboard_takeover(
    *,
    snapshot_path: Union[str, Path],
    snapshot_sha256: str,
    task_id: str,
    role: str,
    next_step: str,
) -> str:
    """Build clean copy-paste takeover text for Cursor / Cline / OpenCode new windows."""
    return "\n".join(
        [
            f"Resume task `{task_id}` (role: `{role}`) from verified handoff snapshot:",
            f"- Hot Handoff: `{snapshot_path}` (sha256: `{snapshot_sha256[:12]}`)",
            "- Verify current repo/live state before mutating files or services.",
            "- Honor all Locked Decisions & `[DEAD_END]` prohibitions.",
            f"- Execute ONLY Next Step: {next_step}",
        ]
    )

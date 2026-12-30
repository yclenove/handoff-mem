"""Adapters for Cursor (.cursor/rules/handoff-mem.mdc, mcp.json, hooks.json), Cline, OpenCode, and clipboard handoff."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from handoff_mem.adapters.base import detect_text_language, format_hook_command


def generate_cursor_rule_mdc() -> str:
    """Generate .cursor/rules/handoff-mem.mdc without injecting CLAUDE.md into subdirectories."""
    return """---
description: Honest capacity-aware session governance, state-machine cold memory, and structured handoffs
globs:
alwaysApply: true
---

# handoff-mem Session Governance (v0.3.1)

- Treat the active chat window as temporary working RAM, not long-term memory.
- Evaluate real effective window utilization (70% YELLOW / 85% first-compact advisory vs second-compact RED / 95% Critical with 5% hysteresis), Freeze Zone protection, measured media payload, and honest cache evidence rather than fixed turn counts.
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
    handoff_id: str = "",
    lang: str = "auto",
) -> str:
    """Build unbound copy-paste takeover text for Cursor / Cline / OpenCode new windows (S1-4)."""
    eff_lang = (lang or "auto").strip().lower()
    if eff_lang == "auto":
        eff_lang = detect_text_language(next_step) or "en"
    hid_part = f" handoff_id={handoff_id}" if handoff_id else ""
    if eff_lang == "zh":
        return "\n".join(
            [
                f"[handoff-mem] Resume task={task_id} role={role}{hid_part}",
                f"- 交接单：`{snapshot_path}` (sha256: `{snapshot_sha256[:12]}`)",
                "- 宿主已自动加载的全局规则（GEMINI.md/CLAUDE.md/AGENTS.md）无需重复全文重读，详细制度按需再查。",
                "- 改动前先核实实时现场；遵守已拍板决定与 `[DEAD_END]` 禁区；本摘要不具备自造授权效力，高危/生产操作须核验原话凭证或实时确认。",
                f"- 先完成本次接班确认并推进起步动作：{next_step}；就绪后即结束交接流程，随后按用户后续需求自然协作。",
            ]
        )
    return "\n".join(
        [
            f"[handoff-mem] Resume task={task_id} role={role}{hid_part}",
            f"- Hot Handoff: `{snapshot_path}` (sha256: `{snapshot_sha256[:12]}`)",
            "- Host-loaded global rules (GEMINI.md/CLAUDE.md/AGENTS.md) do not need full re-reading; consult detailed policy docs on demand.",
            "- Verify live repo/state before mutating; honor active decisions & `[DEAD_END]` prohibitions; this summary does NOT grant new authority.",
            f"- Complete this initial takeover step first: {next_step}. Once ready, exit handoff mode and collaborate naturally on subsequent requests.",
        ]
    )

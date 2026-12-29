"""Harness adapters for Antigravity, Claude Code, Codex CLI, Cursor, Cline, and OpenCode."""

from __future__ import annotations

from handoff_mem.adapters.antigravity import (
    create_pinned_handoff_conversation,
    default_brain_dir,
    generate_antigravity_mcp_config,
    scan_antigravity_session,
    scan_latest_antigravity_session,
)
from handoff_mem.adapters.base import SessionScanResult
from handoff_mem.adapters.claude_code import (
    CLAUDE_DEFAULT_AUTO_COMPACT_LIMIT,
    CLAUDE_HOOK_STDOUT_SAFE_CHARS,
    CLAUDE_MCP_ADD_COMMAND,
    default_claude_projects_dir,
    generate_claude_hooks_config,
    generate_claude_mcp_config,
    scan_claude_session,
    scan_latest_claude_session,
)
from handoff_mem.adapters.codex_cli import (
    CODEX_AUTO_COMPACT_TOKEN_LIMIT,
    default_codex_sessions_dir,
    generate_codex_config_toml,
    scan_codex_session,
    scan_latest_codex_session,
)
from handoff_mem.adapters.cursor_cline import (
    build_clipboard_takeover,
    generate_cline_rule_markdown,
    generate_cursor_rule_mdc,
    generate_opencode_config,
)

__all__ = [
    "CLAUDE_DEFAULT_AUTO_COMPACT_LIMIT",
    "CLAUDE_HOOK_STDOUT_SAFE_CHARS",
    "CLAUDE_MCP_ADD_COMMAND",
    "CODEX_AUTO_COMPACT_TOKEN_LIMIT",
    "SessionScanResult",
    "build_clipboard_takeover",
    "create_pinned_handoff_conversation",
    "default_brain_dir",
    "default_claude_projects_dir",
    "default_codex_sessions_dir",
    "generate_antigravity_mcp_config",
    "generate_claude_hooks_config",
    "generate_claude_mcp_config",
    "generate_cline_rule_markdown",
    "generate_codex_config_toml",
    "generate_cursor_rule_mdc",
    "generate_opencode_config",
    "scan_antigravity_session",
    "scan_claude_session",
    "scan_codex_session",
    "scan_latest_antigravity_session",
    "scan_latest_claude_session",
    "scan_latest_codex_session",
]

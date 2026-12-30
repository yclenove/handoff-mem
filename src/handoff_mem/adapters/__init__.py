"""Harness adapters for Antigravity, Claude Code, Codex CLI, Cursor, Cline, and OpenCode."""

from __future__ import annotations

from handoff_mem.adapters.antigravity import (
    DEFAULT_CONTEXT_LIMIT as ANTIGRAVITY_DEFAULT_CONTEXT_LIMIT,
    create_pinned_handoff_conversation,
    default_antigravity_config_dir,
    default_brain_dir,
    generate_antigravity_hooks_config,
    generate_antigravity_mcp_config,
    get_conversation,
    scan_antigravity_session,
    scan_latest_antigravity_session,
)
from handoff_mem.adapters.base import (
    SessionScanResult,
    format_hook_command,
    infer_model_context_limit,
    parse_iso_epoch,
)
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
    find_codex_session_by_id,
    generate_codex_config_toml,
    generate_codex_hooks_config,
    scan_codex_session,
    scan_latest_codex_session,
)
from handoff_mem.adapters.cursor_cline import (
    build_clipboard_takeover,
    generate_cline_rule_markdown,
    generate_cursor_hooks_config,
    generate_cursor_mcp_config,
    generate_cursor_rule_mdc,
    generate_opencode_config,
)

__all__ = [
    "ANTIGRAVITY_DEFAULT_CONTEXT_LIMIT",
    "CLAUDE_DEFAULT_AUTO_COMPACT_LIMIT",
    "CLAUDE_HOOK_STDOUT_SAFE_CHARS",
    "CLAUDE_MCP_ADD_COMMAND",
    "CODEX_AUTO_COMPACT_TOKEN_LIMIT",
    "SessionScanResult",
    "build_clipboard_takeover",
    "create_pinned_handoff_conversation",
    "default_antigravity_config_dir",
    "default_brain_dir",
    "default_claude_projects_dir",
    "default_codex_sessions_dir",
    "find_codex_session_by_id",
    "format_hook_command",
    "generate_antigravity_hooks_config",
    "generate_antigravity_mcp_config",
    "generate_claude_hooks_config",
    "generate_claude_mcp_config",
    "generate_cline_rule_markdown",
    "generate_codex_config_toml",
    "generate_codex_hooks_config",
    "generate_cursor_hooks_config",
    "generate_cursor_mcp_config",
    "generate_cursor_rule_mdc",
    "generate_opencode_config",
    "get_conversation",
    "infer_model_context_limit",
    "parse_iso_epoch",
    "scan_antigravity_session",
    "scan_claude_session",
    "scan_codex_session",
    "scan_latest_antigravity_session",
    "scan_latest_claude_session",
    "scan_latest_codex_session",
]

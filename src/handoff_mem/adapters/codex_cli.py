"""Native adapter for Codex CLI (~/.codex/sessions/ and 272K auto-compact tier alignment)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional, Union

from handoff_mem.adapters.base import SessionScanResult, compute_idle_sec

CODEX_AUTO_COMPACT_TOKEN_LIMIT = 272_000


def default_codex_sessions_dir() -> Path:
    return Path.home() / ".codex" / "sessions"


def scan_codex_session(
    jsonl_path: Union[str, Path],
    *,
    now: Optional[float] = None,
    context_limit: int = CODEX_AUTO_COMPACT_TOKEN_LIMIT,
) -> SessionScanResult:
    """Scan a Codex CLI session JSONL file and align telemetry to the 272K tier limit."""
    path = Path(jsonl_path).expanduser()
    if not path.exists():
        raise FileNotFoundError(f"Codex session transcript not found: {path}")

    st = path.stat()
    size = int(st.st_size)
    turns = 0
    image_count = 0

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
            if rtype in ("response_item", "event_msg"):
                payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
                role = str(payload.get("role", "")).lower()
                if role in ("user", "assistant") or payload.get("type") in ("user_message", "agent_message"):
                    turns += 1
                content = payload.get("content")
                if isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict) and "image" in str(block.get("type", "")).lower():
                            image_count += 1

    idle_sec = compute_idle_sec(st.st_mtime, now=now)
    est_tokens = (size // 4) + image_count * 1_600
    notes = [
        f"Aligned with Codex CLI 272K tier limit (model_auto_compact_token_limit = {context_limit}).",
    ]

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
        context_limit=context_limit,
        idle_sec=round(idle_sec, 2),
        last_modified_epoch=st.st_mtime,
        notes=notes,
    )


def scan_latest_codex_session(
    sessions_dir: Optional[Union[str, Path]] = None,
    *,
    now: Optional[float] = None,
) -> Optional[SessionScanResult]:
    """Locate and scan the latest Codex CLI session JSONL under ~/.codex/sessions/."""
    root = Path(sessions_dir).expanduser() if sessions_dir else default_codex_sessions_dir()
    if not root.exists():
        return None
    files = list(root.rglob("*.jsonl"))
    if not files:
        return None
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return scan_codex_session(files[0], now=now)


def generate_codex_config_toml(
    *,
    token_limit: int = CODEX_AUTO_COMPACT_TOKEN_LIMIT,
    db_path: Optional[str] = None,
) -> str:
    """Generate .codex/config.toml snippet protecting the 272K context tier."""
    args_list = f'["--db", {json.dumps(str(db_path))}]' if db_path else "[]"
    return "\n".join(
        [
            "# handoff-mem: Codex CLI 272K tier protection & MCP server",
            f"model_auto_compact_token_limit = {int(token_limit)}",
            "",
            "[mcp_servers.handoff_mem]",
            'command = "handoff-mem-mcp"',
            f"args = {args_list}",
            "",
        ]
    )

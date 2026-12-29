"""Native adapter for Antigravity brain directories and local ConversationService takeover."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Union

from handoff_mem.adapters.base import (
    AUDIO_EXTENSIONS,
    IMAGE_EXTENSIONS,
    VIDEO_EXTENSIONS,
    SessionScanResult,
    compute_idle_sec,
)

DEFAULT_CONTEXT_LIMIT = 200_000


def default_brain_dir() -> Path:
    """Return default Antigravity brain root (~/.gemini/antigravity/brain)."""
    return Path.home() / ".gemini" / "antigravity" / "brain"


def _is_frame_image(path: Path) -> bool:
    low = str(path).replace("\\", "/").lower()
    return ("frame" in path.stem.lower() or "/frames/" in low) and path.suffix.lower() in IMAGE_EXTENSIONS


def scan_antigravity_session(
    conv_dir: Union[str, Path],
    *,
    now: Optional[float] = None,
    context_limit: int = DEFAULT_CONTEXT_LIMIT,
) -> SessionScanResult:
    """Scan brain/<conv_id>/ to compute real disk volume, media/frame counts, and idle_sec."""
    root = Path(conv_dir).expanduser()
    if not root.exists():
        raise FileNotFoundError(f"Antigravity conversation directory not found: {root}")

    total_bytes = 0
    transcript_bytes = 0
    image_count = 0
    image_bytes = 0
    video_count = 0
    video_bytes = 0
    audio_count = 0
    audio_bytes = 0
    frame_count = 0
    turns = 0
    latest_mtime = root.stat().st_mtime

    for p in root.rglob("*"):
        if not p.is_file():
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        size = int(st.st_size)
        total_bytes += size
        if st.st_mtime > latest_mtime:
            latest_mtime = st.st_mtime

        suffix = p.suffix.lower()
        name_l = p.name.lower()
        if name_l in ("transcript.jsonl", "transcript_full.jsonl"):
            if size > transcript_bytes:
                transcript_bytes = size
            if name_l == "transcript.jsonl" or turns == 0:
                try:
                    with p.open("r", encoding="utf-8", errors="replace") as fh:
                        turns = sum(1 for ln in fh if ln.strip())
                except OSError:
                    pass
        elif suffix in VIDEO_EXTENSIONS:
            video_count += 1
            video_bytes += size
        elif suffix in IMAGE_EXTENSIONS:
            if _is_frame_image(p):
                frame_count += 1
            image_count += 1
            image_bytes += size
        elif suffix in AUDIO_EXTENSIONS:
            audio_count += 1
            audio_bytes += size

    # Estimate context tokens (~4 chars/token on transcript + 1600 tok/image)
    est_tokens = (transcript_bytes // 4) + (image_count * 1_600) + (video_count * 6_000)
    idle_sec = compute_idle_sec(latest_mtime, now=now)
    notes: List[str] = []
    if frame_count > 0:
        notes.append(f"Detected {frame_count} extracted video frame image(s).")
    if idle_sec >= 300:
        notes.append(f"Session idle {int(idle_sec)}s (>= 300s): Prompt Cache likely COLD.")
    else:
        notes.append(f"Session idle {int(idle_sec)}s (< 300s): Prompt Cache likely WARM.")

    return SessionScanResult(
        harness="antigravity",
        session_id=root.name,
        path=str(root),
        total_bytes=total_bytes,
        transcript_bytes=transcript_bytes,
        image_count=image_count,
        image_bytes=image_bytes,
        video_count=video_count,
        video_bytes=video_bytes,
        audio_count=audio_count,
        audio_bytes=audio_bytes,
        estimated_turns=turns,
        estimated_context_tokens=est_tokens,
        context_limit=context_limit,
        idle_sec=round(idle_sec, 2),
        last_modified_epoch=latest_mtime,
        notes=notes,
    )


def scan_latest_antigravity_session(
    brain_root: Optional[Union[str, Path]] = None,
    *,
    now: Optional[float] = None,
) -> Optional[SessionScanResult]:
    """Scan the most recently active conversation folder under brain/."""
    root = Path(brain_root).expanduser() if brain_root else default_brain_dir()
    if not root.exists():
        return None
    dirs = [d for d in root.iterdir() if d.is_dir() and not d.name.startswith(".")]
    if not dirs:
        return None
    dirs.sort(key=lambda d: d.stat().st_mtime, reverse=True)
    return scan_antigravity_session(dirs[0], now=now)


LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def _assert_loopback_address(base_url: str) -> str:
    """Ensure local Antigravity Language Server address points strictly to loopback (anti-SSRF).

    Accepts both explicit http(s):// URLs and bare host:port (e.g. 'localhost:1173' or '127.0.0.1:41999').
    """
    raw = (base_url or "").strip()
    if not raw:
        raise ValueError("ANTIGRAVITY_LS_ADDRESS must be non-empty")
    normalized = raw if "://" in raw else f"http://{raw}"
    parsed = urllib.parse.urlparse(normalized)
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme not in ("http", "https")
        or host not in LOOPBACK_HOSTS
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError(
            f"Refusing non-loopback ANTIGRAVITY_LS_ADDRESS ({base_url!r}): "
            "only http(s)://127.0.0.1, localhost, or [::1] are permitted to prevent CSRF token leakage."
        )
    return normalized


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Block all HTTP 3xx redirects so CSRF tokens can never be forwarded off-host."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        raise urllib.error.HTTPError(
            req.full_url, code, f"Redirect blocked ({code}) for local RPC", headers, fp
        )


def _rpc_post(
    base_url: str,
    endpoint: str,
    payload: Dict[str, Any],
    csrf_token: str,
    timeout: float = 10.0,
) -> Dict[str, Any]:
    """Send a local Connect/gRPC-JSON POST without proxies, redirects, or secret logging."""
    safe_base = _assert_loopback_address(base_url)
    url = safe_base.rstrip("/") + "/" + endpoint.lstrip("/")
    body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "X-Codeium-Csrf-Token": csrf_token,
        },
    )
    # Bypass HTTP_PROXY/HTTPS_PROXY and block redirects so CSRF tokens never leave loopback.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirectHandler())
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Antigravity RPC {endpoint} returned HTTP {exc.code}") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Antigravity RPC {endpoint} connection failed: {exc.reason}") from None


def create_pinned_handoff_conversation(
    *,
    title: str,
    seed_prompt: str,
    workspace_uri: Optional[str] = None,
    model: Optional[str] = None,
    pinned: bool = True,
    ls_address: Optional[str] = None,
    csrf_token: Optional[str] = None,
    dry_run: bool = False,
    rpc_caller: Optional[Callable[[str, str, Dict[str, Any], str], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Create and pin a fresh takeover window via ConversationService.

    Reads ANTIGRAVITY_LS_ADDRESS and ANTIGRAVITY_CSRF_TOKEN from environment variables
    when not passed explicitly. Never embeds, prints, or returns the CSRF token.
    Refuses any non-loopback address to prevent SSRF / token leakage.
    """
    addr = ls_address or os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    token = csrf_token or os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()

    create_endpoint = "exa.language_server_pb.ConversationService/CreateConversation"
    update_endpoint = "exa.language_server_pb.ConversationService/UpdateConversation"

    create_payload: Dict[str, Any] = {
        "title": title,
        "initialMessage": seed_prompt,
    }
    if workspace_uri:
        create_payload["workspaceUri"] = workspace_uri
    if model:
        create_payload["model"] = model

    if dry_run:
        if addr:
            _assert_loopback_address(addr)
        return {
            "dry_run": True,
            "configured": bool(addr and token),
            "create_endpoint": create_endpoint,
            "update_endpoint": update_endpoint,
            "pinned": pinned,
            "title": title,
            "model": model or "",
            "seed_prompt": seed_prompt,
        }

    if not addr or not token:
        raise RuntimeError(
            "Missing ANTIGRAVITY_LS_ADDRESS or ANTIGRAVITY_CSRF_TOKEN environment variables. "
            "Export both variables in your local shell or copy the pointer seed manually."
        )

    safe_addr = _assert_loopback_address(addr)
    caller = rpc_caller or _rpc_post
    created = caller(safe_addr, create_endpoint, create_payload, token)
    conv_id = str(
        created.get("conversationId")
        or created.get("conversation_id")
        or created.get("id")
        or ""
    )

    pinned_result: Optional[Dict[str, Any]] = None
    if pinned and conv_id:
        pinned_result = caller(
            safe_addr,
            update_endpoint,
            {
                "conversationId": conv_id,
                "title": title,
                "pinned": True,
            },
            token,
        )

    update_ack = bool(
        isinstance(pinned_result, dict)
        and (
            pinned_result.get("id")
            or pinned_result.get("conversationId")
            or pinned_result.get("conversation_id")
            or pinned_result.get("annotations")
        )
    )

    return {
        "dry_run": False,
        "spawn_status": "spawned",
        "conversation_id": conv_id,
        "title": title,
        "model": model or "",
        "pinned": bool(pinned and conv_id and update_ack),
        "update_ack": update_ack,
    }


def generate_antigravity_mcp_config(db_path: Optional[str] = None) -> Dict[str, Any]:
    """Generate clean Antigravity mcp_config.json server entry."""
    args: List[str] = []
    if db_path:
        args.extend(["--db", db_path])
    return {
        "mcpServers": {
            "handoff-mem": {
                "command": "handoff-mem-mcp",
                "args": args,
            }
        }
    }

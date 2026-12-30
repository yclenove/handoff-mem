"""Native adapter for Antigravity brain directories and local ConversationService takeover."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from handoff_mem.adapters.base import (
    AUDIO_EXTENSIONS,
    IMAGE_EXTENSIONS,
    VIDEO_EXTENSIONS,
    SessionScanResult,
    compute_idle_sec,
    format_hook_command,
    infer_model_context_limit,
    parse_iso_epoch,
    safe_mtime,
)

DEFAULT_CONTEXT_LIMIT = 1_000_000


def default_brain_dir(home_dir: Optional[Union[str, Path]] = None) -> Path:
    """Return default Antigravity brain root (~/.gemini/antigravity/brain)."""
    base = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    return base / ".gemini" / "antigravity" / "brain"


def default_antigravity_config_dir(home_dir: Optional[Union[str, Path]] = None) -> Path:
    """Return Antigravity global config root (~/.gemini/config) holding mcp_config.json and hooks.json."""
    base = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    return base / ".gemini" / "config"


def _is_frame_image(path: Path) -> bool:
    low = str(path).replace("\\", "/").lower()
    return ("frame" in path.stem.lower() or "/frames/" in low) and path.suffix.lower() in IMAGE_EXTENSIONS


def _is_excluded_media_dir(rel_dir_parts: Tuple[str, ...]) -> bool:
    """Return True for internal cache/tool subtrees (.system_generated/steps|logs, scratch, .tempmediaStorage, browser_sandbox)."""
    low = [part.lower() for part in rel_dir_parts]
    if any(part in ("scratch", ".tempmediastorage", "browser_sandbox") for part in low):
        return True
    for idx, part in enumerate(low):
        if part == ".system_generated" and idx + 1 < len(low) and low[idx + 1] in ("steps", "logs"):
            return True
    return False


def _parse_antigravity_transcript(
    transcript_path: Path,
) -> Tuple[int, int, int, Optional[float], Optional[int], str]:
    """Parse real Antigravity transcript.jsonl.

    Returns:
        (estimated_turns, total_user_turns, compact_count, last_cp_epoch, exact_tokens, model_name)
    """
    has_typed_rows = False
    non_empty_lines = 0
    total_user_turns = 0
    user_turns_since_cp = 0
    compact_count = 0
    last_cp_epoch: Optional[float] = None
    exact_tokens: Optional[int] = None
    model_name = ""

    try:
        with transcript_path.open("r", encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                line = raw.strip()
                if not line:
                    continue
                non_empty_lines += 1
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(obj, dict):
                    continue
                if "type" in obj or "step_type" in obj:
                    has_typed_rows = True
                rtype = str(obj.get("type") or obj.get("step_type") or "").upper()
                if rtype == "USER_INPUT":
                    total_user_turns += 1
                    user_turns_since_cp += 1
                elif rtype == "CHECKPOINT":
                    compact_count += 1
                    user_turns_since_cp = 0
                    ep = parse_iso_epoch(obj.get("created_at") or obj.get("timestamp"))
                    if ep is not None:
                        last_cp_epoch = ep
                elif rtype == "PLANNER_RESPONSE":
                    mdl = obj.get("model")
                    if isinstance(mdl, str) and mdl.strip():
                        model_name = mdl.strip()
                    if "input_tokens" in obj or "cache_read_tokens" in obj:
                        try:
                            inp = int(obj.get("input_tokens") or 0)
                            cache_read = int(obj.get("cache_read_tokens") or 0)
                            total_in = inp + cache_read
                            if total_in > 0:
                                exact_tokens = total_in
                        except (TypeError, ValueError):
                            pass
    except OSError:
        return 0, 0, 0, None, None, ""

    if has_typed_rows:
        if compact_count > 0 and user_turns_since_cp > 0:
            est_turns = user_turns_since_cp
        else:
            est_turns = total_user_turns
    else:
        est_turns = non_empty_lines

    return est_turns, total_user_turns, compact_count, last_cp_epoch, exact_tokens, model_name


def scan_antigravity_session(
    conv_dir: Union[str, Path],
    *,
    now: Optional[float] = None,
    context_limit: Optional[int] = None,
) -> SessionScanResult:
    """Scan brain/<conv_id>/ to compute exact tokens, checkpoints, active media, disk bytes, and idle_sec."""
    root = Path(conv_dir).expanduser()
    if not root.exists():
        raise FileNotFoundError(f"Antigravity conversation directory not found: {root}")

    total_bytes = 0
    transcript_bytes = 0
    primary_transcript: Optional[Path] = None
    primary_transcript_size = -1
    fallback_transcript: Optional[Path] = None
    latest_mtime = safe_mtime(root)
    media_candidates: List[Tuple[Path, int, float, str]] = []

    for dirpath, dirnames, filenames in os.walk(root):
        dpath = Path(dirpath)
        try:
            rel_parts = dpath.relative_to(root).parts
        except ValueError:
            rel_parts = ()

        # In-place directory pruning for millisecond hook latency (skip giant step/media caches)
        rel_low = [part.lower() for part in rel_parts]
        pruned: List[str] = []
        for dn in dirnames:
            dn_l = dn.lower()
            if dn_l in ("scratch", ".tempmediastorage", "browser_sandbox"):
                continue
            if rel_low and rel_low[-1] == ".system_generated" and dn_l == "steps":
                continue
            pruned.append(dn)
        dirnames[:] = pruned

        excluded_media = _is_excluded_media_dir(rel_parts)

        for fname in filenames:
            p = dpath / fname
            try:
                st = p.stat()
            except OSError:
                continue
            size = int(st.st_size)
            total_bytes += size
            if st.st_mtime > latest_mtime:
                latest_mtime = st.st_mtime

            name_l = fname.lower()
            if name_l == "transcript.jsonl":
                if size > transcript_bytes:
                    transcript_bytes = size
                if primary_transcript is None or size >= primary_transcript_size:
                    primary_transcript = p
                    primary_transcript_size = size
                continue
            if name_l == "transcript_full.jsonl":
                if size > transcript_bytes:
                    transcript_bytes = size
                if fallback_transcript is None:
                    fallback_transcript = p
                continue

            if excluded_media:
                continue

            suffix = p.suffix.lower()
            if suffix in VIDEO_EXTENSIONS:
                media_candidates.append((p, size, st.st_mtime, "video"))
            elif suffix in IMAGE_EXTENSIONS:
                media_candidates.append((p, size, st.st_mtime, "image"))
            elif suffix in AUDIO_EXTENSIONS:
                media_candidates.append((p, size, st.st_mtime, "audio"))

    transcript_file = primary_transcript or fallback_transcript
    if transcript_file is not None:
        (
            turns,
            total_user_turns,
            compact_count,
            last_cp_epoch,
            exact_tokens,
            model_name,
        ) = _parse_antigravity_transcript(transcript_file)
    else:
        turns = 0
        total_user_turns = 0
        compact_count = 0
        last_cp_epoch = None
        exact_tokens = None
        model_name = ""

    image_count = 0
    image_bytes = 0
    video_count = 0
    video_bytes = 0
    audio_count = 0
    audio_bytes = 0
    frame_count = 0
    archived_media_skipped = 0

    for p, size, mtime, kind in media_candidates:
        if last_cp_epoch is not None and mtime < last_cp_epoch:
            archived_media_skipped += 1
            continue
        if kind == "video":
            video_count += 1
            video_bytes += size
        elif kind == "image":
            if _is_frame_image(p):
                frame_count += 1
            image_count += 1
            image_bytes += size
        elif kind == "audio":
            audio_count += 1
            audio_bytes += size

    resolved_limit = (
        int(context_limit)
        if context_limit is not None
        else infer_model_context_limit(model_name, "antigravity", DEFAULT_CONTEXT_LIMIT)
    )

    if exact_tokens is not None:
        est_tokens = exact_tokens
        telemetry_confidence = "exact"
    else:
        est_tokens = (transcript_bytes // 4) + (image_count * 1_600) + (video_count * 6_000)
        telemetry_confidence = "estimated"

    idle_sec = compute_idle_sec(latest_mtime, now=now)
    notes: List[str] = []
    if telemetry_confidence == "exact":
        notes.append(
            f"Exact token telemetry from PLANNER_RESPONSE ({est_tokens:,} / {resolved_limit:,}"
            + (f", model={model_name}" if model_name else "")
            + ")."
        )
    if compact_count > 0:
        notes.append(f"Detected {compact_count} CHECKPOINT auto-compact event(s).")
    if archived_media_skipped > 0:
        notes.append(f"Skipped {archived_media_skipped} pre-CHECKPOINT archived media file(s) from active W5.")
    if frame_count > 0:
        notes.append(f"Detected {frame_count} active extracted video frame image(s).")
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
        context_limit=resolved_limit,
        idle_sec=round(idle_sec, 2),
        last_modified_epoch=latest_mtime,
        notes=notes,
        compact_count=compact_count,
        total_user_turns=total_user_turns,
        model_name=model_name,
        telemetry_confidence=telemetry_confidence,
    )


def scan_latest_antigravity_session(
    brain_root: Optional[Union[str, Path]] = None,
    *,
    now: Optional[float] = None,
    context_limit: Optional[int] = None,
) -> Optional[SessionScanResult]:
    """Scan the most recently active conversation folder under brain/."""
    root = Path(brain_root).expanduser() if brain_root else default_brain_dir()
    if not root.exists():
        return None
    dirs = [d for d in root.iterdir() if d.is_dir() and not d.name.startswith(".")]
    if not dirs:
        return None
    dirs.sort(key=safe_mtime, reverse=True)
    return scan_antigravity_session(dirs[0], now=now, context_limit=context_limit)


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


def generate_antigravity_mcp_config(
    db_path: Optional[str] = None,
    *,
    mcp_command: str = "handoff-mem-mcp",
    workspace: Optional[str] = None,
) -> Dict[str, Any]:
    """Generate clean Antigravity ~/.gemini/config/mcp_config.json server entry."""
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


def generate_antigravity_hooks_config(
    *,
    cli_command: str = "handoff-mem",
    role: str = "auto",
    workspace: Optional[str] = None,
) -> Dict[str, Any]:
    """Generate official Antigravity ~/.gemini/config/hooks.json entry for handoff-mem."""
    ws_args = ["--workspace", str(workspace)] if workspace else []
    start_cmd = format_hook_command(
        cli_command,
        ["hook", "--harness", "antigravity", "--event", "SessionStart", "--role", role] + ws_args,
    )
    pre_cmd = format_hook_command(
        cli_command,
        ["hook", "--harness", "antigravity", "--event", "PreInvocation", "--role", role] + ws_args,
    )
    return {
        "handoff-mem": {
            "SessionStart": [
                {
                    "type": "command",
                    "command": start_cmd,
                    "timeout": 10,
                }
            ],
            "PreInvocation": [
                {
                    "type": "command",
                    "command": pre_cmd,
                    "timeout": 10,
                }
            ],
        }
    }

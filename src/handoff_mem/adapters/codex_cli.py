"""Native adapter for Codex CLI (~/.codex/sessions/, runtime model_context_window, and inclusive token semantics)."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from handoff_mem.adapters.base import (
    COMMAND_TOOL_NAMES,
    WRITE_EDIT_TOOL_NAMES,
    SessionScanResult,
    compute_idle_sec,
    count_max_repeated_recent,
    detect_text_language,
    extract_handoff_pointer_from_text,
    extract_json_or_dict,
    format_hook_command,
    normalize_tool_command,
    normalize_tool_path,
    parse_iso_epoch,
    safe_mtime,
)
from handoff_mem.capabilities import normalize_model_id
from handoff_mem.models import CompactionKind, MediaEvidenceLevel

CODEX_AUTO_COMPACT_TOKEN_LIMIT = 272_000
CODEX_COMPACT_EVENT_TYPES = frozenset({"compact", "auto_compact", "context_compacted", "compact_boundary"})
_CODEX_EXIT_CODE_RE = re.compile(
    r'(?:exit\s*code|exit_code|returncode|exited\s+with\s+code)\s*[:=]?\s*(-?\d+)',
    re.IGNORECASE,
)
_APPLY_PATCH_FILE_RE = re.compile(r'^\*\*\*\s+(?:Update|Add|Delete)\s+File:\s*(.+)$', re.MULTILINE)


def default_codex_sessions_dir(home_dir: Optional[Union[str, Path]] = None) -> Path:
    base = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    return base / ".codex" / "sessions"


def _extract_codex_usage_details(
    usage_obj: Any,
) -> Optional[Tuple[int, Optional[int], Optional[int], Optional[int]]]:
    """Extract (effective_input_tokens, raw_input_tokens, cached_input_tokens, cache_write_tokens).

    OpenAI / Codex uses inclusive semantics (`input_tokens` already includes `cached_input_tokens`).
    Never silently clamps `cached_input_tokens > input_tokens` so cache.py can flag `TOKEN_SEMANTICS_CONFLICT`.
    """
    if not isinstance(usage_obj, dict):
        return None
    has_any = any(
        k in usage_obj for k in ("input_tokens", "cached_input_tokens", "cache_write_input_tokens")
    )
    if not has_any:
        return None
    try:
        raw_inp = int(usage_obj["input_tokens"]) if usage_obj.get("input_tokens") is not None else None
        raw_cached = (
            int(usage_obj["cached_input_tokens"])
            if usage_obj.get("cached_input_tokens") is not None
            else None
        )
        raw_write = (
            int(usage_obj["cache_write_input_tokens"])
            if usage_obj.get("cache_write_input_tokens") is not None
            else None
        )
    except (TypeError, ValueError):
        return None

    if raw_inp is not None and raw_inp > 0:
        return raw_inp, raw_inp, raw_cached, raw_write
    fallback_in = (raw_cached or 0) + (raw_write or 0)
    if fallback_in > 0:
        return fallback_in, raw_inp, raw_cached, raw_write
    return None


def find_codex_session_by_id(
    session_id: str,
    sessions_dir: Optional[Union[str, Path]] = None,
) -> Optional[Path]:
    """Locate a specific Codex rollout JSONL matching `session_id`/`thread_id`.

    Returns None when no matching file exists — NEVER falls back to an unrelated latest session (Bug #3 fix).
    """
    sid = (session_id or "").strip()
    if not sid:
        return None
    root = Path(sessions_dir).expanduser() if sessions_dir else default_codex_sessions_dir()
    if not root.exists():
        return None
    matched = [p for p in root.rglob("*.jsonl") if sid in p.name]
    if not matched:
        return None
    matched.sort(key=safe_mtime, reverse=True)
    return matched[0]


def scan_codex_session(
    jsonl_path: Union[str, Path],
    *,
    now: Optional[float] = None,
    context_limit: Optional[int] = None,
) -> SessionScanResult:
    """Scan a Codex CLI session JSONL for runtime model_context_window, exact usage, and honest idle_sec."""
    path = Path(jsonl_path).expanduser()
    if not path.exists():
        raise FileNotFoundError(f"Codex session transcript not found: {path}")

    ref_now = time.time() if now is None else float(now)
    st = path.stat()
    size = int(st.st_size)
    manual_limit = int(context_limit) if context_limit is not None else None

    response_turns = 0
    response_user_turns = 0
    event_turns = 0
    event_user_turns = 0
    full_compact_count = 0
    unverified_compacts = 0
    context_epoch = 0
    compaction_pending = False
    last_compact_id = ""
    last_compact_kind = ""

    image_count = 0
    exact_tokens: Optional[int] = None
    last_input_tokens: Optional[int] = None
    last_cache_read_tokens: Optional[int] = None
    last_cache_write_tokens: Optional[int] = None
    runtime_context_window: Optional[int] = None
    last_model_response_epoch: Optional[float] = None
    model_name = ""
    prev_model_norm = ""
    model_switched_recently = False

    d2_events: List[str] = []
    pending_cmds: Dict[str, str] = {}
    recent_texts: List[str] = []
    calibration_candidates: List[Dict[str, Any]] = []
    detected_handoff_id = ""
    detected_handoff_snapshot = ""
    detected_language = ""
    non_empty_lines = 0

    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line_no, raw in enumerate(fh, start=1):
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

            rtype = str(obj.get("type", "")).lower()
            payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
            row_ep = parse_iso_epoch(obj.get("timestamp") or obj.get("created_at") or payload.get("timestamp"))

            if rtype == "turn_context":
                mdl = payload.get("model")
                if isinstance(mdl, str) and mdl.strip():
                    new_norm = normalize_model_id(mdl)
                    model_switched_recently = bool(prev_model_norm and new_norm and new_norm != prev_model_norm)
                    if new_norm:
                        prev_model_norm = new_norm
                    model_name = mdl.strip()
                continue

            if rtype == "token_usage_record":
                details = _extract_codex_usage_details(payload.get("usage"))
                if details is None:
                    details = _extract_codex_usage_details(payload.get("turn_token_usage"))
                if details is not None:
                    exact_tokens, last_input_tokens, last_cache_read_tokens, last_cache_write_tokens = details
                    compaction_pending = False
                    if row_ep is not None:
                        last_model_response_epoch = row_ep
                if isinstance(payload.get("model_context_window"), int) and payload["model_context_window"] > 0:
                    runtime_context_window = int(payload["model_context_window"])
                continue

            if rtype == "event_msg":
                ptype = str(payload.get("type", "")).strip().lower()
                if ptype in CODEX_COMPACT_EVENT_TYPES:
                    kind = (
                        CompactionKind.COMPACT_MANUAL.value
                        if str(payload.get("trigger") or "").lower() == "manual"
                        else CompactionKind.COMPACT_AUTO.value
                    )
                    cp_id = str(payload.get("id") or f"cdx-cp-{line_no}-{obj.get('timestamp') or ''}")
                    if (
                        kind == CompactionKind.COMPACT_AUTO.value
                        and exact_tokens is not None
                        and exact_tokens > 0
                        and model_name
                        and not model_switched_recently
                    ):
                        calibration_candidates.append(
                            {
                                "compact_event_id": cp_id,
                                "observed_tokens": int(exact_tokens),
                                "model_norm": normalize_model_id(model_name),
                            }
                        )
                    full_compact_count += 1
                    unverified_compacts += 1
                    context_epoch += 1
                    last_compact_id = cp_id
                    last_compact_kind = kind
                    exact_tokens = None
                    last_input_tokens = None
                    last_cache_read_tokens = None
                    last_cache_write_tokens = None
                    compaction_pending = True
                    d2_events.clear()
                    pending_cmds.clear()
                    recent_texts.clear()

                info = payload.get("info")
                if isinstance(info, dict):
                    mcw = info.get("model_context_window")
                    if isinstance(mcw, int) and not isinstance(mcw, bool) and mcw > 0:
                        runtime_context_window = int(mcw)
                    details = _extract_codex_usage_details(info.get("last_token_usage"))
                    if details is not None:
                        exact_tokens, last_input_tokens, last_cache_read_tokens, last_cache_write_tokens = details
                        compaction_pending = False
                        if row_ep is not None:
                            last_model_response_epoch = row_ep

                role = str(payload.get("role", "")).lower()
                if role == "user" or ptype == "user_message":
                    event_user_turns += 1
                    event_turns += 1
                    utxt = str(payload.get("message") or payload.get("text") or "").strip()
                    if utxt:
                        if event_user_turns <= 3 and not detected_handoff_id:
                            hid, snap = extract_handoff_pointer_from_text(utxt)
                            if hid or snap:
                                detected_handoff_id = hid
                                detected_handoff_snapshot = snap
                        lang_hint = detect_text_language(utxt)
                        if lang_hint == "zh":
                            detected_language = "zh"
                        elif lang_hint and not detected_language:
                            detected_language = lang_hint
                elif role == "assistant" or ptype == "agent_message":
                    event_turns += 1
                    if row_ep is not None:
                        last_model_response_epoch = row_ep
            elif rtype == "response_item":
                role = str(payload.get("role", "")).lower()
                if role == "user":
                    response_user_turns += 1
                    response_turns += 1
                    rc = payload.get("content")
                    u_parts: List[str] = []
                    if isinstance(rc, str):
                        u_parts.append(rc)
                    elif isinstance(rc, list):
                        for blk in rc:
                            if isinstance(blk, dict) and isinstance(blk.get("text"), str):
                                u_parts.append(blk["text"])
                    u_joined = "\n".join(u_parts).strip()
                    if u_joined:
                        if response_user_turns <= 3 and not detected_handoff_id:
                            hid, snap = extract_handoff_pointer_from_text(u_joined)
                            if hid or snap:
                                detected_handoff_id = hid
                                detected_handoff_snapshot = snap
                        lang_hint = detect_text_language(u_joined)
                        if lang_hint == "zh":
                            detected_language = "zh"
                        elif lang_hint and not detected_language:
                            detected_language = lang_hint
                elif role == "assistant":
                    response_turns += 1
                    if row_ep is not None:
                        last_model_response_epoch = row_ep
                item_type = str(payload.get("type", "")).lower()
                if item_type == "function_call":
                    fname = str(payload.get("name") or "").strip().lower()
                    raw_args = payload.get("arguments")
                    args_dict = extract_json_or_dict(raw_args)
                    if fname in WRITE_EDIT_TOOL_NAMES:
                        raw_path = (
                            args_dict.get("path")
                            or args_dict.get("file_path")
                            or args_dict.get("target_file")
                            or args_dict.get("Path")
                        )
                        if not raw_path and fname == "apply_patch" and isinstance(raw_args, str):
                            pm = _APPLY_PATCH_FILE_RE.search(raw_args)
                            if pm:
                                raw_path = pm.group(1)
                        norm_p = normalize_tool_path(raw_path)
                        if norm_p:
                            sig = f"edit:{norm_p}"
                            d2_events.append(sig)
                            recent_texts.append(sig)
                    elif fname in COMMAND_TOOL_NAMES:
                        raw_cmd = args_dict.get("command") or args_dict.get("cmd") or args_dict.get("CommandLine")
                        norm_c = normalize_tool_command(raw_cmd)
                        if norm_c:
                            cid = str(payload.get("call_id") or payload.get("id") or "").strip()
                            if cid:
                                pending_cmds[cid] = norm_c
                            recent_texts.append(norm_c)
                elif item_type == "function_call_output":
                    cid = str(payload.get("call_id") or "").strip()
                    if cid and cid in pending_cmds:
                        matched_cmd = pending_cmds.pop(cid)
                        out_raw = payload.get("output")
                        exit_code: Optional[int] = None
                        if isinstance(out_raw, dict):
                            ec = out_raw.get("exit_code")
                            if isinstance(ec, int) and not isinstance(ec, bool):
                                exit_code = ec
                        elif isinstance(out_raw, str):
                            m_ec = _CODEX_EXIT_CODE_RE.search(out_raw)
                            if m_ec:
                                exit_code = int(m_ec.group(1))
                        if exit_code is not None:
                            fail_sig = f"cmd_fail:{matched_cmd}"
                            if exit_code != 0:
                                d2_events.append(fail_sig)
                            else:
                                d2_events = [e for e in d2_events if e != fail_sig]

            if rtype in ("response_item", "event_msg"):
                content = payload.get("content")
                # S0-5: Never feed natural-language message text into D1; only count inline images here.
                if isinstance(content, list):
                    for block in content:
                        if not isinstance(block, dict):
                            continue
                        btype = str(block.get("type", "")).lower()
                        if "image" in btype:
                            image_count += 1

    turns = response_turns if response_turns > 0 else event_turns
    total_user_turns = response_user_turns if response_user_turns > 0 else event_user_turns

    if manual_limit is not None:
        resolved_limit = manual_limit
    elif runtime_context_window is not None:
        resolved_limit = runtime_context_window
    else:
        resolved_limit = CODEX_AUTO_COMPACT_TOKEN_LIMIT

    # Honest idle_sec strictly anchored to last model response completion time
    idle_sec: Optional[float] = (
        round(compute_idle_sec(last_model_response_epoch, now=ref_now), 2)
        if last_model_response_epoch is not None
        else None
    )

    if compaction_pending:
        est_tokens = 0
        telemetry_confidence = "unknown"
    elif exact_tokens is not None:
        est_tokens = exact_tokens
        telemetry_confidence = "exact"
    elif non_empty_lines > 0:
        est_tokens = (size // 4) + image_count * 1_600
        telemetry_confidence = "estimated"
    else:
        est_tokens = 0
        telemetry_confidence = "unknown"

    notes: List[str] = []
    if runtime_context_window is not None:
        notes.append(f"Adopted runtime model_context_window = {runtime_context_window:,} from Codex event log.")
    else:
        notes.append(f"Fallback Codex CLI tier limit ({resolved_limit:,} tokens).")
    if compaction_pending:
        notes.append("Compaction just occurred; awaiting next Codex usage record.")
    elif telemetry_confidence == "exact":
        notes.append(
            f"Exact token telemetry from Codex usage record ({est_tokens:,} / {resolved_limit:,}"
            + (f", model={model_name}" if model_name else "")
            + ")."
        )
    if full_compact_count > 0:
        notes.append(f"Detected {full_compact_count} Codex compact event(s).")
    if idle_sec is None:
        notes.append("No model response timestamp found; idle_sec & cache temperature are UNKNOWN.")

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
        idle_sec=idle_sec,
        last_modified_epoch=st.st_mtime,
        notes=notes,
        compact_count=full_compact_count,
        total_user_turns=total_user_turns,
        model_name=model_name,
        telemetry_confidence=telemetry_confidence,
        provider="openai",
        token_semantics="inclusive",
        manual_context_limit=manual_limit,
        runtime_context_window=runtime_context_window,
        last_input_tokens=last_input_tokens,
        last_cache_read_tokens=last_cache_read_tokens,
        last_cache_write_tokens=last_cache_write_tokens,
        last_model_response_epoch=last_model_response_epoch,
        telemetry_as_of=ref_now,
        full_compact_count=full_compact_count,
        unverified_compacts=unverified_compacts,
        last_compact_id=last_compact_id,
        last_compact_kind=last_compact_kind,
        context_epoch=context_epoch,
        compaction_pending=compaction_pending,
        media_evidence_level=MediaEvidenceLevel.MEASURED.value,
        repeated_edit_or_cmd_count=count_max_repeated_recent(d2_events, window=8),
        recent_texts=recent_texts[-12:],
        calibration_candidates=calibration_candidates,
        has_telemetry=bool(non_empty_lines > 0),
        detected_handoff_id=detected_handoff_id,
        detected_handoff_snapshot=detected_handoff_snapshot,
        detected_language=detected_language,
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
    token_limit: Optional[int] = None,
    mcp_command: str = "handoff-mem-mcp",
    db_path: Optional[str] = None,
    workspace: Optional[str] = None,
) -> str:
    """Generate .codex/config.toml MCP server snippet without self-planting hardcoded auto-compact limits."""
    args: List[str] = []
    if workspace:
        args.extend(["--workspace", str(workspace)])
    if db_path:
        args.extend(["--db", str(db_path)])
    args_list = "[" + ", ".join(json.dumps(a) for a in args) + "]"
    lines = ["# handoff-mem: Codex CLI MCP server"]
    if token_limit is not None and int(token_limit) > 0:
        lines.append(f"model_auto_compact_token_limit = {int(token_limit)}")
        lines.append("")
    lines.extend(
        [
            "[mcp_servers.handoff_mem]",
            f"command = {json.dumps(str(mcp_command))}",
            f"args = {args_list}",
            "",
        ]
    )
    return "\n".join(lines)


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

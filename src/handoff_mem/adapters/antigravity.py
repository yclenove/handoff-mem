"""Native adapter for Antigravity brain directories and local product.v1.ConversationService takeover.

v0.3.1 upgrades:
- Verified Antigravity Gemini 4 Neon working window (512,000); unverified models stay UNKNOWN (never guess 1M).
- 7-class CHECKPOINT parser: only real `# Resuming from a compaction` (or summary replacement metadata)
  increments `full_compact_count`, opens a new `context_epoch`, and clears pre-compaction exact tokens;
  normal checkpoints record `CHECKPOINT_ONLY` and never trigger RED.
- Honest `idle_sec` anchored strictly to last `PLANNER_RESPONSE.created_at` (never USER_INPUT or dir mtime).
- Full `product.v1.ConversationService/{CreateConversation,GetConversation,UpdateConversation}` protocol:
  `x-antigravity-csrf-token`, `prompt: [{"text": ...}]`, `annotations` wrapper, `pin_mode=auto|always|never`
  with source-pin inheritance & read-back verification, and `source_retire=mark|archive|unpin-only`
  strictly AFTER new window creation + verification succeeds (never calls DeleteConversation).
"""

from __future__ import annotations

import json
import os
import re
import statistics
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from handoff_mem.adapters.base import (
    AUDIO_EXTENSIONS,
    COMMAND_TOOL_NAMES,
    IMAGE_EXTENSIONS,
    VIDEO_EXTENSIONS,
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
from handoff_mem.capabilities import lookup_preset_window, normalize_model_id
from handoff_mem.models import CompactionKind, MediaEvidenceLevel

DEFAULT_CONTEXT_LIMIT = 512_000

CONVERSATION_SERVICE = "product.v1.ConversationService"
CREATE_CONVERSATION_ENDPOINT = f"{CONVERSATION_SERVICE}/CreateConversation"
GET_CONVERSATION_ENDPOINT = f"{CONVERSATION_SERVICE}/GetConversation"
UPDATE_CONVERSATION_ENDPOINT = f"{CONVERSATION_SERVICE}/UpdateConversation"

VALID_PIN_MODES = ("auto", "always", "never")
VALID_SOURCE_RETIRES = ("mark", "archive", "unpin-only", "none")

_COMPACTION_MARKERS = (
    "# resuming from a compaction",
    "resuming from a compaction",
    "context summary replacement",
    "compacted conversation summary",
)
_SHORT_CORRECTION_HINTS = (
    "no,",
    "wrong",
    "not that",
    "stop",
    "不对",
    "错了",
    "别这么",
    "不是这个",
    "停一下",
)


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


def _flatten_text_field(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, str):
        return val
    if isinstance(val, list):
        parts: List[str] = []
        for item in val:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                txt = item.get("text") or item.get("content") or ""
                if isinstance(txt, str) and txt:
                    parts.append(txt)
        return "\n".join(parts)
    if isinstance(val, dict):
        txt = val.get("text") or val.get("content") or val.get("summary") or ""
        return str(txt) if txt else ""
    return str(val)


def _classify_antigravity_checkpoint(obj: Dict[str, Any]) -> str:
    """Classify an Antigravity CHECKPOINT entry into 7-class CompactionKind.

    Only genuine context compaction checkpoints (`# Resuming from a compaction` or explicit
    compaction/summary-replacement metadata) are classified as full compaction; ordinary
    savepoint checkpoints return `CHECKPOINT_ONLY`.
    """
    text_blob = "\n".join(
        part
        for part in (
            _flatten_text_field(obj.get("content")),
            _flatten_text_field(obj.get("summary")),
            _flatten_text_field(obj.get("text")),
            _flatten_text_field(obj.get("message")),
        )
        if part
    ).lower()

    meta = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
    subtype = str(
        obj.get("subtype")
        or obj.get("checkpoint_type")
        or obj.get("kind")
        or meta.get("subtype")
        or meta.get("kind")
        or ""
    ).strip().lower()

    explicit_compact_flag = bool(
        obj.get("is_compaction")
        or obj.get("compaction")
        or obj.get("summary_replacement")
        or meta.get("is_compaction")
        or meta.get("compaction")
        or meta.get("summary_replacement")
    )

    if subtype in ("microcompact", "micro_compact", "microcompact_boundary"):
        return CompactionKind.MICRO_COMPACT.value
    if subtype in ("compact_manual", "manual_compact", "manual"):
        return CompactionKind.COMPACT_MANUAL.value
    if subtype in ("compact_auto", "auto_compact", "compaction", "compact_boundary"):
        return CompactionKind.COMPACT_AUTO.value

    has_marker = any(marker in text_blob for marker in _COMPACTION_MARKERS)
    if has_marker or explicit_compact_flag:
        if "manual" in text_blob or "/compact" in text_blob:
            return CompactionKind.COMPACT_MANUAL.value
        return CompactionKind.COMPACT_AUTO.value

    return CompactionKind.CHECKPOINT_ONLY.value


_AGY_USER_REQUEST_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)


def _strip_antigravity_user_wrapper(text: str) -> str:
    """Extract inner `<USER_REQUEST>` body when present so host-injected rules do not skew language detection."""
    m = _AGY_USER_REQUEST_RE.search(text or "")
    return m.group(1).strip() if m else (text or "").strip()


def _extract_antigravity_d2_calls(obj: Dict[str, Any]) -> Tuple[List[str], List[Tuple[str, str]]]:
    """Strictly extract ONLY whitelisted edit-file paths and pending shell commands from PLANNER_RESPONSE.

    Returns (edit_signatures, pending_commands[(call_id, norm_cmd)]).
    Never degrades to bare tool names (like 'update_focus' or 'read_file').
    """
    edit_sigs: List[str] = []
    pending_cmds: List[Tuple[str, str]] = []
    for key in ("tool_calls", "tool_uses", "toolCalls", "actions"):
        items = obj.get(key)
        if not isinstance(items, list):
            continue
        for it in items:
            if not isinstance(it, dict):
                continue
            name = str(it.get("name") or it.get("tool") or it.get("type") or "").strip().lower()
            if not name:
                continue
            args_dict = extract_json_or_dict(it.get("arguments") or it.get("input") or it.get("args"))
            if name in WRITE_EDIT_TOOL_NAMES:
                raw_path = (
                    args_dict.get("Path")
                    or args_dict.get("path")
                    or args_dict.get("TargetFile")
                    or args_dict.get("target_file")
                    or args_dict.get("file_path")
                    or it.get("path")
                )
                norm_p = normalize_tool_path(raw_path)
                if norm_p:
                    edit_sigs.append(f"edit:{norm_p}")
            elif name in COMMAND_TOOL_NAMES:
                raw_cmd = (
                    args_dict.get("CommandLine")
                    or args_dict.get("command")
                    or args_dict.get("cmd")
                    or it.get("command")
                )
                norm_c = normalize_tool_command(raw_cmd)
                if norm_c:
                    cid = str(it.get("id") or it.get("call_id") or it.get("tool_call_id") or "").strip()
                    pending_cmds.append((cid, norm_c))
    return edit_sigs, pending_cmds


def _extract_generic_exit_code(obj: Dict[str, Any]) -> Optional[int]:
    """Extract an integer exit_code from an Antigravity GENERIC / TOOL_RESULT row if present."""
    containers = [obj]
    for subk in ("result", "metadata", "output", "payload"):
        sub = obj.get(subk)
        if isinstance(sub, dict):
            containers.append(sub)
    for c in containers:
        for ek in ("exit_code", "exitCode", "return_code", "returncode", "status_code"):
            val = c.get(ek)
            if isinstance(val, int) and not isinstance(val, bool):
                return val
            if isinstance(val, str) and val.strip().lstrip("-").isdigit():
                return int(val.strip())
    return None


def _parse_antigravity_transcript(transcript_path: Path) -> Dict[str, Any]:
    """Parse real Antigravity transcript.jsonl with 7-class checkpoints, strict D2 whitelist, epoch clearing, and honest idle anchor."""
    has_typed_rows = False
    non_empty_lines = 0
    total_user_turns = 0
    user_turns_since_cp = 0

    checkpoint_count = 0
    full_compact_count = 0
    micro_compact_count = 0
    unverified_compacts = 0
    context_epoch = 0
    compaction_pending = False
    last_compact_id = ""
    last_compact_kind = ""
    last_full_cp_epoch: Optional[float] = None

    exact_tokens: Optional[int] = None
    last_input_tokens: Optional[int] = None
    last_cache_read_tokens: Optional[int] = None
    last_cache_write_tokens: Optional[int] = None
    last_model_response_epoch: Optional[float] = None
    model_name = ""
    prev_model_norm = ""
    model_switched_recently = False

    d2_events: List[str] = []
    pending_cmds: List[Tuple[str, str]] = []
    recent_texts: List[str] = []
    recent_correction_count = 0
    output_token_history: List[int] = []
    calibration_candidates: List[Dict[str, Any]] = []
    detected_handoff_id = ""
    detected_handoff_snapshot = ""
    detected_language = ""

    try:
        with transcript_path.open("r", encoding="utf-8", errors="replace") as fh:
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

                if "type" in obj or "step_type" in obj:
                    has_typed_rows = True
                rtype = str(obj.get("type") or obj.get("step_type") or "").upper()

                if rtype == "USER_INPUT":
                    total_user_turns += 1
                    user_turns_since_cp += 1
                    utxt = _flatten_text_field(obj.get("content") or obj.get("text") or obj.get("user_input")).strip()
                    if utxt:
                        inner_utxt = _strip_antigravity_user_wrapper(utxt)
                        # Step-0 auto-binding detection on first 3 user turns
                        if total_user_turns <= 3 and not detected_handoff_id:
                            hid, snap = extract_handoff_pointer_from_text(inner_utxt)
                            if not hid and not snap and inner_utxt != utxt:
                                hid, snap = extract_handoff_pointer_from_text(utxt)
                            if hid or snap:
                                detected_handoff_id = hid
                                detected_handoff_snapshot = snap
                        # S2-6: Detect user language strictly from inner <USER_REQUEST> body when wrapped
                        lang_hint = detect_text_language(inner_utxt)
                        if lang_hint == "zh":
                            detected_language = "zh"
                        elif lang_hint and not detected_language:
                            detected_language = lang_hint
                        # S0-5: USER_INPUT prose NEVER feeds D1 dead-end matching (diagnostic D4 only)
                        low_u = inner_utxt.lower()
                        if len(inner_utxt) <= 120 and any(h in low_u for h in _SHORT_CORRECTION_HINTS):
                            recent_correction_count += 1
                    continue

                if rtype == "CHECKPOINT":
                    kind = _classify_antigravity_checkpoint(obj)
                    ep = parse_iso_epoch(obj.get("created_at") or obj.get("timestamp"))
                    if kind == CompactionKind.CHECKPOINT_ONLY.value:
                        checkpoint_count += 1
                    elif kind == CompactionKind.MICRO_COMPACT.value:
                        micro_compact_count += 1
                    else:
                        cp_id = str(
                            obj.get("id")
                            or obj.get("checkpoint_id")
                            or f"ag-cp-{line_no}-{obj.get('created_at') or obj.get('timestamp') or ''}"
                        )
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
                        user_turns_since_cp = 0
                        last_compact_id = cp_id
                        last_compact_kind = kind
                        if ep is not None:
                            last_full_cp_epoch = ep
                        # Bug #2 & S0-1 fix: open new context_epoch and clear stale pre-compaction tokens & trajectory state
                        exact_tokens = None
                        last_input_tokens = None
                        last_cache_read_tokens = None
                        last_cache_write_tokens = None
                        compaction_pending = True
                        d2_events.clear()
                        pending_cmds.clear()
                        recent_texts.clear()
                        recent_correction_count = 0
                        output_token_history.clear()
                    continue

                if rtype == "PLANNER_RESPONSE":
                    mdl = obj.get("model")
                    if isinstance(mdl, str) and mdl.strip():
                        new_norm = normalize_model_id(mdl)
                        if prev_model_norm and new_norm and new_norm != prev_model_norm:
                            model_switched_recently = True
                        else:
                            model_switched_recently = False
                        if new_norm:
                            prev_model_norm = new_norm
                        model_name = mdl.strip()

                    ep = parse_iso_epoch(obj.get("created_at") or obj.get("timestamp"))
                    if ep is not None:
                        last_model_response_epoch = ep

                    if (
                        "input_tokens" in obj
                        or "cache_read_tokens" in obj
                        or "cache_creation_input_tokens" in obj
                        or "cache_write_tokens" in obj
                    ):
                        try:
                            inp = int(obj.get("input_tokens") or 0)
                            cache_read = int(obj.get("cache_read_tokens") or 0)
                            cache_write = int(
                                obj.get("cache_write_tokens")
                                or obj.get("cache_creation_input_tokens")
                                or 0
                            )
                            total_in = inp + cache_read + cache_write
                            if total_in > 0:
                                exact_tokens = total_in
                                last_input_tokens = inp
                                last_cache_read_tokens = cache_read
                                last_cache_write_tokens = cache_write
                                compaction_pending = False
                        except (TypeError, ValueError):
                            pass

                    if "output_tokens" in obj:
                        try:
                            out_tok = int(obj.get("output_tokens") or 0)
                            if out_tok > 0:
                                output_token_history.append(out_tok)
                        except (TypeError, ValueError):
                            pass

                    # S0-5: PLANNER_RESPONSE natural-language prose NEVER feeds D1; ONLY whitelisted
                    # file-edit paths and executed shell commands enter `recent_texts`.
                    edit_sigs, new_pending_cmds = _extract_antigravity_d2_calls(obj)
                    if edit_sigs:
                        d2_events.extend(edit_sigs)
                        recent_texts.extend(edit_sigs)
                    if new_pending_cmds:
                        pending_cmds.extend(new_pending_cmds)
                        recent_texts.extend(cmd for _, cmd in new_pending_cmds)
                    continue

                if rtype in ("GENERIC", "TOOL_CALL", "TOOL_RESULT"):
                    tname = str(obj.get("tool_name") or obj.get("tool") or "").strip().lower()
                    # Direct edit record on GENERIC (requires whitelisted edit tool AND non-empty normalized path)
                    if tname in WRITE_EDIT_TOOL_NAMES:
                        norm_p = normalize_tool_path(
                            obj.get("path") or obj.get("Path") or obj.get("TargetFile") or obj.get("file_path")
                        )
                        if norm_p:
                            sig = f"edit:{norm_p}"
                            d2_events.append(sig)
                            recent_texts.append(sig)
                        continue

                    # Command execution result with explicit exit_code correlation
                    exit_code = _extract_generic_exit_code(obj)
                    if exit_code is not None:
                        call_id = str(obj.get("tool_call_id") or obj.get("call_id") or obj.get("id") or "").strip()
                        matched_cmd = ""
                        if call_id:
                            for idx_p, (pid, pcmd) in enumerate(pending_cmds):
                                if pid == call_id:
                                    matched_cmd = pcmd
                                    pending_cmds.pop(idx_p)
                                    break
                        if not matched_cmd and pending_cmds:
                            _, matched_cmd = pending_cmds.pop(0)
                        if not matched_cmd:
                            matched_cmd = normalize_tool_command(obj.get("command") or obj.get("CommandLine") or obj.get("cmd"))
                            if matched_cmd:
                                recent_texts.append(matched_cmd)
                        if matched_cmd:
                            fail_sig = f"cmd_fail:{matched_cmd}"
                            if exit_code != 0:
                                d2_events.append(fail_sig)
                            else:
                                # Successful command clears prior failures for this command so resolved retries don't linger
                                d2_events = [e for e in d2_events if e != fail_sig]
                        continue

                    # Direct command tool entry on GENERIC without exit_code
                    if tname in COMMAND_TOOL_NAMES:
                        norm_c = normalize_tool_command(obj.get("command") or obj.get("CommandLine") or obj.get("cmd"))
                        if norm_c:
                            recent_texts.append(norm_c)
                    # S0-5: NEVER feed arbitrary GENERIC / read-only tool output text into D1!
    except OSError:
        return {
            "has_telemetry": False,
            "estimated_turns": 0,
            "total_user_turns": 0,
            "checkpoint_count": 0,
            "full_compact_count": 0,
            "micro_compact_count": 0,
            "unverified_compacts": 0,
            "context_epoch": 0,
            "compaction_pending": False,
            "last_compact_id": "",
            "last_compact_kind": "",
            "last_full_cp_epoch": None,
            "exact_tokens": None,
            "last_input_tokens": None,
            "last_cache_read_tokens": None,
            "last_cache_write_tokens": None,
            "last_model_response_epoch": None,
            "model_name": "",
            "repeated_edit_or_cmd_count": 0,
            "recent_texts": [],
            "recent_correction_count": 0,
            "response_bloat_ratio": None,
            "calibration_candidates": [],
            "detected_handoff_id": "",
            "detected_handoff_snapshot": "",
            "detected_language": "",
        }

    if has_typed_rows:
        if full_compact_count > 0 and user_turns_since_cp > 0:
            est_turns = user_turns_since_cp
        else:
            est_turns = total_user_turns
    else:
        est_turns = non_empty_lines

    bloat_ratio: Optional[float] = None
    if len(output_token_history) >= 4:
        base_med = statistics.median(output_token_history[:-1])
        if base_med > 0:
            bloat_ratio = round(float(output_token_history[-1]) / float(base_med), 2)

    return {
        "has_telemetry": bool(non_empty_lines > 0),
        "estimated_turns": est_turns,
        "total_user_turns": total_user_turns,
        "checkpoint_count": checkpoint_count,
        "full_compact_count": full_compact_count,
        "micro_compact_count": micro_compact_count,
        "unverified_compacts": unverified_compacts,
        "context_epoch": context_epoch,
        "compaction_pending": compaction_pending,
        "last_compact_id": last_compact_id,
        "last_compact_kind": last_compact_kind,
        "last_full_cp_epoch": last_full_cp_epoch,
        "exact_tokens": exact_tokens,
        "last_input_tokens": last_input_tokens,
        "last_cache_read_tokens": last_cache_read_tokens,
        "last_cache_write_tokens": last_cache_write_tokens,
        "last_model_response_epoch": last_model_response_epoch,
        "model_name": model_name,
        "repeated_edit_or_cmd_count": count_max_repeated_recent(d2_events, window=8),
        "recent_texts": recent_texts[-12:],
        "recent_correction_count": recent_correction_count,
        "response_bloat_ratio": bloat_ratio,
        "calibration_candidates": calibration_candidates,
        "detected_handoff_id": detected_handoff_id,
        "detected_handoff_snapshot": detected_handoff_snapshot,
        "detected_language": detected_language,
    }


def scan_antigravity_session(
    conv_dir: Union[str, Path],
    *,
    now: Optional[float] = None,
    context_limit: Optional[int] = None,
) -> SessionScanResult:
    """Scan brain/<conv_id>/ for exact tokens, 7-class checkpoints, active media (potential), and honest idle_sec."""
    root = Path(conv_dir).expanduser()
    if not root.exists():
        raise FileNotFoundError(f"Antigravity conversation directory not found: {root}")

    ref_now = time.time() if now is None else float(now)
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
        parsed = _parse_antigravity_transcript(transcript_file)
    else:
        parsed = {
            "has_telemetry": False,
            "estimated_turns": 0,
            "total_user_turns": 0,
            "checkpoint_count": 0,
            "full_compact_count": 0,
            "micro_compact_count": 0,
            "unverified_compacts": 0,
            "context_epoch": 0,
            "compaction_pending": False,
            "last_compact_id": "",
            "last_compact_kind": "",
            "last_full_cp_epoch": None,
            "exact_tokens": None,
            "last_input_tokens": None,
            "last_cache_read_tokens": None,
            "last_cache_write_tokens": None,
            "last_model_response_epoch": None,
            "model_name": "",
            "repeated_edit_or_cmd_count": 0,
            "recent_texts": [],
            "recent_correction_count": 0,
            "response_bloat_ratio": None,
            "calibration_candidates": [],
            "detected_handoff_id": "",
            "detected_handoff_snapshot": "",
            "detected_language": "",
        }

    image_count = 0
    image_bytes = 0
    video_count = 0
    video_bytes = 0
    audio_count = 0
    audio_bytes = 0
    frame_count = 0
    archived_media_skipped = 0
    last_full_cp_epoch = parsed["last_full_cp_epoch"]

    for p, size, mtime, kind in media_candidates:
        if last_full_cp_epoch is not None and mtime < last_full_cp_epoch:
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

    model_name = parsed["model_name"]
    manual_limit = int(context_limit) if context_limit is not None else None
    if manual_limit is not None:
        resolved_limit = manual_limit
    else:
        preset_c, preset_a, _ = lookup_preset_window("antigravity", model_name)
        known = [x for x in (preset_c, preset_a) if x is not None and x > 0]
        resolved_limit = min(known) if known else 0

    exact_tokens = parsed["exact_tokens"]
    compaction_pending = bool(parsed["compaction_pending"])
    if compaction_pending:
        est_tokens = 0
        telemetry_confidence = "unknown"
    elif exact_tokens is not None:
        est_tokens = int(exact_tokens)
        telemetry_confidence = "exact"
    elif transcript_bytes > 0 or (image_count + video_count + audio_count) > 0:
        est_tokens = (transcript_bytes // 4) + (image_count * 1_600) + (video_count * 6_000)
        telemetry_confidence = "estimated"
    else:
        est_tokens = 0
        telemetry_confidence = "unknown"

    # Honest idle_sec strictly anchored to last completed PLANNER_RESPONSE.created_at
    last_resp_ep = parsed["last_model_response_epoch"]
    idle_sec: Optional[float] = (
        round(compute_idle_sec(last_resp_ep, now=ref_now), 2) if last_resp_ep is not None else None
    )

    has_telemetry = bool(
        parsed["has_telemetry"]
        or compaction_pending
        or (image_count + video_count + audio_count) > 0
    )

    notes: List[str] = []
    if compaction_pending:
        notes.append("Compaction just occurred; cleared pre-compaction token snapshot while awaiting next PLANNER_RESPONSE.")
    elif telemetry_confidence == "exact":
        lim_str = f"{resolved_limit:,}" if resolved_limit > 0 else "UNKNOWN"
        notes.append(
            f"Exact token telemetry from PLANNER_RESPONSE ({est_tokens:,} / {lim_str}"
            + (f", model={model_name}" if model_name else "")
            + ")."
        )
    if parsed["checkpoint_count"] > 0:
        notes.append(f"Observed {parsed['checkpoint_count']} non-compaction CHECKPOINT_ONLY savepoint(s).")
    if parsed["full_compact_count"] > 0:
        notes.append(f"Detected {parsed['full_compact_count']} genuine full compaction event(s).")
    if archived_media_skipped > 0:
        notes.append(f"Skipped {archived_media_skipped} pre-compaction archived media file(s).")
    if frame_count > 0:
        notes.append(f"Detected {frame_count} directory frame image(s) (evidence=potential).")
    if idle_sec is None:
        notes.append("No PLANNER_RESPONSE timestamp found; idle_sec & cache temperature are UNKNOWN.")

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
        estimated_turns=int(parsed["estimated_turns"]),
        estimated_context_tokens=est_tokens,
        context_limit=resolved_limit,
        idle_sec=idle_sec,
        last_modified_epoch=latest_mtime,
        notes=notes,
        compact_count=int(parsed["full_compact_count"]),
        total_user_turns=int(parsed["total_user_turns"]),
        model_name=model_name,
        telemetry_confidence=telemetry_confidence,
        provider="antigravity",
        token_semantics="disjoint",
        manual_context_limit=manual_limit,
        last_input_tokens=parsed["last_input_tokens"],
        last_cache_read_tokens=parsed["last_cache_read_tokens"],
        last_cache_write_tokens=parsed["last_cache_write_tokens"],
        last_model_response_epoch=last_resp_ep,
        telemetry_as_of=ref_now,
        checkpoint_count=int(parsed["checkpoint_count"]),
        full_compact_count=int(parsed["full_compact_count"]),
        micro_compact_count=int(parsed["micro_compact_count"]),
        unverified_compacts=int(parsed["unverified_compacts"]),
        last_compact_id=str(parsed["last_compact_id"]),
        last_compact_kind=str(parsed["last_compact_kind"]),
        context_epoch=int(parsed["context_epoch"]),
        compaction_pending=compaction_pending,
        media_evidence_level=MediaEvidenceLevel.POTENTIAL.value,
        repeated_edit_or_cmd_count=int(parsed["repeated_edit_or_cmd_count"]),
        recent_texts=list(parsed["recent_texts"]),
        recent_correction_count=int(parsed["recent_correction_count"]),
        response_bloat_ratio=parsed["response_bloat_ratio"],
        calibration_candidates=list(parsed["calibration_candidates"]),
        has_telemetry=has_telemetry,
        detected_handoff_id=str(parsed.get("detected_handoff_id") or ""),
        detected_handoff_snapshot=str(parsed.get("detected_handoff_snapshot") or ""),
        detected_language=str(parsed.get("detected_language") or ""),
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
            "x-antigravity-csrf-token": csrf_token,
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirectHandler())
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Antigravity RPC {endpoint} returned HTTP {exc.code}") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Antigravity RPC {endpoint} connection failed: {exc.reason}") from None


def _unwrap_conversation(resp: Any) -> Dict[str, Any]:
    if not isinstance(resp, dict):
        return {}
    if isinstance(resp.get("conversation"), dict):
        return resp["conversation"]
    return resp


def get_conversation(
    conversation_id: str,
    *,
    ls_address: Optional[str] = None,
    csrf_token: Optional[str] = None,
    rpc_caller: Optional[Callable[[str, str, Dict[str, Any], str], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Read a conversation's metadata, annotations, and run state via product.v1.ConversationService/GetConversation."""
    addr = ls_address or os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    token = csrf_token or os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if not addr or not token:
        raise RuntimeError("Missing ANTIGRAVITY_LS_ADDRESS or ANTIGRAVITY_CSRF_TOKEN environment variables.")
    safe_addr = _assert_loopback_address(addr)
    caller = rpc_caller or _rpc_post
    resp = caller(safe_addr, GET_CONVERSATION_ENDPOINT, {"conversationId": str(conversation_id)}, token)
    return _unwrap_conversation(resp)


def create_pinned_handoff_conversation(
    *,
    title: str,
    seed_prompt: str,
    workspace_uri: Optional[str] = None,
    project_id: Optional[str] = None,
    model: Optional[str] = None,
    tags: Optional[Sequence[str]] = None,
    pinned: Optional[bool] = None,
    pin_mode: str = "auto",
    source_retire: str = "mark",
    source_conversation_id: Optional[str] = None,
    ls_address: Optional[str] = None,
    csrf_token: Optional[str] = None,
    dry_run: bool = False,
    rpc_caller: Optional[Callable[[str, str, Dict[str, Any], str], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Create a fresh takeover window via product.v1.ConversationService with safe pin inheritance & source retirement.

    Atomic ordering guarantees:
    1. Inspect source conversation (`GetConversation`) to check `pinned`, `conversationGroupId`, `title`, `tags`, `projectId`.
    2. Create new window (`CreateConversation` with `prompt: [{"text": seed_prompt}]`).
    3. Apply pin/group annotations (`UpdateConversation` with `annotations: {...}`) ONLY per `pin_mode`
       (`auto`: inherit source `pinned == True`; `always`: pin; `never`: leave unpinned), and read back
       via `GetConversation` to verify!
    4. ONLY after new window creation AND pin verification succeed, retire the source window (`mark`,
       `archive`, `unpin-only`, or `none`) and read back via `GetConversation` to verify.
    Never calls DeleteConversation; never exposes CSRF tokens; enforces loopback-only RPC.
    """
    eff_pin_mode = (pin_mode or "auto").strip().lower()
    if pinned is True and eff_pin_mode == "auto":
        eff_pin_mode = "always"
    elif pinned is False and eff_pin_mode == "auto":
        eff_pin_mode = "never"
    if eff_pin_mode not in VALID_PIN_MODES:
        raise ValueError(f"Invalid pin_mode {pin_mode!r}; expected one of {VALID_PIN_MODES}.")

    eff_retire = (source_retire or "mark").strip().lower()
    if eff_retire not in VALID_SOURCE_RETIRES:
        raise ValueError(f"Invalid source_retire {source_retire!r}; expected one of {VALID_SOURCE_RETIRES}.")

    addr = ls_address or os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    token = csrf_token or os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    src_id = (
        str(source_conversation_id).strip()
        if source_conversation_id is not None
        else os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
    )
    proj_id = (
        str(project_id).strip()
        if project_id is not None
        else os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip()
    )

    create_payload: Dict[str, Any] = {
        "title": title,
        "prompt": [{"text": seed_prompt}],
    }
    if proj_id:
        create_payload["projectId"] = proj_id
    if model:
        create_payload["model"] = model
    if tags:
        clean_tags = [str(t).strip() for t in tags if str(t).strip()]
        if clean_tags:
            create_payload["tags"] = clean_tags

    if dry_run:
        if addr:
            _assert_loopback_address(addr)
        return {
            "dry_run": True,
            "configured": bool(addr and token),
            "create_endpoint": CREATE_CONVERSATION_ENDPOINT,
            "get_endpoint": GET_CONVERSATION_ENDPOINT,
            "update_endpoint": UPDATE_CONVERSATION_ENDPOINT,
            "pin_mode": eff_pin_mode,
            "source_retire": eff_retire,
            "source_conversation_id": src_id,
            "project_id": proj_id,
            "pinned": eff_pin_mode == "always",
            "title": title,
            "model": model or "",
            "seed_prompt": seed_prompt,
            "create_payload": create_payload,
        }

    if not addr or not token:
        raise RuntimeError(
            "Missing ANTIGRAVITY_LS_ADDRESS or ANTIGRAVITY_CSRF_TOKEN environment variables. "
            "Export both variables in your local shell or copy the pointer seed manually."
        )

    safe_addr = _assert_loopback_address(addr)
    caller = rpc_caller or _rpc_post

    # Step 1: Read source conversation (if known) before creating new window
    src_was_pinned = False
    src_group_id = ""
    src_title = ""
    src_tags: List[str] = []
    if src_id:
        src_raw = caller(safe_addr, GET_CONVERSATION_ENDPOINT, {"conversationId": src_id}, token)
        src_conv = _unwrap_conversation(src_raw)
        src_ann = src_conv.get("annotations") if isinstance(src_conv.get("annotations"), dict) else {}
        src_meta = src_conv.get("metadata") if isinstance(src_conv.get("metadata"), dict) else {}
        src_state = src_conv.get("state") if isinstance(src_conv.get("state"), dict) else {}
        src_was_pinned = bool(src_ann.get("pinned", False))
        src_group_id = str(src_ann.get("conversationGroupId") or "").strip()
        src_title = str(src_ann.get("title") or src_state.get("summary") or "").strip()
        if isinstance(src_ann.get("tags"), list):
            src_tags = [str(t).strip() for t in src_ann["tags"] if isinstance(t, str) and t.strip()]
        if not proj_id and isinstance(src_meta.get("projectId"), str) and src_meta["projectId"].strip():
            proj_id = src_meta["projectId"].strip()
            create_payload["projectId"] = proj_id

    if eff_pin_mode == "always":
        should_pin_new = True
    elif eff_pin_mode == "never":
        should_pin_new = False
    else:
        should_pin_new = src_was_pinned

    # Step 2: Create new conversation FIRST (if this fails, source window is NEVER touched)
    created_raw = caller(safe_addr, CREATE_CONVERSATION_ENDPOINT, create_payload, token)
    created_conv = _unwrap_conversation(created_raw)
    conv_id = str(
        created_conv.get("id")
        or created_raw.get("conversationId")
        or created_raw.get("conversation_id")
        or created_raw.get("id")
        or ""
    ).strip()
    if not conv_id:
        raise RuntimeError(
            "Antigravity CreateConversation returned no conversation ID; source conversation left untouched."
        )

    # Step 3: Apply pin/group annotations (if needed) + ALWAYS read-back verify via GetConversation
    # S1-8: catch any Step 3 exception so `conv_id` is NEVER lost and source window is NEVER touched!
    new_annotations: Dict[str, Any] = {}
    if should_pin_new:
        new_annotations["pinned"] = True
    if src_group_id:
        new_annotations["conversationGroupId"] = src_group_id

    update_ack = False
    new_verified = True
    new_pinned_actual = False
    inherited_group_actual = ""

    try:
        if new_annotations:
            upd_resp = caller(
                safe_addr,
                UPDATE_CONVERSATION_ENDPOINT,
                {"conversationId": conv_id, "annotations": new_annotations},
                token,
            )
            upd_conv = _unwrap_conversation(upd_resp)
            update_ack = bool(
                isinstance(upd_resp, dict)
                and (upd_conv.get("id") or upd_resp.get("conversationId") or upd_conv.get("annotations"))
            )
        verify_raw = caller(safe_addr, GET_CONVERSATION_ENDPOINT, {"conversationId": conv_id}, token)
        verify_conv = _unwrap_conversation(verify_raw)
        verify_ann = verify_conv.get("annotations") if isinstance(verify_conv.get("annotations"), dict) else {}
        if not verify_conv or (verify_conv.get("id") and str(verify_conv["id"]) != conv_id):
            new_verified = False
        new_pinned_actual = bool(verify_ann.get("pinned", False))
        inherited_group_actual = str(verify_ann.get("conversationGroupId") or "").strip()
        if should_pin_new and not new_pinned_actual:
            new_verified = False
        if src_group_id and inherited_group_actual != src_group_id:
            new_verified = False
    except Exception as exc:
        return {
            "dry_run": False,
            "spawn_status": "post_create_error",
            "conversation_id": conv_id,
            "title": title,
            "model": model or "",
            "project_id": proj_id,
            "pin_mode": eff_pin_mode,
            "source_retire": eff_retire,
            "pinned": new_pinned_actual,
            "new_window_verified": False,
            "inherited_group_id": inherited_group_actual,
            "update_ack": update_ack,
            "source_conversation_id": src_id,
            "source_was_pinned": src_was_pinned,
            "source_retired": False,
            "source_retired_verified": False,
            "source_annotations_applied": {},
            "error": f"Post-create update/verification failed (new window created, source untouched): {exc}",
        }

    if not new_verified:
        return {
            "dry_run": False,
            "spawn_status": "pin_verification_failed",
            "conversation_id": conv_id,
            "title": title,
            "model": model or "",
            "project_id": proj_id,
            "pin_mode": eff_pin_mode,
            "source_retire": eff_retire,
            "pinned": new_pinned_actual,
            "new_window_verified": False,
            "inherited_group_id": inherited_group_actual,
            "update_ack": update_ack,
            "source_conversation_id": src_id,
            "source_was_pinned": src_was_pinned,
            "source_retired": False,
            "source_retired_verified": False,
            "source_annotations_applied": {},
            "error": "New window pin/group verification failed via GetConversation; source window left untouched.",
        }

    # Step 4: Retire source conversation ONLY after new window creation + verification succeeded
    source_retired = False
    source_retired_verified = False
    retire_annotations: Dict[str, Any] = {}

    if src_id and src_id != conv_id and eff_retire != "none":
        if eff_retire == "unpin-only":
            if src_was_pinned:
                retire_annotations["pinned"] = False
        else:
            if src_was_pinned:
                retire_annotations["pinned"] = False
            base_title = src_title or title
            if "[已交接]" not in base_title:
                retire_annotations["title"] = f"{base_title} [已交接]"
            merged_tags = list(src_tags)
            if "handed-off" not in merged_tags:
                merged_tags.append("handed-off")
            retire_annotations["tags"] = merged_tags
            if eff_retire == "archive":
                retire_annotations["archived"] = True

        if retire_annotations:
            caller(
                safe_addr,
                UPDATE_CONVERSATION_ENDPOINT,
                {"conversationId": src_id, "annotations": retire_annotations},
                token,
            )
            source_retired = True
            # Read-back verify retired source annotations
            src_verify_raw = caller(
                safe_addr, GET_CONVERSATION_ENDPOINT, {"conversationId": src_id}, token
            )
            src_verify_conv = _unwrap_conversation(src_verify_raw)
            src_verify_ann = (
                src_verify_conv.get("annotations")
                if isinstance(src_verify_conv.get("annotations"), dict)
                else {}
            )
            checks_ok = True
            if "pinned" in retire_annotations and bool(src_verify_ann.get("pinned", False)) != bool(retire_annotations["pinned"]):
                checks_ok = False
            if "archived" in retire_annotations and bool(src_verify_ann.get("archived", False)) != bool(retire_annotations["archived"]):
                checks_ok = False
            if "title" in retire_annotations and str(src_verify_ann.get("title") or "") != retire_annotations["title"]:
                checks_ok = False
            if "tags" in retire_annotations:
                actual_tags = src_verify_ann.get("tags")
                if not isinstance(actual_tags, list) or "handed-off" not in actual_tags:
                    checks_ok = False
            source_retired_verified = checks_ok

    return {
        "dry_run": False,
        "spawn_status": "spawned",
        "conversation_id": conv_id,
        "title": title,
        "model": model or "",
        "project_id": proj_id,
        "pin_mode": eff_pin_mode,
        "source_retire": eff_retire,
        "pinned": new_pinned_actual,
        "new_window_verified": new_verified,
        "inherited_group_id": inherited_group_actual,
        "update_ack": update_ack,
        "source_conversation_id": src_id,
        "source_was_pinned": src_was_pinned,
        "source_retired": source_retired,
        "source_retired_verified": source_retired_verified,
        "source_annotations_applied": retire_annotations,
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

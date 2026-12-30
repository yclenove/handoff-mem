"""Native adapter for Claude Code (~/.claude/projects/, Hooks, and 400K/200K/1M auto-compact alignment)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from handoff_mem.adapters.base import (
    COMMAND_TOOL_NAMES,
    WRITE_EDIT_TOOL_NAMES,
    SessionScanResult,
    compute_idle_sec,
    count_max_repeated_recent,
    detect_text_language,
    extract_handoff_pointer_from_text,
    format_hook_command,
    normalize_tool_command,
    normalize_tool_path,
    parse_iso_epoch,
    safe_mtime,
)
from handoff_mem.capabilities import lookup_preset_window, normalize_model_id
from handoff_mem.models import CompactionKind, MediaEvidenceLevel

CLAUDE_DEFAULT_AUTO_COMPACT_LIMIT = 400_000
CLAUDE_HOOK_STDOUT_SAFE_CHARS = 9_000  # Stay safely under Claude Code's 10,000-char stdout cap
CLAUDE_MCP_ADD_COMMAND = "claude mcp add handoff-mem -- handoff-mem-mcp"

CLAUDE_FULL_COMPACT_SUBTYPES = frozenset(
    {"compact_boundary", "compact", "auto_compact", "manual_compact"}
)
CLAUDE_MICRO_COMPACT_SUBTYPES = frozenset({"microcompact_boundary", "microcompact", "micro_compact"})


def default_claude_projects_dir(home_dir: Optional[Union[str, Path]] = None) -> Path:
    base = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    return base / ".claude" / "projects"


def scan_claude_session(
    jsonl_path: Union[str, Path],
    *,
    now: Optional[float] = None,
    context_limit: Optional[int] = None,
) -> SessionScanResult:
    """Scan a Claude Code session JSONL file for exact usage, full vs micro compacts, measured media, and honest idle_sec."""
    path = Path(jsonl_path).expanduser()
    if not path.exists():
        raise FileNotFoundError(f"Claude Code transcript not found: {path}")

    ref_now = time.time() if now is None else float(now)
    st = path.stat()
    size = int(st.st_size)

    active_turns = 0
    total_user_turns = 0
    full_compact_count = 0
    micro_compact_count = 0
    unverified_compacts = 0
    context_epoch = 0
    compaction_pending = False
    last_compact_id = ""
    last_compact_kind = ""

    active_image_count = 0
    active_image_bytes = 0
    exact_tokens: Optional[int] = None
    last_input_tokens: Optional[int] = None
    last_cache_read_tokens: Optional[int] = None
    last_cache_write_tokens: Optional[int] = None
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
    real_user_msg_count = 0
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
            if rtype == "system":
                subtype = str(obj.get("subtype", "")).strip().lower()
                if subtype in CLAUDE_MICRO_COMPACT_SUBTYPES:
                    # Microcompact trims tool outputs locally; do NOT increment full_compact_count or wipe active media!
                    micro_compact_count += 1
                    continue
                if subtype in CLAUDE_FULL_COMPACT_SUBTYPES:
                    trigger = str(
                        obj.get("trigger")
                        or (obj.get("compactMetadata") or {}).get("trigger")
                        or ""
                    ).strip().lower()
                    kind = (
                        CompactionKind.COMPACT_MANUAL.value
                        if (subtype == "manual_compact" or trigger == "manual")
                        else CompactionKind.COMPACT_AUTO.value
                    )
                    cp_id = str(
                        obj.get("uuid")
                        or obj.get("id")
                        or f"cc-cp-{line_no}-{obj.get('timestamp') or ''}"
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
                    last_compact_id = cp_id
                    last_compact_kind = kind
                    active_turns = 0
                    active_image_count = 0
                    active_image_bytes = 0
                    # Clear pre-compaction tokens until next real assistant usage arrives
                    exact_tokens = None
                    last_input_tokens = None
                    last_cache_read_tokens = None
                    last_cache_write_tokens = None
                    compaction_pending = True
                    d2_events.clear()
                    pending_cmds.clear()
                    recent_texts.clear()
                continue

            msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
            is_synthetic = False
            if rtype == "assistant":
                mdl = msg.get("model")
                is_synthetic = isinstance(mdl, str) and mdl.strip().lower() == "<synthetic>"
                if isinstance(mdl, str) and mdl.strip() and not is_synthetic:
                    new_norm = normalize_model_id(mdl)
                    model_switched_recently = bool(prev_model_norm and new_norm and new_norm != prev_model_norm)
                    if new_norm:
                        prev_model_norm = new_norm
                    model_name = mdl.strip()

                if not is_synthetic:
                    ep = parse_iso_epoch(obj.get("timestamp") or obj.get("created_at"))
                    if ep is not None:
                        last_model_response_epoch = ep

                usage = msg.get("usage")
                if isinstance(usage, dict) and not is_synthetic:
                    try:
                        inp = int(usage.get("input_tokens") or 0)
                        cc_create = int(usage.get("cache_creation_input_tokens") or 0)
                        cc_read = int(usage.get("cache_read_input_tokens") or 0)
                        total_in = inp + cc_create + cc_read
                        if total_in > 0:
                            exact_tokens = total_in
                            last_input_tokens = inp
                            last_cache_read_tokens = cc_read
                            last_cache_write_tokens = cc_create
                            compaction_pending = False
                    except (TypeError, ValueError):
                        pass

            if rtype == "user":
                total_user_turns += 1
                active_turns += 1
                # S2-6: Skip isMeta and pure tool_result rows when counting the first 3 real user messages
                is_meta_row = bool(obj.get("isMeta"))
                u_content = msg.get("content")
                u_text_parts: List[str] = []
                is_only_tool_result = False
                if isinstance(u_content, str):
                    u_text_parts.append(u_content)
                elif isinstance(u_content, list):
                    has_tr = False
                    for blk in u_content:
                        if not isinstance(blk, dict):
                            continue
                        bt = str(blk.get("type", "")).lower()
                        if bt == "text":
                            t = blk.get("text")
                            if isinstance(t, str) and t.strip():
                                u_text_parts.append(t)
                        elif bt == "tool_result":
                            has_tr = True
                    if has_tr and not u_text_parts:
                        is_only_tool_result = True
                u_joined = "\n".join(u_text_parts).strip()
                if u_joined and not is_meta_row and not is_only_tool_result:
                    real_user_msg_count += 1
                    if real_user_msg_count <= 3 and not detected_handoff_id:
                        hid, snap = extract_handoff_pointer_from_text(u_joined)
                        if hid or snap:
                            detected_handoff_id = hid
                            detected_handoff_snapshot = snap
                    lang_hint = detect_text_language(u_joined)
                    if lang_hint == "zh":
                        detected_language = "zh"
                    elif lang_hint and not detected_language:
                        detected_language = lang_hint
            elif rtype == "assistant" and not is_synthetic:
                active_turns += 1

            if rtype == "user" or (rtype == "assistant" and not is_synthetic):
                content = msg.get("content")
                # S0-5: Never feed chat prose (string content or text blocks) into D1;
                # ONLY whitelisted mutating tool_use calls (edit paths & shell commands) enter `recent_texts`.
                if isinstance(content, list):
                    for block in content:
                        if not isinstance(block, dict):
                            continue
                        btype = str(block.get("type", "")).lower()
                        if btype == "image":
                            active_image_count += 1
                            src = block.get("source") if isinstance(block.get("source"), dict) else {}
                            data_str = str(src.get("data", ""))
                            active_image_bytes += (len(data_str) * 3) // 4 if data_str else 256 * 1024
                        elif btype == "tool_use":
                            tname = str(block.get("name") or "").strip().lower()
                            inp_obj = block.get("input") if isinstance(block.get("input"), dict) else {}
                            if tname in WRITE_EDIT_TOOL_NAMES:
                                norm_p = normalize_tool_path(
                                    inp_obj.get("file_path") or inp_obj.get("path") or inp_obj.get("target_file") or inp_obj.get("Path")
                                )
                                if norm_p:
                                    sig = f"edit:{norm_p}"
                                    d2_events.append(sig)
                                    recent_texts.append(sig)
                            elif tname in COMMAND_TOOL_NAMES:
                                norm_c = normalize_tool_command(
                                    inp_obj.get("command") or inp_obj.get("cmd") or inp_obj.get("CommandLine")
                                )
                                if norm_c:
                                    tid = str(block.get("id") or "").strip()
                                    if tid:
                                        pending_cmds[tid] = norm_c
                                    recent_texts.append(norm_c)
                        elif btype == "tool_result" and rtype == "user":
                            tid = str(block.get("tool_use_id") or "").strip()
                            if tid and tid in pending_cmds:
                                matched_cmd = pending_cmds.pop(tid)
                                fail_sig = f"cmd_fail:{matched_cmd}"
                                if block.get("is_error") is True:
                                    d2_events.append(fail_sig)
                                else:
                                    d2_events = [e for e in d2_events if e != fail_sig]

    manual_limit = int(context_limit) if context_limit is not None else None
    if manual_limit is not None:
        resolved_limit = manual_limit
    else:
        preset_c, preset_a, _ = lookup_preset_window("claude-code", model_name)
        known = [x for x in (preset_c, preset_a) if x is not None and x > 0]
        resolved_limit = min(known) if known else CLAUDE_DEFAULT_AUTO_COMPACT_LIMIT

    # Honest idle_sec anchored strictly to real assistant response timestamp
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
        est_tokens = max(0, (size - active_image_bytes) // 4) + active_image_count * 1_600
        telemetry_confidence = "estimated"
    else:
        est_tokens = 0
        telemetry_confidence = "unknown"

    notes = [
        f"Aligned with Claude Code auto-compact limit ({resolved_limit:,} tokens).",
        f"Hook stdout budget capped at {CLAUDE_HOOK_STDOUT_SAFE_CHARS} chars to avoid 10K truncation.",
    ]
    if compaction_pending:
        notes.append("Compaction just occurred; awaiting next assistant usage record.")
    elif telemetry_confidence == "exact":
        notes.append(
            f"Exact token telemetry from assistant message.usage ({est_tokens:,} / {resolved_limit:,}"
            + (f", model={model_name}" if model_name else "")
            + ")."
        )
    if full_compact_count > 0:
        notes.append(f"Detected {full_compact_count} full compact boundary event(s).")
    if micro_compact_count > 0:
        notes.append(f"Detected {micro_compact_count} local microcompact event(s) (excluded from full compact chain).")
    if idle_sec is None:
        notes.append("No assistant response timestamp found; idle_sec & cache temperature are UNKNOWN.")

    return SessionScanResult(
        harness="claude-code",
        session_id=path.stem,
        path=str(path),
        total_bytes=size,
        transcript_bytes=size,
        image_count=active_image_count,
        image_bytes=active_image_bytes,
        video_count=0,
        video_bytes=0,
        audio_count=0,
        audio_bytes=0,
        estimated_turns=active_turns,
        estimated_context_tokens=est_tokens,
        context_limit=resolved_limit,
        idle_sec=idle_sec,
        last_modified_epoch=st.st_mtime,
        notes=notes,
        compact_count=full_compact_count,
        total_user_turns=total_user_turns,
        model_name=model_name,
        telemetry_confidence=telemetry_confidence,
        provider="anthropic",
        token_semantics="disjoint",
        manual_context_limit=manual_limit,
        last_input_tokens=last_input_tokens,
        last_cache_read_tokens=last_cache_read_tokens,
        last_cache_write_tokens=last_cache_write_tokens,
        last_model_response_epoch=last_model_response_epoch,
        telemetry_as_of=ref_now,
        full_compact_count=full_compact_count,
        micro_compact_count=micro_compact_count,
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


def scan_latest_claude_session(
    projects_dir: Optional[Union[str, Path]] = None,
    *,
    now: Optional[float] = None,
    context_limit: Optional[int] = None,
) -> Optional[SessionScanResult]:
    """Locate and scan the latest Claude Code JSONL under ~/.claude/projects/."""
    root = Path(projects_dir).expanduser() if projects_dir else default_claude_projects_dir()
    if not root.exists():
        return None
    files = list(root.rglob("*.jsonl"))
    if not files:
        return None
    files.sort(key=safe_mtime, reverse=True)
    return scan_claude_session(files[0], now=now, context_limit=context_limit)


def generate_claude_mcp_config(
    db_path: Optional[str] = None,
    *,
    mcp_command: str = "handoff-mem-mcp",
    workspace: Optional[str] = None,
) -> Dict[str, Any]:
    """Generate project-level .mcp.json entry for Claude Code (separate from ~/.claude/settings.json)."""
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


def generate_claude_hooks_config(
    *,
    cli_command: str = "handoff-mem",
    role: str = "auto",
    workspace: Optional[str] = None,
    max_chars: int = CLAUDE_HOOK_STDOUT_SAFE_CHARS,
) -> Dict[str, Any]:
    """Generate hooks-only PreCompact, Stop, and SessionStart snippet for ~/.claude/settings.json.

    Keeps mcpServers out of settings.json (use .mcp.json or `claude mcp add`),
    delegates live telemetry & event-driven deduplication to `handoff-mem hook`,
    and never writes CLAUDE.md into project subdirs.
    """
    ws_args = ["--workspace", str(workspace)] if workspace else []
    pre_compact_cmd = format_hook_command(
        cli_command,
        ["hook", "--harness", "claude-code", "--event", "PreCompact", "--role", role] + ws_args,
    )
    stop_cmd = format_hook_command(
        cli_command,
        ["hook", "--harness", "claude-code", "--event", "Stop", "--role", role] + ws_args,
    )
    session_start_cmd = format_hook_command(
        cli_command,
        [
            "hook",
            "--harness",
            "claude-code",
            "--event",
            "SessionStart",
            "--role",
            role,
            "--max-chars",
            str(max_chars),
        ]
        + ws_args,
    )
    return {
        "hooks": {
            "PreCompact": [
                {
                    "matcher": "auto",
                    "hooks": [
                        {
                            "type": "command",
                            "command": pre_compact_cmd,
                        }
                    ],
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
            "SessionStart": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": session_start_cmd,
                        }
                    ]
                }
            ],
        }
    }

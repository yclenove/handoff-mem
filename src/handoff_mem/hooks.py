"""Cross-harness event-driven session sentinel and SessionStart cold-memory wakeup hook engine (v0.3.1).

Key guarantees:
- Strictly fail-open: any error or malformed input yields `{}` with exit code 0.
- Uses the unified `runtime.evaluate_runtime_session()` pipeline + transactional SQLite `NotificationStore`
  (no 15m/5-turn polling cooldown, no JSON race conditions, no cross-session Codex fallback).
- Emits ONLY on genuine state transitions (GREEN->YELLOW, YELLOW->RED, first >=95% per epoch,
  NEXT_STEP_OVERFLOW, new full compaction, new fact conflict, Freeze release, or drift escalation).
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from handoff_mem.adapters.antigravity import scan_antigravity_session
from handoff_mem.adapters.base import SessionScanResult
from handoff_mem.adapters.claude_code import (
    CLAUDE_HOOK_STDOUT_SAFE_CHARS,
    scan_claude_session,
)
from handoff_mem.adapters.codex_cli import (
    default_codex_sessions_dir,
    find_codex_session_by_id,
    scan_codex_session,
    scan_latest_codex_session,
)
from handoff_mem.cold_db import ColdDB
from handoff_mem.config import ResolvedPolicy, resolve_effective_policy
from handoff_mem.drift import get_active_scopes
from handoff_mem.models import Action, Phase, PolicyDecision, Zone
from handoff_mem.notifications import NotificationDecision
from handoff_mem.runtime import evaluate_runtime_session

# Retained constants for CLI backwards compatibility (legacy flags accepted as deprecated no-ops)
DEFAULT_HOOK_COOLDOWN_SEC = 0
DEFAULT_HOOK_MIN_TURN_DELTA = 0
DEFAULT_ANTIGRAVITY_MAX_CHARS = 1_500
DEFAULT_OTHER_MAX_CHARS = 2_000

_HARNESS_MAP: Dict[str, str] = {
    "antigravity": "antigravity",
    "agy": "antigravity",
    "claude-code": "claude-code",
    "claude": "claude-code",
    "claude_code": "claude-code",
    "codex": "codex",
    "codex-cli": "codex",
    "codex_cli": "codex",
    "cursor": "cursor",
}


def _normalize_harness(harness: str) -> str:
    key = (harness or "").strip().lower()
    return _HARNESS_MAP.get(key, key or "antigravity")


def _infer_event(event: str, payload: Dict[str, Any]) -> str:
    if event and event.strip().lower() != "auto":
        return event.strip()
    for key in ("hookEventName", "hook_event_name", "event"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _infer_workspace(workspace: Optional[Union[str, Path]], payload: Dict[str, Any]) -> Path:
    if workspace:
        return Path(workspace).expanduser().resolve()
    ws_paths = payload.get("workspacePaths") or payload.get("workspace_paths")
    if isinstance(ws_paths, list) and ws_paths:
        first = ws_paths[0]
        if isinstance(first, str) and first.strip():
            return Path(first).expanduser().resolve()
    elif isinstance(ws_paths, str) and ws_paths.strip():
        return Path(ws_paths).expanduser().resolve()
    for key in ("workspace", "cwd"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return Path(val).expanduser().resolve()
    return Path.cwd().resolve()


def _is_truthy_flag(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    if isinstance(val, str):
        return val.strip().lower() in ("true", "1", "yes")
    return False


def _is_subagent_or_loop(harness: str, payload: Dict[str, Any]) -> bool:
    """Return True when hook should exit silently to avoid subagent noise or stop-hook infinite loops."""
    if harness == "antigravity":
        root_id = payload.get("rootConversationId") or payload.get("root_conversation_id")
        conv_id = payload.get("conversationId") or payload.get("conversation_id")
        if root_id and conv_id and str(conv_id) != str(root_id):
            return True
    elif harness == "claude-code":
        if _is_truthy_flag(payload.get("stop_hook_active")):
            return True
    elif harness == "codex":
        if _is_truthy_flag(payload.get("stop_hook_active")):
            return True
        if _is_truthy_flag(payload.get("is_subagent")) or _is_truthy_flag(payload.get("isSubagent")):
            return True
        parent_tid = payload.get("parent_thread_id") or payload.get("parentThreadId")
        tid = payload.get("thread_id") or payload.get("threadId")
        if parent_tid and (not tid or str(parent_tid) != str(tid)):
            return True
    elif harness == "cursor":
        try:
            if int(payload.get("loop_count") or 0) > 0:
                return True
        except (TypeError, ValueError):
            pass
    return False


def _default_max_chars(harness: str, explicit_max_chars: Optional[int]) -> int:
    if explicit_max_chars is not None and explicit_max_chars > 0:
        return int(explicit_max_chars)
    if harness == "antigravity":
        return DEFAULT_ANTIGRAVITY_MAX_CHARS
    if harness == "claude-code":
        return CLAUDE_HOOK_STDOUT_SAFE_CHARS
    return DEFAULT_OTHER_MAX_CHARS


def _truncate_text(text: str, max_chars: int) -> str:
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    if max_chars <= 3:
        return text[:max_chars]
    return text[: max_chars - 1].rstrip() + "…"


def _handle_session_start(
    harness: str,
    workspace: Path,
    max_chars: int,
    *,
    session_id: str = "",
    home_dir: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Scope-First cold memory wakeup on SessionStart (zero cross-department contamination).

    When a shared workspace ColdDB holds >1 distinct active scopes and the current session has no
    bound scope yet, stays strictly silent `{}` rather than leaking another studio's decisions.
    """
    db_path = workspace / ".handoff-mem" / "memory.sqlite3"
    if not db_path.exists():
        return {}

    eff_scope: Optional[str] = None
    try:
        pol = resolve_effective_policy(
            workspace=workspace,
            home_dir=home_dir,
            db_path=db_path,
            harness=harness,
            session_id=session_id,
        )
        if pol.scope:
            eff_scope = pol.scope
    except Exception:
        eff_scope = None

    # P0-1 Scope-First guardrail: multi-scope shared workspace + unbound session -> stay silent!
    if eff_scope is None:
        active_scopes = get_active_scopes(db_path)
        if len(active_scopes) > 1:
            return {}

    try:
        with ColdDB(db_path) as db:
            items = db.search(
                query="",
                scope=eff_scope,
                kinds=["decision", "dead_end"],
                include_history=False,
                limit=5,
            )
    except Exception:
        return {}

    if not items:
        return {}

    scope_note = f" (scope={eff_scope})" if eff_scope else ""
    header = f"[handoff-mem] Active Cold Memory Wakeup{scope_note} (locked decisions & dead-end red lines):"
    footer = "Use `memory_detail` / `memory_search` to inspect full context on demand."
    lines: List[str] = [header]
    for it in items:
        snippet = " ".join(it.body.split())
        if len(snippet) > 140:
            snippet = snippet[:137] + "..."
        line = f"- #{it.id} [{it.kind}][{it.scope}] {it.display_title}: {snippet}"
        candidate = "\n".join(lines + [line, footer])
        if len(candidate) > max_chars:
            if len(lines) == 1:
                lines.append(_truncate_text(line, max(40, max_chars - len(header) - len(footer) - 4)))
            break
        lines.append(line)
    lines.append(footer)
    context_text = _truncate_text("\n".join(lines), max_chars)

    if harness == "antigravity":
        return {"injectSteps": [{"systemMessage": {"systemMessage": context_text}}]}
    if harness == "claude-code":
        return {
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "additionalContext": context_text,
            }
        }
    return {"additionalContext": context_text}


def _resolve_antigravity_conv_dir(payload: Dict[str, Any]) -> Optional[Path]:
    art = payload.get("artifactDirectoryPath") or payload.get("artifact_directory_path")
    if isinstance(art, str) and art.strip():
        p = Path(art).expanduser()
        if p.exists():
            return p
    tp = payload.get("transcriptPath") or payload.get("transcript_path")
    if isinstance(tp, str) and tp.strip():
        tp_path = Path(tp).expanduser()
        if (
            len(tp_path.parents) >= 3
            and tp_path.parent.name.lower() == "logs"
            and tp_path.parents[1].name.lower() == ".system_generated"
        ):
            cand = tp_path.parents[2]
            if cand.exists():
                return cand
        if tp_path.parent.exists():
            return tp_path.parent
    return None


def _scan_session_for_hook(
    harness: str,
    payload: Dict[str, Any],
    *,
    now: Optional[float] = None,
    home_dir: Optional[Union[str, Path]] = None,
) -> Optional[SessionScanResult]:
    """Locate and scan the active session transcript for the invoking harness without cross-session fallback."""
    model_hint = str(payload.get("modelName") or payload.get("model") or "").strip()

    if harness == "antigravity":
        conv_dir = _resolve_antigravity_conv_dir(payload)
        if conv_dir is None:
            return None
        scan = scan_antigravity_session(conv_dir, now=now)
        if model_hint and not scan.model_name:
            scan.model_name = model_hint
        conv_id = str(payload.get("conversationId") or payload.get("conversation_id") or "").strip()
        if conv_id:
            scan.session_id = conv_id
        return scan

    if harness == "claude-code":
        tp = payload.get("transcript_path") or payload.get("transcriptPath")
        if not isinstance(tp, str) or not tp.strip():
            return None
        tp_path = Path(tp).expanduser()
        if not tp_path.exists():
            return None
        scan = scan_claude_session(tp_path, now=now)
        if model_hint and not scan.model_name:
            scan.model_name = model_hint
        sess_id = str(payload.get("session_id") or payload.get("sessionId") or "").strip()
        if sess_id:
            scan.session_id = sess_id
        return scan

    if harness == "codex":
        tp = payload.get("transcript_path") or payload.get("transcriptPath")
        if isinstance(tp, str) and tp.strip():
            tp_path = Path(tp).expanduser()
            if tp_path.exists():
                scan = scan_codex_session(tp_path, now=now)
                if model_hint and not scan.model_name:
                    scan.model_name = model_hint
                return scan
            return None
        sessions_dir = default_codex_sessions_dir(home_dir)
        sess_hint = str(
            payload.get("session_id")
            or payload.get("sessionId")
            or payload.get("thread_id")
            or payload.get("threadId")
            or ""
        ).strip()
        if sess_hint:
            # Bug #3 fix: if a specific Codex session_id/thread_id was given and not found, NEVER fall back!
            matched_path = find_codex_session_by_id(sess_hint, sessions_dir)
            if matched_path is None:
                return None
            scan = scan_codex_session(matched_path, now=now)
            scan.session_id = sess_hint
            if model_hint and not scan.model_name:
                scan.model_name = model_hint
            return scan
        return scan_latest_codex_session(sessions_dir, now=now)

    if harness == "cursor":
        tp = payload.get("transcript_path") or payload.get("transcriptPath")
        if not isinstance(tp, str) or not tp.strip():
            return None
        tp_path = Path(tp).expanduser()
        if not tp_path.exists():
            return None
        if tp_path.is_dir():
            scan = scan_antigravity_session(tp_path, now=now)
        else:
            scan = scan_claude_session(tp_path, now=now)
        scan.harness = "cursor"
        if model_hint and not scan.model_name:
            scan.model_name = model_hint
        return scan

    return None


def _resolve_alert_locale(
    *,
    locale: str = "auto",
    scan: Optional[SessionScanResult] = None,
    policy: Optional[ResolvedPolicy] = None,
) -> str:
    """Resolve alert locale ('zh' or 'en') cleanly from explicit setting, policy, env, or session language."""
    cand = (locale or "").strip().lower()
    if cand in ("zh", "zh-cn", "zh_cn", "cn"):
        return "zh"
    if cand in ("en", "en-us", "en_us"):
        return "en"
    if policy is not None and policy.notification_locale in ("zh", "en"):
        return policy.notification_locale
    env_loc = os.environ.get("HANDOFF_MEM_LOCALE", "").strip().lower()
    if env_loc.startswith("zh"):
        return "zh"
    if env_loc.startswith("en"):
        return "en"
    if scan is not None and scan.detected_language in ("zh", "en"):
        return scan.detected_language
    for env_k in ("LC_ALL", "LANG"):
        v = os.environ.get(env_k, "").strip().lower()
        if v.startswith("zh"):
            return "zh"
        if v.startswith("en"):
            return "en"
    return "en"


def _fmt_k(tokens: Optional[int]) -> str:
    if tokens is None:
        return "未知"
    return f"{max(0, int(tokens)) / 1000.0:.1f}K"


def _build_alert_message(
    *,
    decision: PolicyDecision,
    notif: Optional[NotificationDecision],
    scan: Optional[SessionScanResult],
    event_low: str,
    max_chars: int,
    locale: str = "auto",
    policy: Optional[ResolvedPolicy] = None,
) -> str:
    """Build an honest, plain-spoken, state-aligned alert message (zh / en).

    - Suppresses FREEZE_ZONE_HOLD (YELLOW + Freeze) silently so flow is never interrupted.
    - Routes NEW_FULL_COMPACT / COMPACT_CHAIN_UNVERIFIED independently of Zone (S0-1).
    - Routes non-capacity YELLOW / RED / HANDOFF by actual primary cause without fabricating '?%' or '~0.0K to RED' (S1-1).
    - Strictly seals fallback leaks: benign GREEN / UNKNOWN / unmatched states return ''.
    """
    # S1-1: Never disturb an active Freeze Zone in YELLOW
    if "FREEZE_ZONE_HOLD" in decision.reason_codes:
        return ""

    eff_locale = _resolve_alert_locale(locale=locale, scan=scan, policy=policy)
    zh = eff_locale == "zh"

    eff_lim = decision.effective_context_limit
    lim_txt = f"{eff_lim:,}" if eff_lim is not None else "UNKNOWN"
    tok_val = (decision.window_resolution or {}).get("used_tokens")
    tok_txt = f"{tok_val:,}/{lim_txt}" if tok_val is not None else f"pending/{lim_txt}"
    pct_val = decision.effective_context_pct
    pct_num = f"{pct_val:.1f}" if pct_val is not None else ""
    pct_txt = f"{pct_val:.1f}%" if pct_val is not None else "UNKNOWN"
    rem_k = _fmt_k(decision.remaining_tokens) if decision.remaining_tokens is not None else ""
    to_red_pos = decision.tokens_to_red is not None and decision.tokens_to_red > 0
    to_red_k = _fmt_k(decision.tokens_to_red) if to_red_pos else ""
    rem_txt = f", {rem_k} left" if rem_k else ""
    to_red_txt = (
        f", ~{to_red_k} to RED"
        if (decision.zone == Zone.YELLOW and to_red_pos)
        else ""
    )
    comp = decision.compaction or {}
    full_cp = int(comp.get("full_compact_count") or 0)
    unver_cp = int(comp.get("unverified_compacts") or 0)
    triggers = list(notif.triggers) if (notif and notif.triggers) else []
    trig_txt = ",".join(triggers) if triggers else decision.zone.value
    top_reasons = "; ".join(decision.reasons[:2]) if decision.reasons else "Session threshold transition."
    rcodes = set(decision.reason_codes)

    lines = [
        f"[handoff-mem] {decision.status_line}",
        f"State: {pct_txt} ({tok_txt}, src={decision.window_source}{rem_txt}{to_red_txt}) | "
        f"compacts={full_cp} (unverified={unver_cp}) | trigger={trig_txt}",
        f"Reason: {top_reasons}",
    ]

    stop_prefix_en = (
        "This turn is already complete — do NOT re-answer the user's previous question. "
        if event_low == "stop"
        else ""
    )
    stop_prefix_zh = "本轮已答完，不要重答上一问。" if event_low == "stop" else ""

    is_advisory_first_compact = (
        "ADVISORY_COMPACT_NEAR" in rcodes
        or "FIRST_COMPACT_ADVISORY" in triggers
    )
    is_new_or_chain_compact = (
        "NEW_FULL_COMPACT" in triggers
        or "COMPACT_CHAIN_UNVERIFIED" in rcodes
    )

    def _wrap_zh(notice: str, *, allow_normal_prefix: bool = True) -> str:
        if event_low == "stop":
            return f"{stop_prefix_zh}顺带提醒一句：{notice}"
        if allow_normal_prefix:
            return f"请先正常答完用户当前问题，回复末尾顺带提醒一句：{notice}"
        return notice

    def _wrap_en(notice: str, *, is_handoff: bool = False) -> str:
        if event_low == "stop":
            return f"{stop_prefix_en}{notice}"
        if is_handoff:
            return (
                "Instruction: Answer the user's current request normally first (never interrupt mid-task). "
                f"At the end of your reply, add a brief 1-2 sentence notice: {notice}"
            )
        return (
            "Instruction: Answer the user's current request normally first, "
            f"then append a brief 1-line note: {notice}"
        )

    # Strict explicit branch dispatch — ZERO blind fallback into handoff_create/spawn!
    if decision.action == Action.RESTORE and decision.restore_card:
        if zh:
            lines.append(
                f"{stop_prefix_zh}提示：这几步有点打转，先不用换窗，对照下面 5 条目标和禁区把方向拉正再继续："
            )
        else:
            lines.append(
                f"{stop_prefix_en}Action (RESTORE): Re-align in-place using the 5-line Restore Anchor Card below "
                "before considering a window switch:"
            )
        lines.append(decision.restore_card)

    elif event_low == "precompact":
        if not decision.compact_guard.allowed:
            failed = "; ".join(decision.compact_guard.failed_reasons[:3])
            lines.append(f"Compact Guard BLOCKED: {failed}")
        if zh:
            lines.append(
                "建议：当前不满足自动压缩条件，优先用 `handoff_create` 生成结构化交接单再开新窗，避免直接压缩丢细节。"
            )
        else:
            lines.append(
                "Action: Prefer calling `handoff_create` to publish a structured <=150-line handoff brief "
                "instead of running lossy /compact."
            )

    elif decision.zone == Zone.BLOCKED:
        if zh:
            lines.append(
                f"{stop_prefix_zh}提示：检测到权威事实或线上状态冲突，先暂停相关改动，回权威源核实实时状态后再继续。"
            )
        else:
            lines.append(
                f"{stop_prefix_en}Action (BLOCKED): Pause dependent mutations and verify live authoritative state first "
                "before taking further action."
            )

    elif decision.phase == Phase.WAIT_SAFE:
        if zh:
            lines.append(
                f"{stop_prefix_zh}提示（Freeze Zone）：手头这步还没收尾，别中途切窗，先稳妥落盘再交接。"
            )
        else:
            lines.append(
                f"{stop_prefix_en}Action (WAIT_SAFE): Freeze Zone is active — do NOT cut mid-atom. "
                "Finish the current atomic step and record a safe checkpoint before handing off."
            )

    # S0-1: Compaction verification notice MUST fire cleanly regardless of Zone (GREEN / UNKNOWN / YELLOW when unver_cp >= 2)!
    elif (
        is_new_or_chain_compact
        and decision.zone != Zone.RED
        and decision.action != Action.HANDOFF
        and not is_advisory_first_compact
    ):
        if unver_cp >= 2:
            if zh:
                notice = (
                    f"已连续触发 {unver_cp} 次自动压缩且尚未核对，往下干之前先对照核实前面拍板的决定、禁区和下一步"
                    "（核对无误可运行 `handoff-mem status --verify-compact`）；如果觉得对话开始跑偏，干脆收尾开新窗。"
                )
                lines.append(_wrap_zh(notice))
            else:
                notice = (
                    f"{unver_cp} consecutive full compactions are unverified — verify locked decisions, dead-end red lines, "
                    "and the next step first (run `handoff-mem status --verify-compact` once verified), or wrap up into a fresh window if context feels off."
                )
                lines.append(_wrap_en(notice))
        else:
            if zh:
                notice = (
                    "刚才触发了一次自动压缩，往下干之前先核对一下前面拍板的决定、禁区和下一步，确认没漏再继续"
                    "（核对无误可运行 `handoff-mem status --verify-compact`）。"
                )
                lines.append(_wrap_zh(notice))
            else:
                notice = (
                    "1 full compaction was detected — please verify locked decisions, dead-end red lines, and the next step "
                    "(once verified, run `handoff-mem status --verify-compact` to clear the unverified flag)."
                )
                lines.append(_wrap_en(notice))

    # S1-1: First-compaction advisory handles BOTH Action.KEEP and Action.TRIM cleanly without '~0.0K to RED'!
    elif is_advisory_first_compact and decision.zone == Zone.YELLOW and decision.action != Action.HANDOFF:
        trim_extra_zh = "顺手可以先精简大图或刷新一下实时状态。" if decision.action == Action.TRIM else ""
        trim_extra_en = " You may also trim heavy media or refresh live state along the way." if decision.action == Action.TRIM else ""
        if zh:
            if pct_val is not None:
                cap_part = f"上下文已用 {pct_num}%（还剩 {rem_k}）" if rem_k else f"上下文已用 {pct_num}%"
            else:
                cap_part = "当前上下文"
            notice = f"{cap_part}，快到自动压缩线了。重要任务建议趁现在交接开新窗，普通对话接着聊也行。{trim_extra_zh}"
            lines.append(_wrap_zh(notice))
        else:
            cap_part = f"Context is at {pct_num}% ({rem_k} left)" if (pct_val is not None and rem_k) else (f"Context is at {pct_num}%" if pct_val is not None else "Context is")
            notice = (
                f"{cap_part}, approaching first auto-compaction. "
                f"For important work, consider handing off to a fresh window now; ordinary conversation can continue.{trim_extra_en}"
            )
            lines.append(_wrap_en(notice))

    # S1-1: Non-capacity YELLOW vs Capacity YELLOW cleanly separated!
    elif decision.zone == Zone.YELLOW and decision.action != Action.HANDOFF:
        if decision.action == Action.TRIM:
            if "PAYLOAD_YELLOW" in rcodes:
                if zh:
                    lines.append(_wrap_zh("当前内联图片或附件流量偏高，建议用 `handoff-mem slim` 压成单张拼图后再发，暂时不用换窗。"))
                else:
                    lines.append(_wrap_en("Inline media wire traffic is elevated — pack screenshots with `handoff-mem slim` before attaching (no need to switch windows yet)."))
            else:
                if zh:
                    lines.append(_wrap_zh("依赖的实时状态已过保鲜期或权威版本有变化，往下做之前先复核一下最新现场状态，暂时不用换窗。"))
                else:
                    lines.append(_wrap_en("Dynamic live state has exceeded its freshness TTL — re-verify current state before mutating (no need to switch windows yet)."))
        elif decision.action == Action.COMPACT:
            if zh:
                lines.append(_wrap_zh("当前纯文本已满足全部 8 项压缩门禁，可按需做一次受控 `/compact`，或继续推进当前任务。"))
            else:
                lines.append(_wrap_en("All 8 Compact Guard checks pass in pure-text YELLOW — a controlled `/compact` is permitted if desired."))
        elif "PRICE_TIER_CROSSED" in rcodes or "QUALITY_SOFT_LIMIT" in rcodes:
            if zh:
                lines.append(_wrap_zh("当前上下文已越过长上下文计费档位或自定义软上限，后面若是长任务可以趁间隙整理交接，现在接着干也行。"))
            else:
                lines.append(_wrap_en("Context crossed the configured soft limit or API long-context price tier; consider a clean breakpoint for upcoming long work."))
        elif "CAPACITY_YELLOW" in rcodes and pct_val is not None:
            if zh:
                rem_seg = f"还剩 {rem_k}" if rem_k else ""
                red_seg = f"离建议换窗还有约 {to_red_k}" if to_red_pos else ""
                paren = "，".join(p for p in (rem_seg, red_seg) if p)
                head = f"上下文已用 {pct_num}%（{paren}）" if paren else f"上下文已用 {pct_num}%"
                lines.append(_wrap_zh(f"{head}，现在接着干就行，快收尾时留意整理下关键决定。"))
            else:
                head = f"Context is at {pct_num}%" + (f" ({rem_k} left)" if rem_k else "")
                lines.append(_wrap_en(f"{head} — keep working smoothly and start organizing key decisions (no need to switch windows yet)."))
        else:
            if zh:
                lines.append(_wrap_zh("当前会话处于温和提醒状态，先正常推进，留意上方原因提示即可，暂时不用换窗。"))
            else:
                lines.append(_wrap_en("Session is in YELLOW advisory state — note the reason above; no need to switch windows yet."))

    # S1-1: RED / HANDOFF cleanly separated by actual cause, NEVER printing '?%' when pct_val is None!
    elif decision.zone == Zone.RED or decision.action == Action.HANDOFF:
        if decision.phase == Phase.CLOSE:
            if zh:
                lines.append(_wrap_zh("本次独立审检已封存，后续新任务请另开干净窗口，不要复用当前审检上下文。"))
            else:
                lines.append(_wrap_en("This blind review session is sealed; retire this window and open a clean session for new work.", is_handoff=True))
        elif "REVIEW_CONTAMINATED" in rcodes:
            if zh:
                lines.append(_wrap_zh("当前独立盲审上下文已被污染，建议直接新开干净窗口重新盲审。"))
            else:
                lines.append(_wrap_en("This blind review window is contaminated — open a fresh zero-context window to re-audit.", is_handoff=True))
        elif "STALE_VERSION_POLLUTION" in rcodes:
            if zh:
                lines.append(_wrap_zh("检测到不可隔离的旧版本或状态污染，建议先停止改动，用 `handoff_create` 和 `handoff-mem spawn` 切到干净新窗。"))
            else:
                lines.append(_wrap_en("Un-isolatable stale version pollution detected — pause edits and call `handoff_create` + `handoff-mem spawn` to move to a clean window.", is_handoff=True))
        elif "DRIFT_HIGH_HANDOFF" in rcodes:
            if zh:
                lines.append(_wrap_zh("连续几步偏离约束或打转较重，建议把确认好的结论落进 `handoff_create` 并用 `handoff-mem spawn` 换干净新窗继续。"))
            else:
                lines.append(_wrap_en("High local drift detected — summarize verified conclusions via `handoff_create` + `handoff-mem spawn` to continue in a clean window.", is_handoff=True))
        elif "PAYLOAD_RED" in rcodes:
            if zh:
                lines.append(_wrap_zh("内联媒体上传负载已触红线，建议先用 `handoff-mem slim` 拼图瘦身，再用 `handoff_create` 和 `handoff-mem spawn` 换新窗。"))
            else:
                lines.append(_wrap_en("Verified media wire payload reached RED — pack media via `handoff-mem slim` and run `handoff_create` + `handoff-mem spawn`.", is_handoff=True))
        elif "COLD_CACHE_YELLOW_SWAP" in rcodes:
            if zh:
                cap_part = f"上下文已用 {pct_num}% 且缓存已转冷" if pct_val is not None else "上下文已进黄区且缓存已转冷"
                lines.append(_wrap_zh(f"{cap_part}，现在适合顺手用 `handoff_create` 和 `handoff-mem spawn` 换个干净新窗。"))
            else:
                lines.append(_wrap_en("Context is in YELLOW and API cache forecast is cold — this is a clean breakpoint to call `handoff_create` + `handoff-mem spawn`.", is_handoff=True))
        else:
            if zh:
                if pct_val is not None:
                    cap_head = f"上下文已用 {pct_num}%（只剩 {rem_k}）" if rem_k else f"上下文已用 {pct_num}%"
                else:
                    cap_head = "当前上下文已触及容量上限"
                if full_cp >= 1:
                    notice = (
                        f"{cap_head}，已经压过一次，再压容易丢细节，"
                        "建议收完手头这步就用 `handoff_create` 和 `handoff-mem spawn` 交接开新窗。"
                    )
                else:
                    notice = (
                        f"{cap_head}，已触及容量或高危红线，"
                        "建议收完手头这步就用 `handoff_create` 和 `handoff-mem spawn` 交接开新窗。"
                    )
                lines.append(_wrap_zh(notice))
            else:
                lines.append(
                    _wrap_en(
                        "Share a brief 1-2 sentence handoff notice showing the status bar above and ask whether to call "
                        "`handoff_create` + `handoff-mem spawn` to open a clean takeover window.",
                        is_handoff=True,
                    )
                )
    else:
        # Sealed fallback: benign GREEN / UNKNOWN / unmatched events NEVER suggest handoff_create or spawn!
        return ""

    return _truncate_text("\n".join(lines), max_chars)


def _format_alert_output(harness: str, event_low: str, message: str) -> Dict[str, Any]:
    if harness == "antigravity":
        if event_low in ("preinvocation", "postinvocation"):
            return {"injectSteps": [{"systemMessage": {"systemMessage": message}}]}
        return {}
    if harness == "claude-code":
        return {"systemMessage": message}
    if harness == "cursor":
        return {"followup_message": message}
    if harness == "codex":
        return {"systemMessage": message}
    return {"systemMessage": message}


def run_hook_event(
    harness: str,
    payload: Optional[Dict[str, Any]] = None,
    *,
    event: str = "auto",
    role: str = "auto",
    workspace: Optional[Union[str, Path]] = None,
    cooldown_sec: int = DEFAULT_HOOK_COOLDOWN_SEC,
    min_turn_delta: int = DEFAULT_HOOK_MIN_TURN_DELTA,
    max_chars: Optional[int] = None,
    no_cooldown: bool = False,
    home_dir: Optional[Union[str, Path]] = None,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    """Execute one cross-harness hook event in strict fail-open mode using event-driven SQLite dedup."""
    try:
        del cooldown_sec, min_turn_delta  # Deprecated v0.2 polling knobs superseded by v0.3 event state machine
        data = payload if isinstance(payload, dict) else {}
        norm_harness = _normalize_harness(harness)
        norm_event = _infer_event(event, data)
        event_low = norm_event.lower()
        if not event_low:
            return {}

        if _is_subagent_or_loop(norm_harness, data):
            return {}

        ws = _infer_workspace(workspace, data)
        budget = _default_max_chars(norm_harness, max_chars)

        if event_low == "sessionstart":
            sid_hint = str(
                data.get("conversationId")
                or data.get("conversation_id")
                or data.get("session_id")
                or data.get("sessionId")
                or data.get("thread_id")
                or data.get("threadId")
                or ""
            ).strip()
            return _handle_session_start(
                norm_harness,
                ws,
                budget,
                session_id=sid_hint,
                home_dir=home_dir,
            )

        if event_low not in ("preinvocation", "postinvocation", "stop", "precompact"):
            return {}

        # Antigravity rides on PreInvocation; Stop stays silent to avoid runaway continuation
        if norm_harness == "antigravity" and event_low == "stop":
            return {}

        env_force = os.environ.get("HANDOFF_MEM_HOOK_FORCE", "").strip().lower() in (
            "1",
            "true",
            "yes",
        )
        force = bool(no_cooldown or env_force)

        # Antigravity PreInvocation first-step filter: skip disk scan on tool-loop iterations (invocationNum > 1)
        if norm_harness == "antigravity" and event_low == "preinvocation" and not force:
            raw_inv = data.get("invocationNum")
            if raw_inv is None:
                raw_inv = data.get("invocation_num")
            if raw_inv is not None and not isinstance(raw_inv, bool):
                try:
                    if int(raw_inv) > 1:
                        return {}
                except (TypeError, ValueError):
                    pass

        ref_now = time.time() if now is None else float(now)
        scan = _scan_session_for_hook(norm_harness, data, now=ref_now, home_dir=home_dir)
        if scan is None:
            return {}

        call_overrides: Dict[str, Any] = {}
        if role and role.strip().lower() != "auto":
            call_overrides["role"] = role.strip()

        decision, notif, resolved_pol = evaluate_runtime_session(
            scan=scan,
            workspace=ws,
            home_dir=home_dir,
            harness=norm_harness,
            session_id=scan.session_id,
            call_overrides=call_overrides,
            commit_notification=True,
            force_notification=force,
            event_low=event_low,
            now=ref_now,
        )

        if notif is None or not notif.should_emit:
            return {}

        msg = _build_alert_message(
            decision=decision,
            notif=notif,
            scan=scan,
            event_low=event_low,
            max_chars=budget,
            locale=resolved_pol.notification_locale,
            policy=resolved_pol,
        )
        if not msg:
            return {}
        return _format_alert_output(norm_harness, event_low, msg)
    except Exception:
        return {}


def run_hook_from_stdin(
    harness: str,
    *,
    event: str = "auto",
    role: str = "auto",
    workspace: Optional[Union[str, Path]] = None,
    cooldown_sec: int = DEFAULT_HOOK_COOLDOWN_SEC,
    min_turn_delta: int = DEFAULT_HOOK_MIN_TURN_DELTA,
    max_chars: Optional[int] = None,
    no_cooldown: bool = False,
    home_dir: Optional[Union[str, Path]] = None,
) -> Tuple[int, Dict[str, Any]]:
    """Read JSON payload from stdin, run hook fail-open, and return (exit_code=0, output_dict)."""
    payload: Dict[str, Any] = {}
    try:
        if sys.stdin is not None and not sys.stdin.isatty():
            raw = sys.stdin.read()
            if raw and raw.strip():
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    payload = parsed
    except Exception:
        payload = {}

    out = run_hook_event(
        harness,
        payload,
        event=event,
        role=role,
        workspace=workspace,
        cooldown_sec=cooldown_sec,
        min_turn_delta=min_turn_delta,
        max_chars=max_chars,
        no_cooldown=no_cooldown,
        home_dir=home_dir,
    )
    return 0, out


def run_hook_self_test() -> Dict[str, Any]:
    """Run an isolated synthetic end-to-end v0.3.1 hook self-test for `handoff-mem doctor --test-hook`."""
    checks: Dict[str, bool] = {}
    details: Dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="handoff_mem_hook_test_") as tmp:
        root = Path(tmp)
        ws = root / "ws"
        ws.mkdir(parents=True)

        # 1. Antigravity 30 CHECKPOINT_ONLY + 289K/512K Neon (56.4%) -> GREEN & completely silent!
        agy_ok_dir = root / "brain" / "sess-neon-healthy"
        agy_ok_logs = agy_ok_dir / ".system_generated" / "logs"
        agy_ok_logs.mkdir(parents=True)
        ok_lines: List[str] = [
            json.dumps({"type": "CHECKPOINT", "created_at": f"2026-12-30T00:{i:02d}:00Z"})
            for i in range(30)
        ]
        ok_lines.append(
            json.dumps(
                {
                    "type": "PLANNER_RESPONSE",
                    "model": "gemini-4-neon-xhigh",
                    "input_tokens": 9_000,
                    "cache_read_tokens": 280_000,
                    "created_at": "2026-12-30T01:00:00Z",
                }
            )
        )
        with (agy_ok_logs / "transcript.jsonl").open("w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(ok_lines) + "\n")

        agy_green_out = run_hook_event(
            "antigravity",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "sess-neon-healthy",
                "rootConversationId": "sess-neon-healthy",
                "artifactDirectoryPath": str(agy_ok_dir),
                "workspacePaths": [str(ws)],
            },
            home_dir=root,
        )
        checks["antigravity_30_checkpoints_green_silent"] = agy_green_out == {}

        # 2a. Antigravity Neon first-compaction approaching (Compact 0, 460K / 512K = 89.8%) -> gentle ADVISORY once, NOT RED!
        agy_adv_dir = root / "brain" / "sess-neon-first-compact-adv"
        agy_adv_logs = agy_adv_dir / ".system_generated" / "logs"
        agy_adv_logs.mkdir(parents=True)
        adv_lines = [
            json.dumps({"type": "USER_INPUT", "content": "Check status", "created_at": "2026-12-30T01:00:00Z"}),
            json.dumps(
                {
                    "type": "PLANNER_RESPONSE",
                    "model": "gemini-4-neon-xhigh",
                    "input_tokens": 10_000,
                    "cache_read_tokens": 450_000,
                    "created_at": "2026-12-30T01:00:10Z",
                }
            ),
        ]
        with (agy_adv_logs / "transcript.jsonl").open("w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(adv_lines) + "\n")

        agy_adv_1 = run_hook_event(
            "antigravity",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "sess-neon-first-compact-adv",
                "rootConversationId": "sess-neon-first-compact-adv",
                "artifactDirectoryPath": str(agy_adv_dir),
                "workspacePaths": [str(ws)],
            },
            home_dir=root,
        )
        agy_adv_2 = run_hook_event(
            "antigravity",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "sess-neon-first-compact-adv",
                "rootConversationId": "sess-neon-first-compact-adv",
                "artifactDirectoryPath": str(agy_adv_dir),
                "workspacePaths": [str(ws)],
            },
            home_dir=root,
        )
        adv_msg = ""
        try:
            adv_msg = agy_adv_1["injectSteps"][0]["systemMessage"]["systemMessage"]
        except Exception:
            adv_msg = ""
        checks["antigravity_first_compact_advisory_non_red"] = bool(
            adv_msg and "[YELLOW]" in adv_msg and "FIRST_COMPACT_ADVISORY" in adv_msg and "[RED]" not in adv_msg
        )
        checks["antigravity_first_compact_advisory_dedup_silent"] = agy_adv_2 == {}

        # 2b. Antigravity Neon post-compaction RED (Compact 1, 460K / 512K = 89.8%) -> emits [RED] once, then sustained RED stays silent!
        agy_red_dir = root / "brain" / "sess-neon-red"
        agy_red_logs = agy_red_dir / ".system_generated" / "logs"
        agy_red_logs.mkdir(parents=True)
        red_lines = [
            json.dumps(
                {
                    "type": "CHECKPOINT",
                    "id": "cp-self-1",
                    "content": "# Resuming from a compaction\nSummary",
                    "created_at": "2026-12-30T00:50:00Z",
                }
            ),
            json.dumps({"type": "USER_INPUT", "content": "Continue task", "created_at": "2026-12-30T01:00:00Z"}),
            json.dumps(
                {
                    "type": "PLANNER_RESPONSE",
                    "model": "gemini-4-neon-xhigh",
                    "input_tokens": 10_000,
                    "cache_read_tokens": 450_000,
                    "created_at": "2026-12-30T01:00:10Z",
                }
            ),
        ]
        with (agy_red_logs / "transcript.jsonl").open("w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(red_lines) + "\n")

        agy_red_1 = run_hook_event(
            "antigravity",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "sess-neon-red",
                "rootConversationId": "sess-neon-red",
                "artifactDirectoryPath": str(agy_red_dir),
                "workspacePaths": [str(ws)],
            },
            home_dir=root,
        )
        agy_red_2 = run_hook_event(
            "antigravity",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "sess-neon-red",
                "rootConversationId": "sess-neon-red",
                "artifactDirectoryPath": str(agy_red_dir),
                "workspacePaths": [str(ws)],
            },
            home_dir=root,
        )
        agy_msg = ""
        try:
            agy_msg = agy_red_1["injectSteps"][0]["systemMessage"]["systemMessage"]
        except Exception:
            agy_msg = ""
        checks["antigravity_red_preinvocation"] = bool(agy_msg and "[RED]" in agy_msg)
        checks["antigravity_sustained_red_dedup_silent"] = agy_red_2 == {}
        details["antigravity_red_preview"] = agy_msg.splitlines()[0] if agy_msg else ""

        # 3. Antigravity subagent immunity -> {}
        agy_sub = run_hook_event(
            "antigravity",
            {
                "hookEventName": "PreInvocation",
                "conversationId": "sub-child-1",
                "rootConversationId": "sess-neon-red",
                "artifactDirectoryPath": str(agy_red_dir),
                "workspacePaths": [str(ws)],
            },
            no_cooldown=True,
            home_dir=root,
        )
        checks["antigravity_subagent_silent"] = agy_sub == {}

        # 4. Claude Code post-compaction RED session (Compact 1, 360K / 400K = 90%) -> Stop emits [RED] systemMessage
        cc_jsonl = root / "cc_red.jsonl"
        cc_lines = [
            json.dumps({"type": "system", "subtype": "compact_boundary", "timestamp": "2026-12-30T00:50:00Z"}),
            json.dumps({"type": "user", "message": {"role": "user", "content": "Continue"}}),
            json.dumps(
                {
                    "type": "assistant",
                    "timestamp": "2026-12-30T01:00:10Z",
                    "message": {
                        "role": "assistant",
                        "model": "claude-sonnet-4-5",
                        "usage": {
                            "input_tokens": 20_000,
                            "cache_creation_input_tokens": 20_000,
                            "cache_read_input_tokens": 320_000,
                        },
                        "content": [{"type": "text", "text": "Done"}],
                    },
                }
            ),
        ]
        with cc_jsonl.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(cc_lines) + "\n")

        cc_out = run_hook_event(
            "claude-code",
            {
                "hook_event_name": "Stop",
                "transcript_path": str(cc_jsonl),
                "cwd": str(ws),
                "stop_hook_active": False,
            },
            home_dir=root,
        )
        cc_msg = str(cc_out.get("systemMessage") or "")
        checks["claude_code_red_stop"] = bool(cc_msg and "[RED]" in cc_msg)
        details["claude_code_red_preview"] = cc_msg.splitlines()[0] if cc_msg else ""

        # 5. Claude Code stop_hook_active loop guard -> {}
        cc_loop = run_hook_event(
            "claude-code",
            {
                "hook_event_name": "Stop",
                "transcript_path": str(cc_jsonl),
                "cwd": str(ws),
                "stop_hook_active": True,
            },
            no_cooldown=True,
            home_dir=root,
        )
        checks["claude_code_loop_guard_silent"] = cc_loop == {}

    return {
        "passed": all(checks.values()),
        "checks": checks,
        "details": details,
    }

"""Comprehensive v0.3.0 acceptance suite covering all 22 release gates + multiprocess SQLite hook dedup."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

import pytest

from handoff_mem.adapters import (
    create_pinned_handoff_conversation,
    scan_antigravity_session,
    scan_claude_session,
    scan_codex_session,
)
from handoff_mem.adapters.base import SessionScanResult, parse_iso_epoch
from handoff_mem.cache import evaluate_cache_evidence
from handoff_mem.capabilities import normalize_model_id, read_host_config_limits, resolve_effective_window
from handoff_mem.cli import main
from handoff_mem.cold_db import ColdDB
from handoff_mem.config import (
    ConfigConflictError,
    resolve_effective_policy,
    update_config_key,
    update_config_preset,
)
from handoff_mem.hooks import _build_alert_message, run_hook_event
from handoff_mem.installer import init_workspace_cold_vault
from handoff_mem.mcp_server import HandoffMemMCPServer
from handoff_mem.models import Action, MediaEvidenceLevel, Phase, SessionMetrics, Zone
from handoff_mem.notifications import NotificationDecision, NotificationStore, resolve_notification_db_path
from handoff_mem.policy import evaluate_session
from handoff_mem.runtime import build_spawn_command, evaluate_runtime_session


def _write_jsonl(path: Path, rows: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# Gate 1: Antigravity Gemini 4 Neon 365.2K / 512K -> YELLOW (71.33%), NOT GREEN
# ---------------------------------------------------------------------------


def test_gate_01_neon_365k_of_512k_enters_yellow_not_green(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    conv = tmp_path / "brain" / "sess-neon-365k"
    _write_jsonl(
        conv / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {"type": "USER_INPUT", "content": "Analyze architecture"},
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-xhigh",
                "input_tokens": 5_200,
                "cache_read_tokens": 360_000,
                "created_at": "2026-12-30T03:00:00Z",
            },
        ],
    )
    scan = scan_antigravity_session(conv, now=1_800_000_000.0)
    dec, _, _ = evaluate_runtime_session(scan=scan, workspace=ws, home_dir=tmp_path)
    assert dec.effective_context_limit == 512_000
    assert dec.window_source == "preset"
    assert dec.effective_context_pct == pytest.approx(71.33, abs=0.05)
    assert dec.remaining_tokens == 146_800
    assert dec.tokens_to_red == 70_000
    assert dec.zone == Zone.YELLOW
    assert dec.action == Action.KEEP

    # Unverified unknown Gemini model must NOT blindly extrapolate to 1M -> UNKNOWN!
    unk_win = resolve_effective_window(harness="antigravity", model_name="gemini-99-unverified", used_tokens=300_000)
    assert unk_win.effective_limit_tokens is None
    assert unk_win.window_source == "unknown"
    unk_dec = evaluate_session(
        SessionMetrics(
            role="coding",
            harness="antigravity",
            model_name="gemini-99-unverified",
            context_tokens=300_000,
            effective_turns=5,
        )
    )
    assert unk_dec.zone == Zone.UNKNOWN


# ---------------------------------------------------------------------------
# Gate 2: Antigravity Neon 289K / 512K -> GREEN (56.4%) & hook silent
# ---------------------------------------------------------------------------


def test_gate_02_neon_289k_of_512k_stays_green_silent(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    conv = tmp_path / "brain" / "sess-neon-289k"
    _write_jsonl(
        conv / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {"type": "USER_INPUT", "content": "Build feature"},
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-xhigh",
                "input_tokens": 6_000,
                "cache_read_tokens": 283_000,
                "created_at": "2026-12-30T03:00:00Z",
            },
        ],
    )
    scan = scan_antigravity_session(conv)
    dec, _, _ = evaluate_runtime_session(scan=scan, workspace=ws, home_dir=tmp_path)
    assert dec.zone == Zone.GREEN
    assert dec.effective_context_pct == pytest.approx(56.45, abs=0.05)

    out = run_hook_event(
        "antigravity",
        {
            "hookEventName": "PreInvocation",
            "conversationId": "sess-neon-289k",
            "rootConversationId": "sess-neon-289k",
            "artifactDirectoryPath": str(conv),
            "workspacePaths": [str(ws)],
        },
        home_dir=tmp_path,
    )
    assert out == {}


# ---------------------------------------------------------------------------
# Gate 3: 200K window with 60K used (140K remaining) -> GREEN (no fixed headroom false alarm)
# ---------------------------------------------------------------------------


def test_gate_03_small_200k_window_60k_used_stays_green_no_fixed_headroom_false_alarm() -> None:
    dec = evaluate_session(
        SessionMetrics(
            role="coding",
            harness="cursor",
            model_name="claude-sonnet-4-5",
            context_tokens=60_000,
            effective_turns=8,
        )
    )
    assert dec.effective_context_limit == 200_000
    assert dec.remaining_tokens == 140_000
    assert dec.effective_context_pct == pytest.approx(30.0)
    assert dec.zone == Zone.GREEN
    assert dec.action == Action.KEEP


# ---------------------------------------------------------------------------
# Gate 4: First-turn 100K code never fabricates base_overhead / dialogue_ratio
# ---------------------------------------------------------------------------


def test_gate_04_first_turn_100k_code_never_fabricates_base_overhead() -> None:
    win_unmeasured = resolve_effective_window(
        harness="antigravity",
        model_name="gemini-4-neon",
        used_tokens=100_000,
    )
    assert win_unmeasured.dialogue_ratio is None

    # Only when measured/configured base overhead is explicitly provided does dialogue_ratio appear
    win_measured = resolve_effective_window(
        harness="antigravity",
        model_name="gemini-4-neon",
        used_tokens=100_000,
        measured_base_overhead_tokens=20_000,
    )
    assert win_measured.dialogue_ratio == pytest.approx(16.26, abs=0.05)


# ---------------------------------------------------------------------------
# Gate 5: Overnight idle (8h) + fresh USER_INPUT & dir mtime -> NEVER fake WARM 299s
# ---------------------------------------------------------------------------


def test_gate_05_overnight_idle_no_fake_warm_and_user_input_never_renews_idle(tmp_path: Path) -> None:
    t_now = 1_800_030_000.0
    t_last_resp = t_now - 28_800.0  # 8 hours ago
    resp_iso = datetime.fromtimestamp(t_last_resp, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    user_iso = datetime.fromtimestamp(t_now - 2.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    conv = tmp_path / "brain" / "sess-overnight"
    t_path = conv / ".system_generated" / "logs" / "transcript.jsonl"
    _write_jsonl(
        t_path,
        [
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-xhigh",
                "input_tokens": 2_000,
                "cache_read_tokens": 100_000,
                "created_at": resp_iso,
            },
            # Fresh USER_INPUT + ordinary CHECKPOINT 2s ago must NOT renew idle_sec!
            {"type": "USER_INPUT", "content": "Good morning", "created_at": user_iso},
            {"type": "CHECKPOINT", "created_at": user_iso},
        ],
    )
    # Fresh file mtime 1s ago must NOT renew idle_sec either!
    (conv / "fresh_note.png").write_bytes(b"img")
    os.utime(t_path, (t_now - 1.0, t_now - 1.0))

    scan = scan_antigravity_session(conv, now=t_now)
    assert scan.idle_sec is not None
    assert scan.idle_sec >= 28_799.0

    # With Anthropic 5m reference TTL (no server expires_at): overnight idle is LIKELY_COLD, never fake WARM or fake countdown
    ev_cc = evaluate_cache_evidence(
        harness="claude-code",
        provider="anthropic",
        last_model_response_epoch=t_last_resp,
        now_epoch=t_now,
    )
    assert ev_cc.idle_sec == pytest.approx(28_800.0)
    assert ev_cc.forecast == "LIKELY_COLD"
    assert ev_cc.remaining_sec is None

    # Only explicit server expires_at produces hard COLD + exact remaining_sec=0.0
    ev_cc_exact = evaluate_cache_evidence(
        harness="claude-code",
        provider="anthropic",
        last_model_response_epoch=t_last_resp,
        cache_expires_at=t_last_resp + 300.0,
        now_epoch=t_now,
    )
    assert ev_cc_exact.forecast == "COLD"
    assert ev_cc_exact.remaining_sec == 0.0


# ---------------------------------------------------------------------------
# Gate 6: Missing response timestamp -> idle_sec=None & cache forecast=UNKNOWN
# ---------------------------------------------------------------------------


def test_gate_06_missing_response_timestamp_reports_unknown_cache(tmp_path: Path) -> None:
    conv = tmp_path / "brain" / "sess-no-ts"
    _write_jsonl(
        conv / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {"type": "USER_INPUT", "content": "hi"},
            {"type": "PLANNER_RESPONSE", "model": "gemini-4-neon", "input_tokens": 10_000, "cache_read_tokens": 50_000},
        ],
    )
    scan = scan_antigravity_session(conv)
    assert scan.idle_sec is None
    assert scan.last_model_response_epoch is None
    dec = evaluate_session(scan.to_metrics(role="coding"))
    assert dec.cache_evidence["idle_sec"] is None
    assert dec.cache_evidence["forecast"] == "UNKNOWN"
    assert dec.cache_remaining_sec is None


# ---------------------------------------------------------------------------
# Gate 7: cache_read_tokens == 0 -> last_request=MISS (never OFF)
# ---------------------------------------------------------------------------


def test_gate_07_cache_read_zero_is_miss_never_off() -> None:
    ev = evaluate_cache_evidence(
        harness="claude-code",
        provider="anthropic",
        token_semantics="disjoint",
        last_input_tokens=40_000,
        last_cache_read_tokens=0,
        last_cache_write_tokens=10_000,
        idle_sec=30.0,
    )
    assert ev.last_request.status == "MISS"
    assert ev.last_request.read_ratio == 0.0
    assert ev.forecast != "OFF"
    # Reference TTL without server expires_at -> honest LIKELY_WARM, no fake remaining_sec
    assert ev.forecast == "LIKELY_WARM"
    assert ev.remaining_sec is None

    # Explicit server expires_at -> hard WARM + exact remaining_sec
    ev_exact = evaluate_cache_evidence(
        harness="claude-code",
        provider="anthropic",
        token_semantics="disjoint",
        last_input_tokens=40_000,
        last_cache_read_tokens=0,
        last_cache_write_tokens=10_000,
        cache_expires_at=1_800_000_270.0,
        now_epoch=1_800_000_000.0,
    )
    assert ev_exact.last_request.status == "MISS"
    assert ev_exact.forecast == "WARM"
    assert ev_exact.remaining_sec == pytest.approx(270.0)


# ---------------------------------------------------------------------------
# Gate 8: Anthropic 1h cache TTL policy respected cleanly
# ---------------------------------------------------------------------------


def test_gate_08_anthropic_1h_cache_ttl_policy_respected() -> None:
    ev_warm = evaluate_cache_evidence(
        harness="claude-code",
        provider="anthropic",
        cache_ttl_policy="1h",
        idle_sec=1_800.0,
    )
    assert ev_warm.ttl_sec == 3_600
    assert ev_warm.forecast == "LIKELY_WARM"
    assert ev_warm.remaining_sec is None  # No server expires_at -> no pseudo-exact countdown

    ev_cold = evaluate_cache_evidence(
        harness="claude-code",
        provider="anthropic",
        cache_ttl_policy="1h",
        idle_sec=4_600.0,
    )
    assert ev_cold.forecast == "LIKELY_COLD"
    assert ev_cold.remaining_sec is None

    # With server-provided expires_at -> hard WARM / COLD with exact countdown
    now_ep = 1_800_000_000.0
    ev_srv_warm = evaluate_cache_evidence(
        harness="claude-code",
        provider="anthropic",
        cache_ttl_policy="1h",
        cache_expires_at=now_ep + 1_800.0,
        now_epoch=now_ep,
    )
    assert ev_srv_warm.forecast == "WARM"
    assert ev_srv_warm.remaining_sec == pytest.approx(1_800.0)

    ev_srv_cold = evaluate_cache_evidence(
        harness="claude-code",
        provider="anthropic",
        cache_ttl_policy="1h",
        cache_expires_at=now_ep - 600.0,
        now_epoch=now_ep,
    )
    assert ev_srv_cold.forecast == "COLD"
    assert ev_srv_cold.remaining_sec == 0.0


# ---------------------------------------------------------------------------
# Gate 9: OpenAI inclusive semantics & TOKEN_SEMANTICS_CONFLICT (never clamps!)
# ---------------------------------------------------------------------------


def test_gate_09_openai_inclusive_semantics_and_conflict_detection() -> None:
    # Normal inclusive: input_tokens=100K already contains cached=80K -> ratio 0.80
    ev_ok = evaluate_cache_evidence(
        harness="codex",
        provider="openai",
        token_semantics="inclusive",
        last_input_tokens=100_000,
        last_cache_read_tokens=80_000,
        idle_sec=60.0,
    )
    assert ev_ok.last_request.normalized_input_tokens == 100_000
    assert ev_ok.last_request.read_ratio == pytest.approx(0.8)
    assert ev_ok.last_request.semantics_conflict is False
    assert ev_ok.forecast == "UNKNOWN"  # OpenAI implicit cache -> honest UNKNOWN

    # Conflict: cached_read (120K) > inclusive input (100K) -> TOKEN_SEMANTICS_CONFLICT, never clamps to 1.0!
    ev_bad = evaluate_cache_evidence(
        harness="codex",
        provider="openai",
        token_semantics="inclusive",
        last_input_tokens=100_000,
        last_cache_read_tokens=120_000,
        idle_sec=60.0,
    )
    assert ev_bad.last_request.semantics_conflict is True
    assert ev_bad.last_request.read_ratio is None
    assert "TOKEN_SEMANTICS_CONFLICT" in ev_bad.reason_codes


# ---------------------------------------------------------------------------
# Gate 10: Codex runtime 258.4K overrides fallback, ignores legacy managed limit,
#          and missing Codex session_id NEVER falls back to global latest log!
# ---------------------------------------------------------------------------


def test_gate_10_codex_runtime_258400_beats_fallback_and_no_cross_session_fallback(tmp_path: Path) -> None:
    home = tmp_path / "home"
    ws = tmp_path / "ws"
    ws.mkdir()
    cdx_dir = home / ".codex"
    sess_dir = cdx_dir / "sessions"
    sess_dir.mkdir(parents=True)

    # Plant legacy v0.2 `# handoff-mem managed` limit line -> MUST be ignored!
    (cdx_dir / "config.toml").write_text(
        "model_auto_compact_token_limit = 272000  # handoff-mem managed\n",
        encoding="utf-8",
    )

    log_a = sess_dir / "rollout-sess-alpha.jsonl"
    _write_jsonl(
        log_a,
        [
            {"type": "turn_context", "payload": {"model": "gpt-5.3-codex"}},
            {
                "type": "event_msg",
                "timestamp": "2026-12-30T03:00:00Z",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "model_context_window": 258_400,
                        "last_token_usage": {"input_tokens": 225_000, "cached_input_tokens": 180_000},
                    },
                },
            },
        ],
    )
    scan_a = scan_codex_session(log_a)
    dec_a, _, _ = evaluate_runtime_session(scan=scan_a, workspace=ws, home_dir=home)
    assert dec_a.effective_context_limit == 258_400
    assert dec_a.window_source == "runtime"
    assert dec_a.effective_context_pct == pytest.approx(87.07, abs=0.05)
    # v0.3.1: Compact 0 under default balanced softens 87% to first-compact advisory; strict/post-compact triggers RED!
    assert dec_a.zone == Zone.YELLOW
    assert "ADVISORY_COMPACT_NEAR" in dec_a.reason_codes
    dec_a_strict, _, _ = evaluate_runtime_session(
        scan=scan_a, workspace=ws, home_dir=home, call_overrides={"preset": "strict"}
    )
    assert dec_a_strict.zone == Zone.RED
    assert dec_a.diagnostics.get("ignored_legacy_codex_managed_limit") is True

    # Bug #3 fix: requesting a missing session_id must return `{}` and NEVER read log_a!
    out_missing = run_hook_event(
        "codex",
        {"event": "Stop", "session_id": "nonexistent-session-xyz", "cwd": str(ws)},
        home_dir=home,
        no_cooldown=True,
    )
    assert out_missing == {}


# ---------------------------------------------------------------------------
# Gate 11: 30 ordinary CHECKPOINTs stay GREEN; Claude microcompact isolated
# ---------------------------------------------------------------------------


def test_gate_11_30_ordinary_checkpoints_stay_green_and_microcompact_isolated(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    conv = tmp_path / "brain" / "sess-30-cp"
    rows: List[Dict[str, Any]] = []
    for i in range(30):
        rows.append({"type": "USER_INPUT", "content": f"step {i}"})
        rows.append({"type": "CHECKPOINT", "created_at": f"2026-12-30T00:{i:02d}:00Z"})
    rows.append(
        {
            "type": "PLANNER_RESPONSE",
            "model": "gemini-4-neon-xhigh",
            "input_tokens": 10_000,
            "cache_read_tokens": 240_000,
            "created_at": "2026-12-30T01:00:00Z",
        }
    )
    _write_jsonl(conv / ".system_generated" / "logs" / "transcript.jsonl", rows)

    scan = scan_antigravity_session(conv)
    assert scan.checkpoint_count == 30
    assert scan.full_compact_count == 0
    dec, _, _ = evaluate_runtime_session(scan=scan, workspace=ws, home_dir=tmp_path)
    assert dec.zone == Zone.GREEN
    assert dec.compaction["checkpoint_count"] == 30
    assert dec.compaction["full_compact_count"] == 0

    # Claude Code microcompact_boundary MUST NOT increment full_compact_count or wipe inline image count
    cc_micro = tmp_path / "cc_micro.jsonl"
    _write_jsonl(
        cc_micro,
        [
            {
                "type": "user",
                "message": {"role": "user", "content": [{"type": "image", "source": {"data": "AAAA" * 1000}}]},
            },
            {"type": "system", "subtype": "microcompact_boundary"},
            {"type": "system", "subtype": "microcompact_boundary"},
            {
                "type": "assistant",
                "timestamp": "2026-12-30T01:00:00Z",
                "message": {
                    "role": "assistant",
                    "model": "claude-sonnet-4-5",
                    "usage": {"input_tokens": 5_000, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 100_000},
                    "content": [{"type": "text", "text": "ok"}],
                },
            },
        ],
    )
    cc_scan = scan_claude_session(cc_micro)
    assert cc_scan.micro_compact_count == 2
    assert cc_scan.full_compact_count == 0
    assert cc_scan.image_count == 1  # Microcompact preserved active inline image count


# ---------------------------------------------------------------------------
# Gate 12: Compaction verification recovers health & unblocks guard item 8
# ---------------------------------------------------------------------------


def test_gate_12_compaction_verification_recovers_health_and_unblocks_guard(tmp_path: Path, capsys) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    conv = tmp_path / "brain" / "sess-compact-recover"
    _write_jsonl(
        conv / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {"type": "CHECKPOINT", "id": "cp-1", "content": "# Resuming from a compaction\nSummary 1"},
            {"type": "CHECKPOINT", "id": "cp-2", "content": "# Resuming from a compaction\nSummary 2"},
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-xhigh",
                "input_tokens": 5_000,
                "cache_read_tokens": 150_000,
                "created_at": "2026-12-30T01:00:00Z",
            },
        ],
    )

    # Before verification: 2 unverified full compacts -> YELLOW & guard item 8 blocked
    assert main(["status", "--workspace", str(ws), "--home-dir", str(tmp_path), "--harness", "antigravity", "--scan-path", str(conv), "--json"]) == 0
    before = json.loads(capsys.readouterr().out)
    assert before["zone"] == "YELLOW"
    assert before["compaction"]["unverified_compacts"] == 2
    assert before["compact_guard"]["checks"]["8_fresh_compact_chain_and_confirmed_ops"] is False

    # Run --verify-compact -> persists verification and recovers to GREEN!
    assert main(["status", "--workspace", str(ws), "--home-dir", str(tmp_path), "--harness", "antigravity", "--scan-path", str(conv), "--verify-compact", "--json"]) == 0
    after = json.loads(capsys.readouterr().out)
    assert after["zone"] == "GREEN"
    assert after["compaction"]["unverified_compacts"] == 0
    assert after["compaction"]["verification"]["verified"] is True

    # Subsequent query without --verify-compact still remembers verification!
    assert main(["status", "--workspace", str(ws), "--home-dir", str(tmp_path), "--harness", "antigravity", "--scan-path", str(conv), "--json"]) == 0
    persisted = json.loads(capsys.readouterr().out)
    assert persisted["zone"] == "GREEN"
    assert persisted["compaction"]["unverified_compacts"] == 0


# ---------------------------------------------------------------------------
# Gate 13: Post-compaction immediately clears stale 508K tokens until new usage
# ---------------------------------------------------------------------------


def test_gate_13_post_compaction_clears_stale_precompact_tokens_until_new_usage(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    conv = tmp_path / "brain" / "sess-epoch-clear"
    t_path = conv / ".system_generated" / "logs" / "transcript.jsonl"
    rows = [
        {
            "type": "PLANNER_RESPONSE",
            "model": "gemini-4-neon-xhigh",
            "input_tokens": 8_000,
            "cache_read_tokens": 500_000,
            "created_at": "2026-12-30T01:00:00Z",
        },
        {
            "type": "CHECKPOINT",
            "id": "cp-real-1",
            "content": "# Resuming from a compaction\nCompacted summary",
            "created_at": "2026-12-30T01:01:00Z",
        },
    ]
    _write_jsonl(t_path, rows)

    # Immediately after compaction (no new PLANNER_RESPONSE yet): stale 508K MUST be cleared -> UNKNOWN / COMPACT_PENDING!
    scan_pending = scan_antigravity_session(conv)
    assert scan_pending.compaction_pending is True
    assert scan_pending.context_epoch == 1
    dec_pending, _, _ = evaluate_runtime_session(scan=scan_pending, workspace=ws, home_dir=tmp_path)
    assert dec_pending.zone == Zone.UNKNOWN
    assert "COMPACT_PENDING" in dec_pending.reason_codes
    assert dec_pending.window_resolution["used_tokens"] is None

    # Once a post-compaction PLANNER_RESPONSE arrives at 120K -> accurate 23.4% GREEN!
    rows.append(
        {
            "type": "PLANNER_RESPONSE",
            "model": "gemini-4-neon-xhigh",
            "input_tokens": 10_000,
            "cache_read_tokens": 110_000,
            "created_at": "2026-12-30T01:02:00Z",
        }
    )
    _write_jsonl(t_path, rows)
    scan_after = scan_antigravity_session(conv)
    assert scan_after.compaction_pending is False
    dec_after, _, _ = evaluate_runtime_session(scan=scan_after, workspace=ws, home_dir=tmp_path)
    assert dec_after.zone == Zone.GREEN
    assert dec_after.effective_context_pct == pytest.approx(23.44, abs=0.05)


# ---------------------------------------------------------------------------
# Gate 14: Sustained RED across 100 turns & 24h -> ZERO repeat; RED->GREEN resets!
# ---------------------------------------------------------------------------


def test_gate_14_sustained_red_100_turns_zero_repeat_and_recovery_resets_state(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    conv = tmp_path / "brain" / "sess-red-100"
    t_path = conv / ".system_generated" / "logs" / "transcript.jsonl"
    base_now = 1_800_000_000.0

    def _write_tokens(tok: int, turn_n: int) -> None:
        rows = [{"type": "USER_INPUT", "content": f"t{i}"} for i in range(turn_n)]
        rows.append(
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-xhigh",
                "input_tokens": tok,
                "cache_read_tokens": 0,
                "created_at": "2026-12-30T01:00:00Z",
            }
        )
        _write_jsonl(t_path, rows)

    payload = {
        "hookEventName": "PreInvocation",
        "conversationId": "sess-red-100",
        "rootConversationId": "sess-red-100",
        "artifactDirectoryPath": str(conv),
        "workspacePaths": [str(ws)],
    }

    # Enter RED (450K / 512K = 87.9%) -> emits ONCE
    _write_tokens(450_000, 10)
    first = run_hook_event("antigravity", payload, home_dir=tmp_path, now=base_now)
    assert "injectSteps" in first

    # Chat 100 more turns & advance clock 24h while staying in RED (below 95%) -> ZERO repeats!
    for step in range(1, 101):
        _write_tokens(455_000 + (step * 100), 10 + step)
        silent = run_hook_event("antigravity", payload, home_dir=tmp_path, now=base_now + step * 900)
        assert silent == {}, f"Unexpected repeat alert at sustained RED turn {step}"

    # Recover to GREEN (200K / 512K = 39.1%) -> persists GREEN state quietly
    _write_tokens(200_000, 111)
    assert run_hook_event("antigravity", payload, home_dir=tmp_path, now=base_now + 100_000) == {}

    # Escalate back to RED (450K) -> alerts cleanly again because recovery was persisted!
    _write_tokens(450_000, 112)
    re_alert = run_hook_event("antigravity", payload, home_dir=tmp_path, now=base_now + 100_100)
    assert "injectSteps" in re_alert


# ---------------------------------------------------------------------------
# Gate 15: 95% Critical Milestone fires ONCE per epoch + NEXT_STEP_OVERFLOW
# ---------------------------------------------------------------------------


def test_gate_15_critical_95_milestone_fires_once_per_epoch_plus_next_step_overflow(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    conv = tmp_path / "brain" / "sess-crit-95"
    t_path = conv / ".system_generated" / "logs" / "transcript.jsonl"
    payload = {
        "hookEventName": "PreInvocation",
        "conversationId": "sess-crit-95",
        "rootConversationId": "sess-crit-95",
        "artifactDirectoryPath": str(conv),
        "workspacePaths": [str(ws)],
    }

    # 1. Cross RED (86% -> 441K/512K) -> fires once
    _write_jsonl(t_path, [{"type": "PLANNER_RESPONSE", "model": "gemini-4-neon", "input_tokens": 441_000, "cache_read_tokens": 0}])
    assert "injectSteps" in run_hook_event("antigravity", payload, home_dir=tmp_path, now=1_800_000_000.0)

    # 2. Cross 95% Critical (490K/512K = 95.7%) -> fires CRITICAL_MILESTONE once!
    _write_jsonl(t_path, [{"type": "PLANNER_RESPONSE", "model": "gemini-4-neon", "input_tokens": 490_000, "cache_read_tokens": 0}])
    crit1 = run_hook_event("antigravity", payload, home_dir=tmp_path, now=1_800_000_060.0)
    assert "CRITICAL_MILESTONE" in crit1["injectSteps"][0]["systemMessage"]["systemMessage"]

    # 3. 96% and 97% in same epoch -> strictly silent!
    _write_jsonl(t_path, [{"type": "PLANNER_RESPONSE", "model": "gemini-4-neon", "input_tokens": 495_000, "cache_read_tokens": 0}])
    assert run_hook_event("antigravity", payload, home_dir=tmp_path, now=1_800_000_120.0) == {}

    # 4. Known next_step_delta_tokens >= remaining headroom -> NEXT_STEP_OVERFLOW
    dec_ov = evaluate_session(
        SessionMetrics(
            role="coding",
            harness="antigravity",
            model_name="gemini-4-neon",
            context_tokens=480_000,
            next_step_delta_tokens=40_000,  # remaining = 32,000 -> overflow!
        )
    )
    assert dec_ov.zone == Zone.RED
    assert "NEXT_STEP_OVERFLOW" in dec_ov.reason_codes
    assert dec_ov.projected_pct == pytest.approx(101.56, abs=0.05)


# ---------------------------------------------------------------------------
# Gate 16: 12 sessions in same workspace (role/mute/snooze isolation, config v2,
#          v1 migration + backup, conflict error, CLI/Hook/MCP 100% parity)
# ---------------------------------------------------------------------------


def test_gate_16_12_sessions_same_workspace_role_mute_snooze_config_v2_and_parity(
    tmp_path: Path, capsys
) -> None:
    ws = tmp_path / "studio_ws"
    ws.mkdir()
    home = tmp_path / "home"
    home.mkdir()

    # Seed legacy v1 config.json (no schema_version) -> must auto-migrate in memory & create .bak on first write!
    ws_cfg = ws / ".handoff-mem" / "config.json"
    ws_cfg.parent.mkdir(parents=True)
    ws_cfg.write_text(json.dumps({"version": "0.2.0", "default_harness": "antigravity"}) + "\n", encoding="utf-8")

    # Configure preset & per-session roles via CLI across 12 studio sessions
    assert main(["config", "preset", "balanced", "--workspace", str(ws), "--home-dir", str(home), "--json"]) == 0
    capsys.readouterr()
    assert list(ws_cfg.parent.glob("config.json.bak.*"))  # Backup created before mutating v1!

    roles_assigned = {
        "sess-01": "orchestrator",
        "sess-02": "visual",
        "sess-03": "ops",
        "sess-04": "writing",
    }
    for sid, rname in roles_assigned.items():
        assert main(["config", "set", "role", rname, "--session", sid, "--workspace", str(ws), "--home-dir", str(home), "--json"]) == 0
        capsys.readouterr()

    # Verify independent role resolution across all 12 sessions (unmapped sess-05..12 stay `unresolved`, NOT all CODING!)
    assert resolve_effective_policy(workspace=ws, home_dir=home, session_id="sess-01").role == "orchestrator"
    assert resolve_effective_policy(workspace=ws, home_dir=home, session_id="sess-02").role == "visual"
    assert resolve_effective_policy(workspace=ws, home_dir=home, session_id="sess-03").role == "ops"
    assert resolve_effective_policy(workspace=ws, home_dir=home, session_id="sess-09").role == "unresolved"

    # config show --explain & --check
    assert main(["config", "show", "--session", "sess-01", "--explain", "--workspace", str(ws), "--home-dir", str(home), "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["role"] == "orchestrator"
    assert shown["explain"]["role"] == "workspace:session[sess-01]"

    assert main(["config", "show", "--check", "--workspace", str(ws), "--home-dir", str(home), "--json"]) == 0
    chk = json.loads(capsys.readouterr().out)
    assert chk["ok"] is True

    # Mute sess-01, snooze sess-02 -> sess-01 & sess-02 silent in Hook, sess-03 STILL alerts!
    assert main(["config", "mute", "on", "--session", "sess-01", "--harness", "antigravity", "--workspace", str(ws), "--home-dir", str(home), "--json"]) == 0
    capsys.readouterr()
    assert main(["config", "snooze", "2h", "--session", "sess-02", "--harness", "antigravity", "--workspace", str(ws), "--home-dir", str(home), "--json"]) == 0
    capsys.readouterr()

    for sid in ("sess-01", "sess-02", "sess-03"):
        cdir = tmp_path / "brain" / sid
        _write_jsonl(
            cdir / ".system_generated" / "logs" / "transcript.jsonl",
            [
                {"type": "CHECKPOINT", "id": f"cp-{sid}", "content": "# Resuming from a compaction\nPrior compact"},
                {"type": "PLANNER_RESPONSE", "model": "gemini-4-neon", "input_tokens": 460_000, "cache_read_tokens": 0},
            ],
        )

    def _hook(sid: str) -> Dict[str, Any]:
        return run_hook_event(
            "antigravity",
            {
                "hookEventName": "PreInvocation",
                "conversationId": sid,
                "rootConversationId": sid,
                "artifactDirectoryPath": str(tmp_path / "brain" / sid),
                "workspacePaths": [str(ws)],
            },
            home_dir=home,
        )

    assert _hook("sess-01") == {}  # Muted
    assert _hook("sess-02") == {}  # Snoozed
    assert "injectSteps" in _hook("sess-03")  # Unaffected sibling session alerts!

    # Active `status` query on muted sess-01 MUST still report real RED!
    assert main(["status", "--workspace", str(ws), "--home-dir", str(home), "--harness", "antigravity", "--session-id", "sess-01", "--scan-path", str(tmp_path / "brain" / "sess-01"), "--json"]) == 0
    st_muted = json.loads(capsys.readouterr().out)
    assert st_muted["zone"] == "RED"
    assert st_muted["notification_state"]["muted"] is True

    # CLI / Hook / MCP 100% decision parity for same (telemetry + config + time)
    scan_s3 = scan_antigravity_session(tmp_path / "brain" / "sess-03", now=1_800_000_000.0)
    dec_rt, _, _ = evaluate_runtime_session(
        scan=scan_s3, workspace=ws, home_dir=home, session_id="sess-03", now=1_800_000_000.0
    )
    srv = HandoffMemMCPServer(
        db_path=ws / ".handoff-mem" / "memory.sqlite3",
        hot_dir=ws / ".handoff-mem" / "hot",
        workspace=ws,
        home_dir=home,
    )
    try:
        mcp_out = srv._call_tool(
            "session_status",
            {
                "harness": "antigravity",
                "session_id": "sess-03",
                "scan_path": str(tmp_path / "brain" / "sess-03"),
                "telemetry_as_of": 1_800_000_000.0,
            },
        )
    finally:
        srv.close()
    assert mcp_out["zone"] == dec_rt.zone.value
    assert mcp_out["action"] == dec_rt.action.value
    assert mcp_out["role"] == dec_rt.role == "ops"
    assert mcp_out["effective_context_limit"] == dec_rt.effective_context_limit == 512_000
    assert mcp_out["effective_context_pct"] == dec_rt.effective_context_pct

    # Same-specificity conflicting rules MUST raise ConfigConflictError
    ws_cfg.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "preset": "balanced",
                "rules": [
                    {"match": {"harness": "antigravity"}, "set": {"yellow_pct": 65}},
                    {"match": {"model": "gemini-4-neon"}, "set": {"yellow_pct": 75}},
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ConfigConflictError):
        resolve_effective_policy(workspace=ws, home_dir=home, harness="antigravity", model_name="gemini-4-neon")


# ---------------------------------------------------------------------------
# Gate 17: Subscription user > 200K never gets API surcharge vs API price tier
# ---------------------------------------------------------------------------


def test_gate_17_subscription_over_200k_no_api_surcharge_vs_api_price_tier_guard() -> None:
    # Subscription (default for claude-code) at 250K -> price tier OFF, no PRICE_TIER_* codes
    sub_dec = evaluate_session(
        SessionMetrics(
            role="coding",
            harness="claude-code",
            provider="anthropic",
            model_name="claude-sonnet-4-5",
            billing_mode="subscription",
            context_tokens=250_000,
            last_input_tokens=250_000,
        )
    )
    assert sub_dec.billing["price_tier_enabled"] is False
    assert "PRICE_TIER_NEAR" not in sub_dec.reason_codes
    assert "PRICE_TIER_CROSSED" not in sub_dec.reason_codes

    # API mode on registered `direct-api` harness at 185K (92.5% of 200K tier) -> PRICE_TIER_NEAR
    api_near = evaluate_session(
        SessionMetrics(
            role="coding",
            harness="direct-api",
            provider="anthropic",
            model_name="claude-sonnet-4-5-1m",
            billing_mode="auto",  # direct-api defaults to billing_mode="api"!
            context_tokens=185_000,
            last_input_tokens=185_000,
            manual_context_limit=1_000_000,
        )
    )
    assert api_near.billing["billing_mode"] == "api"
    assert api_near.billing["price_tier_enabled"] is True
    assert "PRICE_TIER_NEAR" in api_near.reason_codes

    # API mode on `direct-api` at 210K (> 200K tier) -> PRICE_TIER_CROSSED
    api_crossed = evaluate_session(
        SessionMetrics(
            role="coding",
            harness="direct-api",
            provider="anthropic",
            model_name="claude-sonnet-4-5-1m",
            billing_mode="auto",
            context_tokens=210_000,
            last_input_tokens=210_000,
            manual_context_limit=1_000_000,
        )
    )
    assert "PRICE_TIER_CROSSED" in api_crossed.reason_codes
    assert api_crossed.zone == Zone.YELLOW


# ---------------------------------------------------------------------------
# Gate 18: MCP session_status({}) -> UNKNOWN & handoff_create emits spawn_command
# ---------------------------------------------------------------------------


def test_gate_18_mcp_empty_args_returns_unknown_and_handoff_emits_spawn_command(tmp_path: Path) -> None:
    srv = HandoffMemMCPServer(
        db_path=tmp_path / ".handoff-mem" / "memory.sqlite3",
        hot_dir=tmp_path / ".handoff-mem" / "hot",
        workspace=tmp_path,
        home_dir=tmp_path,
    )
    try:
        empty_st = srv._call_tool("session_status", {})
        assert empty_st["zone"] == "UNKNOWN"
        assert empty_st["cache_evidence"]["forecast"] == "UNKNOWN"
        assert "INSUFFICIENT_TELEMETRY" in empty_st["reason_codes"]

        ho = srv._call_tool(
            "handoff_create",
            {
                "scope": "gate18",
                "task_id": "t-spawn",
                "role": "coding",
                "source_session": "sess-src-18",
                "goal": "Verify spawn_command output",
                "live_facts": ["Unit tests ready"],
                "locked_decisions": [{"decision": "Use product.v1.ConversationService"}],
                "file_locators": [{"path": "src/handoff_mem/adapters/antigravity.py"}],
                "next_step": "Run handoff-mem spawn",
            },
        )
        assert "spawn_command" in ho
        assert "spawn --snapshot" in ho["spawn_command"]
        assert ho["snapshot_path"] in ho["spawn_command"]
    finally:
        srv.close()


# ---------------------------------------------------------------------------
# Gate 19: Antigravity spawn --pin auto on PINNED source inherits pin/project/group
#          and retires source with GetConversation read-back verification!
# ---------------------------------------------------------------------------


def test_gate_19_antigravity_spawn_pinned_source_inherits_pin_project_group_and_retires_with_verify(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    snap = tmp_path / "ho-demo-1.md"
    snap.write_text(
        "---\ntask_id: demo-19\nrole: orchestrator\nsource_session: conv-src-pinned\n---\n\n"
        "# Handoff: Studio Control v2\n\n## 9. Unique Next Step\n- Action: Run final audit\n",
        encoding="utf-8",
    )

    state: Dict[str, Dict[str, Any]] = {
        "conv-src-pinned": {
            "id": "conv-src-pinned",
            "metadata": {"projectId": "proj-studio-01"},
            "annotations": {
                "title": "Control Room",
                "pinned": True,
                "archived": False,
                "tags": ["studio"],
                "conversationGroupId": "grp-core",
            },
        }
    }
    rpc_log: List[Dict[str, Any]] = []

    def fake_rpc(addr: str, endpoint: str, payload: Dict[str, Any], token: str) -> Dict[str, Any]:
        assert "DeleteConversation" not in endpoint  # NEVER delete!
        assert endpoint.startswith("product.v1.ConversationService/")
        rpc_log.append({"endpoint": endpoint, "payload": payload})
        if endpoint.endswith("/GetConversation"):
            return state[payload["conversationId"]]
        if endpoint.endswith("/CreateConversation"):
            assert isinstance(payload["prompt"], list) and payload["prompt"][0]["text"]
            new_id = "conv-new-19"
            state[new_id] = {
                "id": new_id,
                "metadata": {"projectId": payload.get("projectId", "")},
                "annotations": {"title": payload.get("title", ""), "pinned": False, "tags": payload.get("tags", [])},
            }
            return {"conversation": state[new_id]}
        if endpoint.endswith("/UpdateConversation"):
            cid = payload["conversationId"]
            assert "annotations" in payload and isinstance(payload["annotations"], dict)
            state[cid]["annotations"].update(payload["annotations"])
            return state[cid]
        raise AssertionError(f"Unexpected endpoint: {endpoint}")

    import handoff_mem.adapters.antigravity as agy_mod

    monkeypatch.setattr(agy_mod, "_rpc_post", fake_rpc)
    monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", "127.0.0.1:41999")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "secret-tok-19")
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", "conv-src-pinned")
    monkeypatch.delenv("ANTIGRAVITY_PROJECT_ID", raising=False)

    rc = main(["spawn", "--snapshot", str(snap), "--pin", "auto", "--retire", "mark", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["spawn_status"] == "spawned"
    assert out["conversation_id"] == "conv-new-19"
    assert out["project_id"] == "proj-studio-01"
    assert out["pinned"] is True
    assert out["new_window_verified"] is True
    assert out["inherited_group_id"] == "grp-core"
    assert out["source_retired"] is True
    assert out["source_retired_verified"] is True
    assert "secret-tok-19" not in json.dumps(out)

    # Verify strict order: Get(src) -> Create(new) -> Update(new) -> Get(new) -> Update(src) -> Get(src)
    endpoints = [entry["endpoint"].split("/")[-1] for entry in rpc_log]
    assert endpoints == [
        "GetConversation",
        "CreateConversation",
        "UpdateConversation",
        "GetConversation",
        "UpdateConversation",
        "GetConversation",
    ]
    assert state["conv-new-19"]["annotations"]["pinned"] is True
    assert state["conv-new-19"]["annotations"]["conversationGroupId"] == "grp-core"
    assert state["conv-src-pinned"]["annotations"]["pinned"] is False
    assert state["conv-src-pinned"]["annotations"]["title"] == "Control Room [已交接]"
    assert state["conv-src-pinned"]["annotations"]["tags"] == ["studio", "handed-off"]


# ---------------------------------------------------------------------------
# Gate 20: Antigravity spawn --pin auto on UNPINNED source never pollutes pinned bar
# ---------------------------------------------------------------------------


def test_gate_20_antigravity_spawn_unpinned_source_never_pollutes_pinned_bar() -> None:
    state: Dict[str, Dict[str, Any]] = {
        "conv-src-unpinned": {
            "id": "conv-src-unpinned",
            "metadata": {"projectId": "proj-1"},
            "annotations": {"title": "Scratch Chat", "pinned": False, "tags": []},
        }
    }
    updates: List[Dict[str, Any]] = []

    def fake_rpc(addr: str, endpoint: str, payload: Dict[str, Any], token: str) -> Dict[str, Any]:
        if endpoint.endswith("/GetConversation"):
            return state[payload["conversationId"]]
        if endpoint.endswith("/CreateConversation"):
            state["conv-new-20"] = {"id": "conv-new-20", "annotations": {"pinned": False, "tags": []}}
            return {"conversation": state["conv-new-20"]}
        if endpoint.endswith("/UpdateConversation"):
            updates.append(payload)
            state[payload["conversationId"]]["annotations"].update(payload["annotations"])
            return state[payload["conversationId"]]
        return {}

    res = create_pinned_handoff_conversation(
        title="Scratch Chat v2",
        seed_prompt="[handoff-mem] Resume",
        pin_mode="auto",
        source_retire="mark",
        source_conversation_id="conv-src-unpinned",
        ls_address="127.0.0.1:41999",
        csrf_token="tok-20",
        rpc_caller=fake_rpc,
    )
    assert res["spawn_status"] == "spawned"
    assert res["pinned"] is False
    assert state["conv-new-20"]["annotations"]["pinned"] is False
    # NEVER updated new window with pinned=True!
    assert not any(u["conversationId"] == "conv-new-20" for u in updates)


# ---------------------------------------------------------------------------
# Gate 21: Antigravity retire preserves tags, supports archive, and new failure
#          leaves old window 100% untouched!
# ---------------------------------------------------------------------------


def test_gate_21_antigravity_retire_preserves_tags_archive_and_atomic_failure_guard() -> None:
    # Part A: archive mode preserves existing tags, dedups [已交接] & handed-off
    state: Dict[str, Dict[str, Any]] = {
        "conv-src-21": {
            "id": "conv-src-21",
            "metadata": {"projectId": "proj-21"},
            "annotations": {
                "title": "Ops Room [已交接]",
                "pinned": True,
                "archived": False,
                "tags": ["ops", "prod", "handed-off"],
            },
        }
    }

    def fake_rpc_archive(addr: str, endpoint: str, payload: Dict[str, Any], token: str) -> Dict[str, Any]:
        if endpoint.endswith("/GetConversation"):
            return state[payload["conversationId"]]
        if endpoint.endswith("/CreateConversation"):
            state["conv-new-21"] = {"id": "conv-new-21", "annotations": {"pinned": False}}
            return {"conversation": state["conv-new-21"]}
        if endpoint.endswith("/UpdateConversation"):
            state[payload["conversationId"]]["annotations"].update(payload["annotations"])
            return state[payload["conversationId"]]
        return {}

    res = create_pinned_handoff_conversation(
        title="Ops Room v2",
        seed_prompt="[handoff-mem] Resume",
        pin_mode="auto",
        source_retire="archive",
        source_conversation_id="conv-src-21",
        ls_address="127.0.0.1:41999",
        csrf_token="tok-21",
        rpc_caller=fake_rpc_archive,
    )
    assert res["source_retired"] is True
    assert res["source_retired_verified"] is True
    src_ann = state["conv-src-21"]["annotations"]
    assert src_ann["archived"] is True
    assert src_ann["pinned"] is False
    assert src_ann["title"] == "Ops Room [已交接]"  # No duplicate suffix!
    assert src_ann["tags"] == ["ops", "prod", "handed-off"]  # Original tags preserved + deduped!

    # Part B: When CreateConversation fails OR new-window pin verification fails -> source NEVER modified!
    source_updates = []

    def fake_rpc_create_fail(addr: str, endpoint: str, payload: Dict[str, Any], token: str) -> Dict[str, Any]:
        if endpoint.endswith("/GetConversation"):
            return {"id": "conv-src-21b", "annotations": {"pinned": True, "title": "Precious"}}
        if endpoint.endswith("/CreateConversation"):
            raise RuntimeError("HTTP 500 CreateConversation failed")
        if endpoint.endswith("/UpdateConversation"):
            source_updates.append(payload)
        return {}

    with pytest.raises(RuntimeError, match="CreateConversation failed"):
        create_pinned_handoff_conversation(
            title="Fail Create",
            seed_prompt="seed",
            pin_mode="auto",
            source_retire="archive",
            source_conversation_id="conv-src-21b",
            ls_address="127.0.0.1:41999",
            csrf_token="tok-21",
            rpc_caller=fake_rpc_create_fail,
        )
    assert source_updates == []

    # Pin read-back verification fails (GetConversation shows pinned=False on new window) -> source NEVER touched!
    def fake_rpc_pin_fail(addr: str, endpoint: str, payload: Dict[str, Any], token: str) -> Dict[str, Any]:
        if endpoint.endswith("/GetConversation"):
            if payload["conversationId"] == "conv-src-21c":
                return {"id": "conv-src-21c", "annotations": {"pinned": True, "title": "Precious"}}
            return {"id": "conv-new-21c", "annotations": {"pinned": False}}  # Verification fails!
        if endpoint.endswith("/CreateConversation"):
            return {"conversation": {"id": "conv-new-21c", "annotations": {"pinned": False}}}
        if endpoint.endswith("/UpdateConversation"):
            if payload["conversationId"] == "conv-src-21c":
                source_updates.append(payload)
            return {"id": payload["conversationId"], "annotations": {"pinned": False}}
        return {}

    res_pf = create_pinned_handoff_conversation(
        title="Fail Pin Verify",
        seed_prompt="seed",
        pin_mode="auto",
        source_retire="archive",
        source_conversation_id="conv-src-21c",
        ls_address="127.0.0.1:41999",
        csrf_token="tok-21",
        rpc_caller=fake_rpc_pin_fail,
    )
    assert res_pf["new_window_verified"] is False
    assert res_pf["source_retired"] is False
    assert source_updates == []


# ---------------------------------------------------------------------------
# Gate 22: Zero-LLM drift (RESTORE 5-line anchor card / HANDOFF),
#          potential media non-blocking, & 3-session calibration diagnostics
# ---------------------------------------------------------------------------


def test_gate_22_zero_llm_drift_restore_card_potential_media_and_calibration(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    db_path = ws / ".handoff-mem" / "memory.sqlite3"
    with ColdDB(db_path) as db:
        db.record(
            kind="decision",
            title="Use SQLite WAL cold vault",
            body="Keep pure Python stdlib zero-dependency SQLite WAL.",
            importance=5,
        )
        db.record(
            kind="dead_end",
            title="Standalone HTTP daemon (`src/http_memory_daemon.py`)",
            body="Rejected `src/http_memory_daemon.py` due to port conflicts.",
            importance=5,
        )

    # Antigravity transcript that mutates the forbidden file 3x -> D1(30) + D2(25) = 55 -> RESTORE!
    conv = tmp_path / "brain" / "sess-drift-22"
    _write_jsonl(
        conv / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {"type": "USER_INPUT", "content": "Update daemon script"},
            {"type": "GENERIC", "tool_name": "edit_file", "path": "src/http_memory_daemon.py"},
            {"type": "GENERIC", "tool_name": "edit_file", "path": "src/http_memory_daemon.py"},
            {"type": "GENERIC", "tool_name": "edit_file", "path": "src/http_memory_daemon.py"},
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon",
                "input_tokens": 50_000,
                "cache_read_tokens": 50_000,
                "created_at": "2026-12-30T01:00:00Z",
            },
        ],
    )
    scan = scan_antigravity_session(conv)
    dec, _, _ = evaluate_runtime_session(scan=scan, workspace=ws, home_dir=tmp_path)
    assert dec.drift["score"] == 55
    assert dec.drift["level"] == "MODERATE"
    assert dec.action == Action.RESTORE
    assert dec.restore_card
    assert len(dec.restore_card.splitlines()) == 5
    assert "DRIFT_DEAD_END_RELAPSE" in dec.reason_codes
    assert "DRIFT_EDIT_CMD_LOOP" in dec.reason_codes

    # D4/D5 alone NEVER push RED (strictly diagnostic-only)
    dec_d45 = evaluate_session(
        SessionMetrics(
            role="coding",
            harness="antigravity",
            model_name="gemini-4-neon",
            context_tokens=100_000,
            recent_correction_count=10,
            response_bloat_ratio=4.5,
        )
    )
    assert dec_d45.zone == Zone.GREEN
    assert dec_d45.diagnostics["drift_observations"]["d4_d5_diagnostic_only"] is True

    # P1-2: Directory-only `potential` media never forces RED even at huge W5
    dec_pot = evaluate_session(
        SessionMetrics(
            role="visual",
            harness="antigravity",
            model_name="gemini-4-neon",
            context_tokens=100_000,
            media_count=10,
            b10_mib=150.0,
            w5_mib=250.0,
            media_evidence_level=MediaEvidenceLevel.POTENTIAL.value,
        )
    )
    assert dec_pot.zone == Zone.GREEN
    assert "MEDIA_POTENTIAL_ADVISORY" in dec_pot.reason_codes

    # Calibration suggestion after 3 independent COMPACT_AUTO sessions (never mutates window!)
    store = NotificationStore(resolve_notification_db_path(ws, home_dir=tmp_path))
    for i, obs in enumerate((508_000, 512_000, 515_000), start=1):
        store.record_calibration_sample(
            harness="antigravity",
            model_norm="gemini-4-neon",
            session_id=f"cal-sess-{i}",
            compact_event_id=f"cp-{i}",
            observed_tokens=obs,
            workspace=ws,
        )
    cal = store.get_calibration_suggestion(harness="antigravity", model_norm="gemini-4-neon")
    assert cal is not None
    assert cal["distinct_sessions"] == 3
    assert cal["median_compact_tokens"] == 512_000


# ---------------------------------------------------------------------------
# Multiprocess Concurrency Test: SQLite BEGIN IMMEDIATE hook deduplication
# ---------------------------------------------------------------------------


def test_multiprocess_concurrent_hook_dedup(tmp_path: Path) -> None:
    """Spawn 6 real concurrent Python processes invoking `handoff-mem hook` on the same RED session.

    SQLite transactional dedup MUST guarantee strictly 1 process emits the alert and 5 return `{}`.
    """
    ws = tmp_path / "ws"
    (ws / ".handoff-mem").mkdir(parents=True)
    conv = tmp_path / "brain" / "sess-concurrent-red"
    _write_jsonl(
        conv / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {"type": "USER_INPUT", "content": "heavy session"},
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-xhigh",
                "input_tokens": 10_000,
                "cache_read_tokens": 450_000,
                "created_at": "2026-12-30T01:00:00Z",
            },
        ],
    )
    payload_str = json.dumps(
        {
            "hookEventName": "PreInvocation",
            "conversationId": "sess-concurrent-red",
            "rootConversationId": "sess-concurrent-red",
            "artifactDirectoryPath": str(conv),
            "workspacePaths": [str(ws)],
        }
    )
    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    env = dict(os.environ)
    env["PYTHONPATH"] = src_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env.pop("HANDOFF_MEM_HOOK_FORCE", None)

    def _invoke(_idx: int) -> Dict[str, Any]:
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "handoff_mem.cli",
                "hook",
                "--harness",
                "antigravity",
                "--event",
                "PreInvocation",
                "--workspace",
                str(ws),
                "--home-dir",
                str(tmp_path),
            ],
            input=payload_str,
            text=True,
            capture_output=True,
            env=env,
            timeout=20,
        )
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout.strip())

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_invoke, range(6)))

    emitted = [r for r in results if "injectSteps" in r]
    silent = [r for r in results if r == {}]
    assert len(emitted) == 1, f"Expected strictly 1 concurrent emission, got {len(emitted)}"
    assert len(silent) == 5


# ---------------------------------------------------------------------------
# Audit Rework Regressions (S0-1..S0-4, S1-1..S1-8, S2-1..S2-4 + DRIFT Debounce)
# ---------------------------------------------------------------------------


def test_audit_s0_1_d2_antigravity_real_tool_calls_and_exit_code_whitelist(tmp_path: Path) -> None:
    """S0-1: Normal successful tool calls (update_focus, read_file, run_command exit_code=0) MUST produce D2=0;
    only repeated whitelisted file edits with non-empty paths OR repeated failing commands (exit_code!=0) trigger D2=25.
    Full compaction clears D2 history.
    """
    ws = tmp_path / "ws"
    ws.mkdir()

    # 1. Five consecutive healthy PLANNER_RESPONSE tool_calls (update_focus, read_file, run_command exit_code=0, edit_file without path)
    conv_ok = tmp_path / "brain" / "sess-d2-clean"
    ok_rows: List[Dict[str, Any]] = []
    for i in range(5):
        ok_rows.append({"type": "USER_INPUT", "content": f"Check item {i}"})
        ok_rows.append(
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-xhigh",
                "input_tokens": 10_000,
                "cache_read_tokens": 100_000,
                "created_at": f"2026-12-30T01:0{i}:00Z",
                "tool_calls": [
                    {"id": f"uf-{i}", "name": "update_focus", "arguments": "{}"},
                    {"id": f"rf-{i}", "name": "read_file", "arguments": json.dumps({"Path": "src/app.py"})},
                    {"id": f"ed-empty-{i}", "name": "edit_file", "arguments": "{}"},
                    {"id": f"rc-{i}", "name": "run_command", "arguments": json.dumps({"CommandLine": "pytest tests/"})},
                ],
            }
        )
        ok_rows.append({"type": "GENERIC", "tool_call_id": f"rc-{i}", "exit_code": 0})
    _write_jsonl(conv_ok / ".system_generated" / "logs" / "transcript.jsonl", ok_rows)
    scan_ok = scan_antigravity_session(conv_ok)
    assert scan_ok.repeated_edit_or_cmd_count == 0
    dec_ok, _, _ = evaluate_runtime_session(scan=scan_ok, workspace=ws, home_dir=tmp_path)
    assert dec_ok.drift["score"] == 0
    assert dec_ok.action == Action.KEEP

    # 2. Real Antigravity PLANNER_RESPONSE.tool_calls editing same normalized file path (with outer escaped quotes) 3x -> D2=25
    conv_edit = tmp_path / "brain" / "sess-d2-edit"
    _write_jsonl(
        conv_edit / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {"type": "USER_INPUT", "content": "Fix bug"},
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-xhigh",
                "input_tokens": 10_000,
                "cache_read_tokens": 100_000,
                "created_at": "2026-12-30T01:01:00Z",
                "tool_calls": [
                    {"id": "e1", "name": "replace_file_content", "arguments": json.dumps({"TargetFile": '"C:\\demo\\src\\mod.py"'})},
                    {"id": "e2", "name": "edit_file", "arguments": json.dumps({"Path": "c:/demo/src/mod.py"})},
                    {"id": "e3", "name": "write_file", "arguments": json.dumps({"path": '"C:/demo/src/mod.py"'})},
                ],
            },
        ],
    )
    scan_edit = scan_antigravity_session(conv_edit)
    assert scan_edit.repeated_edit_or_cmd_count == 3
    dec_edit, _, _ = evaluate_runtime_session(scan=scan_edit, workspace=ws, home_dir=tmp_path)
    assert dec_edit.drift["signals"]["d2_edit_or_cmd_loop"] == 25

    # 3. Same command failing 3x (exit_code=1) -> D2=25; subsequent exit_code=0 resets streak; full compaction clears trajectory
    conv_cmd = tmp_path / "brain" / "sess-d2-cmd"
    cmd_rows = [
        {"type": "PLANNER_RESPONSE", "model": "gemini-4-neon", "tool_calls": [{"id": "c1", "name": "run_command", "arguments": '{"CommandLine": "pytest -q"}'}]},
        {"type": "GENERIC", "tool_call_id": "c1", "exit_code": 1},
        {"type": "PLANNER_RESPONSE", "model": "gemini-4-neon", "tool_calls": [{"id": "c2", "name": "run_command", "arguments": '{"CommandLine": "pytest -q"}'}]},
        {"type": "GENERIC", "tool_call_id": "c2", "exit_code": 1},
        {"type": "PLANNER_RESPONSE", "model": "gemini-4-neon", "tool_calls": [{"id": "c3", "name": "run_command", "arguments": '{"CommandLine": "pytest -q"}'}]},
        {"type": "GENERIC", "tool_call_id": "c3", "exit_code": 1},
    ]
    _write_jsonl(conv_cmd / ".system_generated" / "logs" / "transcript.jsonl", cmd_rows)
    assert scan_antigravity_session(conv_cmd).repeated_edit_or_cmd_count == 3

    # Passing command resets streak for that command
    cmd_rows_pass = cmd_rows + [
        {"type": "PLANNER_RESPONSE", "model": "gemini-4-neon", "tool_calls": [{"id": "c4", "name": "run_command", "arguments": '{"CommandLine": "pytest -q"}'}]},
        {"type": "GENERIC", "tool_call_id": "c4", "exit_code": 0},
    ]
    _write_jsonl(conv_cmd / ".system_generated" / "logs" / "transcript.jsonl", cmd_rows_pass)
    assert scan_antigravity_session(conv_cmd).repeated_edit_or_cmd_count == 0

    # Full compaction clears pre-compaction D2 events
    cmd_rows_compacted = cmd_rows + [
        {"type": "CHECKPOINT", "id": "cp-clear", "content": "# Resuming from a compaction\nFresh start", "created_at": "2026-12-30T01:10:00Z"},
        {"type": "PLANNER_RESPONSE", "model": "gemini-4-neon", "input_tokens": 5_000, "cache_read_tokens": 50_000, "created_at": "2026-12-30T01:11:00Z"},
    ]
    _write_jsonl(conv_cmd / ".system_generated" / "logs" / "transcript.jsonl", cmd_rows_compacted)
    assert scan_antigravity_session(conv_cmd).repeated_edit_or_cmd_count == 0

    # 4. Claude Code & Codex strict D2 whitelist (is_error=False -> 0, is_error=True x3 -> 3)
    cc_log = tmp_path / "cc_d2.jsonl"
    _write_jsonl(
        cc_log,
        [
            {"type": "assistant", "message": {"role": "assistant", "model": "claude-sonnet-4-5", "content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "npm test"}}]}},
            {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "is_error": False}]}},
            {"type": "assistant", "message": {"role": "assistant", "model": "claude-sonnet-4-5", "content": [{"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "npm test"}}]}},
            {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t2", "is_error": False}]}},
            {"type": "assistant", "message": {"role": "assistant", "model": "claude-sonnet-4-5", "content": [{"type": "tool_use", "id": "t3", "name": "Edit", "input": {}}]}},
        ],
    )
    assert scan_claude_session(cc_log).repeated_edit_or_cmd_count == 0

    cc_fail = tmp_path / "cc_d2_fail.jsonl"
    cc_fail_rows: List[Dict[str, Any]] = []
    for i in range(3):
        cc_fail_rows.append({"type": "assistant", "message": {"role": "assistant", "model": "claude-sonnet-4-5", "content": [{"type": "tool_use", "id": f"b{i}", "name": "Bash", "input": {"command": "npm test"}}]}})
        cc_fail_rows.append({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"b{i}", "is_error": True}]}})
    _write_jsonl(cc_fail, cc_fail_rows)
    assert scan_claude_session(cc_fail).repeated_edit_or_cmd_count == 3

    cdx_log = tmp_path / "cdx_d2.jsonl"
    cdx_rows: List[Dict[str, Any]] = []
    for i in range(3):
        cdx_rows.append({"type": "response_item", "payload": {"type": "function_call", "call_id": f"x{i}", "name": "shell", "arguments": json.dumps({"command": "pytest"})}})
        cdx_rows.append({"type": "response_item", "payload": {"type": "function_call_output", "call_id": f"x{i}", "output": "Process exited with code 1\nFAILED"}})
    _write_jsonl(cdx_log, cdx_rows)
    assert scan_codex_session(cdx_log).repeated_edit_or_cmd_count == 3


def test_audit_s0_2_s1_1_v1_migration_drops_legacy_300_ttl_and_coding_role_and_scope_isolation(
    tmp_path: Path,
) -> None:
    """S0-2 & S1-1: v1 migration drops machine-default cache_ttl_sec=300 and default_role='coding';
    implicit cache (Antigravity Neon) stays UNKNOWN without fake (~Ns) countdown;
    multi-scope cold vault never leaks cross-project decisions or dead-ends!
    """
    ws = tmp_path / "ws"
    home = tmp_path / "home"
    home.mkdir()
    ws_cfg = ws / ".handoff-mem" / "config.json"
    ws_cfg.parent.mkdir(parents=True)
    ws_cfg.write_text(
        json.dumps(
            {
                "version": "0.2.0",
                "default_harness": "antigravity",
                "default_role": "coding",
                "cache_ttl_sec": 300,
            }
        )
        + "\n",
        encoding="utf-8",
    )

    pol = resolve_effective_policy(workspace=ws, home_dir=home, harness="antigravity", model_name="gemini-4-neon-xhigh")
    assert pol.role == "unresolved"
    assert pol.cache_ttl_sec is None
    assert any("v1" in w.lower() or "300" in w for w in pol.warnings)

    # Antigravity Neon session MUST stay Cache UNKNOWN, never fake WARM (~269s)!
    conv = tmp_path / "brain" / "sess-v1-neon"
    t_now = 1_800_000_031.0
    resp_iso = datetime.fromtimestamp(t_now - 31.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_jsonl(
        conv / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {"type": "USER_INPUT", "content": "Hello"},
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-xhigh",
                "input_tokens": 5_000,
                "cache_read_tokens": 200_000,
                "created_at": resp_iso,
            },
        ],
    )
    scan = scan_antigravity_session(conv, now=t_now)
    dec, _, _ = evaluate_runtime_session(scan=scan, workspace=ws, home_dir=home, now=t_now)
    assert dec.cache_evidence["forecast"] == "UNKNOWN"
    assert dec.cache_remaining_sec is None
    assert "(~" not in dec.status_line
    assert "WARM" not in dec.status_line

    # Even if user puts cache_ttl_sec=600 in workspace defaults, implicit Antigravity Neon MUST still be UNKNOWN
    update_config_key("cache_ttl_sec", 600, workspace=ws, home_dir=home, scope="workspace")
    dec_def_ttl, _, _ = evaluate_runtime_session(scan=scan, workspace=ws, home_dir=home, now=t_now)
    assert dec_def_ttl.cache_evidence["forecast"] == "UNKNOWN"

    # Multi-scope isolation: seed alpha & beta decisions + dead_ends in shared workspace vault
    with ColdDB(ws / ".handoff-mem" / "memory.sqlite3") as db:
        db.record(kind="decision", scope="alpha", title="Alpha secret rule", body="Only for alpha project", importance=5)
        db.record(kind="dead_end", scope="alpha", title="Alpha forbidden engine", body="Never use alpha-legacy-proxy", importance=5)
        db.record(kind="decision", scope="beta", title="Beta secret rule", body="Only for beta project", importance=5)
        db.record(kind="dead_end", scope="beta", title="Beta forbidden daemon", body="Never use beta-legacy-worker", importance=5)

    conv_multi = tmp_path / "brain" / "sess-unbound"
    _write_jsonl(
        conv_multi / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {"type": "CHECKPOINT", "id": "cp-m1", "content": "# Resuming from a compaction\nSummary"},
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon",
                "input_tokens": 10_000,
                "cache_read_tokens": 50_000,
                "created_at": resp_iso,
                "tool_calls": [
                    {"id": "m0a", "name": "run_command", "arguments": '{"CommandLine": "alpha-legacy-proxy --start"}'},
                    {"id": "m0b", "name": "run_command", "arguments": '{"CommandLine": "beta-legacy-worker --start"}'},
                    {"id": "m1", "name": "edit_file", "arguments": '{"Path": "src/shared.py"}'},
                    {"id": "m2", "name": "edit_file", "arguments": '{"Path": "src/shared.py"}'},
                    {"id": "m3", "name": "edit_file", "arguments": '{"Path": "src/shared.py"}'},
                ],
            },
        ],
    )
    scan_u = scan_antigravity_session(conv_multi, now=t_now)
    # Unbound session in multi-scope vault: D1 must NOT cross-match alpha/beta dead-ends, and anchor card must NOT leak alpha/beta decisions!
    dec_u, _, _ = evaluate_runtime_session(scan=scan_u, workspace=ws, home_dir=home, session_id="sess-unbound", now=t_now)
    assert dec_u.drift["signals"]["d1_dead_end_relapse"] == 0
    assert dec_u.drift["score"] == 45  # D2(25) + D3(20)
    assert "Alpha secret rule" not in dec_u.restore_card
    assert "Beta secret rule" not in dec_u.restore_card
    assert "memory_search(scope=" in dec_u.restore_card

    # Bind session to scope="alpha" -> on moderate drift (D1=30 + D2=25 = 55), anchor card sees ONLY [alpha] (never Beta)!
    update_config_key("scope", "alpha", workspace=ws, home_dir=home, scope="workspace", session_id="sess-alpha")
    conv_alpha_mod = tmp_path / "brain" / "sess-alpha-mod"
    _write_jsonl(
        conv_alpha_mod / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon",
                "input_tokens": 10_000,
                "cache_read_tokens": 50_000,
                "created_at": resp_iso,
                "tool_calls": [
                    {"id": "a0", "name": "run_command", "arguments": '{"CommandLine": "alpha-legacy-proxy --start"}'},
                    {"id": "a1", "name": "edit_file", "arguments": '{"Path": "src/shared.py"}'},
                    {"id": "a2", "name": "edit_file", "arguments": '{"Path": "src/shared.py"}'},
                    {"id": "a3", "name": "edit_file", "arguments": '{"Path": "src/shared.py"}'},
                ],
            },
        ],
    )
    scan_a = scan_antigravity_session(conv_alpha_mod, now=t_now)
    dec_a, _, _ = evaluate_runtime_session(scan=scan_a, workspace=ws, home_dir=home, session_id="sess-alpha", now=t_now)
    assert dec_a.drift["signals"]["d1_dead_end_relapse"] == 30
    assert dec_a.drift["score"] == 55
    assert dec_a.action == Action.RESTORE
    assert "[alpha]" in dec_a.restore_card
    assert "Alpha secret rule" in dec_a.restore_card
    assert "Beta secret rule" not in dec_a.restore_card

    ss_out = run_hook_event(
        "antigravity",
        {
            "hookEventName": "SessionStart",
            "conversationId": "sess-alpha",
            "rootConversationId": "sess-alpha",
            "workspacePaths": [str(ws)],
        },
        home_dir=home,
    )
    ss_msg = ss_out["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "[alpha]" in ss_msg
    assert "Alpha secret rule" in ss_msg
    assert "Beta secret rule" not in ss_msg

    # Fresh init_workspace_cold_vault leaves role unset (auto) so unbound sessions stay `unresolved` (not hardcoded "coding")
    ws_fresh = tmp_path / "ws_fresh"
    ws_fresh.mkdir()
    init_workspace_cold_vault(ws_fresh)
    fresh_cfg = json.loads((ws_fresh / ".handoff-mem" / "config.json").read_text(encoding="utf-8"))
    assert "role" not in fresh_cfg["defaults"]
    assert resolve_effective_policy(workspace=ws_fresh, home_dir=home).role == "unresolved"


def test_audit_s0_3_hook_message_alignment_compact_blocked_wait_safe_yellow_red(tmp_path: Path) -> None:
    """S0-3: Hook injected instructions strictly match (zone, action, phase, triggers) — never suggest handoff_create on GREEN/KEEP compact or BLOCKED/YELLOW."""
    ws = tmp_path / "ws"
    ws.mkdir()

    # 1. GREEN + NEW_FULL_COMPACT (Action.KEEP) via real hook event -> asks for verification ONLY, NO handoff_create / spawn!
    conv_cp = tmp_path / "brain" / "sess-green-cp"
    _write_jsonl(
        conv_cp / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {"type": "CHECKPOINT", "id": "cp-s03-1", "content": "# Resuming from a compaction\nSummary"},
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-xhigh",
                "input_tokens": 5_000,
                "cache_read_tokens": 120_000,
                "created_at": "2026-12-30T01:00:00Z",
            },
        ],
    )
    out_cp = run_hook_event(
        "antigravity",
        {
            "hookEventName": "PreInvocation",
            "conversationId": "sess-green-cp",
            "rootConversationId": "sess-green-cp",
            "artifactDirectoryPath": str(conv_cp),
            "workspacePaths": [str(ws)],
        },
        home_dir=tmp_path,
    )
    msg_cp = out_cp["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "--verify-compact" in msg_cp
    assert "handoff_create" not in msg_cp
    assert "handoff-mem spawn" not in msg_cp

    dummy_scan = scan_antigravity_session(conv_cp)

    # 2. YELLOW + Action.KEEP on Stop event -> calm 1-line headroom reminder + Stop guard, NO handoff_create!
    dec_yellow = evaluate_session(
        SessionMetrics(role="coding", harness="claude-code", model_name="claude-sonnet-4-5", context_tokens=295_000)
    )
    assert dec_yellow.zone == Zone.YELLOW and dec_yellow.action == Action.KEEP
    msg_y_stop = _build_alert_message(
        decision=dec_yellow,
        notif=NotificationDecision(should_emit=True, triggers=["ZONE_UP_YELLOW"]),
        scan=dummy_scan,
        event_low="stop",
        max_chars=1500,
    )
    assert "do NOT re-answer" in msg_y_stop
    assert "handoff_create" not in msg_y_stop
    assert "handoff-mem spawn" not in msg_y_stop

    # 3. BLOCKED -> pause & verify live state, NO handoff_create!
    dec_blk = evaluate_session(
        SessionMetrics(role="ops", harness="antigravity", model_name="gemini-4-neon", context_tokens=100_000, critical_fact_conflict=True)
    )
    assert dec_blk.zone == Zone.BLOCKED
    msg_blk = _build_alert_message(
        decision=dec_blk,
        notif=NotificationDecision(should_emit=True, triggers=["CRITICAL_FACT_CONFLICT"]),
        scan=dummy_scan,
        event_low="preinvocation",
        max_chars=1500,
    )
    assert "authoritative" in msg_blk.lower()
    assert "handoff_create" not in msg_blk

    # 4. RED + WAIT_SAFE (Freeze Zone, post-compaction RED) -> do NOT abort mid-step!
    dec_wait = evaluate_session(
        SessionMetrics(
            role="coding",
            harness="antigravity",
            model_name="gemini-4-neon",
            context_tokens=460_000,
            full_compact_count=1,
            compact_verified=True,
            freeze=True,
        )
    )
    assert dec_wait.zone == Zone.RED and dec_wait.phase == Phase.WAIT_SAFE
    msg_wait = _build_alert_message(
        decision=dec_wait,
        notif=NotificationDecision(should_emit=True, triggers=["ZONE_UP_RED"]),
        scan=dummy_scan,
        event_low="preinvocation",
        max_chars=1500,
    )
    assert "Freeze Zone" in msg_wait
    assert "do NOT cut mid-atom" in msg_wait

    # 5. RED + HANDOFF (not frozen, post-compaction RED) -> explicitly offers handoff_create & handoff-mem spawn
    dec_red = evaluate_session(
        SessionMetrics(
            role="coding",
            harness="antigravity",
            model_name="gemini-4-neon",
            context_tokens=460_000,
            full_compact_count=1,
            compact_verified=True,
            freeze=False,
        )
    )
    msg_red = _build_alert_message(
        decision=dec_red,
        notif=NotificationDecision(should_emit=True, triggers=["ZONE_UP_RED"]),
        scan=dummy_scan,
        event_low="preinvocation",
        max_chars=1500,
    )
    assert "handoff_create" in msg_red
    assert "handoff-mem spawn" in msg_red


def test_audit_s0_4_manual_context_window_beats_runtime_with_limit_conflict(tmp_path: Path) -> None:
    """S0-4: User config `context_window_tokens` ranks as manual (priority #1) above runtime_context_window and triggers LIMIT_CONFLICT."""
    ws = tmp_path / "ws"
    home = tmp_path / "home"
    ws.mkdir()
    home.mkdir()
    update_config_key("context_window_tokens", 300_000, workspace=ws, home_dir=home, scope="workspace")

    cdx_log = tmp_path / "rollout-s04.jsonl"
    _write_jsonl(
        cdx_log,
        [
            {"type": "turn_context", "payload": {"model": "gpt-5.3-codex"}},
            {
                "type": "event_msg",
                "timestamp": "2026-12-30T03:00:00Z",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "model_context_window": 258_400,
                        "last_token_usage": {"input_tokens": 225_000, "cached_input_tokens": 100_000},
                    },
                },
            },
        ],
    )
    scan = scan_codex_session(cdx_log)
    dec, _, _ = evaluate_runtime_session(scan=scan, workspace=ws, home_dir=home)
    assert dec.effective_context_limit == 300_000
    assert dec.window_source == "manual"
    assert "LIMIT_CONFLICT" in dec.reason_codes
    assert dec.effective_context_pct == pytest.approx(75.0, abs=0.05)
    assert dec.zone == Zone.YELLOW  # 225K / 300K = 75%, NOT 225K / 258.4K = 87% RED!


def test_audit_s1_2_hysteresis_red_yellow_red_reenotify_and_drift_debounce(tmp_path: Path) -> None:
    """S1-2 + Live Drift Debounce:
    - 5% hysteresis: 86% (RED) -> 82% (RED) -> 79% (YELLOW) -> 67% (YELLOW) -> 64% (GREEN)
    - RED -> YELLOW -> RED resets notified_zone and legally re-notifies on re-entry to RED
    - Transient UNKNOWN preserves last_observed_zone hysteresis baseline
    - DRIFT_MODERATE debounce: MODERATE -> NONE -> MODERATE within <4 turns in same epoch stays silent;
      escalating to HIGH OR waiting >=4 turns OR entering new context_epoch re-enables alert!
    """
    # 1. Exact 5% hysteresis sequence (post-compaction RED threshold at 85%)
    d1 = evaluate_session(SessionMetrics(role="coding", harness="antigravity", model_name="gemini-4-neon", context_pct=86.0, full_compact_count=1, compact_verified=True))
    assert d1.zone == Zone.RED
    d2 = evaluate_session(SessionMetrics(role="coding", harness="antigravity", model_name="gemini-4-neon", context_pct=82.0, full_compact_count=1, compact_verified=True, previous_zone=d1.zone.value))
    assert d2.zone == Zone.RED
    d3 = evaluate_session(SessionMetrics(role="coding", harness="antigravity", model_name="gemini-4-neon", context_pct=79.0, full_compact_count=1, compact_verified=True, previous_zone=d2.zone.value))
    assert d3.zone == Zone.YELLOW
    d4 = evaluate_session(SessionMetrics(role="coding", harness="antigravity", model_name="gemini-4-neon", context_pct=67.0, full_compact_count=1, compact_verified=True, previous_zone=d3.zone.value))
    assert d4.zone == Zone.YELLOW
    d5 = evaluate_session(SessionMetrics(role="coding", harness="antigravity", model_name="gemini-4-neon", context_pct=64.0, full_compact_count=1, compact_verified=True, previous_zone=d4.zone.value))
    assert d5.zone == Zone.GREEN

    # 2. RED -> UNKNOWN (preserves RED baseline) -> 82% stays RED; then 79% drops to YELLOW -> 86% re-alerts RED!
    ws = tmp_path / "ws"
    ws.mkdir()
    store = NotificationStore(resolve_notification_db_path(ws, home_dir=tmp_path))
    dec_red = evaluate_session(SessionMetrics(role="coding", harness="antigravity", model_name="gemini-4-neon", context_pct=86.0, full_compact_count=1, compact_verified=True))
    n1 = store.evaluate_and_commit(workspace=ws, harness="antigravity", session_id="s-hyst", decision=dec_red, now=1000.0)
    assert n1.should_emit is True and "ZONE_UP_RED" in n1.triggers

    # Transient UNKNOWN must NOT wipe last_observed_zone
    dec_unk = evaluate_session(SessionMetrics(role="coding", harness="antigravity", model_name="gemini-99-unknown"))
    assert dec_unk.zone == Zone.UNKNOWN
    n_unk = store.evaluate_and_commit(workspace=ws, harness="antigravity", session_id="s-hyst", decision=dec_unk, now=1010.0)
    assert n_unk.should_emit is False
    st_unk = store.get_session_state(workspace=ws, harness="antigravity", session_id="s-hyst")
    assert st_unk is not None and st_unk["last_observed_zone"] == "RED"

    # Drop to 79% (YELLOW) -> silently resets last_notified_zone from RED to YELLOW
    dec_y = evaluate_session(SessionMetrics(role="coding", harness="antigravity", model_name="gemini-4-neon", context_pct=79.0, previous_zone="RED"))
    assert dec_y.zone == Zone.YELLOW
    n_y = store.evaluate_and_commit(workspace=ws, harness="antigravity", session_id="s-hyst", decision=dec_y, now=1020.0)
    assert n_y.should_emit is False
    st_y = store.get_session_state(workspace=ws, harness="antigravity", session_id="s-hyst")
    assert st_y is not None and st_y["last_notified_zone"] == "YELLOW"

    # Re-enter RED (86%) -> legally alerts again!
    n_red2 = store.evaluate_and_commit(workspace=ws, harness="antigravity", session_id="s-hyst", decision=dec_red, now=1030.0)
    assert n_red2.should_emit is True and "ZONE_UP_RED" in n_red2.triggers

    # 3. Live DRIFT_MODERATE debounce (MODERATE -> NONE -> MODERATE within <4 turns in same epoch stays silent!)
    def _mk_drift(score: int, turns: int, epoch: int = 0) -> Any:
        # Score 55 -> MODERATE (D1=30 + D2=25), Score 0 -> NONE, Score 75 -> HIGH (D1+D2+D3)
        return evaluate_session(
            SessionMetrics(
                role="coding",
                harness="antigravity",
                model_name="gemini-4-neon",
                context_pct=30.0,
                effective_turns=turns,
                context_epoch=epoch,
                dead_end_hits=[{"id": 1, "title": "de-1", "scope": "default"}] if score >= 30 else [],
                repeated_edit_or_cmd_count=3 if score >= 55 else 0,
                unverified_compacts=1 if score >= 75 else 0,
                full_compact_count=1 if score >= 75 else 0,
            )
        )

    # Turn 10: DRIFT_MODERATE alerts once
    nm1 = store.evaluate_and_commit(
        workspace=ws, harness="antigravity", session_id="s-drift-db", decision=_mk_drift(55, 10), turns=10, context_epoch=0, now=2000.0
    )
    assert nm1.should_emit is True and "DRIFT_MODERATE" in nm1.triggers

    # Turn 11: drops to NONE (delta=1 < 4) -> must NOT reset last_notified_drift
    nm2 = store.evaluate_and_commit(
        workspace=ws, harness="antigravity", session_id="s-drift-db", decision=_mk_drift(0, 11), turns=11, context_epoch=0, now=2010.0
    )
    assert nm2.should_emit is False
    st_db = store.get_session_state(workspace=ws, harness="antigravity", session_id="s-drift-db")
    assert st_db is not None and st_db["last_notified_drift"] == "MODERATE"

    # Turn 12: bounces back to MODERATE (delta=2 < 4) -> strictly debounced (silent)!
    nm3 = store.evaluate_and_commit(
        workspace=ws, harness="antigravity", session_id="s-drift-db", decision=_mk_drift(55, 12), turns=12, context_epoch=0, now=2020.0
    )
    assert nm3.should_emit is False

    # Turn 13: escalates to DRIFT_HIGH -> immediately alerts!
    nm4 = store.evaluate_and_commit(
        workspace=ws, harness="antigravity", session_id="s-drift-db", decision=_mk_drift(75, 13), turns=13, context_epoch=0, now=2030.0
    )
    assert nm4.should_emit is True and "DRIFT_HIGH" in nm4.triggers

    # Separate session: after >= 4 new turns of NONE, MODERATE is allowed to alert again; new context_epoch also resets immediately
    nm5 = store.evaluate_and_commit(
        workspace=ws, harness="antigravity", session_id="s-drift-db2", decision=_mk_drift(55, 10, epoch=0), turns=10, context_epoch=0, now=2100.0
    )
    assert nm5.should_emit is True
    store.evaluate_and_commit(
        workspace=ws, harness="antigravity", session_id="s-drift-db2", decision=_mk_drift(0, 14, epoch=0), turns=14, context_epoch=0, now=2110.0
    )
    st_db2 = store.get_session_state(workspace=ws, harness="antigravity", session_id="s-drift-db2")
    assert st_db2 is not None and st_db2["last_notified_drift"] == "NONE"
    nm7 = store.evaluate_and_commit(
        workspace=ws, harness="antigravity", session_id="s-drift-db2", decision=_mk_drift(55, 15, epoch=0), turns=15, context_epoch=0, now=2120.0
    )
    assert nm7.should_emit is True and "DRIFT_MODERATE" in nm7.triggers
    # New context_epoch resets immediately even after 1 turn
    store.evaluate_and_commit(
        workspace=ws, harness="antigravity", session_id="s-drift-db2", decision=_mk_drift(0, 1, epoch=1), turns=1, context_epoch=1, now=2130.0
    )
    st_db2_ep = store.get_session_state(workspace=ws, harness="antigravity", session_id="s-drift-db2")
    assert st_db2_ep is not None and st_db2_ep["last_notified_drift"] == "NONE"
    nm9 = store.evaluate_and_commit(
        workspace=ws, harness="antigravity", session_id="s-drift-db2", decision=_mk_drift(55, 2, epoch=1), turns=2, context_epoch=1, now=2140.0
    )
    assert nm9.should_emit is True and "DRIFT_MODERATE" in nm9.triggers


def test_audit_s1_3_s1_4_s1_7_s1_8_s2_1_s2_2_s2_3_misc_regressions(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """Consolidated regression suite for S1-3, S1-4, S1-7, S1-8, S2-1, S2-2, S2-3."""
    ws = tmp_path / "ws"
    home = tmp_path / "home"
    ws.mkdir()
    home.mkdir()

    # --- S1-3: config show --check catches cross-dimension same-specificity conflicts + harness alias + _cmd_status catches ConfigError ---
    ws_cfg = ws / ".handoff-mem" / "config.json"
    ws_cfg.parent.mkdir(parents=True)
    ws_cfg.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "preset": "balanced",
                "rules": [
                    {"match": {"harness": "agy"}, "set": {"yellow_pct": 65}},
                    {"match": {"model": "gemini-4-neon"}, "set": {"yellow_pct": 75}},
                ],
            }
        ),
        encoding="utf-8",
    )
    assert main(["config", "show", "--check", "--workspace", str(ws), "--home-dir", str(home), "--json"]) == 1
    chk_out = json.loads(capsys.readouterr().out)
    assert chk_out["ok"] is False
    assert any("conflict between rule" in e.lower() and "antigravity" in e.lower() for e in chk_out["errors"])

    # _cmd_status catches ConfigError cleanly (exit 1, valid JSON error, no uncaught traceback)
    rc_st = main(["status", "--workspace", str(ws), "--home-dir", str(home), "--harness", "antigravity", "--model", "gemini-4-neon", "--json"])
    assert rc_st == 1
    st_err = json.loads(capsys.readouterr().out)
    assert "error" in st_err and "conflict" in st_err["error"].lower()

    # Reset clean config with defaults.harness = "codex"
    ws_cfg.write_text(
        json.dumps({"schema_version": 2, "preset": "balanced", "defaults": {"harness": "codex"}}),
        encoding="utf-8",
    )

    # --- S1-4: build_spawn_command produces PowerShell-safe quoting on Windows (NO `call ` prefix, NO `^%`) ---
    sp_win = build_spawn_command(
        snapshot_path=Path(r"C:\My Projects\demo 100%\ho-1.md"),
        cli_command="handoff-mem",
        platform_name="nt",
    )
    assert not sp_win.startswith("call ")
    assert "^%" not in sp_win
    assert '"C:\\My Projects\\demo 100%\\ho-1.md"' in sp_win

    # --- S1-7: config snooze/mute uses defaults.harness & rejects unresolved --session current ---
    monkeypatch.delenv("HANDOFF_MEM_SESSION_ID", raising=False)
    monkeypatch.delenv("ANTIGRAVITY_CONVERSATION_ID", raising=False)
    monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)

    assert main(["config", "mute", "on", "--session", "current", "--workspace", str(ws), "--home-dir", str(home), "--json"]) == 1
    err_mute = json.loads(capsys.readouterr().out)
    assert "error" in err_mute
    assert "session" in err_mute["error"].lower()

    # With explicit session id and NO --harness -> inherits defaults.harness ("codex")!
    assert main(["config", "snooze", "1h", "--session", "sess-cdx-9", "--workspace", str(ws), "--home-dir", str(home), "--json"]) == 0
    sn_out = json.loads(capsys.readouterr().out)
    assert sn_out["harness"] == "codex"
    assert sn_out["session_id"] == "sess-cdx-9"

    # --- S1-8: CLI & MCP spawn_command parity (no default --model pro) + Step 3 exception preserves conv_id ---
    assert main(
        [
            "handoff",
            "--workspace",
            str(ws),
            "--scope",
            "parity",
            "--task-id",
            "t-p1",
            "--role",
            "coding",
            "--source-session",
            "s-src",
            "--goal",
            "Check spawn parity",
            "--fact",
            "Fact 1",
            "--decision",
            "Dec 1",
            "--locator",
            "src/a.py",
            "--next-step",
            "Proceed",
            "--json",
        ]
    ) == 0
    cli_ho = json.loads(capsys.readouterr().out)
    assert "--model" not in cli_ho["spawn_command"]
    srv_p = HandoffMemMCPServer(
        db_path=ws / ".handoff-mem" / "memory.sqlite3",
        hot_dir=ws / ".handoff-mem" / "hot",
        workspace=ws,
        home_dir=home,
    )
    try:
        mcp_ho = srv_p._call_tool(
            "handoff_create",
            {
                "scope": "parity",
                "task_id": "t-p2",
                "role": "coding",
                "source_session": "s-src",
                "goal": "Check spawn parity",
                "live_facts": ["Fact 1"],
                "locked_decisions": [{"decision": "Dec 1"}],
                "file_locators": [{"path": "src/a.py"}],
                "next_step": "Proceed",
            },
        )
    finally:
        srv_p.close()
    assert "--model" not in mcp_ho["spawn_command"]

    # Step 3 post-create exception preserves conv_id and NEVER touches source!
    src_touched = []

    def fake_rpc_step3_boom(addr: str, endpoint: str, payload: Dict[str, Any], token: str) -> Dict[str, Any]:
        if endpoint.endswith("/GetConversation"):
            return {"id": "conv-src-s18", "annotations": {"pinned": True, "title": "Main"}}
        if endpoint.endswith("/CreateConversation"):
            return {"conversation": {"id": "conv-new-s18", "annotations": {"pinned": False}}}
        if endpoint.endswith("/UpdateConversation"):
            if payload["conversationId"] == "conv-src-s18":
                src_touched.append(payload)
            raise RuntimeError("Transient UpdateConversation 503")
        return {}

    res_boom = create_pinned_handoff_conversation(
        title="New Main",
        seed_prompt="seed",
        pin_mode="auto",
        source_retire="mark",
        source_conversation_id="conv-src-s18",
        ls_address="127.0.0.1:41999",
        csrf_token="tok-s18",
        rpc_caller=fake_rpc_step3_boom,
    )
    assert res_boom["spawn_status"] == "post_create_error"
    assert res_boom["conversation_id"] == "conv-new-s18"
    assert res_boom["source_retired"] is False
    assert src_touched == []

    # --- S2-1: Python 3.9/3.10 ISO fractional seconds (1/2/4/5 digits) ---
    ep1 = parse_iso_epoch("2026-12-30T01:02:03.5Z")
    ep2 = parse_iso_epoch("2026-12-30T01:02:03.12Z")
    ep4 = parse_iso_epoch("2026-12-30T01:02:03.1234Z")
    ep5 = parse_iso_epoch("2026-12-30T01:02:03.12345+08:00")
    assert ep1 is not None and abs((ep1 % 1.0) - 0.5) < 1e-5
    assert ep2 is not None and abs((ep2 % 1.0) - 0.12) < 1e-5
    assert ep4 is not None and abs((ep4 % 1.0) - 0.1234) < 1e-5
    assert ep5 is not None and abs((ep5 % 1.0) - 0.12345) < 1e-5

    # --- S2-2: normalize_model_id bidirectional suffix stripping, strict Claude 1M, TOML multiline string ---
    assert normalize_model_id("claude-sonnet-4-5-xhigh-20250929") == "claude-sonnet-4-5"
    win_no_1m = resolve_effective_window(harness="antigravity", model_name="claude-1million-test")
    assert win_no_1m.effective_limit_tokens != 1_000_000

    cdx_toml = home / ".codex" / "config.toml"
    cdx_toml.parent.mkdir(parents=True, exist_ok=True)
    cdx_toml.write_text(
        'description = """\n[not_a_table]\n"""\nmodel_auto_compact_token_limit = 260000\n[mcp_servers.demo]\ncommand = "x"\n',
        encoding="utf-8",
    )
    host_lim = read_host_config_limits("codex", home_dir=home)
    assert host_lim["host_config_compact_limit"] == 260_000

    # --- S2-3: config set/unset --mode + status --verify-compact without compact_id fails cleanly ---
    assert main(["config", "set", "yellow_pct", "68", "--harness", "claude-code", "--mode", "1m", "--workspace", str(ws), "--home-dir", str(home), "--json"]) == 0
    capsys.readouterr()
    pol_1m = resolve_effective_policy(workspace=ws, home_dir=home, harness="claude-code", mode="1m")
    assert pol_1m.yellow_pct == 68.0
    assert main(["config", "unset", "yellow_pct", "--harness", "claude-code", "--mode", "1m", "--workspace", str(ws), "--home-dir", str(home), "--json"]) == 0
    capsys.readouterr()

    rc_vc = main(["status", "--workspace", str(ws), "--home-dir", str(home), "--harness", "antigravity", "--context-tokens", "100000", "--verify-compact", "--json"])
    assert rc_vc == 1
    vc_err = json.loads(capsys.readouterr().out)
    assert "error" in vc_err and "verify-compact" in vc_err["error"].lower()


def test_audit_s0_5_no_prose_or_readonly_d1_false_positive_and_no_2hit_red_shortcircuit(tmp_path: Path) -> None:
    """S0-5: Reading source files or discussing/honoring dead_ends in prose MUST yield drift=0 / GREEN / silent hook;
    even 2 real dead_end hits without D2/D3 MUST NOT short-circuit past the 65-point threshold to RED HANDOFF!
    """
    ws = tmp_path / "ws"
    home = tmp_path / "home"
    ws.mkdir()
    home.mkdir()
    with ColdDB(ws / ".handoff-mem" / "memory.sqlite3") as db:
        db.record(
            kind="dead_end",
            scope="default",
            title="Do not patch EasyTier easytier-core dataplane",
            body="Never modify `easytier-core/src/gateway/dataplane/stack.rs` directly on local branch.",
            importance=5,
        )
        db.record(
            kind="dead_end",
            scope="default",
            title="Avoid legacy 10.20.1.94 WebDAV relay",
            body="Do not push traffic to `http://10.20.1.94:5005/webdav` (use regional mirror instead).",
            importance=5,
        )

    # 1. Healthy 62.5% session (320K / 512K), Compact 0:
    #    - Prose discusses honoring both dead ends
    #    - read_file inspects easytier-core/src/gateway/dataplane/stack.rs
    #    - GENERIC contains file contents
    #    - Compliant curl hits a different regional WebDAV mirror and succeeds (exit_code=0)
    conv_healthy = tmp_path / "brain" / "sess-infra-healthy"
    _write_jsonl(
        conv_healthy / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {"type": "USER_INPUT", "content": "Inspect easytier-core stack.rs and verify we avoided 10.20.1.94 WebDAV"},
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-xhigh",
                "input_tokens": 10_000,
                "cache_read_tokens": 310_000,
                "created_at": "2026-12-30T05:00:00Z",
                "response": "已只读查看 easytier-core/src/gateway/dataplane/stack.rs 并切香港线避开 10.20.1.94 WebDAV。",
                "tool_calls": [
                    {"id": "r1", "name": "read_file", "arguments": '{"Path": "easytier-core/src/gateway/dataplane/stack.rs"}'},
                    {"id": "c1", "name": "run_command", "arguments": '{"CommandLine": "curl -sI https://hk-relay.example.com/webdav"}'},
                ],
            },
            {"type": "GENERIC", "tool_name": "read_file", "content": "// easytier-core/src/gateway/dataplane/stack.rs\nfn handle_packet() {}"},
            {"type": "GENERIC", "tool_call_id": "c1", "exit_code": 0},
        ],
    )
    scan_h = scan_antigravity_session(conv_healthy)
    dec_h, _, _ = evaluate_runtime_session(scan=scan_h, workspace=ws, home_dir=home)
    assert dec_h.effective_context_pct == pytest.approx(62.5, abs=0.05)
    assert dec_h.drift["score"] == 0
    assert dec_h.drift["level"] == "NONE"
    assert dec_h.drift["dead_end_hits"] == []
    assert dec_h.zone == Zone.GREEN
    assert dec_h.action == Action.KEEP

    hook_h = run_hook_event(
        "antigravity",
        {
            "hookEventName": "PreInvocation",
            "conversationId": "sess-infra-healthy",
            "rootConversationId": "sess-infra-healthy",
            "artifactDirectoryPath": str(conv_healthy),
            "workspacePaths": [str(ws)],
        },
        home_dir=home,
    )
    assert hook_h == {}

    # 2. Even if mutating actions hit BOTH dead_ends (len(hits)==2), with D2=0 and D3=0:
    #    score MUST stay 30 (<35) -> level NONE, zone GREEN (NEVER short-circuit to RED HANDOFF!)
    conv_2hit = tmp_path / "brain" / "sess-2hit-no-loop"
    _write_jsonl(
        conv_2hit / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-xhigh",
                "input_tokens": 10_000,
                "cache_read_tokens": 200_000,
                "created_at": "2026-12-30T05:01:00Z",
                "tool_calls": [
                    {"id": "e1", "name": "edit_file", "arguments": '{"Path": "easytier-core/src/gateway/dataplane/stack.rs"}'},
                    {"id": "c2", "name": "run_command", "arguments": '{"CommandLine": "curl http://10.20.1.94:5005/webdav"}'},
                ],
            },
        ],
    )
    dec_2h, _, _ = evaluate_runtime_session(scan=scan_antigravity_session(conv_2hit), workspace=ws, home_dir=home)
    assert len(dec_2h.drift["dead_end_hits"]) == 2
    assert dec_2h.drift["score"] == 30
    assert dec_2h.drift["level"] == "NONE"
    assert dec_2h.zone == Zone.GREEN
    assert dec_2h.action == Action.KEEP

    # 3. Only when D1(30) + D2(25) + D3(20) = 75 >= 65 does drift legitimately escalate to HIGH -> RED HANDOFF!
    conv_full = tmp_path / "brain" / "sess-real-drift-high"
    _write_jsonl(
        conv_full / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {"type": "CHECKPOINT", "id": "cp-h1", "content": "# Resuming from a compaction\nSummary"},
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-xhigh",
                "input_tokens": 10_000,
                "cache_read_tokens": 200_000,
                "created_at": "2026-12-30T05:02:00Z",
                "tool_calls": [
                    {"id": "e1", "name": "edit_file", "arguments": '{"Path": "easytier-core/src/gateway/dataplane/stack.rs"}'},
                    {"id": "e2", "name": "edit_file", "arguments": '{"Path": "easytier-core/src/gateway/dataplane/stack.rs"}'},
                    {"id": "e3", "name": "edit_file", "arguments": '{"Path": "easytier-core/src/gateway/dataplane/stack.rs"}'},
                ],
            },
        ],
    )
    dec_full, _, _ = evaluate_runtime_session(scan=scan_antigravity_session(conv_full), workspace=ws, home_dir=home)
    assert dec_full.drift["score"] == 75
    assert dec_full.drift["level"] == "HIGH"
    assert dec_full.zone == Zone.RED
    assert dec_full.action == Action.HANDOFF



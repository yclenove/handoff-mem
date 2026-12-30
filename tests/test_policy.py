"""Tests for the 4D governance engine, 6 role profiles, 6 harness presets, and 8 compact guards."""

from __future__ import annotations

import pytest

from handoff_mem.models import Action, HarnessCapabilities, Phase, SessionMetrics, Zone
from handoff_mem.policy import (
    HARNESS_PRESETS,
    ROLE_POLICIES,
    evaluate_compact_guard,
    evaluate_session,
    get_harness_preset,
    get_role_policy,
    resolve_role_name,
)


def test_scenario_1_writing_long_window_stays_green() -> None:
    """Scenario 1: Pure-text long window (writing, N=110, U=31%) must NOT trigger mechanical handoff."""
    metrics = SessionMetrics(
        role="writing",
        harness="antigravity",
        effective_turns=110,
        context_pct=31.0,
        b10_mib=1.2,
        w5_mib=0.2,
        drift_count=0,
        idle_sec=60.0,
    )
    dec = evaluate_session(metrics)
    assert dec.zone == Zone.GREEN
    assert dec.action == Action.KEEP
    assert dec.phase == Phase.WORKING
    assert "[GREEN]" in dec.status_line
    assert "WRITING" in dec.status_line


def test_scenario_2_visual_short_window_out_of_control() -> None:
    """Scenario 2: Only 5 turns, U=18%, but 7 inline images (B10=130, W5=210) -> immediate RED HANDOFF."""
    metrics = SessionMetrics(
        role="visual",
        harness="antigravity",
        effective_turns=5,
        context_pct=18.0,
        media_count=7,
        b10_mib=130.0,
        w5_mib=210.0,
        lossless_trim_possible=False,
        idle_sec=30.0,  # Hard RED overrides warm cache
    )
    dec = evaluate_session(metrics)
    assert dec.zone == Zone.RED
    assert dec.action == Action.HANDOFF
    assert dec.phase == Phase.HANDOFF_DUE
    assert dec.media_equiv == 7.0
    assert "PAYLOAD_RED" in dec.reason_codes
    assert any("slim" in s.lower() for s in dec.suggestions)


def test_scenario_3_many_media_with_reliable_file_id_stays_green() -> None:
    """Scenario 3: 20 images with verified file_ref reuse -> Me=2.5, W5=0.5MiB -> GREEN."""
    metrics = SessionMetrics(
        role="visual",
        harness="antigravity",
        effective_turns=8,
        context_pct=24.0,
        media_count=20,
        file_ref_verified=True,
        w5_mib=0.5,
        drift_count=0,
    )
    dec = evaluate_session(metrics)
    assert dec.media_equiv == pytest.approx(2.5)
    assert dec.zone == Zone.GREEN
    assert dec.action == Action.KEEP
    assert any("vision billing" in s.lower() or "confusion" in s.lower() for s in dec.suggestions)


def test_scenario_4_coding_refactor_red_with_freeze_enters_wait_safe() -> None:
    """Scenario 4: Heavy coding refactor hits RED (>=85% post-compact) while Freeze=True -> WAIT_SAFE, no mid-refactor cut."""
    metrics = SessionMetrics(
        role="coding",
        harness="claude-code",
        effective_turns=82,
        context_pct=86.0,
        full_compact_count=1,
        compact_verified=True,
        freeze=True,
        freeze_reason="multi-file interface migration",
    )
    dec = evaluate_session(metrics)
    assert dec.zone == Zone.RED
    assert dec.phase == Phase.WAIT_SAFE
    assert dec.wait_for_safe_checkpoint is True
    assert dec.handoff_due is True
    assert dec.action == Action.KEEP
    assert "WAIT_SAFE" in dec.status_line
    assert "FREEZE_ZONE_WAIT_SAFE" in dec.reason_codes

    # Once safe checkpoint finishes (freeze=False), immediately switch to HANDOFF
    metrics.freeze = False
    dec2 = evaluate_session(metrics)
    assert dec2.zone == Zone.RED
    assert dec2.phase == Phase.HANDOFF_DUE
    assert dec2.action == Action.HANDOFF


def test_scenario_5_ops_stale_state_pollution_blocked_then_red() -> None:
    """Scenario 5: Ops V1/V2 conflict -> BLOCKED first; confirmed pollution -> RED HANDOFF; 60s hard TTL."""
    # Stage 1: conflict detected -> BLOCKED
    conflict = SessionMetrics(
        role="ops",
        harness="codex",
        effective_turns=3,
        context_pct=11.0,
        depends_on_dynamic_state=True,
        authority_changed=True,
        critical_fact_conflict=True,
    )
    dec1 = evaluate_session(conflict)
    assert dec1.zone == Zone.BLOCKED
    assert dec1.phase == Phase.BLOCKED
    assert dec1.action == Action.KEEP
    assert "AUTHORITY_RECHECK" in dec1.reason_codes

    # Stage 2: V1/V2 still mixed / un-isolatable -> RED HANDOFF
    polluted = SessionMetrics(
        role="ops",
        harness="codex",
        effective_turns=3,
        context_pct=11.0,
        depends_on_dynamic_state=True,
        authority_changed=True,
        critical_fact_conflict=True,
        confirmed_version_pollution=True,
    )
    dec2 = evaluate_session(polluted)
    assert dec2.zone == Zone.RED
    assert dec2.phase == Phase.HANDOFF_DUE
    assert dec2.action == Action.HANDOFF
    assert "STALE_VERSION_POLLUTION" in dec2.reason_codes

    # 60s hard TTL freshness check
    stale_ttl = SessionMetrics(
        role="ops",
        harness="codex",
        effective_turns=2,
        context_pct=10.0,
        depends_on_dynamic_state=True,
        state_age_sec=65,
    )
    dec3 = evaluate_session(stale_ttl)
    assert dec3.zone == Zone.YELLOW
    assert dec3.action == Action.TRIM
    assert "FRESHNESS_YELLOW" in dec3.reason_codes
    assert dec3.compact_guard.allowed is False


def test_scenario_7_prompt_cache_warm_protection_vs_cold_opportunistic_handoff() -> None:
    """Scenario 7: Reference-TTL emits honest LIKELY_WARM/LIKELY_COLD (no fake countdown); server expires_at emits hard WARM."""
    # Reference window (idle 90s < 300s TTL, no server expires_at) -> LIKELY_WARM with remaining_sec=None
    warm = SessionMetrics(
        role="coding",
        harness="claude-code",
        provider="anthropic",
        effective_turns=40,
        context_pct=74.0,
        idle_sec=90.0,
        cache_ttl_sec=300,
        prompt_cache_hit_ratio=0.90,
        facts_externalized=True,
        params_externalized=True,
        checkpoint_ready=True,
    )
    dec_warm = evaluate_session(warm)
    assert dec_warm.cache_state == "warm"
    assert dec_warm.cache_evidence["forecast"] == "LIKELY_WARM"
    assert dec_warm.cache_remaining_sec is None
    assert "(~" not in dec_warm.status_line
    assert dec_warm.zone == Zone.YELLOW
    assert dec_warm.action == Action.KEEP
    assert "WARM_CACHE_PROTECTED" in dec_warm.reason_codes

    # Server-provided expires_at -> hard WARM with exact remaining countdown
    exact_warm = SessionMetrics(
        role="coding",
        harness="claude-code",
        provider="anthropic",
        effective_turns=40,
        context_pct=74.0,
        idle_sec=90.0,
        telemetry_as_of=1_800_000_000.0,
        cache_expires_at=1_800_000_210.0,
    )
    dec_exact = evaluate_session(exact_warm)
    assert dec_exact.cache_evidence["forecast"] == "WARM"
    assert dec_exact.cache_remaining_sec == pytest.approx(210.0)
    assert "Cache WARM (~210s)" in dec_exact.status_line

    # Cold window (idle 420s >= 300s TTL) under API billing past 70% YELLOW -> LIKELY_COLD + clean breakpoint HANDOFF
    cold = SessionMetrics(
        role="coding",
        harness="claude-code",
        provider="anthropic",
        billing_mode="api",
        effective_turns=20,
        context_pct=74.0,
        idle_sec=420.0,
        cache_ttl_sec=300,
        freeze=False,
    )
    dec_cold = evaluate_session(cold)
    assert dec_cold.cache_state == "cold"
    assert dec_cold.cache_evidence["forecast"] == "LIKELY_COLD"
    assert dec_cold.zone == Zone.YELLOW
    assert dec_cold.action == Action.HANDOFF
    assert dec_cold.handoff_due is True
    assert "COLD_CACHE_YELLOW_SWAP" in dec_cold.reason_codes

    # Cold window in GREEN (U=28% < 70%) -> stay GREEN KEEP (never swap just because cache went cold!)
    cold_healthy = SessionMetrics(
        role="coding",
        harness="claude-code",
        provider="anthropic",
        billing_mode="api",
        effective_turns=10,
        context_pct=28.0,
        idle_sec=600.0,
        cache_ttl_sec=300,
    )
    dec_healthy = evaluate_session(cold_healthy)
    assert dec_healthy.zone == Zone.GREEN
    assert dec_healthy.action == Action.KEEP


def test_eight_item_compact_guard_and_chain_limit() -> None:
    """Verify all 8 /compact guards: passes when all 8 hold; blocks writing/ops/conflict/unverified compacts; recovers after verify."""
    policy_coding = get_role_policy("coding")
    caps_cc = get_harness_preset("claude-code")

    # All 8 guards pass (with cache disabled so COMPACT is chosen in 70%+ YELLOW)
    good = SessionMetrics(
        role="coding",
        harness="claude-code",
        effective_turns=35,
        context_pct=74.0,
        media_count=0,
        drift_count=0,
        compact_count=0,
        freeze=False,
        checkpoint_ready=True,
        params_externalized=True,
        facts_externalized=True,
        unconfirmed_external_ops=False,
        cache_ttl_sec=0,
    )
    guard_ok = evaluate_compact_guard(good, policy_coding, Zone.YELLOW, caps_cc)
    assert len(guard_ok.checks) == 8
    assert guard_ok.allowed is True
    dec_compact = evaluate_session(good)
    assert dec_compact.zone == Zone.YELLOW
    assert dec_compact.action == Action.COMPACT

    # Writing role forbids /compact even when all other fields are clean
    writing_metrics = SessionMetrics(
        role="writing",
        harness="claude-code",
        effective_turns=50,
        context_pct=74.0,
        checkpoint_ready=True,
        params_externalized=True,
        facts_externalized=True,
        cache_ttl_sec=0,
    )
    dec_writing = evaluate_session(writing_metrics)
    assert dec_writing.compact_guard.allowed is False
    assert dec_writing.compact_guard.checks["2_role_allows_compact"] is False
    assert dec_writing.action != Action.COMPACT

    # 2 consecutive unverified full compacts -> YELLOW + compact guard item 8 blocked (recoverable via compact_verified=True!)
    chained = SessionMetrics(
        role="coding",
        harness="claude-code",
        effective_turns=25,
        context_pct=40.0,
        full_compact_count=2,
        unverified_compacts=2,
        has_remaining_work=True,
    )
    dec_chain = evaluate_session(chained)
    assert dec_chain.zone == Zone.YELLOW
    assert "COMPACT_CHAIN_UNVERIFIED" in dec_chain.reason_codes
    assert dec_chain.compact_guard.allowed is False
    assert dec_chain.compact_guard.checks["8_fresh_compact_chain_and_confirmed_ops"] is False

    # After verification -> unverified_compacts drops to 0 and session recovers to GREEN!
    verified = SessionMetrics(
        role="coding",
        harness="claude-code",
        effective_turns=25,
        context_pct=40.0,
        full_compact_count=2,
        compact_verified=True,
    )
    dec_ver = evaluate_session(verified)
    assert dec_ver.zone == Zone.GREEN
    assert dec_ver.compaction["unverified_compacts"] == 0


def test_critic_isolation_and_all_presets_and_roles() -> None:
    """Verify critic 0-context isolation, role aliases, conservative unresolved fallback, and all 7 harness presets."""
    assert set(ROLE_POLICIES.keys()) == {"orchestrator", "coding", "visual", "writing", "ops", "critic", "unresolved"}
    assert set(HARNESS_PRESETS.keys()) == {
        "antigravity",
        "claude-code",
        "codex",
        "cursor",
        "cline",
        "opencode",
        "direct-api",
    }
    assert get_harness_preset("api").name == "direct-api"
    assert get_harness_preset("direct_api").name == "direct-api"
    assert get_harness_preset("direct-api").default_billing_mode == "api"
    assert get_harness_preset("claude-code").auto_compact_limit == 400_000
    assert get_harness_preset("codex").auto_compact_limit == 272_000
    assert resolve_role_name("control") == "orchestrator"
    assert resolve_role_name("review") == "critic"
    assert get_role_policy("coding").code_search_disable_rerank is True
    assert get_role_policy("ops").state_ttl_sec == 60

    contaminated = SessionMetrics(role="critic", review_contaminated=True)
    dec_c = evaluate_session(contaminated)
    assert dec_c.zone == Zone.RED
    assert dec_c.action == Action.HANDOFF
    assert "REVIEW_CONTAMINATED" in dec_c.reason_codes

    sealed = SessionMetrics(role="critic", review_sealed=True)
    dec_s = evaluate_session(sealed)
    assert dec_s.phase == Phase.CLOSE

    # Custom harness capability media weight discount
    custom_caps = HarnessCapabilities(name="custom", auto_compress_media=True)
    assert custom_caps.media_weight() == 0.5
    assert custom_caps.media_weight(file_ref_verified=True) == 0.125


def test_hard_capacity_limit_never_returns_green_even_on_opencode() -> None:
    """S0-08 regression: next_step_exceeds_capacity or context_pct>=100 MUST yield RED (never GREEN/KEEP)."""
    for kwargs in (
        {"next_step_exceeds_capacity": True, "context_pct": 85.0},
        {"next_step_exceeds_capacity": False, "context_pct": 100.0},
    ):
        m = SessionMetrics(role="coding", harness="opencode", **kwargs)
        dec = evaluate_session(m)
        assert dec.zone == Zone.RED
        assert dec.action == Action.HANDOFF
        assert "CAPACITY_LIMIT" in dec.reason_codes

        m_frozen = SessionMetrics(role="coding", harness="opencode", freeze=True, **kwargs)
        dec_f = evaluate_session(m_frozen)
        assert dec_f.zone == Zone.RED
        assert dec_f.phase == Phase.WAIT_SAFE
        assert dec_f.wait_for_safe_checkpoint is True


def test_unknown_telemetry_blocks_compact_guard() -> None:
    """S0-09 regression: required_signals_unknown=True must strictly forbid /compact."""
    m = SessionMetrics(
        role="coding",
        harness="claude-code",
        effective_turns=40,
        context_pct=62.0,
        checkpoint_ready=True,
        params_externalized=True,
        facts_externalized=True,
        cache_ttl_sec=0,
        required_signals_unknown=True,
    )
    dec = evaluate_session(m)
    assert dec.compact_guard.allowed is False
    assert dec.action != Action.COMPACT
    assert any("telemetry" in r.lower() for r in dec.compact_guard.failed_reasons)


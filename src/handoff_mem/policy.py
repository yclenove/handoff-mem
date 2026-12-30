"""Pure-function v0.3.1 session governance engine (Capacity x Flow x Media Evidence x Honest Cache x Compaction x Drift).

Design invariants:
- Pure deterministic function (`evaluate_session`) — zero filesystem writes or side effects.
- Unified (Harness x Model x Mode) effective window resolution (`capabilities.py`), never clamping away overflow.
- Honest Cache telemetry (`cache.py`) — never fabricates WARM countdowns or speculative discount claims.
- Balanced capacity baseline: 70% YELLOW / 85% RED / 95% Critical with 5% hysteresis recovery.
- Recoverable compaction state machine: CHECKPOINT_ONLY never fires RED; verified compacts reset `unverified_compacts`.
- Media evidence levels: directory-only `potential` media advises without forcing RED.
- Zero-LLM local drift (`drift.py`): 35-64 recommends 5-line `RESTORE` anchor card; >=65 recommends `HANDOFF`.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from handoff_mem.cache import CacheEvidence, evaluate_cache_evidence
from handoff_mem.capabilities import (
    BillingTierAssessment,
    WindowResolution,
    evaluate_api_price_tier,
    resolve_effective_window,
)
from handoff_mem.config import CONFIG_PRESETS
from handoff_mem.drift import DriftAssessment, evaluate_drift
from handoff_mem.models import (
    Action,
    CompactGuardResult,
    CompactionKind,
    HarnessCapabilities,
    LimitSource,
    MediaEvidenceLevel,
    Phase,
    PolicyDecision,
    RolePolicy,
    RoleProfileName,
    SessionMetrics,
    Zone,
)

# ---------------------------------------------------------------------------
# Built-in 6 Role Profiles + Conservative Unresolved Fallback
# ---------------------------------------------------------------------------

ROLE_POLICIES: Dict[str, RolePolicy] = {
    RoleProfileName.ORCHESTRATOR.value: RolePolicy(
        name="orchestrator",
        label="Orchestrator / Control",
        priority_order="A>F>C",
        n_yellow=24,
        n_red=50,
        u_yellow=70.0,
        u_red=85.0,
        b10_yellow_mib=12.0,
        b10_red_mib=48.0,
        me_yellow=2.0,
        me_red=5.0,
        w5_yellow_mib=4.0,
        w5_red_mib=16.0,
        state_ttl_sec=28_800,
        allow_compact=True,
        cache_ttl_sec=360,
        protect_warm_cache=True,
        code_search_disable_rerank=False,
        isolate_context=False,
        preserve_verbatim_anchors=False,
    ),
    RoleProfileName.CODING.value: RolePolicy(
        name="coding",
        label="Heavy Coding & Refactor",
        priority_order="F>A>C",
        n_yellow=32,
        n_red=75,
        u_yellow=70.0,
        u_red=85.0,
        b10_yellow_mib=32.0,
        b10_red_mib=128.0,
        me_yellow=4.0,
        me_red=10.0,
        w5_yellow_mib=8.0,
        w5_red_mib=32.0,
        state_ttl_sec=14_400,
        allow_compact=True,
        cache_ttl_sec=300,
        protect_warm_cache=True,
        code_search_disable_rerank=True,
        isolate_context=False,
        preserve_verbatim_anchors=False,
    ),
    RoleProfileName.VISUAL.value: RolePolicy(
        name="visual",
        label="Visual / Video / Audio Review",
        priority_order="C>A>F",
        n_yellow=6,
        n_red=18,
        u_yellow=70.0,
        u_red=85.0,
        b10_yellow_mib=24.0,
        b10_red_mib=96.0,
        me_yellow=2.0,
        me_red=5.0,
        w5_yellow_mib=8.0,
        w5_red_mib=32.0,
        state_ttl_sec=7_200,
        allow_compact=False,
        cache_ttl_sec=300,
        protect_warm_cache=True,
        code_search_disable_rerank=False,
        isolate_context=False,
        preserve_verbatim_anchors=False,
    ),
    RoleProfileName.WRITING.value: RolePolicy(
        name="writing",
        label="Writing / Copy / Courseware",
        priority_order="F>A>C",
        n_yellow=45,
        n_red=100,
        u_yellow=70.0,
        u_red=85.0,
        b10_yellow_mib=8.0,
        b10_red_mib=32.0,
        me_yellow=2.0,
        me_red=5.0,
        w5_yellow_mib=2.0,
        w5_red_mib=8.0,
        state_ttl_sec=86_400,
        allow_compact=False,
        cache_ttl_sec=300,
        protect_warm_cache=True,
        code_search_disable_rerank=False,
        isolate_context=False,
        preserve_verbatim_anchors=True,
    ),
    RoleProfileName.OPS.value: RolePolicy(
        name="ops",
        label="Live Ops & Incident Response",
        priority_order="A>F>C",
        n_yellow=10,
        n_red=25,
        u_yellow=70.0,
        u_red=85.0,
        b10_yellow_mib=12.0,
        b10_red_mib=48.0,
        me_yellow=1.0,
        me_red=3.0,
        w5_yellow_mib=4.0,
        w5_red_mib=16.0,
        state_ttl_sec=60,
        allow_compact=False,
        cache_ttl_sec=300,
        protect_warm_cache=False,
        code_search_disable_rerank=False,
        isolate_context=False,
        preserve_verbatim_anchors=False,
    ),
    RoleProfileName.CRITIC.value: RolePolicy(
        name="critic",
        label="Independent Blind Audit",
        priority_order="A>C>F",
        n_yellow=1,
        n_red=2,
        u_yellow=70.0,
        u_red=85.0,
        b10_yellow_mib=16.0,
        b10_red_mib=64.0,
        me_yellow=2.0,
        me_red=5.0,
        w5_yellow_mib=4.0,
        w5_red_mib=16.0,
        state_ttl_sec=1_800,
        allow_compact=False,
        cache_ttl_sec=0,
        protect_warm_cache=False,
        code_search_disable_rerank=False,
        isolate_context=True,
        preserve_verbatim_anchors=False,
    ),
    RoleProfileName.UNRESOLVED.value: RolePolicy(
        name="unresolved",
        label="Unresolved Session Role (Conservative)",
        priority_order="A>F>C",
        n_yellow=30,
        n_red=75,
        u_yellow=70.0,
        u_red=85.0,
        b10_yellow_mib=24.0,
        b10_red_mib=96.0,
        me_yellow=3.0,
        me_red=8.0,
        w5_yellow_mib=8.0,
        w5_red_mib=32.0,
        state_ttl_sec=14_400,
        allow_compact=False,
        cache_ttl_sec=300,
        protect_warm_cache=True,
        code_search_disable_rerank=False,
        isolate_context=False,
        preserve_verbatim_anchors=False,
    ),
}

ROLE_ALIASES: Dict[str, str] = {
    "control": "orchestrator",
    "lead": "orchestrator",
    "code": "coding",
    "heavy-code": "coding",
    "dev": "coding",
    "engineering": "coding",
    "multimodal": "visual",
    "multimodal-av": "visual",
    "media": "visual",
    "video": "visual",
    "creative": "writing",
    "creative-prose": "writing",
    "prose": "writing",
    "ops-live": "ops",
    "sre": "ops",
    "incident": "ops",
    "review": "critic",
    "audit": "critic",
    "blind-audit": "critic",
    "qa": "critic",
    "unknown": "unresolved",
}


# ---------------------------------------------------------------------------
# Built-in 6 Harness Presets (conservative window fields; detailed model rules live in capabilities.py)
# ---------------------------------------------------------------------------

HARNESS_PRESETS: Dict[str, HarnessCapabilities] = {
    "antigravity": HarnessCapabilities(
        name="antigravity",
        supports_file_ref=False,
        auto_compress_media=False,
        supports_subagent=True,
        auto_compact_limit=None,
        effective_context_tokens=None,
        lossless_trim_possible=False,
        compact_observable=False,
        hook_stdout_max_chars=None,
        supports_new_session_api=True,
        default_billing_mode="subscription",
        default_token_semantics="disjoint",
    ),
    "claude-code": HarnessCapabilities(
        name="claude-code",
        supports_file_ref=False,
        auto_compress_media=True,
        supports_subagent=True,
        auto_compact_limit=400_000,
        effective_context_tokens=400_000,
        lossless_trim_possible=False,
        compact_observable=True,
        hook_stdout_max_chars=10_000,
        supports_new_session_api=False,
        default_billing_mode="subscription",
        default_token_semantics="disjoint",
    ),
    "codex": HarnessCapabilities(
        name="codex",
        supports_file_ref=False,
        auto_compress_media=True,
        supports_subagent=True,
        auto_compact_limit=272_000,
        effective_context_tokens=272_000,
        lossless_trim_possible=False,
        compact_observable=True,
        hook_stdout_max_chars=None,
        supports_new_session_api=False,
        default_billing_mode="subscription",
        default_token_semantics="inclusive",
    ),
    "cursor": HarnessCapabilities(
        name="cursor",
        supports_file_ref=False,
        auto_compress_media=True,
        supports_subagent=False,
        auto_compact_limit=200_000,
        effective_context_tokens=200_000,
        lossless_trim_possible=False,
        compact_observable=False,
        hook_stdout_max_chars=None,
        supports_new_session_api=False,
        default_billing_mode="subscription",
        default_token_semantics="disjoint",
    ),
    "cline": HarnessCapabilities(
        name="cline",
        supports_file_ref=False,
        auto_compress_media=False,
        supports_subagent=False,
        auto_compact_limit=None,
        effective_context_tokens=None,
        lossless_trim_possible=False,
        compact_observable=False,
        hook_stdout_max_chars=None,
        supports_new_session_api=False,
        default_billing_mode="api",
        default_token_semantics="disjoint",
    ),
    "opencode": HarnessCapabilities(
        name="opencode",
        supports_file_ref=False,
        auto_compress_media=False,
        supports_subagent=True,
        auto_compact_limit=None,
        effective_context_tokens=None,
        lossless_trim_possible=True,
        compact_observable=True,
        hook_stdout_max_chars=None,
        supports_new_session_api=False,
        default_billing_mode="api",
        default_token_semantics="disjoint",
    ),
    "direct-api": HarnessCapabilities(
        name="direct-api",
        supports_file_ref=False,
        auto_compress_media=False,
        supports_subagent=False,
        auto_compact_limit=None,
        effective_context_tokens=None,
        lossless_trim_possible=False,
        compact_observable=False,
        hook_stdout_max_chars=None,
        supports_new_session_api=False,
        default_billing_mode="api",
        default_token_semantics="disjoint",
    ),
}

HARNESS_ALIASES: Dict[str, str] = {
    "claude": "claude-code",
    "claude_code": "claude-code",
    "codex-cli": "codex",
    "codex_cli": "codex",
    "agy": "antigravity",
    "api": "direct-api",
    "direct_api": "direct-api",
}


def resolve_role_name(role: str) -> str:
    """Resolve canonical role name from input or alias."""
    key = (role or "coding").strip().lower()
    if key in ROLE_POLICIES:
        return key
    if key in ROLE_ALIASES:
        return ROLE_ALIASES[key]
    raise ValueError(
        f"Unknown role profile {role!r}. Expected one of: {', '.join(sorted(ROLE_POLICIES))}"
    )


def get_role_policy(role: str) -> RolePolicy:
    """Return the built-in RolePolicy for a role name or alias."""
    return ROLE_POLICIES[resolve_role_name(role)]


def get_harness_preset(harness: str) -> HarnessCapabilities:
    """Return the built-in HarnessCapabilities for a harness name or alias."""
    key = (harness or "antigravity").strip().lower()
    key = HARNESS_ALIASES.get(key, key)
    if key in HARNESS_PRESETS:
        return HARNESS_PRESETS[key]
    raise ValueError(
        f"Unknown harness preset {harness!r}. Expected one of: {', '.join(sorted(HARNESS_PRESETS))}"
    )


# ---------------------------------------------------------------------------
# Compaction Helpers & 8-Item /compact Guard
# ---------------------------------------------------------------------------


def _resolve_compaction_state(metrics: SessionMetrics) -> Dict[str, Any]:
    """Build normalized 4-field compaction summary (`checkpoint_count`, `full_compact_count`, `unverified_compacts`, `verification`)."""
    full_count = (
        int(metrics.full_compact_count)
        if metrics.full_compact_count > 0
        else int(metrics.compact_count)
    )
    if metrics.compact_verified:
        unverified = 0
    elif metrics.unverified_compacts is not None:
        unverified = max(0, int(metrics.unverified_compacts))
    else:
        unverified = max(0, full_count)

    return {
        "checkpoint_count": max(0, int(metrics.checkpoint_count)),
        "full_compact_count": max(0, full_count),
        "micro_compact_count": max(0, int(metrics.micro_compact_count)),
        "unverified_compacts": unverified,
        "context_epoch": max(0, int(metrics.context_epoch)),
        "compaction_pending": bool(metrics.compaction_pending),
        "last_compact_id": metrics.last_compact_id,
        "last_compact_kind": metrics.last_compact_kind or (
            CompactionKind.COMPACT_UNKNOWN.value if full_count > 0 else ""
        ),
        "verification": {
            "verified": bool(metrics.compact_verified or (full_count > 0 and unverified == 0)),
            "last_compact_id": metrics.last_compact_id,
            "last_compact_kind": metrics.last_compact_kind,
        },
    }


def evaluate_compact_guard(
    metrics: SessionMetrics,
    policy: RolePolicy,
    zone: Zone,
    caps: Optional[HarnessCapabilities] = None,
) -> CompactGuardResult:
    """Evaluate the mandatory 8-item gate before allowing /compact.

    Item 8 uses recoverable `unverified_compacts == 0 and not unconfirmed_external_ops`:
    verified compacts recover cleanly, while unverified chained compacts block lossy /compact.
    """
    comp_state = _resolve_compaction_state(metrics)
    unverified_compacts = int(comp_state["unverified_compacts"])

    pure_text = (
        metrics.is_pure_text if metrics.is_pure_text is not None else (metrics.media_count == 0)
    )
    stale_dynamic = metrics.depends_on_dynamic_state and (
        metrics.state_age_sec >= policy.state_ttl_sec or metrics.authority_changed
    )
    ops_expired = policy.name == "ops" and metrics.state_age_sec >= policy.state_ttl_sec
    telemetry_unknown = bool(
        metrics.required_signals_unknown
        or metrics.telemetry_confidence == "unknown"
        or zone == Zone.UNKNOWN
    )

    checks: Dict[str, bool] = {
        "1_pure_text_work": bool(pure_text and metrics.media_count == 0),
        "2_role_allows_compact": bool(policy.allow_compact),
        "3_yellow_zone_not_red": zone == Zone.YELLOW,
        "4_no_drift_conflict_or_stale_state": not (
            metrics.drift_count > 0
            or metrics.critical_fact_conflict
            or metrics.confirmed_version_pollution
            or metrics.confirmed_drift_after_recheck
            or stale_dynamic
            or ops_expired
            or telemetry_unknown
        ),
        "5_safe_checkpoint_not_frozen": bool((not metrics.freeze) and metrics.checkpoint_ready),
        "6_params_and_locators_externalized": bool(metrics.params_externalized),
        "7_decisions_and_redlines_externalized": bool(metrics.facts_externalized),
        "8_fresh_compact_chain_and_confirmed_ops": bool(
            unverified_compacts == 0 and (not metrics.unconfirmed_external_ops)
        ),
    }

    failed_reasons: List[str] = []
    reason_map = {
        "1_pure_text_work": "Work contains media attachments; /compact does not solve inline media replay.",
        "2_role_allows_compact": f"Role '{policy.name}' forbids /compact to protect voice, freshness, or isolation.",
        "3_yellow_zone_not_red": f"Current zone is {zone.value}; /compact is only allowed in YELLOW zone.",
        "4_no_drift_conflict_or_stale_state": (
            "Unresolved fact conflict, drift, stale dynamic state, or incomplete telemetry; "
            "verify authority/telemetry or perform structured handoff."
        ),
        "5_safe_checkpoint_not_frozen": "Session is in Freeze Zone or lacks a verified safe checkpoint.",
        "6_params_and_locators_externalized": "Exact parameters, versions, and file locators are not externalized.",
        "7_decisions_and_redlines_externalized": "Locked decisions, rejections, and prohibitions are not externalized.",
        "8_fresh_compact_chain_and_confirmed_ops": (
            "Unverified compaction(s) present (verify decisions/redlines first or use structured handoff) "
            "or external operations remain unconfirmed."
        ),
    }
    for key, passed in checks.items():
        if not passed:
            failed_reasons.append(reason_map[key])

    if telemetry_unknown:
        failed_reasons.append(
            "Required telemetry signals are incomplete/unknown; refuse lossy /compact and prefer structured handoff."
        )

    if caps is not None and not caps.compact_observable:
        failed_reasons.append(
            f"Harness '{caps.name}' cannot inspect post-compact output for verification; prefer structured handoff."
        )

    allowed = (
        all(checks.values())
        and (not telemetry_unknown)
        and (caps is None or caps.compact_observable)
    )
    return CompactGuardResult(allowed=allowed, checks=checks, failed_reasons=failed_reasons)


# ---------------------------------------------------------------------------
# Status Line Renderer
# ---------------------------------------------------------------------------


def _format_status_line(
    *,
    zone: Zone,
    action: Action,
    phase: Phase,
    role: str,
    context_pct: Optional[float],
    remaining_tokens: Optional[int],
    window_source: str,
    w5_mib: float,
    media_equiv: float,
    media_level: str,
    cache_ev: CacheEvidence,
    full_compacts: int,
    unverified_compacts: int,
    hint: str = "",
) -> str:
    icon_map = {
        Zone.GREEN: "[GREEN]",
        Zone.YELLOW: "[YELLOW]",
        Zone.RED: "[RED]",
        Zone.BLOCKED: "[BLOCKED]",
        Zone.UNKNOWN: "[UNKNOWN]",
    }
    parts = [f"{icon_map[zone]} {role.upper()}"]
    if context_pct is not None:
        rem_txt = f" ({remaining_tokens / 1000.0:.1f}K left)" if remaining_tokens is not None else ""
        parts.append(f"Ctx {context_pct:.1f}%{rem_txt} [{window_source}]")
    else:
        parts.append(f"Ctx UNKNOWN [{window_source}]")

    if media_equiv > 0 or w5_mib > 0:
        parts.append(f"Me {media_equiv:.1f}")
        parts.append(f"W5 {w5_mib:.1f}MiB ({media_level})")

    if cache_ev.expires_at is not None and cache_ev.remaining_sec is not None and cache_ev.forecast == "WARM":
        parts.append(f"Cache WARM (~{int(cache_ev.remaining_sec)}s)")
    elif cache_ev.forecast in ("LIKELY_WARM", "LIKELY_COLD", "COLD") and cache_ev.idle_sec is not None:
        parts.append(f"Cache {cache_ev.forecast} (idle {int(cache_ev.idle_sec)}s)")
    elif cache_ev.last_request.status in ("HIT", "MISS"):
        parts.append(f"Cache {cache_ev.last_request.status}/{cache_ev.forecast}")
    else:
        parts.append(f"Cache {cache_ev.forecast}")

    if full_compacts > 0 or unverified_compacts > 0:
        parts.append(f"Compact {full_compacts} (unverified {unverified_compacts})")
    else:
        parts.append("Compact 0")

    if phase == Phase.WAIT_SAFE:
        parts.append("WAIT_SAFE")
    action_str = action.value if not hint else f"{action.value} ({hint})"
    parts.append(action_str)
    return " | ".join(parts)


# ---------------------------------------------------------------------------
# Main Pure-Function v0.3.1 Governance Engine
# ---------------------------------------------------------------------------


def evaluate_session(
    metrics: SessionMetrics,
    *,
    policy_override: Optional[RolePolicy] = None,
    harness_override: Optional[HarnessCapabilities] = None,
) -> PolicyDecision:
    """Evaluate a session deterministically across capacity, flow, media evidence, honest cache, compaction, billing, and local drift."""
    policy = policy_override or get_role_policy(metrics.role)
    caps = harness_override or get_harness_preset(metrics.harness)

    # Preset capacity thresholds with 5% hysteresis recovery
    preset_defaults = CONFIG_PRESETS.get(metrics.preset_name, CONFIG_PRESETS["balanced"])
    yellow_pct = float(metrics.yellow_pct if metrics.yellow_pct is not None else preset_defaults["yellow_pct"])
    red_pct = float(metrics.red_pct if metrics.red_pct is not None else preset_defaults["red_pct"])
    critical_pct = float(metrics.critical_pct if metrics.critical_pct is not None else preset_defaults["critical_pct"])
    hysteresis_pct = float(metrics.hysteresis_pct if metrics.hysteresis_pct is not None else preset_defaults["hysteresis_pct"])

    # Resolve compaction state (7-class / 4-field model)
    compaction = _resolve_compaction_state(metrics)
    full_compacts = int(compaction["full_compact_count"])
    unverified_compacts = int(compaction["unverified_compacts"])

    # Resolve effective working window W = min_known(C, A, B)
    # Honor legacy `metrics.context_limit` as manual/explicit limit when provided directly.
    manual_lim = metrics.manual_context_limit
    if manual_lim is None and metrics.context_limit is not None and metrics.context_limit > 0:
        # Distinguish direct manual override vs preset-filled limit
        if metrics.runtime_context_window is None and metrics.context_window_tokens is None:
            manual_lim = int(metrics.context_limit)

    used_tokens: Optional[int] = (
        None if metrics.compaction_pending else (
            int(metrics.context_tokens) if metrics.context_tokens is not None else None
        )
    )

    win: WindowResolution = resolve_effective_window(
        harness=caps.name,
        model_name=metrics.model_name,
        mode=metrics.mode,
        used_tokens=used_tokens,
        manual_context_limit=manual_lim,
        context_window_tokens=metrics.context_window_tokens,
        auto_compact_tokens=metrics.auto_compact_tokens,
        user_budget_tokens=metrics.user_budget_tokens,
        runtime_context_window=metrics.runtime_context_window,
        host_config_compact_limit=metrics.host_config_compact_limit,
        measured_base_overhead_tokens=metrics.measured_base_overhead_tokens,
    )

    # Compute effective context percentage U without fabricating or truncating away real overflow
    u: Optional[float] = None
    if not metrics.compaction_pending:
        if win.utilization_pct is not None:
            u = win.utilization_pct
        elif metrics.context_pct is not None:
            u = round(float(metrics.context_pct), 2)
            # Backfill remaining tokens if an effective limit is known alongside explicit pct
            if win.effective_limit_tokens is not None and used_tokens is None:
                est_u = int(round((u / 100.0) * win.effective_limit_tokens))
                win.used_tokens = est_u
                win.remaining_tokens = win.effective_limit_tokens - est_u

    remaining_tokens = win.remaining_tokens
    effective_limit = win.effective_limit_tokens
    tokens_to_red: Optional[int] = None
    if effective_limit is not None and win.used_tokens is not None:
        red_target = int(round((red_pct / 100.0) * effective_limit))
        tokens_to_red = red_target - int(win.used_tokens)

    # Only compute projected_pct when a credible next-step delta (or explicit projected_pct_3) is supplied
    projected_pct: Optional[float] = None
    next_step_overflow = False
    if (
        metrics.next_step_delta_tokens is not None
        and metrics.next_step_delta_tokens > 0
        and win.used_tokens is not None
        and effective_limit is not None
        and effective_limit > 0
    ):
        projected_pct = round(
            (float(win.used_tokens + metrics.next_step_delta_tokens) / float(effective_limit)) * 100.0,
            2,
        )
        if remaining_tokens is not None and int(metrics.next_step_delta_tokens) >= int(remaining_tokens):
            next_step_overflow = True
    elif metrics.projected_pct_3 is not None:
        projected_pct = round(float(metrics.projected_pct_3), 2)

    # Honest Cache evidence
    cache_ev: CacheEvidence = evaluate_cache_evidence(
        harness=caps.name,
        provider=metrics.provider,
        token_semantics=metrics.token_semantics or caps.default_token_semantics,
        last_input_tokens=metrics.last_input_tokens,
        last_cache_read_tokens=metrics.last_cache_read_tokens,
        last_cache_write_tokens=metrics.last_cache_write_tokens,
        idle_sec=metrics.idle_sec,
        last_model_response_epoch=metrics.last_model_response_epoch,
        now_epoch=metrics.telemetry_as_of,
        cache_expires_at=metrics.cache_expires_at,
        cache_ttl_sec=metrics.cache_ttl_sec,
        cache_ttl_policy=metrics.cache_ttl_policy,
        cache_ttl_source=metrics.cache_ttl_source,
        role_protect_warm_cache=policy.protect_warm_cache,
        role_cache_ttl_sec=policy.cache_ttl_sec,
        prompt_cache_hit_ratio=metrics.prompt_cache_hit_ratio,
    )

    # P1-1 Billing & API price tier assessment
    billable_in = cache_ev.last_request.normalized_input_tokens
    if billable_in is None:
        billable_in = win.used_tokens
    billing: BillingTierAssessment = evaluate_api_price_tier(
        harness=caps.name,
        provider=metrics.provider,
        model_name=metrics.model_name,
        billing_mode=metrics.billing_mode,
        billable_input_tokens=billable_in,
        configured_tier_tokens=metrics.api_price_tier_tokens,
    )

    # P1-2 Media evidence level & risk equivalent Me
    media_level = (metrics.media_evidence_level or MediaEvidenceLevel.MEASURED.value).strip().lower()
    if media_level not in (
        MediaEvidenceLevel.MEASURED.value,
        MediaEvidenceLevel.ESTIMATED.value,
        MediaEvidenceLevel.POTENTIAL.value,
    ):
        media_level = MediaEvidenceLevel.MEASURED.value

    if metrics.media_equiv is not None:
        me = float(metrics.media_equiv)
    else:
        weight = caps.media_weight(
            file_ref_verified=metrics.file_ref_verified,
            preprocessed=metrics.media_preprocessed,
        )
        me = round(float(metrics.media_count) * weight, 4)

    lossless_trim = (
        caps.lossless_trim_possible
        if metrics.lossless_trim_possible is None
        else metrics.lossless_trim_possible
    )

    media_evidence_dict = {
        "level": media_level,
        "media_count": int(metrics.media_count),
        "media_equiv": me,
        "b10_mib": metrics.b10_mib,
        "w5_mib": metrics.w5_mib,
        "can_force_red": media_level != MediaEvidenceLevel.POTENTIAL.value,
    }

    # P1-3 Zero-LLM local drift evaluation
    drift: DriftAssessment = evaluate_drift(
        dead_end_hits=metrics.dead_end_hits,
        repeated_edit_or_cmd_count=metrics.repeated_edit_or_cmd_count,
        unverified_compacts=unverified_compacts,
        recent_correction_count=metrics.recent_correction_count,
        response_bloat_ratio=metrics.response_bloat_ratio,
        drift_anchors=metrics.drift_anchors,
        scope=metrics.scope or None,
        multi_scope_unbound=metrics.multi_scope_unbound,
    )

    reasons: List[str] = []
    reason_codes: List[str] = []
    suggestions: List[str] = []
    diagnostics: Dict[str, Any] = {
        "drift_observations": drift.diagnostics,
        "window_notes": list(win.notes),
        "cache_notes": list(cache_ev.notes),
    }

    # Propagate non-blocking integrity signals
    if win.limit_conflict:
        reason_codes.append("LIMIT_CONFLICT")
        reasons.append(win.conflict_detail)
    for rc in cache_ev.reason_codes:
        if rc not in reason_codes:
            reason_codes.append(rc)
        if rc == "TOKEN_SEMANTICS_CONFLICT":
            reasons.append("Token usage semantics conflict detected (cache_read > normalized_input); refusing to clamp.")
    if billing.reason_code:
        reason_codes.append(billing.reason_code)
        reasons.append(billing.note)
    for rc in drift.reason_codes:
        if rc not in reason_codes:
            reason_codes.append(rc)

    resolved_policy_summary = {
        "preset": metrics.preset_name,
        "role": policy.name,
        "yellow_pct": yellow_pct,
        "red_pct": red_pct,
        "critical_pct": critical_pct,
        "hysteresis_pct": hysteresis_pct,
        "billing_mode": billing.billing_mode,
        "notifications": metrics.notifications_enabled,
        "quality_soft_limit_tokens": metrics.quality_soft_limit_tokens,
        "quality_hard_limit_tokens": metrics.quality_hard_limit_tokens,
    }

    def _finish(
        zone: Zone,
        action: Action,
        phase: Phase,
        hint: str = "",
        wait_safe: bool = False,
        handoff_due: bool = False,
        restore_card: str = "",
    ) -> PolicyDecision:
        guard = evaluate_compact_guard(metrics, policy, zone, caps)
        status_line = _format_status_line(
            zone=zone,
            action=action,
            phase=phase,
            role=policy.name,
            context_pct=u,
            remaining_tokens=remaining_tokens,
            window_source=win.window_source,
            w5_mib=metrics.w5_mib,
            media_equiv=me,
            media_level=media_level,
            cache_ev=cache_ev,
            full_compacts=full_compacts,
            unverified_compacts=unverified_compacts,
            hint=hint,
        )
        return PolicyDecision(
            zone=zone,
            action=action,
            phase=phase,
            role=policy.name,
            harness=caps.name,
            cache_state=cache_ev.legacy_state,
            cache_remaining_sec=cache_ev.remaining_sec,
            media_equiv=me,
            effective_context_pct=round(u, 2) if u is not None else None,
            reasons=reasons,
            reason_codes=reason_codes,
            suggestions=suggestions,
            compact_guard=guard,
            status_line=status_line,
            wait_for_safe_checkpoint=wait_safe,
            handoff_due=handoff_due,
            effective_context_limit=effective_limit,
            remaining_tokens=remaining_tokens,
            tokens_to_red=tokens_to_red,
            projected_pct=projected_pct,
            window_source=win.window_source,
            window_resolution=win.to_dict(),
            telemetry_as_of=metrics.telemetry_as_of,
            cache_evidence=cache_ev.to_dict(),
            compaction=compaction,
            drift=drift.to_dict(),
            billing=billing.to_dict(),
            media_evidence=media_evidence_dict,
            resolved_policy=resolved_policy_summary,
            diagnostics=diagnostics,
            restore_card=restore_card,
        )

    # 1. Independent blind audit (critic) rules take highest precedence
    if policy.isolate_context:
        if metrics.review_contaminated:
            reason_codes.append("REVIEW_CONTAMINATED")
            reasons.append(
                "Blind audit window was exposed to creator context or expectations; "
                "seal contamination notice and open a fresh 0-context window."
            )
            suggestions.append("Launch an isolated critic window with only contract + artifact.")
            return _finish(
                Zone.RED,
                Action.HANDOFF,
                Phase.HANDOFF_DUE,
                hint="contaminated audit -> fresh 0-ctx window",
                handoff_due=True,
            )
        if metrics.review_sealed:
            reason_codes.append("REVIEW_COMPLETED")
            reasons.append("Independent audit sealed; retire this window before auditing another sample.")
            return _finish(
                Zone.GREEN,
                Action.HANDOFF,
                Phase.CLOSE,
                hint="audit sealed -> retire window",
            )

    # 2. Un-isolatable version pollution / confirmed drift overrides BLOCKED -> RED HANDOFF
    fresh_r = metrics.depends_on_dynamic_state and (
        metrics.confirmed_version_pollution
        or (metrics.revalidation_failed and metrics.stale_history_not_isolatable)
        or metrics.confirmed_drift_after_recheck
    )
    if metrics.confirmed_version_pollution:
        fresh_r = True

    if fresh_r:
        reason_codes.append("STALE_VERSION_POLLUTION")
        reasons.append(
            "Confirmed version/state pollution cannot be reliably isolated in this window; "
            "skip /compact and switch to a clean event window."
        )
        suggestions.append("Verify live authority first, publish handoff, then open clean session.")
        if metrics.freeze:
            reason_codes.append("FREEZE_ZONE_WAIT_SAFE")
            reasons.append("Freeze Zone active; finish or mark external ops UNKNOWN before switching.")
            return _finish(
                Zone.RED,
                Action.KEEP,
                Phase.WAIT_SAFE,
                hint="checkpoint then HANDOFF",
                wait_safe=True,
                handoff_due=True,
            )
        return _finish(
            Zone.RED,
            Action.HANDOFF,
            Phase.HANDOFF_DUE,
            hint="stale state pollution",
            handoff_due=True,
        )

    # 3. Critical fact conflict -> BLOCKED (halt dependent actions & verify live authority)
    if metrics.critical_fact_conflict:
        reason_codes.append("AUTHORITY_RECHECK")
        reasons.append(
            "Critical fact conflict detected against authoritative source; "
            "pause dependent actions and verify live state before proceeding."
        )
        suggestions.append(
            "Re-query authoritative state. If stale history can be isolated, continue; "
            "if old/new versions remain mixed, trigger immediate HANDOFF."
        )
        return _finish(
            Zone.BLOCKED,
            Action.KEEP,
            Phase.BLOCKED,
            hint="verify live authority",
        )

    # 4. Detect genuine missing / pending telemetry BEFORE fabricating GREEN!
    no_telemetry_signals = (
        metrics.has_telemetry is False
        or metrics.required_signals_unknown
        or (
            u is None
            and win.used_tokens is None
            and metrics.effective_turns == 0
            and metrics.media_count == 0
            and metrics.w5_mib == 0.0
            and (not metrics.next_step_exceeds_capacity)
            and drift.recommended_action is None
            and (not metrics.depends_on_dynamic_state)
        )
    )
    if metrics.compaction_pending and u is None and drift.recommended_action is None:
        reason_codes.append("COMPACT_PENDING")
        reasons.append(
            "Compaction just occurred; pre-compaction token snapshot was cleared while awaiting the next model usage."
        )
        return _finish(
            Zone.UNKNOWN,
            Action.KEEP,
            Phase.WATCH,
            hint="awaiting post-compact usage",
        )
    if no_telemetry_signals:
        reason_codes.append("INSUFFICIENT_TELEMETRY")
        reasons.append("Core session telemetry unavailable; reporting UNKNOWN instead of fabricating GREEN.")
        return _finish(
            Zone.UNKNOWN,
            Action.KEEP,
            Phase.WATCH,
            hint="telemetry incomplete",
        )

    # 5. Hard structural limits (capacity exhaustion, next-step overflow, user quality hard limit, high drift)
    hard_red = False
    if metrics.next_step_exceeds_capacity or next_step_overflow or (u is not None and u >= 100.0):
        hard_red = True
        if next_step_overflow:
            reason_codes.append("NEXT_STEP_OVERFLOW")
            reasons.append(
                f"Expected next-step delta ({metrics.next_step_delta_tokens:,} tokens) meets or exceeds "
                f"remaining headroom ({remaining_tokens:,} tokens)."
            )
        else:
            reason_codes.append("CAPACITY_LIMIT")
            reasons.append(
                f"Hard context capacity limit reached (context {u if u is not None else 100.0:.1f}%, "
                f"next_step_exceeds_capacity={metrics.next_step_exceeds_capacity}); structured handoff required."
            )

    if (
        metrics.quality_hard_limit_tokens is not None
        and metrics.quality_hard_limit_tokens > 0
        and win.used_tokens is not None
        and win.used_tokens >= metrics.quality_hard_limit_tokens
    ):
        hard_red = True
        reason_codes.append("QUALITY_HARD_LIMIT")
        reasons.append(
            f"Context tokens ({win.used_tokens:,}) reached user-configured quality hard limit "
            f"({metrics.quality_hard_limit_tokens:,})."
        )

    # Media payload pressure (strictly gated by media_evidence_level: directory-only `potential` NEVER forces RED!)
    payload_y = (
        metrics.b10_mib >= policy.b10_yellow_mib or me >= policy.me_yellow
    ) and metrics.w5_mib >= policy.w5_yellow_mib
    payload_r = (
        (metrics.b10_mib >= policy.b10_red_mib or me >= policy.me_red)
        and metrics.w5_mib >= policy.w5_red_mib
        and (not lossless_trim)
        and (media_level != MediaEvidenceLevel.POTENTIAL.value)
    )

    if payload_r:
        hard_red = True
        reason_codes.append("PAYLOAD_RED")
        reasons.append(
            f"Verified media wire payload reached RED (Me={me:.2f}, B10={metrics.b10_mib:.1f}MiB, "
            f"W5={metrics.w5_mib:.1f}MiB >= {policy.w5_red_mib:.0f}MiB, evidence={media_level})."
        )
        suggestions.append(
            "Pack screenshots/frames into a single contact sheet via 'handoff-mem slim' and hand off."
        )

    if drift.recommended_action == "HANDOFF":
        hard_red = True
        reasons.append(
            f"Local context drift reached HIGH (score={drift.score}, dead_ends={len(drift.dead_end_hits)}, "
            f"loops={drift.repeated_edit_or_cmd_count}, unverified_compacts={unverified_compacts})."
        )

    # Capacity primary axis with 5% hysteresis recovery + v0.3.1 first-compaction advisory softening
    prev_z = (metrics.previous_zone or "").strip().upper()
    eff_red_threshold = red_pct - hysteresis_pct if prev_z == Zone.RED.value else red_pct
    eff_yellow_threshold = (
        yellow_pct - hysteresis_pct if prev_z in (Zone.YELLOW.value, Zone.RED.value) else yellow_pct
    )

    capacity_red = u is not None and (
        u >= eff_red_threshold
        or (projected_pct is not None and projected_pct >= 95.0 and u >= yellow_pct)
    )
    capacity_yellow = u is not None and u >= eff_yellow_threshold

    eff_first_compact_advisory = (
        metrics.preset_name != "strict"
        if metrics.first_compact_advisory is None
        else bool(metrics.first_compact_advisory)
    )
    is_high_risk_role = policy.name in ("ops", "critic")
    advisory_compact_near = False

    if capacity_red:
        can_soften_first_compact = (
            eff_first_compact_advisory
            and full_compacts == 0
            and unverified_compacts == 0
            and not is_high_risk_role
            and not hard_red
            and not (u is not None and u >= critical_pct)
            and not (u is not None and u >= 100.0)
        )
        if can_soften_first_compact:
            advisory_compact_near = True
            reason_codes.append("ADVISORY_COMPACT_NEAR")
            reasons.append(
                f"First auto-compaction approaching ({u:.1f}% >= {eff_red_threshold:.0f}% threshold"
                + (f", {remaining_tokens / 1000.0:.1f}K remaining" if remaining_tokens is not None else "")
                + ", Compact 0): advisory notice only (not forcing RED)."
            )
            suggestions.append(
                "For important milestones, consider a structured handoff now; ordinary chat can continue through host first compaction."
            )
        else:
            hard_red = True
            reason_codes.append("CAPACITY_RED")
            if u is not None and u >= critical_pct:
                reason_codes.append("CRITICAL_MILESTONE")
            reasons.append(
                f"Context utilization reached RED ({u:.1f}% >= {eff_red_threshold:.0f}% threshold"
                + (f", {remaining_tokens / 1000.0:.1f}K remaining" if remaining_tokens is not None else "")
                + ")."
            )

    # 6. RED zone dispatch (Freeze Zone protection -> WAIT_SAFE)
    if hard_red:
        if metrics.freeze:
            reason_codes.append("FREEZE_ZONE_WAIT_SAFE")
            freeze_note = f" ({metrics.freeze_reason})" if metrics.freeze_reason else ""
            reasons.append(
                f"Freeze Zone active{freeze_note}: do NOT cut mid-atom. "
                "Stop starting new tasks, save a recoverable checkpoint, then execute HANDOFF."
            )
            suggestions.append("Finish current atomic step, persist working tree/callers, then handoff.")
            return _finish(
                Zone.RED,
                Action.KEEP,
                Phase.WAIT_SAFE,
                hint="checkpoint then HANDOFF",
                wait_safe=True,
                handoff_due=True,
            )
        suggestions.append("Generate a <=150-line verified handoff brief and open a clean window.")
        return _finish(
            Zone.RED,
            Action.HANDOFF,
            Phase.HANDOFF_DUE,
            hint="hard redline",
            handoff_due=True,
        )

    # 7. If token count is known but window limit is UNKNOWN -> honest UNKNOWN unless clear yellow/drift signal
    window_unknown = (win.used_tokens is not None) and (effective_limit is None) and (u is None)
    if window_unknown:
        reason_codes.append("WINDOW_UNKNOWN")
        reasons.append(
            f"Observed {win.used_tokens:,} tokens, but working window for ({caps.name}, {metrics.model_name or 'unknown'}) "
            "is unverified; configure via `handoff-mem config set context_window_tokens <N>`."
        )

    # 8. YELLOW zone evaluation (Capacity / Freshness / Payload / Drift RESTORE / Unverified Compacts / API Price / Quality Soft)
    is_yellow = False

    fresh_y = metrics.depends_on_dynamic_state and (
        metrics.state_age_sec >= policy.state_ttl_sec
        or metrics.authority_changed
        or metrics.unverified_cross_day_state
    )
    if fresh_y:
        is_yellow = True
        reason_codes.append("FRESHNESS_YELLOW")
        if metrics.state_age_sec >= policy.state_ttl_sec:
            reasons.append(
                f"Dynamic state age {metrics.state_age_sec}s exceeded role TTL {policy.state_ttl_sec}s; "
                "re-verify live state before trusting historical outputs."
            )
        if metrics.authority_changed:
            reasons.append("Authoritative spec/deployment version changed; refresh live evidence.")
        if metrics.unverified_cross_day_state:
            reasons.append("Cross-day state has not been re-verified.")

    if advisory_compact_near:
        is_yellow = True
    elif capacity_yellow and u is not None:
        is_yellow = True
        reason_codes.append("CAPACITY_YELLOW")
        rem_part = f", {remaining_tokens / 1000.0:.1f}K remaining" if remaining_tokens is not None else ""
        to_red_part = f", ~{max(0, tokens_to_red) / 1000.0:.1f}K to RED" if tokens_to_red is not None else ""
        reasons.append(
            f"Context utilization reached YELLOW ({u:.1f}% >= {eff_yellow_threshold:.0f}%{rem_part}{to_red_part})."
        )
        suggestions.append("Start organizing locked decisions and next step for a clean handoff.")

    if (
        metrics.quality_soft_limit_tokens is not None
        and metrics.quality_soft_limit_tokens > 0
        and win.used_tokens is not None
        and win.used_tokens >= metrics.quality_soft_limit_tokens
    ):
        is_yellow = True
        reason_codes.append("QUALITY_SOFT_LIMIT")
        reasons.append(
            f"Context tokens ({win.used_tokens:,}) reached user-configured quality soft limit "
            f"({metrics.quality_soft_limit_tokens:,})."
        )

    if payload_y:
        if media_level == MediaEvidenceLevel.POTENTIAL.value:
            reason_codes.append("MEDIA_POTENTIAL_ADVISORY")
            reasons.append(
                f"Directory contains potential media files (W5~{metrics.w5_mib:.1f}MiB, evidence=potential); "
                "advisory only — not forcing handoff unless confirmed inline."
            )
        else:
            is_yellow = True
            reason_codes.append("PAYLOAD_YELLOW")
            reasons.append(
                f"Media wire payload reached YELLOW (Me={me:.2f}, B10={metrics.b10_mib:.1f}MiB, "
                f"W5={metrics.w5_mib:.1f}MiB, evidence={media_level})."
            )
            suggestions.append(
                "Use 'handoff-mem slim' to pack multi-image contact sheets or externalize verbose logs."
            )

    if unverified_compacts >= 2:
        is_yellow = True
        reason_codes.append("COMPACT_CHAIN_UNVERIFIED")
        reasons.append(
            f"{unverified_compacts} consecutive full compaction(s) have not been verified; "
            "verify locked decisions/dead ends (or publish a structured handoff) instead of chaining /compact."
        )
        suggestions.append("Verify key decisions/prohibitions to restore healthy state, or run 'handoff-mem handoff'.")
    elif unverified_compacts == 1:
        reason_codes.append("COMPACT_UNVERIFIED")
        reasons.append(
            "1 full compaction has not been verified yet; re-check locked decisions and next step."
        )

    if billing.status == "crossed":
        is_yellow = True
        suggestions.append("API long-context price tier crossed; consider a clean handoff if continuing long work.")

    if drift.recommended_action == "RESTORE":
        is_yellow = True
        reasons.append(
            f"Moderate local drift detected (score={drift.score}); inject 5-line RESTORE anchor card before switching windows."
        )
        suggestions.append("Use the 5-line Restore Anchor Card to re-align without opening a new window yet.")

    if is_yellow:
        if metrics.freeze:
            reason_codes.append("FREEZE_ZONE_HOLD")
            reasons.append("Freeze Zone active in YELLOW; suppress prompts until safe checkpoint.")
            return _finish(
                Zone.YELLOW,
                Action.KEEP,
                Phase.WATCH,
                hint="frozen -> finish step",
                wait_safe=True,
            )

        if drift.recommended_action == "RESTORE":
            return _finish(
                Zone.YELLOW,
                Action.RESTORE,
                Phase.WATCH,
                hint="inject 5-line restore anchor",
                restore_card=drift.restore_card,
            )

        if payload_y and media_level != MediaEvidenceLevel.POTENTIAL.value:
            return _finish(
                Zone.YELLOW,
                Action.TRIM,
                Phase.WATCH,
                hint="slim contact sheet / externalize",
            )

        if fresh_y:
            suggestions.append("Refresh authoritative live state and externalize stale logs.")
            return _finish(
                Zone.YELLOW,
                Action.TRIM,
                Phase.WATCH,
                hint="refresh live state",
            )

        if advisory_compact_near:
            return _finish(
                Zone.YELLOW,
                Action.KEEP,
                Phase.WATCH,
                hint="first compact advisory",
            )

        # In YELLOW with explicit API billing & cold/likely-cold cache, mention handoff gently
        if (
            billing.billing_mode == "api"
            and cache_ev.forecast in ("COLD", "LIKELY_COLD")
            and capacity_yellow
        ):
            reason_codes.append("COLD_CACHE_YELLOW_SWAP")
            idle_desc = f"idle {cache_ev.idle_sec:.0f}s" if cache_ev.idle_sec is not None else "expired"
            reasons.append(
                f"Context is in YELLOW ({u:.1f}%) and cache forecast is {cache_ev.forecast} ({idle_desc}); "
                "this is a convenient breakpoint for a structured handoff."
            )
            suggestions.append("Run 'handoff-mem handoff' if you want a clean slate before the next milestone.")
            return _finish(
                Zone.YELLOW,
                Action.HANDOFF,
                Phase.WATCH,
                hint="yellow + cold breakpoint",
                handoff_due=True,
            )

        # Protect confirmed WARM / LIKELY_WARM cache in YELLOW using honest evidence-only wording
        if cache_ev.forecast in ("WARM", "LIKELY_WARM"):
            reason_codes.append("WARM_CACHE_PROTECTED")
            if cache_ev.expires_at is not None and cache_ev.remaining_sec is not None:
                win_note = f" (~{int(cache_ev.remaining_sec)}s until server expires_at)"
            elif cache_ev.idle_sec is not None and cache_ev.ttl_sec is not None:
                win_note = f" (idle {int(cache_ev.idle_sec)}s within {cache_ev.ttl_sec}s reference window)"
            else:
                win_note = ""
            reasons.append(
                f"Cache forecast is {cache_ev.forecast}{win_note}; "
                "keep working smoothly and prepare handoff notes rather than breaking flow in YELLOW."
            )
            return _finish(
                Zone.YELLOW,
                Action.KEEP,
                Phase.WATCH,
                hint="keep working while yellow",
            )

        # Check 8-item Compact Guard when cache is explicitly OFF
        guard = evaluate_compact_guard(metrics, policy, Zone.YELLOW, caps)
        if guard.allowed and cache_ev.forecast == "OFF":
            reason_codes.append("CONTROLLED_COMPACT_ALLOWED")
            reasons.append(
                "All 8 Compact Guard checks passed in pure-text YELLOW zone; one controlled /compact is permitted."
            )
            suggestions.append("Verify locked decisions and prohibitions immediately after /compact.")
            return _finish(
                Zone.YELLOW,
                Action.COMPACT,
                Phase.WATCH,
                hint="8/8 compact guards passed",
            )

        if policy.preserve_verbatim_anchors:
            suggestions.append(
                "Writing role forbids /compact; save verbatim style anchors before switching at paragraph end."
            )
        elif policy.code_search_disable_rerank:
            suggestions.append("For code search in this role, keep prose rerank disabled.")
        return _finish(
            Zone.YELLOW,
            Action.KEEP,
            Phase.WATCH,
            hint="prepare draft silently",
        )

    # 9. Window unknown with no yellow/red triggers -> honest UNKNOWN
    if window_unknown:
        return _finish(
            Zone.UNKNOWN,
            Action.KEEP,
            Phase.WATCH,
            hint="window limit unknown",
        )

    # 10. GREEN zone (NEVER suggest handoff just because cache went cold in GREEN!)
    reason_codes.append("STABLE")
    ctx_desc = f"{u:.1f}%" if u is not None else "n/a"
    reasons.append(
        f"Session healthy under '{policy.name}' profile (context {ctx_desc}, Me {me:.2f}, W5 {metrics.w5_mib:.1f}MiB)."
    )
    if metrics.media_count >= 10 and me < policy.me_red:
        suggestions.append(
            "Reliable file_ref keeps wire replay low, but still monitor vision billing and multi-version image confusion."
        )
    if policy.code_search_disable_rerank:
        suggestions.append("Coding profile active: code search disables prose rerank by default.")
    return _finish(Zone.GREEN, Action.KEEP, Phase.WORKING)

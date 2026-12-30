"""Exclusive 4-dimensional session governance engine (A x F x W5 x Prompt Cache TTL)."""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from handoff_mem.models import (
    Action,
    CompactGuardResult,
    HarnessCapabilities,
    Phase,
    PolicyDecision,
    RolePolicy,
    RoleProfileName,
    SessionMetrics,
    Zone,
)

# ---------------------------------------------------------------------------
# Built-in 6 Role Profiles
# ---------------------------------------------------------------------------

ROLE_POLICIES: Dict[str, RolePolicy] = {
    RoleProfileName.ORCHESTRATOR.value: RolePolicy(
        name="orchestrator",
        label="Orchestrator / Control",
        priority_order="A>F>C",
        n_yellow=24,
        n_red=50,
        u_yellow=45.0,
        u_red=68.0,
        b10_yellow_mib=12.0,
        b10_red_mib=48.0,
        me_yellow=2.0,
        me_red=5.0,
        w5_yellow_mib=4.0,
        w5_red_mib=16.0,
        state_ttl_sec=28_800,  # 8 hours
        allow_compact=True,
        cache_ttl_sec=360,  # 6 min thermal window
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
        u_yellow=58.0,
        u_red=78.0,
        b10_yellow_mib=32.0,
        b10_red_mib=128.0,
        me_yellow=4.0,
        me_red=10.0,
        w5_yellow_mib=8.0,
        w5_red_mib=32.0,
        state_ttl_sec=14_400,  # 4 hours
        allow_compact=True,
        cache_ttl_sec=300,  # 5 min thermal window
        protect_warm_cache=True,
        code_search_disable_rerank=True,  # prose rerank hurts code lookup
        isolate_context=False,
        preserve_verbatim_anchors=False,
    ),
    RoleProfileName.VISUAL.value: RolePolicy(
        name="visual",
        label="Visual / Video / Audio Review",
        priority_order="C>A>F",
        n_yellow=6,
        n_red=18,
        u_yellow=32.0,
        u_red=58.0,
        b10_yellow_mib=24.0,
        b10_red_mib=96.0,
        me_yellow=2.0,
        me_red=5.0,
        w5_yellow_mib=8.0,
        w5_red_mib=32.0,
        state_ttl_sec=7_200,  # 2 hours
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
        u_yellow=62.0,
        u_red=82.0,
        b10_yellow_mib=8.0,
        b10_red_mib=32.0,
        me_yellow=2.0,
        me_red=5.0,
        w5_yellow_mib=2.0,
        w5_red_mib=8.0,
        state_ttl_sec=86_400,  # 24 hours
        allow_compact=False,  # /compact destroys voice, cadence, and phrasing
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
        u_yellow=35.0,
        u_red=55.0,
        b10_yellow_mib=12.0,
        b10_red_mib=48.0,
        me_yellow=1.0,
        me_red=3.0,
        w5_yellow_mib=4.0,
        w5_red_mib=16.0,
        state_ttl_sec=60,  # 60s hard live-state TTL
        allow_compact=False,
        cache_ttl_sec=300,
        protect_warm_cache=False,  # accuracy & live freshness override cache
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
        u_yellow=35.0,
        u_red=60.0,
        b10_yellow_mib=16.0,
        b10_red_mib=64.0,
        me_yellow=2.0,
        me_red=5.0,
        w5_yellow_mib=4.0,
        w5_red_mib=16.0,
        state_ttl_sec=1_800,  # 30 minutes
        allow_compact=False,
        cache_ttl_sec=0,
        protect_warm_cache=False,
        code_search_disable_rerank=False,
        isolate_context=True,  # mandatory 0-context isolation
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
}


# ---------------------------------------------------------------------------
# Built-in 6 Harness Presets
# ---------------------------------------------------------------------------

HARNESS_PRESETS: Dict[str, HarnessCapabilities] = {
    "antigravity": HarnessCapabilities(
        name="antigravity",
        supports_file_ref=False,
        auto_compress_media=False,
        supports_subagent=True,
        auto_compact_limit=1_000_000,
        effective_context_tokens=1_000_000,
        lossless_trim_possible=False,
        compact_observable=False,
        hook_stdout_max_chars=None,
        supports_new_session_api=True,
    ),
    "claude-code": HarnessCapabilities(
        name="claude-code",
        supports_file_ref=False,
        auto_compress_media=True,
        supports_subagent=True,
        auto_compact_limit=400_000,  # 400K default auto-compact threshold
        effective_context_tokens=400_000,
        lossless_trim_possible=False,
        compact_observable=True,
        hook_stdout_max_chars=10_000,
        supports_new_session_api=False,
    ),
    "codex": HarnessCapabilities(
        name="codex",
        supports_file_ref=False,
        auto_compress_media=True,
        supports_subagent=True,
        auto_compact_limit=272_000,  # 272K tier alignment
        effective_context_tokens=272_000,
        lossless_trim_possible=False,
        compact_observable=True,
        hook_stdout_max_chars=None,
        supports_new_session_api=False,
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
    ),
    "cline": HarnessCapabilities(
        name="cline",
        supports_file_ref=False,
        auto_compress_media=False,
        supports_subagent=False,
        auto_compact_limit=200_000,
        effective_context_tokens=200_000,
        lossless_trim_possible=False,
        compact_observable=False,
        hook_stdout_max_chars=None,
        supports_new_session_api=False,
    ),
    "opencode": HarnessCapabilities(
        name="opencode",
        supports_file_ref=False,
        auto_compress_media=False,
        supports_subagent=True,
        auto_compact_limit=200_000,
        effective_context_tokens=200_000,
        lossless_trim_possible=True,
        compact_observable=True,
        hook_stdout_max_chars=None,
        supports_new_session_api=False,
    ),
}

HARNESS_ALIASES: Dict[str, str] = {
    "claude": "claude-code",
    "claude_code": "claude-code",
    "codex-cli": "codex",
    "codex_cli": "codex",
    "agy": "antigravity",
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
# 8-Item /compact Guard
# ---------------------------------------------------------------------------


def evaluate_compact_guard(
    metrics: SessionMetrics,
    policy: RolePolicy,
    zone: Zone,
    caps: Optional[HarnessCapabilities] = None,
) -> CompactGuardResult:
    """Evaluate the mandatory 8-item gate before allowing /compact.

    All 8 checks must pass. Compact is strictly forbidden when:
    - consecutive active compacts >= 2 (or >= 1 for starting another active compact)
    - unresolved fact conflict / drift or stale ops dynamic state exists
    - role disallows compact (writing, critic, ops, visual)
    - session is RED/BLOCKED, frozen, has media, lacks externalized facts/params,
      or has unconfirmed external operations.
    """
    pure_text = (
        metrics.is_pure_text if metrics.is_pure_text is not None else (metrics.media_count == 0)
    )
    stale_dynamic = metrics.depends_on_dynamic_state and (
        metrics.state_age_sec >= policy.state_ttl_sec or metrics.authority_changed
    )
    ops_expired = policy.name == "ops" and metrics.state_age_sec >= policy.state_ttl_sec
    telemetry_unknown = bool(
        metrics.required_signals_unknown or metrics.telemetry_confidence == "unknown"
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
            metrics.compact_count == 0 and (not metrics.unconfirmed_external_ops)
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
            "Consecutive compact limit reached (use structured handoff instead of summary chaining) "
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
# Prompt Cache Thermal Window Helper
# ---------------------------------------------------------------------------


def _evaluate_cache_window(
    metrics: SessionMetrics,
    policy: RolePolicy,
) -> Tuple[str, float, int]:
    """Return (cache_state, remaining_sec, effective_ttl_sec)."""
    ttl = policy.cache_ttl_sec if metrics.cache_ttl_sec is None else metrics.cache_ttl_sec
    if ttl <= 0 or not policy.protect_warm_cache or metrics.prompt_cache_hit_ratio == 0.0:
        return "disabled", 0.0, max(0, ttl)
    if metrics.idle_sec >= ttl:
        return "cold", 0.0, ttl
    return "warm", max(0.0, float(ttl) - float(metrics.idle_sec)), ttl


# ---------------------------------------------------------------------------
# Status Line Renderer
# ---------------------------------------------------------------------------


def _format_status_line(
    zone: Zone,
    action: Action,
    phase: Phase,
    role: str,
    context_pct: float,
    w5_mib: float,
    media_equiv: float,
    cache_state: str,
    cache_remaining_sec: float,
    idle_sec: float,
    compact_count: int,
    hint: str = "",
) -> str:
    icon_map = {
        Zone.GREEN: "[GREEN]",
        Zone.YELLOW: "[YELLOW]",
        Zone.RED: "[RED]",
        Zone.BLOCKED: "[BLOCKED]",
        Zone.UNKNOWN: "[UNKNOWN]",
    }
    parts = [
        f"{icon_map[zone]} {role.upper()}",
        f"Ctx {context_pct:.0f}%",
    ]
    if media_equiv > 0 or w5_mib > 0:
        parts.append(f"Me {media_equiv:.1f}")
        parts.append(f"W5 {w5_mib:.1f}MiB")
    if cache_state == "warm":
        parts.append(f"Cache WARM ({int(cache_remaining_sec)}s)")
    elif cache_state == "cold":
        parts.append(f"Cache COLD ({int(idle_sec)}s)")
    parts.append(f"Compact {compact_count}")
    if phase == Phase.WAIT_SAFE:
        parts.append("WAIT_SAFE")
    action_str = action.value if not hint else f"{action.value} ({hint})"
    parts.append(action_str)
    return " | ".join(parts)


# ---------------------------------------------------------------------------
# Main 4D Decision Engine
# ---------------------------------------------------------------------------


def evaluate_session(
    metrics: SessionMetrics,
    *,
    policy_override: Optional[RolePolicy] = None,
    harness_override: Optional[HarnessCapabilities] = None,
) -> PolicyDecision:
    """Evaluate a session across A (accuracy) x F (flow) x W5 (media wire) x Cache TTL.

    Returns a deterministic PolicyDecision with Zone, Action (KEEP/TRIM/COMPACT/HANDOFF),
    Phase, readable reasons, suggestions, 8-item CompactGuardResult, and a 1-line status bar.
    """
    policy = policy_override or get_role_policy(metrics.role)
    caps = harness_override or get_harness_preset(metrics.harness)

    # Effective context percentage
    effective_limit = (
        metrics.context_limit
        or caps.auto_compact_limit
        or caps.effective_context_tokens
        or 200_000
    )
    if metrics.context_pct > 0.0:
        u = float(metrics.context_pct)
    elif metrics.context_tokens is not None and effective_limit > 0:
        u = (float(metrics.context_tokens) / float(effective_limit)) * 100.0
    else:
        u = 0.0
    u3 = float(metrics.projected_pct_3) if metrics.projected_pct_3 is not None else u

    # Media risk equivalent with 4D harness capability discount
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

    cache_state, cache_remaining, cache_ttl = _evaluate_cache_window(metrics, policy)

    reasons: List[str] = []
    reason_codes: List[str] = []
    suggestions: List[str] = []

    def _finish(
        zone: Zone,
        action: Action,
        phase: Phase,
        hint: str = "",
        wait_safe: bool = False,
        handoff_due: bool = False,
    ) -> PolicyDecision:
        guard = evaluate_compact_guard(metrics, policy, zone, caps)
        status_line = _format_status_line(
            zone=zone,
            action=action,
            phase=phase,
            role=policy.name,
            context_pct=u,
            w5_mib=metrics.w5_mib,
            media_equiv=me,
            cache_state=cache_state,
            cache_remaining_sec=cache_remaining,
            idle_sec=metrics.idle_sec,
            compact_count=metrics.compact_count,
            hint=hint,
        )
        return PolicyDecision(
            zone=zone,
            action=action,
            phase=phase,
            role=policy.name,
            harness=caps.name,
            cache_state=cache_state,
            cache_remaining_sec=cache_remaining,
            media_equiv=me,
            effective_context_pct=round(u, 2),
            reasons=reasons,
            reason_codes=reason_codes,
            suggestions=suggestions,
            compact_guard=guard,
            status_line=status_line,
            wait_for_safe_checkpoint=wait_safe,
            handoff_due=handoff_due,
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

    # 4. Hard structural limits: hard capacity exhaustion ALWAYS overrides regardless of harness trim!
    hard_red = False
    if metrics.next_step_exceeds_capacity or u >= 100.0:
        hard_red = True
        reason_codes.append("CAPACITY_LIMIT")
        reasons.append(
            f"Hard context capacity limit reached (context {u:.1f}%, "
            f"next_step_exceeds_capacity={metrics.next_step_exceeds_capacity}); "
            "immediate structured handoff required (never KEEP in GREEN)."
        )

    if metrics.compact_count >= 2 and metrics.has_remaining_work:
        hard_red = True
        reason_codes.append("COMPACT_CHAIN_LIMIT")
        reasons.append(
            f"Consecutive active compacts reached {metrics.compact_count} (>= 2); "
            "further compaction risks telephone-game drift. Use structured handoff."
        )
        suggestions.append("Run 'handoff-mem handoff' to rebuild clean state from authoritative files.")

    # 5. Three multi-signal pressure scales
    fresh_y = metrics.depends_on_dynamic_state and (
        metrics.state_age_sec >= policy.state_ttl_sec
        or metrics.authority_changed
        or metrics.unverified_cross_day_state
    )

    text_y = u >= policy.u_yellow and (
        metrics.effective_turns >= policy.n_yellow
        or u3 >= policy.u_red
        or metrics.drift_count >= 1
    )
    text_r = u >= policy.u_red and (
        metrics.effective_turns >= policy.n_red
        or u3 >= 95.0
        or metrics.drift_count >= 1
    )

    payload_y = (
        metrics.b10_mib >= policy.b10_yellow_mib or me >= policy.me_yellow
    ) and metrics.w5_mib >= policy.w5_yellow_mib
    payload_r = (
        (metrics.b10_mib >= policy.b10_red_mib or me >= policy.me_red)
        and metrics.w5_mib >= policy.w5_red_mib
        and not lossless_trim
    )

    if text_r:
        hard_red = True
        reason_codes.append("TEXT_RED")
        reasons.append(
            f"Text pressure reached RED (context {u:.1f}% >= {policy.u_red:.0f}%, "
            f"turns {metrics.effective_turns}, projected U3 {u3:.1f}%, drift {metrics.drift_count})."
        )

    if payload_r:
        hard_red = True
        reason_codes.append("PAYLOAD_RED")
        reasons.append(
            f"Media/wire payload reached RED (Me={me:.2f}, B10={metrics.b10_mib:.1f}MiB, "
            f"avoidable W5={metrics.w5_mib:.1f}MiB >= {policy.w5_red_mib:.0f}MiB) without lossless trim."
        )
        suggestions.append(
            "Pack screenshots/frames into a single contact sheet via 'handoff-mem slim' and hand off."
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

    # 7. Prompt Cache Cold-Window Opportunistic Zero-Loss Handoff
    # When user stepped away >= cache_ttl (e.g. 5-10 min), cache is naturally cold.
    # If context already crossed soft threshold u_yellow and not frozen, handoff costs ZERO cache penalty!
    cold_opportunistic = (
        cache_state == "cold"
        and u >= policy.u_yellow
        and (not metrics.freeze)
    )
    if cold_opportunistic:
        reason_codes.append("COLD_CACHE_OPPORTUNISTIC_HANDOFF")
        reasons.append(
            f"Prompt Cache naturally expired (idle {metrics.idle_sec:.0f}s >= {cache_ttl}s) "
            f"and context {u:.1f}% >= soft threshold {policy.u_yellow:.0f}%; "
            "zero cache-break penalty for switching to a fresh window now."
        )
        suggestions.append(
            "Run 'handoff-mem handoff' now for full accuracy at zero marginal cache write cost."
        )
        return _finish(
            Zone.YELLOW,
            Action.HANDOFF,
            Phase.WATCH,
            hint="zero-loss cold cache swap",
            handoff_due=True,
        )

    # 8. YELLOW zone evaluation (Freshness / Payload / Text / Compact==1)
    is_yellow = False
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

    if payload_y:
        is_yellow = True
        reason_codes.append("PAYLOAD_YELLOW")
        reasons.append(
            f"Avoidable media wire replay reached YELLOW (Me={me:.2f}, "
            f"B10={metrics.b10_mib:.1f}MiB, W5={metrics.w5_mib:.1f}MiB)."
        )
        suggestions.append(
            "Use 'handoff-mem slim' to pack multi-image contact sheets or externalize verbose logs."
        )

    if text_y:
        is_yellow = True
        reason_codes.append("TEXT_YELLOW")
        reasons.append(
            f"Context pressure reached YELLOW (context {u:.1f}% >= {policy.u_yellow:.0f}%, "
            f"turns {metrics.effective_turns}, U3 {u3:.1f}%)."
        )

    if metrics.compact_count == 1:
        is_yellow = True
        reason_codes.append("COMPACT_PREPARE_HANDOFF")
        reasons.append(
            "Session already compacted once; avoid a second active compact and prepare structured handoff."
        )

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

        # Payload or freshness issues -> TRIM first (contact sheet / externalize / re-verify)
        if payload_y:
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

        # Warm Prompt Cache protection: NEVER shatter a hot 90% cache discount in YELLOW!
        if cache_state == "warm":
            reason_codes.append("WARM_CACHE_PROTECTED")
            hit_str = (
                f" ({metrics.prompt_cache_hit_ratio * 100:.0f}% hit)"
                if metrics.prompt_cache_hit_ratio is not None
                else ""
            )
            reasons.append(
                f"Prompt Cache is WARM{hit_str} (~{int(cache_remaining)}s remaining in {cache_ttl}s window); "
                "preserve 90% prefix cache discount instead of breaking prefix with handoff/compact."
            )
            suggestions.append(
                "Continue working while cache is warm; pre-extract deterministic facts for next cold pause."
            )
            return _finish(
                Zone.YELLOW,
                Action.KEEP,
                Phase.WATCH,
                hint=f"hold warm cache ~{int(cache_remaining)}s",
            )

        # Cache disabled (or no warm prefix to protect): check 8-item Compact Guard
        guard = evaluate_compact_guard(metrics, policy, Zone.YELLOW, caps)
        if guard.allowed:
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

        # Otherwise keep working & prepare handoff draft silently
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

    # 9. Insufficient telemetry -> UNKNOWN (conservative governance, never fake GREEN)
    if metrics.required_signals_unknown:
        reason_codes.append("INSUFFICIENT_TELEMETRY")
        reasons.append("Core telemetry unavailable; treating conservatively without fabricating GREEN.")
        return _finish(
            Zone.UNKNOWN,
            Action.KEEP,
            Phase.WATCH,
            hint="telemetry incomplete",
        )

    # 10. GREEN zone
    reason_codes.append("STABLE")
    reasons.append(
        f"Session healthy under '{policy.name}' profile (context {u:.1f}%, Me {me:.2f}, W5 {metrics.w5_mib:.1f}MiB)."
    )
    if metrics.media_count >= 10 and me < policy.me_red:
        suggestions.append(
            "Reliable file_ref keeps wire replay low, but still monitor vision billing and multi-version image confusion."
        )
    if policy.code_search_disable_rerank:
        suggestions.append("Coding profile active: code search disables prose rerank by default.")
    return _finish(Zone.GREEN, Action.KEEP, Phase.WORKING)

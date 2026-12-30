"""Core data models for handoff-mem v0.3.1 governance, telemetry, cache evidence, compaction, and drift."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class RoleProfileName(str, Enum):
    """Built-in 6 role profiles plus conservative unresolved fallback."""

    ORCHESTRATOR = "orchestrator"
    CODING = "coding"
    VISUAL = "visual"
    WRITING = "writing"
    OPS = "ops"
    CRITIC = "critic"
    UNRESOLVED = "unresolved"


class Zone(str, Enum):
    """Health zone computed by the governance engine."""

    GREEN = "GREEN"
    YELLOW = "YELLOW"
    RED = "RED"
    BLOCKED = "BLOCKED"
    UNKNOWN = "UNKNOWN"


class Action(str, Enum):
    """Concrete recommended action."""

    KEEP = "KEEP"
    TRIM = "TRIM"
    RESTORE = "RESTORE"
    COMPACT = "COMPACT"
    HANDOFF = "HANDOFF"


class Phase(str, Enum):
    """Session Sentinel lifecycle phase."""

    WORKING = "WORKING"
    WATCH = "WATCH"
    HANDOFF_DUE = "HANDOFF_DUE"
    WAIT_SAFE = "WAIT_SAFE"
    BLOCKED = "BLOCKED"
    CLOSE = "CLOSE"


class CompactionKind(str, Enum):
    """Seven-class classification for transcript checkpoint & compaction events."""

    CHECKPOINT_ONLY = "CHECKPOINT_ONLY"
    COMPACT_AUTO = "COMPACT_AUTO"
    COMPACT_MANUAL = "COMPACT_MANUAL"
    COMPACT_UNKNOWN = "COMPACT_UNKNOWN"
    MICRO_COMPACT = "MICRO_COMPACT"
    COMPACT_SUSPECTED = "COMPACT_SUSPECTED"
    COMPACT_PENDING = "COMPACT_PENDING"


class LimitSource(str, Enum):
    """Five-level provenance for effective working window resolution."""

    MANUAL = "manual"
    RUNTIME = "runtime"
    HOST_CONFIG = "host_config"
    PRESET = "preset"
    UNKNOWN = "unknown"


class CacheForecast(str, Enum):
    """Honest cache temperature forecast (never fabricates certainty without evidence)."""

    WARM = "WARM"
    LIKELY_WARM = "LIKELY_WARM"
    LIKELY_COLD = "LIKELY_COLD"
    COLD = "COLD"
    UNKNOWN = "UNKNOWN"
    OFF = "OFF"


class BillingMode(str, Enum):
    """Billing model controlling API price-tier guardrails and cache weight."""

    AUTO = "auto"
    SUBSCRIPTION = "subscription"
    API = "api"
    UNKNOWN = "unknown"


class MediaEvidenceLevel(str, Enum):
    """Evidence strength for media wire payload telemetry."""

    MEASURED = "measured"
    ESTIMATED = "estimated"
    POTENTIAL = "potential"


@dataclass(frozen=True)
class RolePolicy:
    """Role-specific multi-signal governance thresholds and guardrails."""

    name: str
    label: str
    priority_order: str
    n_yellow: int
    n_red: int
    u_yellow: float
    u_red: float
    b10_yellow_mib: float
    b10_red_mib: float
    me_yellow: float
    me_red: float
    w5_yellow_mib: float
    w5_red_mib: float
    state_ttl_sec: int
    allow_compact: bool = False
    cache_ttl_sec: int = 300
    protect_warm_cache: bool = True
    code_search_disable_rerank: bool = False
    isolate_context: bool = False
    preserve_verbatim_anchors: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class HarnessCapabilities:
    """Four-dimensional capability profile for an AI coding harness."""

    name: str
    supports_file_ref: bool = False
    auto_compress_media: bool = False
    supports_subagent: bool = False
    auto_compact_limit: Optional[int] = None
    effective_context_tokens: Optional[int] = None
    lossless_trim_possible: bool = False
    compact_observable: bool = False
    hook_stdout_max_chars: Optional[int] = None
    supports_new_session_api: bool = False
    default_billing_mode: str = "subscription"
    default_token_semantics: str = "disjoint"

    def media_weight(
        self,
        *,
        file_ref_verified: Optional[bool] = None,
        preprocessed: Optional[bool] = None,
    ) -> float:
        """Compute per-attachment media replay risk equivalent weight (Me).

        Weights follow the non-stacking hierarchy:
        - Verified server file_ref / file_id reuse: 0.125
        - Preprocessed / auto-compressed media (>=75% byte drop): 0.5
        - Raw inline attachment or unknown behavior: 1.0
        """
        use_file_ref = self.supports_file_ref if file_ref_verified is None else file_ref_verified
        use_preproc = self.auto_compress_media if preprocessed is None else preprocessed
        if use_file_ref:
            return 0.125
        if use_preproc:
            return 0.5
        return 1.0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SessionMetrics:
    """Unified telemetry snapshot fed into the v0.3.1 governance engine."""

    role: str = "coding"
    harness: str = "antigravity"
    model_name: str = ""
    mode: str = ""
    provider: str = ""
    session_id: str = ""
    billing_mode: str = "auto"
    preset_name: str = "balanced"

    # Dimension A: Capacity, accuracy & window provenance
    effective_turns: int = 0
    context_pct: Optional[float] = None
    context_tokens: Optional[int] = None
    context_limit: Optional[int] = None
    context_window_tokens: Optional[int] = None
    auto_compact_tokens: Optional[int] = None
    user_budget_tokens: Optional[int] = None
    runtime_context_window: Optional[int] = None
    host_config_compact_limit: Optional[int] = None
    manual_context_limit: Optional[int] = None
    projected_pct_3: Optional[float] = None
    next_step_delta_tokens: Optional[int] = None
    measured_base_overhead_tokens: Optional[int] = None
    quality_soft_limit_tokens: Optional[int] = None
    quality_hard_limit_tokens: Optional[int] = None
    drift_count: int = 0

    # Compaction four-field model (replaces legacy single compact_count while keeping alias compatibility)
    compact_count: int = 0
    checkpoint_count: int = 0
    full_compact_count: int = 0
    micro_compact_count: int = 0
    unverified_compacts: Optional[int] = None
    last_compact_id: str = ""
    last_compact_kind: str = ""
    compact_verified: bool = False
    context_epoch: int = 0
    compaction_pending: bool = False

    # Dimension F: Flow integrity / Freeze Zone
    freeze: bool = False
    freeze_reason: Optional[str] = None

    # Dimension C / W5: Wire payload & media evidence level
    b10_mib: float = 0.0
    media_count: int = 0
    media_equiv: Optional[float] = None
    w5_mib: float = 0.0
    media_evidence_level: str = "measured"
    file_ref_verified: Optional[bool] = None
    media_preprocessed: Optional[bool] = None
    lossless_trim_possible: Optional[bool] = None

    # Honest Cache telemetry
    idle_sec: Optional[float] = None
    cache_ttl_sec: Optional[int] = None
    cache_ttl_policy: str = ""
    cache_ttl_source: str = ""
    cache_expires_at: Optional[float] = None
    prompt_cache_hit_ratio: Optional[float] = None
    token_semantics: str = ""
    last_input_tokens: Optional[int] = None
    last_cache_read_tokens: Optional[int] = None
    last_cache_write_tokens: Optional[int] = None
    last_model_response_epoch: Optional[float] = None
    telemetry_as_of: Optional[float] = None
    scope: str = ""
    multi_scope_unbound: bool = False

    # Freshness, authority conflict & audit state
    depends_on_dynamic_state: bool = False
    state_age_sec: int = 0
    authority_changed: bool = False
    unverified_cross_day_state: bool = False
    critical_fact_conflict: bool = False
    confirmed_version_pollution: bool = False
    revalidation_failed: bool = False
    stale_history_not_isolatable: bool = False
    confirmed_drift_after_recheck: bool = False

    # Compact guard & capacity signals
    is_pure_text: Optional[bool] = None
    facts_externalized: bool = False
    params_externalized: bool = False
    checkpoint_ready: bool = False
    unconfirmed_external_ops: bool = False
    has_remaining_work: bool = True
    next_step_exceeds_capacity: bool = False

    # Critic / blind audit signals
    review_contaminated: bool = False
    review_sealed: bool = False

    # Thresholds, hysteresis, billing & local drift signals
    yellow_pct: Optional[float] = None
    red_pct: Optional[float] = None
    critical_pct: Optional[float] = None
    hysteresis_pct: float = 5.0
    previous_zone: Optional[str] = None
    notifications_enabled: bool = True
    notification_locale: str = "auto"
    first_compact_advisory: Optional[bool] = None
    api_price_tier_tokens: Optional[int] = None

    dead_end_hits: List[Dict[str, Any]] = field(default_factory=list)
    repeated_edit_or_cmd_count: int = 0
    recent_correction_count: int = 0
    response_bloat_ratio: Optional[float] = None
    drift_anchors: List[str] = field(default_factory=list)

    # Telemetry completeness
    required_signals_unknown: bool = False
    telemetry_confidence: str = "measured"
    has_telemetry: Optional[bool] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class CompactGuardResult:
    """Result of evaluating the 8-item /compact gate."""

    allowed: bool
    checks: Dict[str, bool] = field(default_factory=dict)
    failed_reasons: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class PolicyDecision:
    """Structured output of the v0.3.1 governance engine (backward compatible with v0.2.0 fields)."""

    zone: Zone
    action: Action
    phase: Phase
    role: str
    harness: str
    cache_state: str
    cache_remaining_sec: Optional[float]
    media_equiv: float
    effective_context_pct: Optional[float]
    reasons: List[str] = field(default_factory=list)
    reason_codes: List[str] = field(default_factory=list)
    suggestions: List[str] = field(default_factory=list)
    compact_guard: CompactGuardResult = field(
        default_factory=lambda: CompactGuardResult(allowed=False)
    )
    status_line: str = ""
    wait_for_safe_checkpoint: bool = False
    handoff_due: bool = False

    # v0.3.x enriched structured telemetry & provenance
    effective_context_limit: Optional[int] = None
    remaining_tokens: Optional[int] = None
    tokens_to_red: Optional[int] = None
    projected_pct: Optional[float] = None
    window_source: str = LimitSource.UNKNOWN.value
    window_resolution: Dict[str, Any] = field(default_factory=dict)
    telemetry_as_of: Optional[float] = None
    cache_evidence: Dict[str, Any] = field(default_factory=dict)
    compaction: Dict[str, Any] = field(default_factory=dict)
    drift: Dict[str, Any] = field(default_factory=dict)
    billing: Dict[str, Any] = field(default_factory=dict)
    media_evidence: Dict[str, Any] = field(default_factory=dict)
    resolved_policy: Dict[str, Any] = field(default_factory=dict)
    notification_state: Dict[str, Any] = field(default_factory=dict)
    diagnostics: Dict[str, Any] = field(default_factory=dict)
    restore_card: str = ""

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["zone"] = self.zone.value
        data["action"] = self.action.value
        data["phase"] = self.phase.value
        return data

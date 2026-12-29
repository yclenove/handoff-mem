"""Core data models for handoff-mem governance, policy, and telemetry."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class RoleProfileName(str, Enum):
    """Built-in 6 role profiles for session governance."""

    ORCHESTRATOR = "orchestrator"
    CODING = "coding"
    VISUAL = "visual"
    WRITING = "writing"
    OPS = "ops"
    CRITIC = "critic"


class Zone(str, Enum):
    """Health zone computed by the 4D governance engine."""

    GREEN = "GREEN"
    YELLOW = "YELLOW"
    RED = "RED"
    BLOCKED = "BLOCKED"
    UNKNOWN = "UNKNOWN"


class Action(str, Enum):
    """Concrete recommended action."""

    KEEP = "KEEP"
    TRIM = "TRIM"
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
    auto_compact_limit: Optional[int] = 200_000
    effective_context_tokens: int = 200_000
    lossless_trim_possible: bool = False
    compact_observable: bool = False
    hook_stdout_max_chars: Optional[int] = None
    supports_new_session_api: bool = False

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
    """Telemetry snapshot fed into the 4D session governance engine."""

    role: str = "coding"
    harness: str = "antigravity"

    # Dimension A: Accuracy decay & context pressure
    effective_turns: int = 0
    context_pct: float = 0.0
    context_tokens: Optional[int] = None
    context_limit: Optional[int] = None
    projected_pct_3: Optional[float] = None
    drift_count: int = 0
    compact_count: int = 0

    # Dimension F: Flow integrity / Freeze Zone
    freeze: bool = False
    freeze_reason: Optional[str] = None

    # Dimension C / W5: Wire payload & media replay pressure
    b10_mib: float = 0.0
    media_count: int = 0
    media_equiv: Optional[float] = None
    w5_mib: float = 0.0
    file_ref_verified: Optional[bool] = None
    media_preprocessed: Optional[bool] = None
    lossless_trim_possible: Optional[bool] = None

    # Dimension Cache: Prompt Cache thermal window (5-10 min TTL)
    idle_sec: float = 0.0
    cache_ttl_sec: Optional[int] = None
    prompt_cache_hit_ratio: Optional[float] = None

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

    # Telemetry completeness
    required_signals_unknown: bool = False
    telemetry_confidence: str = "measured"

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
    """Structured output of the 4D governance engine."""

    zone: Zone
    action: Action
    phase: Phase
    role: str
    harness: str
    cache_state: str
    cache_remaining_sec: float
    media_equiv: float
    effective_context_pct: float
    reasons: List[str] = field(default_factory=list)
    reason_codes: List[str] = field(default_factory=list)
    suggestions: List[str] = field(default_factory=list)
    compact_guard: CompactGuardResult = field(
        default_factory=lambda: CompactGuardResult(allowed=False)
    )
    status_line: str = ""
    wait_for_safe_checkpoint: bool = False
    handoff_due: bool = False

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["zone"] = self.zone.value
        data["action"] = self.action.value
        data["phase"] = self.phase.value
        return data

"""handoff-mem: Cache-aware session governance, state-machine cold memory, and lossless handoffs."""

from __future__ import annotations

__version__ = "0.1.0"

from handoff_mem.cold_db import ColdDB, IntegrityReport, LedgerItem
from handoff_mem.handoff import (
    HandoffGateError,
    HandoffInput,
    HandoffPublishResult,
    HandoffValidationResult,
    publish_handoff,
    render_bootstrap_prompt,
    render_handoff_markdown,
    render_pointer_seed,
    render_preference_card,
    repair_current,
    validate_handoff,
)
from handoff_mem.media_diet import (
    ContactSheetResult,
    MissingOptionalDependencyError,
    W5Simulation,
    pack_contact_sheet,
    simulate_w5,
)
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
from handoff_mem.policy import (
    HARNESS_PRESETS,
    ROLE_POLICIES,
    evaluate_compact_guard,
    evaluate_session,
    get_harness_preset,
    get_role_policy,
    resolve_role_name,
)
from handoff_mem.receipts import ReceiptHit, fit_receipts_to_budget, search_receipts, zoom_receipt

__all__ = [
    "__version__",
    "Action",
    "ColdDB",
    "CompactGuardResult",
    "ContactSheetResult",
    "HARNESS_PRESETS",
    "HandoffGateError",
    "HandoffInput",
    "HandoffPublishResult",
    "HandoffValidationResult",
    "HarnessCapabilities",
    "IntegrityReport",
    "LedgerItem",
    "MissingOptionalDependencyError",
    "Phase",
    "PolicyDecision",
    "ROLE_POLICIES",
    "ReceiptHit",
    "RolePolicy",
    "RoleProfileName",
    "SessionMetrics",
    "W5Simulation",
    "Zone",
    "evaluate_compact_guard",
    "evaluate_session",
    "fit_receipts_to_budget",
    "get_harness_preset",
    "get_role_policy",
    "pack_contact_sheet",
    "publish_handoff",
    "render_bootstrap_prompt",
    "render_handoff_markdown",
    "render_pointer_seed",
    "render_preference_card",
    "repair_current",
    "resolve_role_name",
    "search_receipts",
    "simulate_w5",
    "validate_handoff",
    "zoom_receipt",
]

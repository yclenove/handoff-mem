"""Unified (Harness x Model x Mode) effective context window resolver and API price-tier guard.

Zero third-party dependencies (Python 3.9+ stdlib; optional tomllib on 3.11+).
Separates:
  C = context_window_tokens (host working window)
  A = auto_compact_tokens   (host auto-compact threshold)
  B = user_budget_tokens    (user-configured budget cap)
Effective working window W = min_known(C, A, B), with 5-level provenance:
  manual > runtime > host_config > preset > unknown.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from handoff_mem.models import BillingMode, LimitSource

_THINKING_SUFFIX_RE = re.compile(
    r"(?:-(?:xhigh|high|medium|med|low|minimal|thinking|tiered|latest|preview|exp|beta))+$"
)
_DATE_SUFFIX_RE = re.compile(r"-\d{8}$")
_CODEX_LIMIT_RE = re.compile(r'^\s*(?:["\']?)model_auto_compact_token_limit(?:["\']?)\s*=\s*(\d+)')

SUBSCRIPTION_DEFAULT_HARNESSES = frozenset({"antigravity", "claude-code", "codex", "cursor"})


@dataclass
class WindowResolution:
    """Resolved effective working window with full provenance and headroom math."""

    harness: str
    model_raw: str
    model_normalized: str
    mode: str
    context_window_tokens: Optional[int] = None
    auto_compact_tokens: Optional[int] = None
    user_budget_tokens: Optional[int] = None
    effective_limit_tokens: Optional[int] = None
    window_source: str = LimitSource.UNKNOWN.value
    binding_constraint: str = "none"
    limit_conflict: bool = False
    conflict_detail: str = ""
    used_tokens: Optional[int] = None
    remaining_tokens: Optional[int] = None
    utilization_pct: Optional[float] = None
    dialogue_ratio: Optional[float] = None
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class BillingTierAssessment:
    """API long-context price tier assessment (disabled by default on subscription plans)."""

    billing_mode: str
    billing_source: str
    price_tier_enabled: bool
    tier_threshold_tokens: Optional[int] = None
    billable_input_tokens: Optional[int] = None
    status: str = "off"  # off | ok | near | crossed | unknown
    reason_code: str = ""
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def normalize_model_id(model_name: str) -> str:
    """Normalize a raw model string by iteratively stripping effort & date suffixes while preserving size tags."""
    raw = (model_name or "").strip().lower()
    if not raw or raw == "<synthetic>":
        return ""
    if "/" in raw:
        raw = raw.rsplit("/", 1)[-1]
    cleaned = raw
    # Iteratively strip both date suffixes (e.g. -20250929) and effort suffixes (e.g. -xhigh) in any order
    prev = None
    while cleaned != prev:
        prev = cleaned
        cleaned = _DATE_SUFFIX_RE.sub("", cleaned)
        cleaned = _THINKING_SUFFIX_RE.sub("", cleaned)
    return cleaned.strip("-_ ")


def _load_tomllib() -> Any:
    try:
        import tomllib  # type: ignore[import-not-found]

        return tomllib
    except ImportError:
        return None


def _first_toml_table_line(lines: List[str]) -> Optional[int]:
    """Lexically locate the first genuine top-level TOML `[table]` header, skipping multiline strings & arrays."""
    multiline_delim: Optional[str] = None
    bracket_depth = 0
    for idx, line in enumerate(lines):
        if multiline_delim is None and bracket_depth == 0:
            if line.lstrip().startswith("["):
                return idx
        i = 0
        n = len(line)
        in_sq = False
        in_dq = False
        while i < n:
            if multiline_delim is not None:
                if multiline_delim == '"""' and line[i] == "\\":
                    i += 2
                    continue
                if line.startswith(multiline_delim, i):
                    multiline_delim = None
                    i += 3
                    continue
                i += 1
                continue
            if in_dq:
                if line[i] == "\\":
                    i += 2
                    continue
                if line[i] == '"':
                    in_dq = False
                i += 1
                continue
            if in_sq:
                if line[i] == "'":
                    in_sq = False
                i += 1
                continue
            ch = line[i]
            if ch == "#":
                break
            if line.startswith('"""', i):
                multiline_delim = '"""'
                i += 3
                continue
            if line.startswith("'''", i):
                multiline_delim = "'''"
                i += 3
                continue
            if ch == '"':
                in_dq = True
                i += 1
                continue
            if ch == "'":
                in_sq = True
                i += 1
                continue
            if ch == "[":
                bracket_depth += 1
            elif ch == "]":
                bracket_depth = max(0, bracket_depth - 1)
            i += 1
    return None


def read_host_config_limits(
    harness: str,
    *,
    home_dir: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Read-only lookup of user-configured host limits (e.g. ~/.codex/config.toml).

    Ignores legacy `# handoff-mem managed` self-planted lines so the tool never reads back
    its own fallback number as an authoritative host limit.
    """
    h = (harness or "").strip().lower()
    base = Path(home_dir).expanduser() if home_dir is not None else Path.home()
    out: Dict[str, Any] = {
        "host_config_compact_limit": None,
        "host_config_source": "",
        "ignored_legacy_managed_limit": False,
    }

    if h in ("codex", "codex-cli", "codex_cli"):
        cfg_path = base / ".codex" / "config.toml"
        if not cfg_path.exists():
            return out
        try:
            text = cfg_path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            return out

        lines = text.splitlines()
        first_tbl = _first_toml_table_line(lines)
        root_lines = lines[:first_tbl] if first_tbl is not None else lines

        legacy_managed = False
        for line in root_lines:
            if _CODEX_LIMIT_RE.match(line) and "# handoff-mem managed" in line:
                legacy_managed = True
                break
        if legacy_managed:
            out["ignored_legacy_managed_limit"] = True
            return out

        tomllib = _load_tomllib()
        val: Optional[int] = None
        if tomllib is not None and text.strip():
            try:
                parsed = tomllib.loads(text)
                raw_val = parsed.get("model_auto_compact_token_limit")
                if isinstance(raw_val, int) and not isinstance(raw_val, bool) and raw_val > 0:
                    val = raw_val
            except Exception:
                val = None
        else:
            for line in root_lines:
                m = _CODEX_LIMIT_RE.match(line)
                if m:
                    try:
                        cand = int(m.group(1))
                        if cand > 0:
                            val = cand
                    except ValueError:
                        pass
                    break
        if val is not None:
            out["host_config_compact_limit"] = val
            out["host_config_source"] = str(cfg_path)
    return out


_EXPLICIT_1M_RE = re.compile(r"(?:^|[-_\[\s])1m(?:$|[-_\]\s])", re.IGNORECASE)


def _is_explicit_1m_mode(model_norm: str, mode_low: str) -> bool:
    return mode_low == "1m" or bool(_EXPLICIT_1M_RE.search(model_norm))


def lookup_preset_window(
    harness: str,
    model_name: str,
    mode: str = "",
) -> Tuple[Optional[int], Optional[int], str]:
    """Conservative built-in (Harness x Model x Mode) fallback table.

    Returns (context_window_tokens, auto_compact_tokens, note).
    Never blindly extrapolates unknown `gemini-*` models to 1M.
    """
    h = (harness or "").strip().lower()
    if h in ("claude", "claude_code"):
        h = "claude-code"
    elif h in ("codex-cli", "codex_cli"):
        h = "codex"
    elif h == "agy":
        h = "antigravity"
    elif h in ("api", "direct_api", "direct-api"):
        h = "direct-api"

    m = normalize_model_id(model_name)
    md = (mode or "").strip().lower()

    # 1. Antigravity — strictly verified model windows only; unknown models return UNKNOWN
    if h == "antigravity":
        if m.startswith("gemini-4-neon") or m == "neon":
            return 512_000, None, "Verified Antigravity Gemini 4 Neon working window (512,000 tokens)."
        if m.startswith("claude-"):
            if _is_explicit_1m_mode(m, md):
                return 1_000_000, None, "Antigravity Claude 1M mode window (1,000,000 tokens)."
            return 200_000, None, "Antigravity Claude standard window (200,000 tokens)."
        return None, None, "Unverified Antigravity model window; refusing speculative fallback."

    # 2. Claude Code — verified 400K auto-compact tier and 200K legacy tier (plus explicit 1M mode)
    if h == "claude-code":
        if md == "200k" or m.startswith("claude-3-5") or m.startswith("claude-3-7") or m.startswith("claude-3."):
            return 200_000, 200_000, "Claude Code 200K tier."
        if _is_explicit_1m_mode(m, md):
            return 1_000_000, 400_000, "Claude Code 1M model with 400K default auto-compact tier."
        if not m or m.startswith("claude-") or "sonnet" in m or "opus" in m or "haiku" in m:
            return None, 400_000, "Claude Code confirmed 400K auto-compact tier."
        return None, None, "Unverified model under Claude Code."

    # 3. Codex CLI — 272K fallback only when runtime model_context_window and host_config are absent
    if h == "codex":
        return None, 272_000, "Codex CLI fallback auto-compact tier (272,000 tokens)."

    # 4. Cursor — Standard 200K; Max mode varies by model so stays unknown unless configured
    if h == "cursor":
        if md == "max":
            return None, None, "Cursor Max mode window varies by backend model; configure manually if needed."
        return 200_000, None, "Cursor Standard mode window (200,000 tokens)."

    # 5. Direct API — verified 1M / 200K tiers only; unknown models stay UNKNOWN
    if h == "direct-api" or md == "direct_api":
        if m.startswith(("gemini-2.5", "gemini-2.0", "gemini-3", "gemini-1.5")):
            return 1_000_000, None, "Direct API Gemini 1M window."
        if m.startswith("claude-"):
            if _is_explicit_1m_mode(m, md):
                return 1_000_000, None, "Direct API Claude 1M window."
            return 200_000, None, "Direct API Claude 200K window."
        if m.startswith(("o1", "o3", "o4")):
            return 200_000, None, "Direct API OpenAI reasoning 200K window."
        return None, None, "Unverified Direct API model window."

    # 6. Cline / OpenCode — model-dependent; only verified explicit families or UNKNOWN
    if h in ("cline", "opencode"):
        if m.startswith("claude-"):
            if _is_explicit_1m_mode(m, md):
                return 1_000_000, None, f"{h} Claude 1M window."
            return 200_000, None, f"{h} Claude 200K window."
        if m.startswith(("gemini-2.5", "gemini-3")):
            return 1_000_000, None, f"{h} Gemini 1M window."
        return None, None, f"Unverified model window under {h}."

    return None, None, "Unknown harness/model window."


def resolve_effective_window(
    *,
    harness: str,
    model_name: str = "",
    mode: str = "",
    used_tokens: Optional[int] = None,
    manual_context_limit: Optional[int] = None,
    context_window_tokens: Optional[int] = None,
    auto_compact_tokens: Optional[int] = None,
    user_budget_tokens: Optional[int] = None,
    runtime_context_window: Optional[int] = None,
    host_config_compact_limit: Optional[int] = None,
    measured_base_overhead_tokens: Optional[int] = None,
) -> WindowResolution:
    """Resolve effective working window W = min_known(C, A, B) with strict 5-level provenance (manual > runtime > host_config > preset > unknown)."""
    norm_model = normalize_model_id(model_name)
    notes: List[str] = []

    preset_c, preset_a, preset_note = lookup_preset_window(harness, model_name, mode)

    # S0-4 fix: unify manual call limit AND user-configured `context_window_tokens` at level 1 (`manual`)
    # so configured `context_window_tokens` ALWAYS takes precedence over `runtime_context_window` and triggers LIMIT_CONFLICT when disagreeing!
    effective_manual_c: Optional[int] = None
    manual_c_label = ""
    if manual_context_limit is not None and manual_context_limit > 0:
        effective_manual_c = int(manual_context_limit)
        manual_c_label = "manual_limit"
    elif context_window_tokens is not None and context_window_tokens > 0:
        effective_manual_c = int(context_window_tokens)
        manual_c_label = "context_window_tokens"

    # Resolve C (context_window_tokens): manual > runtime > preset
    c_val: Optional[int] = None
    c_src: str = LimitSource.UNKNOWN.value
    if effective_manual_c is not None:
        c_val = effective_manual_c
        c_src = LimitSource.MANUAL.value
    elif runtime_context_window is not None and runtime_context_window > 0:
        c_val = int(runtime_context_window)
        c_src = LimitSource.RUNTIME.value
    elif preset_c is not None and preset_c > 0:
        c_val = int(preset_c)
        c_src = LimitSource.PRESET.value
        notes.append(preset_note)

    # Resolve A (auto_compact_tokens): manual > host_config > preset
    a_val: Optional[int] = None
    a_src: str = LimitSource.UNKNOWN.value
    if auto_compact_tokens is not None and auto_compact_tokens > 0:
        a_val = int(auto_compact_tokens)
        a_src = LimitSource.MANUAL.value
    elif host_config_compact_limit is not None and host_config_compact_limit > 0:
        a_val = int(host_config_compact_limit)
        a_src = LimitSource.HOST_CONFIG.value
    elif preset_a is not None and preset_a > 0:
        a_val = int(preset_a)
        a_src = LimitSource.PRESET.value
        if preset_note and preset_note not in notes:
            notes.append(preset_note)

    # Resolve B (user_budget_tokens)
    b_val: Optional[int] = (
        int(user_budget_tokens) if (user_budget_tokens is not None and user_budget_tokens > 0) else None
    )
    b_src = LimitSource.MANUAL.value if b_val is not None else LimitSource.UNKNOWN.value

    # S0-4 conflict detection: any manual C (`manual_context_limit` OR configured `context_window_tokens`) disagreeing with runtime
    limit_conflict = False
    conflict_detail = ""
    if (
        effective_manual_c is not None
        and runtime_context_window is not None
        and runtime_context_window > 0
        and effective_manual_c != int(runtime_context_window)
    ):
        limit_conflict = True
        conflict_detail = (
            f"Manual limit ({effective_manual_c:,}) conflicts with runtime window "
            f"({int(runtime_context_window):,})."
        )
        notes.append(conflict_detail)

    # Compute effective working window W = min_known(C, A, B); manual C is never beaten by lower-tier preset fallbacks
    candidates: List[Tuple[int, str, str]] = []
    if effective_manual_c is not None:
        candidates.append((effective_manual_c, LimitSource.MANUAL.value, manual_c_label))
        if auto_compact_tokens is not None and auto_compact_tokens > 0:
            candidates.append((int(auto_compact_tokens), LimitSource.MANUAL.value, "auto_compact_tokens"))
        if b_val is not None:
            candidates.append((b_val, b_src, "user_budget_tokens"))
    else:
        if c_val is not None:
            candidates.append((c_val, c_src, "context_window_tokens"))
        if a_val is not None:
            if not (c_src == LimitSource.RUNTIME.value and a_src == LimitSource.PRESET.value and a_val > (c_val or 0)):
                candidates.append((a_val, a_src, "auto_compact_tokens"))
        if b_val is not None:
            candidates.append((b_val, b_src, "user_budget_tokens"))

    effective_limit: Optional[int] = None
    window_source = LimitSource.UNKNOWN.value
    binding_constraint = "none"
    if candidates:
        rank = {
            LimitSource.MANUAL.value: 0,
            LimitSource.RUNTIME.value: 1,
            LimitSource.HOST_CONFIG.value: 2,
            LimitSource.PRESET.value: 3,
            LimitSource.UNKNOWN.value: 4,
        }
        candidates.sort(key=lambda item: (item[0], rank.get(item[1], 9)))
        effective_limit, window_source, binding_constraint = candidates[0]
    else:
        if preset_note:
            notes.append(preset_note)

    remaining_tokens: Optional[int] = None
    utilization_pct: Optional[float] = None
    dialogue_ratio: Optional[float] = None

    if used_tokens is not None and effective_limit is not None and effective_limit > 0:
        remaining_tokens = int(effective_limit) - int(used_tokens)
        utilization_pct = round((float(used_tokens) / float(effective_limit)) * 100.0, 2)
        if (
            measured_base_overhead_tokens is not None
            and measured_base_overhead_tokens >= 0
            and int(used_tokens) >= int(measured_base_overhead_tokens)
        ):
            dialogue_tokens = int(used_tokens) - int(measured_base_overhead_tokens)
            avail = max(1, int(effective_limit) - int(measured_base_overhead_tokens))
            dialogue_ratio = round((float(dialogue_tokens) / float(avail)) * 100.0, 2)

    return WindowResolution(
        harness=harness,
        model_raw=model_name,
        model_normalized=norm_model,
        mode=mode,
        context_window_tokens=c_val,
        auto_compact_tokens=a_val,
        user_budget_tokens=b_val,
        effective_limit_tokens=effective_limit,
        window_source=window_source,
        binding_constraint=binding_constraint,
        limit_conflict=limit_conflict,
        conflict_detail=conflict_detail,
        used_tokens=used_tokens,
        remaining_tokens=remaining_tokens,
        utilization_pct=utilization_pct,
        dialogue_ratio=dialogue_ratio,
        notes=notes,
    )


def resolve_billing_mode(harness: str, configured_billing_mode: str = "auto") -> Tuple[str, str]:
    """Resolve effective billing mode (subscription | api | unknown) and its provenance."""
    raw = (configured_billing_mode or "auto").strip().lower()
    if raw in (BillingMode.SUBSCRIPTION.value, BillingMode.API.value, BillingMode.UNKNOWN.value):
        return raw, "configured"
    h = (harness or "").strip().lower()
    if h in ("claude", "claude_code"):
        h = "claude-code"
    elif h in ("codex-cli", "codex_cli"):
        h = "codex"
    elif h == "agy":
        h = "antigravity"
    if h in SUBSCRIPTION_DEFAULT_HARNESSES:
        return BillingMode.SUBSCRIPTION.value, "harness_default"
    if h in ("direct-api", "direct_api", "api", "cline", "opencode"):
        return BillingMode.API.value, "harness_default"
    return BillingMode.UNKNOWN.value, "unknown"


def evaluate_api_price_tier(
    *,
    harness: str,
    provider: str = "",
    model_name: str = "",
    billing_mode: str = "auto",
    billable_input_tokens: Optional[int] = None,
    configured_tier_tokens: Optional[int] = None,
) -> BillingTierAssessment:
    """Evaluate P1-1 API long-context price tier guardrails (disabled on subscription plans)."""
    eff_mode, src = resolve_billing_mode(harness, billing_mode)
    if eff_mode != BillingMode.API.value:
        return BillingTierAssessment(
            billing_mode=eff_mode,
            billing_source=src,
            price_tier_enabled=False,
            billable_input_tokens=billable_input_tokens,
            status="off",
            note="API price-tier surcharge guard disabled (subscription or non-API billing mode).",
        )

    tier_tokens: Optional[int] = (
        int(configured_tier_tokens) if (configured_tier_tokens is not None and configured_tier_tokens > 0) else None
    )
    if tier_tokens is None:
        m = normalize_model_id(model_name)
        p = (provider or "").strip().lower()
        if p == "anthropic" or m.startswith("claude-"):
            tier_tokens = 200_000
        elif p == "google" or m.startswith("gemini-"):
            tier_tokens = 200_000
        elif p == "openai" or m.startswith(("gpt-5", "gpt-6", "codex")):
            tier_tokens = 272_000

    if tier_tokens is None or billable_input_tokens is None:
        return BillingTierAssessment(
            billing_mode=eff_mode,
            billing_source=src,
            price_tier_enabled=True,
            tier_threshold_tokens=tier_tokens,
            billable_input_tokens=billable_input_tokens,
            status="unknown",
            note="Insufficient model tier rule or input token count to evaluate API price tier.",
        )

    q = int(billable_input_tokens)
    if q > tier_tokens:
        return BillingTierAssessment(
            billing_mode=eff_mode,
            billing_source=src,
            price_tier_enabled=True,
            tier_threshold_tokens=tier_tokens,
            billable_input_tokens=q,
            status="crossed",
            reason_code="PRICE_TIER_CROSSED",
            note=f"API input ({q:,}) crossed long-context price tier ({tier_tokens:,}).",
        )
    if q >= int(tier_tokens * 0.90):
        return BillingTierAssessment(
            billing_mode=eff_mode,
            billing_source=src,
            price_tier_enabled=True,
            tier_threshold_tokens=tier_tokens,
            billable_input_tokens=q,
            status="near",
            reason_code="PRICE_TIER_NEAR",
            note=f"API input ({q:,}) reached >=90% of long-context price tier ({tier_tokens:,}).",
        )
    return BillingTierAssessment(
        billing_mode=eff_mode,
        billing_source=src,
        price_tier_enabled=True,
        tier_threshold_tokens=tier_tokens,
        billable_input_tokens=q,
        status="ok",
        note=f"API input ({q:,}) is below long-context price tier ({tier_tokens:,}).",
    )

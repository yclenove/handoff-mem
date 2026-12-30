"""Honest Prompt Cache telemetry engine for handoff-mem v0.3.1.

Separates:
1. `last_request`: factual HIT / MISS / UNKNOWN from observed usage tokens;
2. `forecast`: WARM / LIKELY_WARM / LIKELY_COLD / COLD / UNKNOWN / OFF;
3. `expires_at`: exact server-authoritative expiry ONLY when explicitly provided.

Strict guarantees:
- `idle_sec` anchors ONLY to `t_now - last_completed_model_response` (never USER_INPUT, dir mtime, hooks, or images).
- Hard `WARM` / `COLD` and exact countdown `remaining_sec` are emitted ONLY when `cache_expires_at` is provided;
  reference-TTL estimates emit at most `LIKELY_WARM` / `LIKELY_COLD` with `remaining_sec = None` (zero fake countdowns).
- Global/workspace default `cache_ttl_sec` never overrides implicit-cache hosts (Antigravity/OpenAI/Gemini/proxy);
  only explicit call_arg, session override, or targeted harness/model rule can override implicit cache UNKNOWN.
- Distinguishes `inclusive` (OpenAI/Gemini) vs `disjoint` (Anthropic/Antigravity) semantics and emits
  `TOKEN_SEMANTICS_CONFLICT` if `cache_read > normalized_input` without clamping.
- `cache_read == 0` means `MISS`, never `OFF`.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from handoff_mem.models import CacheForecast

INCLUSIVE_PROVIDERS = frozenset({"openai", "codex", "google", "gemini"})
DISJOINT_PROVIDERS = frozenset({"anthropic", "claude-code", "claude", "antigravity"})


@dataclass
class CacheLastRequest:
    """Factual cache read observation from the last completed model call."""

    status: str = "UNKNOWN"  # HIT | MISS | UNKNOWN
    read_tokens: Optional[int] = None
    write_tokens: Optional[int] = None
    input_tokens: Optional[int] = None
    normalized_input_tokens: Optional[int] = None
    read_ratio: Optional[float] = None
    token_semantics: str = "unknown"
    semantics_conflict: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class CacheEvidence:
    """Full honest cache evidence bundle."""

    last_request: CacheLastRequest
    forecast: str = CacheForecast.UNKNOWN.value
    legacy_state: str = "unknown"  # warm | cold | unknown | disabled
    idle_sec: Optional[float] = None
    ttl_sec: Optional[int] = None
    ttl_policy: str = ""
    remaining_sec: Optional[float] = None
    expires_at: Optional[float] = None
    basis: str = "insufficient_evidence"
    reason_codes: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "last_request": self.last_request.to_dict(),
            "forecast": self.forecast,
            "legacy_state": self.legacy_state,
            "idle_sec": self.idle_sec,
            "ttl_sec": self.ttl_sec,
            "ttl_policy": self.ttl_policy,
            "remaining_sec": self.remaining_sec,
            "expires_at": self.expires_at,
            "basis": self.basis,
            "reason_codes": list(self.reason_codes),
            "notes": list(self.notes),
        }


def resolve_token_semantics(provider: str, harness: str, explicit: str = "") -> str:
    """Resolve whether `input_tokens` includes cache_read (`inclusive`) or excludes it (`disjoint`)."""
    exp = (explicit or "").strip().lower()
    if exp in ("inclusive", "disjoint"):
        return exp
    p = (provider or "").strip().lower()
    if p in INCLUSIVE_PROVIDERS:
        return "inclusive"
    if p in DISJOINT_PROVIDERS:
        return "disjoint"
    h = (harness or "").strip().lower()
    if h in ("codex", "codex-cli", "codex_cli"):
        return "inclusive"
    if h in ("claude-code", "claude", "antigravity"):
        return "disjoint"
    return "unknown"


def _parse_ttl_policy_sec(policy_str: str) -> Optional[int]:
    low = (policy_str or "").strip().lower()
    if not low:
        return None
    if low in ("off", "disabled", "none", "0", "0s"):
        return 0
    if low in ("5m", "300s", "300", "ephemeral"):
        return 300
    if low in ("1h", "60m", "3600s", "3600", "extended"):
        return 3_600
    if low.endswith("m") and low[:-1].isdigit():
        return int(low[:-1]) * 60
    if low.endswith("h") and low[:-1].isdigit():
        return int(low[:-1]) * 3_600
    if low.endswith("s") and low[:-1].isdigit():
        return int(low[:-1])
    return None


def _ttl_source_can_override_implicit(ttl_source: str) -> bool:
    """Return True only when TTL came from an explicit call_arg, session override, or targeted rule."""
    src = (ttl_source or "").strip().lower()
    if not src:
        return True  # Direct programmatic call with explicit cache_ttl_sec / cache_ttl_policy
    if src == "call_arg":
        return True
    if ":rule[" in src or ":session[" in src:
        return True
    return False


def evaluate_cache_evidence(
    *,
    harness: str,
    provider: str = "",
    token_semantics: str = "",
    last_input_tokens: Optional[int] = None,
    last_cache_read_tokens: Optional[int] = None,
    last_cache_write_tokens: Optional[int] = None,
    idle_sec: Optional[float] = None,
    last_model_response_epoch: Optional[float] = None,
    now_epoch: Optional[float] = None,
    cache_expires_at: Optional[float] = None,
    cache_ttl_sec: Optional[int] = None,
    cache_ttl_policy: str = "",
    cache_ttl_source: str = "",
    role_protect_warm_cache: bool = True,
    role_cache_ttl_sec: int = 300,
    prompt_cache_hit_ratio: Optional[float] = None,
) -> CacheEvidence:
    """Compute factual cache observation and honest temperature forecast without fabricating warmth or countdowns."""
    notes: List[str] = []
    reason_codes: List[str] = []

    sem = resolve_token_semantics(provider, harness, token_semantics)
    semantics_conflict = False
    normalized_input: Optional[int] = None
    read_ratio: Optional[float] = None
    req_status = "UNKNOWN"

    if last_cache_read_tokens is not None or last_input_tokens is not None or last_cache_write_tokens is not None:
        inp = int(last_input_tokens) if last_input_tokens is not None else 0
        cread = int(last_cache_read_tokens) if last_cache_read_tokens is not None else 0
        cwrite = int(last_cache_write_tokens) if last_cache_write_tokens is not None else 0

        if sem == "inclusive":
            normalized_input = inp
            if cread > normalized_input:
                semantics_conflict = True
                reason_codes.append("TOKEN_SEMANTICS_CONFLICT")
                notes.append(
                    f"cache_read_tokens ({cread:,}) exceeds inclusive input_tokens ({normalized_input:,}); "
                    "refusing to clamp or fabricate ratio."
                )
        elif sem == "disjoint":
            normalized_input = inp + cread + cwrite
        else:
            normalized_input = inp + cread + cwrite if (cread > inp and inp > 0) else max(inp, cread)

        if last_cache_read_tokens is not None:
            req_status = "HIT" if cread > 0 else "MISS"
            if cread == 0:
                notes.append("Last request had 0 cache read tokens (MISS; does not mean caching is disabled).")

        if (
            not semantics_conflict
            and last_cache_read_tokens is not None
            and normalized_input is not None
            and normalized_input > 0
        ):
            if cread > normalized_input:
                semantics_conflict = True
                reason_codes.append("TOKEN_SEMANTICS_CONFLICT")
                notes.append(
                    f"cache_read_tokens ({cread:,}) exceeds normalized_input ({normalized_input:,})."
                )
            else:
                read_ratio = round(float(cread) / float(normalized_input), 4)
    elif prompt_cache_hit_ratio is not None:
        read_ratio = round(float(prompt_cache_hit_ratio), 4)
        req_status = "HIT" if prompt_cache_hit_ratio > 0 else "MISS"

    last_req = CacheLastRequest(
        status=req_status,
        read_tokens=int(last_cache_read_tokens) if last_cache_read_tokens is not None else None,
        write_tokens=int(last_cache_write_tokens) if last_cache_write_tokens is not None else None,
        input_tokens=int(last_input_tokens) if last_input_tokens is not None else None,
        normalized_input_tokens=normalized_input,
        read_ratio=read_ratio,
        token_semantics=sem,
        semantics_conflict=semantics_conflict,
    )

    eff_idle: Optional[float] = None
    if last_model_response_epoch is not None and now_epoch is not None:
        eff_idle = round(max(0.0, float(now_epoch) - float(last_model_response_epoch)), 1)
    elif idle_sec is not None:
        eff_idle = round(max(0.0, float(idle_sec)), 1)

    policy_ttl = _parse_ttl_policy_sec(cache_ttl_policy)
    if (
        (cache_ttl_sec is not None and int(cache_ttl_sec) <= 0)
        or policy_ttl == 0
        or (not role_protect_warm_cache and cache_ttl_sec is None and policy_ttl is None and role_cache_ttl_sec <= 0)
    ):
        return CacheEvidence(
            last_request=last_req,
            forecast=CacheForecast.OFF.value,
            legacy_state="disabled",
            idle_sec=eff_idle,
            ttl_sec=0,
            ttl_policy=cache_ttl_policy or "off",
            remaining_sec=0.0,
            expires_at=None,
            basis="explicit_off",
            reason_codes=reason_codes,
            notes=notes,
        )

    # 1. Exact server-provided expires_at -> ONLY case permitted to emit hard WARM / COLD & exact countdown
    if cache_expires_at is not None and now_epoch is not None:
        rem = float(cache_expires_at) - float(now_epoch)
        if rem > 0:
            return CacheEvidence(
                last_request=last_req,
                forecast=CacheForecast.WARM.value,
                legacy_state="warm",
                idle_sec=eff_idle,
                ttl_sec=cache_ttl_sec or policy_ttl,
                ttl_policy=cache_ttl_policy or "server_expires_at",
                remaining_sec=round(rem, 1),
                expires_at=float(cache_expires_at),
                basis="server_expires_at",
                reason_codes=reason_codes,
                notes=notes,
            )
        return CacheEvidence(
            last_request=last_req,
            forecast=CacheForecast.COLD.value,
            legacy_state="cold",
            idle_sec=eff_idle,
            ttl_sec=cache_ttl_sec or policy_ttl,
            ttl_policy=cache_ttl_policy or "server_expires_at",
            remaining_sec=0.0,
            expires_at=float(cache_expires_at),
            basis="server_expires_at",
            reason_codes=reason_codes,
            notes=notes,
        )

    # 2. Missing idle_sec -> honest UNKNOWN
    if eff_idle is None:
        notes.append("No verified last model response timestamp; cache temperature is UNKNOWN.")
        return CacheEvidence(
            last_request=last_req,
            forecast=CacheForecast.UNKNOWN.value,
            legacy_state="unknown",
            idle_sec=None,
            ttl_sec=cache_ttl_sec or policy_ttl,
            ttl_policy=cache_ttl_policy,
            remaining_sec=None,
            expires_at=None,
            basis="missing_response_timestamp",
            reason_codes=reason_codes,
            notes=notes,
        )

    # 3. Determine whether a reference TTL window is legitimately applicable
    p_low = (provider or "").strip().lower()
    h_low = (harness or "").strip().lower()
    is_proxy = p_low == "proxy" or "proxy" in p_low
    is_anthropic = (p_low == "anthropic" or h_low in ("claude-code", "claude")) and not is_proxy
    is_implicit = (
        is_proxy
        or p_low in ("openai", "google", "gemini", "antigravity")
        or h_low in ("codex", "codex-cli", "antigravity")
    )

    can_override_implicit = _ttl_source_can_override_implicit(cache_ttl_source)
    ref_ttl: Optional[int] = None
    basis = "insufficient_evidence"
    eff_policy = cache_ttl_policy

    if policy_ttl is not None and policy_ttl > 0 and (not is_implicit or can_override_implicit):
        ref_ttl = policy_ttl
        basis = "configured_ttl_policy"
    elif cache_ttl_sec is not None and int(cache_ttl_sec) > 0 and (not is_implicit or can_override_implicit):
        ref_ttl = int(cache_ttl_sec)
        basis = "explicit_ttl_sec"
    elif is_anthropic:
        ref_ttl = 300
        eff_policy = eff_policy or "5m"
        basis = "anthropic_reference_window"
    elif is_implicit:
        notes.append(
            "Provider/host uses implicit or opaque cache eviction; temperature forecast reported as UNKNOWN."
        )
        return CacheEvidence(
            last_request=last_req,
            forecast=CacheForecast.UNKNOWN.value,
            legacy_state="unknown",
            idle_sec=eff_idle,
            ttl_sec=None,
            ttl_policy="implicit",
            remaining_sec=None,
            expires_at=None,
            basis="implicit_cache_unknown",
            reason_codes=reason_codes,
            notes=notes,
        )
    else:
        return CacheEvidence(
            last_request=last_req,
            forecast=CacheForecast.UNKNOWN.value,
            legacy_state="unknown",
            idle_sec=eff_idle,
            ttl_sec=None,
            ttl_policy=eff_policy,
            remaining_sec=None,
            expires_at=None,
            basis="unknown_provider_ttl",
            reason_codes=reason_codes,
            notes=notes,
        )

    # 4. Reference-TTL heuristic ONLY: emit LIKELY_WARM / LIKELY_COLD with remaining_sec=None (zero fake countdowns!)
    if eff_idle < ref_ttl:
        forecast = CacheForecast.LIKELY_WARM.value
        legacy = "warm"
    else:
        forecast = CacheForecast.LIKELY_COLD.value
        legacy = "cold"

    return CacheEvidence(
        last_request=last_req,
        forecast=forecast,
        legacy_state=legacy,
        idle_sec=eff_idle,
        ttl_sec=ref_ttl,
        ttl_policy=eff_policy or f"{ref_ttl}s",
        remaining_sec=None,
        expires_at=None,
        basis=basis,
        reason_codes=reason_codes,
        notes=notes,
    )

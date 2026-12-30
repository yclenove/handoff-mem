"""Pure-stdlib binary-stream stdio JSON-RPC 2.0 MCP Server exposing strictly 6 orthogonal tools (v0.3.1)."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path
from typing import Any, BinaryIO, Dict, List, Optional, Sequence, Tuple, Union

from handoff_mem import __version__
from handoff_mem.adapters.antigravity import (
    create_pinned_handoff_conversation,
    scan_antigravity_session,
)
from handoff_mem.adapters.claude_code import scan_claude_session
from handoff_mem.adapters.codex_cli import scan_codex_session
from handoff_mem.cold_db import VALID_KINDS, ColdDB
from handoff_mem.config import resolve_effective_policy
from handoff_mem.handoff import HandoffGateError, HandoffInput, publish_handoff
from handoff_mem.models import SessionMetrics
from handoff_mem.receipts import search_receipts
from handoff_mem.runtime import build_spawn_command, evaluate_runtime_session

SUPPORTED_PROTOCOL_VERSIONS: Tuple[str, ...] = ("2024-11-05",)
PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[-1]
MAX_FRAME_BYTES = 4 * 1024 * 1024  # 4 MiB hard cap per incoming JSON-RPC frame
SERVER_NAME = "handoff-mem"
SERVER_VERSION = __version__

_SESSION_INT_FIELDS = {
    "effective_turns",
    "context_tokens",
    "context_limit",
    "context_window_tokens",
    "auto_compact_tokens",
    "user_budget_tokens",
    "runtime_context_window",
    "host_config_compact_limit",
    "manual_context_limit",
    "next_step_delta_tokens",
    "measured_base_overhead_tokens",
    "quality_soft_limit_tokens",
    "quality_hard_limit_tokens",
    "api_price_tier_tokens",
    "media_count",
    "drift_count",
    "compact_count",
    "checkpoint_count",
    "full_compact_count",
    "micro_compact_count",
    "unverified_compacts",
    "context_epoch",
    "cache_ttl_sec",
    "state_age_sec",
    "last_input_tokens",
    "last_cache_read_tokens",
    "last_cache_write_tokens",
    "repeated_edit_or_cmd_count",
    "recent_correction_count",
}
_SESSION_FLOAT_FIELDS = {
    "context_pct",
    "projected_pct_3",
    "b10_mib",
    "media_equiv",
    "w5_mib",
    "idle_sec",
    "prompt_cache_hit_ratio",
    "cache_expires_at",
    "last_model_response_epoch",
    "telemetry_as_of",
    "yellow_pct",
    "red_pct",
    "critical_pct",
    "hysteresis_pct",
    "response_bloat_ratio",
}
_SESSION_BOOL_FIELDS = {
    "freeze",
    "depends_on_dynamic_state",
    "authority_changed",
    "unverified_cross_day_state",
    "critical_fact_conflict",
    "confirmed_version_pollution",
    "revalidation_failed",
    "stale_history_not_isolatable",
    "confirmed_drift_after_recheck",
    "file_ref_verified",
    "media_preprocessed",
    "lossless_trim_possible",
    "is_pure_text",
    "facts_externalized",
    "params_externalized",
    "checkpoint_ready",
    "unconfirmed_external_ops",
    "has_remaining_work",
    "next_step_exceeds_capacity",
    "review_contaminated",
    "review_sealed",
    "required_signals_unknown",
    "compact_verified",
    "compaction_pending",
    "notifications_enabled",
    "first_compact_advisory",
    "has_telemetry",
}


class UnknownToolError(Exception):
    """Raised when tools/call names a tool not in the 6-tool contract (-32601)."""


class InvalidParamsError(Exception):
    """Raised when required tool parameters are missing or have invalid types (-32602)."""


# Strictly 6 orthogonal tools — never bloat the tool schema budget.
TOOLS_SPEC: List[Dict[str, Any]] = [
    {
        "name": "session_status",
        "description": (
            "Evaluate session health via the unified v0.3.1 engine (Effective Window x Capacity with 5% hysteresis "
            "x Freeze Zone x Media Evidence x Honest Cache x 7-class Compaction x First-Compact Advisory x Zero-LLM Drift). "
            "Returns zone (GREEN/YELLOW/RED/BLOCKED/UNKNOWN), action (KEEP/TRIM/RESTORE/COMPACT/HANDOFF), "
            "resolved_policy, window_source, remaining_tokens, tokens_to_red, cache_evidence, compaction, drift, "
            "notification_state, reason_codes, and a 1-line status bar. Returns UNKNOWN when called without telemetry."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "role": {
                    "type": "string",
                    "description": "Role profile override: auto | orchestrator | coding | visual | writing | ops | critic | unresolved",
                },
                "harness": {
                    "type": "string",
                    "description": "Harness preset: antigravity | claude-code | codex | cursor | cline | opencode",
                },
                "model_name": {"type": "string", "description": "Model identifier (e.g. gemini-4-neon-xhigh, claude-sonnet-4-5)"},
                "mode": {"type": "string", "description": "Optional host mode (e.g. standard, max, 1m, 200k, direct_api)"},
                "provider": {"type": "string", "description": "Provider hint: anthropic | openai | google | antigravity | proxy"},
                "session_id": {"type": "string", "description": "Stable session ID for session-level policy and notification state"},
                "scope": {"type": "string", "description": "Optional cold-memory scope binding for this session"},
                "billing_mode": {"type": "string", "enum": ["auto", "subscription", "api", "unknown"]},
                "preset": {"type": "string", "enum": ["strict", "balanced", "relaxed", "silent"]},
                "first_compact_advisory": {
                    "type": "boolean",
                    "description": "Override whether Compact 0 approaching red_pct emits a gentle advisory instead of RED",
                },
                "notification_locale": {
                    "type": "string",
                    "enum": ["auto", "zh", "en"],
                    "description": "Override plain-spoken notification language: auto | zh | en",
                },
                "scan_path": {"type": "string", "description": "Optional local session directory or JSONL transcript path to scan"},
                "effective_turns": {"type": "integer"},
                "context_pct": {"type": "number"},
                "context_tokens": {"type": "integer"},
                "context_limit": {"type": "integer"},
                "context_window_tokens": {"type": "integer"},
                "auto_compact_tokens": {"type": "integer"},
                "user_budget_tokens": {"type": "integer"},
                "runtime_context_window": {"type": "integer"},
                "next_step_delta_tokens": {"type": "integer"},
                "measured_base_overhead_tokens": {"type": "integer"},
                "projected_pct_3": {"type": "number"},
                "b10_mib": {"type": "number"},
                "media_count": {"type": "integer"},
                "media_equiv": {"type": "number"},
                "w5_mib": {"type": "number"},
                "media_evidence_level": {"type": "string", "enum": ["measured", "estimated", "potential"]},
                "drift_count": {"type": "integer"},
                "compact_count": {"type": "integer"},
                "checkpoint_count": {"type": "integer"},
                "full_compact_count": {"type": "integer"},
                "micro_compact_count": {"type": "integer"},
                "unverified_compacts": {"type": "integer"},
                "compact_verified": {"type": "boolean"},
                "compaction_pending": {"type": "boolean"},
                "freeze": {"type": "boolean"},
                "freeze_reason": {"type": "string"},
                "idle_sec": {"type": "number"},
                "cache_ttl_sec": {"type": "integer"},
                "cache_ttl_policy": {"type": "string"},
                "cache_expires_at": {"type": "number"},
                "token_semantics": {"type": "string", "enum": ["inclusive", "disjoint", "unknown"]},
                "last_input_tokens": {"type": "integer"},
                "last_cache_read_tokens": {"type": "integer"},
                "last_cache_write_tokens": {"type": "integer"},
                "last_model_response_epoch": {"type": "number"},
                "telemetry_as_of": {"type": "number"},
                "prompt_cache_hit_ratio": {"type": "number"},
                "api_price_tier_tokens": {"type": "integer"},
                "quality_soft_limit_tokens": {"type": "integer"},
                "quality_hard_limit_tokens": {"type": "integer"},
                "depends_on_dynamic_state": {"type": "boolean"},
                "state_age_sec": {"type": "integer"},
                "authority_changed": {"type": "boolean"},
                "critical_fact_conflict": {"type": "boolean"},
                "confirmed_version_pollution": {"type": "boolean"},
                "file_ref_verified": {"type": "boolean"},
                "lossless_trim_possible": {"type": "boolean"},
                "facts_externalized": {"type": "boolean"},
                "params_externalized": {"type": "boolean"},
                "checkpoint_ready": {"type": "boolean"},
                "unconfirmed_external_ops": {"type": "boolean"},
                "next_step_exceeds_capacity": {"type": "boolean"},
                "review_contaminated": {"type": "boolean"},
                "review_sealed": {"type": "boolean"},
                "repeated_edit_or_cmd_count": {"type": "integer"},
                "dead_end_hits": {"type": "array", "items": {"type": "object"}},
                "recent_correction_count": {"type": "integer"},
                "response_bloat_ratio": {"type": "number"},
                "required_signals_unknown": {"type": "boolean"},
            },
        },
    },
    {
        "name": "memory_search",
        "description": (
            "L1 progressive-disclosure search over the state-machine SQLite cold vault. "
            "Hard-filters active, non-expired, non-superseded records by default with CJK-safe hybrid retrieval. "
            "Use memory_detail to expand specific IDs."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "default": ""},
                "scope": {"type": "string"},
                "kinds": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": ["decision", "dead_end", "preference", "fact", "handoff"],
                    },
                },
                "topic_key": {"type": "string"},
                "include_history": {"type": "boolean", "default": False},
                "limit": {"type": "integer", "default": 10},
            },
        },
    },
    {
        "name": "memory_detail",
        "description": (
            "L2 detail expansion for one or more cold vault item IDs, including full body, "
            "verbatim receipt references, [DEAD_END / 禁区] markers, and optional version lineage."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "ids": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "List of ledger item IDs to fetch in full.",
                },
                "id": {"type": "integer", "description": "Single ledger item ID (shorthand)."},
                "include_lineage": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "memory_record",
        "description": (
            "Atomically record a decision, dead_end, preference, fact, or handoff into the cold vault. "
            "Pass supersedes_id to atomically mark an older decision as superseded in the same transaction."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["kind", "title", "body"],
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": ["decision", "dead_end", "preference", "fact", "handoff"],
                },
                "title": {"type": "string"},
                "body": {"type": "string"},
                "scope": {"type": "string", "default": "default"},
                "topic_key": {"type": "string", "default": ""},
                "importance": {"type": "integer", "minimum": 1, "maximum": 5, "default": 3},
                "half_life_days": {"type": "number"},
                "ttl_sec": {"type": "integer"},
                "supersedes_id": {"type": "integer"},
                "receipt_refs": {"type": "array", "items": {"type": "string"}},
                "approved_by": {"type": "string", "default": ""},
            },
        },
    },
    {
        "name": "receipt_search",
        "description": (
            "Zero-LLM verbatim search across Antigravity, Claude Code, Codex CLI, and generic JSONL transcripts. "
            "Filters injected noise by default and returns @receipt:<harness>:<session>:L<line> citations "
            "with binary-search budget truncation."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["query", "paths"],
            "properties": {
                "query": {"type": "string"},
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "File or directory paths containing JSONL transcripts.",
                },
                "harness": {"type": "string"},
                "kinds": {
                    "type": "array",
                    "items": {"type": "string"},
                    "default": ["conversation"],
                },
                "limit": {"type": "integer", "default": 10},
                "max_chars": {"type": "integer", "default": 8000},
            },
        },
    },
    {
        "name": "handoff_create",
        "description": (
            "Render, validate against G1-G5 integrity gates (<=150 lines, decisions, locators, "
            "unique next step, zero secrets), atomically publish a hot handoff snapshot + cold DB entry, "
            "and return the 10s preference confirmation card, single-line pointer seed, and ready-to-run "
            "`handoff-mem spawn` command. Note: Gate G3 requires at least one of live_facts, completed, in_progress, or blockers."
        ),
        "inputSchema": {
            "type": "object",
            "required": [
                "scope",
                "task_id",
                "role",
                "source_session",
                "goal",
                "next_step",
                "locked_decisions",
                "file_locators",
            ],
            "properties": {
                "scope": {"type": "string", "description": "Safe identifier matching ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"},
                "task_id": {"type": "string", "description": "Safe identifier matching ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"},
                "role": {"type": "string"},
                "source_session": {"type": "string"},
                "goal": {"type": "string"},
                "next_step": {"type": "string"},
                "owner": {"type": "string", "default": "agent"},
                "revision": {"type": "integer", "description": "Optional revision; auto-increments from cold DB if omitted."},
                "workspace": {"type": "string", "default": ""},
                "authority_ref": {"type": "string", "default": "SPEC.md"},
                "harness": {"type": "string", "default": "antigravity"},
                "live_facts": {"type": "array", "items": {"type": "string"}},
                "locked_decisions": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["decision"],
                        "properties": {
                            "id": {"type": "string"},
                            "decision": {"type": "string"},
                            "approved_by": {"type": "string"},
                            "source_ref": {"type": "string"},
                        },
                    },
                },
                "rejected_options": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"},
                            "option": {"type": "string"},
                            "reason": {"type": "string"},
                            "reopen_condition": {"type": "string"},
                        },
                    },
                },
                "prohibitions": {"type": "array", "items": {"type": "string"}},
                "completed": {"type": "array", "items": {"type": "string"}},
                "in_progress": {"type": "array", "items": {"type": "string"}},
                "blockers": {"type": "array", "items": {"type": "string"}},
                "file_locators": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["path"],
                        "properties": {
                            "path": {"type": "string"},
                            "symbol": {"type": "string"},
                            "version": {"type": "string"},
                            "purpose": {"type": "string"},
                        },
                    },
                },
                "external_ops": {"type": "array", "items": {"type": "object"}},
                "preferences": {"type": "array", "items": {"type": "object"}},
                "style_anchors": {"type": "array", "items": {"type": "string"}},
                "receipt_refs": {"type": "array", "items": {"type": "string"}},
                "schema_version": {"type": "string", "enum": ["handoff-v2", "handoff-v1"], "default": "handoff-v2"},
                "lang": {"type": "string", "enum": ["auto", "zh", "en"], "default": "auto"},
                "user_intent": {"type": "string"},
                "acceptance_criteria": {"type": "array", "items": {"type": "string"}},
                "browser_state": {
                    "type": "object",
                    "properties": {
                        "active_url": {"type": "string"},
                        "profile_auth_state": {"type": "string"},
                        "ui_step_and_side_effects": {"type": "string"},
                        "key_finding": {"type": "string"},
                    },
                },
                "correction_traces": {"type": "array", "items": {"type": "object"}},
                "no_corrections_recorded": {"type": "boolean", "default": False},
                "artifact_trail": {"type": "array", "items": {"type": "object"}},
                "scan_path": {"type": "string"},
                "persist_decisions": {"type": "boolean", "default": False},
                "dry_run": {"type": "boolean", "default": False},
                "spawn": {
                    "type": "boolean",
                    "default": False,
                    "description": "When true with harness='antigravity' and dry_run=false, spawn a takeover conversation.",
                },
                "spawn_title": {"type": "string"},
                "spawn_model": {"type": "string"},
                "pin_mode": {"type": "string", "enum": ["auto", "always", "never"]},
                "source_retire": {"type": "string", "enum": ["mark", "archive", "unpin-only", "none"]},
            },
        },
    },
]


def _require_fields(args: Dict[str, Any], required: Tuple[str, ...]) -> None:
    missing = [k for k in required if k not in args or args[k] is None]
    if missing:
        raise InvalidParamsError(f"Missing required parameter(s): {', '.join(missing)}")


def _parse_strict_int(value: Any, field_name: str) -> int:
    """Reject booleans and non-integers strictly so True/False never slip in as 1/0."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidParamsError(
            f"Invalid integer for '{field_name}': expected integer, got {type(value).__name__}"
        )
    return value


def _parse_strict_float(value: Any, field_name: str) -> float:
    """Reject booleans, non-numbers, and non-finite NaN/Infinity values."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidParamsError(
            f"Invalid number for '{field_name}': expected number, got {type(value).__name__}"
        )
    fval = float(value)
    if not math.isfinite(fval):
        raise InvalidParamsError(f"Invalid number for '{field_name}': NaN/Infinity not allowed")
    return fval


def _parse_strict_bool(value: Any, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise InvalidParamsError(
            f"Invalid boolean for '{field_name}': expected boolean, got {type(value).__name__}"
        )
    return value


def _parse_optional_list(args: Dict[str, Any], field_name: str) -> List[Any]:
    val = args.get(field_name)
    if val is None:
        return []
    if not isinstance(val, list):
        raise InvalidParamsError(
            f"Invalid array for '{field_name}': expected array, got {type(val).__name__}"
        )
    return list(val)


def _read_exact(stream: BinaryIO, byte_length: int) -> bytes:
    """Read exactly byte_length bytes from a binary stream (handles short reads safely)."""
    chunks: List[bytes] = []
    remaining = byte_length
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def maybe_spawn_antigravity_window(
    *,
    harness: str,
    dry_run: bool,
    task_id: str,
    revision: int,
    pointer_seed: str,
    workspace: str = "",
    spawn_title: Optional[str] = None,
    spawn_model: Optional[str] = None,
    pin_mode: Optional[str] = None,
    source_retire: Optional[str] = None,
    source_conversation_id: Optional[str] = None,
    project_id: Optional[str] = None,
    tags: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Attempt native Antigravity product.v1.ConversationService takeover with pin inheritance & source retire."""
    if dry_run:
        return {
            "spawn_status": "skipped (dry_run=true)",
            "pointer_seed": pointer_seed,
        }
    if (harness or "").strip().lower() != "antigravity":
        return {
            "spawn_status": f"skipped (native auto-spawn targets antigravity; harness={harness})",
            "pointer_seed": pointer_seed,
        }
    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if not addr or not token:
        return {
            "spawn_status": "skipped (Antigravity local server env not detected)",
            "pointer_seed": pointer_seed,
        }

    eff_pin = pin_mode
    eff_retire = source_retire
    if eff_pin is None or eff_retire is None:
        try:
            pol = resolve_effective_policy(workspace=workspace or None, harness="antigravity")
            if eff_pin is None:
                eff_pin = pol.spawn_pin_mode
            if eff_retire is None:
                eff_retire = pol.spawn_source_retire
        except Exception:
            eff_pin = eff_pin or "auto"
            eff_retire = eff_retire or "mark"

    title = spawn_title or f"Handoff: {task_id} (rev {revision})"
    workspace_uri = Path(workspace).resolve().as_uri() if workspace else None
    return create_pinned_handoff_conversation(
        title=title,
        seed_prompt=pointer_seed,
        workspace_uri=workspace_uri,
        project_id=project_id,
        model=spawn_model,
        tags=tags,
        pin_mode=eff_pin,
        source_retire=eff_retire,
        source_conversation_id=source_conversation_id,
    )


class HandoffMemMCPServer:
    """Zero-dependency JSON-RPC 2.0 MCP server for handoff-mem."""

    def __init__(
        self,
        *,
        db_path: Union[str, Path],
        hot_dir: Union[str, Path],
        workspace: Optional[Union[str, Path]] = None,
        home_dir: Optional[Union[str, Path]] = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.hot_dir = Path(hot_dir)
        if workspace is not None:
            self.workspace = Path(workspace).expanduser().resolve()
        elif self.hot_dir.parent.name == ".handoff-mem":
            self.workspace = self.hot_dir.parent.parent.resolve()
        else:
            self.workspace = Path.cwd().resolve()
        self.home_dir = Path(home_dir).expanduser() if home_dir is not None else None
        self.db = ColdDB(self.db_path)
        self.initialized = False

    def close(self) -> None:
        self.db.close()

    def _call_tool(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if name == "session_status":
            valid_fields = set(SessionMetrics.__dataclass_fields__.keys())
            metric_overrides: Dict[str, Any] = {}
            call_overrides: Dict[str, Any] = {}

            for k, v in args.items():
                if v is None:
                    continue
                if k == "preset":
                    call_overrides["preset"] = str(v)
                    continue
                if k == "scope":
                    call_overrides["scope"] = str(v)
                    continue
                if k == "first_compact_advisory":
                    call_overrides["first_compact_advisory"] = _parse_strict_bool(v, k)
                    continue
                if k == "notification_locale":
                    if not isinstance(v, str) or v.strip().lower() not in ("auto", "zh", "en"):
                        raise InvalidParamsError(
                            f"Invalid notification_locale {v!r}: expected 'auto', 'zh', or 'en'"
                        )
                    call_overrides["notification_locale"] = v.strip().lower()
                    continue
                if k == "scan_path":
                    continue
                if k not in valid_fields:
                    continue
                if k in _SESSION_INT_FIELDS:
                    parsed_v: Any = _parse_strict_int(v, k)
                elif k in _SESSION_FLOAT_FIELDS:
                    parsed_v = _parse_strict_float(v, k)
                elif k in _SESSION_BOOL_FIELDS:
                    parsed_v = _parse_strict_bool(v, k)
                elif k == "dead_end_hits":
                    if not isinstance(v, list):
                        raise InvalidParamsError(
                            f"Invalid array for 'dead_end_hits': expected array, got {type(v).__name__}"
                        )
                    parsed_v = list(v)
                else:
                    parsed_v = v

                if k == "role":
                    call_overrides["role"] = str(parsed_v)
                elif k == "billing_mode":
                    call_overrides["billing_mode"] = str(parsed_v)
                elif k in ("yellow_pct", "red_pct", "critical_pct", "hysteresis_pct"):
                    call_overrides[k] = parsed_v
                else:
                    metric_overrides[k] = parsed_v

            scan = None
            scan_path_arg = args.get("scan_path")
            if isinstance(scan_path_arg, str) and scan_path_arg.strip():
                h_hint = str(args.get("harness") or "antigravity").strip().lower()
                if h_hint in ("claude-code", "claude"):
                    scan = scan_claude_session(scan_path_arg)
                elif h_hint in ("codex", "codex-cli"):
                    scan = scan_codex_session(scan_path_arg)
                else:
                    scan = scan_antigravity_session(scan_path_arg)

            try:
                decision, _, _ = evaluate_runtime_session(
                    scan=scan,
                    workspace=self.workspace,
                    home_dir=self.home_dir,
                    db_path=self.db_path,
                    harness=args.get("harness"),
                    model_name=args.get("model_name"),
                    mode=args.get("mode"),
                    provider=args.get("provider"),
                    session_id=args.get("session_id"),
                    call_overrides=call_overrides,
                    metric_overrides=metric_overrides,
                    commit_notification=False,
                    now=metric_overrides.get("telemetry_as_of"),
                )
            except (TypeError, ValueError) as exc:
                raise InvalidParamsError(str(exc)) from exc
            return decision.to_dict()

        if name == "memory_search":
            limit = _parse_strict_int(args.get("limit", 10), "limit")
            include_history = _parse_strict_bool(args.get("include_history", False), "include_history")
            kinds = args.get("kinds")
            if kinds is not None and not isinstance(kinds, list):
                raise InvalidParamsError("'kinds' must be an array of strings")
            items = self.db.search(
                query=str(args.get("query", "")),
                scope=args.get("scope"),
                kinds=kinds,
                topic_key=args.get("topic_key"),
                include_history=include_history,
                limit=limit,
            )
            return {
                "count": len(items),
                "include_history": include_history,
                "items": [it.to_index_dict() for it in items],
            }

        if name == "memory_detail":
            ids: List[int] = []
            if "ids" in args and args["ids"] is not None:
                if not isinstance(args["ids"], list):
                    raise InvalidParamsError("'ids' must be an array of integers")
                ids.extend(_parse_strict_int(x, "ids[]") for x in args["ids"])
            if "id" in args and args["id"] is not None:
                ids.append(_parse_strict_int(args["id"], "id"))
            if not ids:
                raise InvalidParamsError("Provide 'ids' (array of integers) or 'id' (integer)")
            include_lineage = _parse_strict_bool(args.get("include_lineage", False), "include_lineage")
            items = self.db.get_details(ids)
            out: List[Dict[str, Any]] = []
            for it in items:
                d = it.to_dict()
                if include_lineage:
                    d["lineage"] = [node.to_index_dict() for node in self.db.get_lineage(it.id)]
                out.append(d)
            return {"count": len(out), "items": out}

        if name == "memory_record":
            _require_fields(args, ("kind", "title", "body"))
            kind = str(args["kind"])
            if kind not in VALID_KINDS:
                raise InvalidParamsError(f"Invalid kind {kind!r}; expected one of {VALID_KINDS}")
            importance = _parse_strict_int(args.get("importance", 3), "importance")
            half_life = (
                _parse_strict_float(args["half_life_days"], "half_life_days")
                if args.get("half_life_days") is not None
                else None
            )
            ttl_sec = (
                _parse_strict_int(args["ttl_sec"], "ttl_sec")
                if args.get("ttl_sec") is not None
                else None
            )
            supersedes_id = (
                _parse_strict_int(args["supersedes_id"], "supersedes_id")
                if args.get("supersedes_id") is not None
                else None
            )
            raw_refs = args.get("receipt_refs")
            if raw_refs is not None and not isinstance(raw_refs, list):
                raise InvalidParamsError(
                    f"Invalid array for 'receipt_refs': expected array, got {type(raw_refs).__name__}"
                )
            item = self.db.record(
                kind=kind,
                title=str(args["title"]),
                body=str(args["body"]),
                scope=str(args.get("scope", "default")),
                topic_key=str(args.get("topic_key", "")),
                importance=importance,
                half_life_days=half_life,
                ttl_sec=ttl_sec,
                supersedes_id=supersedes_id,
                receipt_refs=raw_refs,
                approved_by=str(args.get("approved_by", "")),
            )
            return {"recorded": item.to_dict()}

        if name == "receipt_search":
            _require_fields(args, ("query", "paths"))
            paths = args["paths"]
            if isinstance(paths, str):
                paths = [paths]
            if not isinstance(paths, list):
                raise InvalidParamsError("'paths' must be an array of file/directory strings")
            limit = _parse_strict_int(args.get("limit", 10), "limit")
            max_chars = _parse_strict_int(args.get("max_chars", 8000), "max_chars")
            raw_kinds = args.get("kinds")
            if raw_kinds is not None and not isinstance(raw_kinds, list):
                raise InvalidParamsError(
                    f"Invalid array for 'kinds': expected array, got {type(raw_kinds).__name__}"
                )
            hits = search_receipts(
                query=str(args["query"]),
                paths=paths,
                harness=args.get("harness"),
                kinds=tuple(raw_kinds or ("conversation",)),
                limit=limit,
                max_chars=max_chars,
            )
            return {"count": len(hits), "hits": [h.to_dict() for h in hits]}

        if name == "handoff_create":
            _require_fields(
                args,
                (
                    "scope",
                    "task_id",
                    "role",
                    "source_session",
                    "goal",
                    "next_step",
                    "locked_decisions",
                    "file_locators",
                ),
            )
            if not isinstance(args["locked_decisions"], list) or not isinstance(args["file_locators"], list):
                raise InvalidParamsError("'locked_decisions' and 'file_locators' must be arrays")
            raw_bs = args.get("browser_state")
            if raw_bs is not None and not isinstance(raw_bs, dict):
                raise InvalidParamsError(
                    f"Invalid object for 'browser_state': expected object, got {type(raw_bs).__name__}"
                )
            scope = str(args["scope"])
            task_id = str(args["task_id"])
            if args.get("revision") is not None:
                revision = _parse_strict_int(args["revision"], "revision")
            else:
                revision = self.db.next_handoff_revision(scope, task_id)
            persist_decisions = _parse_strict_bool(args.get("persist_decisions", False), "persist_decisions")
            dry_run = _parse_strict_bool(args.get("dry_run", False), "dry_run")
            spawn_flag = _parse_strict_bool(args.get("spawn", False), "spawn")

            hi = HandoffInput(
                scope=scope,
                task_id=task_id,
                role=str(args["role"]),
                source_session=str(args["source_session"]),
                goal=str(args["goal"]),
                next_step=str(args["next_step"]),
                owner=str(args.get("owner", "agent")),
                revision=revision,
                workspace=str(args.get("workspace", "")),
                authority_ref=str(args.get("authority_ref", "SPEC.md")),
                harness=str(args.get("harness", "antigravity")),
                live_facts=_parse_optional_list(args, "live_facts"),
                locked_decisions=_parse_optional_list(args, "locked_decisions"),
                rejected_options=_parse_optional_list(args, "rejected_options"),
                prohibitions=_parse_optional_list(args, "prohibitions"),
                completed=_parse_optional_list(args, "completed"),
                in_progress=_parse_optional_list(args, "in_progress"),
                blockers=_parse_optional_list(args, "blockers"),
                file_locators=_parse_optional_list(args, "file_locators"),
                external_ops=_parse_optional_list(args, "external_ops"),
                preferences=_parse_optional_list(args, "preferences"),
                style_anchors=_parse_optional_list(args, "style_anchors"),
                receipt_refs=_parse_optional_list(args, "receipt_refs"),
                schema_version=str(args.get("schema_version") or "handoff-v2"),
                lang=str(args.get("lang") or "auto"),
                user_intent=str(args.get("user_intent") or ""),
                acceptance_criteria=_parse_optional_list(args, "acceptance_criteria"),
                browser_state=raw_bs,
                correction_traces=_parse_optional_list(args, "correction_traces"),
                no_corrections_recorded=_parse_strict_bool(args.get("no_corrections_recorded", False), "no_corrections_recorded"),
                artifact_trail=_parse_optional_list(args, "artifact_trail"),
                scan_path=str(args["scan_path"]) if args.get("scan_path") else None,
            )
            res = publish_handoff(
                hi,
                hot_dir=self.hot_dir,
                cold_db=self.db,
                persist_decisions=persist_decisions,
                dry_run=dry_run,
            )
            payload = res.to_dict()
            pol = resolve_effective_policy(
                workspace=hi.workspace or self.workspace,
                home_dir=self.home_dir,
                db_path=self.db_path,
                harness=hi.harness,
            )
            eff_pin = str(args.get("pin_mode") or pol.spawn_pin_mode)
            eff_retire = str(args.get("source_retire") or pol.spawn_source_retire)
            eff_title = str(args.get("spawn_title") or f"Handoff: {hi.task_id} (rev {hi.revision})")
            payload["spawn_command"] = build_spawn_command(
                res.snapshot_path,
                title=eff_title,
                pin_mode=eff_pin,
                source_retire=eff_retire,
                model=str(args.get("spawn_model") or ""),
            )
            if spawn_flag:
                sp_res = maybe_spawn_antigravity_window(
                    harness=hi.harness,
                    dry_run=dry_run,
                    task_id=hi.task_id,
                    revision=hi.revision,
                    pointer_seed=res.pointer_seed,
                    workspace=hi.workspace or str(self.workspace),
                    spawn_title=args.get("spawn_title"),
                    spawn_model=args.get("spawn_model"),
                    pin_mode=eff_pin,
                    source_retire=eff_retire,
                )
                new_cid = str((sp_res or {}).get("conversation_id") or "").strip()
                if new_cid and not dry_run:
                    try:
                        binding = self.db.bind_handoff_session(
                            handoff_id=res.handoff_id,
                            target_session=new_cid,
                            source_session=hi.source_session,
                            workspace=hi.workspace or str(self.workspace),
                            scope=hi.scope,
                            role=hi.role,
                            task_id=hi.task_id,
                        )
                        sp_res["session_bound"] = True
                        sp_res["binding"] = binding
                    except Exception as exc:
                        sp_res["session_bound"] = False
                        sp_res["bind_warning"] = str(exc)
                payload["spawn"] = sp_res
            return payload

        raise UnknownToolError(f"Unknown tool: {name}")

    def handle_request(self, request: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Process one JSON-RPC 2.0 message and return a response dict (or None for notifications)."""
        method = str(request.get("method") or "")
        params = request.get("params") if isinstance(request.get("params"), dict) else {}

        # Per JSON-RPC 2.0 spec: any message without an "id" key is a notification -> NEVER reply.
        if "id" not in request:
            if method == "notifications/initialized":
                self.initialized = True
            return None

        req_id = request.get("id")

        if method == "initialize":
            client_proto = params.get("protocolVersion")
            if isinstance(client_proto, str) and client_proto in SUPPORTED_PROTOCOL_VERSIONS:
                negotiated = client_proto
            else:
                negotiated = SUPPORTED_PROTOCOL_VERSIONS[-1]
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": negotiated,
                    "capabilities": {
                        "tools": {"listChanged": False},
                    },
                    "serverInfo": {
                        "name": SERVER_NAME,
                        "version": SERVER_VERSION,
                    },
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"tools": TOOLS_SPEC},
            }

        if method == "tools/call":
            if "name" not in params or not isinstance(params.get("name"), str) or not params["name"].strip():
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": "Invalid params: missing tool 'name'"},
                }
            tool_name = params["name"]
            raw_args = params.get("arguments", {})
            if raw_args is None:
                raw_args = {}
            if not isinstance(raw_args, dict):
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": "Invalid params: 'arguments' must be an object"},
                }
            try:
                payload = self._call_tool(tool_name, raw_args)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False),
                            }
                        ],
                        "isError": False,
                    },
                }
            except UnknownToolError as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": str(exc)},
                }
            except InvalidParamsError as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": str(exc)},
                }
            except (ValueError, HandoffGateError, FileNotFoundError, FileExistsError) as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps({"error": str(exc)}, ensure_ascii=False, allow_nan=False),
                            }
                        ],
                        "isError": True,
                    },
                }
            except Exception as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32603, "message": f"Internal error: {exc}"},
                }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve_streams(self, stdin: BinaryIO, stdout: BinaryIO) -> None:
        """Serve JSON-RPC 2.0 over binary UTF-8 streams (NDJSON and byte-exact Content-Length)."""
        while True:
            raw_line = stdin.readline(MAX_FRAME_BYTES + 1)
            if not raw_line:
                break
            if len(raw_line) > MAX_FRAME_BYTES and not raw_line.endswith(b"\n"):
                while True:
                    discard = stdin.readline(65_536)
                    if not discard or discard.endswith(b"\n"):
                        break
                self._write_response(
                    stdout,
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {
                            "code": -32600,
                            "message": f"Invalid Request: frame exceeds MAX_FRAME_BYTES ({MAX_FRAME_BYTES})",
                        },
                    },
                    use_content_length=False,
                )
                continue

            stripped = raw_line.strip()
            if not stripped:
                continue

            if stripped.lower().startswith(b"content-length:"):
                use_content_length = True
                try:
                    byte_length = int(stripped.split(b":", 1)[1].strip())
                    if byte_length < 0:
                        raise ValueError("negative Content-Length")
                except ValueError as exc:
                    err_resp = {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": f"Invalid Content-Length header: {exc}"},
                    }
                    self._write_response(stdout, err_resp, use_content_length=True)
                    continue

                while True:
                    hdr = stdin.readline(8192)
                    if not hdr or hdr in (b"\r\n", b"\n"):
                        break

                if byte_length > MAX_FRAME_BYTES:
                    remaining = byte_length
                    while remaining > 0:
                        skipped = stdin.read(min(65_536, remaining))
                        if not skipped:
                            break
                        remaining -= len(skipped)
                    self._write_response(
                        stdout,
                        {
                            "jsonrpc": "2.0",
                            "id": None,
                            "error": {
                                "code": -32600,
                                "message": f"Invalid Request: Content-Length {byte_length} exceeds MAX_FRAME_BYTES ({MAX_FRAME_BYTES})",
                            },
                        },
                        use_content_length=True,
                    )
                    continue

                raw_payload = _read_exact(stdin, byte_length)
                if not raw_payload:
                    break
            else:
                use_content_length = False
                if len(stripped) > MAX_FRAME_BYTES:
                    self._write_response(
                        stdout,
                        {
                            "jsonrpc": "2.0",
                            "id": None,
                            "error": {
                                "code": -32600,
                                "message": f"Invalid Request: frame exceeds MAX_FRAME_BYTES ({MAX_FRAME_BYTES})",
                            },
                        },
                        use_content_length=False,
                    )
                    continue
                raw_payload = stripped

            try:
                req = json.loads(raw_payload.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                resp: Optional[Dict[str, Any]] = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
            else:
                if not isinstance(req, dict):
                    resp = {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {
                            "code": -32600,
                            "message": "Invalid Request: expected JSON-RPC object (batch arrays unsupported in MCP 2024-11-05)",
                        },
                    }
                else:
                    resp = self.handle_request(req)

            if resp is not None:
                self._write_response(stdout, resp, use_content_length=use_content_length)

    @staticmethod
    def _write_response(
        stdout: BinaryIO,
        resp: Dict[str, Any],
        *,
        use_content_length: bool,
    ) -> None:
        encoded = json.dumps(resp, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if use_content_length:
            header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
            stdout.write(header + encoded)
        else:
            stdout.write(encoded + b"\n")
        stdout.flush()


def resolve_default_paths(
    workspace: Optional[str] = None,
    db: Optional[str] = None,
) -> Tuple[Path, Path]:
    base = Path(workspace).expanduser() if workspace else Path.cwd()
    state_dir = base / ".handoff-mem"
    env_db = os.environ.get("HANDOFF_MEM_DB", "").strip()
    db_path = (
        Path(db).expanduser()
        if db
        else (Path(env_db).expanduser() if env_db else state_dir / "memory.sqlite3")
    )
    hot_dir = state_dir / "hot"
    return db_path, hot_dir


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="handoff-mem-mcp",
        description="handoff-mem binary-stdio JSON-RPC 2.0 MCP Server (6 orthogonal tools)",
    )
    parser.add_argument("--db", help="Path to SQLite cold vault file")
    parser.add_argument("--workspace", help="Workspace root directory (default: current directory)")
    args = parser.parse_args(argv)

    db_path, hot_dir = resolve_default_paths(workspace=args.workspace, db=args.db)
    server = HandoffMemMCPServer(db_path=db_path, hot_dir=hot_dir, workspace=args.workspace)
    try:
        server.serve_streams(sys.stdin.buffer, sys.stdout.buffer)
    finally:
        server.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Command-line interface for handoff-mem (v0.3.1)."""

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import platform
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from handoff_mem import __version__
from handoff_mem.adapters import (
    build_clipboard_takeover,
    create_pinned_handoff_conversation,
    default_brain_dir,
    default_claude_projects_dir,
    default_codex_sessions_dir,
    scan_antigravity_session,
    scan_claude_session,
    scan_codex_session,
    scan_latest_antigravity_session,
    scan_latest_claude_session,
    scan_latest_codex_session,
)
from handoff_mem.cold_db import ColdDB
from handoff_mem.config import (
    CONFIG_PRESETS,
    ConfigError,
    parse_config_value,
    resolve_effective_policy,
    unset_config_key,
    update_config_key,
    update_config_preset,
    validate_configs,
)
from handoff_mem.handoff import (
    HandoffGateError,
    HandoffInput,
    publish_handoff,
    render_pointer_seed,
    validate_handoff_markdown_file,
)
from handoff_mem.hooks import (
    DEFAULT_HOOK_COOLDOWN_SEC,
    DEFAULT_HOOK_MIN_TURN_DELTA,
    run_hook_from_stdin,
    run_hook_self_test,
)
from handoff_mem.installer import (
    init_workspace_cold_vault,
    inspect_harness_installations,
    install_harnesses,
    load_bundled_skill_text,
    run_setup_wizard,
    uninstall_harnesses,
)
from handoff_mem.mcp_server import (
    main as mcp_main,
    maybe_spawn_antigravity_window,
    resolve_default_paths,
)
from handoff_mem.media_diet import MissingOptionalDependencyError, pack_contact_sheet, simulate_w5
from handoff_mem.notifications import NotificationStore, resolve_notification_db_path
from handoff_mem.policy import HARNESS_PRESETS, ROLE_POLICIES
from handoff_mem.receipts import search_receipts, zoom_receipt
from handoff_mem.runtime import build_spawn_command, evaluate_runtime_session

_SNAP_TITLE_RE = re.compile(r"^#\s+(?:Handoff:|交接单：)\s*(.+)$", re.MULTILINE)
_SNAP_FIELD_RE = {
    "handoff_id": re.compile(r"^handoff_id:\s*(.+)$", re.MULTILINE),
    "scope": re.compile(r"^scope:\s*(.+)$", re.MULTILINE),
    "task_id": re.compile(r"^task_id:\s*(.+)$", re.MULTILINE),
    "role": re.compile(r"^role:\s*(.+)$", re.MULTILINE),
    "source_session": re.compile(r"^source_session:\s*(.+)$", re.MULTILINE),
    "workspace": re.compile(r"^workspace:\s*(.+)$", re.MULTILINE),
    "lang": re.compile(r"^lang:\s*(.+)$", re.MULTILINE),
    "next_step": re.compile(r"^-\s*(?:Action:|Next step:|接班第一步：)\s*(.+)$", re.MULTILINE),
}


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _ensure_utf8_stdout() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    if hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8")
        except Exception:
            pass


def _write_utf8_lf(path: Path, text: str) -> None:
    """Python 3.9+ safe UTF-8 LF writer (avoids Path.write_text(..., newline=...) which is 3.10+)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _get_workspace(args: argparse.Namespace) -> Optional[str]:
    return getattr(args, "workspace", None)


def _get_db(args: argparse.Namespace) -> Optional[str]:
    return getattr(args, "db", None)


def _load_bundled_skill_text() -> Optional[str]:
    """Read bundled SKILL.md from repo root first, falling back to wheel package data."""
    return load_bundled_skill_text()


def _resolve_current_session_id(session_arg: Optional[str], *, strict: bool = False) -> str:
    raw = (session_arg or "").strip()
    if not raw or raw.lower() == "current":
        env_sid = (
            os.environ.get("ANTIGRAVITY_CONVERSATION_ID", "").strip()
            or os.environ.get("HANDOFF_MEM_SESSION_ID", "").strip()
        )
        if env_sid:
            return env_sid
        if strict:
            raise ConfigError(
                "Cannot resolve 'current' session ID from environment "
                "(neither ANTIGRAVITY_CONVERSATION_ID nor HANDOFF_MEM_SESSION_ID is set). "
                "Pass --session <id> explicitly or export HANDOFF_MEM_SESSION_ID."
            )
        return ""
    return raw


def _cmd_init(args: argparse.Namespace) -> int:
    ws_arg = _get_workspace(args) or "."
    out = init_workspace_cold_vault(
        ws_arg,
        db_path=_get_db(args),
        role=args.role,
        harness=args.harness,
        force=args.force,
    )
    if args.json:
        _print_json(out)
    else:
        print(f"Initialized handoff-mem in {out['state_dir']}")
        print(f"Cold vault: {out['db_path']} (integrity={'OK' if out['integrity_ok'] else 'FAIL'})")
        print(f"Hot handoffs: {out['hot_dir']}")
    return 0 if out["integrity_ok"] else 1


def _cmd_status(args: argparse.Namespace) -> int:
    ws_arg = _get_workspace(args)
    home_arg = getattr(args, "home_dir", None)
    scan_result = None
    scan_limit = args.context_limit
    eff_harness_hint = args.harness or "antigravity"

    if args.scan_path:
        h = eff_harness_hint.strip().lower()
        if h in ("claude-code", "claude"):
            scan_result = scan_claude_session(args.scan_path, context_limit=scan_limit)
        elif h in ("codex", "codex-cli"):
            scan_result = scan_codex_session(args.scan_path, context_limit=scan_limit)
        else:
            scan_result = scan_antigravity_session(args.scan_path, context_limit=scan_limit)
    elif args.auto_scan:
        h = eff_harness_hint.strip().lower()
        if h in ("claude-code", "claude"):
            scan_result = scan_latest_claude_session(context_limit=scan_limit)
        elif h in ("codex", "codex-cli"):
            scan_result = scan_latest_codex_session(context_limit=scan_limit)
        else:
            scan_result = scan_latest_antigravity_session(context_limit=scan_limit)

    # Optional --verify-compact: persist verification ONLY when an actual compact_id exists (S2-3)
    if getattr(args, "verify_compact", False):
        cp_id = (
            (getattr(args, "compact_id", None) or "").strip()
            or (scan_result.last_compact_id if scan_result is not None else "")
        )
        if not cp_id:
            err_msg = (
                "Cannot run --verify-compact without a real compaction event ID: "
                "provide --scan-path / --auto-scan pointing to a compacted session or pass --compact-id <id>."
            )
            if args.json:
                _print_json({"error": err_msg})
            else:
                print(f"Error: {err_msg}", file=sys.stderr)
            return 1
        sid = (
            args.session_id
            or (scan_result.session_id if scan_result is not None else "")
            or _resolve_current_session_id("current")
        )
        if not sid:
            err_msg = "Cannot persist --verify-compact without a session ID; pass --session-id <id> or --scan-path."
            if args.json:
                _print_json({"error": err_msg})
            else:
                print(f"Error: {err_msg}", file=sys.stderr)
            return 1
        ws_path = Path(ws_arg).expanduser().resolve() if ws_arg else Path.cwd().resolve()
        db_p = resolve_notification_db_path(ws_path, home_dir=home_arg, explicit_db=_get_db(args))
        NotificationStore(db_p).mark_compaction_verified(
            workspace=ws_path,
            harness=(scan_result.harness if scan_result is not None else eff_harness_hint),
            session_id=sid,
            compact_id=cp_id,
        )

    call_overrides: Dict[str, Any] = {}
    if args.role is not None:
        call_overrides["role"] = args.role
    if args.billing_mode is not None:
        call_overrides["billing_mode"] = args.billing_mode
    if args.preset is not None:
        call_overrides["preset"] = args.preset

    metric_overrides: Dict[str, Any] = {}
    if args.context_limit is not None:
        metric_overrides["manual_context_limit"] = args.context_limit
        metric_overrides["context_limit"] = args.context_limit
    if args.context_tokens is not None:
        metric_overrides["context_tokens"] = args.context_tokens
    if args.context_pct is not None:
        metric_overrides["context_pct"] = args.context_pct
    if args.turns is not None:
        metric_overrides["effective_turns"] = args.turns
    if args.idle_sec is not None:
        metric_overrides["idle_sec"] = args.idle_sec
    if args.cache_ttl is not None:
        metric_overrides["cache_ttl_sec"] = args.cache_ttl
    if args.cache_ttl_policy is not None:
        metric_overrides["cache_ttl_policy"] = args.cache_ttl_policy
    if args.w5_mib is not None:
        metric_overrides["w5_mib"] = args.w5_mib
    if args.b10_mib is not None:
        metric_overrides["b10_mib"] = args.b10_mib
    if args.media_count is not None:
        metric_overrides["media_count"] = args.media_count
    if args.media_equiv is not None:
        metric_overrides["media_equiv"] = args.media_equiv
    if args.media_evidence_level is not None:
        metric_overrides["media_evidence_level"] = args.media_evidence_level
    if args.drift_count is not None and args.drift_count > 0:
        metric_overrides["drift_count"] = args.drift_count
    if args.compact_count is not None and args.compact_count > 0:
        metric_overrides["compact_count"] = args.compact_count
        metric_overrides["full_compact_count"] = args.compact_count
    if args.freeze:
        metric_overrides["freeze"] = True
    if args.freeze_reason is not None:
        metric_overrides["freeze_reason"] = args.freeze_reason
    if args.cache_hit_ratio is not None:
        metric_overrides["prompt_cache_hit_ratio"] = args.cache_hit_ratio
    if args.dynamic_state:
        metric_overrides["depends_on_dynamic_state"] = True
    if args.state_age_sec:
        metric_overrides["state_age_sec"] = args.state_age_sec
    if args.authority_changed:
        metric_overrides["authority_changed"] = True
    if args.fact_conflict:
        metric_overrides["critical_fact_conflict"] = True
    if args.version_pollution:
        metric_overrides["confirmed_version_pollution"] = True
    if args.file_ref:
        metric_overrides["file_ref_verified"] = True
    if args.facts_externalized:
        metric_overrides["facts_externalized"] = True
    if args.params_externalized:
        metric_overrides["params_externalized"] = True
    if args.checkpoint_ready:
        metric_overrides["checkpoint_ready"] = True
    if args.unconfirmed_ops:
        metric_overrides["unconfirmed_external_ops"] = True
    if args.review_contaminated:
        metric_overrides["review_contaminated"] = True
    if args.next_step_exceeds_capacity:
        metric_overrides["next_step_exceeds_capacity"] = True
    if args.unknown_telemetry:
        metric_overrides["required_signals_unknown"] = True
    if args.next_step_delta is not None:
        metric_overrides["next_step_delta_tokens"] = args.next_step_delta
    if args.measured_base_overhead is not None:
        metric_overrides["measured_base_overhead_tokens"] = args.measured_base_overhead
    if args.compact_verified or args.verify_compact:
        metric_overrides["compact_verified"] = True
    if args.token_semantics is not None:
        metric_overrides["token_semantics"] = args.token_semantics
    if args.last_input_tokens is not None:
        metric_overrides["last_input_tokens"] = args.last_input_tokens
    if args.last_cache_read_tokens is not None:
        metric_overrides["last_cache_read_tokens"] = args.last_cache_read_tokens
    if args.repeated_steps is not None:
        metric_overrides["repeated_edit_or_cmd_count"] = args.repeated_steps
    if args.api_price_tier_tokens is not None:
        metric_overrides["api_price_tier_tokens"] = args.api_price_tier_tokens

    try:
        decision, _, _ = evaluate_runtime_session(
            scan=scan_result,
            workspace=ws_arg,
            home_dir=home_arg,
            db_path=_get_db(args),
            harness=args.harness,
            model_name=args.model,
            mode=args.mode,
            provider=args.provider,
            session_id=args.session_id,
            call_overrides=call_overrides,
            metric_overrides=metric_overrides,
            commit_notification=False,
        )
    except (ConfigError, ValueError) as exc:
        if args.json:
            _print_json({"error": str(exc)})
        else:
            print(f"Status error: {exc}", file=sys.stderr)
        return 1

    if args.status_line:
        print(decision.status_line)
        return 0
    if args.compact_guard:
        if args.json:
            _print_json(decision.compact_guard.to_dict())
        else:
            verdict = "ALLOW" if decision.compact_guard.allowed else "BLOCK"
            print(f"Compact Guard: {verdict} ({decision.status_line})")
            for reason in decision.compact_guard.failed_reasons:
                print(f"  - {reason}")
        return 0 if decision.compact_guard.allowed else 2

    if args.json:
        payload = decision.to_dict()
        if scan_result is not None:
            payload["scan"] = scan_result.to_dict()
        _print_json(payload)
    else:
        print(decision.status_line)
        print(f"Zone: {decision.zone.value} | Action: {decision.action.value} | Phase: {decision.phase.value}")
        lim_s = f"{decision.effective_context_limit:,}" if decision.effective_context_limit is not None else "UNKNOWN"
        rem_s = f"{decision.remaining_tokens:,}" if decision.remaining_tokens is not None else "n/a"
        print(f"Window: limit={lim_s} (source={decision.window_source}) | remaining={rem_s}")
        ce = decision.cache_evidence or {}
        lr = ce.get("last_request") or {}
        idle_s = f"{ce['idle_sec']:.0f}s" if ce.get("idle_sec") is not None else "UNKNOWN"
        print(f"Cache: last={lr.get('status', 'UNKNOWN')} | forecast={ce.get('forecast', 'UNKNOWN')} | idle={idle_s}")
        comp = decision.compaction or {}
        print(
            f"Compaction: checkpoints={comp.get('checkpoint_count', 0)} | "
            f"full={comp.get('full_compact_count', 0)} | unverified={comp.get('unverified_compacts', 0)}"
        )
        for r in decision.reasons:
            print(f"  * {r}")
        for s in decision.suggestions:
            print(f"  -> {s}")
        if decision.restore_card:
            print("\nRestore Anchor Card:")
            print(decision.restore_card)
    return 0


def _cmd_record(args: argparse.Namespace) -> int:
    db_path, _ = resolve_default_paths(workspace=_get_workspace(args), db=_get_db(args))
    with ColdDB(db_path) as db:
        item = db.record(
            kind=args.kind,
            title=args.title,
            body=args.body,
            scope=args.scope,
            topic_key=args.topic or "",
            importance=args.importance,
            half_life_days=args.half_life,
            ttl_sec=args.ttl_sec,
            supersedes_id=args.supersedes,
            receipt_refs=args.receipt or [],
            approved_by=args.approved_by or "",
        )
    if args.json:
        _print_json(item.to_dict())
    else:
        print(f"Recorded #{item.id} [{item.kind}/{item.status}] {item.display_title}")
        if item.supersedes_id is not None:
            print(f"  atomically superseded #{item.supersedes_id}")
    return 0


def _format_bounded_search_json(items: Sequence[Any], max_chars: int) -> str:
    """Serialize search results to guaranteed-valid JSON within max_chars (never slices JSON strings)."""
    dicts = [it.to_index_dict() for it in items]
    full_pretty = json.dumps(dicts, ensure_ascii=False, indent=2)
    if not max_chars or max_chars <= 0 or len(full_pretty) <= max_chars:
        return full_pretty

    full_compact = json.dumps(dicts, ensure_ascii=False)
    if len(full_compact) <= max_chars:
        return full_compact

    kept: List[Dict[str, Any]] = []
    total = len(dicts)
    for d in dicts:
        candidate = kept + [d]
        envelope = {
            "items": candidate,
            "truncated": True,
            "omitted_count": total - len(candidate),
            "total_count": total,
        }
        if len(json.dumps(envelope, ensure_ascii=False)) <= max_chars:
            kept = candidate
        else:
            break

    final_env = {
        "items": kept,
        "truncated": True,
        "omitted_count": total - len(kept),
        "total_count": total,
    }
    pretty_env = json.dumps(final_env, ensure_ascii=False, indent=2)
    if len(pretty_env) <= max_chars:
        return pretty_env
    return json.dumps(final_env, ensure_ascii=False)


def _cmd_search(args: argparse.Namespace) -> int:
    db_path, _ = resolve_default_paths(workspace=_get_workspace(args), db=_get_db(args))
    with ColdDB(db_path) as db:
        items = db.search(
            query=args.query,
            scope=args.scope,
            kinds=[args.kind] if args.kind else None,
            topic_key=args.topic,
            include_history=args.include_history,
            limit=args.limit,
        )
    if args.json:
        print(_format_bounded_search_json(items, args.max_chars))
        return 0

    lines: List[str] = []
    if not items:
        lines.append("No matching cold memory records found.")
    else:
        for it in items:
            refs = f" refs={','.join(it.receipt_refs)}" if it.receipt_refs else ""
            lines.append(
                f"#{it.id} [{it.kind}] ({it.scope}) {it.display_title} | score={it.score:.2f}{refs}"
            )
    output = "\n".join(lines)
    if args.max_chars and len(output) > args.max_chars:
        output = output[: max(1, args.max_chars - 1)] + "…"
    print(output)
    return 0


def _cmd_detail(args: argparse.Namespace) -> int:
    db_path, _ = resolve_default_paths(workspace=_get_workspace(args), db=_get_db(args))
    with ColdDB(db_path) as db:
        items = db.get_details(args.ids)
        lineages = {it.id: db.get_lineage(it.id) for it in items} if args.lineage else {}
    if args.json:
        payload = []
        for it in items:
            d = it.to_dict()
            if args.lineage:
                d["lineage"] = [n.to_index_dict() for n in lineages[it.id]]
            payload.append(d)
        _print_json(payload)
        return 0

    if not items:
        print("No matching item IDs found.")
        return 1
    for it in items:
        print(f"=== #{it.id} {it.display_title} ===")
        print(f"Kind: {it.kind} | Status: {it.status} | Scope: {it.scope} | Topic: {it.topic_key or '-'}")
        if it.supersedes_id is not None:
            print(f"Supersedes: #{it.supersedes_id}")
        if it.superseded_by is not None:
            print(f"Superseded by: #{it.superseded_by}")
        if it.receipt_refs:
            print(f"Receipts: {', '.join(it.receipt_refs)}")
        print(it.body)
        if args.lineage:
            chain_str = " -> ".join(f"#{n.id}({n.status})" for n in lineages[it.id])
            print(f"Lineage: {chain_str}")
        print()
    return 0


def _cmd_receipt(args: argparse.Namespace) -> int:
    if args.zoom:
        parts = args.zoom.rsplit(":", 1)
        if len(parts) != 2 or not parts[1].lstrip("Ll").isdigit():
            print("Invalid --zoom format; expected <file_path>:<line_number>", file=sys.stderr)
            return 2
        fpath, lno = parts[0], int(parts[1].lstrip("Ll"))
        res = zoom_receipt(
            fpath,
            lno,
            before=args.before,
            after=args.after,
            harness=args.harness,
            max_chars=args.max_chars,
        )
        if args.json:
            _print_json(res)
        else:
            for rec in res["records"]:
                print(f"{rec['receipt_ref']} [{rec['role']}/{rec['kind']}] {rec['timestamp']}")
                print(f"  {rec['text']}")
        return 0

    paths = list(args.path or [])
    if not paths:
        for candidate in (default_brain_dir(), default_claude_projects_dir(), default_codex_sessions_dir()):
            if candidate.exists():
                paths.append(str(candidate))
    kinds = ["conversation"]
    if args.include_tools:
        kinds.append("tool")
    if args.include_injected:
        kinds.append("injected")

    hits = search_receipts(
        args.query,
        paths,
        harness=args.harness,
        kinds=tuple(kinds),
        limit=args.limit,
        max_chars=args.max_chars,
    )
    if args.json:
        _print_json([h.to_dict() for h in hits])
    else:
        if not hits:
            print("No matching verbatim receipts found.")
        for h in hits:
            print(f"{h.receipt_ref} | {h.timestamp or '-'} | {h.role} | {h.excerpt}")
    return 0


def _cmd_handoff(args: argparse.Namespace) -> int:
    if args.check:
        res = validate_handoff_markdown_file(args.check)
        if args.json:
            _print_json(res.to_dict())
        else:
            status = "PASS" if res.passed else "FAIL"
            print(f"Handoff check {status}: {res.line_count} lines, {res.byte_count} bytes")
            for err in res.errors:
                print(f"  - {err}")
        return 0 if res.passed else 1

    ws_arg = _get_workspace(args)
    db_path, hot_dir = resolve_default_paths(workspace=ws_arg, db=_get_db(args))

    if args.input:
        raw = json.loads(Path(args.input).read_text(encoding="utf-8"))
        explicit_rev = "revision" in raw and raw["revision"] is not None
        hi = HandoffInput(**raw)
    else:
        explicit_rev = args.revision is not None
        decisions = [{"id": f"D-{i:03d}", "decision": d} for i, d in enumerate(args.decision or [], 1)]
        locators = [{"path": loc, "purpose": "key file"} for loc in (args.locator or [])]
        rejected = []
        for i, r in enumerate(args.rejected or [], 1):
            opt, _, why = r.partition("::")
            rejected.append({"id": f"R-{i:03d}", "option": opt.strip(), "reason": why.strip()})
        prefs = [{"text": p, "scope": "task", "confirmed": False} for p in (args.preference or [])]
        corrections: List[Dict[str, str]] = []
        for raw_c in (getattr(args, "correction", None) or []):
            raw_c_str = str(raw_c or "").strip()
            if not raw_c_str:
                continue
            if raw_c_str.startswith("{"):
                try:
                    parsed_c = json.loads(raw_c_str)
                except json.JSONDecodeError as exc:
                    msg = f"Invalid JSON for --correction: {exc.msg} (pos {exc.pos})"
                    if args.json:
                        _print_json({"error": msg})
                    else:
                        print(f"Handoff error: {msg}", file=sys.stderr)
                    return 2
                if not isinstance(parsed_c, dict):
                    msg = "Invalid JSON for --correction: expected a JSON object"
                    if args.json:
                        _print_json({"error": msg})
                    else:
                        print(f"Handoff error: {msg}", file=sys.stderr)
                    return 2
                corrections.append(parsed_c)
            else:
                parts = [p.strip() for p in raw_c_str.split("::")]
                entry: Dict[str, str] = {"user_quote": parts[0]}
                if len(parts) > 1 and parts[1]:
                    entry["wrong_attempt"] = parts[1]
                if len(parts) > 2 and parts[2]:
                    entry["user_correction"] = parts[2]
                if len(parts) > 3 and parts[3]:
                    entry["rule"] = parts[3]
                if len(parts) > 4 and parts[4]:
                    entry["applies_when"] = parts[4]
                corrections.append(entry)

        browser_state: Optional[Dict[str, str]] = None
        bs_map = {
            "active_url": (getattr(args, "browser_url", None) or "").strip(),
            "profile_auth_state": (getattr(args, "browser_auth", None) or "").strip(),
            "ui_step_and_side_effects": (getattr(args, "browser_step", None) or "").strip(),
            "key_finding": (getattr(args, "browser_finding", None) or "").strip(),
        }
        if any(bs_map.values()):
            browser_state = {k: v for k, v in bs_map.items() if v}

        hi = HandoffInput(
            scope=args.scope,
            task_id=args.task_id,
            role=args.role,
            source_session=args.source_session,
            goal=args.goal,
            next_step=args.next_step,
            revision=args.revision if explicit_rev else 1,
            workspace=ws_arg or str(Path.cwd()),
            authority_ref=args.authority_ref,
            harness=args.harness,
            live_facts=list(args.fact or []),
            locked_decisions=decisions,
            rejected_options=rejected,
            prohibitions=list(args.prohibition or []),
            completed=list(args.completed or []),
            in_progress=list(args.in_progress or []),
            file_locators=locators,
            preferences=prefs,
            style_anchors=list(args.style_anchor or []),
            receipt_refs=list(args.receipt or []),
            schema_version=getattr(args, "schema_version", "handoff-v2") or "handoff-v2",
            lang=getattr(args, "lang", "auto") or "auto",
            user_intent=(getattr(args, "user_intent", None) or "").strip(),
            acceptance_criteria=list(getattr(args, "acceptance", None) or []),
            browser_state=browser_state,
            correction_traces=corrections,
            no_corrections_recorded=bool(getattr(args, "no_corrections", False)),
            scan_path=getattr(args, "scan_path", None),
        )

    try:
        with ColdDB(db_path) as db:
            if not explicit_rev:
                hi.revision = db.next_handoff_revision(hi.scope, hi.task_id)
            result = publish_handoff(
                hi,
                hot_dir=hot_dir,
                cold_db=db,
                verify_paths=args.verify_paths,
                persist_decisions=args.persist_decisions,
                dry_run=args.dry_run,
            )
    except HandoffGateError as exc:
        if args.json:
            _print_json(exc.validation.to_dict())
        else:
            print("Handoff BLOCKED by integrity gates:\n  " + "\n  ".join(exc.validation.errors), file=sys.stderr)
        return 1
    except ValueError as exc:
        if args.json:
            _print_json({"error": str(exc)})
        else:
            print(f"Handoff error: {exc}", file=sys.stderr)
        return 1

    pol = resolve_effective_policy(workspace=hi.workspace or ws_arg, harness=hi.harness)
    eff_pin = args.pin or pol.spawn_pin_mode
    eff_retire = args.retire or pol.spawn_source_retire
    eff_title = args.spawn_title or f"Handoff: {hi.task_id} (rev {hi.revision})"
    spawn_cmd = build_spawn_command(
        result.snapshot_path,
        title=eff_title,
        pin_mode=eff_pin,
        source_retire=eff_retire,
        model=args.spawn_model or "",
    )

    spawn_info: Optional[Dict[str, Any]] = None
    if args.spawn:
        spawn_info = maybe_spawn_antigravity_window(
            harness=hi.harness,
            dry_run=args.dry_run,
            task_id=hi.task_id,
            revision=hi.revision,
            pointer_seed=result.pointer_seed,
            workspace=hi.workspace,
            spawn_title=args.spawn_title,
            spawn_model=args.spawn_model,
            pin_mode=eff_pin,
            source_retire=eff_retire,
        )
        # P0-1: Auto-bind newly spawned conversation_id as target_session in ColdDB
        new_cid = str((spawn_info or {}).get("conversation_id") or "").strip()
        if new_cid and not args.dry_run:
            try:
                with ColdDB(db_path) as db:
                    binding = db.bind_handoff_session(
                        handoff_id=result.handoff_id,
                        target_session=new_cid,
                        source_session=hi.source_session,
                        workspace=hi.workspace or str(Path.cwd()),
                        scope=hi.scope,
                        role=hi.role,
                        task_id=hi.task_id,
                    )
                    spawn_info["session_bound"] = True
                    spawn_info["binding"] = binding
            except Exception as exc:
                spawn_info["session_bound"] = False
                spawn_info["bind_warning"] = str(exc)

    if args.json:
        payload = result.to_dict()
        payload["revision"] = hi.revision
        payload["spawn_command"] = spawn_cmd
        if spawn_info is not None:
            payload["spawn"] = spawn_info
        _print_json(payload)
    else:
        tag = "DRY-RUN" if args.dry_run else "PUBLISHED"
        print(
            f"[{tag}] {result.handoff_id} (rev {hi.revision}, {result.line_count} lines, "
            f"sha256={result.snapshot_sha256[:12]})"
        )
        print(f"Snapshot: {result.snapshot_path}")
        print(f"Spawn command: {spawn_cmd}")
        if spawn_info is not None:
            status_msg = spawn_info.get("spawn_status", "spawned")
            conv_id = spawn_info.get("conversation_id", "")
            extra = f" -> conversation_id={conv_id} (pinned={spawn_info.get('pinned')})" if conv_id else ""
            print(f"spawn_status: {status_msg}{extra}")
        if result.constraint_reconciliation:
            missing_c = result.constraint_reconciliation.get("missing_constraints") or []
            if missing_c:
                print(
                    f"[WARN] Constraint reconciliation found {len(missing_c)} active scope constraint(s) "
                    "not explicitly referenced in this handoff:"
                )
                for item in missing_c:
                    cid = item.get("id", "?")
                    ckind = item.get("kind", "")
                    ctitle = item.get("title", "")
                    print(f"  - #{cid} [{ckind}] {ctitle}")
        if result.preference_card:
            print("\n" + result.preference_card)
        print("\nSingle-Line Pointer Seed:")
        print(result.pointer_seed)
        if args.clipboard_text:
            print("\nClipboard Takeover:")
            print(
                build_clipboard_takeover(
                    snapshot_path=result.snapshot_path,
                    snapshot_sha256=result.snapshot_sha256,
                    task_id=hi.task_id,
                    role=hi.role,
                    next_step=hi.next_step,
                    handoff_id=result.handoff_id,
                    lang=result.lang,
                )
            )
    return 0


def _parse_snapshot_for_spawn(snapshot_path: Path, *, apply_defaults: bool = True) -> Dict[str, str]:
    raw_bytes = snapshot_path.read_bytes()
    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    text = raw_bytes.decode("utf-8", errors="replace")
    meta: Dict[str, str] = {"sha256": sha256}
    tm = _SNAP_TITLE_RE.search(text)
    meta["title"] = tm.group(1).strip() if tm else (f"Handoff: {snapshot_path.stem}" if apply_defaults else "")
    for key, pat in _SNAP_FIELD_RE.items():
        m = pat.search(text)
        meta[key] = m.group(1).strip() if m else ""
    if apply_defaults:
        if not meta["task_id"]:
            meta["task_id"] = snapshot_path.stem
        if not meta["role"]:
            meta["role"] = "coding"
        if not meta["next_step"]:
            meta["next_step"] = "Read the handoff snapshot, verify live state, and continue."
    return meta


def _infer_workspace_from_snapshot(snapshot_path: Path, snap_meta: Dict[str, str]) -> Optional[str]:
    ws_meta = (snap_meta.get("workspace") or "").strip()
    if ws_meta and ws_meta != ".":
        try:
            ws_p = Path(ws_meta).expanduser()
            if ws_p.exists() and ws_p.is_dir():
                return str(ws_p.resolve())
        except OSError:
            pass
    for parent in snapshot_path.parents:
        if parent.name == ".handoff-mem":
            return str(parent.parent.resolve())
    return None


def _cmd_spawn(args: argparse.Namespace) -> int:
    ws_arg = _get_workspace(args)
    seed_prompt = args.seed or ""
    title = args.title or ""
    snap_meta: Dict[str, str] = {}
    snap_meta_raw: Dict[str, str] = {}
    if args.snapshot:
        snap_path = Path(args.snapshot).expanduser().resolve()
        if not snap_path.exists():
            msg = f"Handoff snapshot not found: {snap_path}"
            if args.json:
                _print_json({"error": msg})
            else:
                print(f"Error: {msg}", file=sys.stderr)
            return 2
        snap_meta_raw = _parse_snapshot_for_spawn(snap_path, apply_defaults=False)
        snap_meta = dict(snap_meta_raw)
        if not snap_meta.get("title"):
            snap_meta["title"] = f"Handoff: {snap_path.stem}"
        if not snap_meta.get("task_id"):
            snap_meta["task_id"] = snap_path.stem
        if not snap_meta.get("role"):
            snap_meta["role"] = "coding"
        if not snap_meta.get("next_step"):
            snap_meta["next_step"] = "Read the handoff snapshot, verify live state, and continue."
        if ws_arg is None:
            inferred_ws = _infer_workspace_from_snapshot(snap_path, snap_meta_raw)
            if inferred_ws:
                ws_arg = inferred_ws
        if not title:
            title = f"Handoff: {snap_meta['title']}" if not snap_meta["title"].startswith("Handoff:") else snap_meta["title"]
        if not seed_prompt:
            seed_prompt = render_pointer_seed(
                snapshot_path=snap_path,
                snapshot_sha256=snap_meta["sha256"],
                task_id=snap_meta["task_id"],
                role=snap_meta["role"],
                next_step=snap_meta["next_step"],
                handoff_id=snap_meta.get("handoff_id", ""),
                lang=snap_meta.get("lang", "auto") or "auto",
            )

    pol = resolve_effective_policy(
        workspace=ws_arg,
        home_dir=getattr(args, "home_dir", None),
        db_path=_get_db(args),
        harness="antigravity",
    )
    eff_pin = args.pin or pol.spawn_pin_mode
    eff_retire = args.retire or pol.spawn_source_retire

    if not seed_prompt:
        msg = "Provide --snapshot <path> or --seed <prompt>."
        if args.json:
            _print_json({"error": msg})
        else:
            print(f"Error: {msg}", file=sys.stderr)
        return 2
    if not title:
        title = "Handoff Takeover"

    try:
        res = create_pinned_handoff_conversation(
            title=title,
            seed_prompt=seed_prompt,
            project_id=args.project_id,
            model=args.model,
            tags=args.tag,
            pin_mode=eff_pin,
            source_retire=eff_retire,
            source_conversation_id=args.source_id,
            dry_run=args.dry_run,
        )
    except (ValueError, RuntimeError) as exc:
        if args.json:
            _print_json({"error": str(exc)})
        else:
            print(f"Spawn error: {exc}", file=sys.stderr)
        return 1

    # P0-1: Auto-bind newly created takeover conversation_id -> (scope, role, task_id, handoff_id) in ColdDB
    new_cid = str(res.get("conversation_id") or "").strip()
    if new_cid and not res.get("dry_run") and snap_meta_raw.get("handoff_id"):
        db_path, _ = resolve_default_paths(workspace=ws_arg, db=_get_db(args))
        if db_path.exists() or _get_db(args):
            try:
                with ColdDB(db_path) as db:
                    binding = db.bind_handoff_session(
                        handoff_id=snap_meta_raw["handoff_id"],
                        target_session=new_cid,
                        source_session=snap_meta_raw.get("source_session") or str(args.source_id or ""),
                        workspace=ws_arg or str(Path.cwd()),
                        scope=snap_meta_raw.get("scope", ""),
                        role=snap_meta_raw.get("role", ""),
                        task_id=snap_meta_raw.get("task_id", ""),
                    )
                    res["session_bound"] = True
                    res["bound_scope"] = binding["scope"]
                    res["bound_role"] = binding["role"]
                    res["binding"] = binding
            except Exception as exc:
                res["session_bound"] = False
                res["bind_warning"] = str(exc)

    if args.json:
        _print_json(res)
    else:
        if res.get("dry_run"):
            print(f"[DRY-RUN] Ready to spawn '{res['title']}' via {res['create_endpoint']}")
            print(f"  pin_mode={res['pin_mode']} | source_retire={res['source_retire']} | configured={res['configured']}")
        else:
            bind_txt = (
                f" | bound={res.get('bound_role')}/{res.get('bound_scope')}"
                if res.get("session_bound")
                else ""
            )
            print(
                f"[{res.get('spawn_status', 'spawned')}] conversation_id={res.get('conversation_id')} | "
                f"pinned={res.get('pinned')} | verified={res.get('new_window_verified')} | "
                f"source_retired={res.get('source_retired')}{bind_txt}"
            )
            if res.get("error"):
                print(f"  Error: {res['error']}", file=sys.stderr)

    if not res.get("dry_run") and res.get("spawn_status") != "spawned":
        return 1
    return 0


def _cmd_bind(args: argparse.Namespace) -> int:
    """Manually bind a takeover target_session to a handoff_id (and its scope/role/task_id)."""
    ws_arg = _get_workspace(args)

    try:
        target_sid = _resolve_current_session_id(args.session, strict=True)
    except ValueError as exc:
        if args.json:
            _print_json({"error": str(exc)})
        else:
            print(f"Bind error: {exc}", file=sys.stderr)
        return 1

    hid = (args.handoff_id or "").strip()
    scope = (args.scope or "").strip()
    role = (args.role or "").strip()
    task_id = (args.task_id or "").strip()
    source_session = (args.source_session or "").strip()

    if args.snapshot:
        snap_path = Path(args.snapshot).expanduser().resolve()
        if not snap_path.exists():
            msg = f"Handoff snapshot not found: {snap_path}"
            if args.json:
                _print_json({"error": msg})
            else:
                print(f"Bind error: {msg}", file=sys.stderr)
            return 2
        snap_meta = _parse_snapshot_for_spawn(snap_path, apply_defaults=False)
        hid = hid or snap_meta.get("handoff_id", "")
        scope = scope or snap_meta.get("scope", "")
        role = role or snap_meta.get("role", "")
        task_id = task_id or snap_meta.get("task_id", "")
        source_session = source_session or snap_meta.get("source_session", "")
        if ws_arg is None:
            inferred_ws = _infer_workspace_from_snapshot(snap_path, snap_meta)
            if inferred_ws:
                ws_arg = inferred_ws

    db_path, _ = resolve_default_paths(workspace=ws_arg, db=_get_db(args))

    if not hid:
        msg = "Provide --handoff-id <id> or --snapshot <path>."
        if args.json:
            _print_json({"error": msg})
        else:
            print(f"Bind error: {msg}", file=sys.stderr)
        return 2

    try:
        with ColdDB(db_path) as db:
            binding = db.bind_handoff_session(
                handoff_id=hid,
                target_session=target_sid,
                source_session=source_session,
                workspace=ws_arg or str(Path.cwd()),
                scope=scope,
                role=role,
                task_id=task_id,
            )
    except ValueError as exc:
        if args.json:
            _print_json({"error": str(exc)})
        else:
            print(f"Bind error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        _print_json({"ok": True, "binding": binding})
    else:
        print(
            f"Bound session {binding['target_session']} -> handoff={binding['handoff_id']} "
            f"(role={binding['role']}, scope={binding['scope']}, task={binding['task_id']})"
        )
    return 0


def _cmd_config(args: argparse.Namespace) -> int:
    ws_arg = _get_workspace(args)
    home_arg = getattr(args, "home_dir", None)
    subcmd = args.config_cmd

    try:
        if subcmd == "show":
            if args.check:
                chk = validate_configs(workspace=ws_arg, home_dir=home_arg)
                if args.json:
                    _print_json(chk)
                else:
                    print(f"Config check: {'OK' if chk['ok'] else 'ERRORS'}")
                    for err in chk["errors"]:
                        print(f"  [ERROR] {err}")
                    for warn in chk["warnings"]:
                        print(f"  [WARN] {warn}")
                return 0 if chk["ok"] else 1

            sid = _resolve_current_session_id(args.session) if args.session else ""
            pol = resolve_effective_policy(
                workspace=ws_arg,
                home_dir=home_arg,
                db_path=_get_db(args),
                harness=args.harness or "",
                model_name=args.model or "",
                mode=args.mode or "",
                provider=args.provider or "",
                session_id=sid,
            )
            out = pol.to_dict()
            if not args.explain:
                out.pop("explain", None)
            if args.json:
                _print_json(out)
            else:
                print(
                    f"Effective Policy: preset={pol.preset} | thresholds={pol.yellow_pct:.0f}%/{pol.red_pct:.0f}%/{pol.critical_pct:.0f}% "
                    f"(hysteresis {pol.hysteresis_pct:.0f}%) | notifications={pol.notifications}"
                )
                print(
                    f"Role: {pol.role} ({pol.role_source}) | Scope: {pol.scope or '(unbound)'} ({pol.scope_source or 'none'}) | "
                    f"Billing: {pol.billing_mode}"
                )
                print(
                    f"Compaction: first_compact_advisory={pol.first_compact_advisory} | "
                    f"Locale: {pol.notification_locale} | "
                    f"Spawn: pin={pol.spawn_pin_mode}, retire={pol.spawn_source_retire}"
                )
                if args.explain:
                    print("\nProvenance (--explain):")
                    for k, src in sorted(pol.explain.items()):
                        print(f"  - {k}: {src}")
                for w in pol.warnings:
                    print(f"  [WARN] {w}")
            return 0

        if subcmd == "preset":
            scope = "global" if args.is_global else "workspace"
            res = update_config_preset(args.name, scope=scope, workspace=ws_arg, home_dir=home_arg)
            if args.json:
                _print_json(res)
            else:
                print(f"Updated {scope} preset -> {res['preset']} ({res['path']})")
                if res.get("backup_path"):
                    print(f"  Backup: {res['backup_path']}")
            return 0

        if subcmd == "set":
            scope = "global" if args.is_global else "workspace"
            parsed_val = parse_config_value(args.value)
            sid = _resolve_current_session_id(args.session, strict=True) if args.session else None
            res = update_config_key(
                args.key,
                parsed_val,
                scope=scope,
                workspace=ws_arg,
                home_dir=home_arg,
                session_id=sid,
                match_harness=args.harness,
                match_model=args.model,
                match_mode=args.mode,
                match_provider=args.provider,
            )
            if args.json:
                _print_json(res)
            else:
                print(f"Set {res['target']} = {res['value']!r} ({res['path']})")
            return 0

        if subcmd == "unset":
            scope = "global" if args.is_global else "workspace"
            sid = _resolve_current_session_id(args.session, strict=True) if args.session else None
            res = unset_config_key(
                args.key,
                scope=scope,
                workspace=ws_arg,
                home_dir=home_arg,
                session_id=sid,
                match_harness=args.harness,
                match_model=args.model,
                match_mode=args.mode,
                match_provider=args.provider,
            )
            if args.json:
                _print_json(res)
            else:
                status = "Removed" if res["removed"] else "Not set"
                print(f"{status}: {args.key} ({res['path']})")
            return 0

        if subcmd == "snooze":
            ws_path = Path(ws_arg).expanduser().resolve() if ws_arg else Path.cwd().resolve()
            sid = _resolve_current_session_id(args.session, strict=True)
            eff_h = args.harness
            if not eff_h:
                eff_h = resolve_effective_policy(workspace=ws_path, home_dir=home_arg).harness_default
            db_p = resolve_notification_db_path(ws_path, home_dir=home_arg, explicit_db=_get_db(args))
            res = NotificationStore(db_p).set_snooze(
                workspace=ws_path,
                harness=eff_h,
                session_id=sid,
                spec=args.duration,
            )
            if args.json:
                _print_json(res)
            else:
                print(f"Snoozed alerts for {eff_h}:{sid} ({args.duration})")
            return 0

        if subcmd == "mute":
            ws_path = Path(ws_arg).expanduser().resolve() if ws_arg else Path.cwd().resolve()
            sid = _resolve_current_session_id(args.session, strict=True)
            eff_h = args.harness
            if not eff_h:
                eff_h = resolve_effective_policy(workspace=ws_path, home_dir=home_arg).harness_default
            muted = args.state.lower() == "on"
            db_p = resolve_notification_db_path(ws_path, home_dir=home_arg, explicit_db=_get_db(args))
            res = NotificationStore(db_p).set_mute(
                workspace=ws_path,
                harness=eff_h,
                session_id=sid,
                muted=muted,
            )
            if args.json:
                _print_json(res)
            else:
                print(f"Mute {'ON' if muted else 'OFF'} for {eff_h}:{sid}")
            return 0
    except (ConfigError, ValueError) as exc:
        if args.json:
            _print_json({"error": str(exc)})
        else:
            print(f"Config error: {exc}", file=sys.stderr)
        return 1
    return 2


def _cmd_slim(args: argparse.Namespace) -> int:
    if args.simulate:
        sim = simulate_w5(
            text_tokens=args.text_tokens,
            images=args.sim_images,
            image_mib=args.image_mib,
            videos=args.sim_videos,
            video_sec=args.video_sec,
            video_mib=args.video_mib,
            audios=args.sim_audios,
            audio_sec=args.audio_sec,
            audio_mib=args.audio_mib,
            steps=args.steps,
            branches=args.branches,
            retries=args.retries,
            context_limit=args.context_limit,
            base64_inline=not args.no_base64,
            file_ref_enabled=args.file_ref,
            post_trim_media_mib=args.post_trim_mib,
        )
        if args.json:
            _print_json(sim.to_dict())
        else:
            print(
                f"Tokens: {sim.estimated_tokens:,} ({sim.token_pct:.1f}%) | "
                f"Single-turn wire: {sim.single_turn_wire_mib:.2f} MiB | "
                f"Total ({sim.effective_requests:.1f} reqs): {sim.total_wire_mib:.2f} MiB "
                f"({sim.total_wire_gib:.3f} GiB) | Avoidable W5: {sim.avoidable_w5_mib:.2f} MiB"
            )
        return 0

    if not args.images or not args.output:
        print("Provide input image paths and --output <file.webp|.jpg>, or use --simulate.", file=sys.stderr)
        return 2

    expanded_images: List[str] = []
    for item in args.images:
        if any(ch in item for ch in ("*", "?", "[")):
            matches = sorted(glob.glob(item))
            if not matches:
                print(f"Error: no image files matched pattern: {item}", file=sys.stderr)
                return 2
            expanded_images.extend(matches)
        else:
            p = Path(item)
            if not p.exists():
                print(f"Error: input image file not found: {item}", file=sys.stderr)
                return 2
            if not p.is_file():
                print(f"Error: input path is not a regular file: {item}", file=sys.stderr)
                return 2
            expanded_images.append(item)

    if not expanded_images:
        print("Error: no input images provided.", file=sys.stderr)
        return 2

    try:
        res = pack_contact_sheet(
            expanded_images,
            args.output,
            cols=args.cols,
            max_width=args.max_width,
            quality=args.quality,
            show_filenames=args.show_filenames,
            replay_steps=args.replay_steps,
        )
    except MissingOptionalDependencyError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (FileNotFoundError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        _print_json(res.to_dict())
    else:
        print(f"Packed {res.image_count} images -> {res.output_path} ({res.width}x{res.height})")
        print(
            f"Original: {res.original_bytes:,} B -> Output: {res.output_bytes:,} B "
            f"(ratio {res.compression_ratio:.2%})"
        )
        print(
            f"W5 {args.replay_steps}-step inline replay saved: "
            f"{res.w5_25step_saved_bytes:,} B ({res.w5_25step_saved_mib:.2f} MiB)"
        )
    return 0


def _cmd_hook(args: argparse.Namespace) -> int:
    try:
        rc, out = run_hook_from_stdin(
            args.harness,
            event=args.event,
            role=args.role,
            workspace=_get_workspace(args),
            cooldown_sec=args.cooldown_sec,
            min_turn_delta=args.min_turn_delta,
            max_chars=args.max_chars,
            no_cooldown=args.no_cooldown,
            home_dir=args.home_dir,
        )
        sys.stdout.write(json.dumps(out, ensure_ascii=True) + "\n")
        sys.stdout.flush()
        return int(rc)
    except Exception:
        try:
            sys.stdout.write("{}\n")
            sys.stdout.flush()
        except Exception:
            pass
        return 0


def _cmd_setup(args: argparse.Namespace) -> int:
    ws_arg = _get_workspace(args) or "."
    result = run_setup_wizard(
        workspace=ws_arg,
        home_dir=args.home_dir,
        target=args.target,
        role=args.role,
        yes=args.yes,
        dry_run=args.dry_run,
        print_only=args.print_only,
        uninstall=args.uninstall,
        force=args.force,
        install_hooks=(False if args.no_hooks else None),
        no_project_mcp=args.no_project_mcp,
        pin_workspace=args.pin_workspace,
        init_project=(False if args.no_init else None),
        db_path=_get_db(args),
        emit_json=args.json,
    )
    if args.json:
        _print_json(result)
    return 0 if result.get("ok", True) else 1


def _cmd_install(args: argparse.Namespace) -> int:
    ws_arg = _get_workspace(args) or "."
    if (
        getattr(args, "interactive", False)
        and (not getattr(args, "yes", False))
        and (not args.dry_run)
        and (not args.print_only)
        and (not args.uninstall)
        and (not args.json)
        and sys.stdin is not None
        and sys.stdin.isatty()
    ):
        result = run_setup_wizard(
            workspace=ws_arg,
            home_dir=args.home_dir,
            target=args.target,
            role=args.role,
            yes=False,
            force=args.force,
            install_hooks=(False if args.no_hooks else None),
            no_project_mcp=args.no_project_mcp,
            pin_workspace=args.pin_workspace,
            db_path=_get_db(args),
            interactive=True,
        )
        return 0 if result.get("ok", True) else 1

    if args.uninstall:
        result = uninstall_harnesses(
            target=args.target,
            workspace=ws_arg,
            home_dir=args.home_dir,
            dry_run=args.dry_run,
        )
    else:
        result = install_harnesses(
            target=args.target,
            workspace=ws_arg,
            home_dir=args.home_dir,
            role=args.role,
            dry_run=args.dry_run,
            print_only=args.print_only,
            force=args.force,
            install_hooks=not getattr(args, "no_hooks", False),
            no_project_mcp=args.no_project_mcp,
            pin_workspace=args.pin_workspace,
            db_path=_get_db(args),
        )

    if args.json:
        _print_json(result)
        return 0 if result.get("ok", True) else 1

    mode = result.get("mode", "install")
    print(
        f"[Safe Merge / Zero-Intrusion Mode | {mode}] "
        "handoff-mem safely merges ONLY its own keys (with .bak backups & atomic writes), "
        "never touches your other MCP servers/hooks, and never injects CLAUDE.md into project subdirectories."
    )
    resolved = result.get("targets_resolved", [])
    print(f"Resolved targets ({args.target}): {', '.join(resolved) if resolved else '(none detected)'}")
    if "cli_command" in result:
        print(f"Resolved CLI: {result['cli_command']} | MCP: {result['mcp_command']}")
    for warn in result.get("warnings") or []:
        print(f"[WARN] {warn}")

    if not result["actions"]:
        print("No local harnesses detected. Specify --target all or --target <harness> explicitly.")
        return 0

    show_snippets = bool(args.dry_run or args.print_only)
    for act in result["actions"]:
        status = act.get("status", "ok")
        print(f"\n=== [{act['target']}] {act['action']} ({status}) ===")
        if "path" in act:
            print(f"Path: {act['path']}")
        elif "target_path" in act:
            print(f"Target: {act['target_path']}")
        if "backup_path" in act:
            print(f"Backup: {act['backup_path']}")
        if "note" in act:
            print(f"Note: {act['note']}")
        if "error" in act:
            print(f"Error: {act['error']}")
        if show_snippets and "snippet" in act and act["snippet"]:
            snip = act["snippet"]
            print("--- Config snippet ---")
            if isinstance(snip, (dict, list)):
                print(json.dumps(snip, ensure_ascii=False, indent=2))
            else:
                print(str(snip).rstrip())
            print("----------------------")
    return 0 if result.get("ok", True) else 1


def _cmd_mcp(args: argparse.Namespace) -> int:
    mcp_argv: List[str] = []
    db_arg = _get_db(args)
    ws_arg = _get_workspace(args)
    if db_arg:
        mcp_argv.extend(["--db", db_arg])
    if ws_arg:
        mcp_argv.extend(["--workspace", ws_arg])
    return mcp_main(mcp_argv)


def _cmd_doctor(args: argparse.Namespace) -> int:
    ws_arg = _get_workspace(args)
    db_path, hot_dir = resolve_default_paths(workspace=ws_arg, db=_get_db(args))
    fts5_ok = True
    try:
        c = sqlite3.connect(":memory:")
        c.execute("CREATE VIRTUAL TABLE _t USING fts5(x)")
        c.close()
    except sqlite3.DatabaseError:
        fts5_ok = False

    pillow_version: Optional[str] = None
    try:
        import PIL  # type: ignore[import-not-found]

        pillow_version = getattr(PIL, "__version__", "installed")
    except ImportError:
        pillow_version = None

    db_report: Optional[Dict[str, Any]] = None
    if db_path.exists():
        with ColdDB(db_path) as db:
            db_report = db.verify_integrity().to_dict()

    home_arg = getattr(args, "home_dir", None)
    harnesses_detected = {
        "antigravity": default_brain_dir(home_arg).exists(),
        "claude-code": default_claude_projects_dir(home_arg).exists(),
        "codex": default_codex_sessions_dir(home_arg).exists(),
    }
    harness_installations = inspect_harness_installations(home_dir=home_arg, workspace=ws_arg)
    hook_self_test: Optional[Dict[str, Any]] = None
    if getattr(args, "test_hook", False):
        hook_self_test = run_hook_self_test()

    report: Dict[str, Any] = {
        "version": __version__,
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "fts5_available": fts5_ok,
        "pillow_optional": pillow_version or "not installed (core works without Pillow)",
        "db_path": str(db_path),
        "db_exists": db_path.exists(),
        "db_integrity": db_report,
        "hot_dir": str(hot_dir),
        "harnesses_detected": harnesses_detected,
        "harness_installations": harness_installations,
        "roles_available": sorted(ROLE_POLICIES.keys()),
        "harness_presets": sorted(HARNESS_PRESETS.keys()),
        "config_presets": sorted(CONFIG_PRESETS.keys()),
    }
    if hook_self_test is not None:
        report["hook_self_test"] = hook_self_test

    ok = (
        fts5_ok
        and (db_report is None or bool(db_report.get("ok")))
        and (hook_self_test is None or bool(hook_self_test.get("passed")))
    )
    if args.json:
        _print_json(report)
    else:
        print(f"handoff-mem v{__version__} doctor ({'OK' if ok else 'ISSUES FOUND'})")
        print(f"  Python: {report['python']} | SQLite: {report['sqlite']} | FTS5: {fts5_ok}")
        print(f"  Pillow (optional for slim): {report['pillow_optional']}")
        print(f"  Cold DB: {db_path} (exists={db_path.exists()})")
        if db_report is not None:
            print(f"  Cold DB integrity: {'OK' if db_report['ok'] else 'FAIL'} {db_report['stats']}")
        print("  Harness integrations (detected / skill-or-rule / MCP / Hooks):")
        for hname, st in harness_installations.items():
            skill_flag = st.get("skill_installed", st.get("rule_installed", False))
            print(
                f"    - {hname}: detected={st['detected']} | skill/rule={skill_flag} | "
                f"mcp={st['mcp_configured']} | hooks={st['hooks_configured']}"
            )
        if hook_self_test is not None:
            print(f"  Hook self-test: {'PASS' if hook_self_test['passed'] else 'FAIL'} {hook_self_test['checks']}")
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    common_parser = argparse.ArgumentParser(add_help=False)
    common_parser.add_argument("--db", default=argparse.SUPPRESS, help="Override SQLite cold vault path")
    common_parser.add_argument(
        "--workspace", default=argparse.SUPPRESS, help="Override workspace directory (default: cwd)"
    )

    parser = argparse.ArgumentParser(
        prog="handoff-mem",
        description="Honest capacity-aware session governance, state-machine cold vault, and structured handoffs.",
        parents=[common_parser],
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    sub = parser.add_subparsers(dest="command", required=True)

    # init
    p_init = sub.add_parser("init", parents=[common_parser], help="Initialize .handoff-mem cold vault and v2 config")
    p_init.add_argument("--role", default="auto", help="Default role profile (default: auto)")
    p_init.add_argument("--harness", default="antigravity", help="Default harness preset")
    p_init.add_argument("--force", action="store_true", help="Overwrite config.json")
    p_init.add_argument("--json", action="store_true")
    p_init.set_defaults(func=_cmd_init)

    # status
    p_st = sub.add_parser("status", parents=[common_parser], help="Evaluate session health via unified v0.3.1 engine")
    p_st.add_argument("--role", default=None)
    p_st.add_argument("--harness", default=None)
    p_st.add_argument("--model", default=None)
    p_st.add_argument("--mode", default=None)
    p_st.add_argument("--provider", default=None)
    p_st.add_argument("--session-id", default=None)
    p_st.add_argument("--billing-mode", default=None, choices=["auto", "subscription", "api", "unknown"])
    p_st.add_argument("--preset", default=None, choices=["strict", "balanced", "relaxed", "silent"])
    p_st.add_argument("--turns", type=int, default=None)
    p_st.add_argument("--context-pct", type=float, default=None)
    p_st.add_argument("--context-tokens", type=int, default=None)
    p_st.add_argument("--context-limit", type=int, default=None)
    p_st.add_argument("--next-step-delta", type=int, default=None)
    p_st.add_argument("--measured-base-overhead", type=int, default=None)
    p_st.add_argument("--b10-mib", type=float, default=None)
    p_st.add_argument("--media-count", type=int, default=None)
    p_st.add_argument("--media-equiv", type=float, default=None)
    p_st.add_argument("--w5-mib", type=float, default=None)
    p_st.add_argument("--media-evidence-level", default=None, choices=["measured", "estimated", "potential"])
    p_st.add_argument("--drift-count", type=int, default=None)
    p_st.add_argument("--compact-count", type=int, default=None)
    p_st.add_argument("--compact-verified", action="store_true")
    p_st.add_argument("--verify-compact", action="store_true", help="Mark the latest compaction as verified and persist")
    p_st.add_argument("--compact-id", default=None, help="Explicit compact event ID for --verify-compact")
    p_st.add_argument("--freeze", "--freeze-zone", dest="freeze", action="store_true")
    p_st.add_argument("--freeze-reason", default=None)
    p_st.add_argument("--idle-sec", type=float, default=None)
    p_st.add_argument("--cache-ttl", type=int, default=None)
    p_st.add_argument("--cache-ttl-policy", default=None)
    p_st.add_argument("--cache-hit-ratio", type=float, default=None)
    p_st.add_argument("--token-semantics", default=None, choices=["inclusive", "disjoint", "unknown"])
    p_st.add_argument("--last-input-tokens", type=int, default=None)
    p_st.add_argument("--last-cache-read-tokens", type=int, default=None)
    p_st.add_argument("--repeated-steps", type=int, default=None)
    p_st.add_argument("--api-price-tier-tokens", type=int, default=None)
    p_st.add_argument("--dynamic-state", action="store_true")
    p_st.add_argument("--state-age-sec", type=int, default=0)
    p_st.add_argument("--authority-changed", action="store_true")
    p_st.add_argument("--fact-conflict", action="store_true")
    p_st.add_argument("--version-pollution", action="store_true")
    p_st.add_argument("--file-ref", action="store_true")
    p_st.add_argument("--facts-externalized", action="store_true")
    p_st.add_argument("--params-externalized", action="store_true")
    p_st.add_argument("--checkpoint-ready", action="store_true")
    p_st.add_argument("--unconfirmed-ops", action="store_true")
    p_st.add_argument("--review-contaminated", action="store_true")
    p_st.add_argument("--next-step-exceeds-capacity", action="store_true")
    p_st.add_argument("--unknown-telemetry", action="store_true")
    p_st.add_argument("--scan-path", help="Scan a specific session directory or JSONL file")
    p_st.add_argument("--auto-scan", action="store_true", help="Auto-scan latest local harness session")
    p_st.add_argument("--status-line", action="store_true", help="Output only the 1-line status bar")
    p_st.add_argument("--compact-guard", action="store_true", help="Evaluate 8-item /compact guard")
    p_st.add_argument("--home-dir", default=None, help="Override home directory (for isolated testing)")
    p_st.add_argument("--json", action="store_true")
    p_st.set_defaults(func=_cmd_status)

    # handoff
    p_ho = sub.add_parser("handoff", parents=[common_parser], help="Create, validate, or publish a <=150-line hot handoff")
    p_ho.add_argument("--check", help="Validate an existing handoff markdown file")
    p_ho.add_argument("--input", help="Load HandoffInput JSON file")
    p_ho.add_argument("--scope", default="default")
    p_ho.add_argument("--task-id", default="task-1")
    p_ho.add_argument("--role", default="coding")
    p_ho.add_argument("--harness", default="antigravity")
    p_ho.add_argument("--source-session", default="session-local")
    p_ho.add_argument("--goal", default="")
    p_ho.add_argument("--next-step", default="")
    p_ho.add_argument("--revision", type=int, default=None, help="Explicit revision (auto-increments if omitted)")
    p_ho.add_argument("--authority-ref", default="SPEC.md")
    p_ho.add_argument("--decision", action="append", help="Locked decision (repeatable)")
    p_ho.add_argument("--rejected", action="append", help="Rejected option as 'option::reason'")
    p_ho.add_argument("--prohibition", action="append")
    p_ho.add_argument("--fact", action="append")
    p_ho.add_argument("--completed", action="append")
    p_ho.add_argument("--in-progress", action="append")
    p_ho.add_argument("--locator", action="append", help="File locator path (repeatable)")
    p_ho.add_argument("--preference", action="append")
    p_ho.add_argument("--style-anchor", action="append")
    p_ho.add_argument("--receipt", action="append")
    p_ho.add_argument("--schema-version", choices=["handoff-v2", "handoff-v1"], default="handoff-v2")
    p_ho.add_argument("--lang", choices=["auto", "zh", "en"], default="auto")
    p_ho.add_argument("--user-intent", default="", help="Who uses this and what real problem is being solved")
    p_ho.add_argument("--acceptance", action="append", help="Acceptance criterion (repeatable)")
    p_ho.add_argument("--scan-path", default=None, help="Session log/dir to programmatically extract Artifact Trail")
    p_ho.add_argument("--browser-url", default="", help="Optional active browser URL (no credentials)")
    p_ho.add_argument("--browser-auth", default="", help="Optional browser profile/auth state (no cookies/tokens)")
    p_ho.add_argument("--browser-step", default="", help="Optional current UI step & side effects (e.g. draft saved, not submitted)")
    p_ho.add_argument("--browser-finding", default="", help="Optional key browser finding")
    p_ho.add_argument("--correction", action="append", help="Correction trace JSON or 'quote::wrong::correction::rule'")
    p_ho.add_argument("--no-corrections", action="store_true", help="Explicitly declare no new user correction traces")
    p_ho.add_argument("--verify-paths", action="store_true")
    p_ho.add_argument("--persist-decisions", action="store_true")
    p_ho.add_argument("--dry-run", action="store_true")
    p_ho.add_argument("--spawn", action="store_true", help="Spawn a takeover window on Antigravity (gracefully degrades if env absent)")
    p_ho.add_argument("--spawn-title", help="Custom title for spawned takeover conversation")
    p_ho.add_argument("--spawn-model", default=None, help="Optional model hint for spawned takeover conversation")
    p_ho.add_argument("--pin", choices=["auto", "always", "never"], default=None, help="Pin inheritance mode (default from config: auto)")
    p_ho.add_argument("--retire", choices=["mark", "archive", "unpin-only", "none"], default=None, help="Source retirement mode (default from config: mark)")
    p_ho.add_argument("--clipboard-text", action="store_true")
    p_ho.add_argument("--json", action="store_true")
    p_ho.set_defaults(func=_cmd_handoff)

    # spawn (Antigravity product.v1.ConversationService takeover with pin inheritance & safe source retirement)
    p_sp = sub.add_parser(
        "spawn",
        parents=[common_parser],
        help="Spawn a takeover window via Antigravity product.v1.ConversationService with pin inheritance & safe source retirement",
    )
    p_sp.add_argument("--snapshot", help="Path to published hot handoff markdown snapshot")
    p_sp.add_argument("--title", help="Title for the new takeover conversation")
    p_sp.add_argument("--seed", help="Override initial pointer seed prompt")
    p_sp.add_argument("--pin", choices=["auto", "always", "never"], default=None, help="Pin inheritance mode (auto|always|never)")
    p_sp.add_argument("--retire", choices=["mark", "archive", "unpin-only", "none"], default=None, help="Source retirement mode (mark|archive|unpin-only|none)")
    p_sp.add_argument("--model", default=None, help="Model alias or ID (e.g. pro, flash)")
    p_sp.add_argument("--project-id", default=None, help="Antigravity projectId (defaults to $ANTIGRAVITY_PROJECT_ID)")
    p_sp.add_argument("--source-id", default=None, help="Source conversationId (defaults to $ANTIGRAVITY_CONVERSATION_ID)")
    p_sp.add_argument("--tag", action="append", help="Tag for new conversation (repeatable)")
    p_sp.add_argument("--dry-run", action="store_true", help="Preview RPC endpoints and payload without calling server")
    p_sp.add_argument("--home-dir", default=None)
    p_sp.add_argument("--json", action="store_true")
    p_sp.set_defaults(func=_cmd_spawn)

    # bind (persist target_session <-> handoff_id <-> scope/role for manual paste takeovers)
    p_bind = sub.add_parser(
        "bind",
        parents=[common_parser],
        help="Bind a takeover target_session to a handoff_id so role & scope inherit automatically",
    )
    p_bind.add_argument("--handoff-id", default="", help="Handoff ID (e.g. ho-task-1-abcdef)")
    p_bind.add_argument("--snapshot", default="", help="Optional snapshot path to read handoff_id/scope/role from")
    p_bind.add_argument("--session", required=True, help="Target session ID (or 'current' via env)")
    p_bind.add_argument("--scope", default="", help="Override scope (auto-filled from ColdDB/snapshot if omitted)")
    p_bind.add_argument("--role", default="", help="Override role (auto-filled from ColdDB/snapshot if omitted)")
    p_bind.add_argument("--task-id", default="", help="Override task_id")
    p_bind.add_argument("--source-session", default="", help="Override source_session")
    p_bind.add_argument("--json", action="store_true")
    p_bind.set_defaults(func=_cmd_bind)

    # config (6 streamlined subcommands: show, preset, set, unset, snooze, mute)
    p_cfg = sub.add_parser("config", parents=[common_parser], help="Manage v2 presets, scoped overrides, and per-session snooze/mute")
    cfg_sub = p_cfg.add_subparsers(dest="config_cmd", required=True)

    p_cshow = cfg_sub.add_parser("show", parents=[common_parser], help="Show resolved effective policy or validate config files")
    p_cshow.add_argument("--session", default=None, help="Session ID or 'current'")
    p_cshow.add_argument("--harness", default=None)
    p_cshow.add_argument("--model", default=None)
    p_cshow.add_argument("--mode", default=None)
    p_cshow.add_argument("--provider", default=None)
    p_cshow.add_argument("--explain", action="store_true", help="Include per-key provenance")
    p_cshow.add_argument("--check", action="store_true", help="Validate config syntax, presets, and rule conflicts")
    p_cshow.add_argument("--home-dir", default=None)
    p_cshow.add_argument("--json", action="store_true")
    p_cshow.set_defaults(func=_cmd_config)

    p_cpre = cfg_sub.add_parser("preset", parents=[common_parser], help="Switch policy preset (strict|balanced|relaxed|silent)")
    p_cpre.add_argument("name", choices=["strict", "balanced", "relaxed", "silent"])
    p_cpre.add_argument("--global", dest="is_global", action="store_true")
    p_cpre.add_argument("--home-dir", default=None)
    p_cpre.add_argument("--json", action="store_true")
    p_cpre.set_defaults(func=_cmd_config)

    p_cset = cfg_sub.add_parser("set", parents=[common_parser], help="Set a config key at workspace, global, rule, or session scope")
    p_cset.add_argument("key")
    p_cset.add_argument("value")
    p_cset.add_argument("--global", dest="is_global", action="store_true")
    p_cset.add_argument("--session", default=None)
    p_cset.add_argument("--harness", default=None)
    p_cset.add_argument("--model", default=None)
    p_cset.add_argument("--mode", default=None)
    p_cset.add_argument("--provider", default=None)
    p_cset.add_argument("--home-dir", default=None)
    p_cset.add_argument("--json", action="store_true")
    p_cset.set_defaults(func=_cmd_config)

    p_cunset = cfg_sub.add_parser("unset", parents=[common_parser], help="Remove a config key from workspace, global, rule, or session scope")
    p_cunset.add_argument("key")
    p_cunset.add_argument("--global", dest="is_global", action="store_true")
    p_cunset.add_argument("--session", default=None)
    p_cunset.add_argument("--harness", default=None)
    p_cunset.add_argument("--model", default=None)
    p_cunset.add_argument("--mode", default=None)
    p_cunset.add_argument("--provider", default=None)
    p_cunset.add_argument("--home-dir", default=None)
    p_cunset.add_argument("--json", action="store_true")
    p_cunset.set_defaults(func=_cmd_config)

    p_csnooze = cfg_sub.add_parser("snooze", parents=[common_parser], help="Snooze hook reminders for a session (e.g. 2h, 30m, 10t)")
    p_csnooze.add_argument("duration", help="Snooze duration such as '2h', '30m', '1d', or '10t'")
    p_csnooze.add_argument("--session", default="current")
    p_csnooze.add_argument("--harness", default=None)
    p_csnooze.add_argument("--home-dir", default=None)
    p_csnooze.add_argument("--json", action="store_true")
    p_csnooze.set_defaults(func=_cmd_config)

    p_cmute = cfg_sub.add_parser("mute", parents=[common_parser], help="Mute or unmute hook reminders for a session")
    p_cmute.add_argument("state", choices=["on", "off"])
    p_cmute.add_argument("--session", default="current")
    p_cmute.add_argument("--harness", default=None)
    p_cmute.add_argument("--home-dir", default=None)
    p_cmute.add_argument("--json", action="store_true")
    p_cmute.set_defaults(func=_cmd_config)

    # record
    p_rec = sub.add_parser("record", parents=[common_parser], help="Record or supersede an item in the cold vault")
    p_rec.add_argument("--kind", required=True, choices=["decision", "dead_end", "preference", "fact", "handoff"])
    p_rec.add_argument("--title", required=True)
    p_rec.add_argument("--body", required=True)
    p_rec.add_argument("--scope", default="default")
    p_rec.add_argument("--topic", default="")
    p_rec.add_argument("--importance", type=int, default=3)
    p_rec.add_argument("--half-life", type=float)
    p_rec.add_argument("--ttl-sec", type=int)
    p_rec.add_argument("--supersedes", type=int, help="Atomically supersede existing item ID")
    p_rec.add_argument("--receipt", action="append")
    p_rec.add_argument("--approved-by", default="")
    p_rec.add_argument("--json", action="store_true")
    p_rec.set_defaults(func=_cmd_record)

    # search
    p_sr = sub.add_parser("search", parents=[common_parser], help="Search active cold vault records (L1 index)")
    p_sr.add_argument("query", nargs="?", default="")
    p_sr.add_argument("--scope")
    p_sr.add_argument("--kind", choices=["decision", "dead_end", "preference", "fact", "handoff"])
    p_sr.add_argument("--topic")
    p_sr.add_argument("--include-history", action="store_true")
    p_sr.add_argument("--limit", type=int, default=10)
    p_sr.add_argument("--max-chars", type=int, default=0)
    p_sr.add_argument("--json", action="store_true")
    p_sr.set_defaults(func=_cmd_search)

    # detail
    p_dt = sub.add_parser("detail", parents=[common_parser], help="Show L2 full details for cold vault ID(s)")
    p_dt.add_argument("ids", nargs="+", type=int)
    p_dt.add_argument("--lineage", action="store_true")
    p_dt.add_argument("--json", action="store_true")
    p_dt.set_defaults(func=_cmd_detail)

    # receipt
    p_rc = sub.add_parser("receipt", parents=[common_parser], help="Zero-LLM verbatim JSONL transcript search & zoom")
    p_rc.add_argument("query", nargs="?", default="")
    p_rc.add_argument("--path", action="append", help="JSONL file or folder path (repeatable)")
    p_rc.add_argument("--harness", help="Hint harness format (antigravity|claude-code|codex|generic)")
    p_rc.add_argument("--include-tools", action="store_true")
    p_rc.add_argument("--include-injected", action="store_true")
    p_rc.add_argument("--limit", type=int, default=10)
    p_rc.add_argument("--max-chars", type=int, default=8000)
    p_rc.add_argument("--zoom", help="Zoom verbatim context as <file_path>:<line_number>")
    p_rc.add_argument("--before", type=int, default=2)
    p_rc.add_argument("--after", type=int, default=2)
    p_rc.add_argument("--json", action="store_true")
    p_rc.set_defaults(func=_cmd_receipt)

    # slim
    p_sl = sub.add_parser("slim", parents=[common_parser], help="Pack images into a numbered contact sheet or simulate W5 wire bytes")
    p_sl.add_argument("images", nargs="*", help="Input image paths for contact sheet")
    p_sl.add_argument("-o", "--output", help="Output contact sheet path (.webp or .jpg)")
    p_sl.add_argument("--cols", type=int, default=2)
    p_sl.add_argument("--max-width", type=int, default=1440)
    p_sl.add_argument("--quality", type=int, default=80)
    p_sl.add_argument("--show-filenames", action="store_true", help="Include source filenames in corner badges (default: anonymous #01/#02)")
    p_sl.add_argument("--replay-steps", type=int, default=25)
    p_sl.add_argument("--simulate", action="store_true", help="Run W5 four-modality simulator")
    p_sl.add_argument("--text-tokens", type=int, default=4000)
    p_sl.add_argument("--sim-images", type=int, default=0)
    p_sl.add_argument("--image-mib", type=float, default=2.0)
    p_sl.add_argument("--sim-videos", type=int, default=0)
    p_sl.add_argument("--video-sec", type=float, default=0.0)
    p_sl.add_argument("--video-mib", type=float, default=15.0)
    p_sl.add_argument("--sim-audios", type=int, default=0)
    p_sl.add_argument("--audio-sec", type=float, default=0.0)
    p_sl.add_argument("--audio-mib", type=float, default=4.0)
    p_sl.add_argument("--steps", type=int, default=5)
    p_sl.add_argument("--branches", type=int, default=1)
    p_sl.add_argument("--retries", type=float, default=0.1)
    p_sl.add_argument("--context-limit", type=int, default=200_000)
    p_sl.add_argument("--no-base64", action="store_true")
    p_sl.add_argument("--file-ref", action="store_true")
    p_sl.add_argument("--post-trim-mib", type=float)
    p_sl.add_argument("--json", action="store_true")
    p_sl.set_defaults(func=_cmd_slim)

    # hook
    p_hk = sub.add_parser("hook", parents=[common_parser], help="Cross-harness fail-open event-driven sentinel & SessionStart hook entrypoint")
    p_hk.add_argument(
        "--harness",
        required=True,
        choices=["antigravity", "claude-code", "cursor", "codex"],
    )
    p_hk.add_argument(
        "--event",
        default="auto",
        choices=["auto", "SessionStart", "PreInvocation", "PostInvocation", "PreCompact", "Stop", "stop"],
    )
    p_hk.add_argument(
        "--role",
        default="auto",
        choices=["auto", "coding", "orchestrator", "visual", "writing", "ops", "critic", "unresolved"],
    )
    p_hk.add_argument("--cooldown-sec", type=int, default=DEFAULT_HOOK_COOLDOWN_SEC, help=argparse.SUPPRESS)
    p_hk.add_argument("--min-turn-delta", type=int, default=DEFAULT_HOOK_MIN_TURN_DELTA, help=argparse.SUPPRESS)
    p_hk.add_argument("--max-chars", type=int, default=None)
    p_hk.add_argument("--no-cooldown", action="store_true", help="Force emit current alert state (for testing)")
    p_hk.add_argument("--home-dir", default=None, help="Override home directory (primarily for isolated testing)")
    p_hk.set_defaults(func=_cmd_hook)

    # setup
    p_set = sub.add_parser(
        "setup",
        parents=[common_parser],
        help="Guided interactive setup for humans, or one-shot non-blocking `--yes` setup for AI/CI",
    )
    p_set.add_argument(
        "--target",
        default="auto",
        help="Target harness(es): auto | all | antigravity | claude-code | codex | cursor | cline | opencode | comma-separated",
    )
    p_set.add_argument("--role", default="auto", help="Default role embedded into generated hook commands (default: auto)")
    p_set.add_argument("-y", "--yes", action="store_true", help="Non-interactive mode (accept defaults without prompting; safe for AI/CI)")
    p_set.add_argument("--no-hooks", action="store_true", help="Install Skill + MCP only; skip automatic handoff reminder hooks")
    p_set.add_argument("--no-init", action="store_true", help="Skip initializing .handoff-mem/ cold vault in current workspace")
    p_set.add_argument("--dry-run", action="store_true", help="Preview changes without writing files (non-interactive)")
    p_set.add_argument("--print-only", action="store_true", help="Print config snippets only without reading/writing files")
    p_set.add_argument("--uninstall", action="store_true", help="Safely remove only handoff-mem entries & files")
    p_set.add_argument("--no-project-mcp", action="store_true", help="For Claude Code: print CLI command instead of merging project .mcp.json")
    p_set.add_argument("--pin-workspace", action="store_true", help="Pin --workspace into global MCP & hook configs")
    p_set.add_argument("--home-dir", default=None, help="Override user home directory (for isolated testing)")
    p_set.add_argument("--force", action="store_true", help="Overwrite existing handoff-mem SKILL.md / rule / config.json files")
    p_set.add_argument("--json", action="store_true")
    p_set.set_defaults(func=_cmd_setup)

    # install
    p_in = sub.add_parser("install", parents=[common_parser], help="Safe auto-merge installer / uninstaller for AI coding harnesses")
    p_in.add_argument(
        "--target",
        default="auto",
        choices=["auto", "all", "antigravity", "claude-code", "codex", "cursor", "cline", "opencode"],
    )
    p_in.add_argument("--role", default="auto", help="Default role embedded into generated hook commands (default: auto)")
    p_in.add_argument("-i", "--interactive", action="store_true", help="Launch interactive guided setup wizard when attached to a TTY")
    p_in.add_argument("-y", "--yes", action="store_true", help="Explicitly force non-interactive mode (safe for AI/CI)")
    p_in.add_argument("--no-hooks", action="store_true", help="Install Skill + MCP only; skip automatic handoff reminder hooks")
    p_in.add_argument("--dry-run", action="store_true", help="Preview file changes without writing")
    p_in.add_argument("--print-only", action="store_true", help="Print config snippets only without reading/writing files")
    p_in.add_argument("--uninstall", action="store_true", help="Safely remove only handoff-mem entries & files")
    p_in.add_argument("--no-project-mcp", action="store_true", help="For Claude Code: print CLI command instead of merging project .mcp.json")
    p_in.add_argument("--pin-workspace", action="store_true", help="Pin --workspace into global MCP & hook configs (default: dynamic per-project)")
    p_in.add_argument("--home-dir", default=None, help="Override user home directory (for isolated testing)")
    p_in.add_argument("--force", action="store_true", help="Overwrite existing handoff-mem SKILL.md / rule files")
    p_in.add_argument("--json", action="store_true")
    p_in.set_defaults(func=_cmd_install)

    # mcp
    p_mcp = sub.add_parser("mcp", parents=[common_parser], help="Launch binary-stdio JSON-RPC 2.0 MCP Server")
    p_mcp.set_defaults(func=_cmd_mcp)

    # doctor
    p_doc = sub.add_parser("doctor", parents=[common_parser], help="Run environment, SQLite FTS5, harness integration, and hook diagnostics")
    p_doc.add_argument("--test-hook", action="store_true", help="Run isolated synthetic hook protocol self-test (Antigravity + Claude Code)")
    p_doc.add_argument("--home-dir", default=None, help="Override user home directory (for isolated testing)")
    p_doc.add_argument("--json", action="store_true")
    p_doc.set_defaults(func=_cmd_doctor)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    _ensure_utf8_stdout()
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())

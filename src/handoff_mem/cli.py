"""Command-line interface for handoff-mem."""

from __future__ import annotations

import argparse
import glob
import importlib.resources as importlib_resources
import json
import platform
import sqlite3
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from handoff_mem import __version__
from handoff_mem.adapters import (
    CLAUDE_MCP_ADD_COMMAND,
    build_clipboard_takeover,
    default_brain_dir,
    default_claude_projects_dir,
    default_codex_sessions_dir,
    generate_antigravity_mcp_config,
    generate_claude_hooks_config,
    generate_claude_mcp_config,
    generate_cline_rule_markdown,
    generate_codex_config_toml,
    generate_cursor_rule_mdc,
    generate_opencode_config,
    scan_antigravity_session,
    scan_claude_session,
    scan_codex_session,
    scan_latest_antigravity_session,
    scan_latest_claude_session,
    scan_latest_codex_session,
)
from handoff_mem.cold_db import ColdDB
from handoff_mem.handoff import (
    HandoffGateError,
    HandoffInput,
    publish_handoff,
    validate_handoff_markdown_file,
)
from handoff_mem.mcp_server import (
    main as mcp_main,
    maybe_spawn_antigravity_window,
    resolve_default_paths,
)
from handoff_mem.media_diet import MissingOptionalDependencyError, pack_contact_sheet, simulate_w5
from handoff_mem.models import SessionMetrics
from handoff_mem.policy import HARNESS_PRESETS, ROLE_POLICIES, evaluate_session
from handoff_mem.receipts import search_receipts, zoom_receipt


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
    here = Path(__file__).resolve()
    for parent in (here.parents[2], here.parents[1], Path.cwd()):
        cand = parent / "skills" / "handoff-mem" / "SKILL.md"
        if cand.exists():
            return cand.read_text(encoding="utf-8")
    try:
        pkg_file = importlib_resources.files("handoff_mem").joinpath("data", "SKILL.md")
        return pkg_file.read_text(encoding="utf-8")
    except Exception:
        return None


def _cmd_init(args: argparse.Namespace) -> int:
    ws_arg = _get_workspace(args) or "."
    ws = Path(ws_arg).expanduser().resolve()
    state_dir = ws / ".handoff-mem"
    db_arg = _get_db(args)
    db_path = Path(db_arg).expanduser() if db_arg else state_dir / "memory.sqlite3"
    hot_dir = state_dir / "hot"
    hot_dir.mkdir(parents=True, exist_ok=True)

    with ColdDB(db_path) as db:
        report = db.verify_integrity()

    cfg_path = state_dir / "config.json"
    if not cfg_path.exists() or args.force:
        _write_utf8_lf(
            cfg_path,
            json.dumps(
                {
                    "version": __version__,
                    "default_role": args.role,
                    "default_harness": args.harness,
                    "db_path": str(db_path),
                    "hot_dir": str(hot_dir),
                    "cache_ttl_sec": 300,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
        )

    out = {
        "initialized": True,
        "state_dir": str(state_dir),
        "db_path": str(db_path),
        "hot_dir": str(hot_dir),
        "integrity_ok": report.ok,
    }
    if args.json:
        _print_json(out)
    else:
        print(f"Initialized handoff-mem in {state_dir}")
        print(f"Cold vault: {db_path} (integrity={'OK' if report.ok else 'FAIL'})")
        print(f"Hot handoffs: {hot_dir}")
    return 0 if report.ok else 1


def _cmd_status(args: argparse.Namespace) -> int:
    scan_result = None
    if args.scan_path:
        h = args.harness
        if h == "antigravity":
            scan_result = scan_antigravity_session(args.scan_path)
        elif h == "claude-code":
            scan_result = scan_claude_session(args.scan_path)
        elif h == "codex":
            scan_result = scan_codex_session(args.scan_path)
        else:
            scan_result = scan_antigravity_session(args.scan_path)
    elif args.auto_scan:
        if args.harness == "antigravity":
            scan_result = scan_latest_antigravity_session()
        elif args.harness == "claude-code":
            scan_result = scan_latest_claude_session()
        elif args.harness == "codex":
            scan_result = scan_latest_codex_session()

    if scan_result is not None:
        metrics = scan_result.to_metrics(
            role=args.role,
            freeze=args.freeze,
            compact_count=args.compact_count,
            drift_count=args.drift_count,
            cache_ttl_sec=args.cache_ttl,
        )
        # Preserve EVERY explicit CLI governance signal when --auto-scan / --scan-path is used!
        if args.context_pct is not None:
            metrics.context_pct = args.context_pct
        if args.context_tokens is not None:
            metrics.context_tokens = args.context_tokens
        if args.context_limit is not None:
            metrics.context_limit = args.context_limit
        if args.turns is not None:
            metrics.effective_turns = args.turns
        if args.idle_sec is not None:
            metrics.idle_sec = args.idle_sec
        if args.w5_mib is not None:
            metrics.w5_mib = args.w5_mib
        if args.b10_mib is not None:
            metrics.b10_mib = args.b10_mib
        if args.media_count is not None:
            metrics.media_count = args.media_count
        if args.media_equiv is not None:
            metrics.media_equiv = args.media_equiv
        if args.freeze_reason is not None:
            metrics.freeze_reason = args.freeze_reason
        if args.cache_hit_ratio is not None:
            metrics.prompt_cache_hit_ratio = args.cache_hit_ratio
        if args.dynamic_state:
            metrics.depends_on_dynamic_state = True
        if args.state_age_sec:
            metrics.state_age_sec = args.state_age_sec
        if args.authority_changed:
            metrics.authority_changed = True
        if args.fact_conflict:
            metrics.critical_fact_conflict = True
        if args.version_pollution:
            metrics.confirmed_version_pollution = True
        if args.file_ref:
            metrics.file_ref_verified = True
        if args.facts_externalized:
            metrics.facts_externalized = True
        if args.params_externalized:
            metrics.params_externalized = True
        if args.checkpoint_ready:
            metrics.checkpoint_ready = True
        if args.unconfirmed_ops:
            metrics.unconfirmed_external_ops = True
        if args.review_contaminated:
            metrics.review_contaminated = True
        if args.next_step_exceeds_capacity:
            metrics.next_step_exceeds_capacity = True
        if args.unknown_telemetry:
            metrics.required_signals_unknown = True
    else:
        metrics = SessionMetrics(
            role=args.role,
            harness=args.harness,
            effective_turns=args.turns or 0,
            context_pct=args.context_pct or 0.0,
            context_tokens=args.context_tokens,
            context_limit=args.context_limit,
            b10_mib=args.b10_mib if args.b10_mib is not None else 0.0,
            media_count=args.media_count if args.media_count is not None else 0,
            media_equiv=args.media_equiv,
            w5_mib=args.w5_mib or 0.0,
            drift_count=args.drift_count,
            compact_count=args.compact_count,
            freeze=args.freeze,
            freeze_reason=args.freeze_reason,
            idle_sec=args.idle_sec or 0.0,
            cache_ttl_sec=args.cache_ttl,
            prompt_cache_hit_ratio=args.cache_hit_ratio,
            depends_on_dynamic_state=args.dynamic_state,
            state_age_sec=args.state_age_sec,
            authority_changed=args.authority_changed,
            critical_fact_conflict=args.fact_conflict,
            confirmed_version_pollution=args.version_pollution,
            file_ref_verified=True if args.file_ref else None,
            facts_externalized=args.facts_externalized,
            params_externalized=args.params_externalized,
            checkpoint_ready=args.checkpoint_ready,
            unconfirmed_external_ops=args.unconfirmed_ops,
            review_contaminated=args.review_contaminated,
            next_step_exceeds_capacity=args.next_step_exceeds_capacity,
            required_signals_unknown=args.unknown_telemetry,
        )

    decision = evaluate_session(metrics)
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
        print(f"Cache: {decision.cache_state.upper()} (remaining: {decision.cache_remaining_sec:.0f}s)")
        for r in decision.reasons:
            print(f"  * {r}")
        for s in decision.suggestions:
            print(f"  -> {s}")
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

    # Check if compact list fits untouched
    full_compact = json.dumps(dicts, ensure_ascii=False)
    if len(full_compact) <= max_chars:
        return full_compact

    # Assemble item-by-item inside a valid JSON envelope with truncated/omitted_count metadata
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
        )

    if args.json:
        payload = result.to_dict()
        payload["revision"] = hi.revision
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
        if spawn_info is not None:
            status_msg = spawn_info.get("spawn_status", "spawned")
            conv_id = spawn_info.get("conversation_id", "")
            extra = f" -> conversation_id={conv_id} (pinned={spawn_info.get('pinned')})" if conv_id else ""
            print(f"spawn_status: {status_msg}{extra}")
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
                )
            )
    return 0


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


def _cmd_install(args: argparse.Namespace) -> int:
    targets = (
        ["antigravity", "claude-code", "codex", "cursor", "cline", "opencode"]
        if args.target == "all"
        else [args.target]
    )
    ws_arg = _get_workspace(args) or "."
    ws = Path(ws_arg).expanduser().resolve()
    skill_text = _load_bundled_skill_text()
    actions: List[Dict[str, Any]] = []

    for tgt in targets:
        if tgt == "antigravity":
            skill_dst = Path.home() / ".agents" / "skills" / "handoff-mem" / "SKILL.md"
            if skill_text is not None and (args.force or not skill_dst.exists()):
                if not args.dry_run:
                    _write_utf8_lf(skill_dst, skill_text)
                actions.append({"target": tgt, "action": "install_skill", "path": str(skill_dst)})
            else:
                actions.append(
                    {
                        "target": tgt,
                        "action": "skip_existing_skill" if skill_dst.exists() else "skill_source_not_found",
                        "path": str(skill_dst),
                    }
                )
            actions.append(
                {
                    "target": tgt,
                    "action": "mcp_snippet",
                    "target_path": "~/.gemini/antigravity/mcp_config.json",
                    "note": "Zero-intrusion mode: merge snippet into your Antigravity mcp_config.json.",
                    "snippet": generate_antigravity_mcp_config(),
                }
            )
        elif tgt == "claude-code":
            actions.append(
                {
                    "target": tgt,
                    "action": "mcp_registration",
                    "target_path": ".mcp.json (or run CLI: " + CLAUDE_MCP_ADD_COMMAND + ")",
                    "note": (
                        "Zero-intrusion mode: register MCP via `claude mcp add` or project .mcp.json "
                        "(do NOT put mcpServers in ~/.claude/settings.json)."
                    ),
                    "cli_command": CLAUDE_MCP_ADD_COMMAND,
                    "snippet": generate_claude_mcp_config(),
                }
            )
            actions.append(
                {
                    "target": tgt,
                    "action": "hooks_snippet",
                    "target_path": "~/.claude/settings.json",
                    "note": "Zero-intrusion mode: merge hooks-only block into ~/.claude/settings.json (never writes CLAUDE.md into subdirs).",
                    "snippet": generate_claude_hooks_config(),
                }
            )
        elif tgt == "codex":
            actions.append(
                {
                    "target": tgt,
                    "action": "codex_config_toml",
                    "target_path": "~/.codex/config.toml (or .codex/config.toml)",
                    "note": "Zero-intrusion mode: merge into your Codex CLI config.toml to protect the 272K tier.",
                    "snippet": generate_codex_config_toml(),
                }
            )
        elif tgt == "cursor":
            rule_path = ws / ".cursor" / "rules" / "handoff-mem.mdc"
            rule_content = generate_cursor_rule_mdc()
            if args.force or not rule_path.exists():
                if not args.dry_run:
                    _write_utf8_lf(rule_path, rule_content)
                actions.append(
                    {
                        "target": tgt,
                        "action": "write_cursor_rule",
                        "path": str(rule_path),
                        "target_path": str(rule_path),
                        "snippet": rule_content,
                    }
                )
            else:
                actions.append(
                    {
                        "target": tgt,
                        "action": "skip_existing",
                        "path": str(rule_path),
                        "target_path": str(rule_path),
                        "snippet": rule_content,
                    }
                )
        elif tgt == "cline":
            actions.append(
                {
                    "target": tgt,
                    "action": "cline_rules_snippet",
                    "target_path": ".clinerules/handoff-mem.md",
                    "note": "Zero-intrusion mode: copy into your Cline custom instructions or .clinerules/.",
                    "snippet": generate_cline_rule_markdown(),
                }
            )
        elif tgt == "opencode":
            actions.append(
                {
                    "target": tgt,
                    "action": "opencode_mcp_snippet",
                    "target_path": "opencode.json",
                    "note": "Zero-intrusion mode: merge into your opencode.json MCP config.",
                    "snippet": generate_opencode_config(),
                }
            )

    if args.json:
        _print_json({"dry_run": args.dry_run, "actions": actions})
    else:
        print(
            "[Zero-Intrusion Mode] handoff-mem never modifies your existing global config files "
            "or injects CLAUDE.md into project subdirectories."
        )
        for act in actions:
            print(f"\n=== [{act['target']}] {act['action']} ===")
            if "path" in act:
                prefix = "Would write" if args.dry_run else "Path"
                print(f"{prefix}: {act['path']}")
            if "target_path" in act and act.get("target_path") != act.get("path"):
                print(f"Suggested file: {act['target_path']}")
            if "note" in act:
                print(f"Note: {act['note']}")
            if "snippet" in act:
                snip = act["snippet"]
                print("--- Copy-paste snippet ---")
                if isinstance(snip, (dict, list)):
                    print(json.dumps(snip, ensure_ascii=False, indent=2))
                else:
                    print(str(snip).rstrip())
                print("--------------------------")
    return 0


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
    db_path, hot_dir = resolve_default_paths(workspace=_get_workspace(args), db=_get_db(args))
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

    harnesses_detected = {
        "antigravity": default_brain_dir().exists(),
        "claude-code": default_claude_projects_dir().exists(),
        "codex": default_codex_sessions_dir().exists(),
    }

    report = {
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
        "roles_available": sorted(ROLE_POLICIES.keys()),
        "harness_presets": sorted(HARNESS_PRESETS.keys()),
    }

    ok = fts5_ok and (db_report is None or bool(db_report.get("ok")))
    if args.json:
        _print_json(report)
    else:
        print(f"handoff-mem v{__version__} doctor ({'OK' if ok else 'ISSUES FOUND'})")
        print(f"  Python: {report['python']} | SQLite: {report['sqlite']} | FTS5: {fts5_ok}")
        print(f"  Pillow (optional for slim): {report['pillow_optional']}")
        print(f"  Cold DB: {db_path} (exists={db_path.exists()})")
        if db_report is not None:
            print(f"  Cold DB integrity: {'OK' if db_report['ok'] else 'FAIL'} {db_report['stats']}")
        print(f"  Detected harnesses: {harnesses_detected}")
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    # Shared parent parser with SUPPRESS defaults so --workspace / --db work before OR after subcommands!
    common_parser = argparse.ArgumentParser(add_help=False)
    common_parser.add_argument("--db", default=argparse.SUPPRESS, help="Override SQLite cold vault path")
    common_parser.add_argument(
        "--workspace", default=argparse.SUPPRESS, help="Override workspace directory (default: cwd)"
    )

    parser = argparse.ArgumentParser(
        prog="handoff-mem",
        description="Cache-aware session governance, state-machine cold vault, and lossless handoffs.",
        parents=[common_parser],
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    sub = parser.add_subparsers(dest="command", required=True)

    # init
    p_init = sub.add_parser("init", parents=[common_parser], help="Initialize .handoff-mem cold vault and config")
    p_init.add_argument("--role", default="coding", help="Default role profile")
    p_init.add_argument("--harness", default="antigravity", help="Default harness preset")
    p_init.add_argument("--force", action="store_true", help="Overwrite config.json")
    p_init.add_argument("--json", action="store_true")
    p_init.set_defaults(func=_cmd_init)

    # status
    p_st = sub.add_parser("status", parents=[common_parser], help="Evaluate 4D session health & Prompt Cache window")
    p_st.add_argument("--role", default="coding")
    p_st.add_argument("--harness", default="antigravity")
    p_st.add_argument("--turns", type=int)
    p_st.add_argument("--context-pct", type=float)
    p_st.add_argument("--context-tokens", type=int)
    p_st.add_argument("--context-limit", type=int)
    p_st.add_argument("--b10-mib", type=float, default=None)
    p_st.add_argument("--media-count", type=int, default=None)
    p_st.add_argument("--media-equiv", type=float)
    p_st.add_argument("--w5-mib", type=float)
    p_st.add_argument("--drift-count", type=int, default=0)
    p_st.add_argument("--compact-count", type=int, default=0)
    p_st.add_argument("--freeze", "--freeze-zone", dest="freeze", action="store_true")
    p_st.add_argument("--freeze-reason")
    p_st.add_argument("--idle-sec", type=float)
    p_st.add_argument("--cache-ttl", type=int)
    p_st.add_argument("--cache-hit-ratio", type=float)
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
    p_ho.add_argument("--verify-paths", action="store_true")
    p_ho.add_argument("--persist-decisions", action="store_true")
    p_ho.add_argument("--dry-run", action="store_true")
    p_ho.add_argument("--spawn", action="store_true", help="Spawn a pinned takeover window on Antigravity (gracefully degrades if env absent)")
    p_ho.add_argument("--spawn-title", help="Custom title for spawned takeover conversation")
    p_ho.add_argument("--spawn-model", default="pro", help="Model hint for spawned takeover conversation (default: pro)")
    p_ho.add_argument("--clipboard-text", action="store_true")
    p_ho.add_argument("--json", action="store_true")
    p_ho.set_defaults(func=_cmd_handoff)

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

    # install
    p_in = sub.add_parser("install", parents=[common_parser], help="Zero-intrusion install / config snippets for harnesses")
    p_in.add_argument(
        "--target",
        default="all",
        choices=["all", "antigravity", "claude-code", "codex", "cursor", "cline", "opencode"],
    )
    p_in.add_argument("--dry-run", action="store_true")
    p_in.add_argument("--force", action="store_true")
    p_in.add_argument("--json", action="store_true")
    p_in.set_defaults(func=_cmd_install)

    # mcp
    p_mcp = sub.add_parser("mcp", parents=[common_parser], help="Launch binary-stdio JSON-RPC 2.0 MCP Server")
    p_mcp.set_defaults(func=_cmd_mcp)

    # doctor
    p_doc = sub.add_parser("doctor", parents=[common_parser], help="Run environment, SQLite FTS5, and cold vault diagnostics")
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

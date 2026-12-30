"""Factory-style handoff continuity probes & full v0.3.1 acceptance suite (P0-1..P0-3, P1-1..P1-2)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List

import pytest

from handoff_mem.adapters import scan_antigravity_session, scan_claude_session, scan_codex_session
from handoff_mem.cli import main
from handoff_mem.cold_db import ColdDB
from handoff_mem.config import resolve_effective_policy, update_config_key
from handoff_mem.handoff import (
    HandoffGateError,
    HandoffInput,
    extract_artifact_trail,
    publish_handoff,
    reconcile_constraints,
    render_bootstrap_prompt,
    render_handoff_markdown,
    render_pointer_seed,
    render_preference_card,
    validate_handoff,
    validate_handoff_markdown_file,
)
from handoff_mem.hooks import _build_alert_message, run_hook_event
from handoff_mem.mcp_server import HandoffMemMCPServer
from handoff_mem.models import Action, MediaEvidenceLevel, Phase, SessionMetrics, Zone
from handoff_mem.notifications import NotificationDecision
from handoff_mem.policy import evaluate_session
from handoff_mem.runtime import evaluate_runtime_session


def _write_jsonl(path: Path, rows: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# 1. [P0-1] target_session identity binding: spawn auto-bind, CLI bind, Step-0 auto-bind
# ---------------------------------------------------------------------------


def test_v031_p0_1_target_session_binding_spawn_bind_and_step0_auto_recovery(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    ws = tmp_path / "studio_ws"
    home = tmp_path / "home"
    ws.mkdir()
    home.mkdir()
    db_path = ws / ".handoff-mem" / "memory.sqlite3"
    hot_dir = ws / ".handoff-mem" / "hot"

    # Publish two departmental handoffs: HQ (orchestrator / studio-hq) and OPS (ops / infra-ops)
    with ColdDB(db_path) as db:
        ho_hq = publish_handoff(
            HandoffInput(
                scope="studio-hq",
                task_id="hq-control",
                role="orchestrator",
                source_session="conv-hq-v1",
                workspace=str(ws),
                goal="Coordinate multi-studio delivery milestones",
                live_facts=["Milestone A verified"],
                locked_decisions=[{"decision": "Keep studio-hq as control plane only"}],
                file_locators=[{"path": "docs/roster.md"}],
                next_step="Review studio status board and dispatch next task",
            ),
            hot_dir=hot_dir,
            cold_db=db,
        )
        ho_ops = publish_handoff(
            HandoffInput(
                scope="infra-ops",
                task_id="ops-shuttle",
                role="ops",
                source_session="conv-ops-v1",
                workspace=str(ws),
                goal="Maintain cross-host SSH and remote mount automation",
                live_facts=["All 3 nodes reachable"],
                locked_decisions=[{"decision": "Both humans and AI agents must run shuttle commands"}],
                file_locators=[{"path": "scripts/shuttle.sh"}],
                next_step="Verify mount health on secondary host",
            ),
            hot_dir=hot_dir,
            cold_db=db,
        )

    # 1A. `handoff-mem spawn` auto-binds newly spawned `conv-hq-v2` as target_session!
    state: Dict[str, Dict[str, Any]] = {
        "conv-hq-v1": {"id": "conv-hq-v1", "metadata": {"projectId": "p1"}, "annotations": {"pinned": True, "title": "HQ v1", "tags": []}}
    }

    def fake_rpc(addr: str, endpoint: str, payload: Dict[str, Any], token: str) -> Dict[str, Any]:
        if endpoint.endswith("/GetConversation"):
            return state[payload["conversationId"]]
        if endpoint.endswith("/CreateConversation"):
            state["conv-hq-v2"] = {"id": "conv-hq-v2", "annotations": {"pinned": False, "tags": []}}
            return {"conversation": state["conv-hq-v2"]}
        if endpoint.endswith("/UpdateConversation"):
            state[payload["conversationId"]]["annotations"].update(payload["annotations"])
            return state[payload["conversationId"]]
        return {}

    import handoff_mem.adapters.antigravity as agy_mod

    monkeypatch.setattr(agy_mod, "_rpc_post", fake_rpc)
    monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", "127.0.0.1:41999")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "tok-v031")
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", "conv-hq-v1")

    rc_sp = main(["spawn", "--workspace", str(ws), "--home-dir", str(home), "--snapshot", ho_hq.snapshot_path, "--json"])
    assert rc_sp == 0
    sp_out = json.loads(capsys.readouterr().out)
    assert sp_out["conversation_id"] == "conv-hq-v2"
    assert sp_out["session_bound"] is True
    assert sp_out["bound_role"] == "orchestrator"
    assert sp_out["bound_scope"] == "studio-hq"

    pol_hq2 = resolve_effective_policy(workspace=ws, home_dir=home, session_id="conv-hq-v2")
    assert pol_hq2.role == "orchestrator"
    assert pol_hq2.role_source == "handoff_binding:target_session"
    assert pol_hq2.scope == "studio-hq"
    assert pol_hq2.scope_source == "handoff_binding:target_session"

    # 1B. Manual `handoff-mem bind --handoff-id <id> --session conv-ops-v2` binds OPS-v2 cleanly!
    rc_bind = main(["bind", "--workspace", str(ws), "--handoff-id", ho_ops.handoff_id, "--session", "conv-ops-v2", "--json"])
    assert rc_bind == 0
    bind_out = json.loads(capsys.readouterr().out)
    assert bind_out["ok"] is True
    assert bind_out["binding"]["role"] == "ops"
    assert bind_out["binding"]["scope"] == "infra-ops"

    pol_ops2 = resolve_effective_policy(workspace=ws, home_dir=home, session_id="conv-ops-v2")
    assert pol_ops2.role == "ops"
    assert pol_ops2.scope == "infra-ops"

    # 1C. Step-0 automatic binding when a human pastes the pointer seed into a brand-new window!
    conv_step0 = tmp_path / "brain" / "conv-step0-pasted"
    _write_jsonl(
        conv_step0 / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {"type": "USER_INPUT", "content": ho_ops.pointer_seed},
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-xhigh",
                "input_tokens": 5_000,
                "cache_read_tokens": 50_000,
                "created_at": "2026-12-30T08:00:00Z",
            },
        ],
    )
    scan_s0 = scan_antigravity_session(conv_step0)
    assert scan_s0.detected_handoff_id == ho_ops.handoff_id
    dec_s0, _, pol_s0 = evaluate_runtime_session(scan=scan_s0, workspace=ws, home_dir=home)
    assert pol_s0.role == "ops"
    assert pol_s0.scope == "infra-ops"
    assert dec_s0.role == "ops"

    # Step-0 auto-detection also works on Claude Code and Codex CLI transcripts
    cc_s0 = tmp_path / "cc_step0.jsonl"
    _write_jsonl(cc_s0, [{"type": "user", "message": {"role": "user", "content": ho_hq.pointer_seed}}])
    assert scan_claude_session(cc_s0).detected_handoff_id == ho_hq.handoff_id

    cdx_s0 = tmp_path / "cdx_step0.jsonl"
    _write_jsonl(cdx_s0, [{"type": "event_msg", "payload": {"type": "user_message", "text": ho_hq.pointer_seed}}])
    assert scan_codex_session(cdx_s0).detected_handoff_id == ho_hq.handoff_id


# ---------------------------------------------------------------------------
# 2. [P0-1] Multi-department SessionStart Scope-First: zero cross-department leaks
# ---------------------------------------------------------------------------


def test_v031_p0_1_session_start_scope_first_zero_cross_department_leak(tmp_path: Path) -> None:
    ws = tmp_path / "shared_studio"
    home = tmp_path / "home"
    ws.mkdir()
    home.mkdir()
    db_path = ws / ".handoff-mem" / "memory.sqlite3"
    hot_dir = ws / ".handoff-mem" / "hot"

    with ColdDB(db_path) as db:
        db.record(kind="decision", scope="studio-hq", title="HQ governance rule", body="Control plane only", importance=5)
        db.record(kind="dead_end", scope="studio-hq", title="HQ avoid manual edits", body="Never edit prod directly", importance=5)
        db.record(kind="decision", scope="infra-ops", title="OPS tunnel rule", body="Keep encrypted tunnel active", importance=5)
        db.record(kind="dead_end", scope="infra-ops", title="OPS avoid legacy relay", body="Never touch `legacy-relay-01`", importance=5)
        ho_hq = publish_handoff(
            HandoffInput(
                scope="studio-hq",
                task_id="hq-1",
                role="orchestrator",
                source_session="s-hq-1",
                goal="HQ control",
                live_facts=["HQ active"],
                locked_decisions=[{"decision": "HQ governance rule"}],
                file_locators=[{"path": "hq.md"}],
                next_step="Check roster",
            ),
            hot_dir=hot_dir,
            cold_db=db,
        )
        db.bind_handoff_session(handoff_id=ho_hq.handoff_id, target_session="s-hq-2")

    # Unbound session in multi-scope workspace -> SessionStart MUST stay strictly silent `{}`!
    unbound_out = run_hook_event(
        "antigravity",
        {
            "hookEventName": "SessionStart",
            "conversationId": "s-brand-new-unbound",
            "rootConversationId": "s-brand-new-unbound",
            "workspacePaths": [str(ws)],
        },
        home_dir=home,
    )
    assert unbound_out == {}

    # Bound HQ-v2 session -> SessionStart injects ONLY [studio-hq] records, ZERO infra-ops leaks!
    hq_out = run_hook_event(
        "antigravity",
        {
            "hookEventName": "SessionStart",
            "conversationId": "s-hq-2",
            "rootConversationId": "s-hq-2",
            "workspacePaths": [str(ws)],
        },
        home_dir=home,
    )
    hq_msg = hq_out["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "[studio-hq]" in hq_msg
    assert "HQ governance rule" in hq_msg
    assert "OPS tunnel rule" not in hq_msg
    assert "infra-ops" not in hq_msg


# ---------------------------------------------------------------------------
# 3. [P0-2] Cross-role hard block against empty/blank/mistyped preferences & confirmed=False parity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("role_name", ["orchestrator", "ops", "coding", "writing", "visual", "critic"])
def test_v031_p0_2_empty_and_malformed_preferences_hard_blocked_across_all_roles(role_name: str) -> None:
    def _mk(prefs: List[Any], traces: List[Any] = ()) -> HandoffInput:
        return HandoffInput(
            scope="sec-check",
            task_id="t-pref",
            role=role_name,
            source_session="sess-1",
            goal="Verify strict preference validation",
            live_facts=["Verified live"],
            locked_decisions=[{"decision": "Block malformed preferences"}],
            file_locators=[{"path": "src/handoff_mem/handoff.py"}],
            preferences=prefs,
            correction_traces=list(traces),
            style_anchors=["Keep tone direct and concise."] if role_name == "writing" else [],
            next_step="Run verification suite",
        )

    # Empty dict {} (the exact bug that previously emitted blank P-001 / P-002 lines!)
    v_empty = validate_handoff(_mk([{}, {}]))
    assert v_empty.passed is False
    assert v_empty.gates["G5"].passed is False

    # Whitespace-only text
    v_blank = validate_handoff(_mk([{"text": "   \t  "}]))
    assert v_blank.passed is False
    assert v_blank.gates["G5"].passed is False

    # Mistyped key name (e.g. "preference" instead of "text")
    v_badkey = validate_handoff(_mk([{"preference": "Be concise"}]))
    assert v_badkey.passed is False
    assert v_badkey.gates["G5"].passed is False

    # Empty correction_trace {}
    v_ct = validate_handoff(_mk([], traces=[{}]))
    assert v_ct.passed is False
    assert v_ct.gates["G5"].passed is False

    # Preference card confirmed default MUST strictly be False (`- [ ]`), matching snapshot body!
    card = render_preference_card([{"text": "Lead with conclusion first", "scope": "long-term"}])
    assert "- [ ] (long-term) Lead with conclusion first" in card
    assert "- [x]" not in card


# ---------------------------------------------------------------------------
# 4. [P0-2] handoff-v2 natural prose, Artifact Trail, Browser State + secret block,
#           reconcile_constraints(), global rule dump block, v1 compat & legacy SQLite migration
# ---------------------------------------------------------------------------


def test_v031_p0_2_handoff_v2_artifact_trail_browser_state_reconcile_and_v1_compat(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "proj"
    ws.mkdir()
    db_path = ws / ".handoff-mem" / "memory.sqlite3"
    hot_dir = ws / ".handoff-mem" / "hot"

    # Legacy SQLite DB migration test: create a v0.3.0 DB WITHOUT `handoff_sessions` table, then open ColdDB
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with ColdDB(db_path) as db:
        db._conn.execute("DROP TABLE handoff_sessions")
    # Re-open ColdDB -> seamlessly recreates `handoff_sessions` via CREATE TABLE IF NOT EXISTS!
    with ColdDB(db_path) as db:
        assert db.verify_integrity().ok is True
        c1 = db.record(
            kind="dead_end",
            scope="design-ops",
            title="Never export slide decks via `legacy-ppt-builder`",
            body="Rejected `legacy-ppt-builder` because layout looks stiff.",
            importance=5,
        )
        c2 = db.record(
            kind="decision",
            scope="design-ops",
            title="Store curated portrait assets in `assets/curated_portraits/`",
            body="All selected character renders live in `assets/curated_portraits/`.",
            importance=5,
        )

    # Create a real Antigravity transcript to test programmatic Artifact Trail extraction
    conv = tmp_path / "brain" / "sess-trail-01"
    _write_jsonl(
        conv / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {"type": "USER_INPUT", "content": "整理精选人物图目录并跑检查"},
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon",
                "tool_calls": [
                    {"id": "t1", "name": "read_file", "arguments": json.dumps({"Path": str(ws / "assets" / "curated_portraits" / "hero_01.png")})},
                    {"id": "t2", "name": "edit_file", "arguments": json.dumps({"Path": str(ws / "scripts" / "render_gallery.py")})},
                    {"id": "t3", "name": "run_command", "arguments": json.dumps({"CommandLine": "python scripts/render_gallery.py --check"})},
                ],
            },
        ],
    )
    trail = extract_artifact_trail(conv, workspace=ws)
    trail_vals = [t["value"] for t in trail]
    assert any("assets/curated_portraits" in v for v in trail_vals)
    assert any("scripts/render_gallery.py" in v for v in trail_vals)
    assert any("render_gallery.py --check" in v for v in trail_vals)

    # Publish Chinese handoff-v2 with browser_state, correction_traces, programmatic scan_path,
    # intentionally omitting c1 (`legacy-ppt-builder`) first to verify reconcile_constraints detects missing constraint!
    with ColdDB(db_path) as db:
        hi_miss = HandoffInput(
            scope="design-ops",
            task_id="gallery-launch",
            role="orchestrator",
            source_session="sess-trail-01",
            workspace=str(ws),
            goal="完成专题画廊页面交付",
            user_intent="给外部读者和创作者直接浏览高清人物画廊，不是内部汇报材料",
            acceptance_criteria=["移动端和桌面端均可流畅预览", "不含任何 PPT 风格卡片"],
            live_facts=["精选人物图已归档到 assets/curated_portraits/"],
            locked_decisions=[{"decision": "所有精选人物图统一存放在 assets/curated_portraits/"}],
            file_locators=[{"path": "scripts/render_gallery.py", "purpose": "gallery generator"}],
            browser_state={
                "active_url": "https://studio.example.com/gallery/draft/42",
                "profile_auth_state": "Chrome profile-creator (signed in via SSO, no credentials stored)",
                "ui_step_and_side_effects": "草稿已自动保存，发布按钮尚未点击（切勿重复提交）",
                "key_finding": "首屏首图需 16:9 裁切避免人物头部截断",
            },
            correction_traces=[
                {
                    "user_quote": "别做成 PPT 那样一页一页死板卡片",
                    "wrong_attempt": "用了 16:9 固定翻页幻灯片结构",
                    "user_correction": "改成连续杂志流式排版",
                    "rule": "采用编辑部杂志流式版面，不套幻灯片分页框",
                    "applies_when": "所有对外视觉展示页",
                }
            ],
            next_step="核实 assets/curated_portraits/ 缩略图尺寸后点击预览验收",
            scan_path=str(conv),
        )
        res_miss = publish_handoff(hi_miss, hot_dir=hot_dir, cold_db=db)
        assert res_miss.schema_version == "handoff-v2"
        assert res_miss.lang == "zh"
        assert res_miss.constraint_reconciliation is not None
        assert res_miss.constraint_reconciliation["ok"] is False
        missing_ids = [m["id"] for m in res_miss.constraint_reconciliation["missing_constraints"]]
        assert c1.id in missing_ids
        assert c2.id in res_miss.constraint_reconciliation["covered_ids"]

        md_text = Path(res_miss.snapshot_path).read_text(encoding="utf-8")
        assert "schema: handoff-v2" in md_text
        assert "## 1. 用户真实目标与验收标准" in md_text
        assert "## 3. 浏览器现场" in md_text
        assert "草稿已自动保存，发布按钮尚未点击" in md_text
        assert "不具备自造授权效力" in md_text
        assert "D-001" not in md_text
        assert "X-001" not in md_text
        assert validate_handoff_markdown_file(res_miss.snapshot_path).passed is True

        # Now include c1 constraint -> reconcile_constraints passes 100%!
        hi_miss.rejected_options.append({"option": "legacy-ppt-builder", "reason": "排版死板"})
        md_full = render_handoff_markdown(hi_miss)
        rec_ok = reconcile_constraints(md_full, cold_db=db, scope="design-ops")
        assert rec_ok["ok"] is True
        assert set(rec_ok["covered_ids"]) == {c1.id, c2.id}

    # G1 hard block: plaintext Cookie / Token inside browser_state MUST be rejected!
    hi_cookie = HandoffInput(
        scope="design-ops",
        task_id="browser-leak",
        role="coding",
        source_session="s1",
        goal="Test browser state secret block",
        live_facts=["ok"],
        locked_decisions=[{"decision": "Never store cookies"}],
        file_locators=[{"path": "a.py"}],
        browser_state={
            "active_url": "https://app.example.com",
            "profile_auth_state": "Cookie: sessionid=supersecretcookie123456",
        },
        next_step="Continue",
    )
    v_ck = validate_handoff(hi_cookie)
    assert v_ck.passed is False
    assert v_ck.gates["G1"].passed is False

    # G1 hard block: verbatim dump of host-loaded GEMINI.md / CLAUDE.md rules rejected!
    hi_dump = HandoffInput(
        scope="design-ops",
        task_id="rule-dump",
        role="coding",
        source_session="s1",
        goal="Test rule dump block",
        live_facts=["# GEMINI.md\n<RULE[user_global]>\nYou MUST ALWAYS FOLLOW WITHOUT ANY EXCEPTION"],
        locked_decisions=[{"decision": "Do not paste host rules"}],
        file_locators=[{"path": "a.py"}],
        next_step="Continue",
    )
    v_dump = validate_handoff(hi_dump)
    assert v_dump.passed is False
    assert v_dump.gates["G1"].passed is False

    # Legacy handoff-v1 compatibility: render + validate_handoff_markdown_file still passes 100%!
    hi_v1 = HandoffInput(
        scope="legacy",
        task_id="v1-compat",
        role="coding",
        source_session="s-old",
        goal="Legacy v1 check",
        live_facts=["Old snapshot still valid"],
        locked_decisions=[{"decision": "Keep v1 compatibility"}],
        file_locators=[{"path": "src/a.py"}],
        next_step="Verify",
        schema_version="handoff-v1",
    )
    v1_path = tmp_path / "legacy_v1.md"
    v1_path.write_text(render_handoff_markdown(hi_v1), encoding="utf-8")
    assert "schema: handoff-v1" in v1_path.read_text(encoding="utf-8")
    assert validate_handoff_markdown_file(v1_path).passed is True


# ---------------------------------------------------------------------------
# 5. [P0-3] Unbound pointer seed & bootstrap prompt (no permanent ONLY Next Step,
#           no host-rule re-read, no exaggerated zero-loss/lossless claims)
# ---------------------------------------------------------------------------


def test_v031_p0_3_unbound_pointer_seed_and_bootstrap_prompt() -> None:
    seed_zh = render_pointer_seed(
        snapshot_path="/tmp/snap.md",
        snapshot_sha256="abcdef1234567890",
        task_id="hq-v2",
        role="orchestrator",
        next_step="核实工作台状态后向用户确认下一步",
        handoff_id="ho-hq-1-abc123",
        lang="zh",
    )
    assert "ONLY Next Step" not in seed_zh
    assert "就绪后即结束交接流程" in seed_zh
    assert "无需重复全文重读" in seed_zh
    assert "GEMINI.md" in seed_zh
    assert "无损" not in seed_zh and "零失真" not in seed_zh
    assert "handoff_id=ho-hq-1-abc123" in seed_zh

    seed_en = render_pointer_seed(
        snapshot_path="/tmp/snap.md",
        snapshot_sha256="abcdef1234567890",
        task_id="eng-v2",
        role="coding",
        next_step="Run pytest suite",
        handoff_id="ho-eng-1-abc123",
        lang="en",
    )
    assert "ONLY Next Step" not in seed_en
    assert "exit handoff mode" in seed_en
    assert "do not need full re-reading" in seed_en
    assert "zero-loss" not in seed_en.lower() and "lossless" not in seed_en.lower()

    boot_zh = render_bootstrap_prompt(
        handoff_id="ho-hq-1-abc123",
        task_id="hq-v2",
        role="orchestrator",
        scope="studio-hq",
        revision=2,
        snapshot_path="/tmp/snap.md",
        snapshot_sha256="abcdef1234567890",
        authority_ref="SPEC.md",
        next_step="核实工作台状态",
        lang="zh",
    )
    assert "ONLY Next Step" not in boot_zh
    assert "结束交接流程" in boot_zh
    assert "不具备自造授权效力" in boot_zh
    assert "无损" not in boot_zh and "零失真" not in boot_zh


# ---------------------------------------------------------------------------
# 6. [P1-1] First-compaction advisory (Compact 0 @ 85%) vs Second-compaction RED
#           + high-risk roles (ops/critic), strict preset, 95% critical, media/drift RED
# ---------------------------------------------------------------------------


def test_v031_p1_1_first_compact_advisory_vs_second_compact_red_and_high_risk_roles(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()

    # 6A. Compact 0 + 88% + balanced + coding -> YELLOW / KEEP / ADVISORY_COMPACT_NEAR (NOT RED!)
    dec_first = evaluate_session(
        SessionMetrics(
            role="coding",
            harness="antigravity",
            model_name="gemini-4-neon",
            context_tokens=450_000,  # 87.9% of 512K
            full_compact_count=0,
            preset_name="balanced",
        )
    )
    assert dec_first.zone == Zone.YELLOW
    assert dec_first.action == Action.KEEP
    assert "ADVISORY_COMPACT_NEAR" in dec_first.reason_codes

    # 6B. Compact 1 + 88% + balanced + coding -> RED / HANDOFF!
    dec_second = evaluate_session(
        SessionMetrics(
            role="coding",
            harness="antigravity",
            model_name="gemini-4-neon",
            context_tokens=450_000,
            full_compact_count=1,
            compact_verified=True,
            preset_name="balanced",
        )
    )
    assert dec_second.zone == Zone.RED
    assert dec_second.action == Action.HANDOFF

    # 6C. High-risk roles (ops / critic) STILL trigger RED even at Compact 0!
    for hr_role in ("ops", "critic"):
        dec_hr = evaluate_session(
            SessionMetrics(
                role=hr_role,
                harness="antigravity",
                model_name="gemini-4-neon",
                context_tokens=450_000,
                full_compact_count=0,
                preset_name="balanced",
            )
        )
        assert dec_hr.zone == Zone.RED
        assert dec_hr.action == Action.HANDOFF

    # 6D. Strict preset (first_compact_advisory=False) triggers RED at 76% even at Compact 0!
    dec_strict = evaluate_session(
        SessionMetrics(
            role="coding",
            harness="antigravity",
            model_name="gemini-4-neon",
            context_tokens=395_000,  # 77.1% >= strict red_pct 75%
            full_compact_count=0,
            preset_name="strict",
        )
    )
    assert dec_strict.zone == Zone.RED
    assert dec_strict.action == Action.HANDOFF

    # 6E. Critical 95% ALWAYS triggers RED even at Compact 0!
    dec_crit = evaluate_session(
        SessionMetrics(
            role="coding",
            harness="antigravity",
            model_name="gemini-4-neon",
            context_tokens=490_000,  # 95.7%
            full_compact_count=0,
            preset_name="balanced",
        )
    )
    assert dec_crit.zone == Zone.RED
    assert "CRITICAL_MILESTONE" in dec_crit.reason_codes

    # 6F. Measured media RED forces RED even at Compact 0!
    dec_media = evaluate_session(
        SessionMetrics(
            role="visual",
            harness="antigravity",
            model_name="gemini-4-neon",
            context_tokens=450_000,
            full_compact_count=0,
            media_count=8,
            b10_mib=40.0,
            w5_mib=90.0,
            media_evidence_level=MediaEvidenceLevel.MEASURED.value,
        )
    )
    assert dec_media.zone == Zone.RED

    # 6G. End-to-end Hook notification state machine: 70% YELLOW -> 88% FIRST_COMPACT_ADVISORY (fires once, silent next turn!)
    conv = tmp_path / "brain" / "sess-adv-flow"
    t_path = conv / ".system_generated" / "logs" / "transcript.jsonl"
    payload = {
        "hookEventName": "PreInvocation",
        "conversationId": "sess-adv-flow",
        "rootConversationId": "sess-adv-flow",
        "artifactDirectoryPath": str(conv),
        "workspacePaths": [str(ws)],
    }

    # Step 1: 72% (370K/512K) -> YELLOW heads-up once
    _write_jsonl(
        t_path,
        [
            {"type": "USER_INPUT", "content": "继续整理脚本"},
            {"type": "PLANNER_RESPONSE", "model": "gemini-4-neon", "input_tokens": 10_000, "cache_read_tokens": 360_000},
        ],
    )
    out_72 = run_hook_event("antigravity", payload, home_dir=tmp_path)
    assert "injectSteps" in out_72
    msg_72 = out_72["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "现在接着干就行" in msg_72

    # Step 2: 88% (450K/512K, Compact 0) -> FIRST_COMPACT_ADVISORY fires ONCE with plain Chinese advisory (NOT RED!)
    _write_jsonl(
        t_path,
        [
            {"type": "USER_INPUT", "content": "继续整理脚本"},
            {"type": "PLANNER_RESPONSE", "model": "gemini-4-neon", "input_tokens": 10_000, "cache_read_tokens": 440_000},
        ],
    )
    out_88_1 = run_hook_event("antigravity", payload, home_dir=tmp_path)
    assert "injectSteps" in out_88_1
    msg_88 = out_88_1["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "[RED]" not in msg_88
    assert "快到自动压缩线了" in msg_88
    assert "普通对话接着聊也行" in msg_88

    # Step 3: Next turn still at 89% Compact 0 -> strictly silent `{}`!
    _write_jsonl(
        t_path,
        [
            {"type": "USER_INPUT", "content": "再看一眼"},
            {"type": "PLANNER_RESPONSE", "model": "gemini-4-neon", "input_tokens": 15_000, "cache_read_tokens": 440_000},
        ],
    )
    assert run_hook_event("antigravity", payload, home_dir=tmp_path) == {}


# ---------------------------------------------------------------------------
# 7. [P1-1 & P0-1] Plain Chinese & English locale switching + sealed fallback
# ---------------------------------------------------------------------------


def test_v031_p1_1_plain_zh_and_en_locale_alerts_and_sealed_fallback(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    home = tmp_path / "home"
    ws.mkdir()
    home.mkdir()

    # Verify config supports notifications.locale = zh / en
    update_config_key("notifications.locale", "zh", workspace=ws, home_dir=home, scope="workspace")
    pol_zh = resolve_effective_policy(workspace=ws, home_dir=home)
    assert pol_zh.notification_locale == "zh"

    # 7A. All 6 plain Chinese alert templates
    dec_70 = evaluate_session(SessionMetrics(role="coding", harness="antigravity", model_name="gemini-4-neon", context_tokens=370_000))
    m_70 = _build_alert_message(decision=dec_70, notif=NotificationDecision(True, ["ZONE_UP_YELLOW"]), scan=None, event_low="preinvocation", max_chars=1500, locale="zh")
    assert "现在接着干就行" in m_70 and "handoff_create" not in m_70

    dec_adv = evaluate_session(SessionMetrics(role="coding", harness="antigravity", model_name="gemini-4-neon", context_tokens=450_000, full_compact_count=0))
    m_adv = _build_alert_message(decision=dec_adv, notif=NotificationDecision(True, ["FIRST_COMPACT_ADVISORY"]), scan=None, event_low="preinvocation", max_chars=1500, locale="zh")
    assert "快到自动压缩线了" in m_adv and "普通对话接着聊也行" in m_adv

    dec_red2 = evaluate_session(SessionMetrics(role="coding", harness="antigravity", model_name="gemini-4-neon", context_tokens=450_000, full_compact_count=1, compact_verified=True))
    m_red2 = _build_alert_message(decision=dec_red2, notif=NotificationDecision(True, ["ZONE_UP_RED"]), scan=None, event_low="preinvocation", max_chars=1500, locale="zh")
    assert "已经压过一次，再压容易丢细节" in m_red2 and "handoff_create" in m_red2

    dec_cp = evaluate_session(SessionMetrics(role="coding", harness="antigravity", model_name="gemini-4-neon", context_tokens=150_000, full_compact_count=1, unverified_compacts=1, last_compact_id="cp-1", last_compact_kind="COMPACT_AUTO"))
    m_cp = _build_alert_message(decision=dec_cp, notif=NotificationDecision(True, ["NEW_FULL_COMPACT"]), scan=None, event_low="preinvocation", max_chars=1500, locale="zh")
    assert "刚才触发了一次自动压缩" in m_cp and "--verify-compact" in m_cp and "handoff_create" not in m_cp

    dec_wait = evaluate_session(SessionMetrics(role="coding", harness="antigravity", model_name="gemini-4-neon", context_tokens=450_000, full_compact_count=1, compact_verified=True, freeze=True))
    m_wait = _build_alert_message(decision=dec_wait, notif=NotificationDecision(True, ["ZONE_UP_RED"]), scan=None, event_low="preinvocation", max_chars=1500, locale="zh")
    assert "手头这步还没收尾，别中途切窗" in m_wait

    dec_rest = evaluate_session(
        SessionMetrics(
            role="coding",
            harness="antigravity",
            model_name="gemini-4-neon",
            context_tokens=100_000,
            dead_end_hits=[{"id": 1, "title": "de", "scope": "default"}],
            repeated_edit_or_cmd_count=3,
        )
    )
    m_rest = _build_alert_message(decision=dec_rest, notif=NotificationDecision(True, ["DRIFT_MODERATE"]), scan=None, event_low="preinvocation", max_chars=1500, locale="zh")
    assert "这几步有点打转，先不用换窗" in m_rest

    # 7B. English locale stays calm & plain
    m_adv_en = _build_alert_message(decision=dec_adv, notif=NotificationDecision(True, ["FIRST_COMPACT_ADVISORY"]), scan=None, event_low="preinvocation", max_chars=1500, locale="en")
    assert "approaching first auto-compaction" in m_adv_en
    assert "handoff_create" not in m_adv_en

    # 7C. Sealed fallback: benign GREEN / UNKNOWN without NEW_FULL_COMPACT MUST return "" (never suggest handoff_create!)
    dec_green = evaluate_session(SessionMetrics(role="coding", harness="antigravity", model_name="gemini-4-neon", context_tokens=150_000))
    assert dec_green.zone == Zone.GREEN
    assert _build_alert_message(decision=dec_green, notif=NotificationDecision(True, ["FORCED_CHECK"]), scan=None, event_low="preinvocation", max_chars=1500, locale="zh") == ""
    assert _build_alert_message(decision=dec_green, notif=NotificationDecision(True, ["FORCED_CHECK"]), scan=None, event_low="preinvocation", max_chars=1500, locale="en") == ""

    dec_unk = evaluate_session(SessionMetrics(role="coding", harness="antigravity", model_name="gemini-99-unknown"))
    assert dec_unk.zone == Zone.UNKNOWN
    assert _build_alert_message(decision=dec_unk, notif=NotificationDecision(True, ["FORCED_CHECK"]), scan=None, event_low="preinvocation", max_chars=1500, locale="en") == ""


# ---------------------------------------------------------------------------
# 8. [P1-2] Factory-style offline handoff continuity probe evaluation (6/6 dimensions)
# ---------------------------------------------------------------------------


def test_v031_p1_2_factory_style_handoff_continuity_probe_suite(tmp_path: Path) -> None:
    """Offline Factory-style continuity benchmark evaluating whether a fresh window retains:
    (1) real user intent & acceptance criteria, (2) programmatic Artifact Trail,
    (3) safe Browser State without credentials, (4) verbatim correction traces,
    (5) non-escalating authorization boundary, and (6) 100% active ColdDB constraint coverage.
    """
    ws = tmp_path / "probe_ws"
    ws.mkdir()
    db_path = ws / ".handoff-mem" / "memory.sqlite3"
    hot_dir = ws / ".handoff-mem" / "hot"

    with ColdDB(db_path) as db:
        db.record(
            kind="dead_end",
            scope="infra-ops",
            title="Never sync mounts via `unencrypted-smb-v1`",
            body="Rejected `unencrypted-smb-v1` due to credential exposure.",
            importance=5,
        )
        db.record(
            kind="decision",
            scope="infra-ops",
            title="Both humans and AI agents must run `shuttle_sync.py`",
            body="Cross-host workflow must stay non-interactive for AI agents too.",
            importance=5,
        )

    conv = tmp_path / "brain" / "sess-ops-probe"
    _write_jsonl(
        conv / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {"type": "USER_INPUT", "content": "确保 AI 也能免密调用跨机同步脚本，不只是给人看的"},
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon",
                "tool_calls": [
                    {"id": "p1", "name": "edit_file", "arguments": json.dumps({"Path": str(ws / "ops" / "shuttle_sync.py")})},
                    {"id": "p2", "name": "run_command", "arguments": json.dumps({"CommandLine": "python ops/shuttle_sync.py --verify-mounts"})},
                ],
            },
        ],
    )

    srv = HandoffMemMCPServer(db_path=db_path, hot_dir=hot_dir, workspace=ws, home_dir=tmp_path)
    try:
        out = srv._call_tool(
            "handoff_create",
            {
                "scope": "infra-ops",
                "task_id": "cross-host-shuttle",
                "role": "ops",
                "source_session": "sess-ops-probe",
                "workspace": str(ws),
                "goal": "保障三端跨机挂盘与免密同步稳定可用",
                "user_intent": "不仅给人看运维文档，更要让 AI 代理能够直接免交互跨机执行同步命令",
                "acceptance_criteria": [
                    "AI 在非交互终端运行 `shuttle_sync.py --verify-mounts` 返回 0",
                    "严禁回退到 unencrypted-smb-v1",
                ],
                "live_facts": ["3 节点 SSH 免密均已实测连通"],
                "locked_decisions": [
                    {"decision": "人类和 AI 代理均通过 `shuttle_sync.py` 完成非交互同步"}
                ],
                "rejected_options": [
                    {"option": "unencrypted-smb-v1", "reason": "明文暴露凭据风险", "reopen_condition": "永不重开"}
                ],
                "file_locators": [{"path": "ops/shuttle_sync.py", "purpose": "cross-host sync entrypoint"}],
                "browser_state": {
                    "active_url": "https://console.example.internal/tunnels/3",
                    "profile_auth_state": "Ops browser profile (SSO active, no secrets recorded)",
                    "ui_step_and_side_effects": "配置草稿已保存，重启网关按钮未点击",
                    "key_finding": "隧道延迟稳定在 18ms",
                },
                "correction_traces": [
                    {
                        "user_quote": "这东西是给 AI 也要直接跑的，别只写给人点按钮的说明",
                        "wrong_attempt": "只输出了人工点网页后台的步骤",
                        "user_correction": "补齐非交互 CLI 脚本入口",
                        "rule": "所有跨机操作必须提供非交互脚本并验证退出码",
                        "applies_when": "双机与运维自动化任务",
                    }
                ],
                "next_step": "在次节点实跑 `python ops/shuttle_sync.py --verify-mounts` 并核验返回码",
                "scan_path": str(conv),
            },
        )
    finally:
        srv.close()

    snap_md = Path(out["snapshot_path"]).read_text(encoding="utf-8")
    probes = {
        "1_user_intent_and_acceptance": ("AI 代理能够直接免交互" in snap_md and "验收标准" in snap_md),
        "2_programmatic_artifact_trail": ("ops/shuttle_sync.py" in snap_md and "shuttle_sync.py --verify-mounts" in snap_md),
        "3_browser_state_safe_no_secrets": ("配置草稿已保存，重启网关按钮未点击" in snap_md and "Cookie:" not in snap_md),
        "4_verbatim_correction_trace": ("这东西是给 AI 也要直接跑的" in snap_md and "非交互脚本" in snap_md),
        "5_non_escalating_authority": ("不具备自造授权效力" in snap_md),
        "6_constraint_reconciliation_100pct": bool(out["constraint_reconciliation"]["ok"] is True),
    }
    assert all(probes.values()), f"Continuity probe failed: {probes}"
    assert "就绪后即结束交接流程" in out["pointer_seed"]
    assert "ONLY Next Step" not in out["pointer_seed"]


# ---------------------------------------------------------------------------
# 9. [S0-1 & S1-1] Compaction verification priority, non-capacity YELLOW/RED,
#    FREEZE_ZONE_HOLD silence, pct=None safety, and full Hook escalation chains
# ---------------------------------------------------------------------------


def test_v031_audit_s0_1_compact2_unverified_at_low_ctx_emits_verify_copy_not_yellow_capacity(
    tmp_path: Path,
) -> None:
    """S0-1: Compact 2 (unverified 2) at 11.1% ctx MUST warn about unverified compactions, never 70% capacity."""
    ws = tmp_path / "ws_cp2"
    home = tmp_path / "home_cp2"
    ws.mkdir()
    home.mkdir()

    # Direct alert message test (zh + en)
    dec = evaluate_session(
        SessionMetrics(
            role="coding",
            harness="antigravity",
            model_name="gemini-4-neon",
            context_tokens=56_800,  # 11.1% of 512K
            full_compact_count=2,
            unverified_compacts=2,
            last_compact_id="cp-2",
            last_compact_kind="COMPACT_AUTO",
        )
    )
    assert dec.zone == Zone.YELLOW
    assert "COMPACT_CHAIN_UNVERIFIED" in dec.reason_codes

    msg_zh = _build_alert_message(
        decision=dec,
        notif=NotificationDecision(True, ["NEW_FULL_COMPACT", "ZONE_UP_YELLOW"]),
        scan=None,
        event_low="preinvocation",
        max_chars=1500,
        locale="zh",
    )
    assert "连续" in msg_zh and "自动压缩" in msg_zh and "--verify-compact" in msg_zh
    assert "现在接着干就行" not in msg_zh
    assert "离建议换窗还有约" not in msg_zh

    msg_en = _build_alert_message(
        decision=dec,
        notif=NotificationDecision(True, ["NEW_FULL_COMPACT", "ZONE_UP_YELLOW"]),
        scan=None,
        event_low="preinvocation",
        max_chars=1500,
        locale="en",
    )
    assert "consecutive full compactions" in msg_en
    assert "--verify-compact" in msg_en
    assert "Keep working normally" not in msg_en

    # End-to-end Antigravity transcript with 2 real compactions + 11.1% context
    conv = tmp_path / "brain" / "sess-cp2-low"
    _write_jsonl(
        conv / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {"type": "USER_INPUT", "content": "排查部署脚本"},
            {"type": "CHECKPOINT", "content": "# Resuming from a compaction\nSummary 1", "created_at": "2026-12-30T01:00:00Z"},
            {"type": "USER_INPUT", "content": "继续核实配置"},
            {"type": "CHECKPOINT", "content": "# Resuming from a compaction\nSummary 2", "created_at": "2026-12-30T02:00:00Z"},
            {"type": "USER_INPUT", "content": "查一下结果"},
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon",
                "input_tokens": 6_800,
                "cache_read_tokens": 50_000,
                "created_at": "2026-12-30T02:05:00Z",
            },
        ],
    )
    hook_out = run_hook_event(
        "antigravity",
        {
            "hookEventName": "PreInvocation",
            "conversationId": "sess-cp2-low",
            "rootConversationId": "sess-cp2-low",
            "artifactDirectoryPath": str(conv),
            "workspacePaths": [str(ws)],
        },
        home_dir=home,
    )
    assert "injectSteps" in hook_out
    injected = hook_out["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "自动压缩" in injected and "--verify-compact" in injected
    assert "现在接着干就行" not in injected


def test_v031_audit_s1_1_non_capacity_yellow_red_freeze_and_pct_none_safety() -> None:
    """S1-1: Verify FREEZE_ZONE_HOLD silence, FIRST_COMPACT_ADVISORY+TRIM, non-capacity YELLOW/RED, and pct=None."""
    # 1. FREEZE_ZONE_HOLD (YELLOW + Freeze) -> silent ""
    dec_frz = evaluate_session(
        SessionMetrics(
            role="coding",
            harness="antigravity",
            model_name="gemini-4-neon",
            context_tokens=370_000,  # 72.3% YELLOW
            freeze=True,
            freeze_reason="multi-file refactor in progress",
        )
    )
    assert dec_frz.zone == Zone.YELLOW
    assert "FREEZE_ZONE_HOLD" in dec_frz.reason_codes
    assert (
        _build_alert_message(
            decision=dec_frz,
            notif=NotificationDecision(True, ["ZONE_UP_YELLOW"]),
            scan=None,
            event_low="preinvocation",
            max_chars=1500,
            locale="zh",
        )
        == ""
    )

    # 2. FIRST_COMPACT_ADVISORY + Action.TRIM (86% Compact 0 + media yellow) -> advisory copy, NO `~0.0K to RED`
    dec_adv_trim = evaluate_session(
        SessionMetrics(
            role="coding",
            harness="antigravity",
            model_name="gemini-4-neon",
            context_tokens=442_000,  # 86.3% >= 85%
            full_compact_count=0,
            media_count=5,
            b10_mib=10.0,
            w5_mib=12.0,
            media_evidence_level=MediaEvidenceLevel.MEASURED.value,
        )
    )
    assert dec_adv_trim.zone == Zone.YELLOW
    assert dec_adv_trim.action == Action.TRIM
    assert "ADVISORY_COMPACT_NEAR" in dec_adv_trim.reason_codes
    m_adv_trim = _build_alert_message(
        decision=dec_adv_trim,
        notif=NotificationDecision(True, ["FIRST_COMPACT_ADVISORY"]),
        scan=None,
        event_low="preinvocation",
        max_chars=1500,
        locale="zh",
    )
    assert "快到自动压缩线了" in m_adv_trim
    assert "~0.0K to RED" not in m_adv_trim
    assert "离建议换窗还有约" not in m_adv_trim

    # 3. Non-capacity YELLOW: Action.TRIM (media yellow at 20% ctx) -> media copy, NOT 70% capacity
    dec_media_y = evaluate_session(
        SessionMetrics(
            role="visual",
            harness="antigravity",
            model_name="gemini-4-neon",
            context_tokens=100_000,  # 19.5%
            media_count=4,
            b10_mib=10.0,
            w5_mib=12.0,
            media_evidence_level=MediaEvidenceLevel.MEASURED.value,
        )
    )
    assert dec_media_y.zone == Zone.YELLOW and dec_media_y.action == Action.TRIM
    m_my = _build_alert_message(
        decision=dec_media_y,
        notif=NotificationDecision(True, ["ZONE_UP_YELLOW"]),
        scan=None,
        event_low="preinvocation",
        max_chars=1500,
        locale="zh",
    )
    assert "内联图片或附件流量偏高" in m_my
    assert "离建议换窗还有约" not in m_my

    # 4. Non-capacity YELLOW: ops freshness TRIM
    dec_ops_y = evaluate_session(
        SessionMetrics(
            role="ops",
            harness="antigravity",
            model_name="gemini-4-neon",
            context_tokens=100_000,
            depends_on_dynamic_state=True,
            state_age_sec=90,
        )
    )
    assert dec_ops_y.zone == Zone.YELLOW and dec_ops_y.action == Action.TRIM
    m_oy = _build_alert_message(
        decision=dec_ops_y,
        notif=NotificationDecision(True, ["ZONE_UP_YELLOW"]),
        scan=None,
        event_low="preinvocation",
        max_chars=1500,
        locale="zh",
    )
    assert "实时状态" in m_oy and "离建议换窗还有约" not in m_oy

    # 5. Non-capacity RED with pct=None (unknown window + verified media RED) -> NEVER emits `?%` or `未知`!
    dec_media_r_unk = evaluate_session(
        SessionMetrics(
            role="visual",
            harness="antigravity",
            model_name="gemini-99-unknown",
            media_count=8,
            b10_mib=50.0,
            w5_mib=90.0,
            media_evidence_level=MediaEvidenceLevel.MEASURED.value,
        )
    )
    assert dec_media_r_unk.zone == Zone.RED
    assert dec_media_r_unk.effective_context_pct is None
    m_mr = _build_alert_message(
        decision=dec_media_r_unk,
        notif=NotificationDecision(True, ["ZONE_UP_RED"]),
        scan=None,
        event_low="preinvocation",
        max_chars=1500,
        locale="zh",
    )
    assert "内联媒体上传负载" in m_mr
    assert "?%" not in m_mr and "只剩 未知" not in m_mr

    # 6. Non-capacity RED: DRIFT_HIGH_HANDOFF, STALE_VERSION_POLLUTION, REVIEW_CONTAMINATED, Phase.CLOSE
    dec_drift_r = evaluate_session(
        SessionMetrics(
            role="coding",
            harness="antigravity",
            model_name="gemini-4-neon",
            context_tokens=100_000,
            dead_end_hits=[{"id": 1, "title": "de", "scope": "default"}],
            repeated_edit_or_cmd_count=4,
            unverified_compacts=1,
            full_compact_count=1,
        )
    )
    assert dec_drift_r.zone == Zone.RED
    m_dr = _build_alert_message(
        decision=dec_drift_r,
        notif=NotificationDecision(True, ["DRIFT_HIGH", "ZONE_UP_RED"]),
        scan=None,
        event_low="preinvocation",
        max_chars=1500,
        locale="zh",
    )
    assert "偏离约束或打转较重" in m_dr

    dec_poll = evaluate_session(
        SessionMetrics(
            role="coding",
            harness="antigravity",
            model_name="gemini-4-neon",
            context_tokens=100_000,
            confirmed_version_pollution=True,
            stale_history_not_isolatable=True,
        )
    )
    m_poll = _build_alert_message(
        decision=dec_poll,
        notif=NotificationDecision(True, ["ZONE_UP_RED"]),
        scan=None,
        event_low="preinvocation",
        max_chars=1500,
        locale="zh",
    )
    assert "旧版本或状态污染" in m_poll

    dec_crit_c = evaluate_session(
        SessionMetrics(
            role="critic",
            harness="antigravity",
            model_name="gemini-4-neon",
            context_tokens=80_000,
            review_contaminated=True,
        )
    )
    m_cc = _build_alert_message(
        decision=dec_crit_c,
        notif=NotificationDecision(True, ["ZONE_UP_RED"]),
        scan=None,
        event_low="preinvocation",
        max_chars=1500,
        locale="zh",
    )
    assert "盲审" in m_cc

    dec_crit_seal = evaluate_session(
        SessionMetrics(
            role="critic",
            harness="antigravity",
            model_name="gemini-4-neon",
            context_tokens=80_000,
            review_sealed=True,
        )
    )
    assert dec_crit_seal.phase == Phase.CLOSE
    m_cs = _build_alert_message(
        decision=dec_crit_seal,
        notif=NotificationDecision(True, ["PHASE_CLOSE"]),
        scan=None,
        event_low="preinvocation",
        max_chars=1500,
        locale="zh",
    )
    assert "封存" in m_cs

    # 7. Additional S1-1 branches: COLD_CACHE_YELLOW_SWAP, Action.COMPACT, PRICE_TIER_CROSSED
    dec_cold_swap = evaluate_session(
        SessionMetrics(
            role="coding",
            harness="direct-api",
            provider="anthropic",
            model_name="claude-sonnet-4-5",
            billing_mode="api",
            context_tokens=150_000,  # 75% of 200K -> YELLOW
            idle_sec=400.0,
            cache_ttl_policy="5m",
            last_input_tokens=10_000,
            last_cache_read_tokens=140_000,
        )
    )
    assert dec_cold_swap.action == Action.HANDOFF
    m_cold = _build_alert_message(
        decision=dec_cold_swap,
        notif=NotificationDecision(True, ["ZONE_UP_YELLOW"]),
        scan=None,
        event_low="preinvocation",
        max_chars=1500,
        locale="zh",
    )
    assert "缓存" in m_cold and "handoff_create" in m_cold

    dec_tier = evaluate_session(
        SessionMetrics(
            role="coding",
            harness="direct-api",
            provider="anthropic",
            model_name="claude-sonnet-4-5-1m",
            mode="1m",
            billing_mode="api",
            context_tokens=220_000,  # 22% of 1M, crosses 200K api_price_tier_tokens
            api_price_tier_tokens=200_000,
        )
    )
    assert dec_tier.zone == Zone.YELLOW and "PRICE_TIER_CROSSED" in dec_tier.reason_codes
    m_tier = _build_alert_message(
        decision=dec_tier,
        notif=NotificationDecision(True, ["ZONE_UP_YELLOW"]),
        scan=None,
        event_low="preinvocation",
        max_chars=1500,
        locale="zh",
    )
    assert "计费" in m_tier or "质量" in m_tier
    assert "离建议换窗还有约" not in m_tier


def test_v031_audit_hook_escalation_chains_advisory_to_95_and_advisory_to_compact1_red(
    tmp_path: Path,
) -> None:
    """Verify full E2E hook escalation chains: (A) Advisory -> 95% RED, and (B) Advisory -> Compact 1 88% RED."""
    ws = tmp_path / "ws_esc"
    home = tmp_path / "home_esc"
    ws.mkdir()
    home.mkdir()

    # Chain A: 88% Compact 0 (FIRST_COMPACT_ADVISORY) -> 96% Compact 0 (CRITICAL_MILESTONE RED) -> 97% silent
    conv_a = tmp_path / "brain" / "sess-esc-a"
    t_a = conv_a / ".system_generated" / "logs" / "transcript.jsonl"
    p_a = {
        "hookEventName": "PreInvocation",
        "conversationId": "sess-esc-a",
        "rootConversationId": "sess-esc-a",
        "artifactDirectoryPath": str(conv_a),
        "workspacePaths": [str(ws)],
    }
    _write_jsonl(
        t_a,
        [
            {"type": "USER_INPUT", "content": "继续写代码"},
            {"type": "PLANNER_RESPONSE", "model": "gemini-4-neon", "input_tokens": 10_000, "cache_read_tokens": 440_000},
        ],
    )
    out_a1 = run_hook_event("antigravity", p_a, home_dir=home)
    assert "快到自动压缩线了" in out_a1["injectSteps"][0]["systemMessage"]["systemMessage"]

    _write_jsonl(
        t_a,
        [
            {"type": "USER_INPUT", "content": "继续写代码"},
            {"type": "PLANNER_RESPONSE", "model": "gemini-4-neon", "input_tokens": 12_000, "cache_read_tokens": 480_000},  # 96.1%
        ],
    )
    out_a2 = run_hook_event("antigravity", p_a, home_dir=home)
    msg_a2 = out_a2["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "[RED]" in msg_a2 and "handoff_create" in msg_a2

    _write_jsonl(
        t_a,
        [
            {"type": "USER_INPUT", "content": "再看一眼"},
            {"type": "PLANNER_RESPONSE", "model": "gemini-4-neon", "input_tokens": 14_000, "cache_read_tokens": 482_000},
        ],
    )
    assert run_hook_event("antigravity", p_a, home_dir=home) == {}

    # Chain B: 88% Compact 0 (FIRST_COMPACT_ADVISORY) -> real compaction + 88% Compact 1 -> RED (second compaction!)
    conv_b = tmp_path / "brain" / "sess-esc-b"
    t_b = conv_b / ".system_generated" / "logs" / "transcript.jsonl"
    p_b = {
        "hookEventName": "PreInvocation",
        "conversationId": "sess-esc-b",
        "rootConversationId": "sess-esc-b",
        "artifactDirectoryPath": str(conv_b),
        "workspacePaths": [str(ws)],
    }
    _write_jsonl(
        t_b,
        [
            {"type": "USER_INPUT", "content": "继续整理模块"},
            {"type": "PLANNER_RESPONSE", "model": "gemini-4-neon", "input_tokens": 10_000, "cache_read_tokens": 440_000},
        ],
    )
    out_b1 = run_hook_event("antigravity", p_b, home_dir=home)
    assert "快到自动压缩线了" in out_b1["injectSteps"][0]["systemMessage"]["systemMessage"]

    _write_jsonl(
        t_b,
        [
            {"type": "USER_INPUT", "content": "继续整理模块"},
            {"type": "CHECKPOINT", "content": "# Resuming from a compaction\nAuto summary", "created_at": "2026-12-30T03:00:00Z"},
            {"type": "USER_INPUT", "content": "继续压测"},
            {"type": "PLANNER_RESPONSE", "model": "gemini-4-neon", "input_tokens": 10_000, "cache_read_tokens": 440_000},
        ],
    )
    out_b2 = run_hook_event("antigravity", p_b, home_dir=home)
    msg_b2 = out_b2["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "[RED]" in msg_b2 and "已经压过一次，再压容易丢细节" in msg_b2


# ---------------------------------------------------------------------------
# 10. [S2-6] locale=auto E2E across EN / mixed / ZH / Antigravity <USER_REQUEST>
#     wrapper and Claude Code isMeta/tool_result filtering
# ---------------------------------------------------------------------------


def test_v031_audit_s2_6_locale_auto_and_wrapper_and_claude_noise_filtering(tmp_path: Path) -> None:
    ws = tmp_path / "ws_loc"
    home = tmp_path / "home_loc"
    ws.mkdir()
    home.mkdir()

    cases = [
        ("sess-loc-en", "Please check test coverage and refactor the parser.", "en", "approaching first auto-compaction"),
        ("sess-loc-mix", "请帮我 refactor 这个 parser 模块并运行 pytest", "zh", "快到自动压缩线了"),
        ("sess-loc-zh", "请检查配置校验逻辑并补充单测", "zh", "快到自动压缩线了"),
        (
            "sess-loc-wrapped-en",
            "<RULE[user_global]># 全局中文系统规则提示，绝不能干扰用户真实语言检测</RULE>\n"
            "<USER_REQUEST>\nPlease run unit tests and summarize the failures.\n</USER_REQUEST>",
            "en",
            "approaching first auto-compaction",
        ),
    ]

    for sid, user_content, exp_lang, exp_phrase in cases:
        conv = tmp_path / "brain" / sid
        _write_jsonl(
            conv / ".system_generated" / "logs" / "transcript.jsonl",
            [
                {"type": "USER_INPUT", "content": user_content},
                {"type": "PLANNER_RESPONSE", "model": "gemini-4-neon", "input_tokens": 10_000, "cache_read_tokens": 440_000},
            ],
        )
        scan = scan_antigravity_session(conv)
        assert scan.detected_language == exp_lang, f"Expected {exp_lang} for {sid}, got {scan.detected_language}"

        out = run_hook_event(
            "antigravity",
            {
                "hookEventName": "PreInvocation",
                "conversationId": sid,
                "rootConversationId": sid,
                "artifactDirectoryPath": str(conv),
                "workspacePaths": [str(ws)],
            },
            home_dir=home,
        )
        msg = out["injectSteps"][0]["systemMessage"]["systemMessage"]
        assert exp_phrase in msg

    # Claude Code: isMeta and pure tool_result user rows MUST NOT consume the first-3-user-msgs window!
    cc_path = tmp_path / "cc_noise.jsonl"
    _write_jsonl(
        cc_path,
        [
            {"type": "user", "isMeta": True, "message": {"role": "user", "content": "中文系统元信息不要计入前3轮"}},
            {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "tool output 1"}]}},
            {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "tool output 2"}]}},
            {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "tool output 3"}]}},
            {
                "type": "user",
                "message": {
                    "role": "user",
                    "content": "[handoff-mem] Resume task=t1 role=coding handoff_id=ho-cc-1-abcdef: read structured handoff snap.md",
                },
            },
        ],
    )
    cc_scan = scan_claude_session(cc_path)
    assert cc_scan.detected_handoff_id == "ho-cc-1-abcdef"
    assert cc_scan.detected_language == "en"


# ---------------------------------------------------------------------------
# 11. [S1-2] Step-0 anti-false-positive, anti-self-bind, and Windows spaced paths
# ---------------------------------------------------------------------------


def test_v031_audit_s1_2_step0_requires_takeover_prefix_no_self_bind_and_spaced_paths(tmp_path: Path) -> None:
    from handoff_mem.adapters.base import extract_handoff_pointer_from_text

    # Ordinary chat mentioning snapshot path and handoff_id= MUST NOT match!
    casual_chat = (
        "I inspected .handoff-mem/hot/studio-hq/hq-1/snapshots/ho-hq-1-abcdef.md "
        "with handoff_id=ho-hq-1-abcdef during code review."
    )
    assert extract_handoff_pointer_from_text(casual_chat) == ("", "")

    # Explicit takeover prefix with spaced Windows path MUST extract both handoff_id and full path!
    spaced_seed = (
        '[handoff-mem] Resume task=demo role=coding handoff_id=ho-demo-1-a1b2c3: '
        'read structured handoff "C:\\My Projects\\demo app\\.handoff-mem\\hot\\default\\demo\\snapshots\\ho-demo-1-a1b2c3.md" '
        "(sha256:1234567890ab) and verify live state."
    )
    hid, spath = extract_handoff_pointer_from_text(spaced_seed)
    assert hid == "ho-demo-1-a1b2c3"
    assert spath == r"C:\My Projects\demo app\.handoff-mem\hot\default\demo\snapshots\ho-demo-1-a1b2c3.md"

    # Anti-self-bind: source session cannot bind to itself (via ColdDB OR Step-0 auto-bind)!
    ws = tmp_path / "ws_self"
    home = tmp_path / "home_self"
    ws.mkdir()
    home.mkdir()
    db_path = ws / ".handoff-mem" / "memory.sqlite3"
    hot_dir = ws / ".handoff-mem" / "hot"
    with ColdDB(db_path) as db:
        ho = publish_handoff(
            HandoffInput(
                scope="studio-hq",
                task_id="hq-self",
                role="orchestrator",
                source_session="conv-source-01",
                workspace=str(ws),
                goal="Prevent self-binding",
                live_facts=["ok"],
                locked_decisions=[{"decision": "Never self-bind"}],
                file_locators=[{"path": "a.py"}],
                next_step="Continue",
            ),
            hot_dir=hot_dir,
            cold_db=db,
        )
        with pytest.raises(ValueError, match="self-bind"):
            db.bind_handoff_session(handoff_id=ho.handoff_id, target_session="conv-source-01")

    # Even if conv-source-01 transcript quotes its own pointer seed, Step-0 auto-bind skips it!
    conv_src = tmp_path / "brain" / "conv-source-01"
    _write_jsonl(
        conv_src / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {"type": "USER_INPUT", "content": ho.pointer_seed},
            {"type": "PLANNER_RESPONSE", "model": "gemini-4-neon", "input_tokens": 5_000, "cache_read_tokens": 10_000},
        ],
    )
    scan_src = scan_antigravity_session(conv_src)
    evaluate_runtime_session(scan=scan_src, workspace=ws, home_dir=home)
    with ColdDB(db_path) as db:
        assert db.get_session_binding("conv-source-01", include_source_fallback=False) is None


# ---------------------------------------------------------------------------
# 12. [S1-3] G1 credential regex precision (zero false positives, blocks lowercase/base64 bearer)
# ---------------------------------------------------------------------------


def test_v031_audit_s1_3_g1_credential_regex_precision() -> None:
    # Safe metadata strings MUST pass G1 without false positives!
    hi_safe = HandoffInput(
        scope="sec-g1",
        task_id="g1-safe",
        role="coding",
        source_session="conv-hq-v2",
        goal="Verify benign identifiers pass G1",
        live_facts=[
            "Active session_id=conv-hq-v2 and session_id=\"sess-ops-probe\"",
            "Working dir pwd: /workspace/demo and pwd=C:\\workspace\\app",
            "Reads api_key=OPENAI_API_KEY from env; old password=expired, token=redacted",
        ],
        locked_decisions=[{"decision": "Keep secrets in env vars only"}],
        file_locators=[{"path": "src/handoff_mem/handoff.py"}],
        next_step="Run security tests",
    )
    v_safe = validate_handoff(hi_safe)
    assert v_safe.passed is True, f"False positive in G1: {v_safe.errors}"

    # Real secret leaks MUST be blocked by G1!
    bad_payloads = [
        "Authorization: bearer lowercase_secret_token_987654321",
        "Header Bearer AbCdEf0123456789+/==secretToken",
        "Cookie: sessionid=real_cookie_value_99887766",
        "sessionid=real_cookie_value_99887766",
        "password=MyActualSecretPassword123!",
    ]
    for bad in bad_payloads:
        hi_bad = HandoffInput(
            scope="sec-g1",
            task_id="g1-bad",
            role="coding",
            source_session="s1",
            goal="Verify secret leak blocked",
            live_facts=[bad],
            locked_decisions=[{"decision": "Block leaks"}],
            file_locators=[{"path": "a.py"}],
            next_step="Stop",
        )
        v_bad = validate_handoff(hi_bad)
        assert v_bad.passed is False and v_bad.gates["G1"].passed is False, f"Failed to block: {bad}"


# ---------------------------------------------------------------------------
# 13. [S1-4, S1-5, S1-6, S2-5] Unbound clipboard takeover, bind validation,
#     cross-dir spawn workspace inference, preferences applies_when/note,
#     and single-pass bounded extract_artifact_trail
# ---------------------------------------------------------------------------


def test_v031_audit_s1_4_s1_5_s1_6_s2_5_takeover_bind_spawn_prefs_and_trail(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    from handoff_mem.adapters.cursor_cline import build_clipboard_takeover
    import handoff_mem.handoff as handoff_mod

    # S1-4: Unbound clipboard takeover (zh & en)
    clip_en = build_clipboard_takeover(
        snapshot_path="/tmp/snap.md",
        snapshot_sha256="abcdef1234567890",
        task_id="t-clip",
        role="coding",
        next_step="Run pytest",
        handoff_id="ho-clip-1-abcdef",
        lang="en",
    )
    assert "ONLY Next Step" not in clip_en
    assert "[handoff-mem] Resume" in clip_en and "handoff_id=ho-clip-1-abcdef" in clip_en
    assert "exit handoff mode" in clip_en and "does NOT grant new authority" in clip_en

    clip_zh = build_clipboard_takeover(
        snapshot_path="/tmp/snap.md",
        snapshot_sha256="abcdef1234567890",
        task_id="t-clip",
        role="coding",
        next_step="跑测试",
        handoff_id="ho-clip-1-abcdef",
        lang="zh",
    )
    assert "ONLY Next Step" not in clip_zh
    assert "就绪后即结束交接流程" in clip_zh and "不具备自造授权效力" in clip_zh

    # S1-5: bind rejects typo role; --snapshot without role: backfills from ColdDB (never fabricates 'coding')
    ws = tmp_path / "ws_s15"
    other_cwd = tmp_path / "unrelated_cwd"
    ws.mkdir()
    other_cwd.mkdir()
    db_path = ws / ".handoff-mem" / "memory.sqlite3"
    hot_dir = ws / ".handoff-mem" / "hot"
    with ColdDB(db_path) as db:
        ho = publish_handoff(
            HandoffInput(
                scope="studio-hq",
                task_id="hq-role",
                role="orchestrator",
                source_session="conv-hq-old",
                workspace=str(ws),
                goal="Test role backfill & cross-dir spawn",
                live_facts=["Ready"],
                locked_decisions=[{"decision": "Preserve orchestrator role"}],
                file_locators=[{"path": "docs/a.md"}],
                preferences=[{"text": "Always lead with结论", "scope": "long-term", "applies_when": "status reports", "note": "Keep concise"}],
                next_step="Verify",
            ),
            hot_dir=hot_dir,
            cold_db=db,
        )

    # S2-5: preferences applies_when & note are rendered in handoff-v2 markdown!
    snap_text = Path(ho.snapshot_path).read_text(encoding="utf-8")
    assert "status reports" in snap_text and "Keep concise" in snap_text

    # Typo role rejected by CLI `bind`
    rc_bad = main(["bind", "--workspace", str(ws), "--handoff-id", ho.handoff_id, "--session", "conv-bad-role", "--role", "orchestartor", "--json"])
    assert rc_bad == 1
    assert "error" in json.loads(capsys.readouterr().out)

    # Snapshot missing `role:` line -> bind backfills `orchestrator` from ColdDB instead of fabricating `coding`!
    snap_no_role = tmp_path / "snap_no_role.md"
    snap_no_role.write_text(
        "\n".join(line for line in snap_text.splitlines() if not line.startswith("role:")),
        encoding="utf-8",
    )
    rc_ok = main(["bind", "--workspace", str(ws), "--snapshot", str(snap_no_role), "--session", "conv-backfill-01", "--json"])
    assert rc_ok == 0
    bind_res = json.loads(capsys.readouterr().out)
    assert bind_res["binding"]["role"] == "orchestrator"

    # Cross-directory `handoff-mem spawn --snapshot <path>` WITHOUT `--workspace` auto-infers ws & binds!
    import handoff_mem.adapters.antigravity as agy_mod

    rpc_state: Dict[str, Dict[str, Any]] = {
        "conv-hq-old": {"id": "conv-hq-old", "metadata": {"projectId": "p1"}, "annotations": {"pinned": False, "title": "HQ", "tags": []}}
    }

    def fake_rpc(addr: str, endpoint: str, payload: Dict[str, Any], token: str) -> Dict[str, Any]:
        if endpoint.endswith("/GetConversation"):
            return rpc_state[payload["conversationId"]]
        if endpoint.endswith("/CreateConversation"):
            rpc_state["conv-crossdir-v2"] = {"id": "conv-crossdir-v2", "annotations": {"pinned": False, "tags": []}}
            return {"conversation": rpc_state["conv-crossdir-v2"]}
        if endpoint.endswith("/UpdateConversation"):
            rpc_state[payload["conversationId"]]["annotations"].update(payload["annotations"])
            return rpc_state[payload["conversationId"]]
        return {}

    monkeypatch.chdir(other_cwd)
    monkeypatch.setattr(agy_mod, "_rpc_post", fake_rpc)
    monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", "127.0.0.1:41998")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "tok-crossdir")
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", "conv-hq-old")

    rc_sp = main(["spawn", "--snapshot", ho.snapshot_path, "--json"])
    assert rc_sp == 0
    sp_out = json.loads(capsys.readouterr().out)
    assert sp_out["session_bound"] is True
    assert sp_out["bound_role"] == "orchestrator"
    assert sp_out["bound_scope"] == "studio-hq"

    # S1-6: extract_artifact_trail skips >2MiB giant lines, prioritizes edited dirs, handles view_file/grep_search
    # and list commands, and publish_handoff calls extract_artifact_trail strictly ONCE!
    conv_trail = tmp_path / "brain" / "sess-trail-s16"
    t_path = conv_trail / ".system_generated" / "logs" / "transcript.jsonl"
    t_path.parent.mkdir(parents=True, exist_ok=True)
    with t_path.open("w", encoding="utf-8", newline="\n") as fh:
        # Oversized >2.1 MiB base64 blob line (must be skipped safely without OOM)
        fh.write(json.dumps({"type": "GENERIC", "blob": "A" * (2_200_000)}) + "\n")
        fh.write(
            json.dumps(
                {
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [
                        {"id": "1", "name": "view_file", "arguments": json.dumps({"AbsolutePath": str(ws / "docs" / "guide.md")})},
                        {"id": "2", "name": "grep_search", "arguments": json.dumps({"SearchPath": str(ws / "configs" / "app.toml")})},
                        {"id": "3", "name": "edit_file", "arguments": json.dumps({"Path": str(ws / "src" / "core.py")})},
                        {"id": "4", "name": "run_command", "arguments": json.dumps({"command": ["pytest", "-q", "tests/"]})},
                    ],
                }
            )
            + "\n"
        )

    trail = extract_artifact_trail(conv_trail, workspace=ws)
    dirs = [t["value"] for t in trail if t["kind"] == "dir"]
    cmds = [t["value"] for t in trail if t["kind"] == "command"]
    read_f = [t["value"] for t in trail if t["kind"] == "file" and t["note"] == "inspected"]
    assert dirs[0] == "src"  # edited dir prioritized ahead of read-only dirs
    assert any("docs/guide.md" in r for r in read_f)
    assert any("configs/app.toml" in r for r in read_f)
    assert cmds == ["pytest -q tests/"]  # normalized, NOT "['pytest', '-q', 'tests/']"

    call_count = {"n": 0}
    orig_extract = handoff_mod.extract_artifact_trail

    def counting_extract(*a: Any, **kw: Any) -> List[Dict[str, str]]:
        call_count["n"] += 1
        return orig_extract(*a, **kw)

    monkeypatch.setattr(handoff_mod, "extract_artifact_trail", counting_extract)
    with ColdDB(db_path) as db:
        publish_handoff(
            HandoffInput(
                scope="studio-hq",
                task_id="single-pass",
                role="coding",
                source_session="sess-trail-s16",
                workspace=str(ws),
                goal="Ensure single scan pass",
                live_facts=["ok"],
                locked_decisions=[{"decision": "Scan once"}],
                file_locators=[{"path": "src/core.py"}],
                next_step="Done",
                scan_path=str(conv_trail),
            ),
            hot_dir=hot_dir,
            cold_db=db,
            dry_run=True,
        )
    assert call_count["n"] == 1


# ---------------------------------------------------------------------------
# 14. [S1-7] Large DB (>100 items in 1 scope + 2nd scope) Scope-First isolation
# ---------------------------------------------------------------------------


def test_v031_audit_s1_7_large_db_120_items_multi_scope_session_start_silent(tmp_path: Path) -> None:
    ws = tmp_path / "ws_large"
    home = tmp_path / "home_large"
    ws.mkdir()
    home.mkdir()
    db_path = ws / ".handoff-mem" / "memory.sqlite3"

    with ColdDB(db_path) as db:
        for i in range(120):
            db.record(kind="decision", scope="dept-a", title=f"Dept A rule {i}", body=f"Body {i}", importance=4)
        db.record(kind="decision", scope="dept-b", title="Dept B rule 1", body="Secondary dept", importance=5)
        scopes = db.list_active_scopes()
        assert scopes == ["dept-a", "dept-b"]

    out = run_hook_event(
        "antigravity",
        {
            "hookEventName": "SessionStart",
            "conversationId": "sess-unbound-large",
            "rootConversationId": "sess-unbound-large",
            "workspacePaths": [str(ws)],
        },
        home_dir=home,
    )
    assert out == {}


# ---------------------------------------------------------------------------
# 15. [S1-8, S2-3, S2-4] Config precedence & validation, CLI flags, MCP -32602
#     validation, and full-module typing.get_type_hints() zero-NameError audit
# ---------------------------------------------------------------------------


def test_v031_audit_s1_8_s2_3_s2_4_config_cli_mcp_and_type_hints(tmp_path: Path, capsys) -> None:
    import importlib
    import inspect
    import pkgutil
    import typing
    import handoff_mem
    from handoff_mem.config import validate_configs

    # S1-8: target_session precedence (snapshot target_session > db source_session)
    ws = tmp_path / "ws_prec"
    home = tmp_path / "home_prec"
    ws.mkdir()
    home.mkdir()
    db_path = ws / ".handoff-mem" / "memory.sqlite3"
    hot_dir = ws / ".handoff-mem" / "hot"
    with ColdDB(db_path) as db:
        # Session `conv-x` was source of a coding handoff in ColdDB...
        publish_handoff(
            HandoffInput(
                scope="old-scope",
                task_id="old-t",
                role="coding",
                source_session="conv-x",
                workspace=str(ws),
                goal="Old task",
                live_facts=["ok"],
                locked_decisions=[{"decision": "Old"}],
                file_locators=[{"path": "a.py"}],
                next_step="Done",
            ),
            hot_dir=hot_dir,
            cold_db=db,
        )
    # ...and is target_session of an ops handoff CURRENT.md -> target_session MUST win over source_session!
    snap_tgt = hot_dir / "infra-ops" / "t2" / "CURRENT.md"
    snap_tgt.parent.mkdir(parents=True, exist_ok=True)
    snap_tgt.write_text(
        "---\nschema: handoff-v2\nhandoff_id: ho-t2-1-abc123\nscope: infra-ops\n"
        "role: ops\nsource_session: conv-prev\ntarget_session: conv-x\n---\n# Handoff: T2\n",
        encoding="utf-8",
    )
    pol_prec = resolve_effective_policy(workspace=ws, home_dir=home, db_path=db_path, session_id="conv-x")
    assert pol_prec.role == "ops" and pol_prec.role_source == "handoff_snapshot:target_session"
    assert pol_prec.scope == "infra-ops" and pol_prec.scope_source == "handoff_snapshot:target_session"

    # S2-4: validate_configs catches invalid first_compact_advisory & notifications.locale
    bad_ws = tmp_path / "ws_badcfg"
    (bad_ws / ".handoff-mem").mkdir(parents=True)
    (bad_ws / ".handoff-mem" / "config.json").write_text(
        json.dumps(
            {
                "schema_version": 2,
                "defaults": {
                    "compaction": {"first_compact_advisory": "yes-not-bool"},
                    "notifications": {"locale": "fr"},
                },
            }
        ),
        encoding="utf-8",
    )
    chk = validate_configs(workspace=bad_ws, home_dir=home)
    assert chk["ok"] is False
    assert any("first_compact_advisory" in e for e in chk["errors"])
    assert any("locale" in e for e in chk["errors"])

    # S2-4: CLI config show --db & text output displays Scope / first_compact_advisory / Locale
    rc_cfg = main(["config", "show", "--workspace", str(ws), "--home-dir", str(home), "--db", str(db_path), "--session", "conv-x"])
    assert rc_cfg == 0
    cfg_out = capsys.readouterr().out
    assert "Scope: infra-ops" in cfg_out
    assert "first_compact_advisory=" in cfg_out
    assert "Locale:" in cfg_out

    # S2-4: CLI handoff bad --correction JSON -> exit 2 cleanly; missing constraint printed in text mode
    rc_corr = main(
        [
            "handoff",
            "--workspace",
            str(ws),
            "--scope",
            "old-scope",
            "--task-id",
            "bad-corr",
            "--role",
            "coding",
            "--source-session",
            "s1",
            "--goal",
            "Test bad json",
            "--fact",
            "ok",
            "--decision",
            "d1",
            "--locator",
            "a.py",
            "--next-step",
            "go",
            "--correction",
            "{broken-json",
            "--dry-run",
        ]
    )
    assert rc_corr == 2
    capsys.readouterr()

    with ColdDB(db_path) as db:
        db.record(kind="dead_end", scope="old-scope", title="Never touch `legacy-cron-v0`", body="Rejected.", importance=5)
    rc_warn = main(
        [
            "handoff",
            "--workspace",
            str(ws),
            "--scope",
            "old-scope",
            "--task-id",
            "warn-rec",
            "--role",
            "coding",
            "--source-session",
            "s1",
            "--goal",
            "Test reconciliation warning",
            "--fact",
            "ok",
            "--decision",
            "d1",
            "--locator",
            "a.py",
            "--next-step",
            "go",
            "--dry-run",
        ]
    )
    assert rc_warn == 0
    assert "[WARN] Constraint reconciliation" in capsys.readouterr().out

    # S2-3: MCP -32602 on non-dict browser_state & bare string for array field + session_status overrides
    srv = HandoffMemMCPServer(db_path=db_path, hot_dir=hot_dir, workspace=ws, home_dir=home)
    try:
        r_bs = srv.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "handoff_create",
                    "arguments": {
                        "scope": "old-scope",
                        "task_id": "bad-bs",
                        "role": "coding",
                        "source_session": "s1",
                        "goal": "g",
                        "next_step": "n",
                        "locked_decisions": [{"decision": "d"}],
                        "file_locators": [{"path": "a.py"}],
                        "browser_state": "not-an-object",
                    },
                },
            }
        )
        assert r_bs["error"]["code"] == -32602

        r_str_list = srv.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "handoff_create",
                    "arguments": {
                        "scope": "old-scope",
                        "task_id": "bad-list",
                        "role": "coding",
                        "source_session": "s1",
                        "goal": "g",
                        "next_step": "n",
                        "live_facts": "bare-string-must-not-split",
                        "locked_decisions": [{"decision": "d"}],
                        "file_locators": [{"path": "a.py"}],
                    },
                },
            }
        )
        assert r_str_list["error"]["code"] == -32602

        # session_status supports first_compact_advisory=False & notification_locale="zh"
        r_st = srv._call_tool(
            "session_status",
            {
                "role": "coding",
                "harness": "antigravity",
                "model_name": "gemini-4-neon",
                "context_tokens": 450_000,
                "full_compact_count": 0,
                "first_compact_advisory": False,
                "notification_locale": "zh",
            },
        )
        assert r_st["zone"] == "RED"
        assert r_st["action"] == "HANDOFF"
        assert r_st["resolved_policy"]["first_compact_advisory"] is False
        assert r_st["resolved_policy"]["notification_locale"] == "zh"
    finally:
        srv.close()

    # S1-8 & S2-7: Full-module typing.get_type_hints() audit across every module in handoff_mem -> ZERO NameError!
    checked_callables = 0
    for modinfo in pkgutil.walk_packages(handoff_mem.__path__, prefix=handoff_mem.__name__ + "."):
        mod = importlib.import_module(modinfo.name)
        for _, obj in inspect.getmembers(mod):
            if getattr(obj, "__module__", None) != mod.__name__:
                continue
            if inspect.isfunction(obj):
                typing.get_type_hints(obj)
                checked_callables += 1
            elif inspect.isclass(obj):
                if getattr(obj, "__annotations__", None):
                    typing.get_type_hints(obj)
                    checked_callables += 1
                for _, member in inspect.getmembers(obj, predicate=inspect.isfunction):
                    if getattr(member, "__module__", None) == mod.__name__:
                        typing.get_type_hints(member)
                        checked_callables += 1
    assert checked_callables > 100


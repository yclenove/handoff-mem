"""Comprehensive end-to-end tests for v0.2.0 exact log scanners, hook sentinel engine, safe auto-installer, and doctor --test-hook."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from handoff_mem.adapters import (
    format_hook_command,
    scan_antigravity_session,
    scan_claude_session,
    scan_codex_session,
)
from handoff_mem.cli import main
from handoff_mem.cold_db import ColdDB
from handoff_mem.hooks import run_hook_event
from handoff_mem.installer import (
    ensure_gitignore_entry,
    install_harnesses,
    merge_codex_config_toml_text,
    run_setup_wizard,
    uninstall_codex_config_toml_text,
    uninstall_harnesses,
)


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# Scenario 1: Antigravity 19-turn 289K/1M healthy session -> GREEN silent
# ---------------------------------------------------------------------------


def test_e2e_1_antigravity_healthy_19_turns_289k_of_512k_is_silent(tmp_path: Path) -> None:
    """Real Antigravity 19-turn 289K/512K (56.5%) Neon session with system cache images stays GREEN & silent."""
    ws = tmp_path / "ws"
    ws.mkdir()
    conv = tmp_path / "brain" / "sess-healthy-01"
    logs = conv / ".system_generated" / "logs"
    steps = conv / ".system_generated" / "steps" / "step_001"
    scratch = conv / "scratch"
    steps.mkdir(parents=True)
    scratch.mkdir(parents=True)

    rows = [{"type": "SYSTEM_MESSAGE", "content": "init"}]
    for i in range(19):
        rows.append({"type": "USER_INPUT", "created_at": f"2026-12-30T01:{i:02d}:00Z", "content": f"user turn {i}"})
        rows.append({"type": "GENERIC", "content": f"tool output {i}"})
    rows.append(
        {
            "type": "PLANNER_RESPONSE",
            "model": "gemini-4-neon-xhigh",
            "input_tokens": 6_332,
            "cache_read_tokens": 282_913,
            "output_tokens": 1_622,
            "created_at": "2026-12-30T01:30:00Z",
        }
    )
    _write_jsonl(logs / "transcript.jsonl", rows)

    temp_media = conv / ".tempmediaStorage"
    temp_media.mkdir(parents=True)
    browser_box = conv / "browser_sandbox"
    browser_box.mkdir(parents=True)
    (steps / "huge_step_cache.png").write_bytes(b"a" * (5 * 1024 * 1024))
    (logs / "debug_dump.png").write_bytes(b"b" * (4 * 1024 * 1024))
    (scratch / "temp_preview.png").write_bytes(b"c" * (6 * 1024 * 1024))
    (temp_media / "cached_tool_media.jpg").write_bytes(b"d" * (3 * 1024 * 1024))
    (browser_box / "rec.webp").write_bytes(b"e" * (2 * 1024 * 1024))
    (conv / "plan.md").write_text("# active artifact\n", encoding="utf-8")

    now = time.time()
    scan = scan_antigravity_session(conv, now=now)
    assert scan.telemetry_confidence == "exact"
    assert scan.estimated_context_tokens == 289_245
    assert scan.context_limit == 512_000
    assert scan.model_name == "gemini-4-neon-xhigh"
    assert scan.estimated_turns == 19
    assert scan.total_user_turns == 19
    assert scan.compact_count == 0
    assert scan.image_count == 0
    assert scan.total_bytes >= scan.transcript_bytes

    payload = {
        "hookEventName": "PreInvocation",
        "conversationId": "sess-healthy-01",
        "rootConversationId": "sess-healthy-01",
        "artifactDirectoryPath": str(conv),
        "workspacePaths": [str(ws)],
    }
    assert run_hook_event("antigravity", payload, home_dir=tmp_path, now=now) == {}
    assert run_hook_event("antigravity", payload, home_dir=tmp_path, now=now + 600) == {}


# ---------------------------------------------------------------------------
# Scenario 2: Antigravity genuine compaction + 460K/512K RED -> event-driven dedup (zero repeat)
# ---------------------------------------------------------------------------


def test_e2e_2_antigravity_compaction_and_red_event_driven_dedup(tmp_path: Path, monkeypatch) -> None:
    """30 CHECKPOINT_ONLY + 1 genuine `# Resuming from a compaction` + 460K/512K emits RED once then stays silent forever."""
    ws = tmp_path / "ws"
    (ws / ".handoff-mem").mkdir(parents=True)
    conv = tmp_path / "brain" / "sess-heavy-02"
    logs = conv / ".system_generated" / "logs"

    t_now = 1_800_000_000.0
    t_cp = t_now - 120.0
    from datetime import datetime, timezone

    cp_iso = datetime.fromtimestamp(t_cp, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    resp_iso = datetime.fromtimestamp(t_now - 10, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    rows = []
    for i in range(29):
        rows.append({"type": "USER_INPUT", "content": f"old turn {i}"})
        rows.append({"type": "CHECKPOINT", "created_at": "2026-12-20T00:00:00Z"})
    rows.append({"type": "USER_INPUT", "content": "turn before compaction"})
    rows.append(
        {
            "type": "CHECKPOINT",
            "created_at": cp_iso,
            "content": "# Resuming from a compaction\nSummary of prior turns.",
        }
    )
    for i in range(4):
        rows.append({"type": "USER_INPUT", "content": f"post-cp turn {i}"})
    rows.append(
        {
            "type": "PLANNER_RESPONSE",
            "model": "gemini-4-neon-xhigh",
            "input_tokens": 10_000,
            "cache_read_tokens": 450_000,
            "output_tokens": 300,
            "created_at": resp_iso,
        }
    )
    t_path = logs / "transcript.jsonl"
    _write_jsonl(t_path, rows)

    # Pre-compaction archived screenshot excluded; post-compaction screenshot counted
    old_img = conv / "old_archived.png"
    old_img.write_bytes(b"o" * (2 * 1024 * 1024))
    os.utime(old_img, (t_cp - 3600, t_cp - 3600))

    new_img = conv / "active_recent.png"
    new_img.write_bytes(b"n" * (512 * 1024))
    os.utime(new_img, (t_cp + 30, t_cp + 30))
    os.utime(t_path, (t_now - 10, t_now - 10))

    scan = scan_antigravity_session(conv, now=t_now)
    assert scan.checkpoint_count == 29
    assert scan.full_compact_count == 1
    assert scan.total_user_turns == 34
    assert scan.estimated_turns == 4
    assert scan.image_count == 1
    assert scan.estimated_context_tokens == 460_000
    assert scan.context_limit == 512_000
    assert scan.telemetry_confidence == "exact"

    payload = {
        "hookEventName": "PreInvocation",
        "conversationId": "sess-heavy-02",
        "rootConversationId": "sess-heavy-02",
        "transcriptPath": str(t_path),
        "workspacePaths": [str(ws)],
    }

    # 1st invocation -> emits polite RED alert via injectSteps
    out1 = run_hook_event("antigravity", payload, home_dir=tmp_path, now=t_now)
    msg1 = out1["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert "[RED]" in msg1
    assert "460,000/512,000" in msg1
    assert "compacts=1" in msg1
    assert "handoff_create" in msg1

    # Sustained RED 30s later AND 24h later -> stays completely silent (event-driven, no 15m nagging!)
    assert run_hook_event("antigravity", payload, home_dir=tmp_path, now=t_now + 30) == {}
    assert run_hook_event("antigravity", payload, home_dir=tmp_path, now=t_now + 86_400) == {}

    # Antigravity Stop event stays silent
    stop_payload = dict(payload, hookEventName="Stop")
    assert run_hook_event("antigravity", stop_payload, no_cooldown=True, home_dir=tmp_path, now=t_now + 40) == {}

    # Explicit HANDOFF_MEM_HOOK_FORCE=1 still forces emit for diagnostics
    monkeypatch.setenv("HANDOFF_MEM_HOOK_FORCE", "1")
    out3 = run_hook_event("antigravity", payload, home_dir=tmp_path, now=t_now + 45)
    assert "injectSteps" in out3
    monkeypatch.delenv("HANDOFF_MEM_HOOK_FORCE", raising=False)


# ---------------------------------------------------------------------------
# Scenario 3: Subagent immunity, loop guard, and fail-open stdin CLI subprocess
# ---------------------------------------------------------------------------


def test_e2e_3_subagent_loop_guards_and_fail_open_subprocess(tmp_path: Path) -> None:
    """Subagents, stop_hook_active, cursor loop_count>0, and malformed stdin all yield `{}` with exit 0."""
    ws = tmp_path / "ws"
    ws.mkdir()

    # Red Antigravity session
    conv = tmp_path / "brain" / "root-sess"
    _write_jsonl(
        conv / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {"type": "CHECKPOINT", "created_at": "2026-12-30T00:00:00Z"},
            {"type": "CHECKPOINT", "created_at": "2026-12-30T00:05:00Z"},
            {"type": "USER_INPUT", "content": "continue"},
            {"type": "PLANNER_RESPONSE", "input_tokens": 10_000, "cache_read_tokens": 300_000},
        ],
    )
    # Subagent conversationId != rootConversationId -> silent `{}`
    sub_out = run_hook_event(
        "antigravity",
        {
            "hookEventName": "PreInvocation",
            "conversationId": "subagent-999",
            "rootConversationId": "root-sess",
            "artifactDirectoryPath": str(conv),
            "workspacePaths": [str(ws)],
        },
        no_cooldown=True,
        home_dir=tmp_path,
    )
    assert sub_out == {}

    # Cursor loop_count > 0 -> silent `{}`
    cur_loop = run_hook_event(
        "cursor",
        {"event": "stop", "loop_count": 1, "transcript_path": str(conv), "cwd": str(ws)},
        no_cooldown=True,
        home_dir=tmp_path,
    )
    assert cur_loop == {}

    # Real CLI subprocess with malformed JSON on stdin -> fail-open `{}` and exit code 0!
    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    env = dict(os.environ)
    env["PYTHONPATH"] = src_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "handoff_mem.cli",
            "hook",
            "--harness",
            "antigravity",
            "--event",
            "PreInvocation",
            "--workspace",
            str(ws),
            "--home-dir",
            str(tmp_path),
        ],
        input="{not valid json!!!",
        text=True,
        capture_output=True,
        env=env,
        timeout=15,
    )
    assert proc.returncode == 0
    assert json.loads(proc.stdout.strip()) == {}


# ---------------------------------------------------------------------------
# Scenario 4: SessionStart cold-memory wakeup (and zero DB creation when uninitialized)
# ---------------------------------------------------------------------------


def test_e2e_4_session_start_cold_memory_wakeup_and_no_auto_db_creation(tmp_path: Path) -> None:
    """SessionStart never creates a DB in an uninitialized workspace; wakes top 5 active records when present."""
    uninit_ws = tmp_path / "uninit_ws"
    uninit_ws.mkdir()

    # Uninitialized workspace -> silent `{}` and NO `.handoff-mem` created!
    assert (
        run_hook_event(
            "antigravity",
            {"hookEventName": "SessionStart", "workspacePaths": [str(uninit_ws)]},
            home_dir=tmp_path,
        )
        == {}
    )
    assert not (uninit_ws / ".handoff-mem").exists()

    # Initialized workspace with active decision, superseded decision, and dead_end
    ws = tmp_path / "init_ws"
    db_path = ws / ".handoff-mem" / "memory.sqlite3"
    with ColdDB(db_path) as db:
        old = db.record(
            kind="decision",
            title="OLD_SUPERSEDED_RULE",
            body="Do not surface superseded rules on SessionStart",
            importance=5,
        )
        db.record(
            kind="decision",
            title="USE_SQLITE_WAL",
            body="Use pure stdlib SQLite WAL + FTS5 with zero third-party deps",
            importance=5,
            supersedes_id=old.id,
        )
        db.record(
            kind="dead_end",
            title="NO_SUBDIR_CLAUDE_MD",
            body="Never write CLAUDE.md into project subdirectories",
            importance=5,
        )

    # Antigravity SessionStart -> injectSteps (bounded <= 1500 chars)
    agy_start = run_hook_event(
        "antigravity",
        {"hookEventName": "SessionStart", "workspacePaths": [str(ws)]},
        home_dir=tmp_path,
    )
    agy_text = agy_start["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert len(agy_text) <= 1500
    assert "USE_SQLITE_WAL" in agy_text
    assert "[DEAD_END / 禁区]" in agy_text
    assert "OLD_SUPERSEDED_RULE" not in agy_text

    # Claude Code SessionStart -> hookSpecificOutput.additionalContext
    cc_start = run_hook_event(
        "claude-code",
        {"hook_event_name": "SessionStart", "cwd": str(ws)},
        home_dir=tmp_path,
    )
    cc_out = cc_start["hookSpecificOutput"]
    assert cc_out["hookEventName"] == "SessionStart"
    assert "USE_SQLITE_WAL" in cc_out["additionalContext"]
    assert len(cc_out["additionalContext"]) <= 9000

    # Codex SessionStart -> additionalContext
    cdx_start = run_hook_event(
        "codex",
        {"event": "SessionStart", "cwd": str(ws)},
        home_dir=tmp_path,
    )
    assert "USE_SQLITE_WAL" in cdx_start["additionalContext"]


# ---------------------------------------------------------------------------
# Scenario 5: Claude Code exact message.usage + compact_boundary + stop_hook_active
# ---------------------------------------------------------------------------


def test_e2e_5_claude_code_exact_usage_compact_boundary_and_stop_hook(tmp_path: Path) -> None:
    """Claude Code scanner parses exact message.usage, skips <synthetic> zero rows, resets post-compact media, and guards loops."""
    ws = tmp_path / "ws"
    ws.mkdir()
    cc_jsonl = tmp_path / "cc_prod.jsonl"
    rows = [
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [{"type": "image", "source": {"data": "AAAA" * 2000}}],
            },
        },
        {"type": "system", "subtype": "compact_boundary"},
        {"type": "user", "message": {"role": "user", "content": "After compact 1"}},
        {"type": "system", "subtype": "compact_boundary"},
        {"type": "user", "message": {"role": "user", "content": "After compact 2"}},
        {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "model": "claude-opus-4-6",
                "usage": {
                    "input_tokens": 3_200,
                    "cache_creation_input_tokens": 12_800,
                    "cache_read_input_tokens": 244_000,
                    "output_tokens": 900,
                },
                "content": [{"type": "text", "text": "Implemented"}],
            },
        },
        # Trailing synthetic assistant row with zero usage must NOT clobber exact_tokens!
        {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "model": "<synthetic>",
                "usage": {
                    "input_tokens": 0,
                    "cache_creation_input_tokens": 0,
                    "cache_read_input_tokens": 0,
                },
                "content": [],
            },
        },
    ]
    _write_jsonl(cc_jsonl, rows)

    scan = scan_claude_session(cc_jsonl)
    assert scan.telemetry_confidence == "exact"
    assert scan.estimated_context_tokens == 260_000
    assert scan.model_name == "claude-opus-4-6"
    assert scan.compact_count == 2
    assert scan.image_count == 0  # Pre-compact image cleared after compact_boundary
    assert scan.total_user_turns == 3

    # Stop hook emits systemMessage on YELLOW (2 unverified compacts)
    stop_out = run_hook_event(
        "claude-code",
        {
            "hook_event_name": "Stop",
            "transcript_path": str(cc_jsonl),
            "cwd": str(ws),
            "stop_hook_active": False,
        },
        no_cooldown=True,
        home_dir=tmp_path,
    )
    assert "[YELLOW]" in stop_out["systemMessage"]
    assert "260,000/400,000" in stop_out["systemMessage"]

    # PreCompact hook includes Compact Guard BLOCKED rationale
    pc_out = run_hook_event(
        "claude-code",
        {
            "hook_event_name": "PreCompact",
            "transcript_path": str(cc_jsonl),
            "cwd": str(ws),
        },
        no_cooldown=True,
        home_dir=tmp_path,
    )
    assert "Compact Guard BLOCKED" in pc_out["systemMessage"]

    # stop_hook_active=True prevents infinite stop loop -> `{}`
    loop_out = run_hook_event(
        "claude-code",
        {
            "hook_event_name": "Stop",
            "transcript_path": str(cc_jsonl),
            "cwd": str(ws),
            "stop_hook_active": True,
        },
        no_cooldown=True,
        home_dir=tmp_path,
    )
    assert loop_out == {}


# ---------------------------------------------------------------------------
# Scenario 6: Codex exact token_usage_record / event_msg + Cursor stop + CLI --context-limit passthrough
# ---------------------------------------------------------------------------


def test_e2e_6_codex_exact_usage_cursor_followup_and_cli_context_limit_passthrough(
    tmp_path: Path, capsys
) -> None:
    """Codex parses exact token_usage_record without double-counting cache; Cursor emits followup_message; CLI passes --context-limit."""
    # 1. Codex token_usage_record (input_tokens already includes cached_input_tokens)
    cdx_jsonl = tmp_path / "codex_prod.jsonl"
    _write_jsonl(
        cdx_jsonl,
        [
            {"type": "turn_context", "payload": {"model": "gpt-5.3-codex"}},
            {"type": "response_item", "payload": {"role": "user", "content": [{"type": "input_text", "text": "Run audit"}]}},
            {
                "type": "token_usage_record",
                "payload": {
                    "usage": {
                        "input_tokens": 185_000,
                        "cached_input_tokens": 140_000,
                        "output_tokens": 2_200,
                        "total_tokens": 187_200,
                    },
                    "turn_token_usage": {
                        "input_tokens": 900_000,
                        "cached_input_tokens": 800_000,
                    },
                },
            },
        ],
    )
    cdx_scan = scan_codex_session(cdx_jsonl)
    assert cdx_scan.telemetry_confidence == "exact"
    assert cdx_scan.estimated_context_tokens == 185_000
    assert cdx_scan.model_name == "gpt-5.3-codex"
    assert cdx_scan.context_limit == 272_000

    # 2. Codex event_msg fallback (info.last_token_usage)
    cdx_ev = tmp_path / "codex_event_only.jsonl"
    _write_jsonl(
        cdx_ev,
        [
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "last_token_usage": {"input_tokens": 109_961, "cached_input_tokens": 50_000},
                        "model_context_window": 258_400,
                    },
                },
            }
        ],
    )
    cdx_scan2 = scan_codex_session(cdx_ev)
    assert cdx_scan2.telemetry_confidence == "exact"
    assert cdx_scan2.estimated_context_tokens == 109_961

    # 3. Cursor stop hook returns followup_message on post-compaction capacity RED (180K/200K = 90%) & loop_count==0
    cur_ws = tmp_path / "cur_ws"
    cur_ws.mkdir()
    cur_jsonl = tmp_path / "cursor_red.jsonl"
    _write_jsonl(
        cur_jsonl,
        [
            {"type": "system", "subtype": "compact_boundary"},
            {"type": "user", "message": {"role": "user", "content": "next"}},
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "usage": {"input_tokens": 180_000, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
                    "content": [],
                },
            },
        ],
    )
    cur_out = run_hook_event(
        "cursor",
        {"event": "stop", "loop_count": 0, "transcript_path": str(cur_jsonl), "cwd": str(cur_ws)},
        no_cooldown=True,
        home_dir=tmp_path,
    )
    assert "[RED]" in cur_out["followup_message"]

    # 4. CLI `status --scan-path --context-limit` passthrough fix
    conv = tmp_path / "brain" / "limit-test"
    _write_jsonl(
        conv / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {"type": "USER_INPUT", "content": "hello"},
            {"type": "PLANNER_RESPONSE", "model": "gemini-4-neon", "input_tokens": 250_000, "cache_read_tokens": 0},
        ],
    )
    assert (
        main(
            [
                "status",
                "--harness",
                "antigravity",
                "--scan-path",
                str(conv),
                "--context-limit",
                "500000",
                "--json",
            ]
        )
        == 0
    )
    st_out = json.loads(capsys.readouterr().out)
    assert st_out["scan"]["context_limit"] == 500_000
    assert st_out["effective_context_pct"] == pytest.approx(50.0)


# ---------------------------------------------------------------------------
# Scenario 7: All 6 harnesses `install --target auto`, backups, idempotency,
#             corrupted JSON refusal, --uninstall restoration, doctor --test-hook
# ---------------------------------------------------------------------------


def test_e2e_7_all_6_harnesses_install_merge_backup_idempotent_uninstall_and_doctor(
    tmp_path: Path, capsys
) -> None:
    """Full lifecycle on isolated fake_home + fake_ws covering all 6 harnesses, backups, idempotency, uninstall, and doctor."""
    fake_home = tmp_path / "fake home dir"  # Deliberately include spaces for Windows/POSIX quoting verification!
    fake_ws = tmp_path / "my workspace project"
    fake_ws.mkdir(parents=True)

    # Pre-seed ALL 6 harnesses with existing user configs that MUST be preserved 100%!
    # 1) Antigravity
    agy_cfg = fake_home / ".gemini" / "config"
    agy_cfg.mkdir(parents=True)
    (agy_cfg / "mcp_config.json").write_text(
        json.dumps({"mcpServers": {"user-existing-mcp": {"command": "node", "args": ["srv.js"]}}}, indent=2) + "\n",
        encoding="utf-8",
    )
    (agy_cfg / "hooks.json").write_text(
        json.dumps({"other-plugin": {"PreInvocation": [{"type": "command", "command": "echo keep"}]}}, indent=2) + "\n",
        encoding="utf-8",
    )

    # 2) Claude Code
    cc_dir = fake_home / ".claude"
    cc_dir.mkdir(parents=True)
    (cc_dir / "settings.json").write_text(
        json.dumps(
            {
                "env": {"MY_KEEP_VAR": "1"},
                "hooks": {
                    "Stop": [{"hooks": [{"type": "command", "command": "echo user-stop-hook"}]}],
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (fake_ws / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"existing-proj-mcp": {"command": "uvx", "args": ["foo"]}}}, indent=2) + "\n",
        encoding="utf-8",
    )

    # 3) Codex CLI (realistic config.toml with root notify + plugins + another mcp_server)
    codex_dir = fake_home / ".codex"
    codex_dir.mkdir(parents=True)
    original_codex_toml = "\n".join(
        [
            'notify = [ "C:\\\\Program Files\\\\Codex\\\\codex-computer-use.exe", "turn-ended" ]',
            "",
            "[features]",
            "shell_snapshot = true",
            "",
            '[plugins."browser@openai-bundled"]',
            "enabled = true",
            "",
            "[mcp_servers.existing_tool]",
            'command = "python"',
            'args = ["-m", "existing_tool"]',
            "",
        ]
    )
    (codex_dir / "config.toml").write_text(original_codex_toml, encoding="utf-8")
    (codex_dir / "hooks.json").write_text(
        json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo user-codex-stop"}]}]}}, indent=2) + "\n",
        encoding="utf-8",
    )

    # 4) Cursor
    cur_dir = fake_ws / ".cursor"
    cur_dir.mkdir(parents=True)
    (cur_dir / "mcp.json").write_text(
        json.dumps({"mcpServers": {"cursor-existing": {"command": "npx", "args": ["srv"]}}}, indent=2) + "\n",
        encoding="utf-8",
    )
    (cur_dir / "hooks.json").write_text(
        json.dumps({"version": 1, "hooks": {"stop": [{"command": "echo user-cursor-stop"}]}}, indent=2) + "\n",
        encoding="utf-8",
    )

    # 5) Cline
    (fake_ws / ".clinerules").mkdir(parents=True)

    # 6) OpenCode
    (fake_ws / "opencode.json").write_text(
        json.dumps({"mcp": {"oc-existing": {"type": "local", "command": ["echo"], "enabled": True}}}, indent=2) + "\n",
        encoding="utf-8",
    )

    # --- STEP A: Run `handoff-mem install --target auto` via CLI ---
    rc = main(
        [
            "install",
            "--target",
            "auto",
            "--workspace",
            str(fake_ws),
            "--home-dir",
            str(fake_home),
            "--json",
        ]
    )
    assert rc == 0
    inst1 = json.loads(capsys.readouterr().out)
    assert inst1["ok"] is True
    assert set(inst1["targets_resolved"]) == {"antigravity", "claude-code", "codex", "cursor", "cline", "opencode"}

    # Verify NO CLAUDE.md anywhere in workspace!
    assert not (fake_ws / "CLAUDE.md").exists()
    assert list(fake_ws.rglob("CLAUDE.md")) == []

    # Verify Antigravity merged + preserved + backed up (S1-1: global MCP does NOT pin --workspace by default)
    agy_mcp = json.loads((agy_cfg / "mcp_config.json").read_text(encoding="utf-8"))
    assert "user-existing-mcp" in agy_mcp["mcpServers"]
    assert "handoff-mem" in agy_mcp["mcpServers"]
    assert "--workspace" not in agy_mcp["mcpServers"]["handoff-mem"]["args"]
    assert list(agy_cfg.glob("mcp_config.json.bak.*"))

    agy_hooks = json.loads((agy_cfg / "hooks.json").read_text(encoding="utf-8"))
    assert "other-plugin" in agy_hooks
    assert set(agy_hooks["handoff-mem"].keys()) == {"SessionStart", "PreInvocation"}
    for ev in ("SessionStart", "PreInvocation"):
        cmd_str = agy_hooks["handoff-mem"][ev][0]["command"]
        assert "--workspace" not in cmd_str
        assert "--role auto" in cmd_str
    assert list(agy_cfg.glob("hooks.json.bak.*"))
    assert (fake_home / ".agents" / "skills" / "handoff-mem" / "SKILL.md").exists()

    # Verify Claude Code merged hooks (NO mcpServers in settings.json!), preserved env & user hook
    cc_settings = json.loads((cc_dir / "settings.json").read_text(encoding="utf-8"))
    assert "mcpServers" not in cc_settings
    assert cc_settings["env"]["MY_KEEP_VAR"] == "1"
    stop_cmds = [h["hooks"][0]["command"] for h in cc_settings["hooks"]["Stop"]]
    assert any("user-stop-hook" in c for c in stop_cmds)
    assert any("hook --harness claude-code --event Stop" in c for c in stop_cmds)
    for ev in ("PreCompact", "Stop", "SessionStart"):
        hm_cmds = [h["hooks"][0]["command"] for h in cc_settings["hooks"][ev] if "handoff-mem" in h["hooks"][0]["command"]]
        assert len(hm_cmds) == 1
        assert "--workspace" not in hm_cmds[0]
        assert "--role auto" in hm_cmds[0]
    assert (cc_dir / "skills" / "handoff-mem" / "SKILL.md").exists()

    proj_mcp = json.loads((fake_ws / ".mcp.json").read_text(encoding="utf-8"))
    assert "existing-proj-mcp" in proj_mcp["mcpServers"]
    assert "handoff-mem" in proj_mcp["mcpServers"]

    # Verify Codex TOML is 100% valid TOML, preserves notify/plugins/existing_tool, adds fenced MCP (NO self-planted 272000!)
    codex_toml_after = (codex_dir / "config.toml").read_text(encoding="utf-8")
    assert "# >>> handoff-mem managed >>>" in codex_toml_after
    assert "# <<< handoff-mem managed <<<" in codex_toml_after
    assert "model_auto_compact_token_limit" not in codex_toml_after
    assert list(codex_dir.glob("config.toml.bak.*"))
    try:
        import tomllib
    except ImportError:
        tomllib = None
    if tomllib is not None:
        parsed_cdx = tomllib.loads(codex_toml_after)
        assert "model_auto_compact_token_limit" not in parsed_cdx
        assert parsed_cdx["notify"][1] == "turn-ended"
        assert parsed_cdx["features"]["shell_snapshot"] is True
        assert parsed_cdx["plugins"]["browser@openai-bundled"]["enabled"] is True
        assert parsed_cdx["mcp_servers"]["existing_tool"]["command"] == "python"
        assert "handoff_mem" in parsed_cdx["mcp_servers"]

    cdx_hooks = json.loads((codex_dir / "hooks.json").read_text(encoding="utf-8"))
    cdx_stop_cmds = [h["hooks"][0]["command"] for h in cdx_hooks["hooks"]["Stop"]]
    assert any("user-codex-stop" in c for c in cdx_stop_cmds)
    assert any("hook --harness codex --event Stop" in c for c in cdx_stop_cmds)
    for ev in ("SessionStart", "Stop"):
        hm_cmds = [h["hooks"][0]["command"] for h in cdx_hooks["hooks"][ev] if "handoff-mem" in h["hooks"][0]["command"]]
        assert len(hm_cmds) == 1
        assert "--workspace" not in hm_cmds[0]
        assert "--role auto" in hm_cmds[0]

    # Verify Cursor (project-scoped hooks CAN carry project --workspace), Cline, OpenCode
    assert (cur_dir / "rules" / "handoff-mem.mdc").exists()
    cur_mcp = json.loads((cur_dir / "mcp.json").read_text(encoding="utf-8"))
    assert "cursor-existing" in cur_mcp["mcpServers"] and "handoff-mem" in cur_mcp["mcpServers"]
    cur_hooks = json.loads((cur_dir / "hooks.json").read_text(encoding="utf-8"))
    assert cur_hooks["version"] == 1
    assert any("user-cursor-stop" in h["command"] for h in cur_hooks["hooks"]["stop"])
    hm_cur_cmds = [h["command"] for h in cur_hooks["hooks"]["stop"] if "handoff-mem" in h["command"]]
    assert len(hm_cur_cmds) == 1
    assert "hook --harness cursor --event stop" in hm_cur_cmds[0]
    assert "--workspace" in hm_cur_cmds[0]
    assert (fake_ws / ".clinerules" / "handoff-mem.md").exists()
    oc_data = json.loads((fake_ws / "opencode.json").read_text(encoding="utf-8"))
    assert "oc-existing" in oc_data["mcp"] and "handoff-mem" in oc_data["mcp"]

    # --- STEP B: Idempotency check (2nd install produces ALL unchanged & ZERO extra backups) ---
    bak_count_before = len(list(fake_home.rglob("*.bak.*"))) + len(list(fake_ws.rglob("*.bak.*")))
    rc2 = main(
        [
            "install",
            "--target",
            "auto",
            "--workspace",
            str(fake_ws),
            "--home-dir",
            str(fake_home),
            "--json",
        ]
    )
    assert rc2 == 0
    inst2 = json.loads(capsys.readouterr().out)
    assert all(a["status"] == "unchanged" for a in inst2["actions"])
    bak_count_after = len(list(fake_home.rglob("*.bak.*"))) + len(list(fake_ws.rglob("*.bak.*")))
    assert bak_count_after == bak_count_before

    # --- STEP C: `handoff-mem doctor --test-hook` sees all 4 harnesses wired + hook self-test PASS ---
    rc_doc = main(
        [
            "doctor",
            "--workspace",
            str(fake_ws),
            "--home-dir",
            str(fake_home),
            "--test-hook",
            "--json",
        ]
    )
    assert rc_doc == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["hook_self_test"]["passed"] is True
    for hname in ("antigravity", "claude-code", "codex", "cursor"):
        st = doc["harness_installations"][hname]
        assert st["detected"] is True
        assert st["mcp_configured"] is True
        assert st["hooks_configured"] is True

    # --- STEP D: `--uninstall` cleanly strips ONLY handoff-mem entries & preserves user data ---
    rc_un = main(
        [
            "install",
            "--target",
            "auto",
            "--uninstall",
            "--workspace",
            str(fake_ws),
            "--home-dir",
            str(fake_home),
            "--json",
        ]
    )
    assert rc_un == 0
    un_res = json.loads(capsys.readouterr().out)
    assert un_res["ok"] is True

    assert not (fake_home / ".agents" / "skills" / "handoff-mem" / "SKILL.md").exists()
    assert not (cc_dir / "skills" / "handoff-mem" / "SKILL.md").exists()
    assert not (cur_dir / "rules" / "handoff-mem.mdc").exists()
    assert not (fake_ws / ".clinerules" / "handoff-mem.md").exists()

    # User data 100% preserved across every config file
    agy_mcp_u = json.loads((agy_cfg / "mcp_config.json").read_text(encoding="utf-8"))
    assert list(agy_mcp_u["mcpServers"].keys()) == ["user-existing-mcp"]
    agy_hooks_u = json.loads((agy_cfg / "hooks.json").read_text(encoding="utf-8"))
    assert list(agy_hooks_u.keys()) == ["other-plugin"]

    cc_set_u = json.loads((cc_dir / "settings.json").read_text(encoding="utf-8"))
    assert cc_set_u["env"]["MY_KEEP_VAR"] == "1"
    assert len(cc_set_u["hooks"]["Stop"]) == 1
    assert "user-stop-hook" in cc_set_u["hooks"]["Stop"][0]["hooks"][0]["command"]
    assert "PreCompact" not in cc_set_u["hooks"]

    proj_mcp_u = json.loads((fake_ws / ".mcp.json").read_text(encoding="utf-8"))
    assert list(proj_mcp_u["mcpServers"].keys()) == ["existing-proj-mcp"]

    codex_toml_u = (codex_dir / "config.toml").read_text(encoding="utf-8")
    assert "handoff_mem" not in codex_toml_u
    assert "model_auto_compact_token_limit" not in codex_toml_u
    if tomllib is not None:
        parsed_u = tomllib.loads(codex_toml_u)
        assert parsed_u["notify"][1] == "turn-ended"
        assert parsed_u["mcp_servers"]["existing_tool"]["command"] == "python"
        assert "handoff_mem" not in parsed_u["mcp_servers"]

    cur_hooks_u = json.loads((cur_dir / "hooks.json").read_text(encoding="utf-8"))
    assert len(cur_hooks_u["hooks"]["stop"]) == 1
    assert "user-cursor-stop" in cur_hooks_u["hooks"]["stop"][0]["command"]

    oc_u = json.loads((fake_ws / "opencode.json").read_text(encoding="utf-8"))
    assert list(oc_u["mcp"].keys()) == ["oc-existing"]


def test_installer_refuses_corrupted_json_and_preserves_custom_codex_limit(tmp_path: Path) -> None:
    """Corrupted JSON is never overwritten; user-defined Codex model_auto_compact_token_limit is preserved across install/uninstall."""
    home = tmp_path / "home"
    ws = tmp_path / "ws"
    ws.mkdir()
    agy_cfg = home / ".gemini" / "config"
    agy_cfg.mkdir(parents=True)
    bad_json = '{"mcpServers": {BROKEN JSON'
    (agy_cfg / "mcp_config.json").write_text(bad_json, encoding="utf-8")

    res = install_harnesses(target="antigravity", workspace=ws, home_dir=home)
    assert res["ok"] is False
    mcp_act = [a for a in res["actions"] if a["action"] == "merge_mcp_config"][0]
    assert mcp_act["status"] == "error_invalid_json"
    assert (agy_cfg / "mcp_config.json").read_text(encoding="utf-8") == bad_json

    # User-specified model_auto_compact_token_limit = 250000 must stay untouched through install & uninstall
    user_toml = 'model_auto_compact_token_limit = 250000\n\n[mcp_servers.a]\ncommand = "x"\n'
    merged = merge_codex_config_toml_text(user_toml, mcp_command="/bin/handoff-mem-mcp")
    assert "model_auto_compact_token_limit = 250000" in merged
    assert "272000" not in merged
    unmerged = uninstall_codex_config_toml_text(merged)
    assert "model_auto_compact_token_limit = 250000" in unmerged
    assert "handoff_mem" not in unmerged


def test_windows_posix_hook_command_quoting_executes_cleanly(tmp_path: Path) -> None:
    """Verify format_hook_command quotes paths with spaces safely so the OS shell executes them cleanly."""
    spaced_ws = tmp_path / "dir with spaces"
    spaced_ws.mkdir()
    cmd = format_hook_command(
        sys.executable,
        ["-m", "handoff_mem.cli", "hook", "--harness", "antigravity", "--event", "SessionStart", "--workspace", str(spaced_ws)],
    )
    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    env = dict(os.environ)
    env["PYTHONPATH"] = src_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    proc = subprocess.run(
        f"cmd.exe /c {cmd}" if os.name == "nt" else ["/bin/sh", "-c", cmd],
        input="{}",
        text=True,
        capture_output=True,
        env=env,
        timeout=15,
    )
    assert proc.returncode == 0, f"Shell command failed ({cmd}): {proc.stderr}"
    assert json.loads(proc.stdout.strip()) == {}


def test_antigravity_preinvocation_skips_disk_scan_when_invocation_num_gt_1(
    tmp_path: Path, monkeypatch
) -> None:
    """Antigravity PreInvocation with invocationNum > 1 must short-circuit before scanning disk unless forced."""
    import handoff_mem.hooks as hooks_mod

    ws = tmp_path / "ws"
    ws.mkdir()
    conv = tmp_path / "brain" / "sess-multi-step"
    _write_jsonl(
        conv / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {"type": "USER_INPUT", "content": "run multi-tool step"},
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-xhigh",
                "input_tokens": 10_000,
                "cache_read_tokens": 450_000,
                "created_at": "2026-12-30T01:00:00Z",
            },
        ],
    )

    scan_calls = 0
    orig_scan = hooks_mod.scan_antigravity_session

    def _counted_scan(*args, **kwargs):
        nonlocal scan_calls
        scan_calls += 1
        return orig_scan(*args, **kwargs)

    monkeypatch.setattr(hooks_mod, "scan_antigravity_session", _counted_scan)
    monkeypatch.delenv("HANDOFF_MEM_HOOK_FORCE", raising=False)

    base_payload = {
        "hookEventName": "PreInvocation",
        "conversationId": "sess-multi-step",
        "rootConversationId": "sess-multi-step",
        "artifactDirectoryPath": str(conv),
        "workspacePaths": [str(ws)],
    }

    # invocationNum=2 and 5 -> immediate `{}` with ZERO disk scans!
    assert run_hook_event("antigravity", dict(base_payload, invocationNum=2), home_dir=tmp_path) == {}
    assert run_hook_event("antigravity", dict(base_payload, invocationNum=5), home_dir=tmp_path) == {}
    assert scan_calls == 0

    # invocationNum=1 -> scans once and emits alert (first-compact advisory at Compact 0)
    out1 = run_hook_event("antigravity", dict(base_payload, invocationNum=1), home_dir=tmp_path)
    assert scan_calls == 1
    assert "FIRST_COMPACT_ADVISORY" in out1["injectSteps"][0]["systemMessage"]["systemMessage"]

    # Explicit no_cooldown=True still allows forced testing even when invocationNum=2
    out_forced = run_hook_event(
        "antigravity", dict(base_payload, invocationNum=2), no_cooldown=True, home_dir=tmp_path
    )
    assert scan_calls == 2
    assert "first compact advisory" in out_forced["injectSteps"][0]["systemMessage"]["systemMessage"]


def test_install_pin_workspace_flag_opt_in_for_global_hooks(tmp_path: Path) -> None:
    """Global hooks omit --workspace by default and include it only when --pin-workspace is explicitly set."""
    home = tmp_path / "home"
    ws = tmp_path / "proj"
    ws.mkdir()
    (home / ".gemini" / "config").mkdir(parents=True)
    (home / ".claude").mkdir(parents=True)
    (home / ".codex").mkdir(parents=True)

    # Default: pin_workspace=False -> NO --workspace in global hooks
    res_default = install_harnesses(target="auto", workspace=ws, home_dir=home)
    assert res_default["ok"] is True
    agy_h = json.loads((home / ".gemini" / "config" / "hooks.json").read_text(encoding="utf-8"))
    assert "--workspace" not in agy_h["handoff-mem"]["PreInvocation"][0]["command"]
    assert "--role auto" in agy_h["handoff-mem"]["PreInvocation"][0]["command"]

    # Opt-in: pin_workspace=True -> pins --workspace into global hooks AND global MCP
    res_pinned = install_harnesses(target="auto", workspace=ws, home_dir=home, pin_workspace=True)
    assert res_pinned["ok"] is True
    agy_h2 = json.loads((home / ".gemini" / "config" / "hooks.json").read_text(encoding="utf-8"))
    assert "--workspace" in agy_h2["handoff-mem"]["PreInvocation"][0]["command"]
    agy_m2 = json.loads((home / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))
    assert "--workspace" in agy_m2["mcpServers"]["handoff-mem"]["args"]
    cc_s2 = json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert "--workspace" in cc_s2["hooks"]["Stop"][0]["hooks"][0]["command"]
    cdx_h2 = json.loads((home / ".codex" / "hooks.json").read_text(encoding="utf-8"))
    assert "--workspace" in cdx_h2["hooks"]["Stop"][0]["hooks"][0]["command"]
    cdx_toml2 = (home / ".codex" / "config.toml").read_text(encoding="utf-8")
    assert "--workspace" in cdx_toml2


# ---------------------------------------------------------------------------
# Audit Regression Tests (S0-1, S0-2, S1-1..S1-6, S2-2..S2-6)
# ---------------------------------------------------------------------------


def test_s0_1_shell_quoting_cwe78_posix_and_real_windows_cmd_exe(tmp_path: Path) -> None:
    """S0-1 regression: POSIX shlex.quote blocks $()/backticks; Windows cmd.exe /c `call` runs (x86) + spaces + blocks %PATH%."""
    from handoff_mem.adapters.base import quote_shell_arg

    # 1. POSIX branch: command injection payloads MUST be single-quoted literally via shlex.quote
    posix_cmd = format_hook_command(
        "/opt/my app/handoff-mem",
        ["hook", "--workspace", "/tmp/$(id)/`whoami`/$HOME"],
        platform_name="posix",
    )
    assert "'/tmp/$(id)/`whoami`/$HOME'" in posix_cmd
    assert not posix_cmd.startswith("call ")

    # 2. Control characters / newlines rejected on both platforms
    with pytest.raises(ValueError, match="control or newline"):
        quote_shell_arg("foo\nbar", platform_name="posix")
    with pytest.raises(ValueError, match="control or newline"):
        quote_shell_arg("foo\r\nbar", platform_name="nt")

    # 3. Windows branch format check: uses `call ` prefix and neutralizes %VAR%
    win_cmd = format_hook_command(
        r"C:\Program Files (x86)\My App\handoff-mem.exe",
        ["hook", "--workspace", r"D:\My Projects\100%PATH%\demo"],
        platform_name="nt",
    )
    assert win_cmd.startswith('call "C:\\Program Files (x86)\\My App\\handoff-mem.exe"')
    assert '"^%"PATH"^%"' in win_cmd

    # 4. Real execution test on current OS (Windows cmd.exe /c with spaces, (x86), &, and %PATH%!)
    if os.name == "nt":
        bin_dir = tmp_path / "Program Files (x86)" / "My App"
        bin_dir.mkdir(parents=True)
        ws_dir = tmp_path / "My Projects & (Demo)"
        ws_dir.mkdir(parents=True)
        wrapper = bin_dir / "handoff-mem.cmd"
        src_dir = str(Path(__file__).resolve().parents[1] / "src")
        wrapper.write_text(
            f'@"{sys.executable}" -m handoff_mem.cli %*\r\n',
            encoding="utf-8",
        )
        real_cmd = format_hook_command(
            str(wrapper),
            [
                "hook",
                "--harness",
                "cursor",
                "--event",
                "stop",
                "--role",
                "auto",
                "--workspace",
                str(ws_dir),
                "--home-dir",
                str(tmp_path),
            ],
        )
        assert real_cmd.startswith("call ")
        env = dict(os.environ)
        env["PYTHONPATH"] = src_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        proc = subprocess.run(
            f"cmd.exe /c {real_cmd}",
            input="{}",
            text=True,
            capture_output=True,
            env=env,
            timeout=15,
        )
        assert proc.returncode == 0, f"cmd.exe failed ({real_cmd}): {proc.stderr}"
        assert json.loads(proc.stdout.strip()) == {}

        # Verify %PATH% is NOT expanded when passed through real cmd.exe /c
        echo_cmd = format_hook_command(
            sys.executable,
            ["-c", "import sys; print(sys.argv[1])", r"C:\100%PATH%\safe"],
        )
        proc_pct = subprocess.run(f"cmd.exe /c {echo_cmd}", text=True, capture_output=True, timeout=15)
        assert proc_pct.returncode == 0
        assert proc_pct.stdout.strip() == r"C:\100%PATH%\safe"


def test_s0_2_codex_toml_multiline_quoted_unclosed_bom_and_corrupt_guards(tmp_path: Path) -> None:
    """S0-2 regression: TOML lexical scanner handles multiline arrays/strings, quoted keys/tables, BOM, unclosed fences, and corrupt TOML."""
    try:
        import tomllib  # Python 3.11+
    except ImportError:
        tomllib = None

    from handoff_mem.installer import TomlMergeError

    # 1. Multiline notify array + multiline string containing fake `[fake_table]` + UTF-8 BOM
    #    Explicit token_limit still places cleanly before [features], while default omits self-planted 272000!
    complex_toml = (
        "\ufeff"
        + 'notify = [\n'
        + '  "C:\\\\Program Files\\\\Codex\\\\tool.exe",\n'
        + '  "turn-ended",\n'
        + ']\n'
        + 'description = """\n'
        + '[not_a_real_table]\n'
        + '"""\n\n'
        + '[features]\n'
        + 'shell_snapshot = true\n'
    )
    merged_default = merge_codex_config_toml_text(complex_toml, mcp_command="/usr/bin/handoff-mem-mcp")
    assert "model_auto_compact_token_limit" not in merged_default
    assert 'command = "/usr/bin/handoff-mem-mcp"' in merged_default

    merged = merge_codex_config_toml_text(
        complex_toml, mcp_command="/usr/bin/handoff-mem-mcp", token_limit=272_000
    )
    assert merged.index("model_auto_compact_token_limit = 272000") < merged.index("[features]")
    assert merged.index('"""\n') < merged.index("model_auto_compact_token_limit = 272000")
    assert 'command = "/usr/bin/handoff-mem-mcp"' in merged
    if tomllib is not None:
        parsed = tomllib.loads(merged)
        assert parsed["model_auto_compact_token_limit"] == 272_000
        assert parsed["notify"] == [r"C:\Program Files\Codex\tool.exe", "turn-ended"]
        assert "[not_a_real_table]" in parsed["description"]
        assert parsed["mcp_servers"]["handoff_mem"]["command"] == "/usr/bin/handoff-mem-mcp"

    # 2. Quoted root key `"model_auto_compact_token_limit"` preserved without duplicate
    quoted_key_toml = '"model_auto_compact_token_limit" = 250000\n\n[mcp_servers.other]\ncommand = "x"\n'
    merged_qk = merge_codex_config_toml_text(quoted_key_toml, mcp_command="/bin/hm-mcp")
    assert "272000" not in merged_qk
    assert '"model_auto_compact_token_limit" = 250000' in merged_qk
    if tomllib is not None:
        parsed_qk = tomllib.loads(merged_qk)
        assert parsed_qk["model_auto_compact_token_limit"] == 250_000
        assert "handoff_mem" in parsed_qk["mcp_servers"]

    # 3. Quoted table `[mcp_servers."handoff_mem"]` cleanly replaced without duplicate key error
    quoted_tbl = '[mcp_servers."handoff_mem"]\ncommand = "old-mcp"\nargs = []\n'
    merged_qt = merge_codex_config_toml_text(quoted_tbl, mcp_command="/bin/new-mcp")
    assert 'command = "/bin/new-mcp"' in merged_qt
    assert "old-mcp" not in merged_qt
    if tomllib is not None:
        parsed_qt = tomllib.loads(merged_qt)
        assert parsed_qt["mcp_servers"]["handoff_mem"]["command"] == "/bin/new-mcp"

    # 4. Custom subtable `[mcp_servers.handoff_mem.env]` preserved (no duplicate collision!)
    subtable_toml = (
        '[mcp_servers.handoff_mem]\ncommand = "custom-mcp"\nargs = []\n\n'
        '[mcp_servers.handoff_mem.env]\nFOO = "bar"\n'
    )
    merged_sub = merge_codex_config_toml_text(subtable_toml, mcp_command="/bin/hm-mcp")
    assert 'FOO = "bar"' in merged_sub
    assert "# >>> handoff-mem managed >>>" not in merged_sub
    if tomllib is not None:
        parsed_sub = tomllib.loads(merged_sub)
        assert parsed_sub["mcp_servers"]["handoff_mem"]["env"]["FOO"] == "bar"

    # 5. Unclosed `# >>> handoff-mem managed >>>` marker MUST raise TomlMergeError and NEVER swallow user config!
    unclosed_toml = (
        "# >>> handoff-mem managed >>>\n"
        "[mcp_servers.handoff_mem]\n"
        'command = "old"\n\n'
        "[mcp_servers.precious_user_mcp]\n"
        'command = "keep-me"\n'
    )
    with pytest.raises(TomlMergeError, match="Unclosed"):
        merge_codex_config_toml_text(unclosed_toml, mcp_command="/bin/hm-mcp")
    with pytest.raises(TomlMergeError, match="Unclosed"):
        uninstall_codex_config_toml_text(unclosed_toml)

    # 6. Corrupt TOML file on disk is refused without modifying file (strictly enforced on Python 3.11+ with stdlib tomllib)
    if tomllib is not None:
        home = tmp_path / "home"
        ws = tmp_path / "ws"
        ws.mkdir()
        cdx_dir = home / ".codex"
        cdx_dir.mkdir(parents=True)
        bad_toml = "[broken_table\nfoo = 123\n"
        (cdx_dir / "config.toml").write_text(bad_toml, encoding="utf-8")
        res = install_harnesses(target="codex", workspace=ws, home_dir=home)
        assert res["ok"] is False
        toml_act = [a for a in res["actions"] if a["action"] == "merge_codex_toml"][0]
        assert toml_act["status"] == "error_invalid_toml"
        assert (cdx_dir / "config.toml").read_text(encoding="utf-8") == bad_toml


def test_s1_2_s1_3_s1_5_s2_6_precise_hook_matching_bom_json_shared_skill_and_missing_bin(
    tmp_path: Path, monkeypatch
) -> None:
    """Regressions for S1-2 (mixed matcher & path safety), S1-3 (BOM & invalid UTF-8 JSON), S1-5 (shared SKILL.md & missing bin warning), S2-6 (empty hooks cleanup)."""
    home = tmp_path / "home"
    ws = tmp_path / "ws"
    ws.mkdir()

    # S1-3: UTF-8 BOM in ~/.claude/settings.json + S1-2: co-located user hook in shared matcher + user script under a handoff-mem dir
    cc_dir = home / ".claude"
    cc_dir.mkdir(parents=True)
    settings_path = cc_dir / "settings.json"
    user_script_cmd = r"python C:\workspace\handoff-mem\scripts\my_check.py"
    bom_payload = {
        "env": {"KEEP": "yes"},
        "hooks": {
            "PreCompact": [
                {
                    "matcher": "auto",
                    "hooks": [
                        {"type": "command", "command": user_script_cmd},
                        {"type": "command", "command": "handoff-mem status --harness claude-code --auto-scan --compact-guard"},
                    ],
                }
            ]
        },
    }
    settings_path.write_bytes(b"\xef\xbb\xbf" + json.dumps(bom_payload, indent=2).encode("utf-8"))

    # Install claude-code -> replaces old handoff-mem status hook while keeping user_script_cmd inside the shared matcher!
    res = install_harnesses(target="claude-code", workspace=ws, home_dir=home)
    assert res["ok"] is True
    after_install = json.loads(settings_path.read_text(encoding="utf-8"))
    pre_cmds = [h["command"] for grp in after_install["hooks"]["PreCompact"] for h in grp["hooks"]]
    assert user_script_cmd in pre_cmds
    assert any("hook --harness claude-code --event PreCompact" in c for c in pre_cmds)
    assert not any("status --harness claude-code" in c for c in pre_cmds)

    # Uninstall claude-code -> removes ONLY handoff-mem hooks, preserves user_script_cmd, cleans empty Stop/SessionStart
    res_un = uninstall_harnesses(target="claude-code", workspace=ws, home_dir=home)
    assert res_un["ok"] is True
    after_un = json.loads(settings_path.read_text(encoding="utf-8"))
    assert after_un["env"]["KEEP"] == "yes"
    assert [h["command"] for grp in after_un["hooks"]["PreCompact"] for h in grp["hooks"]] == [user_script_cmd]
    assert "Stop" not in after_un["hooks"]
    assert "SessionStart" not in after_un["hooks"]

    # S2-6: When ALL hooks removed (no user hooks), empty `"hooks": {}` key is also cleaned up
    cur_dir = ws / ".cursor"
    cur_dir.mkdir(parents=True)
    install_harnesses(target="cursor", workspace=ws, home_dir=home)
    uninstall_harnesses(target="cursor", workspace=ws, home_dir=home)
    cur_hooks_after = json.loads((cur_dir / "hooks.json").read_text(encoding="utf-8"))
    assert "hooks" not in cur_hooks_after

    # S1-3: Non-UTF-8 corrupted bytes in JSON returns error_invalid_json without crashing
    agy_cfg = home / ".gemini" / "config"
    agy_cfg.mkdir(parents=True)
    (agy_cfg / "mcp_config.json").write_bytes(b"\xff\xfe\x00invalid-utf8")
    res_bad = install_harnesses(target="antigravity", workspace=ws, home_dir=home)
    assert res_bad["ok"] is False
    assert any(a["status"] == "error_invalid_json" for a in res_bad["actions"])

    # S1-5: Shared ~/.agents/skills/handoff-mem/SKILL.md preserved when uninstalling only codex while antigravity remains
    home2 = tmp_path / "home2"
    (home2 / ".gemini" / "config").mkdir(parents=True)
    (home2 / ".codex").mkdir(parents=True)
    assert install_harnesses(target="auto", workspace=ws, home_dir=home2)["ok"] is True
    shared_skill = home2 / ".agents" / "skills" / "handoff-mem" / "SKILL.md"
    assert shared_skill.exists()

    un_codex = uninstall_harnesses(target="codex", workspace=ws, home_dir=home2)
    assert un_codex["ok"] is True
    assert shared_skill.exists()
    assert any(a["status"] == "kept_shared_skill" for a in un_codex["actions"])

    # Now uninstall antigravity too -> shared SKILL.md is cleanly removed
    un_agy = uninstall_harnesses(target="antigravity", workspace=ws, home_dir=home2)
    assert un_agy["ok"] is True
    assert not shared_skill.exists()

    # S1-5: Missing executables on PATH emit explicit warning
    import handoff_mem.installer as inst_mod

    monkeypatch.setattr(
        inst_mod,
        "resolve_binary_paths_detailed",
        lambda **kw: ("handoff-mem", "handoff-mem-mcp", False, False),
    )
    home3 = tmp_path / "home3"
    (home3 / ".claude").mkdir(parents=True)
    res_warn = install_harnesses(target="claude-code", workspace=ws, home_dir=home3)
    assert res_warn["cli_found"] is False
    assert res_warn["mcp_found"] is False
    assert any("executable not found on PATH" in w for w in res_warn["warnings"])


def test_s1_4_s1_6_s2_2_s2_3_s2_4_hooks_scanners_receipts_and_cli_regressions(
    tmp_path: Path, capsys
) -> None:
    """Regressions for Codex stop_hook_active & session matching, ASCII hook output, Claude 1M & compact_failed, Stop copy, --context-tokens, Codex dedup turns, Antigravity receipts."""
    from handoff_mem.adapters.base import infer_model_context_limit
    from handoff_mem.receipts import search_receipts

    # S1-6 & v0.3.0 capabilities: verified windows only (no speculative 1M guessing!)
    assert infer_model_context_limit("claude-sonnet-5-5", "claude-code", default=400_000) == 400_000
    assert infer_model_context_limit("claude-opus-4-6-1m", "claude-code", default=400_000) == 400_000
    assert infer_model_context_limit("claude-opus-4-6-1m", "direct-api") == 1_000_000
    assert infer_model_context_limit("gemini-4-neon-xhigh", "antigravity") == 512_000
    assert infer_model_context_limit("o3-mini", "codex", default=200_000) == 272_000
    assert infer_model_context_limit("my-foo1bar-model", "antigravity", default=0) == 0

    # S1-6 & S2-4: Claude Code `compact_failed` / `compact_skipped` NOT counted; `<synthetic>` NOT counted in turns
    cc_1m = tmp_path / "cc_1m.jsonl"
    _write_jsonl(
        cc_1m,
        [
            {"type": "user", "message": {"role": "user", "content": "turn 1"}},
            {"type": "system", "subtype": "compact_failed"},
            {"type": "system", "subtype": "compact_skipped"},
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "model": "claude-sonnet-5-5",
                    "usage": {"input_tokens": 100_000, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 200_000},
                    "content": [{"type": "text", "text": "ok"}],
                },
            },
            {
                "type": "assistant",
                "message": {"role": "assistant", "model": "<synthetic>", "usage": {"input_tokens": 0}, "content": []},
            },
        ],
    )
    sc_1m = scan_claude_session(cc_1m)
    assert sc_1m.context_limit == 400_000
    assert sc_1m.compact_count == 0
    assert sc_1m.estimated_turns == 2
    assert sc_1m.estimated_context_tokens == 300_000

    # S2-4: Codex does NOT double-count when both response_item(role=user) and event_msg(user_message) appear
    cdx_home = tmp_path / "cdx_home"
    cdx_sess_dir = cdx_home / ".codex" / "sessions"
    cdx_target = cdx_sess_dir / "rollout-2026-12-30-sess-target-999.jsonl"
    cdx_other = cdx_sess_dir / "rollout-2026-12-30-sess-other-111.jsonl"
    _write_jsonl(
        cdx_target,
        [
            {"type": "response_item", "payload": {"role": "user", "content": [{"type": "input_text", "text": "q1"}]}},
            {"type": "event_msg", "payload": {"type": "user_message", "text": "q1"}},
            {"type": "token_usage_record", "payload": {"usage": {"input_tokens": 240_000}}},
        ],
    )
    _write_jsonl(cdx_other, [{"type": "token_usage_record", "payload": {"usage": {"input_tokens": 10_000}}}])
    os.utime(cdx_target, (1_700_000_000, 1_700_000_000))
    os.utime(cdx_other, (1_800_000_000, 1_800_000_000))

    sc_cdx = scan_codex_session(cdx_target)
    assert sc_cdx.estimated_turns == 1
    assert sc_cdx.total_user_turns == 1

    # S1-4 & S2-2 & S2-4: Codex hook matches exact session_id file (240K/272K = 88.2% first-compact advisory), uses Stop-tailored wording, and guards stop_hook_active/subagent
    ws = tmp_path / "ws"
    ws.mkdir()
    cdx_alert = run_hook_event(
        "codex",
        {"event": "Stop", "session_id": "sess-target-999", "cwd": str(ws)},
        no_cooldown=True,
        home_dir=cdx_home,
    )
    assert "FIRST_COMPACT_ADVISORY" in cdx_alert["systemMessage"]
    assert "do NOT re-answer" in cdx_alert["systemMessage"]

    assert (
        run_hook_event(
            "codex",
            {"event": "Stop", "session_id": "sess-target-999", "cwd": str(ws), "stop_hook_active": True},
            no_cooldown=True,
            home_dir=cdx_home,
        )
        == {}
    )
    assert (
        run_hook_event(
            "codex",
            {"event": "Stop", "session_id": "sess-target-999", "cwd": str(ws), "stop_hook_active": "true"},
            no_cooldown=True,
            home_dir=cdx_home,
        )
        == {}
    )
    assert (
        run_hook_event(
            "codex",
            {"event": "Stop", "session_id": "sess-target-999", "cwd": str(ws), "is_subagent": True},
            no_cooldown=True,
            home_dir=cdx_home,
        )
        == {}
    )

    # S1-4: CLI `hook` emits pure ASCII-escaped JSON (never fails even on strict ASCII/GBK pipes with CJK cold memory)
    with ColdDB(ws / ".handoff-mem" / "memory.sqlite3") as db:
        db.record(kind="decision", title="中文决策不炸GBK", body="验证纯ASCII转义输出", importance=5)
    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    env = dict(os.environ)
    env["PYTHONPATH"] = src_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONIOENCODING"] = "ascii"
    proc = subprocess.run(
        [sys.executable, "-m", "handoff_mem.cli", "hook", "--harness", "antigravity", "--event", "SessionStart", "--workspace", str(ws)],
        input=b"{}",
        capture_output=True,
        env=env,
        timeout=15,
    )
    assert proc.returncode == 0
    raw_bytes = proc.stdout.strip()
    assert raw_bytes.isascii()  # Guaranteed safe on GBK/cp1252/ASCII pipes!
    decoded = json.loads(raw_bytes.decode("ascii"))
    assert "中文决策不炸GBK" in decoded["injectSteps"][0]["systemMessage"]["systemMessage"]

    # S2-3: CLI `status --scan-path ... --context-tokens` recalculates effective_context_pct (256K / 512K = 50.0% on Neon!)
    conv = tmp_path / "brain" / "sess-tok-override"
    _write_jsonl(
        conv / ".system_generated" / "logs" / "transcript.jsonl",
        [
            {"type": "USER_INPUT", "content": "receipt_modern_type_marker"},
            {"type": "PLANNER_RESPONSE", "model": "gemini-4-neon", "input_tokens": 100_000, "cache_read_tokens": 0},
        ],
    )
    assert (
        main(
            [
                "status",
                "--harness",
                "antigravity",
                "--scan-path",
                str(conv),
                "--context-tokens",
                "256000",
                "--json",
            ]
        )
        == 0
    )
    st_ov = json.loads(capsys.readouterr().out)
    assert st_ov["effective_context_limit"] == 512_000
    assert st_ov["effective_context_pct"] == pytest.approx(50.0)

    # S2-4: receipts.py parses modern Antigravity `type: "USER_INPUT"` lines (not only legacy `step_type`)
    hits = search_receipts("receipt_modern_type_marker", [str(conv / ".system_generated" / "logs" / "transcript.jsonl")])
    assert len(hits) == 1
    assert hits[0].harness == "antigravity"
    assert hits[0].role == "user"


# ---------------------------------------------------------------------------
# Human Interactive Setup Wizard, AI Non-Blocking `setup --yes`, & Remote Scripts
# ---------------------------------------------------------------------------


def test_setup_wizard_human_interactive_full_flow_and_gitignore_idempotency(tmp_path: Path) -> None:
    """Human interactive wizard: select 1,2 -> init+gitignore(y) -> hooks(y) -> proceed(y); idempotent .gitignore."""
    home = tmp_path / "home"
    ws = tmp_path / "proj"
    ws.mkdir()
    (home / ".gemini" / "config").mkdir(parents=True)
    (home / ".claude").mkdir(parents=True)
    (home / ".codex").mkdir(parents=True)

    # Pre-seed .gitignore with CRLF to ensure ensure_gitignore_entry preserves existing content & is idempotent
    gi = ws / ".gitignore"
    gi.write_bytes(b"node_modules/\r\n.env")

    answers = iter(["1,2", "y", "y", "y"])
    printed: list[str] = []

    res = run_setup_wizard(
        workspace=ws,
        home_dir=home,
        interactive=True,
        input_fn=lambda _p: next(answers),
        output_fn=printed.append,
    )
    assert res["ok"] is True
    assert res["cancelled"] is False
    assert res["interactive"] is True
    assert res["targets_selected"] == ["antigravity", "claude-code"]
    assert res["install_hooks"] is True
    assert res["hook_self_test"]["passed"] is True

    # Project cold vault & .gitignore created/updated cleanly
    assert (ws / ".handoff-mem" / "memory.sqlite3").exists()
    gi_text = gi.read_text(encoding="utf-8")
    assert "node_modules/" in gi_text and ".env" in gi_text and ".handoff-mem/" in gi_text
    # Second call is strictly idempotent (no duplicate line)
    gi_again = ensure_gitignore_entry(ws, ".handoff-mem/")
    assert gi_again["status"] == "unchanged"
    assert gi.read_text(encoding="utf-8").count(".handoff-mem") == 1

    # Selected Antigravity & Claude Code installed; unselected Codex NOT touched!
    assert (home / ".gemini" / "config" / "mcp_config.json").exists()
    assert (home / ".gemini" / "config" / "hooks.json").exists()
    assert (home / ".claude" / "settings.json").exists()
    assert (ws / ".mcp.json").exists()
    assert not (home / ".codex" / "config.toml").exists()
    assert not (home / ".codex" / "hooks.json").exists()
    assert any("Restart your AI client" in line for line in printed)


def test_setup_wizard_human_disables_hooks_and_no_hooks_cli_flag(tmp_path: Path, capsys) -> None:
    """Selecting 'n' on hooks prompt (or passing --no-hooks) installs Skill + MCP only without writing hooks."""
    home = tmp_path / "home"
    ws = tmp_path / "proj"
    ws.mkdir()
    (home / ".gemini" / "config").mkdir(parents=True)
    (home / ".claude").mkdir(parents=True)

    # Press Enter (all detected) -> y (init) -> n (disable hooks!) -> y (proceed)
    answers = iter(["", "y", "n", "y"])
    res = run_setup_wizard(
        workspace=ws,
        home_dir=home,
        interactive=True,
        input_fn=lambda _p: next(answers),
        output_fn=lambda _s: None,
    )
    assert res["ok"] is True
    assert res["install_hooks"] is False

    # Skill & MCP installed
    assert (home / ".agents" / "skills" / "handoff-mem" / "SKILL.md").exists()
    assert (home / ".gemini" / "config" / "mcp_config.json").exists()
    assert (home / ".claude" / "skills" / "handoff-mem" / "SKILL.md").exists()
    assert (ws / ".mcp.json").exists()
    # Hooks NOT written!
    assert not (home / ".gemini" / "config" / "hooks.json").exists()
    assert not (home / ".claude" / "settings.json").exists()

    # Also verify `handoff-mem install --target auto --no-hooks` CLI flag on Cursor
    ws2 = tmp_path / "proj2"
    (ws2 / ".cursor").mkdir(parents=True)
    home2 = tmp_path / "home2"
    home2.mkdir()
    rc = main(["install", "--target", "auto", "--no-hooks", "--workspace", str(ws2), "--home-dir", str(home2), "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert (ws2 / ".cursor" / "mcp.json").exists()
    assert not (ws2 / ".cursor" / "hooks.json").exists()


def test_setup_wizard_human_cancel_makes_zero_file_changes(tmp_path: Path) -> None:
    """Answering 'n' at final confirmation cancels cleanly with zero filesystem mutations."""
    home = tmp_path / "home"
    ws = tmp_path / "proj"
    ws.mkdir()
    (home / ".gemini" / "config").mkdir(parents=True)
    (home / ".claude").mkdir(parents=True)

    answers = iter(["1,2", "y", "y", "n"])
    res = run_setup_wizard(
        workspace=ws,
        home_dir=home,
        interactive=True,
        input_fn=lambda _p: next(answers),
        output_fn=lambda _s: None,
    )
    assert res["ok"] is True
    assert res["cancelled"] is True
    assert not (ws / ".handoff-mem").exists()
    assert not (ws / ".gitignore").exists()
    assert not (home / ".gemini" / "config" / "mcp_config.json").exists()
    assert not (home / ".gemini" / "config" / "hooks.json").exists()
    assert not (home / ".claude" / "settings.json").exists()


def test_setup_ai_non_interactive_yes_and_piped_subprocess(tmp_path: Path, capsys) -> None:
    """AI callers using `setup --yes` OR piped non-TTY `setup` never block on input() and finish end-to-end."""
    home = tmp_path / "home"
    ws = tmp_path / "proj"
    ws.mkdir()
    (home / ".gemini" / "config").mkdir(parents=True)
    (home / ".codex").mkdir(parents=True)

    # 1. Explicit `handoff-mem setup --yes --json`
    rc = main(["setup", "--yes", "--workspace", str(ws), "--home-dir", str(home), "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["interactive"] is False
    assert out["cancelled"] is False
    assert out["init"]["integrity_ok"] is True
    assert out["gitignore"]["status"] == "created"
    assert out["hook_self_test"]["passed"] is True
    assert (ws / ".handoff-mem" / "memory.sqlite3").exists()
    assert (home / ".gemini" / "config" / "hooks.json").exists()
    assert (home / ".codex" / "config.toml").exists()

    # 2. Piped subprocess WITHOUT --yes (simulating AI agent shell tool with non-TTY stdin) -> MUST NOT HANG!
    home2 = tmp_path / "home2"
    ws2 = tmp_path / "proj2"
    ws2.mkdir()
    (home2 / ".claude").mkdir(parents=True)
    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    env = dict(os.environ)
    env["PYTHONPATH"] = src_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "handoff_mem.cli",
            "setup",
            "--workspace",
            str(ws2),
            "--home-dir",
            str(home2),
        ],
        input="",
        text=True,
        capture_output=True,
        env=env,
        timeout=15,
    )
    assert proc.returncode == 0, f"Non-TTY setup failed: {proc.stderr}"
    assert (ws2 / ".handoff-mem" / "memory.sqlite3").exists()
    assert (home2 / ".claude" / "settings.json").exists()
    assert "Hook protocol self-test: PASS" in proc.stdout


def test_install_scripts_ps1_ast_iex_simulation_and_sh_syntax(tmp_path: Path) -> None:
    """Validate install.sh (LF + bash -n when available) and install.ps1 (PowerShell AST + irm|iex empty-path simulation)."""
    repo_root = Path(__file__).resolve().parents[1]
    sh_path = repo_root / "install.sh"
    ps1_path = repo_root / "install.ps1"

    # 1. install.sh must use strict LF line endings
    sh_bytes = sh_path.read_bytes()
    assert b"\r" not in sh_bytes, "install.sh must use LF (Unix) newlines"
    assert "HANDOFF_MEM_YES" in sh_bytes.decode("utf-8")
    assert "/dev/tty" in sh_bytes.decode("utf-8")

    # Run `bash -n` if bash (Git Bash or POSIX bash) is available
    bash_bin = None
    if os.name != "nt":
        import shutil as _shutil

        bash_bin = _shutil.which("bash")
    else:
        git_bash = Path(r"C:\Program Files\Git\bin\bash.exe")
        if git_bash.exists():
            bash_bin = str(git_bash)
    if bash_bin:
        r_sh = subprocess.run([bash_bin, "-n", str(sh_path)], capture_output=True, text=True, timeout=15)
        assert r_sh.returncode == 0, f"bash -n failed: {r_sh.stderr}"

    # 2. Windows PowerShell 5.1 AST parse + real `irm | iex` empty $MyInvocation.MyCommand.Path simulation
    if os.name == "nt":
        import base64

        fake_venv = tmp_path / "nonexistent_venv_must_not_be_created"
        ps_check = (
            "$errors = $null\n"
            f"[void][System.Management.Automation.Language.Parser]::ParseFile('{ps1_path}', [ref]$null, [ref]$errors)\n"
            "if ($errors.Count -gt 0) { $errors | ForEach-Object { Write-Error $_.Message }; exit 2 }\n"
            "$env:HANDOFF_MEM_DRY_RUN = '1'\n"
            "$env:HANDOFF_MEM_YES = '1'\n"
            f"$env:HANDOFF_MEM_VENV = '{fake_venv}'\n"
            "$env:PATH = 'C:\\Windows\\System32;C:\\Windows'\n"
            f"$code = Get-Content -Raw '{ps1_path}'\n"
            "Invoke-Expression $code\n"
            "Write-Output 'IEX_OK'\n"
        )
        encoded = base64.b64encode(ps_check.encode("utf-16-le")).decode("ascii")
        r_ps = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
            capture_output=True,
            text=True,
            timeout=25,
        )
        assert r_ps.returncode == 0, f"install.ps1 AST/iex check failed: {r_ps.stderr}\n{r_ps.stdout}"
        assert "IEX_OK" in r_ps.stdout
        assert not fake_venv.exists(), "DryRun under irm|iex must never create a venv directory!"


def test_setup_invalid_target_typo_returns_error_and_existing_vault_gitignore_preview(
    tmp_path: Path, capsys
) -> None:
    """S1-3 & S2-2 regressions: typo --target returns non-zero with ok=False; existing vault still previews missing .gitignore entry."""
    home = tmp_path / "home"
    ws = tmp_path / "proj"
    ws.mkdir()
    (home / ".gemini" / "config").mkdir(parents=True)

    # S1-3: --target bad_typo MUST fail loudly (never silently return ok=True!)
    rc_bad = main(["setup", "--yes", "--target", "bad_typo", "--workspace", str(ws), "--home-dir", str(home), "--json"])
    assert rc_bad != 0
    out_bad = json.loads(capsys.readouterr().out)
    assert out_bad["ok"] is False
    assert "Invalid --target" in out_bad["error"]

    # S2-2: Pre-existing cold vault with missing .gitignore entry MUST show .gitignore in interactive preview
    from handoff_mem.installer import init_workspace_cold_vault

    init_workspace_cold_vault(ws)
    assert not (ws / ".gitignore").exists()
    printed: list[str] = []
    answers = iter(["1", "y", "n"])  # select 1 -> hooks y -> cancel at preview
    res = run_setup_wizard(
        workspace=ws,
        home_dir=home,
        interactive=True,
        input_fn=lambda _p: next(answers),
        output_fn=printed.append,
    )
    assert res["cancelled"] is True
    assert any(".gitignore" in line and "would_create" in line for line in printed)
    assert not (ws / ".gitignore").exists()


def test_install_ps1_native_stderr_no_crash_and_scope_preservation(tmp_path: Path) -> None:
    """S0-1 & S1-1 & S1-2 regression: PS 5.1 stderr never triggers NativeCommandError, EAP & scope stay clean under irm|iex."""
    if os.name != "nt":
        pytest.skip("Windows PowerShell 5.1 specific regression test")

    import base64

    repo_root = Path(__file__).resolve().parents[1]
    ps1_path = repo_root / "install.ps1"
    fake_venv = tmp_path / "no_venv_here"
    py_exe = sys.executable

    # 1. Verify Invoke-Expression preserves caller's $ErrorActionPreference ("SilentlyContinue") and leaks ZERO variables,
    #    while handling HANDOFF_MEM_YES='true' and HANDOFF_MEM_DRY_RUN='yes'
    ps_scope_test = (
        "$ErrorActionPreference = 'SilentlyContinue'\n"
        "$env:HANDOFF_MEM_DRY_RUN = 'yes'\n"
        "$env:HANDOFF_MEM_YES = 'TRUE'\n"
        f"$env:HANDOFF_MEM_VENV = '{fake_venv}'\n"
        "$env:PATH = 'C:\\Windows\\System32;C:\\Windows'\n"
        f"$code = Get-Content -Raw '{ps1_path}'\n"
        "Invoke-Expression $code\n"
        "Write-Output \"CALLER_EAP=$ErrorActionPreference\"\n"
        "$leaked = @()\n"
        "foreach ($vn in @('HmCli','VenvCli','PyEntry','prevEap','NoMutateVenv','NativeExitCode','state')) {\n"
        "    if ($null -ne (Get-Variable -Name $vn -Scope Local -ErrorAction SilentlyContinue)) { $leaked += $vn }\n"
        "}\n"
        "Write-Output \"LEAKED_COUNT=$($leaked.Count)\"\n"
    )
    b64_scope = base64.b64encode(ps_scope_test.encode("utf-16-le")).decode("ascii")
    r_scope = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", b64_scope],
        capture_output=True,
        text=True,
        timeout=25,
    )
    assert r_scope.returncode == 0, f"PS scope test failed: {r_scope.stderr}\n{r_scope.stdout}"
    assert "CALLER_EAP=SilentlyContinue" in r_scope.stdout
    assert "LEAKED_COUNT=0" in r_scope.stdout

    # 2. Verify Invoke-NativeCommand pattern under PS 5.1 with $ErrorActionPreference='Stop':
    #    native commands writing to stderr with exit 0 AND exit 1 MUST NOT throw NativeCommandError,
    #    and $ErrorActionPreference remains 'Stop' afterward.
    helper_py = tmp_path / "emit_stderr.py"
    helper_py.write_text(
        "import sys\nsys.stderr.write('native stderr line\\n')\nsys.exit(int(sys.argv[1]))\n",
        encoding="utf-8",
    )
    ps_stderr_test = (
        "$ErrorActionPreference = 'Stop'\n"
        "$state = @{ ExitCode = -99 }\n"
        "function Invoke-NativeCommand {\n"
        "    param([string]$Exe, [string[]]$ArgsList, [switch]$Quiet)\n"
        "    $oldEap = $ErrorActionPreference\n"
        "    $hasNativePref = $null -ne (Get-Variable -Name PSNativeCommandUseErrorActionPreference -ErrorAction SilentlyContinue)\n"
        "    $oldNativePref = $null\n"
        "    if ($hasNativePref) { $oldNativePref = $PSNativeCommandUseErrorActionPreference; $PSNativeCommandUseErrorActionPreference = $false }\n"
        "    $ErrorActionPreference = 'Continue'\n"
        "    try {\n"
        "        $global:LASTEXITCODE = 0\n"
        "        if ($Quiet) { & $Exe @ArgsList *> $null } else { & $Exe @ArgsList }\n"
        "        $state.ExitCode = [int]$LASTEXITCODE\n"
        "    } finally {\n"
        "        $ErrorActionPreference = $oldEap\n"
        "        if ($hasNativePref) { $PSNativeCommandUseErrorActionPreference = $oldNativePref }\n"
        "    }\n"
        "}\n"
        f"Invoke-NativeCommand -Exe '{py_exe}' -ArgsList @('{helper_py}', '0')\n"
        "Write-Output \"RC_WARN=$($state.ExitCode)\"\n"
        f"Invoke-NativeCommand -Exe '{py_exe}' -ArgsList @('{helper_py}', '1')\n"
        "Write-Output \"RC_FAIL=$($state.ExitCode)\"\n"
        "Write-Output \"EAP_AFTER=$ErrorActionPreference\"\n"
    )
    b64_stderr = base64.b64encode(ps_stderr_test.encode("utf-16-le")).decode("ascii")
    r_stderr = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", b64_stderr],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert r_stderr.returncode == 0, f"PS stderr resilience test failed: {r_stderr.stderr}\n{r_stderr.stdout}"
    assert "RC_WARN=0" in r_stderr.stdout
    assert "RC_FAIL=1" in r_stderr.stdout
    assert "EAP_AFTER=Stop" in r_stderr.stdout


def test_install_sh_env_bool_normalization_and_missing_option_arg(tmp_path: Path) -> None:
    """S1-2 & S2-1 regressions: install.sh safely normalizes HANDOFF_MEM_YES=true without arithmetic eval and rejects missing option args."""
    import shutil as _shutil

    repo_root = Path(__file__).resolve().parents[1]
    sh_path = repo_root / "install.sh"
    sh_text = sh_path.read_text(encoding="utf-8")

    # Static guarantees: no `-eq` on YES, has parse_bool & require_value
    assert '[[ "$YES" == "1" ]]' in sh_text
    assert 'parse_bool()' in sh_text
    assert 'require_value()' in sh_text

    # Runtime verification via Git Bash / POSIX bash (or WSL bash on Windows)
    bash_cmd: list[str] | None = None
    sh_arg = str(sh_path)
    if os.name != "nt":
        b = _shutil.which("bash")
        if b:
            bash_cmd = [b]
    else:
        git_bash = Path(r"C:\Program Files\Git\bin\bash.exe")
        if git_bash.exists():
            bash_cmd = [str(git_bash)]
        elif _shutil.which("bash"):
            # Convert H:\... -> /mnt/h/... for WSL bash
            drive = sh_path.drive.rstrip(":").lower()
            rest = str(sh_path)[2:].replace("\\", "/")
            sh_arg = f"/mnt/{drive}{rest}"
            bash_cmd = [_shutil.which("bash")]  # type: ignore[list-item]

    if bash_cmd:
        # 1. `HANDOFF_MEM_YES=true` + `--dry-run` with nonexistent venv must exit 0 (no arithmetic error!)
        env = dict(os.environ)
        env["HANDOFF_MEM_YES"] = "true"
        env["HANDOFF_MEM_DRY_RUN"] = "YES"
        env["HANDOFF_MEM_VENV"] = "/tmp/nonexistent_handoff_mem_venv_test"
        r_ok = subprocess.run(
            bash_cmd + [sh_arg, "--skip-install", "--dry-run"],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert r_ok.returncode == 0, f"install.sh HANDOFF_MEM_YES=true failed: {r_ok.stderr}\n{r_ok.stdout}"

        # 2. Missing value after `--target` must exit with code 2 cleanly
        r_miss = subprocess.run(
            bash_cmd + [sh_arg, "--target"],
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert r_miss.returncode == 2
        assert "requires a value" in r_miss.stderr





"""Tests for all CLI subcommands (init, status, record, search, detail, receipt, handoff, slim, install, doctor)."""

from __future__ import annotations

import json
from pathlib import Path

from handoff_mem.cli import main


def test_cli_end_to_end_workflow(tmp_path: Path, capsys) -> None:
    """Exercise all core CLI subcommands cleanly against an isolated temp workspace."""
    ws = str(tmp_path)

    # 1. init
    assert main(["--workspace", ws, "init", "--workspace", ws, "--json"]) == 0
    init_out = json.loads(capsys.readouterr().out)
    assert init_out["initialized"] is True
    assert init_out["integrity_ok"] is True

    # 2. status (status-line and json)
    assert main(["status", "--role", "writing", "--turns", "110", "--context-pct", "31", "--status-line"]) == 0
    st_line = capsys.readouterr().out.strip()
    assert "[GREEN]" in st_line

    # 3. record & search & detail
    assert (
        main(
            [
                "--workspace",
                ws,
                "record",
                "--kind",
                "dead_end",
                "--scope",
                "cli-demo",
                "--title",
                "子目录自动写 CLAUDE.md",
                "--body",
                "会污染用户业务代码仓，严禁采用",
                "--json",
            ]
        )
        == 0
    )
    rec = json.loads(capsys.readouterr().out)
    assert rec["id"] == 1

    assert main(["--workspace", ws, "search", "污染", "--scope", "cli-demo", "--json"]) == 0
    hits = json.loads(capsys.readouterr().out)
    assert len(hits) == 1
    assert "[DEAD_END / 禁区]" in hits[0]["title"]

    assert main(["--workspace", ws, "detail", "1", "--lineage", "--json"]) == 0
    details = json.loads(capsys.readouterr().out)
    assert len(details) == 1

    # 4. receipt search
    tlog = tmp_path / "session.jsonl"
    tlog.write_text(json.dumps({"role": "user", "content": "Verify cli_receipt_token"}) + "\n", encoding="utf-8")
    assert main(["receipt", "cli_receipt_token", "--path", str(tlog), "--json"]) == 0
    rhits = json.loads(capsys.readouterr().out)
    assert len(rhits) == 1
    assert rhits[0]["receipt_ref"].startswith("@receipt:")

    # 5. handoff publish + check
    assert (
        main(
            [
                "--workspace",
                ws,
                "handoff",
                "--scope",
                "cli-demo",
                "--task-id",
                "t-cli",
                "--role",
                "coding",
                "--goal",
                "Verify CLI handoff",
                "--fact",
                "Init succeeded",
                "--decision",
                "Keep stdlib core",
                "--locator",
                "src/handoff_mem/cli.py",
                "--next-step",
                "Run doctor check",
                "--json",
            ]
        )
        == 0
    )
    ho = json.loads(capsys.readouterr().out)
    assert ho["validation"]["passed"] is True
    assert main(["handoff", "--check", ho["snapshot_path"], "--json"]) == 0
    chk = json.loads(capsys.readouterr().out)
    assert chk["passed"] is True

    # 6. slim --simulate
    assert main(["slim", "--simulate", "--sim-images", "8", "--image-mib", "6", "--steps", "20", "--json"]) == 0
    sim = json.loads(capsys.readouterr().out)
    assert sim["total_wire_mib"] > 1000.0

    # 7. install --dry-run (never modifies real home or injects CLAUDE.md)
    assert main(["install", "--target", "all", "--workspace", ws, "--dry-run", "--json"]) == 0
    inst = json.loads(capsys.readouterr().out)
    assert inst["dry_run"] is True
    assert not (tmp_path / "CLAUDE.md").exists()

    # 8. doctor
    assert main(["--workspace", ws, "doctor", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["fts5_available"] is True
    assert doc["db_integrity"]["ok"] is True


def test_cli_workspace_flag_before_or_after_subcommand(tmp_path: Path, capsys) -> None:
    """--workspace and --db work identically whether placed before or after any subcommand."""
    ws_before = tmp_path / "ws_before"
    ws_after = tmp_path / "ws_after"
    ws_before.mkdir()
    ws_after.mkdir()

    # Before subcommand: handoff-mem --workspace X init
    assert main(["--workspace", str(ws_before), "init", "--json"]) == 0
    out1 = json.loads(capsys.readouterr().out)
    assert Path(out1["state_dir"]).resolve() == (ws_before / ".handoff-mem").resolve()

    # After subcommand: handoff-mem init --workspace Y
    assert main(["init", "--workspace", str(ws_after), "--json"]) == 0
    out2 = json.loads(capsys.readouterr().out)
    assert Path(out2["state_dir"]).resolve() == (ws_after / ".handoff-mem").resolve()

    # Subcommand-after --workspace on record & search
    assert (
        main(
            [
                "record",
                "--workspace",
                str(ws_after),
                "--kind",
                "decision",
                "--title",
                "flag position test",
                "--body",
                "works after subcommand",
                "--json",
            ]
        )
        == 0
    )
    capsys.readouterr()

    assert main(["search", "flag position", "--workspace", str(ws_after), "--json"]) == 0
    hits_after = json.loads(capsys.readouterr().out)
    assert len(hits_after) == 1

    # Verify ws_before DB remained isolated (0 hits)
    assert main(["--workspace", str(ws_before), "search", "flag position", "--json"]) == 0
    hits_before = json.loads(capsys.readouterr().out)
    assert len(hits_before) == 0


def test_cli_consecutive_handoffs_auto_revision_and_spawn(tmp_path: Path, capsys, monkeypatch) -> None:
    """Consecutive handoffs auto-increment revision (1->2) and --spawn gracefully degrades or invokes RPC."""
    ws = str(tmp_path)
    monkeypatch.delenv("ANTIGRAVITY_LS_ADDRESS", raising=False)
    monkeypatch.delenv("ANTIGRAVITY_CSRF_TOKEN", raising=False)

    base_args = [
        "handoff",
        "--workspace",
        ws,
        "--scope",
        "auto-rev",
        "--task-id",
        "t-repeat",
        "--role",
        "coding",
        "--goal",
        "Repeat handoff safely",
        "--fact",
        "Tests green",
        "--decision",
        "Auto increment revision",
        "--locator",
        "src/handoff_mem/cli.py",
        "--next-step",
        "Continue next milestone",
        "--spawn",
    ]

    # 1st handoff -> revision 1, graceful spawn skip (exit 0!)
    assert main(base_args) == 0
    out1 = capsys.readouterr().out
    assert "rev 1" in out1
    assert "spawn_status: skipped (Antigravity local server env not detected)" in out1
    assert "Single-Line Pointer Seed:" in out1

    # 2nd handoff for same (scope, task_id) -> revision 2 (no UNIQUE constraint failure!)
    assert main(base_args + ["--json"]) == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["revision"] == 2
    assert out2["validation"]["passed"] is True
    assert "skipped" in out2["spawn"]["spawn_status"]

    # 3rd handoff with mocked Antigravity ConversationService -> revision 3 + spawned!
    import handoff_mem.mcp_server as mcp_mod

    monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", "http://127.0.0.1:41999")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "mock-token-never-printed")
    monkeypatch.setattr(
        mcp_mod,
        "create_pinned_handoff_conversation",
        lambda **kw: {
            "dry_run": False,
            "spawn_status": "spawned",
            "conversation_id": "conv-spawned-3",
            "title": kw["title"],
            "model": kw.get("model", ""),
            "pinned": True,
        },
    )
    assert main(base_args + ["--spawn-model", "pro", "--json"]) == 0
    out3 = json.loads(capsys.readouterr().out)
    assert out3["revision"] == 3
    assert out3["spawn"]["spawn_status"] == "spawned"
    assert out3["spawn"]["conversation_id"] == "conv-spawned-3"
    assert "mock-token-never-printed" not in json.dumps(out3)


def test_cli_install_human_output_and_bundled_skill_parity(tmp_path: Path, capsys) -> None:
    """Human-readable install prints copy-pasteable snippets; repo SKILL.md matches package data/SKILL.md byte-for-byte."""
    import importlib.resources as importlib_resources

    from handoff_mem.cli import _load_bundled_skill_text

    assert main(["install", "--target", "all", "--workspace", str(tmp_path), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "Zero-Intrusion Mode" in out
    assert "PreCompact" in out
    assert "model_auto_compact_token_limit = 272000" in out
    assert "alwaysApply: true" in out
    assert "opencode.json" in out
    assert "handoff-mem-mcp" in out

    # Byte-exact parity between root skills/handoff-mem/SKILL.md and wheel src/handoff_mem/data/SKILL.md
    repo_root = Path(__file__).resolve().parents[1]
    root_skill = (repo_root / "skills" / "handoff-mem" / "SKILL.md").read_bytes()
    pkg_skill = (repo_root / "src" / "handoff_mem" / "data" / "SKILL.md").read_bytes()
    assert root_skill == pkg_skill

    res_bytes = importlib_resources.files("handoff_mem").joinpath("data", "SKILL.md").read_bytes()
    assert res_bytes == root_skill
    assert _load_bundled_skill_text().replace("\r\n", "\n") == root_skill.decode("utf-8").replace("\r\n", "\n")


def test_cli_autoscan_preserves_explicit_governance_flags(tmp_path: Path, capsys) -> None:
    """S0-07 regression: --scan-path / --auto-scan MUST preserve --fact-conflict, --freeze-zone, etc."""
    conv = tmp_path / "brain" / "sess-scan-1"
    logs = conv / ".system_generated" / "logs"
    logs.mkdir(parents=True)
    (logs / "transcript.jsonl").write_text('{"step_type":"USER_INPUT","content":"hi"}\n', encoding="utf-8")

    # Explicit --fact-conflict must still produce BLOCKED even when --scan-path reads a fresh tiny session
    assert (
        main(
            [
                "status",
                "--role",
                "ops",
                "--harness",
                "antigravity",
                "--scan-path",
                str(conv),
                "--fact-conflict",
                "--json",
            ]
        )
        == 0
    )
    out = json.loads(capsys.readouterr().out)
    assert out["zone"] == "BLOCKED"
    assert "AUTHORITY_RECHECK" in out["reason_codes"]

    # Explicit --freeze-zone + --next-step-exceeds-capacity yields RED WAIT_SAFE
    assert (
        main(
            [
                "status",
                "--role",
                "coding",
                "--harness",
                "antigravity",
                "--scan-path",
                str(conv),
                "--freeze-zone",
                "--next-step-exceeds-capacity",
                "--json",
            ]
        )
        == 0
    )
    out2 = json.loads(capsys.readouterr().out)
    assert out2["zone"] == "RED"
    assert out2["phase"] == "WAIT_SAFE"
    assert out2["wait_for_safe_checkpoint"] is True


def test_cli_search_json_max_chars_always_valid_json(tmp_path: Path, capsys) -> None:
    """S1-1 regression: search --json --max-chars must always emit valid parseable JSON with truncated metadata."""
    ws = str(tmp_path)
    for i in range(8):
        assert (
            main(
                [
                    "record",
                    "--workspace",
                    ws,
                    "--kind",
                    "decision",
                    "--scope",
                    "s",
                    "--title",
                    f"Decision item number {i} with architecture detail",
                    "--body",
                    f"Detailed architecture rationale for item {i}",
                    "--json",
                ]
            )
            == 0
        )
        capsys.readouterr()

    assert main(["search", "Decision", "--workspace", ws, "--json", "--max-chars", "350"]) == 0
    raw = capsys.readouterr().out.strip()
    assert len(raw) <= 350
    parsed = json.loads(raw)
    assert isinstance(parsed, dict)
    assert parsed["truncated"] is True
    assert parsed["omitted_count"] > 0
    assert parsed["total_count"] == 8
    assert len(parsed["items"]) + parsed["omitted_count"] == 8


def test_cli_slim_empty_glob_and_non_image_returns_exit_2(tmp_path: Path, capsys) -> None:
    """S0-06 regression: empty glob, missing file, and non-image input return exit code 2 without traceback."""
    out_sheet = str(tmp_path / "sheet.webp")
    # 1. Empty glob
    rc1 = main(["slim", str(tmp_path / "no_match_*.png"), "-o", out_sheet])
    assert rc1 == 2
    assert "no image files matched" in capsys.readouterr().err.lower()

    # 2. Missing literal file
    rc2 = main(["slim", str(tmp_path / "missing.png"), "-o", out_sheet])
    assert rc2 == 2
    assert "not found" in capsys.readouterr().err.lower()

    # 3. Non-image text file (when Pillow installed -> exit 2; when Pillow missing -> exit 1 friendly msg)
    txt = tmp_path / "notes.txt"
    txt.write_text("not an image", encoding="utf-8")
    rc3 = main(["slim", str(txt), "-o", out_sheet])
    assert rc3 in (1, 2)
    err3 = capsys.readouterr().err
    assert "Traceback" not in err3


def test_python39_ast_no_write_text_newline() -> None:
    """S0-01 regression: static AST audit ensuring zero Path.write_text(..., newline=...) calls in src/."""
    import ast

    src_root = Path(__file__).resolve().parents[1] / "src" / "handoff_mem"
    offenders = []
    for py_file in src_root.rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "write_text"
            ):
                for kw in node.keywords:
                    if kw.arg == "newline":
                        offenders.append(f"{py_file}:{node.lineno}")
    assert offenders == [], f"Python 3.9 incompatible write_text(..., newline=...) found: {offenders}"



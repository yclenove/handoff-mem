"""Tests for <=150-line hot handoffs, G1-G5 integrity gates, 10s preference card, and atomic publish."""

from __future__ import annotations

from pathlib import Path

import pytest

from handoff_mem.cold_db import ColdDB
from handoff_mem.handoff import (
    HandoffGateError,
    HandoffInput,
    _write_immutable_snapshot,
    publish_handoff,
    render_handoff_markdown,
    render_preference_card,
    repair_current,
    validate_handoff,
    validate_handoff_markdown_file,
)


def _valid_handoff_input(workspace: Path) -> HandoffInput:
    src = workspace / "src" / "engine.py"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text("def run():\n    return True\n", encoding="utf-8")
    return HandoffInput(
        scope="core-eng",
        task_id="task-42",
        role="coding",
        source_session="sess-old-001",
        workspace=str(workspace),
        authority_ref="SPEC.md@v1.2",
        goal="Complete cache-aware session evaluator",
        live_facts=["All 12 unit tests passing on main as of 2026-12-29"],
        locked_decisions=[
            {"id": "D-001", "decision": "Keep core package 100% Python stdlib with zero runtime deps"}
        ],
        rejected_options=[
            {"id": "R-001", "option": "Always-on background HTTP daemon", "reason": "Causes orphan processes"}
        ],
        prohibitions=["Never write CLAUDE.md files into user subdirectories"],
        completed=["Implemented policy.py and cold_db.py"],
        in_progress=["Wire CLI commands"],
        file_locators=[{"path": "src/engine.py", "symbol": "run", "purpose": "entry point"}],
        preferences=[
            {"id": "P-001", "text": "Lead with concise verdict first", "scope": "long-term", "confirmed": True}
        ],
        next_step="Run pytest across Python 3.11 and 3.14 to verify zero-dep fallback.",
        receipt_refs=["@receipt:antigravity:sessold0:L12"],
    )


def test_atomic_handoff_publish_and_validation(tmp_path: Path) -> None:
    """Valid handoff passes G1-G5, stays <=150 lines, writes snapshot + CURRENT.md + ColdDB."""
    hi = _valid_handoff_input(tmp_path)
    hot_dir = tmp_path / ".handoff-mem" / "hot"
    db_path = tmp_path / ".handoff-mem" / "memory.sqlite3"

    with ColdDB(db_path) as db:
        res = publish_handoff(
            hi,
            hot_dir=hot_dir,
            cold_db=db,
            verify_paths=True,
            persist_decisions=True,
        )
        assert res.validation.passed is True
        assert res.line_count <= 150
        assert Path(res.snapshot_path).exists()
        assert Path(res.current_path).exists()
        assert res.ledger_item_id is not None
        assert len(res.extra_ledger_ids) == 2  # 1 decision + 1 dead_end
        assert "10-Second Preference Check" in res.preference_card
        assert "[handoff-mem] Resume task=task-42" in res.pointer_seed

        # Disk file validation passes
        disk_check = validate_handoff_markdown_file(res.snapshot_path)
        assert disk_check.passed is True

        # ColdDB integrity stays 100% healthy
        assert db.verify_integrity().ok is True
        dead_ends = db.search("daemon", scope="core-eng", kinds=["dead_end"])
        assert len(dead_ends) == 1
        assert "[DEAD_END / 禁区]" in dead_ends[0].display_title


def test_g1_to_g5_gate_rejections(tmp_path: Path) -> None:
    """Missing decisions, file locators, next step, >150 lines, or secrets must fail gates."""
    # G2: missing decisions
    hi_no_dec = _valid_handoff_input(tmp_path)
    hi_no_dec.locked_decisions = []
    v_dec = validate_handoff(hi_no_dec)
    assert v_dec.passed is False
    assert v_dec.gates["G2"].passed is False

    # G4: missing file locators
    hi_no_loc = _valid_handoff_input(tmp_path)
    hi_no_loc.file_locators = []
    v_loc = validate_handoff(hi_no_loc)
    assert v_loc.passed is False
    assert v_loc.gates["G4"].passed is False

    # G5: missing Next Step
    hi_no_next = _valid_handoff_input(tmp_path)
    hi_no_next.next_step = ""
    v_next = validate_handoff(hi_no_next)
    assert v_next.passed is False
    assert v_next.gates["G5"].passed is False

    # G3: UNKNOWN op marked retryable
    hi_unk = _valid_handoff_input(tmp_path)
    hi_unk.external_ops = [{"op_id": "OP-1", "action": "deploy", "status": "UNKNOWN", "retryable": True}]
    v_unk = validate_handoff(hi_unk)
    assert v_unk.passed is False
    assert v_unk.gates["G3"].passed is False

    # G1: suspected plaintext secret blocked (split literal to avoid push-protection triggers)
    hi_sec = _valid_handoff_input(tmp_path)
    fake_api_key = "sk-ant-" + "api03-1234567890abcdefghijklmno"
    hi_sec.live_facts.append(f"Token {fake_api_key}")
    with pytest.raises(HandoffGateError, match="secret"):
        publish_handoff(hi_sec, hot_dir=tmp_path / "hot")

    # G1: >150 lines blocked
    hi_long = _valid_handoff_input(tmp_path)
    oversized_md = "\n".join(f"line {i}" for i in range(165))
    v_long = validate_handoff(hi_long, markdown=oversized_md)
    assert v_long.passed is False
    assert v_long.gates["G1"].passed is False

    # Empty preference card returns empty string
    assert render_preference_card([]) == ""


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("scope", "../escape"),
        ("scope", "a/b"),
        ("scope", "a\\b"),
        ("scope", "C:evil"),
        ("scope", "/abs/path"),
        ("scope", "foo..bar"),
        ("task_id", "../../etc"),
        ("task_id", "sub\\task"),
        ("task_id", "D:\\temp"),
        ("handoff_id", "../pwn"),
        ("handoff_id", "ho..bad"),
        ("handoff_id", ".hidden"),
        ("scope", "abc\n"),
        ("task_id", "task\n"),
        ("handoff_id", "ho-1\n"),
    ],
)
def test_handoff_blocks_path_traversal_cwe22(tmp_path: Path, field: str, bad_value: str) -> None:
    """CWE-22 regression: scope, task_id, and handoff_id must reject traversal, slashes, and drive letters."""
    hi = _valid_handoff_input(tmp_path)
    setattr(hi, field, bad_value)
    hot_dir = tmp_path / ".handoff-mem" / "hot"
    with pytest.raises(ValueError, match=f"Invalid {field}"):
        publish_handoff(hi, hot_dir=hot_dir)
    with pytest.raises(ValueError, match=f"Invalid {field}"):
        publish_handoff(hi, hot_dir=hot_dir, dry_run=True)


def test_immutable_snapshot_anti_overwrite_and_repair_current(tmp_path: Path) -> None:
    """S0-10/S0-11 regression: immutable snapshots refuse overwrite with differing content; repair_current restores CURRENT.md."""
    snap = tmp_path / "snap.md"
    _write_immutable_snapshot(snap, "immutable content v1\n")
    # Same content -> idempotent reuse
    _write_immutable_snapshot(snap, "immutable content v1\n")
    # Different content -> FileExistsError!
    with pytest.raises(FileExistsError):
        _write_immutable_snapshot(snap, "tampered content v2\n")

    # Full publish + delete CURRENT.md + repair_current
    hi = _valid_handoff_input(tmp_path)
    hot_dir = tmp_path / ".handoff-mem" / "hot"
    db_path = tmp_path / ".handoff-mem" / "memory.sqlite3"
    with ColdDB(db_path) as db:
        res = publish_handoff(hi, hot_dir=hot_dir, cold_db=db)
        cur = Path(res.current_path)
        expected = cur.read_text(encoding="utf-8")
        cur.unlink()
        assert not cur.exists()

        repaired = repair_current(db, hot_dir, hi.scope, hi.task_id)
        assert repaired.resolve() == cur.resolve()
        assert cur.read_text(encoding="utf-8") == expected


def test_no_silent_truncation_of_critical_handoff_items(tmp_path: Path) -> None:
    """S0-13 regression: critical decisions/prohibitions are never silently sliced away in v2 or v1."""
    hi = _valid_handoff_input(tmp_path)
    hi.locked_decisions = [{"id": f"D-{i:03d}", "decision": f"Locked rule #{i}"} for i in range(1, 13)]
    hi.prohibitions = [f"Never violate redline #{i}" for i in range(1, 11)]
    md = render_handoff_markdown(hi)
    # In handoff-v2: every decision (#12) and prohibition (#10) is preserved in natural prose without bureaucratic D-012/X-010 walls!
    assert "Locked rule #12" in md
    assert "Never violate redline #10" in md
    assert "D-012" not in md
    assert "X-010" not in md

    # Legacy handoff-v1 continues rendering explicit IDs cleanly for backwards compatibility
    hi.schema_version = "handoff-v1"
    md_v1 = render_handoff_markdown(hi)
    assert "D-012" in md_v1
    assert "X-010" in md_v1
    hi.schema_version = "handoff-v2"

    # If too many items push rendered Markdown over 150 lines, G1 explicitly rejects instead of dropping items
    hi.locked_decisions = [{"id": f"D-{i:03d}", "decision": f"Rule {i}"} for i in range(1, 145)]
    v = validate_handoff(hi)
    assert v.passed is False
    assert v.gates["G1"].passed is False
    assert v.line_count > 150


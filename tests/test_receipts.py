"""Tests for zero-LLM multi-harness JSONL verbatim receipt search and budget truncation."""

from __future__ import annotations

import json
from pathlib import Path

from handoff_mem.receipts import fit_receipts_to_budget, search_receipts, zoom_receipt


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def test_multi_harness_receipt_search_and_noise_filtering(tmp_path: Path) -> None:
    """Parse Antigravity, Claude Code, Codex CLI, and generic JSONL while filtering injected/tool noise."""
    # 1. Antigravity transcript
    agy_file = tmp_path / "brain" / "a1b2c3d4-9999" / ".system_generated" / "logs" / "transcript.jsonl"
    _write_jsonl(
        agy_file,
        [
            {
                "step_type": "SYSTEM_MESSAGE",
                "timestamp": "2026-12-29T10:00:00Z",
                "content": "Injected template mentioning contact_sheet_v2 noise",
            },
            {
                "step_type": "USER_INPUT",
                "timestamp": "2026-12-29T10:01:00Z",
                "content": "<USER_REQUEST>Please use contact_sheet_v2 with quality 80 for visual reviews.</USER_REQUEST>",
            },
            {
                "step_type": "GENERIC",
                "timestamp": "2026-12-29T10:01:10Z",
                "output": "raw tool echo contact_sheet_v2 stdout dump",
            },
        ],
    )

    # 2. Claude Code transcript
    cc_file = tmp_path / ".claude" / "projects" / "demo" / "9f8e7d6c1122.jsonl"
    _write_jsonl(
        cc_file,
        [
            {
                "type": "user",
                "timestamp": "2026-12-29T11:00:00Z",
                "message": {"role": "user", "content": "<system-reminder>contact_sheet_v2 hook</system-reminder>"},
            },
            {
                "type": "assistant",
                "timestamp": "2026-12-29T11:02:00Z",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "Confirmed contact_sheet_v2 saves 90% wire traffic."}],
                },
            },
        ],
    )

    # 3. Codex CLI transcript
    codex_file = tmp_path / ".codex" / "sessions" / "2026" / "cdx98765432.jsonl"
    _write_jsonl(
        codex_file,
        [
            {
                "type": "response_item",
                "timestamp": "2026-12-29T12:00:00Z",
                "payload": {
                    "type": "function_call_output",
                    "output": "tool output contact_sheet_v2",
                },
            },
            {
                "type": "response_item",
                "timestamp": "2026-12-29T12:05:00Z",
                "payload": {
                    "role": "user",
                    "content": [{"type": "input_text", "text": "Keep contact_sheet_v2 at max width 1440."}],
                },
            },
        ],
    )

    # Default search filters out injected & tool noise
    hits = search_receipts("contact_sheet_v2", [tmp_path])
    refs = {h.receipt_ref for h in hits}
    assert "@receipt:antigravity:a1b2c3d4:L2" in refs
    assert "@receipt:claude-code:9f8e7d6c:L2" in refs
    assert "@receipt:codex:cdx98765:L2" in refs
    assert len(hits) == 3
    assert all(h.kind == "conversation" for h in hits)

    # Explicitly including tool kind returns tool lines too
    hits_with_tools = search_receipts("contact_sheet_v2", [tmp_path], kinds=("conversation", "tool"))
    assert len(hits_with_tools) == 5

    # Zoom verbatim context
    zoom = zoom_receipt(agy_file, 2, before=1, after=1)
    assert zoom["target_line"] == 2
    assert len(zoom["records"]) == 3
    assert zoom["records"][1]["receipt_ref"] == "@receipt:antigravity:a1b2c3d4:L2"


def test_binary_search_budget_truncation(tmp_path: Path) -> None:
    """fit_receipts_to_budget enforces strict character limit without breaking JSON."""
    generic = tmp_path / "generic.jsonl"
    long_msg = "alpha_keyword " + ("verbose detail segment " * 80)
    _write_jsonl(
        generic,
        [
            {"role": "user", "timestamp": f"2026-12-29T12:0{i}:00Z", "content": long_msg}
            for i in range(6)
        ],
    )

    hits = search_receipts("alpha_keyword", [generic], max_chars=900)
    serialized = json.dumps([h.to_dict() for h in hits], ensure_ascii=False)
    assert len(hits) >= 1
    assert len(serialized) <= 900
    assert fit_receipts_to_budget([], max_chars=500) == []


def test_oversized_jsonl_line_skipped_safely(tmp_path: Path) -> None:
    """S1-7 regression: >2 MiB Base64 single line is skipped safely while preserving exact line numbers."""
    f = tmp_path / "mixed.jsonl"
    huge_b64 = "A" * (2 * 1024 * 1024 + 4096)
    with f.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps({"role": "user", "content": "first line alpha"}) + "\n")
        fh.write(json.dumps({"role": "tool", "content": huge_b64}) + "\n")
        fh.write(json.dumps({"role": "user", "content": "third line target_needle"}) + "\n")

    hits = search_receipts("target_needle", [f])
    assert len(hits) == 1
    assert hits[0].line_number == 3
    assert hits[0].receipt_ref.endswith(":L3")

    zoom = zoom_receipt(f, 3, before=1, after=0)
    assert len(zoom["records"]) == 2
    assert "skipped" in zoom["records"][0]["text"]
    assert zoom["records"][1]["line_number"] == 3


"""End-to-end binary stdio JSON-RPC 2.0 tests for the 6-tool MCP server."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

from handoff_mem.mcp_server import HandoffMemMCPServer


def _send_recv_ndjson(proc: subprocess.Popen, message: dict, expect_response: bool = True):
    assert proc.stdin is not None and proc.stdout is not None
    payload = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
    proc.stdin.write(payload)
    proc.stdin.flush()
    if not expect_response:
        return None
    line = proc.stdout.readline()
    assert line, "MCP server closed stdout unexpectedly"
    return json.loads(line.decode("utf-8"))


def _frame_content_length(message: dict) -> bytes:
    body = json.dumps(message, ensure_ascii=False).encode("utf-8")
    return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body


def _parse_content_length_stream(raw: bytes) -> list[dict]:
    """Strictly verify Content-Length byte counts and exact CRLFCRLF framing (no \\r\\r\\n)."""
    assert b"\r\r\n" not in raw, "Found Windows double-CR framing corruption!"
    buf = io.BytesIO(raw)
    messages = []
    while True:
        hdr = buf.readline()
        if not hdr:
            break
        assert hdr.startswith(b"Content-Length: ")
        assert hdr.endswith(b"\r\n")
        length = int(hdr.split(b":", 1)[1].strip())
        sep = buf.readline()
        assert sep == b"\r\n"
        body = buf.read(length)
        assert len(body) == length
        messages.append(json.loads(body.decode("utf-8")))
    return messages


def test_scenario_8_mcp_server_real_stdio_end_to_end(tmp_path: Path) -> None:
    """Scenario 8 (MCP): Spawn real binary-stdio subprocess, handshake, assert strictly 6 tools, call all 6."""
    db_path = tmp_path / ".handoff-mem" / "memory.sqlite3"
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(
        json.dumps(
            {
                "step_type": "USER_INPUT",
                "timestamp": "2026-12-29T14:00:00Z",
                "content": "<USER_REQUEST>决定启用 5 分钟 Prompt Cache 热窗保护</USER_REQUEST>",
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    env = dict(os.environ)
    env["PYTHONPATH"] = src_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env.pop("ANTIGRAVITY_LS_ADDRESS", None)
    env.pop("ANTIGRAVITY_CSRF_TOKEN", None)

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "handoff_mem.mcp_server",
            "--db",
            str(db_path),
            "--workspace",
            str(tmp_path),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    try:
        # 1. initialize
        init_resp = _send_recv_ndjson(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05", "clientInfo": {"name": "pytest", "version": "1.0"}},
            },
        )
        assert init_resp["result"]["serverInfo"]["name"] == "handoff-mem"

        # 2. notifications without id (must receive NO reply!)
        _send_recv_ndjson(
            proc,
            {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
            expect_response=False,
        )
        _send_recv_ndjson(
            proc,
            {"jsonrpc": "2.0", "method": "$/cancelRequest", "params": {"id": 999}},
            expect_response=False,
        )

        # 3. tools/list -> STRICTLY 6 orthogonal tools + rich handoff_create schema
        list_resp = _send_recv_ndjson(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools = list_resp["result"]["tools"]
        tool_names = [t["name"] for t in tools]
        assert tool_names == [
            "session_status",
            "memory_search",
            "memory_detail",
            "memory_record",
            "receipt_search",
            "handoff_create",
        ]
        ho_schema = tools[5]["inputSchema"]["properties"]
        assert "decision" in ho_schema["locked_decisions"]["items"]["properties"]
        assert "path" in ho_schema["file_locators"]["items"]["properties"]
        assert "spawn" in ho_schema
        assert "G3" in tools[5]["description"]

        # 4. Call Tool 1: session_status (empty args -> honest UNKNOWN; API YELLOW + cold -> HANDOFF)
        unk_resp = _send_recv_ndjson(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 30,
                "method": "tools/call",
                "params": {"name": "session_status", "arguments": {}},
            },
        )
        unk_data = json.loads(unk_resp["result"]["content"][0]["text"])
        assert unk_resp["result"]["isError"] is False
        assert unk_data["zone"] == "UNKNOWN"

        st_resp = _send_recv_ndjson(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "session_status",
                    "arguments": {
                        "role": "coding",
                        "harness": "claude-code",
                        "billing_mode": "api",
                        "context_pct": 74.0,
                        "idle_sec": 420.0,
                        "cache_ttl_sec": 300,
                    },
                },
            },
        )
        st_data = json.loads(st_resp["result"]["content"][0]["text"])
        assert st_resp["result"]["isError"] is False
        assert st_data["action"] == "HANDOFF"
        assert st_data["cache_state"] == "cold"
        assert "resolved_policy" in st_data
        assert "cache_evidence" in st_data
        assert "compaction" in st_data
        assert "drift" in st_data

        # 5. Call Tool 2: memory_record (record + supersede)
        rec1 = _send_recv_ndjson(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "memory_record",
                    "arguments": {
                        "kind": "decision",
                        "scope": "mcp-test",
                        "topic_key": "cache.policy",
                        "title": "旧方案：固定 20 轮换窗",
                        "body": "不论上下文大小固定 20 轮强制换窗",
                    },
                },
            },
        )
        old_id = json.loads(rec1["result"]["content"][0]["text"])["recorded"]["id"]

        rec2 = _send_recv_ndjson(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "memory_record",
                    "arguments": {
                        "kind": "decision",
                        "scope": "mcp-test",
                        "topic_key": "cache.policy",
                        "title": "新方案：真实有效窗口与事件驱动治理",
                        "body": "按真实工作窗口 70%/85%/95% 与诚实 Cache 证据判定换窗时机，并采用 SQLite 事件去重",
                        "supersedes_id": old_id,
                    },
                },
            },
        )
        new_id = json.loads(rec2["result"]["content"][0]["text"])["recorded"]["id"]

        # 6. Call Tool 3: memory_search (Chinese search returns ONLY active new_id)
        sr_resp = _send_recv_ndjson(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "memory_search",
                    "arguments": {"query": "换窗", "scope": "mcp-test"},
                },
            },
        )
        sr_data = json.loads(sr_resp["result"]["content"][0]["text"])
        assert sr_data["count"] == 1
        assert sr_data["items"][0]["id"] == new_id

        # 7. Call Tool 4: memory_detail (with lineage)
        dt_resp = _send_recv_ndjson(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "memory_detail",
                    "arguments": {"ids": [new_id], "include_lineage": True},
                },
            },
        )
        dt_data = json.loads(dt_resp["result"]["content"][0]["text"])
        assert dt_data["count"] == 1
        assert [n["id"] for n in dt_data["items"][0]["lineage"]] == [old_id, new_id]

        # 8. Call Tool 5: receipt_search
        rc_resp = _send_recv_ndjson(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {
                    "name": "receipt_search",
                    "arguments": {"query": "Prompt Cache", "paths": [str(transcript)]},
                },
            },
        )
        rc_data = json.loads(rc_resp["result"]["content"][0]["text"])
        assert rc_data["count"] == 1
        assert rc_data["hits"][0]["receipt_ref"].startswith("@receipt:antigravity:")

        # 9. Call Tool 6: handoff_create (twice -> auto-increment revision + spawn graceful degrade)
        ho_args = {
            "scope": "mcp-test",
            "task_id": "mcp-handoff-1",
            "role": "coding",
            "source_session": "sess-mcp-01",
            "goal": "Ship MCP 6-tool server",
            "live_facts": ["All 6 MCP tools verified"],
            "locked_decisions": [{"id": "D-1", "decision": "Expose strictly 6 orthogonal tools"}],
            "file_locators": [{"path": "src/handoff_mem/mcp_server.py", "symbol": "HandoffMemMCPServer"}],
            "next_step": "Run full CI test matrix",
            "spawn": True,
        }
        ho_resp1 = _send_recv_ndjson(
            proc,
            {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "handoff_create", "arguments": ho_args}},
        )
        ho_data1 = json.loads(ho_resp1["result"]["content"][0]["text"])
        assert ho_resp1["result"]["isError"] is False
        assert ho_data1["validation"]["passed"] is True
        assert Path(ho_data1["snapshot_path"]).exists()
        assert "skipped" in ho_data1["spawn"]["spawn_status"]

        ho_resp2 = _send_recv_ndjson(
            proc,
            {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "handoff_create", "arguments": ho_args}},
        )
        ho_data2 = json.loads(ho_resp2["result"]["content"][0]["text"])
        assert ho_resp2["result"]["isError"] is False
        assert "-2-" in ho_data2["handoff_id"]
    finally:
        if proc.stdin:
            proc.stdin.close()
        proc.wait(timeout=5)
        stderr = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
        assert proc.returncode == 0, f"MCP server exited with {proc.returncode}: {stderr}"


def test_mcp_binary_content_length_utf8_cjk_and_error_codes(tmp_path: Path) -> None:
    """Binary Content-Length multi-frame UTF-8 CJK framing, silent notifications, and -32601 vs -32602 codes."""
    db_path = tmp_path / "mcp_bin.sqlite3"
    hot_dir = tmp_path / "hot"
    server = HandoffMemMCPServer(db_path=db_path, hot_dir=hot_dir)

    inbound = b"".join(
        [
            _frame_content_length({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
            # Notifications (no "id") MUST produce zero response frames
            _frame_content_length({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}),
            _frame_content_length({"jsonrpc": "2.0", "method": "$/cancelRequest", "params": {"id": 1}}),
            # Multi-byte UTF-8 Chinese payload via Content-Length
            _frame_content_length(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "memory_record",
                        "arguments": {
                            "kind": "decision",
                            "scope": "cjk",
                            "title": "二进制帧中文完整性测试：热窗不断连",
                            "body": "严格按 UTF-8 字节长读取 Content-Length，杜绝字符数/字节数错位导致的阻塞与乱码。",
                        },
                    },
                }
            ),
            # Unknown tool -> -32601
            _frame_content_length(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "no_such_tool", "arguments": {}},
                }
            ),
            # Missing required param -> -32602 (NOT -32601!)
            _frame_content_length(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "memory_record", "arguments": {"kind": "decision", "title": "missing body"}},
                }
            ),
            # Invalid param type -> -32602
            _frame_content_length(
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {"name": "memory_detail", "arguments": {"ids": "not-a-list"}},
                }
            ),
        ]
    )

    stdin_buf = io.BytesIO(inbound)
    stdout_buf = io.BytesIO()
    try:
        server.serve_streams(stdin_buf, stdout_buf)
    finally:
        server.close()

    responses = _parse_content_length_stream(stdout_buf.getvalue())
    # Exactly 5 responses for IDs 1..5 (zero responses for the 2 notifications!)
    assert [r["id"] for r in responses] == [1, 2, 3, 4, 5]
    assert responses[1]["result"]["isError"] is False
    rec_payload = json.loads(responses[1]["result"]["content"][0]["text"])
    assert "热窗不断连" in rec_payload["recorded"]["title"]
    assert responses[2]["error"]["code"] == -32601
    assert responses[3]["error"]["code"] == -32602
    assert responses[4]["error"]["code"] == -32602


def test_cli_mcp_subcommand_subprocess_binary_utf8(tmp_path: Path) -> None:
    """Verify `handoff-mem mcp` CLI subcommand launches binary UTF-8 server cleanly on Windows."""
    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    env = dict(os.environ)
    env["PYTHONPATH"] = src_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")

    proc = subprocess.Popen(
        [sys.executable, "-m", "handoff_mem.cli", "mcp", "--workspace", str(tmp_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    try:
        resp = _send_recv_ndjson(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {
                    "name": "memory_record",
                    "arguments": {
                        "kind": "preference",
                        "title": "CLI MCP 中文验证",
                        "body": "确认 cli.py mcp 走二进制 UTF-8 流无乱码",
                    },
                },
            },
        )
        assert resp["id"] == 11
        data = json.loads(resp["result"]["content"][0]["text"])
        assert data["recorded"]["title"] == "CLI MCP 中文验证"
    finally:
        if proc.stdin:
            proc.stdin.close()
        proc.wait(timeout=5)
        assert proc.returncode == 0


def test_mcp_protocol_negotiation_batch_rejection_strict_types_and_frame_cap(tmp_path: Path) -> None:
    """S0-02/S0-03 regression: protocolVersion negotiation, batch -32600, reject bool as int, and MAX_FRAME_BYTES."""
    from handoff_mem.mcp_server import MAX_FRAME_BYTES, SUPPORTED_PROTOCOL_VERSIONS

    server = HandoffMemMCPServer(db_path=tmp_path / "strict.sqlite3", hot_dir=tmp_path / "hot")
    try:
        # 1. Unsupported protocolVersion -> server negotiates down to SUPPORTED_PROTOCOL_VERSIONS[-1]
        init = server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2099-12-31"},
            }
        )
        assert init is not None
        assert init["result"]["protocolVersion"] == SUPPORTED_PROTOCOL_VERSIONS[-1]
        assert init["result"]["protocolVersion"] != "2099-12-31"

        # 2. bool passed where int/float expected -> -32602 (never silently cast True->1!)
        for bad_call in (
            {"name": "memory_search", "arguments": {"limit": True}},
            {"name": "memory_record", "arguments": {"kind": "fact", "title": "t", "body": "b", "importance": False}},
            {"name": "session_status", "arguments": {"effective_turns": True}},
            {"name": "session_status", "arguments": {"context_pct": float("nan")}},
            {"name": "memory_detail", "arguments": {"ids": [True]}},
        ):
            resp = server.handle_request(
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": bad_call}
            )
            assert resp is not None
            assert resp["error"]["code"] == -32602

        # 3. Top-level JSON batch array -> -32600 & oversized Content-Length -> -32600
        oversized_hdr = f"Content-Length: {MAX_FRAME_BYTES + 10}\r\n\r\n".encode("ascii")
        inbound = b'[{"jsonrpc":"2.0","id":1,"method":"ping"}]\n' + oversized_hdr
        out_buf = io.BytesIO()
        server.serve_streams(io.BytesIO(inbound), out_buf)
        raw_out = out_buf.getvalue()
        first_line, rest = raw_out.split(b"\n", 1)
        batch_err = json.loads(first_line.decode("utf-8"))
        assert batch_err["error"]["code"] == -32600
        cap_frames = _parse_content_length_stream(rest)
        assert cap_frames[0]["error"]["code"] == -32600
    finally:
        server.close()


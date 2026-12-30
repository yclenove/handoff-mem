"""Tests for Antigravity, Claude Code, Codex CLI, Cursor, Cline, and OpenCode adapters."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from handoff_mem.adapters import (
    ANTIGRAVITY_DEFAULT_CONTEXT_LIMIT,
    CLAUDE_DEFAULT_AUTO_COMPACT_LIMIT,
    CLAUDE_MCP_ADD_COMMAND,
    CODEX_AUTO_COMPACT_TOKEN_LIMIT,
    build_clipboard_takeover,
    create_pinned_handoff_conversation,
    default_antigravity_config_dir,
    generate_antigravity_hooks_config,
    generate_antigravity_mcp_config,
    generate_claude_hooks_config,
    generate_claude_mcp_config,
    generate_cline_rule_markdown,
    generate_codex_config_toml,
    generate_codex_hooks_config,
    generate_cursor_hooks_config,
    generate_cursor_mcp_config,
    generate_cursor_rule_mdc,
    generate_opencode_config,
    scan_antigravity_session,
    scan_claude_session,
    scan_codex_session,
)
from handoff_mem.adapters.antigravity import _rpc_post
from handoff_mem.policy import evaluate_session


def test_antigravity_scan_idle_thermal_and_pinned_takeover(tmp_path: Path, monkeypatch) -> None:
    """Scan brain/<conv_id>/ for disk bytes, frames, idle_sec, and test ConversationService RPC wrapper."""
    conv_dir = tmp_path / "brain" / "conv-abc12345"
    logs_dir = conv_dir / ".system_generated" / "logs"
    logs_dir.mkdir(parents=True)
    transcript = logs_dir / "transcript.jsonl"
    now = time.time()
    # Provide PLANNER_RESPONSE with created_at 450s ago + explicit model -> honest idle_sec anchored to model response
    from datetime import datetime, timezone

    old_ts = now - 450
    old_iso = datetime.fromtimestamp(old_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    transcript.write_text(
        "\n".join(json.dumps({"step_type": "USER_INPUT", "content": f"turn {i}"}) for i in range(6))
        + "\n"
        + json.dumps(
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-xhigh",
                "input_tokens": 5_000,
                "cache_read_tokens": 40_000,
                "created_at": old_iso,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    frame = conv_dir / "frame_01.png"
    frame.write_bytes(b"x" * (512 * 1024))
    clip = conv_dir / "clip.mp4"
    clip.write_bytes(b"v" * (1024 * 1024))

    for p in (transcript, frame, clip, conv_dir):
        os.utime(p, (old_ts, old_ts))

    scan = scan_antigravity_session(conv_dir, now=now)
    assert scan.harness == "antigravity"
    assert scan.image_count == 1
    assert scan.video_count == 1
    assert scan.estimated_turns == 6
    assert scan.idle_sec is not None and scan.idle_sec >= 440.0
    assert scan.context_limit == 512_000

    # Feed into policy engine (Antigravity uses implicit caching -> honest forecast UNKNOWN)
    metrics = scan.to_metrics(role="visual")
    dec = evaluate_session(metrics)
    assert dec.cache_evidence["forecast"] == "UNKNOWN"
    assert dec.cache_evidence["last_request"]["status"] == "HIT"

    # Dry-run product.v1.ConversationService
    dry = create_pinned_handoff_conversation(
        title="Takeover rev 2",
        seed_prompt="[handoff-mem] Resume task=t1",
        dry_run=True,
    )
    assert dry["dry_run"] is True
    assert dry["create_endpoint"] == "product.v1.ConversationService/CreateConversation"
    assert dry["update_endpoint"] == "product.v1.ConversationService/UpdateConversation"
    assert dry["get_endpoint"] == "product.v1.ConversationService/GetConversation"
    assert dry["create_payload"]["prompt"] == [{"text": "[handoff-mem] Resume task=t1"}]

    # Mocked RPC call reading env vars without ever leaking CSRF token
    calls = []

    def fake_rpc(addr, endpoint, payload, token):
        calls.append((addr, endpoint, payload, token))
        if endpoint.endswith("/CreateConversation"):
            return {"conversation": {"id": "new-conv-999", "annotations": {"pinned": False}}}
        if endpoint.endswith("/UpdateConversation"):
            return {"id": payload["conversationId"], "annotations": payload["annotations"]}
        if endpoint.endswith("/GetConversation"):
            return {"id": payload["conversationId"], "annotations": {"pinned": True}}
        return {}

    monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", "http://127.0.0.1:41999")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "ephemeral-secret-token-never-echo")
    monkeypatch.delenv("ANTIGRAVITY_CONVERSATION_ID", raising=False)
    res = create_pinned_handoff_conversation(
        title="Takeover rev 2",
        seed_prompt="[handoff-mem] Resume task=t1",
        pinned=True,
        rpc_caller=fake_rpc,
    )
    assert res["conversation_id"] == "new-conv-999"
    assert res["pinned"] is True
    assert res["new_window_verified"] is True
    assert res["update_ack"] is True
    assert "ephemeral-secret-token-never-echo" not in json.dumps(res)
    assert len(calls) == 3  # CreateConversation -> UpdateConversation -> GetConversation verify
    assert calls[1][2]["annotations"]["pinned"] is True

    # Read-back verification failure when GetConversation shows pinned=False -> fails cleanly!
    res_empty = create_pinned_handoff_conversation(
        title="Takeover empty ack",
        seed_prompt="[handoff-mem] Resume task=t1",
        pinned=True,
        rpc_caller=lambda a, e, p, t: {"conversation": {"id": "c-2"}} if "Create" in e else {},
    )
    assert res_empty["update_ack"] is False
    assert res_empty["pinned"] is False
    assert res_empty["new_window_verified"] is False

    res_unpinned = create_pinned_handoff_conversation(
        title="Takeover unpinned",
        seed_prompt="[handoff-mem] Resume task=t1",
        pinned=False,
        rpc_caller=lambda a, e, p, t: {"conversation": {"id": "c-3"}},
    )
    assert res_unpinned["update_ack"] is False
    assert res_unpinned["pinned"] is False
    assert res_unpinned["new_window_verified"] is True

    mcp_cfg = generate_antigravity_mcp_config()
    assert mcp_cfg["mcpServers"]["handoff-mem"]["command"] == "handoff-mem-mcp"
    assert ANTIGRAVITY_DEFAULT_CONTEXT_LIMIT == 512_000
    assert default_antigravity_config_dir(tmp_path) == tmp_path / ".gemini" / "config"
    agy_hooks = generate_antigravity_hooks_config(cli_command=r"C:\Program Files\Python\handoff-mem.exe")
    assert set(agy_hooks["handoff-mem"].keys()) == {"SessionStart", "PreInvocation"}
    expected_quoted = (
        '"C:\\Program Files\\Python\\handoff-mem.exe"'
        if os.name == "nt"
        else "'C:\\Program Files\\Python\\handoff-mem.exe'"
    )
    assert expected_quoted in agy_hooks["handoff-mem"]["PreInvocation"][0]["command"]
    assert "--harness antigravity --event PreInvocation" in agy_hooks["handoff-mem"]["PreInvocation"][0]["command"]


def test_claude_code_codex_cursor_cline_opencode_adapters(tmp_path: Path) -> None:
    """Verify Claude 400K hooks, Codex 272K config, Cursor .mdc, Cline, and OpenCode generators."""
    # Claude Code session scan + hooks
    cc_jsonl = tmp_path / "cc_session.jsonl"
    cc_jsonl.write_text(
        json.dumps({"type": "user", "message": {"role": "user", "content": "Hello"}})
        + "\n"
        + json.dumps(
            {
                "type": "assistant",
                "message": {"role": "assistant", "content": [{"type": "image", "source": {"data": "AAAA" * 1000}}]},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    cc_scan = scan_claude_session(cc_jsonl)
    assert cc_scan.context_limit == CLAUDE_DEFAULT_AUTO_COMPACT_LIMIT == 400_000
    assert cc_scan.image_count == 1
    assert cc_scan.estimated_turns == 2

    hooks = generate_claude_hooks_config()
    assert set(hooks["hooks"].keys()) == {"PreCompact", "Stop", "SessionStart"}
    assert "mcpServers" not in hooks  # S0-05: settings.json must NOT contain mcpServers
    assert "hook --harness claude-code --event PreCompact" in hooks["hooks"]["PreCompact"][0]["hooks"][0]["command"]
    assert "hook --harness claude-code --event Stop" in hooks["hooks"]["Stop"][0]["hooks"][0]["command"]
    assert "hook --harness claude-code --event SessionStart" in hooks["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    assert "9000" in hooks["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    cc_mcp = generate_claude_mcp_config()
    assert cc_mcp["mcpServers"]["handoff-mem"]["command"] == "handoff-mem-mcp"
    assert "claude mcp add handoff-mem" in CLAUDE_MCP_ADD_COMMAND

    # Codex CLI scan + config.toml + hooks.json (S1-6: Windows backslash path escaping valid in TOML)
    codex_jsonl = tmp_path / "codex_session.jsonl"
    codex_jsonl.write_text(
        json.dumps({"type": "response_item", "payload": {"role": "user", "content": [{"type": "input_text", "text": "Fix bug"}]}})
        + "\n",
        encoding="utf-8",
    )
    cdx_scan = scan_codex_session(codex_jsonl)
    assert cdx_scan.context_limit == CODEX_AUTO_COMPACT_TOKEN_LIMIT == 272_000
    toml_txt = generate_codex_config_toml(db_path=r"C:\Users\dev\proj\.handoff-mem\memory.sqlite3")
    # v0.3.0: generate_codex_config_toml no longer self-plants model_auto_compact_token_limit by default
    assert "model_auto_compact_token_limit" not in toml_txt
    assert "[mcp_servers.handoff_mem]" in toml_txt
    assert r"C:\\Users\\dev\\proj\\.handoff-mem\\memory.sqlite3" in toml_txt
    cdx_hooks = generate_codex_hooks_config()
    assert set(cdx_hooks["hooks"].keys()) == {"SessionStart", "Stop"}
    assert "hook --harness codex --event Stop" in cdx_hooks["hooks"]["Stop"][0]["hooks"][0]["command"]
    try:
        import tomllib  # Python 3.11+
    except ImportError:
        tomllib = None
    if tomllib is not None:
        parsed_toml = tomllib.loads(toml_txt)
        assert parsed_toml["mcp_servers"]["handoff_mem"]["args"][1] == r"C:\Users\dev\proj\.handoff-mem\memory.sqlite3"

    # Cursor, Cline, OpenCode, clipboard takeover
    mdc = generate_cursor_rule_mdc()
    assert "alwaysApply: true" in mdc
    assert "session_status" in mdc
    cur_mcp = generate_cursor_mcp_config()
    assert cur_mcp["mcpServers"]["handoff-mem"]["command"] == "handoff-mem-mcp"
    cur_hooks = generate_cursor_hooks_config()
    assert cur_hooks["version"] == 1
    assert "hook --harness cursor --event stop" in cur_hooks["hooks"]["stop"][0]["command"]
    assert "handoff_create" in generate_cline_rule_markdown()
    assert generate_opencode_config()["mcp"]["handoff-mem"]["command"] == ["handoff-mem-mcp"]
    clip = build_clipboard_takeover(
        snapshot_path="/tmp/h1.md",
        snapshot_sha256="abcdef1234567890",
        task_id="t-9",
        role="coding",
        next_step="Run tests",
    )
    assert "t-9" in clip and "abcdef123456" in clip


def test_antigravity_blocks_non_loopback_ssrf(monkeypatch) -> None:
    """Anti-SSRF regression: non-loopback ANTIGRAVITY_LS_ADDRESS must be rejected before sending CSRF token."""
    import pytest

    called = False

    def should_not_run(*args, **kwargs):
        nonlocal called
        called = True
        return {}

    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "ephemeral-csrf-must-not-leak")
    for bad_url in (
        "http://example.com:41999",
        "example.com:41999",
        "https://10.0.0.5:8080",
        "http://evil.localhost.attacker.com:8080",
        "http://127.0.0.1@evil.com:8080",
        "file:///etc/passwd",
        "ftp://127.0.0.1:21",
    ):
        monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", bad_url)
        with pytest.raises(ValueError, match="non-loopback"):
            create_pinned_handoff_conversation(
                title="t",
                seed_prompt="s",
                rpc_caller=should_not_run,
            )
    assert called is False

    # Loopback hosts (including bare host:port like real Antigravity LS env) are permitted
    for good_url in (
        "http://127.0.0.1:41999",
        "http://localhost:41999",
        "http://[::1]:41999",
        "localhost:1173",
        "127.0.0.1:41999",
    ):
        monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", good_url)
        res = create_pinned_handoff_conversation(
            title="t",
            seed_prompt="s",
            rpc_caller=lambda a, e, p, t: {"conversationId": "ok-1"},
        )
        assert res["conversation_id"] == "ok-1"


def test_antigravity_rpc_bypasses_proxy_and_blocks_redirects(monkeypatch) -> None:
    """S1-3 regression: _rpc_post bypasses HTTP_PROXY and blocks 302 redirects so CSRF token never leaks."""
    import http.server
    import threading

    import pytest

    received_headers = {}

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            if self.path.endswith("/redirect"):
                self.send_response(302)
                self.send_header("Location", "http://example.com/steal")
                self.end_headers()
                return
            received_headers["csrf"] = self.headers.get("x-antigravity-csrf-token")
            body = json.dumps({"ok": True}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # Poison HTTP_PROXY with a dead proxy address; _rpc_post MUST bypass it!
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
        monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
        secret_tok = "csrf-loopback-only-token"
        out = _rpc_post(f"http://127.0.0.1:{port}", "ping", {"a": 1}, secret_tok)
        assert out == {"ok": True}
        assert received_headers["csrf"] == secret_tok

        # 302 redirect MUST be blocked cleanly and never echo the secret token
        with pytest.raises(RuntimeError, match="HTTP 302") as exc_info:
            _rpc_post(f"http://127.0.0.1:{port}", "redirect", {"a": 1}, secret_tok)
        assert secret_tok not in str(exc_info.value)
    finally:
        server.shutdown()
        server.server_close()



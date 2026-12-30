"""Zero-LLM verbatim JSONL receipt search across Antigravity, Claude Code, Codex CLI, and generic logs."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

_USER_REQUEST_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
_INJECTED_PREFIXES = (
    "<system-reminder>",
    "<SYSTEM_MESSAGE>",
    "[auto-handoff]",
    "Stop hook feedback",
    "<command-name>",
)
MAX_JSONL_LINE_BYTES = 2 * 1024 * 1024  # 2 MiB per-line cap to prevent giant Base64 lines from OOMing


def _iter_bounded_jsonl_lines(
    path: Path,
    *,
    max_line_bytes: int = MAX_JSONL_LINE_BYTES,
) -> Iterable[Tuple[int, Optional[str]]]:
    """Yield (1-based line_number, decoded_line_or_None) safely skipping lines exceeding max_line_bytes."""
    with path.open("rb") as fh:
        lineno = 0
        while True:
            chunk = fh.readline(max_line_bytes + 1)
            if not chunk:
                break
            lineno += 1
            if len(chunk) > max_line_bytes and not chunk.endswith(b"\n"):
                # Drain the remainder of the oversized line in bounded 64 KiB chunks
                while True:
                    discard = fh.readline(65_536)
                    if not discard or discard.endswith(b"\n"):
                        break
                yield lineno, None
                continue
            if len(chunk) > max_line_bytes:
                yield lineno, None
                continue
            yield lineno, chunk.decode("utf-8", errors="replace")


@dataclass
class ParsedRecord:
    """Normalized record parsed from a single JSONL line."""

    harness: str
    session_id: str
    line_number: int
    role: str
    kind: str  # conversation | tool | injected | thinking | meta
    timestamp: str
    text: str
    file_path: str

    @property
    def session_short(self) -> str:
        clean = re.sub(r"[^A-Za-z0-9_-]", "", self.session_id or "unknown")
        return clean[:8] if len(clean) > 8 else (clean or "unknown")

    @property
    def receipt_ref(self) -> str:
        return f"@receipt:{self.harness}:{self.session_short}:L{self.line_number}"


@dataclass
class ReceiptHit:
    """Verifiable verbatim receipt hit returned from JSONL search."""

    receipt_ref: str
    harness: str
    session_id: str
    line_number: int
    role: str
    kind: str
    timestamp: str
    excerpt: str
    file_path: str
    score: float

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _flatten_content(content: Any) -> Tuple[str, str]:
    """Extract text and inferred kind ('conversation' | 'tool' | 'thinking') from structured blocks."""
    if content is None:
        return "", "meta"
    if isinstance(content, str):
        return content, "conversation"
    if isinstance(content, list):
        conv_parts: List[str] = []
        tool_parts: List[str] = []
        think_parts: List[str] = []
        for item in content:
            if isinstance(item, str):
                conv_parts.append(item)
            elif isinstance(item, dict):
                btype = str(item.get("type", "")).lower()
                if btype in ("text", "input_text", "output_text"):
                    txt = item.get("text") or item.get("content") or ""
                    if txt:
                        conv_parts.append(str(txt))
                elif btype in ("tool_result", "tool_use", "function_call", "function_call_output"):
                    val = item.get("content") or item.get("output") or item.get("input") or item.get("arguments") or ""
                    if isinstance(val, (dict, list)):
                        val = json.dumps(val, ensure_ascii=False)
                    if val:
                        tool_parts.append(str(val))
                elif btype in ("thinking", "reasoning"):
                    val = item.get("thinking") or item.get("text") or ""
                    if val:
                        think_parts.append(str(val))
                elif "text" in item:
                    conv_parts.append(str(item["text"]))
        if conv_parts:
            return "\n".join(conv_parts), "conversation"
        if tool_parts:
            return "\n".join(tool_parts), "tool"
        if think_parts:
            return "\n".join(think_parts), "thinking"
        return "", "meta"
    if isinstance(content, dict):
        if "text" in content:
            return str(content["text"]), "conversation"
        return json.dumps(content, ensure_ascii=False), "meta"
    return str(content), "conversation"


def _detect_harness_and_session(path: Path, obj: Dict[str, Any], hint: Optional[str] = None) -> Tuple[str, str]:
    """Infer harness name and session ID from path and JSONL payload."""
    p_str = str(path).replace("\\", "/").lower()
    if hint and hint != "auto":
        harness = hint
    elif "antigravity" in p_str or path.name in ("transcript.jsonl", "transcript_full.jsonl"):
        harness = "antigravity"
    elif "/.claude/" in p_str or "claude" in p_str:
        harness = "claude-code"
    elif "/.codex/" in p_str or "codex" in p_str or obj.get("type") in ("response_item", "event_msg", "session_meta"):
        harness = "codex"
    elif (obj.get("step_type") or obj.get("type") or obj.get("event_type")) in (
        "USER_INPUT",
        "PLANNER_RESPONSE",
        "SYSTEM_MESSAGE",
        "GENERIC",
        "CHECKPOINT",
    ):
        harness = "antigravity"
    elif "message" in obj and isinstance(obj.get("message"), dict) and obj.get("type") in ("user", "assistant", "system", "progress"):
        harness = "claude-code"
    else:
        harness = "generic"

    session_id = str(
        obj.get("sessionId")
        or obj.get("session_id")
        or obj.get("conversation_id")
        or obj.get("conversationId")
        or ""
    )
    if not session_id:
        # Antigravity path pattern: .../brain/<conv_id>/.system_generated/logs/transcript.jsonl
        parts = path.parts
        for idx, part in enumerate(parts):
            if part == "brain" and idx + 1 < len(parts):
                session_id = parts[idx + 1]
                break
    if not session_id:
        session_id = path.stem
    return harness, session_id


def _is_injected_text(text: str) -> bool:
    stripped = text.lstrip()
    return any(stripped.startswith(prefix) for prefix in _INJECTED_PREFIXES)


def parse_jsonl_line(
    raw_line: str,
    *,
    line_number: int,
    file_path: Path,
    harness_hint: Optional[str] = None,
) -> Optional[ParsedRecord]:
    """Parse one JSONL line from Antigravity, Claude Code, Codex CLI, or generic transcript."""
    line = raw_line.strip()
    if not line:
        return None
    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict):
        return None

    harness, session_id = _detect_harness_and_session(file_path, obj, harness_hint)
    ts = str(
        obj.get("timestamp")
        or obj.get("ts")
        or obj.get("created_at")
        or obj.get("time")
        or ""
    )

    # 1. Antigravity format (supports modern `type` as well as legacy `step_type`/`event_type`)
    step_type = str(obj.get("step_type") or obj.get("event_type") or obj.get("type") or "").upper()
    if harness == "antigravity" or step_type in (
        "USER_INPUT",
        "PLANNER_RESPONSE",
        "SYSTEM_MESSAGE",
        "GENERIC",
        "TOOL_RESULT",
    ):
        if step_type == "SYSTEM_MESSAGE":
            text, _ = _flatten_content(obj.get("content") or obj.get("text") or obj.get("message"))
            return ParsedRecord(
                harness="antigravity",
                session_id=session_id,
                line_number=line_number,
                role="system",
                kind="injected",
                timestamp=ts,
                text=text,
                file_path=str(file_path),
            )
        if step_type == "USER_INPUT":
            raw_text, _ = _flatten_content(obj.get("content") or obj.get("text") or obj.get("user_input"))
            match = _USER_REQUEST_RE.search(raw_text)
            text = match.group(1).strip() if match else raw_text
            kind = "injected" if _is_injected_text(text) else "conversation"
            return ParsedRecord(
                harness="antigravity",
                session_id=session_id,
                line_number=line_number,
                role="user",
                kind=kind,
                timestamp=ts,
                text=text,
                file_path=str(file_path),
            )
        if step_type == "PLANNER_RESPONSE":
            text, inferred = _flatten_content(
                obj.get("response") or obj.get("content") or obj.get("text") or obj.get("output")
            )
            return ParsedRecord(
                harness="antigravity",
                session_id=session_id,
                line_number=line_number,
                role="assistant",
                kind=inferred,
                timestamp=ts,
                text=text,
                file_path=str(file_path),
            )
        if step_type in ("GENERIC", "TOOL_RESULT"):
            text, _ = _flatten_content(obj.get("output") or obj.get("content") or obj.get("result") or obj.get("text"))
            return ParsedRecord(
                harness="antigravity",
                session_id=session_id,
                line_number=line_number,
                role="tool",
                kind="tool",
                timestamp=ts,
                text=text,
                file_path=str(file_path),
            )

    # 2. Claude Code format (~/.claude/projects/**/*.jsonl)
    rec_type = str(obj.get("type") or "").lower()
    if rec_type in ("user", "assistant", "system", "progress") and (
        "message" in obj or harness == "claude-code"
    ):
        if rec_type == "progress":
            return ParsedRecord(
                harness="claude-code",
                session_id=session_id,
                line_number=line_number,
                role="system",
                kind="meta",
                timestamp=ts,
                text="",
                file_path=str(file_path),
            )
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else obj
        role = str(msg.get("role") or rec_type)
        text, kind = _flatten_content(msg.get("content") if "content" in msg else obj.get("content"))
        if rec_type == "system" or obj.get("isMeta") or _is_injected_text(text):
            kind = "injected"
        return ParsedRecord(
            harness="claude-code",
            session_id=session_id,
            line_number=line_number,
            role=role,
            kind=kind,
            timestamp=ts,
            text=text,
            file_path=str(file_path),
        )

    # 3. Codex CLI format (~/.codex/sessions/**/*.jsonl)
    if rec_type in ("response_item", "event_msg", "session_meta", "turn_context"):
        payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
        if rec_type in ("session_meta", "turn_context"):
            return ParsedRecord(
                harness="codex",
                session_id=str(payload.get("id") or session_id),
                line_number=line_number,
                role="system",
                kind="meta",
                timestamp=ts,
                text="",
                file_path=str(file_path),
            )
        ptype = str(payload.get("type") or "").lower()
        if ptype in ("function_call", "function_call_output", "custom_tool_call", "custom_tool_call_output"):
            text, _ = _flatten_content(payload.get("output") or payload.get("arguments") or payload.get("content"))
            return ParsedRecord(
                harness="codex",
                session_id=session_id,
                line_number=line_number,
                role="tool",
                kind="tool",
                timestamp=ts,
                text=text,
                file_path=str(file_path),
            )
        role = str(payload.get("role") or ("user" if ptype == "user_message" else "assistant"))
        text, kind = _flatten_content(
            payload.get("content") if "content" in payload else payload.get("message") or payload.get("text")
        )
        if role == "developer" or role == "system" or _is_injected_text(text):
            kind = "injected"
        return ParsedRecord(
            harness="codex",
            session_id=session_id,
            line_number=line_number,
            role=role,
            kind=kind,
            timestamp=ts,
            text=text,
            file_path=str(file_path),
        )

    # 4. Generic JSONL fallback
    role = str(obj.get("role") or obj.get("speaker") or obj.get("sender") or "unknown").lower()
    raw_content = (
        obj.get("content")
        if "content" in obj
        else obj.get("text")
        if "text" in obj
        else obj.get("message")
    )
    text, kind = _flatten_content(raw_content)
    explicit_kind = str(obj.get("kind") or "").lower()
    if explicit_kind in ("conversation", "tool", "injected", "thinking", "meta"):
        kind = explicit_kind
    elif role in ("tool", "function"):
        kind = "tool"
    elif role == "system" or _is_injected_text(text):
        kind = "injected"

    return ParsedRecord(
        harness=harness,
        session_id=session_id,
        line_number=line_number,
        role=role,
        kind=kind,
        timestamp=ts,
        text=text,
        file_path=str(file_path),
    )


def _discover_jsonl_files(paths: Sequence[Union[str, Path]]) -> List[Path]:
    files: List[Path] = []
    seen = set()
    for p in paths:
        path = Path(p).expanduser()
        if path.is_file() and path.suffix.lower() == ".jsonl":
            res = path.resolve()
            if res not in seen:
                seen.add(res)
                files.append(path)
        elif path.is_dir():
            for child in sorted(path.rglob("*.jsonl")):
                res = child.resolve()
                if res not in seen:
                    seen.add(res)
                    files.append(child)
    return files


def _build_excerpt(text: str, terms: Sequence[str], max_len: int = 360) -> str:
    """Extract a verbatim window centered around the first matching term."""
    clean = re.sub(r"\s+", " ", text).strip()
    if len(clean) <= max_len:
        return clean
    low = clean.lower()
    first_idx = -1
    for term in terms:
        idx = low.find(term.lower())
        if idx != -1 and (first_idx == -1 or idx < first_idx):
            first_idx = idx
    if first_idx == -1:
        return clean[: max_len - 1] + "…"
    half = max_len // 2
    start = max(0, first_idx - half // 2)
    end = min(len(clean), start + max_len)
    if end - start < max_len:
        start = max(0, end - max_len)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(clean) else ""
    return f"{prefix}{clean[start:end]}{suffix}"


def _tokenize_search(query: str) -> List[str]:
    raw = (query or "").strip()
    if not raw:
        return []
    terms: List[str] = []
    seen = set()
    for part in re.findall(r"[A-Za-z0-9_./:-]+|[\u3400-\u9fff]+", raw):
        low = part.lower()
        if low not in seen:
            seen.add(low)
            terms.append(part)
    return terms


def fit_receipts_to_budget(
    hits: Sequence[ReceiptHit],
    *,
    max_chars: int = 8000,
) -> List[ReceiptHit]:
    """Binary-search truncate hit excerpts so JSON payload fits strictly within max_chars."""
    if not hits:
        return []
    if max_chars <= 0:
        return list(hits)

    def _render_size(max_excerpt: int, count: int) -> int:
        payload = []
        for h in hits[:count]:
            ex = h.excerpt if len(h.excerpt) <= max_excerpt else (h.excerpt[: max(1, max_excerpt - 1)] + "…")
            d = h.to_dict()
            d["excerpt"] = ex
            payload.append(d)
        return len(json.dumps(payload, ensure_ascii=False))

    # First check if all hits already fit untouched
    if len(json.dumps([h.to_dict() for h in hits], ensure_ascii=False)) <= max_chars:
        return list(hits)

    # Keep as many hits as possible while keeping at least 48 chars per excerpt
    count = len(hits)
    while count > 1 and _render_size(48, count) > max_chars:
        count -= 1

    # Binary search maximum excerpt width within budget
    lo, hi = 16, max((len(h.excerpt) for h in hits[:count]), default=48)
    best = lo
    while lo <= hi:
        mid = (lo + hi) // 2
        if _render_size(mid, count) <= max_chars:
            best = mid
            lo = mid + 1
        else:
            hi = mid - 1

    fitted: List[ReceiptHit] = []
    for h in hits[:count]:
        ex = h.excerpt if len(h.excerpt) <= best else (h.excerpt[: max(1, best - 1)] + "…")
        fitted.append(
            ReceiptHit(
                receipt_ref=h.receipt_ref,
                harness=h.harness,
                session_id=h.session_id,
                line_number=h.line_number,
                role=h.role,
                kind=h.kind,
                timestamp=h.timestamp,
                excerpt=ex,
                file_path=h.file_path,
                score=h.score,
            )
        )
    return fitted


def search_receipts(
    query: str,
    paths: Sequence[Union[str, Path]],
    *,
    harness: Optional[str] = None,
    kinds: Sequence[str] = ("conversation",),
    limit: int = 10,
    max_chars: int = 8000,
) -> List[ReceiptHit]:
    """Zero-LLM verbatim search over JSONL transcripts with noise filtering and budget truncation."""
    terms = _tokenize_search(query)
    if not terms:
        return []
    allowed_kinds = set(kinds)
    files = _discover_jsonl_files(paths)
    hits: List[ReceiptHit] = []

    for fpath in files:
        try:
            for lineno, raw_line in _iter_bounded_jsonl_lines(fpath):
                if raw_line is None:
                    continue
                rec = parse_jsonl_line(
                    raw_line,
                    line_number=lineno,
                    file_path=fpath,
                    harness_hint=harness,
                )
                if rec is None or not rec.text:
                    continue
                if rec.kind not in allowed_kinds:
                    continue
                low = rec.text.lower()
                matched = 0
                occ_score = 0.0
                for term in terms:
                    tl = term.lower()
                    cnt = low.count(tl)
                    if cnt > 0:
                        matched += 1
                        occ_score += 1.0 + min(cnt, 5) * 0.25
                if matched == 0:
                    continue
                coverage = matched / float(len(terms))
                score = occ_score * (0.5 + coverage)
                if rec.role == "user":
                    score *= 1.15
                hits.append(
                    ReceiptHit(
                        receipt_ref=rec.receipt_ref,
                        harness=rec.harness,
                        session_id=rec.session_id,
                        line_number=rec.line_number,
                        role=rec.role,
                        kind=rec.kind,
                        timestamp=rec.timestamp,
                        excerpt=_build_excerpt(rec.text, terms, max_len=360),
                        file_path=rec.file_path,
                        score=round(score, 4),
                    )
                )
        except OSError:
            continue

    hits.sort(key=lambda h: (h.score, h.timestamp, h.line_number), reverse=True)
    top_hits = hits[: max(1, int(limit))]
    return fit_receipts_to_budget(top_hits, max_chars=max_chars)


def zoom_receipt(
    file_path: Union[str, Path],
    line_number: int,
    *,
    before: int = 2,
    after: int = 2,
    harness: Optional[str] = None,
    max_chars: int = 4000,
) -> Dict[str, Any]:
    """Expand verbatim lines surrounding a receipt citation without LLM rewriting."""
    path = Path(file_path).expanduser()
    start_line = max(1, int(line_number) - int(before))
    end_line = int(line_number) + int(after)
    records: List[Dict[str, Any]] = []
    total_lines = 0

    for idx, raw_line in _iter_bounded_jsonl_lines(path):
        total_lines = idx
        if start_line <= idx <= end_line:
            if raw_line is None:
                records.append(
                    {
                        "receipt_ref": f"@receipt:{harness or 'generic'}:{path.stem[:8]}:L{idx}",
                        "line_number": idx,
                        "role": "system",
                        "kind": "meta",
                        "timestamp": "",
                        "text": "[skipped: line exceeded 2 MiB safety cap (likely inline binary/Base64)]",
                    }
                )
                continue
            rec = parse_jsonl_line(
                raw_line,
                line_number=idx,
                file_path=path,
                harness_hint=harness,
            )
            if rec is not None:
                records.append(
                    {
                        "receipt_ref": rec.receipt_ref,
                        "line_number": rec.line_number,
                        "role": rec.role,
                        "kind": rec.kind,
                        "timestamp": rec.timestamp,
                        "text": rec.text,
                    }
                )

    # Budget-safe truncation of zoom payload
    per_item_cap = max(200, max_chars // max(1, len(records)))
    for item in records:
        if len(item["text"]) > per_item_cap:
            item["text"] = item["text"][: per_item_cap - 1] + "…"
            item["truncated"] = True

    return {
        "file_path": str(path),
        "target_line": int(line_number),
        "more_before": start_line > 1,
        "more_after": end_line < total_lines,
        "records": records,
    }

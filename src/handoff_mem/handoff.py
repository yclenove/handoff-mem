"""Hot memory <=150-line structured handoff sheet (handoff-v2 & legacy handoff-v1),
programmatic Artifact Trail, Browser State, G1-G5 integrity gates, constraint reconciliation,
10s preference card, unbound startup prompts, and atomic publish.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from handoff_mem.adapters.base import (
    COMMAND_TOOL_NAMES,
    WRITE_EDIT_TOOL_NAMES,
    extract_json_or_dict,
    normalize_tool_command,
    normalize_tool_path,
)
from handoff_mem.cold_db import ColdDB, detect_secrets
from handoff_mem.drift import _extract_dead_end_specifiers
from handoff_mem.policy import resolve_role_name
from handoff_mem.receipts import _iter_bounded_jsonl_lines

MAX_HANDOFF_LINES = 150
MAX_HANDOFF_BYTES = 12_288
SAFE_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_CJK_CHAR_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")

_READ_TOOL_NAMES = frozenset(
    {
        "read_file",
        "view_file",
        "view_file_outline",
        "view_code_item",
        "read",
        "cat",
        "open_file",
        "list_dir",
        "find_by_name",
        "grep_search",
    }
)

_ALLOWED_PREF_KEYS = frozenset(
    {"id", "text", "verbatim_quote", "scope", "confirmed", "applies_when", "note"}
)
_ALLOWED_CORRECTION_KEYS = frozenset(
    {"user_quote", "wrong_attempt", "user_correction", "rule", "applies_when"}
)

# Additional plaintext credential patterns specifically guarded in handoff sheets & browser_state (S1-3)
EXTRA_SECRET_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    (
        "inline_credential_assignment",
        re.compile(
            r"(?i)\b(?:password|passwd|api[_-]?key|secret[_-]?key|access[_-]?token|csrf[_-]?token|auth[_-]?token|refresh[_-]?token)\s*[:=]\s*['\"]?"
            r"(?!none\b|null\b|n/a\b|redacted\b|omitted\b|true\b|false\b|expired\b|revoked\b|rotated\b|reset_by_admin\b|missing\b|empty\b|unset\b|unknown\b|placeholder\b|/|[A-Za-z]:\\)"
            r"(?!(?-i:[A-Z][A-Z0-9]*_[A-Z0-9_]+)(?:['\"\s,;)\]]|$))"
            r"[A-Za-z0-9+/=._%!@#$^*?-]{6,}['\"]?"
        ),
    ),
    (
        "bearer_token",
        re.compile(r"(?i)\bbearer\s+[A-Za-z0-9+/=._-]{16,}\b"),
    ),
    (
        "cookie_header",
        re.compile(r"(?i)(?:^|[\s;])(?:set-cookie|cookie)\s*:\s*[^\r\n]{6,}"),
    ),
    (
        "session_cookie_value",
        re.compile(
            r"(?i)\b(?:sessionid|connect\.sid|phpsessid|jsessionid|csrftoken|xsrf-token|id_token|jwt)\s*=\s*['\"]?[A-Za-z0-9+/=._%-]{8,}['\"]?"
        ),
    ),
    (
        "authorization_header",
        re.compile(r"(?i)\bauthorization\s*:\s*(?:basic|bearer|token|digest)\s+[A-Za-z0-9+/=._-]{10,}"),
    ),
)

VAGUE_BACKREF_RE = re.compile(r"(同上|如前文所述|见上文|as mentioned above|see above)", re.IGNORECASE)

# Detect verbatim dumping of host-loaded global instruction files (generic open-source markers, S2-2)
_HOST_RULE_DUMP_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"(?m)^(?:[-*]\s+)?#\s+(?:CLAUDE\.md|GEMINI\.md|AGENTS\.md)\b", re.IGNORECASE),
    re.compile(r"(?i)<RULE\[[^\]]+\]>"),
    re.compile(r"(?i)<user_rules>"),
    re.compile(r"(?i)<!--\s*BEGIN\s+(?:GEMINI|CLAUDE|AGENTS)\.md\s*-->"),
    re.compile(r"(?i)\bYou MUST ALWAYS FOLLOW WITHOUT ANY EXCEPTION\b"),
)


class HandoffGateError(ValueError):
    """Raised when one or more G1-G5 integrity gates fail."""

    def __init__(self, validation: "HandoffValidationResult") -> None:
        self.validation = validation
        summary = "; ".join(validation.errors)
        super().__init__(f"Handoff failed integrity gates: {summary}")


@dataclass
class GateCheck:
    """Single integrity gate outcome."""

    gate: str
    passed: bool
    errors: List[str] = field(default_factory=list)


@dataclass
class HandoffValidationResult:
    """Aggregate G1-G5 handoff validation result."""

    passed: bool
    gates: Dict[str, GateCheck] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)
    line_count: int = 0
    byte_count: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "line_count": self.line_count,
            "byte_count": self.byte_count,
            "errors": list(self.errors),
            "gates": {k: asdict(v) for k, v in self.gates.items()},
        }


@dataclass
class HandoffInput:
    """Structured input for rendering and publishing a <=150-line hot handoff sheet."""

    scope: str
    task_id: str
    role: str
    source_session: str
    goal: str
    next_step: str
    owner: str = "agent"
    status: str = "active"
    revision: int = 1
    workspace: str = ""
    authority_ref: str = "SPEC.md"
    harness: str = "antigravity"
    deliverable: str = ""
    current_phase: str = ""
    out_of_scope: str = ""
    live_facts: List[str] = field(default_factory=list)
    locked_decisions: List[Dict[str, str]] = field(default_factory=list)
    rejected_options: List[Dict[str, str]] = field(default_factory=list)
    prohibitions: List[str] = field(default_factory=list)
    completed: List[str] = field(default_factory=list)
    in_progress: List[str] = field(default_factory=list)
    blockers: List[str] = field(default_factory=list)
    file_locators: List[Dict[str, str]] = field(default_factory=list)
    external_ops: List[Dict[str, Any]] = field(default_factory=list)
    preferences: List[Dict[str, Any]] = field(default_factory=list)
    style_anchors: List[str] = field(default_factory=list)
    next_step_prerequisite: str = ""
    next_step_done_criteria: str = ""
    receipt_refs: List[str] = field(default_factory=list)
    handoff_id: str = ""
    created_at: Optional[int] = None
    # v0.3.1 handoff-v2 anti-dumbness fields (100% backwards-compatible defaults)
    schema_version: str = "handoff-v2"
    lang: str = "auto"  # auto | zh | en
    user_intent: str = ""
    acceptance_criteria: List[str] = field(default_factory=list)
    browser_state: Optional[Dict[str, Any]] = None
    correction_traces: List[Dict[str, str]] = field(default_factory=list)
    no_corrections_recorded: bool = False
    artifact_trail: List[Dict[str, str]] = field(default_factory=list)
    scan_path: Optional[str] = None


@dataclass
class HandoffPublishResult:
    """Result returned after atomic snapshot + ColdDB publish."""

    handoff_id: str
    snapshot_path: str
    current_path: str
    snapshot_sha256: str
    line_count: int
    byte_count: int
    ledger_item_id: Optional[int]
    extra_ledger_ids: List[int]
    preference_card: str
    pointer_seed: str
    bootstrap_prompt: str
    validation: HandoffValidationResult
    schema_version: str = "handoff-v2"
    lang: str = "en"
    artifact_trail: List[Dict[str, str]] = field(default_factory=list)
    constraint_reconciliation: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        out = {
            "handoff_id": self.handoff_id,
            "schema_version": self.schema_version,
            "lang": self.lang,
            "snapshot_path": self.snapshot_path,
            "current_path": self.current_path,
            "snapshot_sha256": self.snapshot_sha256,
            "line_count": self.line_count,
            "byte_count": self.byte_count,
            "ledger_item_id": self.ledger_item_id,
            "extra_ledger_ids": list(self.extra_ledger_ids),
            "preference_card": self.preference_card,
            "pointer_seed": self.pointer_seed,
            "bootstrap_prompt": self.bootstrap_prompt,
            "artifact_trail": list(self.artifact_trail),
            "validation": self.validation.to_dict(),
        }
        if self.constraint_reconciliation is not None:
            out["constraint_reconciliation"] = dict(self.constraint_reconciliation)
        return out


def scan_handoff_secrets(text: str) -> List[str]:
    """Detect potential plaintext secrets across both ColdDB and handoff/browser_state patterns."""
    hits = detect_secrets(text)
    for name, pattern in EXTRA_SECRET_PATTERNS:
        if pattern.search(text) and name not in hits:
            hits.append(name)
    return hits


def validate_safe_identifier(field_name: str, value: str) -> str:
    """Enforce strict identifier allowlist to prevent path traversal (CWE-22)."""
    if not isinstance(value, str) or not value or ".." in value or not SAFE_ID_RE.match(value):
        raise ValueError(
            f"Invalid {field_name} {value!r}: must match ^[A-Za-z0-9][A-Za-z0-9._-]{{0,63}}$ "
            "and must not contain '..', path separators, or drive letters."
        )
    return value


def _assert_within_base(target: Path, base: Path) -> None:
    """Assert target resolves strictly inside base directory (Python 3.9 compatible)."""
    resolved_base = base.resolve()
    resolved_target = target.resolve()
    try:
        resolved_target.relative_to(resolved_base)
    except ValueError as exc:
        raise ValueError(
            f"Path traversal blocked: {resolved_target} is outside hot_dir {resolved_base}"
        ) from exc


def _generate_handoff_id(task_id: str, revision: int) -> str:
    suffix = f"-{int(revision)}-{uuid.uuid4().hex[:6]}"
    max_task_len = max(1, 64 - 3 - len(suffix))
    prefix_task = task_id[:max_task_len].rstrip(".-_") or "task"
    hid = f"ho-{prefix_task}{suffix}"
    return validate_safe_identifier("handoff_id", hid)


def _utc_iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def detect_handoff_language(data: HandoffInput) -> str:
    """Resolve `auto | zh | en` language for natural handoff rendering."""
    explicit = (data.lang or "auto").strip().lower()
    if explicit in ("zh", "zh-cn", "zh_cn", "cn"):
        return "zh"
    if explicit in ("en", "en-us", "en_us"):
        return "en"
    sample_parts: List[str] = [data.goal, data.user_intent, data.next_step, data.deliverable]
    sample_parts.extend(data.live_facts[:3])
    sample_parts.extend(data.acceptance_criteria[:3])
    for dec in data.locked_decisions[:3]:
        if isinstance(dec, dict):
            sample_parts.append(str(dec.get("decision") or dec.get("title") or ""))
    joined = " ".join(p for p in sample_parts if isinstance(p, str))
    return "zh" if _CJK_CHAR_RE.search(joined) else "en"


def _is_noisy_artifact_path(path_str: str) -> bool:
    low = path_str.replace("\\", "/").lower()
    for skip in ("/.system_generated/", "/__pycache__/", "/.pytest_cache/", "/.git/", "/node_modules/"):
        if skip in low:
            return True
    return False


def _relativize_if_inside(path_str: str, workspace: Optional[Union[str, Path]]) -> str:
    cleaned = path_str.strip().strip("\"'")
    if not cleaned:
        return ""
    if workspace:
        try:
            ws_norm = str(Path(workspace).expanduser().resolve()).replace("\\", "/").rstrip("/")
            p_norm = cleaned.replace("\\", "/")
            if p_norm.lower().startswith(ws_norm.lower() + "/"):
                return p_norm[len(ws_norm) + 1 :]
        except Exception:
            pass
    return cleaned.replace("\\", "/")


def extract_artifact_trail(
    scan_path: Union[str, Path],
    *,
    workspace: Optional[Union[str, Path]] = None,
    max_items: int = 8,
) -> List[Dict[str, str]]:
    """Programmatically extract active directories, recently read/edited files, and commands from a session log.

    Inspired by Cline `ensureFilesSection` and Factory.ai Artifact Trail benchmarks so new windows
    never lose active working directories or edited files due to LLM memory omission.
    """
    p = Path(scan_path).expanduser()
    if not p.exists():
        return []
    transcript = p
    if p.is_dir():
        cand = p / ".system_generated" / "logs" / "transcript.jsonl"
        if cand.exists():
            transcript = cand
        else:
            jsonls = sorted(p.glob("*.jsonl"))
            if not jsonls:
                return []
            transcript = jsonls[-1]

    edited_files: List[str] = []
    read_files: List[str] = []
    commands: List[str] = []

    def _add_recent(lst: List[str], val: str) -> None:
        if not val or scan_handoff_secrets(val):
            return
        if val in lst:
            lst.remove(val)
        lst.append(val)

    def _record_tool(name: str, args_dict: Dict[str, Any], raw_args: Any = None) -> None:
        low_n = name.strip().lower()
        if not low_n:
            return
        if low_n in WRITE_EDIT_TOOL_NAMES or low_n in _READ_TOOL_NAMES:
            raw_p = (
                args_dict.get("Path")
                or args_dict.get("path")
                or args_dict.get("AbsolutePath")
                or args_dict.get("TargetFile")
                or args_dict.get("target_file")
                or args_dict.get("file_path")
                or args_dict.get("DirectoryPath")
                or args_dict.get("SearchDirectory")
                or args_dict.get("SearchPath")
            )
            if not raw_p and low_n == "apply_patch" and isinstance(raw_args, str):
                pm = re.search(r"^\*\*\*\s+(?:Update|Add|Delete)\s+File:\s*(.+)$", raw_args, re.MULTILINE)
                if pm:
                    raw_p = pm.group(1)
            norm_p = normalize_tool_path(raw_p)
            if norm_p and not _is_noisy_artifact_path(norm_p):
                disp = _relativize_if_inside(str(raw_p).strip().strip("\"'"), workspace)
                if low_n in WRITE_EDIT_TOOL_NAMES:
                    _add_recent(edited_files, disp)
                else:
                    _add_recent(read_files, disp)
        elif low_n in COMMAND_TOOL_NAMES:
            raw_cmd = args_dict.get("CommandLine") or args_dict.get("command") or args_dict.get("cmd")
            norm_c = normalize_tool_command(raw_cmd)
            if norm_c and not scan_handoff_secrets(norm_c):
                _add_recent(commands, norm_c[:120])

    try:
        for _lno, raw_line in _iter_bounded_jsonl_lines(transcript):
            if raw_line is None:
                continue
            line = raw_line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            rtype = str(obj.get("type") or obj.get("step_type") or "").lower()

            # Antigravity PLANNER_RESPONSE tool_calls
            if rtype == "planner_response":
                for key in ("tool_calls", "tool_uses", "toolCalls", "actions"):
                    items = obj.get(key)
                    if not isinstance(items, list):
                        continue
                    for it in items:
                        if not isinstance(it, dict):
                            continue
                        tname = str(it.get("name") or it.get("tool") or it.get("type") or "")
                        raw_a = it.get("arguments") or it.get("input") or it.get("args")
                        _record_tool(tname, extract_json_or_dict(raw_a), raw_a)
            elif rtype in ("generic", "tool_call"):
                tname = str(obj.get("tool_name") or obj.get("tool") or "")
                _record_tool(tname, obj)
            # Claude Code assistant tool_use
            elif rtype == "assistant":
                msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
                content = msg.get("content")
                if isinstance(content, list):
                    for blk in content:
                        if isinstance(blk, dict) and str(blk.get("type", "")).lower() == "tool_use":
                            tname = str(blk.get("name") or "")
                            inp = blk.get("input") if isinstance(blk.get("input"), dict) else {}
                            _record_tool(tname, inp)
            # Codex CLI response_item function_call
            elif rtype == "response_item":
                payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
                if str(payload.get("type", "")).lower() == "function_call":
                    tname = str(payload.get("name") or "")
                    raw_a = payload.get("arguments")
                    _record_tool(tname, extract_json_or_dict(raw_a), raw_a)
    except OSError:
        return []

    # S1-6: Prioritize recently edited directories first, then recently read directories
    active_dirs: List[str] = []
    for fpath in list(reversed(edited_files)) + list(reversed(read_files)):
        parent = str(Path(fpath).parent).replace("\\", "/")
        if parent and parent not in (".", "/") and parent not in active_dirs:
            active_dirs.append(parent)
        if len(active_dirs) >= 3:
            break

    trail: List[Dict[str, str]] = []
    for d in active_dirs:
        trail.append({"kind": "dir", "value": d, "note": "active directory"})
    for f in list(reversed(edited_files))[:4]:
        trail.append({"kind": "file", "value": f, "note": "edited"})
    for f in list(reversed(read_files))[:3]:
        if f not in edited_files:
            trail.append({"kind": "file", "value": f, "note": "inspected"})
    for cmd in list(reversed(commands))[:2]:
        trail.append({"kind": "command", "value": cmd, "note": "recent command"})
    return trail[:max_items]


def reconcile_constraints(
    markdown: str,
    *,
    cold_db: ColdDB,
    scope: str,
    min_decision_importance: int = 4,
) -> Dict[str, Any]:
    """Programmatically verify that active scope dead_ends & high-importance decisions were not silently dropped."""
    constraints = cold_db.list_active_constraints(
        scope, min_decision_importance=min_decision_importance
    )
    if not constraints:
        return {
            "ok": True,
            "scope": scope,
            "total_checked": 0,
            "covered_ids": [],
            "missing_constraints": [],
        }

    md_norm = (markdown or "").lower().replace("\\", "/")
    covered_ids: List[int] = []
    missing: List[Dict[str, Any]] = []

    for item in constraints:
        covered = False
        # 1. Explicit ledger ID reference (`#12`)
        if re.search(rf"(?<![0-9])#{item.id}(?![0-9])", md_norm):
            covered = True
        # 2. Direct title match (normalized)
        title_clean = item.title.strip().lower().replace("\\", "/")
        if not covered and len(title_clean) >= 4 and title_clean in md_norm:
            covered = True
        # 3. High-specificity technical specifiers from title/body
        if not covered:
            specs = _extract_dead_end_specifiers(item.title, item.body)
            if specs and any(sp in md_norm for sp in specs):
                covered = True
        # 4. Fallback token overlap on title (for natural language decisions without backticks/paths)
        if not covered:
            title_terms = [
                t.lower()
                for t in re.findall(r"[a-z0-9_.-]{4,}|[\u4e00-\u9fff]{2,}", item.title, re.IGNORECASE)
            ]
            if title_terms:
                matched = sum(1 for t in title_terms if t in md_norm)
                if matched >= max(1, (len(title_terms) + 1) // 2):
                    covered = True

        if covered:
            covered_ids.append(item.id)
        else:
            missing.append(
                {
                    "id": item.id,
                    "kind": item.kind,
                    "scope": item.scope,
                    "importance": item.importance,
                    "title": item.display_title,
                }
            )

    return {
        "ok": len(missing) == 0,
        "scope": scope,
        "total_checked": len(constraints),
        "covered_ids": covered_ids,
        "missing_constraints": missing,
    }


def _merge_artifact_trail(data: HandoffInput) -> List[Dict[str, str]]:
    """Combine explicit artifact_trail with programmatic extraction from scan_path (deduplicated)."""
    merged: List[Dict[str, str]] = []
    seen = set()

    def _add(entry: Dict[str, str]) -> None:
        if not isinstance(entry, dict):
            return
        kind = str(entry.get("kind") or "file").strip().lower()
        val = str(entry.get("value") or entry.get("path") or "").strip()
        note = str(entry.get("note") or entry.get("purpose") or "").strip()
        if not val:
            return
        key = (kind, val.lower())
        if key in seen:
            return
        seen.add(key)
        merged.append({"kind": kind, "value": val, "note": note})

    for item in data.artifact_trail:
        _add(item)
    if data.scan_path:
        for item in extract_artifact_trail(data.scan_path, workspace=data.workspace or None):
            _add(item)
    return merged


def _render_handoff_v1(data: HandoffInput, hid: str, role_name: str, ts: int) -> str:
    """Legacy handoff-v1 renderer preserved 100% for backwards compatibility."""
    lines: List[str] = [
        "---",
        "schema: handoff-v1",
        f"handoff_id: {hid}",
        f"scope: {data.scope}",
        f"task_id: {data.task_id}",
        f"role: {role_name}",
        f"owner: {data.owner}",
        f"status: {data.status}",
        f"revision: {data.revision}",
        f"harness: {data.harness}",
        f"source_session: {data.source_session}",
        f"workspace: {data.workspace or '.'}",
        f"authority_ref: {data.authority_ref}",
        f"created_at_utc: {_utc_iso(ts)}",
        "---",
        "",
        f"# Handoff: {data.task_id} (rev {data.revision})",
        "",
        "## 1. Identity & Mission",
        f"- Goal: {data.goal}",
    ]
    if data.deliverable:
        lines.append(f"- Deliverable: {data.deliverable}")
    if data.current_phase:
        lines.append(f"- Phase: {data.current_phase}")
    if data.out_of_scope:
        lines.append(f"- Out of scope: {data.out_of_scope}")

    lines.extend(["", "## 2. Verified Live Facts"])
    if data.live_facts:
        for fact in data.live_facts:
            lines.append(f"- {fact}")
    else:
        lines.append(f"- Verified at {_utc_iso(ts)} (re-verify dynamic state before mutating)")

    lines.extend(["", "## 3. Locked Decisions"])
    if data.locked_decisions:
        for idx, dec in enumerate(data.locked_decisions, start=1):
            did = dec.get("id") or f"D-{idx:03d}"
            text = dec.get("decision") or dec.get("title") or ""
            appr = dec.get("approved_by") or "owner"
            ref = dec.get("source_ref") or data.authority_ref
            lines.append(f"- **{did}**: {text} _(by {appr}, ref: {ref})_")
    else:
        lines.append("- NONE")

    lines.extend(["", "## 4. Rejected Options & Dead Ends"])
    if data.rejected_options:
        for idx, rej in enumerate(data.rejected_options, start=1):
            rid = rej.get("id") or f"R-{idx:03d}"
            opt = rej.get("option") or ""
            reason = rej.get("reason") or ""
            reopen = rej.get("reopen_condition") or "explicit approval"
            lines.append(f"- **[DEAD_END] {rid}**: {opt} — Why: {reason} _(reopen: {reopen})_")
    else:
        lines.append("- None recorded")

    if data.prohibitions:
        lines.extend(["", "## 5. Red Lines / Prohibitions"])
        for idx, rule in enumerate(data.prohibitions, start=1):
            lines.append(f"- **X-{idx:03d}**: {rule}")

    lines.extend(["", "## 6. Progress & File Locators"])
    if data.completed:
        lines.append("- Completed: " + "; ".join(data.completed))
    if data.in_progress:
        lines.append("- In progress: " + "; ".join(data.in_progress))
    if data.blockers:
        lines.append("- Blockers: " + "; ".join(data.blockers))
    for loc in data.file_locators:
        path = loc.get("path", "")
        sym = loc.get("symbol", "")
        ver = loc.get("version") or loc.get("hash") or ""
        purpose = loc.get("purpose", "")
        detail = " | ".join(p for p in [sym, ver, purpose] if p)
        lines.append(f"- File: `{path}`" + (f" ({detail})" if detail else ""))

    if data.external_ops:
        lines.extend(["", "## 7. External Operations & Receipts"])
        for op in data.external_ops:
            oid = op.get("op_id", "OP")
            act = op.get("action", "")
            st = str(op.get("status", "UNKNOWN")).upper()
            rec = op.get("receipt", "n/a")
            retry = "yes" if op.get("retryable", False) else "no"
            lines.append(f"- `{oid}` {act} | status={st} | receipt={rec} | retryable={retry}")

    lines.extend(["", "## 8. User Preferences & Style Anchors"])
    if data.preferences:
        for idx, pref in enumerate(data.preferences, start=1):
            pid = pref.get("id") or f"P-{idx:03d}"
            txt = pref.get("text", "")
            scope_lbl = pref.get("scope", "task")
            conf = "confirmed" if pref.get("confirmed", False) else "pending"
            quote = pref.get("verbatim_quote", "")
            q_part = f' — quote: "{quote}"' if quote else ""
            lines.append(f"- **{pid}** [{conf}/{scope_lbl}]: {txt}{q_part}")
    else:
        lines.append("- None newly recorded")
    for anchor in data.style_anchors:
        lines.append(f"> {anchor}")

    lines.extend(["", "## 9. Unique Next Step"])
    lines.append(f"- Action: {data.next_step}")
    if data.next_step_prerequisite:
        lines.append(f"- Prerequisite: {data.next_step_prerequisite}")
    if data.next_step_done_criteria:
        lines.append(f"- Done criteria: {data.next_step_done_criteria}")

    lines.extend(["", "## 10. Lineage & Verbatim Receipts"])
    lines.append(f"- Previous session: `{data.source_session}`")
    if data.receipt_refs:
        lines.append("- Receipts: " + ", ".join(f"`{r}`" for r in data.receipt_refs))
    else:
        lines.append("- Receipts: none attached")

    return "\n".join(lines) + "\n"


def _render_handoff_v2(
    data: HandoffInput,
    hid: str,
    role_name: str,
    ts: int,
    *,
    lang: str,
    artifact_trail: List[Dict[str, str]],
) -> str:
    """Render natural-language, anti-dumbness handoff-v2 sheet (zh or en, <=150 lines)."""
    zh = lang == "zh"
    lines: List[str] = [
        "---",
        "schema: handoff-v2",
        f"handoff_id: {hid}",
        f"scope: {data.scope}",
        f"task_id: {data.task_id}",
        f"role: {role_name}",
        f"owner: {data.owner}",
        f"status: {data.status}",
        f"revision: {data.revision}",
        f"harness: {data.harness}",
        f"source_session: {data.source_session}",
        f"workspace: {data.workspace or '.'}",
        f"authority_ref: {data.authority_ref}",
        f"lang: {lang}",
        f"created_at_utc: {_utc_iso(ts)}",
        "---",
        "",
        f"# 交接单：{data.task_id}（第 {data.revision} 版）" if zh else f"# Handoff: {data.task_id} (rev {data.revision})",
        "",
        "## 1. 用户真实目标与验收标准" if zh else "## 1. User Goal & Acceptance Criteria",
    ]
    intent_text = (data.user_intent or "").strip()
    if intent_text and intent_text != data.goal.strip():
        lines.append(f"- 核心诉求：{intent_text}" if zh else f"- User intent: {intent_text}")
    lines.append(f"- 目标：{data.goal}" if zh else f"- Goal: {data.goal}")
    if data.acceptance_criteria:
        acc_str = "；".join(c.strip() for c in data.acceptance_criteria if c and c.strip()) if zh else "; ".join(c.strip() for c in data.acceptance_criteria if c and c.strip())
        if acc_str:
            lines.append(f"- 验收标准：{acc_str}" if zh else f"- Acceptance criteria: {acc_str}")
    if data.deliverable:
        lines.append(f"- 交付物：{data.deliverable}" if zh else f"- Deliverable: {data.deliverable}")
    if data.current_phase:
        lines.append(f"- 当前阶段：{data.current_phase}" if zh else f"- Phase: {data.current_phase}")
    if data.out_of_scope:
        lines.append(f"- 暂不做：{data.out_of_scope}" if zh else f"- Out of scope: {data.out_of_scope}")

    lines.extend(["", "## 2. 当前进度与活跃工作入口" if zh else "## 2. Progress & Active Artifact Trail"])
    if data.live_facts:
        for fact in data.live_facts:
            lines.append(f"- {fact}")
    else:
        lines.append(
            f"- 核验时间：{_utc_iso(ts)}（执行改动前请先复核实时现场）"
            if zh
            else f"- Verified at {_utc_iso(ts)} (re-verify live state before mutating)"
        )
    if data.completed:
        lines.append(("- 已完成：" + "；".join(data.completed)) if zh else ("- Completed: " + "; ".join(data.completed)))
    if data.in_progress:
        lines.append(("- 进行中：" + "；".join(data.in_progress)) if zh else ("- In progress: " + "; ".join(data.in_progress)))
    if data.blockers:
        lines.append(("- 卡点：" + "；".join(data.blockers)) if zh else ("- Blockers: " + "; ".join(data.blockers)))

    seen_paths = set()
    for loc in data.file_locators:
        path = (loc.get("path") or "").strip()
        if not path:
            continue
        seen_paths.add(path.replace("\\", "/").lower())
        sym = loc.get("symbol", "")
        ver = loc.get("version") or loc.get("hash") or ""
        purpose = loc.get("purpose", "")
        detail = " | ".join(p for p in [sym, ver, purpose] if p)
        prefix = "- 文件：" if zh else "- File: "
        lines.append(f"{prefix}`{path}`" + (f" ({detail})" if detail else ""))

    for art in artifact_trail:
        kind = art.get("kind", "file")
        val = art.get("value", "")
        note = art.get("note", "")
        if not val:
            continue
        if kind == "file" and val.replace("\\", "/").lower() in seen_paths:
            continue
        if kind == "dir":
            lbl = "- 活跃目录：" if zh else "- Active dir: "
        elif kind == "command":
            lbl = "- 常用命令：" if zh else "- Command: "
        else:
            lbl = "- 活跃文件：" if zh else "- Active file: "
        lines.append(f"{lbl}`{val}`" + (f" ({note})" if note else ""))

    for op in data.external_ops:
        oid = op.get("op_id", "OP")
        act = op.get("action", "")
        st = str(op.get("status", "UNKNOWN")).upper()
        rec = op.get("receipt", "n/a")
        retry = "yes" if op.get("retryable", False) else "no"
        lbl = "- 外部操作：" if zh else "- External op: "
        lines.append(f"{lbl}`{oid}` {act} | status={st} | receipt={rec} | retryable={retry}")

    # Optional Section 3: Browser State (max 4 concise lines, zero credentials)
    bs = data.browser_state if isinstance(data.browser_state, dict) else None
    if bs and any(str(bs.get(k) or "").strip() for k in ("active_url", "profile_auth_state", "ui_step_and_side_effects", "key_finding")):
        lines.extend(["", "## 3. 浏览器现场" if zh else "## 3. Browser State"])
        if str(bs.get("active_url") or "").strip():
            lines.append((f"- 当前页面：{bs['active_url']}" if zh else f"- Active URL: {bs['active_url']}"))
        if str(bs.get("profile_auth_state") or "").strip():
            lines.append((f"- 登录与配置态：{bs['profile_auth_state']}" if zh else f"- Profile / Auth state: {bs['profile_auth_state']}"))
        if str(bs.get("ui_step_and_side_effects") or "").strip():
            lines.append((f"- 当前步骤与副作用：{bs['ui_step_and_side_effects']}" if zh else f"- UI step & side effects: {bs['ui_step_and_side_effects']}"))
        if str(bs.get("key_finding") or "").strip():
            lines.append((f"- 关键发现：{bs['key_finding']}" if zh else f"- Key finding: {bs['key_finding']}"))

    sec_offset = 1 if (bs and any(str(bs.get(k) or "").strip() for k in ("active_url", "profile_auth_state", "ui_step_and_side_effects", "key_finding"))) else 0

    lines.extend(["", f"## {3 + sec_offset}. " + ("用户原话与踩坑纠偏" if zh else "User Verbatim Quotes & Correction Traces")])
    has_voice_items = False
    for tr in data.correction_traces:
        if not isinstance(tr, dict):
            continue
        uq = (tr.get("user_quote") or "").strip()
        wa = (tr.get("wrong_attempt") or "").strip()
        uc = (tr.get("user_correction") or "").strip()
        rl = (tr.get("rule") or "").strip()
        aw = (tr.get("applies_when") or "").strip()
        parts: List[str] = []
        if uq:
            parts.append(f'原话："{uq}"' if zh else f'Quote: "{uq}"')
        if wa:
            parts.append(f"曾踩偏差：{wa}" if zh else f"Wrong attempt: {wa}")
        if uc:
            parts.append(f"纠偏：{uc}" if zh else f"Correction: {uc}")
        if rl:
            parts.append(f"做法：{rl}" if zh else f"Rule: {rl}")
        if aw:
            parts.append(f"适用：{aw}" if zh else f"Applies when: {aw}")
        if parts:
            has_voice_items = True
            lines.append("- " + (" | ".join(parts)))
    for pref in data.preferences:
        if not isinstance(pref, dict):
            continue
        txt = (pref.get("text") or "").strip()
        quote = (pref.get("verbatim_quote") or "").strip()
        applies_when = (pref.get("applies_when") or "").strip()
        note = (pref.get("note") or "").strip()
        scope_lbl = pref.get("scope", "task")
        conf = ("已确认" if zh else "confirmed") if pref.get("confirmed", False) else ("待确认" if zh else "pending")
        main_txt = txt or quote
        q_part = (f'（原话："{quote}"）' if zh else f' — quote: "{quote}"') if (quote and txt) else ""
        extra_bits: List[str] = []
        if applies_when:
            extra_bits.append(f"适用：{applies_when}" if zh else f"applies: {applies_when}")
        if note:
            extra_bits.append(f"备注：{note}" if zh else f"note: {note}")
        extra_part = (" | " + "；".join(extra_bits)) if (extra_bits and zh) else ((" | " + "; ".join(extra_bits)) if extra_bits else "")
        has_voice_items = True
        lines.append(f"- [{conf}/{scope_lbl}] {main_txt}{q_part}{extra_part}")
    for anchor in data.style_anchors:
        if anchor and anchor.strip():
            has_voice_items = True
            lines.append(f"> {anchor.strip()}")
    if not has_voice_items:
        if data.no_corrections_recorded:
            lines.append(
                "- 本轮未记录新的纠偏原话（请如实继续，切勿臆造用户偏好）。"
                if zh
                else "- No new user correction traces recorded in this session (do not fabricate preferences)."
            )
        else:
            lines.append("- 暂无新增记录" if zh else "- None newly recorded")

    lines.extend(["", f"## {4 + sec_offset}. " + ("当前有效边界与已否决路线" if zh else "Active Boundaries & Rejected Routes")])
    if data.locked_decisions:
        for dec in data.locked_decisions:
            text = (dec.get("decision") or dec.get("title") or "").strip()
            if not text:
                continue
            appr = (dec.get("approved_by") or "").strip()
            ref = (dec.get("source_ref") or "").strip()
            meta_bits = [b for b in (appr, ref) if b]
            meta_txt = f" ({', '.join(meta_bits)})" if meta_bits else ""
            lines.append((f"- 已拍板：{text}{meta_txt}" if zh else f"- Decided: {text}{meta_txt}"))
    else:
        lines.append("- NONE")
    for rej in data.rejected_options:
        opt = (rej.get("option") or "").strip()
        reason = (rej.get("reason") or "").strip()
        reopen = (rej.get("reopen_condition") or "").strip()
        reopen_part = (
            (f"；重开条件：{reopen}" if zh else f"; reopen if: {reopen}")
            if reopen
            else ""
        )
        lines.append(
            f"- 已否决 [DEAD_END]：{opt} — 原因：{reason}{reopen_part}"
            if zh
            else f"- Rejected [DEAD_END]: {opt} — Why: {reason}{reopen_part}"
        )
    for rule in data.prohibitions:
        if rule and rule.strip():
            lines.append((f"- 禁区：{rule.strip()}" if zh else f"- Prohibition: {rule.strip()}"))
    # Explicit non-authorization boundary (arXiv:2611.06545v1)
    lines.append(
        "- 授权边界：本交接摘要仅作工作记忆传递，不具备自造授权效力；涉及高危/生产/审批操作须核验原话凭证或实时向用户确认。"
        if zh
        else "- Authorization boundary: This summary conveys working memory only and does NOT grant new authority; verify original receipts or confirm live before privileged actions."
    )

    lines.extend(["", f"## {5 + sec_offset}. " + ("接班第一步与原始证据" if zh else "Next Step & Verbatim Receipts")])
    lines.append(f"- 接班第一步：{data.next_step}" if zh else f"- Next step: {data.next_step}")
    if data.next_step_prerequisite:
        lines.append(f"- 前置条件：{data.next_step_prerequisite}" if zh else f"- Prerequisite: {data.next_step_prerequisite}")
    if data.next_step_done_criteria:
        lines.append(f"- 完成标准：{data.next_step_done_criteria}" if zh else f"- Done criteria: {data.next_step_done_criteria}")
    lines.append(f"- 上一会话：`{data.source_session}`" if zh else f"- Previous session: `{data.source_session}`")
    if data.receipt_refs:
        rec_lbl = "- 原始凭证：" if zh else "- Receipts: "
        lines.append(rec_lbl + ", ".join(f"`{r}`" for r in data.receipt_refs))
    else:
        lines.append("- 原始凭证：未附" if zh else "- Receipts: none attached")

    return "\n".join(lines) + "\n"


def render_handoff_markdown(
    data: HandoffInput,
    *,
    precomputed_trail: Optional[List[Dict[str, str]]] = None,
) -> str:
    """Render a compact structured hot handoff sheet (handoff-v2 default; handoff-v1 supported)."""
    validate_safe_identifier("scope", data.scope)
    validate_safe_identifier("task_id", data.task_id)
    role_name = resolve_role_name(data.role)
    ts = int(data.created_at if data.created_at is not None else time.time())
    if data.handoff_id:
        hid = validate_safe_identifier("handoff_id", data.handoff_id)
    else:
        hid = _generate_handoff_id(data.task_id, data.revision)

    schema = (data.schema_version or "handoff-v2").strip().lower()
    if schema == "handoff-v1":
        return _render_handoff_v1(data, hid, role_name, ts)

    lang = detect_handoff_language(data)
    trail = precomputed_trail if precomputed_trail is not None else _merge_artifact_trail(data)
    return _render_handoff_v2(data, hid, role_name, ts, lang=lang, artifact_trail=trail)


def _check_host_rule_dump(text: str) -> Optional[str]:
    """Detect verbatim pasting of host-loaded global instruction files (GEMINI.md/CLAUDE.md/AGENTS.md)."""
    for pat in _HOST_RULE_DUMP_PATTERNS:
        if pat.search(text):
            return (
                "G1: detected verbatim dump of host-loaded global rules (GEMINI.md/CLAUDE.md/AGENTS.md); "
                "reference paths on demand instead of pasting full policy text"
            )
    return None


def validate_handoff(
    data: HandoffInput,
    markdown: Optional[str] = None,
    *,
    verify_paths: bool = False,
    precomputed_trail: Optional[List[Dict[str, str]]] = None,
) -> HandoffValidationResult:
    """Validate a handoff against all G1-G5 integrity gates (with strict cross-role preference & secret checks)."""
    merged_trail = precomputed_trail if precomputed_trail is not None else _merge_artifact_trail(data)
    md = markdown if markdown is not None else render_handoff_markdown(data, precomputed_trail=merged_trail)
    lines = md.splitlines()
    line_count = len(lines)
    byte_count = len(md.encode("utf-8"))

    # G1: Identity, scope, role, size <=150 lines / <=12KiB, zero plaintext secrets (incl. browser_state cookies/tokens), no global rule dumps
    g1_errors: List[str] = []
    if not (data.scope or "").strip():
        g1_errors.append("G1: missing scope")
    else:
        try:
            validate_safe_identifier("scope", data.scope)
        except ValueError as exc:
            g1_errors.append(f"G1: {exc}")
    if not (data.task_id or "").strip():
        g1_errors.append("G1: missing task_id")
    else:
        try:
            validate_safe_identifier("task_id", data.task_id)
        except ValueError as exc:
            g1_errors.append(f"G1: {exc}")
    if data.handoff_id:
        try:
            validate_safe_identifier("handoff_id", data.handoff_id)
        except ValueError as exc:
            g1_errors.append(f"G1: {exc}")
    if not (data.source_session or "").strip():
        g1_errors.append("G1: missing source_session")
    if not (data.authority_ref or "").strip():
        g1_errors.append("G1: missing authority_ref")
    try:
        role_name = resolve_role_name(data.role)
    except ValueError as exc:
        role_name = data.role
        g1_errors.append(f"G1: {exc}")
    if line_count > MAX_HANDOFF_LINES:
        g1_errors.append(f"G1: handoff exceeds {MAX_HANDOFF_LINES} lines (got {line_count})")
    if byte_count > MAX_HANDOFF_BYTES:
        g1_errors.append(f"G1: handoff exceeds {MAX_HANDOFF_BYTES} UTF-8 bytes (got {byte_count})")

    secret_surface = md
    if isinstance(data.browser_state, dict):
        secret_surface = md + "\n" + json.dumps(data.browser_state, ensure_ascii=False)
    secrets = scan_handoff_secrets(secret_surface)
    if secrets:
        g1_errors.append(f"G1: suspected plaintext secret(s) detected: {', '.join(secrets)}")

    dump_err = _check_host_rule_dump(md)
    if dump_err:
        g1_errors.append(dump_err)

    # G2: Locked decisions, rejected reasons, no vague old-window back-references
    g2_errors: List[str] = []
    valid_decisions = [
        d for d in data.locked_decisions if isinstance(d, dict) and (d.get("decision") or d.get("title") or "").strip()
    ]
    if not valid_decisions:
        g2_errors.append("G2: at least one active locked decision is required")
    for idx, rej in enumerate(data.rejected_options, start=1):
        if not isinstance(rej, dict) or not (rej.get("reason") or "").strip():
            g2_errors.append(f"G2: rejected option #{idx} is missing rejection reason")
    if VAGUE_BACKREF_RE.search(md):
        g2_errors.append("G2: contains vague old-window back-reference (e.g. '同上' / 'see above')")

    # G3: Progress state & external operation receipts (UNKNOWN ops must NOT be retryable)
    g3_errors: List[str] = []
    has_progress = bool(data.completed or data.in_progress or data.blockers or data.live_facts)
    if not has_progress:
        g3_errors.append("G3: missing progress state or verified live facts")
    for op in data.external_ops:
        st = str(op.get("status", "UNKNOWN")).upper()
        if st == "UNKNOWN" and bool(op.get("retryable", False)):
            g3_errors.append(
                f"G3: external op '{op.get('op_id', '?')}' with status UNKNOWN must not be retryable"
            )

    # G4: File locators (or programmatic artifact trail files) & evidence verifiability
    g4_errors: List[str] = []
    valid_locators = [loc for loc in data.file_locators if isinstance(loc, dict) and (loc.get("path") or "").strip()]
    trail_files = [a for a in merged_trail if a.get("kind") in ("file", "dir") and (a.get("value") or "").strip()]
    if not valid_locators and not trail_files:
        g4_errors.append("G4: at least one concrete file locator is required")
    elif verify_paths and data.workspace:
        ws = Path(data.workspace)
        for loc in valid_locators:
            raw_p = Path(loc["path"])
            target = raw_p if raw_p.is_absolute() else (ws / raw_p)
            if not target.exists():
                g4_errors.append(f"G4: referenced file does not exist: {target}")

    # G5: Strict cross-role preference & correction_trace integrity + strictly ONE concrete Next Step
    g5_errors: List[str] = []
    next_step_clean = (data.next_step or "").strip()
    if not next_step_clean:
        g5_errors.append("G5: missing unique Next Step")
    else:
        non_empty_lines = [ln.strip() for ln in next_step_clean.splitlines() if ln.strip()]
        if len(non_empty_lines) > 1 or re.search(r"(?:^|\s)[1-9]\.\s.*\s[2-9]\.\s", next_step_clean):
            g5_errors.append("G5: Next Step must be a single concrete action, not a multi-step list")

    # Cross-role hard block against empty {}, blank text, or mistyped keys in preferences!
    for idx, pref in enumerate(data.preferences, start=1):
        if not isinstance(pref, dict):
            g5_errors.append(f"G5: preference #{idx} must be an object with non-empty 'text' or 'verbatim_quote'")
            continue
        unknown_keys = sorted(set(pref.keys()) - _ALLOWED_PREF_KEYS)
        if unknown_keys:
            g5_errors.append(
                f"G5: preference #{idx} has unrecognized key(s) {unknown_keys} "
                f"(allowed: {sorted(_ALLOWED_PREF_KEYS)})"
            )
        p_text = str(pref.get("text") or "").strip()
        p_quote = str(pref.get("verbatim_quote") or "").strip()
        if not p_text and not p_quote:
            g5_errors.append(
                f"G5: preference #{idx} is empty or blank (must provide non-empty 'text' or 'verbatim_quote')"
            )

    for idx, tr in enumerate(data.correction_traces, start=1):
        if not isinstance(tr, dict):
            g5_errors.append(f"G5: correction_trace #{idx} must be an object")
            continue
        unknown_ck = sorted(set(tr.keys()) - _ALLOWED_CORRECTION_KEYS)
        if unknown_ck:
            g5_errors.append(f"G5: correction_trace #{idx} has unrecognized key(s) {unknown_ck}")
        if not str(tr.get("user_quote") or "").strip() and not str(tr.get("rule") or "").strip():
            g5_errors.append(
                f"G5: correction_trace #{idx} is empty (must provide non-empty 'user_quote' or 'rule')"
            )

    if role_name == "writing" and not (
        data.style_anchors
        or any(isinstance(p, dict) and str(p.get("verbatim_quote") or "").strip() for p in data.preferences)
        or any(isinstance(t, dict) and str(t.get("user_quote") or "").strip() for t in data.correction_traces)
    ):
        g5_errors.append("G5: writing role requires at least one verbatim style anchor or user quote")

    gates = {
        "G1": GateCheck("G1", len(g1_errors) == 0, g1_errors),
        "G2": GateCheck("G2", len(g2_errors) == 0, g2_errors),
        "G3": GateCheck("G3", len(g3_errors) == 0, g3_errors),
        "G4": GateCheck("G4", len(g4_errors) == 0, g4_errors),
        "G5": GateCheck("G5", len(g5_errors) == 0, g5_errors),
    }
    all_errors = g1_errors + g2_errors + g3_errors + g4_errors + g5_errors
    return HandoffValidationResult(
        passed=len(all_errors) == 0,
        gates=gates,
        errors=all_errors,
        line_count=line_count,
        byte_count=byte_count,
    )


def validate_handoff_markdown_file(path: Union[str, Path]) -> HandoffValidationResult:
    """Validate an existing handoff-v1 or handoff-v2 markdown file on disk for size, sections, and secret hygiene."""
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    lines = text.splitlines()
    line_count = len(lines)
    byte_count = len(text.encode("utf-8"))

    is_v2 = bool(re.search(r"(?m)^schema:\s*handoff-v2\b", text))

    g1_err: List[str] = []
    if line_count > MAX_HANDOFF_LINES:
        g1_err.append(f"G1: exceeds {MAX_HANDOFF_LINES} lines ({line_count})")
    if byte_count > MAX_HANDOFF_BYTES:
        g1_err.append(f"G1: exceeds {MAX_HANDOFF_BYTES} bytes ({byte_count})")
    if "source_session:" not in text or "task_id:" not in text:
        g1_err.append("G1: missing required frontmatter fields (task_id / source_session)")
    secrets = scan_handoff_secrets(text)
    if secrets:
        g1_err.append(f"G1: suspected secrets detected: {', '.join(secrets)}")
    dump_err = _check_host_rule_dump(text)
    if dump_err:
        g1_err.append(dump_err)

    g2_err: List[str] = []
    if is_v2:
        has_bound_sec = ("当前有效边界与已否决路线" in text) or ("Active Boundaries & Rejected Routes" in text)
        has_decision = ("- 已拍板：" in text) or ("- Decided: " in text)
        if not has_bound_sec or not has_decision or "- NONE" in text:
            g2_err.append("G2: missing active locked decisions in handoff-v2")
    else:
        if "## 3. Locked Decisions" not in text or "- NONE" in text:
            g2_err.append("G2: missing active Locked Decisions")
    if VAGUE_BACKREF_RE.search(text):
        g2_err.append("G2: contains vague old-window back-reference")

    g3_err: List[str] = []
    if is_v2:
        if ("当前进度与活跃工作入口" not in text) and ("Progress & Active Artifact Trail" not in text):
            g3_err.append("G3: missing Progress & Active Artifact Trail section in handoff-v2")
    else:
        if "## 2. Verified Live Facts" not in text:
            g3_err.append("G3: missing Verified Live Facts section")
    if "status=UNKNOWN" in text and "retryable=yes" in text:
        g3_err.append("G3: UNKNOWN external op marked retryable=yes")

    g4_err: List[str] = []
    if is_v2:
        has_loc = any(
            marker in text
            for marker in ("- 文件：`", "- 活跃文件：`", "- 活跃目录：`", "- File: `", "- Active file: `", "- Active dir: `")
        )
        if not has_loc:
            g4_err.append("G4: missing concrete file locator or active artifact path")
    else:
        if "- File: `" not in text:
            g4_err.append("G4: missing concrete file locator")

    g5_err: List[str] = []
    if is_v2:
        has_next_sec = ("接班第一步与原始证据" in text) or ("Next Step & Verbatim Receipts" in text)
        has_next_item = ("- 接班第一步：" in text) or ("- Next step: " in text)
        if not has_next_sec or not has_next_item:
            g5_err.append("G5: missing concrete Next Step in handoff-v2")
    else:
        if "## 9. Unique Next Step" not in text or "- Action: " not in text:
            g5_err.append("G5: missing Unique Next Step")

    gates = {
        "G1": GateCheck("G1", not g1_err, g1_err),
        "G2": GateCheck("G2", not g2_err, g2_err),
        "G3": GateCheck("G3", not g3_err, g3_err),
        "G4": GateCheck("G4", not g4_err, g4_err),
        "G5": GateCheck("G5", not g5_err, g5_err),
    }
    all_err = g1_err + g2_err + g3_err + g4_err + g5_err
    return HandoffValidationResult(
        passed=not all_err,
        gates=gates,
        errors=all_err,
        line_count=line_count,
        byte_count=byte_count,
    )


def render_preference_card(preferences: Sequence[Dict[str, Any]], max_items: int = 5) -> str:
    """Render the 10-second pre-handoff preference confirmation card (confirmed defaults strictly to False)."""
    candidates = [
        p for p in preferences if isinstance(p, dict) and (p.get("text") or p.get("verbatim_quote") or "").strip()
    ]
    if not candidates:
        return ""
    lines = [
        "### Pre-Handoff · 10-Second Preference Check",
        "Carry these requirements into the new window?",
        "",
    ]
    for pref in candidates[:max_items]:
        mark = "x" if bool(pref.get("confirmed", False)) else " "
        scope_lbl = pref.get("scope", "task")
        quote = pref.get("verbatim_quote") or pref.get("text") or ""
        lines.append(f"- [{mark}] ({scope_lbl}) {quote}")
    lines.extend(
        [
            "",
            "Scope options: task / department / long-term",
            "[Confirm & Continue]  [Edit]  [Carry for This Task Only]",
        ]
    )
    return "\n".join(lines)


def render_pointer_seed(
    *,
    snapshot_path: Union[str, Path],
    snapshot_sha256: str,
    task_id: str,
    role: str,
    next_step: str,
    handoff_id: str = "",
    lang: str = "auto",
) -> str:
    """Render an unbound single-line pointer seed for smooth, natural new-window takeover (P0-3).

    - Explicitly bounds the takeover step lifecycle (exit handoff mode once ready, then collaborate naturally).
    - Reminds the new window NOT to re-read host-loaded global rules (GEMINI.md/CLAUDE.md/AGENTS.md).
    - Avoids exaggerated 'zero-loss' claims.
    """
    short_sha = snapshot_sha256[:12]
    clean_next = re.sub(r"\s+", " ", next_step).strip()
    hid_part = f" handoff_id={handoff_id}" if handoff_id else ""
    eff_lang = (lang or "auto").strip().lower()
    if eff_lang == "auto":
        eff_lang = "zh" if _CJK_CHAR_RE.search(clean_next) else "en"
    if eff_lang == "zh":
        return (
            f"[handoff-mem] Resume task={task_id} role={role}{hid_part}："
            f"请先读取结构化交接单 {snapshot_path}（sha256:{short_sha}）并核实实时现场，"
            "宿主已自动加载的全局规则（如 GEMINI.md/CLAUDE.md/AGENTS.md）无需重复全文重读，详细制度按需再查；切勿重走已否决路线。"
            f"先完成本次接班确认并推进起步动作：{clean_next}；就绪后即结束交接流程，随后按用户当前要求自然协作。"
        )
    return (
        f"[handoff-mem] Resume task={task_id} role={role}{hid_part}: "
        f"read structured handoff {snapshot_path} (sha256:{short_sha}) and verify live state before mutating; "
        "host-loaded global rules (GEMINI.md/CLAUDE.md/AGENTS.md) do not need full re-reading and detailed policy docs can be consulted on demand; "
        "do not revive rejected routes. "
        f"Complete this initial takeover step first: {clean_next}; once ready, exit handoff mode and collaborate naturally on the user's subsequent requests."
    )


def render_bootstrap_prompt(
    *,
    handoff_id: str,
    task_id: str,
    role: str,
    scope: str,
    revision: int,
    snapshot_path: Union[str, Path],
    snapshot_sha256: str,
    authority_ref: str,
    next_step: str,
    lang: str = "auto",
) -> str:
    """Render structured takeover prompt for harnesses without native file-pointer hooks (P0-3 unbound)."""
    eff_lang = (lang or "auto").strip().lower()
    if eff_lang == "auto":
        eff_lang = "zh" if _CJK_CHAR_RE.search(next_step or "") else "en"
    if eff_lang == "zh":
        return "\n".join(
            [
                f"# 结构化交接接班 · {handoff_id}",
                f"角色：{role} | 部门/作用域：{scope} | 任务：{task_id} | 版本：{revision}",
                f"交接单：{snapshot_path} (sha256: {snapshot_sha256[:16]})",
                f"参考依据：{authority_ref}",
                "",
                "接班约定：",
                "1. 先读交接单进入状态，不要让用户重复讲背景；宿主已加载的全局规则（GEMINI.md/CLAUDE.md/AGENTS.md）无需重复全文重读，详细制度按需再查。",
                "2. 遵守已拍板决定，不重走已否决路线；本摘要不具备自造授权效力，涉及高危/生产操作须核验原话凭证或实时确认。",
                "3. 改动代码或环境前先核实实时状态，不对状态 UNKNOWN 的外部操作盲目重试。",
                f"4. 先完成本次接班确认并推进起步动作：{next_step}；就绪后结束交接流程，随后按用户当前要求自然对话协作。",
            ]
        )
    return "\n".join(
        [
            f"# Structured Session Takeover · {handoff_id}",
            f"Role: {role} | Scope: {scope} | Task: {task_id} | Rev: {revision}",
            f"Hot Handoff: {snapshot_path} (sha256: {snapshot_sha256[:16]})",
            f"Authority Ref: {authority_ref}",
            "",
            "Guidelines:",
            "1. Read the structured handoff first so the user does not have to repeat context; do NOT re-read host-loaded global rules (GEMINI.md/CLAUDE.md/AGENTS.md) in full — consult detailed docs on demand.",
            "2. Honor active decisions and avoid rejected routes; this summary does NOT grant new authority — verify original receipts or confirm live before privileged actions.",
            "3. Verify live files/state before mutating; never auto-retry UNKNOWN external ops.",
            f"4. Complete this initial takeover confirmation first: {next_step}. Once ready, exit handoff mode and collaborate naturally on the user's subsequent requests.",
        ]
    )


def _atomic_write_text(target: Path, content: str) -> None:
    """Write mutable pointer file (e.g. CURRENT.md) via temp file + fsync + os.replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp_path), str(target))
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def _write_immutable_snapshot(target: Path, content: str) -> None:
    """Write an immutable snapshot file without ever overwriting differing existing history.

    If target already exists with identical SHA-256 content, reuse idempotently.
    If target exists with different content, raise FileExistsError.
    """
    encoded = content.encode("utf-8")
    new_sha = hashlib.sha256(encoded).hexdigest()

    if target.exists():
        existing_sha = hashlib.sha256(target.read_bytes()).hexdigest()
        if existing_sha == new_sha:
            return
        raise FileExistsError(
            f"Refusing to overwrite immutable snapshot with different content: {target}"
        )

    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(encoded)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.link(str(tmp_path), str(target))
        except FileExistsError:
            existing_sha = hashlib.sha256(target.read_bytes()).hexdigest()
            if existing_sha != new_sha:
                raise FileExistsError(
                    f"Refusing to overwrite immutable snapshot with different content: {target}"
                )
        except OSError:
            try:
                exc_fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            except FileExistsError:
                existing_sha = hashlib.sha256(target.read_bytes()).hexdigest()
                if existing_sha != new_sha:
                    raise FileExistsError(
                        f"Refusing to overwrite immutable snapshot with different content: {target}"
                    )
            else:
                with os.fdopen(exc_fd, "wb") as out_fh:
                    out_fh.write(encoded)
                    out_fh.flush()
                    os.fsync(out_fh.fileno())
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def repair_current(
    cold_db: ColdDB,
    hot_dir: Union[str, Path],
    scope: str,
    task_id: str,
) -> Path:
    """Rebuild CURRENT.md from the authoritative ColdDB handoff_heads snapshot after crash/corruption."""
    validate_safe_identifier("scope", scope)
    validate_safe_identifier("task_id", task_id)
    head = cold_db.get_handoff_head(scope, task_id)
    if head is None:
        raise FileNotFoundError(f"No authoritative handoff head recorded for ({scope}, {task_id})")

    snapshot_path = Path(head["snapshot_path"])
    hot_root_base = Path(hot_dir).resolve()
    _assert_within_base(snapshot_path, hot_root_base)
    if not snapshot_path.exists():
        raise FileNotFoundError(f"Authoritative snapshot file missing: {snapshot_path}")

    raw_bytes = snapshot_path.read_bytes()
    actual_sha = hashlib.sha256(raw_bytes).hexdigest()
    if actual_sha != head["snapshot_sha256"]:
        raise ValueError(
            f"Snapshot integrity mismatch for {snapshot_path}: "
            f"expected sha256={head['snapshot_sha256']}, got {actual_sha}"
        )

    current_path = hot_root_base / scope / task_id / "CURRENT.md"
    _assert_within_base(current_path, hot_root_base)
    _atomic_write_text(current_path, raw_bytes.decode("utf-8"))
    return current_path


def publish_handoff(
    data: HandoffInput,
    *,
    hot_dir: Union[str, Path],
    cold_db: Optional[ColdDB] = None,
    verify_paths: bool = False,
    persist_decisions: bool = False,
    dry_run: bool = False,
) -> HandoffPublishResult:
    """Validate G1-G5, reconcile constraints, atomically write snapshot + CURRENT.md, and commit ColdDB transaction."""
    validate_safe_identifier("scope", data.scope)
    validate_safe_identifier("task_id", data.task_id)
    ts = int(data.created_at if data.created_at is not None else time.time())
    if not data.handoff_id:
        data.handoff_id = _generate_handoff_id(data.task_id, data.revision)
    else:
        validate_safe_identifier("handoff_id", data.handoff_id)
    data.created_at = ts

    schema = (data.schema_version or "handoff-v2").strip().lower()
    lang = detect_handoff_language(data)
    # S1-6: Extract Artifact Trail strictly ONCE and reuse across rendering & validation
    trail = _merge_artifact_trail(data)

    markdown = render_handoff_markdown(data, precomputed_trail=trail)
    validation = validate_handoff(data, markdown, verify_paths=verify_paths, precomputed_trail=trail)
    if not validation.passed:
        raise HandoffGateError(validation)

    reconciliation: Optional[Dict[str, Any]] = None
    if cold_db is not None:
        reconciliation = reconcile_constraints(markdown, cold_db=cold_db, scope=data.scope)

    sha256 = hashlib.sha256(markdown.encode("utf-8")).hexdigest()
    hot_root_base = Path(hot_dir).resolve()
    hot_root = hot_root_base / data.scope / data.task_id
    snapshot_path = hot_root / "snapshots" / f"{data.handoff_id}.md"
    current_path = hot_root / "CURRENT.md"
    _assert_within_base(snapshot_path, hot_root_base)
    _assert_within_base(current_path, hot_root_base)

    pref_card = render_preference_card(data.preferences)
    pointer_seed = render_pointer_seed(
        snapshot_path=snapshot_path,
        snapshot_sha256=sha256,
        task_id=data.task_id,
        role=resolve_role_name(data.role),
        next_step=data.next_step,
        handoff_id=data.handoff_id,
        lang=lang,
    )
    bootstrap_prompt = render_bootstrap_prompt(
        handoff_id=data.handoff_id,
        task_id=data.task_id,
        role=resolve_role_name(data.role),
        scope=data.scope,
        revision=data.revision,
        snapshot_path=snapshot_path,
        snapshot_sha256=sha256,
        authority_ref=data.authority_ref,
        next_step=data.next_step,
        lang=lang,
    )

    if dry_run:
        return HandoffPublishResult(
            handoff_id=data.handoff_id,
            snapshot_path=str(snapshot_path),
            current_path=str(current_path),
            snapshot_sha256=sha256,
            line_count=validation.line_count,
            byte_count=validation.byte_count,
            ledger_item_id=None,
            extra_ledger_ids=[],
            preference_card=pref_card,
            pointer_seed=pointer_seed,
            bootstrap_prompt=bootstrap_prompt,
            validation=validation,
            schema_version=schema,
            lang=lang,
            artifact_trail=trail,
            constraint_reconciliation=reconciliation,
        )

    # Step 1: Write immutable snapshot (idempotent on same SHA256; raises FileExistsError on mismatch)
    _write_immutable_snapshot(snapshot_path, markdown)

    # Step 2: Single ColdDB transaction
    ledger_id: Optional[int] = None
    extra_ids: List[int] = []
    if cold_db is not None:
        extra_records: List[Dict[str, Any]] = []
        if persist_decisions:
            for dec in data.locked_decisions:
                dec_text = (dec.get("decision") or dec.get("title") or "").strip()
                if dec_text:
                    extra_records.append(
                        {
                            "kind": "decision",
                            "scope": data.scope,
                            "topic_key": dec.get("topic_key") or dec.get("id") or "",
                            "title": dec.get("title") or dec_text[:100],
                            "body": dec_text,
                            "importance": 4,
                            "approved_by": dec.get("approved_by", data.owner),
                            "supersedes_id": dec.get("supersedes_id"),
                        }
                    )
            for rej in data.rejected_options:
                opt = (rej.get("option") or "").strip()
                reason = (rej.get("reason") or "").strip()
                if opt and reason:
                    extra_records.append(
                        {
                            "kind": "dead_end",
                            "scope": data.scope,
                            "topic_key": rej.get("topic_key") or rej.get("id") or "",
                            "title": f"Rejected: {opt}"[:100],
                            "body": f"{opt} — Reason: {reason}",
                            "importance": 4,
                        }
                    )
        ledger_id, extra_ids = cold_db.record_handoff_tx(
            handoff_id=data.handoff_id,
            scope=data.scope,
            task_id=data.task_id,
            role=resolve_role_name(data.role),
            revision=data.revision,
            source_session=data.source_session,
            snapshot_path=str(snapshot_path),
            snapshot_sha256=sha256,
            line_count=validation.line_count,
            byte_count=validation.byte_count,
            summary_title=f"Handoff {data.task_id} rev {data.revision}: {data.goal[:80]}",
            summary_body=f"Next step: {data.next_step}\nSnapshot: {snapshot_path}\nSHA256: {sha256}",
            receipt_refs=data.receipt_refs,
            extra_records=extra_records,
            now=ts,
        )

    # Step 3: Atomic update CURRENT.md convenience pointer
    _atomic_write_text(current_path, markdown)

    return HandoffPublishResult(
        handoff_id=data.handoff_id,
        snapshot_path=str(snapshot_path),
        current_path=str(current_path),
        snapshot_sha256=sha256,
        line_count=validation.line_count,
        byte_count=validation.byte_count,
        ledger_item_id=ledger_id,
        extra_ledger_ids=extra_ids,
        preference_card=pref_card,
        pointer_seed=pointer_seed,
        bootstrap_prompt=bootstrap_prompt,
        validation=validation,
        schema_version=schema,
        lang=lang,
        artifact_trail=trail,
        constraint_reconciliation=reconciliation,
    )

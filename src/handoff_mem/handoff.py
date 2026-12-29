"""Hot memory <=150-line handoff sheet, G1-G5 integrity gates, 10s preference card, and atomic publish."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from handoff_mem.cold_db import ColdDB, detect_secrets
from handoff_mem.policy import resolve_role_name

MAX_HANDOFF_LINES = 150
MAX_HANDOFF_BYTES = 12_288
SAFE_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")

# Additional plaintext credential patterns specifically guarded in handoff sheets
EXTRA_SECRET_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    (
        "inline_credential_assignment",
        re.compile(
            r"(?i)\b(?:password|passwd|api[_-]?key|secret[_-]?key|access[_-]?token|csrf[_-]?token)\s*[:=]\s*['\"]?[A-Za-z0-9+/=._-]{10,}['\"]?"
        ),
    ),
    (
        "bearer_token",
        re.compile(r"\bBearer\s+[A-Za-z0-9._-]{20,}\b"),
    ),
)

VAGUE_BACKREF_RE = re.compile(r"(同上|如前文所述|见上文|as mentioned above|see above)", re.IGNORECASE)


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

    def to_dict(self) -> Dict[str, Any]:
        return {
            "handoff_id": self.handoff_id,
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
            "validation": self.validation.to_dict(),
        }


def scan_handoff_secrets(text: str) -> List[str]:
    """Detect potential plaintext secrets across both ColdDB and handoff patterns."""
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


def render_handoff_markdown(data: HandoffInput) -> str:
    """Render a compact, structured hot handoff sheet (strictly designed to fit <= 150 lines)."""
    validate_safe_identifier("scope", data.scope)
    validate_safe_identifier("task_id", data.task_id)
    role_name = resolve_role_name(data.role)
    ts = int(data.created_at if data.created_at is not None else time.time())
    if data.handoff_id:
        hid = validate_safe_identifier("handoff_id", data.handoff_id)
    else:
        hid = _generate_handoff_id(data.task_id, data.revision)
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


def validate_handoff(
    data: HandoffInput,
    markdown: Optional[str] = None,
    *,
    verify_paths: bool = False,
) -> HandoffValidationResult:
    """Validate a handoff against all G1-G5 integrity gates."""
    md = markdown if markdown is not None else render_handoff_markdown(data)
    lines = md.splitlines()
    line_count = len(lines)
    byte_count = len(md.encode("utf-8"))

    # G1: Identity, scope, role, size <=150 lines / <=12KiB, zero plaintext secrets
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
    secrets = scan_handoff_secrets(md)
    if secrets:
        g1_errors.append(f"G1: suspected plaintext secret(s) detected: {', '.join(secrets)}")

    # G2: Locked decisions, rejected reasons, no vague old-window back-references
    g2_errors: List[str] = []
    valid_decisions = [
        d for d in data.locked_decisions if (d.get("decision") or d.get("title") or "").strip()
    ]
    if not valid_decisions:
        g2_errors.append("G2: at least one active locked decision is required")
    for idx, rej in enumerate(data.rejected_options, start=1):
        if not (rej.get("reason") or "").strip():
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

    # G4: File locators & evidence verifiability
    g4_errors: List[str] = []
    valid_locators = [loc for loc in data.file_locators if (loc.get("path") or "").strip()]
    if not valid_locators:
        g4_errors.append("G4: at least one concrete file locator is required")
    elif verify_paths and data.workspace:
        ws = Path(data.workspace)
        for loc in valid_locators:
            raw_p = Path(loc["path"])
            target = raw_p if raw_p.is_absolute() else (ws / raw_p)
            if not target.exists():
                g4_errors.append(f"G4: referenced file does not exist: {target}")

    # G5: Preferences & strictly ONE concrete Next Step
    g5_errors: List[str] = []
    next_step_clean = (data.next_step or "").strip()
    if not next_step_clean:
        g5_errors.append("G5: missing unique Next Step")
    else:
        non_empty_lines = [ln.strip() for ln in next_step_clean.splitlines() if ln.strip()]
        if len(non_empty_lines) > 1 or re.search(r"(?:^|\s)[1-9]\.\s.*\s[2-9]\.\s", next_step_clean):
            g5_errors.append("G5: Next Step must be a single concrete action, not a multi-step list")
    if role_name == "writing" and not (data.style_anchors or any(p.get("verbatim_quote") for p in data.preferences)):
        g5_errors.append("G5: writing role requires at least one verbatim style anchor or quote")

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
    """Validate an existing handoff markdown file on disk for size, sections, and secret hygiene."""
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    lines = text.splitlines()
    line_count = len(lines)
    byte_count = len(text.encode("utf-8"))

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

    g2_err: List[str] = []
    if "## 3. Locked Decisions" not in text or "- NONE" in text:
        g2_err.append("G2: missing active Locked Decisions")
    if VAGUE_BACKREF_RE.search(text):
        g2_err.append("G2: contains vague old-window back-reference")

    g3_err: List[str] = []
    if "## 2. Verified Live Facts" not in text:
        g3_err.append("G3: missing Verified Live Facts section")
    if "status=UNKNOWN" in text and "retryable=yes" in text:
        g3_err.append("G3: UNKNOWN external op marked retryable=yes")

    g4_err: List[str] = []
    if "- File: `" not in text:
        g4_err.append("G4: missing concrete file locator")

    g5_err: List[str] = []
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
    """Render the 10-second pre-handoff preference confirmation card."""
    candidates = [p for p in preferences if (p.get("text") or p.get("verbatim_quote") or "").strip()]
    if not candidates:
        return ""
    lines = [
        "### Pre-Handoff · 10-Second Preference Check",
        "Carry these requirements into the new window?",
        "",
    ]
    for pref in candidates[:max_items]:
        mark = "x" if pref.get("confirmed", True) else " "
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
) -> str:
    """Render a compact Single-Line Pointer Seed for zero-spam new-window takeover."""
    short_sha = snapshot_sha256[:12]
    clean_next = re.sub(r"\s+", " ", next_step).strip()
    return (
        f"[handoff-mem] Resume task={task_id} role={role}: read {snapshot_path} "
        f"(sha256:{short_sha}), verify live repo/state before mutating, do not re-propose dead ends, "
        f"and execute ONLY Next Step: {clean_next}"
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
) -> str:
    """Render structured takeover prompt for harnesses without native file-pointer hooks."""
    return "\n".join(
        [
            f"# Session Takeover · {handoff_id}",
            f"Role: {role} | Scope: {scope} | Task: {task_id} | Rev: {revision}",
            f"Hot Handoff: {snapshot_path} (sha256: {snapshot_sha256[:16]})",
            f"Authority Ref: {authority_ref}",
            "",
            "Rules:",
            "1. Read the Hot Handoff first; do not ask the user to repeat background.",
            "2. Treat Locked Decisions as binding; never revive Rejected/DEAD_END options.",
            "3. Verify live files/state before mutating; never auto-retry UNKNOWN external ops.",
            f"4. Execute ONLY Next Step: {next_step}",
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
            # Atomic no-overwrite link into place
            os.link(str(tmp_path), str(target))
        except FileExistsError:
            existing_sha = hashlib.sha256(target.read_bytes()).hexdigest()
            if existing_sha != new_sha:
                raise FileExistsError(
                    f"Refusing to overwrite immutable snapshot with different content: {target}"
                )
        except OSError:
            # Filesystems without hard-link support: fall back to O_CREAT | O_EXCL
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
    """Validate G1-G5, atomically write immutable snapshot + CURRENT.md, and commit ColdDB transaction."""
    validate_safe_identifier("scope", data.scope)
    validate_safe_identifier("task_id", data.task_id)
    ts = int(data.created_at if data.created_at is not None else time.time())
    if not data.handoff_id:
        data.handoff_id = _generate_handoff_id(data.task_id, data.revision)
    else:
        validate_safe_identifier("handoff_id", data.handoff_id)
    data.created_at = ts

    markdown = render_handoff_markdown(data)
    validation = validate_handoff(data, markdown, verify_paths=verify_paths)
    if not validation.passed:
        raise HandoffGateError(validation)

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
    )

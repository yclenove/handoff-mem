"""Base models and utilities for harness adapters."""

from __future__ import annotations

import os
import re
import shlex
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from handoff_mem.capabilities import lookup_preset_window
from handoff_mem.media_diet import BASE64_OVERHEAD, MIB
from handoff_mem.models import MediaEvidenceLevel, SessionMetrics

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".heic", ".avif"}
VIDEO_EXTENSIONS = {".mp4", ".webm", ".mov", ".mkv", ".avi"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".ogg", ".opus", ".flac", ".aac"}

WRITE_EDIT_TOOL_NAMES = frozenset(
    {
        "edit_file",
        "write_file",
        "write_to_file",
        "replace_file_content",
        "multi_replace_file_content",
        "edit",
        "write",
        "multiedit",
        "apply_patch",
        "patch_file",
        "create_file",
        "str_replace_editor",
        "notebookedit",
    }
)
COMMAND_TOOL_NAMES = frozenset(
    {
        "run_command",
        "bash",
        "shell",
        "exec_command",
        "execute_command",
        "terminal",
        "run_shell_command",
    }
)

_WIN_QUOTE_CHARS = set(" \t&|<>()^;'\"%`!*?[]{}=,;")
_WIN_DRIVE_RE = re.compile(r"^[a-zA-Z]:/")
_FRAC_ISO_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})\.(\d+)(.*)$")


@dataclass
class SessionScanResult:
    """Telemetry scanned directly from a harness's local session directory or JSONL file."""

    harness: str
    session_id: str
    path: str
    total_bytes: int
    transcript_bytes: int
    image_count: int
    image_bytes: int
    video_count: int
    video_bytes: int
    audio_count: int
    audio_bytes: int
    estimated_turns: int
    estimated_context_tokens: int
    context_limit: int
    idle_sec: Optional[float]
    last_modified_epoch: float
    notes: List[str] = field(default_factory=list)
    compact_count: int = 0
    total_user_turns: int = 0
    model_name: str = ""
    telemetry_confidence: str = "estimated"
    # --- v0.3.x rich telemetry fields (all defaulted for 100% backwards compatibility) ---
    provider: str = ""
    mode: str = ""
    token_semantics: str = ""
    manual_context_limit: Optional[int] = None
    runtime_context_window: Optional[int] = None
    last_input_tokens: Optional[int] = None
    last_cache_read_tokens: Optional[int] = None
    last_cache_write_tokens: Optional[int] = None
    last_model_response_epoch: Optional[float] = None
    telemetry_as_of: Optional[float] = None
    checkpoint_count: int = 0
    full_compact_count: int = 0
    micro_compact_count: int = 0
    unverified_compacts: int = 0
    last_compact_id: str = ""
    last_compact_kind: str = ""
    context_epoch: int = 0
    compaction_pending: bool = False
    media_evidence_level: str = MediaEvidenceLevel.POTENTIAL.value
    repeated_edit_or_cmd_count: int = 0
    recent_texts: List[str] = field(default_factory=list)
    recent_correction_count: int = 0
    response_bloat_ratio: Optional[float] = None
    calibration_candidates: List[Dict[str, Any]] = field(default_factory=list)
    has_telemetry: bool = True
    # --- v0.3.1 Step-0 auto-binding & language detection fields ---
    detected_handoff_id: str = ""
    detected_handoff_snapshot: str = ""
    detected_language: str = ""

    def to_metrics(
        self,
        *,
        role: str = "coding",
        freeze: bool = False,
        compact_count: int = 0,
        drift_count: int = 0,
        cache_ttl_sec: Optional[int] = None,
        cache_ttl_policy: str = "",
        cache_ttl_source: str = "",
        billing_mode: str = "auto",
        preset_name: str = "balanced",
        host_config_compact_limit: Optional[int] = None,
        manual_context_limit: Optional[int] = None,
        context_window_tokens: Optional[int] = None,
        auto_compact_tokens: Optional[int] = None,
        user_budget_tokens: Optional[int] = None,
        api_price_tier_tokens: Optional[int] = None,
        quality_soft_limit_tokens: Optional[int] = None,
        quality_hard_limit_tokens: Optional[int] = None,
        yellow_pct: Optional[float] = None,
        red_pct: Optional[float] = None,
        critical_pct: Optional[float] = None,
        hysteresis_pct: Optional[float] = None,
        previous_zone: Optional[str] = None,
        compact_verified: bool = False,
        notifications_enabled: bool = True,
        notification_locale: str = "auto",
        first_compact_advisory: Optional[bool] = None,
        next_step_delta_tokens: Optional[int] = None,
        measured_base_overhead_tokens: Optional[int] = None,
        dead_end_hits: Optional[List[Dict[str, Any]]] = None,
        drift_anchors: Optional[List[str]] = None,
        scope: str = "",
        multi_scope_unbound: bool = False,
    ) -> SessionMetrics:
        """Convert local scan telemetry into SessionMetrics WITHOUT pre-computing or clamping context_pct.

        Effective context window W and utilization U/W are resolved centrally by
        `capabilities.resolve_effective_window()` inside `evaluate_session()`.
        """
        media_count = self.image_count + self.video_count + self.audio_count
        media_bytes = self.image_bytes + self.video_bytes + self.audio_bytes
        w5_mib = (float(media_bytes) * BASE64_OVERHEAD * 5.0) / MIB
        b10_mib = (float(media_bytes) * BASE64_OVERHEAD * min(5, max(1, self.estimated_turns))) / MIB

        eff_full_compacts = (
            int(compact_count)
            if compact_count > 0
            else (self.full_compact_count if self.full_compact_count > 0 else self.compact_count)
        )
        eff_unverified = 0 if compact_verified else (
            int(compact_count) if compact_count > 0 else self.unverified_compacts
        )
        if not compact_verified and eff_full_compacts > 0 and eff_unverified == 0 and self.unverified_compacts == 0 and compact_count > 0:
            eff_unverified = eff_full_compacts

        eff_manual_limit = (
            int(manual_context_limit)
            if manual_context_limit is not None
            else self.manual_context_limit
        )
        eff_tokens: Optional[int] = (
            None
            if (self.compaction_pending or not self.has_telemetry)
            else int(self.estimated_context_tokens)
        )
        eff_idle: Optional[float] = (
            round(max(0.0, float(self.idle_sec)), 1) if self.idle_sec is not None else None
        )

        return SessionMetrics(
            role=role,
            harness=self.harness,
            effective_turns=self.estimated_turns,
            context_pct=None,
            context_tokens=eff_tokens,
            context_limit=eff_manual_limit,
            b10_mib=round(b10_mib, 3),
            media_count=media_count,
            w5_mib=round(w5_mib, 3),
            drift_count=drift_count,
            compact_count=eff_full_compacts,
            freeze=freeze,
            idle_sec=eff_idle,
            cache_ttl_sec=cache_ttl_sec,
            telemetry_confidence=self.telemetry_confidence,
            model_name=self.model_name,
            mode=self.mode,
            provider=self.provider,
            session_id=self.session_id,
            billing_mode=billing_mode,
            preset_name=preset_name,
            context_window_tokens=context_window_tokens,
            auto_compact_tokens=auto_compact_tokens,
            user_budget_tokens=user_budget_tokens,
            runtime_context_window=self.runtime_context_window,
            host_config_compact_limit=host_config_compact_limit,
            manual_context_limit=eff_manual_limit,
            next_step_delta_tokens=next_step_delta_tokens,
            measured_base_overhead_tokens=measured_base_overhead_tokens,
            quality_soft_limit_tokens=quality_soft_limit_tokens,
            quality_hard_limit_tokens=quality_hard_limit_tokens,
            checkpoint_count=self.checkpoint_count,
            full_compact_count=eff_full_compacts,
            micro_compact_count=self.micro_compact_count,
            unverified_compacts=eff_unverified,
            last_compact_id=self.last_compact_id,
            last_compact_kind=self.last_compact_kind,
            compact_verified=compact_verified,
            context_epoch=self.context_epoch,
            compaction_pending=self.compaction_pending,
            media_evidence_level=self.media_evidence_level,
            cache_ttl_policy=cache_ttl_policy,
            cache_ttl_source=cache_ttl_source,
            token_semantics=self.token_semantics,
            last_input_tokens=self.last_input_tokens,
            last_cache_read_tokens=self.last_cache_read_tokens,
            last_cache_write_tokens=self.last_cache_write_tokens,
            last_model_response_epoch=self.last_model_response_epoch,
            telemetry_as_of=self.telemetry_as_of,
            scope=scope,
            multi_scope_unbound=multi_scope_unbound,
            yellow_pct=yellow_pct,
            red_pct=red_pct,
            critical_pct=critical_pct,
            hysteresis_pct=hysteresis_pct,
            previous_zone=previous_zone,
            notifications_enabled=notifications_enabled,
            notification_locale=notification_locale,
            first_compact_advisory=first_compact_advisory,
            api_price_tier_tokens=api_price_tier_tokens,
            dead_end_hits=list(dead_end_hits or []),
            repeated_edit_or_cmd_count=self.repeated_edit_or_cmd_count,
            recent_correction_count=self.recent_correction_count,
            response_bloat_ratio=self.response_bloat_ratio,
            drift_anchors=list(drift_anchors or []),
            has_telemetry=self.has_telemetry,
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def compute_idle_sec(mtime: float, now: Optional[float] = None) -> float:
    ref = time.time() if now is None else float(now)
    return max(0.0, ref - float(mtime))


def safe_file_size(path: Path) -> int:
    try:
        return int(path.stat().st_size)
    except OSError:
        return 0


def safe_mtime(path: Path) -> float:
    """Return file/dir mtime safely, returning 0.0 if concurrently deleted or inaccessible."""
    try:
        return float(path.stat().st_mtime)
    except OSError:
        return 0.0


def count_max_repeated_recent(signatures: Sequence[str], window: int = 8) -> int:
    """Return the highest repeat count of any identical edit/command signature in the last `window` steps."""
    recent = [s for s in signatures[-window:] if s]
    if not recent:
        return 0
    counts: Dict[str, int] = {}
    for sig in recent:
        counts[sig] = counts.get(sig, 0) + 1
    return max(counts.values())


def normalize_tool_path(raw: Any) -> str:
    """Normalize a file path from tool arguments, stripping Antigravity escaped quotes; empty if missing."""
    if raw is None or isinstance(raw, (bool, int, float, list, dict)):
        return ""
    s = str(raw).strip()
    # Unwrap repeated layers of outer escaped/plain quotes (e.g. '\"H:/foo.py\"' or '"foo.py"')
    prev = None
    while s != prev:
        prev = s
        s = s.strip()
        if s.startswith('\\"') and s.endswith('\\"') and len(s) >= 4:
            s = s[2:-2]
        elif (s.startswith('"') and s.endswith('"') and len(s) >= 2) or (
            s.startswith("'") and s.endswith("'") and len(s) >= 2
        ):
            s = s[1:-1]
    s = s.strip().replace("\\", "/")
    if not s:
        return ""
    if os.name == "nt" or _WIN_DRIVE_RE.match(s):
        s = s.lower()
    return s


def normalize_tool_command(raw: Any) -> str:
    """Normalize a shell command string (or argv list) for D2 failure-loop tracking; empty if missing."""
    if raw is None or isinstance(raw, bool):
        return ""
    if isinstance(raw, list):
        s = " ".join(str(x) for x in raw if x is not None)
    elif isinstance(raw, dict):
        return ""
    else:
        s = str(raw)
    s = s.strip()
    prev = None
    while s != prev:
        prev = s
        s = s.strip()
        if s.startswith('\\"') and s.endswith('\\"') and len(s) >= 4:
            s = s[2:-2]
        elif (s.startswith('"') and s.endswith('"') and len(s) >= 2) or (
            s.startswith("'") and s.endswith("'") and len(s) >= 2
        ):
            s = s[1:-1]
    s = " ".join(s.split())
    return s[:120]


def extract_json_or_dict(raw: Any) -> Dict[str, Any]:
    """Parse tool arguments that may be a dict or a JSON-encoded string."""
    import json

    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        txt = raw.strip()
        if txt.startswith("{"):
            try:
                parsed = json.loads(txt)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                return {}
    return {}


def parse_iso_epoch(value: Any) -> Optional[float]:
    """Parse an ISO-8601 timestamp string or numeric epoch into UTC POSIX seconds (Python 3.9+ safe).

    Handles 1/2/3/4/5/6/9-digit fractional seconds cleanly on Python 3.9 and 3.10 by padding/truncating to 6 digits.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        val = float(value)
        if val > 1e12:
            val /= 1000.0
        return val if val > 0 else None
    text = str(value).strip()
    if not text:
        return None
    try:
        num = float(text)
        if num > 1e12:
            num /= 1000.0
        return num if num > 0 else None
    except ValueError:
        pass
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    m_frac = _FRAC_ISO_RE.match(text)
    if m_frac:
        head, frac, tz_part = m_frac.group(1), m_frac.group(2), m_frac.group(3)
        text = f"{head}.{frac[:6].ljust(6, '0')}{tz_part}"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def infer_model_context_limit(
    model_name: str,
    harness: str = "",
    fallback: Optional[int] = None,
    *,
    default: Optional[int] = None,
    mode: str = "",
) -> int:
    """Resolve conservative preset context window via `capabilities.lookup_preset_window()`.

    Returns 0 when the model/harness window is unverified and no explicit fallback/default was supplied.
    """
    base_default = (
        int(fallback)
        if fallback is not None
        else (int(default) if default is not None else 0)
    )
    c_val, a_val, _ = lookup_preset_window(harness, model_name, mode)
    known = [x for x in (c_val, a_val) if x is not None and x > 0]
    if known:
        return min(known)
    return base_default


def _quote_windows_cmd_arg(text: str) -> str:
    """Quote an argument safely for Windows cmd.exe /c + CommandLineToArgvW (blocks %VAR% expansion)."""
    if not text:
        return '""'
    needs_quote = any(ch in _WIN_QUOTE_CHARS for ch in text)
    if not needs_quote:
        return text
    out: List[str] = []
    bs_count = 0
    for ch in text:
        if ch == "\\":
            bs_count += 1
        elif ch == '"':
            out.append("\\" * (bs_count * 2 + 1) + '"')
            bs_count = 0
        else:
            out.append("\\" * bs_count + ch)
            bs_count = 0
    out.append("\\" * (bs_count * 2))
    body = "".join(out)
    body = body.replace("%", '"^%"')
    return f'"{body}"'


def quote_shell_arg(arg: str, *, platform_name: Optional[str] = None) -> str:
    """Quote a single CLI token safely for the target OS shell (POSIX shlex.quote vs Windows cmd.exe)."""
    text = str(arg)
    if any(ch in text for ch in ("\r", "\n", "\x00")):
        raise ValueError("Hook command argument must not contain control or newline characters.")
    plat = os.name if platform_name is None else platform_name
    if plat != "nt":
        return shlex.quote(text)
    return _quote_windows_cmd_arg(text)


def format_hook_command(
    cli_command: str,
    args: Sequence[str],
    *,
    platform_name: Optional[str] = None,
) -> str:
    """Format a hook command string with CWE-78 safe quoting for Windows cmd.exe /c and POSIX sh.

    On Windows (`os.name == "nt"`), prefixes `call ` whenever the executable is quoted or multiple
    quoted tokens appear so `cmd.exe /c` never strips outer quotes. On POSIX, uses `shlex.quote`.
    """
    plat = os.name if platform_name is None else platform_name
    first = quote_shell_arg(cli_command, platform_name=plat)
    rest = [quote_shell_arg(a, platform_name=plat) for a in args]
    cmd = " ".join([first] + rest)
    if plat == "nt" and (first.startswith('"') or cmd.count('"') > 2):
        return f"call {cmd}"
    return cmd


_STEP0_PROTOCOL_PREFIX_RE = re.compile(
    r"(?:^|\n)\s*(?:\[handoff-mem\]\s+(?:Resume|Takeover)\b|#\s*(?:Structured Session Takeover|Session Takeover|结构化交接接班)\s*·)",
    re.IGNORECASE,
)
_STEP0_HANDOFF_ID_RE = re.compile(r"\bhandoff_id\s*=\s*(ho-[A-Za-z0-9._-]+)\b")
_STEP0_QUOTED_SNAP_RE = re.compile(
    r"[`\"']([^`\"'\r\n]+?[\\/]snapshots[\\/](ho-[A-Za-z0-9._-]+)\.md)[`\"']"
)
_STEP0_SEED_SNAP_RE = re.compile(
    r"(?:read(?:\s+structured\s+handoff)?|请先读取结构化交接单|Hot Handoff:|交接单：)\s*[`\"']?([^\r\n`\"']+?[\\/]snapshots[\\/](ho-[A-Za-z0-9._-]+)\.md)[`\"']?(?:\s*[\(（]sha256:|\s|$)",
    re.IGNORECASE,
)
_STEP0_SNAPSHOT_PATH_RE = re.compile(
    r"((?:[A-Za-z]:[\\/]|/)?[^\s\"'`()（）,，;；]+?[\\/]snapshots[\\/](ho-[A-Za-z0-9._-]+)\.md)"
)
_STEP0_BOOTSTRAP_HID_RE = re.compile(r"#\s*(?:Structured Session Takeover|Session Takeover|结构化交接接班)\s*·\s*(ho-[A-Za-z0-9._-]+)")
_BASE_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")


def extract_handoff_pointer_from_text(text: str) -> Tuple[str, str]:
    """Detect an explicit `[handoff-mem]` takeover seed / bootstrap prompt in Step-0 user input.

    S1-2: Strictly requires an explicit takeover protocol marker (`[handoff-mem] Resume`,
    `[handoff-mem] Takeover`, or `# (Structured )?Session Takeover ·` / `# 结构化交接接班 ·`)
    so ordinary conversation mentioning `snapshots/` paths or `handoff_id=` NEVER triggers
    accidental auto-binding. Supports Windows/macOS paths containing spaces.
    """
    if not text or not isinstance(text, str):
        return "", ""
    if not _STEP0_PROTOCOL_PREFIX_RE.search(text):
        return "", ""
    hid = ""
    snap = ""
    for pat in (_STEP0_QUOTED_SNAP_RE, _STEP0_SEED_SNAP_RE, _STEP0_SNAPSHOT_PATH_RE):
        m_snap = pat.search(text)
        if m_snap:
            snap = m_snap.group(1).strip().strip("`\"'")
            hid = m_snap.group(2).strip()
            break
    m_id = _STEP0_HANDOFF_ID_RE.search(text)
    if m_id:
        hid = m_id.group(1).strip()
    if not hid:
        m_boot = _STEP0_BOOTSTRAP_HID_RE.search(text)
        if m_boot:
            hid = m_boot.group(1).strip()
    return hid, snap


def detect_text_language(text: str) -> str:
    """Return 'zh' if text contains CJK characters, 'en' if ASCII letters exist, else ''."""
    if not text or not isinstance(text, str):
        return ""
    if _BASE_CJK_RE.search(text):
        return "zh"
    if re.search(r"[A-Za-z]", text):
        return "en"
    return ""


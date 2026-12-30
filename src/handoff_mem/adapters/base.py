"""Base models and utilities for harness adapters."""

from __future__ import annotations

import os
import re
import shlex
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from handoff_mem.media_diet import BASE64_OVERHEAD, MIB
from handoff_mem.models import SessionMetrics

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".heic", ".avif"}
VIDEO_EXTENSIONS = {".mp4", ".webm", ".mov", ".mkv", ".avi"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".ogg", ".opus", ".flac", ".aac"}

_WIN_QUOTE_CHARS = set(" \t&|<>()^;'\"%`!*?[]{}=,;")
_CLAUDE_1M_RE = re.compile(r"(?:^|[^a-z0-9])(?:1m|(?:claude|sonnet|opus)[-_ ]?5)(?:[^a-z0-9]|$)")
_OPENAI_CODEX_RE = re.compile(r"(?:^|[^a-z0-9])(?:codex|gpt(?:[-_]?\d+)?|o[134](?:[-_](?:mini|pro|preview))?)(?:[^a-z0-9]|$)")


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
    idle_sec: float
    last_modified_epoch: float
    notes: List[str] = field(default_factory=list)
    compact_count: int = 0
    total_user_turns: int = 0
    model_name: str = ""
    telemetry_confidence: str = "estimated"

    def to_metrics(
        self,
        *,
        role: str = "coding",
        freeze: bool = False,
        compact_count: int = 0,
        drift_count: int = 0,
        cache_ttl_sec: Optional[int] = None,
    ) -> SessionMetrics:
        """Convert local scan telemetry into SessionMetrics for evaluate_session()."""
        media_count = self.image_count + self.video_count + self.audio_count
        media_bytes = self.image_bytes + self.video_bytes + self.audio_bytes
        # Estimate avoidable 5-step inline wire replay in MiB
        w5_mib = (float(media_bytes) * BASE64_OVERHEAD * 5.0) / MIB
        b10_mib = (float(media_bytes) * BASE64_OVERHEAD * min(5, max(1, self.estimated_turns))) / MIB
        ctx_pct = (
            (float(self.estimated_context_tokens) / float(max(1, self.context_limit))) * 100.0
        )
        effective_compact_count = compact_count if compact_count else self.compact_count
        return SessionMetrics(
            role=role,
            harness=self.harness,
            effective_turns=self.estimated_turns,
            context_pct=min(100.0, round(ctx_pct, 2)),
            context_tokens=self.estimated_context_tokens,
            context_limit=self.context_limit,
            b10_mib=round(b10_mib, 3),
            media_count=media_count,
            w5_mib=round(w5_mib, 3),
            drift_count=drift_count,
            compact_count=effective_compact_count,
            freeze=freeze,
            idle_sec=round(max(0.0, self.idle_sec), 1),
            cache_ttl_sec=cache_ttl_sec,
            telemetry_confidence=self.telemetry_confidence,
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


def parse_iso_epoch(value: Any) -> Optional[float]:
    """Parse an ISO-8601 timestamp string or numeric epoch into UTC POSIX seconds (Python 3.9+ safe)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        val = float(value)
        # Convert millisecond timestamps if clearly ms-scaled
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
    # Python 3.9/3.10 fromisoformat does not accept trailing 'Z'
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        # Handle fractional seconds with >6 digits (e.g. nanoseconds)
        if "." in text:
            head, tail = text.split(".", 1)
            tz_pos = -1
            for sep in ("+", "-"):
                idx = tail.find(sep)
                if idx != -1:
                    tz_pos = idx
                    break
            if tz_pos != -1:
                frac = tail[:tz_pos][:6]
                tz_part = tail[tz_pos:]
                candidate = f"{head}.{frac}{tz_part}"
            else:
                candidate = f"{head}.{tail[:6]}"
            try:
                dt = datetime.fromisoformat(candidate)
            except ValueError:
                return None
        else:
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
) -> int:
    """Infer context window limit from model name and harness without breaking explicit overrides."""
    base_default = (
        int(fallback)
        if fallback is not None
        else (int(default) if default is not None else 200_000)
    )
    low = (model_name or "").strip().lower()
    h = (harness or "").strip().lower()
    if not low:
        return base_default
    if "gemini" in low:
        return 1_000_000
    if "claude" in low or "sonnet" in low or "opus" in low or "haiku" in low:
        if _CLAUDE_1M_RE.search(low):
            return 1_000_000
        if h in ("claude-code", "claude"):
            return 400_000
        return 200_000
    if _OPENAI_CODEX_RE.search(low):
        return 272_000
    return base_default


def _quote_windows_cmd_arg(text: str) -> str:
    """Quote an argument safely for Windows cmd.exe /c + CommandLineToArgvW (blocks %VAR% expansion)."""
    if not text:
        return '""'
    needs_quote = any(ch in _WIN_QUOTE_CHARS for ch in text)
    if not needs_quote:
        return text
    # Escape backslashes before embedded quotes and trailing backslashes per CommandLineToArgvW rules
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
    # Step outside double quotes around every '%' so cmd.exe never expands %ENV_VAR%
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

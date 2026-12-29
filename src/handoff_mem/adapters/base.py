"""Base models and utilities for harness adapters."""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from handoff_mem.media_diet import BASE64_OVERHEAD, MIB
from handoff_mem.models import SessionMetrics

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".heic", ".avif"}
VIDEO_EXTENSIONS = {".mp4", ".webm", ".mov", ".mkv", ".avi"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".ogg", ".opus", ".flac", ".aac"}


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
            compact_count=compact_count,
            freeze=freeze,
            idle_sec=round(max(0.0, self.idle_sec), 1),
            cache_ttl_sec=cache_ttl_sec,
            telemetry_confidence="estimated",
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

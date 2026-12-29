"""Multimodal diet tools: contact-sheet packer (optional Pillow) and W5 4-modality simulator."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

BASE64_OVERHEAD = 4.0 / 3.0
MIB = 1024.0 * 1024.0
MAX_SINGLE_IMAGE_PIXELS = 40_000_000  # 40 MP anti-decompression-bomb guard
MAX_TOTAL_INPUT_PIXELS = 160_000_000  # 160 MP cumulative input guard
MAX_CANVAS_PIXELS = 25_000_000  # 25 MP output canvas guard


class MissingOptionalDependencyError(ImportError):
    """Raised when an optional dependency such as Pillow is missing."""


@dataclass
class ContactSheetResult:
    """Compression & W5 replay-savings telemetry for a packed contact sheet."""

    output_path: str
    image_count: int
    cols: int
    rows: int
    width: int
    height: int
    original_bytes: int
    output_bytes: int
    compression_ratio: float
    saved_bytes_per_turn: int
    w5_25step_saved_bytes: int
    w5_25step_saved_mib: float
    labels: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class W5Simulation:
    """Four-modality Token vs Wire-Payload (W5) simulation report."""

    estimated_tokens: int
    token_pct: float
    single_turn_raw_mib: float
    single_turn_wire_mib: float
    effective_requests: float
    total_wire_mib: float
    total_wire_gib: float
    avoidable_w5_mib: float
    modality_breakdown: Dict[str, Dict[str, float]] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _import_pillow() -> Tuple[Any, Any, Any]:
    try:
        from PIL import Image, ImageDraw, ImageFont  # type: ignore[import-not-found]
    except ImportError as exc:
        raise MissingOptionalDependencyError(
            "Pillow is required for 'handoff-mem slim' image contact-sheet packing, "
            "while the core engine remains zero-dependency. "
            "Install it with: pip install Pillow"
        ) from exc
    return Image, ImageDraw, ImageFont


def pack_contact_sheet(
    images: Sequence[Union[str, Path]],
    output: Union[str, Path],
    *,
    cols: int = 2,
    max_width: int = 1440,
    quality: int = 80,
    cell_pad: int = 10,
    label_prefix: str = "#",
    show_filenames: bool = False,
    replay_steps: int = 25,
) -> ContactSheetResult:
    """Pack multiple high-res screenshots/frames into one numbered JPG/WebP contact sheet.

    By default, badges draw only anonymous index numbers (#01, #02, ...) so sensitive
    local filenames are never leaked into vision uploads. Pass show_filenames=True to include names.
    """
    Image, ImageDraw, ImageFont = _import_pillow()

    if not images:
        raise ValueError("At least one input image path is required")
    cols = max(1, int(cols))
    max_width = max(160, int(max_width))
    quality = max(10, min(95, int(quality)))

    paths = [Path(p) for p in images]
    for p in paths:
        if not p.exists():
            raise FileNotFoundError(f"Input image not found: {p}")
        if not p.is_file():
            raise ValueError(f"Input path is not a regular image file: {p}")

    original_bytes = sum(p.stat().st_size for p in paths)
    rows = int(math.ceil(len(paths) / float(cols)))
    cell_w = max(64, (max_width - cell_pad * (cols + 1)) // cols)

    loaded: List[Tuple[str, Any]] = []
    max_cell_h = 64
    total_input_pixels = 0
    resampling = getattr(Image, "Resampling", Image).LANCZOS

    prev_max_pixels = getattr(Image, "MAX_IMAGE_PIXELS", None)
    Image.MAX_IMAGE_PIXELS = MAX_SINGLE_IMAGE_PIXELS
    try:
        for idx, p in enumerate(paths, start=1):
            try:
                with Image.open(p) as raw_im:
                    w, h = raw_im.size
                    pixels = int(w) * int(h)
                    if pixels > MAX_SINGLE_IMAGE_PIXELS:
                        raise ValueError(
                            f"Image '{p.name}' ({w}x{h}={pixels:,} px) exceeds single-image safety cap "
                            f"({MAX_SINGLE_IMAGE_PIXELS:,} px)."
                        )
                    total_input_pixels += pixels
                    if total_input_pixels > MAX_TOTAL_INPUT_PIXELS:
                        raise ValueError(
                            f"Cumulative input pixels ({total_input_pixels:,} px) exceed safety cap "
                            f"({MAX_TOTAL_INPUT_PIXELS:,} px)."
                        )
                    if raw_im.mode in ("RGBA", "LA") or (
                        raw_im.mode == "P" and "transparency" in raw_im.info
                    ):
                        rgba = raw_im.convert("RGBA")
                        bg = Image.new("RGBA", rgba.size, (24, 26, 32, 255))
                        im = Image.alpha_composite(bg, rgba).convert("RGB")
                    else:
                        im = raw_im.convert("RGB")
            except ValueError:
                raise
            except Exception as exc:
                raise ValueError(f"Invalid or unreadable image file '{p}': {exc}") from exc

            scale = min(1.0, float(cell_w) / float(max(1, w)))
            nw = max(1, int(round(w * scale)))
            nh = max(1, int(round(h * scale)))
            if nw != w or nh != h:
                im = im.resize((nw, nh), resampling)
            max_cell_h = max(max_cell_h, nh)
            label = f"{label_prefix}{idx:02d} {p.name}" if show_filenames else f"{label_prefix}{idx:02d}"
            loaded.append((label, im))
    finally:
        Image.MAX_IMAGE_PIXELS = prev_max_pixels

    canvas_w = cell_pad * (cols + 1) + cols * cell_w
    canvas_h = cell_pad * (rows + 1) + rows * max_cell_h
    if canvas_w * canvas_h > MAX_CANVAS_PIXELS:
        raise ValueError(
            f"Output contact sheet ({canvas_w}x{canvas_h}={canvas_w * canvas_h:,} px) "
            f"exceeds canvas pixel cap ({MAX_CANVAS_PIXELS:,} px); reduce image count or max_width."
        )

    canvas = Image.new("RGB", (canvas_w, canvas_h), (18, 20, 26))
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default()

    labels: List[str] = []
    for idx, (label, im) in enumerate(loaded):
        r = idx // cols
        c = idx % cols
        x0 = cell_pad + c * (cell_w + cell_pad)
        y0 = cell_pad + r * (max_cell_h + cell_pad)
        # Center image inside cell
        ox = x0 + (cell_w - im.width) // 2
        oy = y0 + (max_cell_h - im.height) // 2
        canvas.paste(im, (ox, oy))

        # Crisp corner badge (anonymous #01 by default; includes filename only if show_filenames=True)
        short_label = label[:36]
        labels.append(short_label)
        badge_w = min(cell_w - 8, max(36, len(short_label) * 7 + 12))
        badge_h = 20
        draw.rectangle([x0 + 4, y0 + 4, x0 + 4 + badge_w, y0 + 4 + badge_h], fill=(12, 14, 18))
        draw.rectangle([x0 + 4, y0 + 4, x0 + 4 + badge_w, y0 + 4 + badge_h], outline=(245, 196, 81), width=1)
        draw.text((x0 + 9, y0 + 8), short_label, fill=(255, 255, 255), font=font)

    out_path = Path(output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    suffix = out_path.suffix.lower()
    if suffix == ".webp":
        canvas.save(str(out_path), format="WEBP", quality=quality, method=4)
    elif suffix in (".jpg", ".jpeg"):
        canvas.save(str(out_path), format="JPEG", quality=quality, optimize=True)
    else:
        canvas.save(str(out_path), format="WEBP", quality=quality, method=4)

    output_bytes = out_path.stat().st_size
    ratio = (float(output_bytes) / float(original_bytes)) if original_bytes > 0 else 1.0
    saved_per_turn = max(0, original_bytes - output_bytes)
    # 25-step inline replay savings including Base64 4/3 wire expansion
    w5_saved_bytes = int(round(saved_per_turn * BASE64_OVERHEAD * max(1, int(replay_steps))))
    w5_saved_mib = round(w5_saved_bytes / MIB, 3)

    return ContactSheetResult(
        output_path=str(out_path),
        image_count=len(loaded),
        cols=cols,
        rows=rows,
        width=canvas_w,
        height=canvas_h,
        original_bytes=original_bytes,
        output_bytes=output_bytes,
        compression_ratio=round(ratio, 4),
        saved_bytes_per_turn=saved_per_turn,
        w5_25step_saved_bytes=w5_saved_bytes,
        w5_25step_saved_mib=w5_saved_mib,
        labels=labels,
    )


def simulate_w5(
    *,
    text_tokens: int = 4_000,
    images: int = 0,
    image_mib: float = 2.0,
    videos: int = 0,
    video_sec: float = 0.0,
    video_mib: float = 15.0,
    audios: int = 0,
    audio_sec: float = 0.0,
    audio_mib: float = 4.0,
    steps: int = 5,
    branches: int = 1,
    retries: float = 0.1,
    context_limit: int = 200_000,
    base64_inline: bool = True,
    file_ref_enabled: bool = False,
    post_trim_media_mib: Optional[float] = None,
) -> W5Simulation:
    """Simulate Token share vs Wire-Payload (W5) bytes across text/image/video/audio.

    Accounts for Base64 4/3 inline expansion, replay steps, subagent branches, and retries.
    """
    steps = max(1, int(steps))
    branches = max(1, int(branches))
    retry_mult = 1.0 + max(0.0, float(retries))
    eff_requests = float(steps * branches) * retry_mult

    # Approximate token consumption by modality (standard multimodal API order-of-magnitude)
    img_tokens = max(0, int(images)) * 1_600
    vid_tokens = int(round(max(0.0, float(video_sec)) * 260.0)) if video_sec > 0 else max(0, int(videos)) * 6_000
    aud_tokens = int(round(max(0.0, float(audio_sec)) * 32.0)) if audio_sec > 0 else max(0, int(audios)) * 1_920
    txt_tokens = max(0, int(text_tokens))
    total_tokens = txt_tokens + img_tokens + vid_tokens + aud_tokens
    token_pct = (float(total_tokens) / float(max(1, context_limit))) * 100.0

    # Raw payload sizes in MiB
    txt_raw_mib = (float(txt_tokens) * 4.0) / MIB  # ~4 bytes/token UTF-8 JSON overhead
    img_raw_mib = max(0, int(images)) * max(0.0, float(image_mib))
    vid_raw_mib = max(0, int(videos)) * max(0.0, float(video_mib))
    aud_raw_mib = max(0, int(audios)) * max(0.0, float(audio_mib))
    media_raw_mib = img_raw_mib + vid_raw_mib + aud_raw_mib
    single_raw_mib = txt_raw_mib + media_raw_mib

    enc = BASE64_OVERHEAD if base64_inline else 1.0
    img_wire_once = img_raw_mib * enc
    vid_wire_once = vid_raw_mib * enc
    aud_wire_once = aud_raw_mib * enc
    media_wire_once = img_wire_once + vid_wire_once + aud_wire_once
    single_wire_mib = txt_raw_mib + media_wire_once

    if file_ref_enabled:
        # Media uploaded once; subsequent requests send tiny reference pointers (~256B each)
        ref_overhead_mib = ((images + videos + audios) * 256.0) / MIB
        total_wire_mib = (
            txt_raw_mib * eff_requests
            + media_wire_once
            + ref_overhead_mib * max(0.0, eff_requests - 1.0)
        )
        avoidable_w5_mib = max(0.0, ref_overhead_mib * max(0.0, eff_requests - 1.0))
    else:
        total_wire_mib = single_wire_mib * eff_requests
        if post_trim_media_mib is not None:
            trimmed_wire_once = max(0.0, float(post_trim_media_mib)) * enc
            saved_once = max(0.0, media_wire_once - trimmed_wire_once)
        else:
            # Default handoff/slim saves repeating existing inline media across future requests
            saved_once = media_wire_once
        avoidable_w5_mib = saved_once * eff_requests

    denom_tok = float(max(1, total_tokens))
    denom_wire = float(max(1e-9, single_wire_mib))

    breakdown = {
        "text": {
            "tokens": float(txt_tokens),
            "token_share_pct": round((txt_tokens / denom_tok) * 100.0, 2),
            "wire_mib_per_turn": round(txt_raw_mib, 4),
            "wire_share_pct": round((txt_raw_mib / denom_wire) * 100.0, 2),
        },
        "image": {
            "tokens": float(img_tokens),
            "token_share_pct": round((img_tokens / denom_tok) * 100.0, 2),
            "wire_mib_per_turn": round(img_wire_once, 4),
            "wire_share_pct": round((img_wire_once / denom_wire) * 100.0, 2),
        },
        "video": {
            "tokens": float(vid_tokens),
            "token_share_pct": round((vid_tokens / denom_tok) * 100.0, 2),
            "wire_mib_per_turn": round(vid_wire_once, 4),
            "wire_share_pct": round((vid_wire_once / denom_wire) * 100.0, 2),
        },
        "audio": {
            "tokens": float(aud_tokens),
            "token_share_pct": round((aud_tokens / denom_tok) * 100.0, 2),
            "wire_mib_per_turn": round(aud_wire_once, 4),
            "wire_share_pct": round((aud_wire_once / denom_wire) * 100.0, 2),
        },
    }

    return W5Simulation(
        estimated_tokens=total_tokens,
        token_pct=round(token_pct, 2),
        single_turn_raw_mib=round(single_raw_mib, 4),
        single_turn_wire_mib=round(single_wire_mib, 4),
        effective_requests=round(eff_requests, 2),
        total_wire_mib=round(total_wire_mib, 3),
        total_wire_gib=round(total_wire_mib / 1024.0, 4),
        avoidable_w5_mib=round(avoidable_w5_mib, 3),
        modality_breakdown=breakdown,
    )

"""Tests for multimodal contact-sheet packing (optional Pillow) and W5 4-modality simulator."""

from __future__ import annotations

import builtins
import random
from pathlib import Path

import pytest

from handoff_mem.media_diet import (
    MissingOptionalDependencyError,
    pack_contact_sheet,
    simulate_w5,
)

try:
    from PIL import Image  # type: ignore[import-not-found]

    HAS_PILLOW = True
except ImportError:
    HAS_PILLOW = False


def test_simulate_w5_four_modalities_inline_vs_file_ref() -> None:
    """Verify Base64 4/3 wire expansion, steps/branches/retries, and file_ref savings."""
    inline = simulate_w5(
        text_tokens=6_000,
        images=8,
        image_mib=6.0,
        videos=1,
        video_sec=30.0,
        video_mib=20.0,
        audios=1,
        audio_sec=60.0,
        audio_mib=4.0,
        steps=10,
        branches=2,
        retries=0.0,
        base64_inline=True,
        file_ref_enabled=False,
    )
    assert inline.effective_requests == pytest.approx(20.0)
    # 8*6 + 20 + 4 = 72 MiB raw media -> 96 MiB Base64 per turn -> ~1920 MiB over 20 requests
    assert inline.single_turn_wire_mib > 95.0
    assert inline.total_wire_mib > 1900.0
    assert inline.avoidable_w5_mib > 1900.0
    assert inline.modality_breakdown["image"]["wire_share_pct"] > inline.modality_breakdown["text"]["wire_share_pct"]

    ref = simulate_w5(
        text_tokens=6_000,
        images=8,
        image_mib=6.0,
        steps=10,
        branches=2,
        retries=0.0,
        file_ref_enabled=True,
    )
    assert ref.total_wire_mib < inline.total_wire_mib * 0.1
    assert ref.avoidable_w5_mib < 1.0


@pytest.mark.skipif(not HAS_PILLOW, reason="Pillow not installed in this Python interpreter")
def test_scenario_8_pillow_contact_sheet_real_packing(tmp_path: Path) -> None:
    """Scenario 8 (Pillow): Pack 4 high-res PNGs into WebP & JPG contact sheets and verify W5 25-step savings."""
    rng = random.Random(42)
    img_paths = []
    for idx in range(4):
        p = tmp_path / f"shot_{idx + 1}.png"
        # Create realistic noisy/textured 1200x800 PNG (~1-2MB each) so compression ratio is real
        im = Image.new("RGB", (1200, 800))
        pixels = [
            ((x * 3 + idx * 40) % 256, (y * 5 + rng.randint(0, 35)) % 256, (x + y) % 256)
            for y in range(800)
            for x in range(1200)
        ]
        im.putdata(pixels)
        im.save(str(p), format="PNG")
        img_paths.append(p)

    webp_out = tmp_path / "sheet.webp"
    res = pack_contact_sheet(img_paths, webp_out, cols=2, max_width=1440, quality=80)
    assert webp_out.exists()
    assert res.image_count == 4
    assert res.cols == 2
    assert res.rows == 2
    assert res.width <= 1440
    assert res.output_bytes < res.original_bytes
    assert res.w5_25step_saved_bytes > 0
    assert res.w5_25step_saved_mib > 0
    # Default badges are anonymous (#01, #02) to avoid leaking filenames
    assert res.labels == ["#01", "#02", "#03", "#04"]

    # Explicit show_filenames=True includes source filenames
    jpg_out = tmp_path / "sheet.jpg"
    res_jpg = pack_contact_sheet(
        img_paths, jpg_out, cols=2, max_width=1024, quality=75, show_filenames=True
    )
    assert jpg_out.exists()
    assert res_jpg.width <= 1024
    assert res_jpg.output_bytes < res_jpg.original_bytes
    assert res_jpg.labels[0] == "#01 shot_1.png"

    # Non-image file raises clean ValueError (not raw PIL traceback)
    bad_file = tmp_path / "not_an_image.txt"
    bad_file.write_text("hello world", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid or unreadable image"):
        pack_contact_sheet([bad_file], tmp_path / "bad.webp")


def test_missing_pillow_raises_friendly_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When Pillow is unavailable, pack_contact_sheet gives a clear, friendly install hint."""
    dummy = tmp_path / "a.png"
    dummy.write_bytes(b"fake")

    real_import = builtins.__import__

    def _blocked_pil(name, *args, **kwargs):
        if name == "PIL" or name.startswith("PIL."):
            raise ImportError("No module named 'PIL'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _blocked_pil)
    with pytest.raises(MissingOptionalDependencyError, match="Pillow"):
        pack_contact_sheet([dummy], tmp_path / "out.webp")

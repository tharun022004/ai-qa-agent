from __future__ import annotations

import struct
import zlib

import pytest

from src.browser.pii_redactor import (
    PNG_SIGNATURE,
    PIIRedactionBlockedError,
    PIIScreenshotRedactor,
    _decode_png,
    _make_chunk,
    _paeth_predictor,
)
from src.execution.policy_engine import SecretRedactor


def _build_filtered_png(
    width: int,
    height: int,
    color_type: int,
    pixel_rows: list[bytearray],
    *,
    split_idat: bool = True,
    metadata_chunks: tuple[tuple[bytes, bytes], ...] = (),
) -> bytes:
    """Build a valid PNG using all 5 filter types (0..4) across rows."""
    bpp = {0: 1, 2: 3, 4: 2, 6: 4}[color_type]
    stride = width * bpp
    filtered_chunks: list[bytes] = []
    for y in range(height):
        ftype = y % 5
        cur = pixel_rows[y]
        prev = pixel_rows[y - 1] if y > 0 else None
        out = bytearray(1 + stride)
        out[0] = ftype
        for i in range(stride):
            raw_val = cur[i]
            left = cur[i - bpp] if i >= bpp else 0
            up = prev[i] if prev is not None else 0
            up_left = prev[i - bpp] if (prev is not None and i >= bpp) else 0
            if ftype == 0:
                pred = 0
            elif ftype == 1:
                pred = left
            elif ftype == 2:
                pred = up
            elif ftype == 3:
                pred = (left + up) >> 1
            else:
                pred = _paeth_predictor(left, up, up_left)
            out[1 + i] = (raw_val - pred) & 0xFF
        filtered_chunks.append(bytes(out))

    compressed = zlib.compress(b"".join(filtered_chunks))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    parts = [PNG_SIGNATURE, _make_chunk(b"IHDR", ihdr)]
    for ctype, cdata in metadata_chunks:
        parts.append(_make_chunk(ctype, cdata))
    if split_idat and len(compressed) > 10:
        mid = len(compressed) // 2
        parts.append(_make_chunk(b"IDAT", compressed[:mid]))
        parts.append(_make_chunk(b"IDAT", compressed[mid:]))
    else:
        parts.append(_make_chunk(b"IDAT", compressed))
    parts.append(_make_chunk(b"IEND", b""))
    return b"".join(parts)


def _sample_rows(width: int, height: int, color_type: int) -> list[bytearray]:
    bpp = {0: 1, 2: 3, 4: 2, 6: 4}[color_type]
    rows: list[bytearray] = []
    for y in range(height):
        row = bytearray(width * bpp)
        for x in range(width):
            offset = x * bpp
            if color_type == 0:
                row[offset] = (40 + x * 7 + y * 5) & 0xFF
            elif color_type == 4:
                row[offset] = (40 + x * 7 + y * 5) & 0xFF
                row[offset + 1] = 240
            else:
                row[offset] = (30 + x * 7) & 0xFF
                row[offset + 1] = (90 + y * 5) & 0xFF
                row[offset + 2] = (170 + x + y) & 0xFF
                if bpp == 4:
                    row[offset + 3] = 250
        rows.append(row)
    return rows


@pytest.mark.parametrize("color_type", [2, 6])
def test_pii_redactor_masks_filtered_rgb_and_rgba_pngs_and_strips_metadata(color_type):
    # DPR 2.0 viewport (20x15 CSS px -> 40x30 PNG px), multi-IDAT & all 5 PNG filter types
    orig_rows = _sample_rows(40, 30, color_type)
    png_bytes = _build_filtered_png(
        40,
        30,
        color_type,
        orig_rows,
        split_idat=True,
        metadata_chunks=(
            (b"tEXt", b"Comment\x00unredacted-secret-text"),
            (b"iTXt", b"Author\x00\x00\x00\x00\x00secret"),
            (b"eXIf", b"Exif\x00\x00meta"),
        ),
    )
    redactor = PIIScreenshotRedactor(padding_css_px=0.0)
    secret_redactor = SecretRedactor(["INTERNAL-SECRET-99"])

    result = redactor.redact_png(
        png_bytes,
        {
            "viewport": {
                "width": 20,
                "height": 15,
                "dpr": 2.0,
                "scroll_x": 500,  # Guardrail #2: viewport-relative; scroll_x/y must NOT shift box
                "scroll_y": 900,
            },
            "regions": [
                {"x": 2, "y": 3, "width": 5, "height": 4, "category": "password_secret"},
            ],
            "text_candidates": [
                {"rect": {"x": 10, "y": 8, "width": 4, "height": 3}, "text": "Token: INTERNAL-SECRET-99"},
                {"rect": {"x": 15, "y": 1, "width": 3, "height": 2}, "text": "Public Heading"},
            ],
            "uninspectable_regions": [],
        },
        secret_redactor=secret_redactor,
    )

    assert result.masked_region_count == 2
    assert result.scale_x == 2.0 and result.scale_y == 2.0
    assert b"tEXt" not in result.redacted_png
    assert b"iTXt" not in result.redacted_png
    assert b"eXIf" not in result.redacted_png

    w, h, ctype, decoded_rows = _decode_png(result.redacted_png)
    assert (w, h, ctype) == (40, 30, color_type)
    bpp = 3 if color_type == 2 else 4
    black = (0, 0, 0) if bpp == 3 else (0, 0, 0, 255)

    # Box 1 scaled by dpr=2: x=[4, 14), y=[6, 14)
    for y in range(6, 14):
        for x in range(4, 14):
            assert tuple(decoded_rows[y][x * bpp:(x + 1) * bpp]) == black

    # Box 2 (SecretRedactor local match): x=[20, 28), y=[16, 22)
    for y in range(16, 22):
        for x in range(20, 28):
            assert tuple(decoded_rows[y][x * bpp:(x + 1) * bpp]) == black

    # Public Heading pixel outside mask remains intact verbatim
    assert decoded_rows[2][30 * bpp:31 * bpp] == orig_rows[2][30 * bpp:31 * bpp]


def test_pii_redactor_fails_closed_on_all_safety_and_format_violations():
    orig_rows = _sample_rows(20, 15, 2)
    valid_png = _build_filtered_png(20, 15, 2, orig_rows)
    redactor = PIIScreenshotRedactor()

    # 1. Missing region payload
    with pytest.raises(PIIRedactionBlockedError, match="missing"):
        redactor.redact_png(valid_png, None)

    # 2. Invalid DPR / viewport
    with pytest.raises(PIIRedactionBlockedError, match="devicePixelRatio"):
        redactor.redact_png(valid_png, {"viewport": {"width": 20, "height": 15, "dpr": 0}, "regions": []})

    # 3. Dimension mismatch vs viewport * dpr
    with pytest.raises(PIIRedactionBlockedError, match="do not match viewport"):
        redactor.redact_png(valid_png, {"viewport": {"width": 100, "height": 80, "dpr": 1.0}, "regions": []})

    # 4. Uninspectable regions (cross-origin iframe, closed shadow host, overlay)
    with pytest.raises(PIIRedactionBlockedError, match="Uninspectable"):
        redactor.redact_png(
            valid_png,
            {
                "viewport": {"width": 20, "height": 15, "dpr": 1.0},
                "regions": [],
                "uninspectable_regions": [{"kind": "cross_origin_iframe", "rect": {"x": 0, "y": 0, "width": 5, "height": 5}}],
            },
        )
    with pytest.raises(PIIRedactionBlockedError, match="Uninspectable"):
        redactor.redact_png(
            valid_png,
            {"viewport": {"width": 20, "height": 15, "dpr": 1.0}, "regions": []},
            extra_uninspectable=[{"kind": "closed_shadow_host", "tag": "secret-card"}],
        )

    # 5. Non-PNG / corrupted CRC / Adam7 interlaced / indexed PLTE color_type=3
    with pytest.raises(PIIRedactionBlockedError, match="valid PNG"):
        redactor.redact_png(b"not-a-png", {"viewport": {"width": 20, "height": 15, "dpr": 1.0}})

    bad_crc = valid_png[:-8] + b"\xff\xff\xff\xff" + valid_png[-4:]
    with pytest.raises(PIIRedactionBlockedError, match="CRC"):
        redactor.redact_png(bad_crc, {"viewport": {"width": 20, "height": 15, "dpr": 1.0}})

    interlaced_png = (
        PNG_SIGNATURE
        + _make_chunk(b"IHDR", struct.pack(">IIBBBBB", 20, 15, 8, 2, 0, 0, 1))
        + _make_chunk(b"IDAT", zlib.compress(b"\x00"))
        + _make_chunk(b"IEND", b"")
    )
    with pytest.raises(PIIRedactionBlockedError, match="interlaced"):
        redactor.redact_png(interlaced_png, {"viewport": {"width": 20, "height": 15, "dpr": 1.0}})

    indexed_png = (
        PNG_SIGNATURE
        + _make_chunk(b"IHDR", struct.pack(">IIBBBBB", 20, 15, 8, 3, 0, 0, 0))
        + _make_chunk(b"IDAT", zlib.compress(b"\x00"))
        + _make_chunk(b"IEND", b"")
    )
    with pytest.raises(PIIRedactionBlockedError, match="Unsupported PNG format"):
        redactor.redact_png(indexed_png, {"viewport": {"width": 20, "height": 15, "dpr": 1.0}})


@pytest.mark.parametrize("color_type", [0, 4])
def test_pii_redactor_masks_grayscale_ztxt_and_clamps_padding(color_type):
    orig_rows = _sample_rows(20, 16, color_type)
    png_bytes = _build_filtered_png(
        20,
        16,
        color_type,
        orig_rows,
        metadata_chunks=((b"zTXt", b"Comment\x00\x00" + zlib.compress(b"secret-ztxt")),),
    )
    redactor = PIIScreenshotRedactor(padding_css_px=1.0)
    result = redactor.redact_png(
        png_bytes,
        {
            "viewport": {"width": 10, "height": 8, "dpr": 2.0},
            "regions": [{"x": 0.0, "y": 0.0, "width": 2.0, "height": 2.0, "category": "pii"}],
            "uninspectable_regions": [],
        },
    )

    assert b"zTXt" not in result.redacted_png
    w, h, ctype, decoded = _decode_png(result.redacted_png)
    assert (w, h, ctype) == (20, 16, color_type)
    bpp = 1 if color_type == 0 else 2
    black = (0,) if bpp == 1 else (0, 255)
    # Region [0, 2) expanded by padding 1.0 -> clamped [0, 3) CSS px -> [0, 6) PNG px
    for y in range(6):
        for x in range(6):
            assert tuple(decoded[y][x * bpp:(x + 1) * bpp]) == black
    assert decoded[10][12 * bpp:13 * bpp] == orig_rows[10][12 * bpp:13 * bpp]


def test_pii_redactor_supports_1x_css_fallback_and_blocks_overlay_filter_and_bad_candidates():
    orig_rows = _sample_rows(20, 15, 2)
    valid_png = _build_filtered_png(20, 15, 2, orig_rows)
    redactor = PIIScreenshotRedactor(padding_css_px=0.0)

    # 1.0x CSS-pixel capture fallback when DPR=2.0
    fallback_res = redactor.redact_png(
        valid_png,
        {
            "viewport": {"width": 20, "height": 15, "dpr": 2.0},
            "regions": [{"x": 2, "y": 3, "width": 4, "height": 3, "category": "pii"}],
            "uninspectable_regions": [],
        },
    )
    assert fallback_res.scale_x == 1.0 and fallback_res.scale_y == 1.0
    _, _, _, decoded_1x = _decode_png(fallback_res.redacted_png)
    assert tuple(decoded_1x[4][3 * 3:4 * 3]) == (0, 0, 0)

    # Opaque overlay in uninspectable_regions fails closed
    with pytest.raises(PIIRedactionBlockedError, match="Uninspectable"):
        redactor.redact_png(
            valid_png,
            {
                "viewport": {"width": 20, "height": 15, "dpr": 1.0},
                "regions": [],
                "uninspectable_regions": [
                    {"kind": "opaque_overlay", "reason": "opaque_overlay", "rect": {"x": 0, "y": 0, "width": 10, "height": 10}}
                ],
            },
        )

    # Unknown PNG scanline filter type > 4 fails closed
    bad_filter_scanlines = b"".join([b"\x05" + (b"\x00" * (20 * 3)) for _ in range(15)])
    bad_filter_png = (
        PNG_SIGNATURE
        + _make_chunk(b"IHDR", struct.pack(">IIBBBBB", 20, 15, 8, 2, 0, 0, 0))
        + _make_chunk(b"IDAT", zlib.compress(bad_filter_scanlines))
        + _make_chunk(b"IEND", b"")
    )
    with pytest.raises(PIIRedactionBlockedError, match="scanline filter type"):
        redactor.redact_png(bad_filter_png, {"viewport": {"width": 20, "height": 15, "dpr": 1.0}})

    # Malformed / non-numeric / non-finite text_candidates fail closed
    secret_redactor = SecretRedactor(["SECRET_KEY_1"])
    for bad_candidates in (
        ["not-a-mapping"],
        [{"text": "SECRET_KEY_1", "rect": None}],
        [{"text": "SECRET_KEY_1", "rect": {"x": "bad", "y": 0, "width": 5, "height": 5}}],
        [{"text": "SECRET_KEY_1", "rect": {"x": float("nan"), "y": 0, "width": 5, "height": 5}}],
    ):
        with pytest.raises(PIIRedactionBlockedError):
            redactor.redact_png(
                valid_png,
                {
                    "viewport": {"width": 20, "height": 15, "dpr": 1.0},
                    "regions": [],
                    "text_candidates": bad_candidates,
                },
                secret_redactor=secret_redactor,
            )

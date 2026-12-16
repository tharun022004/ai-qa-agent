from __future__ import annotations

import math
import struct
import zlib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from src.execution.policy_engine import SecretRedactor

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_COLOR_TYPE_BPP = {
    0: 1,  # Grayscale
    2: 3,  # RGB
    4: 2,  # Grayscale + Alpha
    6: 4,  # RGBA
}
_MASK_PIXEL = {
    0: b"\x00",
    2: b"\x00\x00\x00",
    4: b"\x00\xff",
    6: b"\x00\x00\x00\xff",
}


class PIIRedactionBlockedError(RuntimeError):
    """Raised whenever local PII screenshot redaction must fail closed."""


@dataclass(frozen=True)
class PIIRedactionResult:
    redacted_png: bytes
    image_width: int
    image_height: int
    masked_region_count: int
    scale_x: float
    scale_y: float


def _paeth_predictor(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _make_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _decode_png(png_bytes: bytes) -> tuple[int, int, int, list[bytearray]]:
    if not isinstance(png_bytes, (bytes, bytearray)) or not png_bytes.startswith(PNG_SIGNATURE):
        raise PIIRedactionBlockedError("Screenshot buffer is not a valid PNG image")

    offset = len(PNG_SIGNATURE)
    total_len = len(png_bytes)
    width = height = bit_depth = color_type = -1
    ihdr_seen = False
    iend_seen = False
    idat_chunks: list[bytes] = []

    while offset < total_len:
        if offset + 8 > total_len:
            raise PIIRedactionBlockedError("Truncated PNG chunk header")
        length, chunk_type = struct.unpack(">I4s", png_bytes[offset:offset + 8])
        offset += 8
        if offset + length + 4 > total_len:
            raise PIIRedactionBlockedError("Truncated PNG chunk payload")
        chunk_data = png_bytes[offset:offset + length]
        offset += length
        (expected_crc,) = struct.unpack(">I", png_bytes[offset:offset + 4])
        offset += 4

        actual_crc = zlib.crc32(chunk_type + chunk_data) & 0xFFFFFFFF
        if actual_crc != expected_crc:
            raise PIIRedactionBlockedError(
                f"PNG chunk {chunk_type.decode('ascii', errors='replace')} failed CRC check"
            )

        if chunk_type == b"IHDR":
            if ihdr_seen or length != 13:
                raise PIIRedactionBlockedError("Malformed or duplicate PNG IHDR chunk")
            width, height, bit_depth, color_type, compression, filter_method, interlace = struct.unpack(
                ">IIBBBBB",
                chunk_data,
            )
            if width <= 0 or height <= 0:
                raise PIIRedactionBlockedError("Invalid PNG image dimensions")
            if bit_depth != 8 or color_type not in _COLOR_TYPE_BPP:
                raise PIIRedactionBlockedError(
                    f"Unsupported PNG format (bit_depth={bit_depth}, color_type={color_type})"
                )
            if compression != 0 or filter_method != 0 or interlace != 0:
                raise PIIRedactionBlockedError("Unsupported interlaced or non-standard PNG encoding")
            ihdr_seen = True
        elif chunk_type == b"IDAT":
            if not ihdr_seen:
                raise PIIRedactionBlockedError("PNG IDAT encountered before IHDR")
            idat_chunks.append(chunk_data)
        elif chunk_type == b"IEND":
            iend_seen = True
            break

    if not ihdr_seen or not iend_seen or not idat_chunks:
        raise PIIRedactionBlockedError("Incomplete PNG structure missing IHDR, IDAT, or IEND")

    try:
        raw_scanlines = zlib.decompress(b"".join(idat_chunks))
    except zlib.error as exc:
        raise PIIRedactionBlockedError(f"Failed to decompress PNG image data: {exc}") from exc

    bpp = _COLOR_TYPE_BPP[color_type]
    stride = width * bpp
    expected_len = height * (1 + stride)
    if len(raw_scanlines) != expected_len:
        raise PIIRedactionBlockedError("PNG scanline length does not match image dimensions")

    rows: list[bytearray] = []
    prev_row: bytearray | None = None
    for row_idx in range(height):
        start = row_idx * (1 + stride)
        filter_type = raw_scanlines[start]
        raw_row = raw_scanlines[start + 1:start + 1 + stride]
        recon = bytearray(stride)
        if filter_type == 0:
            recon[:] = raw_row
        elif filter_type == 1:
            for i in range(stride):
                left = recon[i - bpp] if i >= bpp else 0
                recon[i] = (raw_row[i] + left) & 0xFF
        elif filter_type == 2:
            for i in range(stride):
                up = prev_row[i] if prev_row is not None else 0
                recon[i] = (raw_row[i] + up) & 0xFF
        elif filter_type == 3:
            for i in range(stride):
                left = recon[i - bpp] if i >= bpp else 0
                up = prev_row[i] if prev_row is not None else 0
                recon[i] = (raw_row[i] + ((left + up) >> 1)) & 0xFF
        elif filter_type == 4:
            for i in range(stride):
                left = recon[i - bpp] if i >= bpp else 0
                up = prev_row[i] if prev_row is not None else 0
                up_left = prev_row[i - bpp] if (prev_row is not None and i >= bpp) else 0
                recon[i] = (raw_row[i] + _paeth_predictor(left, up, up_left)) & 0xFF
        else:
            raise PIIRedactionBlockedError(f"Unsupported PNG scanline filter type: {filter_type}")
        rows.append(recon)
        prev_row = recon

    return width, height, color_type, rows


def _encode_png(width: int, height: int, color_type: int, rows: list[bytearray]) -> bytes:
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    raw = b"".join(b"\x00" + bytes(row) for row in rows)
    compressed = zlib.compress(raw, level=6)
    return (
        PNG_SIGNATURE
        + _make_chunk(b"IHDR", ihdr_data)
        + _make_chunk(b"IDAT", compressed)
        + _make_chunk(b"IEND", b"")
    )


class PIIScreenshotRedactor:
    """Pure-Python local fail-closed PNG PII screenshot redactor."""

    def __init__(self, padding_css_px: float = 2.0) -> None:
        self.padding_css_px = max(0.0, float(padding_css_px))

    @staticmethod
    def _resolve_scale(
        img_width: int,
        img_height: int,
        viewport: Mapping[str, Any] | None,
    ) -> tuple[float, float]:
        if not isinstance(viewport, Mapping):
            raise PIIRedactionBlockedError("Missing viewport metadata for coordinate verification")
        try:
            vw = float(viewport.get("width") or 0)
            vh = float(viewport.get("height") or 0)
            dpr = float(viewport.get("dpr") or 0)
        except (TypeError, ValueError) as exc:
            raise PIIRedactionBlockedError("Invalid viewport or DPR numbers") from exc

        if not (math.isfinite(vw) and math.isfinite(vh) and math.isfinite(dpr)) or vw <= 0 or vh <= 0 or dpr <= 0:
            raise PIIRedactionBlockedError("Invalid viewport dimensions or devicePixelRatio")

        def matches_scale(scale: float) -> bool:
            exp_w = vw * scale
            exp_h = vh * scale
            tol_w = max(2.0, exp_w * 0.01)
            tol_h = max(2.0, exp_h * 0.01)
            return abs(img_width - exp_w) <= tol_w and abs(img_height - exp_h) <= tol_h

        if matches_scale(dpr):
            return dpr, dpr
        if matches_scale(1.0):
            return 1.0, 1.0
        raise PIIRedactionBlockedError(
            f"Screenshot dimensions ({img_width}x{img_height}) do not match "
            f"viewport ({vw}x{vh}, dpr={dpr})"
        )

    @staticmethod
    def _matching_secret_rects(
        text_candidates: Iterable[Mapping[str, Any]],
        redactor: SecretRedactor | None,
    ) -> list[dict[str, float]]:
        if redactor is None:
            return []
        secrets = [
            secret
            for secret in getattr(redactor, "_secrets", ())
            if isinstance(secret, str) and secret
        ]
        if not secrets:
            return []
        matched: list[dict[str, float]] = []
        for cand in text_candidates:
            if not isinstance(cand, Mapping):
                raise PIIRedactionBlockedError("Malformed text candidate entry in region payload")
            text = str(cand.get("text") or "")
            if not text:
                continue
            if any(secret in text for secret in secrets):
                rect = cand.get("rect")
                if not isinstance(rect, Mapping):
                    raise PIIRedactionBlockedError("Missing bounding box for matched secret candidate")
                try:
                    rx = float(rect["x"])
                    ry = float(rect["y"])
                    rw = float(rect["width"])
                    rh = float(rect["height"])
                except (KeyError, TypeError, ValueError) as exc:
                    raise PIIRedactionBlockedError(
                        "Invalid bounding box coordinates for matched secret candidate"
                    ) from exc
                if not (math.isfinite(rx) and math.isfinite(ry) and math.isfinite(rw) and math.isfinite(rh)):
                    raise PIIRedactionBlockedError(
                        "Non-finite bounding box coordinates for matched secret candidate"
                    )
                matched.append({
                    "x": rx,
                    "y": ry,
                    "width": rw,
                    "height": rh,
                })
        return matched

    def redact_png(
        self,
        png_bytes: bytes,
        region_payload: Mapping[str, Any] | None,
        *,
        secret_redactor: SecretRedactor | None = None,
        extra_uninspectable: Iterable[Mapping[str, Any]] | None = None,
    ) -> PIIRedactionResult:
        if not isinstance(region_payload, Mapping):
            raise PIIRedactionBlockedError("Sensitive DOM region extraction payload is missing")

        uninspectable = list(region_payload.get("uninspectable_regions") or [])
        if extra_uninspectable:
            uninspectable.extend(extra_uninspectable)
        if uninspectable:
            raise PIIRedactionBlockedError(
                "Uninspectable browser surface present (closed shadow host, "
                "cross-origin iframe, or overlay); failing closed"
            )

        width, height, color_type, rows = _decode_png(png_bytes)
        viewport = region_payload.get("viewport")
        scale_x, scale_y = self._resolve_scale(width, height, viewport)
        vw = float(viewport["width"])
        vh = float(viewport["height"])

        raw_regions = list(region_payload.get("regions") or [])
        raw_regions.extend(
            self._matching_secret_rects(
                region_payload.get("text_candidates") or [],
                secret_redactor,
            )
        )

        bpp = _COLOR_TYPE_BPP[color_type]
        mask_pixel = _MASK_PIXEL[color_type]
        masked_count = 0

        for region in raw_regions:
            if not isinstance(region, Mapping):
                raise PIIRedactionBlockedError("Malformed sensitive bounding box")
            try:
                rx = float(region["x"])
                ry = float(region["y"])
                rw = float(region["width"])
                rh = float(region["height"])
            except (KeyError, TypeError, ValueError) as exc:
                raise PIIRedactionBlockedError("Invalid sensitive bounding box coordinates") from exc
            if not (math.isfinite(rx) and math.isfinite(ry) and math.isfinite(rw) and math.isfinite(rh)):
                raise PIIRedactionBlockedError("Non-finite sensitive bounding box coordinates")
            if rw <= 0 or rh <= 0:
                continue

            # Guardrail #2: viewport-relative clamp (no scroll offset addition) + DPR scale
            css_x1 = max(0.0, min(vw, rx - self.padding_css_px))
            css_y1 = max(0.0, min(vh, ry - self.padding_css_px))
            css_x2 = max(0.0, min(vw, rx + rw + self.padding_css_px))
            css_y2 = max(0.0, min(vh, ry + rh + self.padding_css_px))

            px1 = max(0, min(width, int(math.floor(css_x1 * scale_x))))
            py1 = max(0, min(height, int(math.floor(css_y1 * scale_y))))
            px2 = max(0, min(width, int(math.ceil(css_x2 * scale_x))))
            py2 = max(0, min(height, int(math.ceil(css_y2 * scale_y))))

            if px2 <= px1 or py2 <= py1:
                continue
            span_bytes = mask_pixel * (px2 - px1)
            byte_start = px1 * bpp
            byte_end = px2 * bpp
            for y in range(py1, py2):
                rows[y][byte_start:byte_end] = span_bytes
            masked_count += 1

        redacted_png = _encode_png(width, height, color_type, rows)
        return PIIRedactionResult(
            redacted_png=redacted_png,
            image_width=width,
            image_height=height,
            masked_region_count=masked_count,
            scale_x=scale_x,
            scale_y=scale_y,
        )

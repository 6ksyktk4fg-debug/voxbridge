"""Génère les icônes PWA PNG (192/512) au build, en Python pur (zlib), sans binaire versionné."""

from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path

BG = (14, 17, 22)
ACCENT = (43, 182, 115)


def _inside(x: float, y: float) -> tuple[int, int, int]:
    """Coordonnées normalisées 0..1 -> couleur (micro stylisé sur pastille verte)."""
    dx, dy = x - 0.5, y - 0.5
    if dx * dx + dy * dy > 0.344**2:
        return BG
    # corps du micro : rectangle arrondi
    if 0.422 <= x <= 0.578 and 0.266 <= y <= 0.594:
        cy = min(max(y, 0.344), 0.516)
        if (x - 0.5) ** 2 + (y - cy) ** 2 <= 0.078**2:
            return BG
    # arc en U
    ry = y - 0.484
    dist = (dx * dx + ry * ry) ** 0.5
    if y >= 0.484 and abs(dist - 0.156) <= 0.022:
        return BG
    # pied
    if 0.479 <= x <= 0.521 and 0.636 <= y <= 0.734:
        return BG
    return ACCENT


def png(size: int) -> bytes:
    rows = bytearray()
    for j in range(size):
        rows.append(0)
        y = (j + 0.5) / size
        for i in range(size):
            rows.extend(_inside((i + 0.5) / size, y))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(bytes(rows), 9))
        + chunk(b"IEND", b"")
    )


def main(out_dir: str) -> None:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for size in (192, 512):
        (out / f"icon-{size}.png").write_bytes(png(size))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "static/icons")

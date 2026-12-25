#!/usr/bin/env python3
"""Generate a crisp 512x512 PNG app icon using only Python stdlib."""

from __future__ import annotations

import math
import struct
import sys
import zlib
from pathlib import Path


def _chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def generate_icon_png(out_path: Path, size: int = 512) -> None:
    cx = cy = size / 2.0
    rows = bytearray()
    for y in range(size):
        rows.append(0)  # filter byte None
        for x in range(size):
            # Rounded square mask (macOS squircle approximation)
            nx = abs(x - cx + 0.5) / (size * 0.44)
            ny = abs(y - cy + 0.5) / (size * 0.44)
            sd = (nx ** 5 + ny ** 5) ** 0.2
            if sd > 1.02:
                rows.extend((0, 0, 0, 0))
                continue
            alpha = 255
            if sd > 0.99:
                alpha = int(max(0.0, min(1.0, (1.02 - sd) / 0.03)) * 255)

            # Prussian astronomical indigo tile with subtle cobalt top sheen
            t = y / float(size)
            r = int(27 + (36 - 27) * t)
            g = int(43 + (56 - 43) * t)
            b = int(72 + (110 - 72) * t)

            dx = x - cx
            dy = y - cy
            dist = math.hypot(dx, dy)
            angle = math.atan2(dy, dx)

            # Outer astrolabe ring
            ring1 = abs(dist - size * 0.31)
            if ring1 < size * 0.018:
                mix = max(0.0, 1.0 - ring1 / (size * 0.018))
                r = int(r * (1 - mix) + 235 * mix)
                g = int(g * (1 - mix) + 243 * mix)
                b = int(b * (1 - mix) + 255 * mix)

            # Inner tilted orbit ellipse
            ex = dx * 0.85 - dy * 0.52
            ey = dx * 0.52 + dy * 0.85
            ed = math.hypot(ex / (size * 0.24), ey / (size * 0.13))
            if abs(ed - 1.0) < 0.06:
                mix = max(0.0, 1.0 - abs(ed - 1.0) / 0.06) * 0.85
                r = int(r * (1 - mix) + 96 * mix)
                g = int(g * (1 - mix) + 165 * mix)
                b = int(b * (1 - mix) + 250 * mix)

            # Central 4-point compass star
            star_r = size * (0.14 if abs(math.sin(2 * angle)) < 0.12 else 0.045)
            star_falloff = max(0.0, 1.0 - dist / max(1.0, star_r))
            if dist < size * 0.08:
                core = max(0.0, 1.0 - dist / (size * 0.08))
                r = int(r * (1 - core) + 255 * core)
                g = int(g * (1 - core) + 255 * core)
                b = int(b * (1 - core) + 255 * core)
            elif star_falloff > 0:
                mix = star_falloff * 0.75
                r = int(r * (1 - mix) + 245 * mix)
                g = int(g * (1 - mix) + 195 * mix)
                b = int(b * (1 - mix) + 82 * mix)

            # Gold node on outer ring
            node_d = math.hypot(dx - size * 0.22, dy + size * 0.22)
            if node_d < size * 0.042:
                mix = max(0.0, 1.0 - node_d / (size * 0.042))
                r = int(r * (1 - mix) + 245 * mix)
                g = int(g * (1 - mix) + 178 * mix)
                b = int(b * (1 - mix) + 52 * mix)

            rows.extend((r, g, b, alpha))

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + _chunk(b"IEND", b"")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(png)


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("icon_512.png")
    generate_icon_png(target)
    print(f"Generated icon: {target}")

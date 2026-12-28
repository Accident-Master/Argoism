"""Generate crisp multi-resolution transparent PNGs and Windows ICO directly from SVG geometry.

Zero third-party dependencies (pure Python stdlib). Parses the exact polygon paths from
frontend/brand/derived/argoism-mark-black.svg so the derived assets stay faithful to the
original Argoism sail silhouette while ensuring optical pixel alignment at small sizes
(16, 20, 24, 32 px).
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import struct
import xml.etree.ElementTree as ET
import zlib

ROOT = Path(__file__).resolve().parents[1]
DERIVED = ROOT / "frontend" / "brand" / "derived"
SOURCE_SVG = DERIVED / "argoism-mark-black.svg"
ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)
PNG_EXPORT_SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256, 512)
FG_HEX = "#17191C"


def _parse_hex_rgb(val: str) -> tuple[int, int, int]:
    h = val.strip().lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _parse_svg_polygons(svg_path: Path) -> tuple[float, float, list[list[tuple[float, float]]], tuple[int, int, int]]:
    tree = ET.parse(svg_path)
    root = tree.getroot()
    vb = root.attrib["viewBox"].replace(",", " ").split()
    vb_w, vb_h = float(vb[2]), float(vb[3])
    ns = {"svg": "http://www.w3.org/2000/svg"}
    grp = root.find("svg:g", ns)
    if grp is None:
        grp = root.find("g")
    fill = (grp.attrib.get("fill") if grp is not None else None) or FG_HEX
    paths = (grp.findall("svg:path", ns) if grp is not None else None) or root.findall(".//{http://www.w3.org/2000/svg}path")
    polys: list[list[tuple[float, float]]] = []
    token_re = re.compile(r"[MLHVZmlhvz]|-?\d+(?:\.\d+)?")
    for el in paths:
        tokens = token_re.findall(el.attrib["d"])
        pts: list[tuple[float, float]] = []
        i = 0
        cmd = ""
        cx = cy = 0.0
        while i < len(tokens):
            t = tokens[i]
            if t in "MLHVZmlhvz":
                cmd = t
                i += 1
                if cmd in "Zz":
                    continue
            if cmd == "M":
                cx, cy = float(tokens[i]), float(tokens[i + 1])
                pts.append((cx, cy))
                i += 2
                cmd = "L"
            elif cmd == "L":
                cx, cy = float(tokens[i]), float(tokens[i + 1])
                pts.append((cx, cy))
                i += 2
            elif cmd == "H":
                cx = float(tokens[i])
                pts.append((cx, cy))
                i += 1
            elif cmd == "V":
                cy = float(tokens[i])
                pts.append((cx, cy))
                i += 1
            else:
                raise ValueError(f"Unsupported SVG path command: {cmd}")
        if pts:
            polys.append(pts)
    return vb_w, vb_h, polys, _parse_hex_rgb(fill)


def _scale_and_hint(
    polys: list[list[tuple[float, float]]],
    vb_w: float,
    vb_h: float,
    size: int,
) -> list[list[tuple[float, float]]]:
    """Scale SVG polygons to target px canvas, keeping clean negative space at small sizes."""
    s = size / vb_w
    scaled = [[(x * s, y * s) for x, y in poly] for poly in polys]
    if size > 32 or len(scaled) != 3:
        return scaled

    # Explicit optical grid hinting for small icons (preserving exact silhouette & gaps):
    # poly[0] = left sail (right edge vertical mast), poly[1] = right sail (left edge vertical mast), poly[2] = hull.
    # Ensure mast gap is crisp transparent pixels and sail-to-hull gap is cleanly aligned to integer rows.
    gap_x = {16: 1, 20: 1, 24: 2, 32: 2}.get(size, 2)
    gap_y = {16: 1, 20: 1, 24: 2, 32: 2}.get(size, 2)

    if size == 16:
        # Left sail mast at x=7, clean 1px transparent channel [7,8), right sail mast at x=8
        # Sails sit y=[1..10], clean 1px transparent channel [10,11), hull sits y=[11..14]
        return [
            [(7.0, 1.0), (7.0, 10.0), (2.0, 10.0)],
            [(8.0, 3.0), (13.2, 10.0), (8.0, 10.0)],
            [(1.0, 11.0), (15.0, 11.0), (12.5, 14.0), (3.5, 14.0)],
        ]

    # General small-size hinting for 20, 24, 32 px
    left, right, hull = scaled
    l_mast = round(left[0][0])
    r_mast = l_mast + gap_x
    if r_mast - l_mast < gap_x:
        r_mast = l_mast + gap_x
    # Shift right edge/left edge cleanly without distorting silhouette width noticeably
    y_sail_bot = round(left[1][1])
    y_hull_top = y_sail_bot + gap_y
    hull_h = max(2, round(hull[2][1] - hull[0][1]))
    y_hull_bot = min(size - 1, y_hull_top + hull_h)
    y_sail_top = max(1, round(left[0][1]))
    y_rsail_top = max(y_sail_top + 1, round(right[0][1]))
    return [
        [(float(l_mast), float(y_sail_top)), (float(l_mast), float(y_sail_bot)), (left[2][0], float(y_sail_bot))],
        [(float(r_mast), float(y_rsail_top)), (right[1][0], float(y_sail_bot)), (float(r_mast), float(y_sail_bot))],
        [(hull[0][0], float(y_hull_top)), (hull[1][0], float(y_hull_top)), (hull[2][0], float(y_hull_bot)), (hull[3][0], float(y_hull_bot))],
    ]


def _coverage_poly_scanline(poly: list[tuple[float, float]], y: float, x_samples: list[float]) -> list[bool]:
    # Precompute intersections with horizontal scanline y
    xs: list[float] = []
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 <= y < y2) or (y2 <= y < y1):
            t = (y - y1) / (y2 - y1)
            xs.append(x1 + t * (x2 - x1))
    xs.sort()
    inside = [False] * len(x_samples)
    if len(xs) >= 2:
        for k in range(0, len(xs) - 1, 2):
            xa, xb = xs[k], xs[k + 1]
            for idx, sx in enumerate(x_samples):
                if xa <= sx < xb:
                    inside[idx] = True
    return inside


def render_rgba(polys: list[list[tuple[float, float]]], vb_w: float, vb_h: float, size: int, rgb: tuple[int, int, int]) -> bytes:
    """Render straight-alpha RGBA bytes via analytical subpixel supersampling."""
    hinted = _scale_and_hint(polys, vb_w, vb_h, size)
    # Use high supersampling factor for razor-sharp diagonals and edges.
    ss = 16 if size <= 48 else (8 if size <= 128 else 4)
    inv_ss = 1.0 / ss
    inv_tot = 1.0 / (ss * ss)
    r, g, b = rgb
    out = bytearray(size * size * 4)
    # Precompute subpixel offsets within each pixel
    offsets = [(j + 0.5) * inv_ss for j in range(ss)]

    for py in range(size):
        row_acc = [0] * size
        for sy_i in range(ss):
            y = py + offsets[sy_i]
            # Collect horizontal spans across all polygons on scanline y
            spans: list[tuple[float, float]] = []
            for poly in hinted:
                xs: list[float] = []
                n = len(poly)
                for i in range(n):
                    x1, y1 = poly[i]
                    x2, y2 = poly[(i + 1) % n]
                    if (y1 <= y < y2) or (y2 <= y < y1):
                        xs.append(x1 + (y - y1) / (y2 - y1) * (x2 - x1))
                xs.sort()
                for k in range(0, len(xs) - 1, 2):
                    spans.append((xs[k], xs[k + 1]))
            if not spans:
                continue
            spans.sort()
            # Merge overlapping spans
            merged: list[tuple[float, float]] = [spans[0]]
            for a, c in spans[1:]:
                pa, pc = merged[-1]
                if a <= pc:
                    merged[-1] = (pa, max(pc, c))
                else:
                    merged.append((a, c))
            for xa, xb in merged:
                x0 = max(0, int(xa))
                x1 = min(size - 1, int(xb))
                for px in range(x0, x1 + 1):
                    # Subpixel hit count inside [px, px+1]
                    lo = max(xa, float(px))
                    hi = min(xb, float(px + 1))
                    if hi > lo:
                        # Count exact analytical coverage fraction scaled by ss
                        row_acc[px] += (hi - lo) * ss
        row_off = py * size * 4
        for px in range(size):
            cov = row_acc[px] * inv_tot
            if cov <= 0.0:
                continue
            a_byte = min(255, int(round(cov * 255.0)))
            idx = row_off + px * 4
            out[idx] = r
            out[idx + 1] = g
            out[idx + 2] = b
            out[idx + 3] = a_byte
    return bytes(out)


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def encode_png(rgba: bytes, width: int, height: int) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    raw = bytearray()
    stride = width * 4
    for y in range(height):
        raw.append(0)
        raw.extend(rgba[y * stride : (y + 1) * stride])
    idat = zlib.compress(bytes(raw), level=9)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


def encode_dib_ico_entry(rgba: bytes, size: int) -> bytes:
    """32-bit BGRA bottom-up DIB + 1-bit AND mask for maximum Win32/Explorer/Taskbar fidelity."""
    stride_and = ((size + 31) // 32) * 4
    image_bytes = size * size * 4 + stride_and * size
    header = struct.pack(
        "<IIIHHIIIIII",
        40,  # biSize
        size,  # biWidth
        size * 2,  # biHeight (XOR + AND)
        1,  # biPlanes
        32,  # biBitCount
        0,  # biCompression = BI_RGB
        image_bytes,
        0,
        0,
        0,
        0,
    )
    xor_buf = bytearray(size * size * 4)
    and_buf = bytearray(stride_and * size)
    for y in range(size):
        src_y = size - 1 - y  # bottom-up
        for x in range(size):
            si = (src_y * size + x) * 4
            r, g, b, a = rgba[si], rgba[si + 1], rgba[si + 2], rgba[si + 3]
            di = (y * size + x) * 4
            xor_buf[di] = b
            xor_buf[di + 1] = g
            xor_buf[di + 2] = r
            xor_buf[di + 3] = a
            if a < 128:
                and_buf[y * stride_and + (x >> 3)] |= 0x80 >> (x & 7)
    return header + bytes(xor_buf) + bytes(and_buf)


def build_ico(entries: list[tuple[int, bytes]]) -> bytes:
    header = struct.pack("<HHH", 0, 1, len(entries))
    offset = 6 + 16 * len(entries)
    dirs = []
    blobs = []
    for size, payload in entries:
        w = 0 if size >= 256 else size
        h = 0 if size >= 256 else size
        dirs.append(struct.pack("<BBBBHHII", w, h, 0, 0, 1, 32, len(payload), offset))
        blobs.append(payload)
        offset += len(payload)
    return header + b"".join(dirs) + b"".join(blobs)


def main() -> None:
    DERIVED.mkdir(parents=True, exist_ok=True)
    vb_w, vb_h, polys, rgb = _parse_svg_polygons(SOURCE_SVG)
    ico_entries: list[tuple[int, bytes]] = []
    summary = {"source": str(SOURCE_SVG.relative_to(ROOT)).replace("\\", "/"), "color": FG_HEX, "ico_sizes": list(ICO_SIZES), "files": {}}

    for size in PNG_EXPORT_SIZES:
        rgba = render_rgba(polys, vb_w, vb_h, size, rgb)
        png = encode_png(rgba, size, size)
        if size in (16, 20, 24, 32, 48, 64, 128, 256, 512):
            p = DERIVED / f"argoism-mark-{size}.png"
            p.write_bytes(png)
            summary["files"][p.name] = len(png)
        if size in ICO_SIZES:
            # Windows Vista..11 standard: PNG for 256px, uncompressed 32-bit BGRA DIB for <=128px.
            ico_entries.append((size, png if size >= 256 else encode_dib_ico_entry(rgba, size)))

    ico_bytes = build_ico(ico_entries)
    ico_path = DERIVED / "argoism.ico"
    ico_path.write_bytes(ico_bytes)
    summary["files"][ico_path.name] = len(ico_bytes)
    # Also write a dark-mode 256px white mark PNG for dark surfaces/tests
    w_rgba = render_rgba(polys, vb_w, vb_h, 256, (0xF0, 0xF3, 0xFA))
    w_png = encode_png(w_rgba, 256, 256)
    (DERIVED / "argoism-mark-white-256.png").write_bytes(w_png)
    summary["files"]["argoism-mark-white-256.png"] = len(w_png)

    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()

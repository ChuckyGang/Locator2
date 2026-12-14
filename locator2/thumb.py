"""A small picture of a board for the board list: copper under green solder mask, the way a real board looks.

Rasterised with a numpy scanline fill and written as PNG with zlib, so no imaging library is needed.
Only shapes that the viewer publishes are drawn (pads only, for protected boards).
"""
import struct
import zlib

import numpy as np
import shapely

BOARD = (17, 72, 36)            # green solder mask over bare laminate
COLOURS = {"top": (86, 168, 90), "bottom": (32, 100, 50)}      # copper under the mask; the far side only shows through
PADS = (201, 162, 64)           # bare pads where the mask is open: gold plated
INNER = [(214, 154, 45), (63, 174, 106), (165, 107, 214), (53, 179, 179)]
SS = 2          # supersampling, for smooth edges


def png(rgb):
    h, w, _ = rgb.shape
    raw = b"".join(b"\0" + rgb[y].tobytes() for y in range(h))
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def coverage(shapes, x0, y1, k, W, H):
    """Which pixel centres lie inside any of the polygons: scanline fill, even-odd within each polygon."""
    xs, ys, pid = [], [], []
    for i, poly in enumerate(shapes):
        for ring in [poly.exterior, *poly.interiors]:
            c = np.asarray(ring.coords)
            if len(c) < 3:
                continue
            xs.append((c[:, 0] - x0) * k)
            ys.append((y1 - c[:, 1]) * k)
            pid.append(np.full(len(c), i))
    if not xs:
        return np.zeros((H, W), bool)
    # edges: each consecutive pair of points within a ring (the ring's last point repeats its first)
    ends = np.cumsum([len(a) for a in xs])
    X, Y, P = np.concatenate(xs), np.concatenate(ys), np.concatenate(pid)
    keep = np.ones(len(X) - 1, bool)
    keep[ends[:-1] - 1] = False                     # no edge from one ring's end to the next ring's start
    ax, ay, bx, by, ep = X[:-1][keep], Y[:-1][keep], X[1:][keep], Y[1:][keep], P[:-1][keep]
    lo, hi = np.minimum(ay, by), np.maximum(ay, by)
    r0 = np.clip(np.ceil(lo - 0.5), 0, H).astype(np.int64)      # rows whose centre r + 0.5 is in [lo, hi)
    r1 = np.clip(np.ceil(hi - 0.5), 0, H).astype(np.int64)
    n = r1 - r0
    m = n > 0
    ax, ay, bx, by, ep, r0, n = ax[m], ay[m], bx[m], by[m], ep[m], r0[m], n[m]
    e = np.repeat(np.arange(len(n)), n)
    rows = r0[e] + (np.arange(len(e)) - np.repeat(np.cumsum(n) - n, n))
    yc = rows + 0.5
    cx = ax[e] + (yc - ay[e]) * (bx[e] - ax[e]) / (by[e] - ay[e])
    order = np.lexsort((cx, rows, ep[e]))
    rows, cx = rows[order], cx[order]
    a, b = slice(0, None, 2), slice(1, None, 2)
    if len(cx) % 2:                                  # a broken ring: drop the odd crossing out
        rows, cx = rows[:-1], cx[:-1]
    xa = np.clip(np.ceil(cx[a] - 0.5), 0, W).astype(np.int64)
    xb = np.clip(np.ceil(cx[b] - 0.5), 0, W).astype(np.int64)
    diff = np.zeros((H, W + 1), np.int32)
    np.add.at(diff, (rows[a], xa), 1)
    np.add.at(diff, (rows[a], xb), -1)
    return np.cumsum(diff, axis=1)[:, :W] > 0


def render(layers, bounds, path, width=480, max_height=360, pads=None):
    """layers: [(name, [polygons])] from top to bottom, in file coordinates (y up); bounds: (x0, y0, x1, y1).
    pads: the top side's pad polygons, drawn last as bare metal."""
    x0, y0, x1, y1 = bounds
    bw, bh = max(x1 - x0, 1e-6), max(y1 - y0, 1e-6)
    scale = min(width / bw, max_height / bh)
    w, h = max(1, round(bw * scale)), max(1, round(bh * scale))
    W, H = w * SS, h * SS
    img = np.empty((H, W, 3), np.float32)
    img[:] = BOARD
    inner = 0
    # far side first, so the top layer ends up on top
    for name, shapes in reversed(layers):
        if name in COLOURS:
            col = COLOURS[name]
        else:
            col = INNER[inner % len(INNER)]
            inner += 1
        polys = [g for s in shapes for g in shapely.get_parts(s) if g.geom_type == "Polygon" and not g.is_empty]
        if not polys:
            continue
        hit = coverage(polys, x0, y1, W / bw, W, H)
        img[hit] = 0.15 * img[hit] + 0.85 * np.array(col, np.float32)
    polys = [g for s in pads or [] for g in shapely.get_parts(s) if g.geom_type == "Polygon" and not g.is_empty]
    if polys:
        img[coverage(polys, x0, y1, W / bw, W, H)] = PADS
    img = img.reshape(h, SS, w, SS, 3).mean(axis=(1, 3))
    with open(path, "wb") as f:
        f.write(png(np.clip(img + 0.5, 0, 255).astype(np.uint8)))

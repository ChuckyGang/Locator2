"""A whole board from a Sprint Layout 6 file alone: copper, holes, outline and silkscreen.

Used when a .lay6 is uploaded without Gerbers. Sprint Layout does not store its ground fill
("Massefläche"); it computes it when exporting, so it is computed here the same way: the board
area less every object grown by its own clearance, with thermal spokes to the pads that ask for
them. Everything was checked against Gerbers that Sprint Layout made from the same files.

Coordinates in the file are 1/10000 mm with Y pointing up; the result is in mm in the same axes.
"""
import math
import struct

import shapely
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

from . import lay6
from .lay6 import T_CIRCLE, T_LINE, T_POLY, T_SMD_PAD, T_TEXT, T_THT_PAD

U = 10000.0             # file units per mm
QUAD = 8                # segments per quarter circle
COPPER = {1: "top", 3: "bottom", 5: "inner1", 6: "inner2"}
SILK = {2: "top", 4: "bottom"}
OUTLINE = 7
THERMAL_BYTE = {1: 0, 3: 1, 5: 2, 6: 3}     # which byte of a pad's thermal field is for which layer
FILL_CRUMB = 0.1        # mm2: fill pieces smaller than this are dropped
KEEP_OUT = "keep-out"   # marks a keep-out area among the clearances
SPOKE_REACH = 0.05      # mm a spoke reaches past the clearance into the fill


def _pts(o):
    return [(x / U, y / U) for x, y in o.get("pts") or []]


def _arc_points(o):
    """The centre line of a circle or arc object, and its pen width."""
    f = o["f"]
    r_out, r_in = f[3] / U, f[4] / U
    r, w = (r_out + r_in) / 2, abs(r_out - r_in)
    a0 = struct.unpack("<i", f[12])[0] / 1000.0
    a1 = f[5] / 1000.0
    if a1 == a0:
        a0, a1 = 0.0, 360.0
    while a1 <= a0:
        a1 += 360.0
    n = max(8, int((a1 - a0) / 360.0 * QUAD * 4) + 1)
    cx, cy = o["x"] / U, o["y"] / U
    pts = [(cx + r * math.cos(math.radians(a0 + (a1 - a0) * i / n)),
            cy + r * math.sin(math.radians(a0 + (a1 - a0) * i / n))) for i in range(n + 1)]
    return pts, w, r_out, (a1 - a0) >= 360.0


def _stroke(pts, w):
    if not pts or w <= 0:
        return None
    if len(pts) == 1 or all(p == pts[0] for p in pts):
        return Point(pts[0]).buffer(w / 2, quad_segs=QUAD)
    return LineString(pts).buffer(w / 2, quad_segs=QUAD)


def _valid(g):
    if g is None or g.is_empty:
        return None
    if not g.is_valid:
        g = g.buffer(0)
    return None if g.is_empty else g


def _grown(g, grow):
    """A polygon grown by the clearance; square corners stay square, which keeps the vertex count low."""
    return g if g is None or not grow else g.buffer(grow, join_style="mitre", mitre_limit=1.5)


def geom(o, grow=0.0):
    """The copper (or ink) an object puts down, as a shapely geometry, or None.
    With grow, that area grown by so many mm on every side: the object's clearance in a ground fill.
    Round things are grown by making them bigger, not by buffering a polygon, so the result stays small."""
    t, f = o["type"], o["f"]
    if t == T_THT_PAD:
        if f[3] <= f[4]:                                # a pad no bigger than its hole: an unplated hole
            return None
        pts = _pts(o)
        if len(pts) >= 3:                               # square, octagon: the outline itself
            return _grown(_valid(Polygon(pts)), grow)
        if len(pts) == 2 and o["shape"] != 1 and pts[0] != pts[1]:
            # a long pad (shape 7): round ends on its two points, which lie one radius from the centre
            return LineString(pts).buffer(f[3] / U + grow, quad_segs=QUAD)
        return Point(o["x"] / U, o["y"] / U).buffer(f[3] / U + grow, quad_segs=QUAD)
    if t == T_SMD_PAD:
        pts = _pts(o)
        return _grown(_valid(Polygon(pts)), grow) if len(pts) >= 3 else None
    if t == T_LINE:
        return _stroke(_pts(o), f[5] / U + 2 * grow)
    if t == T_POLY:
        pts = _pts(o)
        if len(pts) < 3:
            return _stroke(pts, f[5] / U + 2 * grow)
        g = _valid(Polygon(pts))
        edge = _stroke(pts + pts[:1], f[5] / U + 2 * grow) if f[5] or grow else None
        if g is not None and grow and not f[5]:
            g = _grown(g, grow)
        parts = [x for x in (g, edge) if x is not None]
        return unary_union(parts) if parts else None
    if t == T_CIRCLE:
        pts, w, r_out, full = _arc_points(o)
        if f[14] and full:                              # a filled circle
            return Point(o["x"] / U, o["y"] / U).buffer(r_out + grow, quad_segs=QUAD)
        return _stroke(pts, w + 2 * grow)
    if t == T_TEXT:
        parts = [geom(s, grow) for s in o.get("strokes", [])]
        parts = [p for p in parts if p is not None]
        return unary_union(parts) if parts else None
    return None


def _spokes(o, layer):
    """Thermal spokes of a through-hole pad on a filled layer: thin bars from its centre out into the fill."""
    f = o["f"]
    bits = f[12][THERMAL_BYTE[layer]]
    if not f[17] or not bits:                   # field 17 switches thermals on; one bit per spoke and layer
        return []
    r_out = f[3] / U
    cx, cy = o["x"] / U, o["y"] / U
    # out past the pad's farthest point (a square pad's corner) and its clearance, into the fill
    far = max([r_out] + [math.dist((cx, cy), p) for p in _pts(o)])
    reach = far + f[15] / U + SPOKE_REACH
    width = r_out * 2 / 3 * (f[20] or 100) / 100.0
    # The spokes turn with the pad. Its turn shows in where its outline starts: a round pad's first point
    # is normally on the left (180 degrees), a square pad's at the top left (135 degrees).
    pts = o.get("pts") or []
    turn = 0.0
    if len(pts) in (2, 4):
        start = math.degrees(math.atan2(pts[0][1] - o["y"], pts[0][0] - o["x"]))
        turn = start - (180.0 if len(pts) == 2 else 135.0)
    out = []
    for k in range(8):
        if bits & (1 << k):
            a = math.radians(90 - 45 * k + turn)    # bit 0 points up, bit 2 right, and so on clockwise
            out.append(LineString([(cx, cy), (cx + reach * math.cos(a), cy + reach * math.sin(a))])
                       .buffer(width / 2, cap_style="flat"))
    return out


def _clip_spokes(spokes, clear, src):
    """A spoke stops where it would come too close to another object: it is cut by the clearance of
    everything that does not touch its pad, so it never reaches a track of another net that passes
    near the pad. Copper joined to the pad (its own track) does not stop it, nor does a keep-out area:
    Sprint Layout draws the spokes over both."""
    if not spokes:
        return []
    tree = shapely.STRtree(clear)
    out = []
    for g, own, pad in spokes:
        others = [clear[int(i)] for i in tree.query(g) if int(i) not in own and src[int(i)] is not KEEP_OUT
                  and not (src[int(i)] is not None and src[int(i)].intersects(pad))]
        if others:
            g = g.difference(unary_union(others))
        if not g.is_empty:
            out.append(g)
    return out


def board(path):
    """Read a .lay6 into the same form kicad.read returns."""
    header, objs = lay6._load(path)
    size_x, size_y = (v / U for v in struct.unpack_from("<II", header, 35))
    filled = {layer: bool(header[43 + layer - 1]) for layer in COPPER}
    multilayer = any(o["layer"] in (5, 6) for o in objs) or any(filled[l] for l in (5, 6))
    copper_layers = [l for l in (1, 5, 6, 3) if l in (1, 3) or multilayer]

    shapes = {l: [] for l in copper_layers}
    pad_shapes = {l: [] for l in copper_layers}
    clear = {l: [] for l in copper_layers}          # objects grown by their clearance, cut out of the fill
    src = {l: [] for l in copper_layers}            # the copper each clearance is around (None: no copper)
    spokes = {l: [] for l in copper_layers}
    holes, outline = [], []
    silk = {side: _Silk() for side in SILK.values()}

    for o in objs:
        t, layer, f = o["type"], o["layer"], o["f"]
        if t == T_THT_PAD:
            g = geom(o)
            if f[4] > 0:
                holes.append((o["x"] / U, o["y"] / U, 2 * f[4] / U))
            own = {}
            for l in copper_layers:
                if filled[l]:                       # an unplated hole is kept clear of the fill too
                    own[l] = len(clear[l])
                    clear[l].append(Point(o["x"] / U, o["y"] / U).buffer(max(f[3], f[4]) / U + f[15] / U,
                                                                         quad_segs=QUAD))
                    src[l].append(None)
            if g is None:
                continue
            for l in copper_layers:                 # a plated hole has its pad on every copper layer
                shapes[l].append(g)
                pad_shapes[l].append(g)
                if filled[l]:
                    clear[l].append(geom(o, f[15] / U))
                    src[l].append(g)
                    spokes[l] += [(s, (own[l], own[l] + 1), g) for s in _spokes(o, l)]
            continue
        if layer in shapes:
            g = geom(o)
            if g is None:
                continue
            if t == T_POLY and f[19]:
                # a keep-out area ("cutoff"): no fill there, and no copper of its own
                if filled[layer]:
                    clear[layer].append(g)
                    src[layer].append(KEEP_OUT)
                continue
            shapes[layer].append(g)
            if t == T_SMD_PAD:
                pad_shapes[layer].append(g)
            if filled[layer]:
                clear[layer].append(geom(o, f[15] / U))
                src[layer].append(g)
        elif layer == OUTLINE:
            if t == T_CIRCLE:
                pts = _arc_points(o)[0]
            elif t == T_POLY:
                pts = _pts(o)
                pts = pts + pts[:1]
            else:
                pts = _pts(o)
            outline += [(a[0], a[1], b[0], b[1]) for a, b in zip(pts, pts[1:])]
        elif layer in SILK:
            silk[SILK[layer]].add(o)

    layers = []
    for l in copper_layers:
        if filled[l]:
            area = box(0, -size_y, size_x, 0)
            fill = area.difference(unary_union(clear[l])) if clear[l] else area
            # crumbs of fill left between clearances that nearly meet: Sprint Layout leaves them out
            fill = unary_union([p for p in shapely.get_parts(fill) if p.area >= FILL_CRUMB])
            shapes[l] = [fill] + shapes[l] + _clip_spokes(spokes[l], clear[l], src[l])
        layers.append((COPPER[l], shapes[l], [p for g in pad_shapes[l] for p in shapely.get_parts(g)
                                               if p.geom_type == "Polygon"]))
    info = lay6.read(path)
    return {"layers": layers, "holes": holes, "outline": outline,
            "silk": {side: s.result() for side, s in silk.items() if s.strokes or s.fills},
            "pads": info["pads"], "components": info["components"], "version": None, "unfilled": 0}


class _Silk:
    """Silkscreen as drawing instructions in the viewer's axes (Y down), like kicad.py makes them."""

    def __init__(self):
        self.strokes, self.fills = {}, []

    @staticmethod
    def path(pts, close):
        return "M" + "L".join(f"{x:.2f} {-y:.2f}" for x, y in pts) + ("Z" if close else "")

    def add(self, o):
        t, f = o["type"], o["f"]
        if t == T_TEXT:
            for s in o.get("strokes", []):
                self.add(s)
            return
        if t == T_CIRCLE:
            pts, w, r_out, full = _arc_points(o)
            if f[14] and full:
                self.fills.append(self.path(pts, True))
                return
            close = False
        elif t in (T_POLY, T_SMD_PAD):
            pts, w, close = _pts(o), f[5] / U, True
            if len(pts) >= 3:
                self.fills.append(self.path(pts, True))
        elif t == T_LINE:
            pts, w, close = _pts(o), f[5] / U, False
        else:
            return
        if w > 0 and len(pts) >= 2:
            self.strokes.setdefault(round(w, 3), []).append(self.path(pts, close))

    def result(self):
        return {"strokes": [[w, "".join(d)] for w, d in sorted(self.strokes.items())], "fills": "".join(self.fills)}

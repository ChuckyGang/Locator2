#!/usr/bin/env python3
"""Extract copper islands and nets from a Gerber + Excellon set.

Usage: extract.py <gerber-dir> <out.json>

No netlist is needed: copper that touches on a layer is one island, and
every drilled hole joins the islands it passes through on all layers.
"""
import json
import math
import re
import sys
import time
import warnings
from pathlib import Path

import shapely
from shapely.geometry import LineString, Point, Polygon, box
from shapely.affinity import rotate
from shapely.ops import unary_union
from shapely.strtree import STRtree

from gerbonara import ExcellonFile, GerberFile
from gerbonara import graphic_primitives as gp

warnings.filterwarnings("ignore", category=SyntaxWarning)

ARC_ERR = 0.01      # mm, max deviation when flattening arcs
QUAD_SEGS = 8       # segments per quarter circle for round shapes
COPPER_RE = re.compile(r"copper[_-]?(top|bottom|inner\d+|in\d+)", re.I)


def prim_to_geom(p):
    """Convert one gerbonara primitive (mm) to a shapely geometry."""
    if isinstance(p, gp.Circle):
        return Point(p.x, p.y).buffer(p.r, quad_segs=QUAD_SEGS) if p.r > 0 else None
    if isinstance(p, gp.Rectangle):
        g = box(p.x - p.w / 2, p.y - p.h / 2, p.x + p.w / 2, p.y + p.h / 2)
        if p.rotation:
            g = rotate(g, p.rotation, origin=(p.x, p.y), use_radians=True)
        return g
    if isinstance(p, gp.Line):
        if p.width <= 0:
            return None
        if p.x1 == p.x2 and p.y1 == p.y2:
            return Point(p.x1, p.y1).buffer(p.width / 2, quad_segs=QUAD_SEGS)
        return LineString([(p.x1, p.y1), (p.x2, p.y2)]).buffer(p.width / 2, quad_segs=QUAD_SEGS)
    if isinstance(p, gp.Arc):
        p = p.to_arc_poly()
    if isinstance(p, gp.ArcPoly):
        if p.arc_centers and any(p.arc_centers):
            p = p.approximate_arcs(max_error=ARC_ERR)
        if len(p.outline) < 3:
            return None
        g = Polygon(p.outline)
        if not g.is_valid:
            g = g.buffer(0)
        return g if not g.is_empty else None
    raise TypeError(f"unhandled primitive {type(p).__name__}")


def layer_copper(path):
    """Return the final copper of a layer as a list of island polygons.

    Gerber polarity is order dependent (dark adds, clear removes), so
    consecutive objects of the same polarity are merged as a run and the
    runs are applied in file order.
    """
    gf = GerberFile.open(path)
    copper = None
    run, run_dark = [], True

    def flush():
        nonlocal copper, run
        if not run:
            return
        merged = unary_union(run)
        run = []
        if run_dark:
            copper = merged if copper is None else copper.union(merged)
        elif copper is not None:
            copper = copper.difference(merged)

    for obj in gf.objects:
        for p in obj.to_primitives("mm"):
            g = prim_to_geom(p)
            if g is None:
                continue
            if p.polarity_dark != run_dark:
                flush()
                run_dark = p.polarity_dark
            run.append(g)
    flush()
    if copper is None or copper.is_empty:
        return []
    polys = [g for g in shapely.get_parts(copper) if g.geom_type == "Polygon" and g.area > 1e-6]
    return polys


def ring_path(coords):
    pts = [f"{x:.3f} {-y:.3f}" for x, y in coords[:-1]]
    return "M" + "L".join(pts) + "Z"


def poly_path(poly):
    return ring_path(poly.exterior.coords) + "".join(ring_path(r.coords) for r in poly.interiors)


class DSU:
    def __init__(self, n):
        self.p = list(range(n))

    def find(self, a):
        while self.p[a] != a:
            self.p[a] = self.p[self.p[a]]
            a = self.p[a]
        return a

    def union(self, a, b):
        a, b = self.find(a), self.find(b)
        if a != b:
            self.p[b] = a


def layer_sort_key(name):
    n = name.lower()
    if n == "top":
        return (0, 0)
    if n == "bottom":
        return (2, 0)
    return (1, int(re.sub(r"\D", "", n) or 0))


def main(src, out):
    src = Path(src)
    t0 = time.time()

    layers = []
    for f in sorted(src.iterdir()):
        m = COPPER_RE.search(f.name)
        if m and f.suffix.lower() in (".gbr", ".gtl", ".gbl", ".g2", ".g3"):
            layers.append((m.group(1).lower(), f))
    layers.sort(key=lambda x: layer_sort_key(x[0]))
    if not layers:
        sys.exit("no copper layers found")

    islands = []        # (layer index, polygon)
    per_layer = []
    for li, (name, f) in enumerate(layers):
        t = time.time()
        polys = layer_copper(f)
        per_layer.append(polys)
        islands += [(li, p) for p in polys]
        print(f"  {name:8s} {len(polys):6d} islands  {time.time() - t:5.1f}s", file=sys.stderr)

    offset = [0]
    for polys in per_layer:
        offset.append(offset[-1] + len(polys))
    dsu = DSU(len(islands))

    # Drill holes join every island they touch, on all layers.
    holes = []
    for f in sorted(src.iterdir()):
        if f.suffix.lower() not in (".drl", ".xln", ".exc", ".drd"):
            continue
        ex = ExcellonFile.open(f)
        for o in ex.objects:
            if not hasattr(o, "x"):
                continue        # routed slots: not handled yet
            o = o.converted("mm")
            holes.append((o.x, o.y, o.aperture.diameter))
    trees = [STRtree(polys) if polys else None for polys in per_layer]
    for polys in per_layer:
        for p in polys:
            shapely.prepare(p)      # big plane polygons: makes the hole tests fast
    hole_island = []
    for x, y, d in holes:
        circle = Point(x, y).buffer(d / 2, quad_segs=4)
        first = None
        for li, tree in enumerate(trees):
            if tree is None:
                continue
            for idx in tree.query(circle):
                if not per_layer[li][int(idx)].intersects(circle):
                    continue
                gi = offset[li] + int(idx)
                if first is None:
                    first = gi
                else:
                    dsu.union(first, gi)
        hole_island.append(first)

    # Number nets: largest copper area first is not meaningful, keep file order.
    net_id = {}
    def net_of(gi):
        r = dsu.find(gi)
        if r not in net_id:
            net_id[r] = len(net_id) + 1
        return net_id[r]

    out_layers = []
    for li, (name, f) in enumerate(layers):
        out_layers.append({
            "name": name,
            "islands": [{"n": net_of(offset[li] + i),
                         "b": [round(p.bounds[0], 3), round(-p.bounds[3], 3),
                               round(p.bounds[2], 3), round(-p.bounds[1], 3)],
                         "d": poly_path(p)}
                        for i, p in enumerate(per_layer[li])],
        })
    out_holes = [[round(x, 3), round(-y, 3), round(d, 3), net_of(gi) if gi is not None else 0]
                 for (x, y, d), gi in zip(holes, hole_island)]

    allb = shapely.total_bounds(shapely.GeometryCollection([p for _, p in islands]))
    bbox = [round(allb[0], 3), round(-allb[3], 3), round(allb[2], 3), round(-allb[1], 3)]

    outline = []
    for f in src.iterdir():
        if "outline" in f.name.lower():
            for obj in GerberFile.open(f).objects:
                for p in obj.to_primitives("mm"):
                    if isinstance(p, gp.Line):
                        outline.append([round(p.x1, 3), round(-p.y1, 3), round(p.x2, 3), round(-p.y2, 3)])

    data = {"name": src.name, "unit": "mm", "bbox": bbox, "nets": len(net_id),
            "layers": out_layers, "holes": out_holes, "outline": outline}
    Path(out).write_text(json.dumps(data, separators=(",", ":")))
    print(f"  {len(islands)} islands, {len(holes)} holes, {len(net_id)} nets, "
          f"{time.time() - t0:.1f}s, {Path(out).stat().st_size / 1e6:.1f} MB", file=sys.stderr)


if __name__ == "__main__":
    main(*sys.argv[1:3])

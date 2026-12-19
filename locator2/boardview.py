"""Boardview files, as OpenBoardView reads them: written as the plain Test_Link .brd format,
read from Test_Link (plain or scrambled) and BRD2 ("BRDOUT:") files.

OpenBoardView tells the format by content ("str_length:" and "var_data:"), reads it unscrambled,
and wants (FileFormats/BRDFile.cpp):
  var_data:  <outline points> <parts> <pins> <nails>
  Format:    outline points, x y
  Parts:     <name> <type/side> <index after its last pin>   type/side: 1/2 = through-hole top/bottom,
                                                              5/10 = surface top/bottom
  Pins:      <x> <y> <probe> <part number, from 1> <net>
Coordinates in mils, y up. Names are single words. Every pin belongs to a part, so vias
and loose pads are left out; a board without known parts has nothing to show.
"""
import collections

import numpy as np
from shapely.geometry import Point

from .ipc356 import features

MIL = 0.0254            # mm


class BoardviewError(Exception):
    pass


def _word(text):
    return "_".join(str(text).split()) or "_"


def write(data):
    """A Test_Link boardview of a board's published data, as text."""
    feats = [f for f in features(data) if f["part"]]
    if not feats:
        raise BoardviewError("the board has no known parts: add a Sprint Layout file or an IPC-D-356 netlist first")

    x0, y0, x1, y1 = data["bbox"]                   # screen axes: y grows downwards

    def mil(x, y):
        return round((x - x0) / MIL), round((y1 - y) / MIL)

    # net names as single words; a name several nets share gets the net's number, so they stay apart
    names = {int(k): _word(v) for k, v in (data.get("names") or {}).items()}
    count = collections.Counter(names.values())
    net_name = {}
    for f in feats:
        n = f["net"]
        if n not in net_name:
            name = names.get(n)
            net_name[n] = ("NC" if not n else f"NET{n}" if not name
                           else f"{name}_{n}" if count[name] > 1 else name)

    sides = {c["n"]: c.get("s", "t") for c in data.get("components") or []}
    by_part = collections.defaultdict(list)
    for f in feats:
        by_part[f["part"]].append(f)

    parts, pins = [], []
    for i, (name, fs) in enumerate(sorted(by_part.items()), 1):
        surface = any(not f["drill"] for f in fs)
        bottom = sides.get(name) == "b"
        kind = (10 if bottom else 5) if surface else (2 if bottom else 1)
        for f in sorted(fs, key=lambda f: (f["y"], f["x"])):
            x, y = mil(f["x"], f["y"])
            pins.append(f"{x} {y} -99 {i} {net_name[f['net']]}")
        parts.append(f"{_word(name)} {kind} {len(pins)}")

    w, h = mil(x1, y0)
    outline = [f"0 0", f"{w} 0", f"{w} {h}", f"0 {h}"]
    lines = ["str_length:", "0", "var_data:", f"{len(outline)} {len(parts)} {len(pins)} 0",
             "Format:", *outline, "Parts:", *parts, "Pins:", *pins, "Nails:"]
    return "\n".join(lines) + "\n"


# ---- reading: Test_Link .brd (plain or scrambled) and BRD2 ("BRDOUT:") ----
# OpenBoardView FileFormats/BRDFile.cpp and BRD2File.cpp. Mils, y up. Only pins, parts and nets:
# a board made from a boardview has pads and nothing else.

SCRAMBLED = bytes([0x23, 0xE2, 0x63, 0x28])
NO_NET = {"", "NC", "N/C", "UNCONNECTED", "NO_NET"}


def _text(raw):
    if raw.startswith(SCRAMBLED):
        raw = bytes(b if b in (0x0D, 0x0A, 0x00) else (~(((b >> 6) & 3) | (b << 2))) & 0xFF for b in raw)
    return raw.decode("latin-1")


def looks_like(path):
    try:
        with open(path, "rb") as f:
            head = f.read(65536)
    except OSError:
        return False
    if head.startswith(SCRAMBLED):
        return True
    text = head.decode("latin-1")
    return ("str_length:" in text and "var_data:" in text) or ("BRDOUT:" in text and "NETS:" in text)


def parse(path):
    """{'parts': [{name, side, tht, box}], 'pins': [{x, y, layer, part, net}]} in mm, y up.
    layer is 'top', 'bottom' or None (through-hole: both sides)."""
    with open(path, "rb") as f:
        text = _text(f.read(100_000_000))
    lines = [l.strip() for l in text.splitlines()]
    if any(l.startswith("BRDOUT:") for l in lines):
        return _parse_brd2(lines)
    return _parse_testlink(lines)


def _parse_testlink(lines):
    parts, pins, block = [], [], None
    for l in lines:
        if not l:
            continue
        head = l.rstrip(":").lower() if l.endswith(":") else None
        if head in ("str_length", "var_data", "format", "parts", "pins1", "pins", "pins2", "nails"):
            block = {"pins1": "parts", "pins2": "pins"}.get(head, head)
            continue
        f = l.split()
        try:
            if block == "parts" and len(f) >= 3:
                kind = int(f[1])
                side = "top" if kind == 1 or 4 <= kind <= 7 else "bottom" if kind == 2 or kind >= 8 else "top"
                parts.append({"name": f[0], "side": side, "tht": not (kind & 0xC), "box": None})
            elif block == "pins" and len(f) >= 4:
                part = int(f[3]) - 1
                pins.append({"x": int(f[0]) * MIL, "y": int(f[1]) * MIL, "part": part,
                             "net": f[4] if len(f) > 4 else ""})
        except ValueError:
            continue
    if not parts or not pins:
        raise BoardviewError("no parts or pins found")
    pins = [p for p in pins if 0 <= p["part"] < len(parts)]
    for p in pins:
        c = parts[p["part"]]
        p["layer"] = None if c["tht"] else c["side"]
    return {"parts": parts, "pins": pins}


def _parse_brd2(lines):
    maxy, nets, parts, pins, block = 0, {}, [], [], None
    for l in lines:
        if not l:
            continue
        f = l.split()
        if l.startswith(("BRDOUT:", "NETS:", "PARTS:", "PINS:", "NAILS:")):
            block = f[0][:-1]
            if block == "BRDOUT" and len(f) >= 4:
                maxy = int(f[3])
            continue
        try:
            if block == "NETS" and len(f) >= 2:
                nets[int(f[0])] = f[1]
            elif block == "PARTS" and len(f) >= 7:
                side = {"1": "top", "2": "bottom"}.get(f[6], "top")
                x1, y1, x2, y2 = (int(v) for v in f[1:5])
                if side == "bottom":
                    y1, y2 = maxy - y1, maxy - y2
                parts.append({"name": f[0], "side": side, "first": int(f[5]), "tht": False,
                              "box": (min(x1, x2) * MIL, min(y1, y2) * MIL, max(x1, x2) * MIL, max(y1, y2) * MIL)})
            elif block == "PINS" and len(f) >= 4:
                x, y, side = int(f[0]), int(f[1]), f[3]
                if side != "1":
                    y = maxy - y
                pins.append({"x": x * MIL, "y": y * MIL, "net": nets.get(int(f[2]), ""),
                             "layer": {"1": "top", "2": "bottom"}.get(side)})
        except ValueError:
            continue
    if not parts or not pins:
        raise BoardviewError("no parts or pins found")
    # each part's pins run up to where the next part's begin
    for i, c in enumerate(parts):
        start = 0 if i == 0 else c["first"]
        end = parts[i + 1]["first"] if i + 1 < len(parts) else len(pins)
        for p in pins[max(0, start):min(end, len(pins))]:
            p["part"] = i
        c["tht"] = all(p["layer"] is None for p in pins[max(0, start):min(end, len(pins))])
    pins = [p for p in pins if "part" in p]
    return {"parts": parts, "pins": pins}


def _radii(pins):
    """A pad size for every pin, which the format does not give: a bit under half the distance to the
    nearest pin of the same part, within 0.15-1 mm."""
    by_part = collections.defaultdict(list)
    for i, p in enumerate(pins):
        by_part[p["part"]].append(i)
    r = [0.5] * len(pins)
    for idx in by_part.values():
        if len(idx) < 2:
            continue
        pts = np.array([(pins[i]["x"], pins[i]["y"]) for i in idx])
        for k in range(0, len(idx), 512):                   # in blocks: a big BGA has thousands of pins
            d = np.hypot(*(pts[k:k + 512, None, :] - pts[None, :, :]).transpose(2, 0, 1))
            d[d < 1e-6] = np.inf
            for j, near in enumerate(d.min(axis=1)):
                r[idx[k + j]] = float(min(1.0, max(0.15, 0.4 * near))) if np.isfinite(near) else 0.5
    return r


def layout(parsed):
    """Pads and parts in the form of a Sprint Layout file: names the nets of a Gerber upload."""
    parts, pins = parsed["parts"], parsed["pins"]
    radii = _radii(pins)
    pads, components = [], {}
    for p, r in zip(pins, radii):
        c = parts[p["part"]]
        key = p["part"] + 1                                  # from 1: a part 0 would read as "no part"
        comp = components.setdefault(key, {"name": c["name"], "value": "", "package": "",
                                                 "side": c["side"], "box": None, "pos": None})
        x, y = p["x"], p["y"]
        ext = (x - r, y - r, x + r, y + r)
        b = comp["box"]
        comp["box"] = ext if b is None else (min(b[0], ext[0]), min(b[1], ext[1]), max(b[2], ext[2]), max(b[3], ext[3]))
        net = "" if p["net"].upper() in NO_NET else p["net"]
        pads.append({"x": x, "y": y, "layer": p["layer"] or "top", "tht": p["layer"] is None, "label": net,
                     "comp": key, "r": r,
                     "outline": [(x - r, y - r), (x + r, y - r), (x + r, y + r), (x - r, y + r)]})
    return {"pads": pads, "components": components}


def board(path):
    """A whole board from a boardview alone, in the form kicad.read() gives: every pin a round pad,
    through-hole pins on both sides with a hole, and the pins of one net joined ('joins')."""
    parsed = parse(path)
    lay = layout(parsed)
    shapes = {"top": [], "bottom": []}
    holes, joins = [], collections.defaultdict(list)
    for pad in lay["pads"]:
        disc = Point(pad["x"], pad["y"]).buffer(pad["r"], quad_segs=4)
        on = ["top", "bottom"] if pad["tht"] else [pad["layer"] if pad["layer"] in shapes else "top"]
        for side in on:
            shapes[side].append(disc)
        if pad["tht"]:
            holes.append((pad["x"], pad["y"], round(pad["r"], 3)))
        if pad["label"]:
            joins[pad["label"]].append((on[0], pad["x"], pad["y"]))
    xs = [p["x"] for p in lay["pads"]]
    ys = [p["y"] for p in lay["pads"]]
    m = 2.0
    x0, y0, x1, y1 = min(xs) - m, min(ys) - m, max(xs) + m, max(ys) + m
    outline = [[x0, y0, x1, y0], [x1, y0, x1, y1], [x1, y1, x0, y1], [x0, y1, x0, y0]]     # board axes, like kicad.read
    layers = [(side, shapes[side], list(shapes[side])) for side in ("top", "bottom") if shapes[side]]
    return {"layers": layers, "holes": holes, "outline": [[round(v, 3) for v in s] for s in outline],
            "silk": {}, "pads": lay["pads"], "components": lay["components"], "version": 0, "unfilled": 0,
            "joins": [g for g in joins.values() if len(g) > 1]}

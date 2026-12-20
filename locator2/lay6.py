"""Reader for Sprint Layout 6 board files (.lay6).

read() gives pads with their net label and component, and components with
name, value and package: what names the nets of a board made from Gerbers.
A board from the .lay6 alone (copper, holes, ground fill) is built in
lay6board.py from the raw objects _load() returns.

The binary layout was worked out from publicly available descriptions of
the format (the xlay project and the OpenBoardView and KiCad importers).
Coordinates are in 1/10000 mm with Y pointing up (so board Y is negative).
"""
import struct
from pathlib import Path

MAGIC = b"\x06\x33\xaa\xff"
BOARD_HEADER = 534
OBJ = struct.Struct("<B4fIBBB4sHB4s5sBI5sBBBIBB18s")      # 77 bytes

T_THT_PAD, T_POLY, T_CIRCLE, T_LINE, T_TEXT, T_SMD_PAD = 2, 4, 5, 6, 7, 8
LAYER_NAMES = {1: "top", 3: "bottom", 5: "inner1", 6: "inner2"}     # copper layers only
MAX_COUNT = 5_000_000


class Lay6Error(ValueError):
    pass


class _Reader:
    def __init__(self, data):
        self.d, self.pos = data, 0

    def take(self, n):
        if n < 0 or self.pos + n > len(self.d):
            raise Lay6Error("file ends unexpectedly")
        b = self.d[self.pos:self.pos + n]
        self.pos += n
        return b

    def unpack(self, fmt):
        return struct.unpack("<" + fmt, self.take(struct.calcsize("<" + fmt)))

    def count(self):
        n, = self.unpack("I")
        if n > MAX_COUNT:
            raise Lay6Error("implausible count in file")
        return n

    def varstr(self):
        return self.take(self.count()).decode("latin-1")

    def obj(self, child=False):
        f = OBJ.unpack(self.take(OBJ.size))
        o = {"type": f[0], "x": f[1], "y": f[2], "layer": f[7], "shape": f[8], "comp": f[10], "f": f}
        if not child:
            o["text"] = self.varstr()
            o["marker"] = self.varstr()
            self.take(4 * self.count())                     # group ids
        if o["type"] == T_CIRCLE:
            return o
        if o["type"] == T_TEXT:
            # the text as Sprint Layout draws it: lines and arcs, which is what goes on copper or silk
            o["strokes"] = [self.obj(child=True) for _ in range(self.count())]
            if o["shape"] == 1:                             # component name text carries the component record
                _, _, _, rot = self.unpack("ffBd")
                o["component"] = {"rotation": rot, "package": self.varstr(), "comment": self.varstr()}
                self.take(1)
            return o
        n = self.count()
        o["pts"] = [self.unpack("ff") for _ in range(n)]
        return o


def _load(path):
    """The first board in the file: its header and its objects."""
    r = _Reader(Path(path).read_bytes())
    if r.take(4) != MAGIC:
        raise Lay6Error("not a Sprint Layout 6 file")
    if r.unpack("I")[0] < 1:
        raise Lay6Error("file contains no board")
    header = r.take(BOARD_HEADER)
    nobj, = struct.unpack_from("<I", header, 0x212)
    if nobj > MAX_COUNT:
        raise Lay6Error("implausible object count")
    return header, [r.obj() for _ in range(nobj)]


def read(path):
    """Return {'pads': [...], 'components': {...}} for the first board in the file."""
    _, objs = _load(path)

    components = {}
    for o in objs:
        if o["type"] != T_TEXT or not o["comp"]:
            continue
        c = components.setdefault(o["comp"], {"name": "", "value": "", "package": "", "side": "",
                                              "box": None, "pos": None})
        if o["shape"] == 1:
            c["pos"] = (o["x"] / 10000, o["y"] / 10000)     # where the name is printed; a fallback position
            c["name"] = o["text"].strip()
            c["package"] = o["component"]["package"].strip()
            c["side"] = "bottom" if o["layer"] == 4 else "top"
        elif o["shape"] == 2:
            c["value"] = o["text"].strip()

    pads = []
    for o in objs:
        if o["type"] not in (T_THT_PAD, T_SMD_PAD) or o["layer"] not in LAYER_NAMES:
            continue
        pts = o.get("pts") or [(o["x"], o["y"])]
        # an SMD pad's own x/y is not its position; the centre of its outline is
        x = sum(p[0] for p in pts) / len(pts) / 10000
        y = sum(p[1] for p in pts) / len(pts) / 10000
        outline = [(p[0] / 10000, p[1] / 10000) for p in pts]
        radius = (max(p[0] for p in outline) - min(p[0] for p in outline)) / 2 or 0.5
        pads.append({"x": x, "y": y, "layer": LAYER_NAMES[o["layer"]], "tht": o["type"] == T_THT_PAD,
                     "label": o["marker"].strip(), "comp": o["comp"], "outline": outline, "r": radius})
        c = components.get(o["comp"])
        if c is not None:                                   # grow the component's box to cover this pad
            xs, ys = [p[0] / 10000 for p in pts], [p[1] / 10000 for p in pts]
            if o["type"] == T_THT_PAD:                      # two points: left and right edge of a round pad
                r = (max(xs) - min(xs)) / 2 or 0.5
                ext = (x - r, y - r, x + r, y + r)
            else:
                ext = (min(xs), min(ys), max(xs), max(ys))
            b = c["box"]
            c["box"] = ext if b is None else (min(b[0], ext[0]), min(b[1], ext[1]), max(b[2], ext[2]), max(b[3], ext[3]))
    return {"pads": pads, "components": components}

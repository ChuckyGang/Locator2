"""A board built from a Sprint Layout file alone. Run: python -m unittest discover -s tests"""
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from shapely.geometry import Point  # noqa: E402
from shapely.ops import unary_union  # noqa: E402

from locator2 import lay6, lay6board  # noqa: E402

U = 10000


def obj(t, x, y, out=0, inn=0, w=0, layer=1, shape=0, thermal=b"\0\0\0\0", clear=4000, th_on=0, keep_out=0, pts=()):
    f = [t, x * U, y * U, out * U, inn * U, int(w * U), 0, layer, shape, b"\0" * 4, 0, 0, thermal, b"\0" * 5, 0,
         clear, b"\0" * 5, th_on, 0, keep_out, 100, 0, 0, b"\0" * 18]
    b = lay6.OBJ.pack(*f)
    b += struct.pack("<I", 0) + struct.pack("<I", 0) + struct.pack("<I", 0)      # text, marker, groups
    b += struct.pack("<I", len(pts)) + b"".join(struct.pack("<ff", px * U, py * U) for px, py in pts)
    return b


def board(objs, size=(40, 30), filled=(5,)):
    header = bytearray(lay6.BOARD_HEADER)
    struct.pack_into("<II", header, 35, int(size[0] * U), int(size[1] * U))
    for layer in filled:
        header[43 + layer - 1] = 1
    struct.pack_into("<I", header, 0x212, len(objs))
    return lay6.MAGIC + struct.pack("<I", 1) + bytes(header) + b"".join(objs)


def round_pad(x, y, r, hole, **kw):
    return obj(lay6.T_THT_PAD, x, y, r, hole, shape=1, pts=[(x - r, y), (x + r, y)], **kw)


class Lay6Board(unittest.TestCase):
    def build(self, objs):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "b.lay6"
            p.write_bytes(board(objs))
            return lay6board.board(p)

    def inner(self, kc):
        return unary_union(dict((n, s) for n, s, _ in kc["layers"])["inner1"])

    def test_fill_and_thermals(self):
        kc = self.build([
            round_pad(10, -10, 0.65, 0.5, thermal=b"\0\0\xff\0", th_on=1),     # joined to the fill by 8 spokes
            round_pad(20, -10, 0.65, 0.5),                                    # kept clear of it
        ])
        self.assertEqual(len(kc["holes"]), 2)
        self.assertAlmostEqual(kc["holes"][0][2], 1.0)
        plane = self.inner(kc)
        joined = [g for g in plane.geoms] if plane.geom_type == "MultiPolygon" else [plane]
        big = max(joined, key=lambda g: g.area)
        self.assertTrue(big.intersects(Point(10, -10)))                     # pad 1 is part of the plane
        self.assertFalse(big.intersects(Point(20, -10)))                    # pad 2 is an island in its clearance
        self.assertFalse(big.contains(Point(20.9, -10)))                    # 0.65 + 0.4 clearance around it

    def test_spoke_stops_at_other_copper(self):
        kc = self.build([
            round_pad(10, -10, 0.65, 0.5, thermal=b"\0\0\x04\0", th_on=1),     # one spoke, pointing right
            obj(lay6.T_LINE, 0, 0, w=0.15, layer=5, pts=[(11.3, -5), (11.3, -15)]),  # a track just right of it
        ])
        plane = self.inner(kc)
        parts = list(plane.geoms) if plane.geom_type == "MultiPolygon" else [plane]
        pad = next(g for g in parts if g.intersects(Point(10, -10)))
        track = next(g for g in parts if g.intersects(Point(11.3, -12)))
        self.assertFalse(pad.equals(track))                                 # the spoke did not reach the track

    def test_keep_out(self):
        kc = self.build([obj(lay6.T_POLY, 0, 0, layer=5, keep_out=1, pts=[(5, -5), (15, -5), (15, -15), (5, -15)])])
        plane = self.inner(kc)
        self.assertFalse(plane.intersects(Point(10, -10)))
        self.assertTrue(plane.contains(Point(30, -20)))


if __name__ == "__main__":
    unittest.main()

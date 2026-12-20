"""Negative internal planes and pads drawn as outlines. Run: python -m unittest discover -s tests"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from shapely.geometry import Point  # noqa: E402

from locator2 import extract  # noqa: E402

HEAD = ["%FSLAX33Y33*%", "%MOMM*%", "G01*"]


def write(d, name, lines):
    p = Path(d) / name
    p.write_text("\n".join(HEAD + lines + ["M02*"]) + "\n")
    return p


class Planes(unittest.TestCase):
    def test_negative_plane(self):
        """A Protel .GP1 draws clearances: two pins 2 mm apart whose clearances overlap must stay apart,
        and the plane must be copper everywhere else."""
        with tempfile.TemporaryDirectory() as d:
            f = write(d, "board.GP1", [
                "%ADD10C,2.4*%", "%ADD11C,0.2*%",
                "D11*", "X0Y0D02*", "X30000Y0D01*", "X30000Y20000D01*", "X0Y20000D01*", "X0Y0D01*",   # board edge
                "D10*", "X10000Y10000D03*", "X12000Y10000D03*"])
            polys, pads = extract.layer_copper(f)
            self.assertEqual(pads, [])
            self.assertEqual(len(polys), 1)                       # the plane, nothing else
            self.assertFalse(polys[0].contains(Point(10, 10)))    # the pins sit in a clearance
            self.assertFalse(polys[0].contains(Point(12, 10)))
            self.assertTrue(polys[0].contains(Point(20, 5)))

    def test_positive_inner_layer(self):
        """A .G1 is a signal layer and stays positive."""
        with tempfile.TemporaryDirectory() as d:
            f = write(d, "board.G1", ["%ADD10C,2.4*%", "D10*", "X10000Y10000D03*"])
            self.assertEqual(extract.negative_plane(f), (False, False))
            polys, _ = extract.layer_copper(f)
            self.assertTrue(polys[0].contains(Point(10, 10)))

    def test_outline_pad(self):
        """A rotated pad drawn as two closed outlines with a thin pen comes out as one solid pad."""
        with tempfile.TemporaryDirectory() as d:
            f = write(d, "board.GTL", [
                "%ADD11C,0.075*%", "D11*",
                "X0Y0D02*", "X1000Y1000D01*", "X1500Y500D01*", "X500Y-500D01*", "X0Y0D01*",
                "X100Y0D02*", "X1000Y900D01*", "X1400Y500D01*", "X500Y-400D01*", "X100Y0D01*"])
            polys, pads = extract.layer_copper(f)
            self.assertEqual(len(polys), 1)
            self.assertEqual(len(polys[0].interiors), 0)
            self.assertTrue(polys[0].contains(Point(0.75, 0.25)))


if __name__ == "__main__":
    unittest.main()

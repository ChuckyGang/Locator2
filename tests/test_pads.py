"""Pads drawn with lines instead of flashed. Run: python -m unittest discover -s tests"""
import gzip
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# A made-up board, in mm: U1 has pin 1 flashed and pins 2 and 3 drawn as short lines, J1 two holes.
# Pin 2 is joined to J1.1 by a trace.
SMD = [(1, 10, "A"), (2, 12, "B"), (3, 14, "C")]
THT = [(1, 12, "B"), (2, 16, "D")]


def um(v):
    return f"{round(v * 1000)}"


def gerber(copper):
    lines = ["%FSLAX33Y33*%", "%MOMM*%", "%ADD10R,0.5X1.5*%", "%ADD11C,1.6*%", "%ADD12C,0.2*%", "%ADD13C,0.5*%", "G01*",
             "D10*", f"X{um(10)}Y10000D03*", "D13*"]
    lines += [f"X{um(x)}Y9500D02*\nX{um(x)}Y10500D01*" for x in (12, 14)]       # 0.5 x 1.5 mm, drawn
    if copper:
        lines += ["D11*"] + [f"X{um(x)}Y20000D03*" for _, x, _ in THT] + ["D12*", "X12000Y10000D02*", "X12000Y20000D01*"]
    return "\n".join(lines + ["M02*"]) + "\n"


def netlist():
    def mil(v):
        return f"{round(v / 0.00254):+07d}"
    rows = [f"327{net:<14}   {'U1':<6}-{pin:<4}       A01X{mil(x)}Y{mil(10)}X0197Y0591R000 S2" for pin, x, net in SMD]
    rows += [f"317{net:<14}   {'J1':<6}-{pin:<4} D0315PA00X{mil(x)}Y{mil(20)}X0630Y0630R000 S0" for pin, x, net in THT]
    return "\n".join(["P  JOB   TEST", "P  UNITS CUST 0", *rows, "999"]) + "\n"


class DrawnPads(unittest.TestCase):
    def board(self, mask, *args):
        with tempfile.TemporaryDirectory() as tmp:
            src, out = Path(tmp) / "src", Path(tmp) / "geometry.json.gz"
            src.mkdir()
            (src / "top.gtl").write_text(gerber(True))
            (src / "bottom.gbl").write_text("%FSLAX33Y33*%\n%MOMM*%\n%ADD11C,1.6*%\nD11*\nX12000Y20000D03*\nX16000Y20000D03*\nM02*\n")
            if mask:
                (src / "top.gts").write_text(gerber(False))
            (src / "holes.drl").write_text("M48\nMETRIC,TZ\nT1C0.800\n%\nG90\nG05\nT1\nX12.000Y20.000\nX16.000Y20.000\nM30\n")
            (src / "board.ipc").write_text(netlist())
            r = subprocess.run([sys.executable, "-m", "locator2.extract", str(src), str(out), str(Path(tmp) / "silk.gz"), *args],
                               cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            return json.loads(gzip.decompress(out.read_bytes()))

    def check(self, data):
        pads = {(round(p[0], 2), round(p[1], 2)): p for p in data["layers"][0]["pads"] if -11 < p[1] < -9}
        self.assertEqual(sorted(pads), [(10, -10), (12, -10), (14, -10)])       # each pad once
        for p in pads.values():
            self.assertAlmostEqual(p[2], 0.5, 1)
            self.assertAlmostEqual(p[3], 1.5, 1)
        self.assertEqual([data["names"][str(pads[x, -10][4])] for x in (10, 12, 14)], ["A", "B", "C"])

    def test_shape_from_the_mask_opening(self):
        self.check(self.board(True))

    def test_shape_from_the_layout_file_without_a_mask(self):
        self.check(self.board(False))

    def test_protected_board(self):
        self.check(self.board(True, "pads-only"))


if __name__ == "__main__":
    unittest.main()

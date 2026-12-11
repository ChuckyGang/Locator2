"""Reader for pick-and-place / part list files (Sprint Layout part list, KiCad .pos, generic CSV).

Returns a list of components: name, value, package, side and position in the
file's own coordinates (mm, same axes as the Gerber files).
"""
import re

NAME = ("name", "ref", "refdes", "designator", "reference")
VALUE = ("value", "val", "comment")
PACKAGE = ("package", "footprint", "pattern")
SIDE = ("layer", "side")
XCOL = ("pos-x", "posx", "x", "mid x", "center-x(mm)", "ref-x(mm)", "pos x")
YCOL = ("pos-y", "posy", "y", "mid y", "center-y(mm)", "ref-y(mm)", "pos y")


def _split(line):
    line = line.strip().lstrip("*#").strip()
    for sep in ("\t", ";", ","):
        if sep in line:
            return [c.strip().strip('"') for c in line.split(sep)]
    return line.split()


def _number(text):
    m = re.match(r"-?\d+(?:[.,]\d+)?", text.strip())
    return float(m.group(0).replace(",", ".")) if m else None


def read(path):
    try:
        text = open(path, "rb").read(4_000_000).decode("latin-1")
    except OSError:
        return []
    cols, out = None, []
    for line in text.splitlines():
        cells = _split(line)
        if cols is None:
            low = [c.lower() for c in cells]
            find = lambda names: next((low.index(n) for n in names if n in low), None)
            c = {"name": find(NAME), "x": find(XCOL), "y": find(YCOL)}
            if None not in c.values():
                c.update(value=find(VALUE), package=find(PACKAGE), side=find(SIDE))
                cols = c
            continue
        get = lambda k: cells[cols[k]] if cols[k] is not None and cols[k] < len(cells) else ""
        x, y = _number(get("x")), _number(get("y"))
        if x is None or y is None or not get("name"):
            continue
        side = "bottom" if get("side").lower().startswith(("b", "sol")) else "top"
        out.append({"name": get("name"), "value": get("value"), "package": get("package"),
                    "side": side, "x": x, "y": y})
    return out

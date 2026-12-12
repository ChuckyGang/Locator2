"""Picture boards: two photos or renders of a board plus a part list, and nothing else.

This is the simplest kind of board: components can be located on the
pictures, but there is no copper, so no nets, pads or traces. The upload is
the folder the older PHP component locator used:

    TopView.png, BottomView.png   pictures of each side (the bottom one as seen from the bottom)
    components.txt                Sprint Layout part list or KiCad .pos file
    config.inc.php                optional: image resolution and the offsets that line the list up

The offsets work as they did there: a part at (x, y) mm sits on the picture at
|x + x_correction + 0.25| mm from the left and |y + y_correction| mm from the top.
"""
import json
import re
import shutil
import struct
from pathlib import Path

from . import overrides, pnp

SIDES = {"top": "topview.png", "bottom": "bottomview.png"}
LIST_EXT = (".txt", ".csv", ".pos", ".mnt", ".xy", ".pnp")
MARK = 1.0          # mm, half the size of the square that marks a part
DEFAULT_DPI = 200


def find(src):
    """The picture files in an upload folder, {side: path}, or {} when it is not a picture board."""
    by_name = {f.name.lower(): f for f in Path(src).iterdir() if f.is_file()}
    return {side: by_name[name] for side, name in SIDES.items() if name in by_name}


def png_size(path):
    with open(path, "rb") as fh:
        head = fh.read(24)
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n" or head[12:16] != b"IHDR":
        raise ValueError(f"{Path(path).name} is not a PNG picture")
    return struct.unpack(">II", head[16:24])


def read_config(src):
    """Settings from the old locator's config.inc.php, as plain numbers. The file is only read, never run."""
    cfg = {"image_dpi": DEFAULT_DPI, "x_correction_top": 0.0, "y_correction_top": 0.0,
           "x_correction_bottom": 0.0, "y_correction_bottom": 0.0}
    for f in Path(src).iterdir():
        if f.name.lower() != "config.inc.php":
            continue
        text = f.read_bytes()[:200_000].decode("latin-1")
        text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)       # the comments repeat the names as examples
        for key in cfg:
            m = re.search(r"^\s*\$" + key + r"\s*=\s*['\"]?(-?\d+(?:\.\d+)?)", text, flags=re.M)
            if m:
                cfg[key] = float(m.group(1))
    if not 10 <= cfg["image_dpi"] <= 5000:
        cfg["image_dpi"] = DEFAULT_DPI
    return cfg


def build(src, out):
    """Write the viewer data for a picture board next to `out`, and return the summary for the caller."""
    src, out = Path(src), Path(out)
    pictures = find(src)
    cfg = read_config(src)
    mm = 25.4 / cfg["image_dpi"]
    images = {}
    for side, path in pictures.items():
        w, h = png_size(path)
        images[side] = [round(w * mm, 2), round(h * mm, 2)]
        shutil.copyfile(path, out.parent / f"{side}.png")
    for side in SIDES:
        if side not in pictures:
            (out.parent / f"{side}.png").unlink(missing_ok=True)

    rows = []
    for f in sorted(src.iterdir()):
        if f.suffix.lower() in LIST_EXT:
            rows = pnp.read(f)
            if len(rows) >= 2:
                break
    components, outside = [], 0
    for c in rows:
        side = c["side"]
        if side not in images:
            continue
        w, h = images[side]
        x = abs(c["x"] + cfg[f"x_correction_{side}"] + 0.25)
        y = abs(c["y"] + cfg[f"y_correction_{side}"])
        if x > w or y > h:
            outside += 1
        if side == "bottom":
            x = w - x               # the bottom picture is seen from the bottom; the board's own x runs the other way
        components.append({"n": c["name"], "v": c["value"], "p": c["package"], "s": "b" if side == "bottom" else "t",
                           "b": [round(x - MARK, 2), round(y - MARK, 2), round(x + MARK, 2), round(y + MARK, 2)], "a": 1})

    lost = overrides.apply_components(components, {}, overrides.load(out.parent))
    note = None
    if lost:
        note = f"{lost} hand-made name(s) no longer match a part and were left out."
    elif not rows:
        note = "No part list was found in the upload, so there is nothing to locate."
    elif outside:
        note = (f"{outside} of {len(components)} parts land outside their picture: "
                "check the resolution and offsets in config.inc.php.")
    width = max(w for w, _ in images.values())
    height = max(h for _, h in images.values())
    data = {"unit": "mm", "bbox": [0, 0, width, height], "silk": [], "protected": False, "nets": 0,
            "layers": [], "holes": [], "outline": [], "names": {}, "alts": {}, "parts": {},
            "components": components, "images": images}
    raw = json.dumps(data, separators=(",", ":")).encode()
    if str(out).endswith(".gz"):
        import gzip
        raw = gzip.compress(raw, 6)
    out.write_bytes(raw)
    return {"nets": 0, "layers": [], "holes": 0, "named": 0, "components": len(components), "note": note,
            "copper_layers": 0, "width": width, "height": height}

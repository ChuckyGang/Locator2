"""Names given by hand in the admin site: net names and component names, values and packages.

They are kept per board in names.json, outside the uploaded files, so they
survive reprocessing, and the file can be exported and imported again after a
board has been deleted and uploaded anew.

Net ids change whenever a board is processed, so a renamed net is remembered
by a point on its copper (x, y in the viewer's mm, and the layer; no layer
means a drilled hole). If nothing is found there any more, the net that
still carries the original name is taken instead. A component is remembered
by its original name and side, with its position as the fallback.
"""
import json
import re
from pathlib import Path

FILE = "names.json"
MAX_ENTRIES = 20000
MAX_NAME = 60


def empty():
    return {"version": 1, "nets": [], "components": []}


def text(value, limit=MAX_NAME):
    """A name as it may be stored: one line of printable text."""
    return re.sub(r"[\x00-\x1f\x7f]", "", str(value if value is not None else "")).strip()[:limit]


def number(value):
    value = float(value)
    if value != value or abs(value) > 1e6:
        raise ValueError("coordinate out of range")
    return round(value, 3)


def clean(raw):
    """Check an imported or stored names file and return it in canonical form. Raises ValueError."""
    if not isinstance(raw, dict) or not isinstance(raw.get("nets", []), list) \
            or not isinstance(raw.get("components", []), list):
        raise ValueError("not a Locator2 names file")
    if len(raw.get("nets", [])) + len(raw.get("components", [])) > MAX_ENTRIES:
        raise ValueError("too many entries")
    out = empty()
    try:
        for e in raw.get("nets", []):
            layer = e.get("layer")
            out["nets"].append({"x": number(e["x"]), "y": number(e["y"]),
                                "layer": text(layer, 20) if layer else None,
                                "was": text(e.get("was")), "name": text(e.get("name"))})
        for e in raw.get("components", []):
            was, name = text(e.get("was")), text(e.get("name"))
            if not was or not name:
                raise ValueError("a component entry has no name")
            c = {"was": was, "side": "b" if e.get("side") == "b" else "t",
                 "x": number(e.get("x", 0)), "y": number(e.get("y", 0)), "name": name,
                 "value": text(e.get("value"), 80), "package": text(e.get("package"), 80)}
            for k in ("was_value", "was_package"):
                if k in e:
                    c[k] = text(e[k], 80)
            out["components"].append(c)
    except (KeyError, TypeError, AttributeError) as e:
        raise ValueError(f"damaged names file ({e})")
    return out


def load(board_dir):
    try:
        return clean(json.loads((Path(board_dir) / FILE).read_text()))
    except (OSError, ValueError):
        return empty()


def save(board_dir, ov):
    path = Path(board_dir) / FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(ov, indent=1))
    tmp.replace(path)


def same_anchor(a, b):
    return abs(a["x"] - b["x"]) < 0.002 and abs(a["y"] - b["y"]) < 0.002 and (a.get("layer") or None) == (b.get("layer") or None)


def rename_in_parts(parts, old, new):
    if old == new:
        return
    for members in parts.values():
        for i, m in enumerate(members):
            if m == old:
                members[i] = new


def set_component(c, e, parts):
    """Put one stored entry onto a viewer component."""
    old = c["n"]
    c["o"] = e["was"]
    c["n"], c["v"], c["p"] = e["name"], e["value"], e["package"]
    rename_in_parts(parts, old, c["n"])


def find_component(components, key, side):
    return next((c for c in components if c.get("o", c["n"]) == key and c["s"] == side), None)


def apply_components(components, parts, ov):
    """Apply the stored component entries to freshly extracted components. Returns how many found no component."""
    lost = 0
    for e in ov["components"]:
        c = find_component(components, e["was"], e["side"])
        if c is None:           # renamed in the source files since: go by where it sits
            c = next((c for c in components if c["s"] == e["side"] and "o" not in c
                      and c["b"][0] <= e["x"] <= c["b"][2] and c["b"][1] <= e["y"] <= c["b"][3]), None)
        if c is None:
            lost += 1
            continue
        set_component(c, e, parts)
    return lost


# ---- single edits from the admin viewer, applied to the board's geometry data in place ----

def edit_net(data, ov, n, anchor, name, reset=False):
    """Rename net n (or undo that). Returns what the viewer needs to show the result."""
    key = str(int(n))
    names, renamed = data.setdefault("names", {}), data.setdefault("renamed", {})
    if not 0 < int(n) <= int(data.get("nets", 0)):
        raise ValueError("no such net")
    mark = renamed.get(key)
    if mark:
        anchor = mark
    else:
        anchor = {"x": number(anchor["x"]), "y": number(anchor["y"]),
                  "layer": text(anchor.get("layer"), 20) or None}
    entries = [e for e in ov["nets"] if same_anchor(e, anchor)]
    if reset:
        if mark:
            if mark.get("was"):
                names[key] = mark["was"]
            else:
                names.pop(key, None)
            del renamed[key]
        ov["nets"] = [e for e in ov["nets"] if e not in entries]
    else:
        name = text(name)
        was = mark["was"] if mark else names.get(key, "")
        for e in entries[1:]:
            ov["nets"].remove(e)
        entry = entries[0] if entries else None
        if entry is None:
            entry = {**anchor, "was": was}
            ov["nets"].append(entry)
        entry["name"] = name
        if name:
            names[key] = name
        else:
            names.pop(key, None)
        renamed[key] = {**anchor, "was": was}
    return {"name": names.get(key, ""), "renamed": renamed.get(key)}


def edit_component(data, ov, key, side, name="", value="", package="", reset=False):
    side = "b" if side == "b" else "t"
    c = find_component(data.get("components", []), key, side)
    if c is None:
        raise ValueError("no such component")
    parts = data.setdefault("parts", {})
    entry = next((e for e in ov["components"] if e["was"] == key and e["side"] == side), None)
    if reset:
        if entry:
            ov["components"].remove(entry)
            old = c["n"]
            c["n"], c["v"], c["p"] = entry["was"], entry.get("was_value", c["v"]), entry.get("was_package", c["p"])
            rename_in_parts(parts, old, c["n"])
        c.pop("o", None)
    else:
        name = text(name)
        if not name:
            raise ValueError("a component needs a name")
        if entry is None:
            entry = {"was": key, "side": side, "x": round((c["b"][0] + c["b"][2]) / 2, 3),
                     "y": round((c["b"][1] + c["b"][3]) / 2, 3), "was_value": c["v"], "was_package": c["p"]}
            ov["components"].append(entry)
        entry.update(name=name, value=text(value, 80), package=text(package, 80))
        set_component(c, entry, parts)
    return {"n": c["n"], "v": c["v"], "p": c["p"], "o": c.get("o")}

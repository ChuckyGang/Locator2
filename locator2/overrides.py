"""Names given by hand in the admin site: net names, component names, values and packages,
pin numbers, and parts added by hand from pads.

They are kept per board in names.json, outside the uploaded files, so they
survive reprocessing, and the file can be exported and imported again after a
board has been deleted and uploaded anew.

Net ids change whenever a board is processed, so a renamed net is remembered
by a point on its copper (x, y in the viewer's mm, and the layer; no layer
means a drilled hole). If nothing is found there any more, the net that
still carries the original name is taken instead. A component is remembered
by its original name and side, with its position as the fallback.

A pin number given by hand is remembered by its part (original name and side)
and the pad's centre; an empty number takes a pin number away. A part added by
hand has a name, value, package, side and box; its pads are its pin entries.
"""
import json
import re
from pathlib import Path
from .files import replace_file

FILE = "names.json"
MAX_ENTRIES = 20000
MAX_NAME = 60


def empty():
    return {"version": 1, "nets": [], "components": [], "pins": [], "added": []}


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
    if not isinstance(raw.get("pins", []), list) or not isinstance(raw.get("added", []), list):
        raise ValueError("not a Locator2 names file")
    if sum(len(raw.get(k, [])) for k in ("nets", "components", "pins", "added")) > MAX_ENTRIES:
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
        for e in raw.get("pins", []):
            part = text(e.get("part"))
            if not part:
                raise ValueError("a pin entry has no part")
            out["pins"].append({"part": part, "side": "b" if e.get("side") == "b" else "t",
                                "x": number(e["x"]), "y": number(e["y"]), "pin": text(e.get("pin"), 10),
                                "was": text(e.get("was"), 10)})
        for e in raw.get("added", []):
            name = text(e.get("name"))
            if not name:
                raise ValueError("an added part has no name")
            out["added"].append({"name": name, "value": text(e.get("value"), 80), "package": text(e.get("package"), 80),
                                 "side": "b" if e.get("side") == "b" else "t", "b": [number(v) for v in e["b"]][:4]})
    except (KeyError, TypeError, AttributeError) as e:
        raise ValueError(f"damaged names file ({e})")
    return out


def load(board_dir):
    try:
        return clean(json.loads((Path(board_dir) / FILE).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return empty()


def save(board_dir, ov):
    path = Path(board_dir) / FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(ov, indent=1), encoding="utf-8")
    replace_file(tmp, path)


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


# ---- pin numbers and parts added by hand ----

PIN_NEAR = 0.25         # mm: a pin given by hand replaces the part's own pin this close to it


def _key(c):
    return c.get("o", c["n"])


def _pad_net(data, x, y):
    """The net of the pad under a point (screen axes, mm), from the published pads; 0 if none."""
    for layer in data.get("layers", []):
        for px, py, w, h, n in layer.get("pads", []):
            if abs(px - x) <= w / 2 + 0.01 and abs(py - y) <= h / 2 + 0.01:
                return n
    return 0


def _join_nets(data, c):
    """List a part in data["parts"] under the nets its pins sit on (added parts have no other way in)."""
    parts = data["parts"]
    for x, y, _ in c.get("pins", []):
        n = _pad_net(data, x, y)
        if n:
            members = parts.setdefault(str(n), [])
            if c["n"] not in members:
                members.append(c["n"])


def _set_pin(c, e):
    pins = c.setdefault("pins", [])
    best = _near_pin(c, e["x"], e["y"])
    if best:
        pins.remove(best)
    if e["pin"]:
        pins.append([e["x"], e["y"], e["pin"]])
    pins.sort(key=lambda p: [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", p[2])])
    if not pins:
        del c["pins"]


def _added_entry(a):
    return {"n": a["name"], "v": a["value"], "p": a["package"], "s": a["side"], "b": list(a["b"]), "h": 1}


def add_parts(components, ov):
    """Put the parts added by hand among freshly extracted components (before renames are applied)."""
    for a in ov.get("added", []):
        if not any(c["n"] == a["name"] and c["s"] == a["side"] for c in components):
            components.append(_added_entry(a))


def apply_pins(data, ov):
    """Put hand-given pin numbers on a freshly processed board, and added parts on their nets. Returns how many found no part."""
    data["parts"] = {str(k): v for k, v in (data.get("parts") or {}).items()}
    comps, lost = data.get("components", []), 0
    for e in ov.get("pins", []):
        c = next((c for c in comps if _key(c) == e["part"] and c["s"] == e["side"]), None)
        if c is None:
            lost += 1
            continue
        _set_pin(c, e)
    for c in comps:
        if c.get("h"):
            _join_nets(data, c)
    return lost


def _near_pin(c, x, y):
    near = [p for p in c.get("pins", []) if abs(p[0] - x) <= PIN_NEAR and abs(p[1] - y) <= PIN_NEAR]
    return min(near, key=lambda p: (p[0] - x) ** 2 + (p[1] - y) ** 2) if near else None


def edit_pins(data, ov, part, side, pads, reset=False):
    """Set pin numbers of one part: pads = [[x, y, pin], ...]; an empty pin takes it away.
    With reset, the pads get back the numbers they had before they were changed by hand."""
    side = "b" if side == "b" else "t"
    c = next((c for c in data.get("components", []) if _key(c) == part and c["s"] == side), None)
    if c is None:
        raise ValueError(f"no part “{part}” on this side")
    if not isinstance(pads, list) or not pads or len(pads) > 2000:
        raise ValueError("no pads given")
    for pad in pads:
        x, y, pin = number(pad[0]), number(pad[1]), text(pad[2] if len(pad) > 2 else "", 10)
        e = next((o for o in ov["pins"] if o["part"] == part and o["side"] == side
                  and abs(o["x"] - x) < 0.002 and abs(o["y"] - y) < 0.002), None)
        if reset:
            if e is not None:
                ov["pins"].remove(e)
                _set_pin(c, {**e, "pin": e.get("was", "")})
            continue
        if e is None:
            old = _near_pin(c, x, y)
            e = {"part": part, "side": side, "x": x, "y": y, "pin": pin, "was": old[2] if old else ""}
            ov["pins"].append(e)
        e["pin"] = pin
        _set_pin(c, e)
    data["parts"] = {str(k): v for k, v in (data.get("parts") or {}).items()}
    if c.get("h"):
        _join_nets(data, c)
    return {"pins": c.get("pins", []), "set": [[o["x"], o["y"]] for o in ov["pins"] if o["part"] == part and o["side"] == side]}


def add_part(data, ov, name, value, package, side, box, pads):
    """A new part made from pads picked in the viewer: name, value, package, side, box and numbered pads."""
    name, side = text(name), "b" if side == "b" else "t"
    if not name:
        raise ValueError("the part needs a name")
    if any(c["n"] == name for c in data.get("components", [])):
        raise ValueError(f"there is a part named “{name}” already")
    a = {"name": name, "value": text(value, 80), "package": text(package, 80), "side": side,
         "b": [number(v) for v in box][:4]}
    if len(a["b"]) != 4:
        raise ValueError("bad box")
    ov["added"].append(a)
    c = _added_entry(a)
    data.setdefault("components", []).append(c)
    edit_pins(data, ov, name, side, pads)
    return c


def remove_part(data, ov, name, side):
    """Take a part added by hand away again, with its pins and any rename of it."""
    side = "b" if side == "b" else "t"
    if not any(a["name"] == name and a["side"] == side for a in ov["added"]):
        raise ValueError("only parts added by hand can be removed")
    ov["added"] = [a for a in ov["added"] if not (a["name"] == name and a["side"] == side)]
    ov["pins"] = [e for e in ov["pins"] if not (e["part"] == name and e["side"] == side)]
    gone = [c for c in data.get("components", []) if _key(c) == name and c["s"] == side]
    ov["components"] = [e for e in ov["components"] if not (e["was"] == name and e["side"] == side)]
    data["components"] = [c for c in data.get("components", []) if c not in gone]
    for c in gone:
        for members in (data.get("parts") or {}).values():
            if c["n"] in members:
                members.remove(c["n"])
    return {"removed": name}

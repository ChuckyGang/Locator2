"""Data directory, database and board processing shared by both apps."""
import gzip
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from . import overrides      # boardview and ipc356 load numpy and shapely: imported where used, for a quick start
from .files import replace_file

DATA = Path(os.environ.get("LOCATOR2_DATA", "./var")).resolve()
# Local mode (the Windows program, python -m locator2.local): one person on their own PC, both sites
# on 127.0.0.1 only. There is nobody to hide boards from: every ready board shows on the normal site.
LOCAL = os.environ.get("LOCATOR2_LOCAL") == "1"
BOARDS = DATA / "boards"
DB_PATH = DATA / "locator2.db"

MAX_FILES = 200
MAX_UNPACKED = 300 * 1024 * 1024        # bytes, whole archive unpacked
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS boards (
    slug     TEXT PRIMARY KEY,
    title    TEXT NOT NULL,
    status   TEXT NOT NULL,              -- processing | ready | failed
    error    TEXT,
    public   INTEGER NOT NULL DEFAULT 0,  -- 0 hidden, 1 public, 2 secret: only with its share_key
    nets     INTEGER,
    holes    INTEGER,
    layers   TEXT,                       -- JSON list of layer names
    width    REAL,
    height   REAL,
    created  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


# columns added after the first release: name -> definition
ADDED_COLUMNS = {"named": "INTEGER", "components": "INTEGER", "note": "TEXT",
                 "protected": "INTEGER NOT NULL DEFAULT 0", "copper_layers": "INTEGER",
                 "url": "TEXT", "description": "TEXT",
                 # imported from a repair export: published data only, no source files, cannot be reprocessed
                 "sealed": "INTEGER NOT NULL DEFAULT 0",
                 "schematic_url": "TEXT", "schematic_name": "TEXT",
                 "share_key": "TEXT",          # the key in a secret board's link
                 # visitors may download the board as an export, so it can live on at other sites
                 "downloadable": "INTEGER NOT NULL DEFAULT 0",
                 # how often the board was opened in the public viewer (a count only, nothing about who)
                 "opens": "INTEGER NOT NULL DEFAULT 0",
                 # how often visitors downloaded it (its Download link), also a count only
                 "downloads": "INTEGER NOT NULL DEFAULT 0"}


def clean_url(url):
    """A project link as typed in the admin: only http(s) links are kept, anything else becomes empty."""
    url = (url or "").strip()[:500]
    return url if re.match(r"https?://[^\s]+$", url, re.I) else ""


def clean_description(text):
    return " ".join((text or "").split())[:300]


def db():
    DATA.mkdir(parents=True, exist_ok=True)
    BOARDS.mkdir(exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    have = {r["name"] for r in con.execute("PRAGMA table_info(boards)")}
    for col, definition in ADDED_COLUMNS.items():
        if col not in have:
            con.execute(f"ALTER TABLE boards ADD COLUMN {col} {definition}")
    return con


def count_open(slug):
    with db() as con:
        con.execute("UPDATE boards SET opens = opens + 1 WHERE slug=?", (slug,))


def count_download(slug):
    with db() as con:
        con.execute("UPDATE boards SET downloads = downloads + 1 WHERE slug=?", (slug,))


# ---- settings: admin password and session secret ----

def get_setting(key):
    with db() as con:
        row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def set_setting(key, value):
    with db() as con:
        con.execute("INSERT INTO settings(key,value) VALUES(?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def session_secret():
    s = get_setting("session_secret")
    if not s:
        s = secrets.token_hex(32)
        set_setting("session_secret", s)
    return s


# The viewer's colour themes, as named in web/index.html (THEMES): keep the two lists alike.
THEMES = ("Classic", "Green", "Grey", "Blue", "Light")
SITE_DEFAULTS = {"heading": "Locator2", "intro": "Pick a board to follow its nets and find its parts.",
                 "theme": "Classic"}


def site_settings():
    """What the public site shows on its front page, and the colours visitors start with."""
    out = {k: get_setting("site_" + k) or v for k, v in SITE_DEFAULTS.items()}
    if out["theme"] not in THEMES:
        out["theme"] = SITE_DEFAULTS["theme"]
    return out


def set_password(password):
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=2**26)
    set_setting("admin_password", salt.hex() + ":" + h.hex())


def check_password(password):
    stored = get_setting("admin_password")
    if not stored:
        return False
    salt, h = (bytes.fromhex(x) for x in stored.split(":"))
    got = hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=2**26)
    return hmac.compare_digest(got, h)


# ---- boards ----

def slugify(text):
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:63]
    return s or "board"


def list_boards(public_only=False):
    q = "SELECT * FROM boards"
    if public_only:
        q += " WHERE status='ready'" if LOCAL else " WHERE public=1 AND status='ready'"
    with db() as con:
        return [dict(r) for r in con.execute(q + " ORDER BY title COLLATE NOCASE")]


def get_board(slug):
    with db() as con:
        row = con.execute("SELECT * FROM boards WHERE slug=?", (slug,)).fetchone()
    return dict(row) if row else None


def geometry_path(slug):
    return BOARDS / slug / "geometry.json.gz"


def thumb_path(slug):
    return BOARDS / slug / "thumb.png"


def silk_path(slug):
    return BOARDS / slug / "silk.json.gz"


def read_geometry(slug):
    with gzip.open(geometry_path(slug), "rt", encoding="utf-8") as fh:
        return json.load(fh)


def write_geometry(slug, data):
    out = geometry_path(slug)
    tmp = out.with_suffix(".edit.gz")
    tmp.write_bytes(gzip.compress(json.dumps(data, separators=(",", ":")).encode(), 6))
    replace_file(tmp, out)
    with db() as con:
        con.execute("UPDATE boards SET named=? WHERE slug=?", (len(data.get("names", {})), slug))


# ---- a picture of the board for the board list, and its schematics, both given by hand ----

MAX_PICTURE = 8 * 1024 * 1024
MAX_SCHEMATIC = 60 * 1024 * 1024
FILE_TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp", "pdf": "application/pdf"}


def sniff(head):
    """The kind of an uploaded file from its first bytes, or None."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head.startswith(b"%PDF-"):
        return "pdf"
    return None


def _given_file(slug, stem):
    for kind in FILE_TYPES:
        path = BOARDS / slug / f"{stem}.{kind}"
        if path.exists():
            return path
    return None


def picture_file(slug):
    return _given_file(slug, "picture")


def schematic_file(slug):
    return _given_file(slug, "schematic")


def schematic_pdf(slug):
    path = schematic_file(slug)
    return path if path is not None and path.suffix == ".pdf" else None


def _save_given(slug, stem, data, allowed, limit, what):
    kind = sniff(data[:16])
    if kind not in allowed:
        raise ValueError(f"the {what} must be a " + " or ".join(k.upper() for k in allowed) + " file")
    if len(data) > limit:
        raise ValueError(f"the {what} is larger than {limit // (1024 * 1024)} MB")
    old = _given_file(slug, stem)
    tmp = BOARDS / slug / f"{stem}.upload"
    tmp.write_bytes(data)
    if old is not None:
        old.unlink()
    replace_file(tmp, BOARDS / slug / f"{stem}.{kind}")


def save_picture(slug, data):
    _save_given(slug, "picture", data, ("png", "jpg", "webp"), MAX_PICTURE, "picture")


def save_schematic(slug, data, filename=""):
    _save_given(slug, "schematic", data, ("pdf", "png", "jpg", "webp"), MAX_SCHEMATIC, "schematic")
    name = re.sub(r"[^A-Za-z0-9._ -]", "_", Path(filename or "").name)[:100]
    with db() as con:
        con.execute("UPDATE boards SET schematic_name=? WHERE slug=?", (name or None, slug))
    schematic_index(slug, rebuild=True)


def remove_given(slug, stem):
    path = _given_file(slug, stem)
    if path is not None:
        path.unlink()
    if stem == "schematic":
        (BOARDS / slug / SCHEMATIC_INDEX).unlink(missing_ok=True)
        with db() as con:
            con.execute("UPDATE boards SET schematic_name=NULL WHERE slug=?", (slug,))


def schematic_link(b, prefix="api/boards/"):
    """Where the Schematics button points: the uploaded file, else the link given, else nothing."""
    if schematic_file(b["slug"]) is not None:
        return f"{prefix}{b['slug']}/schematic"
    return b.get("schematic_url") or ""


SCHEMATIC_INDEX = "schematic-index.json"


def schematic_index(slug, rebuild=False):
    """The file telling where the part names are printed in the board's schematic PDF (see schindex.py):
    made when the PDF is uploaded, or the first time it is asked for. None when there is no PDF."""
    pdf = schematic_pdf(slug)
    out = BOARDS / slug / SCHEMATIC_INDEX
    if pdf is None:
        out.unlink(missing_ok=True)
        return None
    if rebuild or not out.exists() or out.stat().st_mtime < pdf.stat().st_mtime:
        from . import schindex
        try:
            idx = schindex.build(pdf)
        except Exception as e:          # a PDF it cannot read: no parts to show, the file itself still opens
            idx = {"pages": [], "refs": {}, "error": str(e)[:200]}
        tmp = out.with_name(f"{out.name}.{secrets.token_hex(4)}")      # two visitors may build it at once
        tmp.write_text(json.dumps(idx, separators=(",", ":")), encoding="utf-8")
        replace_file(tmp, out)
    return out


def _export_given(slug, z, manifest):
    """Put the hand-given picture and schematic in an export, both kinds."""
    b = get_board(slug)
    manifest["schematic_url"] = b["schematic_url"] or ""
    manifest["schematic_name"] = b["schematic_name"] or ""
    for path in (picture_file(slug), schematic_file(slug)):
        if path is not None:
            z.write(path, path.name)


def _import_given(slug, z, manifest):
    names = set(z.namelist())
    for kind in FILE_TYPES:         # a file that does not pass is left out, the board still comes in
        try:
            if f"picture.{kind}" in names and z.getinfo(f"picture.{kind}").file_size <= MAX_PICTURE:
                save_picture(slug, z.read(f"picture.{kind}"))
            if f"schematic.{kind}" in names and z.getinfo(f"schematic.{kind}").file_size <= MAX_SCHEMATIC:
                save_schematic(slug, z.read(f"schematic.{kind}"), str(manifest.get("schematic_name") or ""))
        except ValueError:
            pass
    with db() as con:
        con.execute("UPDATE boards SET schematic_url=? WHERE slug=?", (clean_url(manifest.get("schematic_url")) or None, slug))


def image_path(slug, side):
    """The picture of one side of a picture board (side is 'top' or 'bottom')."""
    return BOARDS / slug / f"{side}.png"


def unpack_zip(fileobj, dest):
    """Unpack an uploaded archive flat into dest, refusing anything suspicious."""
    dest.mkdir(parents=True)
    # A bare KiCad board file instead of an archive
    head = fileobj.read(64)
    fileobj.seek(0)
    if head.lstrip().startswith(b"(kicad_pcb"):
        with open(dest / "board.kicad_pcb", "wb") as out:
            shutil.copyfileobj(fileobj, out)
        return
    if head.startswith(b"\x06\x33\xaa\xff"):
        # A bare Sprint Layout file: the whole board is in it
        with open(dest / "board.lay6", "wb") as out:
            shutil.copyfileobj(fileobj, out)
        return
    if not head.startswith(b"PK"):
        # A bare boardview file: a board of pads, parts and nets
        with open(dest / "board.brd", "wb") as out:
            shutil.copyfileobj(fileobj, out)
        from . import boardview
        if not boardview.looks_like(dest / "board.brd"):
            raise ValueError("not a zip archive, KiCad board, Sprint Layout file or boardview file")
        return
    with zipfile.ZipFile(fileobj) as z:
        infos = [i for i in z.infolist() if not i.is_dir()]
        # A zipped KiCad project: only the board files are wanted, not libraries, 3D models or backups
        boards = [i for i in infos if i.filename.lower().endswith(".kicad_pcb")
                  and "-backups/" not in i.filename.replace("\\", "/").lower()]
        if boards:
            infos = boards
        extract_flat(z, infos, dest)


def extract_flat(z, infos, dest):
    """Copy archive members into dest without their folders, under safe names, within the size limits."""
    if len(infos) > MAX_FILES:
        raise ValueError(f"archive has more than {MAX_FILES} files")
    if sum(i.file_size for i in infos) > MAX_UNPACKED:
        raise ValueError("archive is too large when unpacked")
    seen = set()
    for i in infos:
        name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(i.filename.replace("\\", "/")).name)
        if not name or name.startswith(".") or name.lower() in seen:
            continue
        seen.add(name.lower())
        with z.open(i) as src, open(dest / name, "wb") as out:
            shutil.copyfileobj(src, out)


def save_lay6(slug, fileobj, filename="board.lay6"):
    """Store a Sprint Layout file, an IPC-D-356 netlist or a boardview next to the gerbers, replacing any
    earlier file of the same kind. Each names the nets and places the parts; a Sprint Layout file wins."""
    src = BOARDS / slug / "src"
    tmp = src / ".upload.tmp"
    with open(tmp, "wb") as out:
        shutil.copyfileobj(fileobj, out)
    from . import boardview, ipc356
    if filename.lower().endswith(".lay6"):
        same, target = (lambda f: f.suffix.lower() == ".lay6"), "board.lay6"
    elif boardview.looks_like(tmp):
        same, target = boardview.looks_like, "board.brd"
    else:
        same, target = (lambda f: f.suffix.lower() in ipc356.SUFFIXES or ipc356.looks_like(f)), "board.ipc"
    for old in src.iterdir():
        if old.is_file() and old != tmp and same(old):
            old.unlink()
    replace_file(tmp, src / target)


def netlist(slug):
    """An IPC-D-356A netlist of what the board publishes, as text."""
    from . import ipc356
    b = get_board(slug)
    data = json.loads(gzip.decompress(geometry_path(slug).read_bytes()))
    return ipc356.write(data, b["title"], b["copper_layers"] or 0)


def boardview_file(slug):
    """An OpenBoardView (.brd) file of what the board publishes, as text. Needs the board's parts."""
    from . import boardview
    return boardview.write(json.loads(gzip.decompress(geometry_path(slug).read_bytes())))


def create_board(title, fileobj, lay6_file=None, protected=False, url="", description="", lay6_name="board.lay6"):
    """Store an uploaded gerber zip, KiCad project or board file, or picture-locator zip, and start processing it. Returns the slug."""
    base = slugify(title)
    slug, n = base, 2
    while get_board(slug) or (BOARDS / slug).exists():
        slug, n = f"{base[:60]}-{n}", n + 1
    try:
        unpack_zip(fileobj, BOARDS / slug / "src")
        if lay6_file is not None:
            save_lay6(slug, lay6_file, lay6_name)
    except Exception:
        shutil.rmtree(BOARDS / slug, ignore_errors=True)
        raise
    with db() as con:
        con.execute("INSERT INTO boards(slug,title,status,created,protected,public,url,description) "
                    "VALUES(?,?,?,?,?,0,?,?)",
                    (slug, title, "processing", datetime.now(timezone.utc).isoformat(timespec="seconds"),
                     1 if protected else 0, clean_url(url), clean_description(description)))
    start_processing(slug)
    return slug


# ---- whole boards moved between Locator2 sites ----
# An export is a zip: locator2-board.json (title, link, description, switches), names.json
# (the names given by hand) and src/ (the files the board was made from). The importing site
# processes the board itself, so it is not tied to the extractor version that made the export.

MANIFEST = "locator2-board.json"
EXPORT_FORMAT = "locator2-board"
NOTE = "README.txt"         # for people who open the zip; imports leave it alone

NOTE_SOURCE = """{title}
Exported from a Locator2 site on {date}.

NOT FOR PCB MANUFACTURE

The Gerber and other board files in src/ are here so the board can be shown in
Locator2, a viewer for following nets and finding parts. They were not made or
checked for making boards. They may have been converted from other formats,
redrawn or patched to make the nets come out right, and can have missing or
wrong traces, clearances, planes or holes. Do not order PCBs from them.

To use this file, import it on a Locator2 site: Admin > Import a board.
"""

NOTE_REPAIR = """{title}
Exported from a Locator2 site on {date}.

This is repair data for Locator2, a viewer for following nets and finding
parts: pads, holes, silkscreen and net and part names only. It has no traces
and no Gerber files, and is not meant for making boards.

To use this file, import it on a Locator2 site: Admin > Import a board.
"""


def _note(z, text, manifest):
    z.writestr(NOTE, text.format(title=manifest["title"], date=manifest["exported"][:10]).replace("\n", "\r\n"))


def export_board(slug, fileobj):
    """Write the export zip of a board to an open binary file."""
    b = get_board(slug)
    src = BOARDS / slug / "src"
    if b["sealed"]:
        raise ValueError("this board came from a repair export and has no source files; it can only be exported for repair")
    manifest = {"format": EXPORT_FORMAT, "version": 1, "kind": "source",
                "exported": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "title": b["title"], "url": b["url"] or "", "description": b["description"] or "",
                "protected": bool(b["protected"]), "public": b["public"] == 1}
    with zipfile.ZipFile(fileobj, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        _export_given(slug, z, manifest)
        z.writestr(MANIFEST, json.dumps(manifest, indent=1))
        _note(z, NOTE_SOURCE, manifest)
        names = BOARDS / slug / overrides.FILE
        if names.exists():
            z.write(names, overrides.FILE)
        for f in sorted(src.iterdir()):
            if f.is_file():
                z.write(f, "src/" + f.name)


def import_board(fileobj):
    """Add a board from an export zip, with its names, and start processing it. Returns the slug."""
    try:
        z = zipfile.ZipFile(fileobj)
    except zipfile.BadZipFile:
        raise ValueError("not a zip file")
    with z:
        try:
            manifest = json.loads(z.read(MANIFEST).decode("utf-8"))
        except KeyError:
            raise ValueError("not a Locator2 board export (no locator2-board.json in it)")
        if not isinstance(manifest, dict) or manifest.get("format") != EXPORT_FORMAT:
            raise ValueError("not a Locator2 board export")
        if manifest.get("version") != 1:
            raise ValueError(f"export version {manifest.get('version')} is not known to this site; update Locator2")
        title = " ".join(str(manifest.get("title") or "").split())[:120] or "Imported board"
        kind = manifest.get("kind", "source")
        if kind == "repair":
            return import_repair(z, manifest, title)
        if kind != "source":
            raise ValueError(f"unknown kind of export: {kind}")
        ov = None
        if overrides.FILE in z.namelist():
            ov = overrides.clean(json.loads(z.read(overrides.FILE).decode("utf-8")))
        infos = [i for i in z.infolist() if not i.is_dir() and i.filename.startswith("src/")]
        if not infos:
            raise ValueError("the export holds no board files")
        slug = unique_slug(title)
        try:
            (BOARDS / slug / "src").mkdir(parents=True)
            extract_flat(z, infos, BOARDS / slug / "src")
            if ov is not None:
                overrides.save(BOARDS / slug, ov)
        except Exception:
            shutil.rmtree(BOARDS / slug, ignore_errors=True)
            raise
        with db() as con:
            con.execute("INSERT INTO boards(slug,title,status,created,protected,public,url,description) "
                        "VALUES(?,?,?,?,?,?,?,?)",
                        (slug, title, "processing", datetime.now(timezone.utc).isoformat(timespec="seconds"),
                         1 if manifest.get("protected") else 0, 0,
                         clean_url(manifest.get("url")), clean_description(manifest.get("description"))))
        _import_given(slug, z, manifest)
    start_processing(slug)
    return slug


# ---- repair exports: what the public site shows of a pads-only board, and nothing else ----
# No Gerbers, layout or board files: traces, pours, vias and inner layers are not in the file at all,
# so the site that imports it cannot show them, whatever it is told. The imported board is "sealed":
# names can still be edited, but it cannot be reprocessed or switched to full copper.

REPAIR_FILES = ("geometry.json.gz", "silk.json.gz", "thumb.png")


def unique_slug(title):
    base = slugify(title)
    slug, n = base, 2
    while get_board(slug) or (BOARDS / slug).exists():
        slug, n = f"{base[:60]}-{n}", n + 1
    return slug


def is_pads_only(path):
    try:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return json.load(fh).get("protected") is True
    except (OSError, ValueError):
        return False


def run_extract(src, out, silk_out, pads_only):
    """Run the extractor in its own process; returns its summary. Hand-made names are read from out's folder."""
    # UTF-8 mode: files are read as UTF-8 as on Linux, also on Windows (whose default is cp1252).
    # In the Windows program sys.executable is Locator2.exe itself, which runs the extractor when
    # started this way (see locator2.local).
    r = subprocess.run([sys.executable, "-m", "locator2.extract", str(src), str(out), str(silk_out),
                        *(["pads-only"] if pads_only else [])],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800,
                       env={**os.environ, "PYTHONUTF8": "1"})
    if r.returncode != 0:
        # The last line says what went wrong; the Windows program adds a line of its own after it.
        lines = [l for l in r.stderr.strip().splitlines() if not l.startswith("[PYI-")]
        raise RuntimeError((lines or ["extraction failed"])[-1])
    return json.loads(r.stdout.strip().splitlines()[-1])


def export_repair(slug, fileobj):
    """Write a repair export of a board: pads, holes, outline, silkscreen, names and parts, no traces.

    A board shown with full copper is extracted again in pads-only mode for this; that takes as long as
    processing it. A protected board's published file is used as it is, once checked to be pads-only."""
    b = get_board(slug)
    if b["status"] != "ready":
        raise ValueError("the board is still being processed")
    if not b["copper_layers"]:
        raise ValueError("a pictures-only board has no copper to hide: use the normal export")
    bdir = BOARDS / slug
    work = None
    try:
        geometry = geometry_path(slug)
        files = {"geometry.json.gz": geometry, "silk.json.gz": silk_path(slug), "thumb.png": thumb_path(slug)}
        if not is_pads_only(geometry):
            work = Path(tempfile.mkdtemp(prefix="export-", dir=DATA))
            if (bdir / overrides.FILE).exists():
                shutil.copy(bdir / overrides.FILE, work / overrides.FILE)
            run_extract(bdir / "src", work / "geometry.tmp.gz", work / "silk.tmp.gz", pads_only=True)
            files = {"geometry.json.gz": work / "geometry.tmp.gz", "silk.json.gz": work / "silk.tmp.gz",
                     "thumb.png": work / "thumb.tmp.png"}
        if not is_pads_only(files["geometry.json.gz"]):        # never let full copper out by mistake
            raise RuntimeError("the pads-only data could not be made")
        manifest = {"format": EXPORT_FORMAT, "version": 1, "kind": "repair",
                    "exported": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "title": b["title"], "url": b["url"] or "", "description": b["description"] or "",
                    "public": b["public"] == 1, "copper_layers": b["copper_layers"] or 0}
        with zipfile.ZipFile(fileobj, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            _export_given(slug, z, manifest)
            z.writestr(MANIFEST, json.dumps(manifest, indent=1))
            _note(z, NOTE_REPAIR, manifest)
            if (bdir / overrides.FILE).exists():
                z.write(bdir / overrides.FILE, overrides.FILE)
            for name, path in files.items():
                if path.exists():
                    z.write(path, name, compress_type=zipfile.ZIP_STORED if name.endswith(".gz") else None)
    finally:
        if work is not None:
            shutil.rmtree(work, ignore_errors=True)


def export_download(slug, fileobj):
    """The export a visitor downloads when the board allows it: what the site shows, nothing more.
    A board shown with full copper gives its full export; a protected or sealed board only a repair
    export made from its published pads-only file. Returns the file name to offer."""
    b = get_board(slug)
    if b["status"] != "ready":
        raise ValueError("the board is being processed; try again in a moment")
    if b["sealed"] or (b["protected"] and b["copper_layers"]):
        if not is_pads_only(geometry_path(slug)):       # just switched to protected: wait for the new file
            raise ValueError("the board is being processed; try again in a moment")
        export_repair(slug, fileobj)
        return f"{slug}.repair.locator2.zip"
    export_board(slug, fileobj)
    return f"{slug}.locator2.zip"


def import_repair(z, manifest, title):
    names = set(z.namelist())
    if "geometry.json.gz" not in names:
        raise ValueError("the repair export holds no board data")
    for name in REPAIR_FILES:
        if name in names and z.getinfo(name).file_size > MAX_UNPACKED:
            raise ValueError("the repair export is too large")
    try:
        data = json.loads(gzip.decompress(z.read("geometry.json.gz")).decode("utf-8"))
    except (OSError, ValueError, EOFError):
        raise ValueError("the board data in the export is damaged")
    if not isinstance(data, dict) or data.get("protected") is not True or not isinstance(data.get("layers"), list) \
            or not isinstance(data.get("bbox"), list) or len(data["bbox"]) != 4:
        raise ValueError("the board data in the export is not a pads-only board")
    ov = overrides.clean(json.loads(z.read(overrides.FILE).decode("utf-8"))) if overrides.FILE in names else None
    slug = unique_slug(title)
    bdir = BOARDS / slug
    try:
        bdir.mkdir(parents=True)
        for name in REPAIR_FILES:
            if name in names:
                (bdir / name).write_bytes(z.read(name))
        if ov is not None:
            overrides.save(bdir, ov)
    except Exception:
        shutil.rmtree(bdir, ignore_errors=True)
        raise
    x0, y0, x1, y1 = (float(v) for v in data["bbox"])
    try:
        copper = max(0, min(64, int(manifest.get("copper_layers") or 0)))
    except (TypeError, ValueError):
        copper = 0
    with db() as con:
        con.execute("INSERT INTO boards(slug,title,status,created,protected,sealed,public,url,description,"
                    "nets,holes,layers,width,height,named,components,copper_layers,note) "
                    "VALUES(?,?,'ready',?,1,1,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (slug, title, datetime.now(timezone.utc).isoformat(timespec="seconds"),
                     0,
                     clean_url(manifest.get("url")), clean_description(manifest.get("description")),
                     int(data.get("nets") or 0), len(data.get("holes") or []),
                     json.dumps([str(l.get("name", "")) for l in data["layers"] if isinstance(l, dict)]),
                     round(x1 - x0, 2), round(y1 - y0, 2), len(data.get("names") or {}),
                     len(data.get("components") or []), copper or len(data["layers"]),
                     "Imported from a repair export: pads only, no source files."))
    _import_given(slug, z, manifest)
    return slug


def start_processing(slug):
    b = get_board(slug)
    if b and b["sealed"]:
        return          # nothing to process from: the board came as published data only
    with db() as con:
        con.execute("UPDATE boards SET status='processing', error=NULL WHERE slug=?", (slug,))
    threading.Thread(target=_process, args=(slug,), daemon=True).start()


def _process(slug):
    out = geometry_path(slug)
    tmp = out.with_suffix(".tmp.gz")
    silk_tmp = BOARDS / slug / "silk.tmp.gz"
    thumb_tmp = BOARDS / slug / "thumb.tmp.png"
    try:
        # A protected board gets a pads-only file; the full copper is never written to the public data.
        info = run_extract(BOARDS / slug / "src", tmp, silk_tmp, pads_only=bool(get_board(slug)["protected"]))
        replace_file(tmp, out)
        if thumb_tmp.exists():
            replace_file(thumb_tmp, thumb_path(slug))
        if silk_tmp.exists():
            replace_file(silk_tmp, silk_path(slug))
        else:
            silk_path(slug).unlink(missing_ok=True)
        with db() as con:
            con.execute("UPDATE boards SET status='ready', error=NULL, nets=?, holes=?, layers=?, width=?, height=?, "
                        "named=?, components=?, note=?, copper_layers=? WHERE slug=?",
                        (info["nets"], info["holes"], json.dumps(info["layers"]), info["width"], info["height"],
                         info["named"], info["components"], info["note"], info["copper_layers"], slug))
    except Exception as e:
        tmp.unlink(missing_ok=True)
        silk_tmp.unlink(missing_ok=True)
        thumb_tmp.unlink(missing_ok=True)
        with db() as con:
            con.execute("UPDATE boards SET status='failed', error=? WHERE slug=?", (str(e)[:500], slug))


def delete_board(slug):
    if not SLUG_RE.match(slug):
        return
    with db() as con:
        con.execute("DELETE FROM boards WHERE slug=?", (slug,))
    shutil.rmtree(BOARDS / slug, ignore_errors=True)


def update_board(slug, title=None, public=None, protected=None, url=None, description=None, schematic_url=None,
                 downloadable=None):
    with db() as con:
        if downloadable is not None:
            con.execute("UPDATE boards SET downloadable=? WHERE slug=?", (1 if downloadable else 0, slug))
        if schematic_url is not None:
            con.execute("UPDATE boards SET schematic_url=? WHERE slug=?", (clean_url(schematic_url) or None, slug))
        if url is not None:
            con.execute("UPDATE boards SET url=? WHERE slug=?", (clean_url(url), slug))
        if description is not None:
            con.execute("UPDATE boards SET description=? WHERE slug=?", (clean_description(description), slug))
        if protected is not None:
            con.execute("UPDATE boards SET protected=? WHERE slug=?", (1 if protected else 0, slug))
        if title:
            con.execute("UPDATE boards SET title=? WHERE slug=?", (title, slug))
        if public is not None:
            public = public if public in (0, 1, 2) else 0
            con.execute("UPDATE boards SET public=? WHERE slug=?", (public, slug))
            if public == SECRET:
                con.execute("UPDATE boards SET share_key=? WHERE slug=? AND share_key IS NULL",
                            (secrets.token_urlsafe(16), slug))


SECRET = 2


def new_share_key(slug):
    """A new key for a secret board's link; links with the old key stop working."""
    with db() as con:
        con.execute("UPDATE boards SET share_key=? WHERE slug=?", (secrets.token_urlsafe(16), slug))


def can_see(b, key=""):
    """Public boards for everyone, secret boards only with the key from their link."""
    if b["public"] == 1 or LOCAL:
        return True
    return b["public"] == SECRET and bool(b["share_key"]) and bool(key) and \
        hmac.compare_digest(str(key).encode(), b["share_key"].encode())


def recover_interrupted():
    """Boards left 'processing' by a restart are marked failed so they can be retried."""
    with db() as con:
        con.execute("UPDATE boards SET status='failed', error='interrupted by a restart' WHERE status='processing'")

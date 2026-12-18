"""Admin site: upload and manage boards. Runs on its own port, never behind the public proxy."""
import json
import os
import tempfile
import threading
import time
from pathlib import Path

from fastapi import Body, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.background import BackgroundTask
from starlette.middleware.sessions import SessionMiddleware

from . import overrides, store

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")

# Local mode (the Windows program, python -m locator2.local): one person on their own PC. The site
# listens on 127.0.0.1 only and needs no password; requests from anywhere else are still refused.
LOCAL = os.environ.get("LOCATOR2_LOCAL") == "1"
templates.env.globals["local_mode"] = LOCAL

app = FastAPI(title="Locator2 admin", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(SessionMiddleware, secret_key=store.session_secret(), session_cookie="locator2_admin",
                   same_site="strict", max_age=12 * 3600)
store.recover_interrupted()
WEB = Path(__file__).resolve().parent.parent / "web"
edit_lock = threading.Lock()        # one name edit at a time: each rewrites the board's data file


def logged_in(request):
    if LOCAL:
        return request.client is not None and request.client.host in ("127.0.0.1", "::1")
    return request.session.get("admin") is True


def redirect(url):
    return RedirectResponse(url, status_code=303)


@app.get("/login")
def login_form(request: Request):
    if LOCAL:
        return redirect("/")
    return templates.TemplateResponse(request, "login.html",
                                      {"error": None, "no_password": store.get_setting("admin_password") is None})


@app.post("/login")
def login(request: Request, password: str = Form(...)):
    if store.check_password(password):
        request.session["admin"] = True
        return redirect("/")
    time.sleep(1.5)     # slow down guessing
    no_password = store.get_setting("admin_password") is None
    return templates.TemplateResponse(request, "login.html", {
        "error": None if no_password else "Wrong password.", "no_password": no_password}, status_code=401)


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return redirect("/login")


@app.get("/")
def index(request: Request, msg: str = ""):
    if not logged_in(request):
        return redirect("/login")
    boards = store.list_boards()
    address = store.get_setting("public_address") or ""
    for b in boards:
        b["layer_list"] = ", ".join(json.loads(b["layers"] or "[]"))
        b["has_picture"] = store.picture_file(b["slug"]) is not None
        b["schematic_file"] = store.schematic_file(b["slug"]) is not None
        if b["public"] == store.SECRET and b["share_key"]:
            b["share_link"] = f"{address}/?board={b['slug']}&key={b['share_key']}"
    return templates.TemplateResponse(request, "boards.html", {
        "boards": boards, "msg": msg, "busy": any(b["status"] == "processing" for b in boards),
        "public_address": address})


@app.get("/settings")
def settings(request: Request, msg: str = ""):
    if not logged_in(request):
        return redirect("/login")
    return templates.TemplateResponse(request, "settings.html", {
        "msg": msg, "public_address": store.get_setting("public_address") or "",
        "site": store.site_settings(), "defaults": store.SITE_DEFAULTS, "themes": store.THEMES, "data_dir": str(store.DATA)})


@app.post("/settings/site")
def set_site(request: Request, heading: str = Form(""), intro: str = Form(""), theme: str = Form("")):
    """The public front page's heading and line under it, and the colours a first-time visitor sees."""
    if not logged_in(request):
        return redirect("/login")
    store.set_setting("site_heading", heading.strip()[:80])
    store.set_setting("site_intro", intro.strip()[:300])
    store.set_setting("site_theme", theme if theme in store.THEMES else "")
    return redirect("/settings?msg=Saved.")


@app.post("/settings/address")
def set_address(request: Request, address: str = Form("")):
    """The public site's address, put in front of secret boards' links so they can be copied whole."""
    if not logged_in(request):
        return redirect("/login")
    address = address.strip()
    if address and not store.clean_url(address):
        return redirect("/settings?msg=The public site address must start with http:// or https://")
    store.set_setting("public_address", store.clean_url(address).rstrip("/"))
    return redirect("/settings?msg=Saved.")


@app.post("/settings/password")
def change_password(request: Request, current: str = Form(...), new: str = Form(...), again: str = Form(...)):
    if not logged_in(request):
        return redirect("/login")
    if not store.check_password(current):
        time.sleep(1.5)
        return redirect("/settings?msg=The current password is wrong.")
    if new != again:
        return redirect("/settings?msg=The two new passwords differ.")
    if len(new) < 8:
        return redirect("/settings?msg=The new password must have at least 8 characters.")
    store.set_password(new)
    return redirect("/settings?msg=Password changed.")


@app.post("/boards")
def upload(request: Request, title: str = Form(...), archive: UploadFile = File(...),
           lay6: UploadFile | None = File(None), protected: str = Form(""),
           url: str = Form(""), description: str = Form("")):
    if not logged_in(request):
        return redirect("/login")
    title = title.strip()[:120]
    if not title:
        return redirect("/?msg=Give the board a title.")
    try:
        store.create_board(title, archive.file, lay6.file if lay6 and lay6.filename else None,
                           protected=bool(protected), url=url, description=description,
                           lay6_name=lay6.filename if lay6 and lay6.filename else "board.lay6")
    except Exception as e:
        return redirect(f"/?msg=Upload failed: {e}")
    return redirect("/")


@app.post("/boards/import")
def import_board(request: Request, export: UploadFile = File(...)):
    """A board exported from this or another Locator2 site, names given by hand included."""
    if not logged_in(request):
        return redirect("/login")
    try:
        slug = store.import_board(export.file)
    except (ValueError, UnicodeDecodeError) as e:
        return redirect(f"/?msg=Import failed: {e}")
    if store.get_board(slug)["sealed"]:
        return redirect(f"/?msg=Imported as {slug} (repair export: pads only, ready to view).")
    return redirect(f"/?msg=Imported as {slug}; it is being processed.")


@app.get("/boards/{slug}/netlist")
def export_netlist(request: Request, slug: str):
    """The board's nets as an IPC-D-356A netlist, for CAM programs and testers. Made from the published data."""
    if not logged_in(request):
        return redirect("/login")
    b = store.get_board(slug) if store.SLUG_RE.match(slug) else None
    if not b or b["status"] != "ready" or not b["copper_layers"]:
        raise HTTPException(404, "no such board, or it has no copper")
    return Response(store.netlist(slug), media_type="text/plain; charset=us-ascii",
                    headers={"Content-Disposition": f'attachment; filename="{slug}.ipc"'})


@app.get("/boards/{slug}/boardview")
def export_boardview(request: Request, slug: str):
    """The board's parts, pins and nets as an OpenBoardView file. Made from the published data."""
    if not logged_in(request):
        return redirect("/login")
    b = store.get_board(slug) if store.SLUG_RE.match(slug) else None
    if not b or b["status"] != "ready" or not b["copper_layers"]:
        raise HTTPException(404, "no such board, or it has no copper")
    try:
        text = store.boardview_file(slug)
    except store.boardview.BoardviewError as e:
        return redirect(f"/?msg=No boardview: {e}")
    return Response(text, media_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{slug}.brd"'})


@app.get("/boards/{slug}/export")
def export_board(request: Request, slug: str, kind: str = "source"):
    """kind=source: the whole board, source files included, names given by hand, title, link and switches.
    kind=repair: pads, holes, outline, silkscreen, names and parts only; no traces, nothing to make the board from."""
    if not logged_in(request):
        return redirect("/login")
    b = store.get_board(slug) if store.SLUG_RE.match(slug) else None
    if not b:
        raise HTTPException(404, "no such board")
    fd, path = tempfile.mkstemp(suffix=".zip")
    try:
        with os.fdopen(fd, "wb") as fh:
            (store.export_repair if kind == "repair" else store.export_board)(slug, fh)
    except (ValueError, RuntimeError) as e:
        os.unlink(path)
        return redirect(f"/?msg=Export failed: {e}")
    except Exception:
        os.unlink(path)
        raise
    name = f"{slug}.repair.locator2.zip" if kind == "repair" else f"{slug}.locator2.zip"
    return FileResponse(path, media_type="application/zip", filename=name,
                        background=BackgroundTask(os.unlink, path))


@app.get("/boards/{slug}/thumb")
def board_thumb(request: Request, slug: str):
    """The picture the board list shows: one given by hand, else the one made while processing."""
    if not logged_in(request):
        raise HTTPException(401, "not logged in")
    path = (store.picture_file(slug) or store.thumb_path(slug)) if store.SLUG_RE.match(slug) else None
    if path is None or not path.exists():
        path = store.image_path(slug, "top") if path is not None else None
    if path is None or not path.exists():
        raise HTTPException(404, "no picture")
    return FileResponse(path, media_type=store.FILE_TYPES.get(path.suffix[1:], "image/png"),
                        headers={"Cache-Control": "no-store"})


@app.post("/boards/{slug}/picture")
def set_picture(request: Request, slug: str, picture: UploadFile = File(...)):
    if not logged_in(request):
        return redirect("/login")
    if store.SLUG_RE.match(slug) and store.get_board(slug):
        try:
            store.save_picture(slug, picture.file.read(store.MAX_PICTURE + 1))
        except ValueError as e:
            return redirect(f"/?msg=Picture not saved: {e}")
    return redirect("/")


@app.post("/boards/{slug}/schematic")
def set_schematic(request: Request, slug: str, schematic: UploadFile = File(...)):
    if not logged_in(request):
        return redirect("/login")
    if store.SLUG_RE.match(slug) and store.get_board(slug):
        try:
            store.save_schematic(slug, schematic.file.read(store.MAX_SCHEMATIC + 1), schematic.filename or "")
        except ValueError as e:
            return redirect(f"/?msg=Schematic not saved: {e}")
    return redirect("/")


@app.post("/boards/{slug}/lay6")
def add_lay6(request: Request, slug: str, lay6: UploadFile = File(...)):
    if not logged_in(request):
        return redirect("/login")
    b = store.get_board(slug) if store.SLUG_RE.match(slug) else None
    if b and b["status"] != "processing" and lay6.filename and not b["sealed"]:
        store.save_lay6(slug, lay6.file, lay6.filename)
        store.start_processing(slug)
    return redirect("/")


# ---- hand-made names: the viewer in edit mode, its data, and export / import ----

def ready_board(request, slug):
    if not logged_in(request):
        raise HTTPException(401, "not logged in")
    b = store.get_board(slug) if store.SLUG_RE.match(slug) else None
    if not b or b["status"] != "ready":
        raise HTTPException(404, "no such board, or it is still being processed")
    return b


@app.get("/view")
def view(request: Request):
    """The public viewer with renaming switched on. It talks to the /api routes below, not to the public site."""
    if not logged_in(request):
        return redirect("/login")
    page = (WEB / "index.html").read_text(encoding="utf-8").replace("<html ", '<html data-admin="1" ', 1)
    return HTMLResponse(page, headers={"Cache-Control": "no-store"})


@app.get("/preview")
def preview(request: Request):
    """The plain public viewer, served here so hidden boards can be looked at too. Same /api routes as /view."""
    if not logged_in(request):
        return redirect("/login")
    return HTMLResponse((WEB / "index.html").read_text(encoding="utf-8"), headers={"Cache-Control": "no-store"})


@app.get("/api/local")
def api_local(request: Request):
    """Lets a second start of the Windows program find the one already running and just open the browser."""
    if not LOCAL or not logged_in(request):
        raise HTTPException(404)
    return {"app": "locator2-local", "data": str(store.DATA)}


@app.get("/api/site")
def api_site(request: Request):
    if not logged_in(request):
        raise HTTPException(401, "not logged in")
    return store.site_settings()


@app.get("/api/boards")
def api_boards(request: Request):
    if not logged_in(request):
        raise HTTPException(401, "not logged in")
    return [{"slug": b["slug"], "title": b["title"], "width": b["width"], "height": b["height"],
             "copper_layers": b["copper_layers"] or 0, "url": b["url"] or "",
             "description": b["description"] or "", "schematic": store.schematic_link(b),
             "schematic_index": bool(store.schematic_pdf(b["slug"])),
             "download": f"api/boards/{b['slug']}/download" if b["downloadable"] else ""}
            for b in store.list_boards() if b["status"] == "ready"]


@app.get("/api/boards/{slug}/schematic")
def api_board_schematic(request: Request, slug: str):
    b = ready_board(request, slug)
    path = store.schematic_file(slug)
    if path is None:
        raise HTTPException(404, "not found")
    return FileResponse(path, media_type=store.FILE_TYPES[path.suffix[1:]],
                        filename=b["schematic_name"] or f"{slug}-schematic{path.suffix}", content_disposition_type="inline")


@app.get("/api/boards/{slug}/schematic-index")
def api_board_schematic_index(request: Request, slug: str):
    ready_board(request, slug)
    path = store.schematic_index(slug)
    if path is None:
        raise HTTPException(404, "not found")
    return FileResponse(path, media_type="application/json")


app.mount("/vendor", StaticFiles(directory=WEB / "vendor"), name="vendor")     # pdf.js, for the schematic viewer


@app.get("/schematic.html")
def schematic_page(request: Request):
    """The schematic viewer the board viewer opens at a part, with the same /api routes as /view."""
    if not logged_in(request):
        return redirect("/login")
    return HTMLResponse((WEB / "schematic.html").read_text(encoding="utf-8"), headers={"Cache-Control": "no-store"})


@app.get("/api/boards/{slug}/download")
def api_board_download(request: Request, slug: str):
    """What a visitor gets from the public site's Download link, for trying it from the preview."""
    ready_board(request, slug)
    fd, path = tempfile.mkstemp(suffix=".zip")
    try:
        with os.fdopen(fd, "wb") as fh:
            name = store.export_download(slug, fh)
    except Exception as e:
        os.unlink(path)
        if isinstance(e, ValueError):
            raise HTTPException(503, str(e))
        raise
    return FileResponse(path, media_type="application/zip", filename=name,
                        background=BackgroundTask(os.unlink, path))


@app.get("/api/boards/{slug}/{what}")
def api_board_file(request: Request, slug: str, what: str):
    ready_board(request, slug)
    path = {"geometry": store.geometry_path(slug), "silk": store.silk_path(slug)}.get(what)
    if path is None or not path.exists():
        raise HTTPException(404, "not found")
    return FileResponse(path, media_type="application/json",
                        headers={"Content-Encoding": "gzip", "Cache-Control": "no-store"})


@app.get("/api/boards/{slug}/image/{side}")
def api_board_image(request: Request, slug: str, side: str):
    ready_board(request, slug)
    path = store.image_path(slug, side) if side in ("top", "bottom") else None
    if path is None or not path.exists():
        raise HTTPException(404, "not found")
    return FileResponse(path, media_type="image/png")


@app.post("/api/boards/{slug}/names")
def api_rename(request: Request, slug: str, edit: dict = Body(...)):
    """One edit from the viewer: {"kind": "net", "n", "anchor", "name"}, {"kind": "comp", "key", "side", ...},
    {"kind": "pins", "part", "side", "pads": [[x, y, pin]]}, {"kind": "addpart", ...} or {"kind": "delpart", "name", "side"}."""
    ready_board(request, slug)
    with edit_lock:
        ready_board(request, slug)
        data = store.read_geometry(slug)
        ov = overrides.load(store.BOARDS / slug)
        try:
            if edit.get("kind") == "net":
                result = overrides.edit_net(data, ov, edit["n"], edit.get("anchor") or {}, edit.get("name", ""),
                                            reset=bool(edit.get("reset")))
            elif edit.get("kind") == "comp":
                result = overrides.edit_component(data, ov, str(edit["key"]), edit.get("side"), edit.get("name", ""),
                                                  edit.get("value", ""), edit.get("package", ""),
                                                  reset=bool(edit.get("reset")))
            elif edit.get("kind") == "pins":
                result = overrides.edit_pins(data, ov, str(edit["part"]), edit.get("side"), edit["pads"],
                                             reset=bool(edit.get("reset")))
            elif edit.get("kind") == "addpart":
                result = overrides.add_part(data, ov, edit.get("name", ""), edit.get("value", ""), edit.get("package", ""),
                                            edit.get("side"), edit["box"], edit["pads"])
            elif edit.get("kind") == "delpart":
                result = overrides.remove_part(data, ov, str(edit["name"]), edit.get("side"))
            else:
                raise ValueError("unknown kind of edit")
        except (KeyError, TypeError, ValueError) as e:
            raise HTTPException(400, str(e))
        overrides.save(store.BOARDS / slug, ov)
        store.write_geometry(slug, data)
    return result


@app.get("/boards/{slug}/names")
def export_names(request: Request, slug: str):
    if not logged_in(request):
        return redirect("/login")
    if not store.SLUG_RE.match(slug) or not store.get_board(slug):
        raise HTTPException(404, "no such board")
    body = json.dumps(overrides.load(store.BOARDS / slug), indent=1)
    return Response(body, media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{slug}-names.json"'})


@app.post("/boards/{slug}/names")
def import_names(request: Request, slug: str, names: UploadFile = File(...)):
    if not logged_in(request):
        return redirect("/login")
    b = store.get_board(slug) if store.SLUG_RE.match(slug) else None
    if not b or b["status"] == "processing":
        return redirect("/")
    if b["sealed"]:
        return redirect("/?msg=This board came from a repair export and cannot be processed again; edit its names in the viewer.")
    try:
        ov = overrides.clean(json.loads(names.file.read(8_000_000).decode("utf-8")))
    except (ValueError, UnicodeDecodeError) as e:
        return redirect(f"/?msg=Names file not imported: {e}")
    with edit_lock:
        overrides.save(store.BOARDS / slug, ov)
    store.start_processing(slug)        # the names are put on the board while it is processed
    return redirect("/")


@app.post("/boards/{slug}/{action}")
def board_action(request: Request, slug: str, action: str, title: str = Form(""), visibility: str = Form(""),
                 url: str = Form(""), description: str = Form(""), schematic_url: str = Form("")):
    if not logged_in(request):
        return redirect("/login")
    b = store.get_board(slug) if store.SLUG_RE.match(slug) else None
    if b:
        if action == "delete":
            store.delete_board(slug)
        elif action == "nopicture":
            store.remove_given(slug, "picture")
        elif action == "noschematic":
            store.remove_given(slug, "schematic")
        elif action in ("reprocess", "protect") and b["sealed"]:
            return redirect("/?msg=This board came from a repair export: it has no source files, so it stays pads only.")
        elif action == "reprocess" and b["status"] != "processing":
            store.start_processing(slug)
        elif action == "protect" and b["status"] != "processing":
            # hide the board while the new file is made, so the old copper is not served meanwhile
            store.update_board(slug, protected=not b["protected"])
            store.start_processing(slug)
        elif action == "visibility" and visibility in ("0", "1", "2"):
            store.update_board(slug, public=int(visibility))
        elif action == "download":
            store.update_board(slug, downloadable=not b["downloadable"])
        elif action == "newkey" and b["public"] == store.SECRET:
            store.new_share_key(slug)
        elif action == "rename" and title.strip():
            store.update_board(slug, title=title.strip()[:120])
        elif action == "details":
            for link in (url, schematic_url):
                if link.strip() and not store.clean_url(link):
                    return redirect("/?msg=Links must start with http:// or https://")
            store.update_board(slug, url=url, description=description, schematic_url=schematic_url)
    return redirect("/")

"""End-to-end check of a running local Locator2 (python -m locator2.local, or Locator2.exe).

    python tests/smoke_local.py [http://127.0.0.1:8765]     (the normal site; it names the admin site)

Without an address it looks for the program on the ports it picks from (8765 and up).

Uploads a tiny board through the web form, waits for the extractor (a separate process,
which in the Windows program is Locator2.exe itself) and checks the result. The Gerber
carries a non-ASCII comment ("Ł" is a byte cp1252 cannot decode) to catch files read with
Windows' default encoding.
"""
import io
import json
import socket
import sys
import time
import urllib.request
import uuid
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_pads import gerber, netlist      # noqa: E402  the same made-up board as the unit tests


def sample_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("top.gtl", ("G04 Łódź 0.5µm ±5°*\n" + gerber(True)).encode("utf-8"))
        z.writestr("bottom.gbl", "%FSLAX33Y33*%\n%MOMM*%\n%ADD11C,1.6*%\nD11*\nX12000Y20000D03*\nX16000Y20000D03*\nM02*\n")
        z.writestr("holes.drl", "M48\nMETRIC,TZ\nT1C0.800\n%\nG90\nG05\nT1\nX12.000Y20.000\nX16.000Y20.000\nM30\n")
        z.writestr("board.ipc", netlist())
    return buf.getvalue()


def post_form(url, fields, files):
    boundary = uuid.uuid4().hex
    body = io.BytesIO()
    for k, v in fields.items():
        body.write(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    for k, (name, data) in files.items():
        body.write(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; filename="{name}"\r\n'
                   f'Content-Type: application/octet-stream\r\n\r\n'.encode() + data + b"\r\n")
    body.write(f"--{boundary}--\r\n".encode())
    req = urllib.request.Request(url, data=body.getvalue(), method="POST",
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.geturl(), r.read().decode("utf-8")


def get(url, timeout=60):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read()


def port_free(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def find():
    """The address of a local Locator2: it takes the first free port from 8765 up."""
    t0 = time.time()
    for _ in range(90):             # the program may still be starting
        for port in range(8765, 8785):
            if port_free(port):
                continue            # nobody listens: asking would take ~2 s to fail on Windows
            try:
                if json.loads(get(f"http://127.0.0.1:{port}/api/local", 1)).get("app") == "locator2-local":
                    print(f"answered after {time.time() - t0:.1f} s")
                    return f"http://127.0.0.1:{port}"
            except (OSError, ValueError):
                pass
        time.sleep(1)
    sys.exit("no local Locator2 answers on ports 8765-8784")


def main(site):
    site = (site or find()).rstrip("/")
    info = json.loads(get(site + "/api/local"))
    admin = info["admin"].rstrip("/")
    print("normal site", site, "admin", admin, "data in", info["data"])
    assert "<html" in get(site + "/").decode("utf-8").lower()

    page = get(admin + "/").decode("utf-8")
    assert "Add a board" in page, "admin board list not shown (asked for a password?)"
    assert "Log out" not in page and "Secret link</option>" not in page, "server-only controls shown"
    assert site + "/" in page, "no link to the normal site"

    title = f"Smoke test {int(time.time())}"
    where, page = post_form(admin + "/boards", {"title": title}, {"archive": ("sample.zip", sample_zip())})
    assert "msg=Upload" not in where, where

    # New boards start hidden; locally the normal site shows them all the same.
    for _ in range(120):
        boards = [b for b in json.loads(get(site + "/api/boards")) if b["title"] == title]
        if boards:
            break
        page = get(admin + "/").decode("utf-8")
        row = page[page.find(title):]
        row = row[:row.find("</tr>")]
        if '<td class="failed">' in row:
            sys.exit("processing failed:\n" + row[row.find('<td class="failed">'):][:1000])
        time.sleep(1)
    else:
        sys.exit("the board did not show on the normal site in time")
    slug = boards[0]["slug"]
    raw = get(f"{site}/api/boards/{slug}/geometry")
    import gzip
    try:
        raw = gzip.decompress(raw)
    except OSError:
        pass                    # urllib does not unpack; some servers do
    data = json.loads(raw)
    names = sorted(set(data["names"].values()))
    print(slug, "nets:", names)
    assert {"A", "B", "C", "D"} <= set(names), names

    get(f"{admin}/view?board={slug}")
    get(f"{site}/?board={slug}")
    print("OK")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)

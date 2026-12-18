"""Locator2 on your own PC: python -m locator2.local, or Locator2.exe on Windows.

Runs both sites on 127.0.0.1 only: the normal site (opened in the browser) and the
admin site for adding and managing boards, with no password. Boards are kept in your
user folder. One person, one PC: to put boards on the internet, set up the server as
the README describes.

    Locator2.exe [--port N] [--data FOLDER] [--no-browser]
"""
import argparse
import json
import os
import runpy
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

DEFAULT_PORT = 8765
PORT_TRIES = 20


def default_data_dir():
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "Locator2"
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "locator2"


def running_locator2(port):
    """What a local Locator2 already answering on this port says about itself (data folder,
    admin address), else None."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/local", timeout=2) as r:
            info = json.load(r)
        return info if info.get("app") == "locator2-local" else None
    except (OSError, ValueError):
        return None


def port_free(port):
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def open_when_up(url, port):
    for _ in range(100):
        if running_locator2(port):
            webbrowser.open(url)
            return
        time.sleep(0.2)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="Locator2", description="Locator2 on this PC, in your browser.")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"first port to try (default {DEFAULT_PORT})")
    ap.add_argument("--data", help="folder for the boards (default: your user folder)")
    ap.add_argument("--no-browser", action="store_true", help="do not open the browser")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.reconfigure(line_buffering=True)     # show the address at once, also when logged to a file
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetConsoleTitleW("Locator2")
        except (OSError, AttributeError):
            pass
    # The first start after installing can take a while (Windows checks the new files): say so at once.
    print("Starting Locator2, please wait...")

    data = Path(args.data).expanduser() if args.data else default_data_dir()

    # Already running (started twice, or the window is just hidden): show it instead of starting again.
    # Only ports in use are asked: on Windows a connection to a port nobody listens on takes
    # about two seconds to fail, which over all the ports made the start some 40 s slow.
    for port in range(args.port, args.port + PORT_TRIES):
        if port_free(port):
            continue
        other = running_locator2(port)
        if other and Path(other["data"]) == data.resolve():
            print(f"Locator2 is already running.")
            print(f"  Boards: http://127.0.0.1:{port}/")
            print(f"  Admin:  {other.get('admin')}")
            if not args.no_browser:
                webbrowser.open(f"http://127.0.0.1:{port}/")
            return
    free = [p for p in range(args.port, args.port + PORT_TRIES) if port_free(p)][:2]
    if len(free) < 2:
        sys.exit(f"No two free ports between {args.port} and {args.port + PORT_TRIES - 1}; try --port.")
    port, admin_port = free
    url, admin_url = f"http://127.0.0.1:{port}/", f"http://127.0.0.1:{admin_port}/"

    # Must be set before the sites' modules are imported: they read them once.
    os.environ["LOCATOR2_DATA"] = str(data)
    os.environ["LOCATOR2_LOCAL"] = "1"
    os.environ["LOCATOR2_SITE_URL"] = url
    os.environ["LOCATOR2_ADMIN_URL"] = admin_url
    import uvicorn
    from locator2 import admin, public

    print()
    print("Locator2 is running. Open it in your web browser:")
    print()
    print(f"  Boards: {url}")
    print(f"     look at the boards, find nets and parts")
    print()
    print(f"  Admin:  {admin_url}")
    print(f"     add boards, rename nets and parts, export")
    print()
    print(f"Boards are kept in {admin.store.DATA}")
    print("Leave this window open while you use Locator2; close it to stop.")
    # The admin site in a thread of its own; the normal site in the main thread, which gets Ctrl+C.
    admin_server = uvicorn.Server(uvicorn.Config(admin.app, host="127.0.0.1", port=admin_port, log_level="warning"))
    threading.Thread(target=admin_server.run, daemon=True).start()
    if not args.no_browser:
        threading.Thread(target=open_when_up, args=(url, port), daemon=True).start()
    uvicorn.run(public.app, host="127.0.0.1", port=port, log_level="warning")


def entry():
    # The board extractor runs as its own process: store.run_extract starts
    # "<python> -m locator2.extract ...". In the Windows program <python> is
    # Locator2.exe itself, so that command line must run the extractor here.
    if sys.argv[1:3] == ["-m", "locator2.extract"]:
        sys.argv = [sys.argv[0]] + sys.argv[3:]
        runpy.run_module("locator2.extract", run_name="__main__", alter_sys=True)
        return
    main()


if __name__ == "__main__":
    entry()

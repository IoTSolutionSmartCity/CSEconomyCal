#!/usr/bin/env python3
"""CS2 Game State Integration bridge for the ESP32 economy screen.

CS2 posts JSON to http://127.0.0.1:3000
The screen reads http://<this-pc-ip>:8765/api/cs
Idle ScreenBox pages still read http://<this-pc-ip>:8765/api/pc
"""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from economy import EconomyTracker, empty_snapshot, merge_state
from install_gsi import install as install_gsi
from killfeed import KillFeedWatcher, kill_event
from pc_stats import PHOTOS, photo_names, snapshot as pc_snapshot

GSI_HOST = "127.0.0.1"
GSI_PORT = 3000
API_HOST = "0.0.0.0"
API_PORT = 8765
ROOT = Path(__file__).resolve().parent

STATE_LOCK = threading.Lock()
GSI_STATE: dict = {}
TRACKER = EconomyTracker()
LAST_GSI = 0.0
LAST_SNAPSHOT = empty_snapshot()
LAST_PRINT = ""
PREV_GSI: dict = {}
KILLFEED = KillFeedWatcher()


def _is_lan_ip(ip: str) -> bool:
    if ip.startswith("192.168."):
        return True
    if ip.startswith("10."):
        return True
    if ip.startswith("172."):
        try:
            second = int(ip.split(".")[1])
        except (IndexError, ValueError):
            return False
        return 16 <= second <= 31
    return False


def lan_ip() -> str:
    found = []
    if sys.platform == "darwin":
        try:
            import subprocess

            ip = subprocess.check_output(["ipconfig", "getifaddr", "en0"], text=True).strip()
            if ip:
                found.append(ip)
        except (OSError, subprocess.SubprocessError):
            pass
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        found.append(sock.getsockname()[0])
    except OSError:
        pass
    finally:
        sock.close()
    try:
        found.extend(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    for ip in found:
        if _is_lan_ip(ip):
            return ip
    return found[0] if found else "127.0.0.1"


def refresh_snapshot() -> dict:
    global LAST_SNAPSHOT
    now = time.time()
    with STATE_LOCK:
        if LAST_GSI <= 0:
            LAST_SNAPSHOT = empty_snapshot()
        else:
            LAST_SNAPSHOT = TRACKER.update(GSI_STATE, now, LAST_GSI)
            observed = KILLFEED.observed_kills()
            if observed and LAST_SNAPSHOT.get("mode") == "estimate":
                LAST_SNAPSHOT["kills"] = observed
                if KILLFEED.observed_rifle() and LAST_SNAPSHOT.get("buy") in ("ECO", "PISTOL", ""):
                    LAST_SNAPSHOT["buy"] = "FORCE"
        return dict(LAST_SNAPSHOT)


class GsiHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def do_POST(self):
        global LAST_GSI
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.send_response(400)
            self.end_headers()
            return
        if not isinstance(payload, dict):
            self.send_response(400)
            self.end_headers()
            return
        with STATE_LOCK:
            player = GSI_STATE.get("player") or {}
            previous = {
                "provider": {"steamid": (GSI_STATE.get("provider") or {}).get("steamid")},
                "player": {"steamid": player.get("steamid"), "state": dict(player.get("state") or {})},
            }
            merge_state(GSI_STATE, payload)
            LAST_GSI = time.time()
            TRACKER.update(GSI_STATE, LAST_GSI, LAST_GSI)
            event = kill_event(previous, GSI_STATE)
        if event:
            # Only queues the capture, so the reply to CS2 is not held up.
            KILLFEED.on_event(event)
        self.send_response(200)
        self.end_headers()

    def do_GET(self):
        body = json.dumps({"ok": True, "service": "gsi"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class ApiHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def send_json(self, payload, code=200):
        body = json.dumps(payload, separators=(",", ":")).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/cs"):
            try:
                self.send_json(refresh_snapshot())
            except Exception as exc:
                self.send_json({"ok": False, "live": False, "error": str(exc)}, 500)
            return
        if path.startswith("/api/pc"):
            try:
                self.send_json(pc_snapshot())
            except Exception as exc:
                self.send_json({"ok": False, "error": str(exc)}, 500)
            return
        if path.startswith("/api/album"):
            self.send_json({"photos": photo_names()})
            return
        if path in ("/", "/index.html"):
            snap = refresh_snapshot()
            ip = lan_ip()
            html = (
                "<html><body style='font-family:sans-serif;background:#0d0f14;color:#fff'>"
                "<h1>CS Economy</h1>"
                "<p>GSI: 127.0.0.1:%d<br>Screen: http://%s:%d/api/cs</p>"
                "<pre>%s</pre></body></html>"
                % (GSI_PORT, ip, API_PORT, json.dumps(snap, indent=2))
            )
            body = html.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()


def serve(handler, host, port):
    server = ThreadingHTTPServer((host, port), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def status_line(snap: dict) -> str:
    if not snap.get("live"):
        age = time.time() - LAST_GSI if LAST_GSI else None
        if age is None:
            return "Waiting for CS2 GSI..."
        return "CS2 idle  last GSI %.0fs ago" % age
    kills = snap.get("kills") or []
    kill_text = ", ".join("%s %s" % (row.get("name"), row.get("gun")) for row in kills) or "-"
    return (
        "LIVE %s  %s  R%s %s  enemy %s  loss $%s  team $%s  %s  kills: %s"
        % (
            snap.get("mode"),
            snap.get("map") or "-",
            snap.get("round"),
            snap.get("phase"),
            snap.get("enemy"),
            snap.get("loss"),
            snap.get("team"),
            snap.get("buy"),
            kill_text,
        )
    )


def status_loop() -> None:
    global LAST_PRINT
    while True:
        line = status_line(refresh_snapshot())
        if line != LAST_PRINT:
            print(line, flush=True)
            LAST_PRINT = line
        time.sleep(0.5)


def lower_priority() -> None:
    """Let the game win whenever both want the CPU."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), 0x00004000)  # below normal


def main() -> None:
    PHOTOS.mkdir(exist_ok=True)
    if "--install-gsi" in sys.argv or sys.platform.startswith("win"):
        try:
            installed = install_gsi()
            if installed:
                for path in installed:
                    print("GSI cfg:", path)
            elif sys.platform.startswith("win"):
                print("CS2 cfg folder not found. Run install_gsi.py after Steam/CS2 is installed.")
        except OSError as exc:
            print("GSI install skipped:", exc)

    ip = lan_ip()
    serve(GsiHandler, GSI_HOST, GSI_PORT)
    api = ThreadingHTTPServer((API_HOST, API_PORT), ApiHandler)
    print("CS Economy PC agent", flush=True)
    print("  CS2 GSI     http://%s:%d" % (GSI_HOST, GSI_PORT), flush=True)
    print("  This PC IP  %s" % ip, flush=True)
    print("  Screen URL  http://%s:%d/api/cs" % (ip, API_PORT), flush=True)
    print("  Status page http://127.0.0.1:%d/" % API_PORT, flush=True)
    print("Keep this window open while playing.", flush=True)
    if sys.platform.startswith("win"):
        try:
            lower_priority()
        except Exception as exc:
            print("Could not lower process priority:", exc, flush=True)
        KILLFEED.start()
        print("Kill feed capture is on.", flush=True)
        frame = __import__("screen_capture").capture_cs2_bgra()
        if frame:
            path = __import__("screen_capture").save_capture("startup.bmp", frame)
            print("Startup capture saved:", path, flush=True)
        else:
            print("Startup capture failed:", __import__("screen_capture").last_error(), flush=True)
            print("Use windowed or borderless CS2, and keep the game visible.", flush=True)
    threading.Thread(target=status_loop, daemon=True).start()
    api.serve_forever()


if __name__ == "__main__":
    main()

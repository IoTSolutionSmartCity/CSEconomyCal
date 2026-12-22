"""Grab the kill feed at the moment a kill happens, before it disappears."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from screen_capture import capture_cs2_bgra, frame_fingerprint, killfeed_crop, last_error, save_capture

ROOT = Path(__file__).resolve().parent
TEMPLATE_DIR = ROOT / "killfeed_templates"

RIFLES = {"AK47", "M4A1", "M4A1_SILENCER", "M4A4", "FAMAS", "GALILAR", "AUG", "SG556", "AWP", "SSG08"}


def _player_state(payload: dict) -> dict:
    player = payload.get("player") if isinstance(payload.get("player"), dict) else {}
    state = player.get("state") if isinstance(player.get("state"), dict) else {}
    return state


def kill_event(previous: dict, current: dict) -> str | None:
    before = _player_state(previous)
    after = _player_state(current)
    if not after:
        return None
    if int(after.get("round_kills") or 0) > int(before.get("round_kills") or 0):
        return "local_kill"
    if int(before.get("health") or 0) > 0 and int(after.get("health") or 0) <= 0:
        return "local_death"
    return None


def _mask(width: int, height: int, bgra: bytes) -> list[int]:
    bits = []
    for i in range(0, len(bgra), 4):
        b, g, r = bgra[i], bgra[i + 1], bgra[i + 2]
        bits.append(1 if (r + g + b) > 420 else 0)
    return bits


def _load_templates() -> list[tuple[str, int, int, list[int]]]:
    templates = []
    if not TEMPLATE_DIR.is_dir():
        return templates
    for path in sorted(TEMPLATE_DIR.glob("*.bmp")):
        data = path.read_bytes()
        if data[:2] != b"BM" or len(data) < 54:
            continue
        width = int.from_bytes(data[18:22], "little", signed=True)
        height = abs(int.from_bytes(data[22:26], "little", signed=True))
        offset = int.from_bytes(data[10:14], "little")
        bpp = int.from_bytes(data[28:30], "little")
        if bpp not in (24, 32) or width <= 0 or height <= 0:
            continue
        stride = ((width * bpp + 31) // 32) * 4
        pixels = data[offset:]
        bgra = bytearray()
        for y in range(height - 1, -1, -1):
            row = pixels[y * stride : y * stride + width * (bpp // 8)]
            for x in range(width):
                if bpp == 32:
                    bgra.extend(row[x * 4 : x * 4 + 4])
                else:
                    b, g, r = row[x * 3 : x * 3 + 3]
                    bgra.extend((b, g, r, 255))
        templates.append((path.stem.upper(), width, height, _mask(width, height, bytes(bgra))))
    return templates


def classify_weapon(frame) -> str:
    templates = _load_templates()
    if not templates or frame is None:
        return ""
    width, height, bgra = frame
    mask = _mask(width, height, bgra)
    best_name = ""
    best_score = 0.0
    for name, tw, th, tmask in templates:
        if tw > width or th > height:
            continue
        # Slide the template across the newest kill-feed row band.
        for y in range(0, min(height - th, max(1, height // 3)) + 1, 2):
            for x in range(0, width - tw + 1, 2):
                hit = 0
                total = tw * th
                for yy in range(th):
                    row = (y + yy) * width + x
                    trow = yy * tw
                    for xx in range(tw):
                        if mask[row + xx] == tmask[trow + xx]:
                            hit += 1
                score = hit / total
                if score > best_score:
                    best_score = score
                    best_name = name
    if best_score >= 0.72:
        return best_name[:12]
    return ""


class KillFeedWatcher:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.latest = None
        self.latest_full = None
        self.last_print = 0
        self.seen_guns: list[dict] = []
        self.running = False
        self.last_status = "not started"

    def start(self) -> None:
        if self.running:
            return
        self.running = True
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        while self.running:
            frame = capture_cs2_bgra()
            if frame:
                crop = killfeed_crop(frame)
                with self.lock:
                    previous = self.latest
                    self.latest = crop
                    self.latest_full = frame
                    self.last_status = "watching CS2"
                now = time.time()
                if previous and frame_fingerprint(previous) != frame_fingerprint(crop) and now - self.last_print > 0.8:
                    self._save_event("feed", crop, frame)
                    self.last_print = now
            else:
                with self.lock:
                    self.last_status = last_error() or "capture failed"
                now = time.time()
                if now - self.last_print > 5:
                    print("Kill feed capture:", self.last_status, flush=True)
                    self.last_print = now
            time.sleep(0.12)

    def _save_event(self, kind: str, crop, frame) -> Path | None:
        stamp = time.strftime("%H%M%S")
        path = save_capture("kill_%s_%s.bmp" % (stamp, kind), crop)
        if frame:
            save_capture("full_%s_%s.bmp" % (stamp, kind), frame)
        print("Captured", path, flush=True)
        return path

    def on_event(self, kind: str) -> dict | None:
        with self.lock:
            crop = self.latest
        if crop is None:
            frame = capture_cs2_bgra()
            crop = killfeed_crop(frame) if frame else None
        if crop is None:
            print("Kill capture failed:", last_error() or "no frame", flush=True)
            return None
        with self.lock:
            frame = self.latest_full
        self._save_event(kind, crop, frame)
        gun = classify_weapon(crop)
        if kind != "local_death":
            return {"kind": kind, "gun": gun, "enemy": False}
        row = {"name": "KF", "gun": gun or "?", "n": 1, "kind": kind, "enemy": True}
        with self.lock:
            self.seen_guns.append(row)
            self.seen_guns = self.seen_guns[-5:]
        return row

    def observed_kills(self) -> list[dict]:
        with self.lock:
            return list(self.seen_guns)

    def observed_rifle(self) -> bool:
        with self.lock:
            return any(row.get("gun") in RIFLES for row in self.seen_guns)

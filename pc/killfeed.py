"""Read the kill feed right after a kill happens, while the line is still on screen.

Nothing is captured between kills. A kill or death reported by GSI queues one
small screen copy of the kill feed area, and a background thread reads it.
"""

from __future__ import annotations

import queue
import re
import threading
import time
from pathlib import Path

from screen_capture import KILLFEED_BOX, capture_cs2_bgra, last_error, save_capture

ROOT = Path(__file__).resolve().parent
TEMPLATE_DIR = ROOT / "killfeed_templates"

RIFLES = {"AK47", "M4A1", "M4A1_SILENCER", "M4A4", "FAMAS", "GALILAR", "AUG", "SG556", "AWP", "SSG08"}

# GSI reports a kill about 0.1 s late and the feed line stays for seconds.
# Look shortly after the report, and once more if no icon matched yet.
GRAB_DELAYS = (0.25, 0.8)
STALE_AFTER = 4.0
# Share of white pixels that a template and the screen must have in common.
MATCH_MIN = 0.6
# Longest time one read may spend matching icons before it gives up.
MATCH_BUDGET = 0.5

# Weapon icons are white. Player names are team-coloured, so asking every
# channel to be bright keeps the icons and drops the names.
_BRIGHT = bytes(1 if v >= 140 else 0 for v in range(256))
# The feed line that involves the local player has a red outline.
_RED = bytes(1 if v >= 150 else 0 for v in range(256))
_NOT_RED = bytes(1 if v <= 90 else 0 for v in range(256))
_DIGITS = b"01" + bytes(254)

_popcount = int.bit_count if hasattr(int, "bit_count") else (lambda value: bin(value).count("1"))

_TEMPLATES: list[tuple[str, int, int, int, list[int]]] = []
_TEMPLATES_KEY = None


def _player(payload: dict) -> dict:
    return payload.get("player") if isinstance(payload.get("player"), dict) else {}


def _player_state(payload: dict) -> dict:
    player = _player(payload)
    state = player.get("state") if isinstance(player.get("state"), dict) else {}
    return state


def _is_local(payload: dict) -> bool:
    """False while GSI describes a player we are spectating."""
    provider = payload.get("provider") if isinstance(payload.get("provider"), dict) else {}
    ours = provider.get("steamid")
    shown = _player(payload).get("steamid")
    return not ours or not shown or ours == shown


def kill_event(previous: dict, current: dict) -> str | None:
    before = _player_state(previous)
    after = _player_state(current)
    if not after:
        return None
    # After we die GSI switches to the teammate we watch. Their kills and
    # deaths are not ours, and neither is the jump between the two players.
    if not _is_local(previous) or not _is_local(current):
        return None
    if int(after.get("round_kills") or 0) > int(before.get("round_kills") or 0):
        return "local_kill"
    if int(before.get("health") or 0) > 0 and int(after.get("health") or 0) <= 0:
        return "local_death"
    return None


def _flags(blue: bytes, green: bytes, red: bytes, blue_ok: bytes, green_ok: bytes, red_ok: bytes) -> bytes:
    """One byte per pixel: 1 where all three channels pass their table."""
    both = (
        int.from_bytes(blue.translate(blue_ok), "little")
        & int.from_bytes(green.translate(green_ok), "little")
        & int.from_bytes(red.translate(red_ok), "little")
    )
    return both.to_bytes(len(blue), "little")


def _bits(flags: bytes) -> int:
    """Pack 0/1 bytes into one int. Pixel i becomes bit i."""
    if not flags:
        return 0
    return int(flags.translate(_DIGITS)[::-1], 2)


def _white_bits(pixels, step: int, longest: int = 0) -> int:
    flags = _flags(pixels[0::step], pixels[1::step], pixels[2::step], _BRIGHT, _BRIGHT, _BRIGHT)
    if longest:
        # A white run wider than any icon is sky or a wall, not the feed.
        flags = re.sub(b"\x01{%d,}" % (longest + 1), lambda found: bytes(found.end() - found.start()), flags)
    return _bits(flags)


def _read_template(path: Path):
    data = path.read_bytes()
    if data[:2] != b"BM" or len(data) < 54:
        return None
    width = int.from_bytes(data[18:22], "little", signed=True)
    signed_height = int.from_bytes(data[22:26], "little", signed=True)
    height = abs(signed_height)
    offset = int.from_bytes(data[10:14], "little")
    bpp = int.from_bytes(data[28:30], "little")
    if bpp not in (24, 32) or width <= 0 or height <= 0:
        return None
    step = bpp // 8
    stride = ((width * bpp + 31) // 32) * 4
    rows = []
    for y in range(height):
        # BMP rows run bottom-up unless the height is negative.
        source = y if signed_height < 0 else height - 1 - y
        start = offset + source * stride
        rows.append(_white_bits(data[start : start + width * step], step))
    while rows and not rows[0]:
        rows.pop(0)
    while rows and not rows[-1]:
        rows.pop()
    covered = 0
    for row in rows:
        covered |= row
    if not covered:
        return None
    # Cut the empty margin so a loosely cropped template still lines up.
    margin = (covered & -covered).bit_length() - 1
    rows = [row >> margin for row in rows]
    count = sum(_popcount(row) for row in rows)
    if count < 12:
        return None
    return path.stem.upper(), (covered >> margin).bit_length(), len(rows), count, rows


def _load_templates(directory: Path | None = None) -> list[tuple[str, int, int, int, list[int]]]:
    """Templates as (name, width, height, white pixel count, row bit masks)."""
    global _TEMPLATES, _TEMPLATES_KEY
    directory = directory or TEMPLATE_DIR
    if not directory.is_dir():
        return []
    paths = sorted(directory.glob("*.bmp"))
    key = (str(directory), tuple((path.name, path.stat().st_mtime_ns) for path in paths))
    if key != _TEMPLATES_KEY:
        _TEMPLATES = [item for item in map(_read_template, paths) if item]
        _TEMPLATES_KEY = key
    return _TEMPLATES


def _local_row(width: int, height: int, bgra: bytes):
    """Box of the newest red-outlined feed line as (x0, y0, x1, y1), or None."""
    red = _flags(bgra[0::4], bgra[1::4], bgra[2::4], _NOT_RED, _NOT_RED, _RED)
    run = b"\x01" * max(24, width // 12)
    lines = []  # [first y, last y, x0, x1] of each horizontal red line
    pos = red.find(run)
    while pos >= 0:
        y, x0 = divmod(pos, width)
        row_end = (y + 1) * width
        if x0 + len(run) <= width:
            stop = red.find(b"\x00", pos, row_end)
            x1 = (row_end if stop < 0 else stop) - y * width
            if lines and y - lines[-1][1] <= 1:
                lines[-1][1] = y
            else:
                lines.append([y, y, x0, x1])
        pos = red.find(run, row_end)
    tallest = max(12, height // 5)
    for i in range(len(lines) - 1, 0, -1):
        top, bottom = lines[i - 1], lines[i]
        x0, x1 = max(top[2], bottom[2]), min(top[3], bottom[3])
        if 8 <= bottom[0] - top[1] <= tallest and x1 - x0 >= len(run):
            return x0, top[0], x1, bottom[1] + 1
    return None


def _overlap(rows: int, x: int, shape: int, area: int, count: int) -> float:
    shifted = rows >> x
    shared = _popcount(shifted & shape)
    if shared * 5 < count:
        return 0.0
    return shared / (count + _popcount(shifted & area) - shared)


def _best_match(bits: int, width: int, region, templates) -> tuple[str, float]:
    """Slide every template over the region of a packed white-pixel image."""
    x0, y0, x1, y1 = region
    best_name, best_score = "", 0.0
    give_up = time.perf_counter() + MATCH_BUDGET
    for name, tw, th, count, rows in templates:
        if tw > x1 - x0 or th > y1 - y0:
            continue
        # Lay the template out with the image's row stride. One shift and one
        # AND then compare all of its rows with the screen at once.
        shape = area = 0
        for i, row in enumerate(rows):
            shape |= row << (i * width)
            area |= ((1 << tw) - 1) << (i * width)
        band = (1 << (th * width)) - 1
        found = []
        for y in range(y0, y1 - th + 1):
            if time.perf_counter() > give_up:
                break
            line = (bits >> (y * width)) & band
            if _popcount(line) < count * MATCH_MIN:
                continue  # these rows hold too few white pixels for this icon
            for x in range(x0, x1 - tw + 1, 2):
                score = _overlap(line, x, shape, area, count)
                if score > 0.0:
                    found.append((score, x, y))
        found.sort(reverse=True)
        for score, x, y in found[:3]:
            # The scan skips every other column, so check the neighbour too.
            if x + 1 <= x1 - tw:
                line = (bits >> (y * width)) & band
                score = max(score, _overlap(line, x + 1, shape, area, count))
            if score > best_score:
                best_name, best_score = name, score
    return best_name, best_score


def classify_weapon(frame, templates=None) -> tuple[str, float, bool]:
    """Best matching weapon template in a kill feed capture.

    Returns the weapon name ("" if nothing matched), the match score, and
    whether the search was limited to the local player's outlined line.
    """
    if templates is None:
        templates = _load_templates()
    if not templates or frame is None:
        return "", 0.0, False
    width, height, bgra = frame
    bits = _white_bits(bgra, 4, max(item[1] for item in templates))
    region = _local_row(width, height, bgra)
    outlined = region is not None
    if not outlined:
        # Search the area where the feed normally sits.
        tallest = max(item[2] for item in templates)
        region = (0, 0, width, min(height, height // 3 + tallest))
    name, score = _best_match(bits, width, region, templates)
    return (name[:12] if score >= MATCH_MIN else ""), score, outlined


class KillFeedWatcher:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.events: queue.Queue = queue.Queue()
        self.seen_guns: list[dict] = []
        self.running = False

    def start(self) -> None:
        if self.running:
            return
        self.running = True
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        while self.running:
            kind, when = self.events.get()
            try:
                self._read_event(kind, when)
            except Exception as exc:
                print("Kill feed read failed:", exc, flush=True)

    def on_event(self, kind: str) -> None:
        """Queue a kill for the background thread. Returns at once."""
        if self.running:
            self.events.put((kind, time.time()))

    def _read_event(self, kind: str, when: float) -> None:
        if time.time() - when > STALE_AFTER:
            return
        templates = _load_templates()
        crop = None
        gun, score, outlined = "", 0.0, False
        for delay in GRAB_DELAYS:
            time.sleep(max(0.0, when + delay - time.time()))
            grabbed = capture_cs2_bgra(KILLFEED_BOX, require_foreground=True)
            if grabbed is None:
                break
            crop = grabbed
            gun, score, outlined = classify_weapon(crop, templates)
            if gun or not templates:
                break
        if crop is None:
            print("Kill capture failed:", last_error() or "no frame", flush=True)
            return
        path = save_capture("kill_%s_%s.bmp" % (time.strftime("%H%M%S"), kind), crop)
        if templates:
            where = "own line" if outlined else "whole feed"
            print("Captured %s  gun %s  match %.2f  (%s)" % (path, gun or "?", score, where), flush=True)
        else:
            print("Captured", path, flush=True)
        if kind != "local_death":
            return
        row = {"name": "KF", "gun": gun or "?", "n": 1, "kind": kind, "enemy": True}
        with self.lock:
            self.seen_guns.append(row)
            self.seen_guns = self.seen_guns[-5:]

    def observed_kills(self) -> list[dict]:
        with self.lock:
            return list(self.seen_guns)

    def observed_rifle(self) -> bool:
        with self.lock:
            return any(row.get("gun") in RIFLES for row in self.seen_guns)

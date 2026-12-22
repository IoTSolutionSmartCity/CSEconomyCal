"""Read the kill feed right after a kill happens, while the line is still on screen.

Nothing is captured between kills. A kill or death reported by GSI queues one
small screen copy of the kill feed area, and a background thread reads it.
"""

from __future__ import annotations

import base64
import json
import queue
import re
import threading
import zlib
import time
from pathlib import Path

from screen_capture import KILLFEED_BOX, capture_cs2_bgra, last_error, save_capture

ROOT = Path(__file__).resolve().parent
TEMPLATE_DIR = ROOT / "killfeed_templates"
ICON_FILE = ROOT / "killfeed_icons.json"

RIFLES = {"AK47", "M4A1", "M4A1_SILENCER", "M4A4", "FAMAS", "GALILAR", "AUG", "SG556", "AWP", "SSG08"}
# Weapon names are cut to 12 characters for the small screen.
_RIFLE_LABELS = {name[:12] for name in RIFLES}

# GSI reports a kill about 0.1 s late and the feed line stays for seconds.
# Look shortly after the report, and once more if no icon matched yet.
GRAB_DELAYS = (0.25, 0.8)
STALE_AFTER = 4.0
# Share of white pixels that a template and the screen must have in common.
MATCH_MIN = 0.7
# Longest time one read may spend matching icons before it gives up.
MATCH_BUDGET = 0.5

# Sizes from the game's own kill feed stylesheet, in its layout units. The
# screen is 1080 units tall and hud_scaling (0.9 to 1.1) multiplies them.
LINE_UNITS = 31
ICON_UNITS = 24
# How much wider than tall the picture is drawn when a 4:3, 16:10 or 5:4
# game is stretched over a 16:9 monitor.
STRETCHES = (1.0, 4 / 3, 10 / 9, 64 / 45)

# Weapon icons are white. Player names are team-coloured, so asking every
# channel to be bright keeps the icons and drops the names.
_BRIGHT = bytes(1 if v >= 140 else 0 for v in range(256))
# The feed line of our own kill has a red outline (#e10000) and the line of
# our own death a dark red fill (#630606 over the blurred world). Both have
# red well ahead of green and blue, with little green or blue at all. Sand,
# sky and the yellow team colour fail at least one of these.
_RED_OVER_GREEN = 35
_RED_OVER_BLUE = 22
_RED_MIN = bytes(1 if v >= 60 else 0 for v in range(256))
_GREEN_MAX = bytes(1 if v <= 100 else 0 for v in range(256))
_BLUE_MAX = bytes(1 if v <= 115 else 0 for v in range(256))
_DIGITS = b"01" + bytes(254)

_popcount = int.bit_count if hasattr(int, "bit_count") else (lambda value: bin(value).count("1"))

_TEMPLATES: list[tuple[str, int, int, int, list[int]]] = []
_TEMPLATES_KEY = None
_ICONS = None
_SIZED: dict = {}
_STRETCH = 1.0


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
    return _trimmed(path.stem.upper(), rows)


def _trimmed(name: str, rows: list[int]):
    """Cut the empty margin off a shape: (name, width, height, white count, rows)."""
    while rows and not rows[0]:
        rows.pop(0)
    while rows and not rows[-1]:
        rows.pop()
    covered = 0
    for row in rows:
        covered |= row
    if not covered:
        return None
    margin = (covered & -covered).bit_length() - 1
    rows = [row >> margin for row in rows]
    count = sum(_popcount(row) for row in rows)
    if count < 12:
        return None
    return name, (covered >> margin).bit_length(), len(rows), count, rows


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


def _icons() -> list[tuple[str, int, list[int]]]:
    """The game's own icons as (name, width, source rows), drawn 96 pixels tall.

    A name that starts with "-" is a kill modifier such as the headshot mark:
    it is recognised so that it is not taken for a weapon.
    """
    global _ICONS
    if _ICONS is None:
        _ICONS = []
        try:
            data = json.loads(ICON_FILE.read_text())
        except (OSError, ValueError):
            data = {"icons": []}
        tall = int(data.get("height") or 0)
        for icon in data["icons"]:
            wide = int(icon["w"])
            bits = int.from_bytes(zlib.decompress(base64.b64decode(icon["bits"])), "little")
            row_mask = (1 << wide) - 1
            _ICONS.append((icon["name"], wide, [(bits >> (y * wide)) & row_mask for y in range(tall)]))
    return _ICONS


def _resized(name: str, wide: int, source: list[int], tall: float, stretch: float):
    """Scale one source icon to `tall` pixels high, `stretch` times wider."""
    step_y = len(source) / tall
    step_x = step_y / stretch
    # Two sample points per pixel in each direction stand in for the game's smoothing.
    columns = [
        (min(wide - 1, int((x + 0.25) * step_x)), min(wide - 1, int((x + 0.75) * step_x)))
        for x in range(int(wide / step_x + 0.999))
    ]
    rows = []
    for y in range(int(tall + 0.999)):
        upper = source[min(len(source) - 1, int((y + 0.25) * step_y))]
        lower = source[min(len(source) - 1, int((y + 0.75) * step_y))]
        row = 0
        for x, (left, right) in enumerate(columns):
            if (upper >> left & 1) + (upper >> right & 1) + (lower >> left & 1) + (lower >> right & 1) >= 2:
                row |= 1 << x
        rows.append(row)
    return _trimmed(name, rows)


def _sized_icons(tall: float, stretch: float) -> list[tuple[str, int, int, int, list[int]]]:
    key = (tall, stretch)
    if key not in _SIZED:
        if len(_SIZED) > 64:
            _SIZED.clear()
        shapes = (_resized(name, wide, source, tall, stretch) for name, wide, source in _icons())
        _SIZED[key] = [shape for shape in shapes if shape]
    return _SIZED[key]


def _spread(channel: bytes) -> int:
    """Give every byte a 16-bit lane so lanes can be subtracted without borrowing."""
    lanes = bytearray(len(channel) * 2)
    lanes[0::2] = channel
    return int.from_bytes(lanes, "little")


def _red_flags(bgra: bytes) -> bytes:
    """One byte per pixel: 1 where the colour is the red of our own feed line."""
    blue, green, red = bgra[0::4], bgra[1::4], bgra[2::4]
    count = len(red)
    red16 = _spread(red)

    def lead(margin: int) -> int:
        return red16 + int.from_bytes((512 - margin).to_bytes(2, "little") * count, "little")

    # Bit 9 of a lane is set exactly when red leads by the margin or more.
    ahead = (lead(_RED_OVER_GREEN) - _spread(green)) & (lead(_RED_OVER_BLUE) - _spread(blue))
    ahead = (ahead >> 9) & int.from_bytes(b"\x01\x00" * count, "little")
    flags = ahead.to_bytes(count * 2, "little")[0::2]
    both = int.from_bytes(flags, "little") & int.from_bytes(
        _flags(blue, green, red, _BLUE_MAX, _GREEN_MAX, _RED_MIN), "little"
    )
    return both.to_bytes(count, "little")


def _local_rows(width: int, height: int, bgra: bytes) -> list[tuple[int, int, int, int, bool]]:
    """Feed lines that involve the local player, top to bottom.

    Each is (x0, y0, x1, y1, filled). filled is True for the red-filled line
    of our own death and False for the red-outlined line of our own kill.
    """
    red = _red_flags(bgra)
    run = b"\x01" * max(24, width // 12)
    lines = []  # [first y, last y, x0, x1] of each full-width red stripe
    pos = red.find(run)
    while pos >= 0:
        y, x0 = divmod(pos, width)
        row_end = (y + 1) * width
        if x0 + len(run) <= width:
            stop = red.find(b"\x00", pos, row_end)
            x1 = (row_end if stop < 0 else stop) - y * width
            last = lines[-1] if lines else None
            if last and y - last[1] <= 1 and abs(x0 - last[2]) <= 3 and abs(x1 - last[3]) <= 3:
                last[1] = y
            else:
                lines.append([y, y, x0, x1])
        pos = red.find(run, row_end)
    # A line is LINE_UNITS tall. The capture box is a known share of the
    # window height, which gives the size of one unit in pixels.
    unit = height / (1080 * (KILLFEED_BOX[3] - KILLFEED_BOX[1]))
    shortest, tallest = LINE_UNITS * unit * 0.82, LINE_UNITS * unit * 1.18 + 1
    found = []
    j = len(lines) - 1
    while j >= 0:
        bottom = lines[j]
        match = None
        for i in range(j, -1, -1):
            top = lines[i]
            tall = bottom[1] - top[0] + 1
            if tall > tallest:
                break
            if tall >= shortest and abs(top[2] - bottom[2]) <= 3 and abs(top[3] - bottom[3]) <= 3:
                match = i
                break
        if match is None:
            j -= 1
            continue
        x0, x1 = max(lines[match][2], bottom[2]), min(lines[match][3], bottom[3])
        y0, y1 = lines[match][0], bottom[1] + 1
        inside = sum(red.count(b"\x01", y * width + x0, y * width + x1) for y in range(y0, y1))
        found.append((x0, y0, x1, y1, inside * 2 > (x1 - x0) * (y1 - y0)))
        j = match - 1
    found.reverse()
    return found


def _blobs(rows: list[int]) -> list[tuple[int, int, int, int]]:
    """Separate white shapes in a line as (x, y, width, height)."""
    columns = 0
    for row in rows:
        columns |= row
    columns |= (columns >> 1) & (columns << 1)  # close one-pixel gaps
    blobs = []
    x = 0
    while columns >> x:
        rest = columns >> x
        x += (rest & -rest).bit_length() - 1
        rest = columns >> x
        wide = (~rest & (rest + 1)).bit_length() - 1
        mask = ((1 << wide) - 1) << x
        used = [y for y, row in enumerate(rows) if row & mask]
        blobs.append((x, used[0], wide, used[-1] - used[0] + 1))
        x += wide
    return blobs


def _shape_score(rows: list[int], x: int, y: int, shape) -> float:
    """Shared white pixels over all white pixels, with the shape placed at (x, y)."""
    _name, wide, tall, count, shape_rows = shape
    if x < 0 or y < 0 or y + tall > len(rows):
        return 0.0
    area = (1 << wide) - 1
    shared = seen = 0
    for i, shape_row in enumerate(shape_rows):
        window = (rows[y + i] >> x) & area
        shared += _popcount(window & shape_row)
        seen += _popcount(window)
    return shared / (count + seen - shared)


def _read_line(width: int, bgra: bytes, line, stretch: float, templates) -> tuple[str, float]:
    """Name the weapon icon inside one feed line."""
    x0, y0, x1, y1 = line[:4]
    rows = [_white_bits(bgra[(y * width + x0 + 2) * 4 : (y * width + x1 - 2) * 4], 4) for y in range(y0 + 2, y1 - 2)]
    blobs = [blob for blob in _blobs(rows) if blob[2] >= 4 and blob[3] >= 4]
    # The icon height follows from the line height. Try the nearest half pixel
    # and one pixel either side, since hud_scaling is not known exactly.
    tall = round((y1 - y0) * ICON_UNITS / LINE_UNITS * 2) / 2
    shapes = list(templates)
    for size in (tall - 1, tall, tall + 1):
        shapes.extend(_sized_icons(size, stretch))
    best_name, best_score = "", 0.0
    for bx, by, wide, high in blobs:
        name, score = "", 0.0
        for shape in shapes:
            if abs(shape[1] - wide) > 2 + wide // 10 or abs(shape[2] - high) > 3:
                continue
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    found = _shape_score(rows, bx + dx, by + dy, shape)
                    if found > score:
                        name, score = shape[0], found
        # A blob that looks most like a headshot mark is not the weapon.
        if score > best_score and not name.startswith("-"):
            best_name, best_score = name, score
    return best_name, best_score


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


def classify_weapon(frame, templates=None, kind: str = "") -> tuple[str, float, bool]:
    """Name the weapon in a kill feed capture.

    Returns the weapon name ("" if nothing matched), the match score, and
    whether the local player's own feed line was found. kind picks which
    line to read: the filled one for "local_death", the outlined one for
    "local_kill", otherwise the newest of either.
    """
    global _STRETCH
    if frame is None:
        return "", 0.0, False
    if templates is None:
        templates = _load_templates()
    width, height, bgra = frame
    lines = _local_rows(width, height, bgra)
    if kind in ("local_death", "local_kill"):
        lines = [line for line in lines if line[4] == (kind == "local_death")]
    if lines:
        name, score = "", 0.0
        # Start with the stretch that worked last time; try the rest only if it fails.
        for stretch in sorted(STRETCHES, key=lambda value: value != _STRETCH):
            found = _read_line(width, bgra, lines[-1], stretch, templates)
            if found[1] > score:
                name, score = found
                if score >= 0.75:
                    _STRETCH = stretch
                    break
        return (name[:12] if score >= MATCH_MIN else ""), score, True
    if not templates:
        return "", 0.0, False
    # Our own line was not found. Fall back to sliding the user's templates
    # over the area where the feed normally sits.
    bits = _white_bits(bgra, 4, max(item[1] for item in templates))
    tallest = max(item[2] for item in templates)
    name, score = _best_match(bits, width, (0, 0, width, min(height, height // 3 + tallest)), templates)
    return (name[:12] if score >= MATCH_MIN else ""), score, False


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
            gun, score, outlined = classify_weapon(crop, templates, kind)
            if gun:
                break
        if crop is None:
            print("Kill capture failed:", last_error() or "no frame", flush=True)
            return
        path = save_capture("kill_%s_%s.bmp" % (time.strftime("%H%M%S"), kind), crop)
        where = "own line" if outlined else "own line not found"
        print("Captured %s  gun %s  match %.2f  (%s)" % (path, gun or "?", score, where), flush=True)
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
            return any(row.get("gun") in _RIFLE_LABELS for row in self.seen_guns)

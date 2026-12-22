#!/usr/bin/env python3
"""Tests for kill-moment detection and kill feed reading."""

from __future__ import annotations

import random
import tempfile
import time
import unittest
from pathlib import Path

import killfeed
from killfeed import _load_templates, _local_rows, classify_weapon, kill_event

WHITE = (255, 255, 255)  # colours are BGR
OUTLINE = (0, 0, 225)  # #e10000, around the line of our own kill
DEATH_FILL = (30, 30, 104)  # #630606 at 82% over a mid-grey world
CT_BLUE = (230, 156, 111)
T_YELLOW = (84, 190, 234)

# Two small icon shapes, as rows of text. "#" is a white pixel.
RIFLE = [
    "..............................####.......",
    "..#######################################",
    ".########################################",
    "##########################...............",
    "#######....######..#####.................",
    "#####......#####....####.................",
    "####.......####.....###..................",
    "###........###...........................",
]
PISTOL = [
    "####################",
    "####################",
    "####################",
    "..######....########",
    "..######......######",
    "..######.......#####",
    "..######............",
    "..######............",
]


class Canvas:
    """A kill feed capture drawn the way the game's stylesheet describes it."""

    def __init__(self, width: int = 864, height: int = 453, seed: int = 7) -> None:
        self.width, self.height = width, height
        # One layout unit in pixels: the capture is 42% of a 1080-unit screen.
        self.unit = height / 453.6
        # Dark, noisy game world behind the HUD.
        dim = bytes(value % 110 for value in range(256))
        self.data = bytearray(random.Random(seed).randbytes(width * height * 4).translate(dim))

    def rect(self, x0: int, y0: int, x1: int, y1: int, bgr) -> None:
        for y in range(y0, y1):
            for x in range(x0, x1):
                i = (y * self.width + x) * 4
                self.data[i : i + 3] = bytes(bgr)

    def shape(self, x0: int, y0: int, rows) -> None:
        for dy, row in enumerate(rows):
            for dx, char in enumerate(row):
                if char == "#":
                    self.rect(x0 + dx, y0 + dy, x0 + dx + 1, y0 + dy + 1, WHITE)

    def icon(self, x0: int, y0: int, name: str, stretch: float = 1.0) -> int:
        """Draw one of the game's icons a little off the sizes the reader tries.

        y0 is the top of the feed line. The icon box starts 4 units below it
        and the drawn part of the icon is centred in that box.
        """
        tall = round(24 * self.unit * 1.1 * 2) / 2 - 0.4
        shape = next(item for item in killfeed._sized_icons(tall, stretch) if item[0] == name)
        top = y0 + round(4 * self.unit * 1.1) + (int(tall) - shape[2]) // 2
        self.shape(x0, top, ["".join("#" if row >> x & 1 else "." for x in range(shape[1])) for row in shape[4]])
        return shape[1]

    def feed_line(self, y: int, icons, local: str = "", stretch: float = 1.0) -> None:
        """A feed line at hud_scaling 1.1. local is "kill", "death" or ""."""
        tall = round(31 * self.unit * 1.1)
        edge = max(2, round(2 * self.unit))
        x0, x1 = self.width - round(300 * self.unit * stretch), self.width - 10
        if local == "death":
            self.rect(x0, y, x1, y + tall, DEATH_FILL)
        else:
            self.rect(x0, y, x1, y + tall, (20, 20, 20))
        if local == "kill":
            self.rect(x0, y, x1, y + edge, OUTLINE)
            self.rect(x0, y + tall - edge, x1, y + tall, OUTLINE)
            self.rect(x0, y, x0 + edge, y + tall, OUTLINE)
            self.rect(x1 - edge, y, x1, y + tall, OUTLINE)
        text = y + tall // 3
        self.rect(x0 + 12, text, x0 + 70, text + tall // 3, T_YELLOW)  # attacker name
        x = x0 + 78
        for name in icons:
            x += self.icon(x, y, name, stretch) + round(5 * self.unit)
        self.rect(x + 4, text, x1 - 12, text + tall // 3, CT_BLUE)  # victim name

    def frame(self):
        return self.width, self.height, bytes(self.data)


def write_bmp(path: Path, rows, bpp: int, top_down: bool, margin: int = 3) -> None:
    """Save a shape as a white-on-black BMP with an empty margin around it."""
    width = len(rows[0]) + margin * 2
    grid = ["." * width] * margin + ["." * margin + row + "." * margin for row in rows] + ["." * width] * margin
    height = len(grid)
    step = bpp // 8
    stride = (width * step + 3) // 4 * 4
    body = bytearray()
    for row in grid if top_down else reversed(grid):
        line = bytearray()
        for char in row:
            line.extend((b"\xff" if char == "#" else b"\x00") * 3 + (b"\xff" if step == 4 else b""))
        body.extend(line.ljust(stride, b"\x00"))
    header = (
        b"BM"
        + (54 + len(body)).to_bytes(4, "little")
        + bytes(4)
        + (54).to_bytes(4, "little")
        + (40).to_bytes(4, "little")
        + width.to_bytes(4, "little", signed=True)
        + (-height if top_down else height).to_bytes(4, "little", signed=True)
        + (1).to_bytes(2, "little")
        + bpp.to_bytes(2, "little")
        + bytes(24)
    )
    path.write_bytes(header + bytes(body))


class KillEventTests(unittest.TestCase):
    def test_detects_local_death(self):
        previous = {"player": {"state": {"health": 100, "round_kills": 0}}}
        current = {"player": {"state": {"health": 0, "round_kills": 0}}}
        self.assertEqual(kill_event(previous, current), "local_death")

    def test_detects_local_kill(self):
        previous = {"player": {"state": {"health": 80, "round_kills": 0}}}
        current = {"player": {"state": {"health": 80, "round_kills": 1}}}
        self.assertEqual(kill_event(previous, current), "local_kill")

    def test_ignores_unchanged_state(self):
        state = {"player": {"state": {"health": 100, "round_kills": 1}}}
        self.assertIsNone(kill_event(state, state))

    def test_ignores_spectated_teammate(self):
        me = {"provider": {"steamid": "1"}, "player": {"steamid": "1", "state": {"health": 0, "round_kills": 0}}}
        mate = {"provider": {"steamid": "1"}, "player": {"steamid": "2", "state": {"health": 100, "round_kills": 2}}}
        mate_dead = {"provider": {"steamid": "1"}, "player": {"steamid": "2", "state": {"health": 0, "round_kills": 2}}}
        self.assertIsNone(kill_event(me, mate))
        self.assertIsNone(kill_event(mate, mate_dead))

    def test_own_death_with_steamids(self):
        alive = {"provider": {"steamid": "1"}, "player": {"steamid": "1", "state": {"health": 40}}}
        dead = {"provider": {"steamid": "1"}, "player": {"steamid": "1", "state": {"health": 0}}}
        self.assertEqual(kill_event(alive, dead), "local_death")


class KillFeedReadTests(unittest.TestCase):
    """Reading with the game's own icons, which need no templates."""

    def read(self, canvas, kind=""):
        return classify_weapon(canvas.frame(), [], kind)

    def test_reads_own_kill_line(self):
        canvas = Canvas()
        canvas.feed_line(80, ["AK47"], local="kill")
        gun, score, found = self.read(canvas)
        self.assertEqual(gun, "AK47")
        self.assertGreater(score, 0.8)
        self.assertTrue(found)
        self.assertEqual(_local_rows(*canvas.frame()), [(564, 80, 854, 114, False)])

    def test_reads_own_death_line(self):
        canvas = Canvas()
        canvas.feed_line(80, ["AWP"], local="death")
        self.assertEqual(_local_rows(*canvas.frame()), [(564, 80, 854, 114, True)])
        self.assertEqual(self.read(canvas, "local_death")[0], "AWP")

    def test_event_kind_picks_the_line(self):
        canvas = Canvas()
        canvas.feed_line(80, ["GLOCK"], local="")  # a teammate's kill
        canvas.feed_line(117, ["DEAGLE"], local="death")  # an enemy killed us
        canvas.feed_line(154, ["AK47"], local="kill")  # our own kill, the newest line
        self.assertEqual(self.read(canvas, "local_death")[0], "DEAGLE")
        self.assertEqual(self.read(canvas, "local_kill")[0], "AK47")
        self.assertEqual(self.read(canvas)[0], "AK47")

    def test_death_is_not_read_from_a_kill_line(self):
        canvas = Canvas()
        canvas.feed_line(80, ["AK47"], local="kill")
        self.assertEqual(self.read(canvas, "local_death"), ("", 0.0, False))

    def test_headshot_mark_is_not_the_weapon(self):
        canvas = Canvas()
        canvas.feed_line(80, ["USP_SILENCER", "-HEADSHOT"], local="death")
        self.assertEqual(self.read(canvas, "local_death")[0], "USP_SILENCER")

    def test_line_with_only_a_mark_has_no_weapon(self):
        canvas = Canvas()
        canvas.feed_line(80, ["-SUICIDE"], local="death")
        gun, _score, found = self.read(canvas, "local_death")
        self.assertEqual(gun, "")
        self.assertTrue(found)

    def test_reads_at_1440p(self):
        canvas = Canvas(1152, 604)
        canvas.feed_line(110, ["M4A1_SILENCER", "-HEADSHOT"], local="death")
        self.assertEqual(self.read(canvas, "local_death")[0], "M4A1_SILENCE")

    def test_reads_stretched_4_3(self):
        canvas = Canvas()
        canvas.feed_line(80, ["AK47"], local="death", stretch=4 / 3)
        self.assertEqual(self.read(canvas, "local_death")[0], "AK47")

    def test_every_weapon_reads_as_itself(self):
        names = sorted({icon[0] for icon in killfeed._icons() if not icon[0].startswith("-")})
        self.assertGreater(len(names), 35)
        for name in names:
            canvas = Canvas(seed=len(name))
            canvas.feed_line(80, [name], local="death")
            self.assertEqual(self.read(canvas, "local_death")[0], name[:12], name)

    def test_nothing_without_own_line(self):
        canvas = Canvas()
        canvas.feed_line(80, ["AK47"], local="")
        self.assertEqual(self.read(canvas), ("", 0.0, False))

    def test_truncated_rifle_name_still_counts(self):
        watcher = killfeed.KillFeedWatcher()
        watcher.seen_guns.append({"gun": "M4A1_SILENCE"})
        self.assertTrue(watcher.observed_rifle())


class UserTemplateTests(unittest.TestCase):
    """Hand-made BMP templates still work, also when our own line is not found."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        folder = Path(self.tmp.name)
        write_bmp(folder / "ak47.bmp", RIFLE, 24, top_down=False)
        write_bmp(folder / "glock.bmp", PISTOL, 32, top_down=True)
        self.templates = _load_templates(folder)

    def draw(self, canvas, y, rows):
        canvas.rect(canvas.width - 300, y, canvas.width - 10, y + 24, (20, 20, 20))
        canvas.shape(canvas.width - 200, y + 8, rows)

    def test_loads_and_trims_templates(self):
        self.assertEqual([(t[0], t[1], t[2]) for t in self.templates], [("AK47", 41, 8), ("GLOCK", 20, 8)])
        self.assertEqual(self.templates[0][3], sum(row.count("#") for row in RIFLE))

    def test_finds_template_without_own_line(self):
        canvas = Canvas(865, 453)  # odd width: the icon sits on a skipped column
        self.draw(canvas, 60, PISTOL)
        self.assertEqual(classify_weapon(canvas.frame(), self.templates), ("GLOCK", 1.0, False))

    def test_finds_template_under_bright_sky(self):
        canvas = Canvas()
        canvas.rect(0, 0, 864, 453, (235, 215, 190))  # sky fills the whole area
        self.draw(canvas, 60, RIFLE)
        started = time.perf_counter()
        self.assertEqual(classify_weapon(canvas.frame(), self.templates)[0], "AK47")
        self.assertLess(time.perf_counter() - started, killfeed.MATCH_BUDGET)

    def test_no_match_on_empty_feed(self):
        gun, score, found = classify_weapon(Canvas().frame(), self.templates)
        self.assertEqual((gun, found), ("", False))
        self.assertLess(score, killfeed.MATCH_MIN)

    def test_coloured_names_are_not_icons(self):
        canvas = Canvas()
        canvas.rect(600, 40, 620, 48, T_YELLOW)  # a name block the size of the pistol icon
        self.assertEqual(classify_weapon(canvas.frame(), self.templates)[0], "")


if __name__ == "__main__":
    unittest.main()

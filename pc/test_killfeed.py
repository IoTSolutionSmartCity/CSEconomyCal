#!/usr/bin/env python3
"""Tests for kill-moment detection and kill feed reading."""

from __future__ import annotations

import random
import tempfile
import time
import unittest
from pathlib import Path

import killfeed
from killfeed import _load_templates, _local_row, classify_weapon, kill_event

WHITE = (255, 255, 255)
RED = (0, 0, 225)  # BGR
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
    def __init__(self, width: int, height: int, seed: int = 7) -> None:
        self.width, self.height = width, height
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

    def feed_line(self, y: int, icon, local: bool, attacker=T_YELLOW, victim=CT_BLUE) -> None:
        x0, x1 = self.width - 300, self.width - 10
        self.rect(x0, y, x1, y + 24, (20, 20, 20))
        if local:
            self.rect(x0, y, x1, y + 2, RED)
            self.rect(x0, y + 22, x1, y + 24, RED)
            self.rect(x0, y, x0 + 2, y + 24, RED)
            self.rect(x1 - 2, y, x1, y + 24, RED)
        self.rect(x0 + 10, y + 7, x0 + 90, y + 17, attacker)
        self.shape(x0 + 101, y + 8, icon)
        self.rect(x0 + 180, y + 7, x0 + 270, y + 17, victim)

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
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        folder = Path(self.tmp.name)
        write_bmp(folder / "ak47.bmp", RIFLE, 24, top_down=False)
        write_bmp(folder / "glock.bmp", PISTOL, 32, top_down=True)
        self.templates = _load_templates(folder)

    def test_loads_and_trims_templates(self):
        self.assertEqual([(t[0], t[1], t[2]) for t in self.templates], [("AK47", 41, 8), ("GLOCK", 20, 8)])
        self.assertEqual(self.templates[0][3], sum(row.count("#") for row in RIFLE))

    def test_reads_weapon_from_outlined_line(self):
        canvas = Canvas(864, 453)
        canvas.feed_line(40, RIFLE, local=True)
        gun, score, outlined = classify_weapon(canvas.frame(), self.templates)
        self.assertEqual(gun, "AK47")
        self.assertGreater(score, 0.9)
        self.assertTrue(outlined)

    def test_prefers_newest_outlined_line_over_other_kills(self):
        canvas = Canvas(864, 453)
        canvas.feed_line(40, RIFLE, local=False)  # a teammate's rifle kill
        canvas.feed_line(70, RIFLE, local=True)  # our own earlier kill
        canvas.feed_line(100, PISTOL, local=True)  # the newest line: we died to a pistol
        frame = canvas.frame()
        self.assertEqual(_local_row(*frame), (564, 100, 854, 124))
        self.assertEqual(classify_weapon(frame, self.templates)[0], "GLOCK")

    def test_finds_weapon_without_outline(self):
        canvas = Canvas(865, 453)  # odd width: the icon sits on a skipped column
        canvas.feed_line(60, PISTOL, local=False)
        self.assertIsNone(_local_row(*canvas.frame()))
        self.assertEqual(classify_weapon(canvas.frame(), self.templates)[0], "GLOCK")

    def test_no_match_on_empty_feed(self):
        canvas = Canvas(864, 453)
        gun, score, _outlined = classify_weapon(canvas.frame(), self.templates)
        self.assertEqual(gun, "")
        self.assertLess(score, killfeed.MATCH_MIN)

    def test_finds_weapon_under_bright_sky(self):
        canvas = Canvas(864, 453)
        canvas.rect(0, 0, 864, 453, (235, 215, 190))  # sky fills the whole area
        canvas.feed_line(60, PISTOL, local=False)
        started = time.perf_counter()
        self.assertEqual(classify_weapon(canvas.frame(), self.templates)[0], "GLOCK")
        self.assertLess(time.perf_counter() - started, killfeed.MATCH_BUDGET)

    def test_coloured_names_are_not_icons(self):
        canvas = Canvas(864, 453)
        canvas.rect(600, 40, 620, 48, T_YELLOW)  # a name block the size of the pistol icon
        self.assertEqual(classify_weapon(canvas.frame(), self.templates)[0], "")


if __name__ == "__main__":
    unittest.main()

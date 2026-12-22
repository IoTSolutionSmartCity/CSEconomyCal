#!/usr/bin/env python3
"""Tests for kill-moment detection."""

from __future__ import annotations

import unittest

from killfeed import kill_event


class KillFeedTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()

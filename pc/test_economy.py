#!/usr/bin/env python3
"""Replay tests for the CS2 economy tracker."""

from __future__ import annotations

import time
import unittest

from economy import (
    START_MONEY,
    EconomyTracker,
    loss_bonus,
    merge_state,
    win_reward,
)


def playing_state(**overrides):
    state = {
        "provider": {"name": "Counter-Strike 2", "appid": 730},
        "map": {
            "name": "de_mirage",
            "phase": "live",
            "round": 0,
            "team_ct": {"score": 0, "consecutive_round_losses": 1},
            "team_t": {"score": 0, "consecutive_round_losses": 1},
            "round_wins": {},
        },
        "round": {"phase": "freezetime"},
        "player": {"team": "CT", "name": "Me", "state": {"money": 800, "health": 100}},
    }
    for key, value in overrides.items():
        if key in state and isinstance(state[key], dict) and isinstance(value, dict):
            merge_state(state[key], value)
        else:
            state[key] = value
    return state


def spectator_players(enemy_money, enemy_team="T"):
    players = {}
    for i in range(5):
        players["ct%d" % i] = {
            "name": "CT%d" % (i + 1),
            "team": "CT",
            "state": {"health": 100, "money": 4000, "equip_value": 4200, "round_kills": 0},
            "weapons": {"weapon_0": {"name": "weapon_m4a1", "type": "Rifle"}},
        }
        players["t%d" % i] = {
            "name": "Enemy%d" % (i + 1),
            "team": enemy_team,
            "state": {
                "health": 100 if i else 0,
                "money": enemy_money[i],
                "equip_value": 2700,
                "round_kills": 1 if i == 1 else 0,
            },
            "weapons": {"weapon_0": {"name": "weapon_ak47", "type": "Rifle"}},
        }
    return players


class EconomyTests(unittest.TestCase):
    def setUp(self):
        self.tracker = EconomyTracker()
        self.now = time.time()

    def snap(self, state):
        return self.tracker.update(state, self.now, self.now)

    def test_loss_bonus_ladder(self):
        self.assertEqual(loss_bonus(0), 1400)
        self.assertEqual(loss_bonus(1), 1900)
        self.assertEqual(loss_bonus(2), 2400)
        self.assertEqual(loss_bonus(4), 3400)
        self.assertEqual(loss_bonus(9), 3400)

    def test_win_reward_reasons(self):
        self.assertEqual(win_reward("ct_win_elimination"), 3250)
        self.assertEqual(win_reward("t_win_bomb"), 3500)
        self.assertEqual(win_reward("ct_win_defuse"), 3500)

    def test_pistol_freeze_estimate(self):
        snap = self.snap(playing_state())
        self.assertTrue(snap["live"])
        self.assertEqual(snap["mode"], "estimate")
        self.assertEqual(snap["round"], 1)
        self.assertEqual(snap["loss"], 1900)
        self.assertEqual(snap["win"], 3250)
        self.assertEqual(len(snap["players"]), 5)
        self.assertEqual(snap["players"][0]["name"], "E1")
        self.assertEqual(snap["avg"], START_MONEY)
        self.assertEqual(snap["buy"], "PISTOL")

    def test_pistol_loss_then_second_round_bonus(self):
        self.snap(playing_state())
        live = playing_state()
        live["round"] = {"phase": "live"}
        live["player"]["state"]["money"] = 200
        self.snap(live)
        over = playing_state()
        over["map"]["round"] = 1
        over["map"]["team_t"]["score"] = 1
        over["map"]["team_t"]["consecutive_round_losses"] = 0
        over["map"]["team_ct"]["consecutive_round_losses"] = 2
        over["map"]["round_wins"] = {"1": "t_win_elimination"}
        over["round"] = {"phase": "over", "win_team": "T"}
        snap = self.snap(over)
        # Enemy T won pistol, so their next loss bonus steps down to $1400.
        self.assertEqual(snap["loss"], 1400)
        self.assertGreater(snap["team"], 5 * 1500)

        nxt = playing_state()
        nxt["map"]["round"] = 1
        nxt["map"]["team_t"]["score"] = 1
        nxt["map"]["team_ct"]["consecutive_round_losses"] = 2
        nxt["map"]["team_t"]["consecutive_round_losses"] = 0
        nxt["round"] = {"phase": "freezetime"}
        snap = self.snap(nxt)
        self.assertEqual(snap["round"], 2)
        self.assertEqual(snap["loss"], 1400)
        self.assertIn(snap["buy"], ("ECO", "FORCE", "FULL", "LOW"))

    def test_enemy_loss_streak_raises_bonus(self):
        self.snap(playing_state())
        over = playing_state()
        over["map"]["round"] = 1
        over["map"]["team_ct"]["score"] = 1
        over["map"]["team_t"]["consecutive_round_losses"] = 2
        over["map"]["round_wins"] = {"1": "ct_win_elimination"}
        over["round"] = {"phase": "over", "win_team": "CT"}
        snap = self.snap(over)
        self.assertEqual(snap["loss"], 2400)

    def test_bomb_defuse_awards_t_plant_bonus(self):
        self.snap(playing_state())
        over = playing_state()
        over["map"]["round"] = 1
        over["map"]["team_ct"]["score"] = 1
        over["map"]["round_wins"] = {"1": "ct_win_defuse"}
        over["map"]["team_t"]["consecutive_round_losses"] = 2
        over["round"] = {"phase": "over", "win_team": "CT"}
        self.snap(over)
        book = self.tracker.sides["T"]
        # pistol leftover + 1900 loss + 600 plant
        self.assertGreaterEqual(book.average(), 1900)

    def test_half_reset_on_round_13(self):
        self.tracker.last_processed_round = 12
        self.tracker.sides["T"].money = [9000] * 5
        state = playing_state()
        state["map"]["round"] = 12
        state["map"]["team_ct"]["score"] = 7
        state["map"]["team_t"]["score"] = 5
        state["round"] = {"phase": "freezetime"}
        state["player"]["team"] = "T"
        snap = self.snap(state)
        self.assertEqual(snap["round"], 13)
        self.assertEqual(snap["us"], "T")
        self.assertEqual(snap["enemy"], "CT")
        self.assertLess(snap["avg"], 1000)

    def test_spectator_exact_money(self):
        state = playing_state()
        state["allplayers"] = spectator_players([1200, 800, 500, 4500, 3000])
        snap = self.snap(state)
        self.assertEqual(snap["mode"], "exact")
        self.assertEqual(snap["players"][0]["name"], "Enemy4")
        self.assertEqual(snap["team"], 1200 + 800 + 500 + 4500 + 3000)
        self.assertEqual(snap["players"][0]["gun"], "AK47")
        dead = [p for p in snap["players"] if p["name"] == "Enemy1"][0]
        self.assertFalse(dead["alive"])

    def test_merge_keeps_previous_fields(self):
        base = playing_state()
        merge_state(base, {"player": {"state": {"money": 2500}}, "round": {"phase": "live"}})
        self.assertEqual(base["player"]["state"]["money"], 2500)
        self.assertEqual(base["player"]["state"]["health"], 100)
        self.assertEqual(base["map"]["name"], "de_mirage")
        self.assertEqual(base["round"]["phase"], "live")

    def test_last_round_enemy_kill_guns(self):
        live = playing_state()
        live["round"] = {"phase": "live"}
        live["allplayers"] = spectator_players([2000, 1800, 1600, 1400, 1200])
        live["allplayers"]["t1"]["state"]["round_kills"] = 2
        live["allplayers"]["t1"]["weapons"] = {
            "weapon_0": {"name": "weapon_ak47", "type": "Rifle", "state": "active"}
        }
        live["allplayers"]["t0"]["state"]["round_kills"] = 1
        live["allplayers"]["t0"]["weapons"] = {
            "weapon_0": {"name": "weapon_awp", "type": "SniperRifle", "state": "active"}
        }
        self.snap(live)
        over = playing_state()
        over["map"]["round"] = 1
        over["round"] = {"phase": "over", "win_team": "T"}
        over["allplayers"] = live["allplayers"]
        self.snap(over)
        freeze = playing_state()
        freeze["map"]["round"] = 1
        freeze["round"] = {"phase": "freezetime"}
        freeze["allplayers"] = spectator_players([3000, 2800, 2600, 2400, 2200])
        snap = self.snap(freeze)
        guns = sorted((row["name"], row["gun"], row["n"]) for row in snap["kills"])
        self.assertEqual(guns, [("Enemy1", "AWP", 1), ("Enemy2", "AK47", 2)])

    def test_estimate_does_not_stick_at_200(self):
        self.snap(playing_state())
        live = playing_state()
        live["round"] = {"phase": "live"}
        self.snap(live)
        over = playing_state()
        over["map"]["round"] = 1
        over["map"]["team_t"]["score"] = 1
        over["map"]["round_wins"] = {"1": "t_win_elimination"}
        over["round"] = {"phase": "over", "win_team": "T"}
        self.snap(over)
        nxt = playing_state()
        nxt["map"]["round"] = 1
        nxt["map"]["team_t"]["score"] = 1
        nxt["round"] = {"phase": "freezetime"}
        snap = self.snap(nxt)
        self.assertGreater(snap["avg"], 2000)
        self.assertNotEqual(snap["players"][0]["money"], 200)

    def test_round_two_depends_on_pistol_result(self):
        self.snap(playing_state())
        over = playing_state()
        over["map"]["round"] = 1
        over["map"]["team_t"]["score"] = 1
        over["map"]["round_wins"] = {"1": "t_win_elimination"}
        over["round"] = {"phase": "over", "win_team": "T"}
        self.snap(over)
        nxt = playing_state()
        nxt["map"]["round"] = 1
        nxt["map"]["team_t"]["score"] = 1
        nxt["round"] = {"phase": "freezetime"}
        snap = self.snap(nxt)
        self.assertEqual(snap["buy"], "FORCE")
        self.assertLessEqual(snap["avg_low"], snap["avg"])
        self.assertLessEqual(snap["avg"], snap["avg_high"])
        self.assertGreater(snap["avg_high"], snap["avg_low"])

    def test_timeout_goes_idle(self):
        state = playing_state()
        snap = self.tracker.update(state, self.now, self.now - 30)
        self.assertFalse(snap["live"])


if __name__ == "__main__":
    unittest.main()

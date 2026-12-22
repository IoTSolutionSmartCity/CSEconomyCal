"""CS2 competitive/premier economy tracker for Game State Integration."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

START_MONEY = 800
MAX_MONEY = 16000
OT_START_MONEY = 10000
WIN_ELIM = 3250
WIN_BOMB = 3500
LOSS_BASE = 1400
LOSS_STEP = 500
LOSS_MAX_STEPS = 4
STARTING_LOSS_COUNT = 1
T_PLANT_LOSS_BONUS = 600
CT_KILL_BONUS = 50
PLANT_DEFUSE_BONUS = 300
TEAM_SIZE = 5
GSI_TIMEOUT_S = 15.0

PISTOL_ROUNDS = {1, 13}
HALF_RESET_ROUNDS = {1, 13}

KILL_REWARDS = {
    "weapon_knife": 1500,
    "weapon_knife_t": 1500,
    "weapon_bayonet": 1500,
    "weapon_nova": 900,
    "weapon_mag7": 900,
    "weapon_sawedoff": 900,
    "weapon_xm1014": 600,
    "weapon_mac10": 600,
    "weapon_mp9": 600,
    "weapon_mp7": 600,
    "weapon_mp5sd": 600,
    "weapon_ump45": 600,
    "weapon_bizon": 600,
    "weapon_p90": 300,
    "weapon_awp": 100,
    "weapon_taser": 100,
}

FULL_BUY_COST = {"T": 4700, "CT": 5500}
FORCE_KEEP = 200
ECO_SPEND = 200
PISTOL_SPEND = 650


def clamp_money(value: int) -> int:
    return max(0, min(MAX_MONEY, int(value)))


def loss_bonus(loss_count: int) -> int:
    steps = max(0, min(LOSS_MAX_STEPS, int(loss_count)))
    return LOSS_BASE + LOSS_STEP * steps


def win_reward(reason: str) -> int:
    reason = (reason or "").lower()
    if "bomb" in reason or "defuse" in reason:
        return WIN_BOMB
    return WIN_ELIM


def kill_reward(weapon_name: str) -> int:
    name = (weapon_name or "").lower()
    if name in KILL_REWARDS:
        return KILL_REWARDS[name]
    if "knife" in name or "bayonet" in name:
        return 1500
    return 300


def buy_call(avg_money: int, side: str, pistol: bool) -> str:
    if pistol:
        return "PISTOL"
    if avg_money < 2000:
        return "ECO"
    need = 4500 if side == "CT" else 4000
    if avg_money < need:
        return "FORCE"
    return "FULL"


def estimate_spend(money: int, side: str, pistol: bool) -> int:
    if pistol:
        return min(money, PISTOL_SPEND)
    call = buy_call(money, side, False)
    if call == "ECO":
        return min(money, ECO_SPEND)
    if call == "FORCE":
        return max(0, money - FORCE_KEEP)
    return min(money, FULL_BUY_COST.get(side, 4700))


def other_side(side: str) -> str:
    return "T" if side == "CT" else "CT"


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _team_block(state: dict, side: str) -> dict:
    mapping = state.get("map") or {}
    key = "team_ct" if side == "CT" else "team_t"
    block = mapping.get(key) or {}
    return block if isinstance(block, dict) else {}


def _round_number(state: dict) -> int:
    mapping = state.get("map") or {}
    played = _as_int(mapping.get("round"), 0)
    phase = ((state.get("round") or {}).get("phase") or "").lower()
    map_phase = (mapping.get("phase") or "").lower()
    if map_phase == "gameover":
        return max(1, played)
    if phase in ("over",):
        return max(1, played)
    return played + 1


def _weapon_label(name: str) -> str:
    return str(name or "").replace("weapon_", "").upper()[:12]


def _primary_weapon(weapons: Any) -> str:
    if not isinstance(weapons, dict):
        return ""
    ranked = []
    for item in weapons.values():
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        kind = str(item.get("type") or "")
        if not name:
            continue
        score = 0
        if kind in ("Rifle", "SniperRifle", "Submachine Gun", "Machine Gun", "Shotgun"):
            score = 3
        elif kind == "Pistol":
            score = 2
        elif kind == "Knife":
            score = 1
        ranked.append((score, _weapon_label(name)))
    if not ranked:
        return ""
    ranked.sort(reverse=True)
    return ranked[0][1][:12]


def _active_weapon(weapons: Any) -> str:
    if not isinstance(weapons, dict):
        return ""
    fallback = ""
    for item in weapons.values():
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        if not name:
            continue
        label = _weapon_label(name)
        state = str(item.get("state") or "").lower()
        if state in ("active", "reloading"):
            return label
        if not fallback and str(item.get("type") or "") != "Knife":
            fallback = label
    return fallback or _primary_weapon(weapons)


def _player_rows_from_allplayers(allplayers: dict, side: str) -> list[dict]:
    rows = []
    for steamid, info in allplayers.items():
        if not isinstance(info, dict):
            continue
        if str(info.get("team") or "") != side:
            continue
        st = info.get("state") or {}
        health = _as_int(st.get("health"), 0)
        rows.append(
            {
                "id": str(steamid),
                "name": str(info.get("name") or "Player")[:16],
                "money": clamp_money(_as_int(st.get("money"), 0)),
                "equip": max(0, _as_int(st.get("equip_value"), 0)),
                "hp": health,
                "alive": health > 0,
                "gun": _primary_weapon(info.get("weapons")),
                "kills": _as_int(st.get("round_kills"), 0),
            }
        )
    rows.sort(key=lambda row: (-row["money"], row["name"]))
    return rows[:TEAM_SIZE]


class SideBook:
    def __init__(self) -> None:
        self.reset_half(START_MONEY)

    def reset_half(self, start_money: int) -> None:
        self.loss_count = STARTING_LOSS_COUNT
        self.money = [start_money] * TEAM_SIZE
        self.bought_round = 0
        self.last_buy = "PISTOL"

    def average(self) -> int:
        return int(round(sum(self.money) / TEAM_SIZE))

    def total(self) -> int:
        return int(sum(self.money))

    def apply_payout(self, amount: int) -> None:
        self.money = [clamp_money(m + amount) for m in self.money]

    def apply_buy(self, side: str, round_no: int) -> None:
        if self.bought_round == round_no:
            return
        pistol = round_no in PISTOL_ROUNDS
        spent = []
        for cash in self.money:
            spent.append(clamp_money(cash - estimate_spend(cash, side, pistol)))
        self.money = spent
        self.last_buy = buy_call(self.average() + estimate_spend(self.average(), side, pistol), side, pistol)
        self.bought_round = round_no


class EconomyTracker:
    def __init__(self) -> None:
        self.sides = {"CT": SideBook(), "T": SideBook()}
        self.last_processed_round = 0
        self.last_map = ""
        self.last_phase = ""
        self.us_side = "CT"
        self.seen_live = False
        self.last_kills = []
        self.round_kills = {}

    def reset_match(self) -> None:
        self.sides = {"CT": SideBook(), "T": SideBook()}
        self.last_processed_round = 0
        self.last_phase = ""
        self.seen_live = False
        self.last_kills = []
        self.round_kills = {}

    def _track_enemy_kills(self, allplayers: dict, enemy_side: str, round_phase: str) -> None:
        if not allplayers:
            return
        phase = (round_phase or "").lower()
        if phase == "freezetime":
            if self.round_kills:
                self.last_kills = list(self.round_kills.values())
                self.round_kills = {}
            return
        if phase not in ("live", "over"):
            return
        seen = {}
        for steamid, info in allplayers.items():
            if not isinstance(info, dict) or str(info.get("team") or "") != enemy_side:
                continue
            st = info.get("state") or {}
            kills = _as_int(st.get("round_kills"), 0)
            if kills <= 0:
                continue
            gun = _active_weapon(info.get("weapons")) or _primary_weapon(info.get("weapons"))
            prev = self.round_kills.get(str(steamid), {})
            seen[str(steamid)] = {
                "name": str(info.get("name") or "Enemy")[:12],
                "gun": gun or prev.get("gun") or "",
                "n": kills,
            }
        if seen:
            self.round_kills = seen
        if phase == "over" and self.round_kills:
            self.last_kills = list(self.round_kills.values())

    def update(self, state: dict, now: float, last_gsi: float) -> dict:
        mapping = state.get("map") or {}
        rnd = state.get("round") or {}
        player = state.get("player") or {}
        allplayers = state.get("allplayers") if isinstance(state.get("allplayers"), dict) else {}

        map_name = str(mapping.get("name") or "")
        map_phase = str(mapping.get("phase") or "")
        round_phase = str(rnd.get("phase") or "")
        live = bool(map_name) and (now - last_gsi) <= GSI_TIMEOUT_S and map_phase != ""
        if map_phase == "gameover" and (now - last_gsi) > 4:
            live = False

        if map_name and map_name != self.last_map:
            self.reset_match()
            self.last_map = map_name

        us_side = str(player.get("team") or self.us_side or "CT")
        if us_side not in ("CT", "T"):
            us_side = self.us_side if self.us_side in ("CT", "T") else "CT"
        if self.us_side in ("CT", "T") and us_side != self.us_side and _round_number(state) >= 13:
            self.sides["CT"].reset_half(START_MONEY)
            self.sides["T"].reset_half(START_MONEY)
        self.us_side = us_side
        enemy_side = other_side(us_side)
        self._track_enemy_kills(allplayers, enemy_side, round_phase)

        round_no = _round_number(state)
        if round_no in HALF_RESET_ROUNDS and round_phase == "freezetime" and self.last_processed_round < round_no:
            start = OT_START_MONEY if round_no > 24 else START_MONEY
            if round_no == 1 or self.last_processed_round in (0, 12, 24, 30):
                self.sides["CT"].reset_half(start if round_no > 24 else START_MONEY)
                self.sides["T"].reset_half(start if round_no > 24 else START_MONEY)

        if round_phase == "freezetime":
            self.sides["CT"].apply_buy("CT", round_no)
            self.sides["T"].apply_buy("T", round_no)

        win_team = str(rnd.get("win_team") or "")
        round_wins = mapping.get("round_wins") if isinstance(mapping.get("round_wins"), dict) else {}
        if round_phase == "over" and win_team in ("CT", "T"):
            finished = _as_int(mapping.get("round"), self.last_processed_round)
            if finished <= 0:
                finished = max(1, round_no if round_phase == "over" else round_no - 1)
            if finished > self.last_processed_round:
                reason = str(round_wins.get(str(finished)) or "")
                self._apply_round_result(win_team, reason, allplayers, us_side)
                self.last_processed_round = finished

        if map_phase == "live":
            self.seen_live = True
        self.last_phase = round_phase or map_phase

        enemy_exact = _player_rows_from_allplayers(allplayers, enemy_side) if allplayers else []
        mode = "exact" if len(enemy_exact) >= 1 else "estimate"
        enemy_book = self.sides[enemy_side]
        gsi_losses = _team_block(state, enemy_side).get("consecutive_round_losses")
        loss_count = _as_int(gsi_losses, enemy_book.loss_count) if gsi_losses is not None else enemy_book.loss_count
        next_loss = loss_bonus(loss_count)
        next_win = WIN_ELIM
        pistol = round_no in PISTOL_ROUNDS

        if mode == "exact":
            players = enemy_exact
            team_money = sum(p["money"] for p in players)
            avg_money = int(round(team_money / max(1, len(players))))
            buy = buy_call(avg_money, enemy_side, pistol and round_phase == "freezetime")
            if round_phase != "freezetime" and avg_money < 2000:
                buy = "LOW"
        else:
            avg_money = enemy_book.average()
            team_money = enemy_book.total()
            buy = enemy_book.last_buy if round_phase != "freezetime" else buy_call(
                avg_money + estimate_spend(avg_money, enemy_side, pistol), enemy_side, pistol
            )
            if round_phase == "freezetime":
                buy = buy_call(
                    int(round(sum(min(MAX_MONEY, m + estimate_spend(m, enemy_side, pistol)) for m in enemy_book.money) / TEAM_SIZE)),
                    enemy_side,
                    pistol,
                )
            players = []
            for i, cash in enumerate(enemy_book.money):
                players.append(
                    {
                        "id": "E%d" % (i + 1),
                        "name": "E%d" % (i + 1),
                        "money": cash,
                        "equip": 0,
                        "hp": 100,
                        "alive": True,
                        "gun": "",
                        "kills": 0,
                    }
                )

        score_ct = _as_int(_team_block(state, "CT").get("score"), 0)
        score_t = _as_int(_team_block(state, "T").get("score"), 0)
        us_money = None
        player_state = player.get("state") if isinstance(player.get("state"), dict) else {}
        if "money" in player_state:
            us_money = clamp_money(_as_int(player_state.get("money"), 0))

        return {
            "ok": True,
            "live": live,
            "mode": mode,
            "map": map_name.replace("de_", "").replace("cs_", "")[:16],
            "phase": (round_phase or map_phase or "idle")[:16],
            "round": round_no,
            "score_ct": score_ct,
            "score_t": score_t,
            "us": us_side,
            "enemy": enemy_side,
            "loss": next_loss,
            "win": next_win,
            "win_bomb": WIN_BOMB,
            "plant_loss": T_PLANT_LOSS_BONUS,
            "team": team_money,
            "avg": avg_money,
            "buy": buy,
            "us_money": us_money if us_money is not None else -1,
            "players": players,
            "kills": self.last_kills[:5],
        }

    def _apply_round_result(self, win_team: str, reason: str, allplayers: dict, us_side: str) -> None:
        lose_team = other_side(win_team)
        winner = self.sides[win_team]
        loser = self.sides[lose_team]
        reward = win_reward(reason)
        bonus = loss_bonus(loser.loss_count)
        winner.apply_payout(reward)
        loser.apply_payout(bonus)
        reason_l = (reason or "").lower()
        planted = "bomb" in reason_l or "defuse" in reason_l
        if planted and lose_team == "T":
            loser.apply_payout(T_PLANT_LOSS_BONUS)
        winner.loss_count = max(0, winner.loss_count - 1)
        loser.loss_count = min(LOSS_MAX_STEPS, loser.loss_count + 1)

        if allplayers:
            t_deaths = 0
            for info in allplayers.values():
                if isinstance(info, dict) and info.get("team") == "T":
                    health = _as_int((info.get("state") or {}).get("health"), 0)
                    if health <= 0:
                        t_deaths += 1
            if t_deaths:
                self.sides["CT"].apply_payout(CT_KILL_BONUS * t_deaths)

        # Exact money is preferred on the next snapshot; keep estimate books in sync
        # only as a fallback when allplayers is absent.
        _ = us_side


def merge_state(base: dict, incoming: dict) -> dict:
    if not isinstance(incoming, dict):
        return base
    for key, value in incoming.items():
        if key in ("previously", "added"):
            continue
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            merge_state(base[key], value)
        else:
            base[key] = deepcopy(value)
    return base


def empty_snapshot() -> dict:
    return {
        "ok": True,
        "live": False,
        "mode": "estimate",
        "map": "",
        "phase": "idle",
        "round": 0,
        "score_ct": 0,
        "score_t": 0,
        "us": "",
        "enemy": "",
        "loss": 0,
        "win": 0,
        "win_bomb": 0,
        "plant_loss": 0,
        "team": 0,
        "avg": 0,
        "buy": "",
        "us_money": -1,
        "players": [],
        "kills": [],
    }

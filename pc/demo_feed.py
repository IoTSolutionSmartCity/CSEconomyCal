#!/usr/bin/env python3
"""Feed looping fake CS2 GSI snapshots so the small screen can be previewed."""

from __future__ import annotations

import json
import time
import urllib.request
from pathlib import Path

GSI = "http://127.0.0.1:3000"


def post(payload: dict) -> None:
    req = urllib.request.Request(GSI, data=json.dumps(payload).encode(), method="POST")
    urllib.request.urlopen(req, timeout=3).read()


def serial_port() -> str:
    ports = sorted(Path("/dev").glob("cu.usbmodem*"))
    return str(ports[0]) if ports else ""


def open_serial():
    port = serial_port()
    if not port:
        raise RuntimeError("No ESP32 serial port found")
    try:
        import serial
    except ImportError:
        return open(port, "wb", buffering=0)
    ser = serial.Serial()
    ser.port = port
    ser.baudrate = 115200
    ser.timeout = 0.2
    ser.dtr = False
    ser.rts = False
    ser.open()
    return ser


def push_serial(ser, snap: dict) -> None:
    line = "CSJSON:" + json.dumps(snap, separators=(",", ":")) + "\n"
    data = line.encode()
    if hasattr(ser, "write"):
        ser.write(data)
        if hasattr(ser, "flush"):
            ser.flush()


def players(enemy_money, guns, health=None):
    health = health or [100] * 5
    rows = {}
    names = ["s1mple", "ZywOo", "donk", "m0NESY", "NiKo"]
    for i in range(5):
        rows["t%d" % i] = {
            "name": names[i],
            "team": "T",
            "state": {
                "health": health[i],
                "money": enemy_money[i],
                "equip_value": 800 if enemy_money[i] < 2000 else 4200,
                "round_kills": 1 if i == 0 else 0,
            },
            "weapons": {
                "weapon_0": {
                    "name": guns[i],
                    "type": "Rifle" if "ak" in guns[i] or "m4" in guns[i] else "Pistol",
                    "state": "active",
                }
            },
        }
        rows["c%d" % i] = {
            "name": "CT%d" % (i + 1),
            "team": "CT",
            "state": {"health": 100, "money": 4100, "equip_value": 4700, "round_kills": 0},
            "weapons": {"weapon_0": {"name": "weapon_m4a1", "type": "Rifle"}},
        }
    return rows


SCENES = [
    {
        "hold": 8,
        "payload": {
            "map": {
                "name": "de_mirage",
                "phase": "live",
                "round": 0,
                "team_ct": {"score": 0, "consecutive_round_losses": 1},
                "team_t": {"score": 0, "consecutive_round_losses": 1},
            },
            "round": {"phase": "freezetime"},
            "player": {"team": "CT", "state": {"money": 800, "health": 100}},
            "allplayers": players(
                [800, 800, 800, 800, 800],
                ["weapon_glock", "weapon_glock", "weapon_glock", "weapon_glock", "weapon_glock"],
            ),
        },
    },
    {
        "hold": 8,
        "payload": {
            "map": {
                "name": "de_mirage",
                "phase": "live",
                "round": 3,
                "team_ct": {"score": 3, "consecutive_round_losses": 0},
                "team_t": {"score": 0, "consecutive_round_losses": 3},
            },
            "round": {"phase": "freezetime"},
            "player": {"team": "CT", "state": {"money": 5200, "health": 100}},
            "allplayers": players(
                [1400, 900, 650, 2100, 800],
                ["weapon_tec9", "weapon_glock", "weapon_glock", "weapon_mac10", "weapon_glock"],
            ),
        },
    },
    {
        "hold": 8,
        "payload": {
            "map": {
                "name": "de_inferno",
                "phase": "live",
                "round": 8,
                "team_ct": {"score": 5, "consecutive_round_losses": 1},
                "team_t": {"score": 3, "consecutive_round_losses": 2},
            },
            "round": {"phase": "live"},
            "player": {"team": "CT", "state": {"money": 2750, "health": 64}},
            "allplayers": players(
                [3200, 2800, 4100, 1900, 2500],
                ["weapon_ak47", "weapon_ak47", "weapon_ak47", "weapon_galilar", "weapon_ak47"],
                [100, 0, 47, 100, 12],
            ),
        },
    },
    {
        "hold": 8,
        "payload": {
            "map": {
                "name": "de_nuke",
                "phase": "live",
                "round": 14,
                "team_ct": {"score": 8, "consecutive_round_losses": 0},
                "team_t": {"score": 6, "consecutive_round_losses": 1},
            },
            "round": {"phase": "freezetime"},
            "player": {"team": "T", "state": {"money": 6100, "health": 100}},
            "allplayers": {
                **{
                    "c%d"
                    % i: {
                        "name": name,
                        "team": "CT",
                        "state": {"health": 100, "money": money, "equip_value": 5400, "round_kills": 0},
                        "weapons": {"weapon_0": {"name": "weapon_m4a1_silencer", "type": "Rifle"}},
                    }
                    for i, (name, money) in enumerate(
                        [("ropz", 5600), ("b1t", 4900), ("frozen", 6100), ("broky", 7200), ("jL", 4500)]
                    )
                },
                **{
                    "t%d"
                    % i: {
                        "name": "T%d" % (i + 1),
                        "team": "T",
                        "state": {"health": 100, "money": 6100, "equip_value": 4700, "round_kills": 0},
                        "weapons": {"weapon_0": {"name": "weapon_ak47", "type": "Rifle"}},
                    }
                    for i in range(5)
                },
            },
        },
    },
]


def main():
    print("Demo feed started. Watch the small screen.")
    ser = open_serial()
    try:
        while True:
            for scene in SCENES:
                over = json.loads(json.dumps(scene["payload"]))
                over["round"] = {"phase": "live"}
                guns = ["weapon_ak47", "weapon_awp", "weapon_deagle", "weapon_mac10", "weapon_glock"]
                kills = [2, 1, 1, 0, 0]
                for i in range(5):
                    enemy = over.get("allplayers", {}).get("t%d" % i) or over.get("allplayers", {}).get("c%d" % i)
                    # Prefer the side opposite the local player.
                    us = (over.get("player") or {}).get("team") or "CT"
                    key = ("c%d" if us == "T" else "t%d") % i
                    enemy = over.get("allplayers", {}).get(key)
                    if not enemy:
                        continue
                    enemy["state"]["round_kills"] = kills[i]
                    enemy["weapons"] = {
                        "weapon_0": {
                            "name": guns[i],
                            "type": "Rifle" if i < 2 else "Pistol",
                            "state": "active",
                        }
                    }
                post(over)
                post(scene["payload"])
                snap = json.loads(urllib.request.urlopen("http://127.0.0.1:8765/api/cs", timeout=3).read().decode())
                deadline = time.time() + scene["hold"]
                print(
                    "live=%s mode=%s map=%s R%s %s enemy=%s loss=$%s team=$%s buy=%s"
                    % (
                        snap.get("live"),
                        snap.get("mode"),
                        snap.get("map"),
                        snap.get("round"),
                        snap.get("phase"),
                        snap.get("enemy"),
                        snap.get("loss"),
                        snap.get("team"),
                        snap.get("buy"),
                    )
                )
                while time.time() < deadline:
                    push_serial(ser, snap)
                    time.sleep(1)
    finally:
        ser.close()


if __name__ == "__main__":
    main()

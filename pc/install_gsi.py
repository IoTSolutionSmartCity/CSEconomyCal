#!/usr/bin/env python3
"""Install the CS2 Game State Integration cfg into every found CS2 cfg folder."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CFG_NAME = "gamestate_integration_cseconomy.cfg"
CFG_SRC = ROOT / CFG_NAME
CS2_TAIL = Path("steamapps/common/Counter-Strike Global Offensive/game/csgo/cfg")


def _steam_roots() -> list[Path]:
    roots = []
    env = os.environ
    for key in ("PROGRAMFILES(X86)", "PROGRAMFILES", "STEAM_PATH"):
        value = env.get(key)
        if value:
            roots.append(Path(value) / "Steam")
            roots.append(Path(value))
    roots.extend(
        [
            Path("C:/Program Files (x86)/Steam"),
            Path("C:/Program Files/Steam"),
            Path.home() / "Steam",
            Path.home() / ".steam/steam",
            Path.home() / "Library/Application Support/Steam",
        ]
    )
    unique = []
    seen = set()
    for root in roots:
        key = str(root).lower()
        if key not in seen:
            seen.add(key)
            unique.append(root)
    return unique


def _library_paths(steam_root: Path) -> list[Path]:
    libraries = [steam_root]
    vdf = steam_root / "steamapps" / "libraryfolders.vdf"
    if not vdf.is_file():
        return libraries
    text = vdf.read_text(encoding="utf-8", errors="ignore")
    for match in re.finditer(r'"path"\s+"([^"]+)"', text):
        libraries.append(Path(match.group(1).replace("\\\\", "\\")))
    return libraries


def find_cfg_dirs() -> list[Path]:
    found = []
    seen = set()
    for steam_root in _steam_roots():
        for library in _library_paths(steam_root):
            cfg_dir = library / CS2_TAIL
            key = str(cfg_dir).lower()
            if key in seen:
                continue
            seen.add(key)
            if cfg_dir.is_dir():
                found.append(cfg_dir)
    return found


def install() -> list[Path]:
    if not CFG_SRC.is_file():
        raise FileNotFoundError(CFG_SRC)
    installed = []
    for cfg_dir in find_cfg_dirs():
        dest = cfg_dir / CFG_NAME
        dest.write_bytes(CFG_SRC.read_bytes())
        installed.append(dest)
    return installed


def main() -> int:
    installed = install()
    if not installed:
        print("CS2 cfg folder not found.")
        print("Copy %s into:" % CFG_NAME)
        print("  Steam/steamapps/common/Counter-Strike Global Offensive/game/csgo/cfg")
        return 1
    for path in installed:
        print("Installed", path)
    print("Restart CS2 after installing the cfg.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

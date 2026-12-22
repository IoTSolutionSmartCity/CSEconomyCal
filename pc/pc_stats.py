"""Local machine load snapshot used by the idle ScreenBox PC page."""

from __future__ import annotations

import os
import platform
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PHOTOS = ROOT / "photos"
STARTED = time.time()
PREV_CPU = None


def cpu_times():
    global PREV_CPU
    if os.name == "nt":
        import ctypes

        class FILETIME(ctypes.Structure):
            _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_uint32)]

        idle, kernel, user = FILETIME(), FILETIME(), FILETIME()
        ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user))

        def q(ft):
            return (ft.high << 32) | ft.low

        idle_t, kernel_t, user_t = q(idle), q(kernel), q(user)
        return idle_t, kernel_t + user_t
    if sys.platform == "darwin":
        out = subprocess.check_output(["ps", "-A", "-o", "%cpu="], text=True)
        busy = sum(float(line) for line in out.split() if line)
        cores = os.cpu_count() or 1
        used = max(0, min(100, busy / cores))
        return int((100 - used) * 10), 1000
    idle = total = 0
    with open("/proc/stat", encoding="utf-8") as fh:
        parts = fh.readline().split()
    nums = [int(x) for x in parts[1:]]
    idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
    total = sum(nums)
    return idle, total


def cpu_percent():
    global PREV_CPU
    now = cpu_times()
    if PREV_CPU is None:
        PREV_CPU = now
        time.sleep(0.2)
        now = cpu_times()
    idle0, total0 = PREV_CPU
    idle1, total1 = now
    PREV_CPU = now
    total = total1 - total0
    idle = idle1 - idle0
    if total <= 0:
        return 0
    return max(0, min(100, round(100 * (total - idle) / total)))


def memory():
    if os.name == "nt":
        import ctypes

        class MEM(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_uint32),
                ("load", ctypes.c_uint32),
                ("total", ctypes.c_uint64),
                ("avail", ctypes.c_uint64),
                ("total_page", ctypes.c_uint64),
                ("avail_page", ctypes.c_uint64),
                ("total_virt", ctypes.c_uint64),
                ("avail_virt", ctypes.c_uint64),
                ("avail_ext", ctypes.c_uint64),
            ]

        info = MEM()
        info.length = ctypes.sizeof(MEM)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(info))
        used = info.total - info.avail
        return round(100 * used / info.total), round(info.total / (1024 ** 3), 1)
    if sys.platform == "darwin":
        total = int(subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True))
        page = int(subprocess.check_output(["sysctl", "-n", "hw.pagesize"], text=True))
        stats = subprocess.check_output(["vm_stat"], text=True)
        pages = {}
        for line in stats.splitlines():
            if ":" not in line:
                continue
            key, value = line.split(":", 1)
            digits = value.strip().rstrip(".")
            if digits.isdigit():
                pages[key.strip()] = int(digits)
        free = (
            pages.get("Pages free", 0)
            + pages.get("Pages speculative", 0)
            + pages.get("Pages inactive", 0)
            + pages.get("Pages purgeable", 0)
        ) * page
        used = total - free
        return round(100 * used / total), round(total / (1024 ** 3), 1)
    total = avail = 0
    with open("/proc/meminfo", encoding="utf-8") as fh:
        for line in fh:
            if line.startswith("MemTotal:"):
                total = int(line.split()[1])
            elif line.startswith("MemAvailable:"):
                avail = int(line.split()[1])
    if not total:
        return 0, 0
    return round(100 * (total - avail) / total), round(total / (1024 ** 2), 1)


def disk():
    usage = shutil.disk_usage(str(ROOT.anchor or "/"))
    return round(100 * usage.used / usage.total), round(usage.total / (1024 ** 3), 1)


def gpu():
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.check_output(
            [
                exe,
                "--query-gpu=name,utilization.gpu,memory.used,memory.total,power.draw,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=3,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return None
    if not out:
        return None
    name, util, mem_used, mem_total, power, temp = [p.strip() for p in out.split(",")]
    return {
        "name": name,
        "util": int(float(util)),
        "mem": round(100 * float(mem_used) / float(mem_total)) if float(mem_total) else 0,
        "power_w": None if power in ("", "[N/A]") else round(float(power), 1),
        "temp": None if temp in ("", "[N/A]") else int(float(temp)),
    }


def photo_names():
    if not PHOTOS.is_dir():
        return []
    names = []
    for path in sorted(PHOTOS.iterdir()):
        if path.suffix.lower() in {".jpg", ".jpeg", ".png"}:
            names.append(path.name)
    return names[:40]


def snapshot():
    mem_pct, mem_gb = memory()
    disk_pct, disk_gb = disk()
    gpu_info = gpu()
    cpu = cpu_percent()
    power = gpu_info["power_w"] if gpu_info and gpu_info.get("power_w") is not None else None
    return {
        "host": socket.gethostname(),
        "os": platform.system(),
        "cpu": cpu,
        "cores": os.cpu_count() or 0,
        "ram": mem_pct,
        "ram_gb": mem_gb,
        "disk": disk_pct,
        "disk_gb": disk_gb,
        "gpu": gpu_info,
        "power_w": power,
        "uptime_s": int(time.time() - STARTED),
        "photos": photo_names(),
    }

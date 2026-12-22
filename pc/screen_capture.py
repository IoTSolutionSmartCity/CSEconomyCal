"""Capture the CS2 window from the desktop. PrintWindow is unreliable for CS2."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CAPTURE_DIR = ROOT / "captures"
LAST_ERROR = ""


def last_error() -> str:
    return LAST_ERROR


def _save_bmp(path: Path, width: int, height: int, bgra: bytes) -> None:
    row = width * 4
    pixel_bytes = bytearray()
    for y in range(height - 1, -1, -1):
        pixel_bytes.extend(bgra[y * row : (y + 1) * row])
    header_size = 14 + 40
    file_size = header_size + len(pixel_bytes)
    header = bytearray()
    header.extend(b"BM")
    header.extend(file_size.to_bytes(4, "little"))
    header.extend((0).to_bytes(4, "little"))
    header.extend(header_size.to_bytes(4, "little"))
    header.extend((40).to_bytes(4, "little"))
    header.extend(width.to_bytes(4, "little", signed=True))
    header.extend(height.to_bytes(4, "little", signed=True))
    header.extend((1).to_bytes(2, "little"))
    header.extend((32).to_bytes(2, "little"))
    header.extend((0).to_bytes(4, "little"))
    header.extend(len(pixel_bytes).to_bytes(4, "little"))
    header.extend((0).to_bytes(16, "little"))
    path.write_bytes(bytes(header) + bytes(pixel_bytes))


def _find_cs2_hwnd(user32):
    import ctypes
    from ctypes import wintypes

    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def enum_proc(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.lower()
        if "counter-strike 2" in title or title == "cs2":
            found.append(hwnd)
        return True

    user32.EnumWindows(enum_proc, 0)
    if found:
        return found[0]
    return user32.FindWindowW(None, "Counter-Strike 2")


def capture_cs2_bgra():
    global LAST_ERROR
    LAST_ERROR = ""
    if not sys.platform.startswith("win"):
        LAST_ERROR = "capture only runs on Windows"
        return None
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass

    hwnd = _find_cs2_hwnd(user32)
    if not hwnd:
        LAST_ERROR = "CS2 window not found"
        return None

    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        LAST_ERROR = "could not read CS2 window size"
        return None
    left, top = int(rect.left), int(rect.top)
    width = int(rect.right - rect.left)
    height = int(rect.bottom - rect.top)
    if width < 100 or height < 100:
        LAST_ERROR = "CS2 window is too small"
        return None

    screen_dc = user32.GetDC(0)
    mem_dc = gdi32.CreateCompatibleDC(screen_dc)
    bitmap = gdi32.CreateCompatibleBitmap(screen_dc, width, height)
    gdi32.SelectObject(mem_dc, bitmap)
    # Desktop copy works for windowed and borderless CS2. Exclusive fullscreen can still fail.
    gdi32.BitBlt(mem_dc, 0, 0, width, height, screen_dc, left, top, 0x00CC0020)

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    header = BITMAPINFOHEADER()
    header.biSize = 40
    header.biWidth = width
    header.biHeight = -height
    header.biPlanes = 1
    header.biBitCount = 32
    buf = (ctypes.c_char * (width * height * 4))()
    gdi32.GetDIBits(mem_dc, bitmap, 0, height, buf, ctypes.byref(header), 0)
    gdi32.DeleteObject(bitmap)
    gdi32.DeleteDC(mem_dc)
    user32.ReleaseDC(0, screen_dc)
    LAST_ERROR = ""
    return width, height, bytes(buf)


def crop_bgra(frame, left: int, top: int, right: int, bottom: int):
    width, height, bgra = frame
    left = max(0, min(width, left))
    right = max(left, min(width, right))
    top = max(0, min(height, top))
    bottom = max(top, min(height, bottom))
    out_w = right - left
    out_h = bottom - top
    rows = []
    stride = width * 4
    for y in range(top, bottom):
        start = y * stride + left * 4
        rows.append(bgra[start : start + out_w * 4])
    return out_w, out_h, b"".join(rows)


def killfeed_crop(frame):
    width, height, _bgra = frame
    return crop_bgra(frame, int(width * 0.55), 0, width, int(height * 0.42))


def save_capture(name: str, frame) -> Path:
    CAPTURE_DIR.mkdir(exist_ok=True)
    path = CAPTURE_DIR / name
    width, height, bgra = frame
    _save_bmp(path, width, height, bgra)
    return path


def frame_fingerprint(frame) -> int:
    _w, _h, bgra = frame
    step = max(16, len(bgra) // 4000)
    total = 0
    for i in range(0, len(bgra), step):
        total = (total * 131 + bgra[i]) & 0xFFFFFFFF
    return total

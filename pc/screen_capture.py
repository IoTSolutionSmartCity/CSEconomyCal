"""Copy the CS2 window, or one part of it, from the desktop. PrintWindow is unreliable for CS2."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CAPTURE_DIR = ROOT / "captures"
# Kill feed area of the CS2 window: left, top, right, bottom as fractions.
KILLFEED_BOX = (0.55, 0.0, 1.0, 0.42)
LAST_ERROR = ""
_API = None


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


def _api():
    """Load user32/gdi32 once, with 64-bit safe handle types."""
    global _API
    if _API is not None:
        return _API
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    gdi32 = ctypes.WinDLL("gdi32")
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    signatures = (
        (user32.EnumWindows, wintypes.BOOL, [enum_proc, wintypes.LPARAM]),
        (user32.IsWindowVisible, wintypes.BOOL, [wintypes.HWND]),
        (user32.GetWindowTextLengthW, ctypes.c_int, [wintypes.HWND]),
        (user32.GetWindowTextW, ctypes.c_int, [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]),
        (user32.FindWindowW, wintypes.HWND, [wintypes.LPCWSTR, wintypes.LPCWSTR]),
        (user32.GetForegroundWindow, wintypes.HWND, []),
        (user32.GetWindowRect, wintypes.BOOL, [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]),
        (user32.GetDC, wintypes.HDC, [wintypes.HWND]),
        (user32.ReleaseDC, ctypes.c_int, [wintypes.HWND, wintypes.HDC]),
        (gdi32.CreateCompatibleDC, wintypes.HDC, [wintypes.HDC]),
        (gdi32.CreateCompatibleBitmap, wintypes.HBITMAP, [wintypes.HDC, ctypes.c_int, ctypes.c_int]),
        (gdi32.SelectObject, wintypes.HGDIOBJ, [wintypes.HDC, wintypes.HGDIOBJ]),
        (
            gdi32.BitBlt,
            wintypes.BOOL,
            [wintypes.HDC] + [ctypes.c_int] * 4 + [wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD],
        ),
        (
            gdi32.GetDIBits,
            ctypes.c_int,
            [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT]
            + [ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT],
        ),
        (gdi32.DeleteObject, wintypes.BOOL, [wintypes.HGDIOBJ]),
        (gdi32.DeleteDC, wintypes.BOOL, [wintypes.HDC]),
    )
    for func, restype, argtypes in signatures:
        func.restype = restype
        func.argtypes = argtypes
    _API = (user32, gdi32, enum_proc)
    return _API


def _find_cs2_hwnd(user32, enum_proc):
    import ctypes

    found = []

    @enum_proc
    def collect(hwnd, _lparam):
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

    user32.EnumWindows(collect, 0)
    front = user32.GetForegroundWindow()
    if front in found:
        return front
    if found:
        return found[0]
    return user32.FindWindowW(None, "Counter-Strike 2")


def capture_cs2_bgra(box=None, require_foreground=False):
    """Copy the CS2 window from the desktop as (width, height, BGRA bytes).

    box limits the copy to one part of the window, given as fractions
    (left, top, right, bottom). Only that part is read from the screen.
    """
    global LAST_ERROR
    LAST_ERROR = ""
    if not sys.platform.startswith("win"):
        LAST_ERROR = "capture only runs on Windows"
        return None
    import ctypes
    from ctypes import wintypes

    user32, gdi32, enum_proc = _api()
    hwnd = _find_cs2_hwnd(user32, enum_proc)
    if not hwnd:
        LAST_ERROR = "CS2 window not found"
        return None
    if require_foreground and user32.GetForegroundWindow() != hwnd:
        # The desktop copy would show whatever window covers the game.
        LAST_ERROR = "CS2 is not the active window"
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
    if box:
        x0, y0 = int(width * box[0]), int(height * box[1])
        x1, y1 = int(width * box[2]), int(height * box[3])
        left, top = left + x0, top + y0
        width, height = x1 - x0, y1 - y0
        if width <= 0 or height <= 0:
            LAST_ERROR = "capture box is empty"
            return None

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

    screen_dc = user32.GetDC(None)
    mem_dc = gdi32.CreateCompatibleDC(screen_dc)
    bitmap = gdi32.CreateCompatibleBitmap(screen_dc, width, height)
    old_bitmap = gdi32.SelectObject(mem_dc, bitmap)
    # Desktop copy works for windowed and borderless CS2. Exclusive fullscreen can still fail.
    copied = gdi32.BitBlt(mem_dc, 0, 0, width, height, screen_dc, left, top, 0x00CC0020)
    # GetDIBits needs the bitmap deselected first.
    gdi32.SelectObject(mem_dc, old_bitmap)
    rows = gdi32.GetDIBits(mem_dc, bitmap, 0, height, buf, ctypes.byref(header), 0) if copied else 0
    gdi32.DeleteObject(bitmap)
    gdi32.DeleteDC(mem_dc)
    user32.ReleaseDC(None, screen_dc)
    if not copied or rows != height:
        LAST_ERROR = "could not copy the CS2 window from the screen"
        return None
    return width, height, bytes(buf)


def save_capture(name: str, frame) -> Path:
    CAPTURE_DIR.mkdir(exist_ok=True)
    path = CAPTURE_DIR / name
    width, height, bgra = frame
    _save_bmp(path, width, height, bgra)
    return path


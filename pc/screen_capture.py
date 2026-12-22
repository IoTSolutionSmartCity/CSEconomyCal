"""Capture the CS2 window. Windows uses GDI; other systems return None."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CAPTURE_DIR = ROOT / "captures"


def _save_bmp(path: Path, width: int, height: int, bgra: bytes) -> None:
    row = width * 4
    # BMP stores rows bottom-up and BGRA already matches BMP channel order.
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


def capture_cs2_bgra():
    if not sys.platform.startswith("win"):
        return None
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    hwnd = user32.FindWindowW(None, "Counter-Strike 2")
    if not hwnd:
        return None
    rect = wintypes.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    width = int(rect.right - rect.left)
    height = int(rect.bottom - rect.top)
    if width < 100 or height < 100:
        return None

    hwnd_dc = user32.GetDC(hwnd)
    mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
    bitmap = gdi32.CreateCompatibleBitmap(hwnd_dc, width, height)
    gdi32.SelectObject(mem_dc, bitmap)
    # PW_CLIENTONLY | PW_RENDERFULLCONTENT
    printed = user32.PrintWindow(hwnd, mem_dc, 3)
    if not printed:
        gdi32.BitBlt(mem_dc, 0, 0, width, height, hwnd_dc, 0, 0, 0x00CC0020)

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
    header.biCompression = 0
    buf = (ctypes.c_char * (width * height * 4))()
    gdi32.GetDIBits(mem_dc, bitmap, 0, height, buf, ctypes.byref(header), 0)
    gdi32.DeleteObject(bitmap)
    gdi32.DeleteDC(mem_dc)
    user32.ReleaseDC(hwnd, hwnd_dc)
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
    # CS2 kill feed sits in the top-right corner.
    return crop_bgra(frame, int(width * 0.62), int(height * 0.04), int(width * 0.995), int(height * 0.38))


def save_capture(name: str, frame) -> Path:
    CAPTURE_DIR.mkdir(exist_ok=True)
    path = CAPTURE_DIR / name
    width, height, bgra = frame
    _save_bmp(path, width, height, bgra)
    return path

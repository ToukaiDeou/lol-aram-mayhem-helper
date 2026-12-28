"""Read a client rectangle from the desktop into a top-down 32-bit DIB."""
import ctypes as ct
from ctypes import wintypes as wt

import cv2
import numpy as np


class BitmapInfoHeader(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("width", wt.LONG), ("height", wt.LONG),
                ("planes", wt.WORD), ("bits", wt.WORD), ("compression", wt.DWORD),
                ("image_size", wt.DWORD), ("xppm", wt.LONG), ("yppm", wt.LONG),
                ("colors", wt.DWORD), ("important", wt.DWORD)]


# Private DLL wrappers keep pointer-sized signatures local to this module.
_user = ct.WinDLL("user32")
_gdi = ct.WinDLL("gdi32")
_user.GetDC.restype = _gdi.CreateCompatibleDC.restype = wt.HDC
_gdi.CreateDIBSection.restype = wt.HBITMAP
_gdi.SelectObject.restype = wt.HGDIOBJ


def capture_rgb(x, y, width, height, size, *, analyze=None):
    """Optional analyzer may copy ROIs while the full-resolution DIB is alive."""
    screen = _user.GetDC(None)
    if not screen:
        raise OSError("GetDC")
    screen = wt.HDC(screen)
    dc = bitmap = original = None
    try:
        dc = wt.HDC(_gdi.CreateCompatibleDC(screen))
        if not dc:
            raise OSError("CreateCompatibleDC")
        w, h = width, height
        header = BitmapInfoHeader(ct.sizeof(BitmapInfoHeader), w, -h, 1, 32)
        data = ct.c_void_p()
        bitmap = wt.HBITMAP(_gdi.CreateDIBSection(screen, ct.byref(header), 0,
                                                 ct.byref(data), None, 0))
        if not bitmap or not data:
            raise OSError("CreateDIBSection")
        original = wt.HGDIOBJ(_gdi.SelectObject(dc, bitmap))
        if not original:
            raise OSError("SelectObject")
        # SRCCOPY. Flush before reading the DIB, then area-average the same
        # pixels as the PIL fallback (thin, dim borders matter for detection).
        if not _gdi.BitBlt(dc, 0, 0, w, h, screen, x, y, 0x00CC0020) or not _gdi.GdiFlush():
            raise OSError("BitBlt")
        pixels = (ct.c_ubyte * (w*h*4)).from_address(data.value)
        bgra = np.frombuffer(pixels, dtype=np.uint8).reshape(h, w, 4)
        small = cv2.resize(bgra, size, interpolation=cv2.INTER_AREA)
        rgb = cv2.cvtColor(small, cv2.COLOR_BGRA2RGB)
        return analyze(rgb, bgra) if analyze else rgb
    finally:
        if original:
            _gdi.SelectObject(dc, original)
        if bitmap:
            _gdi.DeleteObject(bitmap)
        if dc:
            _gdi.DeleteDC(dc)
        _user.ReleaseDC(None, screen)

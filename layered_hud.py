"""Pillow RGBA drawing and per-pixel presentation on a passive Tk HWND."""
import ctypes as ct
from ctypes import wintypes as wt
from functools import lru_cache
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from card_overlay import PASSIVE, WS_EX_LAYERED, handle, style
from shop_capture import BitmapInfoHeader


class BlendFunction(ct.Structure):
    _fields_ = [("op", wt.BYTE), ("flags", wt.BYTE), ("opacity", wt.BYTE), ("format", wt.BYTE)]


_user = ct.WinDLL("user32", use_last_error=True)
_gdi = ct.WinDLL("gdi32", use_last_error=True)
_gdi.CreateCompatibleDC.restype = wt.HDC
_gdi.CreateDIBSection.restype = wt.HBITMAP
_gdi.SelectObject.restype = wt.HGDIOBJ
ULW_ALPHA, AC_SRC_ALPHA = 2, 1


def premultiplied_bgra(image):
    return image.convert("RGBa").tobytes("raw", "BGRa")


def reset_layer(win):
    # Tk uses SetLayeredWindowAttributes for the color key. Windows requires
    # clearing WS_EX_LAYERED once before switching the same window to ULW.
    hwnd, flags = handle(win), style(win)
    _user.SetWindowLongW(hwnd, -20, flags & ~WS_EX_LAYERED)
    _user.SetWindowLongW(hwnd, -20, flags | PASSIVE)
    if style(win) & PASSIVE != PASSIVE:
        raise OSError("Cannot enable passive layered window")


def present(win, image, x, y):
    width, height = image.size
    dc = wt.HDC(_gdi.CreateCompatibleDC(None))
    if not dc:
        raise ct.WinError(ct.get_last_error())
    bitmap = original = None
    try:
        info = BitmapInfoHeader(ct.sizeof(BitmapInfoHeader), width, -height, 1, 32)
        bits = ct.c_void_p()
        bitmap = wt.HBITMAP(_gdi.CreateDIBSection(dc, ct.byref(info), 0, ct.byref(bits), None, 0))
        if not bitmap or not bits:
            raise ct.WinError(ct.get_last_error())
        ct.memmove(bits, premultiplied_bgra(image), width*height*4)
        original = wt.HGDIOBJ(_gdi.SelectObject(dc, bitmap))
        if not original:
            raise ct.WinError(ct.get_last_error())
        blend = BlendFunction(0, 0, 255, AC_SRC_ALPHA)
        if not _user.UpdateLayeredWindow(handle(win), None, ct.byref(wt.POINT(x, y)),
                                         ct.byref(wt.SIZE(width, height)), dc, ct.byref(wt.POINT()),
                                         0, ct.byref(blend), ULW_ALPHA):
            raise ct.WinError(ct.get_last_error())
    finally:
        if original:
            _gdi.SelectObject(dc, original)
        if bitmap:
            _gdi.DeleteObject(bitmap)
        _gdi.DeleteDC(dc)


@lru_cache(maxsize=48)
def face(size, bold=False):
    fonts = Path(os.environ.get("SystemRoot", r"C:\Windows"))/"Fonts"
    for name in (("msyhbd.ttc",) if bold else ()) + ("msyh.ttc", "simhei.ttf", "simsun.ttc"):
        try:
            return ImageFont.truetype(str(fonts/name), max(1, size))
        except OSError:
            continue
    raise OSError("No suitable Chinese font")


def draw_strip(frame, box, parts, scale):
    """Fit hinted glyphs to the ID column, letting their shadow fade outside it."""
    x, y, right, bottom = box
    h = bottom-y
    if scale < .75:
        parts = [(s.replace(" · ", "·"), color) for s, color in parts]
    for size in range(max(9, round(14*scale)), 3, -1):
        runs = [(s, color, face(size, i == 0)) for i, (s, color) in enumerate(parts)]
        lengths = [font.getlength(s) for s, _, font in runs]
        bounds = [font.getbbox(s, anchor="ls") for s, _, font in runs]
        top, low = min(b[1] for b in bounds), max(b[3] for b in bounds)
        if sum(lengths) <= right-x-2 and low-top <= h-4:
            break

    # Keep a transparent margin beyond Pillow's entire blur kernel. Drawing the
    # ink separately prevents the stroke from replacing antialiased edge pixels.
    radius = 1.25*scale
    margin = 4 + round(4*radius)
    size = (right-x + 2*margin, h + 2*margin)
    ink = Image.new("RGBA", size)
    outline = Image.new("L", size)
    pen, mask = ImageDraw.Draw(ink), ImageDraw.Draw(outline)
    cursor, baseline = margin, margin + round((h-top-low)/2)
    for (text, color, font), length in zip(runs, lengths):
        pos = round(cursor), baseline
        mask.text(pos, text, font=font, fill=255, stroke_width=1, anchor="ls")
        pen.text(pos, text, font=font, fill=color, anchor="ls")
        cursor += length

    # Compensate for the varying left bearing of the first digit or ideograph.
    visible = ink.getchannel("A").point(lambda a: 255 if a >= 128 else 0).getbbox()
    if not visible:
        return
    origin = x-visible[0], y-margin
    shadow = Image.new("RGBA", size)
    shadow.putalpha(outline.filter(ImageFilter.GaussianBlur(radius)).point(lambda a: max(0, a-5)*.55))
    frame.alpha_composite(shadow, origin)
    shadow.putalpha(outline.point(lambda a: a*.60))
    frame.alpha_composite(shadow, (origin[0], origin[1]+1))
    stroke = Image.new("RGBA", size, "#05080C")
    stroke.putalpha(outline.point(lambda a: a*.92))
    frame.alpha_composite(stroke, origin)
    frame.alpha_composite(ink, origin)

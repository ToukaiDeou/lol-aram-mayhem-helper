"""Pillow RGBA drawing and per-pixel presentation on a passive Tk HWND."""
import ctypes as ct
from ctypes import wintypes as wt
from functools import lru_cache
import os
from pathlib import Path

from PIL import Image, ImageChops, ImageColor, ImageDraw, ImageFilter, ImageFont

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


def draw_strip(frame, box, parts, accent, me, scale):
    """All ink is fitted to the original client box. Only the shadow extends below it."""
    x, y, right, bottom = box
    h = bottom-y
    pad = max(4, round(7*scale))
    if scale < .75:
        parts = [(s.replace(" · ", "·"), color) for s, color in parts]
    for size in range(max(9, round(13*scale)), 3, -1):
        runs = [(s, color, face(size, i == 0)) for i, (s, color) in enumerate(parts)]
        lengths = [font.getlength(s) for s, _, font in runs]
        bounds = [font.getbbox(s, anchor="ls") for s, _, font in runs]
        top, low = min(b[1] for b in bounds), max(b[3] for b in bounds)
        w = round(sum(lengths))+2*pad
        if w <= right-x and low-top <= h-3:
            break
    w = min(w, right-x)
    # Supersample the small silhouette, keeping glyphs hinted at physical size.
    factor = 4
    shape = Image.new("RGBA", (factor*w, factor*h))
    pen = ImageDraw.Draw(shape)
    edge = (227, 191, 116, 230) if me else (123, 148, 157, 153)
    pen.rounded_rectangle((0, 0, shape.width-1, shape.height-1), max(6, round(12*scale)),
                          fill=(7, 16, 24, 202), outline=edge, width=factor)
    pen.rounded_rectangle((0, 2*factor, 2*factor-1, shape.height-2*factor-1), factor, fill=accent)
    shape = shape.resize((w, h), Image.Resampling.LANCZOS)
    # Limit shadows to the outside so the center keeps its intended opacity.
    mask = Image.new("L", (w+8, h+8))
    mask.paste(125, (4, 6, w+4, h+6))
    shadow = Image.new("RGBA", mask.size)
    mask = mask.filter(ImageFilter.GaussianBlur(1.6))
    ImageDraw.Draw(mask).rectangle((4, 4, w+3, h+3), fill=0)
    shadow.putalpha(mask)
    frame.alpha_composite(shadow, (x-4, y-4))
    ink = Image.new("RGBA", (w, h))
    pen = ImageDraw.Draw(ink)
    pen.line((1, 3, 1, h-4), fill=(*ImageColor.getrgb(accent), 130), width=3)
    if me:
        pen.line((3, 1, w-4, 1), fill=(255, 215, 140, 68))
    glow = ink.filter(ImageFilter.GaussianBlur(2))
    glow.putalpha(ImageChops.multiply(glow.getchannel("A"), shape.getchannel("A")))
    shape.alpha_composite(glow)
    ink = Image.new("RGBA", (w, h))
    pen = ImageDraw.Draw(ink)
    cursor, baseline = pad, round((h-top-low)/2)
    for (text, color, font), length in zip(runs, lengths):
        pen.text((round(cursor), baseline), text, font=font, fill=color, anchor="ls")
        cursor += length
    shape.alpha_composite(ink)
    frame.alpha_composite(shape, (x, y))

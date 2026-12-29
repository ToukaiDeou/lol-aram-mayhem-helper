"""Use real Tk demo images when Windows cannot capture a non-input desktop."""
import ctypes
from ctypes import wintypes
from unittest.mock import patch

from PIL import Image, ImageGrab, ImageTk

from card_overlay import user32


def on_input_desktop():
    def name(handle):
        buf = ctypes.create_unicode_buffer(256)
        size = wintypes.DWORD()
        if user32.GetUserObjectInformationW(wintypes.HANDLE(handle), 2, buf,
                                           ctypes.sizeof(buf), ctypes.byref(size)):
            return buf.value

    user32.OpenInputDesktop.restype = user32.GetThreadDesktop.restype = wintypes.HANDLE
    desktop = user32.OpenInputDesktop(0, False, 1)
    if not desktop:
        return False
    try:
        current = user32.GetThreadDesktop(ctypes.windll.kernel32.GetCurrentThreadId())
        active = name(desktop)
        return bool(active and active == name(current))
    finally:
        user32.CloseDesktop(wintypes.HANDLE(desktop))


def prepare_demo_capture(case, overlay, method):
    if on_input_desktop():
        return
    draw = getattr(overlay, method)

    def capture(layout, *args):
        draw(layout, *args)
        # Read the canvas on its owner thread before the scanner starts.
        frame = Image.new("RGB", (layout.width, layout.height))
        items = overlay.canvas.find_withtag("demo")
        for item, photo in zip(items, overlay.demo_images, strict=True):
            xy = tuple(map(round, overlay.canvas.coords(item)))
            frame.paste(ImageTk.getimage(photo), xy)

        def grab(*, bbox, **kwargs):
            l, t, r, b = bbox
            return frame.crop((l-layout.left, t-layout.top, r-layout.left, b-layout.top))

        case.enterContext(patch.object(ImageGrab, "grab", grab))
        print("GUI | 非输入桌面，使用 Tk 演示卡片像素验证 WinRT 和窗口联动", flush=True)

    case.enterContext(patch.object(overlay, method, capture))

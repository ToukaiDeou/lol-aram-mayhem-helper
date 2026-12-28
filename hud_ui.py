"""Non-activating, clickable Tk surfaces measured in scaled client pixels."""
import tkinter as tk
from tkinter import font
from card_overlay import (HWND_TOPMOST, SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW,
                          handle, style, user32)
from tft_guide import work_area
from ui_theme import BG_DEEP, BORDER_ACCENT, FONT_FAMILY, FONT_MONO, TEXT_PRIMARY


class Hud:
    def __init__(self, root):
        self.win = win = tk.Toplevel(root, takefocus=False)
        win.withdraw()
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        self.canvas = tk.Canvas(win, bg=BG_DEEP, highlightthickness=0, takefocus=False)
        self.canvas.pack(fill="both", expand=True)
        self.visible = False
        self.fonts = {}
        self.callbacks = []
        win.update_idletasks()
        self.passive()

    def passive(self):
        user32.SetWindowLongW(handle(self.win), -20, style(self.win) | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)

    def px(self, n):
        return round(self.scale * n)

    def begin(self, width, height, bounds):
        x, y, w, h = bounds
        self.scale = min(max(1, self.win.winfo_fpixels("1i") / 96), (w-20)/width, (h-30)/height)
        self.width, self.height = self.px(width), self.px(height)
        for tag, event, callback in self.callbacks:
            self.canvas.tag_unbind(tag, event, callback)
        self.callbacks.clear()
        self.canvas.delete("all")
        self.box(0, 0, width-1, height-1, BG_DEEP, BORDER_ACCENT)

    def box(self, x, y, r, b, fill, edge="", tag=""):
        return self.canvas.create_rectangle(*map(self.px, (x, y, r, b)), fill=fill, outline=edge, tags=tag)

    def text(self, x, y, value, size=12, color=TEXT_PRIMARY, bold=False, width=None, anchor="w", tag="", *, mono=False):
        key = (self.px(size), bold, mono)
        if key not in self.fonts:
            self.fonts[key] = font.Font(self.win, family=FONT_MONO if mono else FONT_FAMILY,
                                        size=-key[0], weight="bold" if bold else "normal")
        face = self.fonts[key]
        value = str(value).replace("\n", " ")
        if width and face.measure(value) > self.px(width):
            while value and face.measure(value+"…") > self.px(width):
                value = value[:-1]
            value += "…"
        self.canvas.create_text(self.px(x), self.px(y), text=value, font=face, fill=color, anchor=anchor, tags=tag)

    def strip(self, width, color, thickness=2):
        self.box(1, 1, width-1, 1+thickness, color)

    def on(self, tag, event, fn):
        self.callbacks.append((tag, event, self.canvas.tag_bind(tag, event, fn)))

    def bind(self, tag, command, rect=None, fill=None, hover=None):
        def highlight(active):
            self.canvas.configure(cursor="hand2" if active else "")
            if rect is not None:
                self.canvas.itemconfigure(rect, fill=hover if active else fill)

        self.on(tag, "<Button-1>", lambda _: command())
        self.on(tag, "<Enter>", lambda _: highlight(True))
        self.on(tag, "<Leave>", lambda _: highlight(False))

    def place(self, x, y):
        if not self.visible:
            self.win.geometry(f"{self.width}x{self.height}+{x}+{y}")
            self.win.deiconify()
            self.win.update_idletasks()
            self.passive()
            self.visible = True
        user32.SetWindowPos(handle(self.win), HWND_TOPMOST, x, y, self.width, self.height, SWP_NOACTIVATE)

    def ensure_topmost(self):
        if self.visible:
            user32.SetWindowPos(handle(self.win), HWND_TOPMOST, 0, 0, 0, 0,
                                SWP_NOACTIVATE | SWP_NOMOVE | SWP_NOSIZE)

    def hide(self):
        if self.visible:
            self.win.withdraw()
            self.visible = False


def desktop(root):
    area = work_area((root.winfo_rootx(), root.winfo_rooty()))
    if area:
        return area.left, area.top, area.right-area.left, area.bottom-area.top
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()

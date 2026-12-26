"""Click-through Tk canvas backed by a non-activating Win32 top-level window."""
import ctypes
from ctypes import wintypes
import tkinter as tk
from tkinter import font as tkfont

from PIL import ImageTk

from recommender import short_reason

KEY = "#ff00fe"
WS_EX_TOPMOST = 0x8
WS_EX_TRANSPARENT = 0x20
WS_EX_TOOLWINDOW = 0x80
WS_EX_LAYERED = 0x80000
WS_EX_NOACTIVATE = 0x08000000
PASSIVE = WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
user32 = ctypes.windll.user32
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetWindow.restype = wintypes.HWND
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, wintypes.UINT]
SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE = 1, 2, 4, 16
SWP_FRAMECHANGED = 0x20
HWND_TOPMOST = -1


def handle(widget):
    return wintypes.HWND(user32.GetAncestor(widget.winfo_id(), 2))


def style(widget):
    return user32.GetWindowLongW(handle(widget), -20)


def set_passive(widget, enabled=True):
    flags = style(widget)
    if enabled:
        widget._passive_added = getattr(widget, "_passive_added", 0) | (PASSIVE & ~flags)
        flags |= PASSIVE
    else:
        flags &= ~getattr(widget, "_passive_added", 0)
        widget._passive_added = 0
    user32.SetWindowLongW(handle(widget), -20, flags)
    user32.SetWindowPos(handle(widget), None, 0, 0, 0, 0,
                        SWP_NOACTIVATE | SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_FRAMECHANGED)


class BadgeGeometry:
    """All dimensions, including font sizes and baselines, are in client pixels."""

    def __init__(self, canvas, content_width):
        self.content_width = content_width
        scale = content_width / 1920

        def px(value):
            return max(1, round(value * scale))

        self.half_width = px(152)
        self.pad = px(11)
        self.gap = px(3)
        self.border = px(2)
        self.fonts = {
            role: tkfont.Font(root=canvas, family="Microsoft YaHei UI", size=-px(size), weight=weight)
            for role, size, weight in (("rank", 16, "bold"), ("name", 15, "bold"), ("win", 19, "bold"),
                                       ("pick", 14, "normal"), ("reason", 12, "normal"))
        }
        heights = {role: font.metrics("linespace") for role, font in self.fonts.items()}
        self.header = px(7)
        self.header_bottom = self.header + max(heights["rank"], heights["name"]) + px(5)
        self.win = self.header_bottom + px(4)
        self.pick = self.win + heights["win"] + self.gap
        self.reason = self.pick + heights["pick"] + px(5)
        self.height = self.reason + heights["reason"] + px(7)
        self.tft_header_bottom = self.header + heights["rank"] + px(5)
        self.tft_lines = (self.header, *(self.tft_header_bottom + px(3) + i*(heights["reason"]+px(2)) for i in range(5)))
        self.tft_height = self.tft_lines[-1] + heights["reason"] + px(7)

    def boxes(self, layout, count, offset, height=None):
        height = self.height if height is None else height
        for x, y in layout.anchors(count, offset):
            cx = x - layout.left
            top = max(self.border, min(y-layout.top, layout.height-height-self.border))
            yield cx-self.half_width, top, cx+self.half_width, top+height


class CardOverlay:
    def __init__(self, root):
        self.win = tk.Toplevel(root, takefocus=False)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.configure(bg=KEY)
        self.win.geometry("1x1+0+0")
        self.win.attributes("-transparentcolor", KEY, "-topmost", True)
        self.canvas = tk.Canvas(self.win, bg=KEY, highlightthickness=0, takefocus=False)
        self.canvas.pack(fill="both", expand=True)
        self.win.update_idletasks()
        set_passive(self.win)
        self.win.deiconify()
        self.win.update_idletasks()
        set_passive(self.win)
        self.layout = None
        self.demo_images = []
        self.drawn = []
        self._geometry = None

    def _badge_geometry(self, layout):
        width = layout.content[2]
        if self._geometry is None or width != self._geometry.content_width:
            self._geometry = BadgeGeometry(self.canvas, width)
        return self._geometry

    def position(self, layout):
        root = self.win.master
        panel = handle(root)
        panel_in_front = panel.value == user32.GetForegroundWindow() and style(root) & WS_EX_TOPMOST
        after = panel if panel_in_front else HWND_TOPMOST
        flags = SWP_NOACTIVATE
        if layout == self.layout:
            flags |= SWP_NOMOVE | SWP_NOSIZE
        user32.SetWindowPos(handle(self.win), after, layout.left, layout.top, layout.width, layout.height, flags)
        if self.layout != layout:
            self.win.update_idletasks()
        self.layout = layout

    def ensure_above_game(self, game_hwnd):
        """UI tick hook. Repair stacking only while the supplied game is still foreground."""
        game = getattr(game_hwnd, "value", game_hwnd)
        if self.layout is None or not game or game != user32.GetForegroundWindow():
            return
        overlay = handle(self.win)
        if style(self.win) & WS_EX_TOPMOST:
            if not user32.GetWindowLongW(wintypes.HWND(game), -20) & WS_EX_TOPMOST:
                return
            # Walk the topmost band from the game toward the front.
            previous = user32.GetWindow(game, 3)  # GW_HWNDPREV
            hwnd = previous
            while hwnd:
                if hwnd == overlay.value:
                    return
                hwnd = user32.GetWindow(hwnd, 3)
            after = previous or HWND_TOPMOST
        else:
            after = HWND_TOPMOST
        user32.SetWindowPos(overlay, after, 0, 0, 0, 0, SWP_NOACTIVATE | SWP_NOSIZE | SWP_NOMOVE)

    def clear(self):
        self.canvas.delete("all")
        self.demo_images.clear()
        self.drawn.clear()
        self.layout = None
        user32.SetWindowPos(handle(self.win), None, 0, 0, 1, 1, SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE)

    def background(self, layout, frame, count):
        self.clear()
        self.position(layout)
        for x, _, w, _ in layout.titles(count, False):
            x -= layout.left
            box = (x-int(w*.16)-2, int(layout.height*.19)-2,
                   x+int(w*1.16)+3, int(layout.height*.735)+3)
            photo = ImageTk.PhotoImage(frame.crop(box), master=self.win)
            self.demo_images.append(photo)
            self.canvas.create_image(box[0], box[1], anchor="nw", image=photo, tags="demo")

    def tft_background(self, layout, frame):
        self.clear()
        self.position(layout)
        photo = ImageTk.PhotoImage(frame, master=self.win)
        self.demo_images.append(photo)
        self.canvas.create_image(0, 0, anchor="nw", image=photo, tags="demo")

    def calibration(self, layout, count, offset, *, tft=False):
        self.clear()
        self.position(layout)
        geo = self._badge_geometry(layout)
        boxes = geo.boxes(layout, count, offset, geo.tft_height if tft else None)
        for i, (title, box) in enumerate(zip(layout.titles(count), boxes), 1):
            x, y, w, h = title
            x, y = x-layout.left, y-layout.top
            left, top, right, _ = box
            self.canvas.create_rectangle(x, y, x+w, y+h, outline="#6ee3d3", width=geo.border, dash=(6, 4))
            self.canvas.create_rectangle(*box, outline="#eacb7e", width=geo.border)
            self.canvas.create_text((left+right)//2, top+geo.header, anchor="n", text=f"{i} · 标注上沿",
                                    fill="#fff1b3", font=geo.fonts["rank"])

    def tft_calibration(self, layout):
        self.calibration(layout, 3, 0, tft=True)
        x, y, w, h = layout.heading()
        x, y = x-layout.left, y-layout.top
        geo = self._badge_geometry(layout)
        self.canvas.create_rectangle(x, y, x+w, y+h, outline="#91a9f8", width=geo.border, dash=(6, 4))
        self.canvas.create_text(x+w//2, y+geo.header, anchor="n", text="强化符文界面标题",
                                fill="#c4d1ff", font=geo.fonts["name"])
        for x, y, w, h in layout.rerolls():
            x, y = x-layout.left, y-layout.top
            self.canvas.create_rectangle(x, y, x+w, y+h, outline="#e2a0b8", width=geo.border, dash=(5, 4))

    def _label(self, x, y, text, color, font, width, *, suffix="", anchor="nw"):
        """Fit the actual canvas item, including fallback glyphs, bearings and grade."""
        canvas = self.canvas
        item = canvas.create_text(x, y, anchor=anchor, text=text+suffix, fill=color, font=font, tags="badge")

        def fits():
            left, _, right, _ = canvas.bbox(item)
            return right-left <= width

        if not fits():
            lo, hi = 0, len(text)
            while lo < hi:
                mid = (lo+hi+1)//2
                canvas.itemconfigure(item, text=text[:mid]+"…"+suffix)
                if fits():
                    lo = mid
                else:
                    hi = mid-1
            canvas.itemconfigure(item, text=text[:lo]+"…"+suffix)
        return canvas.bbox(item)

    def _decorate_card(self, box, header_bottom, *, highlight=False, border_color="#2B4662",
                       header_fill="#0F1E2F", body_fill="#0B1624", accent_line="#0AC8B9", divider_y=None, geo=None):
        """Draw crisp Hextech card chrome while keeping exactly ONE rectangle item per badge."""
        left, top, right, bottom = box
        b = geo.border
        # Single canonical rectangle per badge (preserves layout/test invariants)
        self.canvas.create_rectangle(*box, fill=body_fill, outline=border_color, width=b, tags="badge")
        # Header band as a polygon (not a rectangle)
        hb = min(bottom - b, top + header_bottom)
        self.canvas.create_polygon(
            left + b, top + b, right - b, top + b, right - b, hb, left + b, hb,
            fill=header_fill, outline="", tags="badge",
        )
        # Header separator hairline
        self.canvas.create_line(left + b, hb, right - b, hb,
                                fill="#8E7342" if highlight else "#233C56", width=1, tags="badge")
        if divider_y is not None:
            self.canvas.create_line(left + geo.pad, divider_y, right - geo.pad, divider_y,
                                    fill="#1B324A", width=1, tags="badge")
        if highlight:
            # Glowing top arcane teal accent + Hextech gold corner brackets
            self.canvas.create_line(left + b, top + b, right - b, top + b,
                                    fill=accent_line, width=max(2, b), tags="badge")
            arm = max(6, round(12 * geo.content_width / 1920))
            for cx, cy, dx, dy in (
                (left, top, arm, arm),
                (right, top, -arm, arm),
                (left, bottom, arm, -arm),
                (right, bottom, -arm, -arm),
            ):
                self.canvas.create_line(cx + dx, cy, cx, cy, cx, cy + dy,
                                        fill="#F4DC9A", width=max(2, b), tags="badge")

    def badges(self, layout, cards, offset=0, playstyle=""):
        self.position(layout)
        self.canvas.delete("badge")
        self.drawn.clear()
        geo = self._badge_geometry(layout)
        for box, (rank, row) in zip(geo.boxes(layout, len(cards), offset), cards):
            left, top, right, _ = box
            is_top = rank == 1
            color = "#F3D999" if is_top else "#7B9BB8"
            border = "#C8AA6E" if is_top else "#2B4662"
            header_fill = "#162A3F" if is_top else "#0F1E2F"
            self._decorate_card(
                box, geo.header_bottom,
                highlight=is_top,
                border_color=border,
                header_fill=header_fill,
                body_fill="#091320" if is_top else "#0B1624",
                divider_y=top + geo.reason - max(2, geo.gap),
                geo=geo,
            )
            x, end = left+geo.pad, right-geo.pad
            width = end-x
            header = "★ 首选推荐" if is_top else f"#{rank}" if rank else "—"
            rank_box = self._label(x, top+geo.header, header, color, geo.fonts["rank"], width)
            if row is None:
                self._label(x, top+geo.win, "标题待识别", "#8EA4B8", geo.fonts["name"], width)
                continue
            self.drawn.append((row.id, rank))
            grade_color = {"S+": "#FFD86B", "S": "#6CE9DC", "A": "#86E2A8"}.get(row.grade, "#ECF2F7")
            self._label(end, top+geo.header, row.name, grade_color, geo.fonts["name"],
                        end-rank_box[2]-geo.gap, suffix="  "+row.grade, anchor="ne")
            win = f"{row.rate:.1%}" if row.rate is not None else "—"
            if row.rate is not None and row.delta is not None:
                win += f" ({row.delta*100:+.1f}pp)"
            win_color = ("#5EF0E2" if (row.delta is None or row.delta >= 0)
                         else "#F3A89A" if row.delta < -0.025 else "#85DFD6")
            self._label(x, top+geo.win, f"胜率 {win}", win_color, geo.fonts["win"], width)
            pick = f"{row.pick:.1%}" if row.pick is not None else "—"
            low = "  ·  低样本" if row.low and row.games > 0 and row.rate is not None else ""
            self._label(x, top+geo.pick, f"选取率 {pick}{low}", "#F2DA9F", geo.fonts["pick"], width)
            reason = short_reason(row)
            if playstyle and playstyle not in reason:
                reason = playstyle + " · " + reason
            self._label(x, top+geo.reason, reason, "#c3d0da", geo.fonts["reason"], width)

    def tft_badges(self, layout, cards):
        self.position(layout)
        self.canvas.delete("badge")
        self.drawn.clear()
        geo = self._badge_geometry(layout)

        def rate(value):
            return f"{value:.1%}" if value is not None else "—"

        for box, card in zip(geo.boxes(layout, len(cards), 0, geo.tft_height), cards):
            left, top, right, _ = box
            highlight = bool(card.preferred or card.rank == 1)
            color = "#F3D999" if card.preferred else "#7CE8DC" if card.rank == 1 else "#9CB8D4"
            border = "#C8AA6E" if card.preferred else "#0AC8B9" if card.rank == 1 else "#2B4662"
            self._decorate_card(
                box, geo.tft_header_bottom,
                highlight=highlight,
                border_color=border,
                header_fill="#182B40" if highlight else "#0F1E2F",
                body_fill="#091320" if highlight else "#0B1624",
                accent_line="#F3D999" if card.preferred else "#0AC8B9",
                geo=geo,
            )
            x = left + geo.pad
            width = right - geo.pad - x
            name = ("★ " if card.preferred else "") + card.name
            title_y, rates_y, extra_y, footer_y, rating_y, context_y = geo.tft_lines
            self._label(x, top+title_y, name, color, geo.fonts["rank"], width,
                        suffix="  "+card.grade if card.grade else "")
            rates = f"登场 {rate(card.play_rate)}  登顶 {rate(card.first)}  前四 {rate(card.top4)}"
            self._label(x, top+rates_y, rates, "#6CE9DC", geo.fonts["reason"], width)
            average = f"{card.average:.2f}" if card.average is not None else "—"
            games = f"{card.games:,}" if card.games is not None else "—"
            extra = f"均名 {average}  场次 {games}"
            if card.selection is not None:
                extra += f"  选择 {rate(card.selection)}"
            self._label(x, top+extra_y, extra, "#F2DA9F", geo.fonts["reason"], width)
            self._label(x, top+footer_y, card.footer, "#9EB4C6", geo.fonts["reason"], width)
            rank = ("同屏评级并列最高" if card.tied else "同屏评级最高") if card.rank == 1 else ""
            rating = " · ".join(filter(None, (card.rating_source, rank)))
            self._label(x, top+rating_y, rating or "该符文暂无可确认评级", "#BBD0DF", geo.fonts["reason"], width)
            context = " · ".join(filter(None, ("★ 置顶阵容契合" if card.preferred else "", card.category)))
            self._label(x, top+context_y, context, color, geo.fonts["reason"], width)
            self.drawn.append((card.name, card.rank))

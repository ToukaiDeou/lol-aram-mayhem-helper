"""Read-only squad overlay. Passive draft labels and an optional in-game panel."""
import ctypes
from ctypes import wintypes
import json
import time
from tkinter import font

from PIL import Image, ImageDraw
import layered_hud

from augment_scanner import GameLayout, _game_image
from card_overlay import KEY, SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE, handle, set_passive, user32
from game_profiles import ACTIVE_PHASES, TFT_PROFILES
from hud_ui import Hud, desktop
from tft_guide import work_area
from mmr_estimator import band, team_summary
from ui_theme import (AK_CYAN, AK_YELLOW, BG_BUTTON_HOVER, BG_CARD, BG_CARD_ALT, BG_DEEP,
                      BG_HEADER, BG_SELECTED, BORDER_ACCENT, FONT_FAMILY, TEXT_PRIMARY, TEXT_SECONDARY)

WIDTH, TITLE, BODY = 382, 34, 198
TIERS = {"high": ("高分", AK_YELLOW), "mid": ("中分", AK_CYAN),
         "casual": ("娱乐", TEXT_SECONDARY), "all": ("待定", TEXT_SECONDARY)}


def preferences(*paths):
    for path in paths:
        try:
            cfg = json.loads(path.read_bytes())["team_hud"]
            offsets = {}
            pos = cfg.get("game")
            if isinstance(pos, list) and len(pos) == 2 and all(type(n) is int for n in pos):
                offsets["game"] = tuple(pos)
            return cfg.get("auto") is not False, offsets
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return True, {}


def foreground_team(draft, sidebar=None, previous=None):
    """Revalidate even a cached HWND. RCLIENT is a fallback for restricted processes."""
    front = user32.GetForegroundWindow()
    if not front:
        return None
    target = previous if front == sidebar else front
    if not target:
        return None
    hwnd = wintypes.HWND(target)
    if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
        return None
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    image = _game_image(pid.value) if pid.value else ""
    if draft and not image:
        name = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, name, len(name))
        if name.value.casefold() != "rclient":
            return None
    elif image != ("leagueclientux.exe" if draft else "league of legends.exe"):
        return None
    rect, origin = wintypes.RECT(), wintypes.POINT()
    if (not user32.GetClientRect(hwnd, ctypes.byref(rect))
            or not user32.ClientToScreen(hwnd, ctypes.byref(origin))
            or rect.right < 640 or rect.bottom < 360):
        return None
    return target, GameLayout(origin.x, origin.y, rect.right, rect.bottom)


def dock(client, area, size, offset=(0, 0), outside=True):
    left, top, right, bottom = area
    width, height = size
    edge = client.left + client.width
    x = edge+6 if outside and edge+6+width <= right else edge-width-8
    y = client.top + max(12, round(client.height*.08))
    x = max(left, min(x, right-width))
    y = max(top, min(y, bottom-height))
    return (max(left, min(x+offset[0], right-width)),
            max(top, min(y+offset[1], bottom-height)))


def row_status(e):
    if not e.games:
        return {"查询中": "查询中…", "暂无近期海斗样本": "零样本"}.get(e.status, e.status or "零样本")
    streak = f" · {abs(e.streak)}连{'胜' if e.streak > 0 else '败'}" if e.streak else ""
    return f"{e.games}局{streak}"


DRAFT_INK = {"high": "#F0C860", "mid": "#3CC8E8", "casual": "#A6B0BC", "all": "#A6B0BC"}


def draft_boxes(width, height):
    """Half-open client pixels, calibrated at 1600x900. Round edges independently.

    Banners begin at (21, 118 + 100*i). Spells occupy x=23..56, portraits
    end at 148. The name and ID lines end at y=+48 and +70. Keep x>=354
    free for trades and leave the bench (x>=324, y<=77) untouched.
    """
    def box(top, bottom):
        return (round(158*width/1600), round(top*height/900),
                round(354*width/1600), round(bottom*height/900))

    return box(83, 108), tuple(box(191+i*100, 214+i*100) for i in range(5))


class DraftHud(Hud):
    def __init__(self, root):
        super().__init__(root)
        self.win.configure(bg=KEY)
        self.win.attributes("-transparentcolor", KEY)
        self.canvas.configure(bg=KEY)
        self.layout = self.scene = self.rows = None
        self.drawn = {}
        self.layered = True

    def passive(self):
        set_passive(self.win)

    def face(self, size):
        if size not in self.fonts:
            self.fonts[size] = font.Font(self.canvas, family=FONT_FAMILY, size=-size)
        return self.fonts[size]

    def strip_text(self, tag, box, tier, parts, me=False):
        key = tier, parts, me
        if self.drawn.get(tag) == key:
            return
        self.drawn[tag] = key
        c = self.canvas
        c.delete(tag)
        x, y, right, bottom = box
        pad = max(4, self.px(7))
        available = right-x-2*pad
        if self.scale < .75:
            parts = [(s.replace(" · ", "·"), color) for s, color in parts]
        # Negative Tk sizes are physical pixels, independent of desktop DPI.
        for size in range(max(10, self.px(13)), 5, -1):
            face = self.face(size)
            length = sum(face.measure(s) for s, _ in parts)
            if length <= available and face.metrics("linespace") <= bottom-y:
                break
        edge = "#9C844B" if me else "#30434A"
        end = min(right, x+length+pad*2)
        c.create_rectangle(x, y, end-1, bottom-1, outline=edge, fill="#0B1117", tags=tag)
        c.create_rectangle(x, y+1, x+max(2, self.px(2)), bottom-1, outline="",
                           fill=DRAFT_INK[tier], tags=tag)
        cursor = x+pad
        for text, color in parts:
            c.create_text(cursor, (y+bottom)//2, anchor="w", text=text, fill=color,
                          font=face, tags=tag)
            cursor += face.measure(text)

    def preview(self, names, frame=None):
        c = self.canvas
        px = self.px
        pen = ImageDraw.Draw(frame) if frame is not None else None

        def rect(box, fill, outline):
            if pen:
                pen.rectangle(box, fill, outline)
            else:
                c.create_rectangle(*box, fill=fill, outline=outline)

        def label(x, y, text, ink, size=16, center=False):
            if pen:
                pen.text((x, y), text, ink, layered_hud.face(px(size)), anchor="mm" if center else "lm")
            else:
                c.create_text(x, y, text=text, anchor="center" if center else "w",
                              font=self.face(px(size)), fill=ink)

        rect((0, px(63), px(400), px(630)), "#08141C", "#685434")
        label(px(22), px(95), "选人预览", "#CDB986")
        for i, (name, hero) in enumerate(names):
            y = 118+i*100
            rect((px(21), px(y), px(385), px(y+100)), "#12232F", "#414034")
            oval = pen.ellipse if pen else c.create_oval
            oval((px(70), px(y+13), px(145), px(y+88)), outline="#AE915A", width=2)
            label(px(108), px(y+50), f"0{i+1}", "#CDB986", 24, True)
            for dy, text, ink in ((39, hero, "#E6DABF"), (62, name, "#B4B2A7")):
                label(px(158), px(y+dy), text, ink)

    def render_frame(self):
        w, h, names = self.scene
        frame = Image.new("RGBA", (self.width, self.height))
        if names:
            self.preview(names, frame)
        summary, seats = draft_boxes(w, h)
        for tag, box in [("summary", summary), *[(f"seat{i}", b) for i, b in enumerate(seats)]]:
            tier, parts, me = self.drawn[tag]
            layered_hud.draw_strip(frame, box, parts, DRAFT_INK[tier], me, self.scale)
        return frame

    def show(self, client, rows, demo=False):
        w, h = client.width, client.height
        names = tuple((name, hero) for _, name, hero, _ in rows) if demo else ()
        scene = w, h, names
        if self.scene != scene:
            self.scene = scene
            self.scale = h/900
            self.canvas.delete("all")
            self.drawn.clear()
            if demo:
                self.preview(names)
            self.rows = None
        changed = self.rows != rows
        if changed:
            self.rows = rows
            self.paint(rows, w, h)
        first = not self.visible
        size = (self.px(400), self.px(632)) if demo else (w, h)
        if first or client != self.layout or (self.width, self.height) != size:
            self.layout = client
            self.width, self.height = size
            self.place(client.left, client.top)
        if self.layered and (first or changed):
            try:
                frame = self.render_frame()
                if first:
                    layered_hud.reset_layer(self.win)
                layered_hud.present(self.win, frame, client.left, client.top)
            except (OSError, ValueError, MemoryError, AttributeError, ctypes.ArgumentError):
                # Restore Tk color-key redirection even after a failed ULW call.
                self.layered = False
                self.win.attributes("-transparentcolor", "")
                self.win.attributes("-transparentcolor", KEY)
                self.passive()

    def paint(self, rows, w, h):
        summary, seats = draft_boxes(w, h)
        score, tier, count = team_summary([row[3] for row in rows])
        self.strip_text("summary", summary, tier, (
            ("海斗均分 ", "#D2C4A4"), (f"{score if count else '—'} · {TIERS[tier][0]}", DRAFT_INK[tier]),
            (f" · {count}/5", "#B4BEC7")))
        for i, box in enumerate(seats):
            me, _, _, e = rows[i] if i < len(rows) else (False, "", "", None)
            tier = band(e.score) if e and e.score is not None else "all"
            ink = DRAFT_INK[tier]
            if e and e.games and e.score is not None:
                parts = [(f"{e.score} {TIERS[tier][0]}", ink),
                         (f" · {e.wins/e.games:.0%} · {e.games}局", "#D1D9DC")]
                if e.streak:
                    parts.append((f" {abs(e.streak)}连胜", "#85D6AD") if e.streak > 0
                                 else (f" {-e.streak}连败", "#EC9479"))
            else:
                parts = [(row_status(e) if e else "等待队友…", ink)]
            self.strip_text(f"seat{i}", box, tier, parts, me)


class TeamHud:
    def __init__(self, app):
        self.app = app
        self.draft = DraftHud(app.root)
        self.game = GamePanel(app, self.toggle)
        self.scope = self.target = None
        self.requested = self.lowered = False
        self.next_raise = 0.

    @property
    def visible(self):
        return self.draft.visible or self.game.visible

    def hide(self):
        self.target = None
        self.draft.hide()
        self.game.hide()

    def reset(self):
        self.hide()
        self.scope = None
        self.requested = self.game.folded = False

    def panel_order(self, draft):
        # Leave the full-size terminal behind the client even when F7 wasn't used.
        # Restore its usual topmost mode only after the game has finished.
        root = self.app.root
        if draft and not self.lowered and root.attributes("-topmost"):
            root.attributes("-topmost", False)
            if self.target and not self.app.hidden:
                user32.SetWindowPos(handle(root), self.target, 0, 0, 0, 0,
                                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
            self.lowered = True
        elif not draft and self.lowered and self.app.state.phase not in ACTIVE_PHASES:
            root.attributes("-topmost", True)
            self.lowered = False

    def phase(self):
        app, s = self.app, self.app.state
        if app.mode == "demo_team":
            return "demo"
        if (app.mode != "live" or app.runtime.mode.profile in TFT_PROFILES or not app.permitted()
                or not (s.queue in (2400, 450) or s.game_mode == "KIWI")):
            return None
        if s.phase == "ChampSelect":
            return "draft"
        if s.phase in ACTIVE_PHASES:
            return "game"

    def toggle(self):
        self.sync(toggle=True)

    def sync(self, *, toggle=False):
        app, s = self.app, self.app.state
        phase = self.phase()
        if self.lowered and phase != "draft":
            self.panel_order(False)
        if not phase:
            if self.scope:
                self.reset()
            return
        scope = (phase, s.match_key)
        if self.scope != scope:
            self.reset()
            self.scope = scope
            self.requested = phase == "demo" or (phase == "draft" and app.auto_team.get())
        if toggle:
            self.requested = not self.requested
        if not self.requested:
            self.hide()
            return
        if phase == "demo":
            x, y, w, h = desktop(app.root)
            scale = min(1.2, (h-20)/632, (w-20)/400)
            client = GameLayout(x+(w-round(400*scale))//2, y+(h-round(690*scale))//2,
                                round(1600*scale), round(900*scale))
        else:
            sidebar = handle(self.game.win).value if phase == "game" else None
            found = foreground_team(phase == "draft", sidebar, self.target)
            if not found:
                self.hide()
                return
            self.target, client = found
            if phase == "draft":
                self.panel_order(True)
        # myTeam order is visual order. Cell IDs only key asynchronous history.
        rows = tuple((p.me, p.name or "匿名队友", app.hero_name(p.hero), app.estimate_for(p))
                     for p in s.players[:5])
        if phase == "game":
            if not self.game.drag:
                self.game.update_rows(client, rows)
        else:
            self.draft.show(client, rows, phase == "demo")
        if time.monotonic() >= self.next_raise:
            for surface in (self.draft, self.game, self.game.body):
                surface.ensure_topmost()
            self.next_raise = time.monotonic()+.4


class GamePanel(Hud):
    def __init__(self, app, toggle):
        super().__init__(app.root)
        self.app = app
        self.toggle = toggle
        self.body = Hud(app.root)
        self.win.attributes("-alpha", .95)
        self.body.win.attributes("-alpha", .94)
        set_passive(self.body.win)
        self.drag = self.drawn = None
        self.folded = False
        self.canvas.bind("<B1-Motion>", self.move)
        self.canvas.bind("<ButtonRelease-1>", self.release)

    def hide(self):
        self.drag = None
        self.body.hide()
        super().hide()

    def fold(self):
        self.folded = not self.folded
        self.app.team_hud.sync()

    def start(self, event):
        self.drag = (event.x_root, event.y_root, *self.position)

    def move(self, event):
        if self.drag:
            x, y, left, top = self.drag
            dx, dy = left+event.x_root-x-self.base[0], top+event.y_root-y-self.base[1]
            self.position = dock(self.client, self.area, self.size, (dx, dy), False)
            self.place_pair()

    def release(self, _):
        if self.drag:
            self.drag = None
            self.app.team_offsets["game"] = tuple(x-y for x, y in zip(self.position, self.base))
            self.app.save_settings()

    def place_pair(self):
        x, y = self.position
        self.place(x, y)
        if self.folded:
            self.body.hide()
        else:
            first = not self.body.visible
            self.body.place(x, y+self.height)
            if first:
                set_passive(self.body.win)

    def update_rows(self, client, rows):
        app = self.app
        work = work_area((client.left+client.width//2, client.top+client.height//2))
        if work:
            area = work.left, work.top, work.right, work.bottom
        else:
            x, y, w, h = desktop(app.root)
            area = x, y, x+w, y+h
        key = rows, self.folded, area, client
        if self.visible and self.drawn == key:
            return
        self.drawn = key
        self.client, self.area = client, area
        limit = min(area[2]-area[0]-20, max(WIDTH, client.width//3),
                    (area[3]-area[1]-30)*WIDTH//(BODY+TITLE))
        bounds = (0, 0, limit+20, area[3]-area[1])
        self.paint(rows, bounds)
        self.size = self.width, self.height + (0 if self.folded else self.body.height)
        self.base = dock(client, area, self.size, outside=False)
        offset = app.team_offsets.get("game", (0, 0))
        self.position = dock(client, area, self.size, offset, outside=False)
        self.place_pair()

    def paint(self, rows, bounds):
        score, tier, n = team_summary([row[3] for row in rows])
        label, color = TIERS[tier]
        width = 324 if self.folded else WIDTH
        self.begin(width, TITLE, bounds)
        self.box(1, 1, width-1, TITLE-1, BG_HEADER, tag="drag")
        self.box(1, 1, 66, 3, AK_YELLOW)
        self.box(66, 1, width-1, 3, AK_CYAN)
        self.box(9, 9, 61, 28, AK_YELLOW, tag="drag")
        self.text(35, 18, "SQUAD", 14, BG_DEEP, True, anchor="center", tag="drag", mono=True)
        self.text(73, 18, f"均分  {score if n else '—'}   ·   {label}   ·   {n}/5", 14, color, True, tag="drag")
        self.on("drag", "<Button-1>", self.start)
        for x, tag, text, command in ((width-61, "fold", "+" if self.folded else "—", self.fold),
                                      (width-31, "close", "×", self.toggle)):
            rect = self.box(x, 5, x+28, 32, BG_HEADER, tag=tag)
            self.text(x+14, 18, text, 16, TEXT_PRIMARY, True, anchor="center", tag=tag)
            self.bind(tag, command, rect, BG_HEADER, BG_BUTTON_HOVER)
        if self.folded:
            return
        b = self.body
        b.begin(WIDTH, BODY, bounds)
        for x, text in ((11, "队员"), (103, "英雄"), (178, "估分"), (222, "分段"), (261, "胜率"), (303, "近期战绩")):
            b.text(x, 12, text, 11, TEXT_SECONDARY)
        for i in range(5):
            y = 38+i*26
            b.box(1, y-13, WIDTH-1, y+13, BG_CARD_ALT if i%2 else BG_CARD)
            if i >= len(rows):
                b.text(11, y, "等待队友…", 12, TEXT_SECONDARY)
                continue
            me, name, hero, e = rows[i]
            if me:
                b.box(1, y-13, WIDTH-1, y+13, BG_SELECTED)
                b.box(1, y-13, 4, y+13, AK_CYAN)
            badge, ink = TIERS[band(e.score) if e.score is not None else "all"]
            b.text(11, y, ("我 · " if me else "")+name, 13, TEXT_PRIMARY, me, 86)
            b.text(103, y, hero, 12, TEXT_PRIMARY, width=66)
            b.text(178, y, e.score if e.score is not None else "—", 15, ink, True, mono=True)
            b.text(222, y, badge if e.score is not None else "—", 12, ink)
            b.text(261, y, f"{e.wins/e.games:.0%}" if e.games else "—", 13, mono=True)
            b.text(303, y, row_status(e), 12, TEXT_PRIMARY if e.games else TEXT_SECONDARY, width=75)
        b.box(1, 155, WIDTH-1, BODY-1, BG_HEADER)
        b.box(1, 155, WIDTH-1, 156, BORDER_ACCENT)
        b.text(11, 167, "选人战绩", 11, AK_CYAN, True)
        b.text(62, 167, "近期海斗估算", 11, TEXT_SECONDARY)
        b.text(WIDTH-10, BODY-12, "拖动移位  ·  Alt+T 显隐", 11, TEXT_SECONDARY, anchor="e")

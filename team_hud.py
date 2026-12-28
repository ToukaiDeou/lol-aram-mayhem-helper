"""Read-only squad overlay. Only the title bar accepts mouse input."""
import ctypes
from ctypes import wintypes
import json
import time

from augment_scanner import GameLayout, _game_image
from card_overlay import SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE, handle, set_passive, user32
from game_profiles import ACTIVE_PHASES, TFT_PROFILES
from hud_ui import Hud, desktop
from tft_guide import work_area
from mmr_estimator import band, team_summary
from ui_theme import (AK_CYAN, AK_YELLOW, BG_BUTTON_HOVER, BG_CARD, BG_CARD_ALT, BG_DEEP,
                      BG_HEADER, BG_SELECTED, BORDER_ACCENT, TEXT_PRIMARY, TEXT_SECONDARY)

WIDTH, TITLE, BODY = 382, 34, 198
TIERS = {"high": ("高分", AK_YELLOW), "mid": ("中分", AK_CYAN),
         "casual": ("娱乐", TEXT_SECONDARY), "all": ("待定", TEXT_SECONDARY)}


def preferences(*paths):
    for path in paths:
        try:
            cfg = json.loads(path.read_bytes())["team_hud"]
            offsets = {}
            for mode in ("draft", "game"):
                pos = cfg.get(mode)
                if isinstance(pos, list) and len(pos) == 2 and all(type(n) is int for n in pos):
                    offsets[mode] = tuple(pos)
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


class TeamHud(Hud):
    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        # Separate layered surface so every click below the bar reaches League.
        self.body = Hud(app.root)
        self.body.win.attributes("-alpha", .99)
        set_passive(self.body.win)
        self.scope = self.target = self.drag = self.drawn = None
        self.folded = self.requested = False
        self.next_raise = 0.
        self.lowered = False
        self.canvas.bind("<B1-Motion>", self.move)
        self.canvas.bind("<ButtonRelease-1>", self.release)

    def hide(self):
        self.drag = self.target = None
        self.body.hide()
        super().hide()

    def reset(self):
        self.hide()
        self.scope = self.drawn = None
        self.requested = self.folded = False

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

    def fold(self):
        self.folded = not self.folded
        self.sync()

    def start(self, event):
        self.drag = (event.x_root, event.y_root, *self.position)

    def move(self, event):
        if self.drag:
            x, y, left, top = self.drag
            dx, dy = left+event.x_root-x-self.base[0], top+event.y_root-y-self.base[1]
            self.position = dock(self.client, self.area, self.size, (dx, dy), self.outside)
            self.place_pair()

    def release(self, _):
        if self.drag:
            self.drag = None
            self.app.team_offsets[self.key] = tuple(x-y for x, y in zip(self.position, self.base))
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
            client = GameLayout(x, y, w, h)
        else:
            found = foreground_team(phase == "draft", handle(self.win).value, self.target)
            if not found:
                self.hide()
                return
            self.target, client = found
            if phase == "draft":
                self.panel_order(True)
        if not self.drag:
            self.update_rows(client, phase)
        if time.monotonic() >= self.next_raise:
            self.ensure_topmost()
            self.body.ensure_topmost()
            self.next_raise = time.monotonic()+.4

    def update_rows(self, client, phase):
        app, s = self.app, self.app.state
        work = work_area((client.left+client.width//2, client.top+client.height//2))
        if work:
            area = work.left, work.top, work.right, work.bottom
        else:
            x, y, w, h = desktop(app.root)
            area = x, y, x+w, y+h
        players = s.players[:5]
        estimates = tuple(app.estimate_for(p) for p in players)
        rows = tuple((p.me, p.name or "匿名队友", app.hero_name(p.hero), e)
                     for p, e in zip(players, estimates))
        seat = app.bench.seat
        ids = seat.bench if seat and seat.match and seat.match in (s.draft_id, s.game_id, s.flow_game_id) else s.bench
        wishes = app.bench.config.wishlist
        bench = tuple((app.hero_name(k), k in wishes) for k in ids) if phase != "game" else ()
        key = (rows, bench, self.folded, area, client)
        if self.visible and self.drawn == key:
            return
        self.drawn = key
        self.client, self.area = client, area
        self.key = "game" if phase == "game" else "draft"
        self.outside = phase == "draft"
        # Cap DPI scaling on small clients and fit the entire expanded panel.
        limit = min(area[2]-area[0]-20, max(WIDTH, client.width//3))
        gap = area[2]-client.left-client.width-6
        if self.outside and gap >= WIDTH:
            limit = min(limit, gap)
        height = BODY + (19 if len(bench) > 5 else 0)
        limit = min(limit, (area[3]-area[1]-30)*WIDTH//(height+TITLE))
        bounds = (0, 0, limit+20, area[3]-area[1])
        self.paint(rows, estimates, bench, bounds, height)
        self.size = self.width, self.height + (0 if self.folded else self.body.height)
        self.base = dock(client, area, self.size, outside=self.outside)
        offset = app.team_offsets.get(self.key, (0, 0))
        self.position = dock(client, area, self.size, offset, self.outside)
        self.place_pair()

    def paint(self, rows, estimates, bench, bounds, height):
        score, tier, n = team_summary(estimates)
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
        b.begin(WIDTH, height, bounds)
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
        b.box(1, 155, WIDTH-1, height-1, BG_HEADER)
        b.box(1, 155, WIDTH-1, 156, BORDER_ACCENT)
        b.text(11, 167, "替补席" if self.key == "draft" else "选人战绩", 11, AK_CYAN, True)
        if bench:
            slots = sorted(bench, key=lambda pair: not pair[1])
            step = min(82, 320//min(5, len(slots)))
            for i, (name, hit) in enumerate(slots[:10]):
                b.text(55+i%5*step, 167+i//5*19, ("★" if hit else "")+name,
                       11, AK_YELLOW if hit else TEXT_PRIMARY, hit, step-3)
        else:
            b.text(62, 167, "—" if self.key == "draft" else "近期海斗估算", 11, TEXT_SECONDARY)
        b.text(WIDTH-10, height-12, "拖动移位  ·  Alt+T 显隐", 11, TEXT_SECONDARY, anchor="e")

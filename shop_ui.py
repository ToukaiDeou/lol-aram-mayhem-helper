"""Shop sidebar. Drag the title, click a style, hover any item for evidence."""
import time
from PIL import Image, ImageTk

from hud_ui import Hud
from playstyles import shopping_plan
from shop import Icons
from ui_theme import (AK_GREEN, BG_CARD, BG_DEEP, BG_HEADER, BORDER_ACCENT, BORDER_GOLD, CYAN, CYAN_BRIGHT,
                      GOLD_BRIGHT, TEXT_PRIMARY, TEXT_SECONDARY)


class ShopWindow(Hud):
    def __init__(self, app):
        super().__init__(app.root)
        self.win.attributes("-alpha", .95)
        self.app = app
        self.icons = Icons(app.settings_path.parent / "item_icons")
        self.photos = {}
        self.key = self.drag = None
        self.canvas.bind("<ButtonPress-1>", self.press)
        self.canvas.bind("<B1-Motion>", self.move)
        self.canvas.bind("<ButtonRelease-1>", self.release)

    def press(self, event):
        if event.y < self.px(33) and event.x < self.width-self.px(36):
            self.drag = event.x_root, event.y_root, *self.app.shop_offset

    def move(self, event):
        if self.drag:
            x, y, dx, dy = self.drag
            self.app.shop_offset = dx + event.x_root-x, dy + event.y_root-y
            self.position()

    def release(self, _):
        if self.drag:
            self.drag = None
            self.app.save_settings()

    def position(self):
        l, t, w, h = self.bounds
        dx, dy = self.app.shop_offset
        x = l+w-self.width-12
        y = t+(h-self.height)//2
        left = max(l, min(l+w-self.width, x+dx))
        top = max(t, min(t+h-self.height, y+dy))
        self.app.shop_offset = left-x, top-y
        self.place(left, top)

    def show(self, bounds):
        a = self.app
        key = (bounds, id(a.data), a.rows_key, a.mode)
        changed = self.icons.drain()
        retry = self.visible and any(time.monotonic() >= self.icons.retry.get(i, float("inf"))
                                     for i in self.plan.core + self.plan.start + self.plan.alternatives if i not in self.photos)
        if self.visible and key == self.key and not changed and not retry:
            return
        self.key, self.bounds = key, bounds
        self.plan = plan = shopping_plan(a.data, a.state.hero, a.styles, a.style_var.get(), a.state.items)
        self.photos.clear()
        rows = (len(a.styles)+1)//2
        self.footer = 53 + rows*29 + 3*76
        self.begin(264, self.footer+56, bounds)
        self.box(1, 1, 263, 33, BG_CARD)
        self.strip(264, GOLD_BRIGHT)
        self.text(12, 18, a.hero_name(a.state.hero), 16, TEXT_PRIMARY, True, 124)
        self.text(143, 18, "海斗出装" if a.mode == "live" else "演示出装", 12, CYAN_BRIGHT)
        self.box(231, 4, 259, 30, BG_CARD, tag="close")
        self.text(245, 16, "×", 19, TEXT_SECONDARY, anchor="center", tag="close")
        self.bind("close", a.toggle_shop)
        for n, style in enumerate(a.styles):
            x, y = 11 + n%2 * 124, 42 + n//2 * 29
            active = style.name == a.style_var.get()
            tag = f"style{n}"
            color = CYAN if active else BG_CARD
            edge = CYAN_BRIGHT if active else BORDER_ACCENT
            points = [x+7, y, x+116, y, x+116, y+16, x+109, y+23, x, y+23, x, y+7]
            self.canvas.create_polygon(*map(self.px, points), fill=color, outline=edge, tags=tag)
            self.text(x+58, y+11, style.name, 12, "#FFFFFF" if active else TEXT_SECONDARY,
                      active, 104, "center", tag)
            self.bind(tag, lambda name=style.name: a.set_style(name))
        for n, (label, keys) in enumerate((("核心出装", plan.core), ("出门 / 鞋子", plan.start),
                                           ("后续备选 / 针对", plan.alternatives))):
            y = 50 + rows*29 + n*76
            self.text(13, y+4, f"{n+1:02}", 11, CYAN_BRIGHT, True, mono=True)
            self.text(32, y+4, label, 12, TEXT_PRIMARY, True)
            if n == 0 and plan.next_item:
                self.text(249, y+4, "下一件 · "+a.item_name(plan.next_item), 11, GOLD_BRIGHT, width=158, anchor="e")
            for i, key in enumerate(keys):
                self.item(13+i*49, y+19, key)
        self.tooltip()
        self.position()

    def item(self, x, y, key):
        obj = self.app.data.items[key]
        tag = "item"+key
        owned = key in self.plan.owned
        target = key == self.plan.next_item
        color = AK_GREEN if owned else BORDER_GOLD if target else BORDER_ACCENT
        self.box(x, y, x+41, y+41, color, tag=tag)
        inset = 3 if target else 2
        self.box(x+inset, y+inset, x+41-inset, y+41-inset, BG_CARD, tag=tag)
        image = self.icons.request(key, obj.get("icon"))
        if image:
            size = self.px(41-2*inset)
            photo = self.photos[key] = ImageTk.PhotoImage(image.resize((size, size), Image.Resampling.LANCZOS), master=self.win)
            self.canvas.create_image(self.px(x+inset), self.px(y+inset), image=photo, anchor="nw", tags=tag)
        else:
            initials = obj["name"][-2:] if obj["name"].startswith("守护者") else obj["name"][:2]
            self.text(x+21, y+21, initials, 13, TEXT_PRIMARY, True, anchor="center", tag=tag)
        if owned or target:
            self.box(x+25, y+25, x+41, y+41, color, tag=tag)
            self.text(x+33, y+33, "✓" if owned else "★", 13, BG_DEEP, True, anchor="center", tag=tag)
        self.on(tag, "<Enter>", lambda _: self.tooltip(key))
        self.on(tag, "<Leave>", lambda _: self.tooltip())

    def tooltip(self, key=None):
        a = self.app
        self.canvas.delete("tip")
        self.box(1, self.footer, 262, self.footer+55, BG_HEADER, tag="tip")
        if key:
            obj = a.data.items[key]
            obs = a.data.tables["hero_item_recommendations.json"].get(a.state.hero, {}).get(key, {})
            title = f"{obj['name']}  ·  {obj.get('total', '—')} 金"
            desc = (f"英雄胜率 {obs['win_rate']:.1%}  ·  {obs['games']:,} 场"
                    if obs.get("games") and obs.get("win_rate") is not None else "该英雄暂无单件胜率样本")
        else:
            title = self.plan.inferred + "  ·  悬停查看装备数据"
            desc = "Alt+S 显隐    Alt+D 切换流派"
        self.text(13, self.footer+16, title, 12, CYAN_BRIGHT, True, 239, tag="tip")
        self.text(13, self.footer+37, desc, 12, TEXT_SECONDARY, width=239, tag="tip", mono=True)

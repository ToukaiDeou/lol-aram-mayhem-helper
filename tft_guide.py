"""Tk reference browser and movable TFT lineup card."""
import ctypes
from ctypes import wintypes
from hashlib import sha256
import re
import tkinter as tk
from tkinter import ttk
import webbrowser

from card_overlay import (HWND_TOPMOST, SWP_NOACTIVATE, SWP_NOSIZE, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW,
                          handle, set_passive, style, user32)
from game_profiles import PROFILE_NAMES, TFT_DOUBLE, TFT_STANDARD
from tft_data import (AUGMENT_FIELDS, AUGMENT_QUEUES, AUGMENT_TIERS, DIFFICULTIES, DIFFICULTY_RULE,
                      GRADES, GUIDE_URL, PACED, difficulty)
from ui_theme import (BG_CARD, BG_CARD_ALT, BG_DEEP, BG_HEADER, BG_SURFACE, BG_SELECTED, BORDER_ACCENT, BORDER_SUBTLE,
                      CYAN, CYAN_BRIGHT, FONT_FAMILY, GOLD_BRIGHT, FONT_MONO, TEXT_DIM, TEXT_PRIMARY,
                      TEXT_SECONDARY, make_card, style_titlebar, style_treeview_tags)

COST_COLORS = {1: "#c9d3db", 2: "#84daa7", 3: "#80c9fb", 4: "#ddb2fb",
               5: "#ffd478", 7: "#ff9f97"}
SORTS = ("作者标级", "样本数降序", "均名升序")
SAMPLE_FILTERS = ("全部样本", "仅有样本", "≥100 样本", "≥1,000 样本", "仅无样本")

TEAMWORK = {
    "低费赌": "先约定各自追的低费棋子，避免抢同一张牌。接近三星时再用传牌机会补最后一张。",
    "三费追三": "两人错开追三星的棋子。中期一起核对对子，优先为能立即成三星的一方留传牌机会。",
    "速8": "和搭档错开主 C，先稳住自家前排。速 8 大搜时互留能立即合二星的四费核心。",
    "九五": "一人先稳血，另一人积累经济冲 9。先传能立刻稳住场面的棋子，后期再补五费对子。",
}
TEAMWORK_CARD = {
    "低费赌": "错开追三目标，传最后一张补三星，先约好各自需要的散件。",
    "三费追三": "中期核对对子，优先传能立刻成三星的牌，装备优先补各自主 C。",
    "速8": "速 8 大搜时互留可合二星的四费核心，交换散件前先核对主 C 装备。",
    "九五": "先传能稳血的棋子，再补五费对子，成装优先给能扛住中期的一方。",
}

# A curated summary applies only while the author's original stage text is unchanged.
STAGE_SUMMARIES = {
    "14458": ("311bf2f39843", "迅击打工，优先让芸阿娜带羊刀", "不搜牌，8 级先凑 8 个羁绊",
              "大搜前解锁史密奇，上 9 补第 9 个羁绊并大搜"),
    "14459": ("39bf0b8e1118", "二阶段选秀前 D 4 下解锁萨勒芬妮", "二阶段野怪后搜到 32 金停，卡 50 金在 5／6 级追一／二费三星",
              "低费核心都三星后升人口补上限"),
    "14471": ("a007d28b7e12", "妮蔻多可开，2-3 前 D 4 下解锁萨勒芬妮", "三阶段慢 D 妮蔻、莉莉娅三星；升 6 追萨勒芬妮、酒桶",
              "三星后升人口解锁阿卡丽，再找两星阿卡丽"),
    "14488": ("39b2e0947b9b", "天才配离子或 KDA 打工", "速 7 解锁拉露恩，上 8 D 两星阿狸和两星前排",
              "存钱上 9 补豹女或蒙多"),
    "14489": ("e82855113a10", "羊刀纳尔或炸弹人搭主宰", "7 级解锁天使，4-2 升 8 D 两星约里克和天使",
              "升 9 挂心之钢解锁史密奇"),
    "14463": ("cfa8b315d94c", "爆佛耶戈且有装备再玩，2 舞者 3 五杀开局", "7 级 D 佛耶戈和阿木木双三星",
              "升 8 补盖伦，贝蕾亚可在 7 或 8 级追三星"),
    "14476": ("1befb7e5fa08", "蚂蚱或天才牌加大棒开局，前期稳血", "掉血多就 3-5 拉 7 搜稳，四阶段追出三星",
              "布隆和蚂蚱双三星后升人口找两星大龙"),
    "14462": ("e1ad13ae4ccf", "芸阿娜带金克丝装备，前期不搜", "7 级解锁金克丝，8 级开始 D 两星龙女和金克丝",
              "两星后上 9 解锁史密奇"),
    "14461": ("4bd725cad62f", "前期挂烈娜塔，物理打工棋子带烬的装备", "3 阶段解锁锤石，4-1 或 4-2 拉 8 解锁吸血鬼",
              "D 出两星锤石和烬后上 9，解锁史密奇"),
    "14455": ("8f9e6bfa1444", "恶魔法师打工，前期不搜牌", "7 级攒 85 金解锁派克，3-7 做装备任务解锁牛头，再拉 8 开搜",
              "两星牛头、阿萝拉和三费前排后升人口，找两星派克"),
    "14457": ("b469bc3b189e", "花式射手打工", "速 7 先 D 两星全队",
              "留在 7 级追三星，血量有压力时加快搜牌"),
    "14486": ("0b810237c69c", "天才配离子或 KDA 打工", "8 级 D 两星四费前后排",
              "存钱升 9，解锁史密奇前先把佛耶戈留在备战席"),
    "14452": ("b6f08fa95392", "羊刀纳尔打连胜，或经济符文开局", "7 级解锁派克、薇恩和扎克，8 级 D 两星扎克、薇恩和约里克",
              "前后排两星后升 9 找两星卡牌、派克"),
    "14492": ("cc9611b33d55", "装备多时进，优先给两星纳尔羊刀、奥拉夫肉装", "3-7 解锁核心，4-1 或 4-2 拉 8 大搜",
              "薇恩、男枪和带装四费坦全两星后停 D，存钱升 9"),
    "14451": ("023908d8f30a", "低费海之歌过渡，优先一个经济符文",
              "3-5 左右升 7 解锁扎克，攒 85 金开派克；4-1 左右升 8 D 中期阵容", ""),
    "14454": ("1d96d6c8b1a7", "EZ 带霞的装备过渡", "4-2 左右升 8，血量健康可直接上 9；有压力先解锁迦娜再 D",
              "两星霞和孙悟空后升人口，10 级追整体五费两星"),
    "14465": ("c7aad28b4f49", "羊刀纳尔配主宰、法师过渡", "7 级解锁天使，8 级搜两星天使、约里克并解锁铁男",
              "存钱上 9 找两星铁男"),
    "14472": ("a457e170beac", "开 3 真伤连败叠层，有星级再解锁亚索", "连败至 4-1，搜两星亚索、蕾欧娜和整体两星",
              "连胜收菜后存钱上 9，转 3–5 真伤九五"),
    "14466": ("428f9952c29e", "两星凯隐带装打工，挂 3 心之钢与防御羁绊", "8 级搜两星拉露恩、永恩和蕾欧娜",
              "开厄斐琉斯后升 9，找两星厄斐琉斯"),
    "14453": ("0d86d0258c19", "烈娜塔或狗头打工，优先烈娜塔装备", "6 级小 D 两星，再卡 50 金慢 D，争取 4-2 左右双三星",
              "上 7 挂 6 护卫，继续升人口挂编舞"),
    "14490": ("058bea45bfc5", "真伤连败或用合奏打工", "按合奏在 6 或 7 级 D，优先用合奏棋子做主坦",
              "前期一费主坦可换成两星蕾欧娜"),
    "14491": ("804185f0fd91", "合奏打工，过渡到 7 级", "7 级慢 D 巴德和阿木木三星",
              "武器若能三星做副 C，也可追一个三费三星副坦"),
    "14477": ("e8bc60536c92", "一般不开搜，优先存到 50 金", "3-2 拉 6 搜两星 EZ 和两个两星前排，卡 50 追 EZ 与至少一名三星前排",
              "核心三星后速拉 8 开 4 安可，升 9 可补五费前排"),
    "14467": ("78b4129dcbbb", "4 主宰或 3 五杀 2 主宰过渡，不升人口", "3-1 卡 4 级搜，留约 30 金，5 级慢 D 一费三星",
              "一费核心三星后升 6 继续 D 两星，宝石先三星就先带肉装"),
    "14468": ("4c9b587d4047", "3 离子配瑟提，开 2 主唱 1 心之钢", "3-1 卡 4 级大搜三星伊莉丝，随后补离子并停 D",
              "升到 8 级搜体系内四费两星，能开 7 离子优先开"),
    "14480": ("522e77a2f0f0", "瑟提搭 3 心之钢争取连胜", "4 级大 D 三星瑟提，其他棋子先两星",
              "有条件就升人口挂高费，留凯隐和卡特解锁锤石"),
    "14478": ("2ed05fa96551", "", "凯南来得多就在 4 级大 D，否则 5 级优先追三星",
              "凯南三星后尽快拉 6 开真伤，加伤害和层数"),
    "14474": ("c72064ac6de6", "安妮和提伯斯起手，挂护卫与离子", "速升 7，能开 7 离子就开，慢 D 安妮和提伯斯",
              "两者三星后升人口，补护卫和法师"),
    "14473": ("115e2fb30b87", "有装备再拿鳄鱼专属，海之歌过渡", "6 级先 D 两星前排，再追鳄鱼、艾希和俄洛伊三星",
              "鳄鱼三星后升 7 解锁扎克，8 级补质量，9 级挂猫咪"),
    "14469": ("6217a97b766b", "不开人口，用 KDA 打工，二阶段选秀前刷新 4 次", "3-1 卡 4 级抽牌留约 30 金，5 级继续慢 D",
              "两张一费三星后升 6 追萨勒芬妮、酒桶，补到 15 KDA"),
}


def stage_notes(guide):
    """Extract short passages from the author text, keeping upgrade and roll instructions."""
    final = f"约 {guide['level']} 级成型"
    summary = STAGE_SUMMARIES.get(guide["id"])
    signature = sha256((guide["early"]+"\n"+guide["rolling"]).encode()).hexdigest()[:12]
    if summary and summary[0] == signature:
        early, middle, late = summary[1:]
        return (("前期", early or "通用运营参考 · 用二星过渡，保留体系牌"),
                ("中期", middle),
                ("后期", f"{late} · {final}" if late else f"{final} · 通用运营参考：补羁绊与二星质量"))
    clauses = lambda text: [part.strip(" \t，。；") for part in
                            re.split(r"[，。；！\n]|(?<!\d)\d+\.\s+", text) if part.strip()]
    early = clauses(guide["early"])
    rolling = clauses(guide["rolling"])
    d_roll = re.compile(r"[Dd]|搜|抽|追[出到三一二]|刷新")
    upgrade = re.compile(r"(?:拉|升|上|到|冲|补)(?:至|再到|到)?[七八九十789]|(?:升|上|拉|冲)人口")

    def excerpt(parts, index):
        part = parts[index]
        if index and re.search(r"^(?:如果|若|血量|根据|二阶段|[234][-/][1-7])", parts[index-1]):
            part = parts[index-1]+"，"+part
        if index+1 < len(parts) and re.search(r"^(?:再|然后|之后|D|搜|追|二星|三星|存)", parts[index+1]):
            part += "，"+parts[index+1]
        return part

    mid_index = next((i for i, part in enumerate(rolling) if d_roll.search(part)), None)
    if mid_index is None:
        mid_index = next((i for i, part in enumerate(rolling) if upgrade.search(part)), None)
    late_index = next((i for i in reversed(range(len(rolling))) if upgrade.search(rolling[i]) and i != mid_index),
                      None)
    if mid_index is None:
        mid_index = next((i for i, part in enumerate(early) if re.search(r"中期|3-[1-7]|3阶段", part)), None)
        middle = excerpt(early, mid_index) if mid_index is not None else ""
    else:
        middle = excerpt(rolling, mid_index)
    late = excerpt(rolling, late_index) if late_index is not None else ""
    return (
        ("前期", excerpt(early, 0) if early else "通用运营参考 · 用二星过渡，保留体系牌"),
        ("中期", middle or "通用运营参考 · 看血量小搜稳场，再存钱升人口"),
        ("后期", f"{late} · {final}" if late else f"{final} · 通用运营参考：补羁绊与二星质量"),
    )


class MonitorInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT),
                ("work", wintypes.RECT), ("flags", wintypes.DWORD)]


def work_area(position):
    nearest_monitor = user32.MonitorFromPoint
    nearest_monitor.argtypes = [wintypes.POINT, wintypes.DWORD]
    nearest_monitor.restype = wintypes.HMONITOR
    monitor_info = user32.GetMonitorInfoW
    monitor_info.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MonitorInfo)]
    monitor = nearest_monitor(wintypes.POINT(*position), 2)
    info = MonitorInfo(ctypes.sizeof(MonitorInfo))
    if monitor and monitor_info(monitor, ctypes.byref(info)):
        return info.work
    return None


class PinnedGuide:
    def __init__(self, root, position, on_move):
        self.win = win = tk.Toplevel(root, takefocus=False)
        win.withdraw()
        win.overrideredirect(True)
        win.configure(bg=BORDER_ACCENT)
        win.attributes("-topmost", True, "-alpha", .96)
        self.position = position
        self.on_move = on_move
        self.locked = self.folded = self.visible = False
        self.drag_origin = None
        self.content_key = None
        tk.Frame(win, bg=CYAN_BRIGHT, width=3).pack(side="left", fill="y", padx=(1, 0), pady=1)
        shell = tk.Frame(win, bg=BG_HEADER, bd=0, highlightthickness=0)
        shell.pack(fill="both", expand=True, padx=(0, 1), pady=1)
        bar = tk.Frame(shell, bg=BG_CARD, padx=11, pady=7)
        bar.pack(fill="x")
        tk.Label(bar, text="TFT", bg=CYAN_BRIGHT, fg=BG_DEEP, font=(FONT_MONO, -13, "bold"),
                 padx=5, pady=1).pack(side="left", padx=(0, 6))
        self.title = tk.Label(bar, width=34, anchor="w", bg=BG_CARD, fg=TEXT_PRIMARY,
                              font=(FONT_FAMILY, 10, "bold"), cursor="fleur")
        self.title.pack(side="left", fill="x", expand=True)
        for widget in (bar, self.title):
            widget.bind("<ButtonPress-1>", self._start_drag)
            widget.bind("<B1-Motion>", self._drag)
            widget.bind("<ButtonRelease-1>", self._end_drag)
        self.fold_button = tk.Button(bar, text="▾", width=2, command=self.fold,
                                     bg=BG_CARD_ALT, fg=GOLD_BRIGHT, activebackground=CYAN,
                                     activeforeground="#FFFFFF", relief="flat", bd=0,
                                     font=(FONT_FAMILY, 9, "bold"), cursor="hand2")
        self.fold_button.pack(side="right", padx=(6, 0))
        self._divider = tk.Frame(shell, bg=BORDER_ACCENT, height=1, bd=0)
        self._divider.pack(fill="x")
        self.detail = tk.Frame(shell, bg=BG_HEADER, padx=11, pady=8)
        self.detail.pack(fill="x")
        win.update_idletasks()
        self.wrap = max(420, bar.winfo_reqwidth() - 16)
        user32.SetWindowLongW(handle(win), -20, style(win) | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)

    def _place(self):
        self.win.update_idletasks()
        area = work_area(self.position)
        if area:
            left, top = self.position
            width, height = self.win.winfo_reqwidth(), self.win.winfo_reqheight()
            self.position = (max(area.left, min(left, area.right-width)),
                             max(area.top, min(top, area.bottom-height)))
        user32.SetWindowPos(handle(self.win), HWND_TOPMOST, *self.position, 0, 0,
                            SWP_NOACTIVATE | SWP_NOSIZE)

    def _start_drag(self, event):
        if not self.locked:
            self.drag_origin = (event.x_root, event.y_root, *self.position)

    def _drag(self, event):
        if self.drag_origin:
            x, y, left, top = self.drag_origin
            self.position = left+event.x_root-x, top+event.y_root-y
            self._place()

    def _end_drag(self, _):
        if self.drag_origin:
            self.drag_origin = None
            self.on_move(self.position)

    def fold(self):
        self.folded = not self.folded
        self.fold_button.configure(text="▸" if self.folded else "▾")
        if self.folded:
            self._divider.pack_forget()
            self.detail.pack_forget()
        else:
            self._divider.pack(fill="x")
            self.detail.pack(fill="x")
        if self.visible:
            self._place()

    def show(self, title, detail, roster):
        self.title.configure(text=title)
        content_key = (detail, roster)
        changed = self.content_key != content_key
        if changed:
            self.content_key = content_key
            for widget in self.detail.winfo_children():
                widget.destroy()
            for heading, line in detail:
                if heading in {"主 C", "主坦"}:
                    fg, font = CYAN_BRIGHT, (FONT_FAMILY, 9, "bold")
                elif heading in {"优先散件", "双人"}:
                    fg, font = GOLD_BRIGHT, (FONT_FAMILY, 9, "bold" if heading == "双人" else "normal")
                else:
                    fg, font = TEXT_PRIMARY, (FONT_FAMILY, 9)
                pad_top = 4 if heading in {"前期", "双人"} else 1
                tk.Label(self.detail, text=f"{heading}  {line}", wraplength=self.wrap, justify="left",
                         anchor="w", bg=BG_HEADER, fg=fg, font=font).pack(fill="x", pady=(pad_top, 1))
            tk.Label(self.detail, text="成型棋子", anchor="w", bg=BG_HEADER, fg=CYAN_BRIGHT,
                     font=(FONT_FAMILY, 9, "bold")).pack(fill="x", pady=(6, 2))
            for cost, line in roster:
                tk.Label(self.detail, text=line, fg=COST_COLORS.get(cost, TEXT_PRIMARY),
                         bg=BG_HEADER, font=(FONT_FAMILY, 9), anchor="w",
                         wraplength=self.wrap, justify="left").pack(fill="x", pady=1)
        if not self.visible:
            self.win.deiconify()
            self._place()
            if self.locked:
                set_passive(self.win)
            self.visible = True
        elif changed:
            self._place()

    def hide(self):
        if self.visible:
            self.win.withdraw()
            self.visible = False

    def lock(self):
        self.locked = not self.locked
        if self.visible:
            set_passive(self.win, self.locked)
        return self.locked


class TFTGuide:
    def __init__(self, root, parent, snapshot, settings, on_pin, on_move):
        self.snapshot = snapshot
        self.active = False
        self.floating_enabled = True
        self.profile = TFT_STANDARD
        self.pinned = settings.get("pin")
        if not snapshot or self.pinned not in snapshot.guides:
            self.pinned = None
        self.on_pin = on_pin
        self.current = None
        position = settings.get("guide_position")
        if (not isinstance(position, list) or len(position) != 2
                or any(type(n) is not int or abs(n) > 30000 for n in position)):
            position = (max(24, root.winfo_screenwidth()-540), 128)
        self.float = PinnedGuide(root, tuple(position), on_move)
        self.query = tk.StringVar(master=parent)
        self.pace = tk.StringVar(master=parent, value="全部节奏")
        self.grade = tk.StringVar(master=parent, value="全部稿件标级")
        self.skill = tk.StringVar(master=parent, value="全部难度")
        self.sample_filter = tk.StringVar(master=parent, value=SAMPLE_FILTERS[0])
        self.sort = tk.StringVar(master=parent, value=SORTS[0])
        self.source = tk.StringVar(master=parent)
        filter_card_outer, filter_card = make_card(parent, pad=(10, 8))
        filter_card_outer.pack(fill="x", pady=(0, 6))
        form = ttk.Frame(filter_card, style="Card.TFrame")
        form.pack(fill="x")
        ttk.Label(form, text="筛选", style="CardMuted.TLabel").pack(side="left", padx=(0, 6))
        ttk.Entry(form, textvariable=self.query, width=18).pack(side="left", padx=(0, 6))
        ttk.Combobox(form, textvariable=self.pace, state="readonly",
                     values=("全部节奏", *PACED), width=11).pack(side="left", padx=(0, 5))
        ttk.Combobox(form, textvariable=self.grade, state="readonly",
                     values=("全部稿件标级", *GRADES), width=12).pack(side="left", padx=(0, 5))
        ttk.Combobox(form, textvariable=self.skill, state="readonly",
                     values=("全部难度", *DIFFICULTIES), width=9).pack(side="left")
        self.pin_button = ttk.Button(form, text="置顶所选", style="Gold.TButton", command=self.pin)
        self.pin_button.pack(side="right")
        bar = ttk.Frame(filter_card, style="Card.TFrame")
        bar.pack(fill="x", pady=(7, 0))
        ttk.Label(bar, text="样本", style="CardMuted.TLabel").pack(side="left", padx=(0, 6))
        ttk.Combobox(bar, textvariable=self.sample_filter, state="readonly",
                     values=SAMPLE_FILTERS, width=12).pack(side="left", padx=(0, 5))
        ttk.Combobox(bar, textvariable=self.sort, state="readonly", values=SORTS, width=11).pack(side="left")
        self.guide_link = ttk.Button(bar, text="腾讯云顶 ↗", style="Ghost.TButton",
                                     command=lambda: webbrowser.open(GUIDE_URL))
        self.guide_link.pack(side="right")
        ttk.Button(bar, text="数据来源", style="Ghost.TButton", command=self.open_sources).pack(side="right", padx=5)
        ttk.Button(bar, text="阵容统计", style="Ghost.TButton", command=self.open_stats).pack(side="right")
        ttk.Label(parent, textvariable=self.source, style="Muted.TLabel", wraplength=780
                  ).pack(anchor="w", pady=(0, 6))
        body = ttk.Panedwindow(parent, orient="horizontal")
        body.pack(fill="both", expand=True)
        listing_outer = tk.Frame(body, bg=BORDER_SUBTLE, bd=0, highlightthickness=0)
        listing = ttk.Frame(listing_outer, style="Card.TFrame")
        listing.pack(fill="both", expand=True, padx=1, pady=1)
        details_outer = tk.Frame(body, bg=BORDER_SUBTLE, bd=0, highlightthickness=0)
        details = ttk.Frame(details_outer, style="Card.TFrame")
        details.pack(fill="both", expand=True, padx=1, pady=1)
        body.add(listing_outer, weight=2)
        body.add(details_outer, weight=3)
        self.listing = ttk.Treeview(listing, style="Guides.Treeview", show=("tree", "headings"), selectmode="browse", height=10,
                                    columns=("skill", "count", "average"))
        style_treeview_tags(self.listing)
        self.listing.heading("#0", text="攻略阵容", anchor="w")
        self.listing.column("#0", width=156, minwidth=110)
        for column, title, width in (("skill", "难度*", 52), ("count", "样本", 62), ("average", "均名", 48)):
            self.listing.heading(column, text=title)
            self.listing.column(column, width=width, minwidth=width, stretch=False, anchor="center")
        scroll = ttk.Scrollbar(listing, orient="vertical", command=self.listing.yview)
        self.listing.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.listing.pack(side="left", fill="both", expand=True)
        self.listing.bind("<<TreeviewSelect>>", self._select)
        self.details = tk.Text(details, width=46, height=10, takefocus=True, wrap="word",
                               font=(FONT_FAMILY, 9), bg=BG_HEADER, fg=TEXT_PRIMARY,
                               bd=0, highlightthickness=0, padx=14, pady=10,
                               spacing1=3, spacing2=2, spacing3=6,
                               selectbackground=BG_SELECTED, selectforeground="#FFFFFF")
        scroll = ttk.Scrollbar(details, orient="vertical", command=self.details.yview)
        self.details.configure(yscrollcommand=scroll.set, state="disabled")
        scroll.pack(side="right", fill="y")
        self.details.pack(side="left", fill="both", expand=True)
        self.details.tag_configure("title", foreground=GOLD_BRIGHT, font=(FONT_FAMILY, 12, "bold"), spacing3=8)
        self.details.tag_configure("label", foreground=CYAN_BRIGHT, font=(FONT_FAMILY, 9, "bold"))
        for cost, color in COST_COLORS.items():
            self.details.tag_configure(f"cost_{cost}", foreground=color, font=(FONT_FAMILY, 9, "bold"))
        for var in (self.query, self.pace, self.grade, self.skill, self.sample_filter, self.sort):
            var.trace_add("write", lambda *_: self.filter())
        self.refresh_source()
        self.filter()

    def reload(self, snapshot):
        self.snapshot = snapshot
        if self.pinned not in snapshot.guides:
            self.pinned = None
        self.refresh_source()
        self.filter()
        self.update_float()

    def refresh_source(self):
        if not self.snapshot:
            self.source.set("云顶离线资料不可用 · 请检查 tft_cache 或更新数据")
            return
        meta = self.snapshot.meta
        guide_mode = (f"{PROFILE_NAMES[self.profile]} · 标准攻略参考" if self.profile != TFT_STANDARD
                      else "标准攻略")
        self.source.set(f"{meta['season']} / {meta['patch']} · 腾讯 {guide_mode} · 稿件标级 · 难度为推断")

    def set_profile(self, profile, active):
        changed = (profile, active) != (self.profile, self.active)
        self.profile, self.active = profile, active
        if changed:
            self.refresh_source()
            self.filter()
        self.update_float()

    def filter(self):
        self.listing.delete(*self.listing.get_children())
        if not self.snapshot:
            self.pin_button.configure(state="disabled")
            return
        grade = self.grade.get() if self.grade.get() in GRADES else ""
        pace = self.pace.get() if self.pace.get() in PACED else ""
        skill = self.skill.get() if self.skill.get() in DIFFICULTIES else ""
        _, matches = self.snapshot.lineup_matches(self.profile)
        rows = list(self.snapshot.filter_guides(self.query.get(), pace, grade, skill))
        sample_filter = self.sample_filter.get()
        if sample_filter == SAMPLE_FILTERS[-1]:
            rows = [row for row in rows if row["id"] not in matches]
        elif sample_filter in SAMPLE_FILTERS[1:4]:
            minimum = {SAMPLE_FILTERS[1]: 1, SAMPLE_FILTERS[2]: 100, SAMPLE_FILTERS[3]: 1000}[sample_filter]
            rows = [row for row in rows if matches.get(row["id"], {}).get("games", 0) >= minimum]
        if self.sort.get() == SORTS[1]:
            rows.sort(key=lambda row: -matches.get(row["id"], {}).get("games", 0))
        elif self.sort.get() == SORTS[2]:
            rows.sort(key=lambda row: matches.get(row["id"], {}).get("average", float("inf")))
        for idx, row in enumerate(rows):
            is_pinned = row["id"] == self.pinned
            star = "★ " if is_pinned else ""
            row_tag = "pinned" if is_pinned else ("even" if idx % 2 == 0 else "odd")
            self.listing.insert("", "end", iid=row["id"], tags=(row_tag,),
                                text=f"{star}{row['grade']}  {row['name'].split('】')[0].lstrip('【')}",
                                values=(difficulty(row), *self.sample_columns(matches.get(row["id"]))))
        children = self.listing.get_children()
        self.current = self.current if self.current in children else (children[0] if children else None)
        if self.current:
            self.listing.selection_set(self.current)
            self.listing.see(self.current)
        self.render()

    def _select(self, _):
        selected = self.listing.selection()
        self.current = selected[0] if selected else None
        self.render()

    def _write(self, label, content):
        if content:
            self.details.insert("end", label+"  ", "label")
            self.details.insert("end", content+"\n")

    @staticmethod
    def sample_columns(match):
        return (f"{match['games']:,}", f"{match['average']:.2f}") if match else ("—", "—")

    def _write_roster(self, label, roster, prefix=""):
        self.details.insert("end", label+"  ", "label")
        if prefix:
            self.details.insert("end", prefix+" · ")
        for index, key in enumerate(roster):
            if index:
                self.details.insert("end", " / ")
            self.details.insert("end", self.snapshot.unit(key), f"cost_{self.snapshot.units[key]['cost']}")
        self.details.insert("end", "\n")

    def render(self):
        self.pin_button.configure(text="取消置顶" if self.current and self.current == self.pinned else "置顶所选",
                                  state="normal" if self.current else "disabled")
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        if self.snapshot and self.current:
            s = self.snapshot
            g = s.guides[self.current]
            self.details.insert("end", f"{g['grade']}  {g['name']}\n", "title")
            self._write("作者", f"{g['author']} · 发布 {g['release']} · 攻略稿 {g['edition']} / 模拟器 {g['simulator_edition']}")
            self._write("节奏", f"{g['pace']}（按核心费用与运营建议归类） · 成型约 {g['level']} 级")
            self._write("难度（推断）", f"{difficulty(g)} · {DIFFICULTY_RULE.split('：', 1)[1]}")
            self._write("核心", f"主 C {s.unit(g['carry'])}  ·  主坦 {s.unit(g['tank'])}")
            self._write("成型羁绊", " / ".join(f"{n}{name}" for _, name, n in g["traits"]))
            self._write_roster("成型棋子", g["roster"])
            self._write("主 C 三件", s.items(g["carry_items"]))
            self._write("主 C 替代"+("（装备属性建议）" if g.get("derived_alternatives") else ""),
                        s.items(g["alternatives"]))
            self._write("主坦装备", s.items(g["tank_items"]))
            self._write("散件优先", s.items(g["parts"]))
            for label, board in zip(("前期阵容", "中期阵容"), g["boards"]):
                if board["units"]:
                    self._write_roster(label, board["units"], f"{board['round']} · {board['level']} 级")
            self._write("前期过渡", g["early"])
            self._write("升人口 / D 牌", g["rolling"])
            self._write("装备运营", g["equipment_notes"])
            self._write("解锁", g["unlock_notes"])
            self._write("站位", g["position_notes"])
            for label, key in (("推荐符文", "recommended"), ("替补符文", "backup")):
                self._write(label, " / ".join(f"{s.augments[aid]['name']}〔{AUGMENT_TIERS[s.augments[aid]['tier']]}〕"
                                             for aid in g[key]))
            self._write("符文条件", g["augment_notes"])
            if self.profile == TFT_DOUBLE:
                self._write("双人运营", self.teamwork(g))
            sample, matches = s.lineup_matches(self.profile)
            match = matches.get(g["id"])
            label = "双人样本" if self.profile == TFT_DOUBLE else "标准样本"
            if match:
                self._write(label, f"{sample['source']} · 完整棋子名单匹配 · {match['level']} 级 · "
                            f"{match['games']:,} 次 · 个人均名 {match['average']:.2f} / 8")
                if match.get("items"):
                    self._write("双人分组常用出装", f"{s.items(match['items'])} · {match['item_games']:,} 条样本")
            else:
                self._write(label, "完整棋子名单暂无可核验样本")
        self.details.configure(state="disabled")

    @staticmethod
    def teamwork(guide):
        return (TEAMWORK[guide["pace"]] +
                " 成装规划分开，按当局团队协作装置规则交易等值物品。每次交易前先确认双方要保留的散件。")

    def pin(self):
        if self.current:
            self.pinned = None if self.pinned == self.current else self.current
            self.floating_enabled = True
            self.on_pin()
            self.filter()
            self.update_float()

    def toggle(self):
        self.floating_enabled = not self.floating_enabled
        self.update_float()

    def update_float(self):
        if not (self.snapshot and self.active and self.pinned and self.floating_enabled):
            self.float.hide()
            return
        s = self.snapshot
        guide = s.guides[self.pinned]
        name = guide["name"].split("】", 1)[0].lstrip("【")
        detail = [
            ("主 C", f"{s.unit(guide['carry'])} · {s.items(guide['carry_items'])}"),
            ("主坦", f"{s.unit(guide['tank'])} · {s.items(guide['tank_items'])}"),
            ("优先散件", s.items(guide["parts"])),
            *stage_notes(guide),
        ]
        if self.profile == TFT_DOUBLE:
            detail.append(("双人", TEAMWORK_CARD[guide["pace"]]))
        by_cost = {}
        for key in guide["roster"]:
            unit = s.units[key]
            by_cost.setdefault(unit["cost"], []).append(unit["name"])
        roster = [(cost, (f"{cost} 费  " if cost else "")+" / ".join(names))
                  for cost, names in sorted(by_cost.items())]
        self.float.show(f"★ {name} · {guide['pace']}"+(" · 已锁定" if self.float.locked else ""),
                        detail, roster)

    def settings(self):
        return {"pin": self.pinned, "guide_position": list(self.float.position)}

    def open_sources(self):
        win = tk.Toplevel(self.details)
        win.title("云顶 · 数据来源")
        win.geometry("720x500")
        win.configure(bg=BG_DEEP)
        style_titlebar(win)
        content = tk.Text(win, wrap="word", font=(FONT_FAMILY, 9),
                          bg=BG_HEADER, fg=TEXT_PRIMARY, bd=0, highlightthickness=0,
                          padx=16, pady=12, spacing1=2, spacing2=3)
        scroll = ttk.Scrollbar(win, orient="vertical", command=content.yview)
        content.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        content.pack(side="left", fill="both", expand=True)
        content.insert("end", self.source.get()+"\n"+DIFFICULTY_RULE+"\n\n")
        if self.snapshot:
            s = self.snapshot
            content.insert("end", "腾讯符文战绩\n选择率缺少候选曝光数。登场率采用腾讯公布的选用率。\n"
                           "登顶率和前四率使用可校验的场次分母。\n")
            for mode, queue in AUGMENT_QUEUES.items():
                scope = f"{'双人' if mode == 'double' else '标准'} {queue}"
                status = s.meta.get("augment_status", {}).get(mode, {})
                sample = s.stats.get("augments", {}).get(mode)
                window = f" · {status['version']} / {status['end']}" if status.get("version") else ""
                reason = status.get("reason", "")
                content.insert("end", f"\n{scope}{window}\n")
                if sample:
                    content.insert("end", f"{len(sample['rows'])} 个符文 · {sample['version']} / "
                                   f"{sample['start']} 至 {sample['end']}"
                                   f"{' · 缓存保留 · '+reason if status.get('cached') else ''}\n")
                    missing = "、".join(f"{label} {sum(key not in row for row in sample['rows'].values())}"
                                       for key, label in AUGMENT_FIELDS.items())
                    content.insert("end", f"各字段缺项数（有记录的符文） · {missing}\n")
                else:
                    content.insert("end", f"{reason or '本地快照暂无符文战绩'}\n"
                                   f"留空字段 · {'、'.join(AUGMENT_FIELDS.values())}\n")
            content.insert("end", "\n双人按单个符文回退到标准战绩或评级。"
                           "同名异 ID 无法由卡名区分时保留空值。\n")
            tiers = s.stats.get("tiers", {}).get("standard")
            if tiers:
                content.insert("end", f"MetaTFT 标准作者评级 · {tiers['source']} · {tiers['updated'][:10]} · "
                               f"{len(tiers['rows'])} 个符文。评级最高只按同屏作者等级比较。"
                               "星标表示置顶攻略预列的推荐符文。\n")
            content.insert("end", "\nMetaTFT 阵容样本\n")
            for profile in (TFT_STANDARD, TFT_DOUBLE):
                sample, matches = s.lineup_matches(profile)
                name = PROFILE_NAMES[profile]
                content.insert("end", f"{name} · {len(matches)} / {len(s.guides)} 篇完整棋子名单匹配"
                               f"{' · '+sample['version']+' · '+sample['updated'][:10]+' UTC' if matches else ''}\n")
            content.insert("end", "个人名次 1–8。站点未公开采样起日。腾讯独立阵容统计保留发布方分组。\n")
        content.configure(state="disabled")

    def open_stats(self):
        win = tk.Toplevel(self.details)
        win.title("云顶 · 阵容战绩样本")
        win.geometry("800x480")
        win.configure(bg=BG_SURFACE)
        style_titlebar(win)
        sample, fallback = self.snapshot.sample("lineups", self.profile) if self.snapshot else (None, "")
        if not sample:
            ttk.Label(win, text="当前无可核验的阵容战绩样本。").pack(padx=14, pady=14, anchor="w")
            return
        window = (f"{sample['start']} 至 {sample['end']}" if "start" in sample else
                  f"更新 {sample['updated'][:10]} UTC")
        scope = sample.get("scope", "场次与上场率取自数据源。计数口径无法确认的名次百分比留空。")
        line = (f"{sample['source']} · 队列 {sample['queue']} · {sample['version']} · {window}"
                f"{' · '+fallback if fallback else ''}\n{scope}")
        ttk.Label(win, text=line, justify="left", style="Muted.TLabel").pack(padx=12, pady=10, anchor="w")
        wrap = ttk.Frame(win, padding=(12, 0, 12, 12))
        wrap.pack(fill="both", expand=True)
        cols = {"阵容特征": 228, "主 C": 115, "来源评级": 68, "场次": 72,
                "上场率": 66, "均名": 56, "登顶": 58, "前四": 58}
        tree = ttk.Treeview(wrap, columns=tuple(cols), show="headings")
        style_treeview_tags(tree)
        for col, width in cols.items():
            tree.column(col, width=width, minwidth=35, anchor="w" if col in ("阵容特征", "主 C") else "center")
            tree.heading(col, text=col)
        scroll = ttk.Scrollbar(wrap, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)
        for idx, row in enumerate(sample["rows"]):
            traits = " / ".join(f"{n}{name}" for name, n in row["traits"]) or row["pace"]
            fmt = lambda k, pattern: pattern.format(row[k]) if row[k] is not None else "—"
            tree.insert("", "end", tags=("even" if idx % 2 == 0 else "odd",),
                        values=(traits, self.snapshot.unit(row["carry"]), row["tier"],
                        f"{row['games']:,}", fmt("play_rate", "{:.1%}"), fmt("average", "{:.2f}"),
                        fmt("first", "{:.1%}"), fmt("top4", "{:.1%}")))

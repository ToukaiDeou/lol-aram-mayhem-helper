"""Wishlist editor and the compact draft strip."""
from dataclasses import replace
import tkinter as tk
from tkinter import messagebox, ttk

from bench_sniper import DELAYS, search_heroes
from game_profiles import TFT_PROFILES
from ui_theme import (BG_CARD, BG_DEEP, BG_INPUT, BG_SELECTED, BORDER_ACCENT, CYAN_BRIGHT, FONT_FAMILY,
                      GOLD_BRIGHT, TEXT_PRIMARY, make_card, style_titlebar)

MODES = ("关闭", "仅高亮 + 提示音", "自动换取")
PRESETS = tuple(f"{name}   {lo}–{hi} ms" for name, (lo, hi) in
                zip(("极速防抖", "推荐拟人", "稳健模式"), DELAYS.values()))
RISK = ("零游戏内存读取、零注入、零键鼠宏。自动换取会写入本机 LCU 替补席接口，"
        "拟人延迟和单次限流仅用于防止误触与重复请求，无法保证符合官方规则或避免处罚。"
        "官方策略可能调整。选择「仅高亮 + 提示音」可保持 LCU 零写入。")


class BenchPanel:
    def __init__(self, app, config):
        self.app = app
        self.config = config
        self.editor = self.seat = None
        self.status = tk.StringVar()
        outer, card = make_card(app.team, pad=(12, 7), border=BORDER_ACCENT)
        outer.pack(fill="x", pady=(8, 0))
        row = ttk.Frame(card, style="Card.TFrame")
        row.pack(fill="x")
        ttk.Label(row, text="海斗抢英雄", style="CardTitle.TLabel").pack(side="left", padx=(0, 12))
        self.mode = ttk.Combobox(row, width=16, state="readonly", values=MODES)
        self.mode.bind("<<ComboboxSelected>>", self.choose)
        self.mode.pack(side="left")
        self.manage = ttk.Button(row, style="Accent.TButton", command=self.open)
        self.manage.pack(side="right")
        self.pause = ttk.Button(row, text="本局暂停", style="Ghost.TButton", command=self.stop)
        self.pause.pack(side="right", padx=7)
        ttk.Label(row, textvariable=self.status, style="Cyan.TLabel").pack(side="left", padx=12)
        self.strip = tk.Frame(card, bg=BG_CARD)
        self.strip.pack(fill="x", pady=(5, 3))
        for column in range(1, 6):
            self.strip.grid_columnconfigure(column, weight=1, uniform="champion")
        self.names = []
        self.display = None
        ttk.Label(card, text="战绩估算基于近期海斗 · 分段采用资料库阈值     |     仅提醒零写入 · 自动换取有账号风险",
                  style="CardMuted.TLabel").pack(anchor="w")
        self.sync()

    def sync(self):
        app = self.app
        cfg = self.config
        self.mode.current(0 if not cfg.enabled else 2 if cfg.mode == "auto" else 1)
        if app.mode != "live" or app.selection in TFT_PROFILES:
            cfg = replace(cfg, enabled=False)
        app.runtime.bench.configure(cfg, app.allow.get())
        self.manage.config(text=f"愿望单  {len(cfg.wishlist)}")
        self.seat = None
        self.status.set("待命中" if cfg.enabled else "未开启" if not self.config.enabled else "当前模式已停用")
        self.render(app.state.bench)

    def save(self, config):
        self.config = config
        self.sync()
        self.app.save_settings()

    def choose(self, _=None):
        index = self.mode.current()
        if index == 2 and self.config.enabled and self.config.mode == "auto":
            return
        if index == 2 and not messagebox.askokcancel("启用自动换取", RISK, parent=self.app.root, icon="warning"):
            self.mode.current(int(self.config.enabled))
            return
        self.save(replace(self.config, enabled=index != 0, mode="auto" if index == 2 else "notify"))

    def stop(self):
        if self.seat:
            self.app.runtime.bench.pause(self.seat.match)
            self.status.set("本局暂停")
            self.pause.state(["disabled"])

    def update(self, status, seat, connected):
        if not self.app.runtime.bench.settings[0].enabled:
            return
        self.seat = seat
        route = ("事件" if connected else "轮询") if seat and len(status) <= 13 else ""
        self.status.set(f"{status}   ·   {route}" if route else status)
        self.render(seat.bench if seat else self.app.state.bench)

    def render(self, ids):
        active = bool(self.seat and self.seat.match and "暂停" not in self.status.get())
        self.pause.state(["!disabled" if active else "disabled"])
        names = [(self.app.hero_name(k), k in self.config.wishlist) for k in ids]
        if self.display == names:
            return
        self.display = names
        for label in self.names:
            label.destroy()
        self.names.clear()
        for i, (name, hit) in enumerate([("替补席", False), *(names or [("—", False)])]):
            label = tk.Label(self.strip, text=("★ " if hit else "") + name, bd=0, padx=4, pady=2,
                             bg=GOLD_BRIGHT if hit else BG_CARD if not i else BG_INPUT,
                             fg=BG_DEEP if hit else CYAN_BRIGHT if i == 0 else TEXT_PRIMARY,
                             font=(FONT_FAMILY, -14, "bold" if hit or not i else "normal"))
            label.grid(row=max(i-1, 0)//5, column=(i-1)%5+1 if i else 0, sticky="ew", padx=(0, 8), pady=1)
            self.names.append(label)

    def open(self):
        if self.editor and self.editor.winfo_exists():
            self.editor.lift()
            return
        win = self.editor = tk.Toplevel(self.app.root)
        win.title("海斗抢英雄 · 愿望单")
        win.transient(self.app.root)
        win.resizable(False, False)
        style_titlebar(win)
        outer, card = make_card(win, pad=(16, 14), border=BORDER_ACCENT, accent=GOLD_BRIGHT)
        outer.pack(fill="both", expand=True)
        ttk.Label(card, text="愿望单   ·   上方优先，修改即时保存", style="CardTitle.TLabel").pack(anchor="w")
        top = ttk.Frame(card, style="Card.TFrame")
        top.pack(fill="x", pady=9)
        query = tk.StringVar()
        self.search = ttk.Entry(top, textvariable=query)
        self.search.pack(side="left", fill="x", expand=True)
        self.search.focus_set()
        body = ttk.Frame(card, style="Card.TFrame")
        body.pack(fill="x")
        for attr, title in (("results", "搜索结果   ·   双击添加"), ("order", "我的愿望单   ·   优先级")):
            pane = ttk.Frame(body, style="Card.TFrame")
            pane.pack(side="left", fill="both", expand=True, padx=(0, 6))
            ttk.Label(pane, text=title, style="CardMuted.TLabel").pack(anchor="w", pady=(0, 5))
            box = tk.Listbox(pane, height=10, width=27, font=(FONT_FAMILY, 10), activestyle="none",
                             bg=BG_INPUT, fg=TEXT_PRIMARY, selectbackground=BG_SELECTED, selectforeground=TEXT_PRIMARY,
                             exportselection=False, borderwidth=0, highlightthickness=0)
            scroll = ttk.Scrollbar(pane, command=box.yview)
            scroll.pack(side="right", fill="y")
            box.configure(yscrollcommand=scroll.set)
            box.pack(fill="both", expand=True)
            setattr(self, attr, box)

        def populate(*_):
            self.matches = search_heroes(self.app.data.heroes, query.get())
            self.results.delete(0, "end")
            for key in self.matches:
                self.results.insert("end", self.app.hero_labels[key])
            if self.matches:
                self.results.selection_set(0)

        def refresh(index=0):
            self.order.delete(0, "end")
            for i, key in enumerate(self.config.wishlist, 1):
                self.order.insert("end", f" {i:02}   {self.app.hero_name(key)}")
            if self.order.size():
                index = min(index, self.order.size()-1)
                self.order.selection_set(index)
                self.order.see(index)

        def change(action):
            adding = action == "add"
            selected = (self.results if adding else self.order).curselection()
            if not selected:
                return
            index = selected[0]
            key = (self.matches if adding else self.config.wishlist)[index]
            if action == "clear" and not messagebox.askyesno("愿望单", "清空所有英雄？", parent=win):
                return
            self.save(self.config.edit(action, key))
            refresh(self.config.wishlist.index(key) if key in self.config.wishlist else index)

        query.trace_add("write", populate)
        self.results.bind("<Double-1>", lambda _: change("add"))
        self.search.bind("<Return>", lambda _: change("add"))
        ttk.Button(top, text="添加英雄", style="Accent.TButton",
                   command=lambda: change("add")).pack(side="right", padx=(8, 0))
        ttk.Label(card, text="输入英雄名、称号、简称或 ID，例如 女警、卡莎、EZ、亚索", style="CardMuted.TLabel").pack(
            anchor="w", pady=(5, 10))
        actions = ttk.Frame(body, style="Card.TFrame")
        actions.pack(side="right", pady=(19, 0))
        for key, label in (("up", "上移"), ("down", "下移"), ("remove", "删除"), ("clear", "清空")):
            ttk.Button(actions, text=label, style="Ghost.TButton", width=6,
                       command=lambda k=key: change(k)).pack(pady=3)
        options = ttk.Frame(card, style="Card.TFrame")
        options.pack(fill="x", pady=(6, 9))
        ttk.Label(options, text="自动换取延迟", style="Card.TLabel").pack(side="left")
        preset = ttk.Combobox(options, width=24, values=PRESETS, state="readonly")
        preset.current(list(DELAYS).index(self.config.delay))
        preset.pack(side="left", padx=8)
        preset.bind("<<ComboboxSelected>>", lambda _: self.save(
            replace(self.config, delay=list(DELAYS)[preset.current()])))
        pause = tk.BooleanVar(value=self.config.pause_on_win)
        ttk.Checkbutton(options, text="抢到目标后本局自动暂停", variable=pause,
                        command=lambda: self.save(replace(self.config, pause_on_win=pause.get()))).pack(side="right")
        ttk.Label(card, text=RISK, style="CardMuted.TLabel", wraplength=540, justify="left").pack(anchor="w")
        ttk.Button(card, text="完成", style="Accent.TButton", command=win.destroy).pack(anchor="e", pady=(8, 0))
        win.bind("<Escape>", lambda _: win.destroy())
        populate()
        refresh()

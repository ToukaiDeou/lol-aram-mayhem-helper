"""ARAM: Mayhem Helper • local desktop application."""
import ctypes
from ctypes import wintypes
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import queue
import shutil
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
import webbrowser

from augment_scanner import GameLayout, enable_dpi, foreground_layout
from bench_sniper import BenchConfig
from bench_ui import BenchPanel
from card_overlay import CardOverlay, handle, set_passive, user32
from data_engine import DataStore, atomic_write, resource_path
from data_updates import UpdateSchedule, refresh_sources
from demo_scene import DEMO_IDS, scene
from game_profiles import (ACTIVE_PHASES, AUTO, MAYHEM, PROFILE_NAMES, TFT_DOUBLE, TFT_PROFILES, TFT_STANDARD,
                           USER_PROFILES, recognition_profile)
from lcu_client import Player, State
from mmr_estimator import BADGES, Estimate, team_summary
from recommender import STYLE_ITEMS, rank_cards, recommend, short_reason
from runtime import Runtime, SHOP_ACTIVE
from hud_ui import desktop
from playstyles import AUTO_STYLE, playstyles
import portable_update
from post_game_ui import ScoreWindow, demo_report
from shop import FOCUS_GRACE, MODES
from shop_ui import ShopWindow
from team_hud import TeamHud, preferences as team_preferences
from tft_data import TFTStore
from tft_guide import TFTGuide
from tft_scanner import TFTCalibration, TFTLayout, demo_frame
from ui_theme import (AK_YELLOW, BG_BUTTON, BG_CARD, BG_DEEP, BG_HEADER, BG_INPUT, BG_SURFACE,
                      BORDER_ACCENT, BORDER_GOLD, BORDER_SUBTLE, CYAN, CYAN_BRIGHT, FONT_FAMILY, FONT_MONO,
                      GOLD_BRIGHT, GOLD_DIM, GRADE_COLORS, TEXT_PRIMARY, TEXT_SECONDARY,
                      WARN_BG, WARN_BORDER, WARN_FG, configure_theme, make_card, style_titlebar,
                      style_treeview_tags)
from windows_access import LOW_INTEGRITY_FIX, LOW_INTEGRITY_NOTICE, is_low_integrity, local_low_folder

NAVY = BG_SURFACE
GOLD = GOLD_BRIGHT
MUTED = TEXT_SECONDARY
ICON_ICO = resource_path("assets", "app_icon.ico")
ICON_PNG = resource_path("assets", "app_icon.png")
SETTINGS = Path(os.environ.get("LOCALAPPDATA", Path.home()))/"ARAMMayhemHelper"/"settings.json"


def apply_window_icon(root):
    try:
        if ICON_ICO.is_file():
            root.iconbitmap(default=str(ICON_ICO))
    except tk.TclError:
        pass
    try:
        if ICON_PNG.is_file():
            img = tk.PhotoImage(file=str(ICON_PNG), master=root)
            root._app_icon_photo = img
            root.iconphoto(True, img)
    except tk.TclError:
        pass


def load_settings(*paths):
    for path in paths or (SETTINGS,):
        try:
            cfg = json.loads(path.read_bytes())
            return max(-180, min(180, int(cfg["offset"]))), cfg["allow450"] is True
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return 0, False


def load_tft_settings(*paths):
    for path in paths:
        try:
            cfg = json.loads(path.read_bytes())
            if isinstance(cfg.get("tft"), dict):
                return cfg["tft"]
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    return {}


def update_preferences(*paths):
    for path in paths:
        try:
            cfg = json.loads(path.read_bytes())
            return cfg.get("auto_update") is not False, str(cfg.get("last_check") or "")
        except (OSError, ValueError, AttributeError):
            continue
    return True, ""


def hud_preferences(*paths):
    for path in paths:
        try:
            cfg = json.loads(path.read_bytes())["hud"]
            mode = cfg.get("mode")
            pos = cfg.get("offset")
            if not isinstance(pos, list) or len(pos) != 2 or not all(type(x) is int for x in pos):
                pos = [0, 0]
            return (mode if mode in MODES else MODES[0], tuple(pos),
                    cfg.get("auto_report") is not False, cfg.get("timed") is True)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return MODES[0], (0, 0), True, False


class HotkeyListener:
    """Own the Win32 message queue on a worker. Only Tk's thread invokes UI actions."""
    def __init__(self, events, keys):
        self.registered = set()
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self.listen, args=(events, keys), daemon=True)
        self.thread.start()
        self.ready.wait()

    def listen(self, events, keys):
        self.thread_id = ctypes.windll.kernel32.GetCurrentThreadId()
        msg = wintypes.MSG()
        try:
            user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
            for vk in keys:
                if user32.RegisterHotKey(None, vk, 0x4001 if vk in (0x53, 0x44, 0x54) else 0x4000, vk):
                    self.registered.add(vk)
            self.ready.set()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == 0x312:
                    events.put(("hotkey", msg.wParam))
        finally:
            self.ready.set()
            for vk in self.registered:
                user32.UnregisterHotKey(None, vk)

    def close(self):
        user32.PostThreadMessageW(self.thread_id, 0x12, 0, 0)
        self.thread.join()


class App:
    def __init__(self, root, data=None, monitor=True, hotkeys=True):
        self.root = root
        self.data = data or DataStore().cached()
        try:
            self.tft_data = TFTStore().cached()
        except (OSError, ValueError, KeyError, TypeError):
            self.tft_data = None
        self.runtime = Runtime(self.data, self.tft_data)
        self.low_integrity = is_low_integrity(self.runtime.integrity)
        self.settings_path = (local_low_folder() / "ARAMMayhemHelper" / "settings.json"
                              if self.low_integrity else SETTINGS)
        self.overlay = CardOverlay(root)
        self.actual = self.state = State()
        self.histories = {}
        self.mode = "live"
        self.ids = ()
        self.layout = None
        self.targets = []
        self.rows = []
        self.rows_key = None
        self.draft_key = None
        self.hotkeys = {}
        self.guide_hotkeys = {}
        self.listener = None
        self.locked = self.compact = self.hidden = False
        self.last_team = (None, "all", 0)
        self.game_rect = None
        self.last_band = "all"
        self.last_match = None
        self.live_panel_opened = False
        self.next_stack_check = 0.
        self.manual_hero = ""
        self.hero_display_key = None
        self.button_deadline = 0.
        self.compact_feedback = ("", 0.)
        offset, allow = load_settings(*dict.fromkeys((self.settings_path, SETTINGS)))
        tft_settings = load_tft_settings(*dict.fromkeys((self.settings_path, SETTINGS)))
        auto, checked = update_preferences(self.settings_path, SETTINGS)
        self.updates = UpdateSchedule(self.runtime.events)
        self.auto_update = tk.BooleanVar(value=auto)
        self.last_check = tk.StringVar(value=checked)
        self.sync_status = tk.StringVar(value="等待启动检查" if auto else "自动更新已关闭")
        self.app_status = tk.StringVar(value=f"助手 {portable_update.VERSION}")
        self.app_release = self.app_stage = None
        self.local_version = tk.StringVar(value="检测中" if monitor else "未检测")
        self.mayhem_version = tk.StringVar()
        self.guide_version = tk.StringVar()
        self.automatic_checks = monitor
        selection = tft_settings.get("profile")
        self.selection = selection if selection in USER_PROFILES else AUTO
        self.runtime.selection = self.selection
        self.tft_calibration = TFTCalibration.from_settings(tft_settings.get("calibration"))
        self.calibration_window = None
        self.profile_choice = tk.StringVar(value=PROFILE_NAMES[self.selection])
        self.offset = tk.IntVar(value=offset)
        self.allow = tk.BooleanVar(value=allow)
        self.runtime.all_aram = allow
        self.quad = tk.BooleanVar()
        self.status = tk.StringVar(value="等待客户端")
        self.notice = tk.StringVar(value="F6 识别  ·  F7 主面板  ·  F8 紧凑  ·  F10 穿透")
        self.scan_status = tk.StringVar(value="等待读取对局状态")
        self.team_text = tk.StringVar()
        self.build_text = tk.StringVar()
        mode, self.shop_offset, report, timed = hud_preferences(self.settings_path, SETTINGS)
        self.shop_mode = tk.StringVar(value=mode)
        self.auto_report = tk.BooleanVar(value=report)
        self.timed_report = tk.BooleanVar(value=timed)
        self.style_var = tk.StringVar(value=AUTO_STYLE)
        self.style_scope = self.shop_override = self.last_report = None
        self.next_shop_check = self.shop_focus_until = 0
        auto_team, self.team_offsets = team_preferences(self.settings_path, SETTINGS)
        self.auto_team = tk.BooleanVar(value=auto_team)
        self.team_hud = TeamHud(self)
        self.shop = ShopWindow(self)
        self.score_window = ScoreWindow(self.root)
        self.hud_hotkeys = {}
        self.setup_ui(tft_settings)
        self.show_versions()
        if hotkeys:
            actions = {0x75: self.force, 0x76: self.toggle_main,
                       0x77: self.toggle_compact, 0x79: self.toggle_lock}
            guide_actions = {0x78: self.toggle_guide, 0x7A: self.toggle_guide_lock}
            hud_actions = {0x53: self.toggle_shop, 0x44: self.cycle_style, 0x54: self.team_hud.toggle}
            self.listener = HotkeyListener(self.runtime.events, actions.keys() | guide_actions.keys() | hud_actions.keys())
            self.hud_hotkeys = {vk: fn for vk, fn in hud_actions.items() if vk in self.listener.registered}
            self.hotkeys = {vk: action for vk, action in actions.items() if vk in self.listener.registered}
            self.guide_hotkeys = {vk: action for vk, action in guide_actions.items() if vk in self.listener.registered}
            if len(self.listener.registered) < len(actions) + len(guide_actions) + len(hud_actions):
                self.notice.set("部分全局热键已被占用，可使用面板按钮")
        self.refresh()
        self.sync_scan()
        if self.selection != AUTO:
            self.select_profile_tab()
        if monitor:
            self.runtime.start()
            if auto and getattr(sys, "frozen", False):
                self.check_program()
        self.timer = root.after(40, self.tick)
        root.protocol("WM_DELETE_WINDOW", self.close)

    def _sync_mode_buttons(self, *_):
        current = self.profile_choice.get()
        for key, btn in self.mode_buttons.items():
            active = PROFILE_NAMES[key] == current
            btn.configure(
                bg=TEXT_PRIMARY if active else BG_CARD,
                fg=BG_DEEP if active else TEXT_SECONDARY,
                activeforeground=BG_DEEP if active else "#FFFFFF",
                activebackground=TEXT_PRIMARY if active else BG_BUTTON,
            )
            btn.master.configure(bg=AK_YELLOW if active else BORDER_SUBTLE)

    def setup_ui(self, tft_settings):
        root = self.root
        root.title("海克斯大乱斗助手")
        apply_window_icon(root)
        root.geometry("880x680+18+24")
        root.minsize(460, 82)
        root.attributes("-topmost", True)
        configure_theme(root)
        style_titlebar(root)

        head = ttk.Frame(root, style="Header.TFrame", padding=(12, 5))
        head.pack(fill="x")
        # Keep the status and expand button visible when the terminal is folded.
        self.brand = tk.Canvas(head, width=183, height=32, bg=BG_HEADER, highlightthickness=0)
        self.brand.pack(side="left", padx=(0, 12))
        for x, color in ((0, CYAN_BRIGHT), (9, TEXT_PRIMARY), (18, TEXT_PRIMARY)):
            self.brand.create_polygon(x, 26, x+10, 5, x+16, 5, x+6, 26, fill=color)
        self.brand.create_text(43, 16, anchor="w", text="PRTS", fill=TEXT_PRIMARY,
                               font=(FONT_MONO, -20, "bold"))
        self.brand.create_text(95, 16, anchor="w", text="// ARAM", fill=CYAN_BRIGHT,
                               font=(FONT_MONO, -14, "bold"))
        self.brand.create_line(181, 5, 181, 27, fill=BORDER_ACCENT)
        self.sys_label = tk.Label(head, text="SYS", font=(FONT_MONO, -12, "bold"),
                                  bg=AK_YELLOW, fg=BG_DEEP, bd=0, padx=5, pady=1)
        self.sys_label.pack(side="left", padx=(0, 8))
        ttk.Button(head, text="紧凑 / 展开", style="Ghost.TButton",
                   command=self.toggle_compact).pack(side="right", padx=(8, 0))
        self.version_label = tk.Label(head, text="TERMINAL  "+portable_update.VERSION,
                                      bg=BG_HEADER, fg=TEXT_SECONDARY, font=(FONT_MONO, -12))
        self.version_label.pack(side="right", padx=4)
        self.status_label = ttk.Label(head, textvariable=self.status, style="Header.TLabel", anchor="w",
                                      font=(FONT_FAMILY, -15, "bold"))
        self.status_label.pack(side="left", fill="x", expand=True)
        rule = tk.Frame(root, bg=BORDER_ACCENT, height=1)
        rule.pack(fill="x")
        tk.Frame(rule, bg=AK_YELLOW, width=56).place(x=0, y=0, relheight=1)
        tk.Frame(rule, bg=CYAN_BRIGHT, width=140).place(x=56, y=0, relheight=1)

        modes = tk.Frame(root, bg=BG_DEEP, padx=12, pady=5)
        modes.pack(fill="x")
        tk.Label(modes, text="识别模式", bg=BG_DEEP, fg=TEXT_SECONDARY,
                 font=(FONT_FAMILY, -13, "bold")).pack(side="left", padx=(0, 10))
        self.mode_buttons = {}
        for key, caption in zip(USER_PROFILES, ("自动", "海斗", "云顶标准", "云顶双人")):
            block = tk.Frame(modes, bg=BORDER_SUBTLE)
            block.pack(side="left", padx=(0, 4))
            button = tk.Radiobutton(
                block, text=caption, variable=self.profile_choice,
                value=PROFILE_NAMES[key], command=self.change_profile,
                indicatoron=False, relief="flat", offrelief="flat", bd=0, padx=16, pady=3,
                selectcolor=TEXT_PRIMARY, highlightthickness=0,
                font=(FONT_FAMILY, -14, "bold"), cursor="hand2",
            )
            button.pack(pady=(0, 2))
            self.mode_buttons[key] = button
        self.profile_choice.trace_add("write", self._sync_mode_buttons)
        self._sync_mode_buttons()
        self.report_actions = tk.Frame(modes, bg=BG_DEEP)
        self.report_actions.pack(side="right")
        ttk.Button(self.report_actions, text="查看上局总结", style="Ghost.TButton", command=self.previous_report).pack(side="right")

        ttk.Button(self.report_actions, text="演示赛后战犯总结", style="Ghost.TButton", command=self.demo_score).pack(side="right", padx=4)
        tk.Frame(root, bg=BORDER_SUBTLE, height=1, bd=0).pack(fill="x")

        if self.low_integrity:
            warn_outer = tk.Frame(root, bg=WARN_BORDER, bd=0)
            warn_outer.pack(fill="x", padx=12, pady=(6, 0))
            warning = ttk.Frame(warn_outer, style="Warn.TFrame", padding=(10, 3))
            warning.pack(fill="x", padx=1, pady=1)
            ttk.Label(warning, text="⚠  " + LOW_INTEGRITY_NOTICE, style="Warn.TLabel",
                      font=(FONT_FAMILY, -14, "bold")).pack(side="left")
            ttk.Button(warning, text="查看修复方法", style="Gold.TButton",
                       command=self.show_integrity_help).pack(side="right")

        # Main Tabbed Body (pack footer at bottom FIRST so it is never clipped!)
        self.body = ttk.Frame(root, style="Deep.TFrame", padding=(12, 8, 12, 10))
        self.body.pack(fill="both", expand=True)

        feet = ttk.Frame(self.body, style="Deep.TFrame")
        feet.pack(side="bottom", fill="x", pady=(6, 0))
        ttk.Button(feet, text="立即识别 · F6", style="Accent.TButton",
                   command=lambda: self.force(from_panel=True)).pack(side="right", padx=(6, 0))
        ttk.Button(feet, text="鼠标穿透 · F10", style="Ghost.TButton",
                   command=self.toggle_lock).pack(side="right")
        ttk.Label(feet, textvariable=self.notice, style="Deep.TLabel", foreground=TEXT_SECONDARY,
                  wraplength=550).pack(side="left", fill="x", expand=True)
        tk.Frame(self.body, bg=BORDER_SUBTLE, height=1, bd=0).pack(side="bottom", fill="x", pady=(8, 0))

        self.book = ttk.Notebook(self.body)
        self.book.pack(fill="both", expand=True)
        self.team, self.build, self.settings, self.tft_tab = [
            ttk.Frame(self.book, padding=(12, 10)) for _ in range(4)
        ]
        pages = ((self.team, "选人队伍"), (self.build, "英雄与出装"),
                 (self.tft_tab, "云顶阵容"), (self.settings, "演示与设置"))
        for index, (frame, name) in enumerate(pages, 1):
            self.book.add(frame, text=f"{index:02}    {name}")

        # ── Tab 1: 选人队伍 ────────────────────────────────────────────────
        team_kpi_outer, team_kpi = make_card(self.team, pad=(12, 10), border=BORDER_ACCENT, accent=AK_YELLOW)
        team_kpi_outer.pack(fill="x", pady=(0, 8))
        tk.Label(team_kpi, text="SQUAD", font=(FONT_MONO, -13, "bold"), bg=BG_HEADER,
                 fg=AK_YELLOW, padx=7, pady=3).pack(side="left", padx=(0, 10))
        ttk.Label(team_kpi, textvariable=self.team_text, style="CardTitle.TLabel",
                  font=(FONT_FAMILY, -18, "bold")).pack(side="left")
        for site in ("aramkit.cn", "hexdata.com.cn"):
            ttk.Button(team_kpi, text=site + " ↗", style="Ghost.TButton",
                       command=lambda s=site: webbrowser.open("https://" + s)).pack(side="right", padx=(6, 0))

        self.team_tree = self.tree(
            self.team,
            ["玩家", "英雄", "估算分", "分段", "近期胜率", "样本 / 置信", "状态"],
            [175, 92, 68, 86, 78, 92, 105],
            5,
            center_cols={"估算分", "分段", "近期胜率", "样本 / 置信", "状态"},
        )

        ttk.Style(root).configure("Squad.Treeview", rowheight=34 if self.low_integrity else 40)
        self.team_tree.configure(style="Squad.Treeview")
        self.bench = BenchPanel(self, BenchConfig.load(self.data.heroes, self.settings_path, SETTINGS))

        # ── Tab 2: 英雄与出装 ──────────────────────────────────────────────
        build_card_outer, build_card = make_card(self.build, pad=(12, 9))
        build_card_outer.pack(fill="x", pady=(0, 8))

        hero_bar = ttk.Frame(build_card, style="Card.TFrame")
        hero_bar.pack(fill="x")
        ttk.Label(hero_bar, text="当前英雄", style="CardMuted.TLabel", width=8).pack(side="left")
        self.hero_labels = {key: f"{hero['name']} · {hero.get('title') or key}"
                            for key, hero in self.data.heroes.items()}
        self.hero_picker = ttk.Combobox(hero_bar, values=sorted(self.hero_labels.values()), width=21)
        self.hero_picker.pack(side="left", padx=(4, 6))
        self.hero_picker.bind("<<ComboboxSelected>>", self.choose_hero)
        self.hero_picker.bind("<Return>", self.choose_hero)
        self.hero_picker.bind("<KeyRelease>", self.filter_heroes)
        ttk.Button(hero_bar, text="自动跟随", style="Ghost.TButton", command=self.follow_hero).pack(side="left")
        self.style_picker = ttk.Combobox(hero_bar, state="readonly", width=14, textvariable=self.style_var)
        self.style_picker.pack(side="right")
        self.style_picker.bind("<<ComboboxSelected>>", lambda _: self.set_style(self.style_var.get()))
        ttk.Label(hero_bar, text="流派 · Alt+D", style="CardMuted.TLabel").pack(side="right", padx=6)
        self.hero_source = ttk.Label(hero_bar, style="CardMuted.TLabel")
        self.hero_source.pack(side="left", padx=(10, 0))

        # Recessed inventory strip
        equip_strip = tk.Frame(build_card, bg=BG_HEADER, padx=10, pady=5,
                               highlightthickness=1, highlightbackground=BORDER_SUBTLE)
        equip_strip.pack(fill="x", pady=(7, 7))
        tk.Label(equip_strip, textvariable=self.build_text, bg=BG_HEADER, fg=GOLD_BRIGHT,
                 font=(FONT_FAMILY, -14, "bold"), anchor="w", wraplength=750, justify="left").pack(fill="x")

        bar = ttk.Frame(build_card, style="Card.TFrame")
        bar.pack(fill="x")
        ttk.Label(bar, text="目标装备", style="CardMuted.TLabel", width=8).pack(side="left")
        self.item_choices = {f"{v['name']} · {k}": k for k, v in self.data.items.items()}
        self.item = ttk.Combobox(bar, values=sorted(self.item_choices), width=22)
        self.item.pack(side="left", padx=(4, 5))
        ttk.Button(bar, text="添加目标", style="Gold.TButton", command=self.add_item).pack(side="left")
        self.remove = ttk.Combobox(bar, state="readonly", width=18)
        self.remove.pack(side="left", padx=(12, 5))
        ttk.Button(bar, text="移除目标", style="Ghost.TButton", command=self.remove_item).pack(side="left")

        presets = ttk.Frame(build_card, style="Card.TFrame")
        presets.pack(fill="x", pady=(7, 0))
        ttk.Label(presets, text="装备预设", style="CardMuted.TLabel", width=8).pack(side="left")
        self.preset = ttk.Combobox(presets, state="readonly", width=50)
        self.preset.pack(side="left", padx=(4, 8), fill="x", expand=True)
        ttk.Button(presets, text="套用目标装备", style="Accent.TButton", command=self.apply_preset).pack(side="right")

        legend = ttk.Frame(self.build)
        legend.pack(fill="x", pady=(0, 5))
        ttk.Label(legend, text="英雄符文参考  ·  选取率按结算持有统计（双击行查看完整依据）",
                  style="Muted.TLabel").pack(side="left")
        shop_link = tk.Label(legend, text="出装侧栏显隐 · Alt+S", bg=BG_SURFACE, fg=CYAN_BRIGHT,
                             font=(FONT_FAMILY, -14), bd=0, cursor="hand2")
        shop_link.pack(side="right")
        shop_link.bind("<Button-1>", lambda _: self.toggle_shop() if self.shop_allowed() or
                       self.mode == "demo_shop" else self.demo_shop())
        self.table = self.tree(
            self.build,
            ["符文", "评级", "胜率", "选取率", "场次", "推荐依据"],
            [126, 46, 70, 70, 72, 340],
            8,
            scroll=True,
            center_cols={"评级", "胜率", "选取率", "场次"},
        )

        ttk.Style(root).configure("Runes.Treeview", rowheight=27 if self.low_integrity else 30)
        self.table.configure(style="Runes.Treeview")
        self.table.bind("<Double-1>", self.show_reason)

        # ── Tab 3: 云顶阵容 ────────────────────────────────────────────────
        tft_bar = ttk.Frame(self.tft_tab)
        tft_bar.pack(fill="x", pady=(0, 7))
        for caption, action, btn_style in (
            ("演示三选一", self.demo_tft, "TButton"),
            ("卡位校准", self.calibrate_tft, "TButton"),
            ("结束演示", self.go_live, "Ghost.TButton"),
            ("阵容卡 · F9", self.toggle_guide, "Accent.TButton"),
        ):
            side = "right" if caption == "阵容卡 · F9" else "left"
            ttk.Button(tft_bar, text=caption, style=btn_style, command=action).pack(
                side=side, padx=(0, 6) if side == "left" else (6, 0)
            )
        ttk.Style(root).configure("Guides.Treeview", rowheight=30 if self.low_integrity else 28)
        self.guide = TFTGuide(root, self.tft_tab, self.tft_data, tft_settings, self.pin_changed,
                              lambda _: self.save_settings())

        # ── Tab 4: 演示与设置 ──────────────────────────────────────────────
        version_outer, version_card = make_card(self.settings, pad=(12, 3), border=BORDER_ACCENT)
        version_outer.pack(fill="x", pady=(0, 4))
        version_head = ttk.Frame(version_card, style="Card.TFrame")
        version_head.pack(fill="x")
        ttk.Label(version_head, text="版本与数据更新", style="CardTitle.TLabel").pack(side="left")
        self.check_button = ttk.Button(version_head, text="立即检查并更新", style="Accent.TButton",
                                      command=lambda: self.check_updates(manual=True))
        self.check_button.pack(side="right")
        ttk.Checkbutton(version_head, text="启动及游戏版本变化时自动更新数据与攻略",
                        variable=self.auto_update, command=self.auto_changed).pack(side="left", padx=(18, 0))
        versions = ttk.Frame(version_card, style="Card.TFrame")
        versions.pack(fill="x", pady=(2, 1))
        for i, (label, var) in enumerate((("本地游戏", self.local_version), ("海斗数据", self.mayhem_version),
                                          ("云顶攻略", self.guide_version))):
            versions.columnconfigure(i, weight=1)
            cell = ttk.Frame(versions, style="Card.TFrame")
            cell.grid(row=0, column=i, sticky="w")
            ttk.Label(cell, text=label, style="CardMuted.TLabel").pack(side="left", padx=(0, 5))
            ttk.Label(cell, textvariable=var, style="Cyan.TLabel").pack(side="left")
        sync_line = ttk.Frame(version_card, style="Card.TFrame")
        sync_line.pack(fill="x")
        ttk.Label(sync_line, textvariable=self.last_check, style="CardMuted.TLabel").pack(side="right")
        ttk.Label(sync_line, text="上次检查  ", style="CardMuted.TLabel").pack(side="right")
        self.program_button = ttk.Button(sync_line, text="检查助手更新", command=self.check_program)
        self.program_button.pack(side="right", padx=8)
        ttk.Label(sync_line, textvariable=self.app_status, style="Cyan.TLabel", wraplength=245).pack(side="right")
        ttk.Label(sync_line, textvariable=self.sync_status, style="Card.TLabel", wraplength=270
                  ).pack(side="left", fill="x", expand=True)

        demo_outer, demo_card = make_card(self.settings, pad=(12, 5), accent=AK_YELLOW)
        demo_outer.pack(fill="x", pady=(0, 4))

        btn_row = ttk.Frame(demo_card, style="Card.TFrame")
        btn_row.pack(fill="x", pady=(0, 4))
        for caption, callback, btn_style in (
            ("演示选人队友隐藏分", self.demo_team, "TButton"),
            ("模拟三选一弹出演示", self.demo_cards, "Accent.TButton"),
            ("切换模拟装备", self.demo_items, "TButton"),
            ("卡位校准预览", self.calibrate, "TButton"),
            ("结束演示 / 校准", self.go_live, "Ghost.TButton"),
        ):
            ttk.Button(btn_row, text=caption, style=btn_style, command=callback).pack(side="left", padx=(0, 6))

        opt_row = ttk.Frame(demo_card, style="Card.TFrame")
        opt_row.pack(fill="x")
        ttk.Checkbutton(opt_row, text="四卡校准模式", variable=self.quad,
                        command=self.redraw).pack(side="left", padx=(0, 18))
        ttk.Checkbutton(opt_row, text="兼容普通大乱斗（队列 450）", variable=self.allow,
                        command=self.setting_changed).pack(side="left")

        ttk.Label(opt_row, text="标注偏移（像素）", style="CardMuted.TLabel").pack(side="left", padx=(18, 2))
        ttk.Label(opt_row, textvariable=self.offset, width=4, style="Cyan.TLabel").pack(side="left")
        tk.Scale(opt_row, from_=-180, to=180, variable=self.offset, orient="horizontal",
                 length=140, showvalue=False, bg=CYAN_BRIGHT, fg=GOLD_BRIGHT, troughcolor=BG_INPUT,
                 sliderrelief="flat", sliderlength=16, width=12,
                 activebackground=CYAN, highlightthickness=0, bd=0,
                 command=lambda _: self.setting_changed()).pack(side="left")

        hud_outer, hud = make_card(self.settings, pad=(10, 5), border=BORDER_ACCENT, accent=TEXT_SECONDARY)
        hud_outer.pack(fill="x", pady=(0, 4))
        tools = ttk.Frame(hud, style="Card.TFrame")
        tools.pack(fill="x")
        ttk.Label(tools, text="商店 · Alt+S", style="CardTitle.TLabel").pack(side="left")
        mode = ttk.Combobox(tools, values=MODES, textvariable=self.shop_mode, state="readonly", width=19)
        mode.pack(side="left", padx=8)
        mode.bind("<<ComboboxSelected>>", self.shop_changed)
        for label, fn in (("演示商店出装侧边栏", self.demo_shop), ("演示赛后战犯总结", self.demo_score),
                          ("查看上局总结", self.previous_report)):
            ttk.Button(tools, text=label, command=fn).pack(side="left", padx=3)
        prefs = ttk.Frame(hud, style="Card.TFrame")
        prefs.pack(fill="x", pady=(4, 0))
        for label, var in (("对局结束自动弹出赛后总结", self.auto_report), ("30 秒后自动收起", self.timed_report)):
            ttk.Checkbutton(prefs, text=label, variable=var, command=self.save_settings).pack(side="left", padx=(0, 20))
        ttk.Checkbutton(prefs, text="选人时在玩家 ID 下显示战绩",
                        variable=self.auto_team, command=self.team_changed).pack(side="left")

        bottom = ttk.Frame(self.settings)
        bottom.pack(fill="both", expand=True)
        bottom.rowconfigure(0, weight=1)
        bottom.columnconfigure(0, weight=1, uniform="summary")
        bottom.columnconfigure(1, weight=1, uniform="summary")
        diag_outer, diag_card = make_card(bottom, pad=(10, 7), accent=BORDER_ACCENT)
        diag_outer.grid(row=0, column=0, sticky="nsew", padx=(0, 4))
        diag_head = ttk.Frame(diag_card, style="Card.TFrame")
        diag_head.pack(fill="x", pady=(0, 3))
        ttk.Label(diag_head, text="运行状态与识别诊断", style="CardTitle.TLabel").pack(side="left")
        ttk.Button(diag_head, text="保存识别诊断包", style="Ghost.TButton",
                   command=self.save_diagnostic).pack(side="right")
        status_well = tk.Frame(diag_card, bg=BG_HEADER, padx=10, pady=3,
                               highlightthickness=1, highlightbackground=BORDER_SUBTLE)
        status_well.pack(fill="x")
        tk.Label(status_well, textvariable=self.scan_status, bg=BG_HEADER, fg=CYAN_BRIGHT,
                 font=(FONT_FAMILY, -14), anchor="w", justify="left", wraplength=340).pack(fill="x")

        ttk.Label(diag_card, text="识别异常时按 F6 重试，或导出诊断包查看取样记录。",
                  style="CardMuted.TLabel", wraplength=350).pack(anchor="w", pady=(6, 0))

        keys_outer, keys_card = make_card(bottom, pad=(10, 7), accent=BORDER_ACCENT)
        keys_outer.grid(row=0, column=1, sticky="nsew", padx=(4, 0))
        ttk.Label(keys_card, text="全局快捷键速查", style="CardTitle.TLabel").pack(anchor="w", pady=(0, 5))
        grid = ttk.Frame(keys_card, style="Card.TFrame")
        grid.pack(fill="x")
        shortcuts = (
            ("F6", "立即识别"),
            ("F7", "主面板显隐"),
            ("F8", "紧凑 / 展开"),
            ("F9", "攻略卡显隐"),
            ("F10", "主面板穿透"),
            ("F11", "攻略卡穿透"),
        )
        for c in range(3):
            grid.columnconfigure(c, weight=1, uniform="hotkey")
        for idx, (hotkey, desc) in enumerate(shortcuts):
            r, c = divmod(idx, 3)
            cell = ttk.Frame(grid, style="Card.TFrame")
            cell.grid(row=r, column=c, sticky="w", padx=(0, 6), pady=2)
            tk.Label(cell, text=hotkey, width=3, bg=BG_HEADER, fg=GOLD_BRIGHT,
                     font=(FONT_MONO, -14, "bold"), highlightthickness=1,
                     highlightbackground=GOLD_DIM, pady=1).pack(side="left", padx=(0, 3))
            tk.Label(cell, text=desc, bg=BG_CARD, fg=TEXT_SECONDARY,
                     font=(FONT_FAMILY, -14)).pack(side="left")

        alt = ttk.Frame(keys_card, style="Card.TFrame")
        alt.pack(fill="x", pady=(5, 0))
        for hotkey, desc in (("Alt+T", "队伍战绩"), ("Alt+S", "出装侧栏"), ("Alt+D", "轮换流派")):
            tk.Label(alt, text=hotkey, bg=BG_HEADER, fg=CYAN_BRIGHT, padx=6, pady=2,
                     font=(FONT_MONO, -14, "bold")).pack(side="left", padx=(0, 5))
            ttk.Label(alt, text=desc, style="CardMuted.TLabel").pack(side="left", padx=(0, 8))

    @staticmethod
    def tree(parent, cols, widths, height, scroll=False, center_cols=()):
        outer = tk.Frame(parent, bg=BORDER_SUBTLE, bd=0, highlightthickness=0)
        outer.pack(fill="both", expand=scroll)
        frame = ttk.Frame(outer, style="Card.TFrame")
        frame.pack(fill="both", expand=True, padx=1, pady=1)
        tree = ttk.Treeview(frame, columns=cols, show="headings", height=height)
        style_treeview_tags(tree)
        for col, width in zip(cols, widths):
            tree.heading(col, text=col, anchor="center" if col in center_cols else "w")
            tree.column(col, width=width, minwidth=36,
                        anchor="center" if col in center_cols else "w")
        if scroll:
            bar = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
            bar.pack(side="right", fill="y")
            tree.configure(yscrollcommand=bar.set)
        tree.pack(fill="both", expand=True)
        return tree

    def hero_name(self, k):
        return self.data.heroes.get(k, {}).get("name", k or "待选")

    def item_name(self, k):
        return self.data.items.get(k, {}).get("name", k)

    def hero_matches(self):
        text = self.hero_picker.get().strip().casefold()
        return [key for key, label in self.hero_labels.items() if text in label.casefold() or text == key]

    def filter_heroes(self, event):
        if event.keysym not in ("Return", "Up", "Down", "Escape", "Tab"):
            self.hero_picker["values"] = sorted(self.hero_labels[key] for key in self.hero_matches())

    def choose_hero(self, event=None):
        matches = self.hero_matches()
        exact = [key for key in matches if self.hero_picker.get().strip() in
                 (key, self.hero_labels[key], self.data.heroes[key].get("name"), self.data.heroes[key].get("title"))]
        choices = exact or matches
        if len(choices) != 1:
            self.notice.set("请输入唯一的英雄名、称号或 ID，或从下拉列表选择")
            return
        self.manual_hero = choices[0]
        if self.state.hero != self.manual_hero:
            self.targets = []
        self.state = replace(self.state, hero=self.manual_hero)
        self.hero_display_key = None
        self.refresh()

    def follow_hero(self):
        self.manual_hero = ""
        self.hero_display_key = None
        if self.mode == "live":
            if self.actual.hero != self.state.hero:
                self.targets = []
            self.state = self.actual
        self.refresh()

    def estimate_for(self, p):
        if p.hidden:
            return Estimate(status="战绩隐藏")
        return self.histories.get(self.state.history_key(p),
                                  Estimate(status="查询中" if p.puuid else "身份暂缺"))

    def refresh(self):
        s = self.state
        display = (s.hero, self.manual_hero, self.mode)
        if display != self.hero_display_key:
            self.hero_display_key = display
            self.hero_picker.set(self.hero_labels.get(s.hero, ""))
            self.hero_picker["values"] = sorted(self.hero_labels.values())
            self.hero_picker.configure(state="normal" if self.mode == "live" else "disabled")
            self.hero_source.configure(text="本局手动指定" if self.manual_hero else
                                       "自动识别" if s.hero else "输入英雄名")
        estimates = [self.estimate_for(p) for p in s.players]
        self.last_team = team_summary(estimates)
        self.team_hud.sync()
        score, band, known = self.last_team
        if s.players and known:
            self.last_band = band
        elif s.phase == "ChampSelect":
            self.last_band = "all"
        phase = {"ChampSelect": "英雄选择", "InProgress": "局内", "Lobby": "大厅",
                 "GameStart": "进入对局", "Reconnect": "对局重连", "None": "客户端空闲",
                 "Matchmaking": "匹配中", "ReadyCheck": "等待确认"}.get(s.phase, s.phase)
        if self.mode.startswith("demo"):
            parts = ["演示", phase]
        elif s.lcu_connected:
            parts = ["已连接 LCU", phase]
        elif s.live:
            parts = ["未连上 LCU", "局内数据已连接"]
        else:
            parts = ["未连上 LCU", "等待游戏客户端"]
        if s.queue or s.phase == "ChampSelect":
            parts.append(f"队列 {s.queue}" if s.queue else "队列待定")
        if self.runtime.mode.profile in TFT_PROFILES:
            parts.append(PROFILE_NAMES[self.runtime.mode.profile])
        if s.hero:
            parts.append(self.hero_name(s.hero))
        if s.phase == "ChampSelect" and s.note:
            parts.append(s.note)
        if self.locked:
            parts.append("已锁定")
        self.sys_label.configure(bg=CYAN_BRIGHT if s.lcu_connected or s.live else AK_YELLOW)
        self.status.set(" · ".join(parts))
        if self.compact and time.monotonic() < self.compact_feedback[1]:
            self.status.set(self.compact_feedback[0])
        self.team_text.set(f"队伍均分  {score if known else '—'}   {BADGES.get(band,'全分段')}   ·   已知 {known}/5 人")
        self.bench.render(self.bench.seat.bench if self.bench.seat else s.bench)
        draft_key = (repr(s.players), tuple(estimates))
        if self.draft_key != draft_key:
            self.draft_key = draft_key
            self.team_tree.delete(*self.team_tree.get_children())
            for idx, (p, e) in enumerate(zip(s.players, estimates)):
                tag = e.status or (f"{abs(e.streak)} 连"+("胜" if e.streak>0 else "败"))
                row_tag = "me" if p.me else ("hidden_row" if p.hidden else ("even" if idx % 2 == 0 else "odd"))
                self.team_tree.insert("", "end", tags=(row_tag,), values=(("我 · " if p.me else "")+(p.name or "队友"),
                    self.hero_name(p.hero), e.score if e.score is not None else "—", e.badge,
                    f"{e.wins/e.games:.0%}" if e.games else "—", f"{e.games} / {e.confidence}", tag))
        chosen = tuple(dict.fromkeys(s.items+self.targets))
        scope = (s.hero, self.mode)
        if self.style_scope != scope or self.style_data is not self.data:
            self.styles = playstyles(self.data, s.hero)
            names = [style.name for style in self.styles]
            self.style_picker["values"] = names
            if scope != self.style_scope or self.style_var.get() not in names:
                self.style_var.set(AUTO_STYLE)
            self.style_scope, self.style_data = scope, self.data
        key = (s.hero,self.last_band,chosen,self.style_var.get(),tuple(s.items))
        if key != self.rows_key:
            self.rows_key = key
            self.rows = recommend(self.data, s.hero, self.last_band, chosen, self.style_var.get())
            # Catalog entries without samples remain browsable with unavailable metrics.
            self.table.delete(*self.table.get_children())
            for idx, row in enumerate(self.rows):
                zebra = "even" if idx % 2 == 0 else "odd"
                tags = (zebra, f"grade_{row.grade}") if row.grade in GRADE_COLORS else (zebra,)
                self.table.insert("", "end", tags=tags, values=(row.name,row.grade,f"{row.rate:.1%}",f"{row.pick:.1%}",
                                                       f"{row.games:,}", short_reason(row)))
            if s.hero:
                missing = self.data.augments.keys()-{r.id for r in self.rows}
                for offset_idx, aid in enumerate(sorted(missing, key=lambda k:self.data.augments[k]["name"]),
                                                 start=len(self.rows)):
                    self.table.insert("", "end", tags=("even" if offset_idx % 2 == 0 else "odd", "grade_—"),
                                      values=(self.data.augments[aid]["name"],"—","—","—","—","无可用样本"))
            builds = self.data.tables["core_builds.json"].get(s.hero, [])
            self.presets = [p["items"] for p in builds]
            labels = ["热门 · "+" / ".join(map(self.item_name, p)) for p in self.presets]
            for style, equipment in STYLE_ITEMS.items():
                if s.hero and all(k in self.data.items for k in equipment):
                    self.presets.append(equipment)
                    labels.append(style+" · "+" / ".join(map(self.item_name, equipment)))
            self.preset["values"] = labels
            self.preset.set("")
            if self.presets:
                self.preset.current(0)
            self.redraw()
        self.remove["values"] = [self.item_name(k)+" · "+k for k in self.targets]
        if self.targets:
            self.remove.current(0)
        else:
            self.remove.set("")
        self.build_text.set("已出   "+(" / ".join(map(self.item_name,s.items)) or "—")+
                            "     目标   "+(" / ".join(map(self.item_name,self.targets)) or "—"))

    def show_reason(self, event):
        item = self.table.identify_row(event.y)
        if item and self.table.index(item) < len(self.rows):
            row = self.rows[self.table.index(item)]
            messagebox.showinfo(f"{row.name} · {row.grade}", row.reason, parent=self.root)

    def set_style(self, name):
        if name not in {style.name for style in self.styles}:
            return
        self.style_var.set(name)
        self.refresh()
        self.sync_shop()
        self.notice.set(f"本局流派 · {name}    Alt+D 轮换    Alt+S 出装")

    def cycle_style(self):
        if self.mode == "live" and not self.shop_allowed():
            return
        names = [style.name for style in self.styles]
        self.set_style(names[(names.index(self.style_var.get())+1) % len(names)])

    def shop_allowed(self):
        return (self.mode == "live" and self.selection not in TFT_PROFILES
                and self.state.phase == "InProgress" and self.state.profile == MAYHEM)

    def toggle_shop(self):
        if self.mode == "demo_shop":
            self.go_live()
        elif self.shop_allowed():
            self.shop_override = not (self.shop.visible or self.shop_override is True)
            self.sync_shop()
            if self.shop_override and not self.shop.visible:
                self.notice.set("出装侧栏将在切回海斗后显示")

    def shop_changed(self, _=None):
        self.shop_override = None
        self.sync_shop()
        self.save_settings()

    def sync_shop(self):
        auto = self.shop_mode.get() == MODES[0]
        allowed = self.shop_allowed()
        runtime = self.runtime
        runtime.detect_shop = allowed and auto
        sidebar, game = runtime.shop_windows
        bounds = None
        grace = False
        if self.mode == "demo_shop":
            bounds = desktop(self.root)
        elif allowed and self.state.hero:
            hwnd = user32.GetForegroundWindow()
            front = foreground_layout(require_process=True, sidebar=sidebar, game=game)
            if front and not front.standalone:
                if hwnd != sidebar and hwnd == user32.GetForegroundWindow():
                    game = hwnd
                self.shop_focus_until = time.monotonic() + FOCUS_GRACE
                detected = runtime.shop_open == (self.state.match_key, front)
                visible = detected if auto else self.shop_mode.get() == MODES[1]
                # Alt+S pins a manual opening until explicitly dismissed. After
                # dismissal wait for the shop to close before the next auto-show.
                if auto and self.shop_override is False and not detected:
                    self.shop_override = None
                if self.shop_override is not None:
                    visible = self.shop_override
                elif auto and (self.ids or runtime.shop_cards):
                    visible = False
                if visible:
                    bounds = (front.left, front.top, front.width, front.height)
            elif (front is None and self.shop.visible and self.shop_override is not False
                  and time.monotonic() < self.shop_focus_until and game
                  and user32.IsWindowVisible(wintypes.HWND(game)) and not user32.IsIconic(wintypes.HWND(game))):
                # Hold the existing surface briefly without raising it over another app.
                grace = True
        if bounds and min(bounds[2:]) >= 320:
            self.shop.show(bounds)
            self.shop.ensure_topmost()
        elif not grace:
            self.shop.hide()
        runtime.shop_windows = (handle(self.shop.win).value, game) if self.shop.visible and allowed else (None, None)
        runtime.shop_ui = {"mode": self.shop_mode.get(), "override": self.shop_override,
                           "visible": self.shop.visible, "focus_grace": grace}

    def demo_shop(self):
        self.reset_mode("demo_shop")
        self.state = State("InProgress", 2400, hero="51", game_id="demo", items=["6676"])
        self.layout = self.screen_layout()
        self.ids = ("1048", "1022", "1084")
        self.refresh()
        self.set_style("大招穿甲流")
        self.notice.set("凯特琳 · 点击侧栏流派查看装备与卡下推荐变化，点 × 结束演示")

    def demo_score(self):
        self.score_window.show(demo_report(), self.timed_report.get())

    def previous_report(self):
        if self.last_report:
            self.score_window.show(self.last_report)
        else:
            self.notice.set("本次启动后尚无海斗战报，可在「演示与设置」预览")

    def receive_report(self, report):
        self.last_report = report
        if (self.auto_report.get() and self.mode == "live" and self.selection not in TFT_PROFILES
                and (self.actual.phase not in {"ChampSelect", "InProgress", "GameStart", "Reconnect"}
                     or report.source == "2999" and not self.actual.lcu_connected and self.actual.profile == MAYHEM)):
            self.score_window.show(report, self.timed_report.get())


    def setting_changed(self):
        self.runtime.all_aram = self.allow.get()
        self.bench.sync()
        if self.mode == "live":
            self.sync_scan()
        self.save_settings()
        self.redraw()

    def team_changed(self):
        if self.team_hud.phase() == "draft":
            self.team_hud.requested = self.auto_team.get()
            self.team_hud.sync()
        self.save_settings()

    def save_settings(self):
        try:
            tft = {"profile": self.selection, "calibration": asdict(self.tft_calibration), **self.guide.settings()}
            atomic_write(self.settings_path, json.dumps({"offset": self.offset.get(), "allow450": self.allow.get(),
                                                        "auto_update": self.auto_update.get(),
                                                        "last_check": self.last_check.get(),
                                                        "hud": {"mode": self.shop_mode.get(), "offset": self.shop_offset,
                                                                "auto_report": self.auto_report.get(),
                                                                "timed": self.timed_report.get()},
                                                        "team_hud": {"auto": self.auto_team.get(), **self.team_offsets},
                                                        "bench": asdict(self.bench.config),
                                                        "tft": tft}, ensure_ascii=False).encode("utf-8"))
        except OSError:
            self.notice.set("设置仅本次有效 · 无法写入设置目录")

    def show_versions(self):
        m = self.data.manifest
        self.mayhem_version.set(f"{m['patch']} · #{m['seq']}")
        t = self.tft_data
        if t:
            revisions = {g.get("revision") for g in t.guides.values()}
            edition = next(iter(revisions)) if len(revisions) == 1 else None
            release = f"稿 #{edition}" if edition else max(g["release"] for g in t.guides.values())[:10]
            season = t.meta["season"].split(".")[-1]
            self.guide_version.set(f"{season} / {t.meta['patch']} · {release} · {len(t.guides)} 篇")
        else:
            self.guide_version.set("无已校验缓存")
        if not self.last_check.get():
            self.last_check.set("尚未检查")

    def check_program(self):
        if self.program_button.instate(["disabled"]):
            return
        if self.app_stage:
            busy = ("ChampSelect", "GameStart", "InProgress", "Reconnect")
            if self.actual.phase in busy or self.runtime.client_state.phase in busy or self.updates.busy:
                self.app_status.set("请在对局和数据更新结束后重启")
                return
            if not messagebox.askyesno("助手更新", f"安装 {self.app_release.version} 并重启助手？设置将保留。",
                                       parent=self.root):
                return
            if self.runtime.client_state.phase in busy or self.updates.busy:
                self.app_status.set("请在对局和数据更新结束后重启")
                return
            try:
                portable_update.install(self.app_stage)
            except (OSError, ValueError) as exc:
                self.app_status.set(portable_update.failure(exc))
                return
            self.app_stage = None
            self.close()
            return
        if self.app_release:
            if not getattr(sys, "frozen", False) or self.low_integrity:
                webbrowser.open(f"https://github.com/{portable_update.REPO}/releases/latest")
                return
            work, args = portable_update.prepare, (self.app_release, self.runtime.events, self.runtime.done)
            self.app_status.set("正在下载助手")
        else:
            work, args = portable_update.check, (self.runtime.events,)
            self.app_status.set("正在检查助手版本")
        self.program_button.state(["disabled"])
        threading.Thread(target=work, args=args, daemon=not self.app_release).start()

    def program_event(self, kind, value):
        if kind == "app_progress":
            self.app_status.set(value)
            return
        self.program_button.state(["!disabled"])
        if kind == "app_ready":
            self.app_stage = value
            self.program_button.configure(text="安装并重启")
            self.app_status.set(f"{self.app_release.version} 校验通过")
        elif kind == "app_release" and value:
            self.app_release = value
            self.program_button.configure(text=f"下载 {value.version}")
            self.app_status.set(f"助手更新 · {value.size/1048576:.1f} MB")
        else:
            self.app_release = None
            self.program_button.configure(text="检查助手更新")
            self.app_status.set(value or f"助手 {portable_update.VERSION} 已是最新")

    def check_updates(self, manual=False):
        if self.updates.start(enabled=self.auto_update.get(), manual=manual):
            self.sync_status.set("正在后台检查数据与攻略")
            self.check_button.state(["disabled"])

    def auto_changed(self):
        if self.auto_update.get():
            self.updates.due = self.updates.clock()
            self.check_updates()
        elif not self.updates.busy:
            self.sync_status.set("自动更新已关闭")
        self.save_settings()

    def reload_snapshots(self, data, tft):
        changed = data is not None and data.manifest != self.data.manifest
        guide_changed = tft is not None and (not self.tft_data or tft.digest != self.tft_data.digest)
        if not changed and not guide_changed:
            return
        if changed:
            self.data = data
            self.hero_labels = {key: f"{hero['name']} · {hero.get('title') or key}"
                                for key, hero in data.heroes.items()}
            self.item_choices = {f"{v['name']} · {k}": k for k, v in data.items.items()}
            self.item.configure(values=sorted(self.item_choices))
            self.hero_display_key = self.rows_key = self.draft_key = None
        if guide_changed:
            self.tft_data = tft
            self.guide.reload(tft)
        self.runtime.reload_data(self.data, self.tft_data)
        if self.mode == "live" and guide_changed:
            self.sync_scan()
        self.refresh()
        if guide_changed and not changed:
            self.redraw()
        self.show_versions()

    def change_profile(self, _=None):
        self.selection = next((key for key in USER_PROFILES if PROFILE_NAMES[key] == self.profile_choice.get()), AUTO)
        self.runtime.selection = self.selection
        self.histories.clear()
        self.go_live()
        self.select_profile_tab()
        if self.compact:
            self.toggle_compact()
        self.save_settings()
        self.notice.set(f"识别模式 · {PROFILE_NAMES[self.selection]}")

    def select_profile_tab(self):
        if self.runtime.mode.profile in TFT_PROFILES:
            self.book.select(self.tft_tab)
        else:
            self.book.select(self.team if self.state.phase == "ChampSelect" else self.build)

    def pin_changed(self):
        self.save_settings()
        self.update_guide()
        self.redraw()

    def toggle_guide(self):
        if not self.guide.pinned:
            self.notice.set("在「云顶阵容」中选择一套阵容并置顶")
        else:
            self.guide.toggle()
            self.update_guide()

    def toggle_guide_lock(self):
        if 0x7A in self.guide_hotkeys and self.guide.float.visible:
            locked = self.guide.float.lock()
            self.guide.update_float()
            self.notice.set("阵容卡已锁定穿透" if locked else "阵容卡已解锁 · 拖动标题可移动")

    def update_guide(self):
        scan = self.runtime.mode
        active_tft = scan.profile in TFT_PROFILES
        browse = (self.mode == "live" and self.selection != MAYHEM and not self.actual.profile
                  and not self.actual.scan_enabled(self.allow.get()))
        self.guide.set_profile(scan.profile if active_tft else TFT_STANDARD,
                               bool(browse or active_tft and (scan.enabled or scan.demo_layout)))

    def add_item(self):
        text = self.item.get().strip()
        key = self.item_choices.get(text) or (text if text in self.data.items else None)
        if not key:
            matches = [k for k,v in self.data.items.items() if text and text in v["name"]]
            if len(matches) != 1:
                self.item["values"] = [name for name in sorted(self.item_choices) if text in name]
                self.notice.set("请从装备下拉列表选一项，再点添加")
                return
            key = matches[0]
        if key not in self.targets:
            self.targets.append(key)
        self.item["values"] = sorted(self.item_choices)
        self.refresh()

    def remove_item(self):
        index = self.remove.current()
        if 0 <= index < len(self.targets):
            self.targets.pop(index)
            self.refresh()

    def apply_preset(self):
        index = self.preset.current()
        if 0 <= index < len(self.presets):
            self.targets = list(self.presets[index])
            self.refresh()

    def screen_layout(self):
        return foreground_layout() or self.game_rect or GameLayout(
            0,0,user32.GetSystemMetrics(0),user32.GetSystemMetrics(1))

    def reset_mode(self, mode):
        self.mode = mode
        self.team_hud.reset()
        self.shop.hide()
        self.shop_override = self.style_scope = None
        self.runtime.shop_windows = (None, None)
        self.shop_focus_until = 0
        self.runtime.detect_shop = False
        self.bench.sync()
        self.manual_hero = ""
        self.live_panel_opened = False
        self.button_deadline = 0.
        self.compact_feedback = ("", 0.)
        self.runtime.configure()
        self.overlay.clear()
        self.guide.float.hide()
        self.ids, self.layout = (), None
        self.targets = []
        self.last_band = "all"
        self.rows_key = None
        if self.calibration_window is not None:
            self.calibration_window.destroy()
            self.calibration_window = None

    def demo_team(self):
        self.reset_mode("demo_team")
        self.state = State("ChampSelect", 2400, hero="1", game_id="demo", bench=["22","45"])
        for i, (name, hero, score, wins) in enumerate(zip(
                ("小橘","水边","远山","七号","匿名队友"), ("1","22","45","99","12"),
                (2480,2190,1540,2340,0), (18,14,9,16,0))):
            p = Player(i, name, hero, i==0, f"demo{i}", hidden=i==4)
            self.state.players.append(p)
            if not p.hidden:
                self.histories[("demo",i,p.puuid)] = Estimate(score,25,wins,3 if i%2==0 else -2,"")
        self.book.select(self.team)
        self.refresh()

    def demo_cards(self):
        self.reset_mode("demo_cards")
        self.state = State("InProgress", 2400, hero="1", game_id="demo")
        self.layout = self.screen_layout()
        frame = scene(self.layout.width, self.layout.height, [self.data.augments[k]["name"] for k in DEMO_IDS])
        self.overlay.background(self.layout, frame, 3)
        self.notice.set("模拟选卡已显示 · 点击「切换模拟装备」可查看首选变化")
        self.refresh()
        self.runtime.configure(demo_layout=self.layout)

    def demo_items(self):
        if self.mode != "demo_cards":
            self.demo_cards()
        self.state.items = [] if self.state.items else ["4646"]
        self.refresh()
        self.notice.set("模拟装备 · "+("风暴狂涌" if self.state.items else "空装备栏"))

    def demo_tft(self):
        if not self.tft_data:
            self.notice.set("云顶离线资料不可用")
            return
        self.reset_mode("demo_tft")
        profile = TFT_DOUBLE if self.selection == TFT_DOUBLE else TFT_STANDARD
        self.state = State("InProgress", 1160 if profile == TFT_DOUBLE else 1100, game_id="demo-tft")
        self.layout = TFTLayout.for_game(self.screen_layout(), self.tft_calibration)
        guide = self.tft_data.guides.get(self.guide.pinned) or next(iter(self.tft_data.guides.values()))
        names = ["单身板甲", "英勇福袋", "新纪元"]
        for aid in guide["recommended"]:
            name = self.tft_data.augments[aid]["name"]
            if name not in names[:2] and name.isalpha():
                names[2] = name
                break
        self.overlay.tft_background(self.layout, demo_frame(self.layout, names))
        self.runtime.configure(demo_layout=self.layout, profile=profile, calibration=self.tft_calibration)
        self.update_guide()
        self.refresh()
        self.notice.set("云顶模拟三选一 · F6 重读 · 置顶阵容后推荐符文标星")

    def calibrate_tft(self):
        self.reset_mode("calibrate_tft")
        self.layout = TFTLayout.for_game(self.screen_layout(), self.tft_calibration)
        self.redraw()
        panel = self.calibration_window = tk.Toplevel(self.root)
        panel.title("云顶 · 卡位校准")
        panel.configure(bg=BG_SURFACE)
        panel.attributes("-topmost", True)
        panel.geometry("+40+50")
        style_titlebar(panel)
        tk.Frame(panel, bg=BORDER_GOLD, height=2, bd=0).pack(fill="x")
        ttk.Label(panel, text="蓝框为界面标题 · 青框为卡名 · 粉框为刷新按钮 · 金框为徽标",
                  style="Muted.TLabel").pack(padx=14, pady=(10, 8), anchor="w")
        for key, label in (("heading_y", "界面标题"), ("title_y", "三卡标题"), ("spacing", "三卡间距"),
                           ("reroll_y", "刷新按钮"), ("badge_y", "徽标位置")):
            row = ttk.Frame(panel, padding=(14, 2))
            row.pack(fill="x")
            ttk.Label(row, text=label, width=10).pack(side="left")
            scale = tk.Scale(row, from_=-120, to=120, orient="horizontal", length=240,
                             bg=BG_SURFACE, fg=GOLD_BRIGHT, troughcolor=BG_INPUT,
                             activebackground=CYAN, highlightthickness=0, bd=0,
                             command=lambda value, key=key: self.adjust_calibration(key, value))
            scale.set(getattr(self.tft_calibration, key))
            scale.pack(side="left")
        ttk.Button(panel, text="完成校准", style="Gold.TButton", command=self.go_live).pack(pady=(10, 12))
        panel.protocol("WM_DELETE_WINDOW", self.go_live)

    def adjust_calibration(self, key, value):
        if self.mode == "calibrate_tft" and self.layout:
            self.tft_calibration = replace(self.tft_calibration, **{key: int(value)})
            self.layout = replace(self.layout, calibration=self.tft_calibration)
            self.redraw()
            self.save_settings()

    def calibrate(self):
        self.reset_mode("calibrate")
        self.layout = self.screen_layout()
        self.redraw()
        self.notice.set("青框对准标题，金框上沿是标注起点 · 拖动滑块微调")

    def redraw(self):
        if self.mode == "calibrate" and self.layout:
            self.overlay.calibration(self.layout, 4 if self.quad.get() else 3, self.offset.get())
        elif self.mode == "calibrate_tft" and self.layout:
            self.overlay.tft_calibration(self.layout)
        elif self.ids and isinstance(self.layout, TFTLayout) and self.tft_data:
            cards = self.tft_data.badges(self.ids, self.runtime.mode.profile, self.guide.pinned)
            self.overlay.tft_badges(self.layout, cards)
        elif self.ids and self.layout:
            cards = rank_cards(self.ids, self.rows, self.data.augments, hero_known=self.state.hero in self.data.heroes)
            self.overlay.badges(self.layout, cards, self.offset.get(), self.style_var.get())

    def go_live(self):
        self.reset_mode("live")
        self.state = self.actual
        self.sync_scan()
        self.refresh()
        self.notice.set(f"已结束演示 · {PROFILE_NAMES[self.selection]}")

    def permitted(self):
        return self.state.permitted(self.allow.get())

    def sync_scan(self, reset=False):
        profile, active = recognition_profile(self.selection, self.state, self.allow.get())
        is_tft = profile in TFT_PROFILES
        active = active and (not is_tft or self.tft_data is not None)
        force_allowed = active if is_tft else self.state.profile not in TFT_PROFILES
        old = self.runtime.mode
        if reset or (old.profile, old.enabled, old.force_allowed) != (profile, active, force_allowed):
            keep = active and not reset and old.profile == profile and not is_tft
            if not keep:
                self.ids, self.layout = (), None
                self.overlay.clear()
            self.runtime.configure(active, keep_scan=keep, profile=profile, force_allowed=force_allowed,
                                   calibration=self.tft_calibration if is_tft else TFTCalibration())
        self.update_guide()

    def accept_state(self, state):
        self.actual = state
        if not self.runtime.threads:
            self.runtime.client_state = state
        if self.mode != "live":
            return
        s = self.state
        match = state.match_key
        ended = s.phase in ("ChampSelect", "GameStart", "InProgress", "Reconnect") and state.phase in (
            "Lobby", "None", "Matchmaking", "ReadyCheck", "EndOfGame", "PreEndOfGame", "WaitingForStats")
        changed = bool(match and self.last_match and match != self.last_match) or ended
        if changed:
            self.shop_focus_until = 0
            self.runtime.shop_windows = (None, None)
            self.shop_override = self.style_scope = None
            self.manual_hero = ""
            self.histories.clear()
            self.last_band = "all"
            self.live_panel_opened = False
        if match or ended:
            self.last_match = match
        # A phase-only gameflow packet need not repeat the draft roster.
        if (not changed and match and match == s.match_key and not state.players
                and state.phase in ACTIVE_PHASES and state.profile not in TFT_PROFILES):
            state = replace(state, players=list(s.players))
        if self.manual_hero:
            state = replace(state, hero=self.manual_hero)
        if changed or (state.hero and state.hero != s.hero):
            self.targets = []
        self.state = state
        if not self.shop_allowed():
            self.shop.hide()
        previous_profile = self.runtime.mode.profile
        self.sync_scan(reset=changed)
        is_tft = self.runtime.mode.profile in TFT_PROFILES
        if is_tft and self.runtime.mode.enabled and previous_profile not in TFT_PROFILES:
            self.book.select(self.tft_tab)
        if not is_tft and state.phase == "ChampSelect" and self.permitted() and (
                s.phase != state.phase or s.queue != state.queue or (state.players and not s.players)):
            # Preserve the legacy panel fallback while queue evidence is pending.
            if not self.team_hud.phase():
                if self.hidden:
                    self.toggle_main()
                if self.compact:
                    self.toggle_compact()
            self.book.select(self.team)
        if not is_tft and state.phase == "InProgress" and self.permitted() and not self.live_panel_opened:
            self.live_panel_opened = True
            self.book.select(self.build)
            if not self.compact:
                self.toggle_compact()
        self.refresh()

    def tick(self):
        while True:
            try:
                msg = self.runtime.events.get_nowait()
            except queue.Empty:
                break
            if msg[0] == "state":
                self.accept_state(msg[1])
            elif msg[0] == "shop":
                # Coalesce stale changes against the latest match and layout.
                if msg[1] == self.runtime.shop_open:
                    self.next_shop_check = 0
            elif msg[0] == "report":
                self.receive_report(msg[1])
            elif msg[0] == "hotkey" and msg[1] in self.hud_hotkeys:
                self.hud_hotkeys[msg[1]]()
            elif msg[0] == "bench":
                self.bench.update(*msg[1:])
            elif msg[0] == "game_version":
                game = msg[1]
                self.local_version.set(f"{game.full} · {game.source}" if game else "未检测到安装")
                if self.updates.observe(game, self.data, self.tft_data):
                    hint = f"游戏 {game.patch} 已领先本地资料 · " + (
                        "已安排后台检查" if self.auto_update.get() else "可手动检查更新")
                    self.notice.set(hint)
                    if not self.updates.busy:
                        self.sync_status.set(hint)
            elif msg[0].startswith("app_"):
                self.program_event(*msg)
            elif msg[0] == "sync_progress":
                self.sync_status.set(msg[1])
            elif msg[0] == "sync_done":
                result = msg[1]
                self.reload_snapshots(result.mayhem, result.tft)
                self.sync_status.set(self.updates.finish(result, self.data, self.tft_data))
                if self.notice.get().startswith("游戏 ") or self.updates.behind(self.data, self.tft_data):
                    self.notice.set(self.sync_status.get())
                self.last_check.set(time.strftime("%m-%d %H:%M:%S"))
                self.check_button.state(["!disabled"])
                self.save_settings()
            elif msg[0] == "hotkey" and msg[1] in self.hotkeys:
                self.hotkeys[msg[1]]()
            elif msg[0] == "hotkey" and msg[1] in self.guide_hotkeys:
                self.guide_hotkeys[msg[1]]()
            elif msg[0] == "history":
                if (self.runtime.mode.profile not in TFT_PROFILES and any(
                        self.actual.history_key(p) == msg[1] for p in self.actual.players if not p.hidden)):
                    self.histories[msg[1]] = msg[2]
                    self.refresh()
            elif msg[0] == "error":
                self.notice.set(msg[1])
            elif msg[0] == "scan_notice" and msg[1] == self.runtime.mode.generation:
                self.notice.set(msg[2])
                self.compact_feedback = (msg[2], time.monotonic()+4.)
                if self.compact:
                    self.status.set(msg[2])
            elif msg[0] == "scan":
                _, generation, kind, layout, ids = msg
                if generation != self.runtime.mode.generation:
                    continue
                if kind == "SHOW":
                    is_tft = isinstance(layout, TFTLayout)
                    if self.mode == "live":
                        front = foreground_layout(require_process=True) if is_tft else foreground_layout()
                        expected = layout.client if is_tft else layout
                        if front != expected:
                            self.ids = ()
                            self.overlay.clear()
                            self.runtime.lost_focus()
                            continue
                    elif self.mode not in {"demo_cards", "demo_tft"}:
                        self.ids = ()
                        self.overlay.clear()
                        self.runtime.lost_focus()
                        continue
                    self.ids, self.layout = ids, layout
                    self.game_rect = layout.client if is_tft else layout
                    self.redraw()
                else:
                    self.ids = ()
                    if self.mode in {"demo_cards", "demo_tft"}:
                        self.overlay.canvas.delete("badge")
                        self.overlay.drawn.clear()
                    else:
                        self.overlay.clear()
        check_shop = time.monotonic() >= self.next_shop_check
        if check_shop:
            self.next_shop_check = time.monotonic() + .16
            self.sync_shop()
        if check_shop or self.state.phase == "ChampSelect":
            self.team_hud.sync()
        if self.automatic_checks:
            self.check_updates()
        if self.mode == "live" and self.ids:
            is_tft = isinstance(self.layout, TFTLayout)
            stack_check = time.monotonic() >= self.next_stack_check
            if is_tft or stack_check:
                front = foreground_layout(require_process=True) if is_tft else foreground_layout()
                if is_tft and self.layout.client != front:
                    self.ids = ()
                    self.overlay.clear()
                    self.runtime.lost_focus()
                elif stack_check:
                    self.next_stack_check = time.monotonic() + .4
                    game = user32.GetForegroundWindow()
                    if game and (self.layout.client if is_tft else self.layout) == front:
                        self.overlay.ensure_above_game(game)
        if self.button_deadline:
            if time.monotonic() >= self.button_deadline:
                self.button_deadline = 0.
                self.notice.set("等待前台游戏超时，切回游戏后可按 F6 识别")
            elif foreground_layout():
                self.force()
        if self.compact_feedback[1] and time.monotonic() >= self.compact_feedback[1]:
            self.compact_feedback = ("", 0.)
            if self.compact:
                self.refresh()
        s = self.state
        summary = (f"{self.runtime.feedback}  ·  LCU {'已连接' if s.lcu_connected else '未连接'}"
                   f"  ·  {s.phase}  ·  队列 {s.queue or '待定'}")
        if self.runtime.mode.profile not in TFT_PROFILES:
            summary += f"  ·  2999 {'已连接' if s.live else '无数据'}"
        if s.game_mode:
            summary += "  ·  "+s.game_mode
        if s.note:
            summary += "  ·  "+s.note
        if self.scan_status.get() != summary:
            self.scan_status.set(summary)
        active = self.runtime.detect_shop and self.runtime.shop_status.get("reason") in SHOP_ACTIVE
        self.timer = self.root.after(12 if active else 40, self.tick)

    def save_diagnostic(self):
        try:
            path = self.runtime.save_diagnostic(self.settings_path.parent/"诊断", self.state)
            self.notice.set(f"诊断包已保存到 {path}")
        except OSError as exc:
            self.notice.set(f"诊断包保存失败 · {exc}")

    def show_integrity_help(self):
        messagebox.showinfo("修复 Windows 低完整性启动", LOW_INTEGRITY_FIX, parent=self.root)

    def force(self, from_panel=False):
        self.button_deadline = 0.
        if self.mode in ("live", "demo_cards", "demo_tft"):
            if from_panel and self.mode == "live" and foreground_layout() is None:
                self.button_deadline = time.monotonic()+5.
                self.notice.set("请在 5 秒内切回游戏，回到游戏即识别")
                return
            self.runtime.immediate()
            self.notice.set("已请求立即识别")
        else:
            self.notice.set("请结束校准或选人演示后再识别")

    def toggle_main(self):
        if self.hidden:
            self.root.deiconify()
            self.root.update_idletasks()
            if self.locked:
                set_passive(self.root)
        else:
            self.root.withdraw()
        self.hidden = not self.hidden

    def toggle_compact(self):
        self.compact = not self.compact
        if self.compact:
            self.report_actions.pack_forget()
            self.brand.pack_forget()
            self.version_label.pack_forget()
            self.full_geometry = self.root.geometry()
            self.body.pack_forget()
            self.root.geometry("580x138" if self.low_integrity else "500x88")
        else:
            self.body.pack(fill="both", expand=True)
            self.report_actions.pack(side="right")
            self.brand.pack(side="left", padx=(0, 12), before=self.sys_label)
            self.version_label.pack(side="right", padx=4, before=self.status_label)
            self.root.geometry(self.full_geometry)

    def toggle_lock(self):
        if not self.locked and 0x79 not in self.hotkeys:
            self.notice.set("F10 不可用，无法用热键解锁")
            return
        self.locked = not self.locked
        set_passive(self.root,self.locked)
        self.refresh()

    def close(self):
        self.root.after_cancel(self.timer)
        if self.app_stage:
            shutil.rmtree(self.app_stage, ignore_errors=True)
        if self.listener:
            self.listener.close()
        self.team_hud.reset()
        self.score_window.hide()
        self.shop.icons.close()
        self.hotkeys.clear()
        self.guide_hotkeys.clear()
        self.runtime.close()
        self.overlay.clear()
        self.root.destroy()


if __name__ == "__main__":
    if "--update-data" in sys.argv:
        messages = []
        result = refresh_sources(manual=True)
        if result.mayhem:
            m = result.mayhem.manifest
            messages.append(f"海斗 · {m['patch']}（快照 #{m['seq']}）")
        if result.tft:
            t = result.tft
            messages.append(f"云顶 · {t.meta['season']} / {t.meta['patch']} · {len(t.guides)} 篇攻略")
            messages.extend(t.meta["issues"])
        messages.extend(f"{name}更新失败，保留本地快照 · {error}" for name, error in result.errors.items())
        failed = bool(result.errors)
        ctypes.windll.user32.MessageBoxW(0, "\n".join(messages), "LOL 海克斯大乱斗助手",
                                        0x30 if failed else 0x40)
        raise SystemExit(int(failed))
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ARAMMayhemHelper.Desktop.1")
    except Exception:
        pass
    enable_dpi()
    root = tk.Tk()
    app = App(root)
    root.after_idle(portable_update.acknowledge)
    root.mainloop()

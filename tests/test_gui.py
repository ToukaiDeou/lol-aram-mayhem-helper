import ctypes
from ctypes import wintypes
import gc
import json
import tempfile
import threading
import time
import tkinter as tk
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import requests
from PIL import Image

from augment_scanner import GameLayout, enable_dpi
from card_overlay import PASSIVE, WS_EX_NOACTIVATE, WS_EX_TRANSPARENT, style, user32
from demo_scene import DEMO_IDS, scene
from lcu_client import LocalAPI, State
from overlay_app import App
from recommender import rank_cards, short_reason
from tests import mayhem_v25


def on_input_desktop():
    # Locked Windows sessions run on Winlogon; GDI cannot capture the test's Tk window there.
    user32.OpenInputDesktop.restype = wintypes.HANDLE
    desktop = user32.OpenInputDesktop(0, False, 1)  # DESKTOP_READOBJECTS
    if not desktop:
        return False
    try:
        name = ctypes.create_unicode_buffer(256)
        size = wintypes.DWORD()
        return bool(user32.GetUserObjectInformationW(wintypes.HANDLE(desktop), 2, name,
                    ctypes.sizeof(name), ctypes.byref(size)) and name.value.casefold() == "default")
    finally:
        user32.CloseDesktop(wintypes.HANDLE(desktop))


class GuiSmoke(unittest.TestCase):
    def setUp(self):
        settings = Path(self.enterContext(tempfile.TemporaryDirectory()))/"settings.json"
        self.enterContext(patch("overlay_app.SETTINGS", settings))
        self.enterContext(patch("overlay_app.is_low_integrity", return_value=False))
        self.enterContext(patch("overlay_app.update_preferences", return_value=(False, "")))
        self.enterContext(patch("runtime.client_version", return_value=None))
        self.enterContext(patch("overlay_app.DataStore.cached", side_effect=mayhem_v25))
        # Tcl objects must be finalized on their owner thread between GUI cases.
        self.addCleanup(self.release_tk)

    def release_tk(self):
        self.app = self.root = None
        gc.collect()

    def pump(self, condition, timeout=10):
        deadline = time.monotonic()+timeout
        while time.monotonic() < deadline:
            self.root.update()
            if condition():
                return
            time.sleep(.015)
        self.fail(f"等待界面超时 · {self.app.notice.get()}")

    def test_desktop_workflow(self):
        enable_dpi()
        errors = []
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch("overlay_app.SETTINGS", Path(folder)/"settings.json"))
        self.enterContext(patch("runtime.Monitor.poll", return_value=State()))
        self.enterContext(patch.object(threading, "excepthook", side_effect=errors.append))
        register = user32.RegisterHotKey
        self.enterContext(patch.object(user32, "RegisterHotKey", side_effect=lambda hwnd, key, mods, vk:
                                       register(hwnd, key, mods | 7, vk)))
        self.root = tk.Tk()
        self.root.report_callback_exception = lambda *args: errors.append(args)
        self.app = app = App(self.root)
        started = time.perf_counter()
        try:
            self.root.update()
            app.demo_team()
            rows = [app.team_tree.item(i, "values") for i in app.team_tree.get_children()]
            self.assertEqual(len(rows), 5)
            self.assertTrue(rows[0][0].startswith("我 · "))
            self.assertEqual(rows[0][2:6], ("2480", "高分前5%", "72%", "25 / 较高"))
            self.assertEqual(rows[4][-1], "战绩隐藏")
            if not on_input_desktop():
                layout = app.screen_layout()
                demo = scene(layout.width, layout.height, [app.data.augments[k]["name"] for k in DEMO_IDS])
                l, t, r, b = layout.strip()
                strip = demo.crop((l-layout.left, t-layout.top, r-layout.left, b-layout.top))
                self.enterContext(patch("augment_scanner.ImageGrab.grab", return_value=strip))
                print("GUI | 桌面已锁定，使用相同的演示标题带验证 WinRT 和窗口联动", flush=True)
            app.demo_cards()
            self.pump(lambda: len(app.overlay.drawn) == 3)
            self.assertEqual(tuple(app.ids), DEMO_IDS)
            self.assertEqual(app.overlay.drawn[0], (DEMO_IDS[0], 1))
            self.assertEqual(style(app.overlay.win) & PASSIVE, PASSIVE)
            canvas = app.overlay.canvas
            rects = [canvas.coords(i) for i in canvas.find_withtag("badge") if canvas.type(i) == "rectangle"]
            for (left, top, right, _), (x, y) in zip(rects, app.layout.anchors(3, app.offset.get())):
                self.assertAlmostEqual((left+right)/2, x-app.layout.left)
                self.assertEqual(top, y-app.layout.top)
                self.assertGreater(top, app.layout.height*.735)
            self.assertEqual(len(rects), 3)
            app.demo_items()
            self.assertIn(("1030", 1), app.overlay.drawn)
            labels = [canvas.itemcget(i, "text") for i in canvas.find_withtag("badge") if canvas.type(i) == "text"]
            for word in ("★ 首选推荐", "#2", "#3", "胜率", "pp", "选取率", "AP 爆发"):
                self.assertTrue(any(word in label for label in labels), word)
            app.preset.current(next(i for i, s in enumerate(app.preset["values"]) if s.startswith("生命抗性")))
            app.apply_preset()
            self.assertEqual(app.targets, ["3084", "3083"])
            app.go_live()
            app.accept_state(State("InProgress", 2400, hero="1", items=["4646"], game_id="smoke"))
            app.item.set("3089")
            app.add_item()
            self.assertEqual(app.targets, ["3089"])
            app.accept_state(State("InProgress", 2400, hero="22", game_id="smoke", items=["3031"]))
            self.assertEqual((app.rows_key[0], app.rows_key[2], app.targets), ("22", ("3031",), []))
            app.calibrate()
            app.quad.set(True)
            app.offset.set(24)
            app.setting_changed()
            self.assertEqual(len([i for i in canvas.find_all() if canvas.type(i) == "rectangle"]), 8)
            self.assertEqual(style(app.overlay.win) & PASSIVE, PASSIVE)
            app.go_live()
            self.assertFalse(canvas.find_all())
            self.assertEqual(set(app.hotkeys), {0x75, 0x76, 0x77, 0x79})
            def hotkey(vk, condition):
                self.assertTrue(user32.PostThreadMessageW(app.listener.thread_id, 0x312, vk, vk<<16))
                self.pump(condition)
            app.demo_team()
            hotkey(0x54, lambda: not app.team_hud.visible)
            hotkey(0x54, lambda: app.team_hud.visible)
            hotkey(0x75, lambda: "请结束" in app.notice.get())
            hotkey(0x76, lambda: app.hidden)
            hotkey(0x76, lambda: not app.hidden)
            compact = app.compact
            hotkey(0x77, lambda: app.compact != compact)
            hotkey(0x79, lambda: app.locked)
            self.assertTrue(style(self.root) & WS_EX_TRANSPARENT)
            self.assertTrue(style(self.root) & WS_EX_NOACTIVATE)
            hotkey(0x79, lambda: not app.locked)
        finally:
            app.close()
        self.assertFalse(any(t.is_alive() for t in [*app.runtime.threads, app.listener.thread]))
        self.assertEqual(errors, [])
        print(f"GUI | 五人选人 / 桌面 OCR 三卡 / 装备换首选 / 换英雄 / 四卡校准 / 四热键 / 退出 | {time.perf_counter()-started:.3f}s", flush=True)

    def test_automatic_lobby_to_four_cards_and_clear(self):
        enable_dpi()
        layout = GameLayout(0, 0, 1920, 1080)
        names = ("男爵之手", "尤里卡", "科学狂人", "珠光护手")
        strip = scene(1920, 1080, names).crop(layout.strip())
        phase = "Lobby"
        queue_id = 0
        equipment = []
        history_calls = []
        players = [{"cellId": i, "puuid": f"p{i}", "gameName": f"玩家{i}", "tagLine": "CN",
                    "championId": i+1} for i in range(5)]
        def packet(api, path):
            if path == "/lol-gameflow/v1/gameflow-phase":
                return phase
            if path == "/lol-gameflow/v1/session":
                return {"gameData": {"gameId": 42, "queueId": queue_id}}
            if path == "/lol-champ-select/v1/session":
                return {"localPlayerCellId": 0, "myTeam": players}
            if path.startswith("/lol-match-history/"):
                pid = path.split("/")[-2]
                history_calls.append(pid)
                if pid == "p0" and history_calls.count(pid) == 1:
                    response = requests.Response()
                    response.status_code = 503
                    raise requests.HTTPError(response=response)
                return {"games": [{"gameId": 99, "queueId": 2400, "participants": [{"puuid": pid, "win": True}]}]}
            if path.startswith("/lol-ranked/"):
                return {}
            if path == "/liveclientdata/allgamedata":
                return {"activePlayer": {"riotId": "玩家0#CN"}, "allPlayers": [
                    {"riotId": "玩家0#CN", "championId": 1, "items": [{"itemID": k} for k in equipment]}]}
            raise AssertionError(path)
        self.enterContext(patch("lcu_client.discover", return_value=(12345, "fixture")))
        self.enterContext(patch.object(LocalAPI, "get", new=packet))
        self.enterContext(patch("runtime.foreground_layout", return_value=layout))
        self.enterContext(patch("overlay_app.foreground_layout", return_value=layout))
        self.enterContext(patch("augment_scanner.ImageGrab.grab", side_effect=lambda **_: strip))
        self.enterContext(patch("overlay_app.load_settings", return_value=(0, False)))
        self.root = tk.Tk()
        errors = []
        self.root.report_callback_exception = lambda *args: errors.append(args)
        self.app = app = App(self.root, hotkeys=False)
        try:
            app.toggle_main()
            phase = "ChampSelect"
            self.pump(lambda: app.last_team[2] == 4)
            self.assertEqual(app.estimate_for(app.state.players[0]).status, "战绩暂不可用")
            self.pump(lambda: app.last_team[2] == 5)
            self.assertEqual(history_calls.count("p0"), 2)
            self.assertFalse(app.hidden)
            self.assertEqual(app.book.select(), str(app.team))
            self.assertEqual(len(app.team_tree.get_children()), 5)
            self.assertIn("已连接 LCU · 英雄选择 · 队列待定", app.status.get())
            self.assertIn(app.hero_name("1"), app.status.get())
            self.assertEqual(app.team_tree.item(app.team_tree.get_children()[0], "values")[0], "我 · 玩家0#CN")
            with tempfile.TemporaryDirectory() as folder:
                path = app.runtime.save_diagnostic(folder, app.state)
                with zipfile.ZipFile(path) as archive:
                    raw = archive.read("diagnostic.json").decode("utf8")
                report = json.loads(raw)
                self.assertTrue(report["lcu_connected"])
                draft = report["last_champ_select"]
                self.assertEqual((draft["seats"], draft["history_eligible"], draft["heroId"]), (5, 5, "1"))
                self.assertTrue(draft["self_found"])
                self.assertFalse(any(value in raw for value in ("玩家0", "p0", "fixture")))
            queue_id = 2400
            self.pump(lambda: "队列 2400" in app.status.get())
            phase = "InProgress"
            self.pump(lambda: len(app.overlay.drawn) == 4)
            self.assertEqual(app.book.select(), str(app.build))
            self.assertEqual(tuple(app.ids), (*DEMO_IDS, "1048"))
            equipment.append(4646)
            self.pump(lambda: app.state.items == ["4646"])
            self.assertIn("4646", app.rows_key[2])
            cards = rank_cards(app.ids, app.rows, app.data.augments)
            self.assertEqual(app.overlay.drawn, [(row.id, rank) for rank, row in cards])
            self.assertTrue(any("风暴狂涌" in short_reason(row) or "AP 爆发" in short_reason(row) for _, row in cards))
            canvas = app.overlay.canvas
            self.assertTrue(any("AP 爆发" in canvas.itemcget(item, "text") for item in canvas.find_withtag("badge")
                                if canvas.type(item) == "text"))
            strip = Image.new("RGB", strip.size, "#182a3b")
            self.pump(lambda: not app.ids and not app.overlay.canvas.find_withtag("badge"))
            self.assertEqual(errors, [])
        finally:
            app.close()

    def test_draft_history_and_hero_stay_live_during_slow_requests(self):
        players = [{"cellId": i, "puuid": f"slot-{i}", "gameName": f"玩家{i}", "tagLine": "CN",
                    "championId": i + 1} for i in range(5)]
        players[0]["championId"] = 0
        players[4].update(nameVisibilityType="HIDDEN")
        draft = {"gameId": "9001", "myTeam": players, "localPlayerCellId": 0, "benchChampions": [{"championId": 99}]}
        flow = {"gameData": {"gameId": 0, "queue": {"id": 2400, "gameMode": "KIWI", "mapId": 12}}}
        slow_champion, slow_history = threading.Event(), threading.Event()
        champion_started, history_started = threading.Event(), threading.Event()

        def packet(api, path):
            if path.endswith("/gameflow-phase"):
                return "ChampSelect"
            if path == "/lol-gameflow/v1/session":
                return flow
            if path == "/lol-champ-select/v1/session":
                return draft
            if path.endswith("/current-champion"):
                champion_started.set()
                slow_champion.wait(5)
                return {"championId": 22}
            if path.startswith("/lol-match-history/"):
                pid = path.split("/")[-2]
                if pid == "slot-1":
                    history_started.set()
                    slow_history.wait(5)
                if pid == "slot-4":
                    self.fail("An anonymized teammate was queried")
                return {"games": {"games": [{"gameId": 1, "queueId": "2400",
                                            "participants": [{"puuid": pid, "win": True}]}]}}
            return {}

        self.enterContext(patch("lcu_client.discover", return_value=(12345, "fixture")))
        self.enterContext(patch.object(LocalAPI, "get", new=packet))
        self.enterContext(patch("runtime.foreground_layout", return_value=None))
        self.enterContext(patch("overlay_app.foreground_layout", return_value=None))
        self.root = tk.Tk()
        self.app = app = App(self.root, hotkeys=False)
        try:
            self.pump(lambda: len(app.state.players) == 5 and app.last_team[2] == 3
                      and champion_started.is_set() and history_started.is_set(), timeout=4)
            key = app.state.match_key
            self.assertEqual((app.state.game_id, app.state.hero, app.state.bench), ("9001", "", ["99"]))
            time.sleep(.65)  # The current-champion response is slower than the former 450 ms deadline.
            slow_champion.set()
            self.pump(lambda: app.state.hero == "22")
            self.assertEqual(app.state.players[0].hero, "22")
            flow["gameData"]["gameId"] = 9002
            players[0]["championId"] = 99
            draft["benchChampions"] = [{"championId": 22}]
            self.pump(lambda: app.state.hero == "99" and app.state.bench == ["22"])
            self.assertEqual((app.state.game_id, app.state.match_key, app.last_team[2]), ("9002", key, 3))
            slow_history.set()
            self.pump(lambda: app.last_team[2] == 4)
            ally = app.state.players[1]
            row = app.team_tree.item(app.team_tree.get_children()[1], "values")
            self.assertEqual(row[2], str(app.histories[app.state.history_key(ally)].score))
            self.assertEqual(app.estimate_for(app.state.players[4]).status, "战绩隐藏")
        finally:
            slow_champion.set()
            slow_history.set()
            app.close()

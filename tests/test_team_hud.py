import gc
from dataclasses import replace
from pathlib import Path
import tempfile
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from augment_scanner import GameLayout, enable_dpi
from bench_sniper import Seat
from card_overlay import PASSIVE, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, style, user32
from lcu_client import Player, State
from mmr_estimator import Estimate
from overlay_app import App
from team_hud import dock, foreground_team, preferences
from ui_theme import AK_YELLOW


class WindowTests(unittest.TestCase):
    def setUp(self):
        u = self.u = self.enterContext(patch("team_hud.user32"))
        u.GetForegroundWindow.return_value = 17
        u.IsWindowVisible.return_value = True
        u.IsIconic.return_value = False
        u.GetWindowThreadProcessId.side_effect = lambda hwnd, pid: setattr(pid._obj, "value", 22)
        u.GetClassNameW.side_effect = lambda hwnd, buf, size: setattr(buf, "value", "RCLIENT")

        def rect(hwnd, pointer):
            pointer._obj.right, pointer._obj.bottom = 1280, 720
            return True

        def origin(hwnd, pointer):
            pointer._obj.x, pointer._obj.y = -1320, 104
            return True

        u.GetClientRect.side_effect = rect
        u.ClientToScreen.side_effect = origin
        self.image = self.enterContext(patch("team_hud._game_image", return_value="leagueclientux.exe"))

    def test_foreground_and_restricted_client(self):
        expected = (17, GameLayout(-1320, 104, 1280, 720))
        self.assertEqual(foreground_team(True), expected)
        self.assertIsNone(foreground_team(False))
        self.image.return_value = ""
        self.assertEqual(foreground_team(True), expected)
        self.image.return_value = "chrome.exe"
        self.assertIsNone(foreground_team(True))
        self.image.return_value = "league of legends.exe"
        self.assertEqual(foreground_team(False), expected)
        self.assertIsNone(foreground_team(True))

    def test_hud_focus_requires_visible_non_minimized_owner(self):
        self.assertIsNone(foreground_team(True, 17))
        self.assertEqual(foreground_team(True, 17, 13)[0], 13)
        self.u.IsIconic.return_value = True
        self.assertIsNone(foreground_team(True, 17, 13))
        self.u.IsIconic.return_value = False
        self.u.IsWindowVisible.return_value = False
        self.assertIsNone(foreground_team(True, 17, 13))
        self.u.GetForegroundWindow.return_value = None
        self.assertIsNone(foreground_team(True, 17, 13))

    def test_outside_inside_and_work_area_edges(self):
        area, size = (-2560, 0, 0, 1400), (474, 290)
        client = GameLayout(-2080, 200, 1600, 900)
        self.assertEqual(dock(client, area, size), (-474, 272))
        inner = dock(replace(client, left=-1600), area, size)
        self.assertEqual(inner, (-482, 272))
        self.assertLess(inner[1]+size[1], client.top+client.height*.7)
        self.assertEqual(dock(client, area, size, (-5000, 9000)), (-2560, 1110))
        self.assertLess(dock(client, area, size, outside=False)[0], -480)


def texts(hud):
    c = hud.canvas
    return [c.itemcget(i, "text") for i in c.find_all() if c.type(i) == "text"]


class TeamGuiTests(unittest.TestCase):
    def setUp(self):
        enable_dpi()
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("overlay_app.SETTINGS", self.folder/"settings.json"))
        self.enterContext(patch("runtime.process_integrity", return_value=0x1000))
        self.enterContext(patch("overlay_app.local_low_folder", return_value=self.folder/"Low"))
        self.client = GameLayout(480, 240, 1600, 900)
        self.front = self.enterContext(patch("team_hud.foreground_team", return_value=(123, self.client)))
        self.enterContext(patch("team_hud.work_area", return_value=SimpleNamespace(
            left=0, top=0, right=2560, bottom=1400)))
        self.root = tk.Tk()
        self.app = App(self.root, monitor=False, hotkeys=False)
        self.root.update()
        self.hud = self.app.team_hud
        self.draft = State("ChampSelect", 2400, game_id="one", bench=["22"], players=[
            Player(0, "玩家", "1", True, "me"), Player(1, "队友", "45", False, "ally"),
            Player(2, "匿名队友", "99", hidden=True)])

    def tearDown(self):
        self.app.close()
        self.hud = self.app = self.root = None
        gc.collect()

    def test_passive_surfaces_follow_focus_without_main(self):
        a, h = self.app, self.hud
        a.toggle_main()
        a.accept_state(self.draft)
        self.root.update()
        self.assertTrue(a.hidden and h.win.winfo_ismapped() and h.body.win.winfo_ismapped())
        self.assertGreaterEqual(h.position[0], 2080)
        self.assertLessEqual(h.position[0]+h.width, 2560)
        flags = WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
        self.assertEqual(style(h.win) & flags, flags)
        self.assertEqual(style(h.body.win) & PASSIVE, PASSIVE)
        self.front.return_value = None
        h.sync()
        self.assertFalse(h.visible or h.body.visible)
        self.front.return_value = (123, replace(self.client, left=960))
        h.sync()
        self.assertTrue(h.visible and h.body.visible)
        self.assertLess(h.position[0]+h.width, 2560)

    def test_progressive_history_bench_and_hidden(self):
        a, h = self.app, self.hud
        a.accept_state(self.draft)
        self.assertEqual(texts(h.body).count("查询中…"), 2)
        self.assertIn("战绩隐藏", texts(h.body))
        self.assertIn("匿名队友", texts(h.body))
        a.runtime.events.put(("history", ("one", 0, "me"), Estimate(2500, 25, 18, 3, "")))
        self.root.after_cancel(a.timer)
        a.tick()
        self.assertIn("1/5", " ".join(texts(h)))
        self.assertIn("72%", texts(h.body))
        self.assertIn("25局 · 3连胜", texts(h.body))
        self.assertIn("查询中…", texts(h.body))
        a.histories[("one", 1, "ally")] = Estimate()
        a.bench.config = replace(a.bench.config, wishlist=("51",))
        a.bench.seat = Seat("one", "1", ("51", "22"))
        h.sync()
        self.assertIn("零样本", texts(h.body))
        c = h.body.canvas
        self.assertTrue(any(c.itemcget(i, "fill") == AK_YELLOW and
                            c.itemcget(i, "text") == "★"+a.hero_name("51")
                            for i in c.find_all() if c.type(i) == "text"))
        a.bench.seat = Seat("old", "1", ("51",))
        h.sync()
        self.assertNotIn("★", "".join(texts(h.body)))

    def test_alt_t_across_game_and_reset(self):
        a, h = self.app, self.hud
        a.accept_state(self.draft)
        self.assertTrue(h.visible)
        h.toggle()
        a.accept_state(self.draft)
        self.assertFalse(h.visible)
        h.toggle()
        self.assertTrue(h.visible)
        a.histories[("one", 0, "me")] = Estimate(2010, 12, 5, -2, "")
        a.accept_state(State("GameStart", 2400, game_id="one"))
        self.assertFalse(h.visible or h.body.visible)
        h.toggle()
        self.assertFalse(self.front.call_args.args[0])
        self.assertIn("2010", texts(h.body))
        a.accept_state(State("InProgress", 2400, game_id="one"))
        self.assertTrue(h.visible)
        h.toggle()
        self.assertFalse(h.visible)
        h.toggle()
        a.accept_state(State("EndOfGame"))
        self.assertFalse(h.visible or h.requested or a.histories)
        h.toggle()
        self.assertFalse(h.visible)
        a.accept_state(replace(self.draft, game_id="two"))
        self.assertTrue(h.visible)
        self.assertNotIn("2010", texts(h.body))

    def test_queue_opt_in_and_auto_setting(self):
        a, h = self.app, self.hud
        for queue in (450, 420, 1090):
            a.accept_state(replace(self.draft, queue=queue))
            h.toggle()
            self.assertFalse(h.visible)
        a.allow.set(True)
        a.auto_team.set(False)
        a.accept_state(replace(self.draft, queue=450))
        self.assertFalse(h.visible)
        h.toggle()
        self.assertTrue(h.visible)
        a.team_changed()
        self.assertFalse(h.visible)
        self.assertEqual(preferences(a.settings_path), (False, {}))
        a.auto_team.set(True)
        a.team_changed()
        self.assertTrue(h.visible)

    def test_drag_and_low_integrity_preferences(self):
        a, h = self.app, self.hud
        a.accept_state(self.draft)
        h.start(SimpleNamespace(x_root=2150, y_root=330))
        h.move(SimpleNamespace(x_root=2040, y_root=382))
        h.release(None)
        self.assertEqual(a.settings_path, self.folder/"Low/ARAMMayhemHelper/settings.json")
        self.assertEqual(preferences(a.settings_path), (True, {"draft": (-110, 52)}))
        self.front.return_value = (123, replace(self.client, top=180))
        h.sync()
        self.assertEqual(h.position, (h.base[0]-110, h.base[1]+52))
        self.assertFalse((self.folder/"settings.json").exists())

    def test_demo_controls_and_exit(self):
        a, h = self.app, self.hud
        a.auto_team.set(False)
        before = user32.GetForegroundWindow()
        a.demo_team()
        self.root.update()
        self.assertEqual(before, user32.GetForegroundWindow())
        self.assertTrue(h.visible and h.body.visible)
        self.assertIn("2138", " ".join(texts(h)))
        self.assertIn("4/5", " ".join(texts(h)))
        self.assertIn("我 · 小橘", texts(h.body))
        for tag, visible, expanded in (("fold", True, False), ("fold", True, True), ("close", False, False)):
            x, y, r, b = h.canvas.bbox(tag)
            for event in ("<Motion>", "<Button-1>", "<ButtonRelease-1>"):
                h.canvas.event_generate(event, x=(x+r)//2, y=(y+b)//2)
            self.root.update()
            self.assertEqual((h.visible, h.body.visible), (visible, expanded))
        h.toggle()
        self.assertTrue(h.visible)
        a.go_live()
        self.assertFalse(h.visible or h.body.visible)

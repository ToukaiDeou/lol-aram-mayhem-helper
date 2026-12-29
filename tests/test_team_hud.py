import gc
from dataclasses import replace
from pathlib import Path
import tempfile
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from augment_scanner import GameLayout, enable_dpi
from card_overlay import KEY, PASSIVE, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TOPMOST, style, user32
from lcu_client import Player, State, select_state
from mmr_estimator import Estimate
from overlay_app import App
from team_hud import SELF_INK, dock, draft_boxes, foreground_team, preferences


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


    def test_client_relative_safe_bands(self):
        for w in (1024, 1280, 1600, 1920, 2560):
            h = w*9//16
            summary, seats = draft_boxes(w, h)
            self.assertEqual(len(seats), 5)
            self.assertGreater(summary[1], round(77*h/900))
            self.assertLess(summary[3], round(118*h/900))
            for i, (x, y, right, bottom) in enumerate(seats):
                with self.subTest(w=w, seat=i):
                    self.assertEqual(x, summary[0])
                    self.assertEqual(x, round(158*w/1600))
                    self.assertGreater(x, round(148*w/1600))
                    self.assertLessEqual(right, round(354*w/1600))
                    self.assertGreater(y, round((188+100*i)*h/900))
                    self.assertLess(bottom, round((218+100*i)*h/900))
                    self.assertGreaterEqual(bottom-y, 14)
                    self.assertLess(bottom, h)


def texts(hud, tag="all"):
    c = hud.canvas
    return [c.itemcget(i, "text") for i in c.find_withtag(tag) if c.type(i) == "text" and "shadow" not in c.gettags(i)]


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
        before = user32.GetForegroundWindow()
        a.accept_state(self.draft)
        self.root.update()
        d = h.draft
        self.assertTrue(a.hidden and d.win.winfo_ismapped())
        self.assertFalse(h.game.win.winfo_ismapped() or h.game.body.win.winfo_ismapped())
        self.assertTrue(d.win.overrideredirect())
        self.assertEqual(str(d.win.attributes("-transparentcolor")), KEY)
        self.assertEqual(user32.GetForegroundWindow(), before)
        self.assertEqual(style(d.win) & PASSIVE, PASSIVE)
        self.front.return_value = None
        h.sync()
        self.assertFalse(h.visible)
        self.front.return_value = (123, replace(self.client, left=960))
        h.sync()
        self.root.update()
        self.assertEqual(d.win.winfo_rootx(), 960)
        self.assertEqual(style(d.win) & (PASSIVE | WS_EX_TOPMOST), PASSIVE | WS_EX_TOPMOST)

    def test_follow_move_resize_and_negative_monitor(self):
        self.app.accept_state(self.draft)
        h, d = self.hud, self.hud.draft
        for width in (1280, 1600, 1920):
            client = GameLayout(-width, 87, width, width*9//16)
            self.front.return_value = (123, client)
            h.sync()
            self.root.update()
            self.assertEqual((d.win.winfo_rootx(), d.win.winfo_rooty()), (-width, 87))
            self.assertEqual((d.win.winfo_width(), d.win.winfo_height()), (width, client.height))
            summary, seats = draft_boxes(width, client.height)
            for tag, (x, y, _, b) in [("summary", summary), *[(f"seat{i}", box) for i, box in enumerate(seats)]]:
                items = d.canvas.find_withtag(tag)
                self.assertTrue(all(d.canvas.type(i) == "text" for i in items))
                first = next(i for i in items if "shadow" not in d.canvas.gettags(i))
                self.assertEqual(d.canvas.coords(first), [x, (y+b)//2])
            ids = d.canvas.find_all()
            self.front.return_value = (123, replace(client, left=0))
            h.sync()
            self.assertEqual(d.canvas.find_all(), ids)

    def test_longest_stats_fit_real_canvas(self):
        a, h = self.app, self.hud
        a.accept_state(self.draft)
        a.histories[("one", 0, "me")] = Estimate(2950, 40, 40, 40, "")
        c = h.draft.canvas
        for w in (1024, 1280, 1600, 1920):
            height = w*9//16
            self.front.return_value = (123, GameLayout(0, 0, w, height))
            h.sync()
            summary, seats = draft_boxes(w, height)
            for tag, box in [("summary", summary), *[(f"seat{i}", b) for i, b in enumerate(seats)]]:
                for item in c.find_withtag(tag):
                    self.assertEqual(c.type(item), "text")
                    l, t, r, b = c.bbox(item)
                    # Tk includes a one-pixel bearing on both sides of the ink.
                    shadow = "shadow" in c.gettags(item)
                    self.assertTrue(box[0]-1-shadow <= l < r <= box[2]
                                    and box[1]-shadow <= t < b <= box[3]+2*shadow,
                                    (w, tag, box, c.bbox(item)))
            self.assertIn("40连胜", "".join(texts(h.draft, "seat0")))

    def test_progressive_history_and_hidden(self):
        a, h = self.app, self.hud
        a.accept_state(self.draft)
        self.assertEqual(texts(h.draft).count("查询中…"), 2)
        self.assertIn("战绩隐藏", texts(h.draft, "seat2"))
        self.assertNotIn("匿名队友", texts(h.draft))
        fixed = h.draft.canvas.find_withtag("seat1")
        a.runtime.events.put(("history", ("one", 0, "me"), Estimate(2500, 25, 18, 3, "")))
        self.root.after_cancel(a.timer)
        a.tick()
        self.assertIn("1/5", "".join(texts(h.draft, "summary")))
        self.assertEqual("".join(texts(h.draft, "seat0")), "2500 高分 · 72% · 25局 3连胜")
        self.assertEqual(fixed, h.draft.canvas.find_withtag("seat1"))
        a.histories[("one", 1, "ally")] = Estimate()
        h.sync()
        self.assertEqual(texts(h.draft, "seat1"), ["零样本"])

    def test_myteam_order_is_independent_of_cell_and_lookup_order(self):
        cells = (8, 6, 9, 5, 7)
        team = [dict(cellId=n, puuid=f"p{n}", championId=1) for n in cells]
        draft = select_state({"gameData": {"gameId": 9, "queue": {"id": 2400}}},
                             {"localPlayerCellId": 5, "myTeam": team})
        self.app.accept_state(draft)
        d = self.hud.draft
        for i in (2, 4, 1, 0, 3):
            ids = [d.canvas.find_withtag(f"seat{j}") for j in range(5)]
            cell = cells[i]
            self.app.histories[(draft.match_key, cell, f"p{cell}")] = Estimate(2100+cell, 12, 5, -2)
            self.hud.sync()
            self.assertEqual([j for j in range(5) if d.canvas.find_withtag(f"seat{j}") != ids[j]], [i])
            self.assertIn(f"{2100+cell} 中分", texts(d, f"seat{i}"))
        self.assertIn("2连败", "".join(texts(d, "seat3")))
        for i in range(5):
            colors = [d.canvas.itemcget(item, "fill") for item in d.canvas.find_withtag(f"seat{i}")]
            self.assertEqual(SELF_INK in colors, i == 3)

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
        self.assertFalse(h.visible or h.game.body.visible)
        h.toggle()
        self.assertFalse(self.front.call_args.args[0])
        self.assertFalse(h.draft.visible)
        self.assertIn("2010", texts(h.game.body))
        flags = WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
        self.assertEqual(style(h.game.win) & flags, flags)
        self.assertEqual(style(h.game.body.win) & PASSIVE, PASSIVE)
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
        self.assertNotIn("2010", "".join(texts(h.draft)))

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
        a.accept_state(State("GameStart", 2400, game_id="one"))
        h.toggle()
        h = h.game
        h.start(SimpleNamespace(x_root=2150, y_root=330))
        h.move(SimpleNamespace(x_root=2040, y_root=382))
        h.release(None)
        self.assertEqual(a.settings_path, self.folder/"Low/ARAMMayhemHelper/settings.json")
        self.assertEqual(preferences(a.settings_path), (True, {"game": (-110, 52)}))
        self.front.return_value = (123, replace(self.client, top=180))
        a.team_hud.sync()
        self.assertEqual(h.position, (h.base[0]-110, h.base[1]+52))
        self.assertFalse((self.folder/"settings.json").exists())

    def test_demo_controls_and_exit(self):
        a, h = self.app, self.hud
        a.auto_team.set(False)
        before = user32.GetForegroundWindow()
        a.demo_team()
        self.root.update()
        self.assertEqual(before, user32.GetForegroundWindow())
        self.assertTrue(h.draft.visible)
        self.assertFalse(h.game.visible)
        self.assertIn("2138", "".join(texts(h.draft, "summary")))
        self.assertIn("4/5", "".join(texts(h.draft, "summary")))
        self.assertIn("小橘", texts(h.draft))
        self.assertIn("2480 高分", texts(h.draft, "seat0"))
        self.assertIn("战绩隐藏", texts(h.draft, "seat4"))
        self.assertTrue(h.draft.layered)
        self.assertEqual(h.draft.render_frame().size, (h.draft.width, h.draft.height))
        h.toggle()
        self.assertFalse(h.visible)
        h.toggle()
        self.assertTrue(h.visible)
        a.go_live()
        self.assertFalse(h.visible or h.game.body.visible)

    def test_game_controls(self):
        self.app.accept_state(self.draft)
        self.app.accept_state(State("InProgress", 2400, game_id="one"))
        self.hud.toggle()
        h = self.hud.game
        self.root.update()
        for tag, visible, expanded in (("fold", True, False), ("fold", True, True), ("close", False, False)):
            x, y, r, b = h.canvas.bbox(tag)
            for event in ("<Motion>", "<Button-1>", "<ButtonRelease-1>"):
                h.canvas.event_generate(event, x=(x+r)//2, y=(y+b)//2)
            self.root.update()
            self.assertEqual((h.visible, h.body.visible), (visible, expanded))

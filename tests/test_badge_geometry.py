import ctypes
from ctypes import wintypes
from dataclasses import replace
from itertools import combinations, product
import tkinter as tk
import unittest
from unittest.mock import patch

from augment_scanner import GameLayout, enable_dpi
from card_overlay import CardOverlay, PASSIVE, WS_EX_TOPMOST, handle, set_passive, style, user32
from recommender import Row, rank_cards


RESOLUTIONS = ((1920, 1080), (2560, 1440), (3840, 2160))
CENTERS = {3: (.3164, .5039, .6875), 4: (.212, .404, .596, .788)}


class BadgeGeometryTests(unittest.TestCase):
    def setUp(self):
        enable_dpi()
        self.root = tk.Tk()
        self.addCleanup(self.root.destroy)
        self.entry = tk.Entry(self.root)
        self.entry.pack()
        self.root.update()
        self.overlay = CardOverlay(self.root)
        self.canvas = self.overlay.canvas

    def items_by_card(self):
        groups = []
        for item in self.canvas.find_withtag("badge"):
            if self.canvas.type(item) == "rectangle":
                groups.append((self.canvas.coords(item), []))
            elif self.canvas.type(item) == "text":
                groups[-1][1].append(item)
        return groups

    def assert_slot(self, group, title, center, layout, offset):
        (left, top, right, bottom), items = group
        self.assertAlmostEqual((left+right)/2, center, delta=1)
        x0, y0, x1, y1 = title
        self.assertAlmostEqual((x0+x1)/2, center, delta=2)
        self.assertLess(y0, .396*layout.height)
        self.assertGreater(y1, .396*layout.height)
        self.assertLess(y1, top)
        self.assertLess(bottom, layout.height)
        self.assertGreater(left, 0)
        self.assertLess(right, layout.width)
        anchor = int(.745*layout.height)+offset
        self.assertLessEqual(top, anchor)
        if offset <= 0:
            self.assertEqual(top, anchor)
        bounds = [self.canvas.bbox(i) for i in items]
        for l, t, r, b in bounds:
            self.assertTrue(left < l < r < right and top < t < b < bottom, (bounds, group))
        for a, b in combinations(bounds, 2):
            self.assertTrue(a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1], (a, b))

    def test_physical_windows_text_bounds_and_slots(self):
        long_name = "升级：沃格勒特的巫师帽" * 3
        reason = "属性推断 · AP 爆发、技能急速、攻速特效契合" * 3
        first = Row("a", long_name, "gold", 7, 1., .501, .125, True, 0, 0, "S+", reason)
        second = replace(first, id="c", name="珠光护手", low=False, games=200)
        catalog = {r.id: {"name": r.name, "rarity": r.rarity} for r in (first, second)}
        catalog["b"] = {"name": "灵巧", "rarity": "gold"}
        baseline = {}
        cases = product((96/72, 144/72, 192/72), RESOLUTIONS, (3, 4), (-180, 0, 180))
        for scaling, (width, height), count, offset in cases:
            with self.subTest(size=(width, height), cards=count, scaling=scaling, offset=offset):
                self.root.tk.call("tk", "scaling", scaling)
                layout = GameLayout((self.root.winfo_screenwidth()-width)//2,
                                    self.root.winfo_screenheight()-height, width, height)
                ids = ("a", None, "b", "c")[:count]
                self.overlay.calibration(layout, count, offset)
                preview = [self.canvas.coords(i) for i in self.canvas.find_all()
                           if self.canvas.type(i) == "rectangle"]
                self.overlay.badges(layout, rank_cards(ids, [first, second], catalog), offset)
                self.root.update()
                self.assertEqual((self.canvas.winfo_width(), self.canvas.winfo_height()), (width, height))
                origin = wintypes.POINT()
                self.assertTrue(user32.ClientToScreen(handle(self.overlay.win), ctypes.byref(origin)))
                self.assertEqual((origin.x, origin.y), (layout.left, layout.top))
                groups = self.items_by_card()
                boxes = [rect for rect, _ in groups]
                self.assertEqual(len(boxes), count)
                self.assertEqual(boxes, preview[1::2])
                self.assertEqual(boxes, baseline.setdefault((width, count, offset), boxes))
                for a, b in zip(boxes, boxes[1:]):
                    self.assertLess(a[2], b[0])
                for group, title, cx in zip(groups, preview[::2], CENTERS[count]):
                    self.assert_slot(group, title, width*cx, layout, offset)
                labels = [[self.canvas.itemcget(i, "text") for i in items] for _, items in groups]
                self.assertIn("★ 首选推荐", labels[0])
                self.assertTrue(labels[0][1].endswith("…  S+"), labels[0])
                self.assertIn("胜率 100.0% (+50.1pp)", labels[0])
                self.assertIn("选取率 12.5%  ·  低样本", labels[0])
                self.assertTrue(labels[0][-1].endswith("…"))
                self.assertEqual(labels[1], ["—", "标题待识别"])
                self.assertIn("选取率 —", labels[2])
                self.assertIn("胜率 —", labels[2])
                if count == 4:
                    self.assertIn("#2", labels[3])
                    self.assertIn("珠光护手  S+", labels[3])
                    self.assertIn("选取率 12.5%", labels[3])

    def test_unrecognized_hero_has_no_low_sample_warning(self):
        cards = rank_cards(("b", None, None), [], {"b": {"name": "灵巧", "rarity": "gold"}}, hero_known=False)
        self.overlay.badges(GameLayout(0, 0, 1920, 1080), cards)
        labels = [self.canvas.itemcget(i, "text") for i in self.items_by_card()[0][1]]
        self.assertTrue(any("未识别" in label for label in labels))
        self.assertIn("选取率 —", labels)
        self.assertFalse(any("低样本" in label for label in labels))

    def test_opaque_badge_passes_native_hit_to_underlying_window(self):
        layout = GameLayout(0, self.root.winfo_screenheight()-1080, 1920, 1080)
        x, y = layout.anchors(3)[0]
        point = wintypes.POINT(x, y+32)
        user32.WindowFromPoint.argtypes = [wintypes.POINT]
        user32.WindowFromPoint.restype = wintypes.HWND
        def target():
            return user32.GetAncestor(user32.WindowFromPoint(point), 2)

        self.root.attributes("-topmost", True)
        user32.SetWindowPos(handle(self.root), -1, x-70, y-36, 160, 140, 0x10)
        self.root.update()
        host = handle(self.root).value
        if target() != host:
            self.skipTest("test window is not exposed on the input desktop")
        self.overlay.badges(layout, [(None, None)]*3)
        # Put the painted HUD above the host even when the host is the active panel.
        user32.SetWindowPos(handle(self.overlay.win), -1, 0, 0, 0, 0, 0x13)
        self.root.update()
        self.assertEqual(target(), host)

    def test_passive_restack_preserves_focus_and_geometry(self):
        game = handle(self.root).value
        self.entry.focus_force()
        self.root.update()
        foreground, focus = user32.GetForegroundWindow(), user32.GetFocus()
        self.assertTrue(focus)
        self.root.attributes("-topmost", True)
        layout = GameLayout(20, 30, 1920, 1080)
        self.overlay.badges(layout, [(None, None)]*3)
        self.root.update()
        hud = handle(self.overlay.win).value
        self.assertEqual(style(self.overlay.win) & PASSIVE, PASSIVE)
        self.assertTrue(style(self.overlay.win) & WS_EX_TOPMOST)
        # A GUI test runner may lack permission to take desktop foreground.
        # Only substitute that identity. Window order, focus and placement are native.
        self.assertTrue(user32.SetWindowPos(game, -1, 0, 0, 0, 0, 0x13))
        with patch.object(user32, "GetForegroundWindow", return_value=game):
            self.overlay.ensure_above_game(hud)  # stale caller
            self.assertNotEqual(user32.GetWindow(game, 3), hud)
            self.overlay.ensure_above_game(game)
            self.assertEqual(user32.GetWindow(game, 3), hud)
            with patch.object(user32, "SetWindowPos") as move:
                self.overlay.ensure_above_game(game)
                move.assert_not_called()
            self.overlay.badges(layout, [(None, None)]*3)  # active control panel
            self.assertEqual(user32.GetWindow(game, 2), hud)  # GW_HWNDNEXT
        self.overlay.clear()
        self.root.update()
        self.assertEqual(user32.GetFocus(), focus)
        self.assertEqual(user32.GetForegroundWindow(), foreground)
        self.assertEqual((self.canvas.winfo_width(), self.canvas.winfo_height()), (1, 1))
        initial = style(self.root)
        set_passive(self.root)
        set_passive(self.root)
        set_passive(self.root, False)
        self.assertEqual(style(self.root), initial)

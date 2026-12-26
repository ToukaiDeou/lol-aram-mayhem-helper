"""Synthetic shop scenes, including the proportions of the two CN captures."""
import ctypes
import json
import time
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

import numpy as np
from PIL import Image, ImageDraw

from augment_scanner import GameLayout, foreground_layout
from demo_scene import scene
from lcu_client import State
from runtime import Runtime
from shop import Debounce, Evidence, capture_shop, shop_evidence, shop_visible, tab_down
from shop_capture import capture_rgb


def battlefield():
    noise = np.random.default_rng(42).integers(40, 220, (360, 640, 3), dtype=np.uint8)
    return Image.fromarray(noise)


def panel(page="all", pos=(46, 30), size=(372, 244), color="#0a1720"):
    frame = battlefield()
    box = Image.new("RGB", (372, 244), color)
    draw = ImageDraw.Draw(box)
    gold = "#ae945a"
    draw.rectangle((0, 0, 371, 243), outline=gold)
    if page != "blank":
        draw.rectangle((31, 21, 235, 32), outline=gold)
        if page not in ("cards", "sets"):
            draw.line((238, 1, 238, 241), fill=gold)
    if page == "cards":
        for x in (35, 101, 167):
            draw.rectangle((x, 52, x+62, 187), outline="#688891")
            draw.rectangle((x+16, 75, x+44, 103), fill="#c05123")
    if page in ("all", "sets", "one", "detail"):
        for i in range({"one": 1, "sets": 5}.get(page, 42)):
            x, y = 36+i%9*21, 55+i//9*26
            draw.rectangle((x, y, x+14, y+14), fill=("#cd7423", "#276fba", "#a53474")[i%3])
    if page == "detail":
        draw.rectangle((288, 41, 305, 58), fill="#cd7423")
        draw.rectangle((256, 90, 346, 91), fill="#327498")
    w, h = size
    frame.paste(box.resize(size), pos)
    if page == "detail":
        x, y = pos
        ImageDraw.Draw(frame).rectangle((x+w-90, y+h//2, x+w+145, y+h//2+42),
                                        fill="#090c0f", outline=gold)
    return frame


def scoreboard(alpha=255, *, headers=True, rules=True, divider=True, dark=False, scale=1):
    # Ten portraits, spells, hexes and equipment. Only the title spans the
    # panel. Even the two halves of each player separator together cover <70%.
    frame = Image.new("RGB", (640, 360), "#263242") if dark else battlefield()
    board = Image.new("RGBA", (460, 252), (8, 19, 32, alpha))
    draw = ImageDraw.Draw(board)
    trim = "#968655"
    draw.rectangle((0, 0, 459, 251), outline=trim)
    draw.line((7, 25, 452, 25), fill=trim)
    if divider:
        draw.line((230, 25, 230, 244), fill=trim)
    for team in range(2):
        def rect(x, y, w, h, color):
            x = 460-x-w if team else x
            draw.rectangle((x, y, x+w-1, y+h-1), fill=color)
        if headers:
            rect(16, 9, 192, 5, ("#2795de", "#d44a3d")[team])
        for i in range(5):
            y = 30+i*43
            if rules:
                rect(12, y, 66, 1, trim)
                rect(109, y, 82, 1, trim)
            rect(10, y+8, 25, 25, "#7a429e")
            for k in range(2):
                rect(39, y+8+13*k, 10, 10, ("#408ed3", "#daa23e")[k])
            for k in range(3):
                rect(54+k*10, y+19, 7, 7, "#5dadc5")
            rect(56, y+10, 28, 2, "#a9b7b9")
            for j in range(6):
                rect(102+j*19, y+12, 15, 15, ("#cd7423", "#276fba", "#a53474")[(i+j+team)%3])
    board = board.resize((round(460*scale), round(252*scale)))
    frame.paste(board, ((640-board.width)//2, (360-board.height)//2), board)
    return frame


class VisualEvidence(unittest.TestCase):
    def test_pages_dpi_scales_and_warm_filter(self):
        for width in (1920, 2560, 3840):
            for page in ("all", "cards", "sets", "one", "empty", "detail"):
                for color in ("#0a1720", "#2e241c", "#282828"):
                    with self.subTest(width=width, page=page, color=color):
                        im = panel(page, color=color).resize((width, width*9//16))
                        result = shop_evidence(im)
                        self.assertTrue(result.detected, result)

        dim = panel("cards", color="#2e241c")
        ImageDraw.Draw(dim).rectangle((77, 51, 281, 62), outline="#393027")
        self.assertTrue(shop_visible(dim))

    def test_drag_across_screen_and_resize_while_tracking(self):
        d = Debounce()
        for i in range(18):
            w, h = 418-12*i, 272-8*i
            x, y = round((640-w)*i/17), round((360-h)*i/17)
            result = shop_evidence(panel("cards", (x, y), (w, h)), d.box)
            self.assertTrue(d.observe(result), result)
            self.assertLess(abs(result.box[0]-x)+abs(result.box[1]-y), 12)

    def test_opaque_tooltip_empty_search_and_tab_transitions(self):
        d = Debounce()
        for page in ["cards"]*2 + ["detail", "sets", "one", "empty"]:
            d.observe(shop_evidence(panel(page), d.box))
        self.assertTrue(d.open)
        for i in range(12):
            im = panel("blank", (46+i*9, 30))
            ImageDraw.Draw(im).rectangle((156+i*9, 38, 408+i*9, 215), fill="#10151a", outline="#917539")
            self.assertTrue(d.observe(shop_evidence(im, d.box)))
        self.assertEqual([d.observe(shop_evidence(battlefield(), d.box)) for _ in range(2)], [True, False])
        self.assertIsNone(d.box)

    def test_sidebar_is_excluded_in_screen_coordinates(self):
        im = panel("cards")
        old = shop_evidence(im).box
        ImageDraw.Draw(im).rectangle((107, 30, 197, 203), fill="white")
        layout = GameLayout(-1920, 50, 1920, 1080)
        with patch("shop.capture_rgb", return_value=np.asarray(im)):
            result = capture_shop(layout, old, (-1599, 140, -1326, 662))
        self.assertTrue(result.keep)
        self.assertGreater(result.dark, .9)
        self.assertFalse(shop_evidence(panel(), exclude=(46, 30, 418, 274)).detected)

    def test_large_item_detail_over_death_screen(self):
        # The recap, shop and large tooltip merge into a single dark component.
        im = Image.new("RGB", (640, 360), "#263242")
        im.paste(panel("all").crop((46,30,418,274)), (74,49))
        draw = ImageDraw.Draw(im)
        draw.rectangle((0, 0, 79, 146), fill="#101923", outline="#b69b56")
        draw.rectangle((374, 110, 612, 232), fill="#090c0f", outline="#b69b56")
        for y in (137, 216):
            draw.line((378, y, 606, y), fill="#b69b56")
        result = shop_evidence(im)
        self.assertTrue(result.detected, result)
        self.assertLess(abs(result.box[0]-74)+abs(result.box[1]-49), 10)
        self.assertLess(abs(result.box[2]-372), 15)
        for x in (38, 141, 285, 375, 542):
            result = shop_evidence(im, result.box, exclude=(x, 25, x+96, 243))
            self.assertTrue(result.detected or result.keep, result)
            self.assertLess(abs(result.box[0]-74)+abs(result.box[1]-49), 10)

    def test_battle_death_and_ice_map(self):
        for im in (battlefield(), battlefield().convert("L").convert("RGB"),
                   Image.new("RGB", (640,360), "#bbdbff"), panel("blank")):
            self.assertFalse(shop_visible(im))

    def test_scoreboard_and_escape_menu(self):
        for alpha in (155, 205, 255):
            board = battlefield()
            draw = ImageDraw.Draw(board, "RGBA")
            draw.rectangle((90, 54, 550, 305), fill=(9, 17, 24, alpha))
            for i in range(10):
                y = 75+i*22
                draw.line((90, y, 550, y), fill="#6a7257")
                for j in range(6):
                    draw.rectangle((260+j*22, y+2, 274+j*22, y+16), fill="#cb7713")
            self.assertFalse(shop_visible(board))
        esc = panel("blank")
        draw = ImageDraw.Draw(esc)
        draw.line((120, 30, 120, 274), fill="#847959")
        draw.line((46, 66, 418, 66), fill="#847959")
        for i in range(6):
            draw.rectangle((170, 86+i*26, 360, 94+i*26), outline="#758780")
        self.assertFalse(shop_visible(esc))

    def test_repeated_card_borders_do_not_veto_outer_shop(self):
        im = panel("cards")
        draw = ImageDraw.Draw(im)
        for y in range(85, 220, 29):
            draw.line((81, y, 274, y), fill="#ae945a")
        self.assertTrue(shop_evidence(im).strong)

    def test_persistent_scoreboard_interrupted_rows(self):
        for alpha in (170, 223, 255):
            for scale in (.65, .72, .8, .86, .92, 1, 1.05, 1.12, 1.18, 1.22, 1.33):
                for dark in (False, True):
                    for headers, rules, divider in ((True, True, True), (False, True, False),
                                                    (True, False, False), (False, False, True)):
                        with self.subTest(alpha=alpha, scale=scale, dark=dark, headers=headers,
                                          rules=rules, divider=divider):
                            board = scoreboard(alpha, scale=scale, dark=dark, headers=headers,
                                               rules=rules, divider=divider)
                            sample = shop_evidence(board)
                            self.assertFalse(sample.detected, sample)
                            self.assertFalse(sample.strong)

    def test_scoreboard_replaces_shop(self):
        d = Debounce()
        self.assertTrue(d.observe(shop_evidence(panel())))
        for expected in (True, False):
            sample = shop_evidence(scoreboard(), d.box, exclude=(487, 64, 559, 250))
            self.assertTrue(sample.scoreboard, sample)
            self.assertEqual(d.observe(sample), expected)

    def test_fast_and_weak_open_then_mixed_misses(self):
        d = Debounce()
        weak = Evidence(box=(40, 35, 375, 246), detected=True)
        self.assertFalse(d.observe(weak))
        self.assertTrue(d.observe(weak))
        soft = Evidence(box=d.box, dark=.65, flat=.38)
        hard = Evidence(box=d.box, dark=.10, flat=.02)
        for sample in (soft, hard, soft, hard):
            self.assertTrue(d.observe(sample))
        self.assertTrue(d.observe(shop_evidence(panel("empty"), d.box)))
        self.assertEqual([d.observe(soft) for _ in range(5)], [True]*4 + [False])
        self.assertTrue(d.observe(shop_evidence(panel("cards"))))
        self.assertTrue(d.observe(hard))
        self.assertFalse(d.observe(hard))
        self.assertIsNone(d.box)

    def test_augment_selection_3_and_4(self):
        for n in (3, 4):
            self.assertFalse(shop_visible(scene(1920, 1080, ("灵巧",)*n)))
        with Image.open("tests/fixtures/tft-ocr-replay.png") as im:
            self.assertFalse(shop_visible(im.convert("RGB")))


class ShopPolling(unittest.TestCase):
    def setUp(self):
        data = Mock(heroes={}, manifest={})
        self.rt = Runtime(data)
        self.rt.client_state = State("InProgress", 2400, hero="51", game_id="42")
        self.rt.detect_shop = True
        self.front = GameLayout(-1920, 0, 1920, 1080)
        self.focus = self.enterContext(patch("runtime.foreground_layout", return_value=self.front))
        self.tab = self.enterContext(patch("runtime.tab_down", return_value=False))
        self.grab = self.enterContext(patch("shop.capture_rgb", return_value=np.asarray(panel("cards"))))
        self.rt._poll_shop()
        self.rt._poll_shop()
        self.assertTrue(self.rt.shop_open)

    def test_tab_high_bit_only(self):
        with patch.object(ctypes.windll.user32, "GetAsyncKeyState", side_effect=[1, -32768]) as key:
            self.assertFalse(tab_down())
            self.assertTrue(tab_down())
            key.assert_called_with(0x09)

    def test_tab_freezes_open_and_blocks_new_shop_even_mid_capture(self):
        self.tab.return_value = True
        self.assertEqual(self.rt._poll_shop(), "tab")
        self.assertTrue(self.rt.shop_open)
        self.rt._reset_shop()
        self.assertEqual(self.rt._poll_shop(), "tab")
        self.assertEqual(self.grab.call_count, 2)
        self.tab.side_effect = [False, True]
        self.assertEqual(self.rt._poll_shop(), "tab")
        self.assertIsNone(self.rt.shop_open)
        self.assertEqual(self.grab.call_count, 3)

    def test_shop_events_only_on_change_and_reset(self):
        events = self.rt.events
        self.assertEqual(events.get_nowait(), ("shop", ("42", self.front)))
        self.grab.return_value = np.asarray(battlefield())
        self.rt._poll_shop()
        self.assertTrue(events.empty())
        self.rt._poll_shop()
        self.assertEqual(events.get_nowait(), ("shop", None))
        self.grab.return_value = np.asarray(panel("all"))
        self.rt._poll_shop()
        self.assertEqual(events.get_nowait(), ("shop", ("42", self.front)))
        self.rt.shop_cards = True
        self.rt._poll_shop()
        self.assertEqual(events.get_nowait(), ("shop", None))
        self.assertTrue(events.empty())

    def test_sampling_period_only_shortens_in_foreground(self):
        for reason, period in (("disabled", .24), ("focus", .24), ("augment_selection", .24),
                               ("searching", .10), ("tracking", .10)):
            with patch.object(self.rt, "_poll_shop", return_value=reason), patch.object(
                    self.rt, "done") as done, patch("runtime.time.monotonic", side_effect=[1, 1.03]):
                done.is_set.side_effect = [False, True]
                self.rt._shop()
                self.assertAlmostEqual(done.wait.call_args.args[0], period-.03)

    def test_focus_grace_then_hide_without_background_capture(self):
        self.focus.return_value = None
        with patch("runtime.time.monotonic", side_effect=[1, 1.9]):
            self.assertEqual(self.rt._poll_shop(), "focus_grace")
            self.assertTrue(self.rt.shop_open)
            self.rt._poll_shop()
            self.assertIsNone(self.rt.shop_open)
        self.assertEqual(self.grab.call_count, 2)

    def test_focus_change_mid_capture_and_match_reset(self):
        self.focus.side_effect = [self.front, None, self.front, self.front]
        self.rt._poll_shop()
        self.assertTrue(self.rt.shop_open)
        self.rt._poll_shop()
        self.assertTrue(self.rt.shop_open)
        self.rt.client_state = State("InProgress", 2400, hero="51", game_id="new")
        self.focus.side_effect = None
        self.grab.return_value = np.asarray(battlefield())
        self.rt._poll_shop()
        self.assertFalse(self.rt.shop_open)

    def test_augment_suppression(self):
        self.rt.shop_cards = True
        self.assertEqual(self.rt._poll_shop(), "augment_selection")
        self.assertFalse(self.rt.shop_open)
        self.assertEqual(self.grab.call_count, 2)

    def test_shop_diagnostic_keeps_metrics_without_screenshot(self):
        self.focus.return_value = None
        with tempfile.TemporaryDirectory() as temp:
            with zipfile.ZipFile(self.rt.save_diagnostic(temp, self.rt.client_state)) as archive:
                frame = json.loads(archive.read("diagnostic.json"))["shop"]["last_frame"]
                self.assertTrue(frame["open"])
                self.assertGreater(frame["horizontal"], .35)
                self.assertEqual(archive.namelist(), ["diagnostic.json"])

    def test_sidebar_foreground_requires_live_verified_lol_hwnd(self):
        user = Mock()
        user.GetForegroundWindow.return_value = 9
        user.IsIconic.return_value = False
        def rect(hwnd, ptr):
            self.assertEqual(hwnd.value, 11)
            ptr._obj.right, ptr._obj.bottom = 1920, 1080
            return True
        user.GetClientRect.side_effect = rect
        user.GetWindowThreadProcessId.side_effect = lambda hwnd, ptr: setattr(ptr._obj, "value", 55)
        with patch.object(ctypes.windll, "user32", user), patch("augment_scanner._game_image") as exe:
            exe.return_value = "league of legends.exe"
            self.assertEqual(foreground_layout(sidebar=9, game=11), GameLayout(0, 0, 1920, 1080))
            user.IsIconic.return_value = True
            self.assertIsNone(foreground_layout(sidebar=9, game=11))
            user.IsIconic.return_value = False
            exe.return_value = "other.exe"
            self.assertIsNone(foreground_layout(sidebar=9, game=11))
            user.IsWindowVisible.return_value = False
            self.assertIsNone(foreground_layout(sidebar=9, game=11))


class DesktopCapture(unittest.TestCase):
    def test_gdi_latency_and_handle_balance(self):
        process = ctypes.c_void_p(ctypes.windll.kernel32.GetCurrentProcess())

        def handles():
            return ctypes.windll.user32.GetGuiResources(process, 0)

        capture_rgb(0, 0, 640, 360, (640, 360))
        before = handles()
        times = []
        for _ in range(32):
            start = time.perf_counter()
            rgb = capture_rgb(0, 0, 2560, 1440, (640, 360))
            times.append((time.perf_counter()-start)*1000)
            self.assertEqual(rgb.shape, (360, 640, 3))
        with patch("shop_capture._gdi.BitBlt", return_value=0):
            for _ in range(8):
                with self.assertRaises(OSError):
                    capture_rgb(0, 0, 640, 360, (640, 360))
        self.assertEqual(handles(), before)
        print("GDI 2K p50/p95 ms", np.percentile(times, (50, 95)))

"""Synthetic shop scenes, including the proportions of the two CN captures."""
import ctypes
import json
import time
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

import numpy as np
import cv2
from PIL import Image, ImageDraw, ImageFont

from augment_scanner import GameLayout, WinOCR, foreground_layout
from demo_scene import scene
from lcu_client import State
from runtime import Runtime
from shop import Debounce, Evidence, capture_shop, shop_evidence, shop_visible, tab_down
from shop_capture import capture_rgb
from shop_ocr import ShopDetector, shop_text


def replay(rgb):
    def capture(x, y, width, height, size, *, analyze):
        small = cv2.resize(rgb, size, interpolation=cv2.INTER_AREA)
        return analyze(small, cv2.cvtColor(rgb, cv2.COLOR_RGB2BGRA))
    return capture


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
        with patch("shop.capture_rgb", side_effect=replay(np.asarray(im))):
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
        self.ocr = self.rt.shop_detector.engine = Mock()
        self.ocr.recognize.return_value = ["推荐装备"]
        self.grab = self.enterContext(patch("shop.capture_rgb", side_effect=replay(np.asarray(panel("cards")))))
        self.rt._poll_shop()
        self.rt._poll_shop()
        self.assertTrue(self.rt.shop_open)

    def test_cold_ocr_cannot_open_a_shop_that_already_closed(self):
        self.rt._reset_shop()
        self.ocr.recognize.reset_mock()
        def delayed(images):
            self.grab.side_effect = replay(np.asarray(battlefield()))
            return ["全部装备"]
        self.ocr.recognize.side_effect = delayed
        with patch("shop_ocr.time.perf_counter", side_effect=[0, .5]):
            self.assertEqual(self.rt._poll_shop(), "moving")
        self.assertFalse(self.rt.shop_open)
        self.ocr.recognize.assert_called_once()

    def test_battle_scoreboard_and_tracking_cost_no_extra_ocr(self):
        self.ocr.recognize.assert_called_once()
        self.ocr.reset_mock()
        self.rt._poll_shop()
        self.rt._reset_shop()
        for image in (battlefield(), scoreboard(), scene(1920, 1080, ("灵巧",)*3)):
            self.grab.side_effect = replay(np.asarray(image))
            self.rt._poll_shop()
            self.assertFalse(self.rt.shop_open)
        self.ocr.start.assert_not_called()
        self.ocr.recognize.assert_not_called()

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
        self.grab.side_effect = replay(np.asarray(battlefield()))
        self.rt._poll_shop()
        self.assertTrue(events.empty())
        self.rt._poll_shop()
        self.assertEqual(events.get_nowait(), ("shop", None))
        self.grab.side_effect = replay(np.asarray(panel("all")))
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
        self.grab.side_effect = replay(np.asarray(battlefield()))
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
                shop = json.loads(archive.read("diagnostic.json"))["shop"]
                self.assertEqual(shop["semantic"]["result"], "accepted")
                self.assertEqual(shop["semantic"]["summary"], "推荐装备")
                frame = shop["last_frame"]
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


def labeled_panel(scale, title, footer="", *, page="all", pos=(46, 30), size=(372, 244)):
    # Render text at physical resolution, independently of the detector crop.
    image = panel(page, pos, size).resize((640*scale, 360*scale))
    draw = ImageDraw.Draw(image)
    x, y = pos
    w, h = size
    font = ImageFont.truetype("C:/Windows/Fonts/msyhbd.ttc", round(6*scale*h/244))
    for label, dy in ((title, .04), (footer, .94)):
        draw.text(((x+w*.12)*scale, (y+h*dy)*scale), label, font=font, anchor="lm", fill="#e4d6b2")
    if page == "detail":
        # Opaque hover detail hides the entire tab row, leaving the lower controls.
        draw.rectangle(((x+12)*scale, (y+2)*scale, (x+w-5)*scale, (y+18)*scale), fill="#0d151f")
    return np.asarray(image)


class SemanticGate(unittest.TestCase):
    def setUp(self):
        self.ocr = Mock()
        self.detector = ShopDetector(self.ocr)
        self.strong = Evidence(box=(46, 30, 372, 244), detected=True, strong=True)
        self.bands = np.zeros((200, 1100), np.uint8)

    def observe(self, sample):
        d = self.detector
        verdict = d.review(sample, self.bands) if d.needs_review(sample) else None
        return d.observe(sample, verdict)

    def test_whitelist_and_privacy(self):
        for text in ("全部装各", "所 有 裝 備", "装备方案", "配装方案", "所有物品", "推荐装备", "热门装备",
                     "可用装备", "撤 销", "出售", "ALL ITEMS", "ITEM SETS", "recommended", "UNDO",
                     "SELL", "PURCHASE", "全部 物理\n装备", "推荐\n搜索", "购买 ３５０", "购买金币"):
            with self.subTest(text=text):
                accepted, summary = shop_text("Player_8527 " + text + " 敏感内容")
                self.assertTrue(accepted)
                self.assertNotRegex(summary, "PLAYER|8527|敏感|350")
        for text in ("", "伤害 死亡 确定 取消 设置 英雄", "死亡回放", "全部 英雄", "推荐", "搜索", "购买",
                     "装备", "购买英雄", "SELLER", "UNDONE", "装备伤害 造价 3200", "金币 1000"):
            self.assertFalse(shop_text(text)[0], text)

    def test_reject_strong_cache_expiry_and_one_call(self):
        self.ocr.recognize.return_value = ["死亡回放 玩家123"]
        with patch("shop_ocr.time.monotonic", return_value=1) as clock:
            self.assertFalse(self.observe(self.strong))
            for _ in range(8):
                self.assertFalse(self.observe(self.strong))
            self.ocr.recognize.assert_called_once()
            self.assertEqual(len(self.ocr.recognize.call_args.args[0]), 1)
            self.assertTrue(self.detector.last_review["cached"])
            self.assertEqual(self.detector.last_review["summary"], "死亡回放")
            clock.return_value = 2.01
            self.assertFalse(self.observe(self.strong))
            self.assertEqual(self.ocr.recognize.call_count, 2)

    def test_unavailable_requires_stable_strong_frames_then_recovers(self):
        self.ocr.start.side_effect = OSError("no language")
        with patch("shop_ocr.time.monotonic", return_value=1) as clock:
            self.assertFalse(self.observe(self.strong))
            self.assertEqual(self.detector.last_review["result"], "ocr_unavailable")
            self.assertFalse(self.observe(Evidence(box=self.strong.box, detected=True)))
            self.assertFalse(self.observe(Evidence(box=(260, 30, 372, 244), detected=True, strong=True)))
            self.assertEqual([self.observe(self.strong) for _ in range(3)], [False, False, True])
            self.ocr.start.assert_called_once()
            self.ocr.close.assert_called_once()
            self.detector.reset()
            clock.return_value = 32
            self.ocr.start.side_effect = None
            self.ocr.recognize.return_value = ["出售"]
            self.assertTrue(self.observe(self.strong))
            self.assertEqual(self.detector.last_review["result"], "accepted")

    def test_recovery_rechecks_an_already_open_fallback(self):
        self.ocr.start.side_effect = OSError()
        with patch("shop_ocr.time.monotonic", return_value=1) as clock:
            for _ in range(3):
                self.observe(self.strong)
            self.assertTrue(self.detector.open)
            clock.return_value = 32
            self.ocr.start.side_effect = None
            self.ocr.recognize.return_value = ["设置"]
            self.assertEqual([self.observe(self.strong) for _ in range(2)], [True, False])
            self.ocr.recognize.assert_called_once()

    def test_transient_error_does_not_bypass_gate(self):
        self.ocr.recognize.side_effect = TimeoutError()
        for _ in range(5):
            self.assertFalse(self.observe(self.strong))
        self.assertEqual(self.detector.last_review["result"], "ocr_error")
        self.ocr.close.assert_called_once()

    def test_weak_confirmed_once_keep_recheck_and_box_jump(self):
        self.ocr.recognize.return_value = ["推荐装备"]
        self.assertTrue(self.observe(Evidence(box=self.strong.box, detected=True)))
        for _ in range(25):
            self.assertTrue(self.observe(self.strong))
        soft = Evidence(box=self.strong.box, keep=True)
        for _ in range(14):
            self.assertTrue(self.observe(soft))
        self.ocr.recognize.assert_called_once()
        self.assertTrue(self.observe(soft))
        self.assertEqual(self.ocr.recognize.call_count, 2)
        self.ocr.recognize.return_value = ["伤害"]
        jump = Evidence(box=(260, 30, 372, 244), detected=True, strong=True)
        self.assertEqual([self.observe(jump) for _ in range(2)], [True, False])
        self.assertEqual(self.ocr.recognize.call_count, 3)


class ShopWinRT(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = WinOCR()
        cls.addClassCleanup(cls.engine.close)

    def setUp(self):
        self.rt = Runtime(Mock(heroes={}, manifest={}))
        self.rt.shop_detector.engine = self.engine
        self.rt.client_state = State("InProgress", 2400, hero="51", game_id="42")
        self.rt.detect_shop = True
        self.focus = self.enterContext(patch("runtime.foreground_layout"))
        self.enterContext(patch("runtime.tab_down", return_value=False))
        self.grab = self.enterContext(patch("shop.capture_rgb"))

    def frame(self, rgb):
        self.focus.return_value = GameLayout(-1920, 0, rgb.shape[1], rgb.shape[0])
        self.grab.side_effect = replay(rgb)
        self.rt._poll_shop()
        return self.rt.shop_status["semantic"]

    def test_physical_shop_controls(self):
        for scale in (3, 4, 6):
            for page, title, footer, pos, size in (
                    ("cards", "推荐装备", "", (46, 30), (372, 244)),
                    ("all", "全部装备", "", (46, 30), (372, 244)),
                    ("sets", "装备方案", "", (46, 30), (372, 244)),
                    ("empty", "所有装备", "", (46, 30), (372, 244)),
                    ("detail", "全部装备", "撤销       出售", (46, 30), (372, 244)),
                    ("one", "全部装备", "", (303, 117), (306, 201))):
                with self.subTest(scale=scale, page=page):
                    self.rt._reset_shop()
                    status = self.frame(labeled_panel(scale, title, footer, page=page, pos=pos, size=size))
                    print("WinRT shop", scale*360, page, status)
                    self.assertTrue(self.rt.shop_status["last_frame"]["detected"])
                    self.assertTrue(self.rt.shop_open, status)
                    self.assertEqual(status["result"], "accepted")
                    if page == "detail":
                        self.assertNotIn("全部", status["summary"])

    def test_pil_fallback_reads_physical_bands(self):
        self.grab.side_effect = OSError()
        self.focus.return_value = GameLayout(-1920, 0, 1920, 1080)
        with patch("shop.ImageGrab.grab", return_value=Image.fromarray(labeled_panel(3, "全部装备"))):
            self.assertEqual(self.rt._poll_shop(), "tracking")
        self.assertEqual(self.rt.shop_status["semantic"]["result"], "accepted")

    def test_geometric_impostors_then_real_shop(self):
        for title, footer in (("死亡回放", "英雄伤害 2200"), ("设置 热键 视频", "确定 取消"),
                              ("深渊边缘 聊天", "投降 同意 拒绝"), ("梦魇", "视野范围缩小"),
                              ("记分板 5 对 5", "击杀 死亡 助攻"), ("选择一个强化符文", "刷新")):
            for scale in (3, 4, 6):
                with self.subTest(title=title, scale=scale):
                    self.rt._reset_shop()
                    fake = labeled_panel(scale, title, footer)
                    status = self.frame(fake)
                    self.assertTrue(self.rt.shop_status["last_frame"]["strong"])
                    self.assertFalse(self.rt.shop_open)
                    self.assertEqual(status["result"], "rejected")
                    self.assertTrue(self.frame(fake)["cached"])
                    status = self.frame(labeled_panel(scale, "全部装备", footer))
                    self.assertFalse(status["cached"])
                    self.assertTrue(self.rt.shop_open, status)

    def test_real_worker_finally_reaps_ocr_process(self):
        engine = self.rt.shop_detector.engine = WinOCR()
        self.addCleanup(engine.close)
        self.focus.return_value = GameLayout(0, 0, 1920, 1080)
        self.grab.side_effect = replay(labeled_panel(3, "全部装备"))
        processes = []

        def finish(delay):
            processes.append(engine.process)
            self.rt.done.set()

        with patch.object(self.rt.done, "wait", side_effect=finish):
            self.rt._shop()
        self.assertTrue(self.rt.shop_open)
        self.assertEqual(len(processes), 1)
        self.assertIsNotNone(processes[0].poll())
        self.assertIsNone(engine.process)
        self.assertFalse(engine.reader.is_alive())

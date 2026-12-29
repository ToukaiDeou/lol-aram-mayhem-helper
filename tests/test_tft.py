"""TFT queue isolation, offline data, WinRT and desktop integration."""
import ctypes
from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import time
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from PIL import Image
import requests

from augment_scanner import GameLayout, WinOCR, enable_dpi, foreground_layout
from card_overlay import PASSIVE, style
from game_profiles import AUTO, MAYHEM, OTHER, TFT_DOUBLE, TFT_STANDARD, TFT_UNKNOWN, recognition_profile
from lcu_client import LocalAPI, Monitor, State, flow_state
from overlay_app import App
from tests.demo_capture import prepare_demo_capture
from tft_data import AUGMENT_TIERS, TFTSnapshot, TFTStore
from tft_guide import COST_COLORS, SAMPLE_FILTERS, SORTS, stage_notes
from tft_scanner import TFTLayout, TFTScanner, demo_frame

NAMES = ("单身板甲", "英勇福袋", "新纪元")


class ProfileTests(unittest.TestCase):
    def test_priority_and_generic_evidence(self):
        for q, profile in ((1090, TFT_STANDARD), (1100, TFT_STANDARD), (1130, TFT_STANDARD),
                           (1140, TFT_DOUBLE), (1150, TFT_DOUBLE), (1160, TFT_DOUBLE),
                           (2400, MAYHEM), (420, OTHER)):
            state = flow_state("GameStart", {"gameData": {"queue": {"id": str(q), "gameMode": "TFT"}},
                                            "map": {"id": 22}})
            self.assertEqual(state.profile, profile)
        for queue_type in ("RANKED_TFT_DOUBLE_UP", "TFT_DOUBLE_UP"):
            game = {"gameData": {"gameTypeConfig": {"type": queue_type}}}
            self.assertEqual(flow_state("InProgress", game).profile, TFT_DOUBLE)
        for game in ({"map": {"id": 22}}, {"gameData": {"gameMode": "TFT"}}):
            self.assertEqual(flow_state("InProgress", game).profile, TFT_UNKNOWN)
        self.assertEqual(flow_state("InProgress", {"gameData": {"type": "KIWI"}}).profile, MAYHEM)

    def test_manual_modes_and_foreground_tft_fallback(self):
        idle = State("Lobby", lcu_connected=True)
        self.assertEqual(recognition_profile(AUTO, idle), (MAYHEM, False))
        self.assertEqual(recognition_profile(AUTO, replace(idle, standalone=True)), (TFT_UNKNOWN, True))
        for selection in (TFT_DOUBLE, TFT_STANDARD):
            self.assertEqual(recognition_profile(selection, State()), (selection, True))
            self.assertEqual(recognition_profile(selection, State("InProgress", 2400)), (selection, False))
        self.assertEqual(recognition_profile(TFT_STANDARD, State("InProgress", 1160)), (TFT_STANDARD, False))
        self.assertEqual(recognition_profile(TFT_DOUBLE, State("InProgress", 0, map_number=22)), (TFT_DOUBLE, True))
        self.assertEqual(recognition_profile(MAYHEM, State("InProgress", 1160)), (MAYHEM, False))
        self.assertEqual(recognition_profile(AUTO, State("InProgress", 420, standalone=True)), (MAYHEM, False))

    def test_active_standalone_without_queue_uses_unknown_only_with_foreground(self):
        for phase in ("GameStart", "InProgress", "Reconnect"):
            state = State(phase, lcu_connected=True, standalone=True)
            self.assertEqual(recognition_profile(AUTO, state), (TFT_UNKNOWN, True))
            self.assertEqual(recognition_profile(AUTO, replace(state, standalone=False)), (MAYHEM, False))
            self.assertEqual(recognition_profile(AUTO, replace(state, queue=2400)), (MAYHEM, True))
            self.assertEqual(recognition_profile(AUTO, replace(state, queue=420)), (MAYHEM, False))

    def test_lcu_anonymized_double_and_reconnect_never_read_2999(self):
        fixture = Path(__file__).parent/"fixtures"/"cn_tft_double_gameflow_2026-12-09.json"
        replay = json.loads(fixture.read_bytes())["lcu_replay"]
        monitor = Monitor()
        self.addCleanup(monitor.close)
        monitor.api = Mock()
        monitor._live_packet = Mock(side_effect=AssertionError("TFT requested 2999"))
        for phase in ("GameStart", "InProgress", "Reconnect"):
            monitor.api.get.side_effect = lambda path: phase if path.endswith("-phase") else replay
            state = monitor.poll()
            self.assertEqual(recognition_profile(AUTO, state), (TFT_DOUBLE, True))
            self.assertEqual(state.players, [])
            self.assertFalse(state.live)
        monitor.api.get.side_effect = requests.ConnectionError()
        self.assertEqual(recognition_profile(AUTO, monitor.poll()), (TFT_DOUBLE, False))
        monitor._live_packet.assert_not_called()

    def test_idle_standalone_and_manual_disconnected_skip_2999(self):
        monitor = Monitor()
        self.addCleanup(monitor.close)
        monitor.api = Mock()
        monitor.api.get.return_value = "Lobby"
        monitor.standalone = True
        monitor._live_packet = Mock(side_effect=AssertionError("Standalone TFT requested 2999"))
        self.assertEqual(monitor.poll().phase, "Lobby")
        monitor.api = None
        monitor.standalone = False
        monitor.tft_only = True
        with patch("lcu_client.discover", return_value=None):
            self.assertEqual(monitor.poll().phase, "未连接")
        monitor._live_packet.assert_not_called()

    def test_foreground_identity_rejects_lookalikes(self):
        user = Mock()
        user.GetForegroundWindow.return_value = 11
        user.IsIconic.return_value = False

        def window_class(hwnd, buf, size):
            buf.value = "RiotWindowClass"

        def rect(hwnd, ref):
            ref._obj.right, ref._obj.bottom = 2560, 1440
            return True

        def pid(hwnd, ref):
            ref._obj.value = 101
            return 1

        user.GetClassNameW.side_effect = window_class
        user.GetClientRect.side_effect = rect
        user.GetWindowThreadProcessId.side_effect = pid
        with patch.object(ctypes.windll, "user32", user), patch("augment_scanner._game_image") as image:
            for process, standalone in (("league of legends.exe", False),
                                        ("tfttencentclient.exe", True),
                                        ("tfttencentclient-win64-shipping.exe", True)):
                image.return_value = process
                self.assertEqual(foreground_layout(require_process=True),
                                 GameLayout(0, 0, 2560, 1440, standalone=standalone))
            image.return_value = "unrealgame-win64-shipping.exe"
            self.assertIsNone(foreground_layout(require_process=True))
            user.GetForegroundWindow.return_value = 0
            self.assertIsNone(foreground_layout(require_process=True))


class TFTDataTests(unittest.TestCase):
    def setUp(self):
        self.store = TFTStore()
        self.data = self.store.cached()

    def test_source_provenance_and_guide_content(self):
        self.assertEqual(self.data.meta["season"], "2026.S19")
        self.assertGreaterEqual(len(self.data.augments), 350)
        self.assertGreaterEqual(len(self.data.stats["tiers"]["standard"]["rows"]), 320)
        self.assertGreaterEqual(len(self.data.stats["lineups"]["standard"]["rows"]), 490)
        self.assertGreaterEqual(len(self.data.stats["lineups"]["double"]["matches"]), 25)
        self.assertEqual(len(self.data.lookup["盲盒"]), 3)
        for g in self.data.guides.values():
            self.assertIn(g["carry"], g["roster"])
            self.assertIn(g["tank"], g["roster"])
            for field in ("alternatives", "tank_items", "parts", "early", "rolling", "author", "recommended"):
                self.assertTrue(g[field], (field, g["id"]))

    def test_offline_digest_and_failure_keeps_active_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            dest = TFTStore(folder)
            dest.publish(self.store._payload())
            expected = dest.pointer.read_bytes()
            with patch("tft_data.request_json", side_effect=requests.ConnectionError("离线")):
                with self.assertRaises(requests.ConnectionError):
                    dest.refresh()
            self.assertEqual(dest.pointer.read_bytes(), expected)
            dest.cached()
            checksum = json.loads(expected)["sha256"]
            (dest.folder/"objects"/(checksum+".json")).write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "校验"):
                dest.cached()

    def test_filter_pin_duplicates_and_unknown_statistics(self):
        self.assertTrue(list(self.data.filter_guides("爵士乐 泽丽", "九五", "SS")))
        self.assertFalse(list(self.data.filter_guides("胡编的阵容")))
        self.assertTrue(list(self.data.filter_guides(pace="双人高上限")))
        payload = self.store._payload()
        payload["stats"].pop("augments", None)
        data = TFTSnapshot(payload)
        guide = next(iter(data.guides.values()))
        name = data.augments[guide["recommended"][0]]["name"]
        pinned, duplicate = data.badges([name, "盲盒"], TFT_DOUBLE, guide["id"])
        self.assertTrue(pinned.preferred)
        self.assertIsNone(duplicate.rank)
        self.assertIsNone(pinned.selection)
        self.assertIsNone(pinned.first)
        self.assertIn("标准回退", pinned.footer)
        self.assertEqual(data.sample("lineups", TFT_DOUBLE)[0]["queue"], "1160")

    def test_standard_and_double_use_exact_rosters_and_search_high_ceiling(self):
        for mode in (TFT_STANDARD, TFT_DOUBLE):
            sample, matches = self.data.lineup_matches(mode)
            self.assertEqual(sample["queue"], "1100" if mode == TFT_STANDARD else "1160")
            self.assertGreaterEqual(len(matches), 25)
            for row in sample["rows"]:
                self.assertCountEqual(row["roster"], self.data.guides[row["id"]]["roster"])
                self.assertEqual(row["tier"], "—")
        self.assertEqual({g["id"] for g in self.data.filter_guides("高上限")},
                         {g["id"] for g in self.data.filter_guides(pace="双人高上限")})
        g = next(iter(self.data.guides.values()))
        self.assertTrue(all("通用运营参考" in note for _, note in stage_notes(dict(g, early="", rolling=""))))


class CountingOCR(WinOCR):
    def __init__(self):
        super().__init__()
        self.batches = []

    def recognize(self, images):
        start = time.perf_counter()
        reads = super().recognize(images)
        self.batches.append((len(images), reads, time.perf_counter()-start))
        return reads


class TFTWinRTTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ocr = CountingOCR()
        cls.addClassCleanup(cls.ocr.close)
        cls.data = TFTStore().cached()

    def setUp(self):
        self.scan = TFTScanner(self.data.lookup, self.ocr)
        self.ocr.batches.clear()

    def test_synthetic_1080_2k_reroll_and_select(self):
        for size in ((1920, 1080), (2560, 1440)):
            with self.subTest(size=size):
                layout = TFTLayout(0, 0, *size)
                frame = demo_frame(layout, NAMES)
                first = frame.crop(layout.strip())
                self.assertEqual(self.scan.scan(layout, first, now=10).kind, "WAIT")
                self.assertEqual(self.scan.scan(layout, first, now=10.12).ids, NAMES)
                first_batches = list(self.ocr.batches)
                self.ocr.batches.clear()
                changed = (NAMES[0], "高级贷款", NAMES[2])
                reroll = demo_frame(layout, changed).crop(layout.strip())
                self.assertEqual(self.scan.scan(layout, reroll, now=11).kind, "CLEAR")
                self.assertEqual(self.scan.scan(layout, reroll, now=11.12).ids, changed)
                self.assertTrue(self.ocr.batches)
                self.assertTrue(all(count == 1 for count, _, _ in self.ocr.batches))
                reroll_batches = list(self.ocr.batches)
                self.ocr.batches.clear()
                empty = Image.new("RGB", first.size)
                self.assertEqual(self.scan.scan(layout, empty, now=12).kind, "CLEAR")
                self.assertEqual(self.scan.scan(layout, empty, now=12.12).kind, "WAIT")
                self.assertFalse(self.ocr.batches)
                print(f"TFT synthetic {size}: first={first_batches}; reroll={reroll_batches}", flush=True)

    def test_armory_and_gifts_with_identical_whitelist_titles(self):
        layout = TFTLayout(0, 0, 1920, 1080)
        for heading, buttons in (("援助武器库", True), ("搭档赠礼", True), ("选择一个装备", True),
                                 ("选择一个", False)):
            with self.subTest(heading=heading):
                frame = demo_frame(layout, NAMES, heading, buttons).crop(layout.strip())
                self.assertEqual(self.scan.scan(layout, frame, force=True).kind, "WAIT")
                matched = [row["match"] for row in self.scan.last_texts["TFT"][1:]]
                self.assertEqual(tuple(matched), NAMES)

    def test_narrow_crop_needs_all_three_names(self):
        layout = TFTLayout(0, 0, 1920, 1080)
        frame = demo_frame(layout, ("装备道具占位", *NAMES[1:])).crop(layout.strip())
        self.assertEqual(self.scan.scan(layout, frame, force=True).kind, "WAIT")

    def test_public_chinese_gameplay_capture_replay(self):
        replay = os.environ.get("TFT_OCR_REPLAY") or Path(__file__).parent / "fixtures/tft-ocr-replay.png"
        with Image.open(replay) as source:
            for size in ((1920, 1080), (2560, 1440)):
                layout = TFTLayout(0, 0, *size)
                frame = source.resize(size, Image.Resampling.LANCZOS)
                result = self.scan.scan(layout, frame.crop(layout.strip()), force=True)
                self.assertEqual(result.ids, NAMES)
                print(f"TFT public replay {size}: {self.ocr.batches[-1]}", flush=True)


class TFTGuiTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("overlay_app.update_preferences", return_value=(False, "")))
        self.enterContext(patch("runtime.client_version", return_value=None))
        enable_dpi()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = tk.Tk()
        self.errors = []
        self.root.report_callback_exception = lambda *args: self.errors.append(args)
        self.enterContext(patch("overlay_app.SETTINGS", Path(self.temp.name)/"settings.json"))
        self.enterContext(patch("overlay_app.is_low_integrity", return_value=False))

    def pump(self, condition, timeout=6):
        deadline = time.monotonic()+timeout
        while time.monotonic() < deadline:
            self.root.update()
            if condition():
                return
            time.sleep(.025)
        self.fail("GUI condition timed out")

    def test_demo_pin_star_compact_lock_drag_and_reopen_settings(self):
        app = App(self.root, hotkeys=False)
        self.addCleanup(app.close)
        app.root.update()
        app.book.select(app.tft_tab)
        app.guide.pin()
        prepare_demo_capture(self, app.overlay, "tft_background")
        app.demo_tft()
        self.pump(lambda: len(app.overlay.drawn) == 3)
        self.assertEqual(style(app.overlay.win) & PASSIVE, PASSIVE)
        labels = [app.overlay.canvas.itemcget(item, "text") for item in app.overlay.canvas.find_withtag("badge")
                  if app.overlay.canvas.type(item) == "text"]
        self.assertTrue(any(name.startswith("★ ") for name in labels), labels)
        self.assertTrue(app.guide.float.visible)
        app.guide.float.fold()
        self.assertFalse(app.guide.float.detail.winfo_manager())
        app.guide.float.lock()
        self.assertEqual(style(app.guide.float.win) & PASSIVE, PASSIVE)
        app.guide.float.lock()
        float_window = app.guide.float
        before = float_window.position
        float_window._start_drag(Mock(x_root=200, y_root=200))
        float_window._drag(Mock(x_root=185, y_root=222))
        float_window._end_drag(None)
        stored = json.loads(app.settings_path.read_bytes())["tft"]
        self.assertEqual(stored["guide_position"], [before[0]-15, before[1]+22])
        self.assertEqual(stored["pin"], app.guide.pinned)
        app.toggle_guide()
        self.assertFalse(float_window.visible)
        app.calibrate_tft()
        app.adjust_calibration("title_y", "12")
        self.assertEqual(app.tft_calibration.title_y, 12)
        self.assertEqual(app.offset.get(), 0)
        self.assertEqual(self.errors, [])

    def test_mode_buttons_and_pinned_guide_show_actual_stage_roster_and_cost_widgets(self):
        app = App(self.root, hotkeys=False, monitor=False)
        self.addCleanup(app.close)
        self.root.update()
        app.toggle_compact()
        self.root.update()
        self.assertTrue(all(button.winfo_viewable() for button in app.mode_buttons.values()))
        app.mode_buttons[TFT_STANDARD].invoke()
        self.root.update()
        self.assertFalse(app.compact)
        self.assertEqual(app.book.select(), str(app.tft_tab))
        app.guide.query.set("盖伦阿狸")
        app.guide.pin()
        g = app.tft_data.guides[app.guide.pinned]
        self.assertEqual(app.guide.profile, TFT_STANDARD)
        float_window = app.guide.float

        def labels():
            return {widget.cget("text"): str(widget.cget("foreground"))
                    for widget in float_window.detail.winfo_children()}

        standard = labels()
        for heading in ("主 C", "主坦", "优先散件", "前期", "中期", "后期", "成型棋子"):
            self.assertTrue(any(line.startswith(heading) for line in standard), standard)
        self.assertIn("上 8 D 两星阿狸", "\n".join(standard))
        self.assertIn("存钱上 9", "\n".join(standard))
        self.assertTrue(any(app.tft_data.items(g["carry_items"]) in line for line in standard))
        self.assertTrue(any(app.tft_data.items(g["tank_items"]) in line for line in standard))
        for key in g["roster"]:
            unit = app.tft_data.units[key]
            self.assertTrue(any(unit["name"] in line and color == COST_COLORS[unit["cost"]]
                                for line, color in standard.items()))
        self.assertFalse(any(line.startswith("双人") for line in standard))
        main = app.guide.details
        for key in g["roster"]:
            cost = app.tft_data.units[key]["cost"]
            self.assertTrue(main.tag_ranges(f"cost_{cost}"))
            self.assertEqual(main.tag_cget(f"cost_{cost}", "foreground"), COST_COLORS[cost])
        for aid in g["recommended"]:
            rune = app.tft_data.augments[aid]
            self.assertIn(f"{rune['name']}〔{AUGMENT_TIERS[rune['tier']]}〕", main.get("1.0", "end"))
        self.assertIn("标准样本", main.get("1.0", "end"))
        self.assertNotIn("双人运营", main.get("1.0", "end"))

        area = ctypes.wintypes.RECT(0, 0, 1920, 1040)
        with patch("tft_guide.work_area", return_value=area):
            app.mode_buttons[TFT_DOUBLE].invoke()
            self.root.update_idletasks()
        self.assertEqual(app.book.select(), str(app.tft_tab))
        self.assertEqual(app.guide.profile, TFT_DOUBLE)
        double = labels()
        self.assertEqual({line: color for line, color in double.items() if not line.startswith("双人")}, standard)
        self.assertTrue(any("互留" in line and "散件" in line for line in double if line.startswith("双人")))
        x, y = float_window.position
        self.assertTrue(0 <= x < x+float_window.win.winfo_width() <= area.right)
        self.assertTrue(0 <= y < y+float_window.win.winfo_height() <= area.bottom)
        self.assertIn("双人运营", main.get("1.0", "end"))
        app.mode_buttons[MAYHEM].invoke()
        self.assertEqual(app.book.select(), str(app.build))
        self.assertFalse(float_window.visible)
        self.assertEqual(self.errors, [])

    def test_source_panels_and_live_list_order(self):
        app = App(self.root, hotkeys=False, monitor=False)
        self.addCleanup(app.close)
        app.mode_buttons[TFT_STANDARD].invoke()
        guide = app.guide
        matches = guide.snapshot.lineup_matches(TFT_STANDARD)[1]
        guide.sample_filter.set(SAMPLE_FILTERS[2])
        guide.sort.set(SORTS[1])
        counts = [matches[gid]["games"] for gid in guide.listing.get_children()]
        self.assertTrue(counts and min(counts) >= 100)
        self.assertEqual(counts, sorted(counts, reverse=True))
        guide.sort.set(SORTS[2])
        averages = [matches[gid]["average"] for gid in guide.listing.get_children()]
        self.assertEqual(averages, sorted(averages))
        guide.skill.set("较难")
        self.assertTrue(guide.listing.get_children())
        self.assertTrue(all(guide.listing.item(gid, "values")[0] == "较难" for gid in guide.listing.get_children()))
        with patch("tft_guide.webbrowser.open") as open_url:
            guide.guide_link.invoke()
        self.assertEqual(open_url.call_args.args[0], "https://lol.qq.com/tft/")
        with patch.dict(guide.snapshot.stats, {"augments": {}}), patch.dict(guide.snapshot.meta, {
            "augment_status": {
                "standard": {"reason": "访问受限（101）"}, "double": {"reason": "公开接口返回空表"},
            },
        }):
            guide.open_sources()
        popup = next(w for w in guide.details.winfo_children() if isinstance(w, tk.Toplevel))
        source_text = next(w for w in popup.winfo_children() if isinstance(w, tk.Text)).get("1.0", "end")
        for label in ("1100", "1160", "101", "空表", "候选曝光数", "登场率", "登顶率", "前四率", "均名", "场次"):
            self.assertIn(label, source_text)
        self.assertEqual(self.errors, [])

    def test_actual_badge_canvas_displays_per_card_provenance_and_star_meaning(self):
        app = App(self.root, hotkeys=False, monitor=False)
        self.addCleanup(app.close)
        snapshot = app.tft_data
        g = next(iter(snapshot.guides.values()))
        tiers = snapshot.stats["tiers"]["standard"]["rows"]
        a = next(aid for aid in g["recommended"] if aid in tiers and tiers[aid]["tags"])
        b = next(aid for aid, row in tiers.items() if aid != a and row["grade"] == tiers[a]["grade"]
                 and len(snapshot.lookup[snapshot.augments[aid]["name"]]) == 1)
        payload = TFTStore()._payload()
        sample = {"version": "19.1.6086653", "start": "2026-12-09", "end": "2026-12-09",
                  "source": "腾讯", "url": "https://mlol.qt.qq.com/go/exploit/proxy", "scope": "测试"}
        payload["stats"]["augments"] = {
            "standard": dict(sample, rows={b: {"play_rate": .123, "games": 20, "first": 0, "top4": .4}}),
            "double": dict(sample, rows={a: {"play_rate": .456, "games": 100, "average": 4.25}}),
        }
        snapshot = TFTSnapshot(payload)
        cards = snapshot.badges([snapshot.augments[aid]["name"] for aid in (a, b)]+["盲盒"], TFT_DOUBLE, g["id"])
        for size in ((1920, 1080), (2560, 1440)):
            overlay = app.overlay
            overlay.tft_badges(TFTLayout(0, 0, *size), cards)
            canvas = overlay.canvas
            labels = [canvas.itemcget(item, "text") for item in canvas.find_withtag("badge")
                      if canvas.type(item) == "text"]
            for line in ("双人战绩", "标准战绩回退", "标准评级回退", "同屏评级并列最高", "★ 置顶阵容契合",
                         cards[0].category, "登场 45.6%", "登场 12.3%", "登顶 0.0%", "同名异 ID"):
                self.assertTrue(any(line in label for label in labels), (line, labels))
        self.assertEqual(self.errors, [])

    def test_active_standalone_missing_queue_and_foreground_loss(self):
        front = [GameLayout(0, 0, 1920, 1080, standalone=True)]
        layout = TFTLayout.for_game(front[0])
        self.enterContext(patch("runtime.foreground_layout", side_effect=lambda **_: front[0]))
        self.enterContext(patch("overlay_app.foreground_layout", side_effect=lambda **_: front[0]))
        self.enterContext(patch("tft_scanner.ImageGrab.grab",
                                return_value=demo_frame(layout, NAMES).crop(layout.strip())))
        def packet(api, path):
            if path.endswith("/gameflow-phase"):
                return "InProgress"
            if path.endswith("/session"):
                return {"gameData": {"gameId": "incomplete-tft"}}
            raise AssertionError(path)

        def live_packet():
            self.assertIsNone(front[0])
            return {}

        self.enterContext(patch("lcu_client.discover", return_value=(12345, "fixture")))
        self.enterContext(patch.object(LocalAPI, "get", new=packet))
        self.enterContext(patch.object(Monitor, "_live_packet", side_effect=live_packet))
        app = App(self.root, hotkeys=False)
        self.addCleanup(app.close)
        self.pump(lambda: len(app.overlay.drawn) == 3)
        self.assertEqual(app.runtime.mode.profile, TFT_UNKNOWN)
        self.assertEqual(app.state.phase, "InProgress")
        front[0] = None
        self.pump(lambda: not app.ids and not app.overlay.drawn and app.runtime.mode.profile == MAYHEM)
        self.assertEqual(app.runtime.mode.profile, MAYHEM)
        self.assertEqual(self.errors, [])

    def test_manual_focus_and_mode_switch_drops_queued_ocr(self):
        client = GameLayout(0, 0, 1920, 1080)
        layout = TFTLayout.for_game(client)
        front = [None]
        input_frame = demo_frame(layout, NAMES).crop(layout.strip())
        self.enterContext(patch("runtime.foreground_layout", side_effect=lambda **_: front[0]))
        self.enterContext(patch("overlay_app.foreground_layout", side_effect=lambda **_: front[0]))
        capture = self.enterContext(patch("tft_scanner.ImageGrab.grab", return_value=input_frame))
        self.enterContext(patch("lcu_client.discover", return_value=None))
        self.enterContext(patch.object(LocalAPI, "get", side_effect=requests.ConnectionError()))
        app = App(self.root, hotkeys=False)
        self.addCleanup(app.close)
        app.profile_choice.set("云顶 · 标准")
        app.change_profile()
        self.pump(lambda: app.runtime.mode.enabled)
        app.force()
        self.pump(lambda: "需要游戏窗口在前台" in app.notice.get())
        capture.assert_not_called()
        front[0] = client
        self.pump(lambda: len(app.overlay.drawn) == 3)
        first_generation = app.runtime.mode.generation
        front[0] = None
        self.pump(lambda: not app.ids and not app.overlay.drawn)
        app.profile_choice.set("海克斯大乱斗")
        app.change_profile()
        app.runtime.events.put(("scan", first_generation, "SHOW", layout, NAMES))
        self.pump(lambda: app.runtime.events.empty())
        self.assertFalse(app.ids)
        self.assertFalse(app.overlay.drawn)
        self.assertEqual(self.errors, [])

    def test_standalone_foreground_with_lcu_lobby_automatically_scans(self):
        client = GameLayout(0, 0, 1920, 1080, standalone=True)
        layout = TFTLayout.for_game(client)
        queue_requests = []

        def packet(api, path):
            queue_requests.append(path)
            if path.endswith("/gameflow-phase"):
                return "Lobby"
            raise AssertionError(path)

        self.enterContext(patch("runtime.foreground_layout", return_value=client))
        self.enterContext(patch("overlay_app.foreground_layout", return_value=client))
        self.enterContext(patch("tft_scanner.ImageGrab.grab",
                                return_value=demo_frame(layout, NAMES).crop(layout.strip())))
        self.enterContext(patch("lcu_client.discover", return_value=(12345, "fixture")))
        self.enterContext(patch.object(LocalAPI, "get", new=packet))
        app = App(self.root, hotkeys=False)
        self.addCleanup(app.close)
        self.pump(lambda: len(app.overlay.drawn) == 3)
        self.assertEqual(app.runtime.mode.profile, TFT_UNKNOWN)
        self.assertEqual(app.state.phase, "Lobby")
        self.assertEqual(app.book.select(), str(app.tft_tab))
        self.assertTrue(queue_requests)
        self.assertTrue(all(path.endswith("/gameflow-phase") for path in queue_requests))
        self.assertEqual(self.errors, [])

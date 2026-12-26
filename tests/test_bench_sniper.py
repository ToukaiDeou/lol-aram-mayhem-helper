"""Offline bench replay. No real League connection or account required."""
from dataclasses import asdict, replace
import gc
import json
from pathlib import Path
import queue
import tempfile
import threading
import time
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

import requests

from bench_events import SESSION, TOPIC, Subscription, parse_event
from bench_runtime import BenchRunner, swap_bench
from bench_sniper import BenchConfig, BenchPolicy, DELAYS, Seat, search_heroes
from data_engine import DataStore
from lcu_client import LocalAPI, flow_state
from overlay_app import App


AUTO = BenchConfig(True, "auto", ("51", "81", "145"))
SEAT = Seat("99", "1", ("81", "51"))
GAME = {"phase": "ChampSelect", "gameData": {"gameId": 123, "queue": {"id": 2400}}}
FLOW = flow_state("ChampSelect", GAME)
DRAFT = {"benchEnabled": True, "gameId": 99, "localPlayerCellId": 0,
         "myTeam": [{"cellId": 0, "championId": 1}],
         "benchChampions": [{"championId": 81}, {"championId": 51}]}


class Preferences(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.heroes = DataStore().cached().heroes

    def test_aliases_and_catalog(self):
        for query, key in (("女警", "51"), ("凯特琳", "51"), ("卡莎", "145"), ("EZ", "81"),
                           ("探险家", "81"), ("亚索", "157"), ("Yasuo", "157"), ("瞎子", "64")):
            self.assertEqual(search_heroes(self.heroes, query)[0], key)

    def test_edit_order_remove_and_clear(self):
        config = BenchConfig()
        for key in ("81", "51", "145", "51"):
            config = config.edit("add", key)
        self.assertEqual(config.edit("up", "51").wishlist, AUTO.wishlist)
        self.assertEqual(config.edit("down", "81").wishlist, AUTO.wishlist)
        self.assertEqual(config.edit("up", "81"), config)
        self.assertEqual(config.edit("remove", "81").wishlist, ("51", "145"))
        self.assertFalse(config.edit("clear").wishlist)

    def test_old_and_invalid_settings_fail_closed(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory()))/"settings.json"
        for payload in ("{}", "[]", "broken", '{"offset":20}', '{"bench":{"enabled":"true","mode":"auto"}}'):
            path.write_text(payload)
            self.assertFalse(BenchConfig.load(self.heroes, path).enabled)
        path.write_text('{"bench":{"enabled":true,"mode":"bogus","delay":[],"wishlist":[51,"51","9/1",0,81]}}')
        self.assertEqual(BenchConfig.load(self.heroes, path), BenchConfig(True, "notify", ("51", "81")))

    def test_serialize_and_low_fallback(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        normal, low = folder/"settings.json", folder/"LocalLow"/"settings.json"
        normal.write_text(json.dumps({"bench": asdict(AUTO)}))
        self.assertEqual(BenchConfig.load(self.heroes, low, normal), AUTO)
        low.parent.mkdir()
        low.write_text('{"bench":{"enabled":false}}')
        self.assertFalse(BenchConfig.load(self.heroes, low, normal).enabled)


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.p = BenchPolicy()

    def test_queue_and_phase_gate(self):
        self.assertEqual(Seat.read(FLOW, DRAFT, False), SEAT)
        for flow in (replace(FLOW, queue=450), replace(FLOW, phase="Lobby"),
                     replace(FLOW, queue=0), replace(FLOW, queue=420, game_mode="KIWI"),
                     replace(FLOW, game_mode="TFT"), replace(FLOW, queue=1160),
                     replace(FLOW, map_number=22), replace(FLOW, phase="InProgress"),
                     replace(FLOW, lcu_connected=False), replace(FLOW, queue_types=("NORMAL_TFT",))):
            self.assertIsNone(Seat.read(flow, DRAFT, False))
        self.assertEqual(Seat.read(replace(FLOW, queue=450), DRAFT, True), SEAT)
        self.assertEqual(Seat.read(replace(FLOW, queue=0, game_mode="KIWI"), DRAFT, False), SEAT)

    def test_incomplete_draft_or_intent_never_arms(self):
        for updates in ({"benchEnabled": False}, {"benchEnabled": 1}, {"localPlayerCellId": None},
                        {"myTeam": [{"cellId": 0, "championPickIntent": 1}]},
                        {"myTeam": DRAFT["myTeam"]*2}, {"benchChampions": [{}]}):
            self.assertIsNone(Seat.read(FLOW, dict(DRAFT, **updates), True))
        self.p.observe(replace(SEAT, match=""), AUTO, 1)
        self.assertIsNone(self.p.claim(9))

    def test_priority(self):
        for owner, target in (("1", "51"), ("145", "51"), ("51", ""), ("81", "51")):
            p = BenchPolicy()
            p.observe(replace(SEAT, hero=owner), AUTO, 0)
            self.assertEqual(p.target, target)
        self.p.observe(replace(SEAT, hero="51", bench=("81",)), AUTO, 0)
        self.assertIsNone(self.p.claim(9))

    def test_deadlines_and_no_reroll(self):
        self.assertEqual(DELAYS, {"fast": (90, 160), "normal": (180, 320), "steady": (320, 520)})
        for preset, limits in DELAYS.items():
            for endpoint in limits:
                p = BenchPolicy()
                with patch("bench_sniper.random.randint", return_value=endpoint) as roll:
                    p.observe(SEAT, replace(AUTO, delay=preset), 10)
                    p.observe(SEAT, replace(AUTO, delay=preset), 10.01)
                    roll.assert_called_once_with(*limits)
                self.assertIsNone(p.claim(10+endpoint/1000-.001))
                self.assertEqual(p.claim(10+endpoint/1000), "51")

    def test_reprioritize_or_disappear_while_waiting(self):
        self.p.observe(replace(SEAT, bench=("81",)), AUTO, 0)
        self.p.observe(SEAT, AUTO, .1)
        self.assertEqual(self.p.target, "51")
        self.assertGreaterEqual(self.p.due, .28)
        self.p.observe(replace(SEAT, bench=()), AUTO, .2)
        self.assertIsNone(self.p.claim(1))

    def test_no_retry_on_error_disconnect_or_toggle(self):
        for code in (301, 400, 404, 429, 500, 503, None):
            p = BenchPolicy()
            p.observe(SEAT, AUTO, 0)
            self.assertEqual(p.claim(1), "51")
            p.result("51", code)
            for seat, config in ((SEAT, AUTO), (None, AUTO), (SEAT, BenchConfig()), (SEAT, AUTO)):
                p.observe(seat, config, 8)
                self.assertIsNone(p.claim(10))
            p.observe(replace(SEAT, bench=()), AUTO, 11)
            p.observe(SEAT, AUTO, 12)
            self.assertEqual(p.claim(13), "51")

    def test_process_cooldown_across_matches(self):
        self.p.observe(SEAT, AUTO, 0)
        self.p.result(self.p.claim(1), 409)
        self.p.observe(replace(SEAT, match="100", bench=("81",)), AUTO, 1.01)
        self.assertEqual(self.p.status, "接口冷却中")
        self.assertIsNone(self.p.claim(2.499))
        self.assertEqual(self.p.claim(2.5), "81")

    def test_confirmed_win_pause_and_new_match(self):
        self.p.observe(SEAT, AUTO, 0)
        self.p.result(self.p.claim(1), 204)
        self.p.observe(SEAT, AUTO, 2)
        self.assertIsNone(self.p.claim(3))
        self.p.observe(replace(SEAT, hero="51"), AUTO, 4)
        self.assertIn("已抢到", self.p.paused)
        self.p.observe(replace(SEAT, match="100"), AUTO, 5)
        self.assertEqual(self.p.claim(6), "51")

    def test_opt_out_allows_only_upgrade(self):
        cfg = replace(AUTO, pause_on_win=False)
        self.p.observe(replace(SEAT, bench=("81",)), cfg, 0)
        self.p.result(self.p.claim(1), 200)
        self.p.observe(replace(SEAT, hero="81", bench=("145",)), cfg, 2)
        self.assertIsNone(self.p.claim(3))
        self.p.observe(replace(SEAT, hero="81", bench=("51",)), cfg, 4)
        self.assertEqual(self.p.claim(5), "51")

    def test_lost_id_cannot_clear_attempts(self):
        self.p.observe(SEAT, AUTO, 0)
        self.p.result(self.p.claim(1), 409)
        self.p.observe(replace(SEAT, match=""), AUTO, 2)
        self.p.observe(SEAT, AUTO, 3)
        self.assertIsNone(self.p.claim(4))

    def test_manual_change_or_pause_cancels_pending(self):
        self.p.observe(SEAT, AUTO, 0)
        self.p.observe(replace(SEAT, hero="145"), AUTO, .01)
        self.assertIn("手动", self.p.paused)
        self.assertIsNone(self.p.claim(1))
        self.p.observe(replace(SEAT, match="100"), AUTO, 2)
        self.p.pause()
        self.assertIsNone(self.p.claim(4))


class LoopbackTests(unittest.TestCase):
    def setUp(self):
        self.api = LocalAPI(3456, "fixture")
        self.addCleanup(self.api.session.close)
        self.api.session.post = Mock(return_value=Mock(status_code=409))
        self.api.get = Mock(side_effect=lambda path: DRAFT if path == SESSION else GAME)
        self.monitor = Mock(api=self.api, auth=(3456, "fixture"), bench_packet=(FLOW, DRAFT))
        self.runner = BenchRunner(queue.Queue(), threading.Event())
        self.addCleanup(self.runner.close)
        self.connect = self.enterContext(patch("bench_runtime.Subscription", side_effect=ConnectionError))
        self.beep = self.enterContext(patch("bench_runtime.winsound.MessageBeep"))

    def test_only_one_authenticated_loopback_path(self):
        for bad in ("0", "-1", True, "３", "51/1", "2?test", "../1", "/lol-chat/v1", "51\n", "1#x"):
            with self.assertRaises(ValueError):
                swap_bench(self.api, bad)
        self.api.session.post.assert_not_called()
        self.assertEqual(swap_bench(self.api, "51"), 409)
        self.api.session.post.assert_called_once_with("https://127.0.0.1:3456"+SESSION+"/bench/swap/51",
                                                       allow_redirects=False, verify=False, timeout=(.4, 1))
        self.api.base = "https://example.invalid"
        with self.assertRaises(ValueError):
            swap_bench(self.api, "51")

    def test_off_and_notify_have_no_post(self):
        self.runner.wait(self.monitor, 0)
        self.connect.assert_not_called()
        self.beep.assert_not_called()
        self.runner.configure(replace(AUTO, mode="notify"), False)
        for _ in range(5):
            self.runner.wait(self.monitor, 0)
        self.beep.assert_called_once()
        self.api.get.assert_not_called()
        self.api.session.post.assert_not_called()

    def test_invalid_scope_never_connects_or_posts(self):
        self.runner.configure(AUTO, False)
        for flow, draft in ((replace(FLOW, phase="Lobby"), DRAFT), (replace(FLOW, queue=450), DRAFT),
                            (replace(FLOW, queue=1100), DRAFT), (FLOW, dict(DRAFT, benchEnabled=False))):
            self.monitor.bench_packet = flow, draft
            self.runner.wait(self.monitor, 0)
            self.assertIsNone(self.runner.policy.due)
        self.connect.assert_not_called()
        self.api.session.post.assert_not_called()

    def test_final_read_rejects_stale_and_disabled(self):
        for game, draft in ((dict(GAME, phase="GameStart"), DRAFT), (GAME, dict(DRAFT, benchEnabled=False)),
                            (GAME, dict(DRAFT, gameId=777)), (GAME, dict(DRAFT, benchChampions=[])),
                            (GAME, dict(DRAFT, myTeam=[{"cellId": 0, "championId": 145}]))):
            self.runner.policy = BenchPolicy()
            self.runner.configure(AUTO, False)
            self.runner.policy.observe(SEAT, AUTO, 0)
            self.api.get.side_effect = [game, draft]
            self.runner._commit(self.api, self.runner.settings, SEAT)
        self.runner.policy = BenchPolicy()
        self.runner.policy.observe(SEAT, AUTO, 0)
        def disable(path):
            self.runner.configure(BenchConfig(), False)
            return DRAFT if path == SESSION else GAME
        self.api.get.side_effect = disable
        self.runner._commit(self.api, self.runner.settings, SEAT)
        self.api.session.post.assert_not_called()

    def test_post_failures_do_not_retry(self):
        for error in (requests.Timeout(), Mock(status_code=403), Mock(status_code=503)):
            self.runner.policy = BenchPolicy()
            self.runner.configure(AUTO, False)
            self.api.session.post.reset_mock()
            self.api.session.post.side_effect = [error]
            self.runner.policy.observe(SEAT, AUTO, 0)
            self.runner._commit(self.api, self.runner.settings, SEAT)
            for _ in range(4):
                self.runner.wait(self.monitor, 0)
            self.api.session.post.assert_called_once()

    def test_ws_event_then_disconnect_and_poll(self):
        stream = Mock()
        stream.receive.side_effect = [DRAFT, ConnectionError()]
        self.connect.side_effect = None
        self.connect.return_value = stream
        self.runner.configure(replace(AUTO, mode="notify"), False)
        self.monitor.bench_packet = FLOW, dict(DRAFT, benchChampions=[])
        self.runner.wait(self.monitor, .02)
        self.beep.assert_called_once()
        stream.close.assert_called_once()
        self.assertIsNone(self.runner.stream)
        self.runner.wait(self.monitor, 0)
        self.monitor.bench_packet = FLOW, DRAFT
        self.runner.wait(self.monitor, 0)
        self.assertEqual(self.beep.call_count, 2)
        self.connect.assert_called_once()
        self.api.session.post.assert_not_called()

    def test_subscription_failure_falls_back_to_delayed_swap(self):
        self.runner.configure(replace(AUTO, delay="fast"), False)
        self.monitor.bench_packet = FLOW, dict(DRAFT, benchChampions=[])
        self.runner.wait(self.monitor, 0)
        self.monitor.bench_packet = FLOW, DRAFT
        start = time.monotonic()
        self.runner.wait(self.monitor, .22)
        self.assertGreaterEqual(self.runner.policy.next_write - 1.5 - start, .089)
        self.api.session.post.assert_called_once()
        self.assertIn("409", self.runner.policy.status)

    def test_late_id_cannot_rearm_or_clear_pause(self):
        self.runner.configure(AUTO, False)
        self.monitor.bench_packet = FLOW, dict(DRAFT, gameId=0)
        self.runner.wait(self.monitor, 0)
        self.runner.pause("123")
        self.monitor.bench_packet = FLOW, DRAFT
        self.runner.wait(self.monitor, 0)
        self.assertEqual(self.runner.policy.status, "本局暂停")
        self.monitor.bench_packet = FLOW, dict(DRAFT, gameId=101)
        self.runner.wait(self.monitor, 0)
        self.assertEqual(self.runner.policy.target, "51")

    def test_manual_pause_latched_for_match(self):
        self.runner.configure(AUTO, False)
        self.runner.pause("99")
        self.runner.wait(self.monitor, 0)
        self.assertEqual(self.runner.policy.status, "本局暂停")
        self.assertIsNone(self.runner.policy.claim(time.monotonic()+9))

    def test_wamp_payload_and_fragmented_frames(self):
        payload = [8, TOPIC, {"uri": SESSION, "eventType": "Update", "data": DRAFT}]
        self.assertIsNone(parse_event(json.dumps([8, "other", payload[2]])))
        self.assertIsNone(parse_event(json.dumps([8, TOPIC, dict(payload[2], uri="/other")])))
        self.assertEqual(parse_event(json.dumps([8, TOPIC, dict(payload[2], eventType="Delete")])), {})
        raw = json.dumps(payload).encode()
        ws = Subscription.__new__(Subscription)
        ws.fragments, ws.sock = None, Mock()
        ws.buffer = bytearray(b"\x01\x05"+raw[:5]+b"\x89\x01x\x80\x7e"+(len(raw)-5).to_bytes(2,"big")+raw[5:])
        self.assertEqual(ws.receive(1), DRAFT)
        self.assertEqual(ws.sock.sendall.call_args.args[0][:2], b"\x8a\x81")
        ws.buffer.extend(b"\x88\x00")
        with self.assertRaises(ConnectionError):
            ws.receive(1)


class BenchGUI(unittest.TestCase):
    def test_low_storage_editor_and_demo_interlock(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        normal = folder/"settings.json"
        normal.write_text('{"offset":20,"allow450":false}')
        self.enterContext(patch("overlay_app.SETTINGS", normal))
        self.enterContext(patch("overlay_app.local_low_folder", return_value=folder/"low"))
        self.enterContext(patch("runtime.process_integrity", return_value=4096))
        root = tk.Tk()
        app = App(root, monitor=False, hotkeys=False)
        panel = app.bench
        try:
            root.update()
            self.assertFalse(panel.config.enabled)
            panel.open()
            root.update()
            panel.search.insert(0, "EZ")
            panel.search.focus_force()
            root.update()
            panel.search.event_generate("<Return>")
            root.update()
            self.assertEqual(panel.config.wishlist, ("81",))
            panel.mode.current(2)
            with patch("bench_ui.messagebox.askokcancel", return_value=False):
                panel.choose()
            self.assertFalse(panel.config.enabled)
            panel.mode.current(1)
            panel.choose()
            panel.update("零写入提醒命中", SEAT, True)
            self.assertIn("★", panel.names[1].cget("text"))
            panel.pause.invoke()
            self.assertEqual(app.runtime.bench.paused_match, "99")
            self.assertTrue(app.settings_path.is_relative_to(folder/"low"))
            self.assertEqual(BenchConfig.load(app.data.heroes, app.settings_path), panel.config)
            self.assertNotIn("bench", json.loads(normal.read_bytes()))
            app.demo_team()
            self.assertFalse(app.runtime.bench.settings[0].enabled)
            self.assertTrue(panel.config.enabled)
        finally:
            app.close()
            del panel, app, root
            gc.collect()

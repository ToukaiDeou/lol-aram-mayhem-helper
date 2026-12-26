from copy import deepcopy
import gc
import hashlib
import json
import os
from pathlib import Path
import queue
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

import requests

from augment_scanner import GameLayout, Scanner, ScanEvent
from cache_storage import SnapshotLocations, patch_key
from data_engine import DataStore, FILES, Snapshot
from data_updates import SyncResult, UpdateSchedule, refresh_sources
from game_profiles import TFT_STANDARD
from game_version import GameVersion, client_version, file_version, installed_version
from lcu_client import Monitor, State, live_update, select_state
from overlay_app import App, update_preferences
from tft_data import TFTStore, now_iso, pack_json
from tft_scanner import TFTLayout, TFTScanner


def release(patch_number, seq):
    tables = {name: {} for name in FILES if not name.startswith("bands/")}
    tables.update({"meta.json": {"patch": patch_number, "mode": "normal"},
                   "heroes.json": {"901": {"name": "新英雄", "title": "新称号", "championId": 901}},
                   "augments.json": {"14": {"name": "新符文", "rarity": "gold"}},
                   "item_metadata.json": {"53": {"name": "新装备"}}})
    objects = {name: pack_json(table) for name, table in tables.items()}
    manifest = {"patch": patch_number, "seq": seq, "bands": False, "path": f"patches/{patch_number}/normal",
                "files": {name: {"sha256": hashlib.sha256(raw).hexdigest()} for name, raw in objects.items()}}
    def get(path, *_args, **_kwargs):
        return pack_json(manifest) if path == "latest.json" else objects[path.rsplit("/", 1)[1]]
    return manifest, get


class VersionTests(unittest.TestCase):
    def test_numeric_patch_order_and_malformed_versions(self):
        self.assertGreater(patch_key(" 16.10.11.9 "), patch_key("16.9"))
        for bad in ("16", "16.9junk", "16.4.5.6.7", None):
            self.assertFalse(patch_key(bad))

    def test_primary_endpoint_then_builds_without_disconnect(self):
        monitor = Monitor()
        self.addCleanup(monitor.close)
        api = monitor.api = Mock()
        monitor.auth = (1, "fixture")
        api.get.return_value = "16.23.844.8884"
        self.assertEqual(client_version(api), GameVersion("16.23.844.8884", "LCU"))
        api.get.assert_called_once_with("/lol-patch/v1/game-version")
        for error in (requests.HTTPError("404"), requests.Timeout(), None):
            api.get.reset_mock()
            api.get.side_effect = [error, [{"version": "Version 16.24.3.5 (live)"}]]
            self.assertEqual(client_version(api).patch, "16.24")
            self.assertEqual(api.get.call_args.args, ("/system/v1/builds",))
        api.get.side_effect = requests.ConnectionError()
        self.assertIsNone(client_version(api))
        self.assertIs(monitor.api, api)
        self.assertEqual(monitor.auth, (1, "fixture"))

    def test_native_file_resources_and_installed_game(self):
        self.assertTrue(patch_key(file_version(sys.executable)))
        self.assertIsNone(file_version(Path(sys.executable).with_name("missing-fixture.exe")))
        with patch("game_version.game_executables", return_value=[Path(sys.executable)]), patch("subprocess.run") as run:
            self.assertEqual(installed_version().full, file_version(sys.executable))
            run.assert_not_called()
        local = Path("E:/WeGameApps/英雄联盟/Game/League of Legends.exe")
        if local.is_file():
            self.assertEqual(installed_version(local.parent.parent).full, file_version(local))


class VerifiedStoreTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bundle, self.user = base/"bundle", base/"user"
        self.store = DataStore(self.bundle, user_folder=self.user)

    def install(self, store, version, seq):
        _, get = release(version, seq)
        with patch("data_engine.get_public", side_effect=get):
            return store.refresh()

    def test_new_patch_beats_higher_sequence_and_same_patch_can_advance(self):
        for version, seq in (("16.9", 90), ("16.10", 1), ("16.10", 2), ("16.9", 99)):
            self.install(self.store, version, seq)
        data = self.store.cached()
        self.assertEqual((data.manifest["patch"], data.manifest["seq"]), ("16.10", 2))

    def test_readonly_publish_and_load_newest_verified_copy(self):
        old = self.install(self.store, "16.23", 25)
        import data_engine
        write = data_engine.atomic_write
        def deny(path, body):
            if self.bundle in path.parents:
                raise PermissionError("portable directory read-only")
            write(path, body)
        with patch("data_engine.atomic_write", side_effect=deny):
            self.install(self.store, "16.24", 26)
        self.assertEqual(self.store.cached().manifest["seq"], 26)
        self.assertEqual(DataStore(self.bundle).cached().manifest, old.manifest)
        current = json.loads((self.user/"latest.json").read_bytes())
        digest = current["files"]["heroes.json"]["sha256"]
        (self.user/"objects"/(digest+".json")).write_bytes(b"{}")
        self.assertEqual(self.store.cached().manifest, old.manifest)

    def test_hash_failure_or_mixed_patch_keeps_old_pointer(self):
        self.install(self.store, "16.23", 25)
        pointer = self.store.pointer.read_bytes()
        manifest, get = release("16.24", 26)
        manifest["files"]["meta.json"]["sha256"] = "0"*64
        with patch("data_engine.get_public", side_effect=get), self.assertRaisesRegex(ValueError, "校验"):
            self.store.refresh()
        manifest, get = release("16.24", 26)
        manifest.update(patch="16.25", path="patches/16.25/normal")
        with patch("data_engine.get_public", side_effect=get), self.assertRaisesRegex(ValueError, "不一致"):
            self.store.refresh()
        self.assertEqual(self.store.pointer.read_bytes(), pointer)
        self.assertEqual(self.store.cached().manifest["seq"], 25)

    def test_low_integrity_both_stores_write_locallow_and_medium_can_read(self):
        low = self.user/"LocalLow"
        normal = self.user/"Local"
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=str(normal)))
        self.enterContext(patch("cache_storage.local_low_folder", return_value=low))
        self.enterContext(patch("data_engine.ROOT", self.bundle))
        self.enterContext(patch("tft_data.ROOT", self.bundle))
        # Read the shipped fixture through its explicit folder before changing the default root.
        seed = TFTStore(Path(__file__).resolve().parents[1]/"tft_cache")._payload()
        with patch("cache_storage.process_integrity", return_value=0x1000):
            self.install(DataStore(), "16.25", 1)
            TFTStore().publish(seed)
        for name in ("cache", "tft_cache"):
            self.assertTrue((low/"ARAMMayhemHelper/data"/name/"latest.json").is_file())
        with patch("cache_storage.process_integrity", return_value=0x2000):
            self.assertEqual(DataStore().cached().manifest["patch"], "16.25")
            self.assertEqual(TFTStore().cached().meta, seed["meta"])
            locations = SnapshotLocations(None, self.bundle/"cache")
            self.assertEqual(locations.write_folders, (self.bundle/"cache", normal/"ARAMMayhemHelper/data/cache"))

    def test_tft_newest_legal_copy_and_exported_mayhem(self):
        payload = TFTStore()._payload()
        store = TFTStore(self.bundle, user_folder=self.user)
        old = store.publish(payload)
        newer = deepcopy(payload)
        newer["meta"]["fetched_at"] = "2050-01-01T00:00:00+08:00"
        new = TFTStore(self.user).publish(newer)
        self.assertEqual(store.cached().digest, new.digest)
        self.assertEqual(store.publish(payload).digest, new.digest)
        (self.user/"objects"/(new.digest+".json")).write_bytes(b"{}")
        self.assertEqual(store.cached().digest, old.digest)
        separate = DataStore(self.bundle/"cache", user_folder=self.user/"cache")
        self.install(DataStore(separate.locations.read_folders[1]), "16.24", 26)
        self.assertEqual(separate.export(self.bundle/"export").manifest, separate.cached().manifest)

    def test_tft_light_probe_checks_guide_even_if_patch_is_unchanged(self):
        store = TFTStore(self.bundle)
        payload = TFTStore()._payload()
        meta = payload["meta"]
        meta.update(fetched_at=now_iso(), validators={meta["sources"][k]: "release" for k in ("hex", "guide")})
        original = store.publish(payload)
        equal = Mock(status_code=200, headers={"ETag": "release"})
        changed = Mock(status_code=200, headers={"ETag": "next"})
        with patch("tft_data.requests.head", side_effect=[equal,equal,equal,changed]), patch.object(store, "refresh") as full:
            self.assertEqual(store.check().digest, original.digest)
            full.assert_not_called()
            self.assertIs(store.check(), full.return_value)
            full.assert_called_once()


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.
        self.events = queue.Queue()
        self.schedule = UpdateSchedule(self.events, clock=lambda: self.now)
        self.data = Mock(manifest={"patch": "16.23"})
        self.tft = Mock(meta={"patch": "16.24"})

    def test_startup_game_change_wait_backoff_then_periodic(self):
        s = self.schedule
        with patch("data_updates.threading.Thread"):
            self.assertFalse(s.start(enabled=True))
            self.now += 2
            self.assertTrue(s.start(enabled=True))
            s.finish(SyncResult(), self.data, self.tft)
            self.assertEqual(s.due, self.now+s.NORMAL)
            self.assertTrue(s.observe(GameVersion("16.25.1.2", "LCU"), self.data, self.tft))
            self.assertTrue(s.start(enabled=True))
            self.assertIn("等待海斗、云顶上游发布", s.finish(SyncResult(), self.data, self.tft))
            self.assertFalse(s.observe(GameVersion("16.25.9.3", "安装文件"), self.data, self.tft))
            self.assertFalse(s.start(enabled=True))
            self.now += s.WAITING
            self.assertTrue(s.start(enabled=True))
            self.data.manifest["patch"] = self.tft.meta["patch"] = "16.25"
            self.assertEqual(s.finish(SyncResult(), self.data, self.tft), "已是最新")
            self.now += s.NORMAL
            self.assertTrue(s.start(enabled=True))

    def test_manual_single_flight_while_disabled_and_failure_retry(self):
        s = self.schedule
        blocked, release_worker = threading.Event(), threading.Event()
        def fetch(manual, progress):
            self.assertTrue(manual)
            progress("检查中")
            blocked.set()
            release_worker.wait(2)
            return SyncResult(errors={"海斗": "校验失败"})
        with patch("data_updates.refresh_sources", side_effect=fetch):
            self.now += 10
            self.assertFalse(s.start(enabled=False))
            self.assertTrue(s.start(enabled=False, manual=True))
            self.assertTrue(blocked.wait(1))
            self.assertFalse(s.start(enabled=False, manual=True))
            release_worker.set()
            self.assertEqual(self.events.get(timeout=1), ("sync_progress", "检查中"))
            _, result = self.events.get(timeout=1)
            self.assertIn("校验失败", s.finish(result, self.data, self.tft))
            self.assertEqual(s.due, self.now+s.FAILED)

    def test_partial_source_failure_still_returns_other_verified_snapshot(self):
        with patch("data_updates.DataStore") as data, patch("data_updates.TFTStore") as tft:
            data.return_value.refresh.side_effect = OSError("offline")
            result = refresh_sources(manual=True)
            self.assertEqual(result.errors, {"海斗": "offline"})
            self.assertIs(result.tft, tft.return_value.refresh.return_value)
            self.assertIsNone(result.mayhem)


class HotReloadTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("overlay_app.SETTINGS", self.temp/"settings.json"))
        self.enterContext(patch("overlay_app.is_low_integrity", return_value=False))
        self.root = tk.Tk()
        self.app = App(self.root, monitor=False, hotkeys=False)

    def tearDown(self):
        self.app.close()
        self.app = self.root = None
        gc.collect()

    def test_event_hot_reloads_recommendations_dropdowns_and_keeps_roster_and_cards(self):
        app = self.app
        app.demo_team()
        app.ids = ("1389", "1030", "1053")
        app.layout = GameLayout(0, 0, 1920, 1080)
        original, seats, generation = app.data, app.state.players, app.runtime.mode.generation
        tables = deepcopy(original.tables)
        tables["heroes.json"]["99999"] = {"name": "新英雄", "title": "新称号", "championId": 99999}
        tables["augments.json"]["new"] = {"name": "新符文", "rarity": "gold"}
        tables["item_metadata.json"]["99999"] = {"name": "新装备"}
        snap = Snapshot(dict(original.manifest, seq=original.manifest["seq"]+1), tables)
        app.runtime.events.put(("sync_done", SyncResult(mayhem=snap)))
        self.root.after(100, self.root.quit)
        self.root.mainloop()
        self.assertIs(app.data, app.runtime.data)
        self.assertIn("新英雄 · 新称号", app.hero_picker["values"])
        self.assertIn("新装备 · 99999", app.item["values"])
        self.assertTrue(any(app.table.item(i,"values")[0]=="新符文" for i in app.table.get_children()))
        self.assertIs(app.state.players, seats)
        self.assertEqual(generation, app.runtime.mode.generation)
        self.assertEqual(len(app.overlay.drawn), 3)
        names = app.runtime.champion_names
        for fields in ({"championName": "新英雄"}, {"championTitle": "新称号"}, {"championId": 99999}):
            self.assertEqual(select_state({}, {"localPlayerCellId": 0, "myTeam": [dict(fields, cellId=0)]},
                                          champion_names=names).hero, "99999")
            self.assertEqual(live_update(State(), {"activePlayer": {"puuid": "me"},
                                        "allPlayers": [dict(fields, puuid="me")]}, names).hero, "99999")

    def test_tft_list_details_pin_and_floating_card_use_new_snapshot(self):
        app = self.app
        app.mode_buttons[TFT_STANDARD].invoke()
        app.guide.pin()
        gid = app.guide.pinned
        self.assertTrue(app.guide.float.visible)
        payload = TFTStore()._payload()
        guide = next(g for g in payload["guides"] if g["id"] == gid)
        guide["name"] = "【已更新攻略】"
        payload["guides"].append(dict(guide, id="new-guide", name="新增阵容"))
        snap = TFTStore(self.temp/"tft").publish(payload)
        app.reload_snapshots(None, snap)
        self.assertIs(app.runtime.tft, snap)
        self.assertEqual(app.guide.pinned, gid)
        self.assertTrue(app.guide.listing.exists("new-guide"))
        self.assertIn("已更新攻略", app.guide.details.get("1.0", "end"))
        self.assertIn("已更新攻略", app.guide.float.title.cget("text"))
        self.assertTrue(app.guide.float.visible)
        payload["guides"].remove(guide)
        app.reload_snapshots(None, TFTStore(self.temp/"tft").publish(payload))
        self.assertIsNone(app.guide.pinned)
        self.assertFalse(app.guide.float.visible)

    def test_scanner_catalog_swap_preserves_visible_slots_and_invalidates_cached_ocr(self):
        data = self.app.data
        scan = Scanner(data.augments, None)
        tft = TFTScanner(self.app.tft_data.lookup, None)
        for scanner in (scan,tft):
            scanner.visible = ("first","second","third")
            scanner.cache[0] = object()
        scan.set_catalog(dict(data.augments, new={"name": "未来强化符文"}))
        tft.set_catalog([*self.app.tft_data.lookup, "未来云顶符文"])
        self.assertEqual(scan.matcher.match("未来强化符文"), "new")
        self.assertEqual(tft.match_title("未来云项符文", retry=True), "未来云顶符文")
        self.assertIsNone(tft.match_title("云顶符文", retry=True))
        for scanner in (scan,tft):
            self.assertEqual(scanner.visible, ("first","second","third"))
            self.assertFalse(scanner.cache)

    def test_running_ocr_worker_adopts_both_catalogs_without_restart(self):
        runtime = self.app.runtime
        self.enterContext(patch("runtime.WinOCR"))
        mayhem_seen, tft_seen, started = threading.Event(), threading.Event(), threading.Event()
        def mayhem_scan(scanner, *_args, **_kwargs):
            started.set()
            if scanner.matcher.exact("新增海斗符文") == "new":
                mayhem_seen.set()
            return ScanEvent("WAIT")
        def tft_scan(scanner, *_args, **_kwargs):
            if scanner.match_title("新增云顶符文") == "新增云顶符文":
                tft_seen.set()
            return ScanEvent("WAIT")
        self.enterContext(patch.object(Scanner, "scan", mayhem_scan))
        self.enterContext(patch.object(TFTScanner, "scan", tft_scan))
        runtime.configure(True, GameLayout(0, 0, 1920, 1080))
        worker = threading.Thread(target=runtime._scanner)
        runtime.threads.append(worker)
        worker.start()
        self.assertTrue(started.wait(2))
        old = runtime.data
        tables = dict(old.tables)
        tables["augments.json"] = dict(old.augments, new={"name": "新增海斗符文", "rarity": "gold"})
        payload = TFTStore()._payload()
        payload["augments"]["new"] = {"name": "新增云顶符文", "tier": 2}
        runtime.reload_data(Snapshot(dict(old.manifest, seq=old.manifest["seq"]+1), tables),
                            TFTStore(self.temp/"tft").publish(payload))
        self.assertTrue(mayhem_seen.wait(2))
        runtime.configure(True, TFTLayout(0, 0, 1920, 1080), profile=TFT_STANDARD)
        self.assertTrue(tft_seen.wait(2))
        self.assertEqual(runtime.threads, [worker])

    def test_program_update_separate_from_data_and_blocked_during_match(self):
        app = self.app
        from portable_update import Release
        app.program_event("app_release", Release("v1.10", 200, "a"*64))
        stage = self.temp/"upgrade"
        stage.mkdir()
        app.program_event("app_ready", stage)
        app.accept_state(State("InProgress", 2400, hero="51", game_id="a"))
        with patch("portable_update.install") as install, patch("overlay_app.messagebox.askyesno") as ask:
            app.program_button.invoke()
            install.assert_not_called()
            ask.assert_not_called()
            app.accept_state(State("Lobby"))
            ask.return_value = False
            app.program_button.invoke()
            ask.assert_called_once()
            install.assert_not_called()
            ask.return_value = True
            with patch.object(app, "close") as close:
                app.program_button.invoke()
                install.assert_called_once_with(stage)
                close.assert_called_once()

    def test_settings_roundtrip_and_manual_button_double_click(self):
        app = self.app
        self.assertTrue(app.auto_update.get())
        app.auto_update.set(False)
        app.auto_changed()
        self.assertFalse(update_preferences(app.settings_path)[0])
        with patch("data_updates.threading.Thread") as thread:
            app.check_button.invoke()
            app.check_button.invoke()
            self.assertTrue(app.check_button.instate(["disabled"]))
            self.assertEqual(thread.call_count, 1)

import ctypes
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import psutil
import requests

from lcu_client import Monitor, discover, flow_state, lock_credentials


def http_error(code):
    response = requests.Response()
    response.status_code = code
    return requests.HTTPError(response=response)


@unittest.skipUnless(os.name == "nt", "Windows discovery")
class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.lock = self.root / "LeagueClient" / "lockfile"
        self.lock.parent.mkdir()
        self.lock.write_text("LeagueClient:123:5678:fixture:https")
        self.enterContext(patch("psutil.disk_partitions", return_value=[]))
        self.procs = self.enterContext(patch("psutil.process_iter", return_value=[]))
        self.enterContext(patch("psutil.Process")).return_value.name.return_value = "LeagueClient.exe"

    def test_registry_both_hives_views_and_wegame_install(self):
        import winreg
        from contextlib import nullcontext
        for hive, product, view in ((winreg.HKEY_CURRENT_USER, "LOL", winreg.KEY_WOW64_64KEY),
                                    (winreg.HKEY_LOCAL_MACHINE, "LOL", winreg.KEY_WOW64_32KEY),
                                    (winreg.HKEY_LOCAL_MACHINE, "WeGame", winreg.KEY_WOW64_64KEY)):
            def registry(which, name, reserved, mask):
                if (which, name, mask) == (hive, "Software\\Tencent\\" + product, winreg.KEY_READ | view):
                    return nullcontext("test key")
                raise FileNotFoundError

            with self.subTest(product=product, hive=hive, view=view), patch("winreg.OpenKey", side_effect=registry), \
                    patch("winreg.QueryValueEx", return_value=(str(self.root), winreg.REG_SZ)):
                self.assertEqual(discover(), (5678, "fixture"))

    def test_query_limited_process_image_after_access_denied(self):
        proc = Mock(pid=123, info={"name": "LeagueClientUx.exe"})
        proc.cmdline.side_effect = proc.exe.side_effect = psutil.AccessDenied()
        self.procs.return_value = [proc]
        kernel = Mock()
        kernel.OpenProcess.return_value = 0x100000008

        def query(handle, flags, buf, size):
            self.assertEqual(handle.value, kernel.OpenProcess.return_value)
            buf.value = str(self.lock.with_name("LeagueClientUx.exe"))
            return True
        kernel.QueryFullProcessImageNameW.side_effect = query
        with patch("ctypes.windll.kernel32", kernel), patch("lcu_client._registry_dirs", return_value=[]):
            self.assertEqual(discover(), (5678, "fixture"))
        kernel.OpenProcess.assert_called_once_with(0x1000, False, 123)
        kernel.CloseHandle.assert_called_once()

    def test_wegame_sibling_library_root(self):
        import winreg
        from contextlib import nullcontext
        lock = self.root / "WeGameApps/英雄联盟/LeagueClient/lockfile"
        lock.parent.mkdir(parents=True)
        self.lock.replace(lock)
        def registry(hive, name, reserved, mask):
            if name.endswith("WeGame"):
                return nullcontext("test key")
            raise FileNotFoundError
        with patch("winreg.OpenKey", side_effect=registry), patch(
                "winreg.QueryValueEx", return_value=(str(self.root / "WeGame"), winreg.REG_SZ)):
            self.assertEqual(discover(), (5678, "fixture"))

    def test_shared_read_for_lockfile_with_delete_access(self):
        from ctypes import wintypes
        kernel = ctypes.windll.kernel32
        kernel.CreateFileW.restype = wintypes.HANDLE
        # An existing DELETE-access handle requires subsequent opens to share delete.
        handle = kernel.CreateFileW(str(self.lock), 0x00010000, 7, None, 3, 0, None)
        self.assertNotEqual(handle, wintypes.HANDLE(-1).value)
        self.addCleanup(kernel.CloseHandle, wintypes.HANDLE(handle))
        with self.assertRaises(PermissionError):
            self.lock.read_text()
        self.assertEqual(lock_credentials(self.lock), (5678, "fixture"))

    def test_fixed_drive_lock_survives_denied_enumeration_and_pid_open(self):
        real = self.root / "WeGameApps/英雄联盟/LeagueClient/lockfile"
        real.parent.mkdir(parents=True)
        self.lock.replace(real)
        self.procs.side_effect = psutil.AccessDenied()
        with (patch("psutil.Process", side_effect=psutil.AccessDenied()),
              patch("lcu_client._process_image", return_value=None),
              patch("lcu_client._registry_dirs", return_value=[]),
              patch("psutil.disk_partitions", return_value=[Mock(mountpoint=self.root, opts="rw,fixed")])):
            self.assertEqual(discover(), (5678, "fixture"))

    def test_bypass_rejected_candidate_and_reject_non_client_pid(self):
        second = self.root / "lockfile"
        second.write_text("LeagueClient:123:5432:otherfixture:https")
        with patch("lcu_client._registry_dirs", return_value=[]):
            self.assertEqual(discover(self.root, skip={(5432, "otherfixture")}), (5678, "fixture"))
        with (patch("psutil.Process", side_effect=psutil.AccessDenied()),
              patch("lcu_client._process_image", return_value=self.root / "unrelated.exe")):
            self.assertIsNone(lock_credentials(self.lock))


class ChampSelectTests(unittest.TestCase):
    phase = "/lol-gameflow/v1/gameflow-phase"
    flow = "/lol-gameflow/v1/session"
    draft = "/lol-champ-select/v1/session"
    current = "/lol-summoner/v1/current-summoner"

    def setUp(self):
        self.m = Monitor()
        self.addCleanup(self.m.close)
        self.api = self.m.api = Mock()
        self.m.live.get = Mock(side_effect=requests.ConnectionError())
        self.team = [{"cellId": 2, "puuid": "p-self", "gameName": "我", "tagLine": "CN", "championId": 51},
                     {"cellId": 3, "puuid": "p-ally", "summonerName": "队友", "championId": 99}]
        self.game = {"gameData": {"gameId": 77, "queue": {"id": 2400}}}
        self.session = {"localPlayerCellId": "2", "myTeam": self.team}
        self.packets = {self.phase: "ChampSelect", self.flow: self.game, self.draft: self.session}
        self.paths = []
        def get(path):
            self.paths.append(path)
            packet = self.packets.get(path, http_error(404))
            if isinstance(packet, Exception):
                raise packet
            return packet
        self.api.get.side_effect = get

    def test_queue_mode_map_and_transitional_queue(self):
        for q, mode, map_id, all_aram, allowed in (
                (0, "", 0, False, True), (0, "", 12, False, True), (0, "CLASSIC", 11, False, False),
                (2400, "", 0, False, True), (3141, "KIWI", 0, False, True), (3141, "ARAM", 12, False, True),
                (450, "ARAM", 12, False, False), (450, "ARAM", 12, True, True), (420, "CLASSIC", 11, True, False)):
            with self.subTest(queue=q, mode=mode, map_id=map_id):
                self.m.last = None
                self.game.update(gameData={"queue": {"id": str(q), "gameMode": mode}}, map={"id": map_id})
                state = self.m.poll(all_aram)
                self.assertEqual((state.game_mode, state.map_number, state.lcu_connected), (mode, map_id, True))
                self.assertEqual(bool(state.players), allowed)
                self.assertFalse(state.scan_enabled(all_aram))
        self.game.clear()
        self.game["gameData"] = {"queueId": 999, "gameMode": "kiwi", "mapId": "12"}
        state = self.m.poll()
        self.assertEqual((state.queue, state.game_mode, state.map_number, state.hero), (999, "KIWI", 12, "51"))

    def test_transient_endpoints_retry_without_discarding_session_or_roster(self):
        self.packets[self.flow] = http_error(404)
        first = self.m.poll()
        self.assertEqual((first.queue, first.hero), (0, "51"))
        self.packets[self.flow] = self.game
        updated = self.m.poll()
        for path, error in ((self.draft, http_error(404)), (self.phase, http_error(500)),
                            (self.flow, http_error(503)), (self.phase, requests.ReadTimeout())):
            with self.subTest(path=path):
                self.paths.clear()
                before = self.packets[path]
                self.packets[path] = error
                state = self.m.poll()
                self.assertIs(self.m.api, self.api)
                self.assertTrue(state.lcu_connected)
                self.assertEqual((state.queue, state.hero, state.players), (2400, "51", updated.players))
                self.packets[path] = before
                self.assertEqual(self.m.poll().hero, "51")
                self.api.session.close.assert_not_called()

    def test_first_draft_404_keeps_connection_and_next_poll_works(self):
        self.packets[self.draft] = http_error(404)
        pending = self.m.poll()
        self.assertTrue(pending.lcu_connected)
        self.assertFalse(pending.players)
        self.packets[self.draft] = self.session
        self.assertEqual(self.m.poll().hero, "51")
        self.api.session.close.assert_not_called()

    def test_log_replay_gameflow_zero_id_and_live_selections(self):
        source = Path(__file__).with_name("fixtures") / "cn_mayhem_gameflow_2026-12-09.json"
        log = json.loads(source.read_bytes())
        self.packets[self.flow] = log["select_gameflow"]
        first = self.m.poll()
        self.assertEqual((first.game_id, first.queue, first.game_mode, first.map_number, first.hero),
                         ("", 2400, "KIWI", 12, "51"))
        finished = log["loading_gameflow"]
        self.assertEqual(flow_state("GameStart", finished).game_mode, "KIWI")
        self.packets[self.flow] = finished
        self.packets[self.phase] = "GameStart"
        later = self.m.poll()
        self.assertEqual((later.game_id, later.match_key, later.hero), ("9002", first.match_key, "81"))

    def test_draft_id_disagrees_with_gameflow_but_pick_and_bench_update(self):
        self.session.update(gameId="8001", benchChampions=[{"championId": 81}])
        first = self.m.poll()
        self.assertEqual((first.game_id, first.hero, first.bench), ("77", "51", ["81"]))
        self.team[0]["championId"] = 81
        self.session["benchChampions"] = [{"championId": 51}]
        self.game["gameData"]["gameId"] = "9002"
        swapped = self.m.poll()
        self.assertEqual((swapped.game_id, swapped.match_key, swapped.hero, swapped.bench),
                         ("9002", first.match_key, "81", ["51"]))
        self.session["myTeam"] = []
        self.session["benchChampions"] = []
        partial = self.m.poll()
        self.assertEqual((partial.match_key, partial.hero, partial.bench), (first.match_key, "81", []))
        self.session.update(gameId=8002, myTeam=self.team)
        self.assertNotEqual(self.m.poll().match_key, first.match_key)

    def test_auth_failure_or_connection_loss_triggers_immediate_rediscovery(self):
        for path, error in ((self.phase, http_error(401)), (self.flow, requests.ConnectionError())):
            with self.subTest(path=path):
                self.m.api = self.api
                before = self.packets[path]
                self.packets[path] = error
                state = self.m.poll()
                self.assertIsNone(self.m.api)
                self.assertFalse(state.lcu_connected)
                self.assertEqual(self.m.next_discovery, 0)
                self.packets[path] = before
        self.assertEqual(self.api.session.close.call_count, 2)

    def test_discovery_retries_after_short_interval(self):
        self.m.api = None
        with patch("lcu_client.discover", return_value=None) as lookup, \
                patch("lcu_client.time.monotonic", side_effect=[10., 10., 11., 11.6, 11.6]):
            for _ in range(3):
                self.assertFalse(self.m.poll().lcu_connected)
            self.assertEqual(lookup.call_count, 2)

    def test_missing_local_cell_draft_intent_and_actions(self):
        self.session.pop("localPlayerCellId")
        self.team[0].update(championId="0", championPickIntent=22, nameVisibilityType="HIDDEN")
        self.team[1].update(nameVisibilityType="ANONYMIZED")
        self.session["actions"] = [[{"actorCellId": "2", "championId": 123, "type": "pick"},
                                    {"actorCellId": 2, "championId": 33, "type": "ban"}]]
        self.packets[self.current] = {"puuid": "p-self", "gameName": "我", "tagLine": "CN", "summonerId": 77}
        state = self.m.poll()
        me, other = state.players
        self.assertEqual((me.cell, me.me, me.hidden, me.name, me.puuid, state.hero),
                         (2, True, False, "我#CN", "p-self", "22"))
        self.assertTrue(other.hidden)
        self.assertEqual((other.name, other.puuid, other.summoner), ("匿名队友", "", ""))
        self.session["localPlayerCellId"] = -1
        self.team[0].update(championPickIntent=0, puuid="", summonerId="77")
        state = self.m.poll()
        self.assertEqual((state.hero, state.players[0].puuid, state.players[0].me), ("123", "p-self", True))

    def test_puuid_chain_id_and_champ_select_slot_fallbacks(self):
        self.team[1].update(summonerName="", summonerId=0, nameVisibilityType="UNHIDDEN")
        cached = "/lol-summoner/v1/summoners-by-puuid-cached/p-ally"
        self.packets[cached] = {"riotId": "队友#CN", "puuid": "p-ally"}
        ally = self.m.poll().players[1]
        self.assertEqual((ally.name, ally.hidden), ("队友#CN", False))
        self.assertLess(self.paths.index("/lol-summoner/v2/summoners/puuid/p-ally"), self.paths.index(cached))
        self.m.names.clear()
        self.packets.pop(cached)
        self.team[1]["summonerId"] = 999
        by_id = "/lol-summoner/v1/summoners/999"
        self.packets[by_id] = {"summonerName": "按ID补全"}
        self.assertEqual(self.m.poll().players[1].name, "按ID补全")
        self.paths.clear()
        self.team[1].update(summonerId=0, puuid="", championId=0)
        self.packets["/lol-champ-select/v1/summoners/3"] = {
            "gameName": "按槽位补全", "tagLine": "CN", "puuid": "p-slot", "championId": 33}
        state = self.m.poll()
        self.assertEqual((state.players[1].name, state.players[1].puuid, state.players[1].hero),
                         ("按槽位补全#CN", "p-slot", "33"))
        self.assertEqual(state.hero, "51")

    def test_slot_visibility_and_independent_teammate_failure(self):
        self.team[1].update(championId=0, summonerName="", summonerId=0)
        self.packets["/lol-summoner/v2/summoners/puuid/p-ally"] = requests.ReadTimeout()
        self.packets["/lol-champ-select/v1/summoners/3"] = {"nameVisibilityType": "HIDDEN", "championId": 77}
        state = self.m.poll()
        self.assertTrue(state.players[0].me)
        self.assertEqual((state.hero, state.players[0].name), ("51", "我#CN"))
        ally = state.players[1]
        self.assertEqual((ally.name, ally.puuid, ally.hidden, ally.hero), ("匿名队友", "", True, "77"))
        self.assertIs(self.m.api, self.api)

    def test_slot_only_local_identity(self):
        self.session["localPlayerCellId"] = 99
        self.team[0].update(nameVisibilityType="HIDDEN", puuid="", championId=0)
        self.packets[self.current] = {"puuid": "p-self", "gameName": "本人", "tagLine": "CN"}
        self.packets["/lol-champ-select/v1/summoners/2"] = {
            "nameVisibilityType": "HIDDEN", "puuid": "p-self", "championId": 51}
        state = self.m.poll()
        self.assertEqual((state.players[0].name, state.players[0].me, state.hero), ("本人#CN", True, "51"))

    def test_optional_lookup_budget_preserves_draft_and_prioritizes_local(self):
        self.team.reverse()
        self.team[0].update(summonerName="", championId=0)
        self.team[1].update(gameName="", championId=0)
        self.packets[self.current] = {"gameName": "本人", "puuid": "p-self"}
        own_slot = "/lol-champ-select/v1/summoners/2"
        self.packets[own_slot] = {"championId": 51}
        now = [100.]
        read = self.api.get.side_effect
        def slow(path):
            value = read(path)
            if path in (self.current, own_slot):
                now[0] += .65
            return value
        self.api.get.side_effect = slow
        with patch("lcu_client.time.monotonic", side_effect=lambda: now[0]):
            state = self.m.poll()
        self.assertEqual((state.hero, state.players[1].me, state.players[1].name), ("51", True, "本人"))
        self.assertFalse(state.players[0].name)
        self.assertEqual(self.paths[-2:], [self.current, own_slot])

    def test_partial_live_reply_keeps_lcu_mode_without_claiming_2999_active(self):
        self.packets[self.phase] = "GameStart"
        self.game.update(gameData={"queue": {"id": 999, "gameMode": "KIWI"}, "mapId": 12})
        self.m.live.get.side_effect = None
        self.m.live.get.return_value = {}
        state = self.m.poll()
        self.assertEqual((state.game_mode, state.map_number, state.live, state.scan_enabled()), ("KIWI", 12, False, True))

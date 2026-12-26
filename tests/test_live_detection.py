import unittest
from unittest.mock import Mock, patch

import psutil
import requests

from augment_scanner import GameLayout, _game_process, foreground_layout
from lcu_client import Monitor


class LiveDetectionTests(unittest.TestCase):
    def setUp(self):
        self.monitor = Monitor()
        self.addCleanup(self.monitor.close)
        self.discover = self.enterContext(patch("lcu_client.discover", return_value=None))
        self.game = {"gameMode": "KIWI", "mapNumber": 12, "gameTime": 303.25}
        self.payload = {"gameData": self.game}
        self.live = self.enterContext(patch.object(self.monitor.live, "get", return_value=self.payload))

    def lcu(self, queue, phase="InProgress"):
        api = self.monitor.api = Mock()
        def get(path):
            if path.endswith("/gameflow-phase"):
                return phase
            return {"gameData": {"gameId": 123, "queue": {"id": queue}}}
        api.get.side_effect = get
        return api

    def test_midgame_without_lcu_or_resolved_player(self):
        self.payload.update(activePlayer={"riotId": "A#CN"}, allPlayers=[{"riotId": "A#XX"}])
        self.discover.side_effect = psutil.AccessDenied()
        state = self.monitor.poll()
        self.assertTrue(state.scan_enabled())
        self.assertEqual((state.phase, state.game_mode, state.map_number, state.live, state.hero),
                         ("InProgress", "KIWI", 12, True, ""))
        self.assertEqual(state.queue, 0)
        self.live.assert_called_once_with("/liveclientdata/allgamedata")
        self.assertIsNone(self.monitor.live.session.auth)

    def test_live_mode_map_and_non_aram(self):
        for mode, map_name, allowed in (("aram", "Map12", True), ("", "Map14", True),
                                        ("CLASSIC", "Map11", False), ("PRACTICETOOL", "Map12", False),
                                        ("", "Map11", False), ("", "", False)):
            with self.subTest(mode=mode, map_name=map_name):
                self.game.clear()
                self.game.update(gameMode=mode, mapName=map_name)
                self.assertEqual(self.monitor.poll().scan_enabled(), allowed)

    def test_lcu_reconnect_while_2999_remains_up(self):
        api = self.lcu(2400, "Reconnect")
        self.assertTrue(self.monitor.poll().scan_enabled())
        api.get.side_effect = requests.ConnectionError()
        self.game["gameTime"] += 1
        state = self.monitor.poll()
        self.assertTrue(state.scan_enabled())
        self.assertEqual((state.phase, state.queue, state.game_id), ("InProgress", 2400, "123"))
        self.live.side_effect = requests.ConnectionError()
        self.assertFalse(self.monitor.poll().scan_enabled())

    def test_known_queue_overrides_live_inference_and_lost_lcu(self):
        self.game["gameMode"] = "ARAM"
        api = self.lcu(450)
        state = self.monitor.poll()
        self.assertFalse(state.scan_enabled())
        self.assertTrue(state.scan_enabled(all_aram=True))
        api.get.side_effect = requests.HTTPError()
        self.assertFalse(self.monitor.poll().scan_enabled())
        self.lcu(420)
        self.assertFalse(self.monitor.poll(all_aram=True).scan_enabled(True))

    def test_live_during_stale_lobby_and_unknown_queue(self):
        for phase in ("Lobby", "GameStart", "Reconnect", "InProgress"):
            with self.subTest(phase=phase):
                self.lcu(0, phase)
                self.assertTrue(self.monitor.poll().scan_enabled())


class ForegroundTests(unittest.TestCase):
    def test_class_localized_process_and_client_coordinates(self):
        user = Mock()
        user.GetForegroundWindow.return_value = 11
        user.IsIconic.return_value = False
        name = "rIOtWindowClass"
        def get_class(hwnd, buf, size):
            buf.value = name
        def client_rect(hwnd, ref):
            ref._obj.right, ref._obj.bottom = 2560, 1600
            return True
        def client_origin(hwnd, ref):
            ref._obj.x, ref._obj.y = -1600, 43
            return True
        def pid(hwnd, ref):
            ref._obj.value = 101
        user.GetClassNameW.side_effect = get_class
        user.GetClientRect.side_effect = client_rect
        user.ClientToScreen.side_effect = client_origin
        user.GetWindowThreadProcessId.side_effect = pid
        with patch("ctypes.windll.user32", user), patch("psutil.Process") as process:
            expected = GameLayout(-1600, 43, 2560, 1600)
            self.assertEqual(foreground_layout(), expected)
            process.assert_not_called()
            name = "LocalizedClass"
            process.return_value.name.return_value = "LEAGUE OF LEGENDS.EXE"
            self.assertEqual(foreground_layout(), expected)
            process.return_value.name.return_value = "LeagueClientUx.exe"
            self.assertIsNone(foreground_layout())
            name = "RiotWindowClass"
            user.IsIconic.return_value = True
            self.assertIsNone(foreground_layout())

    def test_limited_process_query_after_access_denied(self):
        kernel = Mock()
        kernel.OpenProcess.return_value = 0x100000080
        def path(handle, flags, buffer, size):
            buffer.value = r"E:\WeGameApps\英雄联盟\Game\League of Legends.exe"
            return True
        kernel.QueryFullProcessImageNameW.side_effect = path
        with patch("psutil.Process", side_effect=psutil.AccessDenied()), patch("ctypes.windll.kernel32", kernel):
            self.assertTrue(_game_process(100))
            kernel.CloseHandle.assert_called_once()
            kernel.OpenProcess.return_value = 0
            self.assertFalse(_game_process(100))

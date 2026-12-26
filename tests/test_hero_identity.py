import unittest
from unittest.mock import Mock, patch

import requests

from lcu_client import Monitor, State, champion_name_map, live_update, select_state


class HeroIdentityTests(unittest.TestCase):
    def test_tagged_active_and_untagged_cn_legacy_row(self):
        for fields, expected in (({"summonerName": " BIG   twin "}, "1"),
                                 ({"summonerName": "Big twin", "tagLine": "OTHER"}, ""),
                                 ({"riotId": "Big twin#cn", "riotIdGameName": "old", "riotIdTagLine": "OLD"}, "1")):
            with self.subTest(fields=fields):
                row = dict(fields, championName="黑暗之女", items=[{"itemID": 4646}])
                state = live_update(State(), {"activePlayer": {"riotId": "Big twin # CN"}, "allPlayers": [row]},
                                    champion_name_map({"1": {"name": "安妮", "title": "黑暗之女"}}))
                self.assertEqual((state.hero, state.items), (expected, ["4646"] if expected else []))

    def test_full_id_legacy_name_and_stable_ids(self):
        rows = [
            {"riotId": "Twin#EU", "summonerName": "old-two", "puuid": "other", "championId": 12},
            {"riotIdGameName": "Twin", "riotIdTagLine": "CN", "summonerName": "old-one",
             "summonerId": 123, "puuid": "local", "championId": 22},
        ]
        for identity, expected in (
            ({"riotId": " twin #cn "}, "22"), ({"summonerName": "OLD-one"}, "22"),
            ({"summonerId": "123"}, "22"), ({"puuid": "LOCAL"}, "22"),
            ({"summonerName": "Twin"}, ""), ({"riotId": "Twin#NA"}, ""),
            ({"puuid": "unknown", "riotId": "Twin#CN"}, ""),
        ):
            with self.subTest(identity=identity):
                state = live_update(State(), {"activePlayer": identity, "allPlayers": rows})
                self.assertEqual(state.hero, expected)
                self.assertEqual(len(state.players), int(bool(expected)))

    def test_champion_id_raw_alias_and_localized_title(self):
        names = champion_name_map({"145": {"name": "卡莎", "title": "虚空之女"},
                                   "1": {"title": "重名"}, "2": {"name": "重名"}})
        for fields, expected in (
            ({"championId": "0022", "championName": "Annie"}, "22"),
            ({"championId": "bad", "rawChampionName": "game_character_displayname_Kaisa"}, "145"),
            ({"rawChampionName": None, "championName": "Kai’Sa"}, "145"),
            ({"championName": "虚空之女"}, "145"), ({"championName": "卡莎"}, "145"),
            ({"championId": -1, "championName": "重名"}, ""),
        ):
            with self.subTest(fields=fields):
                state = live_update(State(), {"activePlayer": {"puuid": "me"},
                                    "allPlayers": [dict(fields, puuid="me")]}, names)
                self.assertEqual((state.hero, state.players[0].hero), (expected, expected))

    def test_live_team_uses_local_side_and_local_inventory(self):
        rows = [{"riotId": "Me#XX", "team": "ORDER", "championId": 77, "items": [{"itemID": 999}]},
                {"riotId": "Ally#CN", "team": "CHAOS", "championName": "Annie"},
                {"riotId": "Me#CN", "team": "CHAOS", "championId": 22, "items": [{"itemID": 3006}],
                 "isDead": True, "level": 7}]
        state = live_update(State(), {"allPlayers": rows, "activePlayer": {"riotId": "Me#CN"}})
        self.assertEqual([(p.hero, p.me) for p in state.players], [("1", False), ("22", True)])
        self.assertEqual((state.level, state.dead, state.items), (7, True, ["3006"]))
        rows[-1]["items"] = []
        live_update(state, {"allPlayers": rows, "activePlayer": {"riotId": "Me#CN"}})
        self.assertEqual(state.items, [])

    def test_draft_self_from_full_id_and_completed_pick(self):
        draft = {"myTeam": [{"cellId": 1, "riotId": "Twin#EU", "championId": 12},
                            {"cellId": 0, "riotId": "Twin#CN", "championPickIntent": 1}],
                 "actions": [[{"actorCellId": 0, "type": "pick", "completed": True, "championId": 22}]]}
        state = select_state({}, draft, {"riotId": "Twin#CN"})
        self.assertEqual((state.hero, [p.me for p in state.players]), ("22", [False, True]))
        self.assertEqual(select_state({}, draft, {"gameName": "Twin"}).hero, "")

    def test_scan_in_approved_phases_without_2999(self):
        for phase in ("GameStart", "Reconnect", "InProgress"):
            with self.subTest(phase=phase):
                self.assertTrue(State(phase, 2400).scan_enabled())
                self.assertTrue(State(phase, 999, game_mode="KIWI").scan_enabled())
                self.assertFalse(State(phase, 450).scan_enabled())
                self.assertTrue(State(phase, 450).scan_enabled(True))
                self.assertFalse(State(phase, 420, game_mode="KIWI").scan_enabled(True))
                self.assertFalse(State(phase).scan_enabled())
        self.assertFalse(State("ChampSelect", 2400).scan_enabled())
        self.assertFalse(State("Lobby", 2400).scan_enabled())


class SessionIdentityTests(unittest.TestCase):
    def setUp(self):
        self.monitor = Monitor()
        self.addCleanup(self.monitor.close)
        self.monitor.api = Mock()
        self.game = {"queue": {"id": 2400}}
        self.draft = {"localPlayerCellId": 1, "myTeam": [
            {"cellId": 0, "championId": 1, "nameVisibilityType": "HIDDEN"},
            {"cellId": 1, "championId": 22, "riotId": "Me#CN", "puuid": "mine"}]}
        self.packets = {"/lol-gameflow/v1/gameflow-phase": "ChampSelect",
                        "/lol-gameflow/v1/session": {"gameData": self.game},
                        "/lol-champ-select/v1/session": self.draft,
                        "/lol-summoner/v1/current-summoner": {"puuid": "mine", "riotId": "Me#CN"}}
        self.monitor.api.get.side_effect = self.packets.get
        self.monitor.live.get = Mock(side_effect=requests.ConnectionError())
        self.enterContext(patch("lcu_client.discover", return_value=None))

    def phase(self, value):
        self.packets["/lol-gameflow/v1/gameflow-phase"] = value

    def test_draft_to_loading_then_late_real_id_and_new_game(self):
        first = self.monitor.poll()
        self.assertTrue(first.session_key)
        self.assertEqual(first.game_id, "")
        self.phase("GameStart")
        self.game.clear()
        loading = self.monitor.poll()
        self.assertEqual((loading.session_key, loading.hero, loading.queue, loading.live),
                         (first.session_key, "22", 2400, False))
        self.assertEqual(loading.players, first.players)
        self.assertTrue(loading.scan_enabled())
        self.phase("InProgress")
        self.game["gameId"] = 44
        live = self.monitor.poll()
        self.assertEqual((live.game_id, live.session_key), ("44", first.session_key))
        self.phase("Reconnect")
        self.assertEqual(self.monitor.poll().session_key, first.session_key)
        self.game["gameId"] = 45
        new = self.monitor.poll()
        self.assertNotEqual(new.session_key, first.session_key)
        self.assertEqual((new.players, new.hero, new.queue), ([], "", 0))

    def test_flow_only_midgame_matches_both_teams_and_selection(self):
        self.phase("Reconnect")
        self.game.update(teamOne=[{"summonerId": 123, "championId": 99}],
                         teamTwo=[{"summonerId": 456, "championId": 22},
                                  {"summonerId": 12, "puuid": "mine", "riotId": "Me#CN"}],
                         playerChampionSelections=[{"summonerId": "12", "championId": 81}])
        state = self.monitor.poll()
        self.assertEqual([(p.hero, p.me) for p in state.players], [("22", False), ("81", True)])
        self.assertEqual((state.hero, state.live, state.scan_enabled()), ("81", False, True))

    def test_session_phase_fallback_and_queue_survive_missing_flow(self):
        self.game["gameId"] = 12
        first = self.monitor.poll()
        self.phase(None)
        self.packets["/lol-gameflow/v1/session"]["phase"] = "GameStart"
        loading = self.monitor.poll()
        self.assertEqual((loading.phase, loading.live, loading.scan_enabled()), ("GameStart", False, True))
        self.phase("Reconnect")
        self.packets["/lol-gameflow/v1/session"] = {}
        state = self.monitor.poll()
        self.assertEqual((state.game_id, state.session_key, state.queue, state.hero, state.scan_enabled()),
                         ("12", first.session_key, 2400, "22", True))

    def test_lcu_identity_disambiguates_live_short_name_and_rejects_wrong_tag(self):
        self.monitor.poll()
        self.phase("InProgress")
        rows = [{"riotId": "Me#XX", "team": "ORDER", "championId": 12},
                {"riotId": "Me#CN", "team": "CHAOS", "championId": 51}]
        self.monitor.live.get.side_effect = lambda path: (
            {"gameData": {"gameMode": "KIWI"}, "allPlayers": rows, "activePlayer": {"gameName": "Me"}}
            if path.endswith("/allgamedata") else None)
        state = self.monitor.poll()
        self.assertEqual(state.hero, "51")
        rows.pop()
        rows[0]["items"] = [{"itemID": 999}]
        state = self.monitor.poll()
        self.assertEqual((state.hero, state.items), ("51", []))

    def test_lobby_ends_unidentified_session(self):
        first = self.monitor.poll()
        self.phase("Lobby")
        lobby = self.monitor.poll()
        self.assertEqual((lobby.session_key, lobby.hero, lobby.players), ("", "", []))
        self.phase("ChampSelect")
        self.assertNotEqual(self.monitor.poll().session_key, first.session_key)

    def test_draft_id_then_lcu_disconnect_live_clock_reset(self):
        self.draft["gameId"] = 31
        draft = self.monitor.poll()
        self.monitor.api = None
        payload = {"gameData": {"gameMode": "KIWI", "mapNumber": 12, "gameTime": 60},
                   "allPlayers": [{"team": "CHAOS", "riotId": "Me#CN", "championId": 81},
                                  {"team": "CHAOS", "riotId": "Hidden#CN", "puuid": "private", "championId": 99}],
                   "activePlayer": {"riotId": "Me#CN"}}
        self.monitor.live.get.side_effect = None
        self.monitor.live.get.return_value = payload
        state = self.monitor.poll()
        self.assertEqual((state.session_key, state.game_id, state.hero, state.queue),
                         (draft.session_key, "31", "81", 2400))
        me, other = state.players
        self.assertEqual((me.cell, me.puuid, me.hero, other.hidden, other.puuid), (1, "mine", "81", True, ""))
        self.assertEqual(draft.players[1].hero, "22")
        payload["gameData"]["gameTime"] = 1
        restarted = self.monitor.poll()
        self.assertNotEqual(restarted.session_key, state.session_key)
        self.assertEqual((restarted.game_id, restarted.queue), ("", 0))

    def test_split_live_endpoints_on_cold_start(self):
        self.monitor.api = None
        responses = {"playerlist": [{"riotId": "X#NA", "championId": 99, "team": "ORDER"},
                                    {"riotId": "X#CN", "championId": 81, "team": "CHAOS"}],
                     "activeplayername": "X#CN", "gamestats": {"gameMode": "KIWI", "gameTime": 4}}
        def live_get(path):
            if path.endswith("/allgamedata"):
                raise requests.HTTPError()
            return responses[path.rsplit("/", 1)[1]]
        self.monitor.live.get.side_effect = live_get
        state = self.monitor.poll()
        self.assertEqual((state.hero, len(state.players), state.scan_enabled()), ("81", 1, True))

    def test_stale_2999_cannot_override_new_lcu_game(self):
        self.game.update(gameId=88)
        self.monitor.poll()
        self.phase("GameStart")
        self.monitor.live.get.side_effect = None
        self.monitor.live.get.return_value = {"gameData": {"gameId": 87, "gameMode": "CLASSIC"},
            "activePlayer": {"riotId": "Me#CN"}, "allPlayers": [{"riotId": "Me#CN", "championId": 99}]}
        state = self.monitor.poll()
        self.assertEqual((state.hero, state.game_id, state.live, state.scan_enabled()), ("22", "88", False, True))

    def test_current_champion_endpoint_for_empty_local_pick(self):
        self.draft["myTeam"][1]["championId"] = 0
        self.packets["/lol-champ-select/v1/current-champion"] = 51
        state = self.monitor.poll()
        self.assertEqual((state.hero, state.players[1].hero), ("51", "51"))

import unittest
from unittest.mock import Mock, patch

import requests

from lcu_client import LocalAPI, Monitor, Player, live_update, State
from mmr_estimator import Estimate, HistoryProvider, band, estimate, team_summary


def game(i, win, queue=2400):
    return {"gameId": i, "gameCreation": i, "queueId": queue,
            "participantIdentities": [{"participantId": 3, "player": {"puuid": "p"}}],
            "participants": [{"participantId": 3, "stats": {"win": win}}]}


class EstimateTests(unittest.TestCase):
    def test_mixed_id_types_nested_current_format_and_remake(self):
        from_match_history = game("8", True, " 2400 ")
        from_match_history["gameCreation"] = "202"
        duplicate = {"info": {"gameId": 8, "gameCreation": 201, "gameMode": "kiwi",
                              "participants": [{"puuid": "p", "win": False}]}}
        early_surrender = {"info": {"gameId": 9, "gameCreation": 205, "queueId": 2400,
                                    "participants": [{"puuid": "p", "win": True,
                                                      "gameEndedInEarlySurrender": True}]}}
        ordinary = {"info": {"gameId": 10, "gameCreation": 200, "queueId": 450, "gameMode": "KIWI",
                             "participants": [{"puuid": "p", "win": True}]}}
        result = estimate({"games": {"games": [duplicate, ordinary, from_match_history, early_surrender]}}, {}, "p")
        self.assertEqual((result.games, result.wins, result.streak), (1, 1, 1))

    def test_history_smaller_window_and_optional_rank_failure(self):
        api = Mock()
        response = requests.Response()
        response.status_code = 400
        api.get.side_effect = [requests.HTTPError(response=response), {"games": [game(2, True)]},
                               requests.ReadTimeout()]
        estimate_for_player = HistoryProvider(api).lookup(Player(2, "", "", puuid="p"))
        self.assertEqual((estimate_for_player.games, estimate_for_player.wins), (1, 1))
        self.assertTrue(api.get.call_args_list[0].args[0].endswith("endIndex=39"))
        self.assertTrue(api.get.call_args_list[1].args[0].endswith("endIndex=19"))
        api.get.side_effect = None
        api.get.return_value = {"games": {"unexpected": []}}
        self.assertTrue(HistoryProvider(api).lookup(Player(2, "", "", puuid="p")).retryable)

    def test_regional_history_ids_and_kiwi_variant(self):
        match = game(1, True, "2400")
        match["participants"][0]["participantId"] = "3"
        variant = game(2, True, 9999)
        variant["gameMode"] = "KIWI"
        other = game(3, True)
        other["participants"][0]["puuid"] = "someone-else"
        result = estimate({"games": [match, variant, other]}, {}, "p")
        self.assertEqual((result.games, result.wins), (2, 2))

    def test_empty_filtered_and_remake(self):
        remake = game(3, True)
        remake["participants"][0]["stats"]["gameEndedInEarlySurrender"] = True
        for games in ([], [game(1, True, 450), remake]):
            e = estimate({"games": games}, {}, "p")
            self.assertEqual((e.score, e.games, e.confidence), (None, 0, "—"))
        self.assertEqual(team_summary([Estimate()]), (None, "all", 0))

    def test_private_anonymous_and_denied(self):
        api = Mock()
        provider = HistoryProvider(api)
        self.assertEqual(provider.lookup(Player(2, "", "", hidden=True)).status, "战绩隐藏")
        self.assertEqual(provider.lookup(Player(2, "", "")).status, "身份暂缺")
        api.get.assert_not_called()
        response = requests.Response()
        response.status_code = 403
        api.get.side_effect = requests.HTTPError(response=response)
        self.assertEqual(provider.lookup(Player(2, "", "", puuid="p")).status, "战绩隐藏")

    def test_smoothed_small_sample_and_deduplication(self):
        games = [game(1, True), game(1, True)]
        e = estimate({"games": {"games": games}}, {}, "p")
        self.assertEqual((e.games, e.wins, e.streak, e.confidence), (1, 1, 1, "低"))
        self.assertEqual(e.score, round(1800+2200*(7/13-.5)))
        self.assertEqual(estimate({"games": games}, {}, "other").games, 0)

    def test_bands_and_team_average(self):
        self.assertEqual([band(x) for x in (1599, 1600, 2399, 2400)],
                         ["casual", "mid", "mid", "high"])
        for wins, expected in ((0, "娱乐"), (15, "中分"), (30, "高分前5%")):
            e = estimate({"games": [game(i+1, i<wins) for i in range(30)]}, {}, "p")
            self.assertEqual((e.badge, e.confidence), (expected, "较高"))
            self.assertEqual(team_summary([e, Estimate()]), (e.score, band(e.score), 1))


class ClientTests(unittest.TestCase):
    def test_loopback_ignores_environment_and_enrichment_has_read_headroom(self):
        api = LocalAPI(5678, "fixture")
        self.addCleanup(api.session.close)
        self.assertFalse(api.session.trust_env)
        endpoint = "/lol-champ-select/v1/current-champion"
        with patch.object(api.session, "get", return_value=Mock(is_redirect=True)) as get:
            with self.assertRaises(ValueError):
                api.get(endpoint)
            self.assertEqual(get.call_args.args, ("https://127.0.0.1:5678" + endpoint,))
            self.assertFalse(get.call_args.kwargs["allow_redirects"])
            self.assertGreater(get.call_args.kwargs["timeout"][1], .65)

    def setUp(self):
        self.monitor = Monitor()
        self.addCleanup(self.monitor.close)
        self.monitor.api = LocalAPI(12345, "fixture")
        self.queue, self.phase = 2400, "ChampSelect"
        self.players = [{"cellId": i, "gameName": f"P{i}", "tagLine": "CN", "puuid": f"p{i}",
                         "championId": 22+i} for i in range(5)]
        self.players[4]["nameVisibilityType"] = "HIDDEN"
        self.seen = []
        def response(url, **kwargs):
            self.seen.append(url)
            self.assertFalse(kwargs["allow_redirects"])
            path = url.split("/", 3)[-1]
            packets = {"lol-gameflow/v1/gameflow-phase": self.phase,
                       "lol-gameflow/v1/session": {"gameData": {"gameId": 123, "queue": {"id": self.queue}}},
                       "lol-champ-select/v1/session": {"myTeam": self.players, "localPlayerCellId": 0,
                                                       "benchChampions": [{"championId": 1}]},
                       "liveclientdata/allgamedata": {
                           "activePlayer": {"riotId": "P0#CN"},
                           "allPlayers": [{"riotId": "P0#XX", "items": [{"itemID": 999}]},
                                          {"riotId": "P0#CN", "rawChampionName": "game_character_displayname_Annie",
                                           "level": 11, "items": [{"itemID": 4646}]}]}}
            return Mock(is_redirect=False, json=lambda: packets[path])
        for api in (self.monitor.api, self.monitor.live):
            self.enterContext(patch.object(api.session, "get", side_effect=response))

    def test_champselect_five_seats_and_privacy(self):
        state = self.monitor.poll()
        self.assertEqual((state.queue, state.hero, state.bench, len(state.players)), (2400, "22", ["1"], 5))
        self.assertTrue(state.players[0].me)
        self.assertEqual(state.players[0].name, "P0#CN")
        self.assertEqual((state.players[4].hidden, state.players[4].puuid), (True, ""))
        self.assertFalse(any("summoners/" in u for u in self.seen))

    def test_450_opt_in_and_other_queue(self):
        self.queue = 450
        self.assertFalse(self.monitor.poll().players)
        self.assertEqual(len(self.monitor.poll(True).players), 5)
        self.queue = 420
        self.assertFalse(self.monitor.poll(True).players)

    def test_live_items_from_2999_and_transient_disconnect(self):
        self.monitor.poll()
        self.phase = "InProgress"
        state = self.monitor.poll()
        self.assertTrue(state.live)
        self.assertEqual((state.hero, state.level, state.items), ("1", 11, ["4646"]))
        self.assertIn("https://127.0.0.1:2999/liveclientdata/allgamedata", self.seen)
        self.assertIsNone(self.monitor.live.session.auth)
        self.monitor.live.session.get.side_effect = requests.ConnectionError()
        waiting = self.monitor.poll()
        self.assertFalse(waiting.live)
        self.assertEqual((waiting.hero, waiting.items), ("1", ["4646"]))

    def test_ambiguous_live_identity(self):
        s = live_update(State(), {"activePlayer": {"riotId": "A#ONE"},
                                  "allPlayers": [{"riotId": "A#TWO", "championId": 22}]})
        self.assertFalse(s.live)

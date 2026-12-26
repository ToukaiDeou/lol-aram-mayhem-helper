"""TFT public statistics exercised through the same refresh path as the updater."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests

from game_profiles import TFT_DOUBLE, TFT_STANDARD
from tft_data import CATALOG_URL, GUIDE_DATA_URL, META_COMPS, META_STATS, SEASON, STATS_URL, TFTStore, atomic_write


class TFTRefreshTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.store = TFTStore(Path(temp))
        seed = TFTStore()._payload()
        # The simulated server clock is Dec 10, irrespective of the installed release.
        seed["meta"]["fetched_at"] = "2026-12-09T00:00:00+08:00"
        self.store.publish(seed)
        self.ids = [key for key, value in seed["augments"].items() if value["name"] != "盲盒"][:8]
        self.augments = seed["augments"]
        g = seed["guides"][0]
        self.roster = g["roster"]
        self.version = "19.1.6050000"
        self.patch_day = "2026-12-09"
        self.range_end = "2026120923"
        self.params = []
        self.replies = {"1100": [], "1160": []}
        self.get = self.enterContext(patch("tft_data.requests.get", side_effect=self.get_reply))
        self.post = self.enterContext(patch("tft_data.requests.post", side_effect=self.post_reply))
        clock = self.enterContext(patch("tft_data.datetime", wraps=datetime))
        clock.now.side_effect = lambda tz=None: datetime(2026, 12, 10, 14, tzinfo=timezone(timedelta(hours=8)))

        def catalog(data):
            return {"season": SEASON, "version": seed["meta"]["patch"], "modeId": "1", "time": "2026-12-08",
                    "data": data}

        self.catalog = {
            CATALOG_URL.format("hex"): catalog({a: {"augments": a, "type": v["tier"], "isShow": 1,
                                                     "name": v["name"], "hexId": v["num"]}
                                                for a, v in self.augments.items()}),
            CATALOG_URL.format("chess"): catalog([{"hero_EN_name": key, "displayName": v["name"],
                                                  "price": v["cost"], "chessRole": v["role"], "chessId": v["num"]}
                                                 for key, v in seed["units"].items()]),
            CATALOG_URL.format("equip"): catalog([{"englishName": key, "name": v["name"],
                                                  "formula": ",".join(v["formula"])}
                                                 for key, v in seed["equipment"].items()]),
            CATALOG_URL.format("race"): catalog([{"characterid": key, "name": name}
                                                 for key, name in seed["traits"].items()]),
            CATALOG_URL.format("job"): catalog([]),
        }
        detail = {"hero_location": [{"hero_id": key, "is_carry_hero": key == g["carry"],
                                     "equipment_id": ",".join(g["carry_items"] if key == g["carry"] else
                                                              g["tank_items"] if key == g["tank"] else [])}
                                    for key in g["roster"]],
                  "line_name": g["name"], "d_time": g["rolling"], "needLevel": g["level"],
                  "early_info": g["early"], "contact": [{"id": key, "name": name, "num": count}
                                                        for key, name, count in g["traits"]]}
        self.catalog[GUIDE_DATA_URL] = {"lineup_list": [
            {"detail": json.dumps(detail), "id": index, "simulator_season": "s19", "modeId": "1",
             "quality": "SS", "lineupauthor_data": {"name": "作者"}, "rel_time": "2026-12-08",
             "create_edition": "16.24", "simulator_edition": "16.24"} for index in range(1, 6)
        ]}

    @staticmethod
    def response(payload):
        return Mock(json=Mock(return_value=payload))

    def get_reply(self, url, **_):
        if url in self.catalog:
            return self.response(self.catalog[url])
        if url == META_STATS+"augments_tiers":
            a = self.ids[0]
            return self.response({"tft_set": "TFTSet19", "tier_list_set": "TFTSet19", "queue_id": 1100,
                                  "tags": {a: "misc"}, "content": {"author": {"gameName": "公开作者"},
                                  "updated_at": "2026-12-08", "content": {"tags": {a: "combat,scaling"},
                                  "tierList": [{"label": "S", "content": [
                                      {"id": aid, "type": "augment"} for aid in self.augments]}]}}})
        if url.startswith(META_COMPS):
            queue = int(url[-4:])
            results = ({"options": {"1": {"9": [{"count": 777, "avg": 4.20,
                                                  "units_list": "&".join(reversed(self.roster))}]}}}
                       if "comp_options?" in url else {"1": {"builds": []}})
            return self.response({"tft_set": "TFTSet19", "queue_id": queue, "cluster_id": 430,
                                  "updated": 1796837017464, "results": results})
        raise AssertionError(url)

    def post_reply(self, url, *, json, **_):
        self.assertEqual(url, STATS_URL)
        self.assertEqual(json["version_id"], "v1")
        alias, params = json["req_alias"], json["req_params"]
        if alias == "tft_recent_versions":
            self.assertEqual(params, {"env": "0"})
            return self.response({"result": 0, "data": {"list": [
                {"version_id": self.version, "start_time": "2026120811", "end_time": self.range_end},
                {"version_id": "19.1.6030000", "start_time": "2026120100", "end_time": "2026120723"},
            ]}})
        if alias == "tft_lineup_rank":
            return self.response({"result": 0, "data": []})
        self.assertEqual(alias, "tft_augment_rank")
        queue = params["queueId"][2:6]
        self.params.append(params)
        value = self.replies[queue]
        if isinstance(value, Exception):
            raise value
        return self.response(value if isinstance(value, dict) else {"result": 0, "data": value})

    @staticmethod
    def row(aid, **overrides):
        return dict({"augment_id": aid, "aug_rate": "0.125", "aug_s": "80", "avg_rank": "4.25",
                     "top1_cnt": "0", "top4_cnt": "31"}, **overrides)

    def names(self, *ids):
        return [self.augments[aid]["name"] for aid in ids]

    def test_public_schema_queues_scope_zero_and_per_augment_fallback(self):
        a, b, c, d, e, f, g, h = self.ids
        self.replies["1100"] = [
            self.row(a), self.row(b), self.row(self.augments[c]["num"]),
            self.row(c, augment_id="", hexId=self.augments[c]["num"]),  # duplicate same ID
            self.row(d, aug_s="0", aug_rate="0", top4_cnt="0"),
            self.row(e, top1_cnt="90", top4_cnt="82"),
            self.row("", hexId=self.augments[f]["num"]),
            self.row("prior-season-id", hexId=self.augments[g]["num"]),
            self.row(h, hexId=self.augments[d]["num"]), self.row("unknown"),
        ]
        self.replies["1160"] = [self.row(a, aug_rate=".25", top1_cnt="2")]
        snap = self.store.refresh()
        self.assertCountEqual([p["queueId"] for p in self.params], ['["1100"]', '["1160"]'])
        for params in self.params:
            self.assertEqual((params["version"], params["stime"], params["etime"]),
                             (self.version, self.patch_day, self.patch_day))
            self.assertEqual(params["minSampleSize"], "1")
        std = snap.stats["augments"]["standard"]
        self.assertEqual(set(std["rows"]), {a, b, d, e, f})
        self.assertEqual(std["duplicates"], 1)
        cards = snap.badges([*self.names(a, b, d, e), "盲盒"], TFT_DOUBLE)
        self.assertEqual((cards[0].play_rate, cards[0].first, cards[0].top4, cards[0].average, cards[0].games),
                         (.25, .025, 31/80, 4.25, 80))
        self.assertIsNone(cards[0].selection)
        self.assertIn("双人战绩", cards[0].footer)
        self.assertEqual(cards[0].rating_source, "标准评级回退")
        self.assertEqual(cards[0].category, "战力/成长")
        self.assertIn("标准战绩回退", cards[1].footer)
        self.assertEqual(cards[1].first, 0)
        self.assertEqual((cards[2].games, cards[2].play_rate, cards[2].first, cards[2].average), (0, 0, None, None))
        self.assertIsNone(cards[3].top4)
        self.assertIsNone(cards[4].rank)
        self.assertIn("同名异 ID", cards[4].footer)
        for mode in (TFT_STANDARD, TFT_DOUBLE):
            _, matches = snap.lineup_matches(mode)
            self.assertEqual(matches["1"]["games"], 777)
            self.assertEqual(matches["1"]["average"], 4.20)

    def test_101_and_empty_are_independent_and_clear_same_queue_data(self):
        a = self.ids[0]
        self.replies = {queue: [self.row(a)] for queue in self.replies}
        self.store.refresh()
        self.replies = {"1100": {"result": 101, "msg": "访问受限"}, "1160": []}
        snap = self.store.refresh()
        self.assertEqual(snap.stats["augments"], {})
        self.assertIn("101", snap.meta["augment_status"]["standard"]["reason"])
        self.assertIn("空表", snap.meta["augment_status"]["double"]["reason"])
        self.assertIsNone(snap.badges(self.names(a), TFT_STANDARD)[0].play_rate)
        self.assertEqual(len(snap.guides), 5)

    def test_transport_partial_failure_retains_verified_sample_and_recovers(self):
        a = self.ids[0]
        self.replies["1100"] = [self.row(a)]
        self.store.refresh()
        self.replies = {"1100": requests.Timeout("offline"), "1160": [self.row(a, aug_rate=".22")]}
        offline = self.store.refresh()
        self.assertTrue(offline.meta["augment_status"]["standard"]["cached"])
        self.assertIn("offline", offline.meta["augment_status"]["standard"]["reason"])
        self.assertEqual(self.store.cached().badges(self.names(a), TFT_STANDARD)[0].play_rate, .125)
        self.replies["1100"] = [self.row(a, aug_rate=".33")]
        recovered = self.store.refresh()
        self.assertEqual(recovered.badges(self.names(a), TFT_STANDARD)[0].play_rate, .33)
        self.assertFalse(recovered.meta["augment_status"]["standard"]["cached"])

    def test_mismatched_source_patch_and_failed_pointer_write_roll_back(self):
        a = self.ids[0]
        self.replies["1100"] = {"result": 0, "version": "19.1.1", "data": [self.row(a)]}
        invalid = self.store.refresh()
        self.assertFalse(invalid.stats["augments"])
        self.assertIn("不一致", invalid.meta["augment_status"]["standard"]["reason"])
        expected = self.store.pointer.read_bytes()

        def fail_at_pointer(path, body):
            if path == self.store.pointer:
                raise OSError("fixture publish failure")
            atomic_write(path, body)

        self.replies["1100"] = [self.row(a)]
        with patch("tft_data.atomic_write", side_effect=fail_at_pointer):
            with self.assertRaisesRegex(OSError, "fixture publish"):
                self.store.refresh()
        self.assertEqual(self.store.pointer.read_bytes(), expected)
        self.assertFalse(self.store.cached().stats["augments"])
        self.assertTrue(self.store.refresh().stats["augments"]["standard"]["rows"])

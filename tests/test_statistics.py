import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from data_engine import BANDS, FILES, DataStore
from demo_scene import DEMO_IDS
from recommender import STYLE_ITEMS, rank_cards, recommend, short_reason
from tests import mayhem_v25


class StatisticsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = mayhem_v25()

    def test_verified_offline_snapshot(self):
        self.assertEqual(set(self.data.tables), set(FILES))
        self.assertEqual((len(self.data.heroes), len(self.data.augments)), (173, 237))
        self.assertEqual(self.data.search(self.data.augments, "玻璃大炮"), ["1325"])
        for band in BANDS:
            heroes, augments = self.data.band_tables(band)
            self.assertGreater(heroes["1"]["games"], 0)
            self.assertIn("1048", augments["1"])

    def test_bad_object_cannot_be_loaded_offline(self):
        with tempfile.TemporaryDirectory() as folder, patch("data_engine.get_public") as network:
            store = DataStore(folder)
            source = DataStore()
            store.pointer.write_bytes((source.folder/"snapshots/data-v25/latest.json").read_bytes())
            objects = Path(folder)/"objects"
            objects.mkdir()
            for name in FILES:
                digest = self.data.manifest["files"][name]["sha256"]+".json"
                original = source.folder/"objects"/digest
                (objects/digest).write_bytes(b"{}" if name == "heroes.json" else original.read_bytes())
            with self.assertRaisesRegex(OSError, "heroes.json"):
                store.cached()
            network.assert_not_called()

    def test_win_pick_delta_by_band(self):
        for band in ("all", *BANDS):
            with self.subTest(band=band):
                heroes, table = self.data.band_tables(band)
                h, a = heroes["1"], table["1"]["1048"]
                row = next(r for r in recommend(self.data, "1", band) if r.id == "1048")
                self.assertAlmostEqual(row.rate, a["wins"]/a["games"])
                self.assertAlmostEqual(row.delta, row.rate-h["wins"]/h["games"])
                self.assertAlmostEqual(row.pick, a["games"]/h["games"])

    def test_items_and_style_change_winner_and_reason(self):
        def first(items):
            rows = recommend(self.data, "1", items=items)
            return next(row for rank, row in rank_cards(DEMO_IDS, rows, self.data.augments) if rank == 1)
        self.assertEqual(first([]).id, "1389")
        self.assertEqual(first(["4646"]).id, "1030")
        self.assertEqual(first(STYLE_ITEMS["生命抗性"]).id, "1389")
        ap = first(STYLE_ITEMS["AP 爆发"])
        self.assertEqual(ap.id, "1030")
        self.assertIn("AP 爆发", short_reason(ap))
        empirical = next(r for r in recommend(self.data, "1", items=["4646"]) if r.id == "3081")
        self.assertIn("风暴狂涌", short_reason(empirical))
        self.assertIn("较对照", empirical.reason)

    def test_rank_three_four_unknown_and_missing_samples(self):
        rows = recommend(self.data, "1")
        for ids in (DEMO_IDS, (*DEMO_IDS, "1048")):
            cards = rank_cards(ids, rows, self.data.augments)
            self.assertEqual(tuple(r.id for _, r in cards), ids)
            self.assertEqual(sorted(k for k, _ in cards), list(range(1, len(ids)+1)))
            self.assertEqual(sorted(cards), sorted(cards, key=lambda pair: -pair[1].score))
        cards = rank_cards((None, DEMO_IDS[0], "1001"), rows, self.data.augments)
        self.assertEqual(cards[0], (None, None))
        self.assertIsNone(cards[2][0])
        self.assertIsNone(cards[2][1].rate)

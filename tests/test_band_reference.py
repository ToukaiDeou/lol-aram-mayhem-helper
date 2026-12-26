import hashlib
import json
import unittest

from data_engine import DataStore, Snapshot
from recommender import compare, rank_cards, recommend, short_reason


def counts(games, wins):
    return {"games": games, "wins": wins}


class BandReferenceTests(unittest.TestCase):
    def setUp(self):
        self.data = Snapshot({}, {
            "heroes.json": {"1": counts(1000, 400)},
            "hero_augments.json": {"1": {
                "10": counts(300, 200), "20": counts(100, 60), "30": counts(20, 5),
                "40": counts(500, 499),
            }},
            "bands/high/heroes.json": {"1": counts(100, 70)},
            "bands/high/hero_augments.json": {"1": {
                "10": counts(5, 3), "30": counts(0, 0), "40": counts(50, 49),
            }},
            "hero_augment_items.json": {"1": {"20": {"items": [
                {"item": "9", "name": "装备甲", **counts(80, 48), "control": counts(200, 100)},
            ]}}},
            "item_metadata.json": {"9": {"types": ["SpellDamage"]}},
            "augments.json": {aid: {"name": name, "rarity": "gold"} for aid, name in
                              (("10", "本段"), ("20", "组合"), ("30", "尤里卡"),
                               ("40", "排除项"), ("50", "无样本"))},
            "meta.json": {"excluded_augments": {"40": "结算持有有偏差"}},
        })

    def test_local_and_reference_use_their_own_denominators(self):
        rows = {r.id: r for r in recommend(self.data, "1", "high", ["9"])}
        self.assertEqual(set(rows), {"10", "20", "30"})
        for aid, source, games, rate, pick, delta in (
            ("10", "high", 5, .6, .05, -.10),
            ("20", "all", 100, .6, .10, .20),
            ("30", "all", 20, .25, .02, -.15),
        ):
            with self.subTest(aid=aid):
                row = rows[aid]
                self.assertEqual((row.source_band, row.games), (source, games))
                self.assertAlmostEqual(row.rate, rate)
                self.assertAlmostEqual(row.pick, pick)
                self.assertAlmostEqual(row.delta, delta)
                self.assertEqual("全段参考" in row.reason, source == "all")
        self.assertTrue(rows["10"].low)
        self.assertIn("全段参考 · 「装备甲」较对照", short_reason(rows["20"]))
        self.assertIn("全段参考 · 属性推断", short_reason(rows["30"]))
        overall = {r.id: r for r in recommend(self.data, "1", items=["9"])}
        self.assertEqual(overall["20"].score, rows["20"].score)
        self.assertNotIn("全段参考", short_reason(overall["20"]))

    def test_missing_band_or_hero_denominator(self):
        self.data.tables["bands/high/heroes.json"]["1"] = counts(0, 0)
        for band in ("high", "mid"):
            rows = recommend(self.data, "1", band)
            self.assertEqual({r.id for r in rows}, {"10", "20", "30"})
            self.assertTrue(all("全段参考" in short_reason(r) for r in rows))
            self.assertTrue(all(r.source_band == "all" for r in rows))
        self.assertEqual(recommend(self.data, "unknown", "high"), [])

    def test_catalog_exclusions_and_card_slots(self):
        catalog = self.data.augments
        self.assertIn("40", self.data.tables["augments.json"])
        self.assertNotIn("40", catalog)
        for band in ("all", "high", "mid"):
            rows = recommend(self.data, "1", band)
            self.assertNotIn("40", [r.id for r in rows])
            chosen, _ = compare("排除项 无样本", rows, catalog)
            self.assertEqual([r.id for r in chosen], ["50"])
            cards = rank_cards(["40", "20", "50", None], rows, catalog)
            self.assertEqual(cards[0], (None, None))
            self.assertEqual(cards[1][0], 1)
            self.assertEqual(cards[2][1].reason, "该英雄在此分段无可用样本")
            self.assertEqual(cards[3], (None, None))
        rank, row = rank_cards(["50"], [], catalog, hero_known=False)[0]
        self.assertIsNone(rank)
        self.assertIsNone(row.rate)
        self.assertEqual(short_reason(row), "未识别到当前英雄（可在面板手动选择）")

    def test_release_evidence_reproduces_observed_metrics_offline(self):
        store = DataStore()
        for seq, valid in ((24, 35_856_464), (25, 68_166_658)):
            with self.subTest(seq=seq):
                folder = store.folder / "snapshots" / f"data-v{seq}"
                evidence = json.loads((folder / "verification.json").read_bytes())
                raw = (folder / "latest.json").read_bytes()
                self.assertEqual(hashlib.sha256(raw).hexdigest(), evidence["manifest_sha256"])
                snap = store._load(json.loads(raw), online=False)
                self.assertEqual((snap.manifest["seq"], snap.manifest["matches"]), (seq, valid))
                self.assertEqual(evidence["matches"], snap.tables["meta.json"]["matches"])
                example = evidence["metric_example"]
                for band, c in example["counts"].items():
                    hero = example["hero_id"]
                    heroes, augments = snap.band_tables(band)
                    a = augments[hero][example["augment_id"]]
                    self.assertEqual((heroes[hero]["games"], heroes[hero]["wins"]),
                                     (c["hero_games"], c["hero_wins"]))
                    self.assertEqual((a["games"], a["wins"]), (c["augment_games"], c["augment_wins"]))
                    row = next(r for r in recommend(snap, hero, band) if r.id == example["augment_id"])
                    self.assertAlmostEqual(row.rate, c["augment_wins"] / c["augment_games"])
                    self.assertAlmostEqual(row.pick, c["augment_games"] / c["hero_games"])
                    self.assertAlmostEqual(row.delta, row.rate - c["hero_wins"] / c["hero_games"])

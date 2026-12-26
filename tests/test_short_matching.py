import unittest

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from augment_scanner import Matcher, Scanner, title_mask


CATALOG = {
    "porcupine": {"name": "豪猪"}, "recoil": {"name": "反冲"},
    "bang": {"name": "邦！"}, "quick": {"name": "快步"},
}


class ShortMatchingTests(unittest.TestCase):
    def test_centered_slot_repairs_only_whole_known_readings(self):
        matcher = Matcher(CATALOG)
        for text, expected in (("彖 猪", "porcupine"), ("反 冫 中", "recoil"),
                               ("'决 步", "quick"), ("邦1", "bang"),
                               ("邦l", "bang"), ("邦|", "bang")):
            with self.subTest(text=text):
                self.assertIsNone(matcher.match(text))
                self.assertEqual(matcher.match(text, short_slot=True), expected)
        for text in ("猪", "口", "冫冫丿儿", "彖猪玩家", "邦11", "邦联", "我叫邦1", "台风天气"):
            self.assertIsNone(matcher.match(text, short_slot=True), text)
        for text in ("邦", "邦!", "邦！"):
            self.assertEqual(matcher.exact(text), "bang")

    def test_catalog_literal_wins_and_ambiguous_correction_is_rejected(self):
        matcher = Matcher({**CATALOG, "new": {"name": "彖猪"}})
        self.assertEqual(matcher.match("彖 猪", short_slot=True), "new")
        matcher = Matcher({**CATALOG, "new": {"name": "豪猪！"}})
        self.assertIsNone(matcher.match("彖 猪", short_slot=True))

    def test_slot_alignment_and_anchor_prefix_before_accepting_repair(self):
        class Reader:
            def recognize(self, images):
                return [self.reading] * len(images)

        engine = Reader()
        scanner = Scanner(CATALOG, engine)
        font = ImageFont.truetype("msyh.ttc", 28)
        for center, reading, expected in (
            (120, "彖猪", "porcupine"), (40, "彖猪", None),
            (120, "符 文 豪 猪", "porcupine"), (40, "符 文 豪 猪", None),
            (120, "符 交 豪 猪", None), (120, "符 文 玩家豪猪", None),
        ):
            with self.subTest(center=center, reading=reading):
                scanner.reset()
                image = Image.new("RGB", (240, 64), "#192a3a")
                ImageDraw.Draw(image).text((center, 32), "豪猪", anchor="mm",
                                           font=font, fill="#ddd")
                standard = np.asarray(image)
                expanded = np.pad(standard, ((20, 20), (18, 18), (0, 0)), mode="edge")
                engine.reading = reading
                crops = [(standard, expanded, title_mask(standard))]
                self.assertEqual(scanner._recognize(3, crops, 0., True), (expected,))

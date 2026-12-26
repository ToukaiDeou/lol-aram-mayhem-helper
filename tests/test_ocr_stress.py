"""Physical-pixel title fixtures, rendered independently of the scanner rectangles."""
import unittest

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from augment_scanner import GameLayout, Matcher, Scanner, WinOCR
from data_engine import DataStore


def render(layout, labels, colors, offsets=(0, 0, 0), glow=False, opacity=1.):
    w, h = layout.width, layout.height
    content_width = min(w, round(h*16/9))
    frame = Image.new("RGB", (w, h), (20, 31, 48))
    font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", round(h*.024))
    # Actual physical screen centers in a centered game viewport.
    for fraction, label, color, offset in zip((.3164, .5039, .6875), labels, colors, offsets):
        cx = (w-content_width)/2 + content_width*fraction
        cy = h*(.396 + offset)
        radius = round(h*.035)
        card = ImageDraw.Draw(frame)
        card.rounded_rectangle((cx-.081*content_width, h*.19, cx+.081*content_width, h*.72),
                               radius=8, fill=(24, 39, 57), outline=(113, 94, 78), width=2)
        card.polygon(((cx, h*.29-radius), (cx+radius, h*.29),
                      (cx, h*.29+radius), (cx-radius, h*.29)), fill=(70, 105, 120))
        if not label:
            continue
        mask = Image.new("L", (round(content_width*.161), round(h*.14)))
        brush = ImageDraw.Draw(mask)
        spacing = max(2, round(h*.002))
        box = brush.multiline_textbbox((0, 0), label, font=font, spacing=spacing, align="center")
        brush.multiline_text(((mask.width-box[0]-box[2])/2, (mask.height-box[1]-box[3])/2),
                             label, font=font, spacing=spacing, align="center", fill=255)
        origin = (round(cx-mask.width/2), round(cy-mask.height/2))
        if glow:
            frame.paste(tuple(v//2 for v in color), origin+(origin[0]+mask.width, origin[1]+mask.height),
                        mask.filter(ImageFilter.GaussianBlur(max(2, h*.0025))))
        frame.paste(color, origin+(origin[0]+mask.width, origin[1]+mask.height),
                    mask.point(lambda x: round(x*opacity)))
    left, top, right, bottom = layout.strip()
    return frame.crop((left-layout.left, top-layout.top, right-layout.left, bottom-layout.top))


SILVER = ((232, 239, 240),)*3


class MatcherStress(unittest.TestCase):
    def test_literal_punctuation_short_noise_confusions_core_and_truncation(self):
        catalog = DataStore().cached().augments
        matcher = Matcher(catalog)
        for text, expected in (("罪恶快感", "罪恶快感"), ("罪恶快感!", "罪恶快感！"),
                               ("1灵 巧", "灵巧"), ("丨台风|", "台风"),
                               ("玻璃太泡", "玻璃大炮"), ("珠光扩毛", "珠光护手"),
                               ("秦坦白坚决", "泰坦的坚决"), ("风暴狂涌", "升级：风暴狂涌"),
                               ("沃格勒特巫师帼", "沃格勒特的巫师帽"),
                               ("升级:\n风暴狂涌", "升级：风暴狂涌")):
            with self.subTest(text=text):
                self.assertEqual(catalog[matcher.match(text)]["name"], expected)
        for text in ("获得灵巧属性", "台风天气", "升 级", "攻击力", "己方防御塔", "风", "重射击"):
            with self.subTest(negative=text):
                self.assertIsNone(matcher.match(text))
        self.assertIsNone(matcher.exact("罪恶快感|"))
        self.assertIsNone(matcher.match("罪恶快感|"))


class WinRTStress(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 慢炖 is deliberately supplied only in this fixture. The public statistics
        # catalog varies by patch; OCR coverage must not invent recommendation IDs.
        cls.catalog = dict(DataStore().cached().augments)
        if not any(a["name"] == "慢炖" for a in cls.catalog.values()):
            cls.catalog["fixture-slow-cook"] = {"name": "慢炖"}
        cls.engine = WinOCR()
        cls.addClassCleanup(cls.engine.close)

    def setUp(self):
        self.scanner = Scanner(self.catalog, self.engine)

    def assert_names(self, event, expected):
        names = tuple(self.catalog[aid]["name"] if aid else None for aid in event.ids)
        self.assertEqual((event.kind, names), ("SHOW", expected), getattr(self.scanner, "last_texts", {}))
        print(f"WinRT {self._testMethodName} -> {names}", flush=True)

    def test_gold_short_noise_2k(self):
        layout = GameLayout(-2560, 80, 2560, 1440)
        frame = render(layout, ("1灵巧", "台风|", "慢炖"), ((232, 179, 44),)*3)
        self.assert_names(self.scanner.scan(layout, frame, 0, force=True), ("灵巧", "台风", "慢炖"))

    def test_prismatic_glow_multiline_and_opposite_offsets_16_10(self):
        layout = GameLayout(23, 41, 2560, 1600)
        frame = render(layout, ("升级：\n风暴狂涌", "沃格勒特\n的巫师帽", "泰坦的坚决"),
                       ((39, 220, 255), (210, 106, 248), (174, 221, 248)), (.023, -.023, .015), glow=True)
        self.assert_names(self.scanner.scan(layout, frame, 0, force=True),
                          ("升级：风暴狂涌", "沃格勒特的巫师帽", "泰坦的坚决"))

    def test_clipped_line_is_also_an_exact_catalog_title(self):
        layout = GameLayout(0, 0, 2560, 1440)
        frame = render(layout, ("无限\n循环往复", "泰坦的坚决", "珠光护手"), SILVER, (-.022, 0, 0))
        self.assert_names(self.scanner.scan(layout, frame, 0, force=True),
                          ("无限循环往复", "泰坦的坚决", "珠光护手"))
        attempts = self.scanner.last_texts["3"][0]["attempts"]
        self.assertIn("扩展灰度", attempts)

    def test_force_single_and_non_card_noise(self):
        layout = GameLayout(45, 65, 1920, 1080)
        ordinary = render(layout, ("友方防御塔", "台风天气", "攻击力增加"), SILVER)
        for t in (0, .3, .9):
            self.assertEqual(self.scanner.scan(layout, ordinary, t).kind, "WAIT")
        single = render(layout, ("灵巧", "己方防御塔", "选择一项"), SILVER)
        self.assertEqual(self.scanner.scan(layout, single, 1).kind, "WAIT")
        self.assert_names(self.scanner.scan(layout, single, 1.01, force=True), ("灵巧", None, None))
        for now in (1.4, 1.9):
            self.assertEqual(self.scanner.scan(layout, single, now).kind, "WAIT")
            self.assertEqual(len(self.scanner.visible), 3)

    def test_dark_antialiased_titles_on_ultrawide(self):
        layout = GameLayout(-3440, -15, 3440, 1440)
        names = ("珠光护手", "灵巧", "泰坦的坚决")
        frame = render(layout, names, SILVER, opacity=.22)
        self.assert_names(self.scanner.scan(layout, frame, 0, force=True), names)

    def test_moving_gameplay_nameplates_without_cards(self):
        layout = GameLayout(0, 0, 1920, 1080)
        bounds = layout.strip()
        font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 21)
        for i, now in enumerate((0, .2, .4, .6)):
            frame = Image.new("RGB", (1920, 1080), "#39485b")
            draw = ImageDraw.Draw(frame)
            for x in range(-200, 1920, 180):
                draw.polygon(((x+i*11, 370), (x+215, 460), (x+160, 530)), fill="#47596a")
            # One champion's nickname really is a rune title; other labels are HUD
            # text/players. A single readable nickname must never open the automatic HUD.
            for x, y, name in ((600, 429, "灵巧"), (920+i*9, 391, "防御塔镀层"), (1350, 459, "友方英雄")):
                draw.rectangle((x-46, y+15, x+46, y+20), fill="#459d71")
                draw.text((x, y), name, font=font, fill="#ecebe8", anchor="mm")
            self.assertEqual(self.scanner.scan(layout, frame.crop(bounds), now).kind, "WAIT")

    def test_two_known_hud_labels_outside_card_centers(self):
        layout = GameLayout(0, 0, 1920, 1080)
        frame = Image.new("RGB", (1920, 1080), "#39485b")
        draw = ImageDraw.Draw(frame)
        font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 21)
        for x, label in ((510, "灵巧"), (1060, "台风")):
            draw.text((x, 426), label, anchor="mm", font=font, fill="#f0ecdc")
        strip = frame.crop(layout.strip())
        for now in (0, .2):
            self.assertEqual(self.scanner.scan(layout, strip, now).kind, "WAIT")
        self.assertFalse(self.scanner.visible)

    def test_fade_recovers_and_static_misses_retry(self):
        layout = GameLayout(0, 0, 1920, 1080)
        names = ("泰坦的坚决", "珠光护手", "玻璃大炮")
        faded = render(layout, names, SILVER, opacity=.001)
        self.assertEqual(self.scanner.scan(layout, faded, 0).kind, "WAIT")
        frame = render(layout, names, SILVER)
        real = self.engine

        class TransientEmpty:
            ready = False
            def recognize(self, images):
                output = real.recognize(images)
                return output if self.ready else [""]*len(images)

        engine = TransientEmpty()
        self.scanner.engine = engine
        self.assertEqual(self.scanner.scan(layout, frame, .25).kind, "WAIT")
        engine.ready = True
        self.scanner.scan(layout, frame, 1.5)
        self.assert_names(self.scanner.scan(layout, frame, 1.7), names)

    def test_geometry_covers_standard_titles_and_stays_inside_client(self):
        for w, h in ((1920, 1080), (2560, 1440), (3840, 2160), (3440, 1440), (2560, 1600)):
            layout = GameLayout(-327, 54, w, h)
            l, t, r, b = layout.strip()
            self.assertTrue(layout.left <= l < r <= layout.left+w)
            self.assertTrue(layout.top <= t < b <= layout.top+h)
            for count in (3, 4):
                for x, y, ww, hh in layout.titles(count):
                    self.assertTrue(l <= x < x+ww <= r and t <= y < y+hh <= b)

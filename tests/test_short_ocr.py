"""Automatic HUD acceptance for the 16.23 short-title catalog on real zh-Hans-CN WinRT."""
import json
import unittest
from functools import lru_cache

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from augment_scanner import GameLayout, Scanner, WinOCR
from data_engine import DataStore


SHORT_NAMES = (
    "大力", "灵巧", "侵蚀", "冰寒", "台风", "易损", "渴血", "火狐", "溢流",
    "残忍", "夜狩", "夺金", "弹球", "捐赠", "注魔", "快步", "惊惧", "虹吸",
    "邦！", "豪猪", "大腕", "拯救", "反冲", "重型", "力量", "鞭挞", "厄运",
)
PALETTES = {
    "银": ((217, 226, 238), (245, 248, 251)),
    "金": ((247, 178, 62), (254, 227, 155)),
    "棱彩": ((125, 220, 244), (224, 164, 250)),
}


@lru_cache(maxsize=4)
def _font(size):
    return ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", size)


def render_cards(layout, labels, palette):
    # Render physical game coordinates independently of scanner title boxes.
    # The scan entry point accepts the captured strip in those same coordinates.
    w, h = layout.width, layout.height
    _, top, _, bottom = layout.strip()
    y, x = np.mgrid[top:bottom, :w]
    texture = np.rint(3*np.sin(x/(.043*w)+y/(.078*h)) + 2*np.cos(y/(.025*h)))
    channels = np.empty((bottom-top, w, 3), dtype=np.uint8)
    channels[:] = (39, 51, 67) + texture[:, :, None]
    centers = [round(w*k) for k in (.3164, .5039, .6875)]
    for cx in centers:
        card = np.abs(x-cx) < .081*w
        channels[card] = (22, 37, 51) + texture[card, None]
        channels[np.abs(np.abs(x-cx)-.081*w)<1.2] = (105, 87, 72)
    strip = Image.fromarray(channels)
    # Supersampling retains a fractional-pixel edge through the resize,
    # including on the small gap between radicals.
    scale = 3
    font_size = round(h*.023)
    font = _font(font_size*scale)
    for slot, (cx, label) in enumerate(zip(centers, labels)):
        glyph = Image.new("L", (font_size*4*scale, font_size*2*scale))
        pen = ImageDraw.Draw(glyph)
        bounds = pen.textbbox((0, 0), label, font=font)
        pen.text(((glyph.width-bounds[0]-bounds[2])/2+slot,
                  (glyph.height-bounds[1]-bounds[3])/2), label, 245, font=font)
        glyph = glyph.resize((glyph.width//scale, glyph.height//scale), Image.Resampling.LANCZOS)
        origin = (cx-glyph.width//2, round(h*(.396 + (slot-1)*.002))-top-glyph.height//2)
        fill = np.linspace(palette[0], palette[1], glyph.height).astype(np.uint8)
        title = Image.fromarray(np.repeat(fill[:, None, :], glyph.width, axis=1))
        halo = glyph.filter(ImageFilter.GaussianBlur(h*.0019)).point(lambda v: v//2)
        strip.paste(title, origin, halo)
        strip.paste(title, origin, glyph)
    return strip


class ShortTitleWinRTTests(unittest.TestCase):
    def test_centered_player_names_above_health_bars(self):
        layout = GameLayout(0, 0, 1920, 1080)
        engine = WinOCR()
        self.addCleanup(engine.close)
        scanner = Scanner(DataStore().cached().augments, engine)
        font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 25)
        # Two nameplates can line up horizontally in a teamfight. Test both
        # a pair of OCR confusions and a confusion beside an exact title.
        for names in (("决步", "彖猪", "防御塔"), ("灵巧", "彖猪", "防御塔")):
            frame = Image.new("RGB", (1920, 1080), (46, 77, 65))
            draw = ImageDraw.Draw(frame)
            for cx, name in zip((608, 968, 1320), names):
                draw.text((cx, 428), name, font=font, anchor="mm", fill=(230, 230, 230))
                draw.rectangle((cx-46, 448, cx+46, 454), fill="#57985c")
            strip = frame.crop(layout.strip())
            scanner.reset()
            with self.subTest(names=names):
                for now in (0, .15):
                    self.assertEqual(scanner.scan(layout, strip, now).kind, "WAIT", scanner.last_texts)
                self.assertEqual(scanner.scan(layout, strip, .3, force=True).kind, "WAIT")
                self.assertFalse(scanner.visible)

    def test_catalog_on_all_six_render_profiles(self):
        catalog = DataStore().cached().augments
        short_catalog = {entry["name"] for entry in catalog.values() if len(entry["name"]) <= 2}
        self.assertSetEqual(set(SHORT_NAMES), short_catalog)
        engine = WinOCR()
        self.addCleanup(engine.close)
        scanner = Scanner(catalog, engine)
        for height in (1080, 1440):
            layout = GameLayout(0, 0, height*16//9, height)
            for color, palette in PALETTES.items():
                for start in range(0, len(SHORT_NAMES), 3):
                    names = SHORT_NAMES[start:start+3]
                    strip = render_cards(layout, names, palette)
                    scanner.reset()
                    first = scanner.scan(layout, strip, 0)
                    event = scanner.scan(layout, strip, .15)
                    actual = tuple(catalog[aid]["name"] if aid else None for aid in event.ids)
                    attempts = [slot["attempts"] for slot in scanner.last_texts.get("3", [])]
                    print(json.dumps({"height": height, "color": color, "expected": names,
                                      "actual": actual, "attempts": attempts},
                                     ensure_ascii=False), flush=True)
                    with self.subTest(height=height, color=color, names=names):
                        self.assertEqual(first.kind, "WAIT")
                        self.assertEqual((event.kind, actual), ("SHOW", names), attempts)


if __name__ == "__main__":
    unittest.main()

"""Real desktop GDI calls, independent of any League client or private screenshots."""
import ctypes as ct
from ctypes import wintypes as wt
import gc
import tkinter as tk
import unittest
from unittest.mock import patch

from PIL import Image, ImageColor, ImageFilter

from augment_scanner import GameLayout, enable_dpi
from card_overlay import KEY, PASSIVE, handle, style
import layered_hud as layer
from mmr_estimator import Estimate
from team_hud import DraftHud, draft_boxes


class LayerTests(unittest.TestCase):
    def setUp(self):
        enable_dpi()
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(gc.collect)
        self.addCleanup(root.destroy)
        self.hud = DraftHud(root)
        self.addCleanup(delattr, self, "hud")
        self.client = GameLayout(-2000, 20, 1600, 900)
        self.rows = tuple((i == 2, "队友", "英雄", Estimate(2450-i*300, 25, 17, 3)) for i in range(5))

    def test_top_down_premultiplied_pixels(self):
        pixels = Image.new("RGBA", (1, 3))
        pixels.putdata([(255, 50, 0, 128), (64, 32, 16, 255), (255, 255, 255, 0)])
        self.assertEqual(layer.premultiplied_bgra(pixels),
                         bytes([0, 25, 128, 128, 16, 32, 64, 255, 0, 0, 0, 0]))
        self.assertEqual(ct.sizeof(layer.BlendFunction), 4)

    def test_actual_layer_and_demo(self):
        d = self.hud
        for width in (1024, 1280, 1600, 1920):
            h = width*9//16
            d.show(GameLayout(-width, 33, width, h), self.rows)
            d.win.update()
            self.assertTrue(d.layered)
            self.assertEqual(style(d.win) & PASSIVE, PASSIVE)
            frame = d.render_frame()
            self.assertEqual(frame.size, (width, h))
            summary, seats = draft_boxes(width, h)
            for x, y, r, b in (summary, *seats):
                self.assertEqual(frame.getpixel((x-8, y))[3], 0)
                self.assertEqual(frame.getpixel((r+5, y))[3], 0)
                strip = frame.crop((x, y, r, b))
                hist = strip.getchannel("A").histogram()
                for corner in ((x, y), (x, b-1), (r-1, y), (r-1, b-1)):
                    self.assertEqual(frame.getpixel(corner)[3], 0, (width, corner))
                self.assertGreater(hist[0], strip.width*strip.height*.20)
                self.assertGreater(hist[255], 0)
                self.assertGreater(sum(hist[1:100]), 0)
                # The actual first bright glyph, excluding its dark stroke.
                self.assertEqual(strip.convert("L").point(lambda a: 255 if a >= 110 else 0).getbbox()[0], 0)
            # Windows rejects GetLayeredWindowAttributes in per-pixel mode.
            self.assertFalse(ct.windll.user32.GetLayeredWindowAttributes(
                handle(d.win), None, None, ct.byref(wt.DWORD())))
        d.hide()
        d.show(self.client, self.rows, demo=True)
        self.assertTrue(d.layered)
        self.assertEqual(d.render_frame().size, (400, 632))
        self.assertEqual(d.render_frame().getpixel((40, 140))[3], 255)

    def test_on_white_each_ink_color_has_nearby_dark_edges(self):
        d = self.hud
        rows = self.rows[:4] + ((False, "队友", "英雄", Estimate(1450, 40, 0, -40)),)
        for w in (1280, 1600, 1920):
            h = w*9//16
            d.show(GameLayout(-w, 20, w, h), rows)
            frame = d.render_frame()
            summary, seats = draft_boxes(w, h)
            for tag, box in [("summary", summary), *[(f"seat{i}", b) for i, b in enumerate(seats)]]:
                strip = frame.crop(box)
                white = Image.new("RGBA", strip.size, "white")
                white.alpha_composite(strip)
                gray = white.convert("L")
                dark = gray.filter(ImageFilter.MinFilter(5))
                # Thin strokes may be entirely antialiased at 720p. Sample near
                # the intended color, then compare with the darkest pixel within 2px.
                for _, color in d.drawn[tag]:
                    ink = ImageColor.getrgb(color) + (255,)
                    contrast = [gray.getpixel(p)-dark.getpixel(p)
                                for p in ((x, y) for x in range(strip.width) for y in range(strip.height))
                                if max(abs(a-b) for a, b in zip(strip.getpixel(p), ink)) <= 24]
                    with self.subTest(width=w, tag=tag, color=color):
                        self.assertGreater(len(contrast), 0)
                        self.assertGreater(sum(c >= 110 for c in contrast), .9*len(contrast))

    def test_only_glyphs_cast_shadows(self):
        frame = Image.new("RGBA", (240, 60))
        layer.draw_strip(frame, (20, 16, 220, 39), [("海       斗", "#FFE074")], 1)
        alpha = frame.getchannel("A")
        self.assertIsNone(alpha.crop((40, 0, 48, 60)).getbbox())
        self.assertIsNone(alpha.crop((100, 0, 240, 60)).getbbox())
        self.assertLess(alpha.getbbox()[0], 20)
        self.assertGreater(alpha.crop((14, 16, 18, 39)).getextrema()[1], 0)

    def test_repeated_gdi_success_and_failure(self):
        d = self.hud
        d.show(self.client, self.rows)
        d.win.update()
        self.assertTrue(d.layered)
        frame = d.render_frame().crop((0, 0, 400, 632))
        process = wt.HANDLE(ct.windll.kernel32.GetCurrentProcess())

        def count():
            ct.windll.gdi32.GdiFlush()
            return ct.windll.user32.GetGuiResources(process, 0)

        layer.present(d.win, frame, -2000, 20)
        before = count()
        self.assertGreater(before, 0)
        for _ in range(100):
            layer.present(d.win, frame, -2000, 20)
        self.assertEqual(count(), before)
        with patch.object(layer._user, "UpdateLayeredWindow", return_value=0):
            for _ in range(10):
                with self.assertRaises(OSError):
                    layer.present(d.win, frame, -2000, 20)
        print(f"GDI objects: {before} -> {count()} (100 uploads + 10 failures)")
        self.assertEqual(count(), before)

    def test_fallback_restores_color_key_and_canvas(self):
        d = self.hud
        with patch.object(layer, "present", side_effect=OSError("ULW failed")):
            d.show(self.client, self.rows)
        d.win.update()
        self.assertFalse(d.layered)
        self.assertEqual(style(d.win) & PASSIVE, PASSIVE)
        self.assertEqual(str(d.win.attributes("-transparentcolor")), KEY)
        flags = wt.DWORD()
        self.assertTrue(ct.windll.user32.GetLayeredWindowAttributes(
            handle(d.win), None, None, ct.byref(flags)))
        self.assertTrue(flags.value & 1)
        self.assertTrue(d.canvas.find_withtag("seat4"))
        self.assertTrue(d.canvas.find_withtag("shadow"))
        self.assertTrue(all(d.canvas.type(i) == "text" for i in d.canvas.find_all()))
        self.assertEqual({d.canvas.itemcget(i, "fill") for i in d.canvas.find_withtag("shadow")}, {"#05080C"})

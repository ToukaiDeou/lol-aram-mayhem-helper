"""Real desktop GDI calls, independent of any League client or private screenshots."""
import ctypes as ct
from ctypes import wintypes as wt
import tkinter as tk
import unittest
from unittest.mock import patch

from PIL import Image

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
        self.addCleanup(root.destroy)
        self.hud = DraftHud(root)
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
                self.assertGreater(sum(hist[194:210]), strip.width*strip.height*.15)
                self.assertGreater(hist[255], 0)
                self.assertGreater(frame.getpixel((x+8, b+1))[3], 0)
            # Windows rejects GetLayeredWindowAttributes in per-pixel mode.
            self.assertFalse(ct.windll.user32.GetLayeredWindowAttributes(
                handle(d.win), None, None, ct.byref(wt.DWORD())))
        d.hide()
        d.show(self.client, self.rows, demo=True)
        self.assertTrue(d.layered)
        self.assertEqual(d.render_frame().size, (400, 632))
        self.assertEqual(d.render_frame().getpixel((40, 140))[3], 255)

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

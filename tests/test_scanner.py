import time
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from augment_scanner import GameLayout, Scanner, WinOCR, normalize, preprocess, title_mask
from data_engine import DataStore
from demo_scene import scene


class RecordingOCR(WinOCR):
    def __init__(self):
        super().__init__()
        self.batches = []

    def recognize(self, images):
        start = time.perf_counter()
        texts = super().recognize(images)
        self.batches.append((texts, time.perf_counter()-start))
        return texts


class ScannerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = DataStore().cached()
        cls.layout = GameLayout(0, 0, 1920, 1080)

    def setUp(self):
        self.engine = RecordingOCR()
        self.addCleanup(self.engine.close)
        self.scanner = Scanner(self.data.augments, self.engine)

    def strip(self, names):
        return scene(1920, 1080, names).crop(self.layout.strip())

    def test_real_ocr_layout_reroll_and_clear(self):
        three = ("泰坦的坚决", "珠光护手", "玻璃大炮")
        four = ("玻璃大炮", "泰坦的坚决", "珠光护手", "歌利亚巨人")
        cases = [("三卡冷启", three, three),
                 ("三卡单刷", ("泰坦的坚决", "灵巧", "玻璃大炮"), ("灵巧",)),
                 ("四卡", four, four),
                 ("四卡单刷", (*four[:3], "灵巧"), ("灵巧",))]
        for i, (label, names, changed) in enumerate(cases):
            with self.subTest(label=label):
                strip = self.strip(names)
                self.engine.batches.clear()
                start = time.perf_counter()
                self.assertEqual(self.scanner.scan(self.layout, strip, i).kind, "WAIT")
                event = self.scanner.scan(self.layout, strip, i+.1)
                elapsed = time.perf_counter()-start
                self.assertEqual(event.kind, "SHOW")
                self.assertEqual(tuple(self.data.augments[k]["name"] for k in event.ids), names)
                self.assertEqual(len(self.engine.batches), 1)
                texts, ocr_time = self.engine.batches[0]
                self.assertEqual(tuple(map(normalize, texts)), changed)
                print(f"{label} | WinRT {texts} | OCR {ocr_time:.3f}s | 两帧处理 {elapsed:.3f}s", flush=True)
                self.engine.batches.clear()
                self.assertEqual(self.scanner.scan(self.layout, strip, i+.2).kind, "WAIT")
                self.assertEqual(self.engine.batches, [])
        blank = Image.new("RGB", strip.size, "#1b2b38")
        start = time.perf_counter()
        self.assertEqual(self.scanner.scan(self.layout, blank, 10).kind, "WAIT")
        self.assertEqual(self.scanner.scan(self.layout, blank, 10.1).kind, "CLEAR")
        self.assertEqual(self.scanner.scan(self.layout, blank, 10.2).kind, "WAIT")
        self.assertFalse(self.scanner.visible)
        self.assertEqual(self.engine.batches, [])
        print(f"消失 | CLEAR 一次 | 0 次 OCR | 三帧处理 {time.perf_counter()-start:.3f}s", flush=True)
        process, reader = self.engine.process, self.engine.reader
        self.engine.close()
        self.assertIsNotNone(process.poll())
        self.assertFalse(reader.is_alive())

    def test_grayscale_retry_only_unmatched_slot(self):
        names = ("泰坦的坚决", "珠光护手", "玻璃大炮")
        strip = self.strip(names)
        real = self.engine.recognize
        def miss_once(batch):
            texts = real(batch)
            if len(self.engine.batches) == 1:
                return [*texts[:2], ""]
            return texts
        with patch.object(self.engine, "recognize", side_effect=miss_once):
            self.scanner.scan(self.layout, strip, 0)
            event = self.scanner.scan(self.layout, strip, 1)
        self.assertEqual(event.ids, ("1001", "1048", "1325"))
        self.assertEqual([len(texts) for texts, _ in self.engine.batches], [3, 1])
        self.assertEqual(normalize(self.engine.batches[1][0][0]), "玻璃大炮")

    def test_ocr_error_reaps_worker_and_recovers(self):
        strip = self.strip(("泰坦的坚决", "珠光护手", "玻璃大炮"))
        x, _, w, _ = self.layout.titles(3)[2]
        image = preprocess(title_mask(np.asarray(strip)[:, x:x+w]))
        self.engine.start()
        processes = []
        receive = self.engine._receive
        def fail_reply():
            reply = receive()
            if "texts" in reply:
                processes.append((self.engine.process, self.engine.reader))
                raise OSError("injected receive error")
            return reply
        with patch.object(self.engine, "_receive", side_effect=fail_reply):
            with self.assertRaisesRegex(OSError, "injected"):
                self.engine.recognize([image])
        self.assertEqual(len(processes), 2)
        for proc, reader in processes:
            self.assertIsNotNone(proc.poll())
            self.assertFalse(reader.is_alive())
        self.assertIsNone(self.engine.process)
        self.assertEqual(normalize(self.engine.recognize([image])[0]), "玻璃大炮")

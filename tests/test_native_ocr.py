"""Same PNG batches through the shipped worker and the legacy WinRT bridge."""
import base64
import io
import json
from pathlib import Path
from statistics import median
import subprocess
import time
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw, ImageFont
import psutil

from augment_scanner import GameLayout, WinOCR, normalize, preprocess, title_mask
from data_engine import resource_path
from demo_scene import scene
from shop import _shop_bands
from shop_ocr import _enhance, shop_text
from tests.test_shop_detection import labeled_panel


def batches():
    layout = GameLayout(0, 0, 1920, 1080)

    def cards(names):
        frame = np.asarray(scene(1920, 1080, names))
        return [preprocess(title_mask(frame[y:y+h, x:x+w]))
                for x, y, w, h in layout.titles(len(names))]

    double = Image.new("L", (300, 130), 255)
    ImageDraw.Draw(double).multiline_text((150, 65), "升级\n风暴狂涌", 0,
        font=ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 36), anchor="mm", align="center")
    rgb = labeled_panel(3, "全部装备", "出售")
    shop = _enhance(_shop_bands(rgb, (46, 30, 372, 244), None, bgra=False))
    three = cards(("泰坦的坚决", "珠光护手", "玻璃大炮"))
    return {"三选一": three, "单刷": three[1:2], "四选一": cards(("玻璃大炮", "泰坦的坚决", "珠光护手", "歌利亚巨人")),
            "二字": cards(("灵巧", "冰寒", "大力")), "双行": [np.asarray(double)], "商店": [shop]}


class NativeOCR(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not resource_path("assets", "WinRTOcrWorker.exe").is_file():
            subprocess.run(["pwsh", "-NoProfile", "-File", resource_path("ocr_worker", "build.ps1")], check=True)

    def exercise(self, native, samples):
        engine = WinOCR()
        self.addCleanup(engine.close)
        with patch("augment_scanner.subprocess.Popen", wraps=subprocess.Popen) as launch:
            start = time.perf_counter()
            engine.start()
            ready = time.perf_counter()
            engine.recognize(samples["三选一"])
            first = time.perf_counter()
            proc = engine.process
            name = "WinRTOcrWorker.exe" if native else "powershell.exe"
            self.assertEqual(psutil.Process(proc.pid).name().lower(), name.lower())
            if native:
                self.assertFalse(psutil.Process(proc.pid).children(recursive=True))
            result = {}
            timings = {}
            for label, batch in samples.items():
                times = []
                for _ in range(5):
                    t = time.perf_counter()
                    texts = engine.recognize(batch)
                    times.append((time.perf_counter()-t)*1000)
                    self.assertEqual(result.setdefault(label, texts), texts)
                timings[label] = round(median(times), 2)
            launch.assert_called_once()
        engine.close()
        self.assertEqual(proc.poll(), 0)
        self.assertFalse(engine.reader.is_alive())
        print(f"{name} ms: ready={(ready-start)*1000:.1f} first={(first-start)*1000:.1f} {timings}")
        return result

    def test_real_batches_and_missing_worker_fallback(self):
        samples = batches()
        actual = self.exercise(True, samples)
        with patch("augment_scanner.resource_path",
                   side_effect=lambda *p: Path("missing.exe") if p[0] == "assets" else resource_path(*p)):
            self.assertEqual(actual, self.exercise(False, samples))
        self.assertEqual(list(map(normalize, actual["三选一"])), ["泰坦的坚决", "珠光护手", "玻璃大炮"])
        self.assertEqual(actual["单刷"], actual["三选一"][1:2])
        self.assertEqual(list(map(normalize, actual["四选一"])), ["玻璃大炮", "泰坦的坚决", "珠光护手", "歌利亚巨人"])
        self.assertEqual(list(map(normalize, actual["二字"])), ["灵巧", "冰寒", "大力"])
        self.assertEqual(list(map(normalize, actual["双行"][0].splitlines())), ["升级", "风暴狂涌"])
        self.assertEqual(shop_text(actual["商店"][0]), (True, "全部装备 出售"))

    def test_failed_handshake_reaps_worker_before_fallback(self):
        engine = WinOCR()
        self.addCleanup(engine.close)
        receive = engine._receive
        workers = []

        def fail_once():
            if not workers:
                workers.append(engine.process)
                return {"ready": False}
            return receive()

        with patch.object(engine, "_receive", side_effect=fail_once):
            engine.start()
        self.assertIsNotNone(workers[0].poll())
        self.assertEqual(Path(engine.process.args[0]).name, "powershell.exe")

    def test_bad_request_then_single_image(self):
        engine = WinOCR()
        self.addCleanup(engine.close)
        engine.start()
        pipe = engine.process.stdin
        pipe.write('{"images":["?"]}\n')
        pipe.flush()
        with self.assertRaises(OSError):
            engine._receive()
        buf = io.BytesIO()
        Image.fromarray(batches()["双行"][0]).save(buf, format="PNG")
        pipe.write(json.dumps({"image": base64.b64encode(buf.getvalue()).decode()})+"\n")
        pipe.flush()
        reply = engine._receive()
        self.assertEqual(reply["text"].splitlines(), reply["lines"])
        self.assertEqual(len(reply["lines"]), 2)

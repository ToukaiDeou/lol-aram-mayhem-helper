import gc
import io
import json
from pathlib import Path
import tempfile
import threading
import time
import tkinter as tk
import unittest
from unittest.mock import patch
import zipfile

from PIL import Image

from augment_scanner import GameLayout
from demo_scene import scene
from lcu_client import Monitor
from overlay_app import App
from windows_access import is_low_integrity, process_integrity


class DiagnosticWorkflow(unittest.TestCase):
    def test_windows_integrity_and_low_storage(self):
        self.assertIsInstance(process_integrity(), int)
        self.assertTrue(is_low_integrity(0x1000))
        self.assertFalse(is_low_integrity(0x2000))
        self.assertFalse(is_low_integrity(None))
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        medium = folder / "medium.json"
        medium.write_text('{"offset":12,"allow450":false}')
        self.enterContext(patch("overlay_app.SETTINGS", medium))
        self.enterContext(patch("runtime.process_integrity", return_value=0x1000))
        self.enterContext(patch("overlay_app.local_low_folder", return_value=folder / "LocalLow"))
        self.enterContext(patch("runtime.foreground_layout", return_value=None))
        root = tk.Tk()
        app = App(root, monitor=False, hotkeys=False)
        try:
            root.update()
            widgets = list(root.winfo_children())
            labels = []
            for widget in widgets:
                widgets.extend(widget.winfo_children())
                if "text" in widget.keys():
                    labels.append(widget.cget("text"))
            self.assertTrue(any("低完整性" in label for label in labels if isinstance(label, str)))
            with patch("overlay_app.messagebox.showinfo") as help_message:
                app.show_integrity_help()
                self.assertIn("整个", help_message.call_args.args[1])
            self.assertEqual(app.offset.get(), 12)
            app.offset.set(20)
            app.setting_changed()
            self.assertEqual(json.loads(app.settings_path.read_bytes())["offset"], 20)
            self.assertEqual(json.loads(medium.read_bytes())["offset"], 12)
            app.save_diagnostic()
            saved, = app.settings_path.parent.glob("诊断/*.zip")
            with zipfile.ZipFile(saved) as archive:
                integrity = json.loads(archive.read("diagnostic.json"))["windows_integrity"]
            self.assertEqual((integrity["rid"], integrity["low"], integrity["storage"]),
                             (0x1000, True, "LocalAppDataLow"))
            self.assertIn("快捷方式", integrity["fix"])
            with (patch("overlay_app.atomic_write", side_effect=PermissionError),
                  patch("runtime.atomic_write", side_effect=PermissionError)):
                app.setting_changed()
                self.assertIn("仅本次有效", app.notice.get())
                app.save_diagnostic()
                self.assertIn("保存失败", app.notice.get())
        finally:
            app.close()
            del app, root
            gc.collect()

    def test_live_only_focus_return_and_saved_f6(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("overlay_app.SETTINGS", folder/"settings.json"))
        self.enterContext(patch("lcu_client.discover", return_value=None))
        self.enterContext(patch("lcu_client.LocalAPI.get", return_value={
            "gameData": {"gameMode": "KIWI", "mapNumber": 12, "gameTime": 45},
            "activePlayer": {}, "allPlayers": [],
        }))
        monitor = Monitor()
        self.addCleanup(monitor.close)
        state = monitor.poll()
        layout = GameLayout(0, 0, 1920, 1080)
        foreground = layout
        names = ("泰坦的坚决", "珠光护手", "玻璃大炮")
        frame = scene(1920, 1080, names).crop(layout.strip())
        self.enterContext(patch("runtime.foreground_layout", side_effect=lambda: foreground))
        self.enterContext(patch("overlay_app.foreground_layout", side_effect=lambda: foreground))
        self.enterContext(patch("augment_scanner.ImageGrab.grab", side_effect=lambda **_: frame))
        root = tk.Tk()
        app = App(root, monitor=False, hotkeys=False)

        def wait(condition):
            until = time.monotonic()+10
            while time.monotonic() < until:
                root.update()
                if condition():
                    return
                time.sleep(.015)
            self.fail(app.scan_status.get())

        try:
            app.runtime.client_state = state
            app.accept_state(state)
            self.assertTrue(app.runtime.mode.enabled)
            worker = threading.Thread(target=app.runtime._scanner)
            app.runtime.threads.append(worker)
            worker.start()
            wait(lambda: len(app.overlay.drawn) == 3)
            foreground = None
            wait(lambda: not app.ids)
            app.force(from_panel=True)
            self.assertIn("切回游戏", app.notice.get())
            foreground = layout
            wait(lambda: len(app.overlay.drawn) == 3 and "F6" in app.notice.get())
            frame = scene(1920, 1080, ("", "灵巧", "")).crop(layout.strip())
            app.force()
            wait(lambda: "F6" in app.notice.get() and "灵巧" in app.notice.get())
            self.assertEqual([app.data.augments[k]["name"] for k in app.ids if k], ["灵巧"])
            foreground = None  # Opening Settings must preserve the last game frame.
            wait(lambda: not app.ids)
            app.save_diagnostic()
            files = list((folder/"诊断").glob("*.zip"))
            self.assertEqual(len(files), 1)
            with zipfile.ZipFile(files[0]) as archive:
                report = json.loads(archive.read("diagnostic.json"))
                self.assertTrue(report["mode.enabled"])
                self.assertEqual(report["gameMode"], "KIWI")
                self.assertIsNone(report["foreground_layout"])
                manual = report["last_F6"]
                self.assertEqual(manual["phase"], "InProgress")
                self.assertIn("灵巧", manual["result"])
                self.assertTrue(manual["slots"]["3"][1]["attempts"])
                saved = Image.open(io.BytesIO(archive.read(manual["image"]))).convert("RGB")
                self.assertEqual((saved.size, saved.tobytes()), (frame.size, frame.tobytes()))
        finally:
            app.close()
            del app, root
            gc.collect()

import gc
import re
import tkinter as tk
import unittest
from unittest.mock import patch

from augment_scanner import GameLayout
from demo_scene import DEMO_IDS
from lcu_client import State
from overlay_app import App
from tests import mayhem_v25


class CardStateTests(unittest.TestCase):
    def setUp(self):
        self.layout = GameLayout(0, 0, 1920, 1080)
        self.enterContext(patch("overlay_app.foreground_layout", return_value=self.layout))
        self.enterContext(patch("overlay_app.load_tft_settings", return_value={}))
        self.root = tk.Tk()
        self.app = App(self.root, data=mayhem_v25(), monitor=False, hotkeys=False)

    def tearDown(self):
        self.app.close()
        self.app = self.root = None
        gc.collect()

    def labels(self):
        canvas = self.app.overlay.canvas
        return [canvas.itemcget(item, "text") for item in canvas.find_withtag("badge") if canvas.type(item) == "text"]

    def test_first_cards_then_hero_without_another_scan(self):
        app = self.app
        app.accept_state(State("GameStart", 2400, game_id="round"))
        generation = app.runtime.mode.generation
        self.assertTrue(app.runtime.mode.enabled)
        app.runtime.events.put(("scan", generation, "SHOW", self.layout, DEMO_IDS))
        complete = tk.BooleanVar(master=self.root)
        self.root.after(200, lambda: complete.set(True))
        self.root.wait_variable(complete)
        self.assertTrue(any("未识别到当前英雄" in label for label in self.labels()))
        app.accept_state(State("InProgress", 2400, hero="1", game_id="round"))
        for phase in ("GameStart", "Reconnect", "InProgress"):
            app.accept_state(State(phase, 2400, hero="1", game_id="round"))
            self.assertEqual(app.ids, DEMO_IDS)
            self.assertEqual(app.runtime.mode.generation, generation)
        for metric in ("胜率", "选取率"):
            self.assertEqual(sum(bool(re.match(metric + r"\s+\d+\.\d%", label)) for label in self.labels()), 3)
        app.accept_state(State("InProgress", 2400, hero="22", game_id="next"))
        self.assertFalse(app.ids)
        self.assertFalse(self.labels())

    def test_override_follows_session_not_delayed_game_id(self):
        app = self.app
        app.accept_state(State("GameStart", 2400, session_key="same"))
        app.hero_picker.set("黑暗之女")
        app.choose_hero()
        self.assertEqual(app.rows_key[0], "1")
        self.assertFalse(app.actual.hero)
        app.accept_state(State("InProgress", 2400, hero="22", game_id="345", session_key="same"))
        self.assertEqual((app.actual.hero, app.rows_key[0]), ("22", "1"))
        app.follow_hero()
        self.assertEqual(app.rows_key[0], "22")
        app.hero_picker.set("1")
        app.choose_hero()
        app.accept_state(State("ChampSelect", 2400, hero="99", game_id="346", session_key="next"))
        self.assertFalse(app.manual_hero)
        self.assertEqual(app.rows_key[0], "99")

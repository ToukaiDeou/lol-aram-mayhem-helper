"""v1.6 regression checks. No client, persistent settings or network required."""
import gc
import io
import tempfile
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests
from PIL import Image, ImageDraw

from augment_scanner import GameLayout, enable_dpi
from card_overlay import style, WS_EX_NOACTIVATE
from data_engine import DataStore
from lcu_client import Player, State
from overlay_app import App, hud_preferences
from playstyles import AUTO_STYLE, playstyles, shopping_plan
from post_game import FinishTracker, Match, evaluate, fetch_report, parse_report
from post_game_ui import demo_report
from recommender import recommend, rank_cards
from shop import Debounce, Icons, MODES, capture_shop, load_icon, shop_visible


class Builds(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = DataStore().cached()
        cls.styles = playstyles(cls.data, "51")

    def test_every_champion_has_usable_distinct_builds(self):
        for hero in self.data.heroes:
            options = playstyles(self.data, hero)
            self.assertEqual(options[0].name, AUTO_STYLE)
            self.assertTrue(3 <= len(options) <= 5, hero)
            self.assertEqual(len(options), len({s.core for s in options}), hero)
            for s in options[1:]:
                self.assertTrue(s.primary and s.tags and 3 <= len(s.core) <= 4)
                self.assertTrue(set(s.start + s.core) <= self.data.items.keys())

    def test_caitlyn_changes_top_grades_and_three_and_four_card_ranks(self):
        ult, crit = [recommend(self.data, "51", playstyle=s.name) for s in self.styles[1:]]
        self.assertFalse({r.id for r in ult[:4]} & {r.id for r in crit[:4]})
        self.assertIn("珠光护手", [r.name for r in ult[:4]])
        self.assertIn("灵巧", [r.name for r in crit[:4]])
        for ids in (("1048", "1022", "1084"), ("1048", "1022", "1084", "1336")):
            a,b = [rank_cards(ids, rows, self.data.augments) for rows in (ult,crit)]
            self.assertEqual(a[0][0], 1)
            self.assertNotEqual(b[0][0], 1)
            self.assertNotEqual(a[0][1].grade, b[0][1].grade)
            self.assertIn("大招穿甲流", a[0][1].reason)
            self.assertIn("暴击普攻流", b[1][1].reason)
            self.assertEqual(a[0][1].rate, b[0][1].rate)

    def test_evidence_uses_style_item(self):
        from copy import deepcopy
        data = deepcopy(self.data)
        data.tables["hero_augment_items.json"]["51"]["1048"] = {"items":[
            {"item":"6696", "name":"公理圆弧", "games":1000, "wins":550, "control":{"games":1200,"wins":600}}]}
        row = next(r for r in recommend(data, "51", playstyle="大招穿甲流") if r.id == "1048")
        self.assertIn("全段实测「公理圆弧」", row.reason)
        self.assertGreater(row.synergy, 0)

    def test_owned_and_next(self):
        ult, crit = [shopping_plan(self.data, "51", self.styles, s.name, [6676]) for s in self.styles[1:]]
        self.assertNotEqual(ult.core, crit.core)
        self.assertEqual(ult.owned, {"6676"})
        self.assertEqual(ult.next_item, "6696")
        self.assertEqual(crit.next_item, "3032")
        self.assertFalse(set(crit.alternatives) & set(crit.core))

    def test_auto_uses_observed_order_and_items(self):
        self.assertEqual(recommend(self.data, "51", items=["3031"]),
                         recommend(self.data, "51", items=["3031"], playstyle=AUTO_STYLE))
        plan = shopping_plan(self.data, "51", self.styles, AUTO_STYLE, ["3032"])
        self.assertEqual(plan.core, tuple(self.data.tables["core_builds.json"]["51"][0]["items"]))


class ShopTests(unittest.TestCase):
    def test_shop_layouts_and_crop(self):
        image = Image.new("RGB", (384,252), "#0a1621")
        draw = ImageDraw.Draw(image)
        draw.line((221,19,221,245), fill="#937a44", width=2)
        draw.line((19,42,348,42), fill="#39718b", width=2)
        for i in range(5):
            draw.rectangle((46+i*30,90,65+i*30,110), fill="#ca7133")
        for w,h in ((1920,1080), (2560,1440), (3840,2160)):
            def grab(bbox, all_screens):
                self.assertEqual(bbox, (-w, 0, 0, h))
                return image.resize((bbox[2]-bbox[0], bbox[3]-bbox[1]))
            with patch("shop.capture_rgb", side_effect=OSError), patch("shop.ImageGrab.grab", side_effect=grab):
                self.assertTrue(capture_shop(GameLayout(-w,0,w,h)).detected)

    def test_no_popup_for_blank_dark_hud_or_noise(self):
        for color in ("#0a1621", "black", "white"):
            self.assertFalse(shop_visible(Image.new("RGB", (384,252), color)))
        self.assertFalse(shop_visible(Image.effect_noise((384,252), 80).convert("RGB")))

    def test_debounce_on_and_off(self):
        detector = Debounce()
        self.assertEqual([detector.feed(v) for v in [True,False,True,True,False,True] + [False]*5],
                         [False,False,False] + [True]*7 + [False])

    def test_corrupt_cache_repaired_then_offline_hit(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (folder/"3031.png").write_bytes(b"broken")
        buffer = io.BytesIO()
        Image.new("RGB", (32,32), "red").save(buffer, "PNG")
        url = "https://game.gtimg.cn/images/lol/act/img/item/3031.png"
        with patch("shop.requests.get") as get:
            response = get.return_value.__enter__.return_value
            response.status_code = 200
            response.raw.read.return_value = buffer.getvalue()
            for _ in range(2):
                self.assertEqual(load_icon(folder,"3031",url).size, (32,32))
            self.assertIsNone(load_icon(folder, "3031", "https://example.com/3031.png"))
            get.assert_called_once()

    def test_offline_is_async_and_throttled(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        icons = Icons(folder)
        self.addCleanup(icons.close)
        with patch("shop.load_icon", side_effect=requests.Timeout) as read:
            self.assertIsNone(icons.request("3031", ""))
            for _ in range(100):
                icons.drain()
                if icons.retry["3031"] != float("inf"):
                    break
                time.sleep(.01)
            self.assertIsNone(icons.request("3031", ""))
            read.assert_called_once()


def live_packet():
    return {"gameData":{"gameId":42, "gameTime":861}, "activePlayer":{"riotId":"P1#CN"},
            "allPlayers":[{"team":"ORDER" if i < 5 else "CHAOS", "riotId":f"P{i}#CN", "championId":51,
                           "scores":{"kills":i, "deaths":3, "assists":5,"creepScore":23},
                           "items":[{"itemID":3031}]} for i in range(10)]}


def eog_packet():
    return {"gameId":42,"gameLength":1030,"localPlayer":{"summonerId":2},
            "teams":[{"teamId":100,"isWinningTeam":True,"players":[
                {"summonerId":i, "summonerName":f"P{i}", "championId":51, "stats":{
                    "CHAMPIONS_KILLED":str(i), "NUM_DEATHS":3,"ASSISTS":5,"TOTAL_DAMAGE_DEALT_TO_CHAMPIONS":16400,
                    "TOTAL_DAMAGE_TAKEN":12300,"GOLD_EARNED":10000, "TOTAL_HEAL":180, "TOTAL_DAMAGE_SHIELDED_ON_TEAMMATES":700}}
                for i in range(1,6)]}]}


def history_packet():
    return {"gameId":"42","gameDuration":1010,"teams":[{"teamId":100,"win":"Fail"}],
            "participantIdentities":[{"participantId":"2", "player":{"puuid":"local","summonerName":"自己"}}],
            "participants":[{"participantId":i,"teamId":100, "championId":51,
                             "stats":{"kills":5,"deaths":3,"assists":12,"totalDamageDealtToChampions":13000,
                                      "totalDamageTaken":9200,"item0":3031,"goldEarned":11000}} for i in range(1,6)]}


class Results(unittest.TestCase):
    def setUp(self):
        self.heroes = {"51":{"name":"凯特琳"}}
        self.match = Match("session","42",{"puuid":"local"},live_packet())
        self.stop = Mock()
        self.stop.wait.return_value = False

    def test_eog_priority_and_uppercase_stats(self):
        api = Mock()
        api.get.return_value = eog_packet()
        r = fetch_report(api, self.match, self.heroes, self.stop)
        api.get.assert_called_once_with("/lol-end-of-game/v1/eog-stats-block")
        self.assertTrue(r.win)
        p = r.allies[1]
        self.assertTrue(p.me)
        self.assertEqual((p.hero,p.damage_share,p.tank_share,p.care,p.efficiency),("凯特琳",.2,.2,880,1640))

    def test_delayed_history_and_identity(self):
        api = Mock()
        api.get.side_effect = [requests.Timeout(), {}, {"gameId":43}, history_packet()]
        r = fetch_report(api, self.match, self.heroes, self.stop)
        self.assertFalse(r.win)
        self.assertEqual(r.award, "尽力局 SVP")
        self.assertTrue(r.allies[1].me)
        self.assertEqual(r.allies[1].items, ("3031",))
        self.assertEqual(api.get.call_args.args[0], "/lol-match-history/v1/games/42")

    def test_history_flat_participant_format(self):
        packet = history_packet()
        for p in packet["participants"]:
            p.update(p.pop("stats"))
        report = parse_report({"info":packet},"战绩",self.heroes,"42",self.match.identity)
        self.assertEqual(report.allies[1].damage,13000)

    def test_missing_endpoints_use_snapshot(self):
        api = Mock()
        api.get.side_effect = requests.ConnectionError()
        r = fetch_report(api, self.match, self.heroes, self.stop)
        self.assertEqual(api.get.call_count,6)
        self.assertEqual((r.source,len(r.allies),len(r.enemies)),("2999",5,5))
        self.assertIsNone(r.blame)
        self.assertIsNone(r.win)
        self.assertIsNone(r.star.damage_share)
        self.assertIn("基础快照", r.summary())
        self.assertEqual(r.allies[1].cs,23)

    def test_wrong_or_ambiguous_identity(self):
        self.assertIsNone(parse_report(eog_packet(),"EOG",self.heroes,"41"))
        packet = live_packet()
        packet["allPlayers"][0]["riotId"] = "P1#CN"
        self.assertIsNone(parse_report(packet,"2999",self.heroes,"42"))

    def test_finish_dedup_and_last_snapshot(self):
        tracker = FinishTracker()
        state = State("InProgress", 2400, game_id="42", players=[Player(0,"P1#CN","51",True,"local")])
        tracker.observe(state, live_packet())
        tracker.observe(state, {})
        self.assertIsNone(tracker.observe(State("未连接"), {}))
        job = tracker.observe(State("PreEndOfGame"), {})
        self.assertEqual(job.snapshot,live_packet())
        self.assertEqual(job.identity["puuid"],"local")
        for phase in ("WaitingForStats","EndOfGame","Lobby"):
            tracker.observe(state, live_packet())
            self.assertIsNone(tracker.observe(State(phase),{}))
        tracker.observe(State("InProgress",450,game_id="43"),live_packet())
        self.assertIsNone(tracker.observe(State("EndOfGame"),{}))

    def test_live_game_end_without_lcu(self):
        packet = live_packet()
        packet["events"] = {"Events":[{"EventName":"GameEnd","Result":"Win"}]}
        job = FinishTracker().observe(State("InProgress",2400,game_id="42"),packet)
        self.assertTrue(fetch_report(None,job,self.heroes,self.stop).win)

    def test_outlier_and_copy(self):
        report = demo_report()
        self.assertEqual(report.blame,report.allies[3])
        for word in ("头号战犯","富哥哑火","SVP","奶盾救世主","抗伤劳模","2/16/3","我 · "):
            self.assertIn(word,report.summary())

    def test_tank_and_enchanter_protection(self):
        for attr in ("shield","healing","taken"):
            report = demo_report()
            setattr(report.blame,attr,65000)
            self.assertIsNone(evaluate(report.allies)[1])

    def test_no_forced_blame(self):
        report = demo_report()
        report.blame.assists = 30
        self.assertIsNone(evaluate(report.allies)[1])
        report.blame.assists = 0
        report.allies[0].damage = None
        self.assertIsNone(evaluate(report.allies)[1])


class HudIntegration(unittest.TestCase):
    def setUp(self):
        enable_dpi()
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("overlay_app.SETTINGS",self.folder/"settings.json"))
        self.enterContext(patch("runtime.process_integrity",return_value=0x1000))
        self.enterContext(patch("overlay_app.local_low_folder",return_value=self.folder/"Low"))
        self.enterContext(patch("shop.Icons.request",return_value=None))
        self.root = tk.Tk()
        self.app = App(self.root,monitor=False,hotkeys=False)
        self.root.update()

    def tearDown(self):
        self.app.close()
        self.app = self.root = None
        gc.collect()

    def test_capsule_click_refreshes_shop_cards_and_table(self):
        app = self.app
        app.demo_shop()
        self.root.update()
        window = app.shop
        self.assertTrue(style(window.win) & WS_EX_NOACTIVATE)
        self.assertEqual(window.plan.next_item,"6696")
        self.assertIn(("1048",1), app.overlay.drawn)
        canvas = window.canvas
        self.assertTrue(any(canvas.itemcget(i,"text")=="✓" for i in canvas.find_all() if canvas.type(i)=="text"))
        window.tooltip("6696")
        self.assertIn("英雄胜率", " ".join(canvas.itemcget(i,"text") for i in canvas.find_withtag("tip")
                                            if canvas.type(i)=="text"))
        for event in ("<Motion>","<Button-1>","<ButtonRelease-1>"):
            canvas.event_generate(event, x=window.px(63), y=window.px(80))
            self.root.update()
        self.assertEqual(app.style_var.get(), "暴击普攻流")
        self.assertEqual(window.plan.next_item,"3032")
        self.assertIn(("1022",1),app.overlay.drawn)
        self.assertIn("暴击普攻流",app.table.item(app.table.get_children()[0],"values")[-1])
        badges = app.overlay.canvas
        self.assertEqual(sum(badges.type(i)=="rectangle" for i in badges.find_withtag("badge")),3)
        self.assertTrue(any("暴击普攻流" in badges.itemcget(i,"text") for i in badges.find_withtag("badge")
                            if badges.type(i)=="text"))
        app.cycle_style()
        self.assertEqual(app.style_var.get(),AUTO_STYLE)
        app.go_live()
        self.assertFalse(window.visible)

    def test_match_and_champion_reset(self):
        app = self.app
        app.accept_state(State("InProgress",2400,hero="51",game_id="first"))
        app.cycle_style()
        self.assertEqual(app.style_var.get(),"大招穿甲流")
        app.accept_state(State("InProgress",2400,hero="51",game_id="second"))
        self.assertEqual(app.style_var.get(),AUTO_STYLE)
        app.cycle_style()
        app.accept_state(State("InProgress",2400,hero="12",game_id="second"))
        self.assertEqual(app.style_var.get(),AUTO_STYLE)

    def test_shop_events_bypass_periodic_check(self):
        app = self.app
        front = GameLayout(0, 0, 2560, 1440)
        with patch("overlay_app.foreground_layout", return_value=front):
            app.accept_state(State("InProgress", 2400, hero="51", game_id="a"))
            for key in (("a", front), None):
                app.next_shop_check = float("inf")
                app.runtime._set_shop(key)
                app.root.after_cancel(app.timer)
                app.tick()
                self.assertEqual(app.shop.visible, bool(key))

    def test_shop_mode_and_foreground_gate(self):
        app = self.app
        front = GameLayout(0,0,1920,1080)
        with patch("overlay_app.foreground_layout",return_value=front) as focus:
            app.accept_state(State("InProgress",2400,hero="51",game_id="a"))
            app.sync_shop()
            self.assertTrue(app.runtime.detect_shop)
            self.assertFalse(app.shop.visible)
            app.runtime.shop_open = ("a",front)
            app.sync_shop()
            self.assertTrue(app.shop.visible)
            app.shop_mode.set(MODES[2])
            app.shop_changed()
            self.assertFalse(app.runtime.detect_shop)
            self.assertFalse(app.shop.visible)
            app.toggle_shop()
            self.assertTrue(app.shop.visible)
            focus.return_value = None
            app.shop_focus_until = 0  # extended focus loss
            app.sync_shop()
            self.assertFalse(app.shop.visible)
            focus.return_value = front
            app.shop_mode.set(MODES[1])
            app.shop_changed()
            self.assertTrue(app.shop.visible)
            app.accept_state(State("InProgress",450,hero="51",game_id="b"))
            app.sync_shop()
            self.assertFalse(app.shop.visible)

    def test_topmost_focus_grace_style_and_manual_override(self):
        a = self.app
        front = GameLayout(0, 0, 2560, 1440)
        a.accept_state(State("InProgress", 2400, hero="51", game_id="a"))
        with (patch("overlay_app.foreground_layout", return_value=front) as focus,
              patch("overlay_app.user32.GetForegroundWindow", return_value=11),
              patch("overlay_app.user32.IsIconic", return_value=False),
              patch("overlay_app.user32.IsWindowVisible", return_value=True)):
            a.runtime.shop_open = ("a", front)
            a.sync_shop()
            self.assertTrue(a.shop.visible)
            with patch("hud_ui.user32.SetWindowPos") as pos:
                a.sync_shop()
                self.assertEqual(pos.call_args.args[1:], (-1, 0, 0, 0, 0, 19))
                focus.return_value = None
                a.sync_shop()
                self.assertTrue(a.shop.visible)
                self.assertEqual(pos.call_count, 1)
            focus.return_value = front
            a.cycle_style()
            self.assertTrue(a.shop.visible)
            a.runtime.shop_cards = True
            a.sync_shop()
            self.assertFalse(a.shop.visible)
            a.runtime.shop_cards = False
            a.runtime.shop_open = None
            a.toggle_shop()
            for value in [("a", front), None]*3:
                a.runtime.shop_open = value
                a.sync_shop()
                self.assertTrue(a.shop.visible)
            a.toggle_shop()
            self.assertFalse(a.shop.visible)
            a.runtime.shop_open = ("a", front)
            a.sync_shop()
            self.assertTrue(a.shop.visible)

    def test_low_integrity_persistence_and_safe_defaults(self):
        a = self.app
        self.assertEqual(hud_preferences(self.folder/"missing"),(MODES[0],(0,0),True,False))
        self.assertTrue(a.shop.icons.folder.is_relative_to(self.folder/"Low"))
        a.shop_mode.set(MODES[1])
        a.shop_offset = (-86,7)
        a.auto_report.set(False)
        a.timed_report.set(True)
        a.save_settings()
        self.assertEqual(hud_preferences(a.settings_path),(MODES[1],(-86,7),False,True))
        self.assertFalse((self.folder/"settings.json").exists())

    def test_report_and_preview_are_independent(self):
        a = self.app
        a.auto_report.set(False)
        report = demo_report()
        report.game_id = "real"
        a.receive_report(report)
        self.assertFalse(a.score_window.visible)
        a.demo_score()
        self.assertEqual(a.score_window.report.game_id, "demo")
        a.previous_report()
        self.assertIs(a.score_window.report,report)
        self.assertTrue(style(a.score_window.win)&WS_EX_NOACTIVATE)
        a.score_window.toggle()
        self.assertTrue(a.score_window.full)
        with patch.object(a.score_window.win,"clipboard_append") as copy, patch.object(a.score_window.win,"clipboard_clear"):
            a.score_window.copy()
            copy.assert_called_once_with(report.summary())
        a.score_window.hide()
        a.auto_report.set(True)
        a.timed_report.set(True)
        a.receive_report(report)
        self.assertTrue(a.score_window.visible)
        self.assertIsNotNone(a.score_window.timer)
        a.score_window.hide()
        self.assertIsNone(a.score_window.timer)

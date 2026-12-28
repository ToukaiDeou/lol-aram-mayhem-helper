"""Drive the local clients and screen recognition outside Tk's event thread."""
from dataclasses import asdict, dataclass, replace
from datetime import datetime
import io
import json
from pathlib import Path
import queue
import threading
import time
import zipfile

from augment_scanner import Scanner, WinOCR, foreground_layout
from bench_runtime import BenchRunner
from post_game import FinishTracker, fetch_report
from shop import FOCUS_GRACE, FRAME, capture_shop_frame, sidebar_rect, tab_down
from shop_ocr import ShopDetector, same_controls
from data_engine import atomic_write
from game_profiles import AUTO, MAYHEM, TFT_PROFILES, recognition_profile
from game_version import client_version, installed_version
from lcu_client import LocalAPI, Monitor, State, champion_name_map
from mmr_estimator import Estimate, HistoryProvider
from tft_scanner import TFTCalibration, TFTLayout, TFTScanner
from windows_access import LOW_INTEGRITY_FIX, LOW_INTEGRITY_NOTICE, is_low_integrity, process_integrity


HISTORY_WORKERS = 3
SHOP_ACTIVE = ("searching", "tracking", "moving", "tab")


@dataclass(frozen=True)
class ScanMode:
    generation: int = 0
    enabled: bool = False
    demo_layout: object = None
    profile: str = MAYHEM
    calibration: TFTCalibration = TFTCalibration()
    force_allowed: bool = True


class Runtime:
    def __init__(self, data, tft=None):
        self.data = data
        self.tft = tft
        self.champion_names = champion_name_map(data.heroes)
        self.version_auth = None
        self.version_wake = threading.Event()
        self.events = queue.Queue()
        self.history_jobs = queue.Queue()
        self.reports = queue.Queue()
        self.detect_shop = False
        self.shop_open = None
        self.shop_windows = (None, None)
        self.shop_ui = {}
        self.shop_status = {"reason": "idle"}
        self.shop_history = ()
        self.shop_cards = False
        self.shop_detector = ShopDetector(WinOCR())
        self.shop_key = self.shop_lost_at = None
        self.history_finished = queue.Queue()
        self.done = threading.Event()
        self.bench = BenchRunner(self.events, self.done)
        self.wake = threading.Event()
        self.scan_lock = threading.Lock()
        self.force_generation = None
        self.invalidate = threading.Event()
        self.mode = ScanMode()
        self.selection = AUTO
        self.client_state = State()
        self.last_champ_select = None
        self.feedback = "等待对局状态"
        self.last_sample = None
        self.last_manual_sample = None
        self.all_aram = False
        self.threads = []
        self.integrity = process_integrity()

    def start(self):
        if self.threads:
            return
        for target in (self._monitor, self._scanner, self._versions, self._reports, self._shop, *([self._history] * HISTORY_WORKERS)):
            t = threading.Thread(target=target, daemon=True)
            self.threads.append(t)
            t.start()

    def reload_data(self, data, tft):
        with self.scan_lock:
            if self.data is not data:
                self.champion_names = champion_name_map(data.heroes)
            self.data, self.tft = data, tft
        self.wake.set()

    def _versions(self):
        # Own the session so a slow/unsupported optional endpoint cannot stall gameflow.
        last = object()
        while not self.done.is_set():
            self.version_wake.clear()
            auth = self.version_auth
            version = None
            if auth:
                api = LocalAPI(*auth)
                try:
                    version = client_version(api)
                finally:
                    api.session.close()
            version = version or installed_version()
            if auth != self.version_auth:
                continue
            if version != last:
                self.events.put(("game_version", version))
                last = version
            if not self.done.is_set():
                self.version_wake.wait(30)

    def configure(self, enabled=False, demo_layout=None, *, keep_scan=False, profile=MAYHEM,
                  calibration=TFTCalibration(), force_allowed=True):
        with self.scan_lock:
            keep_scan = (keep_scan and profile == self.mode.profile and calibration == self.mode.calibration
                         and demo_layout == self.mode.demo_layout)
            if not keep_scan:
                self.last_sample = self.last_manual_sample = self.force_generation = None
            self.mode = ScanMode(self.mode.generation + (not keep_scan), enabled, demo_layout,
                                 profile, calibration, force_allowed)
        self.wake.set()

    def immediate(self):
        with self.scan_lock:
            self.force_generation = self.mode.generation
        self.wake.set()

    def lost_focus(self):
        self.invalidate.set()
        self.wake.set()

    def save_diagnostic(self, folder, state):
        now = datetime.now().astimezone()
        mode = self.mode
        is_tft = mode.profile in TFT_PROFILES
        layout = foreground_layout(require_process=True) if is_tft else foreground_layout()
        report = {
            "saved_at": now.isoformat(), "phase": state.phase, "queueId": state.queue,
            "gameMode": state.game_mode, "mapNumber": state.map_number, "live": state.live, "note": state.note,
            "lcu_connected": state.lcu_connected,
            "last_champ_select": self.last_champ_select,
            "mode.enabled": self.mode.enabled, "demo": bool(self.mode.demo_layout),
            "foreground_layout": asdict(layout) if layout else None, "status": self.feedback,
            "profile": mode.profile,
            "shop": {**self.shop_status, **self.shop_ui, "recent": self.shop_history},
            "catalog": (self.tft.meta if is_tft and self.tft else
                        {key: self.data.manifest.get(key) for key in ("patch", "seq", "snapshot_at")}),
        }
        low_integrity = is_low_integrity(self.integrity)
        report["windows_integrity"] = {"rid": self.integrity, "low": low_integrity}
        if low_integrity:
            report["windows_integrity"].update(message=LOW_INTEGRITY_NOTICE, fix=LOW_INTEGRITY_FIX,
                                               storage="LocalAppDataLow")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            last, manual = self.last_sample, self.last_manual_sample
            for key, sample in (("latest", last), ("last_F6", manual)):
                if sample is None:
                    continue
                details, image = sample
                report[key] = dict(details)
                if image is not None:
                    filename = "latest.png" if key == "latest" or manual is last else "last_F6.png"
                    report[key]["image"] = filename
                    if filename not in archive.namelist():
                        with archive.open(filename, "w") as output:
                            image.save(output, "PNG")
            archive.writestr("diagnostic.json", json.dumps(report, ensure_ascii=False, indent=2))
        path = Path(folder) / now.strftime("识别诊断_%Y%m%d_%H%M%S_%f.zip")
        atomic_write(path, buffer.getvalue())
        return path

    def close(self):
        self.done.set()
        self.reports.put(None)
        self.version_wake.set()
        self.wake.set()
        for _ in range(HISTORY_WORKERS):
            self.history_jobs.put(None)
        for thread in self.threads:
            thread.join()

    def _reports(self):
        while not self.done.is_set():
            job = self.reports.get()
            if job is None:
                return
            match, auth = job
            api = LocalAPI(*auth) if auth else None
            try:
                report = fetch_report(api, match, self.data.heroes, self.done)
                if report:
                    self.events.put(("report", report))
                else:
                    self.events.put(("error", "上局未取得可核实的本人战绩"))
            except Exception as exc:
                self.events.put(("error", "结算暂不可用 · " + type(exc).__name__))
            finally:
                if api:
                    api.session.close()

    def _set_shop(self, key):
        if self.shop_open != key:
            self.shop_open = key
            self.events.put(("shop", key))

    def _reset_shop(self):
        self._set_shop(None)
        self.shop_key = self.shop_lost_at = None
        self.shop_detector.reset()

    def _shop_tab(self):
        # TAB can cover a confirmed shop. Forget only pending changes.
        self.shop_lost_at = None
        self.shop_detector.feed(self.shop_detector.open)
        return "tab"

    def _poll_shop(self):
        state = self.client_state
        if not self.detect_shop or self.selection in TFT_PROFILES or (
                state.phase != "InProgress" or state.profile != MAYHEM):
            self._reset_shop()
            return "disabled"
        if self.shop_cards:
            self._reset_shop()
            return "augment_selection"
        if self.shop_key and self.shop_key[0] != state.match_key:
            self._reset_shop()
        sidebar, game = self.shop_windows
        front = foreground_layout(require_process=True, sidebar=sidebar, game=game)
        if front and front.standalone:
            self._reset_shop()
            return "standalone"
        if front:
            key = state.match_key, front
            if self.shop_key != key:
                self._reset_shop()
                self.shop_key = key
            d = self.shop_detector
            # Recheck after capture in case TAB changed mid-frame.
            if tab_down():
                return self._shop_tab()
            exclude = sidebar_rect(sidebar)
            sample, bands = capture_shop_frame(front, d.box, exclude, d.needs_review)
            verdict = None
            if bands is not None:
                if tab_down():
                    return self._shop_tab()
                verdict = d.review(sample, bands)
                # Cold startup can outlive a brief shop visit. Recheck pixels
                # before showing anything, without a second OCR request.
                if verdict == "accepted" and d.last_review["ms"] >= 100:
                    fresh, controls = capture_shop_frame(front, d.box, exclude, d.needs_review)
                    if not same_controls(bands, controls):
                        return "moving"
                    sample = fresh
            # Don't count a frame grabbed during Alt+Tab, HUD movement or a
            # transition to card selection as positive or negative evidence.
            if self.shop_cards or not self.detect_shop or state.match_key != self.client_state.match_key:
                self._reset_shop()
                return "state_changed"
            if (self.shop_windows != (sidebar, game) or sidebar_rect(sidebar) != exclude):
                return "moving"
            if foreground_layout(require_process=True, sidebar=sidebar, game=game) == front:
                self.shop_lost_at = None
                if tab_down():
                    return self._shop_tab()
                self._set_shop(key if d.observe(sample, verdict) else None)
                self.shop_status = {"semantic": d.last_review, "last_frame": {
                    "at": datetime.now().astimezone().isoformat(), "client": (front.width, front.height),
                    "normalized": FRAME, "masked": bool(exclude), **asdict(sample),
                    "open": d.open, "streak": d.streak}}
                return "tracking" if d.open else "searching"
        return self._shop_unavailable("focus")

    def _shop_unavailable(self, reason):
        now = time.monotonic()
        if self.shop_lost_at is None:
            self.shop_lost_at = now
        if now - self.shop_lost_at >= FOCUS_GRACE:
            self._reset_shop()
        return reason + ("_grace" if self.shop_open else "")

    def _shop(self):
        try:
            self._shop_loop()
        finally:
            self.shop_detector.engine.close()

    def _shop_loop(self):
        while not self.done.is_set():
            start = time.monotonic()
            try:
                reason = self._poll_shop()
            except Exception as exc:
                reason = self._shop_unavailable(type(exc).__name__)
            self.shop_status = {**self.shop_status, "reason": reason, "open": bool(self.shop_open)}
            if self.detect_shop and (self.shop_open or not self.shop_history or
                                     reason != self.shop_history[-1]["reason"] or reason == "searching"):
                self.shop_history = (*self.shop_history[-31:], self.shop_status)
            period = .10 if reason in SHOP_ACTIVE else .24
            self.done.wait(max(.03, period - (time.monotonic() - start)))

    def _monitor(self):
        tracker = FinishTracker()
        monitor = Monitor(background_lookups=True)
        wanted = {}
        while not self.done.is_set():
            try:
                front = foreground_layout()
                monitor.standalone = bool(front and front.standalone)
                monitor.tft_only = self.selection in TFT_PROFILES
                state = replace(monitor.poll(self.all_aram, champion_names=self.champion_names),
                                standalone=monitor.standalone)
                if self.version_auth != monitor.auth:
                    self.version_auth = monitor.auth
                    self.version_wake.set()
                self.client_state = state
                if state.phase == "ChampSelect":
                    self.last_champ_select = {
                        "observed_at": datetime.now().astimezone().isoformat(),
                        "lcu_connected": state.lcu_connected, "queueId": state.queue,
                        "gameMode": state.game_mode, "mapNumber": state.map_number,
                        "seats": len(state.players), "anonymous": sum(p.hidden for p in state.players),
                        "history_eligible": sum(bool(p.puuid) and not p.hidden for p in state.players),
                        "self_found": any(p.me for p in state.players), "heroId": state.hero,
                        "note": state.note,
                    }
                self.events.put(("state", state))
                if monitor.tft_only:
                    tracker.current = None
                elif match := tracker.observe(state, monitor.live_snapshot or {}):
                    self.reports.put((match, monitor.auth))
                while True:
                    try:
                        key, retryable = self.history_finished.get_nowait()
                    except queue.Empty:
                        break
                    if key in wanted:
                        wanted[key] = time.monotonic() + (5 if retryable else 60)
                if state.phase == "ChampSelect" and state.players and monitor.auth and not monitor.tft_only:
                    keys = set()
                    for p in sorted(state.players, key=lambda player: not player.me):
                        if p.hidden or not p.puuid:
                            continue
                        key = state.history_key(p)
                        keys.add(key)
                        if time.monotonic() >= wanted.get(key, 0):
                            # A separate session owns this worker's credentials and connection pool.
                            self.history_jobs.put((key, monitor.auth, p))
                            wanted[key] = float("inf")
                    wanted = {k:v for k,v in wanted.items() if k in keys}
                elif state.phase != "ChampSelect":
                    wanted.clear()
            except Exception as exc:
                monitor.bench_packet = None
                self.events.put(("error", "本地客户端读取失败 · "+type(exc).__name__))
            waiting_for_hero = self.client_state.scan_enabled(self.all_aram) and not self.client_state.hero
            delay = .25 if waiting_for_hero else .65 if self.client_state.phase == "ChampSelect" else 1.4
            try:
                self.bench.wait(monitor, delay)
            except Exception as exc:
                self.bench.close()
                self.bench.policy.cancel()
                self.events.put(("error", "替补席监听暂不可用 · " + type(exc).__name__))
                self.done.wait(delay)
        self.bench.close()
        monitor.close()

    def _history(self):
        while not self.done.is_set():
            job = self.history_jobs.get()
            if job is None:
                return
            key, auth, player = job
            state = self.client_state
            if self.selection in TFT_PROFILES or key[0] != state.match_key or not any(
                    state.history_key(p) == key and not p.hidden for p in state.players):
                self.history_finished.put((key, True))
                continue
            api = LocalAPI(*auth)
            try:
                result = HistoryProvider(api).lookup(player)
            except Exception as exc:
                self.events.put(("error", "近期战绩解析失败 · "+type(exc).__name__))
                result = Estimate(status="战绩格式暂不可用", retryable=True)
            finally:
                api.session.close()
            if self.selection not in TFT_PROFILES:
                self.events.put(("history", key, result))
            self.history_finished.put((key, result.retryable))

    def _scanner(self):
        engine = WinOCR()
        with self.scan_lock:
            data, tft = self.data, self.tft
        mayhem_scanner = Scanner(data.augments, engine)
        tft_scanner = TFTScanner(tft.lookup, engine) if tft else None
        scanner = mayhem_scanner
        generation = -1
        previous = None
        manual = False
        manual_deadline = 0.
        try:
            while not self.done.is_set():
                self.wake.clear()
                with self.scan_lock:
                    new_data, new_tft = self.data, self.tft
                    mode = self.mode
                    forced = self.force_generation == mode.generation
                    self.force_generation = None
                if data is not new_data:
                    data = new_data
                    mayhem_scanner.set_catalog(data.augments)
                if tft is not new_tft:
                    tft = new_tft
                    if tft_scanner is None:
                        tft_scanner = TFTScanner(tft.lookup, engine)
                    else:
                        tft_scanner.set_catalog(tft.lookup)
                if self.invalidate.is_set():
                    self.invalidate.clear()
                    scanner.reset()
                if generation != mode.generation:
                    scanner.reset()
                    scanner = (tft_scanner if mode.profile in TFT_PROFILES else mayhem_scanner)
                    if scanner is None:
                        scanner = mayhem_scanner
                    previous = None
                    manual = False
                    generation = mode.generation
                scanner = tft_scanner if mode.profile in TFT_PROFILES and tft_scanner else mayhem_scanner
                if manual and previous is None and time.monotonic() > manual_deadline:
                    manual = False
                is_tft = mode.profile in TFT_PROFILES
                state = self.client_state
                actual_tft = state.profile in TFT_PROFILES
                latest_profile, latest_allowed = recognition_profile(self.selection, state, self.all_aram)
                compatible = mode.demo_layout or (
                    (not is_tft and not actual_tft and latest_profile == MAYHEM)
                    or (is_tft and tft and latest_profile == mode.profile and latest_allowed))
                watching = compatible and (mode.enabled or (forced and mode.force_allowed) or manual)
                layout = mode.demo_layout
                if layout is None and watching:
                    client = foreground_layout(require_process=True) if is_tft else foreground_layout()
                    standalone_required = (is_tft and self.selection == AUTO
                                           and not (state.lcu_connected and actual_tft))
                    if client and (client.standalone if standalone_required else is_tft or not client.standalone):
                        layout = TFTLayout.for_game(client, mode.calibration) if is_tft else client
                if previous and layout != previous:
                    self.events.put(("scan", generation, "CLEAR", previous, ()))
                    scanner.reset()
                    manual_deadline = time.monotonic()+3
                previous = layout
                delay = .20 if mode.enabled or mode.demo_layout else 1.
                if not layout or is_tft:
                    self.shop_cards = False
                if layout:
                    captured = datetime.now().astimezone().isoformat()
                    failed = False
                    try:
                        event = scanner.scan(layout, force=forced, include_overlay=bool(mode.demo_layout))
                        ids = event.ids or scanner.pending
                        matches = ids if is_tft else [data.augments[k]["name"] for k in ids if k in data.augments]
                        if matches:
                            reason = "已识别 " + " / ".join(matches)
                        elif any(text for slots in scanner.last_texts.values() for slot in slots
                                 for text in slot["attempts"].values()):
                            reason = ("未同时确认云顶强化符文标题与三张符文卡" if is_tft
                                      else "OCR 已读到文字，未匹配到足够的符文")
                        else:
                            reason = "未读到符文标题"
                        if generation != self.mode.generation:
                            continue
                        self.shop_cards = not is_tft and bool(scanner.pending or scanner.visible)
                        self.feedback = reason
                        if event.kind != "WAIT":
                            self.events.put(("scan", generation, event.kind, layout, event.ids))
                        if scanner.pending != scanner.visible or scanner.misses == 1:
                            delay = .10
                        if not mode.enabled and not mode.demo_layout:
                            manual = bool(scanner.pending or scanner.visible)
                            if manual:
                                delay = .12
                    except Exception as exc:
                        self.shop_cards = False
                        failed = True
                        manual = False
                        self.events.put(("scan", generation, "CLEAR", layout, ()))
                        self.feedback = "识别暂不可用 · "+str(exc)
                        self.events.put(("scan_notice", generation, self.feedback))
                        delay = 2.
                    sample = ({"captured_at": captured, "layout": asdict(layout), "forced": forced,
                               "mode.enabled": mode.enabled, "demo": bool(mode.demo_layout),
                               "phase": state.phase, "queueId": state.queue, "gameMode": state.game_mode,
                               "strip_bounds": layout.strip(),
                               "result": self.feedback, "slots": scanner.last_texts}, scanner.last_strip)
                    with self.scan_lock:
                        if generation != self.mode.generation:
                            continue
                        self.last_sample = sample
                        if forced:
                            self.last_manual_sample = sample
                            self.events.put(("scan_notice", generation, "F6 · "+self.feedback))
                    if failed:
                        scanner.reset()
                elif forced:
                    self.feedback = ("当前对局与所选识别模式不一致" if not compatible or not mode.force_allowed
                                     else "F6 需要游戏窗口在前台，或先打开模拟三选一")
                    self.last_manual_sample = ({"captured_at": datetime.now().astimezone().isoformat(),
                                                "layout": None, "result": self.feedback}, None)
                    self.events.put(("scan_notice", generation, self.feedback))
                elif watching:
                    self.feedback = "游戏未处于前台，切回游戏后恢复识别"
                else:
                    self.feedback = "自动识别待机"
                self.wake.wait(delay)
        finally:
            engine.close()

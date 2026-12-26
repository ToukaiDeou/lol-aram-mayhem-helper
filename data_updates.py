"""Shared update entry point and the desktop's monotonic, single-flight schedule."""
from dataclasses import dataclass, field
import threading
import time

from cache_storage import patch_key
from data_engine import DataStore
from tft_data import TFTStore


@dataclass
class SyncResult:
    mayhem: object = None
    tft: object = None
    errors: dict = field(default_factory=dict)


def refresh_sources(manual=False, progress=lambda message: None):
    result = SyncResult()
    for name, key in (("海斗", "mayhem"), ("云顶", "tft")):
        try:
            progress(f"正在后台检查并更新{name}" + ("攻略" if key == "tft" else "统计"))
            if key == "mayhem":
                snapshot = DataStore().refresh(progress=progress)
            else:
                store = TFTStore()
                snapshot = store.refresh() if manual else store.check()
            setattr(result, key, snapshot)
        except Exception as exc:
            result.errors[name] = str(exc) or type(exc).__name__
    return result


def _run(events, manual):
    result = refresh_sources(manual, lambda message: events.put(("sync_progress", message)))
    events.put(("sync_done", result))


class UpdateSchedule:
    """Called only by Tk. Workers publish immutable snapshots through the event queue."""
    NORMAL = 6 * 3600
    WAITING = 30 * 60
    FAILED = 15 * 60

    def __init__(self, events, *, clock=time.monotonic):
        self.events = events
        self.clock = clock
        self.due = clock() + 1.8
        self.busy = False
        self.game = None
        self.started = False
        self.checked_patch = None

    def behind(self, data, tft):
        target = patch_key(self.game.full) if self.game else ()
        return [name for name, patch in (("海斗", data.manifest["patch"]),
                                         ("云顶", tft.meta["patch"] if tft else ""))
                if patch_key(patch) < target]

    def observe(self, game, data, tft):
        old = self.game
        self.game = game
        if game and (not old or game.patch != old.patch) and self.behind(data, tft):
            if self.started and game.patch != self.checked_patch:
                self.due = self.clock()
            return True
        return False

    def start(self, *, enabled, manual=False):
        if self.busy or (not manual and (not enabled or self.clock() < self.due)):
            return False
        self.busy = self.started = True
        threading.Thread(target=_run, args=(self.events, manual), name="snapshot-update", daemon=True).start()
        return True

    def finish(self, result, data, tft):
        self.busy = False
        self.checked_patch = self.game.patch if self.game else None
        behind = self.behind(data, tft)
        if result.errors:
            name, reason = next(iter(result.errors.items()))
            if 'http' in reason.lower() or 'connection' in reason.lower() or 'timed out' in reason.lower():
                reason = "数据源连接失败或超时"
            message = f"{'、'.join(result.errors)}更新失败 · 沿用已校验缓存 · {reason[:26]}"
            delay = self.FAILED
        elif behind:
            message = f"游戏已抢先更新至 {self.game.patch} · 等待{'、'.join(behind)}上游发布"
            delay = self.WAITING
        else:
            message = "已是最新" if self.game else "已同步上游 · 未检测到本地游戏版本"
            delay = self.NORMAL
        self.due = self.clock() + delay
        return message

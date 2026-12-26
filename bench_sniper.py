"""Bench preferences and single-owner, monotonic swap policy. No network or Tk."""
from dataclasses import dataclass, replace
import json
import random
import re

from lcu_client import ALIASES, _hero_key, cell_id, usable_id

DELAYS = {"fast": (90, 160), "normal": (180, 320), "steady": (320, 520)}
COOLDOWN = 1.5
SHORT_NAMES = {
    "81": "ez 黄毛", "51": "女警", "157": "风男", "777": "永恩 风男哥",
    "145": "卡莎", "99": "光辉 拉克丝", "22": "寒冰", "45": "小法",
    "1": "火女", "12": "牛头", "53": "机器人", "64": "瞎子 盲僧",
    "67": "vn", "202": "戏命师 烬", "21": "女枪 mf", "222": "金克丝 萝莉",
    "96": "大嘴", "18": "小炮", "236": "卢锡安 奥巴马", "110": "韦鲁斯",
    "4": "卡牌", "412": "锤石", "40": "风女", "37": "琴女", "16": "奶妈",
    "54": "石头 石头人", "32": "木木", "17": "蘑菇 提莫", "75": "狗头",
    "11": "剑圣", "92": "锐雯 瑞文", "36": "蒙多", "86": "盖伦 德玛",
    "238": "劫", "55": "卡特", "63": "火男", "115": "炸弹人", "101": "泽拉斯",
}


def hero_id(value):
    text = str(value)
    return text if re.fullmatch(r"[1-9][0-9]{0,5}", text) else ""


def search_heroes(heroes, query):
    query = _hero_key(query)
    exact, partial = [], []
    for key, hero in heroes.items():
        names = [key, hero["name"], hero.get("title", ""), *ALIASES.get(key, ()),
                 *SHORT_NAMES.get(key, "").split()]
        tokens = [_hero_key(n) for n in names if n]
        if query in tokens:
            exact.append(key)
        elif any(query in token for token in tokens):
            partial.append(key)
    return exact + sorted(partial, key=lambda k: heroes[k]["name"])


@dataclass(frozen=True)
class BenchConfig:
    enabled: bool = False
    mode: str = "notify"
    wishlist: tuple = ()
    delay: str = "normal"
    pause_on_win: bool = True

    @classmethod
    def load(cls, heroes, *paths):
        for path in paths:
            try:
                raw = json.loads(path.read_bytes())
            except (OSError, ValueError):
                continue
            if not isinstance(raw, dict):
                continue
            cfg = raw.get("bench")
            if not isinstance(cfg, dict):
                return cls()
            ids = cfg.get("wishlist")
            wishes = tuple(dict.fromkeys(str(k) for k in ids if hero_id(k) in heroes)) if isinstance(ids, list) else ()
            mode = "auto" if cfg.get("mode") == "auto" else "notify"
            delay = cfg.get("delay")
            return cls(cfg.get("enabled") is True, mode, wishes,
                       delay if isinstance(delay, str) and delay in DELAYS else "normal",
                       cfg.get("pause_on_win") is not False)
        return cls()

    def edit(self, action, key=None):
        items = list(self.wishlist)
        if action == "clear":
            items.clear()
        elif action == "add" and hero_id(key) and key not in items:
            items.append(key)
        elif key in items:
            i = items.index(key)
            if action == "remove":
                items.pop(i)
            elif action in ("up", "down"):
                j = i + (-1 if action == "up" else 1)
                if 0 <= j < len(items):
                    items[i], items[j] = items[j], items[i]
        return replace(self, wishlist=tuple(items))


def allowed(flow, allow450):
    if (flow.phase != "ChampSelect" or not flow.lcu_connected or flow.map_number == 22
            or any("TFT" in t for t in (*flow.queue_types, flow.game_mode))):
        return False
    if flow.queue == 450:
        return allow450 is True and flow.game_mode in ("", "ARAM")
    return ((flow.queue == 2400 and flow.game_mode in ("", "KIWI", "ARAM"))
            or (not flow.queue and flow.game_mode == "KIWI"))


@dataclass(frozen=True)
class Seat:
    match: str
    hero: str
    bench: tuple

    @classmethod
    def read(cls, flow, draft, allow450):
        # Never infer ownership from pick intent, cached seats, OCR, or a manual build override.
        if not allowed(flow, allow450) or not isinstance(draft, dict) or draft.get("benchEnabled") is not True:
            return None
        team, bench = draft.get("myTeam"), draft.get("benchChampions")
        local = cell_id(draft.get("localPlayerCellId"))
        if local is None or not isinstance(team, list) or not isinstance(bench, list):
            return None
        own = [hero_id(p.get("championId")) for p in team
               if isinstance(p, dict) and cell_id(p.get("cellId")) == local]
        ids = tuple(hero_id(p.get("championId")) if isinstance(p, dict) else "" for p in bench)
        if len(own) != 1 or not own[0] or not all(ids):
            return None
        match = usable_id(draft.get("gameId")) or flow.flow_game_id
        return cls(match, own[0], ids)


class BenchPolicy:
    def __init__(self):
        self.next_write = 0.
        self.config = BenchConfig()
        self.reset(None)

    def reset(self, match):
        # A new draft never bypasses the process-wide cooldown.
        self.match = match
        self.owner = self.expected = self.paused = ""
        self.attempts = {}
        self.alerted = set()
        self.cancel()

    def cancel(self):
        self.target = ""
        self.due = None
        self.sound = False
        self.status = "待命中" if self.config.enabled else "未开启"

    def pause(self, message="本局暂停"):
        self.cancel()
        self.paused = self.status = message

    def observe(self, seat, config, now):
        if config != self.config:
            self.config = config
            self.cancel()
        self.sound = False
        if not config.enabled or seat is None:
            self.cancel()
            return
        if not seat.match and config.mode == "auto":
            self.cancel()
            self.status = "等待对局编号"
            return
        if seat.match and seat.match != self.match:
            self.reset(seat.match)
        self.attempts = {k: v for k, v in self.attempts.items() if k in seat.bench}
        self.alerted.intersection_update(seat.bench)
        if self.owner and self.owner != seat.hero:
            if seat.hero != self.expected:
                self.pause("手动换将 · 本局暂停")
            elif config.pause_on_win:
                self.pause("已抢到 · 本局暂停")
            self.expected = ""
        self.owner = seat.hero
        if self.paused and (config.mode == "auto" or self.paused == "本局暂停"):
            self.status = self.paused
            return
        hits = [k for k in config.wishlist if k in seat.bench]
        if config.mode != "auto":
            self.sound = bool(set(hits) - self.alerted)
            self.alerted.update(hits)
            self.status = "零写入提醒命中" if hits else "待命中 · 仅提醒"
            return
        if self.expected:
            self.status = "等待客户端确认"
            return
        best = next((k for k in config.wishlist if k in seat.bench or k == seat.hero), "")
        if not best or best == seat.hero or best in self.attempts:
            self.cancel()
            if best == seat.hero:
                self.status = "已持有更优英雄"
            elif best:
                self.status = ("接口冷却中 · " if now < self.next_write else "") + self.attempts[best]
            return
        if best != self.target:
            self.target = best
            self.due = max(self.next_write, now + random.randint(*DELAYS[config.delay]) / 1000)
        self.status = "接口冷却中" if now < self.next_write else "拟人延迟等待中"

    def claim(self, now):
        if self.due is None or now < self.due or now < self.next_write:
            return None
        key = self.target
        self.attempts[key] = "等待结果"
        self.next_write = now + COOLDOWN
        self.cancel()
        return key

    def result(self, key, code):
        if code and 200 <= code < 300:
            self.expected = key
            self.status = "等待客户端确认"
        else:
            self.status = f"HTTP {code} · 本次已跳过" if code else "连接异常 · 本次已跳过"
        self.attempts[key] = self.status

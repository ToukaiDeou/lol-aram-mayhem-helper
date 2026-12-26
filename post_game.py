"""End-of-game normalization and conservative team-relative highlights."""
from dataclasses import dataclass, field
from statistics import median
import requests

from game_profiles import MAYHEM
from lcu_client import _champion, _match_index, champion_name_map, riot_name, usable_id

END_PHASES = {"PreEndOfGame", "WaitingForStats", "EndOfGame"}


@dataclass
class Line:
    name: str
    hero: str
    team: str
    me: bool
    kills: int
    deaths: int
    assists: int
    damage: int | None = None
    taken: int | None = None
    healing: int | None = None
    shield: int | None = None
    gold: int | None = None
    cs: int | None = None
    items: tuple = ()
    kp: float | None = None
    damage_share: float | None = None
    tank_share: float | None = None
    score: float = 0
    tags: list = field(default_factory=list)

    @property
    def kda(self):
        return f"{self.kills}/{self.deaths}/{self.assists}"

    @property
    def efficiency(self):
        return self.damage * 1000 / self.gold if self.gold and self.damage is not None else None

    @property
    def care(self):
        return (self.healing or 0) + (self.shield or 0)


def pct(value):
    return "—" if value is None else f"{value:.0%}"


@dataclass
class Report:
    game_id: str
    source: str
    seconds: int
    win: bool | None
    allies: list
    enemies: list
    star: Line
    blame: Line | None

    @property
    def title(self):
        result = {True: "胜利", False: "惜败", None: "结算待定"}[self.win]
        hero = next((p.hero for p in self.allies if p.me), "我方")
        clock = f"{self.seconds//60:02}:{self.seconds%60:02}" if self.seconds else "—"
        other = sum(p.kills for p in self.enemies) if self.enemies else "—"
        return f"{result}  ·  {hero}   {clock}   {sum(p.kills for p in self.allies)} : {other}"

    @property
    def award(self):
        return {True: "MVP", False: "尽力局 SVP", None: "本方亮点"}[self.win]

    @property
    def verdict(self):
        return "全员在线 · 无人背锅" if self.source != "2999" else "基础快照 · 暂不判责"

    def summary(self):
        lines = [f"【海斗】{self.title} · {self.source}", f"{self.award}  {self.star.name} {self.star.kda}"]
        b = self.blame
        lines.append(f"头号战犯  {b.name} {b.kda} · 参团 {pct(b.kp)}" if b else self.verdict)
        for p in self.allies:
            lines.append(f"{'我 · ' if p.me else ''}{p.name}（{p.hero}） {p.kda}  参团 {pct(p.kp)}"
                         f"  输出 {pct(p.damage_share)}  承伤 {pct(p.tank_share)}  {' / '.join(p.tags)}")
        return "\n".join(lines)


def evaluate(team, allow_blame=True):
    kills = sum(p.kills for p in team)
    damage = sum(p.damage or 0 for p in team)
    taken = sum(p.taken or 0 for p in team)
    rich = median(p.gold or 0 for p in team)
    deaths = median(p.deaths for p in team)
    efficiency = median(p.efficiency or 0 for p in team)
    candidates = []
    for p in team:
        p.tags.clear()
        p.kp = min(1, (p.kills + p.assists) / kills) if kills else None
        p.damage_share = p.damage / damage if damage and p.damage is not None else None
        p.tank_share = p.taken / taken if taken and p.taken is not None else None
        output, tank = p.damage_share or 0, p.tank_share or 0
        kp = p.kp or 0
        kda = (p.kills + p.assists) / max(1, p.deaths)
        conversion = (p.efficiency or 0) / max(1, efficiency)
        # Compare support volume with team damage taken, never with a tiny healing pool.
        care = p.care / max(10000, taken or damage)
        frontline = tank >= .245 and kp >= .4
        support = care >= .055 or (kp >= .65 and p.assists >= 2 * p.kills)
        role = max(output * 85 + min(conversion, 2) * 5,
                   tank * 85 + kp * 6, min(35, care * 210) + kp * 8)
        p.score = round(35 * kp + 5 * min(kda, 5) + role + 12 * tank + min(care * 35, 6), 1)
        if output >= .28:
            p.tags.append("输出核心")
        if frontline:
            p.tags.append("抗伤劳模")
        if care >= .055:
            p.tags.append("奶盾救世主")
        if kp >= .8:
            p.tags.append("团战全勤")
        if (allow_blame and len(team) == 5 and kills >= 10 and damage and taken and
                all(q.damage is not None and q.taken is not None for q in team)
                and not (support or frontline) and tank < .25 and kp < .45 and kda < 1.5
                and output < .14 and p.deaths >= max(6, deaths * 1.25)):
            candidates.append(p)
    star = max(team, key=lambda p: p.score)
    blame = min(candidates, key=lambda p: p.score, default=None)
    if blame and blame.score < median(p.score for p in team) * .65:
        blame.tags.append("温泉常客")
        if rich and (blame.gold or 0) > rich and (blame.efficiency or 0) < efficiency * .6:
            blame.tags.append("富哥哑火")
        elif blame.kp < .25:
            blame.tags.append("全场隐身")
        elif blame.damage_share < .08:
            blame.tags.append("刮痧师傅")
    else:
        blame = None
    return star, blame


def number(*values):
    for value in values:
        try:
            n = int(float(value))
            if n >= 0:
                return n
        except (TypeError, ValueError, OverflowError):
            pass
    return None


def outcome(value):
    text = str(value).lower()
    if text in {"true", "win", "victory", "1", "w"}:
        return True
    if text in {"false", "fail", "loss", "defeat", "0", "lose", "l"}:
        return False


def parse_report(payload, source, heroes, game_id="", identity=None):
    if not isinstance(payload, dict):
        return
    if isinstance(payload.get("info"), dict):
        payload = payload["info"]
    game = payload.get("gameData") or {}
    found = usable_id(payload.get("gameId") or game.get("gameId"))
    if game_id and found and str(game_id) != found:
        return
    teams = payload.get("teams") or []
    wins, players = {}, []
    local = payload.get("localPlayer") or payload.get("activePlayer") or {}
    if source == "2999":
        players = payload.get("allPlayers") or []
    elif source == "EOG":
        for t in teams:
            key = str(t.get("teamId") or t.get("team") or len(wins)+1)
            wins[key] = outcome(t.get("isWinningTeam", t.get("win")))
            players.extend(dict(p, teamId=key) for p in t.get("players") or [])
    else:
        ids = {str(i["participantId"]): i.get("player") or {} for i in payload.get("participantIdentities") or []}
        players = [{**ids.get(str(p.get("participantId")), {}), **p} for p in payload.get("participants") or []]
        wins = {str(t.get("teamId")): outcome(t.get("win")) for t in teams}
    if not players:
        return
    index = _match_index(players, local)
    if index is None:
        index = _match_index(players, identity or {})
    if index is None and local.get("participantId"):
        match = [i for i, p in enumerate(players) if p.get("participantId") == local["participantId"]]
        if len(match) == 1:
            index = match[0]
    if index is None:
        marked = [i for i, p in enumerate(players) if p.get("isLocalPlayer") is True]
        if len(marked) == 1:
            index = marked[0]
    if index is None:
        return
    names = champion_name_map(heroes)
    lines = []
    for i, row in enumerate(players):
        raw = row.get("stats") or row.get("scores") or row
        stats = {str(k).replace("_", "").lower(): v for k, v in raw.items()}

        def stat(*keys):
            return number(*(stats.get(k.lower()) for k in keys))

        kills, deaths, assists = stat("kills", "championsKilled"), stat("deaths", "numDeaths"), stat("assists")
        if None in (kills, deaths, assists):
            return
        hero = _champion(row, names) or _champion({"championName":row.get("skinName")}, names)
        equipment = row.get("items") or [stats.get(f"item{n}") for n in range(7)]
        equipment = tuple(str(item) for v in equipment
                          if (item := number(v.get("itemID", v.get("itemId")) if isinstance(v, dict) else v)))
        side = str(row.get("teamId") or row.get("team") or "")
        if not side:
            return
        lines.append(Line(riot_name(row) or f"玩家 {i+1}", heroes.get(hero, {}).get("name") or
                          row.get("championName") or row.get("skinName") or hero or "未知", side, i == index,
                          kills, deaths, assists, stat("totalDamageDealtToChampions", "damageDealtToChampions"),
                          stat("totalDamageTaken"), stat("totalHealsOnTeammates", "totalHeal"),
                          stat("totalDamageShieldedOnTeammates", "totalShieldedOnTeammates"),
                          stat("goldEarned", "gold"), stat("totalMinionsKilled", "minionsKilled", "creepScore"), equipment))
        if i == index and wins.get(side) is None:
            wins[side] = outcome(stats.get("win", stats.get("winner")))
    me = lines[index]
    allies = [p for p in lines if p.team == me.team]
    enemies = [p for p in lines if p.team != me.team]
    win = wins.get(me.team)
    if source == "2999":
        for event in (payload.get("events") or {}).get("Events", []):
            if event.get("EventName") == "GameEnd":
                win = outcome(event.get("Result"))
    seconds = number(payload.get("gameLength"), payload.get("gameDuration"), game.get("gameTime")) or 0
    if seconds > 86400:
        seconds //= 1000
    star, blame = evaluate(allies, source != "2999" and (not seconds or seconds >= 300))
    if enemies:
        evaluate(enemies, False)
    return Report(found or str(game_id), source, seconds, win, allies, enemies, star, blame)


@dataclass
class Match:
    key: str
    game_id: str
    identity: dict
    snapshot: dict = field(default_factory=dict)


class FinishTracker:
    """Bind packets to the observed Mayhem session. Disconnects alone never end a game."""
    def __init__(self):
        self.current = None
        self.done = set()

    def observe(self, state, packet):
        if state.phase == "InProgress" and state.profile == MAYHEM:
            key = state.match_key or state.game_id
            if not self.current or (self.current.key != key and not (
                    self.current.game_id and self.current.game_id == state.game_id)):
                self.current = Match(key, state.game_id, {})
            match = self.current
            match.game_id = state.game_id or match.game_id
            me = next((p for p in state.players if p.me), None)
            if me:
                match.identity = dict(puuid=me.puuid, summonerId=me.summoner, riotId=me.name)
            rows = packet.get("allPlayers") or []
            if (rows and len(rows) >= len(match.snapshot.get("allPlayers", ()))
                    and all(isinstance(p, dict) and p.get("scores") for p in rows)):
                match.snapshot = packet
                active = packet.get("activePlayer") or {}
                if not match.identity.get("riotId"):
                    match.identity["riotId"] = riot_name(active)
            if not state.lcu_connected and any(e.get("EventName") == "GameEnd"
                    for e in (packet.get("events") or {}).get("Events", ()) if isinstance(e, dict)):
                return self.finish()
        elif state.phase in END_PHASES | {"Lobby", "None", "Matchmaking", "ReadyCheck"} and self.current:
            return self.finish()
        elif state.phase in {"ChampSelect", "GameStart"} or state.phase == "InProgress" and state.profile:
            self.current = None

    def finish(self):
        if self.current:
            match, self.current = self.current, None
            key = match.game_id or match.key
            if key and key not in self.done:
                self.done.add(key)
                return match


def fetch_report(api, match, heroes, stop):
    def read(source, path=None):
        try:
            payload = api.get(path) if path else match.snapshot
            return parse_report(payload, source, heroes, match.game_id, match.identity)
        except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError, IndexError):
            return None

    partial = None
    if api:
        for delay in (0, .8, 1.6):
            if stop.wait(delay):
                return
            for source, path in (("EOG", "/lol-end-of-game/v1/eog-stats-block"),
                                 ("战绩", f"/lol-match-history/v1/games/{match.game_id}")):
                if source == "战绩" and not str(match.game_id).isdecimal():
                    continue
                result = read(source, path)
                if result:
                    if len(result.allies) == 5 and all(p.damage is not None for p in result.allies):
                        return result
                    if not partial or len(result.allies) > len(partial.allies):
                        partial = result
    live = read("2999")
    return live if live and (not partial or len(live.allies) > len(partial.allies)) else partial

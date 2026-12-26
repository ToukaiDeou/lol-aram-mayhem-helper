"""Local form estimate. The score and its tiers are display heuristics, not Riot MMR."""
from dataclasses import dataclass, replace
from statistics import mean
from urllib.parse import quote

import requests


def band(score):
    return "casual" if score < 1600 else "mid" if score < 2400 else "high"


BADGES = {"casual": "娱乐", "mid": "中分", "high": "高分前5%"}
TIERS = ("IRON", "BRONZE", "SILVER", "GOLD", "PLATINUM", "EMERALD",
         "DIAMOND", "MASTER", "GRANDMASTER", "CHALLENGER")


@dataclass(frozen=True)
class Estimate:
    score: int | None = None
    games: int = 0
    wins: int = 0
    streak: int = 0
    status: str = "暂无近期海斗样本"
    retryable: bool = False

    @property
    def confidence(self):
        return "—" if not self.games else "低" if self.games < 8 else "中" if self.games < 20 else "较高"

    @property
    def badge(self):
        return BADGES[band(self.score)] if self.score is not None else "—"


def team_summary(estimates):
    known = [e.score for e in estimates if e.score is not None]
    score = round(mean(known)) if known else None
    return score, band(score) if known else "all", len(known)


def result_for(game, puuid):
    identities = game.get("participantIdentities") or []
    ids = {str(p["participantId"]) for p in identities
           if isinstance(p, dict) and p.get("participantId") and isinstance(p.get("player"), dict)
           and p["player"].get("puuid") == puuid}
    for p in game.get("participants") or []:
        if not isinstance(p, dict):
            continue
        participant_puuid = p.get("puuid")
        matches = participant_puuid == puuid if participant_puuid else str(p.get("participantId")) in ids
        if not matches:
            continue
        stats = p["stats"] if isinstance(p.get("stats"), dict) and p["stats"] else p
        if stats.get("gameEndedInEarlySurrender") in (True, 1, "true", "TRUE"):
            return None
        win = stats.get("win")
        return win if isinstance(win, bool) else None


def ranked_prior(stats):
    if not isinstance(stats, dict):
        return 1800
    queue_map = stats.get("queueMap")
    queues = stats.get("queues") or (queue_map.values() if isinstance(queue_map, dict) else [])
    for queue in queues:
        if isinstance(queue, dict) and queue.get("queueType") == "RANKED_SOLO_5x5" and (tier := queue.get("tier")) in TIERS:
            return 1680 + TIERS.index(tier) * 40
    return 1800


def _games(history):
    group = history.get("games") if isinstance(history, dict) else history
    games = group.get("games") if isinstance(group, dict) else group
    if isinstance(games, list):
        return [match.get("info", match) for match in games if isinstance(match, dict)]
    return None


def _created(game):
    try:
        return int(game.get("gameCreation") or game.get("gameStartTimestamp") or 0)
    except (TypeError, ValueError):
        return 0


def estimate(history, ranked, puuid):
    games = _games(history)
    if games is None:
        return Estimate(status="战绩格式暂不可用", retryable=True)
    seen, outcomes = set(), []
    ordered = sorted((g for g in games if isinstance(g, dict)), key=_created, reverse=True)
    for game in ordered:
        gid = str(game.get("gameId") or "").strip()
        queue = str(game.get("queueId") or "").strip()
        mode = str(game.get("gameMode") or "").strip().upper()
        is_mayhem = queue == "2400" or (queue != "450" and mode == "KIWI")
        if not is_mayhem or (gid and gid in seen):
            continue
        outcome = result_for(game, puuid)
        if outcome is not None:
            seen.add(gid)
            outcomes.append(outcome)
    if not outcomes:
        return Estimate()
    n, wins = len(outcomes), sum(outcomes)
    smooth = (wins + 6) / (n + 12)
    score = round(ranked_prior(ranked) + 2200 * (smooth - 0.5))
    streak = next((i for i, w in enumerate(outcomes) if w != outcomes[0]), n)
    return Estimate(score, n, wins, streak if outcomes[0] else -streak, "")


class HistoryProvider:
    """Extension point: an optional provider can implement lookup(player) -> Estimate."""
    def __init__(self, api):
        self.api = api

    def _history(self, pid):
        base = "/lol-match-history/v1/products/lol/" + pid + "/matches?begIndex=0&endIndex="
        try:
            return self.api.get(base + "39")
        except requests.HTTPError as exc:
            code = exc.response.status_code if exc.response is not None else 0
            if code not in {400, 413, 416, 422}:
                raise
            return self.api.get(base + "19")

    def lookup(self, player):
        if player.hidden:
            return Estimate(status="战绩隐藏")
        if not player.puuid:
            return Estimate(status="身份暂缺")
        pid = quote(player.puuid, safe="")
        try:
            history = self._history(pid)
        except requests.HTTPError as exc:
            code = exc.response.status_code if exc.response is not None else 0
            if code == 403:
                return Estimate(status="战绩隐藏")
            return Estimate(status="战绩暂不可用", retryable=True)
        except (requests.RequestException, ValueError):
            return Estimate(status="战绩暂不可用", retryable=True)
        result = estimate(history, {}, player.puuid)
        if not result.games:
            return result
        try:
            ranked = self.api.get("/lol-ranked/v1/ranked-stats/" + pid)
        except (requests.RequestException, ValueError):
            return result
        return replace(result, score=result.score + ranked_prior(ranked) - 1800)

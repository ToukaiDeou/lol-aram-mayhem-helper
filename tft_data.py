"""Versioned, offline TFT catalog, author guides, and public statistical data."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re

import requests

from cache_storage import CACHE_ERRORS, SnapshotLocations, patch_key
from data_engine import ROOT, atomic_write
from game_profiles import TFT_DOUBLE, TFT_UNKNOWN

CATALOG_URL = "https://game.gtimg.cn/images/lol/act/img/tft/js/{}.js"
GUIDE_TEMPLATE = "https://game.gtimg.cn/images/lol/act/tftzlkauto/json/lineupJson/s{}/6/lineup_detail_total.json"
GUIDE_DATA_URL = GUIDE_TEMPLATE.format(19)
GUIDE_URL = "https://lol.qq.com/tft/"
STATS_URL = "https://mlol.qt.qq.com/go/exploit/proxy"
META_STATS = "https://api-hc.metatft.com/tft-stat-api/"
META_COMPS = "https://api-hc.metatft.com/tft-comps-api/"
SEASON = "2026.S19"
GRADES = ("SS", "S", "A", "B", "C", "D")
PACED = ("低费赌", "三费追三", "速8", "九五", "双人高上限")
AUGMENT_QUEUES = {"standard": "1100", "double": "1160"}
DIFFICULTIES = ("入门", "中等", "较难")
DIFFICULTY_RULE = "推断规则：九五或专属强化为较难，追三星或多次解锁为中等，其余为入门"
AUGMENT_TIERS = {1: "银", 2: "金", 3: "棱彩"}
AUGMENT_TAGS = {"combat": "战力", "trait": "羁绊", "items": "装备", "econ": "经济",
                "misc": "其他", "scaling": "成长"}
AUGMENT_FIELDS = {"play_rate": "登场率", "first": "登顶率", "top4": "前四率",
                  "average": "均名", "games": "场次"}
SCHEMA = 1


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="microseconds")


def request_json(url, *, data=None, validators=None):
    response = (requests.get(url, timeout=(6, 18)) if data is None else
                requests.post(url, json=data, timeout=(6, 18)))
    response.raise_for_status()
    if validators is not None:
        token = response.headers.get("ETag") or response.headers.get("Last-Modified")
        if isinstance(token, str) and token:
            validators[url] = token
    return response.json()


def split_ids(value):
    return tuple(key.strip() for key in (value or "").split(",") if key.strip())


def text(value):
    return str(value or "").strip()


def integer(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def metric(value, minimum=0., maximum=1.):
    try:
        if isinstance(value, bool):
            return None
        value = float(value)
        return value if minimum <= value <= maximum else None
    except (TypeError, ValueError):
        return None


def counter(value):
    """The public endpoint encodes counts as nonnegative integers or strings."""
    return int(value) if re.fullmatch(r"[0-9]+", str(value)) else None


def difficulty(guide):
    if guide["pace"] == "九五" or "强化专属" in guide["name"]:
        return "较难"
    if guide["pace"] in PACED[:2] or guide["rolling"].count("解锁") >= 2:
        return "中等"
    return "入门"


def pack_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def season_number(season):
    match = re.fullmatch(r"\d{4}\.S([1-9][0-9]*)", season, flags=re.IGNORECASE)
    if not match:
        raise ValueError("腾讯云顶赛季无效")
    return int(match[1])


def guide_data_url(season):
    return GUIDE_TEMPLATE.format(season_number(season))


def _catalog(raw):
    patch, season = raw["hex"]["version"], raw["hex"]["season"]
    season_number(season)
    for key in ("hex", "chess", "equip", "race", "job"):
        table = raw[key]
        if (table.get("season"), table.get("version"), table.get("modeId")) != (season, patch, "1"):
            raise ValueError(f"腾讯云顶资料赛季、版本或模式不一致 · {key}")
    if not re.fullmatch(r"\d+\.\d+", patch):
        raise ValueError("腾讯云顶资料版本无效")

    augments = {}
    for row in raw["hex"]["data"].values():
        aid, name, tier = text(row.get("augments")), text(row.get("name")), integer(row.get("type"))
        if str(row.get("isShow")) == "1" and aid and name and tier in {1, 2, 3}:
            if aid in augments and augments[aid]["name"] != name:
                raise ValueError("腾讯强化符文 ID 重复")
            category = ("专属强化" if integer(row.get("hero_enhancement_type")) else
                        "羁绊强化" if integer(row.get("fetterId")) else "")
            augments[aid] = {"name": name, "tier": tier, "num": text(row.get("hexId")),
                            "category": category}
    units = {row["hero_EN_name"]: {"name": row["displayName"], "cost": integer(row.get("price")),
                                  "role": text(row.get("chessRole")), "num": text(row.get("chessId"))}
             for row in raw["chess"]["data"] if row.get("hero_EN_name") and row.get("displayName")}
    equipment = {row["englishName"]: {"name": row["name"], "formula": split_ids(row.get("formula"))}
                 for row in raw["equip"]["data"] if row.get("englishName") and row.get("name")}
    traits = {row["characterid"]: row["name"]
              for key in ("race", "job") for row in raw[key]["data"] if row.get("characterid") and row.get("name")}
    return patch, augments, units, equipment, traits


def _guide(row, units, equipment, augments):
    detail = json.loads(row["detail"], strict=False)
    roster = [unit for unit in detail["hero_location"] if unit.get("hero_id") in units]
    carry = next((unit for unit in roster if unit.get("is_carry_hero")), None)
    if carry is None:
        raise ValueError(f"攻略 {row['id']} 缺主 C")

    def items(unit):
        return [key for key in split_ids(unit.get("equipment_id")) if key in equipment]

    tanks = [unit for unit in roster if unit is not carry and
             ("坦克" in units[unit["hero_id"]]["role"] or units[unit["hero_id"]]["role"] == "HybridTank")]
    if not tanks:
        raise ValueError(f"攻略 {row['id']} 缺前排")
    tank = max(tanks, key=lambda unit: len(items(unit)))
    c_items, t_items = items(carry), items(tank)
    c_id, t_id = carry["hero_id"], tank["hero_id"]
    carry_replacements = detail.get("carry_hero_equip_replace") or carry.get("equipment_replace") or {}
    alternatives = [key for key in split_ids(carry_replacements.get("backup"))
                    if key in equipment and key not in c_items]
    derived_alternatives = not alternatives
    if derived_alternatives:
        if "魔法" in units[c_id]["role"]:
            candidates = ("JeweledGauntlet", "GiantSlayer", "RabadonsDeathcap", "SpearOfShojin",
                          "VoidStaff", "HandOfJustice")
        else:
            candidates = ("GiantSlayer", "StrikersFlail", "Deathblade", "InfinityEdge", "HandOfJustice")
        alternatives = [f"DA_{key}" for key in candidates
                        if f"DA_{key}" in equipment and f"DA_{key}" not in c_items][:2]
    parts = [key for key in split_ids(detail.get("equipment_order")) if key in equipment]
    if not parts:
        parts = list(dict.fromkeys(key for item in c_items+t_items for key in equipment[item]["formula"]))
    augment_recommendations = detail.get("hexbuff") or {}
    conditions = detail.get("playable_conditions") or {}
    primary = [aid for aid in split_ids(augment_recommendations.get("recomm")) if aid in augments]
    primary.extend(aid for aid in conditions.get("buffids", []) if aid in augments and aid not in primary)
    backup = [aid for aid in split_ids(augment_recommendations.get("replace"))
              if aid in augments and aid not in primary]
    name, rolling = text(detail["line_name"]), text(detail["d_time"])
    level = integer(detail.get("needLevel"))
    cost = units[c_id]["cost"]
    if cost <= 2:
        pace = PACED[0]
    elif cost == 3:
        pace = PACED[1]
    elif "95】" in name or cost >= 5 and re.search(r"(?:上|升|到|直冲)[九9]", rolling[:65]):
        pace = PACED[3]
    else:
        pace = PACED[2]
    double_high = pace == PACED[3] or (level >= 9 and cost >= 4)
    return {
        "id": str(row["id"]), "name": name, "grade": row["quality"],
        "author": row["lineupauthor_data"]["name"], "release": row["rel_time"],
        "edition": row["create_edition"], "simulator_edition": row["simulator_edition"],
        "revision": text(row.get("edition")),
        "pace": pace, "double_high": double_high, "level": level,
        "carry": c_id, "tank": t_id, "carry_items": c_items, "tank_items": t_items,
        "alternatives": alternatives, "derived_alternatives": derived_alternatives, "parts": parts,
        "roster": [unit["hero_id"] for unit in roster],
        "traits": [[str(item["id"]), str(item["name"]), int(item["num"])] for item in detail["contact"]],
        "recommended": primary, "backup": backup,
        "early": text(detail.get("early_info")), "rolling": rolling,
        "equipment_notes": text(detail.get("equipment_info")), "augment_notes": text(detail.get("hex_info")),
        "position_notes": text(detail.get("location_info")), "unlock_notes": text(detail.get("hero_task_info")),
        "boards": [
            {"level": integer(detail.get(key)), "round": text(detail.get(round_key)),
             "units": [unit["hero_id"] for unit in detail.get(board_key, []) if unit.get("hero_id") in units]}
            for key, round_key, board_key in (("needLevel_early", "early_round", "y21_early_heros"),
                                               ("needLevel_middle", "metaphase_round", "y21_metaphase_heros"))
        ],
    }


class TencentStatsError(ValueError):
    def __init__(self, alias, payload):
        self.code = payload.get("result")
        reason = "访问受限" if str(self.code) == "101" else "数据不可用"
        super().__init__(f"腾讯 {alias} {reason}（{self.code}）")


def _tencent(alias, params, *, validate=None):
    payload = request_json(STATS_URL, data={"req_alias": alias, "version_id": "v1", "req_params": params})
    if str(payload.get("result")) != "0":
        raise TencentStatsError(alias, payload)
    if validate:
        validate(payload)
    return payload["data"]


def _stats_window(season=SEASON):
    patches = _tencent("tft_recent_versions", {"env": "0"})["list"]
    number = season_number(season)
    current = next((row for row in patches if re.fullmatch(rf"{number}\.\d+\.\d+", row["version_id"])), None)
    if current is None:
        raise ValueError(f"腾讯当前无可核验的 S{number} 统计补丁")
    start = datetime.strptime(current["start_time"], "%Y%m%d%H")
    end = datetime.strptime(current["end_time"], "%Y%m%d%H")
    if start > end:
        raise ValueError("腾讯样本窗口无效")
    # Tencent's public front end uses yesterday, or two days back before
    # 02:00, if that date is in this patch window. Otherwise use its start.
    china = datetime.now(timezone(timedelta(hours=8)))
    candidate = china.date() - timedelta(days=2 if china.hour < 2 else 1)
    day = candidate if start.date() <= candidate <= end.date() else start.date()
    return current["version_id"], day.isoformat(), day.isoformat()


def _rank_params(window, queue):
    version, start, end = window
    return {"version": version, "stime": start, "etime": end, "tier": "", "level": "",
            "emblemCount": "", "artifactCount": "", "radiantCount": "", "threeStarCount": "",
            "filterOptions": "", "queueId": json.dumps([queue]), "minSampleSize": "1", "limit": "500"}


def _lineup_stats(window, queue, units, traits):
    rows = _tencent("tft_lineup_rank", _rank_params(window, queue))
    result = []
    for row in rows:
        lineup = row["lineup"]
        uid = lineup["main_c_chess_id"]
        if uid not in units or row["tier"] not in GRADES:
            continue
        count = integer(row.get("comp_s"))
        top1, top4 = integer(row.get("top1_cnt"), -1), integer(row.get("top4_cnt"), -1)
        # The publisher's raw counters can exceed its comp_s. Keep the
        # published average and usage, and omit any inconsistent placement rate.
        finish = (top1/count, top4/count) if 0 <= top1 <= top4 <= count and count > 0 else (None, None)
        result.append({"id": row["id"], "carry": uid, "tier": row["tier"],
                       "traits": [[traits[t["trait_id"]], integer(t["chess_num"])]
                                  for t in row["main_traits"] if t["trait_id"] in traits],
                       "roster": lineup["chess_ids"], "pace": text(row.get("lineup_tag")),
                       "games": count, "play_rate": metric(row.get("comp_rate")),
                       "average": metric(row.get("avg_rank"), 1, 8),
                       "first": finish[0], "top4": finish[1]})
    return result


def _augment_stats(window, queue, augments, season=SEASON):
    version, start, end = window
    number = season_number(season)

    def validate(row):
        # The API returns a bare list in data. Honor metadata when supplied.
        for key, expected in (("version", version), ("patch", version), ("queue_id", queue),
                              ("stime", start), ("etime", end)):
            if row.get(key) not in (None, "") and str(row[key]) != expected:
                raise ValueError(f"腾讯符文样本 {key} 与请求窗口或队列不一致")
        if row.get("version_id") not in (None, "", "v1", version):
            raise ValueError("腾讯符文样本补丁与请求不一致")
        if row.get("season") not in (None, "", season, f"S{number}", f"s{number}",
                                     f"TFTSet{number}", str(number), number):
            raise ValueError("腾讯符文样本赛季与当前词表不一致")

    source = _tencent("tft_augment_rank", _rank_params(window, queue), validate=validate)
    if source in (None, []):
        return None, "公开接口返回空表"
    if not isinstance(source, list):
        raise ValueError("腾讯符文样本格式无效")
    numeric_ids = defaultdict(set)
    for aid, augment in augments.items():
        if augment["num"]:
            numeric_ids[augment["num"]].add(aid)
    rows = {}
    duplicates = set()
    for row in source:
        validate(row)
        key = text(row.get("augment_id"))
        num = text(row.get("hexId"))
        matches = {key} if key in augments else numeric_ids.get(key or num, set())
        if len(matches) != 1:
            continue
        aid = next(iter(matches))
        if num and augments[aid]["num"] != num:
            continue
        if aid in rows:
            duplicates.add(aid)
            continue
        games = counter(row.get("aug_s"))
        first, top4 = counter(row.get("top1_cnt")), counter(row.get("top4_cnt"))
        stats = {"games": games, "play_rate": metric(row.get("aug_rate")),
                 "average": metric(row.get("avg_rank"), 1, 8)}
        if not games:
            stats["average"] = None
        if games == 0 and stats["play_rate"] != 0:
            stats["play_rate"] = None
        if games and first is not None and first <= games:
            stats["first"] = first/games
        if games and top4 is not None and top4 <= games:
            stats["top4"] = top4/games
        if stats.get("first", 0) > stats.get("top4", 1):
            stats.pop("first")
            stats.pop("top4")
        rows[aid] = {field: value for field, value in stats.items() if value is not None}
    for aid in duplicates:
        del rows[aid]
    rows = {aid: row for aid, row in rows.items() if row}
    if not rows:
        return None, "公开表中无可校验的当前赛季符文行"
    return {"source": "腾讯符文战绩", "url": STATS_URL, "version": version,
            "start": start, "end": end, "queue": queue, "rows": rows,
            "scope": "选用／登场率取 aug_rate；接口无候选曝光数，选择率留空",
            "missing": {field: sum(field not in row for row in rows.values()) for field in AUGMENT_FIELDS},
            "duplicates": len(duplicates)}, ""


def _metatft_tiers(augments, season=SEASON):
    url = META_STATS+"augments_tiers"
    payload = request_json(url)
    tft_set = f"TFTSet{season_number(season)}"
    if (payload.get("tft_set"), payload.get("tier_list_set"), payload.get("queue_id")) != (tft_set, tft_set, 1100):
        raise ValueError("MetaTFT 作者评级赛季或队列不一致")
    content = payload["content"]
    tags = content["content"].get("tags") or {}
    rows = {row["id"]: {"grade": level["label"],
                        "tags": [tag.strip() for tag in text(tags.get(row["id"])).split(",") if tag.strip()]}
            for level in content["content"]["tierList"] if level["label"] in GRADES
            for row in level["content"] if row["type"] == "augment" and row["id"] in augments}
    if len(rows) < 100:
        raise ValueError("MetaTFT 作者评级覆盖异常")
    return {"source": content["author"]["gameName"], "url": url, "updated": content["updated_at"],
            "queue": "1100", "rows": rows}


def _date_from_ms(timestamp):
    return datetime.fromtimestamp(timestamp / 1000, tz=timezone.utc).isoformat(timespec="seconds")


def _metatft_lineups(guides, queue, season=SEASON):
    options_url = META_COMPS+f"comp_options?queue={queue}"
    builds_url = META_COMPS+f"comp_builds?queue={queue}"
    options = request_json(options_url)
    builds = request_json(builds_url) if queue == "1160" else None
    tft_set = f"TFTSet{season_number(season)}"
    for payload in (options, builds) if builds is not None else (options,):
        if (payload.get("tft_set"), payload.get("queue_id")) != (tft_set, int(queue)):
            raise ValueError("MetaTFT 阵容赛季或队列不一致")
    if builds is not None and options["cluster_id"] != builds["cluster_id"]:
        raise ValueError("MetaTFT 阵容分组版本不一致")
    cutoff = min(options["updated"], builds["updated"]) if builds is not None else options["updated"]
    groups = options["results"]
    by_roster = defaultdict(list)

    def roster_key(units_list):
        return tuple(sorted(Counter(units_list).items()))

    for cluster, options_by_level in groups["options"].items():
        if not cluster.isdecimal():
            continue
        for level, variants in options_by_level.items():
            for variant in variants:
                count = integer(variant.get("count"))
                avg = metric(variant.get("avg"), 1, 8)
                if not count or avg is None or not variant.get("units_list"):
                    continue
                roster = variant["units_list"].split("&")
                by_roster[roster_key(roster)].append((count, avg, integer(level), cluster))

    matches = {}
    lineup_rows = []
    for guide in guides:
        exact = by_roster.get(roster_key(guide["roster"]), [])
        if not exact:
            continue
        count, avg, level, cluster = max(exact)
        cluster_builds = builds["results"].get(cluster, {}).get("builds", []) if builds else []
        carry_builds = [row for row in cluster_builds
                        if row.get("unit") == guide["carry"] and row.get("num_items") == 3]
        top_build = max(carry_builds, key=lambda row: integer(row["count"]), default=None)
        sample = {"games": count, "average": avg, "level": level, "cluster": cluster}
        if top_build and isinstance(top_build.get("buildName"), list):
            sample["items"] = top_build["buildName"]
            sample["item_games"] = integer(top_build["count"])
        matches[guide["id"]] = sample
        lineup_rows.append({"id": guide["id"], "carry": guide["carry"], "tier": "—",
                            "traits": [[name, n] for _, name, n in guide["traits"]][:3],
                            "roster": guide["roster"], "pace": guide["pace"], "games": count,
                            "average": avg, "play_rate": None, "first": None, "top4": None})
    if not matches:
        raise ValueError("MetaTFT 阵容与攻略无完整棋子集合匹配")
    lineup_rows.sort(key=lambda row: (-row["games"], row["average"]))
    return {"source": "MetaTFT 双人" if queue == "1160" else "MetaTFT 标准", "url": options_url,
            **({"builds_url": builds_url} if builds is not None else {}),
            "version": f"{tft_set} / cluster {options['cluster_id']}", "updated": _date_from_ms(cutoff),
            "queue": queue, "scope": "个人 1–8 名；发布方未公开采样起始日",
            "rows": lineup_rows, "matches": matches}


@dataclass(frozen=True)
class Badge:
    name: str
    grade: str = ""
    rank: int | None = None
    preferred: bool = False
    selection: float | None = None
    play_rate: float | None = None
    first: float | None = None
    top4: float | None = None
    average: float | None = None
    games: int | None = None
    footer: str = ""
    rating_source: str = ""
    category: str = ""
    tied: bool = False


class TFTSnapshot:
    def __init__(self, payload):
        self.meta = meta = payload["meta"]
        if payload["schema"] != SCHEMA or not patch_key(meta["patch"]):
            raise ValueError("云顶缓存格式或赛季无效")
        season_number(meta["season"])
        self.augments = payload["augments"]
        self.units = payload["units"]
        self.equipment = payload["equipment"]
        self.traits = payload["traits"]
        self.guides = {guide["id"]: guide for guide in payload["guides"]}
        self.stats = payload["stats"]
        if (len(self.augments) < 100 or len(self.units) < 40 or len(self.guides) < 5
                or len(self.guides) != len(payload["guides"]) or not self.equipment):
            raise ValueError("云顶资料不完整")
        self.lookup = defaultdict(list)
        for aid, augment in self.augments.items():
            if not augment["name"] or augment["tier"] not in {1, 2, 3}:
                raise ValueError("云顶强化符文无效")
            self.lookup[augment["name"]].append(aid)
        for guide in self.guides.values():
            if (guide["grade"] not in GRADES or guide["carry"] not in guide["roster"]
                    or guide["tank"] not in guide["roster"] or len(guide["carry_items"]) != 3
                    or not guide["tank_items"] or not guide["traits"]
                    or not set(guide["roster"]) <= self.units.keys()):
                raise ValueError(f"云顶阵容攻略无效 · {guide['id']}")
        for mode, sample in self.stats.get("augments", {}).items():
            if mode not in AUGMENT_QUEUES or not sample["rows"] or not all(k in sample for k in (
                    "source", "url", "start", "end", "version", "scope", "rows")):
                raise ValueError("云顶强化符文统计口径缺失")
            for aid, row in sample["rows"].items():
                if (aid not in self.augments or ("games" in row and counter(row["games"]) is None)
                        or any(key in row and metric(row[key]) is None for key in
                               ("selection", "play_rate", "first", "top4"))
                        or ("average" in row and metric(row["average"], 1, 8) is None)
                        or row.get("first", 0) > row.get("top4", 1)
                        or (any(key in row for key in ("first", "top4", "average")) and not row.get("games"))
                        or (row.get("grade") and row["grade"] not in GRADES)):
                    raise ValueError(f"云顶强化符文统计异常 · {aid}")

    def unit(self, key):
        unit = self.units[key]
        return f"{unit['name']} {unit['cost']}费" if unit["cost"] else unit["name"]

    def items(self, ids):
        return " / ".join(self.equipment[key]["name"] for key in ids if key in self.equipment) or "暂无记录"

    def sample(self, kind, profile):
        modes = self.stats.get(kind, {})
        if profile == TFT_DOUBLE and modes.get("double"):
            return modes["double"], ""
        sample = modes.get("standard")
        if profile == TFT_DOUBLE:
            return sample, "标准回退"
        if profile == TFT_UNKNOWN:
            return sample, "队列待定 · 标准参考"
        return sample, ""

    def badges(self, names, profile, pinned=None):
        modes = self.stats.get("augments", {})
        tiers = self.stats.get("tiers", {})
        mode = "double" if profile == TFT_DOUBLE else "standard"
        status = self.meta.get("augment_status", {}).get(mode, {})
        preferred = set(self.guides.get(pinned, {}).get("recommended", []))
        ids = [self.lookup[name][0] if len(self.lookup.get(name, ())) == 1 else None for name in names]
        cards = []
        for name, aid in zip(names, ids):
            if aid is None:
                cards.append(Badge(name, footer="同名异 ID · 无法确认战绩与评级"))
                continue
            sample, tier_sample = modes.get(mode, {}), tiers.get(mode, {})
            row = sample.get("rows", {}).get(aid)
            rating = tier_sample.get("rows", {}).get(aid)
            stat_fallback = row is None and mode == "double"
            tier_fallback = rating is None and mode == "double"
            if stat_fallback:
                sample = modes.get("standard", {})
                row = sample.get("rows", {}).get(aid)
            if tier_fallback:
                tier_sample = tiers.get("standard", {})
                rating = tier_sample.get("rows", {}).get(aid)
            rating_source = ("标准评级回退" if tier_fallback else "队列待定 · 标准评级"
                             if profile == TFT_UNKNOWN else "作者评级")
            if row is not None:
                label = ("标准战绩回退" if stat_fallback else "双人战绩" if mode == "double" else "标准战绩")
                cached = self.meta.get("augment_status", {}).get("standard" if stat_fallback else mode, {}).get("cached")
                footer = f"{label} · {sample['end'][5:]}" + (" · 缓存" if cached else "")
            elif status.get("reason"):
                reason = status["reason"].replace("腾讯 tft_augment_rank ", "")
                footer = "无战绩 · " + reason
            else:
                footer = "该符文暂无战绩"
            if row is None and rating and tier_fallback:
                footer += " · 标准回退"
            row, rating = row or {}, rating or {}
            tags = [AUGMENT_TAGS[tag] for tag in rating.get("tags", []) if tag in AUGMENT_TAGS]
            category = "/".join(tags) or self.augments[aid].get("category") or AUGMENT_TIERS[self.augments[aid]["tier"]]
            cards.append(Badge(name, rating.get("grade", ""), preferred=aid in preferred,
                               **{key: row.get(key) for key in ("selection", *AUGMENT_FIELDS)},
                               footer=footer, rating_source=rating_source if rating else "", category=category))
        offered = Counter(card.grade for card in cards if card.grade)
        ranks = {grade: i for i, grade in enumerate((g for g in GRADES if g in offered), 1)}
        return [replace(card, rank=ranks.get(card.grade), tied=offered[card.grade] > 1) for card in cards]

    def lineup_matches(self, profile):
        mode = "double" if profile == TFT_DOUBLE else "standard"
        sample = (self.stats.get("lineups", {}) if mode == "double" else
                  self.stats.get("guide_samples", {})).get(mode, {})
        matches = sample.get("matches", {})
        rosters = {row["id"]: Counter(row["roster"]) for row in sample.get("rows", []) if row["id"] in matches}
        return sample, {gid: match for gid, match in matches.items()
                        if gid in self.guides and rosters.get(gid) == Counter(self.guides[gid]["roster"])}

    def filter_guides(self, query="", pace="", grade="", skill=""):
        for guide in self.guides.values():
            matches_pace = guide["double_high"] if pace == PACED[4] else not pace or guide["pace"] == pace
            if not matches_pace or grade and guide["grade"] != grade or skill and difficulty(guide) != skill:
                continue
            haystack = " ".join((guide["name"], guide["author"], guide["pace"], self.unit(guide["carry"]),
                                 "双人高上限" if guide["double_high"] else "", self.unit(guide["tank"]),
                                 *(name for _, name, _ in guide["traits"]),
                                 *(self.unit(key) for key in guide["roster"]))).casefold()
            if all(word.casefold() in haystack for word in query.split()):
                yield guide


class TFTStore:
    def __init__(self, folder=None, *, user_folder=None):
        self.locations = SnapshotLocations(folder, ROOT/"tft_cache", user_folder)
        self.folder = self.locations.bundled
        self.pointer = self.folder/"latest.json"

    @staticmethod
    def _read(folder):
        manifest = json.loads((folder/"latest.json").read_bytes())
        digest = manifest["sha256"]
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("云顶快照校验值无效")
        body = (folder/"objects"/(digest+".json")).read_bytes()
        if hashlib.sha256(body).hexdigest() != digest:
            raise ValueError("云顶快照校验失败")
        payload = json.loads(body)
        snapshot = TFTSnapshot(payload)
        snapshot.digest = digest
        return payload, snapshot

    @staticmethod
    def _rank(meta):
        return (season_number(meta["season"]), patch_key(meta["patch"]),
                datetime.fromisoformat(meta["fetched_at"]).timestamp())

    def _best(self):
        best = None
        errors = []
        for folder in self.locations.read_folders:
            try:
                payload, snapshot = self._read(folder)
                rank = self._rank(snapshot.meta)
                if best is None or rank > best[0]:
                    best = rank, payload, snapshot
            except CACHE_ERRORS as exc:
                errors.append(exc)
        if best is None:
            raise errors[0]
        return best

    def _payload(self):
        return self._best()[1]

    def cached(self):
        return self._best()[2]

    def publish(self, payload):
        snapshot = TFTSnapshot(payload)
        body = pack_json(payload)
        digest = hashlib.sha256(body).hexdigest()
        rank = self._rank(snapshot.meta)
        def commit(folder):
            try:
                current = self.cached()
            except CACHE_ERRORS:
                current = None
            if current and (self._rank(current.meta) > rank or digest == current.digest):
                return current
            dest = folder/"objects"/(digest+".json")
            atomic_write(dest, body)
            if hashlib.sha256(dest.read_bytes()).hexdigest() != digest:
                raise ValueError("云顶快照写入校验失败")
            atomic_write(folder/"latest.json", pack_json({"sha256": digest}))
            snapshot.digest = digest
            return snapshot
        return self.locations.publish(commit)

    def check(self):
        """Probe the catalog and guide validators. Refresh statistics at least daily."""
        try:
            current = self.cached()
        except CACHE_ERRORS:
            return self.refresh()
        validators = current.meta.get("validators", {})
        urls = [CATALOG_URL.format("hex"), guide_data_url(current.meta["season"])]
        age = datetime.now().astimezone().timestamp() - self._rank(current.meta)[2]
        if 0 <= age < 86400 and all(url in validators for url in urls):
            for url in urls:
                response = requests.head(url, timeout=(4, 8))
                token = response.headers.get("ETag") or response.headers.get("Last-Modified")
                if response.status_code != 200 or token != validators[url]:
                    break
            else:
                return current
        return self.refresh()

    def refresh(self):
        endpoints = {key: CATALOG_URL.format(key) for key in ("hex", "chess", "equip", "race", "job")}
        validators = {}
        # Timestamp the start so a slower concurrent request cannot replace a newer result.
        fetched = now_iso()
        raw = {"hex": request_json(endpoints["hex"], validators=validators)}
        season = raw["hex"]["season"]
        number = season_number(season)
        endpoints["guide"] = guide_data_url(season)
        remaining = [key for key in endpoints if key != "hex"]
        with ThreadPoolExecutor(max_workers=6) as pool:
            tasks = {key: pool.submit(request_json, endpoints[key], validators=validators if key == "guide" else None)
                     for key in remaining}
            raw.update({key: task.result() for key, task in tasks.items()})
        patch, augments, units, equipment, traits = _catalog(raw)
        guides = [
            _guide(row, units, equipment, augments) for row in raw["guide"]["lineup_list"]
            if text(row.get("simulator_season")).casefold() in {f"s{number}", season.casefold(), str(number)}
            and row.get("modeId") == "1"
        ]
        guides.sort(key=lambda guide: GRADES.index(guide["grade"]))
        try:
            previous = self._payload()
            previous = previous if (previous["meta"]["season"], previous["meta"]["patch"]) == (season, patch) else {}
        except (OSError, ValueError, KeyError, TypeError):
            previous = {}
        stats = dict(previous.get("stats", {}))
        issues = []
        failures = (requests.RequestException, ValueError, KeyError, TypeError, AttributeError)
        augment_status = {}
        window = None
        try:
            window = _stats_window(season)
        except failures as exc:
            window_error = f"统计补丁窗口不可用 · {exc}"
            issues.append(window_error)
        with ThreadPoolExecutor(max_workers=6) as pool:
            sources = [
                ("标准阵容样本", "guide_samples", "standard", pool.submit(_metatft_lineups, guides, "1100", season)),
                ("双人阵容样本", "lineups", "double", pool.submit(_metatft_lineups, guides, "1160", season)),
                ("MetaTFT 作者评级", "tiers", "standard", pool.submit(_metatft_tiers, augments, season)),
            ]
            if window:
                ranked = pool.submit(_lineup_stats, window, "1100", units, traits)
                pending = {mode: pool.submit(_augment_stats, window, queue, augments, season)
                           for mode, queue in AUGMENT_QUEUES.items()}
            for label, kind, mode, task in sources:
                try:
                    stats.setdefault(kind, {})[mode] = task.result()
                except failures as exc:
                    issues.append(f"{label}更新失败 · {exc}")
            if window:
                try:
                    rows = ranked.result()
                    if rows:
                        version, start, end = window
                        stats.setdefault("lineups", {})["standard"] = {
                            "source": "腾讯独立阵容统计", "url": STATS_URL, "version": version,
                            "start": start, "end": end, "queue": "1100", "rows": rows,
                        }
                    else:
                        issues.append("腾讯标准阵容统计返回空表")
                except failures as exc:
                    issues.append(f"腾讯标准阵容统计更新失败 · {exc}")

            samples = stats.setdefault("augments", {})
            for mode, queue in AUGMENT_QUEUES.items():
                cached = samples.get(mode)
                if cached and (cached.get("queue") != queue or window and cached["version"] != window[0]
                               or not cached["rows"].keys() <= augments.keys()):
                    samples.pop(mode)
                    cached = None
                reason = ""
                if not window:
                    reason = window_error
                else:
                    try:
                        sample, reason = pending[mode].result()
                        cached = None
                        if sample is None:
                            samples.pop(mode, None)
                        else:
                            samples[mode] = sample
                    except TencentStatsError as exc:
                        reason = str(exc)
                        if str(exc.code) == "101":
                            samples.pop(mode, None)
                            cached = None
                    except failures as exc:
                        reason = f"请求或校验失败 · {exc}"
                if reason:
                    issues.append(f"腾讯符文 · 队列 {queue} · {reason}" + (" · 保留已验证缓存" if cached else ""))
                augment_status[mode] = {"queue": queue, "reason": reason, "cached": bool(cached),
                                        **(dict(zip(("version", "start", "end"), window)) if window else {})}
        return self.publish({
            "schema": SCHEMA, "meta": {"season": season, "patch": patch, "fetched_at": fetched,
            "validators": validators,
            "catalog_at": raw["hex"]["time"], "sources": endpoints, "issues": issues,
            "augment_status": augment_status},
            "augments": augments, "units": units, "equipment": equipment, "traits": traits,
            "guides": guides, "stats": stats,
        })


if __name__ == "__main__":
    snapshot = TFTStore().refresh()
    print(snapshot.meta, len(snapshot.augments), len(snapshot.guides),
          {key: len(row["rows"]) for key, row in snapshot.stats.get("lineups", {}).items()})

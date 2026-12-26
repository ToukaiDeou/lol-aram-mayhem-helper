"""Rank end-of-game augment observations while keeping inference explicit."""
from collections import Counter
from dataclasses import dataclass
from math import sqrt
import re

from playstyles import AUTO_STYLE, playstyles

RARITIES = {"silver": "白银", "gold": "黄金", "prismatic": "棱彩"}
REFERENCE_PREFIX = "全段参考 · "
STYLES = {
    "AP 爆发": ({"SpellDamage", "MagicPenetration"}, "珠光护手 巫师式思考 大法师 沃格勒特的巫师帽 升级：风暴狂涌 尤里卡"),
    "攻速特效": ({"AttackSpeed", "OnHit"}, "灵巧 踢踏舞 台风 双刀流 神射法师 点亮他们！ 三重射击"),
    "暴击": ({"CriticalStrike"}, "关键暴击 暴击律动 会心治疗 灵魂虹吸 升级：无尽之刃 珠光护手"),
    "穿甲": ({"ArmorPenetration"}, "穿针引线 升级：收集者"),
    "生命抗性": ({"Health", "Armor", "SpellBlock", "MagicResist"}, "泰坦的坚决 歌利亚巨人 钢化你心 坦克引擎 重量级打击手 狂徒豪气 装甲冲击"),
    "护盾治疗": ({"HealShield"}, "急救用具 强力护盾 风语者的祝福 炽烈黎明 加固护盾 全心为你"),
    "技能急速": ({"AbilityHaste", "CooldownReduction"}, "循环往复 无限循环往复 急速之追求 终极循环往复"),
}
SUPPORT = {"炽热香炉", "救赎", "流水法杖", "米凯尔的祝福", "月石再生器", "黎明核心", "回响之赫利亚"}
STYLE_ITEMS = {
    "AP 爆发": ("4646", "3089"), "攻速特效": ("3124", "3091"),
    "暴击": ("3031", "3036"), "穿甲": ("3142", "6694"),
    "生命抗性": ("3084", "3083"), "护盾治疗": ("6617", "3504"),
    "技能急速": ("3161", "4628"),
}


def style_votes(items, metadata):
    votes = Counter()
    for key in dict.fromkeys(map(str, items)):
        obj = metadata.get(key, {})
        tags = set(obj.get("types", []))
        if obj.get("name") in SUPPORT:
            tags.add("HealShield")
        for style, (wanted, _) in STYLES.items():
            if wanted & tags:
                votes[style] += 2 if style in ("护盾治疗", "穿甲", "暴击") or "OnHit" in wanted & tags else 1
    return votes


def build_style(items, metadata):
    votes = style_votes(items, metadata)
    return votes.most_common(1)[0][0] if votes else "通用"


@dataclass
class Row:
    id: str
    name: str
    rarity: str
    games: int
    rate: float | None
    delta: float | None
    pick: float | None
    low: bool
    synergy: float
    score: float
    grade: str
    reason: str
    source_band: str | None = None


def recommend(data, hero, band="all", items=(), playstyle=AUTO_STYLE):
    heroes, table = data.band_tables(band)
    h = heroes.get(hero, {})
    overall = data.heroes.get(hero, {})
    local_entries = table.get(hero, {}) if h.get("games") else {}
    all_entries = data.tables["hero_augments.json"].get(hero, {}) if overall.get("games") else {}
    empirical = data.tables["hero_augment_items.json"].get(hero, {})
    selected = set(map(str, items))
    style = next((t for t in playstyles(data, hero) if t.name == playstyle), None) if playstyle != AUTO_STYLE else None
    if style:
        selected.update(style.core)
    votes = style_votes(selected, data.items)
    excluded = data.tables["meta.json"].get("excluded_augments", {})
    rows = []
    for aid in local_entries.keys() | all_entries.keys():
        aug = data.augments.get(aid)
        if not aug or aid in excluded:
            continue
        entry = local_entries.get(aid, {})
        reference = not entry.get("games") and band != "all"
        population = h
        if reference:
            entry = all_entries.get(aid, {})
            population = overall
        if not entry.get("games"):
            continue
        base = population["wins"]/population["games"]
        n = entry["games"]
        rate = entry["wins"]/n
        pick = n/population["games"]
        low = entry.get("low_sample", False) or n < 100
        smooth = (entry["wins"] + 200*base)/(n+200)
        reasons = []
        weighted, total = 0, 0
        for item in empirical.get(aid, {}).get("items", []):
            control = item.get("control", {})
            if str(item["item"]) not in selected or not item.get("games") or not control.get("games"):
                continue
            item_rate = item["wins"]/item["games"]
            lift = item_rate - control["wins"]/control["games"]
            weight = min(item["games"], control["games"])
            weighted += 100*lift*weight/(weight+300)*weight
            total += weight
            reason = f"全段实测「{item['name']}」{item_rate:.1%}（{item['games']:,} 场），较对照 {100*lift:+.1f}"
            if overall.get("games"):
                vs_base = 100*(item_rate-overall["wins"]/overall["games"])
                reason += f"、较英雄 {vs_base:+.1f}"
            reasons.append(reason + " 个百分点")
        if total:
            synergy = weighted/total
        else:
            matched = [s for s in votes if aug["name"] in STYLES[s][1].split()]
            synergy = min(3.5, sum(1.5*votes[s] for s in matched))
            if matched:
                reasons.append("属性推断 · " + "、".join(sorted(matched)) + "契合；缺少组合实测")
            else:
                reasons.append("按该英雄符文战绩排序" if not selected else "所选装备缺少组合证据，按英雄战绩排序")
        score = 100*(smooth-base) + synergy + min(1, sqrt(pick)) - (1.5 if low else 0)
        if style:
            # Cap outliers (e.g. conditional melee transformations on marksmen)
            # only in explicit builds. Affinity points never alter reported win rates.
            fit = style.affinity(aug["name"])
            score = max(-5, min(5, score)) + fit
            basis = style.basis(aug["name"]) if fit else "通用战绩"
            reasons.insert(0, f"{style.name} · {basis}" + (f" +{fit}" if fit else ""))
        grade = next((label for threshold, label in ((6,"S+"), (3,"S"), (0,"A"), (-3,"B")) if score >= threshold), "C")
        reason = (REFERENCE_PREFIX if reference else "") + "；".join(reasons)
        rows.append(Row(aid, aug["name"], aug["rarity"], n, rate, rate-base, pick,
                        low, synergy, score, grade, reason, "all" if reference else band))
    return sorted(rows, key=lambda r: (-r.score, -r.games, r.id))


def compare(query, rows, catalog):
    """Exact name/ID first. Ask for a longer keyword when matches are ambiguous."""
    terms = [t for t in re.split(r"[\s,，、]+", query.strip()) if t]
    messages, chosen = [], []
    indexed = {r.id: r for r in rows}
    if len(terms) > 3:
        messages.append("只比较前三个词")
    for term in terms[:3]:
        matches = [aid for aid, a in catalog.items() if term in a["name"] or term == aid]
        exact = next((aid for aid in matches if term == catalog[aid]["name"] or term == aid), None)
        if exact is None and len(matches) != 1:
            names = " / ".join(catalog[aid]["name"] for aid in matches[:4])
            messages.append(f"{term}：{names or '无匹配'}")
            continue
        aid = exact or matches[0]
        a = catalog[aid]
        row = indexed.get(aid) or Row(aid, a["name"], a["rarity"], 0, None, None, None,
                                         True, 0, float("-inf"), "—", "该英雄在此分段无可用样本")
        if row not in chosen:
            chosen.append(row)
    return sorted(chosen, key=lambda r: r.score, reverse=True), messages


def rank_cards(ids, rows, catalog, *, hero_known=True):
    """Keep the screen slots, rank only candidates supported by observations."""
    indexed = {row.id: row for row in rows}
    ranks = {row.id: i for i, row in enumerate((r for r in rows if r.id in ids and r.id in catalog), 1)}
    missing_reason = "该英雄在此分段无可用样本" if hero_known else "未识别到当前英雄（可在面板手动选择）"
    cards = []
    for aid in ids:
        if aid not in catalog:
            cards.append((None, None))
            continue
        aug = catalog[aid]
        fallback = Row(aid, aug["name"], aug["rarity"], 0, None, None, None,
                       True, 0, float("-inf"), "—", missing_reason)
        cards.append((ranks.get(aid), indexed.get(aid, fallback)))
    return cards


def short_reason(row):
    reason = row.reason.removeprefix(REFERENCE_PREFIX)
    prefix = REFERENCE_PREFIX if reason != row.reason else ""
    if "流 · " in reason:
        return prefix + reason.split("；")[0]
    empirical = re.search(r"「([^」]+)」.*?较对照 ([+-][\d.]+)", reason)
    if empirical:
        return prefix + f"「{empirical[1]}」较对照 {empirical[2]} 个百分点"
    if reason.startswith("属性推断"):
        return prefix + reason.split("；")[0]
    return row.reason

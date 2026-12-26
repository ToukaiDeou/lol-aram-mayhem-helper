"""Curated archetypes ranked against the champion's observed equipment distribution."""
from dataclasses import dataclass, replace
from math import sqrt

AUTO_STYLE = "自动跟随"


@dataclass(frozen=True)
class Style:
    name: str
    tags: tuple = ()
    core: tuple = ()
    start: tuple = ()
    primary: tuple = ()
    secondary: tuple = ()

    def basis(self, name):
        if name.startswith("终极"):
            return "终极技能"
        if name in {"珠光护手", "珠光手镯"}:
            return "技能暴击"
        if name in {"穿针引线", "升级：收集者"}:
            return "穿甲"
        if name in {"灵巧", "踢踏舞"}:
            return "攻速"
        if name in {"关键暴击", "升级：无尽之刃", "暴击律动"}:
            return "暴击"
        if name in {"双刀流", "台风", "点亮他们！", "三重射击"}:
            return "普攻特效"
        return " / ".join(self.tags)

    def affinity(self, name):
        if name in self.primary:
            return 9
        if any(word in name for word in self.secondary):
            return 5
        return 0


def template(name, tags, core, start, primary, secondary):
    return Style(name, *(tuple(value.split()) for value in (tags, core, start, primary, secondary)))


ULT = template("大招穿甲流", "终极技能 穿甲 技能暴击", "6696 6676 6694 3142 126697 3814 6698 6699",
               "3177 3158", "珠光护手 终极循环往复 终极刷新 穿针引线 升级：收集者", "终极唤醒 远射天资 老练狙神")
CRIT = template("暴击普攻流", "暴击 攻速 普攻", "3032 3031 3036 3046 3094 6675 3095 3085 3508",
                "3184 3006", "灵巧 踢踏舞 台风 双刀流 关键暴击 升级：无尽之刃", "暴击律动 瞄准镜 灵魂虹吸 三重射击")
HIT = template("攻速特效流", "攻速 攻击特效", "3124 3153 3302 3091 6672 3115 3085",
               "3184 3006", "踢踏舞 双刀流 点亮他们！ 台风 灵巧 三重射击", "神射法师 瞄准镜 多重射击")
AP = template("AP 爆发流", "法强 法穿", "6655 4645 3089 4646 3135 3152 3100 3137",
              "3112 3020", "珠光护手 巫师式思考 大法师 沃格勒特的巫师帽 升级：风暴狂涌", "尤里卡 穿针引线 超凡邪恶")
BURN = template("持续灼烧流", "持续伤害 灼烧", "6653 2503 3116 4633 8010 3118",
                "3112 3020", "炼狱导管 火上浇油 魔法飞弹 侵蚀", "循环往复 炼狱龙魂 易损")
TANK = template("重装坦克流", "生命 双抗", "3084 2502 3083 6665 6664 3068 3075 3119 3065 2504",
                "2051 3111 3047", "歌利亚巨人 钢化你心 坦克引擎 重量级打击手 狂徒豪气", "泰坦 装甲冲击 由心及物")
GUARD = template("控制保护流", "控制 团队减伤", "3190 3109 3050 3110 2524 8020 3068 6662",
                 "2051 3047", "巨像的勇气 残忍 大地苏醒 星界躯体", "护盾 防护 坚定")
SUP = template("护盾治疗流", "治疗 护盾", "6617 3504 6616 6620 2526 6621 3107 3222",
               "3112 3158", "急救用具 强力护盾 风语者的祝福 炽烈黎明 加固护盾 全心为你", "拯救 牙仙子 自然即是治愈")
FIGHT = template("重装战士流", "近战 续航", "3078 6610 3053 6333 3748 3071 6631 2501 2517 3074",
                 "3177 3047 3111", "升级：焚天 升级：死亡之舞 泰坦的坚决 重量级打击手 渴血", "九头蛇 罪恶快感 活力焕发")
HASTE = template("技能急速流", "技能急速 高频施法", "3118 4628 3161 3003 3004 6692 4629 4005 6655 3508",
                 "3112 3158", "急速之追求 无限循环往复 循环往复 尤里卡 终极循环往复", "面包 施放 终极刷新")
PEN = replace(ULT, name="技能穿甲流", tags=("穿甲", "技能暴击"),
              primary=("穿针引线", "珠光护手", "升级：收集者", "远射天资"),
              secondary=("老练狙神", "循环往复", "暴击律动"))
TEMPLATES = (AP, CRIT, HIT, PEN, TANK, GUARD, SUP, FIGHT, BURN, HASTE)
FEATURED = {"51": (ULT, CRIT), "22": (HASTE, CRIT, HIT), "145": (AP, HIT),
            "202": (CRIT, ULT), "21": (ULT, CRIT), "110": (HIT, PEN, AP),
            "12": (TANK, GUARD, AP), "516": (TANK, GUARD), "55": (AP, HIT, FIGHT),
            "147": (SUP, AP, BURN), "99": (AP, HASTE, SUP), "117": (SUP, HIT, AP),
            "11": (HIT, CRIT), "23": (CRIT, FIGHT), "246": (PEN, FIGHT),
            "56": (ULT, FIGHT), "555": (ULT, HASTE), "126": (PEN, HASTE)}
EXCLUSIVE = ({"3036", "3033", "3302", "6694"}, {"3135", "3137", "8010"},
             {"3003", "3004", "3119"}, {"3053", "3156", "6673"})


def compatible(key, chosen):
    return key not in chosen and not any(key in group and group.intersection(chosen) for group in EXCLUSIVE)


def popularity(data, hero):
    stats = data.tables["hero_item_recommendations.json"].get(hero, {})
    return sorted((i for i in stats if i in data.items and stats[i].get("games")
                   and data.items[i].get("category") == "complete_equipment"),
                  key=lambda i: sqrt(stats[i]["games"]) * (.5 + stats[i].get("win_rate", .5)), reverse=True)


def playstyles(data, hero):
    hero = str(hero)
    auto = Style(AUTO_STYLE)
    if hero not in data.heroes:
        return [auto]
    builds = sorted(data.tables["core_builds.json"].get(hero, []),
                    key=lambda b: b.get("win", 0), reverse=True)
    popular = popularity(data, hero)
    evidence = {i: 1 / (1 + n * .16) for n, i in enumerate(popular[:20])}
    for build in builds:
        for i in build["items"]:
            evidence[i] = evidence.get(i, 0) + .4
    scores = {t: sum(evidence.get(i, 0) for i in t.core) for t in TEMPLATES}
    order = sorted(TEMPLATES, key=scores.get, reverse=True)
    options = list(FEATURED.get(hero, ()))
    if not options:
        for t in order:
            if len(options) >= 2 and scores[t] < scores[order[0]] * .44:
                break
            options.append(t)
            if len(options) == 4:
                break
    result = [auto]
    for t in options:
        # Preserve the highest-win observed order when at least two pieces fit.
        best = next((b["items"] for b in builds if len(set(b["items"]) & set(t.core)) >= 2), [])
        if hero == "51" and t == ULT:
            best = ["6676", "6696", "6694"]
        core = []
        related = [i for i in popular if i in t.core]
        if t == ULT and not best and "6696" in related:
            related.remove("6696")
            related.insert(0, "6696")
        if t == HASTE:
            # Avoid mixing off-build mana/AP gear with physical cooldown builds.
            physical = next(("Damage" in data.items[i]["types"] for i in popular
                             if {"Damage", "SpellDamage"} & set(data.items[i]["types"])), False)
            stat = "Damage" if physical else "SpellDamage"
            related = [i for i in popular if stat in data.items[i]["types"] and "AbilityHaste" in data.items[i]["types"]]
        for i in [*best, *related, *popular, *t.core]:
            if i in data.items and compatible(i, core):
                core.append(i)
            if len(core) == 3:
                break
        start = t.start
        if t == HASTE and any("Damage" in data.items[i].get("types", ()) for i in core):
            start = ("3177", "3158")
        if hero == "69":
            start = ("3112", "3070")
        result.append(replace(t, core=tuple(core), start=start))
    return result


@dataclass(frozen=True)
class Plan:
    core: tuple
    start: tuple
    alternatives: tuple
    owned: frozenset
    next_item: str
    inferred: str


def shopping_plan(data, hero, choices, selected, items):
    owned = frozenset(map(str, items))
    builds = data.tables["core_builds.json"].get(hero, [])
    style = next((t for t in choices if t.name == selected), choices[0])
    if style.name == AUTO_STYLE and len(choices) > 1:
        best = max(builds, key=lambda b: (len(owned.intersection(b["items"])), b.get("win", 0)), default={})
        base = tuple(best.get("items", ()))
        style = max(choices[1:], key=lambda t: (len(owned.intersection(t.core)), len(set(base) & set(t.core))))
        if base and len(owned.intersection(base)) >= len(owned.intersection(style.core)):
            style = replace(style, core=base)
    core = tuple(i for i in style.core if i in data.items)
    start = tuple(i for i in style.start if i in data.items)
    template_style = next((t for t in (*TEMPLATES, ULT) if t.name == style.name), style)
    popular = popularity(data, hero)
    pool = [i for i in popular[:24] if i in template_style.core] + popular
    alt = tuple(dict.fromkeys(i for i in pool if compatible(i, core + start)))[:5]
    return Plan(core, start, alt, owned, next((i for i in core + alt if compatible(i, owned)), ""), style.name)

"""Queue evidence and user-selected recognition profiles."""
from collections.abc import Mapping

AUTO = "auto"
MAYHEM = "mayhem"
TFT_STANDARD = "tft-standard"
TFT_DOUBLE = "tft-double"
TFT_UNKNOWN = "tft-unknown"
OTHER = "other"
TFT_PROFILES = frozenset({TFT_STANDARD, TFT_DOUBLE, TFT_UNKNOWN})
USER_PROFILES = (AUTO, MAYHEM, TFT_STANDARD, TFT_DOUBLE)
ACTIVE_PHASES = frozenset({"GameStart", "InProgress", "Reconnect"})
IDLE_PHASES = frozenset({"Lobby", "None", "未连接", "等待阶段"})
TFT_STANDARD_QUEUES = frozenset({1090, 1100, 1130})
TFT_DOUBLE_QUEUES = frozenset({1140, 1150, 1160})
DOUBLE_TYPES = frozenset({"RANKED_TFT_DOUBLE_UP", "TFT_DOUBLE_UP"})
STANDARD_TYPES = frozenset({"NORMAL_TFT", "RANKED_TFT", "TFT_HYPER_ROLL", "RANKED_TFT_TURBO", "TFT_TURBO"})
PROFILE_NAMES = {AUTO: "自动", MAYHEM: "海克斯大乱斗", TFT_STANDARD: "云顶 · 标准",
                 TFT_DOUBLE: "云顶 · 双人", TFT_UNKNOWN: "云顶 · 队列待定", OTHER: "其他对局"}


def flow_types(*sources):
    values = set()
    for source in sources:
        if not isinstance(source, Mapping):
            continue
        for key in ("type", "queueType", "gameMode", "gameType", "gameTypeName", "category"):
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                values.add(value.strip().upper())
        config = source.get("gameTypeConfig")
        if isinstance(config, Mapping):
            for key in ("type", "queueType", "gameType", "gameMode", "name"):
                if isinstance(config.get(key), str) and config[key].strip():
                    values.add(config[key].strip().upper())
            for key in ("gameMode", "gameType"):
                if isinstance(config.get(key), Mapping):
                    values.update(flow_types(config[key]))
        elif isinstance(config, str) and config.strip():
            values.add(config.strip().upper())
    return tuple(sorted(values))


def queue_profile(queue=0, game_mode="", map_number=0, types=()):
    if queue in TFT_DOUBLE_QUEUES:
        return TFT_DOUBLE
    if queue in TFT_STANDARD_QUEUES:
        return TFT_STANDARD
    if queue == 2400:
        return MAYHEM
    if queue in {400, 420, 430, 440, 450, 480, 490}:
        return OTHER
    evidence = set(types).union({game_mode})
    if evidence & DOUBLE_TYPES:
        return TFT_DOUBLE
    if evidence & STANDARD_TYPES:
        return TFT_STANDARD
    if "KIWI" in evidence:
        return MAYHEM
    if map_number == 22 or "TFT" in evidence:
        return TFT_UNKNOWN
    if queue or game_mode or map_number:
        return OTHER
    return ""


def recognition_profile(selection, state, all_aram=False):
    """Return profile and permission to start automatic scanning."""
    actual = state.profile
    if selection in TFT_PROFILES:
        conflict = actual and actual not in {selection, TFT_UNKNOWN}
        active = state.phase in ACTIVE_PHASES if actual in TFT_PROFILES else not actual
        return selection, bool(active and not conflict)
    if actual in TFT_PROFILES:
        if selection == AUTO:
            return actual, (state.lcu_connected and state.phase in ACTIVE_PHASES
                            or state.standalone and not state.lcu_connected)
        return MAYHEM, False
    if selection == AUTO and state.standalone and not actual and state.phase in IDLE_PHASES | ACTIVE_PHASES:
        return TFT_UNKNOWN, True
    return MAYHEM, state.scan_enabled(all_aram)

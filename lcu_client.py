"""GET-only loopback clients. Credentials never leave the LCU origin."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import subprocess
import time
import unicodedata
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

import psutil
import requests
import urllib3

from data_engine import resource_path
from game_profiles import ACTIVE_PHASES, IDLE_PHASES, TFT_PROFILES, flow_types, queue_profile

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
ALIASES = json.loads(resource_path("champion_aliases.json").read_bytes())["champions"]
CLIENT_NAMES = {"leagueclient.exe", "leagueclientux.exe"}


def _hero_key(name):
    return "".join(c for c in unicodedata.normalize("NFKC", str(name)).casefold() if c.isalnum())


ALIAS_IDS = {_hero_key(name): key for key, names in ALIASES.items() for name in names}


def credentials(text):
    port = re.search(r'--app-port=(\d+)', text)
    token = re.search(r'--remoting-auth-token=([^\s"]+)', text)
    if port and token and 0 < int(port[1]) <= 65535:
        return int(port[1]), token[1]


def _read_lock(file):
    try:
        with file.open(encoding="utf-8-sig") as stream:
            return stream.read(4096)
    except PermissionError:
        if os.name != "nt":
            raise
    # Permit all sharing flags while the client owns the file, including delete on close.
    import msvcrt
    kernel = ctypes.windll.kernel32
    kernel.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                   wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    kernel.CreateFileW.restype = wintypes.HANDLE
    handle = kernel.CreateFileW(str(file), 0x80000000, 7, None, 3, 0, None)
    if handle == wintypes.HANDLE(-1).value:
        raise PermissionError("lockfile unavailable")
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        kernel.CloseHandle(wintypes.HANDLE(handle))
        raise
    with os.fdopen(descriptor, "r", encoding="utf-8-sig") as stream:
        return stream.read(4096)


def lock_credentials(file):
    try:
        name, pid, port, token, protocol = _read_lock(file).strip().split(":")
        if (name.casefold().removesuffix(".exe") + ".exe" not in CLIENT_NAMES
                or protocol.casefold() != "https" or not token or any(c.isspace() for c in token)
                or int(pid) <= 0 or not 0 < int(port) <= 65535):
            return None
        try:
            if psutil.Process(int(pid)).name().casefold() not in CLIENT_NAMES:
                return None
        except psutil.AccessDenied:
            image = _process_image(int(pid)) if os.name == "nt" else None
            if image and image.name.casefold() not in CLIENT_NAMES:
                return None
        return int(port), token
    except (ValueError, OSError, psutil.NoSuchProcess):
        return None


def _process_image(pid):
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if handle:
        handle = wintypes.HANDLE(handle)
        try:
            path = ctypes.create_unicode_buffer(32768)
            length = wintypes.DWORD(len(path))
            if kernel.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(length)):
                return Path(path.value)
        finally:
            kernel.CloseHandle(handle)


def _registry_dirs():
    import winreg
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            for product in ("LOL", "WeGame"):
                try:
                    with winreg.OpenKey(hive, "Software\\Tencent\\" + product, 0, winreg.KEY_READ | view) as key:
                        for value in ("InstallPath", "InstallDir"):
                            try:
                                raw = winreg.QueryValueEx(key, value)[0]
                            except OSError:
                                continue
                            if isinstance(raw, str) and raw.strip():
                                root = Path(os.path.expandvars(raw.strip().strip('"')))
                                yield root
                                if product == "WeGame":
                                    yield root / "WeGameApps/英雄联盟"
                                    yield root.parent / "WeGameApps/英雄联盟"
                except OSError:
                    continue


def _named_processes(names):
    for proc in psutil.process_iter(["name"]):
        if (proc.info.get("name") or "").casefold() in names:
            yield proc


def _image_path(proc):
    try:
        path = proc.exe()
        if path:
            return Path(path)
    except (psutil.Error, OSError):
        pass
    if os.name == "nt":
        return _process_image(proc.pid)


def _install_roots():
    if os.name == "nt":
        yield from _registry_dirs()
        try:
            for drive in psutil.disk_partitions():
                if "fixed" in drive.opts.casefold().split(","):
                    for location in ("Riot Games/League of Legends", "WeGameApps/英雄联盟"):
                        yield Path(drive.mountpoint)/location
        except (psutil.Error, OSError):
            pass


def game_executables(extra_dir=""):
    """Yield installed executables in priority order without starting a process."""
    roots = [Path(extra_dir)] if extra_dir else []
    running = []
    try:
        for proc in _named_processes(CLIENT_NAMES | {"league of legends.exe"}):
            if path := _image_path(proc):
                running.append(path)
                if path.parent.name.casefold() in {"game", "leagueclient"}:
                    roots.append(path.parent.parent)
                roots.append(path.parent)
    except (psutil.Error, OSError):
        pass
    if not extra_dir:
        yield from dict.fromkeys(path for path in running if path.name.casefold() == "league of legends.exe")
    roots.extend(_install_roots())
    leaves = ("Game/League of Legends.exe", "League of Legends.exe",
              "LeagueClient/LeagueClient.exe", "LeagueClient.exe")
    yield from dict.fromkeys(root / leaf for root in roots for leaf in leaves)


def discover(extra_dir="", *, skip=(), allow_wmi=True):
    roots = [Path(extra_dir)] if extra_dir else []
    found_client = False
    try:
        for proc in _named_processes(CLIENT_NAMES):
            found_client = True
            try:
                auth = credentials(" ".join(proc.cmdline()))
                if auth and auth not in skip:
                    return auth
            except (psutil.Error, OSError):
                pass
            if exe := _image_path(proc):
                roots.append(exe.parent)
    except (psutil.Error, OSError):
        # A denied enumeration must not prevent filesystem discovery.
        found_client = True
    roots.extend(_install_roots())
    for file in dict.fromkeys(root / leaf for root in roots for leaf in ("lockfile", "LeagueClient/lockfile")):
        auth = lock_credentials(file)
        if auth and auth not in skip:
            return auth
    if allow_wmi and found_client and os.name == "nt":
        try:
            result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                "(Get-CimInstance Win32_Process -Filter \"Name='LeagueClientUx.exe'\").CommandLine"],
                capture_output=True, timeout=2, creationflags=subprocess.CREATE_NO_WINDOW)
            for line in result.stdout.decode(errors="replace").splitlines():
                auth = credentials(line)
                if auth and auth not in skip:
                    return auth
        except (OSError, subprocess.TimeoutExpired):
            pass


class LocalAPI:
    def __init__(self, port=2999, token=None):
        self.port = int(port)
        self.base = f"https://127.0.0.1:{self.port}"
        self.session = requests.Session()
        self.session.trust_env = False
        if token:
            self.session.auth = ("riot", token)

    def get(self, path):
        if path.startswith("/lol-match-history/"):
            timeout = (.5, 5)
        elif path.startswith(("/lol-summoner/", "/lol-champ-select/v1/summoners/", "/lol-ranked/")) or (
                path == "/lol-champ-select/v1/current-champion"):
            timeout = (.4, 1.5)
        elif path.startswith("/liveclientdata/") and path != "/liveclientdata/allgamedata":
            timeout = (.25, 1)
        else:
            timeout = (1, 3)
        response = self.session.get(self.base+path, verify=False, allow_redirects=False,
                                    timeout=timeout)
        response.raise_for_status()
        if response.is_redirect:
            raise ValueError("本地接口返回重定向")
        return response.json()


def riot_name(obj):
    def first(*keys):
        return next((s.strip() for k in keys if isinstance(s := obj.get(k), str) and s.strip()), "")

    name = first("riotIdGameName", "gameName")
    tag = first("riotIdTagLine", "tagLine")
    explicit = first("riotId")
    if "#" in explicit and all(part.strip() for part in explicit.partition("#")[::2]):
        return explicit
    name = name or explicit or first("displayName", "summonerName", "summonerInternalName")
    if name and tag and "#" not in name:
        return f"{name}#{tag}"
    return name


def usable_id(value):
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return ""
    text = str(value or "").strip()
    return text if text and text.strip("0-") and not text.startswith("-") else ""


def cell_id(value):
    text = str(value).strip()
    return int(text) if text.isdecimal() else None


def _hero_id(value):
    number = cell_id(value)
    return str(number) if number else ""


def champion_name_map(heroes):
    """Build the localized name/title lookup for Monitor.poll(champion_names=...)."""
    matches = {}
    for key, hero in heroes.items():
        champion_id = _hero_id(hero.get("championId")) or str(key)
        for field in ("name", "title", "alias"):
            name = _hero_key(hero.get(field) or "")
            if name:
                matches.setdefault(name, set()).add(champion_id)
    return {name: ids.pop() for name, ids in matches.items() if len(ids) == 1}


def _champion(row, names=None):
    numeric = _hero_id(row.get("championId")) or _hero_id(row.get("selectedChampionId"))
    if numeric:
        return numeric
    raw = str(row.get("rawChampionName") or "").casefold().removeprefix("game_character_displayname_")
    display = str(row.get("championName") or "").strip()
    title = str(row.get("championTitle") or row.get("title") or "").strip()
    names = names or {}
    for candidate in (raw, display, title):
        key = _hero_key(candidate)
        if hero := _hero_id(names.get(key) or names.get(candidate)) or ALIAS_IDS.get(key):
            return hero


def _identity_keys(row):
    name = unicodedata.normalize("NFC", riot_name(row)).casefold()
    short, sep, tag = (" ".join(part.split()) for part in name.partition("#"))
    full = short + "#" + tag if sep and short and tag else ""
    return (usable_id(row.get("puuid")).casefold(), usable_id(row.get("summonerId")), full, short)


def _short_names(row, short):
    values = {short} if short else set()
    for key in ("riotIdGameName", "gameName", "summonerName", "displayName", "summonerInternalName"):
        name = row.get(key)
        if isinstance(name, str) and name.strip() and "#" not in name:
            values.add(" ".join(unicodedata.normalize("NFC", name).casefold().split()))
    return values


def _match_index(rows, identity):
    """Choose a unique match. Conflicting stronger identifiers veto weaker evidence."""
    wanted = _identity_keys(identity)
    candidates = [(i, _identity_keys(row)) for i, row in enumerate(rows)]
    for field, value in enumerate(wanted[:3]):
        if not value:
            continue
        matches = [i for i, keys in candidates if keys[field] == value]
        if matches:
            return matches[0] if len(matches) == 1 else None
        candidates = [(i, keys) for i, keys in candidates if not keys[field]]

    aliases = _short_names(identity, wanted[3])
    matches = [i for i, keys in candidates if aliases & _short_names(rows[i], keys[3])]
    return matches[0] if len(matches) == 1 else None


@dataclass
class Player:
    cell: int | None
    name: str
    hero: str
    me: bool = False
    puuid: str = ""
    summoner: str = ""
    hidden: bool = False


@dataclass
class State:
    phase: str = "未连接"
    queue: int = 0
    players: list[Player] = field(default_factory=list)
    bench: list[str] = field(default_factory=list)
    hero: str = ""
    items: list[str] = field(default_factory=list)
    level: int = 0
    dead: bool = False
    live: bool = False
    note: str = ""
    game_id: str = ""
    game_mode: str = ""
    map_number: int = 0
    game_time: float | None = None
    lcu_connected: bool = False
    session_key: str = ""
    draft_id: str = ""
    flow_game_id: str = ""
    queue_types: tuple = ()
    standalone: bool = False

    @property
    def profile(self):
        return queue_profile(self.queue, self.game_mode, self.map_number, self.queue_types)

    @property
    def match_key(self):
        return self.session_key or self.game_id

    def history_key(self, player):
        return self.match_key, player.cell, player.puuid

    def permitted(self, all_aram=False):
        if self.profile in TFT_PROFILES:
            return False
        if self.queue == 450:
            return all_aram
        if self.queue in {400, 420, 430, 440, 480, 490}:
            return False
        if self.queue == 2400 or self.game_mode == "KIWI":
            return True
        if self.phase == "ChampSelect":
            if self.game_mode:
                return self.game_mode == "ARAM"
            if self.map_number:
                return self.map_number in {12, 14}
            return self.queue == 0
        if self.queue or (not self.live and self.phase not in {"GameStart", "Reconnect", "InProgress"}):
            return False
        if self.game_mode:
            return self.game_mode in {"KIWI", "ARAM"}
        return self.map_number in {12, 14}

    def scan_enabled(self, all_aram=False):
        return self.phase in {"GameStart", "InProgress", "Reconnect"} and self.permitted(all_aram)


def flow_state(phase, game):
    data = game.get("gameData")
    data = data if isinstance(data, dict) else {}
    queue_value = data.get("queue") or game.get("queue")
    map_value = game.get("map") or data.get("map")
    queue = queue_value if isinstance(queue_value, dict) else {}
    map_data = map_value if isinstance(map_value, dict) else {}
    queue_id = (cell_id(queue.get("id")) or cell_id(queue_value)
                or cell_id(data.get("queueId")) or cell_id(game.get("queueId")) or 0)
    mode = str(queue.get("gameMode") or data.get("gameMode") or game.get("gameMode")
               or map_data.get("gameMode") or "").strip().upper()
    map_number = (cell_id(map_data.get("id")) or cell_id(map_value) or cell_id(data.get("mapId"))
                  or cell_id(data.get("mapNumber")) or cell_id(queue.get("mapId"))
                  or cell_id(game.get("mapId")) or cell_id(game.get("mapNumber")) or 0)
    game_id = usable_id(data.get("gameId")) or usable_id(game.get("gameId"))
    return State(phase, queue_id, game_id=game_id, game_mode=mode, map_number=map_number,
                 lcu_connected=True, flow_game_id=game_id,
                 queue_types=flow_types(game, data, queue, map_data))


def _local_index(team, draft, current):
    local = cell_id(draft.get("localPlayerCellId"))
    if local is not None:
        matches = [i for i, row in enumerate(team) if cell_id(row.get("cellId")) == local]
        if len(matches) == 1:
            return matches[0]
    return _match_index(team, current)


def _slot_is_local(slot, current):
    # A slot lookup is a single row, so short-name uniqueness cannot be tested.
    for actual, expected in zip(_identity_keys(slot)[:3], _identity_keys(current)[:3]):
        if actual and expected:
            return actual == expected
    return False


def _hidden(row):
    return str(row.get("nameVisibilityType", "")).strip().upper() in {"HIDDEN", "ANONYMIZED"}


def _select_players(state, draft, current, champion_names=None):
    team = draft.get("myTeam") or []
    me_index = _local_index(team, draft, current)
    picks = {}
    locked = {}
    for turn in draft.get("actions") or []:
        for action in turn:
            cell = cell_id(action.get("actorCellId"))
            hero = _hero_id(action.get("championId"))
            if cell is not None and hero and action.get("type", "pick") == "pick":
                picks[cell] = hero
                if action.get("completed"):
                    locked[cell] = hero
    for index, p in enumerate(team):
        cell = cell_id(p.get("cellId"))
        me = index == me_index
        hidden = not me and _hidden(p)
        hero = (_champion(p, champion_names) or locked.get(cell)
                or _hero_id(p.get("championPickIntent")) or picks.get(cell, ""))
        player = Player(cell, "匿名队友" if hidden else riot_name(p), hero,
                        me, "" if hidden else usable_id(p.get("puuid")),
                        "" if hidden else usable_id(p.get("summonerId")), hidden)
        state.players.append(player)
        if me:
            state.hero = player.hero
    if "benchChampions" in draft:
        state.bench = [hero for p in draft["benchChampions"] or [] if (hero := _champion(p, champion_names))]
    return state


def select_state(game, draft, current=None, champion_names=None):
    state = flow_state("ChampSelect", game)
    state.draft_id = usable_id(draft.get("gameId"))
    state.game_id = state.game_id or state.draft_id
    return _select_players(state, draft, current or {}, champion_names)


def _player_identity(player):
    return {"puuid": player.puuid, "summonerId": player.summoner, "riotId": player.name}


def _local_identity(state):
    return next((_player_identity(p) for p in state.players if p.me and (p.name or p.puuid or p.summoner)), {})


def _update_team(state, rows, local_index, names):
    """Refresh allied seats without assigning an anonymous draft seat by position."""
    previous = state.players
    identities = [_player_identity(p) if not p.hidden else {} for p in previous]
    complete = len(rows) >= len(previous)
    updated = [] if complete else list(previous)
    has_hidden = any(p.hidden for p in previous)
    for index, row in enumerate(rows):
        me = index == local_index
        old_index = next((i for i, p in enumerate(previous) if p.me), None) if me else None
        if old_index is None:
            old_index = _match_index(identities, row)
            if old_index is not None and (_match_index(rows, identities[old_index]) != index
                                          or previous[old_index].me != me):
                old_index = None
        old = previous[old_index] if old_index is not None else None
        unplaced_hidden = old is None and has_hidden
        if not complete and old is None and not me:
            continue
        hidden = not me and (_hidden(row) or unplaced_hidden)
        player = replace(old) if old else Player(cell_id(row.get("cellId")), "", "")
        player.me, player.hidden = me, hidden
        player.hero = _champion(row, names) or player.hero
        if hidden:
            player.name, player.puuid, player.summoner = "匿名队友", "", ""
        else:
            name = riot_name(row)
            if name and ("#" in name or "#" not in player.name):
                player.name = name
            player.puuid = usable_id(row.get("puuid")) or player.puuid
            player.summoner = usable_id(row.get("summonerId")) or player.summoner
        if complete or old_index is None:
            updated.append(player)
        else:
            updated[old_index] = player
        if me and player.hero:
            state.hero = player.hero
    state.players = updated


def _flow_team(state, data, identity, active, names):
    teams = [data.get(key) or [] for key in ("teamOne", "teamTwo")]
    roster = [row for team in teams for row in team]
    local = _match_index(roster, identity)
    if local is None:
        local = _live_index(roster, active, identity)
    selections = data.get("playerChampionSelections") or []
    if local is None:
        pick = _match_index(selections, identity)
        if pick is None:
            pick = _live_index(selections, active, identity)
        if pick is not None:
            _update_team(state, [selections[pick]], 0, names)
        return
    team = teams[0] if local < len(teams[0]) else teams[1]
    local = local if team is teams[0] else local - len(teams[0])
    members = []
    for index, row in enumerate(team):
        pick = _match_index(selections, row)
        if pick is not None and not _champion(row, names):
            row = dict(row, championId=_champion(selections[pick], names))
        if index == local and _match_index([row], identity) == 0:
            row = dict(row, puuid=usable_id(row.get("puuid")) or usable_id(identity.get("puuid")),
                       summonerId=usable_id(row.get("summonerId")) or usable_id(identity.get("summonerId")),
                       riotId=riot_name(row) or riot_name(identity))
        members.append(row)
    _update_team(state, members, local, names)


def _live_metadata(state, payload):
    game = payload.get("gameData") or {}
    state.game_id = state.game_id or usable_id(game.get("gameId"))
    live_mode = str(game.get("gameMode") or "").strip().upper()
    number = str(game.get("mapNumber") or "")
    if not number.isdecimal():
        match = re.fullmatch(r"Map(\d+)", str(game.get("mapName") or ""), re.I)
        number = match[1] if match else "0"
    live_map = int(number)
    state.game_mode = live_mode or state.game_mode
    state.map_number = live_map or state.map_number
    game_time = game.get("gameTime")
    if isinstance(game_time, (int, float)) and not isinstance(game_time, bool):
        state.game_time = game_time
    # Game identity can be available before the local player appears, or when
    # anonymization/localization prevents an unambiguous player lookup.
    state.live = bool(live_mode or live_map)


def _live_index(players, active, known):
    index = _match_index(players, active)
    if not known:
        return index
    verified = _match_index(players, known)
    if index is not None and verified is not None:
        return index if index == verified else None
    if verified is not None:
        if not any(_identity_keys(active)) or _match_index([players[verified]], active) == 0:
            return verified
    if index is not None:
        # Live rows may omit the LCU identifiers. A different tag or PUUID
        # disqualifies the row even when a short active name matches it.
        known_keys = _identity_keys(known)
        row_keys = _identity_keys(players[index])
        if all(not a or not b or a == b for a, b in zip(known_keys[:3], row_keys[:3])):
            return index


def _live_players(state, payload, names=None, identity=None):
    active = payload.get("activePlayer") or {}
    players = payload.get("allPlayers") or []
    local_index = _live_index(players, active, identity or _local_identity(state))
    if local_index is None:
        return state
    local = players[local_index]
    side = str(local.get("team") or "").strip().upper()
    allies = [local]
    if side in {"ORDER", "CHAOS", "100", "200", "BLUE", "RED"}:
        allies = [p for p in players if str(p.get("team") or "").strip().upper() == side]
    _update_team(state, allies, next(i for i, p in enumerate(allies) if p is local), names)
    state.level = cell_id(local.get("level")) or cell_id(active.get("level")) or state.level
    if "isDead" in local:
        state.dead = bool(local["isDead"])
    if isinstance(local.get("items"), list):
        state.items = [item for i in local["items"] if (item := _hero_id(i.get("itemID")))]
    state.live = True
    return state


def live_update(state, payload, names=None, identity=None):
    _live_metadata(state, payload)
    return _live_players(state, payload, names, identity)


def _continue_session(state, previous):
    if previous is None:
        return False
    if state.phase == "ChampSelect" and previous.phase != "ChampSelect":
        return False
    if state.phase == "ChampSelect" and state.draft_id and previous.draft_id:
        return state.draft_id == previous.draft_id
    # The draft's ID and the gameflow/2999 ID are separate sources. In particular,
    # a draft ID must not make a late gameflow ID look like a new match.
    current_id = state.flow_game_id or (state.game_id if not state.draft_id else "")
    last_id = previous.flow_game_id or (previous.game_id if not previous.draft_id else "")
    if current_id and last_id:
        return current_id == last_id
    modes = {state.game_mode, previous.game_mode}
    if "" not in modes and len(modes) > 1 and modes != {"ARAM", "KIWI"}:
        return False
    if any(a and b and a != b for a, b in ((state.queue, previous.queue),
                                            (state.map_number, previous.map_number))):
        return False
    return (state.game_time is None or previous.game_time is None
            or state.game_time >= previous.game_time)


def _transition(state, previous):
    if _continue_session(state, previous):
        state.session_key = previous.session_key
        state.draft_id = state.draft_id or previous.draft_id
        state.flow_game_id = state.flow_game_id or previous.flow_game_id
        state.game_id = state.flow_game_id or state.game_id or previous.game_id
        state.queue = state.queue or previous.queue
        state.game_mode = state.game_mode or previous.game_mode
        state.map_number = state.map_number or previous.map_number
        state.queue_types = state.queue_types or previous.queue_types
        state.players, state.hero = list(previous.players), previous.hero
        state.items = list(previous.items)
        state.level, state.dead = previous.level, previous.dead
        if state.game_time is None:
            state.game_time = previous.game_time
        if state.phase == "ChampSelect":
            state.bench = list(previous.bench)
    if not state.session_key:
        state.session_key = "local-" + uuid4().hex


class Monitor:
    def __init__(self, *, background_lookups=False):
        self.api = None
        self.live = LocalAPI()
        self.last = None
        self.names = {}
        self.retry_after = {}
        self.lookup_deadline = 0.
        self.next_discovery = 0.
        self.auth = None
        self.rejected = {}
        self.optional_pool = ThreadPoolExecutor(max_workers=5, thread_name_prefix="lcu-profile") if background_lookups else None
        self.pending = {}
        self.recent = {}
        self.last_draft_seen = 0.
        self.bench_packet = None
        self.tft_only = False
        self.standalone = False

    live_snapshot = None

    def _live_packet(self):
        base = "/liveclientdata/"
        try:
            payload = self.live.get(base + "allgamedata")
        except requests.ConnectionError:
            return {}
        except (requests.RequestException, ValueError):
            payload = {}
        payload = dict(payload) if isinstance(payload, dict) else {}

        def part(path, expected):
            try:
                value = self.live.get(base + path)
                if isinstance(value, expected):
                    return value
            except (requests.RequestException, ValueError):
                pass
        split_players = not isinstance(payload.get("allPlayers"), list) or not payload["allPlayers"]
        if split_players:
            payload["allPlayers"] = part("playerlist", list) or []
        active = payload.get("activePlayer") or {}
        if payload["allPlayers"] and not _identity_keys(active)[2] and _match_index(payload["allPlayers"], active) is None:
            name = part("activeplayername", str)
            if name:
                payload["activePlayer"] = dict(active, riotId=name)
        if split_players and payload["allPlayers"] and not payload.get("gameData"):
            payload["gameData"] = part("gamestats", dict) or {}
        return payload

    def _live_fallback(self, phase, note, all_aram, champion_names, *, keep_draft=False):
        state = State(phase, note=note, lcu_connected=self.api is not None)
        if self.last and self.last.profile in TFT_PROFILES and phase not in {
                "None", "Lobby", "Matchmaking", "ReadyCheck"}:
            return replace(self.last, lcu_connected=False, note=note)
        was_tft = self.last is not None and self.last.profile in TFT_PROFILES
        if was_tft:
            self.last = None
        if self.tft_only or was_tft or self.standalone and phase in IDLE_PHASES:
            if self.last and self.last.phase in ACTIVE_PHASES and phase in {"未连接", "等待阶段"}:
                return replace(self.last, phase=phase, lcu_connected=False, note=note)
            return state
        payload = self._live_packet()
        self.live_snapshot = payload
        _live_metadata(state, payload)
        local = _live_index(payload.get("allPlayers") or [], payload.get("activePlayer") or {},
                            _local_identity(self.last) if self.last else {})
        if state.live or local is not None:
            state.phase = "InProgress"
            _transition(state, self.last)
            _live_players(state, payload, champion_names)
            state.note = ("2999 已连通 · " + (state.game_mode or f"地图 {state.map_number}")
                          + (" · 等待所选乱斗队列" if not state.permitted(all_aram) else ""))
        elif keep_draft and (self.api is not None or time.monotonic() - self.last_draft_seen < 8):
            return replace(self.last, lcu_connected=self.api is not None, note=note)
        self.last = state if state.live else None
        return state

    def close(self):
        self._clear_lookups()
        if self.optional_pool:
            self.optional_pool.shutdown(cancel_futures=True)
        if self.api:
            self.api.session.close()
        self.live.session.close()

    def _clear_lookups(self):
        self.names.clear()
        self.retry_after.clear()
        for lookup in self.pending.values():
            lookup.cancel()
        self.pending.clear()
        self.recent.clear()

    @staticmethod
    def _lookup(port, token, path):
        api = LocalAPI(port, token)
        try:
            return api.get(path)
        finally:
            api.session.close()

    def _background_get(self, path):
        now = time.monotonic()
        for ready, lookup in list(self.pending.items()):
            if not lookup.done():
                continue
            del self.pending[ready]
            try:
                value = lookup.result()
            except requests.HTTPError as exc:
                if exc.response is not None and exc.response.status_code == 401:
                    raise
                value = None
            except (requests.RequestException, ValueError):
                value = None
            self.recent[ready] = (now + (.65 if value else .9), value)
        due, value = self.recent.get(path, (0., None))
        if now >= due and path not in self.pending and len(self.pending) < 8:
            self.pending[path] = self.optional_pool.submit(self._lookup, *self.auth, path)
        return value if now < due + 2.5 else None

    def _get(self, path, *, optional=False):
        if optional:
            if self.optional_pool and self.auth:
                return self._background_get(path)
            now = time.monotonic()
            if now >= self.lookup_deadline or now < self.retry_after.get(path, 0):
                return None
        try:
            return self.api.get(path)
        except requests.HTTPError as exc:
            if exc.response is not None and (exc.response.status_code == 401
                                              or (exc.response.status_code == 403 and not optional)):
                raise
        except requests.ConnectionError:
            if not optional:
                raise
        except (requests.RequestException, ValueError):
            pass
        if optional:
            self.retry_after[path] = time.monotonic() + .9
        return None

    def _identity(self, path):
        if path in self.names:
            return self.names[path]
        info = self._get(path, optional=True) or {}
        if not isinstance(info, dict):
            return {}
        if riot_name(info) and usable_id(info.get("puuid")):
            self.names[path] = info
        return info

    def _fill_profile(self, player, current):
        def merge(info):
            if any(actual and expected and actual != expected for actual, expected in
                   zip(_identity_keys(info)[:2], _identity_keys(_player_identity(player))[:2])):
                return
            player.name = player.name or riot_name(info)
            player.puuid = player.puuid or usable_id(info.get("puuid"))
            player.summoner = player.summoner or usable_id(info.get("summonerId"))
        if player.me:
            player.name = riot_name(current) or player.name
            merge(current)
        if player.puuid and not player.name:
            pid = quote(player.puuid, safe="")
            for prefix in ("/lol-summoner/v2/summoners/puuid/", "/lol-summoner/v1/summoners-by-puuid-cached/"):
                merge(self._identity(prefix + pid))
                if player.name:
                    break
        if player.summoner and not (player.name and player.puuid):
            merge(self._identity("/lol-summoner/v1/summoners/" + quote(player.summoner, safe="")))

    def _select(self, state, draft, champion_names=None):
        self.lookup_deadline = time.monotonic() + 1.2
        team = draft.get("myTeam") or []
        local = _local_index(team, draft, {})
        current = {}
        if team and (local is None or _hidden(team[local]) or
                     not (riot_name(team[local]) and usable_id(team[local].get("puuid")))):
            current = self._identity("/lol-summoner/v1/current-summoner")
        _select_players(state, draft, current, champion_names)
        current_champion = "/lol-champ-select/v1/current-champion"
        fallback = self._get(current_champion, optional=True) if self.optional_pool and not state.hero else None
        for p in sorted(state.players, key=lambda player: not player.me):
            slot = None
            if p.hidden:
                if local is not None or not current or any(member.me for member in state.players) or p.cell is None:
                    continue
                # With no local cell, compare only against our authenticated account.
                # Never publish or look up a hidden teammate's slot identity.
                slot = self._get(f"/lol-champ-select/v1/summoners/{p.cell}", optional=True) or {}
                if not isinstance(slot, dict) or not _slot_is_local(slot, current):
                    continue
                p.me, p.hidden, p.name = True, False, ""
            self._fill_profile(p, current)
            if p.cell is not None and not (p.name and p.puuid and p.hero):
                if slot is None:
                    slot = self._get(f"/lol-champ-select/v1/summoners/{p.cell}", optional=True) or {}
                if not isinstance(slot, dict):
                    slot = {}
                # An incomplete draft may only expose the local identity through its slot.
                if local is None and current and not any(member.me for member in state.players):
                    p.me = _slot_is_local(slot, current)
                p.hero = p.hero or _champion(slot, champion_names) or _hero_id(slot.get("championPickIntent"))
                if _hidden(slot) and not p.me:
                    p.hidden, p.name, p.puuid, p.summoner = True, "匿名队友", "", ""
                elif not any(actual and expected and actual != expected for actual, expected in
                             zip(_identity_keys(slot)[:2], _identity_keys(_player_identity(p))[:2])):
                    old_ids = (p.puuid, p.summoner)
                    p.name = p.name or riot_name(slot)
                    p.puuid = p.puuid or usable_id(slot.get("puuid"))
                    p.summoner = p.summoner or usable_id(slot.get("summonerId"))
                    if p.me or (p.puuid, p.summoner) != old_ids:
                        self._fill_profile(p, current)
            if p.me:
                state.hero = p.hero
        if not state.hero:
            if not self.optional_pool:
                fallback = self._get(current_champion, optional=True)
            state.hero = ((_champion(fallback, champion_names) or "") if isinstance(fallback, dict)
                          else _hero_id(fallback))
            for p in state.players:
                if p.me:
                    p.hero = state.hero
        return state

    def poll(self, all_aram=False, install="", champion_names=None):
        self.live_snapshot = None
        self.bench_packet = None
        if self.api is None:
            now = time.monotonic()
            if now >= self.next_discovery:
                try:
                    self.rejected = {auth: until for auth, until in self.rejected.items() if until > now}
                    auth = discover(install, skip=self.rejected)
                except (psutil.Error, OSError):
                    auth = None
                self.next_discovery = time.monotonic() + 1.5
                if auth:
                    self.auth = auth
                    self.api = LocalAPI(*auth)
            if self.api is None:
                return self._live_fallback("未连接", "未检测到客户端接口", all_aram, champion_names,
                                           keep_draft=self.last is not None and self.last.phase == "ChampSelect")
        try:
            phase = self._get("/lol-gameflow/v1/gameflow-phase")
            game = None
            if not isinstance(phase, str) or not phase:
                game = self._get("/lol-gameflow/v1/session")
                game = game if isinstance(game, dict) else {}
                phase = game.get("phase")
                if not phase:
                    if self.last and self.last.phase == "ChampSelect":
                        return self._live_fallback("等待阶段", "阶段接口暂不可用，正在重试",
                                                   all_aram, champion_names, keep_draft=True)
                    if self.last:
                        phase = self.last.phase
                    else:
                        return self._live_fallback("等待阶段", "阶段接口暂不可用，正在重试", all_aram, champion_names)
            if phase not in ("ChampSelect", "InProgress", "GameStart", "Reconnect"):
                self._clear_lookups()
                if phase in ("None", "Lobby", "Matchmaking", "ReadyCheck", None):
                    return self._live_fallback(phase or "未连接", "", all_aram, champion_names)
                self.last = None
                return State(phase, lcu_connected=True)
            if game is None:
                game = self._get("/lol-gameflow/v1/session")
                game = game if isinstance(game, dict) else {}
            state = flow_state(phase, game)
            if phase == "ChampSelect":
                self.last_draft_seen = time.monotonic()
                if self.tft_only:
                    _transition(state, self.last)
                    self._clear_lookups()
                    state.players, state.hero, state.items, state.bench = [], "", [], []
                    self.last = state
                    return state
                draft = self._get("/lol-champ-select/v1/session") if state.permitted(all_aram) else None
                if isinstance(draft, dict):
                    if game.get("phase", phase) == phase:
                        self.bench_packet = (replace(state), draft)
                    state.draft_id = usable_id(draft.get("gameId"))
                    state.game_id = state.game_id or state.draft_id
                _transition(state, self.last)
                if self.last and self.last.session_key != state.session_key:
                    self._clear_lookups()
                if not state.permitted(all_aram):
                    state.players, state.hero, state.bench = [], "", []
                    self._clear_lookups()
                    self.last = state
                    state.note = "等待所选乱斗队列"
                    return state
                if isinstance(draft, dict) and draft.get("myTeam"):
                    state.players, state.hero = [], ""
                    state = self._select(state, draft, champion_names)
                elif isinstance(draft, dict) and state.players:
                    if "benchChampions" in draft:
                        state.bench = [hero for row in draft["benchChampions"] or []
                                       if (hero := _champion(row, champion_names))]
                else:
                    state.note = "选人数据准备中，正在重试"
                self.last = state
                return state
            # Resolve an incomplete packet against the same LCU session before
            # deciding whether this game supports Live Client Data.
            if not state.profile and self.last and self.last.profile in TFT_PROFILES:
                _transition(state, self.last)
            if state.profile in TFT_PROFILES or self.tft_only or self.standalone and not state.profile:
                if not state.session_key:
                    _transition(state, self.last)
                self._clear_lookups()
                state.players, state.hero, state.items, state.bench = [], "", [], []
                self.last = state
                return state
            payload = self._live_packet()
            packet_id = usable_id((payload.get("gameData") or {}).get("gameId"))
            if packet_id and state.game_id and packet_id != state.game_id:
                payload = {}
            self.live_snapshot = payload
            _live_metadata(state, payload)
            _transition(state, self.last)
            if self.last and self.last.session_key != state.session_key:
                self._clear_lookups()
            data = game.get("gameData") or {}
            identity = _local_identity(state)
            has_teams = data.get("teamOne") or data.get("teamTwo") or data.get("playerChampionSelections")
            players = payload.get("allPlayers") or []
            active = payload.get("activePlayer") or {}
            if not identity and (has_teams or (players and _match_index(players, active) is None)):
                self.lookup_deadline = time.monotonic() + 1.2
                identity = self._identity("/lol-summoner/v1/current-summoner")
            if has_teams:
                _flow_team(state, data, identity, active, champion_names)
            _live_players(state, payload, champion_names, identity)
            if not state.permitted(all_aram) and (state.queue or state.live):
                state.note = "等待所选乱斗队列"
            elif not state.live:
                state.note = "等待局内数据"
            self.last = state
            return state
        except (requests.ConnectionError, requests.HTTPError):
            self.api.session.close()
            if self.auth:
                self.rejected[self.auth] = time.monotonic() + 2.5
            self.auth = None
            self.api = None
            self.next_discovery = 0.
            self._clear_lookups()
            return self._live_fallback("未连接", "客户端暂不可用，正在重连", all_aram, champion_names,
                                       keep_draft=self.last is not None and self.last.phase == "ChampSelect")

"""Verified, immutable aramhex-data snapshots shared by the HUD and tests."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

from cache_storage import CACHE_ERRORS, SnapshotLocations, patch_key


def _resolve_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


ROOT = _resolve_root()


def resource_path(*parts: str) -> Path:
    """Locate bundled resources next to EXE first, then _MEIPASS, then source tree."""
    candidates = [ROOT.joinpath(*parts)]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass).joinpath(*parts))
    candidates.append(Path(__file__).resolve().parent.joinpath(*parts))
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[0]


BASES = ("https://raw.githubusercontent.com/czgreat/aramhex-data/{ref}",
         "https://cdn.jsdelivr.net/gh/czgreat/aramhex-data@{ref}")
BANDS = ("casual", "mid", "high")
FILES = ("heroes.json", "augments.json", "hero_augments.json", "hero_augment_items.json",
         "item_metadata.json", "core_builds.json", "hero_item_recommendations.json", "meta.json",
         *(f"bands/{band}/{name}.json" for band in BANDS for name in ("heroes", "hero_augments")))


def atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        tmp = Path(temp.name)
        try:
            temp.write(data)
            temp.flush()
            os.fsync(temp.fileno())
        except BaseException:
            temp.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def get_public(relative, digest=None, *, ref="main"):
    errors = []
    for base in BASES:
        try:
            resp = requests.get(f"{base.format(ref=ref)}/{relative}", timeout=(4, 20))
            resp.raise_for_status()
            body = resp.content
            if digest and hashlib.sha256(body).hexdigest() != digest:
                raise ValueError("版本校验不符")
            json.loads(body)
            return body
        except (requests.RequestException, ValueError) as exc:
            errors.append(str(exc))
    raise OSError(" / ".join(errors))


class Snapshot:
    def __init__(self, manifest, tables):
        self.manifest = manifest
        self.tables = tables
        self.heroes = tables["heroes.json"]
        excluded = tables["meta.json"].get("excluded_augments", {})
        self.augments = {aid: aug for aid, aug in tables["augments.json"].items()
                         if aid not in excluded}
        self.items = tables["item_metadata.json"]

    def band_tables(self, band):
        if band == "all":
            return self.heroes, self.tables["hero_augments.json"]
        prefix = f"bands/{'high' if band == 'top' else band}/"
        return self.tables.get(prefix+"heroes.json", {}), self.tables.get(prefix+"hero_augments.json", {})

    @staticmethod
    def search(index, query):
        query = query.strip().casefold()
        return [key for key, obj in index.items() if query in
                " ".join(str(obj.get(k, "")) for k in ("name", "title", "alias")).casefold() or key == query]


class DataStore:
    def __init__(self, folder=None, *, user_folder=None):
        self.locations = SnapshotLocations(folder, ROOT/"cache", user_folder)
        self.folder = self.locations.bundled
        self.pointer = self.folder/"latest.json"

    @staticmethod
    def _rank(manifest):
        path = manifest["path"]
        if not re.fullmatch(r"patches/[\w.-]+/normal", path) or path.split("/")[1] in (".", ".."):
            raise ValueError("统计路径无效")
        patch, seq = patch_key(manifest["patch"]), manifest["seq"]
        if not patch or patch != patch_key(path.split("/")[1]):
            raise ValueError("统计补丁版本无效")
        if type(seq) is not int or seq < 1:
            raise ValueError("快照版本序号无效")
        return patch, seq

    def _load(self, manifest, online=False):
        return self._read_snapshot(manifest, (self.folder,), online)[0]

    def _read_snapshot(self, manifest, folders, online=False):
        self._rank(manifest)
        def read(name):
            digest = manifest["files"][name]["sha256"]
            if not re.fullmatch("[0-9a-f]{64}", digest):
                raise ValueError("索引校验值无效")
            for folder in folders:
                try:
                    raw = (folder/"objects"/(digest+".json")).read_bytes()
                except OSError:
                    continue
                if hashlib.sha256(raw).hexdigest() == digest:
                    break
            else:
                if not online:
                    raise OSError(f"统计缓存缺失或损坏 · {name}")
                raw = get_public(f"{manifest['path']}/{name}", digest, ref=f"data-v{manifest['seq']}")
                if hashlib.sha256(raw).hexdigest() != digest:
                    raise ValueError(f"统计校验失败 · {name}")
            table = json.loads(raw)
            if not isinstance(table, dict):
                raise ValueError(f"统计表格式无效 · {name}")
            return name, (table, digest, raw)

        names = [name for name in FILES if manifest.get("bands", True) or not name.startswith("bands/")]
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = dict(pool.map(read, names))
        snap = Snapshot(manifest, {name: result[0] for name, result in results.items()})
        meta = snap.tables["meta.json"]
        if meta.get("patch") != manifest["patch"] or meta.get("mode") != "normal":
            raise ValueError("海斗统计与索引的补丁或模式不一致")
        for catalog in (snap.heroes, snap.augments, snap.items):
            if not catalog or any(not isinstance(row.get("name"), str) or not row["name"]
                                  for row in catalog.values()):
                raise ValueError("海斗词表为空或包含无效名称")
        if any(not isinstance(row.get("rarity"), str) for row in snap.augments.values()):
            raise ValueError("海斗符文缺少稀有度")
        return snap, {digest: raw for _, digest, raw in results.values()}

    def _cached(self, folders):
        candidates = []
        errors = []
        for folder in folders:
            try:
                manifest = json.loads((folder/"latest.json").read_bytes())
                candidates.append((self._rank(manifest), folder, manifest))
            except CACHE_ERRORS as exc:
                errors.append(exc)
        for _, folder, manifest in sorted(candidates, key=lambda row: row[0], reverse=True):
            try:
                return self._read_snapshot(manifest, (folder,))[0]
            except CACHE_ERRORS as exc:
                errors.insert(0, exc)
        raise OSError(f"未找到通过校验的海斗缓存 · {errors[0]}") from errors[0]

    def cached(self):
        return self._cached(self.locations.read_folders)

    def export(self, folder):
        """Create a self-contained cache in a fresh packaging directory."""
        dest = Path(folder)
        dest.mkdir(parents=True, exist_ok=False)
        snap = self.cached()
        _, objects = self._read_snapshot(snap.manifest, self.locations.read_folders)
        for digest, body in objects.items():
            atomic_write(dest/"objects"/(digest+".json"), body)
        atomic_write(dest/"latest.json", json.dumps(snap.manifest, ensure_ascii=False).encode("utf-8"))
        return DataStore(dest).cached()

    def refresh(self, progress=None):
        raw = get_public("latest.json")
        manifest = json.loads(raw)
        rank = self._rank(manifest)
        try:
            current = self.cached()
        except OSError:
            current = None
        if current and self._rank(current.manifest) >= rank:
            return current
        if progress:
            progress(f"发现海斗 {manifest['patch']} / #{manifest['seq']} · 正在下载并校验")
        snapshot, objects = self._read_snapshot(manifest, self.locations.read_folders, online=True)

        def commit(folder):
            try:
                current = self.cached()
            except OSError:
                current = None
            if current and self._rank(current.manifest) >= rank:
                return current
            for digest, body in objects.items():
                dest = folder/"objects"/(digest+".json")
                try:
                    if hashlib.sha256(dest.read_bytes()).hexdigest() == digest:
                        continue
                except FileNotFoundError:
                    pass
                atomic_write(dest, body)
                if hashlib.sha256(dest.read_bytes()).hexdigest() != digest:
                    raise ValueError("海斗统计写入校验失败")
            atomic_write(folder/"latest.json", raw)
            return snapshot

        return self.locations.publish(commit)


if __name__ == "__main__":
    data = DataStore().refresh()
    print(data.manifest["patch"], data.manifest["seq"], len(data.heroes), len(data.augments))

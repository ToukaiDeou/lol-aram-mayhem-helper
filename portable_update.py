"""Opt-in, verified upgrades for the Windows portable bundle only."""
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile

import requests

from cache_storage import version_parts
from data_engine import DataStore, ROOT
from tft_data import TFTStore

VERSION = "v1.6.1"
APP = "LOL海克斯大乱斗助手"
REPO = "ToukaiDeou/lol-aram-mayhem-helper"
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
LIMIT = 256 << 20
HELPER = "PortableUpdate.exe"
BUNDLE_FILES = {APP+".exe", HELPER, "_internal", "assets", "cache", "tft_cache", "winrt_ocr.ps1",
                "champion_aliases.json", "README.md", "CHANGELOG.md", "便携版启动说明.txt",
                "更新海斗数据.bat", "更新海斗与云顶数据.bat", "更新数据.bat"}


@dataclass(frozen=True)
class Release:
    version: str
    size: int
    digest: str

    @property
    def url(self):
        name = f"LOL-ARAM-Mayhem-Helper_Portable_{self.version}.zip"
        return f"https://github.com/{REPO}/releases/download/{self.version}/{name}"


def latest():
    response = requests.get(LATEST, timeout=(5, 12), allow_redirects=False)
    if response.status_code != 200:
        raise ValueError("无法读取 GitHub 正式版")
    data = response.json()
    tag = data["tag_name"]
    if data["draft"] or data["prerelease"] or not re.fullmatch(r"v[0-9]+\.[0-9]+(?:\.[0-9]+){0,2}", tag):
        raise ValueError("版本信息无效")
    if version_parts(tag[1:]) <= version_parts(VERSION[1:]):
        return None
    for asset in data["assets"]:
        if asset["name"] == f"LOL-ARAM-Mayhem-Helper_Portable_{tag}.zip":
            size, digest = asset["size"], asset.get("digest") or ""
            if type(size) is int and 0 < size <= LIMIT and re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
                return Release(tag, size, digest[7:])
    raise ValueError("未找到可校验的便携包")


def download(release, output, progress):
    sha = hashlib.sha256()
    total = 0
    with requests.get(release.url, stream=True, timeout=(8, 25)) as response:
        response.raise_for_status()
        with output.open("xb") as dest:
            for chunk in response.iter_content(512 << 10):
                total += len(chunk)
                if total > release.size:
                    raise ValueError("下载大小超出发布记录")
                dest.write(chunk)
                sha.update(chunk)
                progress(f"下载 {release.version} · {total*100//release.size}%")
    if total != release.size or sha.hexdigest() != release.digest:
        raise ValueError("便携包大小或 SHA-256 校验失败")


def unpack(archive, stage, version):
    with zipfile.ZipFile(archive) as package:
        if len(package.filelist) > 8000 or sum(i.file_size for i in package.filelist) > 4*LIMIT:
            raise ValueError("便携包解压大小异常")
        names = set()
        for info in package.filelist:
            parts = info.filename.rstrip("/").split("/")
            if (parts[0] != APP or (len(parts) > 1 and parts[1] not in BUNDLE_FILES)
                    or any(not p or p.endswith((".", " ")) or "\\" in p
                           or ":" in p or os.path.isreserved(p) for p in parts)
                    or info.filename.casefold() in names or (info.external_attr >> 28) == 10):
                raise ValueError("便携包路径无效")
            names.add(info.filename.casefold())
        package.extractall(stage)
    bundle = stage / APP
    for name in (APP+".exe", HELPER, "_internal/python3.dll", "winrt_ocr.ps1", "assets/app_icon.ico"):
        if not (bundle / name).is_file():
            raise ValueError("便携包不完整")
    if not (bundle / "便携版启动说明.txt").read_text("utf-8-sig").startswith(f"Version {version} |"):
        raise ValueError("包内版本与发布记录不符")
    return bundle


def preserve_newer_data(bundle):
    # Each store selects the newest validated snapshot across both locations.
    for name, store in (("cache", DataStore), ("tft_cache", TFTStore)):
        incoming = store(bundle/name).cached()
        best = store(bundle/name, user_folder=ROOT/name).cached()
        if name == "cache":
            newer = best.manifest != incoming.manifest
        else:
            newer = best.digest != incoming.digest
        if newer:
            shutil.rmtree(bundle/name)


def prepare(release, events, done):
    """Run on a worker. Nothing in the running bundle is replaced here."""
    stage = None
    try:
        stage = Path(tempfile.mkdtemp(prefix=".upgrade-", dir=ROOT))
        archive = stage / "portable.zip"
        def progress(message):
            if done.is_set():
                raise InterruptedError()
            events.put(("app_progress", message))
        download(release, archive, progress)
        events.put(("app_progress", "正在校验便携包和离线资料"))
        bundle = unpack(archive, stage, release.version)
        archive.unlink()
        preserve_newer_data(bundle)
        shutil.copyfile(ROOT/HELPER, stage/HELPER)
        if done.is_set():
            raise InterruptedError()
        events.put(("app_ready", stage))
    except Exception as exc:
        if stage:
            shutil.rmtree(stage, ignore_errors=True)
        events.put(("app_error", failure(exc)))


def failure(exc):
    if isinstance(exc, requests.RequestException):
        return "GitHub 连接失败，请稍后重试"
    if type(exc) is ValueError:
        return str(exc)[:35]
    return "更新失败，请检查空间、写权限和便携包"


def check(events):
    try:
        events.put(("app_release", latest()))
    except Exception as exc:
        events.put(("app_error", failure(exc)))


def install(stage):
    if not getattr(sys, "frozen", False) or stage.parent != ROOT:
        raise ValueError("请从便携版启动")
    subprocess.Popen([str(stage/HELPER), str(os.getpid())], cwd=stage,
                     creationflags=subprocess.CREATE_NO_WINDOW)


def acknowledge():
    """Signal only after Tk has initialized. Clean up the unlocked helper later."""
    name = os.environ.pop("MAYHEM_UPGRADE", "")
    if not getattr(sys, "frozen", False) or not re.fullmatch(r"\.upgrade-[a-z0-9_]{8}", name):
        return
    stage = ROOT/name
    if stage.resolve() != stage or not (stage/HELPER).is_file():
        return
    (stage/"started").touch()

    def cleanup():
        for _ in range(60):
            time.sleep(1)
            try:
                (stage/HELPER).unlink(missing_ok=True)
                stage.rmdir()
                return
            except OSError:
                pass

    threading.Thread(target=cleanup, daemon=True).start()

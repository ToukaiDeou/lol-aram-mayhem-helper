"""Read optional LCU version endpoints and installed Win32 file resources."""
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import os
import re

import requests

from cache_storage import patch_key
from lcu_client import game_executables


@dataclass(frozen=True)
class GameVersion:
    full: str
    source: str

    @property
    def patch(self):
        return ".".join(map(str, patch_key(self.full)))


def _version(value):
    if isinstance(value, str):
        match = re.search(r"(?<![\d.])\d+\.\d+(?:\.\d+){0,2}(?![\d.])", value)
        if match and patch_key(match[0])[0]:
            return match[0]


def client_version(api):
    for endpoint in ("/lol-patch/v1/game-version", "/system/v1/builds"):
        try:
            reply = api.get(endpoint)
        except (requests.RequestException, OSError, ValueError):
            continue
        rows = reply if isinstance(reply, list) else [reply]
        for row in rows:
            value = row.get("version") if isinstance(row, dict) else row
            if version := _version(value):
                return GameVersion(version, "LCU")


class FixedFileInfo(ctypes.Structure):
    _fields_ = [(field, wintypes.DWORD) for field in (
        "signature", "struct_version", "file_ms", "file_ls", "product_ms", "product_ls",
        "flags_mask", "flags", "os", "type", "subtype", "date_ms", "date_ls")]


def file_version(path):
    if os.name != "nt":
        return None
    dll = ctypes.windll.version
    size_of = dll.GetFileVersionInfoSizeW
    size_of.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD))
    size_of.restype = wintypes.DWORD
    read = dll.GetFileVersionInfoW
    read.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID)
    query = dll.VerQueryValueW
    query.argtypes = (wintypes.LPCVOID, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p),
                      ctypes.POINTER(wintypes.UINT))
    size = size_of(str(path), None)
    if not size:
        return None
    buf = ctypes.create_string_buffer(size)
    ptr, length = ctypes.c_void_p(), wintypes.UINT()
    if (read(str(path), 0, size, buf) and query(buf, "\\", ctypes.byref(ptr), ctypes.byref(length))
            and ptr and length.value >= ctypes.sizeof(FixedFileInfo)):
        info = ctypes.cast(ptr, ctypes.POINTER(FixedFileInfo)).contents
        if info.signature == 0xFEEF04BD and info.file_ms >> 16:
            return f"{info.file_ms >> 16}.{info.file_ms & 65535}.{info.file_ls >> 16}.{info.file_ls & 65535}"


def installed_version(extra_dir=""):
    for path in game_executables(extra_dir):
        if path.is_file() and (version := file_version(path)):
            return GameVersion(version, "安装文件")

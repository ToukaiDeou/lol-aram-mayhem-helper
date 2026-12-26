"""Windows token and per-user storage used by the desktop app."""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
from uuid import UUID


MEDIUM_INTEGRITY = 0x2000
LOW_INTEGRITY_NOTICE = "Windows 低完整性：客户端读取及写入可能受限"
LOW_INTEGRITY_FIX = (
    "关闭助手，将 ZIP 完整解压到桌面或其他普通权限目录，再双击其中的助手 EXE。"
    "如果已解压，请复制整个「LOL海克斯大乱斗助手」文件夹到桌面并从新位置启动。"
    "需要快捷方式时，请从新位置创建快捷方式。指向 E:\\学习 原位置的快捷方式仍会受限。"
)


def process_integrity():
    """Return the current token's integrity RID, or None if unavailable."""
    if os.name != "nt":
        return None
    kernel = ctypes.windll.kernel32
    security = ctypes.windll.advapi32
    open_token = security.OpenProcessToken
    open_token.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
    query = security.GetTokenInformation
    query.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                      ctypes.POINTER(wintypes.DWORD))
    sid_count = security.GetSidSubAuthorityCount
    sid_count.argtypes = (ctypes.c_void_p,)
    sid_count.restype = ctypes.POINTER(wintypes.BYTE)
    sid_rid = security.GetSidSubAuthority
    sid_rid.argtypes = (ctypes.c_void_p, wintypes.DWORD)
    sid_rid.restype = ctypes.POINTER(wintypes.DWORD)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    token = wintypes.HANDLE()
    if not open_token(kernel.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
        return None
    try:
        size = wintypes.DWORD()
        query(token, 25, None, 0, ctypes.byref(size))  # TokenIntegrityLevel
        if not size.value:
            return None
        buffer = ctypes.create_string_buffer(size.value)
        if not query(token, 25, buffer, size, ctypes.byref(size)):
            return None
        # TOKEN_MANDATORY_LABEL begins with a SID_AND_ATTRIBUTES, whose first field is the SID.
        sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
        count = sid_count(sid)
        if count and count[0]:
            rid = sid_rid(sid, count[0] - 1)
            return rid[0] if rid else None
        return None
    finally:
        kernel.CloseHandle(token)


def is_low_integrity(rid):
    return rid is not None and rid < MEDIUM_INTEGRITY


def local_low_folder():
    # FOLDERID_LocalAppDataLow; query the known folder in case it was redirected.
    if os.name == "nt":
        guid = (ctypes.c_byte * 16).from_buffer_copy(
            UUID("a520a1a4-1780-4ff6-bd18-167343c5af16").bytes_le)
        path = wintypes.LPWSTR()
        get_folder = ctypes.windll.shell32.SHGetKnownFolderPath
        get_folder.argtypes = (ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE,
                               ctypes.POINTER(wintypes.LPWSTR))
        if get_folder(ctypes.byref(guid), 0x4000, None, ctypes.byref(path)) == 0:
            try:
                if path.value:
                    return Path(path.value)
            finally:
                ctypes.windll.ole32.CoTaskMemFree(ctypes.cast(path, ctypes.c_void_p))
    return Path(os.environ.get("LOCALAPPDATA", Path.home())).parent / "LocalLow"

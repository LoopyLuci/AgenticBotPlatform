"""The ids of the running processes with a given name.

psutil opens every process to read its name: 2.4 s for one look on a busy Windows host, repeated every five seconds by the
dashboard while the program looked for was not running. Windows keeps a list of ids and names that takes milliseconds."""
from __future__ import annotations

import os
from typing import Callable


def _windows() -> list[tuple[int, str]]:
    import ctypes
    from ctypes import wintypes as w

    class Entry(ctypes.Structure):                                     # PROCESSENTRY32W
        _fields_ = [("dwSize", w.DWORD), ("cntUsage", w.DWORD), ("th32ProcessID", w.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", w.DWORD), ("cntThreads", w.DWORD), ("th32ParentProcessID", w.DWORD),
                    ("pcPriClassBase", w.LONG), ("dwFlags", w.DWORD), ("szExeFile", w.WCHAR * 260)]

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateToolhelp32Snapshot.argtypes, k.CreateToolhelp32Snapshot.restype = [w.DWORD, w.DWORD], w.HANDLE
    k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [w.HANDLE, ctypes.POINTER(Entry)]
    k.CloseHandle.argtypes = [w.HANDLE]
    snap = k.CreateToolhelp32Snapshot(0x2, 0)                          # TH32CS_SNAPPROCESS
    if snap in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    out: list[tuple[int, str]] = []
    try:
        e = Entry()
        e.dwSize = ctypes.sizeof(Entry)
        more = k.Process32FirstW(snap, ctypes.byref(e))
        while more:
            out.append((e.th32ProcessID, e.szExeFile))
            more = k.Process32NextW(snap, ctypes.byref(e))
    finally:
        k.CloseHandle(snap)
    return out


def _psutil() -> list[tuple[int, str]]:
    import psutil

    return [(p.pid, p.info.get("name") or "") for p in psutil.process_iter(["name"])]


def running() -> list[tuple[int, str]]:
    """Every process as (id, name)."""
    if os.name == "nt":
        try:
            return _windows()
        except OSError:
            pass
    return _psutil()


def pids(match: Callable[[str], bool]) -> list[int]:
    """The ids of the processes whose name, in lower case, `match` accepts."""
    return [pid for pid, name in running() if match(name.lower())]

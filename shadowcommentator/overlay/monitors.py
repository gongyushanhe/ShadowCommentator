"""Physical Win32 monitor coordinates, with explicit Qt device-name mapping.

No process/thread DPI-awareness setting is changed here. Qt owns its DPI policy.
Native coordinates are never divided by a global device-pixel ratio.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import sys


@dataclass(frozen=True)
class MonitorInfo:
    handle: int
    device: str
    physical_rect: tuple[int, int, int, int]
    dpi: int = 96
    primary: bool = False

    @property
    def width(self) -> int:
        return self.physical_rect[2] - self.physical_rect[0]

    @property
    def height(self) -> int:
        return self.physical_rect[3] - self.physical_rect[1]


def normalize_device(device: str) -> str:
    return str(device).replace("\\", "").replace(".", "").strip().upper()


def _qt_physical_rect(screen) -> tuple[int, int, int, int]:
    """Windows Qt keeps screen origins native and scales each screen's size.

    Use only that screen's DPR. Different monitor ratios never share a divisor.
    This also supports Qt builds returning friendly names instead of DISPLAYn.
    """
    geometry = screen.geometry()
    ratio = screen.devicePixelRatio()
    return (geometry.x(), geometry.y(), geometry.x() + round(geometry.width() * ratio),
            geometry.y() + round(geometry.height() * ratio))


def _same_bounds(first, second) -> bool:
    # A logical extent may round by one native pixel at fractional scaling.
    return all(abs(left - right) <= 1 for left, right in zip(first, second))


def monitor_for_screen(screen, connected: list[MonitorInfo]) -> MonitorInfo | None:
    direct = find_monitor(screen.name(), connected)
    if direct:
        return direct
    physical = _qt_physical_rect(screen)
    matches = [monitor for monitor in connected if _same_bounds(monitor.physical_rect, physical)]
    return matches[0] if len(matches) == 1 else None


def match_screen(device: str, screens: list, connected: list[MonitorInfo] | None = None):
    """Do not guess by enumeration index: Win32 and Qt may order differently."""
    normalized = normalize_device(device)
    matches = [screen for screen in screens if normalize_device(screen.name()) == normalized]
    if len(matches) == 1:
        return matches[0]
    if matches or connected is None:
        return None
    target = find_monitor(device, connected)
    if target is None:
        return None
    matches = [screen for screen in screens if _same_bounds(_qt_physical_rect(screen), target.physical_rect)]
    return matches[0] if len(matches) == 1 else None


def find_monitor(device: str, monitors: list[MonitorInfo]) -> MonitorInfo | None:
    normalized = normalize_device(device)
    return next((monitor for monitor in monitors if normalize_device(monitor.device) == normalized), None)


class _MonitorInfoEx(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD),
                ("szDevice", wintypes.WCHAR * 32)]


def _user_api():
    user = ctypes.WinDLL("user32", use_last_error=True)
    signatures = {
        "IsWindow": ([wintypes.HWND], wintypes.BOOL),
        "IsIconic": ([wintypes.HWND], wintypes.BOOL),
        "IsWindowVisible": ([wintypes.HWND], wintypes.BOOL),
        "MonitorFromWindow": ([wintypes.HWND, wintypes.DWORD], wintypes.HANDLE),
        "GetMonitorInfoW": ([wintypes.HANDLE, ctypes.POINTER(_MonitorInfoEx)], wintypes.BOOL),
        "GetWindowTextLengthW": ([wintypes.HWND], ctypes.c_int),
        "GetWindowTextW": ([wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
        "GetWindowRect": ([wintypes.HWND, ctypes.POINTER(wintypes.RECT)], wintypes.BOOL),
        "SetWindowPos": ([wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                          ctypes.c_int, ctypes.c_int, wintypes.UINT], wintypes.BOOL),
    }
    for name, (arguments, result) in signatures.items():
        function = getattr(user, name)
        function.argtypes, function.restype = arguments, result
    return user


def _monitor_from_handle(handle: int, user) -> MonitorInfo:
    info = _MonitorInfoEx()
    info.cbSize = ctypes.sizeof(info)
    if not user.GetMonitorInfoW(handle, ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    dpi_x, dpi_y = wintypes.UINT(96), wintypes.UINT(96)
    try:
        shcore = ctypes.WinDLL("shcore", use_last_error=True)
        dpi_fn = shcore.GetDpiForMonitor
        dpi_fn.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.UINT)]
        dpi_fn.restype = ctypes.c_long
        if dpi_fn(handle, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y)) != 0:
            dpi_x.value = 96
    except (AttributeError, OSError):
        pass
    rect = info.rcMonitor
    return MonitorInfo(int(handle), info.szDevice, (rect.left, rect.top, rect.right, rect.bottom),
                       int(dpi_x.value), bool(info.dwFlags & 1))


def enumerate_monitors() -> list[MonitorInfo]:
    if sys.platform != "win32":
        return []
    user = _user_api()
    result: list[MonitorInfo] = []
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HDC,
                                      ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
    errors: list[Exception] = []

    def visit(handle, _dc, _rect, _param):
        try:
            result.append(_monitor_from_handle(handle, user))
        except Exception as exc:
            errors.append(exc)
        return True

    callback = callback_type(visit)
    user.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), callback_type, wintypes.LPARAM]
    user.EnumDisplayMonitors.restype = wintypes.BOOL
    if not user.EnumDisplayMonitors(None, None, callback, 0):
        raise ctypes.WinError(ctypes.get_last_error())
    if errors:
        raise errors[0]
    return result


def window_monitor(hwnd: int) -> tuple[MonitorInfo | None, str, str]:
    if sys.platform != "win32":
        return None, "", "非 Windows 环境，无法核验 HWND 显示器"
    user = _user_api()
    if not hwnd or not user.IsWindow(hwnd):
        return None, "", "目标游戏窗口已失效"
    size = user.GetWindowTextLengthW(hwnd) + 1
    title = ctypes.create_unicode_buffer(max(1, size))
    user.GetWindowTextW(hwnd, title, len(title))
    handle = user.MonitorFromWindow(hwnd, 0)  # MONITOR_DEFAULTTONULL: never guess a screen
    if not handle:
        return None, title.value, "目标游戏窗口没有对应显示器"
    monitor = _monitor_from_handle(handle, user)
    if user.IsIconic(hwnd):
        return monitor, title.value, "目标游戏窗口已最小化"
    if not user.IsWindowVisible(hwnd):
        return monitor, title.value, "目标游戏窗口不可见"
    return monitor, title.value, ""


def window_rect(hwnd: int) -> tuple[int, int, int, int]:
    user = _user_api()
    rect = wintypes.RECT()
    if not user.GetWindowRect(hwnd, ctypes.byref(rect)):
        raise ctypes.WinError(ctypes.get_last_error())
    return rect.left, rect.top, rect.right, rect.bottom


def place_overlay(hwnd: int, monitor: MonitorInfo) -> dict:
    """Set complete physical bounds and verify the native read-back exactly."""
    user = _user_api()
    left, top, right, bottom = monitor.physical_rect
    ctypes.set_last_error(0)
    success = bool(user.SetWindowPos(hwnd, wintypes.HWND(-1), left, top,
                                     right - left, bottom - top, 0x10 | 0x20 | 0x200))
    error = ctypes.get_last_error()
    observed = window_rect(hwnd)
    matched = success and observed == monitor.physical_rect
    return {"placement_ok": matched, "readback_rect": observed,
            "native_verified": matched, "placement_error": error,
            "reason": "" if matched else f"覆盖层物理边界核验失败：{observed} != {monitor.physical_rect}"}


def screen_description(index: int, screen, monitor: MonitorInfo | None = None) -> str:
    geometry = screen.geometry()
    ratio = screen.devicePixelRatio()
    width = monitor.width if monitor else round(geometry.width() * ratio)
    height = monitor.height if monitor else round(geometry.height() * ratio)
    primary = monitor.primary if monitor else False
    device = monitor.device if monitor else screen.name()
    return (f"显示器 {index + 1} · {device} · {width}×{height} · "
            f"{round(ratio * 100)}%" + (" · 主屏" if primary else ""))

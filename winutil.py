"""Windows 窗口枚举与几何信息（ctypes，无第三方依赖）。"""
from __future__ import annotations

import ctypes
from ctypes import wintypes

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW = 0x00000080
_SW_RESTORE = 9
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_HWND_TOPMOST = -1
_HWND_NOTOPMOST = -2

# 这些窗口不是用户想录制的“内容窗口”，在点选/列表里排除
_EXCLUDED_CLASSES = {
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "Progman",
    "WorkerW",
    "SysShadow",
    "ForegroundStaging",
    "MultitaskingViewFrame",
    "ApplicationManager_DesktopShellWindow",
}


def get_title(hwnd) -> str:
    try:
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value
    except Exception:
        return ""


_get_title = get_title


def get_class_name(hwnd) -> str:
    try:
        buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, buf, 256)
        return buf.value
    except Exception:
        return ""


def get_rect(hwnd):
    """返回 (left, top, right, bottom)，失败返回 None。"""
    try:
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        if rect.right <= rect.left or rect.bottom <= rect.top:
            return None
        return (rect.left, rect.top, rect.right, rect.bottom)
    except Exception:
        return None


def is_window(hwnd) -> bool:
    try:
        return bool(hwnd) and bool(user32.IsWindow(hwnd))
    except Exception:
        return False


exists = is_window


def is_visible(hwnd) -> bool:
    try:
        return bool(hwnd) and bool(user32.IsWindowVisible(hwnd))
    except Exception:
        return False


is_window_visible = is_visible


def is_minimized(hwnd) -> bool:
    try:
        return bool(hwnd) and bool(user32.IsIconic(hwnd))
    except Exception:
        return False


def get_pid(hwnd) -> int:
    try:
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)
    except Exception:
        return 0


def get_foreground_window():
    try:
        return user32.GetForegroundWindow()
    except Exception:
        return None


def is_foreground(hwnd) -> bool:
    try:
        return bool(hwnd) and get_foreground_window() == hwnd
    except Exception:
        return False


def enum_windows(include_minimized: bool = False, exclude_pid: int | None = None):
    """返回 [(hwnd, title, (l, t, r, b)), ...]，按 Z 序从前往后。"""
    results = []

    def _cb(hwnd, _lparam):
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            if not include_minimized and user32.IsIconic(hwnd):
                return True
            if get_class_name(hwnd) in _EXCLUDED_CLASSES:
                return True
            if exclude_pid is not None and get_pid(hwnd) == exclude_pid:
                return True
            title = get_title(hwnd).strip()
            if not title:
                return True
            rect = get_rect(hwnd)
            if rect is None:
                return True
            l, t, r, b = rect
            if r - l < 8 or b - t < 8:
                return True
            results.append((hwnd, title, rect))
        except Exception:
            pass
        return True

    try:
        user32.EnumWindows(EnumWindowsProc(_cb), 0)
    except Exception:
        pass
    return results


def find_by_title_prefix(prefix: str):
    prefix = (prefix or "").strip()
    if not prefix:
        return None
    for hwnd, title, _rect in enum_windows():
        if title.startswith(prefix):
            return hwnd
    return None


def window_at_point(x: int, y: int, exclude_pid: int | None = None):
    """返回屏幕坐标 (x, y) 下最上层的可见顶层窗口 (hwnd, title, rect) 或 None。"""
    found = []

    def _cb(hwnd, _lparam):
        try:
            if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                return True
            if get_class_name(hwnd) in _EXCLUDED_CLASSES:
                return True
            if exclude_pid is not None and get_pid(hwnd) == exclude_pid:
                return True
            title = get_title(hwnd).strip()
            if not title:
                return True
            rect = get_rect(hwnd)
            if rect is None:
                return True
            l, t, r, b = rect
            if l <= x < r and t <= y < b:
                found.append((hwnd, title, rect))
                return False
        except Exception:
            pass
        return True

    try:
        user32.EnumWindows(EnumWindowsProc(_cb), 0)
    except Exception:
        pass
    return found[0] if found else None


def force_topmost(hwnd, on: bool = True):
    try:
        user32.SetWindowPos(
            hwnd,
            _HWND_TOPMOST if on else _HWND_NOTOPMOST,
            0,
            0,
            0,
            0,
            _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE,
        )
    except Exception:
        pass


def activate(hwnd):
    try:
        if not hwnd:
            return
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, _SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
    except Exception:
        pass

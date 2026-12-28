"""Windows 系统托盘图标（ctypes，无第三方依赖）。

托盘图标运行在独立线程中，只接收 Windows 消息并回调 action；不创建可见窗口，
也不拦截键盘/鼠标输入。
"""
from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

WM_APP = 0x8000
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_TIMER = 0x0113
WM_NULL = 0x0000
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIF_INFO = 0x00000010
NIIF_INFO = 0x00000001
NIIF_WARNING = 0x00000002
NIIF_ERROR = 0x00000003
NIIF_NOSOUND = 0x00000010

MF_STRING = 0x00000000
MF_GRAYED = 0x00000001
MF_SEPARATOR = 0x00000800
TPM_RIGHTBUTTON = 0x0002
TPM_NONOTIFY = 0x0080
TPM_RETURNCMD = 0x0100

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x00000010
SM_CXSMICON = 49
SM_CYSMICON = 50

NIN_SELECT = 0x0400
NIN_KEYSELECT = 0x0401
NIN_BALLOONUSERCLICK = 0x0405


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HANDLE),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", wintypes.HANDLE),
    ]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HANDLE),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HANDLE),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HANDLE),
    ]


# ---- 函数原型（64 位下必须显式声明，否则句柄可能被截断） ----
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
user32.RegisterClassExW.restype = ctypes.c_ushort
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    wintypes.HMENU,
    wintypes.HINSTANCE,
    wintypes.LPVOID,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.DestroyWindow.restype = wintypes.BOOL
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = ctypes.c_int
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.TranslateMessage.restype = wintypes.BOOL
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.PostQuitMessage.restype = None
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = wintypes.BOOL
user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
user32.RegisterWindowMessageW.restype = wintypes.UINT
user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.LoadImageW.restype = wintypes.HANDLE
user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
user32.LoadIconW.restype = wintypes.HANDLE
user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
user32.GetCursorPos.restype = wintypes.BOOL
user32.CreatePopupMenu.argtypes = []
user32.CreatePopupMenu.restype = wintypes.HMENU
user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
user32.AppendMenuW.restype = wintypes.BOOL
user32.TrackPopupMenu.argtypes = [
    wintypes.HMENU,
    wintypes.UINT,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    ctypes.c_void_p,
]
user32.TrackPopupMenu.restype = wintypes.UINT
user32.DestroyMenu.argtypes = [wintypes.HMENU]
user32.DestroyMenu.restype = wintypes.BOOL
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
user32.SetTimer.restype = ctypes.c_size_t
user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
user32.KillTimer.restype = wintypes.BOOL

shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
shell32.Shell_NotifyIconW.restype = wintypes.BOOL

kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
kernel32.GetCurrentThreadId.argtypes = []
kernel32.GetCurrentThreadId.restype = wintypes.DWORD


class TrayIcon:
    def __init__(self, icon_path, state_getter=None, action_callback=None, tooltip="录屏工作台"):
        self._icon_path = icon_path
        self._state_getter = state_getter
        self._action_callback = action_callback
        self._tooltip = tooltip
        self._callback_msg = WM_APP + 1
        self._class_name = "ScreenRecTray_%x" % id(self)
        self._ready = threading.Event()
        self._thread = None
        self._hwnd = None
        self._thread_id = 0
        self._icon_added = False
        self._hicon = None
        self._nid = NOTIFYICONDATAW()
        self._taskbar_created = 0
        self._wndproc_cb = None
        self._notify_lock = threading.Lock()
        self._error = ""
        self._stopped = False

    # ------------------------------------------------------------------ 生命周期
    def start(self, timeout=3.0):
        if self._thread is not None and self._thread.is_alive():
            return self._icon_added
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name="tray-icon", daemon=True)
        self._thread.start()
        self._ready.wait(timeout)
        return bool(self._icon_added)

    def stop(self):
        self._stopped = True
        hwnd = self._hwnd
        if hwnd:
            try:
                user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            except Exception:
                pass
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=2.0)

    @property
    def ready(self):
        return bool(self._icon_added)

    @property
    def hwnd(self):
        return self._hwnd

    @property
    def error(self):
        return self._error

    # ------------------------------------------------------------------ 线程
    def _run(self):
        try:
            self._taskbar_created = int(user32.RegisterWindowMessageW("TaskbarCreated")) or 0
            self._wndproc_cb = WNDPROC(self._window_proc)
            hinst = kernel32.GetModuleHandleW(None)
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.style = 0
            wc.lpfnWndProc = self._wndproc_cb
            wc.cbClsExtra = 0
            wc.cbWndExtra = 0
            wc.hInstance = hinst
            wc.hIcon = None
            wc.hCursor = None
            wc.hbrBackground = None
            wc.lpszMenuName = None
            wc.lpszClassName = self._class_name
            wc.hIconSm = None
            user32.RegisterClassExW(ctypes.byref(wc))
            hwnd = user32.CreateWindowExW(
                0,
                self._class_name,
                "录屏工作台托盘",
                0,
                0,
                0,
                0,
                0,
                None,
                None,
                hinst,
                None,
            )
            if not hwnd:
                self._error = "CreateWindowExW failed: %s" % ctypes.get_last_error()
                self._ready.set()
                return
            self._hwnd = hwnd
            self._thread_id = int(kernel32.GetCurrentThreadId())
            self._load_icon()
            if not self._add_icon():
                self._error = "Shell_NotifyIconW(NIM_ADD) failed: %s" % ctypes.get_last_error()
                # Explorer 可能还没就绪，稍后重试。
                user32.SetTimer(hwnd, 1, 1200, None)
            self._ready.set()
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as e:
            self._error = str(e)
            self._ready.set()
        finally:
            try:
                self._remove_icon()
            except Exception:
                pass

    def _load_icon(self):
        try:
            cx = int(user32.GetSystemMetrics(SM_CXSMICON)) or 16
            cy = int(user32.GetSystemMetrics(SM_CYSMICON)) or 16
            hicon = user32.LoadImageW(None, self._icon_path, IMAGE_ICON, cx, cy, LR_LOADFROMFILE)
            if not hicon:
                hicon = user32.LoadIconW(None, ctypes.c_void_p(32512))
            self._hicon = hicon
        except Exception:
            self._hicon = None

    def _add_icon(self):
        if not self._hwnd:
            return False
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = self._callback_msg
        nid.hIcon = self._hicon
        nid.szTip = (self._tooltip or "录屏工作台")[:127]
        try:
            ok = bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))
        except Exception:
            ok = False
        if ok:
            self._nid = nid
            self._icon_added = True
        return ok

    def _remove_icon(self):
        if not self._icon_added:
            return
        try:
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
        except Exception:
            pass
        self._icon_added = False

    # ------------------------------------------------------------------ 消息
    def _window_proc(self, hwnd, msg, wparam, lparam):
        try:
            if self._taskbar_created and msg == self._taskbar_created:
                self._add_icon()
                return 0
            if msg == WM_TIMER and int(wparam) == 1:
                if not self._icon_added and self._add_icon():
                    user32.KillTimer(hwnd, 1)
                return 0
            if msg == self._callback_msg:
                code = int(lparam) & 0xFFFF
                if code in (
                    WM_LBUTTONUP,
                    WM_LBUTTONDBLCLK,
                    NIN_SELECT,
                    NIN_KEYSELECT,
                    NIN_BALLOONUSERCLICK,
                ):
                    self._dispatch("show")
                elif code == WM_RBUTTONUP:
                    self._show_menu()
                return 0
            if msg == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                self._remove_icon()
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            pass
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    # ------------------------------------------------------------------ 菜单
    def _state(self):
        if not self._state_getter:
            return {}
        try:
            return self._state_getter() or {}
        except Exception:
            return {}

    def _build_menu(self, state=None):
        state = self._state() if state is None else state
        menu = user32.CreatePopupMenu()
        if not menu:
            return None
        user32.AppendMenuW(menu, MF_STRING, 1, "显示主窗口")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        recording = bool(state.get("recording"))
        busy = bool(state.get("busy"))
        countdown = bool(state.get("countdown"))
        if recording:
            label = "停止录制"
        elif countdown:
            label = "取消倒计时"
        else:
            label = "开始录制"
        user32.AppendMenuW(menu, MF_STRING | (MF_GRAYED if busy else 0), 2, label)
        paused = bool(state.get("paused"))
        label = "继续" if paused else "暂停"
        user32.AppendMenuW(menu, MF_STRING | (MF_GRAYED if (not recording or busy) else 0), 3, label)
        user32.AppendMenuW(menu, MF_STRING, 4, "打开输出文件夹")
        if state.get("subtitle_busy"):
            user32.AppendMenuW(menu, MF_STRING | MF_GRAYED, 6, "正在生成字幕…")
        elif state.get("can_subtitle"):
            user32.AppendMenuW(menu, MF_STRING, 6, "生成字幕（AI）")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, 5, "退出")
        return menu

    def _show_menu(self):
        menu = self._build_menu()
        if not menu:
            return
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        try:
            user32.SetForegroundWindow(self._hwnd)
        except Exception:
            pass
        try:
            cmd = int(
                user32.TrackPopupMenu(
                    menu,
                    TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY,
                    pt.x,
                    pt.y,
                    0,
                    self._hwnd,
                    None,
                )
            )
        finally:
            try:
                user32.PostMessageW(self._hwnd, WM_NULL, 0, 0)
            except Exception:
                pass
            user32.DestroyMenu(menu)
        if cmd:
            self._dispatch_command(cmd)

    def _dispatch_command(self, cmd):
        action = {1: "show", 2: "toggle_record", 3: "toggle_pause", 4: "open_output", 5: "exit", 6: "make_subtitles"}.get(int(cmd))
        if action:
            self._dispatch(action)

    def _dispatch(self, action):
        if self._action_callback:
            try:
                self._action_callback(action)
            except Exception:
                pass

    # ------------------------------------------------------------------ 通知
    def notify(self, title, text, level="info"):
        if not self._hwnd or not self._icon_added:
            return False
        flags = {"info": NIIF_INFO, "warning": NIIF_WARNING, "error": NIIF_ERROR}.get(level, NIIF_INFO)
        with self._notify_lock:
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = self._hwnd
            nid.uID = 1
            nid.uFlags = NIF_INFO
            nid.szInfoTitle = (title or "录屏工作台")[:63]
            nid.szInfo = (text or "")[:255]
            nid.dwInfoFlags = flags | NIIF_NOSOUND
            try:
                return bool(shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid)))
            except Exception:
                return False

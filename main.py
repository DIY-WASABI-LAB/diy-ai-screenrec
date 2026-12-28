"""录屏工作台主程序。"""
from __future__ import annotations

import ctypes
import io
import json
import math
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from datetime import datetime

import mss
import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, messagebox, ttk
from PIL import Image, ImageDraw, ImageTk

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD

    HAS_DND = True
except Exception:  # pragma: no cover - 缺少拖拽库时仍可用
    DND_FILES = None
    TkinterDnD = None
    HAS_DND = False

DND_READY = False

import tray
import winutil
import subtitles

APP_TITLE = "录屏工作台"
SITE_AD_URL = os.environ.get("DIYAI_SCREENREC_AD_URL") or "https://jiemoai.work/api/screenrec-ad"
SITE_AD_ORIGIN = "https://jiemoai.work"
SITE_AD_REFRESH = 300.0
SITE_AD_BANNER_W = 970
SITE_AD_BANNER_H = 90
SITE_AD_MAX_SLIDES = 6
SITE_AD_IMAGE_MAX_BYTES = 3 * 1024 * 1024
FONT = "Microsoft YaHei"
BG = "#0b1220"
BG_SOFT = "#111c2e"
PANEL = "#0f1a2c"
BORDER = "#1e3a5f"
ACCENT = "#22d3ee"
ACCENT_SOFT = "#38bdf8"
TEXT = "#e2e8f0"
SUB = "#94a3b8"
DANGER = "#f43f5e"
DANGER_DARK = "#be123c"
OK = "#34d399"
CANVAS_BG = "#050a12"

PREVIEW_W = 580
PREVIEW_H = 580
PREVIEW_MARGIN = 10
LAYOUT_LABELS = {"portrait": "竖屏 9:16", "landscape": "横屏 原比例", "both": "同步双份"}
FILL_LABELS = {"fill": "铺满裁剪", "fit": "完整留边"}
FILL_CODES = {v: k for k, v in FILL_LABELS.items()}
FPS_CHOICES = (20, 25, 30, 60)
CRF = {"standard": 23, "high": 20, "ultra": 18}
QUALITY_LABELS = {"standard": "标准", "high": "高清", "ultra": "超清"}
QUALITY_CODES = {v: k for k, v in QUALITY_LABELS.items()}
COUNTDOWN_LABELS = {0: "关闭", 3: "3 秒", 5: "5 秒"}
COUNTDOWN_CODES = {v: k for k, v in COUNTDOWN_LABELS.items()}
SOURCE_LABELS = {"fullscreen": "全屏", "window": "窗口", "region": "区域"}


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

def default_output_dir() -> str:
    home = os.path.expanduser("~")
    videos = os.path.join(home, "Videos")
    if not os.path.isdir(videos):
        videos = home
    return os.path.join(videos, "录屏工作台")


def default_config() -> dict:
    return {
        "source": "window",
        "monitor": 0,
        "region": None,
        "layout": "portrait",
        "fill": "fill",
        "crop": [0.5, 0.5],
        "fps": 30,
        "quality": "high",
        "countdown": 3,
        "use_system": True,
        "use_mic": True,
        "system_device": "",
        "mic_device": "",
        "sys_gain": 100,
        "mic_gain": 100,
        "output_dir": default_output_dir(),
        "prefix": "录屏",
        "minimize_on_start": True,
        "level_monitor": True,
        "hotkeys": False,
        "start_in_tray": True,
        "close_to_tray": True,
        "model_loader_dir": "",
        "asr_model_id": "",
        "asr_model_name": "",
    }


def app_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def config_candidates():
    base = os.path.join(app_dir(), "config.json")
    local = os.path.join(
        os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
        "录屏工作台",
        "config.json",
    )
    return [base, local]


def sanitize_prefix(name: str) -> str:
    name = (name or "").strip()
    for ch in '\\/:*?"<>|':
        name = name.replace(ch, "_")
    name = name.strip(" .")
    return name[:48] or "录屏"


def normalize_config(cfg: dict) -> dict:
    base = default_config()
    if isinstance(cfg, dict):
        for k in base:
            if k in cfg:
                base[k] = cfg[k]
    if base.get("source") not in ("fullscreen", "window", "region"):
        base["source"] = "window"
    try:
        base["monitor"] = max(0, int(base.get("monitor") or 0))
    except Exception:
        base["monitor"] = 0
    reg = base.get("region")
    if isinstance(reg, (list, tuple)) and len(reg) == 4:
        try:
            reg = [int(v) for v in reg]
            base["region"] = reg if reg[2] >= 8 and reg[3] >= 8 else None
        except Exception:
            base["region"] = None
    else:
        base["region"] = None
    if base.get("layout") not in ("portrait", "landscape", "both"):
        base["layout"] = "portrait"
    if base.get("fill") not in ("fill", "fit"):
        base["fill"] = "fill"
    crop = base.get("crop")
    if isinstance(crop, (list, tuple)) and len(crop) == 2:
        try:
            base["crop"] = [
                max(0.0, min(1.0, float(crop[0]))),
                max(0.0, min(1.0, float(crop[1]))),
            ]
        except Exception:
            base["crop"] = [0.5, 0.5]
    else:
        base["crop"] = [0.5, 0.5]
    try:
        fps = int(base.get("fps"))
    except Exception:
        fps = 30
    base["fps"] = fps if fps in FPS_CHOICES else 30
    if base.get("quality") not in CRF:
        base["quality"] = "high"
    try:
        cd = int(base.get("countdown"))
    except Exception:
        cd = 3
    base["countdown"] = cd if cd in (0, 3, 5) else 3
    base["use_system"] = bool(base.get("use_system"))
    base["use_mic"] = bool(base.get("use_mic"))
    base["system_device"] = str(base.get("system_device") or "")
    base["mic_device"] = str(base.get("mic_device") or "")
    for key in ("sys_gain", "mic_gain"):
        try:
            base[key] = max(0, min(200, int(round(float(base.get(key))))))
        except Exception:
            base[key] = 100
    out = str(base.get("output_dir") or "").strip()
    base["output_dir"] = os.path.abspath(os.path.expanduser(out)) if out else default_output_dir()
    base["prefix"] = sanitize_prefix(str(base.get("prefix") or ""))
    for key in ("minimize_on_start", "level_monitor", "hotkeys", "start_in_tray", "close_to_tray"):
        base[key] = bool(base.get(key))
    loader_dir = str(base.get("model_loader_dir") or "").strip().strip('"')
    if loader_dir:
        loader_dir = os.path.abspath(os.path.expanduser(loader_dir))
    base["model_loader_dir"] = loader_dir
    base["asr_model_id"] = str(base.get("asr_model_id") or "").strip()
    base["asr_model_name"] = str(base.get("asr_model_name") or "").strip()
    return base


def load_config() -> dict:
    for path in config_candidates():
        try:
            if os.path.isfile(path):
                with open(path, "r", encoding="utf-8-sig") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return normalize_config(data)
        except Exception:
            continue
    return normalize_config({})


def save_config_to_disk(cfg: dict) -> str | None:
    for path in config_candidates():
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=1)
            os.replace(tmp, path)
            return path
        except Exception:
            continue
    return None


def resource_path(rel: str) -> str:
    base = getattr(sys, "_MEIPASS", None) or app_dir()
    return os.path.join(base, rel)


# ---------------------------------------------------------------------------
# 主程序
# ---------------------------------------------------------------------------

class App:
    def __init__(self, root):
        global recorder
        # 注意：soundcard 的导入会初始化 COM，必须在 TkDND 根窗口创建之后
        # 才能导入 recorder，否则 tkdnd 的 OLE2 初始化会失败。
        import recorder as _recorder

        recorder = _recorder
        self.root = root
        cfg = load_config()
        self.cfg = cfg
        self.output_dir = cfg["output_dir"]
        self.crop_pos = list(cfg["crop"])
        self.region_rect = list(cfg["region"]) if cfg["region"] else None
        self.fps = cfg["fps"]
        self.quality = cfg["quality"]
        self.countdown = cfg["countdown"]
        self.prefix = cfg["prefix"]
        self.minimize_on_start = cfg["minimize_on_start"]
        self.level_monitor_enabled = cfg["level_monitor"]
        self.hotkeys_enabled = cfg["hotkeys"]
        self.start_in_tray = cfg["start_in_tray"]
        self.close_to_tray = cfg["close_to_tray"]
        self.model_loader_dir = cfg["model_loader_dir"]
        self.asr_model_id = cfg["asr_model_id"]
        self.asr_model_name = cfg["asr_model_name"]

        self.target_hwnd = None
        self.target_title = ""
        self.monitors = []

        self.recording = False
        self._stopping = False
        self._closing = False
        self._loading = True
        self._after_tick = None
        self._save_after = None
        self._flash_after = None
        self._countdown_after = None
        self._open_after = None
        self._tick_count = 0
        self._modal_depth = 0
        self._countdown_left = 0
        self._countdown_active = False
        self._countdown_source = None
        self._pending_source = None
        self._pending_open = None
        self._settings_win = None
        self._workspace = None
        self._ws_listbox = None
        self._ws_status_var = None
        self._ws_fullscreen = False
        self._ws_was_visible = False
        self._selector_overlay = None
        self._selector_canvas = None
        self._selector_kind = None
        self._selector_hwnd = None
        self._selector_title = ""
        self._selector_hl = None
        self._selector_drag = None
        self._result_paths = []
        self._ai_mic_path = None
        self._ai_busy = False
        self._ai_stage = ""
        self._minimized_by_app = False
        self._main_was_visible = False
        self._last_elapsed = 0.0
        self._recovering = False
        self._pending_checked = False
        self._ui_hidden = False
        self._tray = None
        self._tray_ready = False
        self._tray_actions = queue.Queue()
        self._tray_hide_notice_shown = False
        self._notify_times = {}
        self._levels_lock = threading.Lock()
        self._levels = {"system": 0.0, "mic": 0.0}
        self._meter_disp = {"system": 0.0, "mic": 0.0}
        self._key_down = {}
        self._event_q = queue.Queue()
        self._preview_lock = threading.Lock()
        self._preview_source = None
        self._preview_source_key = None
        self._preview_gen = 0
        self._preview_frame = None
        self._preview_seq = 0
        self._preview_err = None
        self._preview_paused = False
        self._preview_stop = threading.Event()
        self._preview_thread = None
        self._preview_last_frame = None
        self._preview_drag_info = None
        self._drag_origin = None
        self._drag_start_info = None
        self._fullscreen_snapshot = None
        self._prev_drawn_seq = -1
        self._err_shown = False
        self._preview_photo = None
        self._photo_refs = []
        self._workspace_files = []
        self._ad_queue = queue.Queue()
        self._ad_fetching = False
        self._ad_last_fetch = 0.0
        self._ad_url = ""
        self._ad_mode = "none"
        self._ad_text_shown = False
        self._ad_image_shown = False
        self._ad_image_cache = {}
        self._ad_slides = []
        self._ad_index = 0
        self._ad_interval = 8.0
        self._ad_after = None
        self._ad_photo = None
        self._ad_label_text = "广告"
        self._ad_button_text = "查看详情"
        self._ad_pointer_inside = False
        self._ad_hover_button = False
        self._ad_focus = False
        self._ad_pressed = False
        self._ad_press_on_button = False
        self._ad_button_bbox = None
        # 广告关闭按钮：仅在本次进程内存内记录“当前展示已关闭”，不写入配置/注册表/缓存，
        # 下次启动或再次打开主窗口仍按正常策略展示广告。
        self._ad_closed = False
        self._ad_hover_close = False
        self._ad_press_on_close = False
        self._ad_close_bbox = None

        self._probe_monitors()
        self._create_vars(cfg)
        self._setup_root()
        self._setup_style()
        self._build_ui()
        self._bind_traces()
        self._startup_apply()

    # ------------------------------------------------------------- 初始化基础
    def _probe_monitors(self):
        try:
            sct = mss.mss()
            mons = [dict(m) for m in sct.monitors]
            sct.close()
        except Exception:
            w = self.root.winfo_screenwidth()
            h = self.root.winfo_screenheight()
            mons = [{"left": 0, "top": 0, "width": w, "height": h}]
        if not mons:
            mons = [{"left": 0, "top": 0, "width": 1920, "height": 1080}]
        self.monitors = mons
        self._monitor_label_by_index = {}
        self._monitor_index_by_label = {}
        for i, m in enumerate(mons):
            if i == 0:
                base = "全部屏幕"
            else:
                base = "显示器 %d" % i
            label = "%s（%d×%d）" % (base, int(m["width"]), int(m["height"]))
            if i > 0 and m.get("is_primary"):
                label += " · 主屏"
            self._monitor_label_by_index[i] = label
            self._monitor_index_by_label[label] = i

    def _create_vars(self, cfg):
        monitor_idx = cfg["monitor"]
        if monitor_idx not in self._monitor_label_by_index:
            monitor_idx = 0
        self._initial_monitor_label = self._monitor_label_by_index[monitor_idx]
        self.source_var = tk.StringVar(value=cfg["source"])
        self.monitor_var = tk.StringVar(value=self._initial_monitor_label)
        self.window_var = tk.StringVar(value="")
        self.region_var = tk.StringVar(value=self._region_text(self.region_rect))
        self.layout_var = tk.StringVar(value=cfg["layout"])
        self.fill_var = tk.StringVar(value=FILL_LABELS.get(cfg["fill"], "铺满裁剪"))
        self.use_system_var = tk.BooleanVar(value=cfg["use_system"])
        self.use_mic_var = tk.BooleanVar(value=cfg["use_mic"])
        self.system_device_var = tk.StringVar(value=cfg["system_device"])
        self.mic_device_var = tk.StringVar(value=cfg["mic_device"])
        self.sys_gain_var = tk.DoubleVar(value=cfg["sys_gain"])
        self.mic_gain_var = tk.DoubleVar(value=cfg["mic_gain"])
        self.sys_gain_label_var = tk.StringVar(value="%d%%" % int(cfg["sys_gain"]))
        self.mic_gain_label_var = tk.StringVar(value="%d%%" % int(cfg["mic_gain"]))
        self.output_var = tk.StringVar(value=self.output_dir)
        self.timer_var = tk.StringVar(value="00:00:00")
        self.status_var = tk.StringVar(value="就绪")
        self.preview_info_var = tk.StringVar(value="")
        self.hint_var = tk.StringVar(value="")
        self.result_var = tk.StringVar(value="尚未录制")
        self._layout_hint_var = tk.StringVar(value="")

    def _setup_root(self):
        self.root.title(APP_TITLE)
        self.root.configure(bg=BG)
        self.root.minsize(1080, 780)
        w, h = 1180, 960
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        w = min(w, max(900, sw - 80))
        h = min(h, max(700, sh - 80))
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2 - 10)
        self.root.geometry("%dx%d+%d+%d" % (w, h, x, y))
        self.root.option_add("*TCombobox*Listbox.background", BG)
        self.root.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
        self.root.option_add("*TCombobox*Listbox.selectForeground", BG)
        try:
            self.root.iconbitmap(resource_path(os.path.join("assets", "icon.ico")))
        except Exception:
            pass
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def _setup_style(self):
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure(
            "Dark.TButton",
            background="#1e293b",
            foreground=TEXT,
            bordercolor=BORDER,
            lightcolor="#1e293b",
            darkcolor="#1e293b",
            focuscolor=BG_SOFT,
            font=(FONT, 9),
            padding=(10, 4),
        )
        style.map(
            "Dark.TButton",
            background=[("active", "#263a55"), ("pressed", "#16243b"), ("disabled", "#0f1a2c")],
            foreground=[("disabled", "#5b6b80")],
        )
        style.configure(
            "Dark.TCombobox",
            fieldbackground=BG,
            background=BG,
            foreground=TEXT,
            arrowcolor=SUB,
            bordercolor=BORDER,
            lightcolor=BORDER,
            darkcolor=BORDER,
            selectbackground="#1e293b",
            selectforeground=TEXT,
            padding=(6, 3),
            font=(FONT, 9),
        )
        style.map(
            "Dark.TCombobox",
            fieldbackground=[("readonly", BG), ("disabled", "#0d1626")],
            foreground=[("readonly", TEXT), ("disabled", "#5b6b80")],
            selectbackground=[("readonly", BG), ("disabled", "#0d1626")],
            selectforeground=[("readonly", TEXT), ("disabled", "#5b6b80")],
            background=[("active", "#1e293b")],
        )
        for name, bg in (("Dark.TCheckbutton", BG_SOFT), ("Dialog.TCheckbutton", BG)):
            style.configure(
                name,
                background=bg,
                foreground=TEXT,
                font=(FONT, 9),
                focuscolor=bg,
                indicatorbackground=BG,
                indicatorforeground=ACCENT,
                upperbordercolor=BORDER,
                lowerbordercolor=BORDER,
            )
            style.map(
                name,
                background=[("active", bg)],
                foreground=[("disabled", "#5b6b80")],
                indicatorbackground=[("selected", ACCENT), ("!selected", BG)],
                indicatorforeground=[("selected", BG), ("!selected", ACCENT)],
            )
        style.configure(
            "Dark.TRadiobutton",
            background=BG_SOFT,
            foreground=TEXT,
            font=(FONT, 9),
            focuscolor=BG_SOFT,
            indicatorbackground=BG,
            indicatorforeground=ACCENT,
            upperbordercolor=BORDER,
            lowerbordercolor=BORDER,
        )
        style.map(
            "Dark.TRadiobutton",
            background=[("active", BG_SOFT)],
            foreground=[("disabled", "#5b6b80")],
            indicatorbackground=[("selected", ACCENT), ("!selected", BG)],
            indicatorforeground=[("selected", BG), ("!selected", ACCENT)],
        )
        style.configure(
            "Gain.Horizontal.TScale",
            troughcolor="#172338",
            background=ACCENT,
            bordercolor=BORDER,
            lightcolor=BORDER,
            darkcolor=BORDER,
            sliderlength=14,
        )

    # ----------------------------------------------------------------- 界面
    def _build_ui(self):
        self._lock_widgets = []
        header = tk.Frame(self.root, bg=BG)
        header.pack(side="top", fill="x", padx=18, pady=(14, 8))
        tk.Label(header, text=APP_TITLE, bg=BG, fg=TEXT, font=(FONT, 16, "bold")).pack(side="left")
        tk.Label(
            header,
            text="竖屏成片 · 系统声 + 麦克风 · 窗口 / 区域 / 全屏",
            bg=BG,
            fg=SUB,
            font=(FONT, 9),
        ).pack(side="left", padx=(12, 0), pady=(5, 0))
        self.settings_btn = ttk.Button(header, text="设置", style="Dark.TButton", command=self.open_settings)
        self.settings_btn.pack(side="right")
        self._lock(self.settings_btn, "ttk")
        self.workspace_btn = ttk.Button(
            header, text="工作区（独立窗口）", style="Dark.TButton", command=self.toggle_workspace
        )
        self.workspace_btn.pack(side="right", padx=(0, 8))
        self._lock(self.workspace_btn, "ttk")

        self.bottom = tk.Frame(
            self.root, bg=BG_SOFT, highlightthickness=1, highlightbackground=BORDER
        )
        self.bottom.pack(side="bottom", fill="x", padx=18, pady=(0, 14))
        self._build_bottom()

        body = tk.Frame(self.root, bg=BG)
        body.pack(side="top", fill="both", expand=True, padx=18, pady=(0, 10))
        left = tk.Frame(body, bg=BG)
        left.pack(side="left", fill="y")
        right = tk.Frame(body, bg=BG)
        right.pack(side="left", fill="both", expand=True, padx=(16, 0))
        self._build_left(left)
        self._build_preview(right)

    def _lock(self, widget, kind):
        self._lock_widgets.append((widget, kind))
        return widget

    def _widget_enable(self, widget, kind, enabled):
        try:
            if kind == "combo":
                if enabled:
                    widget.state(["readonly"])
                else:
                    widget.state(["disabled"])
            elif kind == "ttk":
                widget.state(["!disabled"] if enabled else ["disabled"])
            else:
                widget.configure(state="normal" if enabled else "disabled")
        except Exception:
            pass

    def _sync_control_states(self):
        locked = self.recording or self._stopping or self._countdown_active
        for widget, kind in self._lock_widgets:
            self._widget_enable(widget, kind, not locked)
        if locked:
            self._update_ai_button()
            return
        fill_ok = self.layout_var.get() != "landscape"
        self._widget_enable(self.fill_combo, "combo", fill_ok)
        self._widget_enable(self.reset_crop_btn, "ttk", fill_ok)
        self._widget_enable(self.system_combo, "combo", bool(self.use_system_var.get() and self.system_combo["values"]))
        self._widget_enable(self.mic_combo, "combo", bool(self.use_mic_var.get() and self.mic_combo["values"]))
        self._widget_enable(self.monitor_combo, "combo", self.source_var.get() == "fullscreen")
        self._update_ai_button()

    def _make_section(self, parent, title):
        outer = tk.Frame(parent, bg=BG_SOFT, highlightthickness=1, highlightbackground=BORDER)
        outer.pack(fill="x", pady=(0, 10))
        head = tk.Frame(outer, bg=BG_SOFT)
        head.pack(fill="x", padx=12, pady=(10, 2))
        tk.Frame(head, bg=ACCENT, width=3, height=14).pack(side="left", padx=(0, 7))
        tk.Label(head, text=title, bg=BG_SOFT, fg=TEXT, font=(FONT, 10, "bold")).pack(side="left")
        body = tk.Frame(outer, bg=BG_SOFT)
        body.pack(fill="x", padx=12, pady=(2, 10))
        return outer, head, body

    def _label(self, parent, text=None, fg=SUB, size=9, **kw):
        font = kw.pop("font", (FONT, size))
        return tk.Label(parent, text=text or "", bg=BG_SOFT, fg=fg, font=font, **kw)

    def _combo(self, parent, var, values=(), width=28):
        cb = ttk.Combobox(
            parent, textvariable=var, values=list(values), state="readonly", style="Dark.TCombobox", width=width
        )
        return cb

    def _build_left(self, left):
        # 1. 录制画面
        sec, head, body = self._make_section(left, "录制画面")
        mode_row = tk.Frame(body, bg=BG_SOFT)
        mode_row.pack(fill="x")
        for val, text in (("fullscreen", "全屏"), ("window", "窗口"), ("region", "区域")):
            rb = ttk.Radiobutton(
                mode_row, text=text, variable=self.source_var, value=val, style="Dark.TRadiobutton"
            )
            rb.pack(side="left", padx=(0, 18))
            self._lock(rb, "ttk")

        self.full_frame = tk.Frame(body, bg=BG_SOFT)
        row = tk.Frame(self.full_frame, bg=BG_SOFT)
        row.pack(fill="x", pady=(8, 0))
        self._label(row, "显示器", fg=SUB).pack(side="left")
        self.monitor_combo = self._combo(row, self.monitor_var, self._monitor_label_by_index.values(), width=24)
        self.monitor_combo.pack(side="left", fill="x", expand=True, padx=(8, 8))
        self._lock(self.monitor_combo, "combo")
        self.full_refresh_btn = ttk.Button(
            row, text="重新截图", style="Dark.TButton", command=self._refresh_fullscreen_preview
        )
        self.full_refresh_btn.pack(side="left")
        self._lock(self.full_refresh_btn, "ttk")
        self._label(
            self.full_frame,
            "全屏预览是一张静态截图；录制时本程序会按设置最小化，不会进入成片。",
            font=(FONT, 8),
            wraplength=420,
            justify="left",
        ).pack(anchor="w", pady=(6, 0))

        self.win_frame = tk.Frame(body, bg=BG_SOFT)
        self.window_combo = self._combo(self.win_frame, self.window_var, (), width=28)
        self.window_combo.pack(fill="x", pady=(8, 0))
        self._lock(self.window_combo, "combo")
        btn_row = tk.Frame(self.win_frame, bg=BG_SOFT)
        btn_row.pack(fill="x", pady=(6, 0))
        self.pick_btn = ttk.Button(btn_row, text="点选窗口", style="Dark.TButton", command=self.pick_window)
        self.pick_btn.pack(side="left")
        self._lock(self.pick_btn, "ttk")
        self.refresh_win_btn = ttk.Button(btn_row, text="刷新", style="Dark.TButton", command=self.refresh_windows)
        self.refresh_win_btn.pack(side="left", padx=(8, 0))
        self._lock(self.refresh_win_btn, "ttk")
        self._label(
            self.win_frame,
            "点“点选窗口”后在屏幕上直接点击目标；也可以从下拉列表选择。",
            font=(FONT, 8),
            wraplength=420,
            justify="left",
        ).pack(anchor="w", pady=(6, 0))

        self.region_frame = tk.Frame(body, bg=BG_SOFT)
        rrow = tk.Frame(self.region_frame, bg=BG_SOFT)
        rrow.pack(fill="x", pady=(8, 0))
        self._label(rrow, textvariable=self.region_var, wraplength=260, justify="left").pack(
            side="left", fill="x", expand=True, anchor="w"
        )
        self.region_btn = ttk.Button(
            rrow, text="框选区域", style="Dark.TButton", command=self.select_region
        )
        self.region_btn.pack(side="right")
        self._lock(self.region_btn, "ttk")
        self._label(
            self.region_frame,
            "点“框选区域”后拖动选择画面范围，Esc 取消。",
            font=(FONT, 8),
            wraplength=420,
            justify="left",
        ).pack(anchor="w", pady=(6, 0))

        # 2. 成片画幅
        sec, head, body = self._make_section(left, "成片画幅")
        layout_row = tk.Frame(body, bg=BG_SOFT)
        layout_row.pack(fill="x")
        for val, text in (("portrait", "竖屏 9:16"), ("landscape", "横屏 原比例"), ("both", "同步双份")):
            rb = ttk.Radiobutton(
                layout_row, text=text, variable=self.layout_var, value=val, style="Dark.TRadiobutton"
            )
            rb.pack(side="left", padx=(0, 14))
            self._lock(rb, "ttk")
        fill_row = tk.Frame(body, bg=BG_SOFT)
        fill_row.pack(fill="x", pady=(7, 0))
        self._label(fill_row, "构图", fg=SUB).pack(side="left")
        self.fill_combo = self._combo(
            fill_row, self.fill_var, ("铺满裁剪", "完整留边"), width=11
        )
        self.fill_combo.pack(side="left", padx=(8, 10))
        self._lock(self.fill_combo, "combo")
        self.reset_crop_btn = ttk.Button(
            fill_row, text="重置居中", style="Dark.TButton", command=self.reset_crop
        )
        self.reset_crop_btn.pack(side="left")
        self._lock(self.reset_crop_btn, "ttk")
        tk.Label(
            body,
            textvariable=self._layout_hint_var,
            bg=BG_SOFT,
            fg=SUB,
            font=(FONT, 8),
            wraplength=420,
            justify="left",
        ).pack(anchor="w", pady=(6, 0))

        # 3. 声音
        sec, head, body = self._make_section(left, "声音")
        self.refresh_audio_btn = ttk.Button(
            head, text="刷新设备", style="Dark.TButton", command=self.refresh_audio_devices
        )
        self.refresh_audio_btn.pack(side="right")
        self._lock(self.refresh_audio_btn, "ttk")
        self.system_cb, self.system_combo, self.system_meter, self.system_scale = self._audio_row(
            body,
            "系统声音",
            self.use_system_var,
            self.system_device_var,
            self.sys_gain_var,
            self.sys_gain_label_var,
        )
        self.mic_cb, self.mic_combo, self.mic_meter, self.mic_scale = self._audio_row(
            body,
            "麦克风",
            self.use_mic_var,
            self.mic_device_var,
            self.mic_gain_var,
            self.mic_gain_label_var,
        )
        self._label(
            body,
            "取消勾选即不录该通道；设备名太长看不清时，点“刷新设备”后重选。",
            font=(FONT, 8),
            wraplength=420,
            justify="left",
        ).pack(anchor="w", pady=(5, 0))

        # 4. 输出
        sec, head, body = self._make_section(left, "输出")
        self._label(
            body, textvariable=self.output_var, wraplength=420, justify="left", anchor="w"
        ).pack(fill="x")
        out_row = tk.Frame(body, bg=BG_SOFT)
        out_row.pack(fill="x", pady=(6, 0))
        self.change_output_btn = ttk.Button(
            out_row, text="更改目录", style="Dark.TButton", command=self.open_settings
        )
        self.change_output_btn.pack(side="left")
        self._lock(self.change_output_btn, "ttk")
        self.open_output_btn = ttk.Button(
            out_row, text="打开文件夹", style="Dark.TButton", command=self.open_output_dir
        )
        self.open_output_btn.pack(side="left", padx=(8, 0))
        self._lock(self.open_output_btn, "ttk")

    def _audio_row(self, body, label, check_var, dev_var, gain_var, gain_label_var):
        row = tk.Frame(body, bg=BG_SOFT)
        row.pack(fill="x", pady=(7, 0))
        cb = ttk.Checkbutton(row, text=label, variable=check_var, style="Dark.TCheckbutton")
        cb.pack(side="left")
        self._lock(cb, "ttk")
        combo = self._combo(row, dev_var, (), width=26)
        combo.pack(side="left", fill="x", expand=True, padx=(8, 0))
        self._lock(combo, "combo")
        row2 = tk.Frame(body, bg=BG_SOFT)
        row2.pack(fill="x", pady=(3, 0))
        meter = tk.Canvas(
            row2, width=200, height=12, bg=CANVAS_BG, highlightthickness=1, highlightbackground=BORDER
        )
        meter.pack(side="left")
        scale = ttk.Scale(
            row2,
            from_=0,
            to=200,
            orient="horizontal",
            variable=gain_var,
            style="Gain.Horizontal.TScale",
            length=130,
        )
        scale.pack(side="left", padx=(10, 4))
        self._lock(scale, "ttk")
        tk.Label(
            row2, textvariable=gain_label_var, width=5, anchor="e", bg=BG_SOFT, fg=SUB, font=(FONT, 8)
        ).pack(side="left")
        return cb, combo, meter, scale

    def _center_window(self, win, w, h):
        try:
            self.root.update_idletasks()
            rx, ry = self.root.winfo_rootx(), self.root.winfo_rooty()
            rw, rh = self.root.winfo_width(), self.root.winfo_height()
            x = max(0, rx + (rw - w) // 2)
            y = max(0, ry + (rh - h) // 2)
            win.geometry("%dx%d+%d+%d" % (w, h, x, y))
        except Exception:
            try:
                win.geometry("%dx%d" % (w, h))
            except Exception:
                pass

    def _build_preview(self, right):
        head = tk.Frame(right, bg=BG)
        head.pack(fill="x")
        tk.Label(head, text="预览", bg=BG, fg=TEXT, font=(FONT, 10, "bold")).pack(side="left")
        tk.Label(
            head,
            textvariable=self.preview_info_var,
            bg=BG,
            fg=SUB,
            font=(FONT, 9),
            anchor="w",
            justify="left",
            wraplength=500,
        ).pack(side="left", fill="x", expand=True, padx=(10, 0))
        self.preview_canvas = tk.Canvas(
            right,
            width=PREVIEW_W,
            height=PREVIEW_H,
            bg=CANVAS_BG,
            highlightthickness=1,
            highlightbackground=BORDER,
        )
        self.preview_canvas.pack(pady=(6, 6))
        c = self.preview_canvas
        self._preview_img_item = c.create_image(PREVIEW_W // 2, PREVIEW_H // 2, anchor="center", state="hidden")
        self._preview_border_item = c.create_rectangle(
            0, 0, 0, 0, outline=ACCENT, width=1, state="hidden"
        )
        self._preview_msg_item = c.create_text(
            PREVIEW_W // 2,
            PREVIEW_H // 2,
            text="",
            fill=SUB,
            width=520,
            justify="center",
            font=(FONT, 11),
            state="normal",
        )
        self._countdown_item = c.create_text(
            PREVIEW_W // 2,
            PREVIEW_H // 2,
            text="",
            fill=ACCENT,
            font=(FONT, 64, "bold"),
            state="hidden",
        )
        c.bind("<ButtonPress-1>", self._on_preview_press)
        c.bind("<B1-Motion>", self._on_preview_drag)
        c.bind("<ButtonRelease-1>", self._on_preview_release)
        tk.Label(
            right,
            textvariable=self.hint_var,
            bg=BG,
            fg=SUB,
            font=(FONT, 8),
            wraplength=560,
            justify="left",
            anchor="w",
        ).pack(fill="x")

    def _build_bottom(self):
        row1 = tk.Frame(self.bottom, bg=BG_SOFT)
        row1.pack(fill="x", padx=12, pady=(10, 6))
        self.record_btn = tk.Button(
            row1,
            text="● 开始录制 (F9)",
            command=self.toggle_record,
            bg=DANGER,
            fg="white",
            activebackground=DANGER_DARK,
            activeforeground="white",
            relief="flat",
            bd=0,
            font=(FONT, 12, "bold"),
            padx=18,
            pady=8,
            cursor="hand2",
        )
        self.record_btn.pack(side="left")
        self.pause_btn = tk.Button(
            row1,
            text="暂停 (F10)",
            command=self.toggle_pause,
            bg="#1e293b",
            fg=TEXT,
            activebackground="#263a55",
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            font=(FONT, 10),
            padx=12,
            pady=8,
            state="disabled",
            cursor="hand2",
        )
        self.pause_btn.pack(side="left", padx=(10, 0))
        tk.Label(
            row1, textvariable=self.timer_var, bg=BG_SOFT, fg=TEXT, font=(FONT, 17, "bold")
        ).pack(side="left", padx=(18, 10))
        tk.Label(
            row1,
            textvariable=self.status_var,
            bg=BG_SOFT,
            fg=SUB,
            font=(FONT, 9),
            anchor="w",
        ).pack(side="left", fill="x", expand=True)

        row2 = tk.Frame(self.bottom, bg=BG_SOFT)
        row2.pack(fill="x", padx=12, pady=(0, 9))
        tk.Label(
            row2,
            textvariable=self.result_var,
            bg=BG_SOFT,
            fg=SUB,
            font=(FONT, 8),
            anchor="w",
            justify="left",
            wraplength=760,
        ).pack(side="left", fill="x", expand=True)
        self.play_btn = tk.Menubutton(
            row2,
            text="播放",
            bg="#1e293b",
            fg=TEXT,
            activebackground="#263a55",
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            font=(FONT, 9),
            padx=10,
            pady=3,
            state="disabled",
            cursor="hand2",
        )
        self._play_menu = tk.Menu(
            self.play_btn, tearoff=0, bg=BG_SOFT, fg=TEXT, activebackground=ACCENT, activeforeground=BG
        )
        self.play_btn.configure(menu=self._play_menu)
        self.play_btn.pack(side="right")
        self.open_result_btn = tk.Button(
            row2,
            text="打开文件夹",
            command=self.open_result_folder,
            bg="#1e293b",
            fg=TEXT,
            activebackground="#263a55",
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            font=(FONT, 9),
            padx=10,
            pady=3,
            state="disabled",
            cursor="hand2",
        )
        self.open_result_btn.pack(side="right", padx=(0, 8))
        self.subtitle_btn = tk.Button(
            row2,
            text="生成字幕（AI）",
            command=self._generate_subtitles,
            bg="#1e293b",
            fg=ACCENT,
            activebackground="#263a55",
            activeforeground=ACCENT,
            disabledforeground="#5b6b80",
            relief="flat",
            bd=0,
            font=(FONT, 9, "bold"),
            padx=10,
            pady=3,
            state="disabled",
            cursor="hand2",
        )
        self.subtitle_btn.pack(side="right", padx=(0, 8))

        # 官网后台下发的底部赞助栏。无广告或后台关闭时不 pack，不占高度、不抢焦点。
        self.ad_row = tk.Frame(self.bottom, bg=PANEL)
        self.ad_tag = tk.Label(
            self.ad_row,
            text="赞助",
            bg="#1e3a5f",
            fg=ACCENT_SOFT,
            font=(FONT, 8, "bold"),
            padx=6,
            pady=1,
        )
        self.ad_tag.pack(side="left", padx=(0, 8))
        self.ad_text = tk.Label(
            self.ad_row,
            text="",
            bg=PANEL,
            fg=SUB,
            font=(FONT, 9),
            anchor="w",
            justify="left",
            wraplength=820,
            cursor="hand2",
        )
        self.ad_text.pack(side="left", fill="x", expand=True)
        self.ad_action = tk.Label(
            self.ad_row,
            text="查看 ›",
            bg=PANEL,
            fg=ACCENT,
            font=(FONT, 8, "bold"),
            cursor="hand2",
        )
        for widget in (self.ad_row, self.ad_tag, self.ad_text, self.ad_action):
            widget.bind("<Button-1>", self._open_ad_url)
        # 文字回退广告的关闭按钮（固定在最右侧，与“查看 ›”分离；醒目红底白×，点击只关闭当前展示，不打开广告链接）
        self.ad_close = tk.Label(
            self.ad_row,
            text="×",
            bg="#E53935",
            fg="#ffffff",
            activebackground="#B71C1C",
            activeforeground="#ffffff",
            font=(FONT, 11, "bold"),
            padx=7,
            pady=0,
            cursor="hand2",
        )
        self.ad_close.pack(side="right", padx=(6, 0))
        self.ad_close.bind("<Button-1>", self._on_ad_close_click)
        self.ad_action.pack(side="right", padx=(8, 0))

        # 图片/多图轮播模式：固定 970×90 画布，广告标识与站点同款胶囊按钮直接叠在图上；
        # 旧文字栏仅作接口缺少 imageBanner 时的回退。
        self.ad_image_row = tk.Frame(self.bottom, bg=PANEL)
        self.ad_banner = tk.Canvas(
            self.ad_image_row,
            width=SITE_AD_BANNER_W,
            height=SITE_AD_BANNER_H,
            bg=PANEL,
            highlightthickness=0,
            bd=0,
            cursor="hand2",
            takefocus=1,
        )
        self.ad_banner.pack(anchor="center")
        self.ad_banner.bind("<Configure>", lambda event: self._render_ad_slide())
        self.ad_banner.bind("<Enter>", self._on_ad_enter)
        self.ad_banner.bind("<Leave>", self._on_ad_leave)
        self.ad_banner.bind("<Motion>", self._on_ad_motion)
        self.ad_banner.bind("<ButtonPress-1>", self._on_ad_press)
        self.ad_banner.bind("<ButtonRelease-1>", self._on_ad_release)
        self.ad_banner.bind("<FocusIn>", self._on_ad_focus_in)
        self.ad_banner.bind("<FocusOut>", self._on_ad_focus_out)
        self.ad_banner.bind("<Return>", self._on_ad_key)
        self.ad_banner.bind("<space>", self._on_ad_key)
        self.ad_banner.bind("<Escape>", self._on_ad_close_key)

        self._update_record_buttons()
        self._update_ai_button()

    # ------------------------------------------------------------ 官网广告栏
    def _schedule_ad_fetch(self, force=False):
        if self._closing or self._ad_fetching:
            return
        now = time.monotonic()
        if not force and self._ad_last_fetch and now - self._ad_last_fetch < SITE_AD_REFRESH:
            return
        self._ad_fetching = True
        self._ad_last_fetch = now
        threading.Thread(target=self._fetch_ad_worker, name="screenrec-ad", daemon=True).start()

    def _resolve_ad_url(self, value):
        value = str(value or "").strip()
        if value.startswith(("http://", "https://")):
            return value
        if value.startswith("/"):
            return SITE_AD_ORIGIN + value
        return ""

    def _download_ad_image(self, url):
        try:
            headers = {"Accept": "image/*", "User-Agent": "DIY-AI-ScreenRec"}
            # 官网 /files/images 走同源 Referer 兜底守卫；官方客户端拉广告图时带上同源 Referer。
            if url.startswith(SITE_AD_ORIGIN + "/"):
                headers["Referer"] = SITE_AD_ORIGIN + "/"
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=6) as resp:
                blob = resp.read(SITE_AD_IMAGE_MAX_BYTES + 1)
            if not blob or len(blob) > SITE_AD_IMAGE_MAX_BYTES:
                return None
            return blob
        except Exception:
            return None

    def _fetch_ad_worker(self):
        payload = None
        try:
            sep = "&" if "?" in SITE_AD_URL else "?"
            req = urllib.request.Request(
                SITE_AD_URL + sep + "t=" + str(int(time.time())),
                headers={
                    "Accept": "application/json",
                    "Cache-Control": "no-cache",
                    "User-Agent": "DIY-AI-ScreenRec",
                },
            )
            with urllib.request.urlopen(req, timeout=6) as resp:
                raw = resp.read(65536)
            obj = json.loads(raw.decode("utf-8", "replace"))
            if isinstance(obj, dict):
                payload = {"config": obj, "images": {}}
                ib = obj.get("imageBanner")
                if isinstance(ib, dict):
                    raw_enabled = ib.get("enabled", False)
                    if isinstance(raw_enabled, str):
                        banner_enabled = raw_enabled.strip().lower() in ("true", "1", "on", "yes")
                    else:
                        banner_enabled = bool(raw_enabled)
                    slides = ib.get("slides") if isinstance(ib.get("slides"), list) else []
                    old_cache = self._ad_image_cache if isinstance(self._ad_image_cache, dict) else {}
                    new_cache = {}
                    if banner_enabled and slides:
                        version = str(ib.get("version") or "")
                        for item in slides[:SITE_AD_MAX_SLIDES]:
                            if not isinstance(item, dict):
                                continue
                            image_url = self._resolve_ad_url(item.get("image"))
                            if not image_url:
                                continue
                            key = (version, image_url)
                            blob = old_cache.get(key)
                            if blob is None:
                                blob = self._download_ad_image(image_url)
                            if blob:
                                new_cache[key] = blob
                                payload["images"][image_url] = blob
                    self._ad_image_cache = new_cache
        except Exception:
            payload = None
        finally:
            self._ad_fetching = False
        try:
            self._ad_queue.put(payload)
        except Exception:
            pass

    def _process_ad_queue(self):
        while True:
            try:
                payload = self._ad_queue.get_nowait()
            except queue.Empty:
                break
            self._apply_ad_config(payload)

    def _hide_ad_rows(self):
        self._cancel_ad_rotation()
        if self._ad_text_shown:
            try:
                self.ad_row.pack_forget()
            except Exception:
                pass
            self._ad_text_shown = False
        if self._ad_image_shown:
            try:
                self.ad_image_row.pack_forget()
            except Exception:
                pass
            self._ad_image_shown = False
        self._ad_mode = "none"
        self._ad_url = ""
        try:
            self.ad_banner.delete("all")
        except Exception:
            pass
        self._ad_photo = None
        self._ad_pointer_inside = False
        self._ad_hover_button = False
        self._ad_focus = False
        self._ad_pressed = False
        self._ad_press_on_button = False
        self._ad_button_bbox = None
        self._ad_hover_close = False
        self._ad_press_on_close = False
        self._ad_close_bbox = None

    def _apply_ad_config(self, payload):
        if not isinstance(payload, dict):
            return
        if self._ad_closed:
            # 用户已关闭当前展示：本次展示不再重新弹出；只在内存标记，不写任何持久化存储。
            return
        cfg = payload.get("config")
        if not isinstance(cfg, dict):
            return
        if isinstance(cfg.get("imageBanner"), dict):
            # 字段存在即以图片位为准；关闭/空/取不到时隐藏，不回退旧文字。
            self._apply_image_banner(cfg, payload.get("images") or {})
        else:
            self._apply_text_ad(cfg)

    def _apply_image_banner(self, cfg, images):
        self._hide_ad_rows()
        ib = cfg.get("imageBanner") if isinstance(cfg.get("imageBanner"), dict) else {}
        raw_enabled = ib.get("enabled", False)
        if isinstance(raw_enabled, str):
            enabled = raw_enabled.strip().lower() in ("true", "1", "on", "yes")
        else:
            enabled = bool(raw_enabled)
        slides = ib.get("slides") if isinstance(ib.get("slides"), list) else []
        if not enabled or not slides:
            return False
        label = str(ib.get("label") or "广告").strip()[:8] or "广告"
        try:
            interval_ms = float(ib.get("intervalMs") or 0)
        except Exception:
            interval_ms = 0.0
        if interval_ms <= 0:
            try:
                interval_ms = float(ib.get("intervalSeconds") or 8) * 1000.0
            except Exception:
                interval_ms = 8000.0
        interval_ms = max(3000.0, min(60000.0, interval_ms))
        interval = interval_ms / 1000.0
        button = str(ib.get("buttonText") or "查看详情").strip()[:12] or "查看详情"
        ready = []
        for item in slides[:SITE_AD_MAX_SLIDES]:
            if not isinstance(item, dict):
                continue
            image_url = self._resolve_ad_url(item.get("image"))
            if not image_url:
                continue
            blob = images.get(image_url)
            click = str(item.get("url") or "").strip()
            if not blob or not click.startswith(("http://", "https://")):
                continue
            try:
                im = Image.open(io.BytesIO(blob))
                im.load()
                im = im.convert("RGBA")
            except Exception:
                continue
            ready.append({"im": im, "url": click})
        if not ready:
            return False
        try:
            self._ad_label_text = label
            self._ad_button_text = button
            self._ad_pointer_inside = False
            self._ad_hover_button = False
            self._ad_focus = False
            self._ad_pressed = False
            self._ad_press_on_button = False
            self._ad_button_bbox = None
            self._ad_hover_close = False
            self._ad_press_on_close = False
            self._ad_close_bbox = None
            self.ad_image_row.pack(fill="x", padx=12, pady=(0, 9))
            self._ad_image_shown = True
            self._ad_mode = "image"
            self._ad_slides = ready
            self._ad_index = 0
            self._ad_interval = interval
            self._render_ad_slide()
            self._schedule_ad_rotation()
            return True
        except Exception:
            self._hide_ad_rows()
            return False

    def _apply_text_ad(self, cfg):
        self._hide_ad_rows()
        try:
            enabled = cfg.get("enabled") is True or str(cfg.get("enabled", "")).strip().lower() in ("true", "1", "on", "yes")
            text = str(cfg.get("text") or "").strip()[:80]
            url = str(cfg.get("url") or "").strip()
            label = str(cfg.get("label") or "赞助").strip()[:8] or "赞助"
        except Exception:
            return
        if not (enabled and text and url.startswith(("http://", "https://"))):
            return
        self._ad_url = url
        try:
            self.ad_tag.configure(text=label)
            self.ad_text.configure(text=text)
            self.ad_row.pack(fill="x", padx=12, pady=(0, 9))
            self._ad_text_shown = True
            self._ad_mode = "text"
        except Exception:
            self._hide_ad_rows()

    def _render_ad_slide(self):
        if self._ad_mode != "image" or not self._ad_slides:
            return
        try:
            index = self._ad_index % len(self._ad_slides)
            slide = self._ad_slides[index]
            self._ad_url = slide["url"]
            cw = max(1, int(self.ad_banner.winfo_width()))
            ch = max(1, int(self.ad_banner.winfo_height()))
            if cw <= 1 or ch <= 1:
                cw, ch = SITE_AD_BANNER_W, SITE_AD_BANNER_H
            max_w = min(cw, SITE_AD_BANNER_W)
            max_h = min(ch, SITE_AD_BANNER_H)
            im = slide["im"]
            scale = min(max_w / max(1, im.width), max_h / max(1, im.height))
            w = max(1, int(round(im.width * scale)))
            h = max(1, int(round(im.height * scale)))
            resample = getattr(Image, "Resampling", Image).LANCZOS
            base = Image.new("RGBA", (cw, ch), PANEL)
            base.alpha_composite(im.resize((w, h), resample), ((cw - w) // 2, (ch - h) // 2))
            if len(self._ad_slides) > 1:
                dots_layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
                dots = ImageDraw.Draw(dots_layer)
                count = len(self._ad_slides)
                radius = 3
                gap = 4
                total = count * radius * 2 + (count - 1) * gap
                x0 = (cw - total) // 2
                y = ch - 8
                for i in range(count):
                    cx = x0 + radius + i * (radius * 2 + gap)
                    color = (107, 138, 26, 255) if i == index else (16, 26, 6, 56)
                    dots.ellipse((cx - radius, y - radius, cx + radius, y + radius), fill=color)
                base = Image.alpha_composite(base, dots_layer)
            photo = ImageTk.PhotoImage(base)
            self._ad_photo = photo
            self.ad_banner.delete("all")
            self.ad_banner.create_image(cw // 2, ch // 2, image=photo, anchor="center", tags="ad")
            self._draw_ad_overlays(cw, ch)
        except Exception:
            pass

    def _draw_ad_overlays(self, cw, ch):
        try:
            self.ad_banner.delete("ad_overlay")
            label_font = tkfont.Font(family=FONT, size=8, weight="bold")
            button_font = tkfont.Font(family=FONT, size=10, weight="bold")
            close_font = tkfont.Font(family=FONT, size=12, weight="bold")
            label = self._ad_label_text
            label_w = label_font.measure(label) + 14
            self._draw_ad_pill(10, 8, 10 + label_w, 28, "#0b1220", label, "#e2e8f0", label_font)
            button = self._ad_button_text
            button_w = button_font.measure(button) + 28
            button_h = 30
            button_x1 = cw - 10
            button_x0 = button_x1 - button_w
            button_y1 = ch - 8
            button_y0 = button_y1 - button_h
            if self._ad_focus:
                self._draw_ad_pill_outline(
                    button_x0 - 4, button_y0 - 4, button_x1 + 4, button_y1 + 4, "#c9f25a"
                )
            fill = "#6b8a1a"
            if self._ad_pressed and self._ad_press_on_button:
                fill = "#4c640c"
            elif self._ad_hover_button:
                fill = "#55700f"
            self._draw_ad_pill(
                button_x0, button_y0, button_x1, button_y1, fill, button, "#101a06", button_font
            )
            self._ad_button_bbox = (button_x0, button_y0, button_x1, button_y1)
            # 右上角关闭按钮：与广告点击区/查看详情分离，始终随广告同帧绘制、不被遮挡、无延迟。
            close_w = 28
            close_h = 28
            close_x1 = cw - 8
            close_x0 = close_x1 - close_w
            close_y0 = 8
            close_y1 = close_y0 + close_h
            # 1px 浅色描边底 + 深色胶囊 + 白色 ×，保证在浅色/深色广告图上都清晰可见
            self._draw_ad_pill(
                close_x0 - 1, close_y0 - 1, close_x1 + 1, close_y1 + 1,
                "#ffffff", "", "#ffffff", close_font
            )
            # 醒目红色圆形底 + 白色 ×（高对比、一眼可见）
            close_fill = "#E53935"
            if self._ad_press_on_close:
                close_fill = "#8E1B1B"
            elif self._ad_hover_close:
                close_fill = "#B71C1C"
            self._draw_ad_pill(
                close_x0, close_y0, close_x1, close_y1, close_fill, "×", "#ffffff", close_font
            )
            self._ad_close_bbox = (close_x0, close_y0, close_x1, close_y1)
        except Exception:
            self._ad_button_bbox = None
            self._ad_close_bbox = None

    def _draw_ad_pill(self, x0, y0, x1, y1, fill, text, fg, font):
        radius = (y1 - y0) / 2.0
        canvas = self.ad_banner
        canvas.create_rectangle(x0 + radius, y0, x1 - radius, y1, fill=fill, outline="", tags="ad_overlay")
        canvas.create_oval(x0, y0, x0 + 2 * radius, y1, fill=fill, outline="", tags="ad_overlay")
        canvas.create_oval(x1 - 2 * radius, y0, x1, y1, fill=fill, outline="", tags="ad_overlay")
        canvas.create_text(
            (x0 + x1) / 2.0, (y0 + y1) / 2.0, text=text, fill=fg, font=font, tags="ad_overlay"
        )

    def _draw_ad_pill_outline(self, x0, y0, x1, y1, color):
        radius = (y1 - y0) / 2.0
        points = (
            x0 + radius, y0,
            x1 - radius, y0,
            x1, y0,
            x1, y0 + radius,
            x1, y1 - radius,
            x1, y1,
            x1 - radius, y1,
            x0 + radius, y1,
            x0, y1,
            x0, y1 - radius,
            x0, y0 + radius,
            x0, y0,
        )
        self.ad_banner.create_polygon(
            points, smooth=True, splinesteps=36, fill="", outline=color, width=2, tags="ad_overlay"
        )

    def _schedule_ad_rotation(self):
        self._cancel_ad_rotation()
        if (
            self._ad_mode == "image"
            and len(self._ad_slides) > 1
            and not self._ad_pointer_inside
            and not self._ad_focus
            and not self._ad_pressed
        ):
            try:
                self._ad_after = self.root.after(
                    max(1, int(self._ad_interval * 1000)), self._ad_rotate
                )
            except Exception:
                self._ad_after = None

    def _ad_rotate(self):
        self._ad_after = None
        if self._ad_mode != "image" or not self._ad_slides:
            return
        if self._ad_pointer_inside or self._ad_focus or self._ad_pressed:
            return
        self._ad_index = (self._ad_index + 1) % len(self._ad_slides)
        self._render_ad_slide()
        self._schedule_ad_rotation()

    def _cancel_ad_rotation(self):
        if self._ad_after is None:
            return
        try:
            self.root.after_cancel(self._ad_after)
        except Exception:
            pass
        self._ad_after = None

    def _ad_pointer_over_button(self, event):
        bbox = self._ad_button_bbox
        if not bbox:
            return False
        try:
            x0, y0, x1, y1 = bbox
            return x0 <= event.x <= x1 and y0 <= event.y <= y1
        except Exception:
            return False

    def _ad_pointer_over_close(self, event):
        bbox = self._ad_close_bbox
        if not bbox:
            return False
        try:
            x0, y0, x1, y1 = bbox
            return x0 <= event.x <= x1 and y0 <= event.y <= y1
        except Exception:
            return False

    def _redraw_ad_overlays(self):
        if self._ad_mode != "image":
            return
        try:
            cw = max(1, int(self.ad_banner.winfo_width()))
            ch = max(1, int(self.ad_banner.winfo_height()))
            self._draw_ad_overlays(cw, ch)
        except Exception:
            pass

    def _on_ad_enter(self, event):
        self._ad_pointer_inside = True
        self._cancel_ad_rotation()
        over_close = self._ad_pointer_over_close(event)
        self._ad_hover_close = over_close
        self._ad_hover_button = (not over_close) and self._ad_pointer_over_button(event)
        self._redraw_ad_overlays()

    def _on_ad_leave(self, event):
        self._ad_pointer_inside = False
        self._ad_hover_button = False
        self._ad_hover_close = False
        self._ad_pressed = False
        self._ad_press_on_button = False
        self._ad_press_on_close = False
        self._redraw_ad_overlays()
        self._schedule_ad_rotation()

    def _on_ad_motion(self, event):
        over_close = self._ad_pointer_over_close(event)
        hover = (not over_close) and self._ad_pointer_over_button(event)
        if over_close != self._ad_hover_close or hover != self._ad_hover_button:
            self._ad_hover_close = over_close
            self._ad_hover_button = hover
            self._redraw_ad_overlays()

    def _on_ad_press(self, event):
        if self._ad_mode != "image":
            return
        self._cancel_ad_rotation()
        self._ad_pointer_inside = True
        self._ad_pressed = True
        on_close = self._ad_pointer_over_close(event)
        on_button = (not on_close) and self._ad_pointer_over_button(event)
        self._ad_press_on_close = on_close
        self._ad_press_on_button = on_button
        self._ad_hover_close = on_close
        self._ad_hover_button = on_button
        self._redraw_ad_overlays()

    def _on_ad_release(self, event):
        if self._ad_mode != "image":
            return
        was_pressed = self._ad_pressed
        press_close = self._ad_press_on_close
        self._ad_pressed = False
        self._ad_press_on_button = False
        self._ad_press_on_close = False
        over_close = self._ad_pointer_over_close(event)
        inside = (
            0 <= event.x < max(1, self.ad_banner.winfo_width())
            and 0 <= event.y < max(1, self.ad_banner.winfo_height())
        )
        if was_pressed and press_close and over_close:
            # 点击关闭按钮：只关闭当前这次展示，不打开广告链接，不写任何配置/缓存。
            self._close_ad_current()
            return
        if was_pressed and inside and not press_close and not over_close:
            self._open_ad_url()
        self._ad_hover_close = over_close
        self._ad_hover_button = (not over_close) and self._ad_pointer_over_button(event)
        self._redraw_ad_overlays()
        self._schedule_ad_rotation()

    def _on_ad_focus_in(self, event):
        self._ad_focus = True
        self._cancel_ad_rotation()
        self._redraw_ad_overlays()

    def _on_ad_focus_out(self, event):
        self._ad_focus = False
        self._redraw_ad_overlays()
        self._schedule_ad_rotation()

    def _on_ad_key(self, event=None):
        self._open_ad_url()
        return "break"

    def _on_ad_close_key(self, event=None):
        if self._ad_mode == "image":
            self._close_ad_current()
        return "break"

    def _on_ad_close_click(self, event=None):
        # 文字回退广告的关闭按钮：只响应关闭，不触发打开链接。
        self._close_ad_current()
        return "break"

    def _close_ad_current(self):
        """关闭当前这一次广告展示：仅设置进程内内存标记并隐藏当前广告行。
        不写入 config.json、注册表、本地存储或缓存；下次启动/重新打开主窗口仍按正常策略展示。"""
        self._ad_closed = True
        self._hide_ad_rows()

    def _open_ad_url(self, event=None):
        url = self._ad_url
        if not url.startswith(("http://", "https://")):
            return
        try:
            webbrowser.open(url)
        except Exception:
            pass

    # --------------------------------------------------------------- 变量绑定
    def _bind_traces(self):
        self.source_var.trace_add("write", lambda *a: self._on_source_change())
        self.layout_var.trace_add("write", lambda *a: self._on_layout_change())
        self.fill_var.trace_add("write", lambda *a: self._on_layout_change())
        self.monitor_var.trace_add("write", lambda *a: self._on_monitor_change())
        self.window_var.trace_add("write", lambda *a: self._on_window_change())
        self.use_system_var.trace_add("write", lambda *a: self._on_audio_toggle())
        self.use_mic_var.trace_add("write", lambda *a: self._on_audio_toggle())
        self.system_device_var.trace_add("write", lambda *a: self._on_audio_device_change())
        self.mic_device_var.trace_add("write", lambda *a: self._on_audio_device_change())
        self.sys_gain_var.trace_add("write", lambda *a: self._on_gain_change())
        self.mic_gain_var.trace_add("write", lambda *a: self._on_gain_change())

    def _startup_apply(self):
        self._cleanup_stale_ai_cache()
        self._loading = True
        try:
            self.refresh_windows()
            self.refresh_audio_devices()
        finally:
            self._loading = False
        self._update_source_frames()
        self._update_layout_hint()
        self._update_preview_source()
        self._update_preview_info()
        self._update_hint()
        self._sync_control_states()
        self._update_record_buttons()
        self._update_gain_labels()
        self._init_tray()
        hidden_at_start = False
        if self._tray_ready and self.start_in_tray:
            try:
                self.root.withdraw()
                hidden_at_start = True
            except Exception:
                hidden_at_start = False
            with self._preview_lock:
                self._ui_hidden = hidden_at_start
        self._start_preview_thread()
        self._restart_monitor()
        threading.Thread(target=recorder.warmup_ffmpeg, name="ffmpeg-warmup", daemon=True).start()
        self._tick()
        if hidden_at_start:
            self.root.after(1000, self._tray_startup_notice)
        else:
            self.root.after(500, self._check_pending)
        self._schedule_save()
        self.root.after(1000, lambda: self._schedule_ad_fetch(force=True))

    # --------------------------------------------------------------- 辅助状态
    @staticmethod
    def _region_text(rect):
        if not rect:
            return "尚未框选区域"
        l, t, w, h = rect
        return "已选区域 %d×%d  @ (%d,%d)" % (w, h, l, t)

    def _monitor_index(self):
        label = self.monitor_var.get()
        idx = self._monitor_index_by_label.get(label)
        if idx is None:
            idx = 0
        if idx < 0 or idx >= len(self.monitors):
            idx = 0
        return idx

    def _fill_code(self):
        return FILL_CODES.get(self.fill_var.get(), "fill")

    def _selected_hwnd(self):
        if self.target_hwnd and winutil.exists(self.target_hwnd):
            return self.target_hwnd
        label = self.window_var.get()
        hwnd = self._window_label_to_hwnd.get(label) if hasattr(self, "_window_label_to_hwnd") else None
        if hwnd and winutil.exists(hwnd):
            return hwnd
        return None

    def _source_dict(self):
        kind = self.source_var.get()
        if kind == "fullscreen":
            return {"type": "fullscreen", "monitor": self._monitor_index()}
        if kind == "window":
            hwnd = self._selected_hwnd()
            if hwnd:
                return {"type": "window", "hwnd": int(hwnd)}
            return None
        if kind == "region":
            if self.region_rect:
                return {"type": "region", "rect": [int(v) for v in self.region_rect]}
            return None
        return None

    def _placeholder_text(self):
        kind = self.source_var.get()
        if kind == "window":
            return "请选择或点选要录制的窗口"
        if kind == "region":
            return "请点击“框选区域”，在屏幕上拖动选择范围"
        if kind == "fullscreen":
            return "正在获取全屏预览截图…"
        return "请选择录制画面"

    def _update_source_frames(self):
        for frame in (self.full_frame, self.win_frame, self.region_frame):
            frame.pack_forget()
        kind = self.source_var.get()
        if kind == "fullscreen":
            self.full_frame.pack(fill="x")
        elif kind == "window":
            self.win_frame.pack(fill="x")
        elif kind == "region":
            self.region_frame.pack(fill="x")

    def _update_layout_hint(self):
        layout = self.layout_var.get()
        fill = self._fill_code()
        if layout == "landscape":
            text = "横屏成片保持原始比例，不需要构图。"
        elif layout == "portrait":
            if fill == "fill":
                text = "竖屏 9:16：铺满裁剪；在右侧预览上拖动可调整取景位置。"
            else:
                text = "竖屏 9:16：完整留边；画面等比缩放，不足部分补黑边。"
        else:
            text = "同步双份：横屏保持原比例；竖屏按右侧预览构图导出。"
        self._layout_hint_var.set(text)

    # ------------------------------------------------------------- 窗口列表
    def refresh_windows(self, select_hwnd=None):
        prev = self._loading
        self._loading = True
        try:
            try:
                wins = winutil.enum_windows(exclude_pid=os.getpid())
            except Exception:
                wins = []
            labels = []
            mapping = {}
            used = {}
            for hwnd, title, rect in wins:
                tt = " ".join((title or "").split())[:60]
                label = "%s  ·  %d×%d" % (tt, rect[2] - rect[0], rect[3] - rect[1])
                base = label
                n = used.get(base, 0)
                if n:
                    label = "%s  #%d" % (base, n + 1)
                used[base] = n + 1
                labels.append(label)
                mapping[label] = hwnd
            self._window_label_to_hwnd = mapping
            self.window_combo["values"] = labels
            target = select_hwnd if select_hwnd is not None else self.target_hwnd
            if target and winutil.exists(target):
                chosen = None
                for label, hwnd in mapping.items():
                    if hwnd == target:
                        chosen = label
                        break
                if chosen is None:
                    title = winutil.get_title(target) or self.target_title or "目标窗口"
                    chosen = "%s  ·  不可见或已最小化" % (" ".join(title.split())[:50])
                    self.window_combo["values"] = list(labels) + [chosen]
                    mapping[chosen] = target
                    self._window_label_to_hwnd = mapping
                self.target_hwnd = target
                self.target_title = winutil.get_title(target) or self.target_title
                self.window_var.set(chosen)
            else:
                self.target_hwnd = None
                self.target_title = ""
                self.window_var.set("")
        finally:
            self._loading = prev
        if not prev:
            self._update_preview_source()
            self._update_preview_info()
            self._update_hint()
            self._sync_control_states()

    def _on_window_change(self):
        if self._loading:
            return
        label = self.window_var.get()
        hwnd = getattr(self, "_window_label_to_hwnd", {}).get(label)
        if hwnd:
            self.target_hwnd = hwnd
            self.target_title = winutil.get_title(hwnd)
        self._update_preview_source()
        self._update_preview_info()
        self._update_hint()
        self._sync_control_states()

    def _set_window_target(self, hwnd, title=None, switch_mode=True):
        if not hwnd or not winutil.exists(hwnd):
            return
        title = title or winutil.get_title(hwnd)
        rect = winutil.get_rect(hwnd) or (0, 0, 1, 1)
        label = "%s  ·  %d×%d" % (" ".join((title or "窗口").split())[:60], rect[2] - rect[0], rect[3] - rect[1])
        mapping = getattr(self, "_window_label_to_hwnd", {})
        mapping[label] = hwnd
        self._window_label_to_hwnd = mapping
        values = list(self.window_combo["values"] or ())
        if label not in values:
            values.insert(0, label)
            self.window_combo["values"] = values
        self.target_hwnd = hwnd
        self.target_title = title
        prev = self._loading
        self._loading = True
        try:
            self.window_var.set(label)
            if switch_mode:
                self.source_var.set("window")
        finally:
            self._loading = prev
        self._update_source_frames()
        self._update_preview_source()
        self._update_preview_info()
        self._update_hint()
        self._sync_control_states()
        self._schedule_save()

    # ------------------------------------------------------------- 音频设备
    def refresh_audio_devices(self):
        prev = self._loading
        self._loading = True
        try:
            try:
                loops = recorder.list_loopback_devices()
            except Exception:
                loops = []
            try:
                mics = recorder.list_mic_devices()
            except Exception:
                mics = []
            self.system_combo["values"] = loops
            self.mic_combo["values"] = mics
            cur_sys = self.system_device_var.get()
            cur_mic = self.mic_device_var.get()
            candidates_sys = [cur_sys, recorder.default_loopback_name() or "", loops[0] if loops else ""]
            candidates_mic = [cur_mic, recorder.default_mic_name() or "", mics[0] if mics else ""]
            sys_pick = next((c for c in candidates_sys if c and c in loops), "")
            mic_pick = next((c for c in candidates_mic if c and c in mics), "")
            self.system_device_var.set(sys_pick)
            self.mic_device_var.set(mic_pick)
        finally:
            self._loading = prev
        if not prev:
            self._sync_control_states()
            self._restart_monitor()
            self._schedule_save()

    def _on_audio_toggle(self):
        if self._loading:
            return
        if not self.use_system_var.get():
            with self._levels_lock:
                self._levels["system"] = 0.0
        if not self.use_mic_var.get():
            with self._levels_lock:
                self._levels["mic"] = 0.0
        self._sync_control_states()
        self._restart_monitor()
        self._schedule_save()

    def _on_audio_device_change(self):
        if self._loading:
            return
        self._restart_monitor()
        self._schedule_save()

    def _on_gain_change(self):
        self._update_gain_labels()
        self._schedule_save()

    def _update_gain_labels(self):
        try:
            self.sys_gain_label_var.set("%d%%" % int(round(float(self.sys_gain_var.get()))))
            self.mic_gain_label_var.set("%d%%" % int(round(float(self.mic_gain_var.get()))))
        except Exception:
            pass

    def _stop_monitor(self):
        m = getattr(self, "_monitor", None)
        self._monitor = None
        if m is None:
            return True
        try:
            return bool(m.stop())
        except Exception:
            return True

    def _restart_monitor(self):
        self._stop_monitor()
        if self._closing or self.recording or self._stopping or self._countdown_active or self._ui_hidden:
            return
        if not self.level_monitor_enabled:
            return
        if not (self.use_system_var.get() or self.use_mic_var.get()):
            return
        try:
            m = recorder.AudioMonitor(
                self.use_system_var.get(),
                self.use_mic_var.get(),
                self.system_device_var.get(),
                self.mic_device_var.get(),
                self._on_monitor_levels,
                lambda msg: self._event_q.put(msg),
            )
            self._monitor = m
            m.start()
        except Exception:
            self._monitor = None

    def _on_monitor_levels(self, levels):
        with self._levels_lock:
            self._levels.update(levels)

    def _on_event(self, msg):
        if not msg:
            return
        msg = str(msg)
        self._flash_status(msg, 5)
        if self._tray_ready and not self._main_window_visible():
            now = time.monotonic()
            key = msg[:60]
            if now - self._notify_times.get(key, 0.0) > 15.0:
                self._notify_times[key] = now
                self._tray_notify("录制提示", msg, "warning")

    # ------------------------------------------------------------ 托盘/后台
    def _init_tray(self):
        if self._tray is not None:
            return self._tray_ready
        try:
            icon_path = resource_path(os.path.join("assets", "icon.ico"))
            t = tray.TrayIcon(
                icon_path,
                state_getter=self._tray_state,
                action_callback=self._tray_actions.put,
            )
            ok = t.start(3.0)
            self._tray = t
            self._tray_ready = bool(ok)
        except Exception:
            self._tray = None
            self._tray_ready = False
        return self._tray_ready

    def _tray_state(self):
        paused = False
        try:
            if getattr(self, "recorder", None) is not None:
                paused = bool(self.recorder.paused)
        except Exception:
            paused = False
        ai_busy = bool(getattr(self, "_ai_busy", False))
        return {
            "recording": bool(self.recording),
            "paused": paused,
            "countdown": bool(self._countdown_active),
            "busy": bool(
                self._stopping
                or getattr(self, "_recovering", False)
                or ai_busy
            ),
            "subtitle_busy": ai_busy,
            "can_subtitle": bool(
                getattr(self, "_ai_mic_path", None)
                and getattr(self, "_result_paths", None)
                and not ai_busy
                and not self.recording
                and not self._stopping
                and not self._countdown_active
                and not self._closing
            ),
        }

    def _tray_notify(self, title, text, level="info"):
        t = self._tray
        if not self._tray_ready or t is None:
            return False
        try:
            return bool(t.notify(title, text, level))
        except Exception:
            return False

    def _notify_if_hidden(self, title, text, level="info"):
        if not self._main_window_visible():
            return self._tray_notify(title, text, level)
        return False

    def _main_window_visible(self):
        try:
            return self.root.state() in ("normal", "zoomed") and bool(self.root.winfo_viewable())
        except Exception:
            return False

    def _alert(self, title, text, level="warning", force_dialog=False):
        """主窗口在托盘里时用通知，避免弹窗抢焦点。"""
        if not force_dialog and self._tray_ready and not self._main_window_visible():
            self._tray_notify(title, text + "\n左键托盘图标可显示主窗口。", level)
            return
        fn = messagebox.showerror if level == "error" else messagebox.showwarning
        self._dialog(fn, title, text, parent=self.root)

    def _hide_main_to_tray(self, notice=True):
        try:
            was_visible = self._main_window_visible()
            self.root.withdraw()
        except Exception:
            was_visible = False
        with self._preview_lock:
            self._ui_hidden = True
        self._stop_monitor()
        if notice and was_visible and not self._tray_hide_notice_shown:
            self._tray_hide_notice_shown = True
            self._tray_notify("录屏工作台", "已收起到托盘。右键托盘图标可停止录制或退出。", "info")

    def _show_main_window(self):
        if self._closing:
            return
        try:
            with self._preview_lock:
                self._ui_hidden = False
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
        except Exception:
            pass
        self._minimized_by_app = False
        self._main_was_visible = False
        self._ws_was_visible = False
        self._restart_monitor()
        self._update_preview_source()
        self._update_preview_info()
        self._update_hint()
        self._sync_control_states()
        # 重新打开主窗口属于新的一次展示：清除内存里的“已关闭”标记，按正常策略重新拉取展示广告。
        self._ad_closed = False
        self._schedule_ad_fetch(force=True)
        if not self._pending_checked:
            self.root.after(400, self._check_pending)

    def _handle_tray_action(self, action):
        if self._closing and action != "exit":
            return
        if action == "show":
            self._show_main_window()
        elif action == "toggle_record":
            self._tray_toggle_record()
        elif action == "toggle_pause":
            if self.recording and not self._stopping:
                self.toggle_pause()
        elif action == "open_output":
            self.open_output_dir()
        elif action == "make_subtitles":
            self._generate_subtitles()
        elif action == "exit":
            self._exit_from_tray()

    def _tray_toggle_record(self):
        if self._closing:
            return
        if self._countdown_active:
            self._cancel_countdown()
            return
        if self.recording:
            if not self._stopping:
                self._stop_recording()
            return
        if self._stopping:
            return
        self._start_flow()

    def _exit_from_tray(self):
        if self._closing:
            return
        try:
            self._close_settings()
        except Exception:
            pass
        if self._countdown_active:
            self._cancel_countdown()
        if self.recording or self._stopping:
            self._closing = True
            if self.recording and not self._stopping:
                self._stop_recording()
            return
        self._finish_close()

    def _tray_startup_notice(self):
        if self._closing or not self._tray_ready:
            return
        if not self._ui_hidden:
            return
        self._tray_notify(
            "录屏工作台",
            "已在后台运行。左键托盘图标显示主窗口，右键可开始、停止或暂停录制。",
            "info",
        )

    # --------------------------------------------------------- 预览与构图
    def _start_preview_thread(self):
        self._preview_thread = threading.Thread(target=self._preview_loop, name="preview", daemon=True)
        self._preview_thread.start()

    def _preview_loop(self):
        grabber = None
        current_key = None
        while not self._preview_stop.is_set():
            with self._preview_lock:
                source = dict(self._preview_source) if self._preview_source else None
                paused = self._preview_paused or self._ui_hidden
                gen = self._preview_gen
            if source is None or paused:
                if grabber is not None:
                    grabber.close()
                    grabber = None
                    current_key = None
                self._preview_stop.wait(0.12)
                continue
            key = repr(source)
            if grabber is None or key != current_key:
                if grabber is not None:
                    grabber.close()
                try:
                    grabber = recorder.SourceGrabber(source)
                except Exception:
                    grabber = None
                current_key = key
            frame = grabber.grab() if grabber is not None else None
            with self._preview_lock:
                if gen == self._preview_gen:
                    if frame is not None:
                        self._preview_frame = frame
                        self._preview_seq += 1
                        self._preview_err = None
                    else:
                        self._preview_err = "目标窗口不可见（可能已最小化或关闭）"
            self._preview_stop.wait(0.16)
        if grabber is not None:
            grabber.close()

    def _set_worker_source(self, source):
        """返回来源是否发生变化。"""
        key = repr(source) if source else None
        with self._preview_lock:
            if key == self._preview_source_key:
                return False
            self._preview_source = dict(source) if source else None
            self._preview_source_key = key
            self._preview_gen += 1
            self._preview_frame = None
            self._preview_err = None
            self._preview_seq += 1
        return True

    def _clear_preview(self, msg):
        self._preview_last_frame = None
        self._preview_drag_info = None
        self._show_message(msg, clear_frame=False)

    def _show_message(self, text, clear_frame=True):
        if clear_frame:
            self._preview_last_frame = None
        self._preview_drag_info = None
        try:
            c = self.preview_canvas
            c.itemconfigure(self._preview_img_item, state="hidden")
            c.itemconfigure(self._preview_border_item, state="hidden")
            c.itemconfigure(self._preview_msg_item, text=text, state="normal")
        except Exception:
            pass

    def _update_preview_source(self):
        if self.recording or self._stopping:
            return
        kind = self.source_var.get()
        self._err_shown = False
        self._prev_drawn_seq = -1
        if kind == "fullscreen":
            self._fullscreen_snapshot = None
            self._set_worker_source(None)
            self._clear_preview(self._placeholder_text())
            self.root.after(30, self._refresh_fullscreen_preview)
            return
        self._fullscreen_snapshot = None
        source = self._source_dict()
        changed = self._set_worker_source(source)
        if changed or self._preview_last_frame is None:
            self._clear_preview(self._placeholder_text())

    def _refresh_fullscreen_preview(self):
        if self.recording or self._stopping or self._countdown_active:
            return
        if self.source_var.get() != "fullscreen":
            return
        source = self._source_dict()
        if source is None:
            return
        root = self.root
        if root.state() != "normal":
            return
        ws = self._workspace
        ws_visible = False
        ws_fullscreen = False
        if ws is not None and ws.winfo_exists():
            try:
                ws_visible = ws.state() in ("normal", "zoomed")
                ws_fullscreen = bool(self._ws_fullscreen)
            except Exception:
                ws_visible = False
        frame = None
        try:
            try:
                root.withdraw()
                if ws_visible:
                    ws.withdraw()
                root.update_idletasks()
                time.sleep(0.22)
                grabber = recorder.SourceGrabber(source)
                try:
                    frame = grabber.grab()
                finally:
                    grabber.close()
            finally:
                root.deiconify()
                root.lift()
                if ws_visible:
                    try:
                        ws.deiconify()
                        if ws_fullscreen:
                            ws.attributes("-fullscreen", True)
                    except Exception:
                        pass
                root.update_idletasks()
        except Exception:
            frame = None
        if frame is not None:
            self._fullscreen_snapshot = frame
            self._draw_preview(frame)
        else:
            self._show_message("无法获取全屏预览，请点击“重新截图”")

    def _render_preview_image(self, frame):
        layout = self.layout_var.get()
        fill = self._fill_code()
        src_h, src_w = frame.shape[:2]
        if layout == "landscape":
            max_w = PREVIEW_W - 2 * PREVIEW_MARGIN
            max_h = PREVIEW_H - 2 * PREVIEW_MARGIN
            scale = min(max_w / float(src_w), max_h / float(src_h))
            dw = max(1, int(round(src_w * scale)))
            dh = max(1, int(round(src_h * scale)))
            img = Image.fromarray(frame).resize((dw, dh), Image.LANCZOS)
            x0 = (PREVIEW_W - dw) // 2
            y0 = (PREVIEW_H - dh) // 2
            self._preview_drag_info = None
            return img, x0, y0, dw, dh
        dh = PREVIEW_H - 2 * PREVIEW_MARGIN
        dw = int(round(dh * 9.0 / 16.0))
        x0 = (PREVIEW_W - dw) // 2
        y0 = PREVIEW_MARGIN
        if fill == "fill":
            x, y, cw, ch = recorder.crop_rect_for(src_w, src_h, self.crop_pos)
            cropped = frame[y : y + ch, x : x + cw]
            img = Image.fromarray(cropped).resize((dw, dh), Image.LANCZOS)
            self._preview_drag_info = (x0, y0, dw, dh, x, y, cw, ch, src_w, src_h)
        else:
            img = Image.new("RGB", (dw, dh), (0, 0, 0))
            scale = min(dw / float(src_w), dh / float(src_h))
            w2 = max(1, int(round(src_w * scale)))
            h2 = max(1, int(round(src_h * scale)))
            inner = Image.fromarray(frame).resize((w2, h2), Image.LANCZOS)
            img.paste(inner, ((dw - w2) // 2, (dh - h2) // 2))
            self._preview_drag_info = None
        return img, x0, y0, dw, dh

    def _draw_preview(self, frame):
        if frame is None:
            return
        try:
            img, x0, y0, dw, dh = self._render_preview_image(frame)
        except Exception:
            self._show_message("无法渲染预览")
            return
        try:
            photo = ImageTk.PhotoImage(img)
        except Exception:
            self._show_message("无法显示预览")
            return
        self._preview_photo = photo
        self._preview_last_frame = frame
        c = self.preview_canvas
        try:
            c.itemconfigure(self._preview_img_item, image=photo, state="normal")
            c.coords(self._preview_img_item, x0 + dw // 2, y0 + dh // 2)
            c.itemconfigure(self._preview_border_item, state="normal")
            c.coords(self._preview_border_item, x0 - 1, y0 - 1, x0 + dw + 1, y0 + dh + 1)
            c.itemconfigure(self._preview_msg_item, state="hidden")
        except Exception:
            pass
        self._update_preview_cursor()

    def _update_preview_cursor(self):
        draggable = (
            not self.recording
            and self.layout_var.get() != "landscape"
            and self._fill_code() == "fill"
            and self._preview_drag_info is not None
        )
        try:
            self.preview_canvas.configure(cursor="fleur" if draggable else "")
        except Exception:
            pass

    def _on_preview_press(self, event):
        if self.recording or self._stopping:
            return
        if self.layout_var.get() == "landscape" or self._fill_code() != "fill":
            return
        if self._preview_drag_info is None:
            return
        self._drag_origin = (event.x_root, event.y_root)
        self._drag_start_info = self._preview_drag_info

    def _on_preview_drag(self, event):
        if self._drag_origin is None or self._drag_start_info is None:
            return
        x0, y0, dw, dh, x, y, cw, ch, sw, sh = self._drag_start_info
        dx = event.x_root - self._drag_origin[0]
        dy = event.y_root - self._drag_origin[1]
        new_x = x - dx * (cw / float(dw))
        new_y = y - dy * (ch / float(dh))
        max_x = max(0, sw - cw)
        max_y = max(0, sh - ch)
        pos_x = max(0.0, min(1.0, new_x / max_x)) if max_x > 0 else self.crop_pos[0]
        pos_y = max(0.0, min(1.0, new_y / max_y)) if max_y > 0 else self.crop_pos[1]
        if pos_x != self.crop_pos[0] or pos_y != self.crop_pos[1]:
            self.crop_pos = [pos_x, pos_y]
            frame = self._preview_last_frame
            if frame is not None:
                self._draw_preview(frame)
                self._schedule_save()

    def _on_preview_release(self, event):
        self._drag_origin = None
        self._drag_start_info = None

    def reset_crop(self):
        self.crop_pos = [0.5, 0.5]
        frame = self._preview_last_frame
        if frame is not None:
            self._draw_preview(frame)
        self._schedule_save()

    def _on_layout_change(self):
        if self._loading:
            return
        self._update_layout_hint()
        frame = self._preview_last_frame
        if frame is None and self.source_var.get() == "fullscreen":
            frame = self._fullscreen_snapshot
        if frame is not None and not self.recording:
            self._draw_preview(frame)
        else:
            self._show_message(self._placeholder_text() if self.source_var.get() != "fullscreen" else "正在获取全屏预览截图…")
        self._update_preview_info()
        self._update_hint()
        self._sync_control_states()
        self._schedule_save()

    def _on_source_change(self):
        if self._loading:
            return
        self._update_source_frames()
        self._update_preview_source()
        self._update_preview_info()
        self._update_hint()
        self._sync_control_states()
        self._schedule_save()

    def _on_monitor_change(self):
        if self._loading:
            return
        if self.source_var.get() == "fullscreen":
            self._update_preview_source()
            self._update_preview_info()
        self._schedule_save()

    def _update_preview_from_worker(self):
        if self.source_var.get() == "fullscreen":
            return
        if self.recording or self._stopping:
            return
        with self._preview_lock:
            seq = self._preview_seq
            frame = self._preview_frame
            err = self._preview_err
        if seq != self._prev_drawn_seq and frame is not None:
            self._prev_drawn_seq = seq
            self._err_shown = False
            self._draw_preview(frame)
        elif err and not self._err_shown:
            self._err_shown = True
            self._show_message(err)

    def _update_preview_info(self):
        kind = self.source_var.get()
        if kind == "fullscreen":
            label = self.monitor_var.get() or "全屏"
            head = "预览：%s · 静态截图" % label
        elif kind == "window":
            hwnd = self._selected_hwnd()
            if not hwnd:
                head = "预览：请选择或点选窗口"
            elif not winutil.exists(hwnd) or winutil.is_minimized(hwnd):
                head = "预览：目标窗口不可见"
            else:
                rect = winutil.get_rect(hwnd)
                title = winutil.get_title(hwnd) or self.target_title or "窗口"
                short = title if len(title) <= 36 else title[:34] + "…"
                dims = ("%d×%d" % (rect[2] - rect[0], rect[3] - rect[1])) if rect else "?"
                head = "预览：窗口「%s」（%s）" % (short, dims)
        elif kind == "region":
            if not self.region_rect:
                head = "预览：尚未框选区域"
            else:
                l, t, w, h = self.region_rect
                head = "预览：区域 %d×%d @ (%d,%d)" % (w, h, l, t)
        else:
            head = ""
        layout = self.layout_var.get()
        fill_text = "铺满裁剪" if self._fill_code() == "fill" else "完整留边"
        if layout == "portrait":
            out = "成片：竖屏 1080×1920（%s）" % fill_text
        elif layout == "landscape":
            out = "成片：横屏原比例"
        else:
            out = "成片：横屏原比例 + 竖屏 1080×1920（%s）" % fill_text
        self.preview_info_var.set("%s  →  %s" % (head, out))

    def _update_hint(self):
        parts = []
        if self.recording:
            parts.append("正在录制")
            if self.hotkeys_enabled:
                parts.append("F9 停止、F10 暂停/继续。")
            elif self._tray_ready:
                parts.append("可从托盘菜单停止、暂停或显示主窗口。")
            if self._main_window_visible():
                parts.append("本窗口当前可见，请移开或最小化，避免进入画面。")
        else:
            layout = self.layout_var.get()
            if layout == "landscape":
                parts.append("横屏成片保持原比例。")
            elif self._fill_code() == "fill":
                parts.append("在右侧预览上拖动，可调整竖屏取景位置；预览框就是最终竖屏画面。")
            else:
                parts.append("完整留边：画面等比缩放，不足部分补黑边。")
            if self.source_var.get() == "window":
                hwnd = self._selected_hwnd()
                if hwnd and winutil.exists(hwnd) and not winutil.is_minimized(hwnd) and not winutil.is_foreground(hwnd):
                    parts.append("目标窗口不在前台，可能被其他窗口遮挡；录制前请点到目标窗口。")
            if self.minimize_on_start:
                if self._tray_ready:
                    parts.append("开始录制后主窗口会收进托盘；右键托盘图标可停止/暂停或显示主窗口。")
                elif self.hotkeys_enabled:
                    parts.append("开始录制后本程序会自动最小化，按 F9 停止、F10 暂停。")
                else:
                    parts.append("开始录制后本程序会自动最小化；从任务栏恢复本窗口可停止。")
            else:
                parts.append("开始录制后主窗口不会自动隐藏，请移开或最小化本窗口，避免进入画面。")
            if self._ai_mic_path:
                parts.append("可点“生成字幕（AI）”，用模型装载器的 ASR 生成字幕。")
            if self.hotkeys_enabled:
                parts.append("全局热键：F9 开始/停止，F10 暂停/继续。")
        self.hint_var.set(" ".join(parts))

    # -------------------------------------------------------------- 区域/窗口选择器
    def _close_selectors(self):
        for attr in ("_selector_overlay",):
            win = getattr(self, attr, None)
            if win is not None:
                try:
                    win.destroy()
                except Exception:
                    pass
            setattr(self, attr, None)
        self._selector_canvas = None
        self._selector_kind = None
        self._selector_hwnd = None
        self._selector_title = ""
        self._selector_hl = None
        self._selector_drag = None

    def _make_selector_overlay(self, alpha=0.28):
        self._close_selectors()
        idx = 1 if len(self.monitors) > 1 else 0
        m = self.monitors[idx] if idx < len(self.monitors) else self.monitors[0]
        top = tk.Toplevel(self.root)
        top.overrideredirect(True)
        top.attributes("-topmost", True)
        top.attributes("-alpha", alpha)
        top.configure(bg="#000000")
        left, top_y = int(m["left"]), int(m["top"])
        width, height = int(m["width"]), int(m["height"])
        try:
            top.geometry("%dx%d+%d+%d" % (width, height, left, top_y))
        except Exception:
            top.geometry("%dx%d+0+0" % (width, height))
        canvas = tk.Canvas(top, bg="#000000", highlightthickness=0, cursor="crosshair")
        canvas.pack(fill="both", expand=True)
        self._selector_overlay = top
        self._selector_canvas = canvas
        self._selector_origin = (left, top_y)
        top.update_idletasks()
        try:
            top.focus_force()
        except Exception:
            pass
        return top, canvas, (left, top_y, width, height)

    def pick_window(self):
        if self.recording or self._stopping or self._countdown_active or self._closing:
            return
        if self._settings_win is not None:
            return
        top, canvas, (ox, oy, ow, oh) = self._make_selector_overlay(0.28)
        self._selector_kind = "window"
        self._selector_hwnd = None
        canvas.create_text(
            ow // 2,
            32,
            text="点击选择要录制的窗口 · Esc 取消",
            fill="white",
            font=(FONT, 14, "bold"),
            tags="tip",
        )

        def on_motion(event):
            hx, hy = event.x_root, event.y_root
            hit = winutil.window_at_point(hx, hy, exclude_pid=os.getpid())
            if self._selector_hl is not None:
                try:
                    canvas.delete(self._selector_hl)
                except Exception:
                    pass
                self._selector_hl = None
            if not hit:
                self._selector_hwnd = None
                return
            hwnd, title, rect = hit
            self._selector_hwnd = hwnd
            self._selector_title = title
            x1, y1, x2, y2 = rect
            self._selector_hl = canvas.create_rectangle(
                x1 - ox, y1 - oy, x2 - ox, y2 - oy, outline=ACCENT, width=4
            )
            canvas.delete("hitlabel")
            ty = max(8, y1 - oy - 26)
            canvas.create_text(
                x1 - ox + 2,
                ty,
                text=title[:80],
                anchor="w",
                fill="#ffffff",
                font=(FONT, 10),
                tags="hitlabel",
            )

        def on_click(event):
            hwnd = self._selector_hwnd
            title = self._selector_title
            if not hwnd:
                return
            self._close_selectors()
            self._set_window_target(hwnd, title)
            self._flash_status("已锁定录制目标：%s" % (" ".join(title.split())[:50]), 4)

        def on_cancel(event=None):
            self._close_selectors()

        canvas.bind("<Motion>", on_motion)
        canvas.bind("<Button-1>", on_click)
        top.bind("<Escape>", on_cancel)
        top.bind("<Button-3>", on_cancel)
        top.protocol("WM_DELETE_WINDOW", on_cancel)

    def select_region(self):
        if self.recording or self._stopping or self._countdown_active or self._closing:
            return
        if self._settings_win is not None:
            return
        top, canvas, (ox, oy, ow, oh) = self._make_selector_overlay(0.22)
        self._selector_kind = "region"
        self._selector_drag = None
        canvas.create_text(
            ow // 2,
            32,
            text="拖动选择录制区域 · Esc 取消",
            fill="white",
            font=(FONT, 14, "bold"),
            tags="tip",
        )

        def on_press(event):
            self._selector_drag = (event.x_root, event.y_root, None)
            self._selector_drag = (event.x_root, event.y_root, canvas.create_rectangle(
                event.x - ox, event.y - oy, event.x - ox, event.y - oy,
                outline=ACCENT, width=3
            ))

        def on_motion(event):
            drag = self._selector_drag
            if not drag:
                return
            x1, y1, rid = drag
            x2, y2 = event.x_root, event.y_root
            canvas.coords(rid, x1 - ox, y1 - oy, x2 - ox, y2 - oy)
            canvas.delete("dimlabel")
            w = abs(x2 - x1)
            h = abs(y2 - y1)
            canvas.create_text(
                min(x1, x2) - ox + 4,
                max(0, min(y1, y2) - oy - 22),
                text="%d×%d" % (w, h),
                anchor="w",
                fill="#ffffff",
                font=(FONT, 11, "bold"),
                tags="dimlabel",
            )

        def on_release(event):
            drag = self._selector_drag
            if not drag:
                return
            x1, y1, rid = drag
            x2, y2 = event.x_root, event.y_root
            left = min(x1, x2)
            top_y = min(y1, y2)
            w = abs(x2 - x1)
            h = abs(y2 - y1)
            if w < 30 or h < 30:
                self._close_selectors()
                self._flash_status("区域太小，已取消", 3)
                return
            self._close_selectors()
            self.region_rect = [int(left), int(top_y), int(w), int(h)]
            self.region_var.set(self._region_text(self.region_rect))
            prev = self._loading
            self._loading = True
            try:
                self.source_var.set("region")
            finally:
                self._loading = prev
            self._update_source_frames()
            self._update_preview_source()
            self._update_preview_info()
            self._update_hint()
            self._sync_control_states()
            self._schedule_save()
            self._flash_status("已选择录制区域：%d×%d" % (w, h), 4)

        def on_cancel(event=None):
            self._close_selectors()

        canvas.bind("<ButtonPress-1>", on_press)
        canvas.bind("<B1-Motion>", on_motion)
        canvas.bind("<ButtonRelease-1>", on_release)
        top.bind("<Escape>", on_cancel)
        top.bind("<Button-3>", on_cancel)
        top.protocol("WM_DELETE_WINDOW", on_cancel)

    # ---------------------------------------------------------------- 工作区
    def toggle_workspace(self):
        if self._workspace is not None and self._workspace.winfo_exists():
            try:
                state = self._workspace.state()
            except Exception:
                state = "withdrawn"
            if state in ("normal", "zoomed"):
                self._workspace.withdraw()
            else:
                self._workspace.deiconify()
                self._workspace.lift()
            return
        self._create_workspace()

    def _create_workspace(self):
        win = tk.Toplevel(self.root)
        self._workspace = win
        win.title("录屏工作区")
        win.configure(bg=BG)
        self._center_window(win, 900, 600)
        win.minsize(700, 440)
        try:
            win.iconbitmap(resource_path(os.path.join("assets", "icon.ico")))
        except Exception:
            pass
        win.protocol("WM_DELETE_WINDOW", self._hide_workspace)
        win.bind("<F11>", self._toggle_workspace_fullscreen)
        win.bind("<Escape>", self._workspace_escape)

        head = tk.Frame(win, bg=BG)
        head.pack(fill="x", padx=16, pady=(14, 6))
        tk.Label(head, text="工作区", bg=BG, fg=TEXT, font=(FONT, 14, "bold")).pack(side="left")
        tk.Label(
            head,
            text="独立窗口，可单独显示；F11 全屏 / 退出全屏",
            bg=BG,
            fg=SUB,
            font=(FONT, 9),
        ).pack(side="left", padx=(12, 0), pady=(4, 0))
        tk.Label(
            win,
            text="把 HTML / 图片 / 文件拖到这里，或点击“选择文件载入”；在系统默认程序中打开后，会自动把新窗口锁定为录制目标。",
            bg=BG,
            fg=SUB,
            font=(FONT, 9),
            wraplength=840,
            justify="left",
        ).pack(anchor="w", padx=16, pady=(0, 8))

        list_frame = tk.Frame(win, bg=BG_SOFT, highlightthickness=1, highlightbackground=BORDER)
        list_frame.pack(fill="both", expand=True, padx=16, pady=(0, 8))
        sb = tk.Scrollbar(list_frame, orient="vertical")
        sb.pack(side="right", fill="y")
        lb = tk.Listbox(
            list_frame,
            bg=BG_SOFT,
            fg=TEXT,
            selectbackground=ACCENT,
            selectforeground=BG,
            highlightthickness=0,
            activestyle="none",
            font=(FONT, 10),
            yscrollcommand=sb.set,
        )
        lb.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
        sb.configure(command=lb.yview)
        self._ws_listbox = lb
        lb.bind("<<ListboxSelect>>", self._on_workspace_select)
        if HAS_DND and DND_READY:
            for drop_widget in (win, lb):
                if hasattr(drop_widget, "drop_target_register"):
                    try:
                        drop_widget.drop_target_register(DND_FILES)
                        drop_widget.dnd_bind("<<Drop>>", self._on_workspace_drop)
                    except Exception:
                        pass
        self._refresh_workspace_list()

        self._ws_status_var = tk.StringVar(value="")
        tk.Label(
            win,
            textvariable=self._ws_status_var,
            bg=BG,
            fg=SUB,
            font=(FONT, 9),
            anchor="w",
            justify="left",
            wraplength=840,
        ).pack(fill="x", padx=16, pady=(0, 8))

        btn_row = tk.Frame(win, bg=BG)
        btn_row.pack(fill="x", padx=16, pady=(0, 14))
        ttk.Button(
            btn_row, text="选择文件载入", style="Dark.TButton", command=self._choose_workspace_files
        ).pack(side="left")
        ttk.Button(
            btn_row, text="重新打开选中", style="Dark.TButton", command=self._reopen_workspace_file
        ).pack(side="left", padx=(8, 0))
        ttk.Button(btn_row, text="隐藏窗口", style="Dark.TButton", command=self._hide_workspace).pack(
            side="right"
        )

    def _on_workspace_drop(self, event):
        try:
            paths = self.root.tk.splitlist(event.data)
        except Exception:
            paths = [event.data]
        files = [os.path.abspath(p) for p in paths if os.path.isfile(p)]
        if files:
            self._open_files(files)
        elif self._ws_status_var is not None:
            self._ws_status_var.set("未识别到文件（请拖入文件而不是文件夹）")
        return event.action if hasattr(event, "action") else "copy"

    def _on_workspace_select(self, event=None):
        if self._ws_listbox is None or self._ws_status_var is None:
            return
        sel = self._ws_listbox.curselection()
        if not sel:
            return
        try:
            self._ws_status_var.set(self._workspace_files[sel[0]])
        except Exception:
            pass

    def _refresh_workspace_list(self):
        lb = self._ws_listbox
        if lb is None:
            return
        try:
            lb.delete(0, "end")
            for path in self._workspace_files:
                lb.insert("end", os.path.basename(path))
        except Exception:
            pass

    def _add_workspace_file(self, path):
        path = os.path.abspath(path)
        if path in self._workspace_files:
            self._workspace_files.remove(path)
        self._workspace_files.insert(0, path)
        self._refresh_workspace_list()

    def _choose_workspace_files(self):
        if self._workspace is None:
            return
        paths = self._dialog(
            filedialog.askopenfilenames,
            parent=self._workspace,
            title="选择要载入的页面 / 文件",
            filetypes=[("所有文件", "*.*")],
        )
        if paths:
            self._open_files(list(paths))

    def _reopen_workspace_file(self):
        if self._ws_listbox is None:
            return
        sel = self._ws_listbox.curselection()
        if not sel:
            self._set_ws_status("请先在列表里选中一个已载入的文件")
            return
        try:
            path = self._workspace_files[sel[0]]
        except Exception:
            return
        self._open_files([path])

    def _set_ws_status(self, text):
        if self._ws_status_var is not None:
            self._ws_status_var.set(text)

    def _open_files(self, paths):
        paths = [os.path.abspath(p) for p in paths if os.path.isfile(p)]
        if not paths:
            return
        for p in paths:
            self._add_workspace_file(p)
        try:
            before = {w[0] for w in winutil.enum_windows(include_minimized=True, exclude_pid=os.getpid())}
        except Exception:
            before = set()
        for p in paths:
            try:
                os.startfile(p)
            except Exception as e:
                self._set_ws_status("打开失败：%s（%s）" % (p, e))
                self._flash_status("打开文件失败：%s" % e, 5)
        last = paths[-1]
        self._pending_open = {
            "before": before,
            "stems": [os.path.splitext(os.path.basename(p))[0].lower() for p in paths],
            "ext": os.path.splitext(last)[1].lower(),
            "deadline": time.monotonic() + 5.0,
        }
        self._set_ws_status("已打开，正在等待新窗口出现…")
        if self._open_after is not None:
            try:
                self.root.after_cancel(self._open_after)
            except Exception:
                pass
        self._open_after = self.root.after(200, self._poll_new_window)

    def _poll_new_window(self):
        self._open_after = None
        pending = self._pending_open
        if not pending:
            return
        try:
            wins = winutil.enum_windows(exclude_pid=os.getpid())
        except Exception:
            wins = []
        new = [w for w in wins if w[0] not in pending["before"]]
        if new:
            chosen = None
            for w in new:
                title = (w[1] or "").lower()
                if any(stem and stem in title for stem in pending["stems"]):
                    chosen = w
                    break
            if chosen is None:
                chosen = new[0]
            self._pending_open = None
            self._finish_auto_lock(chosen[0], chosen[1])
            return
        if time.monotonic() > pending["deadline"]:
            fg = winutil.get_foreground_window()
            if fg and winutil.exists(fg) and winutil.get_pid(fg) != os.getpid():
                title = winutil.get_title(fg)
                if any(stem and stem in title.lower() for stem in pending["stems"]) or (
                    pending.get("ext") in (".html", ".htm")
                ):
                    self._pending_open = None
                    self._finish_auto_lock(fg, title)
                    return
            self._pending_open = None
            self._set_ws_status("未检测到新窗口，请回到主界面用“点选窗口”手动选择目标")
            self._flash_status("未检测到新窗口，请用“点选窗口”选择目标", 5)
            return
        self._open_after = self.root.after(150, self._poll_new_window)

    def _finish_auto_lock(self, hwnd, title):
        self._pending_open = None
        self._set_window_target(hwnd, title, switch_mode=True)
        self._set_ws_status("已锁定录制目标：%s" % (winutil.get_title(hwnd) or title))
        self._flash_status("已锁定录制目标：%s" % (" ".join((title or "").split())[:50]), 4)

    def _hide_workspace(self):
        if self._workspace is not None:
            try:
                self._workspace.withdraw()
            except Exception:
                pass

    def _toggle_workspace_fullscreen(self, event=None):
        if self._workspace is None:
            return "break"
        self._ws_fullscreen = not self._ws_fullscreen
        try:
            self._workspace.attributes("-fullscreen", self._ws_fullscreen)
        except Exception:
            pass
        return "break"

    def _workspace_escape(self, event=None):
        if self._workspace is not None and self._ws_fullscreen:
            self._ws_fullscreen = False
            try:
                self._workspace.attributes("-fullscreen", False)
            except Exception:
                pass
        return "break"

    def _minimize_windows_for_record(self):
        if not self.minimize_on_start:
            return
        self._ws_was_visible = False
        try:
            self._ws_was_visible = bool(
                self._workspace is not None
                and self._workspace.winfo_exists()
                and self._workspace.state() in ("normal", "zoomed")
            )
        except Exception:
            self._ws_was_visible = False
        self._main_was_visible = self._main_window_visible()
        if self._tray_ready:
            # 托盘模式下从主界面开始录制时，收进托盘而不是留任务栏。
            if self._main_was_visible:
                self._hide_main_to_tray(notice=False)
            if self._ws_was_visible and self._workspace is not None:
                try:
                    self._workspace.withdraw()
                except Exception:
                    pass
            self._minimized_by_app = bool(self._main_was_visible or self._ws_was_visible)
        else:
            try:
                self.root.iconify()
                if self._ws_was_visible and self._workspace is not None:
                    self._workspace.iconify()
                self._minimized_by_app = True
            except Exception:
                self._minimized_by_app = False
        try:
            self.root.update_idletasks()
        except Exception:
            pass
        time.sleep(0.32)

    def _restore_windows_after_record(self):
        if not (self._minimized_by_app or self._main_was_visible or self._ws_was_visible):
            return
        main_visible = self._main_was_visible
        ws_visible = self._ws_was_visible
        self._minimized_by_app = False
        self._main_was_visible = False
        self._ws_was_visible = False
        try:
            if main_visible:
                with self._preview_lock:
                    self._ui_hidden = False
                self.root.deiconify()
                self.root.lift()
                self.root.focus_force()
            if ws_visible and self._workspace is not None and self._workspace.winfo_exists():
                self._workspace.deiconify()
                self._workspace.lift()
                if self._ws_fullscreen:
                    self._workspace.attributes("-fullscreen", True)
        except Exception:
            pass

    # ---------------------------------------------------------------- 设置
    def _dialog(self, fn, *args, **kwargs):
        self._modal_depth += 1
        try:
            return fn(*args, **kwargs)
        finally:
            self._modal_depth -= 1

    def _modal_dialog_setup(self, win, parent, w, h):
        win.configure(bg=BG)
        win.resizable(False, False)
        try:
            win.iconbitmap(resource_path(os.path.join("assets", "icon.ico")))
        except Exception:
            pass
        try:
            if parent is not None and (parent is not self.root or self._main_window_visible()):
                win.transient(parent)
        except Exception:
            pass
        center = None
        try:
            sw = win.winfo_screenwidth()
            sh = win.winfo_screenheight()
            x = max(0, (sw - w) // 2)
            y = max(0, (sh - h) // 2 - 20)
            center = (x, y)
            win.geometry("%dx%d+%d+%d" % (w, h, x, y))
        except Exception:
            try:
                win.geometry("%dx%d" % (w, h))
            except Exception:
                pass
        if center is not None:
            def _recenter() -> None:
                try:
                    if win.winfo_exists():
                        win.geometry("%dx%d+%d+%d" % (w, h, center[0], center[1]))
                except Exception:
                    pass

            try:
                win.after(80, _recenter)
                win.after(260, _recenter)
            except Exception:
                pass
        try:
            win.attributes("-topmost", True)
        except Exception:
            pass
        try:
            win.lift()
            win.focus_force()
        except Exception:
            pass

        def _raise_dialog() -> None:
            try:
                if win.winfo_exists():
                    win.lift()
                    win.focus_force()
            except Exception:
                pass

        try:
            win.after(120, _raise_dialog)
        except Exception:
            pass

    def _format_asr_model_row(self, item):
        state = str(item.get("state") or "").lower()
        state_text = {
            "running": "已加载",
            "loading": "加载中",
            "stopped": "未加载",
            "error": "异常",
        }.get(state, state or "未知")
        row = "%s — %s" % (str(item.get("name") or item.get("modelId") or "未命名模型"), state_text)
        if item.get("slot"):
            row += " · 槽位 %s" % item.get("slot")
        if item.get("inUse"):
            row += " · 正在使用"
        return row

    def _choose_asr_model_dialog(self, items, current_id="", parent=None):
        """模态选择 ASR 模型；只能由 Tk 主线程调用。"""
        if not items:
            return None
        parent = parent or self.root
        selected = {"id": None}
        win = tk.Toplevel(parent)
        win.title("选择语音识别模型")
        self._modal_dialog_setup(win, parent, 600, 440)
        body = tk.Frame(win, bg=BG)
        body.pack(fill="both", expand=True, padx=20, pady=14)
        tk.Label(
            body, text="选择本次字幕使用的 ASR 模型", bg=BG, fg=TEXT, font=(FONT, 11, "bold"),
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            body,
            text="模型由模型装载器提供。正在使用的模型也可以选用；没有空槽时，下一步会让你选择要替换的槽位。",
            bg=BG, fg=SUB, font=(FONT, 9), anchor="w", justify="left", wraplength=550,
        ).pack(fill="x", pady=(6, 8))
        list_frame = tk.Frame(body, bg=BG_SOFT, highlightthickness=1, highlightbackground=BORDER)
        list_frame.pack(fill="both", expand=True, pady=(2, 10))
        scroll = ttk.Scrollbar(list_frame, orient="vertical")
        lb = tk.Listbox(
            list_frame, selectmode="browse", exportselection=False, activestyle="none",
            bg=BG_SOFT, fg=TEXT, selectbackground="#1e3a5f", selectforeground=TEXT,
            highlightthickness=0, relief="flat", font=(FONT, 10),
        )
        scroll.configure(command=lb.yview)
        lb.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        lb.pack(side="left", fill="both", expand=True, padx=1, pady=1)
        for item in items:
            lb.insert("end", self._format_asr_model_row(item))
        pick = 0
        if current_id:
            for i, item in enumerate(items):
                if str(item.get("modelId") or "") == str(current_id):
                    pick = i
                    break
        else:
            for i, item in enumerate(items):
                if item.get("inUse") or str(item.get("state") or "").lower() == "running":
                    pick = i
                    break
        if items:
            lb.selection_set(pick)
            lb.activate(pick)
            lb.see(pick)

        def close():
            try:
                win.grab_release()
            except Exception:
                pass
            try:
                win.destroy()
            except Exception:
                pass

        def choose():
            try:
                sel = lb.curselection()
            except Exception:
                sel = ()
            if not sel:
                return
            try:
                idx = int(sel[0])
            except Exception:
                return
            if 0 <= idx < len(items):
                selected["id"] = str(items[idx].get("modelId") or "")
                close()

        btn_row = tk.Frame(body, bg=BG)
        btn_row.pack(fill="x")
        ttk.Button(
            btn_row, text="使用所选模型", style="Dark.TButton", command=choose
        ).pack(side="right")
        ttk.Button(
            btn_row, text="取消", style="Dark.TButton", command=close
        ).pack(side="right", padx=(0, 8))
        lb.bind("<Double-Button-1>", lambda e: choose())
        win.bind("<Return>", lambda e: choose())
        win.bind("<Escape>", lambda e: close())
        win.protocol("WM_DELETE_WINDOW", close)
        prev_grab = None
        try:
            prev_grab = self.root.grab_current()
        except Exception:
            pass
        self._modal_depth += 1
        try:
            win.grab_set()
            win.wait_window()
        finally:
            self._modal_depth -= 1
            try:
                win.destroy()
            except Exception:
                pass
            try:
                if prev_grab is not None and prev_grab.winfo_exists():
                    prev_grab.grab_set()
            except Exception:
                pass
        return selected["id"]

    def _choose_replace_slot_dialog(self, occupied, requested, notice="", parent=None):
        """模态选择要替换的槽位；只能由 Tk 主线程调用。"""
        if not occupied:
            return None
        parent = parent or self.root
        selected = {"slot": None}
        requested_name = ""
        if isinstance(requested, dict):
            requested_name = str(requested.get("name") or requested.get("modelId") or "")
        win = tk.Toplevel(parent)
        win.title("槽位已满 — 选择要替换的槽位")
        self._modal_dialog_setup(win, parent, 620, 470)
        body = tk.Frame(win, bg=BG)
        body.pack(fill="both", expand=True, padx=20, pady=14)
        tk.Label(
            body, text="槽位已满，选择要替换的槽位", bg=BG, fg=TEXT, font=(FONT, 11, "bold"),
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            body,
            text="要用「%s」生成字幕，必须先替换一个槽位。请选择 1–3 号槽位，或取消（取消不会改变任何槽位）。"
            % (requested_name or "所选 ASR 模型"),
            bg=BG, fg=SUB, font=(FONT, 9), anchor="w", justify="left", wraplength=570,
        ).pack(fill="x", pady=(6, 4))
        if notice:
            tk.Label(
                body, text=str(notice), bg=BG, fg="#fbbf24", font=(FONT, 9),
                anchor="w", justify="left", wraplength=570,
            ).pack(fill="x", pady=(0, 4))
        tk.Label(
            body,
            text="正在使用或被占用的槽位可能无法替换（模型装载器会再次确认）；4 号槽位永远不参与。",
            bg=BG, fg=SUB, font=(FONT, 8), anchor="w", justify="left", wraplength=570,
        ).pack(fill="x", pady=(0, 6))
        list_frame = tk.Frame(body, bg=BG_SOFT, highlightthickness=1, highlightbackground=BORDER)
        list_frame.pack(fill="both", expand=True, pady=(2, 10))
        scroll = ttk.Scrollbar(list_frame, orient="vertical")
        lb = tk.Listbox(
            list_frame, selectmode="browse", exportselection=False, activestyle="none",
            bg=BG_SOFT, fg=TEXT, selectbackground="#1e3a5f", selectforeground=TEXT,
            highlightthickness=0, relief="flat", font=(FONT, 10),
        )
        scroll.configure(command=lb.yview)
        lb.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        lb.pack(side="left", fill="both", expand=True, padx=1, pady=1)
        for item in occupied:
            state = str(item.get("state") or "").lower()
            state_text = {
                "running": "已加载", "loading": "加载中", "stopped": "未加载", "error": "异常",
            }.get(state, state or "未知")
            row = "槽位 %s — %s · %s" % (
                item.get("slot"), str(item.get("model") or "（空）"), state_text
            )
            if item.get("inUse"):
                row += " · 正在使用"
            lb.insert("end", row)

        def close():
            try:
                win.grab_release()
            except Exception:
                pass
            try:
                win.destroy()
            except Exception:
                pass

        def choose():
            try:
                sel = lb.curselection()
            except Exception:
                sel = ()
            if not sel:
                return
            try:
                idx = int(sel[0])
            except Exception:
                return
            if 0 <= idx < len(occupied):
                try:
                    selected["slot"] = int(occupied[idx].get("slot") or 0)
                except Exception:
                    selected["slot"] = 0
                close()

        btn_row = tk.Frame(body, bg=BG)
        btn_row.pack(fill="x")
        confirm_btn = ttk.Button(
            btn_row, text="替换并加载", style="Dark.TButton", command=choose
        )
        confirm_btn.pack(side="right")
        ttk.Button(
            btn_row, text="取消", style="Dark.TButton", command=close
        ).pack(side="right", padx=(0, 8))
        try:
            confirm_btn.state(["disabled"])
        except Exception:
            pass

        def on_select(_e=None):
            try:
                confirm_btn.state(["!disabled"])
            except Exception:
                pass

        lb.bind("<<ListboxSelect>>", on_select)
        lb.bind("<Double-Button-1>", lambda e: choose())
        win.bind("<Return>", lambda e: choose())
        win.bind("<Escape>", lambda e: close())
        win.protocol("WM_DELETE_WINDOW", close)
        prev_grab = None
        try:
            prev_grab = self.root.grab_current()
        except Exception:
            pass
        self._modal_depth += 1
        try:
            win.grab_set()
            win.wait_window()
        finally:
            self._modal_depth -= 1
            try:
                win.destroy()
            except Exception:
                pass
            try:
                if prev_grab is not None and prev_grab.winfo_exists():
                    prev_grab.grab_set()
            except Exception:
                pass
        try:
            return int(selected["slot"]) if selected["slot"] else None
        except Exception:
            return None

    def _call_on_ui_and_wait(self, fn, *args):
        box = {"value": None}
        done = threading.Event()

        def run():
            try:
                box["value"] = fn(*args)
            except Exception:
                box["value"] = None
            finally:
                done.set()

        try:
            self.root.after(0, run)
        except Exception:
            return None
        done.wait()
        return box.get("value")

    def _ask_subtitle_model(self, items, current_id):
        return self._call_on_ui_and_wait(self._choose_asr_model_dialog, items, current_id)

    def _ask_subtitle_replace(self, occupied, requested, notice):
        return self._call_on_ui_and_wait(
            self._choose_replace_slot_dialog, occupied, requested, notice
        )

    def open_settings(self):
        if self.recording or self._stopping or self._countdown_active or self._closing:
            return
        if self._settings_win is not None and self._settings_win.winfo_exists():
            self._settings_win.lift()
            return
        win = tk.Toplevel(self.root)
        self._settings_win = win
        win.title("设置")
        win.configure(bg=BG)
        self._center_window(win, 560, 800)
        win.resizable(False, False)
        win.transient(self.root)
        try:
            win.iconbitmap(resource_path(os.path.join("assets", "icon.ico")))
        except Exception:
            pass
        win.grab_set()
        body = tk.Frame(win, bg=BG)
        body.pack(fill="both", expand=True, padx=20, pady=16)

        state = {
            "fps": tk.StringVar(value=str(self.fps)),
            "quality": tk.StringVar(value=QUALITY_LABELS.get(self.quality, "高清")),
            "countdown": tk.StringVar(value=COUNTDOWN_LABELS.get(self.countdown, "3 秒")),
            "output": tk.StringVar(value=self.output_dir),
            "prefix": tk.StringVar(value=self.prefix),
            "minimize": tk.BooleanVar(value=self.minimize_on_start),
            "level": tk.BooleanVar(value=self.level_monitor_enabled),
            "hotkeys": tk.BooleanVar(value=self.hotkeys_enabled),
            "start_tray": tk.BooleanVar(value=self.start_in_tray),
            "close_tray": tk.BooleanVar(value=self.close_to_tray),
            "loader_dir": tk.StringVar(value=self.model_loader_dir),
        }

        def add_row(label, factory):
            row = tk.Frame(body, bg=BG)
            row.pack(fill="x", pady=(0, 10))
            tk.Label(row, text=label, bg=BG, fg=TEXT, font=(FONT, 10), width=14, anchor="w").pack(
                side="left"
            )
            widget = factory(row)
            widget.pack(side="left", fill="x", expand=True)
            return widget

        add_row(
            "帧率 (fps)",
            lambda p: ttk.Combobox(
                p, textvariable=state["fps"], values=[str(x) for x in FPS_CHOICES],
                state="readonly", style="Dark.TCombobox", width=12
            ),
        )
        add_row(
            "画质",
            lambda p: ttk.Combobox(
                p, textvariable=state["quality"], values=["标准", "高清", "超清"],
                state="readonly", style="Dark.TCombobox", width=12
            ),
        )
        add_row(
            "开始倒计时",
            lambda p: ttk.Combobox(
                p, textvariable=state["countdown"], values=["关闭", "3 秒", "5 秒"],
                state="readonly", style="Dark.TCombobox", width=12
            ),
        )
        tk.Label(
            body, text="提示：60fps 需要更高性能；帧率/画质只影响下一次录制。",
            bg=BG, fg=SUB, font=(FONT, 8), anchor="w", justify="left",
        ).pack(fill="x", pady=(0, 4))

        out_row = tk.Frame(body, bg=BG)
        out_row.pack(fill="x", pady=(8, 0))
        tk.Label(out_row, text="输出目录", bg=BG, fg=TEXT, font=(FONT, 10), width=14, anchor="w").pack(
            side="left"
        )
        out_entry = tk.Entry(
            out_row, textvariable=state["output"], bg=BG_SOFT, fg=TEXT, insertbackground=TEXT,
            relief="flat", highlightthickness=1, highlightbackground=BORDER, highlightcolor=ACCENT,
            font=(FONT, 9),
        )
        out_entry.pack(side="left", fill="x", expand=True, ipady=4)
        browse_btn = ttk.Button(
            out_row, text="浏览…", style="Dark.TButton",
            command=lambda: self._browse_output(state, win),
        )
        browse_btn.pack(side="left", padx=(8, 0))

        pref_row = tk.Frame(body, bg=BG)
        pref_row.pack(fill="x", pady=(10, 0))
        tk.Label(pref_row, text="文件名前缀", bg=BG, fg=TEXT, font=(FONT, 10), width=14, anchor="w").pack(
            side="left"
        )
        pref_entry = tk.Entry(
            pref_row, textvariable=state["prefix"], bg=BG_SOFT, fg=TEXT, insertbackground=TEXT,
            relief="flat", highlightthickness=1, highlightbackground=BORDER, highlightcolor=ACCENT,
            font=(FONT, 9),
        )
        pref_entry.pack(side="left", fill="x", expand=True, ipady=4)
        tk.Label(
            body, text="成片自动命名为“前缀_日期_时间.mp4”；同步双份时追加“_横屏 / _竖屏”。",
            bg=BG, fg=SUB, font=(FONT, 8), anchor="w", justify="left", wraplength=500,
        ).pack(fill="x", pady=(4, 0))

        opt_row = tk.Frame(body, bg=BG)
        opt_row.pack(fill="x", pady=(12, 0))
        for text, var in (
            ("录制时隐藏主窗口到托盘", state["minimize"]),
            ("启动时收进托盘（不显示主窗口）", state["start_tray"]),
            ("关闭主窗口时收进托盘", state["close_tray"]),
            ("启用全局热键 F9 / F10（默认关闭）", state["hotkeys"]),
            ("空闲时显示声音电平（会占用音频设备）", state["level"]),
        ):
            cb = ttk.Checkbutton(opt_row, text=text, variable=var, style="Dialog.TCheckbutton")
            cb.pack(anchor="w", pady=2)

        hint = tk.Label(
            body,
            text="热键开启后：F9 开始/停止/取消倒计时，F10 暂停/继续；在任意窗口都有效。\n"
                 "关闭主窗口只会收进托盘；要退出请右键托盘图标选择“退出”。\n"
                 "长录前请确认输出磁盘空间充足（1080p 约 2–4 GB/小时）。",
            bg=BG, fg=SUB, font=(FONT, 8), anchor="w", justify="left", wraplength=500,
        )
        hint.pack(fill="x", pady=(10, 0))

        # ---------------- AI 字幕连接（面向普通用户：状态 + 自动查找 + 步骤帮助） ----------------
        ai_outer = tk.Frame(body, bg=BG, highlightthickness=1, highlightbackground=BORDER)
        ai_outer.pack(fill="x", pady=(12, 0))
        ai_head = tk.Frame(ai_outer, bg=BG)
        ai_head.pack(fill="x", padx=10, pady=(8, 0))
        tk.Frame(ai_head, bg=ACCENT, width=3, height=14).pack(side="left", padx=(0, 7))
        tk.Label(
            ai_head, text="AI 字幕（使用模型装载器的语音识别）", bg=BG, fg=TEXT,
            font=(FONT, 9, "bold"),
        ).pack(side="left")
        ai_head_btns = tk.Frame(ai_head, bg=BG)
        ai_head_btns.pack(side="right")
        refresh_ai_btn = ttk.Button(
            ai_head_btns, text="重新检测", style="Dark.TButton",
            command=lambda: refresh_ai_status(),
        )
        refresh_ai_btn.pack(side="left")
        ttk.Button(
            ai_head_btns, text="怎么设置？", style="Dark.TButton",
            command=lambda: self._show_ai_help(win),
        ).pack(side="left", padx=(6, 0))

        ai_status = tk.Label(
            ai_outer, text="正在检查连接…", bg=BG, fg=SUB, font=(FONT, 9),
            anchor="w", justify="left", wraplength=490,
        )
        ai_status.pack(fill="x", padx=10, pady=(4, 2))

        ai_path_row = tk.Frame(ai_outer, bg=BG)
        ai_path_row.pack(fill="x", padx=10, pady=(4, 0))
        tk.Label(
            ai_path_row, text="模型装载器位置", bg=BG, fg=TEXT, font=(FONT, 9),
            width=14, anchor="w",
        ).pack(side="left")
        ai_path_entry = tk.Entry(
            ai_path_row, textvariable=state["loader_dir"], bg=BG_SOFT, fg=TEXT,
            insertbackground=TEXT, relief="flat", highlightthickness=1,
            highlightbackground=BORDER, highlightcolor=ACCENT, font=(FONT, 9),
        )
        ai_path_entry.pack(side="left", fill="x", expand=True, ipady=3)
        ttk.Button(
            ai_path_row, text="浏览…", style="Dark.TButton",
            command=lambda: pick_loader(),
        ).pack(side="left", padx=(6, 0))
        ttk.Button(
            ai_path_row, text="自动查找", style="Dark.TButton",
            command=lambda: auto_find(),
        ).pack(side="left", padx=(6, 0))

        tk.Label(
            ai_outer,
            text="一般不用改位置：程序会自动查找同级的模型装载器。模型由装载器统一管理，不需要在这里先启动 ASR。\n"
                 "录完视频后点“生成字幕（AI）”：模型较多时会让你选择；槽位满时会问你要替换 1–3 号中的哪个槽位。",
            bg=BG, fg=SUB, font=(FONT, 8), anchor="w", justify="left", wraplength=490,
        ).pack(fill="x", padx=10, pady=(6, 8))

        ai_seq = 0

        def refresh_ai_status():
            nonlocal ai_seq
            if self._settings_win is not win or not win.winfo_exists():
                return
            ai_seq += 1
            seq = ai_seq
            loader_dir = state["loader_dir"].get().strip()
            try:
                refresh_ai_btn.configure(state="disabled")
            except Exception:
                pass
            try:
                ai_status.configure(text="正在检查连接…", fg=SUB)
            except Exception:
                pass

            def work():
                info = None
                err = ""
                found = ""
                try:
                    info = subtitles.probe_asr_control(loader_dir, app_dir())
                except Exception as e:
                    err = str(e)
                    try:
                        found = subtitles.find_loader_dir(loader_dir, app_dir())
                    except Exception:
                        found = ""

                def done():
                    if seq != ai_seq:
                        return
                    if self._settings_win is not win or not win.winfo_exists():
                        return
                    try:
                        refresh_ai_btn.configure(state="normal")
                    except Exception:
                        pass
                    if info is not None:
                        found_path = str(info.get("loader_dir") or "")
                        if found_path:
                            try:
                                state["loader_dir"].set(found_path)
                            except Exception:
                                pass
                        if info.get("no_models"):
                            text = "● 已连接模型装载器。\n" + str(
                                info.get("hint") or "装载器未找到 ASR 类型模型"
                            )
                            try:
                                ai_status.configure(text=text, fg="#fbbf24")
                            except Exception:
                                pass
                        else:
                            count = int(info.get("count") or 0)
                            text = "● 已连接模型装载器：可用 ASR 模型 %d 个" % count
                            if self.asr_model_name:
                                text += "（上次使用：%s）" % self.asr_model_name
                            try:
                                ai_status.configure(text=text, fg=OK)
                            except Exception:
                                pass
                    else:
                        if found:
                            try:
                                state["loader_dir"].set(found)
                            except Exception:
                                pass
                        try:
                            ai_status.configure(text=(err.strip() or "还没有连接上。"), fg="#fbbf24")
                        except Exception:
                            pass

                try:
                    self.root.after(0, done)
                except Exception:
                    pass

            threading.Thread(target=work, name="ai-settings-check", daemon=True).start()

        def auto_find():
            state["loader_dir"].set("")
            refresh_ai_status()

        def pick_loader():
            path = self._dialog(
                filedialog.askdirectory,
                parent=win,
                initialdir=state["loader_dir"].get() or app_dir(),
                title="选择模型装载器所在的文件夹",
            )
            if path:
                state["loader_dir"].set(os.path.abspath(path))
                refresh_ai_status()

        def reset_all():
            self._reset_settings(state)
            refresh_ai_status()

        btn_row = tk.Frame(body, bg=BG)
        btn_row.pack(fill="x", pady=(14, 0))
        ttk.Button(
            btn_row, text="恢复默认", style="Dark.TButton", command=reset_all
        ).pack(side="left")

        def save():
            try:
                fps = int(state["fps"].get())
                if fps not in FPS_CHOICES:
                    raise ValueError("帧率无效")
                quality = QUALITY_CODES.get(state["quality"].get())
                if quality is None:
                    raise ValueError("画质无效")
                countdown = COUNTDOWN_CODES.get(state["countdown"].get())
                if countdown is None:
                    raise ValueError("倒计时无效")
                out = os.path.abspath(os.path.expanduser(state["output"].get().strip()))
                if not out:
                    raise ValueError("输出目录不能为空")
                os.makedirs(out, exist_ok=True)
                prefix = sanitize_prefix(state["prefix"].get())
                loader_dir = state["loader_dir"].get().strip()
                if loader_dir:
                    loader_dir = os.path.abspath(os.path.expanduser(loader_dir))
            except Exception as e:
                self._dialog(
                    messagebox.showerror, "设置无效", str(e), parent=win
                )
                return
            self._apply_settings(
                {
                    "fps": fps,
                    "quality": quality,
                    "countdown": countdown,
                    "output_dir": out,
                    "prefix": prefix,
                    "minimize_on_start": bool(state["minimize"].get()),
                    "level_monitor": bool(state["level"].get()),
                    "hotkeys": bool(state["hotkeys"].get()),
                    "start_in_tray": bool(state["start_tray"].get()),
                    "close_to_tray": bool(state["close_tray"].get()),
                    "model_loader_dir": loader_dir,
                }
            )
            self._close_settings()

        def cancel():
            self._close_settings()

        ttk.Button(btn_row, text="取消", style="Dark.TButton", command=cancel).pack(
            side="right", padx=(8, 0)
        )
        ttk.Button(btn_row, text="保存", style="Dark.TButton", command=save).pack(side="right")
        win.protocol("WM_DELETE_WINDOW", cancel)
        win.bind("<Escape>", lambda e: cancel())
        win.after(50, lambda: self._focus_settings(win, out_entry))
        win.after(180, refresh_ai_status)

    def _show_ai_help(self, parent=None):
        text = (
            "AI 字幕按需使用模型装载器里的语音识别（ASR）模型，不需要你提前手动启动 ASR 槽位。\n\n"
            "1. 打开最新版模型装载器：点右下角托盘里的深蓝色 D 图标；看不到时，先点右下角的“^”展开。\n"
            "2. 在装载器里放入或选好至少一个语音识别模型；1–3 号槽位由装载器统一管理，4 号固定是 API 转发。\n"
            "3. 回到录屏工作台的“设置 → AI 字幕”，点“重新检测”。显示“已连接”即可，位置一般不用改。\n"
            "4. 录完带麦克风的视频后，点结果栏或托盘的“生成字幕（AI）”。\n\n"
            "生成时：如果装载器里有多个 ASR 模型，会让你选一个；没有空槽时会列出 1–3 号占用槽位，"
            "由你决定替换哪个槽位或取消。你在装载器里手动启动着的 ASR 模型也可以直接复用，不必再启动。\n\n"
            "不需要在这里填写连接密码：需要鉴权时，录屏工作台会从模型装载器获取本机密钥；"
            "如果读写失败，请重启模型装载器后再试。"
        )
        self._dialog(
            messagebox.showinfo,
            "怎么设置 AI 字幕",
            text,
            parent=parent or self._settings_win or self.root,
        )

    def _focus_settings(self, win, entry):
        try:
            win.lift()
            win.focus_force()
        except Exception:
            pass

    def _close_settings(self):
        win = self._settings_win
        self._settings_win = None
        if win is not None:
            try:
                win.grab_release()
            except Exception:
                pass
            try:
                win.destroy()
            except Exception:
                pass

    def _browse_output(self, state, win):
        path = self._dialog(
            filedialog.askdirectory, parent=win, initialdir=state["output"].get() or self.output_dir
        )
        if path:
            state["output"].set(os.path.abspath(path))

    def _reset_settings(self, state):
        state["fps"].set("30")
        state["quality"].set("高清")
        state["countdown"].set("3 秒")
        state["output"].set(default_output_dir())
        state["prefix"].set("录屏")
        state["minimize"].set(True)
        state["level"].set(True)
        state["hotkeys"].set(False)
        state["start_tray"].set(True)
        state["close_tray"].set(True)
        state["loader_dir"].set("")

    def _apply_settings(self, new):
        old_monitor = self.level_monitor_enabled
        self.fps = int(new["fps"])
        self.quality = new["quality"]
        self.countdown = int(new["countdown"])
        self.prefix = sanitize_prefix(new["prefix"])
        self.minimize_on_start = bool(new["minimize_on_start"])
        self.level_monitor_enabled = bool(new["level_monitor"])
        self.hotkeys_enabled = bool(new["hotkeys"])
        self.start_in_tray = bool(new.get("start_in_tray", self.start_in_tray))
        self.close_to_tray = bool(new.get("close_to_tray", self.close_to_tray))
        if "model_loader_dir" in new:
            self.model_loader_dir = str(new.get("model_loader_dir") or "").strip()
        if "asr_model_id" in new:
            self.asr_model_id = str(new.get("asr_model_id") or "").strip()
        if "asr_model_name" in new:
            self.asr_model_name = str(new.get("asr_model_name") or "").strip()
        if new.get("output_dir") and new["output_dir"] != self.output_dir:
            self.output_dir = new["output_dir"]
            self.output_var.set(self.output_dir)
        self._update_hint()
        self._sync_control_states()
        self._update_record_buttons()
        if old_monitor != self.level_monitor_enabled:
            self._restart_monitor()
        self._schedule_save()
        self._flash_status("设置已保存", 3)

    def _collect_config(self):
        return {
            "source": self.source_var.get(),
            "monitor": self._monitor_index(),
            "region": list(self.region_rect) if self.region_rect else None,
            "layout": self.layout_var.get(),
            "fill": self._fill_code(),
            "crop": [float(self.crop_pos[0]), float(self.crop_pos[1])],
            "fps": int(self.fps),
            "quality": self.quality,
            "countdown": int(self.countdown),
            "use_system": bool(self.use_system_var.get()),
            "use_mic": bool(self.use_mic_var.get()),
            "system_device": self.system_device_var.get(),
            "mic_device": self.mic_device_var.get(),
            "sys_gain": int(round(float(self.sys_gain_var.get()))),
            "mic_gain": int(round(float(self.mic_gain_var.get()))),
            "output_dir": self.output_dir,
            "prefix": self.prefix,
            "minimize_on_start": bool(self.minimize_on_start),
            "level_monitor": bool(self.level_monitor_enabled),
            "hotkeys": bool(self.hotkeys_enabled),
            "start_in_tray": bool(self.start_in_tray),
            "close_to_tray": bool(self.close_to_tray),
            "model_loader_dir": self.model_loader_dir,
            "asr_model_id": self.asr_model_id,
            "asr_model_name": self.asr_model_name,
        }

    def _schedule_save(self):
        if self._closing:
            return
        try:
            if self._save_after is not None:
                self.root.after_cancel(self._save_after)
            self._save_after = self.root.after(900, self._save_config_now)
        except Exception:
            pass

    def _save_config_now(self):
        self._save_after = None
        try:
            save_config_to_disk(self._collect_config())
        except Exception:
            pass

    # ------------------------------------------------------------- 状态/提示
    def _default_status(self):
        if self._stopping:
            return "正在合成视频…"
        if self.recording:
            return self._recording_status_text()
        if self._countdown_active:
            return "准备开始录制…"
        return "就绪"

    def _restore_status(self):
        self._flash_after = None
        self.status_var.set(self._default_status())

    def _flash_status(self, msg, secs=4):
        try:
            self.status_var.set(msg)
            if self._flash_after is not None:
                self.root.after_cancel(self._flash_after)
            self._flash_after = self.root.after(int(max(1, secs) * 1000), self._restore_status)
        except Exception:
            pass

    def _update_record_buttons(self):
        try:
            hk = " (F9)" if self.hotkeys_enabled else ""
            pause_hk = " (F10)" if self.hotkeys_enabled else ""
            if getattr(self, "_ai_busy", False):
                self.record_btn.configure(text="正在生成字幕…", state="disabled")
                self.pause_btn.configure(state="disabled")
            elif getattr(self, "_recovering", False):
                self.record_btn.configure(text="正在恢复…", state="disabled")
                self.pause_btn.configure(state="disabled")
            elif self._stopping:
                self.record_btn.configure(text="正在合成…", state="disabled")
                self.pause_btn.configure(state="disabled")
            elif self._countdown_active:
                self.record_btn.configure(text="取消倒计时" + hk, state="normal")
                self.pause_btn.configure(state="disabled")
            elif self.recording:
                self.record_btn.configure(text="■ 停止录制" + hk, state="normal")
                paused = bool(getattr(self, "recorder", None) and self.recorder.paused)
                self.pause_btn.configure(
                    text=("继续" + pause_hk) if paused else ("暂停" + pause_hk),
                    state="normal",
                )
            else:
                self.record_btn.configure(text="● 开始录制" + hk, state="normal")
                self.pause_btn.configure(text="暂停" + pause_hk, state="disabled")
        except Exception:
            pass

    def _update_timer(self):
        try:
            if self.recording and self.recorder is not None:
                secs = int(self.recorder.elapsed())
                self._last_elapsed = secs
                self.timer_var.set("%02d:%02d:%02d" % (secs // 3600, (secs % 3600) // 60, secs % 60))
            elif self._stopping:
                secs = int(self._last_elapsed)
                self.timer_var.set("%02d:%02d:%02d" % (secs // 3600, (secs % 3600) // 60, secs % 60))
            elif not self._countdown_active:
                self.timer_var.set("00:00:00")
        except Exception:
            pass

    def _update_meters(self):
        try:
            sys_on = bool(self.use_system_var.get())
            mic_on = bool(self.use_mic_var.get())
            with self._levels_lock:
                levels = dict(self._levels)
            for key, canvas, enabled in (
                ("system", self.system_meter, sys_on),
                ("mic", self.mic_meter, mic_on),
            ):
                target = levels.get(key)
                base = 0.0
                if enabled and target is not None:
                    try:
                        db = 20.0 * math.log10(max(float(target), 1e-6))
                    except Exception:
                        db = -60.0
                    base = max(0.0, min(1.0, (db + 60.0) / 60.0))
                prev = self._meter_disp.get(key, 0.0)
                disp = max(base, prev * 0.78) if enabled else 0.0
                self._meter_disp[key] = disp
                try:
                    canvas.delete("bar")
                    w = max(0, int((canvas.winfo_width() - 2) * disp))
                    if w > 0:
                        color = "#f87171" if disp > 0.93 else (ACCENT if key == "mic" else OK)
                        canvas.create_rectangle(1, 1, 1 + w, canvas.winfo_height() - 1, fill=color, outline="", tags="bar")
                except Exception:
                    pass
        except Exception:
            pass

    def _tick(self):
        if self._closing and not self.recording and not self._stopping:
            return
        try:
            while True:
                try:
                    msg = self._event_q.get_nowait()
                except queue.Empty:
                    break
                self._on_event(msg)
            self._process_ad_queue()
            if self.recording and not self._stopping and self.recorder is not None and self.recorder.failed:
                self._flash_status("录制异常，正在保存已有内容…", 6)
                self._stop_recording(auto=True)
            if self._modal_depth == 0:
                while True:
                    try:
                        action = self._tray_actions.get_nowait()
                    except queue.Empty:
                        break
                    self._handle_tray_action(action)
                if self._closing and not self.recording and not self._stopping:
                    return
            if self.hotkeys_enabled and self._hotkey_allowed():
                self._poll_hotkeys()
            self._update_timer()
            self._update_preview_from_worker()
            self._update_meters()
            if getattr(self, "_ai_busy", False) and getattr(self, "_ai_stage", ""):
                self.status_var.set(self._ai_stage)
            self._tick_count += 1
            if self._tick_count % 5 == 0:
                self._update_preview_info()
                self._update_hint()
                self._update_record_buttons()
            self._after_tick = self.root.after(60, self._tick)
        except Exception:
            try:
                self._after_tick = self.root.after(200, self._tick)
            except Exception:
                pass

    def _hotkey_allowed(self):
        return (
            self._modal_depth == 0
            and self._settings_win is None
            and self._selector_overlay is None
            and not self._closing
            and not getattr(self, "_recovering", False)
        )

    def _poll_hotkeys(self):
        try:
            user32 = ctypes.windll.user32
        except Exception:
            return
        for vk, action in ((0x78, self._hotkey_record), (0x79, self._hotkey_pause)):
            try:
                down = bool(user32.GetAsyncKeyState(vk) & 0x8000)
            except Exception:
                down = False
            was = self._key_down.get(vk, False)
            self._key_down[vk] = down
            if down and not was and self._hotkey_allowed():
                action()

    def _hotkey_record(self):
        if self._closing:
            return
        if self._countdown_active:
            self._cancel_countdown()
        elif self.recording:
            if not self._stopping:
                self._stop_recording()
        elif not self._stopping:
            self._start_flow()

    def _hotkey_pause(self):
        if self.recording and not self._stopping:
            self.toggle_pause()

    def toggle_record(self):
        if self._closing:
            return
        if self._countdown_active:
            self._cancel_countdown()
            return
        if self.recording:
            if not self._stopping:
                self._stop_recording()
            return
        if self._stopping:
            return
        self._start_flow()

    def toggle_pause(self):
        if not self.recording or self._stopping or self.recorder is None:
            return
        try:
            if self.recorder.paused:
                self.recorder.resume()
                self._flash_status("已继续录制", 2)
            else:
                self.recorder.pause()
                if self.hotkeys_enabled:
                    self._flash_status("已暂停，按 F10 继续", 3)
                elif self._tray_ready:
                    self._flash_status("已暂停，可从托盘菜单继续", 3)
                else:
                    self._flash_status("已暂停", 3)
        except Exception:
            pass
        self._update_record_buttons()

    # ---------------------------------------------------------------- 录制流程
    def _validate_start(self):
        source = self._source_dict()
        if source is None:
            if self.source_var.get() == "window":
                msg = "请先选择或点选要录制的窗口"
            elif self.source_var.get() == "region":
                msg = "请先点击“框选区域”选择录制范围"
            else:
                msg = "请先选择录制画面"
            return None, msg
        kind = source["type"]
        if kind == "window":
            hwnd = source["hwnd"]
            if not winutil.exists(hwnd):
                return None, "目标窗口已关闭，请重新选择"
            if winutil.is_minimized(hwnd):
                return None, "目标窗口已最小化，请先恢复窗口或重新选择"
            if not winutil.is_window_visible(hwnd):
                return None, "目标窗口当前不可见，请重新选择"
            rect = winutil.get_rect(hwnd)
            if rect is None or rect[2] - rect[0] < 16 or rect[3] - rect[1] < 16:
                return None, "目标窗口尺寸过小，请重新选择"
        elif kind == "region":
            l, t, w, h = source["rect"]
            if w < 16 or h < 16:
                return None, "录制区域太小，请重新框选"
        elif kind == "fullscreen":
            try:
                if self._monitor_index() >= len(self.monitors):
                    return None, "显示器信息无效，请重新选择显示器"
            except Exception:
                return None, "显示器信息无效，请重新选择显示器"
        try:
            os.makedirs(self.output_dir, exist_ok=True)
            usage = shutil.disk_usage(self.output_dir)
            free = usage.free
            if free < 500 * 1024 * 1024:
                return None, "输出磁盘剩余空间不足 500 MB，请更改输出目录或清理磁盘"
            if free < 2 * 1024 * 1024 * 1024:
                if not self._main_window_visible():
                    return None, "输出磁盘剩余空间不足 2 GB，请显示主窗口确认后再开始录制"
                ok = self._dialog(
                    messagebox.askyesno,
                    "磁盘空间提醒",
                    "输出磁盘剩余空间不足 2 GB，长时间录制可能写满磁盘。\n仍要开始录制吗？",
                    parent=self.root,
                )
                if not ok:
                    return None, "已取消"
        except Exception as e:
            return None, "输出目录不可用：%s" % e
        return source, None

    def _start_flow(self):
        if self._modal_depth or not self._hotkey_allowed():
            return
        if getattr(self, "_ai_busy", False):
            self._alert("正在生成字幕", "请等字幕生成完成后再开始新的录制。", "warning")
            return
        source, err = self._validate_start()
        if source is None:
            if err and err != "已取消":
                self._alert("还不能开始录制", err, "warning")
            return
        if self.countdown > 0:
            self._begin_countdown(source)
        else:
            self._pending_source = source
            self._start_capture()

    def _begin_countdown(self, source):
        self._pending_source = source
        self._countdown_source = source
        self._countdown_left = self.countdown
        self._countdown_active = True
        self._stop_monitor()
        self._sync_control_states()
        self._update_record_buttons()
        if self._flash_after is not None:
            try:
                self.root.after_cancel(self._flash_after)
            except Exception:
                pass
            self._flash_after = None
        if not self._main_window_visible():
            self._tray_notify(
                "录屏工作台",
                "录制将在 %d 秒后开始。右键托盘图标可取消倒计时。" % self.countdown,
                "info",
            )
        self._countdown_tick()

    def _countdown_tick(self):
        self._countdown_after = None
        if not self._countdown_active:
            return
        n = self._countdown_left
        if n <= 0:
            self._countdown_active = False
            self._clear_countdown_overlay()
            self._sync_control_states()
            self._update_record_buttons()
            self._start_capture()
            return
        self._show_countdown(str(n))
        text = "%d 秒后开始录制" % n
        if self.hotkeys_enabled:
            text += " · F9 取消 · 开始后按 F9 停止 / F10 暂停"
        elif self._tray_ready:
            text += " · 右键托盘图标可取消"
        self.status_var.set(text)
        self._countdown_left -= 1
        self._countdown_after = self.root.after(1000, self._countdown_tick)

    def _show_countdown(self, text):
        try:
            c = self.preview_canvas
            c.itemconfigure(self._countdown_item, text=text, state="normal")
        except Exception:
            pass

    def _clear_countdown_overlay(self):
        if self._countdown_after is not None:
            try:
                self.root.after_cancel(self._countdown_after)
            except Exception:
                pass
            self._countdown_after = None
        try:
            self.preview_canvas.itemconfigure(self._countdown_item, state="hidden")
        except Exception:
            pass

    def _cancel_countdown(self):
        if not self._countdown_active:
            return
        self._countdown_active = False
        self._pending_source = None
        self._clear_countdown_overlay()
        self._sync_control_states()
        self._update_record_buttons()
        self.status_var.set("已取消")
        self._restart_monitor()
        self._schedule_save()

    def _start_capture(self):
        source = self._pending_source
        self._pending_source = None
        self._countdown_source = None
        if source is None:
            return
        if not self._stop_monitor():
            self.status_var.set("声音设备尚未释放，请稍后重试")
            self.root.after(1500, self._restart_monitor)
            self._alert(
                "暂时无法开始录制",
                "声音电平检测还没有释放音频设备，请稍等一两秒再开始。",
                "warning",
            )
            return
        with self._preview_lock:
            self._preview_paused = True
        self._minimize_windows_for_record()
        base = "%s_%s" % (self.prefix, datetime.now().strftime("%Y%m%d_%H%M%S"))
        try:
            rec = recorder.Recorder(
                source=source,
                out_dir=self.output_dir,
                base_name=base,
                layout=self.layout_var.get(),
                fill=self._fill_code(),
                crop=tuple(self.crop_pos),
                fps=self.fps,
                quality=self.quality,
                use_system=bool(self.use_system_var.get()),
                use_mic=bool(self.use_mic_var.get()),
                system_device=self.system_device_var.get(),
                mic_device=self.mic_device_var.get(),
                sys_gain=float(self.sys_gain_var.get()) / 100.0,
                mic_gain=float(self.mic_gain_var.get()) / 100.0,
                on_event=lambda msg: self._event_q.put(msg),
                on_level=self._on_monitor_levels,
            )
            rec.start()
        except Exception as e:
            self._restore_windows_after_record()
            with self._preview_lock:
                self._preview_paused = False
            self._restart_monitor()
            self._sync_control_states()
            self._update_record_buttons()
            self.status_var.set("无法开始录制")
            self._alert("无法开始录制", str(e), "error")
            return
        self.recorder = rec
        self.recording = True
        self._stopping = False
        self._ai_stage = ""
        self._clear_ai_mic(remove_file=True)
        self._last_elapsed = 0.0
        self.timer_var.set("00:00:00")
        # 开始新录制时立即移走上一轮“已保存：xxx”，避免录制中误读当前产物。
        self.result_var.set("正在录制，停止后将保存为新文件…")
        with self._levels_lock:
            self._levels = {"system": 0.0, "mic": 0.0}
        self._sync_control_states()
        self._update_record_buttons()
        self.status_var.set(self._recording_status_text())
        self._flash_after = None
        if not self._main_window_visible():
            self._tray_notify(
                "录屏工作台",
                "录制已开始。右键托盘图标可停止、暂停或显示主窗口。",
                "info",
            )

    def _recording_status_text(self):
        if self.hotkeys_enabled:
            return "正在录制 · F9 停止 · F10 暂停"
        if self._tray_ready:
            return "正在录制 · 托盘菜单可停止/暂停"
        return "正在录制"

    def _stop_recording(self, auto=False):
        if not self.recording or self._stopping:
            return
        rec = self.recorder
        if rec is None:
            return
        self._stopping = True
        self._last_elapsed = rec.elapsed()
        self._sync_control_states()
        self._update_record_buttons()
        self.status_var.set("正在合成视频…")
        if self._flash_after is not None:
            try:
                self.root.after_cancel(self._flash_after)
            except Exception:
                pass
            self._flash_after = None

        def work():
            mic_path = None
            try:
                paths = rec.stop()
                mic_path = getattr(rec, "mic_path", None)
                err = None
            except Exception as e:
                paths = None
                err = str(e)
            try:
                self.root.after(0, lambda: self._on_stop_done(paths, err, mic_path))
            except Exception:
                pass

        threading.Thread(target=work, name="stop-recording", daemon=True).start()

    def _on_stop_done(self, paths, err, mic_path=None):
        self._clear_ai_mic(remove_file=True)
        new_mic = mic_path if (mic_path and os.path.isfile(mic_path)) else None
        self.recording = False
        self._stopping = False
        self.recorder = None
        if self._tray_ready:
            # 托盘模式下停止后不弹回主窗口、不抢焦点，只通过托盘通知。
            self._minimized_by_app = False
            self._main_was_visible = False
            self._ws_was_visible = False
        else:
            self._restore_windows_after_record()
        with self._preview_lock:
            self._preview_paused = False
        self._sync_control_states()
        self._update_record_buttons()
        self._restart_monitor()
        self.status_var.set("已完成" if paths else "录制失败")
        self.timer_var.set("00:00:00")
        if paths:
            self._show_result(paths)
            self._ai_mic_path = new_mic
            self._update_ai_button()
            self._flash_status("成片已保存", 4)
            if not self._closing and not self._main_window_visible():
                names = "、".join(os.path.basename(p) for p in paths)
                text = "已保存：%s" % names
                if len(paths) == 1:
                    text += "\n" + self.output_dir
                if self._ai_mic_path:
                    text += "\n右键托盘图标可生成 AI 字幕。"
                self._tray_notify("录制完成", text, "info")
        else:
            self.result_var.set("未生成成片，临时文件可能仍保留（详见提示）")
            if not self._closing:
                self._alert("录制未完成", err or "未知错误", "error")
        self._update_preview_source()
        self._save_config_now()
        if self._closing:
            self._finish_close()

    def _show_result(self, paths, label="已保存："):
        self._result_paths = list(paths)
        try:
            names = "、".join(os.path.basename(p) for p in paths)
            self.result_var.set(label + names)
            self._play_menu.delete(0, "end")
            playable = [
                p for p in paths
                if str(p).lower().endswith((".mp4", ".mkv", ".mov", ".m4v", ".webm"))
            ]
            for p in playable:
                self._play_menu.add_command(label=os.path.basename(p), command=lambda p=p: self._open_path(p))
            self.play_btn.configure(state="normal" if playable else "disabled")
            self.open_result_btn.configure(state="normal")
        except Exception:
            pass
        self._update_ai_button()

    def _update_ai_button(self):
        btn = getattr(self, "subtitle_btn", None)
        if btn is None:
            return
        try:
            if getattr(self, "_ai_busy", False):
                btn.configure(text="生成字幕中…", state="disabled")
                return
            ready = bool(
                getattr(self, "_ai_mic_path", None)
                and os.path.isfile(self._ai_mic_path)
                and getattr(self, "_result_paths", None)
                and not self.recording
                and not self._stopping
                and not self._countdown_active
                and not self._closing
            )
            btn.configure(text="生成字幕（AI）", state="normal" if ready else "disabled")
        except Exception:
            pass

    def _clear_ai_mic(self, remove_file=True):
        p = getattr(self, "_ai_mic_path", None)
        self._ai_mic_path = None
        if remove_file and p:
            try:
                os.remove(p)
                try:
                    os.rmdir(os.path.dirname(p))
                except OSError:
                    pass
            except OSError:
                pass
        self._update_ai_button()

    def _cleanup_stale_ai_cache(self):
        """清理上次崩溃遗留的会话字幕音频/工作目录；不碰 24 小时内的文件。"""
        try:
            cache = os.path.join(self.output_dir, ".screenrec_ai")
            if not os.path.isdir(cache):
                return
            cutoff = time.time() - 24 * 3600
            for name in os.listdir(cache):
                p = os.path.join(cache, name)
                try:
                    if os.path.getmtime(p) < cutoff:
                        if os.path.isdir(p):
                            shutil.rmtree(p, ignore_errors=True)
                        else:
                            os.remove(p)
                except Exception:
                    pass
            try:
                os.rmdir(cache)
            except OSError:
                pass
        except Exception:
            pass

    def _generate_subtitles(self):
        if self._closing or getattr(self, "_ai_busy", False):
            return
        if not self._hotkey_allowed():
            return
        if self.recording or self._stopping or self._countdown_active:
            self._alert("暂时不能生成字幕", "请先结束当前录制。", "warning")
            return
        if not self._result_paths or not self._ai_mic_path or not os.path.isfile(self._ai_mic_path):
            self._alert(
                "没有可用的字幕音轨",
                "请先完成一次带麦克风的录制，再点“生成字幕（AI）”。",
                "info",
            )
            return
        videos = [
            p for p in self._result_paths
            if str(p).lower().endswith((".mp4", ".mkv", ".mov", ".m4v", ".webm")) and os.path.isfile(p)
        ]
        if not videos:
            self._alert("没有找到可加字幕的成片", "当前结果里没有视频文件。", "warning")
            return
        mic = self._ai_mic_path
        out_dir = os.path.dirname(videos[0])
        self._ai_busy = True
        self._ai_stage = "正在生成字幕…"
        self.status_var.set(self._ai_stage)
        self._update_ai_button()
        self._update_record_buttons()
        if not self._main_window_visible():
            self._tray_notify(
                "录屏工作台",
                "正在生成字幕：将使用模型装载器的语音识别（ASR）。",
                "info",
            )

        def progress(msg):
            self._ai_stage = str(msg)

        def work():
            try:
                res = subtitles.generate_subtitles(
                    mic_pcm_path=mic,
                    video_paths=videos,
                    out_dir=out_dir,
                    loader_dir=self.model_loader_dir,
                    app_dir=app_dir(),
                    progress=progress,
                    selected_model_id=self.asr_model_id,
                    choose_model=self._ask_subtitle_model,
                    choose_replace=self._ask_subtitle_replace,
                )
            except subtitles.SubtitleCancelled:
                try:
                    self.root.after(0, self._on_subtitles_cancelled)
                except Exception:
                    pass
                return
            except Exception as e:
                msg = str(e)
                try:
                    self.root.after(0, lambda: self._on_subtitles_error(msg))
                except Exception:
                    pass
                return
            try:
                self.root.after(0, lambda: self._on_subtitles_done(res))
            except Exception:
                pass

        threading.Thread(target=work, name="ai-subtitles", daemon=True).start()

    def _on_subtitles_done(self, result):
        self._ai_busy = False
        self._ai_stage = ""
        try:
            loader_info = result.get("loader") or {}
            model = loader_info.get("model") or {}
            if model.get("modelId"):
                self.asr_model_id = str(model.get("modelId"))
                self.asr_model_name = str(model.get("name") or "")
            if loader_info.get("loader_dir"):
                self.model_loader_dir = str(loader_info.get("loader_dir"))
            self._schedule_save()
        except Exception:
            pass
        self._clear_ai_mic(remove_file=True)
        if self._closing:
            return
        outputs = []
        try:
            outputs.extend(list(result.get("videos") or []))
            srt = result.get("srt")
            if srt:
                outputs.append(srt)
        except Exception:
            outputs = []
        self._update_record_buttons()
        if outputs:
            self._show_result(outputs, "字幕成片：")
            self._flash_status("字幕已生成", 4)
            if not self._main_window_visible():
                names = "、".join(os.path.basename(p) for p in outputs)
                self._tray_notify(
                    "字幕已生成",
                    "已保存：%s\n原始成片仍保留在输出目录。" % names,
                    "info",
                )
        else:
            self.status_var.set("字幕生成失败")
            self._alert("字幕生成失败", "没有生成字幕文件。", "error")
        self._update_ai_button()

    def _on_subtitles_error(self, msg):
        self._ai_busy = False
        self._ai_stage = ""
        self._update_record_buttons()
        self.status_var.set("字幕生成失败")
        self._update_ai_button()
        if not self._closing:
            self._alert(
                "生成字幕失败",
                msg + "\n\n可在“设置 → AI 字幕”里查看连接状态。",
                "error",
            )

    def _on_subtitles_cancelled(self):
        self._ai_busy = False
        self._ai_stage = ""
        self._update_record_buttons()
        self.status_var.set("已取消生成字幕")
        self._update_ai_button()
        if not self._closing:
            self._flash_status("已取消生成字幕", 4)

    def _open_path(self, path):
        try:
            os.startfile(path)
        except Exception as e:
            self._flash_status("打开失败：%s" % e, 4)

    def open_result_folder(self):
        if not self._result_paths:
            return
        p = self._result_paths[0]
        try:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(p)])
        except Exception:
            try:
                os.startfile(os.path.dirname(p))
            except Exception:
                pass

    def open_output_dir(self):
        try:
            os.makedirs(self.output_dir, exist_ok=True)
            os.startfile(self.output_dir)
        except Exception as e:
            self._flash_status("打开文件夹失败：%s" % e, 4)

    # ------------------------------------------------------------- 恢复/关闭
    def _check_pending(self):
        if self._closing or not self._main_window_visible():
            return
        self._pending_checked = True
        try:
            sessions = recorder.scan_pending_sessions(self.output_dir)
        except Exception:
            sessions = []
        if not sessions:
            return
        ans = self._dialog(
            messagebox.askyesnocancel,
            "发现未完成的录制",
            "发现 %d 个上次未完成（或异常退出）的录制。\n\n"
            "“是”：尝试恢复为成片\n“否”：删除这些临时文件\n“取消”：保留，下次启动再提示"
            % len(sessions),
            parent=self.root,
        )
        if ans is True:
            self._recover_sessions(sessions)
        elif ans is False:
            for d in sessions:
                shutil.rmtree(d, ignore_errors=True)
            recorder.cleanup_empty_tmp_root(self.output_dir)
            self._flash_status("已清理未完成的临时文件", 4)

    def _recover_sessions(self, sessions):
        if getattr(self, "_recovering", False):
            return
        self._recovering = True
        self.record_btn.configure(state="disabled", text="正在恢复…")
        self.status_var.set("正在恢复未完成的录制…")
        results = []
        errors = []

        def work():
            for d in sessions:
                try:
                    paths = recorder.recover_session(d)
                    results.extend(paths)
                except Exception as e:
                    errors.append("%s：%s" % (os.path.basename(d), e))
            try:
                self.root.after(0, lambda: done())
            except Exception:
                pass

        def done():
            self._recovering = False
            self._update_record_buttons()
            if results:
                self._show_result(results)
                self._flash_status("已恢复 %d 个文件" % len(results), 5)
            if errors:
                self.status_var.set("恢复完成，部分失败")
                self._alert(
                    "恢复未完成录制",
                    "以下临时录制无法恢复，已保留：\n\n" + "\n".join(errors[:3]),
                    "warning",
                )
            elif not results:
                self.status_var.set("恢复失败")
            self._schedule_save()

        threading.Thread(target=work, name="recover-sessions", daemon=True).start()

    def on_close(self):
        if self._closing or self._modal_depth:
            return
        if self._tray_ready and self.close_to_tray:
            # 关闭主窗口只收进托盘；退出请用托盘菜单或关闭此选项后的退出流程。
            self._hide_main_to_tray(notice=True)
            return
        self._exit_with_confirm()

    def _exit_with_confirm(self):
        if self._closing:
            return
        if self._countdown_active:
            self._cancel_countdown()
        if self.recording or self._stopping:
            if self._stopping:
                self._closing = True
                return
            ok = self._dialog(
                messagebox.askyesno,
                "正在录制",
                "正在录制中，停止并保存成片后退出？",
                parent=self.root,
            )
            if not ok:
                return
            self._closing = True
            self._stop_recording()
            return
        self._finish_close()

    def _finish_close(self):
        if self._closing and (self.recording or self._stopping):
            return
        self._closing = True
        self._stop_monitor()
        # 预览线程
        self._preview_stop.set()
        t = self._preview_thread
        if t is not None and t.is_alive():
            t.join(timeout=1.5)
        try:
            self._clear_countdown_overlay()
        except Exception:
            pass
        for attr in ("_after_tick", "_save_after", "_open_after"):
            after_id = getattr(self, attr, None)
            if after_id is not None:
                try:
                    self.root.after_cancel(after_id)
                except Exception:
                    pass
                setattr(self, attr, None)
        try:
            self._save_config_now()
        except Exception:
            pass
        try:
            self._close_settings()
        except Exception:
            pass
        try:
            self._clear_ai_mic(remove_file=True)
        except Exception:
            pass
        try:
            if self._tray is not None:
                self._tray.stop()
        except Exception:
            pass
        self._tray = None
        self._tray_ready = False
        try:
            self.root.destroy()
        except Exception:
            pass


def make_root():
    global DND_READY
    DND_READY = False
    root = tk.Tk()
    if HAS_DND and TkinterDnD is not None:
        try:
            # 用 require 注入 TkDND：失败时仍能保留一个干净的 Tk 根窗口，
            # 不会像 TkinterDnD.Tk() 那样在初始化失败时弹出多余的 “tk” 窗口。
            TkinterDnD.require(root)
            DND_READY = True
        except Exception:
            DND_READY = False
    return root


def main():
    root = make_root()
    try:
        App(root)
    except Exception as e:
        try:
            messagebox.showerror(APP_TITLE, "启动失败：%s" % e, parent=root)
        except Exception:
            pass
        try:
            root.destroy()
        except Exception:
            pass
        return
    root.mainloop()


if __name__ == "__main__":
    main()

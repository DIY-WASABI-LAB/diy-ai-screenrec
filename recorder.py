"""录屏工作台录制核心：抓屏、双通道音频、ffmpeg 实时编码与封装。"""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import threading
import time
import traceback
import warnings
from datetime import datetime

import mss
import numpy as np
import soundcard as sc
import imageio_ffmpeg
from PIL import Image

import winutil

# soundcard 在数据不连续时会频繁发出警告；界面上另有电平与错误提示。
warnings.filterwarnings("ignore", message="data discontinuity in recording")

SAMPLE_RATE = 48000
CHANNELS = 2
BLOCK = 1024
PORT_W, PORT_H = 1080, 1920
TMP_DIRNAME = ".screenrec_tmp"
CRF = {"standard": 23, "high": 20, "ultra": 18}
QUALITY_LABELS = {"standard": "标准", "high": "高清", "ultra": "超清"}
FPS_CHOICES = (20, 25, 30, 60)

CREATE_NO_WINDOW = 0x08000000
PORTRAIT_RATIO = PORT_W / PORT_H


# ---------------------------------------------------------------------------
# 音频设备
# ---------------------------------------------------------------------------

def _com_init_audio_thread():
    """在音频工作线程初始化 COM；Tk/冻结 GUI 主线程可能已把 COM 初始化为 STA。"""
    try:
        # COINIT_MULTITHREADED = 0x0；S_OK=0 / S_FALSE=1 都表示本线程可使用 COM。
        hr = int(ctypes.windll.ole32.CoInitializeEx(None, 0x0))
        return hr in (0, 1)
    except Exception:
        return False


def _com_uninit_audio_thread(initialized):
    if initialized:
        try:
            ctypes.windll.ole32.CoUninitialize()
        except Exception:
            pass


def _all_devices():
    try:
        return list(sc.all_microphones(include_loopback=True))
    except Exception:
        return []


def list_loopback_devices():
    """系统回放（输出扬声器）loopback 设备名列表。"""
    return [m.name for m in _all_devices() if bool(m.isloopback)]


def list_mic_devices():
    """物理/虚拟麦克风（输入）设备名列表。"""
    return [m.name for m in _all_devices() if not bool(m.isloopback)]


def default_loopback_name():
    try:
        return sc.default_speaker().name
    except Exception:
        loops = list_loopback_devices()
        return loops[0] if loops else None


def default_mic_name():
    try:
        return sc.default_microphone().name
    except Exception:
        mics = list_mic_devices()
        return mics[0] if mics else None


def find_device(name, loopback):
    if not name:
        return None
    for m in _all_devices():
        try:
            if bool(m.isloopback) == bool(loopback) and m.name == name:
                return m
        except Exception:
            continue
    return None


def _resolve_device(name, loopback):
    target = find_device(name, loopback)
    if target is None:
        target = find_device(
            default_loopback_name() if loopback else default_mic_name(), loopback
        )
    if target is None:
        names = list_loopback_devices() if loopback else list_mic_devices()
        if names:
            target = find_device(names[0], loopback)
    return target


def _open_audio(name, loopback):
    target = _resolve_device(name, loopback)
    if target is None:
        return None
    rec = target.recorder(samplerate=SAMPLE_RATE, channels=CHANNELS, blocksize=BLOCK)
    rec.__enter__()
    return rec


def _peak(data):
    if data is None:
        return 0.0
    try:
        arr = np.asarray(data, dtype=np.float32)
        if arr.size == 0:
            return 0.0
        return float(np.max(np.abs(arr)))
    except Exception:
        return 0.0


def _to_stereo(x):
    if x is None:
        return None
    try:
        arr = np.asarray(x, dtype=np.float32)
    except Exception:
        return None
    if arr.size == 0:
        return None
    if arr.ndim == 1:
        arr = np.stack([arr, arr], axis=1)
    elif arr.shape[1] == 1:
        arr = np.repeat(arr, 2, axis=1)
    elif arr.shape[1] > 2:
        arr = arr[:, :2]
    return np.ascontiguousarray(arr)


class AudioMonitor:
    """空闲时持续读取设备电平，用于界面上的声音电平条。"""

    def __init__(self, use_system, use_mic, system_device, mic_device, on_level, on_event=None):
        self.use_system = bool(use_system)
        self.use_mic = bool(use_mic)
        self.system_device = system_device
        self.mic_device = mic_device
        self.on_level = on_level
        self.on_event = on_event
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="audio-monitor", daemon=True)
        self._thread.start()

    def stop(self):
        """停止电平线程；返回是否已确认线程退出（设备已释放）。"""
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=3.0)
        alive = t is not None and t.is_alive()
        if not alive:
            self._thread = None
        return not alive

    def _emit(self, msg):
        if self.on_event:
            try:
                self.on_event(msg)
            except Exception:
                pass

    def _emit_levels(self, levels):
        if self.on_level:
            try:
                self.on_level(levels)
            except Exception:
                pass

    def _run(self):
        recs = []
        com_ready = _com_init_audio_thread()
        try:
            if self.use_system:
                try:
                    rec = _open_audio(self.system_device, True)
                    if rec is not None:
                        recs.append(("system", rec))
                except Exception as e:
                    self._emit("系统声音设备不可用: %s" % e)
            if self.use_mic:
                try:
                    rec = _open_audio(self.mic_device, False)
                    if rec is not None:
                        recs.append(("mic", rec))
                except Exception as e:
                    self._emit("麦克风设备不可用: %s" % e)
            if not recs:
                self._emit_levels({"system": None, "mic": None})
                return
            while not self._stop.is_set():
                levels = {"system": None, "mic": None}
                for key, rec in recs:
                    try:
                        data = rec.record(BLOCK)
                        levels[key] = _peak(data)
                    except Exception:
                        levels[key] = None
                self._emit_levels(levels)
        except Exception as e:
            self._emit("声音电平检测异常: %s" % e)
            self._emit_levels({"system": None, "mic": None})
        finally:
            for _key, rec in recs:
                try:
                    rec.__exit__(None, None, None)
                except Exception:
                    pass
            _com_uninit_audio_thread(com_ready)


# ---------------------------------------------------------------------------
# 抓屏
# ---------------------------------------------------------------------------

class SourceGrabber:
    """抓取一个录制来源（全屏/窗口/区域）。一个实例只在一个线程里使用。"""

    def __init__(self, source):
        self.source = dict(source or {})
        self._sct = mss.mss()

    def close(self):
        try:
            self._sct.close()
        except Exception:
            pass

    def rect(self):
        s = self.source
        kind = s.get("type")
        if kind == "fullscreen":
            try:
                idx = int(s.get("monitor", 0))
                monitors = self._sct.monitors
                if idx < 0 or idx >= len(monitors):
                    idx = 0
                m = monitors[idx]
                return {
                    "left": int(m["left"]),
                    "top": int(m["top"]),
                    "width": int(m["width"]),
                    "height": int(m["height"]),
                }
            except Exception:
                return None
        if kind == "region":
            try:
                l, t, w, h = s.get("rect", [0, 0, 0, 0])
                if int(w) < 8 or int(h) < 8:
                    return None
                return {"left": int(l), "top": int(t), "width": int(w), "height": int(h)}
            except Exception:
                return None
        if kind == "window":
            hwnd = s.get("hwnd")
            if not hwnd or not winutil.exists(hwnd):
                return None
            if winutil.is_minimized(hwnd) or not winutil.is_window_visible(hwnd):
                return None
            rect = winutil.get_rect(hwnd)
            if rect is None:
                return None
            l, t, r, b = rect
            if r - l < 16 or b - t < 16:
                return None
            return {"left": l, "top": t, "width": r - l, "height": b - t}
        return None

    def grab(self, target_size=None):
        """返回 RGB numpy 数组；来源不可用或抓取失败时返回 None。"""
        rect = self.rect()
        if rect is None:
            return None
        try:
            raw = np.asarray(self._sct.grab(rect))
        except Exception:
            return None
        if raw is None or raw.size == 0:
            return None
        try:
            rgb = np.ascontiguousarray(raw[:, :, :3][:, :, ::-1])
        except Exception:
            return None
        if target_size is not None:
            tw, th = int(target_size[0]), int(target_size[1])
            if tw > 0 and th > 0 and (rgb.shape[1], rgb.shape[0]) != (tw, th):
                try:
                    rgb = np.ascontiguousarray(
                        Image.fromarray(rgb).resize((tw, th), Image.BILINEAR)
                    )
                except Exception:
                    return None
        return rgb


# ---------------------------------------------------------------------------
# 画幅与构图
# ---------------------------------------------------------------------------

def clamp_pos(v):
    try:
        return max(0.0, min(1.0, float(v)))
    except Exception:
        return 0.5


def crop_rect_for(w, h, pos=(0.5, 0.5)):
    """9:16 铺满裁剪矩形 (x, y, cw, ch)，pos 为可移动方向的 0..1 位置。"""
    w, h = int(w), int(h)
    px, py = clamp_pos(pos[0]), clamp_pos(pos[1])
    if w <= 0 or h <= 0:
        return (0, 0, max(2, w), max(2, h))
    if w / h > PORTRAIT_RATIO:
        ch = h
        cw = max(2, min(w, int(round(h * PORTRAIT_RATIO))))
        x = int(round((w - cw) * px))
        y = 0
    else:
        cw = w
        ch = max(2, min(h, int(round(w / PORTRAIT_RATIO))))
        x = 0
        y = int(round((h - ch) * py))
    return (x, y, cw, ch)


def landscape_filter():
    return "scale=trunc(iw/2)*2:trunc(ih/2)*2:flags=bicubic,format=yuv420p"


def portrait_filter(src_w, src_h, fill="fill", crop=(0.5, 0.5)):
    if fill == "fit":
        return (
            "scale=%d:%d:force_original_aspect_ratio=decrease:flags=lanczos,"
            "pad=%d:%d:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,format=yuv420p"
            % (PORT_W, PORT_H, PORT_W, PORT_H)
        )
    x, y, cw, ch = crop_rect_for(src_w, src_h, crop)
    return (
        "crop=%d:%d:%d:%d,scale=%d:%d:flags=lanczos,setsar=1,format=yuv420p"
        % (cw, ch, x, y, PORT_W, PORT_H)
    )


# ---------------------------------------------------------------------------
# ffmpeg 封装
# ---------------------------------------------------------------------------

def ffmpeg_exe():
    return imageio_ffmpeg.get_ffmpeg_exe()


def warmup_ffmpeg():
    """启动时预热 ffmpeg（首次运行可能被杀毒软件扫描，避免卡住第一次录制）。"""
    try:
        subprocess.run(
            [ffmpeg_exe(), "-hide_banner", "-version"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
            timeout=30,
        )
    except Exception:
        pass


def _run_ffmpeg(args):
    cmd = [ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error"] + list(args)
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception as e:
        raise RuntimeError("无法启动 ffmpeg: %s" % e)
    if proc.returncode != 0:
        tail = (proc.stderr or b"").decode("utf-8", "replace").strip()[-800:]
        raise RuntimeError(tail or "ffmpeg 处理失败（返回码 %s）" % proc.returncode)


def _audio_input_args(audio_path):
    return ["-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS), "-i", audio_path]


def _mux_copy(video_path, audio_path, out_path, has_audio, recover=False):
    args = []
    if recover:
        args += ["-fflags", "+genpts+discardcorrupt"]
    args += ["-i", video_path]
    if has_audio:
        if recover:
            args += ["-fflags", "+genpts+discardcorrupt"]
        args += _audio_input_args(audio_path)
    args += ["-map", "0:v:0"]
    if has_audio:
        args += ["-map", "1:a:0", "-c:a", "aac", "-b:a", "128k", "-af", "apad"]
    else:
        args += ["-an"]
    args += ["-c:v", "copy"]
    if has_audio:
        args += ["-shortest"]
    args += ["-movflags", "+faststart", out_path]
    _run_ffmpeg(args)


def _transcode_portrait(video_path, audio_path, out_path, src_w, src_h, fill, crop, crf, has_audio, recover=False):
    vf = portrait_filter(src_w, src_h, fill, crop)
    args = []
    if recover:
        args += ["-fflags", "+genpts+discardcorrupt"]
    args += ["-i", video_path]
    if has_audio:
        if recover:
            args += ["-fflags", "+genpts+discardcorrupt"]
        args += _audio_input_args(audio_path)
    args += ["-map", "0:v:0"]
    if has_audio:
        args += ["-map", "1:a:0"]
    args += ["-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", str(int(crf)), "-pix_fmt", "yuv420p"]
    if has_audio:
        args += ["-c:a", "aac", "-b:a", "128k", "-af", "apad", "-shortest"]
    else:
        args += ["-an"]
    args += ["-movflags", "+faststart", out_path]
    _run_ffmpeg(args)


def unique_base(out_dir, base):
    base = (base or "录屏").strip() or "录屏"
    i = 0
    while True:
        cand = base if i == 0 else "%s_%d" % (base, i)
        if not any(
            os.path.exists(os.path.join(out_dir, cand + suffix + ".mp4"))
            for suffix in ("", "_横屏", "_竖屏")
        ):
            return cand
        i += 1


def finalize_media(tmp_video, tmp_audio, meta, recover=False):
    """把中间片（video.mkv + audio.pcm）按配置导出成片，返回成片路径列表。"""
    if not (os.path.isfile(tmp_video) and os.path.getsize(tmp_video) > 0):
        raise RuntimeError("视频中间文件不存在或为空")
    out_dir = meta.get("out_dir")
    if not out_dir:
        raise RuntimeError("缺少输出目录信息")
    os.makedirs(out_dir, exist_ok=True)
    base = unique_base(out_dir, meta.get("base_name") or "录屏")
    layout = meta.get("layout") or "landscape"
    fill = meta.get("fill") or "fill"
    crop = meta.get("crop") or [0.5, 0.5]
    src_size = meta.get("source_size") or [PORT_W, PORT_H]
    try:
        src_w, src_h = int(src_size[0]), int(src_size[1])
    except Exception:
        src_w, src_h = PORT_W, PORT_H
    crf = meta.get("crf")
    if crf is None:
        crf = CRF.get(meta.get("quality"), 20)
    crf = int(crf)
    has_audio = bool(os.path.isfile(tmp_audio) and os.path.getsize(tmp_audio) > 0)

    if layout == "both":
        out_land = os.path.join(out_dir, base + "_横屏.mp4")
        out_port = os.path.join(out_dir, base + "_竖屏.mp4")
        _mux_copy(tmp_video, tmp_audio, out_land, has_audio, recover)
        _transcode_portrait(
            tmp_video, tmp_audio, out_port, src_w, src_h, fill, crop, crf, has_audio, recover
        )
        return [out_land, out_port]
    out = os.path.join(out_dir, base + ".mp4")
    _mux_copy(tmp_video, tmp_audio, out, has_audio, recover)
    return [out]


def cleanup_empty_tmp_root(out_dir):
    try:
        root = os.path.join(out_dir, TMP_DIRNAME)
        if os.path.isdir(root) and not os.listdir(root):
            os.rmdir(root)
    except Exception:
        pass


def _pid_alive(pid):
    """判断 PID 是否仍在运行；已退出但进程对象仍被其他句柄持有也不算存活。"""
    try:
        k32 = ctypes.windll.kernel32
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        k32.GetExitCodeProcess.restype = ctypes.c_int
        k32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = k32.OpenProcess(0x1000, 0, int(pid))
        if not handle:
            return False
        code = ctypes.c_uint32(0)
        ok = k32.GetExitCodeProcess(handle, ctypes.byref(code))
        k32.CloseHandle(handle)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    except Exception:
        return False


def scan_pending_sessions(out_dir):
    """扫描输出目录下可恢复的未完成录制，返回目录列表。"""
    result = []
    try:
        root = os.path.join(out_dir, TMP_DIRNAME)
        if not os.path.isdir(root):
            return result
        for name in sorted(os.listdir(root)):
            d = os.path.join(root, name)
            if not os.path.isdir(d):
                continue
            meta_path = os.path.join(d, "meta.json")
            video_path = os.path.join(d, "video.mkv")
            if not (os.path.isfile(meta_path) and os.path.isfile(video_path)):
                continue
            if os.path.getsize(video_path) <= 0:
                continue
            try:
                with open(meta_path, "r", encoding="utf-8-sig") as f:
                    meta = json.load(f)
            except Exception:
                continue
            pid = meta.get("pid")
            if pid and _pid_alive(pid):
                continue  # 另一个实例正在录制
            result.append(d)
    except Exception:
        pass
    return result


def recover_session(session_dir):
    """尝试把未完成录制的中间片导出成片；成功后清理该会话目录。"""
    meta_path = os.path.join(session_dir, "meta.json")
    video_path = os.path.join(session_dir, "video.mkv")
    audio_path = os.path.join(session_dir, "audio.pcm")
    with open(meta_path, "r", encoding="utf-8-sig") as f:
        meta = json.load(f)
    paths = finalize_media(video_path, audio_path, meta, recover=True)
    shutil.rmtree(session_dir, ignore_errors=True)
    cleanup_empty_tmp_root(meta.get("out_dir"))
    return paths


# ---------------------------------------------------------------------------
# 录制器
# ---------------------------------------------------------------------------

class Recorder:
    def __init__(
        self,
        source,
        out_dir,
        base_name,
        layout="portrait",
        fill="fill",
        crop=(0.5, 0.5),
        fps=30,
        quality="high",
        use_system=True,
        use_mic=True,
        system_device="",
        mic_device="",
        sys_gain=1.0,
        mic_gain=1.0,
        on_event=None,
        on_level=None,
    ):
        self.source = dict(source or {})
        self.out_dir = out_dir
        self.base_name = base_name
        self.layout = layout if layout in ("portrait", "landscape", "both") else "portrait"
        self.fill = fill if fill in ("fill", "fit") else "fill"
        self.crop = (clamp_pos(crop[0]), clamp_pos(crop[1]))
        self.fps = int(fps) if int(fps) in FPS_CHOICES else 30
        self.quality = quality if quality in CRF else "high"
        self.crf = CRF[self.quality]
        self.use_system = bool(use_system)
        self.use_mic = bool(use_mic)
        self.system_device = system_device or ""
        self.mic_device = mic_device or ""
        self.sys_gain = max(0.0, min(2.0, float(sys_gain)))
        self.mic_gain = max(0.0, min(2.0, float(mic_gain)))
        self.on_event = on_event
        self.on_level = on_level

        self.tmpdir = None
        self.tmp_video = None
        self.tmp_audio = None
        self.tmp_mic = None
        self.mic_path = None
        self.meta = {}
        self.source_size = None
        self.running = False
        self.paused = False
        self.failed = False
        self.error = ""
        self._started = False
        self._started_at = None
        self._stop_time = None
        self._paused_total = 0.0
        self._paused_at = None
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._need_rebase = False
        self._video_thread = None
        self._audio_thread = None
        self._grabber = None
        self._ffmpeg = None
        self._log_fh = None
        self._log_path = None
        self._frames_written = 0
        self._audio_frames = 0
        self._broken_emitted = False

    # ---------------------------------------------------------------- helpers
    def _emit(self, msg):
        if self.on_event:
            try:
                self.on_event(msg)
            except Exception:
                pass

    def _emit_levels(self, levels):
        if self.on_level:
            try:
                self.on_level(levels)
            except Exception:
                pass

    def _audio_dbg(self, msg):
        """把音频设备枚举/打开失败落到输出目录，供无控制台打包版定位问题。"""
        try:
            line = "%s [%s] %s\n" % (
                datetime.now().strftime("%H:%M:%S.%f")[:-3],
                threading.current_thread().name,
                str(msg),
            )
            with open(os.path.join(self.out_dir, "audio-debug.log"), "a", encoding="utf-8") as f:
                f.write(line)
        except Exception:
            pass

    def elapsed(self):
        if self._started_at is None:
            return 0.0
        end = self._stop_time if self._stop_time is not None else time.monotonic()
        paused = self._paused_total
        if self._paused_at is not None:
            paused += end - self._paused_at
        return max(0.0, end - self._started_at - paused)

    def pause(self):
        if self.running and not self._pause_event.is_set():
            self._paused_at = time.monotonic()
            self._pause_event.set()
            self.paused = True

    def resume(self):
        if self._pause_event.is_set():
            if self._paused_at is not None:
                self._paused_total += time.monotonic() - self._paused_at
                self._paused_at = None
            self._pause_event.clear()
            self.paused = False
            self._need_rebase = True

    def _tail_log(self):
        try:
            if self._log_path and os.path.isfile(self._log_path):
                with open(self._log_path, "rb") as f:
                    data = f.read()[-900:]
                return data.decode("utf-8", "replace").strip()
        except Exception:
            pass
        return ""

    def _write_frame(self, frame):
        if self._ffmpeg is None or self._ffmpeg.stdin is None:
            raise RuntimeError("视频编码进程不可用")
        try:
            self._ffmpeg.stdin.write(frame.tobytes())
        except Exception as e:
            if not self._broken_emitted:
                self._broken_emitted = True
                self.failed = True
                self.error = "视频编码进程已断开: %s" % e
                self._emit(self.error)
            self._stop_event.set()

    # ------------------------------------------------------------------ start
    def start(self):
        if self._started:
            return
        self._started = True
        try:
            os.makedirs(self.out_dir, exist_ok=True)
            tmp_root = os.path.join(self.out_dir, TMP_DIRNAME)
            os.makedirs(tmp_root, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
            self.tmpdir = os.path.join(tmp_root, "%s_%d" % (stamp, os.getpid()))
            n = 1
            while os.path.exists(self.tmpdir):
                self.tmpdir = os.path.join(tmp_root, "%s_%d_%d" % (stamp, os.getpid(), n))
                n += 1
            os.makedirs(self.tmpdir, exist_ok=False)
            self.tmp_video = os.path.join(self.tmpdir, "video.mkv")
            self.tmp_audio = os.path.join(self.tmpdir, "audio.pcm")
            self.tmp_mic = os.path.join(self.tmpdir, "mic.pcm")
            self.mic_path = None
            self._log_path = os.path.join(self.tmpdir, "ffmpeg.log")

            grabber = SourceGrabber(self.source)
            self._grabber = grabber
            rect = grabber.rect()
            if rect is None:
                raise RuntimeError("录制来源不可用：目标窗口可能已最小化、被关闭，或还没有选择录制画面")
            w, h = int(rect["width"]), int(rect["height"])
            if w < 16 or h < 16:
                raise RuntimeError("录制画面尺寸过小（%d×%d）" % (w, h))
            self.source_size = (w, h)

            self.meta = {
                "version": 2,
                "created": datetime.now().isoformat(timespec="seconds"),
                "pid": os.getpid(),
                "layout": self.layout,
                "fill": self.fill,
                "crop": [self.crop[0], self.crop[1]],
                "fps": self.fps,
                "quality": self.quality,
                "crf": self.crf,
                "source_size": [w, h],
                "out_dir": self.out_dir,
                "base_name": self.base_name,
                "source": self.source,
            }
            meta_path = os.path.join(self.tmpdir, "meta.json")
            with open(meta_path, "w", encoding="utf-8") as f:
                json.dump(self.meta, f, ensure_ascii=False, indent=1)

            vf = portrait_filter(w, h, self.fill, self.crop) if self.layout == "portrait" else landscape_filter()
            cmd = [
                ffmpeg_exe(),
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "-s",
                "%dx%d" % (w, h),
                "-r",
                str(self.fps),
                "-i",
                "pipe:0",
                "-an",
                "-vf",
                vf,
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                str(self.crf),
                "-pix_fmt",
                "yuv420p",
                "-f",
                "matroska",
                self.tmp_video,
            ]
            self._log_fh = open(self._log_path, "wb")
            self._ffmpeg = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=self._log_fh,
                creationflags=CREATE_NO_WINDOW,
            )

            self._stop_event.clear()
            self._pause_event.clear()
            self._need_rebase = False
            self._frames_written = 0
            self._audio_frames = 0
            self._paused_total = 0.0
            self._paused_at = None
            self._stop_time = None
            self.failed = False
            self.error = ""
            self.paused = False
            self._started_at = time.monotonic()
            self.running = True

            self._video_thread = threading.Thread(target=self._video_loop, name="rec-video", daemon=True)
            if self.use_system or self.use_mic:
                self._audio_thread = threading.Thread(target=self._audio_loop, name="rec-audio", daemon=True)
            self._video_thread.start()
            if self._audio_thread is not None:
                self._audio_thread.start()
        except Exception:
            self._started = False
            self.running = False
            if self._grabber is not None:
                try:
                    self._grabber.close()
                except Exception:
                    pass
                self._grabber = None
            self._close_ffmpeg(kill=True)
            self._cleanup_tmp(remove=True)
            raise

    # ------------------------------------------------------------- video loop
    def _video_loop(self):
        grabber = self._grabber
        fixed = self.source_size
        interval = 1.0 / float(self.fps)
        t0 = time.monotonic()
        frames = 0
        last = np.zeros((fixed[1], fixed[0], 3), dtype=np.uint8)
        last_missing_warn = 0.0
        last_slow_warn = 0.0
        try:
            while not self._stop_event.is_set():
                if self._pause_event.is_set():
                    time.sleep(0.02)
                    continue
                if self._need_rebase:
                    t0 = time.monotonic() - frames * interval
                    self._need_rebase = False
                now = time.monotonic()
                target = t0 + frames * interval
                if now < target:
                    time.sleep(min(0.02, target - now))
                    continue
                frame = grabber.grab(fixed)
                if frame is None:
                    if now - last_missing_warn > 2.0:
                        self._emit("目标窗口不可见（已最小化或关闭），画面暂停在上一帧")
                        last_missing_warn = now
                    frame = last
                else:
                    last = frame
                self._write_frame(frame)
                frames += 1
                now2 = time.monotonic()
                behind = int((now2 - t0) / interval) - frames
                if behind > 0:
                    for _ in range(min(behind, 4)):
                        self._write_frame(last)
                        frames += 1
                    if behind > self.fps and now2 - last_slow_warn > 5.0:
                        self._emit("画面抓取偏慢，已用重复帧保持音画同步；可降低帧率或缩小录制范围")
                        last_slow_warn = now2
                self._frames_written = frames
        except Exception as e:
            self.failed = True
            self.error = "画面录制异常: %s" % e
            self._emit(self.error)
            self._stop_event.set()
        finally:
            self._frames_written = frames
            try:
                grabber.close()
            except Exception:
                pass

    # ------------------------------------------------------------- audio loop
    def _audio_loop(self):
        sys_rec = None
        mic_rec = None
        mic_fh = None
        open_errors = []
        com_ready = _com_init_audio_thread()
        self._audio_dbg("audio thread COM init ready=%s" % com_ready)
        self._audio_dbg(
            "audio loop start use_system=%s use_mic=%s system_device=%r mic_device=%r"
            % (self.use_system, self.use_mic, self.system_device, self.mic_device)
        )
        try:
            try:
                for idx, dev in enumerate(sc.all_microphones(include_loopback=True)):
                    self._audio_dbg(
                        "device[%d] name=%r loopback=%s id=%r"
                        % (idx, getattr(dev, "name", None), bool(getattr(dev, "isloopback", False)), getattr(dev, "id", ""))
                    )
            except Exception:
                self._audio_dbg("enumerate devices failed:\n" + traceback.format_exc(limit=5))

            def open_channel(label, name, loopback):
                for attempt in (1, 2):
                    try:
                        rec = _open_audio(name, loopback)
                        if rec is None:
                            open_errors.append("%s: 设备未找到" % label)
                            self._audio_dbg("%s open returned None attempt=%d name=%r" % (label, attempt, name))
                        else:
                            target = _resolve_device(name, loopback)
                            self._audio_dbg(
                                "%s open ok attempt=%d requested=%r resolved=%r loopback=%s"
                                % (label, attempt, name, getattr(target, "name", None), loopback)
                            )
                        return rec
                    except Exception as e:
                        detail = "%s: %s: %s" % (label, type(e).__name__, e)
                        open_errors.append(detail)
                        self._audio_dbg("%s open failed attempt=%d: %s" % (label, attempt, traceback.format_exc(limit=6)))
                        if attempt == 1:
                            time.sleep(0.4)
                return None

            if self.use_system:
                sys_rec = open_channel("system", self.system_device, True)
                if sys_rec is None:
                    self._emit("系统声音设备不可用，将不录系统声音")
            if self.use_mic:
                mic_rec = open_channel("mic", self.mic_device, False)
                if mic_rec is None:
                    self._emit("麦克风设备不可用，将不录麦克风")
            if sys_rec is None and mic_rec is None:
                detail = " | ".join(open_errors)
                self._audio_dbg("no available audio channel: " + detail)
                short = ("；" + detail[:180]) if detail else ""
                self._emit("无可用音频通道，将只录制画面；详见 audio-debug.log" + short)
                return
            # 字幕只使用麦克风单轨，独立保存 48k 单声道 16bit PCM；
            # 与 audio.pcm 同时写，停止后再封装成 WAV 交给模型装载器 ASR。
            if mic_rec is not None and self.tmp_mic:
                try:
                    mic_fh = open(self.tmp_mic, "wb", buffering=0)
                except Exception as e:
                    mic_fh = None
                    self._emit("麦克风字幕音轨无法写入: %s" % e)
            with open(self.tmp_audio, "wb", buffering=0) as f:
                while not self._stop_event.is_set():
                    sys_data = None
                    mic_data = None
                    if sys_rec is not None:
                        sys_data = sys_rec.record(BLOCK)
                    if mic_rec is not None:
                        mic_data = mic_rec.record(BLOCK)
                    if not getattr(self, "_audio_first_block_logged", False) and (sys_data is not None or mic_data is not None):
                        self._audio_first_block_logged = True
                        self._audio_dbg(
                            "first audio block sys=%s mic=%s"
                            % (None if sys_data is None else getattr(sys_data, "shape", None),
                               None if mic_data is None else getattr(mic_data, "shape", None))
                        )
                    if self._pause_event.is_set():
                        continue
                    if mic_data is not None and mic_fh is not None:
                        mono = self._mic_mono(mic_data)
                        if mono is not None and len(mono):
                            try:
                                mic_fh.write(mono.tobytes())
                            except Exception as e:
                                self._emit("麦克风字幕音轨写入失败: %s" % e)
                                try:
                                    mic_fh.close()
                                except Exception:
                                    pass
                                mic_fh = None
                    mix, peaks = self._mix(sys_data, mic_data)
                    if mix is None:
                        continue
                    pcm = (np.clip(mix, -1.0, 1.0) * 32767.0).astype(np.int16)
                    f.write(pcm.tobytes())
                    self._audio_frames += len(pcm)
                    self._emit_levels(peaks)
        except Exception as e:
            self._audio_dbg("audio loop outer exception:\n" + traceback.format_exc(limit=8))
            self._emit("音频录制异常: %s" % e)
        finally:
            try:
                audio_size = os.path.getsize(self.tmp_audio) if self.tmp_audio and os.path.isfile(self.tmp_audio) else 0
                mic_size = os.path.getsize(self.tmp_mic) if self.tmp_mic and os.path.isfile(self.tmp_mic) else 0
                self._audio_dbg(
                    "audio loop end audio_frames=%s audio_pcm_bytes=%s mic_pcm_bytes=%s mic_path=%s"
                    % (self._audio_frames, audio_size, mic_size, self.mic_path)
                )
            except Exception:
                pass
            if mic_fh is not None:
                try:
                    mic_fh.close()
                except Exception:
                    pass
            for rec in (sys_rec, mic_rec):
                if rec is not None:
                    try:
                        rec.__exit__(None, None, None)
                    except Exception:
                        pass
            _com_uninit_audio_thread(com_ready)

    def _mic_mono(self, mic_data):
        try:
            a = _to_stereo(mic_data)
            if a is None or not len(a):
                return None
            mono = a.mean(axis=1)
            return (np.clip(mono, -1.0, 1.0) * 32767.0).astype(np.int16)
        except Exception:
            return None

    def _mix(self, sys_data, mic_data):
        arrs = []
        peaks = {"system": None, "mic": None}
        if sys_data is not None:
            a = _to_stereo(sys_data)
            if a is not None and len(a):
                a = a * self.sys_gain
                arrs.append(a)
                peaks["system"] = float(np.max(np.abs(a)))
        if mic_data is not None:
            b = _to_stereo(mic_data)
            if b is not None and len(b):
                b = b * self.mic_gain
                arrs.append(b)
                peaks["mic"] = float(np.max(np.abs(b)))
        if not arrs:
            return None, peaks
        n = min(len(a) for a in arrs)
        if n <= 0:
            return None, peaks
        mix = np.zeros((n, CHANNELS), dtype=np.float32)
        for a in arrs:
            mix += a[:n]
        return mix, peaks

    # ------------------------------------------------------------------- stop
    def _close_ffmpeg(self, kill=False):
        proc = self._ffmpeg
        self._ffmpeg = None
        if proc is not None:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except Exception:
                pass
            if kill:
                try:
                    proc.kill()
                except Exception:
                    pass
            try:
                proc.wait(timeout=5 if kill else 60)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if self._log_fh is not None:
            try:
                self._log_fh.close()
            except Exception:
                pass
            self._log_fh = None

    def _cleanup_tmp(self, remove=False):
        if remove and self.tmpdir:
            shutil.rmtree(self.tmpdir, ignore_errors=True)
            cleanup_empty_tmp_root(self.out_dir)

    def stop(self):
        if not self._started:
            raise RuntimeError("录制尚未开始")
        if self._stop_time is not None:
            # 已经调用过 stop
            return []
        if self._paused_at is not None:
            self._paused_total += time.monotonic() - self._paused_at
            self._paused_at = None
        self._pause_event.clear()
        self._stop_time = time.monotonic()
        self._stop_event.set()

        t = self._video_thread
        if t is not None and t.is_alive():
            t.join(timeout=15.0)
        t = self._audio_thread
        if t is not None and t.is_alive():
            t.join(timeout=8.0)

        self._close_ffmpeg()
        self.running = False
        self.paused = False

        if self._frames_written <= 0:
            err = self.error or "未抓到有效画面"
            self._cleanup_tmp(remove=True)
            raise RuntimeError(err)

        try:
            paths = finalize_media(self.tmp_video, self.tmp_audio, self.meta)
        except Exception as e:
            msg = str(e)
            if self._log_path and os.path.isfile(self._log_path):
                try:
                    with open(self._log_path, "rb") as f:
                        tail = f.read()[-500:].decode("utf-8", "replace").strip()
                    if tail:
                        msg = msg + "\n" + tail
                except Exception:
                    pass
            raise RuntimeError(
                "%s\n\n临时文件已保留：%s" % (msg, self.tmpdir or "(无)")
            )
        self._preserve_mic()
        self._cleanup_tmp(remove=True)
        return paths

    def _preserve_mic(self):
        """把麦克风单轨从临时目录移到会话缓存，供录制结束后的 AI 字幕使用。"""
        self.mic_path = None
        try:
            src = self.tmp_mic
            if not (src and os.path.isfile(src) and os.path.getsize(src) > 0):
                return
            out_dir = self.meta.get("out_dir")
            if not out_dir:
                return
            cache_dir = os.path.join(out_dir, ".screenrec_ai")
            os.makedirs(cache_dir, exist_ok=True)
            name = os.path.basename(self.tmpdir or "rec") + "_mic.pcm"
            dest = os.path.join(cache_dir, name)
            if os.path.exists(dest):
                base, ext = os.path.splitext(dest)
                dest = base + "_2" + ext
            shutil.move(src, dest)
            self.mic_path = dest
        except Exception:
            self.mic_path = None

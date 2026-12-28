"""AI 字幕：通过模型装载器按需获取 ASR 模型、转写麦克风音轨、生成并烧录字幕。

设计约束：
- 只连接本机模型装载器的 /control/v1 和其载明的 ASR 接口，不联网。
- 必须由用户触发；不静默加载模型，不回退到本地扫描/旧槽位发现。
- 会读取模型装载器的运行状态、控制端口和本机控制 token；不修改装载器本身。
"""
from __future__ import annotations

import base64
import ctypes
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
import wave

import imageio_ffmpeg

CREATE_NO_WINDOW = 0x08000000
APP_NAME = "录屏工作台"
SRC_RATE = 48000
SRC_CHANNELS = 1
SRC_SAMPWIDTH = 2
CJK_RE = re.compile(r"[\u3400-\u9fff]")
SENTENCE_PUNCT = "。！？!?；;…"
SOFT_PUNCT = "，,、：:；; "


class SubtitleError(RuntimeError):
    """用户可读的字幕处理错误。"""


class SubtitleCancelled(SubtitleError):
    """用户主动取消了字幕流程。"""


class LoaderControlError(SubtitleError):
    """模型装载器本机控制接口返回的错误。"""

    def __init__(self, message, code="", retryable=False, payload=None):
        super().__init__(message)
        self.code = str(code or "")
        self.retryable = bool(retryable)
        self.payload = payload if isinstance(payload, dict) else {}


CLIENT_ID = "screenrec"
CLIENT_NAME = "DIY-AI 录屏工作台"
ASR_KIND = "asr"
CONTROL_PROTOCOL = "v1"


# ---------------------------------------------------------------------------
# 模型装载器发现
# ---------------------------------------------------------------------------

def _app_dir(app_dir=None):
    if app_dir:
        return os.path.abspath(app_dir)
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def _looks_like_loader(path):
    if not path or not os.path.isdir(path):
        return False
    return os.path.isfile(os.path.join(path, "运行状态.json")) or os.path.isfile(
        os.path.join(path, "模型装载器.ps1")
    )


def _looks_like_loader_strong(path):
    """弱扫描时要求同时看到装载器脚本与运行状态，避免被备份/别的工具误导。"""
    return bool(path) and os.path.isdir(path) and os.path.isfile(
        os.path.join(path, "模型装载器.ps1")
    ) and os.path.isfile(os.path.join(path, "运行状态.json"))


def find_loader_dir(configured="", app_dir=None):
    """查找模型装载器目录。配置优先，其次同级目录，最后在同级里找名字带“模型装载器”的目录。"""
    configured = str(configured or "").strip().strip('"')
    if configured:
        p = os.path.abspath(os.path.expanduser(configured))
        if os.path.isfile(p):
            p = os.path.dirname(p)
        if _looks_like_loader(p):
            return p
        # 指向了某个文件/子目录也尝试一下上一级
        if _looks_like_loader(os.path.dirname(p)):
            return os.path.dirname(p)

    base = _app_dir(app_dir)
    parent = os.path.dirname(base)
    candidates = [
        os.path.join(parent, "模型装载器"),
        os.path.join(base, "模型装载器"),
    ]
    # 三级父目录下的同名目录（例如源码目录和正式版目录并列）
    cur = base
    for _ in range(3):
        nxt = os.path.dirname(cur)
        if not nxt or nxt == cur:
            break
        candidates.append(os.path.join(nxt, "模型装载器"))
        cur = nxt
    for c in candidates:
        if _looks_like_loader(c):
            return c

    # 最后扫描同级/下一级目录；只在名字/结构像模型装载器时采用，避免误认。
    for scan_root in (parent, os.path.dirname(parent)):
        try:
            for name in os.listdir(scan_root):
                c = os.path.join(scan_root, name)
                if not os.path.isdir(c):
                    continue
                # 目录本身就叫模型装载器
                if "模型装载器" in name and _looks_like_loader_strong(c):
                    return c
                # 常见布局：<套件目录>/模型装载器
                sc = os.path.join(c, "模型装载器")
                if _looks_like_loader_strong(sc):
                    return sc
                # 再下一层里名字带模型装载器的目录
                try:
                    for sub in os.listdir(c):
                        if "模型装载器" not in sub:
                            continue
                        sc2 = os.path.join(c, sub)
                        if _looks_like_loader_strong(sc2):
                            return sc2
                except Exception:
                    pass
        except Exception:
            pass
    return ""


def read_loader_status(loader_dir):
    path = os.path.join(loader_dir, "运行状态.json")
    if not os.path.isfile(path):
        raise SubtitleError(
            "找到了模型装载器，但读不到它的运行状态。\n"
            "请先打开模型装载器，等它启动完成后再试。"
        )
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except Exception as e:
        raise SubtitleError("读取模型装载器运行状态失败：%s" % e)
    if not isinstance(data, dict):
        raise SubtitleError("模型装载器运行状态文件格式不正确。请在模型装载器里重启一次。")
    return data


def _auth_headers(api_key):
    h = {}
    key = str(api_key or "").strip()
    if key:
        h["Authorization"] = "Bearer " + key
        h["X-API-Key"] = key
    return h


# ---------------------------------------------------------------------------
# /control/v1：本机按需 ASR 模型请求
# ---------------------------------------------------------------------------

def _read_control_endpoint(loader_dir):
    try:
        status = read_loader_status(loader_dir)
    except SubtitleError as e:
        raise LoaderControlError(str(e), code="loader_offline")
    protocol = str(status.get("controlProtocol") or "").strip()
    try:
        port = int(status.get("controlPort") or 0)
    except Exception:
        port = 0
    if protocol != CONTROL_PROTOCOL or port < 1 or port > 65535:
        raise LoaderControlError(
            "模型装载器的“按需模型”控制接口还没有启动。\n"
            "请打开最新版模型装载器，等它完全启动后再试；如果仍然不行，请重启模型装载器。",
            code="loader_offline",
        )
    token_path = os.path.join(loader_dir, "运行状态.token")
    try:
        with open(token_path, "r", encoding="utf-8-sig") as f:
            token = f.read().strip()
    except OSError:
        token = ""
    if not token:
        raise LoaderControlError(
            "模型装载器还没有准备好本机控制接口。\n"
            "请等模型装载器启动完成（约几秒）后再试；如果一直这样，请重启模型装载器。",
            code="loader_offline",
        )
    return port, token


def _to_control_error(data, fallback="模型装载器返回了错误。"):
    code = str(data.get("code") or "")
    if not code:
        code = str(data.get("result") or "")
    message = str(data.get("message") or "")
    hint = str(data.get("hint") or "")
    retryable = bool(data.get("retryable"))
    if code == "no_type_models":
        message = hint or message or "装载器未找到 ASR 类型模型"
        message += "\n请先在模型装载器里放入并配置一个语音识别模型。"
    elif code == "model_not_found":
        message = "模型装载器里找不到所选 ASR 模型。\n请重新选择模型，或重新生成字幕。"
    elif code == "slot_busy":
        message = "目标槽位正在加载、正在使用或被占用。\n请稍后重试，或换一个槽位。"
    elif code == "stale":
        message = "槽位状态刚刚发生了变化，需要重新确认。"
    elif code == "load_failed":
        message = "语音识别模型加载失败。\n" + (message or "请检查模型文件和模型装载器日志。")
    elif code == "invalid_request":
        message = "模型装载器不接受本次请求：" + (message or "请求格式不正确")
    elif code == "unsupported_kind":
        message = "模型装载器不支持 ASR 类型或版本不匹配。\n请更新模型装载器。"
    elif code == "loader_offline":
        message = "模型装载器已经离线。\n请重新启动模型装载器后再试。"
    elif code == "not_found":
        message = "模型装载器内部找不到对应的任务。\n请重新尝试生成字幕。"
    else:
        message = message or fallback
    return LoaderControlError(message, code=code, retryable=retryable, payload=data)


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.c_void_p)]


def _dpapi_unprotect_b64(value):
    try:
        raw = base64.b64decode(str(value or ""), validate=True)
    except Exception:
        raise LoaderControlError("模型装载器返回的 API 密钥格式无效。")
    try:
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        crypt32.CryptUnprotectData.argtypes = [
            ctypes.POINTER(_DataBlob),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(_DataBlob),
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(_DataBlob),
        ]
        crypt32.CryptUnprotectData.restype = ctypes.c_int
        buf = ctypes.create_string_buffer(raw)
        in_blob = _DataBlob(len(raw), ctypes.cast(buf, ctypes.c_void_p))
        out_blob = _DataBlob()
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)
        )
        if not ok:
            raise OSError("CryptUnprotectData failed")
        try:
            plain = ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.LocalFree.argtypes = [ctypes.c_void_p]
            kernel32.LocalFree.restype = ctypes.c_void_p
            kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))
        return plain.decode("utf-8")
    except Exception:
        raise LoaderControlError(
            "无法解密模型装载器返回的 API 密钥。\n请重启模型装载器后再试。"
        )


def _extract_api_key(data):
    protected = str(data.get("apiKeyProtected") or "").strip()
    if protected:
        protection = str(data.get("apiKeyProtection") or "").strip().lower()
        if protection and protection != "dpapi-current-user":
            raise LoaderControlError(
                "模型装载器返回了不支持的 API 密钥保护方式：%s" % protection
            )
        return _dpapi_unprotect_b64(protected)
    return str(data.get("apiKey") or "")


class LoaderControl:
    """模型装载器本机 /control/v1 客户端。"""

    def __init__(self, loader_dir="", app_dir=None):
        configured = str(loader_dir or "").strip().strip('"')
        found = find_loader_dir(configured, app_dir)
        if not found:
            raise LoaderControlError(
                "还没找到模型装载器。\n"
                "请先打开最新版模型装载器，再点“生成字幕（AI）”。\n"
                "如果两个程序放在不同文件夹，请在“设置 → AI 字幕”里选择模型装载器的位置。",
                code="loader_offline",
            )
        self.loader_dir = found
        self.port, self.token = _read_control_endpoint(found)
        self.base_url = "http://127.0.0.1:%d" % self.port
        self.loader_instance_id = ""
        self.snapshot_id = None

    def _request(self, method, path, query=None, body=None, timeout=20.0):
        if query:
            path += "?" + urllib.parse.urlencode(query)
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {
            "Authorization": "Bearer " + self.token,
            "Accept": "application/json",
            "Connection": "close",
        }
        if data is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
        conn = None
        try:
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=float(timeout))
            conn.request(method, path, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            status = int(resp.status)
        except Exception:
            raise LoaderControlError(
                "连接不上模型装载器的本机控制接口。\n"
                "请确认模型装载器正在运行；如果是刚启动，请等几秒再试。",
                code="loader_offline",
            )
        finally:
            try:
                if conn is not None:
                    conn.close()
            except Exception:
                pass
        parsed = None
        if raw:
            try:
                parsed = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                parsed = None
        if isinstance(parsed, dict):
            try:
                if parsed.get("loaderInstanceId"):
                    self.loader_instance_id = str(parsed.get("loaderInstanceId"))
                if parsed.get("snapshotId") is not None:
                    self.snapshot_id = int(parsed.get("snapshotId"))
            except Exception:
                pass
        if status == 401:
            raise LoaderControlError(
                "模型装载器的本机控制令牌无效，可能刚被重启过。\n"
                "请重新点“生成字幕（AI）”；如果仍失败，请重启模型装载器。",
                code="unauthorized",
            )
        if status >= 400:
            if isinstance(parsed, dict):
                raise _to_control_error(parsed)
            raise LoaderControlError(
                "模型装载器控制接口返回 HTTP %s。" % status,
                code="http_error",
            )
        if not isinstance(parsed, dict):
            raise LoaderControlError(
                "模型装载器控制接口返回的内容不是 JSON。\n请重启模型装载器后再试。",
                code="invalid_response",
            )
        return parsed

    def models_asr(self):
        data = self._request("GET", "/control/v1/models", query={"kind": ASR_KIND})
        result = str(data.get("result") or "")
        if result == "models":
            return data
        if result in ("no_type_models", "error"):
            raise _to_control_error(data)
        raise LoaderControlError(
            "模型装载器返回了无法识别的模型清单。\n请更新或重启模型装载器后再试。",
            code="invalid_response",
            payload=data,
        )

    def post_load(self, payload, timeout=900.0):
        return self._request("POST", "/control/v1/load", body=payload, timeout=timeout)

    def get_slots(self):
        data = self._request("GET", "/control/v1/slots")
        if str(data.get("result") or "") == "slots":
            return data
        raise _to_control_error(data)

    def heartbeat(self, lease_id, state="running", progress=None, timeout=15.0):
        body = {"clientId": CLIENT_ID}
        if state:
            body["state"] = str(state)
        if progress is not None:
            body["progress"] = progress
        return self._request(
            "POST",
            "/control/v1/leases/%s/heartbeat" % urllib.parse.quote(str(lease_id), safe=""),
            body=body,
            timeout=timeout,
        )

    def release(self, lease_id):
        return self._request(
            "DELETE",
            "/control/v1/leases/%s" % urllib.parse.quote(str(lease_id), safe=""),
        )


def _model_items(data):
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    return [dict(x) for x in items if isinstance(x, dict) and x.get("modelId")]


def _occupied_slots_from_slots(data):
    slots = data.get("slots") if isinstance(data, dict) else None
    if not isinstance(slots, list):
        return []
    out = []
    for s in slots:
        if not isinstance(s, dict):
            continue
        try:
            idx = int(s.get("slot") or 0)
        except Exception:
            idx = 0
        if 1 <= idx <= 3 and s.get("occupied"):
            out.append(dict(s))
    return out


def _new_request_id():
    return "sr-" + uuid.uuid4().hex


def _refresh_occupied(ctl):
    data = ctl.get_slots()
    return _occupied_slots_from_slots(data), data


def _wait_load_result(ctl, request_id, say, timeout=900.0):
    deadline = time.monotonic() + float(timeout)
    while True:
        if time.monotonic() > deadline:
            raise LoaderControlError(
                "等待语音识别模型加载超时。\n请稍后重试，或在模型装载器里查看加载状态。",
                code="timeout",
                retryable=True,
            )
        data = ctl._request(
            "GET",
            "/control/v1/loads/%s" % urllib.parse.quote(str(request_id), safe=""),
            query={"wait": 20},
            timeout=30.0,
        )
        result = str(data.get("result") or "")
        if result != "loading":
            return data
        say("语音识别模型正在加载，请稍等…")


def _wait_for_model_ready(ctl, model_id, say, timeout=900.0):
    deadline = time.monotonic() + float(timeout)
    while True:
        data = ctl.models_asr()
        items = _model_items(data)
        item = next((x for x in items if str(x.get("modelId")) == str(model_id)), None)
        if item is None:
            raise LoaderControlError(
                "模型装载器里找不到所选 ASR 模型。\n请重新选择模型，或重新生成字幕。",
                code="model_not_found",
            )
        state = str(item.get("state") or "").strip().lower()
        if state != "loading":
            return item
        if time.monotonic() > deadline:
            raise LoaderControlError(
                "语音识别模型正在由其他任务加载，等待时间过长。\n请稍后重试。",
                code="timeout",
                retryable=True,
            )
        say("语音识别模型正在加载，等待加载完成…")
        time.sleep(2.0)


def _session_from_ready(ctl, data, model, request_id):
    endpoint = str(data.get("endpoint") or "").strip()
    if not endpoint:
        raise LoaderControlError(
            "模型装载器没有返回语音识别连接地址。\n请重启模型装载器后再试。",
            code="invalid_response",
            payload=data,
        )
    api_key = _extract_api_key(data)
    name = ""
    if isinstance(data.get("model"), dict):
        name = str(data["model"].get("name") or "")
    if not name:
        name = str(model.get("name") or model.get("modelId") or "")
    try:
        lease_ttl = int(data.get("leaseTtlSec") or 60)
    except Exception:
        lease_ttl = 60
    return {
        "control": ctl,
        "loader_dir": ctl.loader_dir,
        "endpoint": endpoint,
        "api_key": api_key,
        "lease_id": str(data.get("leaseId") or ""),
        "lease_ttl_sec": lease_ttl,
        "model": {"modelId": str(model.get("modelId") or ""), "name": name},
        "slot": data.get("slot"),
        "generation": data.get("generation"),
        "loader_instance_id": ctl.loader_instance_id,
        "snapshot_id": data.get("snapshotId"),
        "request_id": str(data.get("requestId") or request_id),
        "load_id": str(data.get("loadId") or ""),
        "client_id": CLIENT_ID,
    }


def _prompt_replace(choose_replace, occupied, requested, notice):
    if not occupied:
        raise LoaderControlError(
            "模型装载器报告槽位已满，但没有给出可替换槽位。\n请稍后重试。",
            code="slots_full",
        )
    if choose_replace is None:
        raise LoaderControlError(
            "模型装载器的槽位已满，需要选择要替换的槽位，但当前无法显示选择界面。",
            code="slots_full",
        )
    picked = choose_replace(list(occupied), dict(requested), str(notice or ""))
    if picked is None:
        raise SubtitleCancelled("已取消")
    if isinstance(picked, dict):
        idx = int(picked.get("slot") or 0)
        row = next((s for s in occupied if int(s.get("slot") or 0) == idx), None)
    else:
        idx = int(picked or 0)
        row = next((s for s in occupied if int(s.get("slot") or 0) == idx), None)
    if row is None or idx < 1 or idx > 3:
        raise LoaderControlError(
            "没有找到选中的替换槽位。\n请重新选择。",
            code="stale",
        )
    return row


def _request_loader_instance(ctl):
    instance = str(ctl.loader_instance_id or "")
    if not instance:
        raise LoaderControlError(
            "模型装载器没有返回实例标识，版本可能过旧。\n请更新模型装载器后再试。",
            code="invalid_response",
        )
    return instance


def _load_with_replace(ctl, chosen, choose_replace, say):
    model_id = str(chosen.get("modelId") or "")
    if not model_id:
        raise LoaderControlError("所选 ASR 模型没有标识。\n请重新选择。", code="invalid_request")
    replace_row = None
    notice = ""
    for _ in range(12):
        if replace_row is None:
            chosen = _wait_for_model_ready(ctl, model_id, say)
        instance = _request_loader_instance(ctl)
        request_id = _new_request_id()
        payload = {
            "clientId": CLIENT_ID,
            "clientName": CLIENT_NAME,
            "kind": ASR_KIND,
            "modelId": model_id,
            "requestId": request_id,
            "credentialMode": "dpapi",
            "loaderInstanceId": instance,
        }
        if replace_row is not None:
            try:
                replace_slot = int(replace_row.get("slot") or 0)
                expected_generation = int(replace_row.get("generation"))
            except Exception:
                raise LoaderControlError(
                    "替换槽位快照缺少必要字段。\n请重新选择槽位。",
                    code="stale",
                )
            if replace_slot < 1 or replace_slot > 3:
                raise LoaderControlError("只能替换 1–3 号槽位。", code="invalid_request")
            payload["replaceSlot"] = replace_slot
            payload["expectedGeneration"] = expected_generation
            if replace_row.get("modelId"):
                payload["expectedSlotModelId"] = str(replace_row.get("modelId"))
        data = ctl.post_load(payload)
        result = str(data.get("result") or "")
        if result == "loading":
            load_id = str(data.get("loadId") or data.get("requestId") or request_id)
            data = _wait_load_result(ctl, load_id, say)
            result = str(data.get("result") or "")
        if result == "ready":
            return _session_from_ready(ctl, data, chosen, request_id)
        if result == "no_type_models":
            raise _to_control_error(data)
        if result == "slots_full":
            occupied = [
                dict(s) for s in (data.get("occupied") or [])
                if isinstance(s, dict) and 1 <= int(s.get("slot") or 0) <= 3
            ]
            if not occupied:
                occupied, _ = _refresh_occupied(ctl)
            requested = data.get("model") if isinstance(data.get("model"), dict) else chosen
            replace_row = _prompt_replace(choose_replace, occupied, requested, notice)
            notice = ""
            continue
        if result == "error":
            code = str(data.get("code") or "")
            if code == "slot_busy":
                if replace_row is None:
                    item = _wait_for_model_ready(ctl, model_id, say)
                    chosen = item
                    continue
                occupied, _ = _refresh_occupied(ctl)
                if len(occupied) < 3:
                    replace_row = None
                    notice = ""
                    continue
                requested = chosen
                replace_row = _prompt_replace(
                    choose_replace,
                    occupied,
                    requested,
                    "这个槽位刚被占用或正在加载，请重新选择要替换的槽位。",
                )
                notice = ""
                continue
            if code == "stale":
                if replace_row is None:
                    raise LoaderControlError(
                        "模型装载器的状态刚刚发生变化，请重新点“生成字幕（AI）”。",
                        code="stale",
                        retryable=True,
                    )
                occupied, _ = _refresh_occupied(ctl)
                if len(occupied) < 3:
                    replace_row = None
                    notice = ""
                    continue
                replace_row = _prompt_replace(
                    choose_replace,
                    occupied,
                    chosen,
                    "槽位状态刚刚变化，请重新确认要替换的槽位。",
                )
                notice = ""
                continue
            raise _to_control_error(data)
        raise LoaderControlError(
            "模型装载器返回了无法识别的加载结果。\n请重启模型装载器后再试。",
            code="invalid_response",
            payload=data,
        )
    raise LoaderControlError(
        "多次尝试后仍无法加载语音识别模型。\n请稍后重试，或在模型装载器里检查槽位状态。",
        code="slot_busy",
        retryable=True,
    )


def ensure_asr_model(
    loader_dir="",
    app_dir=None,
    selected_model_id="",
    choose_model=None,
    choose_replace=None,
    progress=None,
):
    """按需获取一个可用的 ASR 模型与使用权，返回一次 ASR 会话信息。"""
    def say(msg):
        if progress:
            try:
                progress(str(msg))
            except Exception:
                pass

    say("正在连接模型装载器…")
    ctl = LoaderControl(loader_dir, app_dir)
    say("正在读取模型装载器的 ASR 模型清单…")
    data = ctl.models_asr()
    items = _model_items(data)
    if not items:
        raise _to_control_error({"code": "no_type_models", "hint": "装载器未找到 ASR 类型模型"})
    chosen = None
    if len(items) == 1:
        chosen = items[0]
    else:
        if choose_model is None:
            raise LoaderControlError(
                "模型装载器里有多个 ASR 模型，需要先选择一个模型。",
                code="invalid_request",
            )
        selected_id = str(selected_model_id or "")
        if selected_id and not any(str(x.get("modelId")) == selected_id for x in items):
            selected_id = ""
        picked = choose_model(list(items), selected_id)
        if picked is None:
            raise SubtitleCancelled("已取消")
        chosen = next((x for x in items if str(x.get("modelId")) == str(picked)), None)
        if chosen is None:
            raise LoaderControlError(
                "所选模型已不在模型装载器的清单中，请重新选择。",
                code="model_not_found",
            )
    if str(chosen.get("state") or "").lower() == "loading":
        chosen = _wait_for_model_ready(ctl, chosen.get("modelId"), say)
    say("正在加载语音识别模型：%s…" % (chosen.get("name") or chosen.get("modelId") or ""))
    return _load_with_replace(ctl, chosen, choose_replace, say)


def probe_asr_control(loader_dir="", app_dir=None):
    """设置页检测：只读模型清单，不加载模型。"""
    ctl = LoaderControl(loader_dir, app_dir)
    try:
        data = ctl.models_asr()
    except LoaderControlError as e:
        if e.code == "no_type_models":
            return {
                "loader_dir": ctl.loader_dir,
                "items": [],
                "count": 0,
                "no_models": True,
                "hint": str(e),
                "loader_instance_id": ctl.loader_instance_id,
                "snapshot_id": ctl.snapshot_id,
            }
        raise
    items = _model_items(data)
    if not items:
        return {
            "loader_dir": ctl.loader_dir,
            "items": [],
            "count": 0,
            "no_models": True,
            "hint": "装载器未找到 ASR 类型模型",
            "loader_instance_id": ctl.loader_instance_id,
            "snapshot_id": ctl.snapshot_id,
        }
    return {
        "loader_dir": ctl.loader_dir,
        "items": items,
        "count": len(items),
        "no_models": False,
        "hint": "",
        "loader_instance_id": ctl.loader_instance_id,
        "snapshot_id": ctl.snapshot_id,
    }


class AsrLeaseHeartbeat:
    """在转写期间维持 ASR 使用租约，结束后释放。"""

    def __init__(self, control, lease_id, ttl_sec=60):
        self.control = control
        self.lease_id = str(lease_id or "")
        self.ttl_sec = max(10, int(ttl_sec or 60))
        self.interval = max(5.0, min(25.0, float(self.ttl_sec) / 3.0))
        self._stop = threading.Event()
        self._thread = None
        self.revoked = False
        self.last_error = None

    def _run(self):
        while not self._stop.wait(self.interval):
            try:
                data = self.control.heartbeat(self.lease_id, state="running")
                if str(data.get("result") or "") == "error":
                    self.last_error = str(data.get("message") or data.get("code") or "heartbeat failed")
                    if data.get("revoked") or str(data.get("code") or "") in ("cancelled", "timeout"):
                        self.revoked = True
                        break
            except Exception as e:
                self.last_error = e

    def start(self):
        if self.lease_id and self._thread is None:
            self._thread = threading.Thread(
                target=self._run, name="asr-lease-heartbeat", daemon=True
            )
            self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None

    def release(self):
        self.stop()
        if self.lease_id:
            try:
                self.control.release(self.lease_id)
            except Exception:
                pass

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, tb):
        self.release()
        return False


# ---------------------------------------------------------------------------
# 音频与 ASR 请求
# ---------------------------------------------------------------------------

def _run_quiet(args, cwd=None, timeout=None):
    try:
        proc = subprocess.run(
            args,
            cwd=cwd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW,
            timeout=timeout,
        )
    except Exception as e:
        raise SubtitleError("无法运行 ffmpeg：%s" % e)
    if proc.returncode != 0:
        tail = (proc.stderr or b"").decode("utf-8", "replace").strip()[-800:]
        raise SubtitleError(tail or "ffmpeg 处理失败（返回码 %s）" % proc.returncode)


def prepare_wav(mic_pcm_path, wav_path):
    """把 48k 单声道 16bit 原始麦克风音轨转成 16k WAV。"""
    if not (os.path.isfile(mic_pcm_path) and os.path.getsize(mic_pcm_path) > 0):
        raise SubtitleError("找不到本段录制的麦克风音轨。请确认录制时已启用麦克风。")
    args = [
        imageio_ffmpeg.get_ffmpeg_exe(),
        "-y", "-hide_banner", "-loglevel", "error",
        "-f", "s16le", "-ar", str(SRC_RATE), "-ac", str(SRC_CHANNELS),
        "-i", mic_pcm_path,
        "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le",
        wav_path,
    ]
    _run_quiet(args)
    if not (os.path.isfile(wav_path) and os.path.getsize(wav_path) > 44):
        raise SubtitleError("麦克风音轨为空，无法生成字幕。")


def wav_duration(wav_path):
    try:
        with wave.open(wav_path, "rb") as wf:
            rate = wf.getframerate()
            frames = wf.getnframes()
        return float(frames) / float(rate) if rate > 0 else 0.0
    except Exception:
        return 0.0


def _multipart_prefix(boundary, fields):
    out = []
    for k, v in fields.items():
        out.append(
            ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (boundary, k, v)).encode(
                "utf-8"
            )
        )
    return b"".join(out)


def request_asr(wav_path, base_url, api_key="", language="", timeout=1800):
    """POST /v1/audio/transcriptions，返回 verbose_json 的 dict。"""
    base_url = str(base_url or "").rstrip("/")
    parts = urllib.parse.urlsplit(base_url)
    if parts.scheme not in ("http", "https"):
        raise SubtitleError("ASR 地址格式不正确：%s" % base_url)
    host = parts.hostname or "127.0.0.1"
    port = parts.port or (443 if parts.scheme == "https" else 80)
    path = (parts.path.rstrip("/") if parts.path else "") + "/v1/audio/transcriptions"
    boundary = "----ScreenRecASR" + uuid.uuid4().hex
    fields = {"response_format": "verbose_json", "task": "transcribe"}
    if str(language or "").strip():
        fields["language"] = str(language).strip()
    filename = os.path.basename(wav_path) or "mic.wav"
    file_size = os.path.getsize(wav_path)
    prefix = _multipart_prefix(boundary, fields)
    prefix += (
        "--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"%s\"\r\n"
        "Content-Type: audio/wav\r\n\r\n" % (boundary, filename)
    ).encode("utf-8")
    suffix = ("\r\n--%s--\r\n" % boundary).encode("utf-8")
    total = len(prefix) + int(file_size) + len(suffix)
    headers = _auth_headers(api_key)
    headers.update(
        {
            "Content-Type": "multipart/form-data; boundary=%s" % boundary,
            "Content-Length": str(total),
            "Accept": "application/json",
        }
    )
    conn_cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    conn = None
    try:
        conn = conn_cls(host, port, timeout=timeout)
        conn.putrequest("POST", path, skip_accept_encoding=True)
        for k, v in headers.items():
            conn.putheader(k, v)
        conn.endheaders()
        conn.send(prefix)
        with open(wav_path, "rb") as f:
            while True:
                chunk = f.read(1024 * 256)
                if not chunk:
                    break
                conn.send(chunk)
        conn.send(suffix)
        resp = conn.getresponse()
        raw = resp.read()
        status = int(resp.status)
    except Exception:
        raise SubtitleError(
            "连接语音识别服务失败。\n"
            "请确认模型装载器还在运行，然后再试一次。"
        )
    finally:
        try:
            if conn is not None:
                conn.close()
        except Exception:
            pass
    if status != 200:
        msg = ""
        try:
            obj = json.loads(raw.decode("utf-8", "replace"))
            msg = str((obj.get("error") or {}).get("message") or raw[:300].decode("utf-8", "replace"))
        except Exception:
            msg = raw[:300].decode("utf-8", "replace")
        if status == 401:
            raise SubtitleError(
                "语音识别服务要求鉴权，但密钥不正确或已经变化。\n"
                "请重启模型装载器后再点“生成字幕（AI）”。"
            )
        if status == 413:
            raise SubtitleError(
                "这段录音太长了，语音识别服务没有接收。\n"
                "请把录制分成几段，再分别生成字幕。"
            )
        if status == 503:
            raise SubtitleError("语音识别槽位还在加载，请稍等几秒再试。")
        raise SubtitleError("语音识别失败（HTTP %d）：%s" % (status, msg))
    try:
        result = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        raise SubtitleError("ASR 返回的内容不是 JSON，无法解析字幕。")
    if not isinstance(result, dict):
        raise SubtitleError("ASR 返回格式不正确。")
    if result.get("error"):
        err = result.get("error")
        msg = str(err.get("message") if isinstance(err, dict) else err)
        raise SubtitleError("语音识别失败：%s" % msg)
    return result


# ---------------------------------------------------------------------------
# 字幕文本与时间轴
# ---------------------------------------------------------------------------

def _clean_text(text):
    t = str(text or "").replace("\r", " ").replace("\n", " ")
    t = re.sub(r"\s+", " ", t).strip()
    # 中文之间多出来的空格去掉；中英文混排保留英文内部空格。
    t = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", t)
    t = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[，。！？、；：])", "", t)
    return t


def _contains_cjk(text):
    return bool(CJK_RE.search(str(text or "")))


def normalize_segments(result, duration):
    """返回带 start/end/text 的原始段；缺失时间轴时用整段音频兜底。"""
    duration = max(0.0, float(duration or 0.0))
    segs = []
    raw = result.get("segments") if isinstance(result, dict) else None
    if isinstance(raw, list):
        for s in raw:
            if not isinstance(s, dict):
                continue
            text = _clean_text(s.get("text"))
            if not text:
                continue
            try:
                start = float(s.get("start"))
                end = float(s.get("end"))
            except Exception:
                continue
            if duration > 0:
                start = min(max(0.0, start), duration)
                end = min(max(0.0, end), duration)
            if end <= start:
                end = start + max(0.4, min(3.0, len(text) * 0.12))
                if duration > 0:
                    end = min(end, duration)
            if end <= start:
                continue
            segs.append({"start": start, "end": end, "text": text})
    if not segs:
        text = ""
        if isinstance(result, dict):
            text = _clean_text(result.get("text"))
        if text:
            end = duration if duration > 0 else max(1.0, len(text) * 0.2)
            segs = [{"start": 0.0, "end": end, "text": text}]
    segs.sort(key=lambda x: (x["start"], x["end"]))
    # 有些 ASR 会把单独一个句号/逗号作为一个极短片段返回；
    # 把它并回前一段，避免生成只有一个"。"的字幕行。
    merged = []
    only_punct = re.compile(r"^[。！？!?；;…，,、：:\s]+$")
    for seg in segs:
        if only_punct.match(str(seg.get("text") or "")):
            if merged:
                merged[-1]["text"] = _clean_text(str(merged[-1]["text"]) + str(seg["text"]))
                merged[-1]["end"] = max(float(merged[-1]["end"]), float(seg["end"]))
            continue
        merged.append(seg)
    return merged


def _split_chunks(text, max_chars):
    """按句子/标点切成语义块，每块不超过 max_chars 个字符（尽量不切词/不切句）。"""
    text = _clean_text(text)
    if not text:
        return []
    max_chars = max(4, int(max_chars))
    # 先按强标点切成句子；保留标点在句尾。
    pieces = re.findall(r"[^。！？!?；;…]+[。！？!?；;…]*", text)
    if not pieces:
        pieces = [text]
    chunks = []
    for piece in pieces:
        piece = piece.strip()
        if not piece:
            continue
        while len(piece) > max_chars:
            lo = max(1, int(max_chars * 0.55))
            cut = None
            for i in range(max_chars, lo - 1, -1):
                if piece[i - 1] in SOFT_PUNCT:
                    cut = i
                    break
            if cut is None:
                # 英文优先在空格处断，避免把单词切两半。
                sp = piece.rfind(" ", lo, max_chars)
                if sp > 0:
                    cut = sp + 1
            if cut is None or cut <= 0:
                cut = max_chars
            chunks.append(piece[:cut].strip())
            piece = piece[cut:].strip()
        if piece:
            chunks.append(piece)
    only_punct = re.compile(r"^[。！？!?；;…，,、：:\s]+$")
    merged = []
    for chunk in chunks:
        if only_punct.match(str(chunk or "")) and merged:
            merged[-1] += str(chunk)
        else:
            merged.append(str(chunk))
    return [c for c in merged if c]


def _cues_from_segments(segments, max_chars):
    cues = []
    for seg in segments:
        text = seg["text"]
        chunks = _split_chunks(text, max_chars)
        if not chunks:
            continue
        start = float(seg["start"])
        end = float(seg["end"])
        if end <= start:
            end = start + max(0.3, len(text) * 0.15)
        total = sum(max(1, len(c)) for c in chunks)
        acc = 0
        cur = start
        for chunk in chunks:
            acc += max(1, len(chunk))
            cue_end = start + (end - start) * (float(acc) / float(total))
            cue_end = max(cur + 0.05, cue_end)
            cues.append({"start": max(0.0, cur), "end": max(0.05, cue_end), "text": chunk})
            cur = cue_end
    # 避免极短的重叠/倒退：排序后把上一段的结束时间作为下一段起点保护。
    cues.sort(key=lambda x: (x["start"], x["end"]))
    out = []
    last_end = 0.0
    for c in cues:
        if c["start"] < last_end:
            c["start"] = last_end
        if c["end"] <= c["start"]:
            c["end"] = c["start"] + 0.05
        out.append(c)
        last_end = c["end"]
    return out


def build_cues(result, duration):
    segs = normalize_segments(result, duration)
    if not segs:
        return []
    all_text = " ".join(s["text"] for s in segs)
    # 中文字幕按约 13 字/行 × 2 行；拉丁文字按约 22 字符/行 × 2 行。
    max_chars = 26 if _contains_cjk(all_text) else 44
    return _cues_from_segments(segs, max_chars)


def _srt_time(t):
    ms = int(round(max(0.0, float(t)) * 1000.0))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return "%02d:%02d:%02d,%03d" % (h, m, s, ms)


def _ass_time(t):
    cs = int(round(max(0.0, float(t)) * 100.0))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return "%d:%02d:%02d.%02d" % (h, m, s, cs)


def make_srt(cues):
    lines = []
    for i, c in enumerate(cues, 1):
        lines.append(str(i))
        lines.append("%s --> %s" % (_srt_time(c["start"]), _srt_time(c["end"])))
        lines.append(str(c["text"]).strip())
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _wrap_lines(text, max_chars):
    """把一条字幕折成合适行；英文尽量在空格断，中文在标点断。"""
    text = _clean_text(text)
    if not text:
        return []
    max_chars = max(4, int(max_chars))
    lines = []
    rest = text
    while rest:
        if len(rest) <= max_chars:
            lines.append(rest)
            break
        lo = max(1, len(rest) - max_chars)
        hi = min(len(rest) - 1, max_chars)
        cut = max_chars
        if lo <= hi:
            mid = (lo + hi) / 2.0
            best = None
            best_score = 1e9
            for i in range(lo, hi + 1):
                if rest[i - 1] in SOFT_PUNCT:
                    score = abs(i - mid)
                    if score < best_score:
                        best_score = score
                        best = i
            if best is not None:
                cut = best
            else:
                cut = max(lo, min(hi, int(round(mid))))
        lines.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    return [ln for ln in lines if ln]


def _style_for(width, height):
    portrait = height >= width
    if portrait:
        cjk_chars, latin_chars = 13, 22
        font = max(30, int(round(height * 0.034)))
        margin_v = int(round(height * 0.17))
        margin_lr = int(round(width * 0.065))
    else:
        cjk_chars, latin_chars = 24, 40
        font = max(26, int(round(height * 0.050)))
        margin_v = int(round(height * 0.075))
        margin_lr = int(round(width * 0.04))
    return {
        "portrait": portrait,
        "cjk_chars": cjk_chars,
        "latin_chars": latin_chars,
        "font": font,
        "margin_v": max(20, margin_v),
        "margin_lr": max(20, margin_lr),
        "outline": max(3, int(round(font * 0.07))),
    }


def make_ass(cues, width, height):
    st = _style_for(width, height)
    head = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "PlayResX: %d" % width,
        "PlayResY: %d" % height,
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        "Style: Default,Microsoft YaHei,%d,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,%d,1,2,%d,%d,%d,1"
        % (st["font"], st["outline"], st["margin_lr"], st["margin_lr"], st["margin_v"]),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    body = []
    for c in cues:
        text = str(c["text"]).strip()
        if not text:
            continue
        chars = st["cjk_chars"] if _contains_cjk(text) else st["latin_chars"]
        lines = _wrap_lines(text, chars)
        # ASS 内用 \N 主动换行；同时避免字幕文本里出现 ASS 覆盖标签。
        safe = "\\N".join(
            ln.replace("\\", "＼").replace("{", "｛").replace("}", "｝") for ln in lines
        )
        body.append(
            "Dialogue: 0,%s,%s,Default,,0,0,0,,%s"
            % (_ass_time(c["start"]), _ass_time(c["end"]), safe)
        )
    return "\n".join(head + body) + "\n"


# ---------------------------------------------------------------------------
# 视频探测与烧录
# ---------------------------------------------------------------------------

def probe_video_size(path):
    try:
        proc = subprocess.run(
            [imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-i", path],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW,
            timeout=30,
        )
        text = (proc.stderr or b"").decode("utf-8", "replace")
    except Exception:
        text = ""
    m = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", text)
    if not m:
        m = re.search(r"(\d{2,5})x(\d{2,5})", text)
    if not m:
        raise SubtitleError("无法读取视频分辨率：%s" % os.path.basename(path))
    return int(m.group(1)), int(m.group(2))


def unique_path(path):
    if not os.path.exists(path):
        return path
    stem, ext = os.path.splitext(path)
    i = 2
    while True:
        cand = "%s_%d%s" % (stem, i, ext)
        if not os.path.exists(cand):
            return cand
        i += 1


def burn_video(video_path, cues, out_path, workdir, index=0):
    width, height = probe_video_size(video_path)
    ass_path = os.path.join(workdir, "sub_%d.ass" % index)
    with open(ass_path, "w", encoding="utf-8") as f:
        f.write(make_ass(cues, width, height))
    args = [
        imageio_ffmpeg.get_ffmpeg_exe(),
        "-y", "-hide_banner", "-loglevel", "error",
        "-i", video_path,
        "-vf", "ass=sub_%d.ass" % index,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "copy", "-movflags", "+faststart",
        out_path,
    ]
    _run_quiet(args, cwd=workdir)
    if not (os.path.isfile(out_path) and os.path.getsize(out_path) > 0):
        raise SubtitleError("字幕成片写入失败：%s" % os.path.basename(out_path))
    return out_path


# ---------------------------------------------------------------------------
# 对外主流程
# ---------------------------------------------------------------------------

def _srt_base(video_paths):
    base = os.path.splitext(os.path.basename(video_paths[0]))[0]
    for suf in ("_横屏", "_竖屏", "_字幕"):
        if base.endswith(suf):
            base = base[: -len(suf)]
    return base


def generate_subtitles(
    mic_pcm_path,
    video_paths,
    out_dir,
    loader_dir="",
    app_dir=None,
    progress=None,
    selected_model_id="",
    choose_model=None,
    choose_replace=None,
):
    """按需获取 ASR 模型 -> 转写 -> 生成 SRT -> 烧录成片。

    返回 {videos, srt, cues, duration, loader}。
    """
    def say(msg):
        if progress:
            try:
                progress(str(msg))
            except Exception:
                pass

    videos = [p for p in (video_paths or []) if p and os.path.isfile(p)]
    if not videos:
        raise SubtitleError("没有找到可加字幕的成片。")
    if not (mic_pcm_path and os.path.isfile(mic_pcm_path)):
        raise SubtitleError(
            "没有找到本段录制的麦克风音轨。\n"
            "AI 字幕只能识别麦克风里的讲解；请在录制前勾选麦克风。"
        )
    os.makedirs(out_dir, exist_ok=True)
    cache_dir = os.path.join(out_dir, ".screenrec_ai")
    os.makedirs(cache_dir, exist_ok=True)
    workdir = tempfile.mkdtemp(prefix="work_", dir=cache_dir)
    srt_path = None
    out_videos = []
    try:
        say("正在准备音频…")
        wav_path = os.path.join(workdir, "mic.wav")
        prepare_wav(mic_pcm_path, wav_path)
        duration = wav_duration(wav_path)
        say("正在请求语音识别模型…")
        session = ensure_asr_model(
            loader_dir=loader_dir,
            app_dir=app_dir,
            selected_model_id=selected_model_id,
            choose_model=choose_model,
            choose_replace=choose_replace,
            progress=say,
        )
        say("正在请求语音识别（ASR）…")
        with AsrLeaseHeartbeat(
            session["control"],
            session.get("lease_id"),
            session.get("lease_ttl_sec", 60),
        ):
            result = request_asr(
                wav_path,
                session["endpoint"],
                session.get("api_key", ""),
            )
        cues = build_cues(result, duration)
        if not cues:
            raise SubtitleError(
                "没有识别到讲解语音。\n"
                "请确认录制时对着麦克风说话，并且模型装载器的语音识别模型能识别这种语言。"
            )
        srt_path = unique_path(os.path.join(out_dir, _srt_base(videos) + ".srt"))
        with open(srt_path, "w", encoding="utf-8-sig") as f:
            f.write(make_srt(cues))
        total = len(videos)
        for i, v in enumerate(videos, 1):
            say("正在烧录字幕 %d/%d…" % (i, total))
            stem, ext = os.path.splitext(v)
            out_path = unique_path(stem + "_字幕" + (ext or ".mp4"))
            burn_video(v, cues, out_path, workdir, i)
            out_videos.append(out_path)
        return {
            "videos": out_videos,
            "srt": srt_path,
            "cues": cues,
            "duration": duration,
            "loader": {
                "loader_dir": session.get("loader_dir"),
                "model": dict(session.get("model") or {}),
                "slot": session.get("slot"),
                "generation": session.get("generation"),
                "lease_id": session.get("lease_id"),
            },
        }
    except Exception:
        # 烧录中途失败时清掉本次生成的文件，避免留下半套字幕成片。
        for p in out_videos:
            try:
                os.remove(p)
            except OSError:
                pass
        if srt_path:
            try:
                os.remove(srt_path)
            except OSError:
                pass
        raise
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
        try:
            os.rmdir(cache_dir)
        except OSError:
            pass

# -*- coding: utf-8 -*-
"""
comfy_video_worker.py
=====================
本地 ComfyUI 视频任务守护进程：

    云端队列领任务  ->  注入提示词到 ComfyUI 工作流  ->  本地出片
                   ->  复制到 NAS 分类目录  ->  组装 URL  ->  回调服务端

用法：
    .\\.venv\\Scripts\\python.exe comfy_video_worker.py            # 常驻轮询
    .\\.venv\\Scripts\\python.exe comfy_video_worker.py --once     # 只跑一轮
    .\\.venv\\Scripts\\python.exe comfy_video_worker.py --dry-run  # 只校验工作流，不出片
    .\\.venv\\Scripts\\python.exe comfy_video_worker.py --check    # 环境自检（ComfyUI/NAS/工作流）

配置全部在 config.json，改完直接重启进程即可，不用动代码。
"""

import argparse
import io
import json
import logging
import os
import random
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
import warnings
from logging.handlers import RotatingFileHandler

warnings.filterwarnings("ignore", message=".*urllib3.*")
warnings.filterwarnings("ignore", message=".*RequestsDependencyWarning.*")

import requests

# 任务分诊：中台只有一张任务表，图片单和视频单混在一起，且 claim 不认 type，
# 所以「这条到底该不该我跑」必须在客户端自己判。没部署这个文件时退化成
# 原来的行为（全部当视频跑），不会因为少一个文件就起不来。
try:
    import task_router
except Exception:
    task_router = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")

# 看板「接单开关」：心跳根目录下这个文件，一行一个实例名 = 该机暂停接单。
# worker 每 PAUSE_TTL 秒重读一次（不打太频繁，NAS 上读文件不算便宜）。
PAUSE_FILE = "暂停接单.txt"
PAUSE_TTL = 20
_PAUSE_CACHE = {"at": 0.0, "names": set(), "path": ""}


def is_paused(monitor_dir, instance, ttl=PAUSE_TTL):
    """本机是否被看板关掉了接单。读不到文件就当没暂停（绝不因为开关坏了停产）。"""
    now = time.time()
    path = os.path.join(monitor_dir or "", PAUSE_FILE)
    if _PAUSE_CACHE["path"] != path or (now - _PAUSE_CACHE["at"]) > ttl:
        names = set()
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                for ln in f:
                    ln = ln.split("#")[0].strip()
                    if ln:
                        names.add(ln)
        except OSError:
            pass
        _PAUSE_CACHE.update(at=now, names=names, path=path)
    return (instance or "") in _PAUSE_CACHE["names"]

DEFAULTS = {
    "api": {
        "base": "https://YOUR-DOMAIN.example.com/api/video-processing/tasks",
        "claim_path": "/claim",
        "complete_path": "/complete",
        "fail_path": "/fail",
        "token": "",
        "timeout": 20,
        "poll_interval": 5,
        "max_backoff": 120,
        # 只图片机需要填 "image"；留空 = 不带 type 参数，与升级前完全一致
        "claim_type": "",
    },
    "source": {
        # cloud = 直接从中台领（老行为）；nas = 从 NAS 视频队列领（分发器模式）
        "mode": "cloud",
        "video_queue": "",
    },
    "comfy": {
        "url": "http://127.0.0.1:8188",
        "workflow": "",
        "prompt_node_id": "130",
        "prompt_field": "prompt",
        "seed_node_id": "",
        "randomize_seed": True,
        "timeout": 3600,
        "poll_interval": 3,
        "convert": {"drop_node_types": ["SaveImagesByTxt", "VHS_VideoCombine"]},
    },
    "nas": {
        "root": r"\\192.168.202.11\设计素材交付专用\创意部素材交付-素材上传\严远衡-测试用-测完删除\提示词库",
        "public_url_prefix": "",
        "default_category": "未分类",
        "verify_size": True,
        "retries": 3,
    },
    "runtime": {
        "log_dir": "logs",
        "state_dir": "state",
        "work_dir": "tmp",
        "keep_local_copy": False,
        "log_level": "INFO",
        "instance_name": "",
        # video = 视频线（默认，行为与以前完全一致）；image = 图片流水线
        "kind": "video",
    },
}

log = logging.getLogger("worker")


# ----------------------------------------------------------------------
# 配置与日志
# ----------------------------------------------------------------------
def deep_merge(base, override):
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path=CONFIG_PATH):
    if not os.path.exists(path):
        raise SystemExit(f"找不到配置文件: {path}")
    with open(path, "r", encoding="utf-8") as f:
        user_cfg = json.load(f)
    return deep_merge(DEFAULTS, user_cfg)


def setup_logging(cfg):
    runtime = cfg["runtime"]
    log_dir = runtime["log_dir"]
    if not os.path.isabs(log_dir):
        log_dir = os.path.join(BASE_DIR, log_dir)
    os.makedirs(log_dir, exist_ok=True)

    level = getattr(logging, str(runtime.get("log_level", "INFO")).upper(), logging.INFO)
    log.setLevel(level)
    log.handlers.clear()

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")

    fh = RotatingFileHandler(
        os.path.join(log_dir, "comfy_video_worker.log"),
        maxBytes=10 * 1024 * 1024, backupCount=10, encoding="utf-8",
    )
    fh.setFormatter(fmt)
    log.addHandler(fh)

    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    log.addHandler(sh)
    return log_dir


def abs_path(p):
    return p if os.path.isabs(p) else os.path.join(BASE_DIR, p)


def video_queue_dir(cfg):
    """NAS 视频队列根目录（分发器写、视频机读）。"""
    d = ((cfg.get("source") or {}).get("video_queue") or "").strip()
    return d or r"\\192.168.202.11\设计素材交付专用\素材Agent\_监控\视频队列"


def nas_take(root, log_=None):
    """从 NAS 视频队列取一单；没有就返回 None。

    原子抢占：rename 成 .working 成功才算拿到，多台机器同时盯也不会重复领。
    """
    inbox = os.path.join(root, "inbox")
    try:
        names = sorted(n for n in os.listdir(inbox) if n.endswith(".json"))
    except Exception as e:
        if log_:
            log_.debug("[取单] 读目录失败 %s：%s", inbox, e)
        return None
    for name in names:
        src = os.path.join(inbox, name)
        dst = src[:-len(".json")] + ".working"
        try:
            os.rename(src, dst)
        except OSError:
            continue
        try:
            with io.open(dst, "r", encoding="utf-8-sig") as f:
                task = json.load(f)
        except Exception as e:
            if log_:
                log_.error("[取单] %s 解析失败：%s，移到 failed/", name, e)
            try:
                os.replace(dst, os.path.join(root, "failed", name))
            except OSError:
                pass
            continue
        if not isinstance(task, dict):
            continue
        task["_locked"] = dst
        task["_origin"] = src
        task.setdefault("id", os.path.splitext(name)[0].replace("task_", ""))
        if not (task.get("prompt") or task.get("content") or "").strip():
            if log_:
                log_.error("[取单] id=%s 没有 prompt，移到 failed/", task.get("id"))
            try:
                os.replace(dst, os.path.join(root, "failed", name))
            except OSError:
                pass
            continue
        return task
    return None


def nas_ack(root, task, ok, detail=""):
    """把 .working 归档到 done/ 或 failed/，并写一份 .result.json。"""
    locked = task.get("_locked")
    if not locked or not os.path.exists(locked):
        return
    base = os.path.splitext(os.path.basename(locked))[0]
    try:
        with io.open(os.path.join(root, "done", base + ".result.json"), "w",
                     encoding="utf-8") as f:
            json.dump({"id": task.get("id"), "ok": bool(ok), "detail": detail,
                       "at": time.strftime("%Y-%m-%d %H:%M:%S")},
                      f, ensure_ascii=False, indent=1)
        dest = "done" if ok else "failed"
        os.replace(locked, os.path.join(root, dest, base + ".json"))
    except Exception as e:
        log.warning("[取单] 归档失败 id=%s：%s", task.get("id"), e)


def nas_recover(root, minutes=120, log_=None):
    """把超时没人管的 .working 放回 inbox（进程被杀/断电会留下）。

    阈值给得很大（默认 120 分钟）：视频单本身可能跑一小时，宁可慢也不误抢
    别的机器正在跑的单。
    """
    n = 0
    cutoff = time.time() - minutes * 60
    inbox = os.path.join(root, "inbox")
    try:
        names = [x for x in os.listdir(inbox) if x.endswith(".working")]
    except Exception:
        return 0
    for name in names:
        p = os.path.join(inbox, name)
        try:
            if os.path.getmtime(p) > cutoff:
                continue
            os.rename(p, p[:-len(".working")] + ".json")
            n += 1
            if log_:
                log_.warning("[取单] 回收卡住的单 %s（超过 %d 分钟没有结果）", name, minutes)
        except OSError:
            pass
    return n


def drain_flag_path(cfg):
    """「干完这单就下班」的标记文件。

    换班/升级时运维脚本先创建这个文件，worker 只在**两单之间**检查，
    手上那单一定跑完并回调，不会被砍掉。砍掉的话中台那单会永远停在
    「处理中」，只能人工重排 —— 早上已经攒了 1200 多条，不能再加。
    """
    d = cfg["runtime"]["state_dir"]
    if not os.path.isabs(d):
        d = os.path.join(BASE_DIR, d)
    return os.path.join(d, "STOP_AFTER_TASK")


# ----------------------------------------------------------------------
# 单实例锁
# ----------------------------------------------------------------------
_MUTEX_HANDLE = None
_LOCK_FILE_HANDLE = None
LOCK_PID_WIDTH = 12


def _hold_mutex(name):
    """Windows 命名互斥体做单实例锁。

    返回 handle = 拿到了；返回 False = 已有同名实例；返回 None = 用不了（退回 PID 文件）。
    「创建 + 是否已存在」在 CreateMutexW 一次调用里完成，没有「两个进程同时起来、
    都以为自己是第一个」的竞态——PID 文件那种先查后写就有这个洞，正是双 worker 的成因。
    """
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        k32.CreateMutexW.restype = wintypes.HANDLE
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        h = k32.CreateMutexW(None, True, name)
        err = ctypes.get_last_error()
        if not h:
            log.warning("创建互斥体失败（错误码 %s），改用 PID 文件判断", err)
            return None
        if err == 183:          # ERROR_ALREADY_EXISTS
            k32.CloseHandle(h)
            return False
        return h
    except Exception as e:
        log.warning("互斥体不可用（%s），改用 PID 文件判断", e)
        return None


def _hold_file_lock(lock_path):
    """独占文件句柄做第二道单实例锁：跨账号、跨会话都拦得住。

    原来只靠「读 PID + OpenProcess 判断存活」，如果另一个 worker 是别的账号起的
    （计划任务用 Administrator、手动启动用 win11），OpenProcess 会被拒绝，
    _pid_alive 返回 False，于是两边都认为对方已经死了，双双接管同一个锁文件——
    这就是「一台机器两个 worker 抢单」的漏洞。改成持有排他句柄后，
    第二个进程无论什么账号、什么会话、从哪个目录启动，拿不到锁就直接退出。
    """
    global _LOCK_FILE_HANDLE
    try:
        import msvcrt
    except ImportError:
        return None
    fh = None
    try:
        fh = open(lock_path, "a+", encoding="utf-8")
        fh.seek(0, 2)
        if fh.tell() == 0:          # Windows 上锁一个不存在的字节区间不可靠，先垫一位
            fh.write(" ")
            fh.flush()
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        if fh is not None:
            try:
                fh.close()
            except Exception:
                pass
        return False
    except Exception as e:
        if fh is not None:
            try:
                fh.close()
            except Exception:
                pass
        log.warning("文件锁不可用（%s），退回 PID 判断", e)
        return None
    fh.seek(0)
    fh.write(str(os.getpid()).ljust(LOCK_PID_WIDTH))
    fh.flush()
    _LOCK_FILE_HANDLE = fh          # 句柄要一直持有到进程结束，绝不 close
    return fh


def _machine_lock_path():
    """机器级锁文件（不随实例名/目录变化），保证一台机器只可能有一个接单进程。"""
    base = os.environ.get("ProgramData") or r"C:\ProgramData"
    d = os.path.join(base, "ComfyWorker")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        return None
    return os.path.join(d, "worker.lock")


def acquire_lock(state_dir, instance=None):
    global _MUTEX_HANDLE
    if os.name == "nt":
        # 名字不带实例后缀：一台机器只允许一个接单进程，与 --instance、启动目录无关
        got = _hold_mutex("Global\\ComfyVideoWorker")
        if got is None:
            # 某些环境没有 SeCreateGlobalPrivilege，退回会话级命名
            got = _hold_mutex("Local\\ComfyVideoWorker")
        if got is False:
            log.warning("[单实例] 已经有一个接单进程在跑（同名互斥体已存在），"
                        "本进程直接退出，不会重复领单。")
            raise SystemExit("[single-instance] another worker is already running on this PC. "
                             "This process exits now and will NOT claim any task.")
        if got:
            _MUTEX_HANDLE = got

    # 第二道锁：机器级独占文件句柄，跨账号 / 跨会话都能拦住
    mlock = _machine_lock_path()
    if mlock:
        held = _hold_file_lock(mlock)
        if held is False:
            log.warning("[单实例] 机器锁已被另一个进程独占（%s），本进程退出，不会重复领单。", mlock)
            raise SystemExit("[single-instance] %s is exclusively locked by another worker. "
                             "This process exits now and will NOT claim any task." % mlock)

    os.makedirs(state_dir, exist_ok=True)
    lock_path = os.path.join(state_dir, "worker.lock")
    if os.path.exists(lock_path):
        try:
            with open(lock_path, "r", encoding="utf-8") as f:
                old_pid = int((f.read() or "0").strip() or 0)
        except Exception:
            old_pid = 0
        if old_pid and old_pid != os.getpid() and _pid_alive(old_pid):
            log.warning("[单实例] 已有实例在运行（PID %s），本进程退出。", old_pid)
            raise SystemExit(f"[single-instance] another worker is already running (PID {old_pid}). "
                             f"Stop it first.")
    with open(lock_path, "w", encoding="utf-8") as f:
        f.write(str(os.getpid()).ljust(LOCK_PID_WIDTH))
    return lock_path


def _pid_alive(pid):
    """判断 PID 是否对应一个仍在运行的进程。

    只用 OpenProcess 判断是不够的：Windows 会复用 PID，进程退出后
    同号进程可能已经被别的程序占用，于是残留锁被误判为“有实例在跑”，
    导致 worker 永远起不来。这里再加一次 GetExitCodeProcess 校验。
    """
    try:
        import ctypes
        from ctypes import wintypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return False
        try:
            code = wintypes.DWORD()
            if k32.GetExitCodeProcess(h, ctypes.byref(code)):
                return code.value == STILL_ACTIVE
            return False
        finally:
            k32.CloseHandle(h)
    except Exception:
        return False


def release_lock(lock_path):
    try:
        if lock_path and os.path.exists(lock_path):
            os.remove(lock_path)
    except Exception:
        pass


# ----------------------------------------------------------------------
# 云端接口
# ----------------------------------------------------------------------
class CloudClient:
    def __init__(self, cfg):
        self.cfg = cfg
        self.base = cfg["base"].rstrip("/")
        self.timeout = cfg["timeout"]
        self.session = requests.Session()
        if cfg.get("token"):
            self.session.headers["Authorization"] = f"Bearer {cfg['token']}"
        self.session.headers["Content-Type"] = "application/json"

    def _url(self, path):
        return self.base + path

    def claim(self, task_type=None):
        """POST {base}/claim，返回任务 dict 或 None。

        task_type 为空时不带任何参数（与升级前逐字节一致，三台视频机不受影响）；
        图片机配 api.claim_type="image"，只领图片任务。
        """
        params = {"type": task_type} if task_type else None
        r = self.session.post(self._url(self.cfg["claim_path"]), timeout=self.timeout, params=params)
        if r.status_code == 204:
            return None
        r.raise_for_status()
        if not r.text.strip():
            return None
        data = r.json()
        if isinstance(data, dict):
            if data.get("code") not in (None, 0):
                log.debug("claim 返回非 0 code=%s msg=%s", data.get("code"), data.get("msg"))
                return None
            payload = data.get("data", data)
            if isinstance(payload, dict) and payload.get("id") is not None:
                return payload
        return None

    def upload(self, local_path, task_id=None, upload_path=None):
        """把成片 POST 到云端上传接口，返回服务端给的 HTTP 地址。
        接口约定（后端实现，见 UPLOAD-API-后端约定.md）：
            POST {base}/upload   multipart/form-data
                file   = mp4 文件
                taskId = 任务 id（可选）
            200 -> {"code":0,"data":{"url":"https://..."}}
        """
        path = (upload_path or self.cfg.get("upload_path") or "").strip()
        if not path:
            raise ValueError("未配置 api.upload_path")
        url = path if path.startswith("http") else self._url(path)
        field = self.cfg.get("upload_field") or "file"
        timeout = float(self.cfg.get("upload_timeout") or 180)

        size = os.path.getsize(local_path)
        log.info("[上传] 开始上传 %s (%s) -> %s", os.path.basename(local_path), _human(size), url)
        with open(local_path, "rb") as fh:
            files = {field: (os.path.basename(local_path), fh, "video/mp4")}
            data = {} if task_id is None else {"taskId": str(task_id)}
            # 去掉 session 上的 application/json，否则 multipart 会被拒绝
            r = self.session.post(url, files=files, data=data, timeout=timeout,
                                  headers={"Content-Type": None})
        if r.status_code != 200:
            raise IOError(f"上传失败 HTTP {r.status_code}: {r.text[:300]}")
        got = self._pick_url(r)
        if not got:
            raise IOError(f"上传返回里找不到 HTTP 地址: {r.text[:300]}")
        return got

    @staticmethod
    def _pick_url(resp):
        """在响应里找第一个 http(s) 地址，兼容 data.url / videoUrl / 纯字符串等写法。"""
        try:
            obj = resp.json()
        except Exception:
            txt = (resp.text or "").strip().strip('"')
            return txt if txt.startswith(("http://", "https://")) else None

        def walk(o, depth=0):
            if depth > 4:
                return None
            if isinstance(o, str):
                return o if o.startswith(("http://", "https://")) else None
            if isinstance(o, dict):
                for k in ("url", "videoUrl", "fileUrl", "path", "href"):
                    if k in o:
                        got = walk(o[k], depth + 1)
                        if got:
                            return got
                for k in ("data", "result", "file", "media"):
                    if k in o:
                        got = walk(o[k], depth + 1)
                        if got:
                            return got
                for v in o.values():
                    got = walk(v, depth + 1)
                    if got:
                        return got
            if isinstance(o, list):
                for v in o:
                    got = walk(v, depth + 1)
                    if got:
                        return got
            return None

        return walk(obj)

    def complete(self, task_id, video_url, remark="本地ComfyUI生成完成"):
        body = {"taskId": task_id, "videoUrl": video_url, "remark": remark}
        r = self.session.post(self._url(self.cfg["complete_path"]), json=body, timeout=self.timeout)
        r.raise_for_status()
        return r

    def fail(self, task_id, reason):
        body = {"taskId": task_id, "reason": str(reason)[:800]}
        r = self.session.post(self._url(self.cfg["fail_path"]), json=body, timeout=self.timeout)
        r.raise_for_status()
        return r


# ----------------------------------------------------------------------
# ComfyUI
# ----------------------------------------------------------------------
class ComfyClient:
    def __init__(self, cfg):
        self.cfg = cfg
        self.url = cfg["url"].rstrip("/")
        self.session = requests.Session()
        self.client_id = str(uuid.uuid4())

    def ping(self):
        r = self.session.get(f"{self.url}/system_stats", timeout=10)
        r.raise_for_status()
        return r.json()

    def submit(self, api_prompt):
        r = self.session.post(
            f"{self.url}/prompt",
            json={"prompt": api_prompt, "client_id": self.client_id},
            timeout=60,
        )
        if r.status_code != 200:
            raise RuntimeError(f"ComfyUI 拒绝任务 HTTP {r.status_code}: {r.text[:800]}")
        data = r.json()
        if data.get("node_errors"):
            raise RuntimeError(f"ComfyUI 节点校验失败: {json.dumps(data['node_errors'], ensure_ascii=False)[:800]}")
        pid = data.get("prompt_id")
        if not pid:
            raise RuntimeError(f"ComfyUI 未返回 prompt_id: {data}")
        return pid

    def cancel(self, prompt_id, interrupt=False):
        """把任务从队列里撤掉。

        注意：默认不发全局 /interrupt —— 那会打断 ComfyUI 正在进行的模型加载，
        本机实测会导致进程原生崩溃（release mmap 阶段）。只在明确需要时手动开启。
        """
        try:
            self.session.post(f"{self.url}/queue", json={"delete": [prompt_id]}, timeout=10)
        except Exception:
            pass
        if interrupt:
            try:
                self.session.post(f"{self.url}/interrupt", timeout=10)
            except Exception:
                pass

    def queue_state(self):
        try:
            d = self.session.get(f"{self.url}/queue", timeout=10).json()
            return len(d.get("queue_running", [])), len(d.get("queue_pending", []))
        except Exception:
            return None

    def queue_contains(self, prompt_id):
        """队列里还有没有这个 prompt_id。True/False 是明确答案，None 表示没问出来。"""
        try:
            d = self.session.get(f"{self.url}/queue", timeout=10).json()
        except Exception:
            return None
        for bucket in ("queue_running", "queue_pending"):
            for item in d.get(bucket) or []:
                if isinstance(item, (list, tuple)) and len(item) > 1 and item[1] == prompt_id:
                    return True
        return False

    def wait_for(self, prompt_id, timeout=None, poll=None):
        """轮询 /history 直到出片，返回 (media_info, outputs)。"""
        timeout = timeout or self.cfg["timeout"]
        poll = poll or self.cfg["poll_interval"]
        started = time.time()
        last_note = 0
        missing = 0          # 连续"ComfyUI 能连上、但队列和 history 里都没这单"的次数
        while True:
            elapsed = time.time() - started
            if elapsed > timeout:
                raise TimeoutError(f"等待出片超时（{int(elapsed)}s > {timeout}s）")

            try:
                hist = self.session.get(f"{self.url}/history/{prompt_id}", timeout=20).json()
            except Exception as e:
                log.warning("查询 ComfyUI history 失败（将重试）: %s", e)
                hist = {}

            rec = hist.get(prompt_id)
            if not rec and elapsed > 30:
                # ComfyUI 重启 / 队列被清空时，这单会从 history 和 queue 里一起消失。
                # 旧逻辑会傻等到 timeout（1 小时），期间整台机器不出片，所以这里快速判死。
                in_q = self.queue_contains(prompt_id)
                if in_q is False:
                    missing += 1
                    if missing >= 3:
                        raise RuntimeError(
                            "ComfyUI 已重启或队列被清空，prompt_id 不在队列也不在 history，本次任务作废")
                elif in_q is True:
                    missing = 0
            if rec:
                missing = 0
                status = rec.get("status") or {}
                if status.get("status_str") == "error":
                    msgs = status.get("messages") or []
                    raise RuntimeError(f"ComfyUI 执行失败: {json.dumps(msgs, ensure_ascii=False)[:800]}")
                media = self._extract_media(rec.get("outputs") or {})
                if media:
                    return media, rec.get("outputs") or {}
                if status.get("completed"):
                    # 有的工作流（如 SaveImagesByTxt）不把文件回写到 history，
                    # 交给上层按 watch_dirs 扫盘处理
                    return None, rec.get("outputs") or {}

            if elapsed - last_note > 30:
                qs = self.queue_state()
                extra = f"队列 running={qs[0]} pending={qs[1]}" if qs else ""
                log.info("等待出片中... 已等待 %ds %s", int(elapsed), extra)
                last_note = elapsed
            time.sleep(poll)

    @staticmethod
    def _extract_media(outputs):
        """兼容 gifs / videos / images 各种输出字段，优先 mp4。"""
        candidates = []
        for node_id, node_out in outputs.items():
            for key in ("gifs", "videos", "images", "video"):
                val = node_out.get(key)
                if isinstance(val, list) and val and isinstance(val[0], dict):
                    for item in val:
                        if item.get("filename"):
                            candidates.append((item, key))
        if not candidates:
            return None
        for item, key in candidates:
            if str(item["filename"]).lower().endswith(".mp4"):
                return item
        return candidates[0][0]

    def download(self, media_info, dest_path):
        params = {
            "filename": media_info["filename"],
            "subfolder": media_info.get("subfolder", ""),
            "type": media_info.get("type", "output"),
        }
        with self.session.get(f"{self.url}/view", params=params, stream=True, timeout=300) as r:
            r.raise_for_status()
            tmp = dest_path + ".part"
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        f.write(chunk)
            os.replace(tmp, dest_path)
        return os.path.getsize(dest_path)


# ----------------------------------------------------------------------
# NAS
# ----------------------------------------------------------------------
def safe_name(s):
    bad = set('\\/:*?"<>|')
    cleaned = "".join(c for c in str(s) if c not in bad).strip().strip(".")
    return cleaned or "未分类"


class NasStore:
    def __init__(self, cfg, share=None):
        self.cfg = cfg
        self.root = cfg["root"]
        self.share = share

    def target_path(self, category, filename):
        cat = safe_name(category or self.cfg["default_category"])
        folder = os.path.join(self.root, cat)
        return folder, os.path.join(folder, filename)

    def save(self, local_file, category, filename):
        """把本地文件复制到 NAS 分类目录，返回最终路径（带重试 + 大小校验）。"""
        folder, target = self.target_path(category, filename)
        retries = int(self.cfg.get("retries", 3))
        last_err = None
        for attempt in range(1, retries + 1):
            try:
                os.makedirs(folder, exist_ok=True)
                part = target + ".part"
                with open(local_file, "rb") as src, open(part, "wb") as dst:
                    while True:
                        buf = src.read(1024 * 1024)
                        if not buf:
                            break
                        dst.write(buf)
                    dst.flush()
                    os.fsync(dst.fileno())
                if self.cfg.get("verify_size", True):
                    if os.path.getsize(part) != os.path.getsize(local_file):
                        raise IOError("复制后大小不一致")
                os.replace(part, target)
                log.info("[NAS] 成片已保存: %s (%s)", target, _human(os.path.getsize(target)))
                return target
            except Exception as e:
                last_err = e
                log.warning("[NAS] 第 %d/%d 次保存失败: %s", attempt, retries, e)
                time.sleep(2 * attempt)
        raise IOError(f"写入 NAS 失败: {last_err}")

    def probe(self):
        """读写探针：直接在根目录写一个小文件 -> 读回校验 -> 删除（不建子目录，避免 SMB 删目录问题）。"""
        os.makedirs(self.root, exist_ok=True)
        probe = os.path.join(self.root, f".worker_probe_{os.getpid()}.tmp")
        token = uuid.uuid4().hex
        with open(probe, "w", encoding="utf-8") as f:
            f.write(token)
        with open(probe, "r", encoding="utf-8") as f:
            back = f.read()
        try:
            os.remove(probe)
        except Exception as e:
            log.debug("探针文件清理失败（不影响使用）: %s", e)
        if back != token:
            raise IOError("NAS 回读内容不一致")
        return True

    def build_url(self, category, filename):
        from urllib.parse import quote
        cat = safe_name(category or self.cfg["default_category"])
        rel = f"{quote(cat)}/{quote(filename)}"

        prefix = (self.cfg.get("public_url_prefix") or "").rstrip("/")
        if prefix:
            return f"{prefix}/{rel}"
        if self.share:
            return f"{self.share.base_url()}/{rel}"
        log.warning("既没配 public_url_prefix，也没启用 http_share，回调将回传 UNC 路径（服务端多半无法直接访问）")
        return os.path.join(self.root, cat, filename)


def _human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}TB"


# ----------------------------------------------------------------------
# 可选：把 NAS 成片目录以只读 HTTP 方式暴露出去，供服务端下载
# （NAS 自带 HTTP 服务不能直接映射到该目录时使用）
# ----------------------------------------------------------------------
class HttpShare:
    def __init__(self, cfg, root, log_=None):
        from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
        import threading

        self.cfg = cfg
        self.root = root
        self.prefix = "/" + (cfg.get("path_prefix") or "").strip("/") if cfg.get("path_prefix") else ""
        port = int(cfg.get("port") or 9000)
        host = (cfg.get("host") or "").strip() or _guess_lan_ip()
        prefix = self.prefix

        class Handler(SimpleHTTPRequestHandler):
            def __init__(self, *a, **kw):
                super().__init__(*a, directory=root, **kw)

            def translate_path(self, path):
                if prefix and path.startswith(prefix):
                    path = path[len(prefix):] or "/"
                return super().translate_path(path)

            def log_message(self, *a):
                pass

            # 自己实现 GET/HEAD，补上 Range 支持：Safari / 微信内置浏览器
            # 没有 Accept-Ranges 的话视频会加载失败或无法拖动进度条
            def do_HEAD(self):
                self._serve(True)

            def do_GET(self):
                self._serve(False)

            def _serve(self, head_only):
                path = self.translate_path(self.path)
                if os.path.isdir(path):
                    return super().do_HEAD() if head_only else super().do_GET()
                if not os.path.isfile(path):
                    self.send_error(404, "File not found")
                    return

                size = os.path.getsize(path)
                start, end, code = 0, size - 1, 200
                rng = (self.headers.get("Range") or "").strip()
                if rng.startswith("bytes=") and size > 0:
                    a, _, b = rng[6:].split(",")[0].partition("-")
                    try:
                        if a:
                            start = int(a)
                            end = int(b) if b else size - 1
                        else:
                            start = max(0, size - int(b))
                            end = size - 1
                    except ValueError:
                        start, end = 0, size - 1
                    start = max(0, min(start, size - 1))
                    end = min(end, size - 1)
                    if start > end:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.end_headers()
                        return
                    code = 206

                length = end - start + 1
                self.send_response(code)
                self.send_header("Content-Type", self.guess_type(path))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(length))
                if code == 206:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.end_headers()
                if head_only:
                    return
                try:
                    with open(path, "rb") as fh:
                        fh.seek(start)
                        left = length
                        while left > 0:
                            chunk = fh.read(min(256 * 1024, left))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            left -= len(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.httpd = ThreadingHTTPServer((host, port), Handler)
        self.host = host
        self.port = port
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        (log_ or log).info("[HttpShare] 已在 http://%s:%s%s 提供成片下载", host, port, prefix or "/")

    def base_url(self):
        p = self.prefix
        return f"http://{self.host}:{self.port}{p}"


def _guess_lan_ip(target="192.168.202.11"):
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect((target, 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


# ----------------------------------------------------------------------
# 运行状态心跳（给 NAS 看板汇总用）
# ----------------------------------------------------------------------
CREATE_NO_WINDOW = 0x08000000


class Monitor:
    """每 N 秒往 NAS 写一份本机状态 JSON，看板页面只读这些文件。

    一切异常都要吞掉：看板挂了不能影响出片。
    """

    def __init__(self, cfg, instance, log_=None):
        mcfg = (cfg.get("runtime") or {}).get("monitor") or {}
        self.enabled = bool(mcfg.get("enabled", False))
        self.root = (mcfg.get("dir") or "").strip()
        self.interval = max(3, int(mcfg.get("interval", 10) or 10))
        self.instance = instance
        self.state_dir = abs_path(cfg["runtime"]["state_dir"])
        self.log = log_ or log
        self.started = time.time()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._warned = False
        self._hist_warned = False
        self._thread = None
        self.state = {
            "instance": instance,
            "kind": str((cfg.get("runtime") or {}).get("kind") or "video").lower(),
            "status": "starting",
            "task_id": None,
            "category": None,
            "prompt": "",
            "started_at": None,
            "updated_at": 0,
            "pid": os.getpid(),
            "comfy": None,
            "done_today": 0,
            "failed_today": 0,
            "last_done": None,
            "recent": [],
            "day": time.strftime("%Y-%m-%d"),
            # 能力标记：本进程会给「没有中台任务号」的直发单跳过云回调。
            # 看板靠它判断视频发单能不能开（老版本没这个字段，就不开）。
            "cb_guard": 1,
        }
        self._load()

    # ---------------- 本地计数持久化 ----------------
    def _state_file(self):
        return os.path.join(self.state_dir, "monitor_state.json")

    def _load(self):
        try:
            with open(self._state_file(), "r", encoding="utf-8") as f:
                data = json.load(f)
            today = time.strftime("%Y-%m-%d")
            if data.get("day") == today:
                self.state["done_today"] = int(data.get("done_today") or 0)
                self.state["failed_today"] = int(data.get("failed_today") or 0)
            self.state["recent"] = list(data.get("recent") or [])[:200]
        except Exception:
            pass

    def _save(self):
        try:
            payload = {k: self.state[k] for k in ("day", "done_today", "failed_today", "recent")}
            tmp = self._state_file() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
            os.replace(tmp, self._state_file())
        except Exception:
            pass

    def _roll_day(self):
        today = time.strftime("%Y-%m-%d")
        if self.state["day"] != today:
            self.state["day"] = today
            self.state["done_today"] = 0
            self.state["failed_today"] = 0
            self._save()

    # ---------------- 状态切换 ----------------
    def idle(self):
        with self._lock:
            if self.state["status"] == "idle":
                return
            self._roll_day()
            self.state.update(status="idle", task_id=None, category=None,
                              prompt="", started_at=None)

    def working(self, task):
        with self._lock:
            self._roll_day()
            self.state.update(
                status="working",
                task_id=task.get("id"),
                category=task.get("category"),
                prompt=(task.get("prompt") or "").replace("\n", " ")[:120],
                started_at=time.time(),
            )

    def paused(self):
        """看板把本机开关关掉了：不再领单，但进程活着（恢复时不用重启）。"""
        with self._lock:
            if self.state["status"] == "paused":
                return
            self._roll_day()
            self.state.update(status="paused", task_id=None, category=None,
                              prompt="", started_at=None)

    def set_comfy(self, ok):
        with self._lock:
            self.state["comfy"] = bool(ok)

    def _finish(self, task, seconds, ok, detail="", extra=""):
        with self._lock:
            self._roll_day()
            item = {
                "task_id": task.get("id"),
                "category": task.get("category"),
                "seconds": round(seconds, 1),
                "at": time.time(),
                "ok": ok,
                "file": detail if ok else "",
                "path": (extra if ok else ""),
                "error": "" if ok else str(detail)[:160],
            }
            self.state["recent"] = ([item] + list(self.state["recent"]))[:200]
            if ok:
                self.state["done_today"] += 1
                self.state["last_done"] = item
            else:
                self.state["failed_today"] += 1
            self.state.update(status="idle", task_id=None, category=None,
                              prompt="", started_at=None)
            self._save()
        # 追加到 NAS 的完成记录（每台一个 jsonl）：worker 重启、重装都不丢历史
        self._append_history(item)

    # ---------------- 完成记录（追加写） ----------------
    def _append_history(self, item):
        if not (self.enabled and self.root):
            return
        try:
            folder = os.path.join(self.root, "完成记录")
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, safe_name(self.instance) + ".jsonl")
            rec = dict(item)
            rec["instance"] = self.instance
            rec["iso"] = time.strftime("%Y-%m-%d %H:%M:%S",
                                       time.localtime(item.get("at") or time.time()))
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception as e:
            if not self._hist_warned:
                self.log.warning("[看板] 完成记录写入失败（不影响出片）：%s", e)
                self._hist_warned = True

    def done(self, task, seconds, url=""):
        name = os.path.basename(url.replace("/", os.sep)) if url else ""
        self._finish(task, seconds, True, name, url or "")

    def failed(self, task, seconds, err):
        self._finish(task, seconds, False, err)

    # ---------------- 心跳线程 ----------------
    def start(self):
        if not self.enabled or not self.root:
            return
        self._thread = threading.Thread(target=self._loop, name="monitor", daemon=True)
        self._thread.start()
        self.log.info("[看板] 心跳已开启，目录=%s", self.root)

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.is_set():
            self._write()
            self._stop.wait(self.interval)

    def _gpu(self):
        try:
            out = subprocess.check_output(
                ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total",
                 "--format=csv,noheader,nounits"],
                timeout=4, creationflags=CREATE_NO_WINDOW,
            ).decode("utf-8", "ignore").strip().splitlines()[0]
            util, used, total = [x.strip() for x in out.split(",")]
            return {"util": int(float(util)), "vram_used": int(float(used)),
                    "vram_total": int(float(total))}
        except Exception:
            return None

    def _write(self):
        try:
            folder = os.path.join(self.root, "heartbeat")
            os.makedirs(folder, exist_ok=True)
            with self._lock:
                payload = dict(self.state)
                payload["recent"] = list(self.state["recent"])
            payload["updated_at"] = time.time()
            payload["uptime"] = int(time.time() - self.started)
            payload["gpu"] = self._gpu()
            payload["version"] = "2026-12-03"
            path = os.path.join(folder, safe_name(self.instance) + ".json")
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
            os.replace(tmp, path)
            self._warned = False
        except Exception as e:
            if not self._warned:
                self.log.warning("[看板] 心跳写入失败（不影响出片）：%s", e)
                self._warned = True


# ----------------------------------------------------------------------
# 任务处理
# ----------------------------------------------------------------------
class Worker:
    def __init__(self, cfg, dry_run=False):
        self.cfg = cfg
        self.dry_run = dry_run
        self.cloud = CloudClient(cfg["api"])
        self.comfy = ComfyClient(cfg["comfy"])
        self.share = None
        share_cfg = cfg["nas"].get("http_share") or {}
        if share_cfg.get("enabled"):
            try:
                self.share = HttpShare(share_cfg, cfg["nas"]["root"])
            except Exception as e:
                log.error("[HttpShare] 启动失败（将退回 UNC 路径）: %s", e)
        self.nas = NasStore(cfg["nas"], share=self.share)
        self.work_dir = abs_path(cfg["runtime"]["work_dir"])
        self.state_dir = abs_path(cfg["runtime"]["state_dir"])
        os.makedirs(self.work_dir, exist_ok=True)
        os.makedirs(self.state_dir, exist_ok=True)
        self.pending_file = os.path.join(self.state_dir, "pending_callbacks.jsonl")
        self._comfy_down = False
        import socket
        self.instance = (cfg["runtime"].get("instance_name") or "").strip() or socket.gethostname()
        self._object_info = None
        self._last_source = None
        self.monitor = Monitor(cfg, self.instance, log_=log)
        self.monitor.start()
        self.monitor_dir = self.monitor.root or ""     # 看板「暂停接单.txt」就在这个目录

        # 图片模式：只有 kind=image 才导入 image_pipeline，
        # 视频机器的进程里连这个模块都不会被加载，出问题也波及不到视频线。
        # 分诊开关（只有视频模式才用得上）：领到的任务不是视频就转图片队列，
        # 本机绝不下手。设 runtime.route_guard=false 可退回「什么单都跑」。
        self.route_guard = bool((cfg.get("runtime") or {}).get("route_guard", True))
        self.forwarded_file = os.path.join(self.state_dir, "forwarded.jsonl")

        # 取单来源：nas = 只从 NAS 视频队列领，一个 claim 都不发（分发器模式）
        self.nas_mode = str((cfg.get("source") or {}).get("mode") or "cloud").strip().lower() == "nas"
        self.video_queue = video_queue_dir(cfg)
        if self.nas_mode:
            for sub in ("inbox", "done", "failed"):
                try:
                    os.makedirs(os.path.join(self.video_queue, sub), exist_ok=True)
                except Exception as e:
                    log.error("[取单] 建目录失败 %s\\%s：%s", self.video_queue, sub, e)
            log.info("[取单] NAS 模式，视频队列=%s（不再直接 claim 中台）", self.video_queue)

        self.kind = str((cfg.get("runtime") or {}).get("kind") or "video").strip().lower()
        self.image = None
        if self.kind == "image":
            import image_pipeline
            self.image = image_pipeline.ImagePipeline(self)
            log.info("[模式] 图片流水线已加载，工作流=%s，收件目录=%s",
                     ", ".join(self.image.workflows.keys()) or "(空)", self.image.inbox)
        elif self.kind != "video":
            log.warning("[模式] runtime.kind=%r 不认识，按视频线运行", self.kind)

    # ---------------- 工作流 ----------------
    def build_prompt(self, prompt_text, category=None):
        import workflow_convert as wc

        ccfg = self.cfg["comfy"]
        wf = ccfg["workflow"]
        if not wf or not os.path.exists(wf):
            raise FileNotFoundError(f"工作流文件不存在: {wf}")

        data = wc.load_workflow(wf)
        if wc.is_api_format(data):
            api = data
            log.info("[工作流] 文件已是 API 格式，直接使用")
        else:
            if self._object_info is None:
                self._object_info = wc.fetch_object_info(self.comfy.url)
                log.info("[工作流] 已获取 ComfyUI 节点定义 %d 条", len(self._object_info))
            api = wc.ui_to_api(data, self._object_info, cfg=ccfg.get("convert"), log=log.info)

        wc.inject_prompt(api, ccfg["prompt_node_id"], ccfg.get("prompt_field", "prompt"),
                         prompt_text, log=log.info)
        if ccfg.get("randomize_seed") and ccfg.get("seed_node_id"):
            seed = random.randint(0, 2 ** 32 - 1)
            wc.inject_seed(api, ccfg["seed_node_id"], seed)
            log.info("[工作流] 随机 seed=%s", seed)
        api = wc.prune_api(api, root_types=None, log=log.info)
        self._apply_category_folder(api, category)
        return api

    def _apply_category_folder(self, api, category):
        """把云端分类名写进保存节点的 name，成片按分类建子文件夹、文件自动加序号。"""
        ccfg = self.cfg["comfy"]
        if not category or not ccfg.get("category_as_name", True):
            return
        field = ccfg.get("name_field") or "name"
        node_id = str(ccfg.get("name_node_id") or "").strip()
        node = api.get(node_id) if node_id else None
        if not node:
            for nid, cand in api.items():
                ins = cand.get("inputs") or {}
                if "output_dir" in ins and field in ins:
                    node_id, node = nid, cand
                    break
        if not node:
            log.warning("没找到可写入分类名的保存节点，跳过（成片可能落在默认目录）")
            return
        cat = safe_name(category)
        node["inputs"][field] = cat
        log.info("[工作流] 保存文件夹=%s（节点 %s.%s）", cat, node_id, field)

    def validate_only(self, prompt_text="worker 自检提示词", submit=False):
        """静态校验工作流（默认不碰 ComfyUI 队列，避免打断正在跑的生成）。"""
        import workflow_convert as wc

        if self.image is not None:
            api = self.image.build_api({"id": "0", "prompt": prompt_text})
            target = self.image.resolve({"id": "0", "prompt": prompt_text})[0]
            log.info("[自检] 图片模式，用工作流「%s」校验", target)
        else:
            api = self.build_prompt(prompt_text)
        if self._object_info is None:
            self._object_info = wc.fetch_object_info(self.comfy.url)
        problems = wc.validate_api(api, self._object_info, log=log.info)
        if problems:
            raise RuntimeError(f"静态校验发现 {len(problems)} 处问题，详见日志")

        if submit:
            log.warning("已开启 --submit：会真实入队，空队列时会立刻开始执行/加载模型")
            pid = self.comfy.submit(api)
            log.info("[提交校验] ComfyUI 接受任务 prompt_id=%s，已从队列撤出", pid)
            self.comfy.cancel(pid)
        return api

    # ---------------- 单任务 ----------------
    def fetch_media(self, media, dest_path, since_ts=0):
        """
        取成片，三种来源依次尝试：
          1) history 给出的文件名，在本机 output 目录里直接读
          2) 配置的 watch_dirs 里扫「since_ts 之后最新生成的 mp4」
             （SaveImagesByTxt 这类节点会直接写到自己的目录，history 不回传文件名）
          3) 退回 /view 接口下载
        """
        cfg = self.cfg["comfy"]
        od = (cfg.get("output_dir") or "").strip()
        if media and od:
            src = os.path.join(od, media.get("subfolder") or "", media["filename"])
            if os.path.exists(src):
                self._last_source = src
                shutil.copyfile(src, dest_path)
                log.info("[取片] 直接读磁盘: %s", src)
                return os.path.getsize(dest_path)

        newest = self._scan_watch_dirs(since_ts)
        if newest:
            self._last_source = newest
            shutil.copyfile(newest, dest_path)
            log.info("[取片] 扫盘命中: %s", newest)
            return os.path.getsize(dest_path)

        if media:
            log.info("[取片] 磁盘上没找到，改走 /view 下载: %s", media.get("filename"))
            return self.comfy.download(media, dest_path)
        raise RuntimeError(
            f"任务完成但找不到成片文件，请检查 comfy.watch_dirs 是否包含落盘目录: {cfg.get('watch_dirs')}"
        )

    def _cleanup_source(self):
        """成片已安全落到 NAS 后，删掉本机上那份（只在 output_dir 内的才删）。

        多机部署时每台机器写自己的本地 output，避免共用目录互相扫错片；
        本地文件不清理会一直涨盘，所以搬完就删。
        """
        src = self._last_source
        self._last_source = None
        if not src:
            return
        od = (self.cfg["comfy"].get("output_dir") or "").strip()
        try:
            if od:
                src_abs = os.path.abspath(src).lower()
                od_abs = os.path.abspath(od).lower().rstrip("\\") + "\\"
                if not src_abs.startswith(od_abs):
                    log.info("[清理] 源文件不在 output_dir 内，保留: %s", src)
                    return
            os.remove(src)
            log.info("[清理] 已删除本地成片: %s", src)
        except Exception as e:
            log.warning("[清理] 删除本地成片失败（不影响交付）: %s", e)

    def _scan_watch_dirs(self, since_ts, slack=5):
        """在 watch_dirs 里找 since_ts 之后最新的 mp4。"""
        cfg = self.cfg["comfy"]
        dirs = [d for d in (cfg.get("watch_dirs") or []) if d and os.path.isdir(d)]
        best = None
        for d in dirs:
            for root, _dirs, files in os.walk(d):
                for name in files:
                    if not name.lower().endswith((".mp4", ".webm")):
                        continue
                    p = os.path.join(root, name)
                    try:
                        mt = os.stat(p).st_mtime
                    except OSError:
                        continue
                    if since_ts and mt + slack < since_ts:
                        continue
                    if best is None or mt > best[1]:
                        best = (p, mt)
        return best[0] if best else None

    def publish_url(self, category, filename, task_id=None):
        """成片对外地址：优先上传到云端换真链接，失败再退回本地 prefix/UNC 方案。"""
        api_cfg = self.cfg["api"]
        if api_cfg.get("upload_enabled"):
            rel = os.path.join(safe_name(category or self.cfg["nas"]["default_category"]), filename)
            nas_path = os.path.join(self.cfg["nas"]["root"], rel)
            try:
                got = self.cloud.upload(nas_path, task_id, upload_path=api_cfg.get("upload_path"))
                log.info("[上传] 成片已上传: %s", got)
                return got
            except Exception as e:
                log.warning("[上传] 失败，回退到本地地址方案：%s", e)
        return self.nas.build_url(category, filename)

    def process_task(self, task):
        """按 runtime.kind 分派：图片走 image_pipeline，视频走 process()（原样不动）。"""
        if self.image is not None:
            return self.image.process(task)
        return self.process(task)

    def process(self, task):
        task_id = str(task.get("id"))
        prompt = task.get("prompt") or task.get("content") or ""
        category = task.get("category") or self.cfg["nas"]["default_category"]
        if not prompt.strip():
            raise ValueError("任务缺少 prompt 字段")

        log.info(">>> 领取任务 id=%s 分类=%s 提示词=%s", task_id, category, prompt[:60].replace("\n", " "))

        api = self.build_prompt(prompt, category)
        submit_ts = time.time()
        pid = self.comfy.submit(api)
        log.info("[ComfyUI] 已入队 prompt_id=%s", pid)

        media, _ = self.comfy.wait_for(pid)
        log.info("[ComfyUI] 执行完成: %s", (media or {}).get("filename", "（history 未回传文件名，按目录扫盘取片）"))

        ext = os.path.splitext((media or {}).get("filename", ""))[1] or ".mp4"
        ts = int(time.time())
        local = os.path.join(self.work_dir, f"task_{task_id}_{ts}{ext}")
        size = self.fetch_media(media, local, since_ts=submit_ts)

        final_name = f"task_{task_id}_{ts}{ext}"
        self.nas.save(local, category, final_name)
        if self.cfg["comfy"].get("delete_source_after_move"):
            self._cleanup_source()
        rel = f"{safe_name(category or self.cfg['nas']['default_category'])}/{final_name}"

        # 回传内容：nas.callback_mode = "path"（默认，只回传 NAS 保存路径）或 "url"（回传 HTTP 直链）
        # path 模式下不再构造直链：既不需要，也避免每条任务白算一次 URL
        path_val = self._nas_unc(rel)
        mode = (self.cfg["nas"].get("callback_mode") or "path").lower()
        if mode == "url":
            primary, fallback = self.publish_url(category, final_name, task_id), path_val
        else:
            primary, fallback = path_val, None

        if not self.cfg["runtime"].get("keep_local_copy"):
            try:
                os.remove(local)
            except Exception:
                pass

        # 看板直发的视频单没有中台任务号：成片只落 NAS，不往中台回传，
        # 否则会拿一个不存在的 taskId 去 /complete，5 次重试后还进补发队列。
        if self.nas_mode and task.get("task_id") is None:
            log.info("[回调] 直发单（无中台任务号），只落 NAS 不回传中台：%s", rel)
        else:
            self.complete_with_retry(task_id, primary, rel=rel, fallback_url=fallback)
        return primary

    def _nas_unc(self, rel):
        """把 分类/文件名 拼回完整 NAS 路径，放进回调的 remark 里方便人工定位。"""
        if not rel:
            return ""
        return os.path.join(self.cfg["nas"]["root"], rel.replace("/", os.sep))

    def make_remark(self, rel=None, extra="", link=None):
        """remark 只放 NAS 保存路径（link 参数保留仅为兼容旧调用，不再写入）。"""
        unc = self._nas_unc(rel)
        parts = [f"NAS: {unc}" if unc else ""]
        parts += [extra, f"{self.instance} 生成完成"]
        return " | ".join([p for p in parts if p])[:500]

    def _send_complete(self, task_id, video_url, rel=None, fallback_url=None, extra=""):
        """先按配置回传；若服务端以「必须为 HTTP(S)」拒掉 NAS 路径，自动退回直链。"""
        try:
            self.cloud.complete(task_id, video_url,
                                remark=self.make_remark(rel, extra=extra, link=fallback_url or video_url))
            return video_url
        except requests.HTTPError as e:
            body = ""
            try:
                body = (e.response.text or "")[:200]
            except Exception:
                pass
            if fallback_url and fallback_url != video_url and "HTTP" in body and "HTTPS" in body:
                log.warning("[回调] 服务端拒绝 NAS 路径（%s），本次改回直链：%s", body, fallback_url)
                self.cloud.complete(task_id, fallback_url,
                                    remark=self.make_remark(rel, extra=" | ".join(x for x in ("直链", extra) if x),
                                                             link=fallback_url))
                return fallback_url
            raise

    def complete_with_retry(self, task_id, video_url, attempts=5, rel=None, fallback_url=None, extra=""):
        """回调失败要兜住：写本地补发队列，下一轮继续补。"""
        last = None
        used = video_url
        for i in range(1, attempts + 1):
            try:
                used = self._send_complete(task_id, video_url, rel=rel,
                                           fallback_url=fallback_url, extra=extra)
                log.info("[回调成功] taskId=%s videoUrl=%s", task_id, used)
                self._remove_pending(task_id)
                return True
            except Exception as e:
                last = e
                log.warning("[回调] 第 %d/%d 次失败: %s", i, attempts, e)
                time.sleep(min(2 ** i, 30))
        self._add_pending(task_id, used, rel=rel)
        log.error("[回调] 多次失败，已写入补发队列: taskId=%s 原因=%s", task_id, last)
        return False

    def _add_pending(self, task_id, video_url, rel=None):
        with open(self.pending_file, "a", encoding="utf-8") as f:
            f.write(json.dumps({"taskId": task_id, "videoUrl": video_url, "rel": rel,
                                "ts": int(time.time())}, ensure_ascii=False) + "\n")

    def _remove_pending(self, task_id):
        if not os.path.exists(self.pending_file):
            return
        keep = []
        with open(self.pending_file, "r", encoding="utf-8") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                    if str(rec.get("taskId")) != str(task_id):
                        keep.append(line)
                except Exception:
                    continue
        with open(self.pending_file, "w", encoding="utf-8") as f:
            f.writelines(keep)

    def flush_pending(self):
        if not os.path.exists(self.pending_file):
            return
        with open(self.pending_file, "r", encoding="utf-8") as f:
            lines = [l for l in f if l.strip()]
        if not lines:
            return
        log.info("[补发] 有 %d 条未送达的回调，尝试补发", len(lines))
        for line in lines:
            try:
                rec = json.loads(line)
                rel = rec.get("rel")
                path_val = self._nas_unc(rel) if rel else (rec.get("videoUrl") or "")
                link_val = ""
                if rel:
                    cat, _, fname = rel.partition("/")
                    link_val = self.nas.build_url(cat, fname)
                    if self.cfg["api"].get("upload_enabled"):
                        nas_path = os.path.join(self.cfg["nas"]["root"], rel.replace("/", os.sep))
                        if os.path.exists(nas_path):
                            try:
                                link_val = self.cloud.upload(nas_path, rec["taskId"])
                            except Exception as ue:
                                log.warning("[补发] 重新上传失败，改用直链: %s", ue)
                mode = (self.cfg["nas"].get("callback_mode") or "path").lower()
                primary, fb = (link_val, path_val) if mode == "url" else (path_val, link_val)
                self._send_complete(rec["taskId"], primary or rec.get("videoUrl"), rel=rel, fallback_url=fb)
                self._remove_pending(rec["taskId"])
                log.info("[补发成功] taskId=%s", rec["taskId"])
            except Exception as e:
                log.warning("[补发失败] %s", e)
                break

    # ---------------- 任务分诊 ----------------
    def route_of(self, task):
        """返回 'video' / 'image' / 'unknown'；分诊模块没部署时一律当视频。"""
        if task_router is None or not getattr(self, "route_guard", False):
            return "video"
        return task_router.classify(task.get("category"), task.get("prompt"))

    def forward_image(self, task, route):
        """把不是视频的任务交给图片机。

        刻意**不调 complete 也不调 fail**：
        任务留在「处理中」，图片机出完图后用同一个 task_id 回调完成，
        后台记录才是准的；本机立刻回去领下一条，视频队列不会积压。
        """
        tid = task.get("id")
        try:
            path = task_router.forward_image_task(self.cfg, task, reason=route, log=log)
        except Exception as e:
            log.error("[分诊] 转发异常 task=%s：%s", tid, e)
            path = ""
        if not path:
            log.error("[分诊] 任务 id=%s 分类=%r 转发失败，该任务会停在处理中，需人工重排",
                      tid, task.get("category"))
            return False
        log.warning("[分诊] 任务 id=%s 分类=%r 判定=%s 不是视频，已转图片队列 -> %s",
                    tid, task.get("category"), route, path)
        rec = {"task_id": tid, "category": task.get("category"), "route": route,
               "file": path, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
               "by": self.instance}
        try:
            with io.open(self.forwarded_file, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            pass
        return True

    # ---------------- 主循环 ----------------
    def comfy_ready(self):
        """ComfyUI 没就绪就先不领任务。

        云端没有失败上报接口，任务一旦被领下来却提交不上去，就会永久卡在「处理中」。
        所以开机自启这类场景下（worker 可能比 ComfyUI 先起来），必须先把活挡在队列里。
        """
        try:
            self.comfy.ping()
        except Exception as e:
            self.monitor.set_comfy(False)
            if not self._comfy_down:
                log.warning("[ComfyUI] 暂不可用（%s），暂停领取任务，每 10 秒重试", e)
                self._comfy_down = True
            if STOP is not None:
                STOP.wait(10)
            else:
                time.sleep(10)
            return False
        self.monitor.set_comfy(True)
        if self._comfy_down:
            log.info("[ComfyUI] 已就绪，恢复领取任务")
            self._comfy_down = False
        return True

    def run_forever(self):
        api_cfg = self.cfg["api"]
        if "YOUR-DOMAIN" in api_cfg["base"]:
            log.warning("=" * 70)
            log.warning("  config.json 里云端域名还是占位符，领取任务会失败！")
            log.warning("  请把 api.base 改成真实地址后再启动。")
            log.warning("=" * 70)

        log.info("服务启动，实例=%s", self.instance)
        if self.nas_mode:
            n = nas_recover(self.video_queue, log_=log)
            if n:
                log.warning("[取单] 启动回收 %d 单超时未处理的 .working", n)
        log.info("云端=%s ComfyUI=%s", api_cfg["base"], self.cfg["comfy"]["url"])
        log.info("NAS 输出根目录=%s", self.cfg["nas"]["root"])

        backoff = api_cfg["poll_interval"]
        drain_flag = drain_flag_path(self.cfg)
        _sw_off = False        # 看板「接单开关」当前是否关着（只为了少打点日志）
        while not STOP.is_set():
            # 交接：只在两单之间退出，永远不在任务中途被砍
            if os.path.exists(drain_flag):
                log.info("[交接] 收到下班标记，手上没活，退出等重启")
                break
            try:
                self.flush_pending()
                # 看板开关：关着就不领新单（进程不退出，恢复后下一轮继续）
                if is_paused(self.monitor_dir, self.instance):
                    self.monitor.paused()
                    if not _sw_off:
                        log.warning("[暂停] 看板把本机接单关了，手上的活已结束，"
                                    "不再领新单；在「%s」里去掉本机名或点看板开关恢复",
                                    PAUSE_FILE)
                    _sw_off = True
                    STOP.wait(min(5, api_cfg["poll_interval"]))
                    continue
                if _sw_off:
                    log.info("[暂停] 看板已恢复本机接单，继续领单")
                    _sw_off = False
                if not self.comfy_ready():
                    continue
                self.monitor.idle()
                if self.nas_mode:
                    task = nas_take(self.video_queue, log_=log)
                else:
                    task = self.cloud.claim(task_type=(api_cfg.get("claim_type") or "").strip() or None)
                if not task:
                    backoff = api_cfg["poll_interval"]
                    STOP.wait(api_cfg["poll_interval"])
                    continue

                backoff = api_cfg["poll_interval"]
                task_id = task.get("id")

                # 先分诊再动手：图片单绝不能在视频机上跑成 mp4/jpg
                route = self.route_of(task)
                if route != "video":
                    self.forward_image(task, route)
                    if self.nas_mode:
                        nas_ack(self.video_queue, task, True, "判定=%s，已转图片队列" % route)
                    continue

                self.monitor.working(task)
                t0 = time.time()
                try:
                    url = self.process_task(task)
                    self.monitor.done(task, time.time() - t0, url or "")
                    if self.nas_mode:
                        nas_ack(self.video_queue, task, True, url or "")
                except Exception as e:
                    # 图片机专用：领到视频任务说明后端没按 type 过滤。
                    # 这种时候要停手，但不能把任务报失败（那会把别人的视频任务废掉）。
                    if type(e).__name__ == "WrongTaskType":
                        # 领错了类型：既不能跑（会把视频任务跑成图片），
                        # 也不能回调 fail（会把别人的任务直接作废）。
                        # 正确处理是"什么都不回调"，让它停在处理中，由人重排。
                        log.error("[停止接单] %s", e)
                        log.error("[停止接单] 任务 id=%s 本机没有回调完成也没有回调失败，"
                                  "它会一直显示「处理中」，请到中台重排这一单。", task_id)
                        log.error("[停止接单] 本机已停止领新任务。确认后端 claim 支持 "
                                  "?type=image 后再启动。")
                        try:
                            sd = self.cfg.get("runtime", {}).get("state_dir") or "state"
                            os.makedirs(sd, exist_ok=True)
                            with io.open(os.path.join(sd, "wrong_type.json"), "w",
                                         encoding="utf-8") as fh:
                                json.dump({"task_id": task_id,
                                           "type": task.get("type"),
                                           "category": task.get("category"),
                                           "prompt_head": (task.get("prompt") or "")[:120],
                                           "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                                           "note": "本机领错类型后停止接单，该任务未回调，需人工重排"},
                                          fh, ensure_ascii=False, indent=2)
                        except Exception as e2:
                            log.warning("[停止接单] 写 wrong_type.json 失败: %s", e2)
                        STOP.set()
                        continue
                    log.exception("[任务失败] id=%s: %s", task_id, e)
                    self.monitor.failed(task, time.time() - t0, e)
                    if self.nas_mode:
                        nas_ack(self.video_queue, task, False, str(e)[:300])
                    if task_id is not None and not self.dry_run:
                        try:
                            self.cloud.fail(task_id, e)
                            log.info("[已上报失败] taskId=%s", task_id)
                        except Exception as fe:
                            log.warning("[上报失败接口不可用] %s", fe)

            except requests.HTTPError as e:
                code = getattr(e.response, "status_code", None)
                log.error("领取任务 HTTP 错误 %s: %s", code, e)
                if code in (401, 403):
                    log.error("鉴权失败，请检查 config.json 的 api.token")
                STOP.wait(backoff)
                backoff = min(backoff * 2, api_cfg["max_backoff"])
            except Exception as e:
                log.error("主循环异常: %s", e)
                STOP.wait(backoff)
                backoff = min(backoff * 2, api_cfg["max_backoff"])

        log.info("收到停止信号，退出主循环")


STOP = None


def _install_signal_handlers():
    global STOP
    import threading
    STOP = threading.Event()

    def handler(signum, frame):
        log.info("收到信号 %s，准备优雅退出...", signum)
        STOP.set()

    signal.signal(signal.SIGINT, handler)
    try:
        signal.signal(signal.SIGTERM, handler)
    except Exception:
        pass


# ----------------------------------------------------------------------
# 自检
# ----------------------------------------------------------------------
def run_check(cfg):
    ok = True
    print("=" * 72)
    print("环境自检")
    print("=" * 72)

    # 1 Python 依赖
    print(f"[1/4] Python {sys.version.split()[0]} / requests {requests.__version__}  -> OK")

    # 2 ComfyUI
    comfy = ComfyClient(cfg["comfy"])
    try:
        st = comfy.ping()
        ver = (st.get("system") or {}).get("comfyui_version", "?")
        print(f"[2/4] ComfyUI {cfg['comfy']['url']} 在线，版本 {ver}  -> OK")
    except Exception as e:
        ok = False
        print(f"[2/4] ComfyUI 不可用: {e}  -> FAIL")

    # 3 NAS
    nas = NasStore(cfg["nas"])
    try:
        nas.probe()
        print(f"[3/4] NAS 读写正常: {cfg['nas']['root']}  -> OK")
    except Exception as e:
        ok = False
        print(f"[3/4] NAS 不可用: {e}  -> FAIL")

    # 4 工作流
    if str((cfg.get("runtime") or {}).get("kind") or "video").lower() == "image":
        wfs = ((cfg.get("image") or {}).get("workflows") or {})
        if not wfs:
            ok = False
            print("[4/4] 图片模式下 config.image.workflows 为空  -> FAIL")
        else:
            try:
                import workflow_convert as wc
                for name, spec in wfs.items():
                    p = spec.get("file") or ""
                    p = p if os.path.isabs(p) else os.path.join(BASE_DIR, p)
                    if not os.path.exists(p):
                        ok = False
                        print(f"[4/4] 工作流「{name}」文件不存在: {p}  -> FAIL")
                        continue
                    data = wc.load_workflow(p)
                    kind = "API" if wc.is_api_format(data) else ("UI" if wc.is_ui_format(data) else "未知")
                    print(f"[4/4] 工作流「{name}」= {kind}，{len(data)} 节点，提示词节点="
                          f"{spec.get('prompt_node')}.{spec.get('prompt_field') or 'text'}")
            except Exception as e:
                ok = False
                print(f"[4/4] 工作流读取失败: {e}  -> FAIL")
    else:
        wf = cfg["comfy"]["workflow"]
        if not wf or not os.path.exists(wf):
            ok = False
            print(f"[4/4] 工作流文件不存在: {wf}  -> FAIL")
        else:
            try:
                import workflow_convert as wc
                data = wc.load_workflow(wf)
                kind = "API" if wc.is_api_format(data) else ("UI" if wc.is_ui_format(data) else "未知")
                print(f"[4/4] 工作流: {wf}")
                print(f"      格式={kind}，提示词节点={cfg['comfy']['prompt_node_id']}.{cfg['comfy'].get('prompt_field','prompt')}")
            except Exception as e:
                ok = False
                print(f"[4/4] 工作流读取失败: {e}  -> FAIL")

    print("=" * 72)
    print("结论:", "全部通过，可以启动服务" if ok else "存在失败项，请先修复")
    return 0 if ok else 1


def run_url_test(cfg):
    """验证成片 URL 方案是否真的可下载：写一个测试文件 -> 拼 URL -> HTTP 取回比对。"""
    import urllib.request

    nas = NasStore(cfg["nas"])
    share = None
    share_cfg = cfg["nas"].get("http_share") or {}
    if share_cfg.get("enabled"):
        try:
            share = HttpShare(share_cfg, cfg["nas"]["root"])
            nas.share = share
        except Exception as e:
            print(f"[WARN] http_share 启动失败: {e}")

    print("=" * 72)
    print("成片 URL 可达性测试")
    print("=" * 72)
    print(f"public_url_prefix = {cfg['nas'].get('public_url_prefix') or '(未配置)'}")
    print(f"http_share        = {'启用 port ' + str(share.port) if share else '未启用'}")

    token = uuid.uuid4().hex[:12]
    name = f".urltest_{int(time.time())}.txt"
    cat = cfg["nas"].get("default_category") or "未分类"
    folder, target = nas.target_path(cat, name)
    os.makedirs(folder, exist_ok=True)
    with open(target, "w", encoding="utf-8") as f:
        f.write(token)
    print(f"测试文件已写入: {target}")

    url = nas.build_url(cat, name)
    print(f"拼接出的 URL  : {url}")

    ok = False
    if not url.lower().startswith(("http://", "https://")):
        print("结论: 不是 HTTP 地址（既没配 public_url_prefix，也没启用 http_share） -> FAIL")
    else:
        try:
            got = urllib.request.urlopen(url, timeout=15).read().decode("utf-8", "ignore")
            if got.strip() == token:
                print("结论: URL 可直接下载，内容校验一致 -> OK")
                ok = True
            else:
                print(f"结论: 能访问但内容不对（返回 {got[:120]!r}） -> FAIL")
        except Exception as e:
            print(f"结论: 访问失败 {e} -> FAIL")

    try:
        os.remove(target)
    except Exception:
        pass
    print("=" * 72)
    if ok:
        print("这个前缀可以用于回调。填到 config.json 的 nas.public_url_prefix 即可。")
    else:
        print("请检查：NAS 上该目录是否已通过 Web Station/nginx 挂出，或改用 http_share / COS。")
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(description="本地 ComfyUI 视频任务守护进程")
    ap.add_argument("--config", default=CONFIG_PATH)
    ap.add_argument("--once", action="store_true", help="只领取并处理一条任务后退出")
    ap.add_argument("--dry-run", action="store_true", help="只静态校验工作流，不入队、不出片")
    ap.add_argument("--submit", action="store_true", help="配合 --dry-run：额外做一次真实入队校验（会短暂占用 ComfyUI）")
    ap.add_argument("--check", action="store_true", help="环境自检后退出")
    ap.add_argument("--url-test", action="store_true", help="验证成片 URL 方案是否真能下载")
    args = ap.parse_args()

    cfg = load_config(args.config)
    setup_logging(cfg)

    if args.check:
        sys.exit(run_check(cfg))

    if args.url_test:
        sys.exit(run_url_test(cfg))

    _install_signal_handlers()
    lock = acquire_lock(abs_path(cfg["runtime"]["state_dir"]),
                        cfg["runtime"].get("instance_name"))
    try:
        worker = Worker(cfg, dry_run=args.dry_run)

        if args.dry_run:
            worker.validate_only(submit=args.submit)
            print("干跑校验通过：工作流可转换、提示词注入成功（未真正出片）。")
            return

        if args.once:
            task = worker.cloud.claim()
            if not task:
                print("当前没有待处理任务。")
                return
            url = worker.process_task(task)
            print(f"完成，成片地址: {url}")
            return

        worker.run_forever()
    finally:
        release_lock(lock)


if __name__ == "__main__":
    main()

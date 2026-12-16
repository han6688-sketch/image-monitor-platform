# -*- coding: utf-8 -*-
"""
dispatcher.py
=============
中台取单分发器：**唯一**去中台 claim 的进程，按类型把单分进两条独立的 NAS 队列。

为什么要有它
------------
中台只有一张 `video-processing/tasks` 表，claim 严格按 ID 从小到大领，
且没有 list / detail / release 接口。图片单和视频单混在一起排队时，
图片单永远排在所有视频单后面 —— 12-08 实测：队首指针在 3016，
pending 正好是 3016~3456 共 441 条，新推的三张图排在第 430/440/441 位，
按当时速度要等 13~24 小时。

所以把「取单」从「干活」里拆出来：

    dispatcher（不占显卡，几秒一单）
        ├─ 视频单 -> _监控\\视频队列\\inbox
        └─ 图片单 -> _监控\\图片队列\\inbox

    三台视频机 -> 从 视频队列 领（config.source.mode = "nas"）
    图片机     -> 从 图片队列 领（原本就是这样）

这样两边物理隔开，谁也不碰谁的单。

用法
----
    python dispatcher.py                 # 常驻：一直领，领空就等
    python dispatcher.py --once          # 领到空队列就退出（适合手动清一次积压）
    python dispatcher.py --limit 50      # 本次最多分 50 单（安全阀）
    python dispatcher.py --dry-run       # 只领不写，打印判定结果（会消耗单子，谨慎）
    python dispatcher.py --stats         # 只看两条队列的存量，不领单
"""

import argparse
import io
import json
import logging
import os
import sys
import time
from logging.handlers import RotatingFileHandler

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

import requests

import task_router

try:
    from comfy_video_worker import CloudClient, load_config, setup_logging  # noqa
except Exception:
    CloudClient = None
    load_config = None
    setup_logging = None

log = logging.getLogger("dispatcher")


def configure_logging(cfg):
    """自己的日志：logs\\dispatcher.log + 控制台，不写进 worker 的日志文件。"""
    rt = cfg.get("runtime") or {}
    log_dir = rt.get("log_dir") or "logs"
    if not os.path.isabs(log_dir):
        log_dir = os.path.join(BASE_DIR, log_dir)
    try:
        os.makedirs(log_dir, exist_ok=True)
    except Exception:
        log_dir = BASE_DIR
    level = getattr(logging, str(rt.get("log_level", "INFO")).upper(), logging.INFO)
    log.setLevel(level)
    log.handlers.clear()
    log.propagate = False
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
    try:
        fh = RotatingFileHandler(os.path.join(log_dir, "dispatcher.log"),
                                 maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8")
        fh.setFormatter(fmt)
        log.addHandler(fh)
    except Exception:
        pass
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    log.addHandler(sh)


# ----------------------------------------------------------------------
# 配置
# ----------------------------------------------------------------------
def default_video_queue():
    return r"\\192.168.202.11\设计素材交付专用\素材Agent\_监控\视频队列"


def queue_paths(cfg):
    """返回 (视频队列目录, 图片队列目录)。"""
    src = (cfg.get("source") or {})
    vq = (src.get("video_queue") or "").strip() or default_video_queue()
    iq = task_router.queue_dir(cfg)
    return vq, iq


def ensure_dirs(*roots):
    for r in roots:
        for sub in ("inbox", "done", "failed"):
            try:
                os.makedirs(os.path.join(r, sub), exist_ok=True)
            except Exception as e:
                log.error("建目录失败 %s\\%s：%s", r, sub, e)


def _atomic_json(path, obj):
    tmp = path + ".tmp"
    with io.open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


# ----------------------------------------------------------------------
# 分拣
# ----------------------------------------------------------------------
def write_video(video_root, task):
    """视频单：原样保留 payload，视频机需要什么字段就有什么。"""
    tid = task.get("id")
    if tid is None:
        return ""
    inbox = os.path.join(video_root, "inbox")
    dst = os.path.join(inbox, "task_%s.json" % tid)
    if os.path.exists(dst):
        return dst
    job = dict(task)
    job["id"] = str(tid)
    job["task_id"] = tid
    job["from_queue"] = True
    job["route"] = "video"
    job["dispatched_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        _atomic_json(dst, job)
    except Exception as e:
        log.error("[分拣] 写视频队列失败 id=%s：%s", tid, e)
        return ""
    return dst


AUDIT = "dispatched.jsonl"


def audit_path(cfg):
    sd = (cfg.get("runtime") or {}).get("state_dir") or "state"
    sd = sd if os.path.isabs(sd) else os.path.join(BASE_DIR, sd)
    try:
        os.makedirs(sd, exist_ok=True)
    except Exception:
        pass
    return os.path.join(sd, AUDIT)


def audit(cfg, rec):
    try:
        with io.open(audit_path(cfg), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception as e:
        log.warning("[分拣] 写审计失败：%s", e)


def dispatch_one(cfg, task, video_root, image_root, dry_run=False):
    """判定并投递一条。返回 'video' / 'image' / 'unknown' / ''。"""
    tid = task.get("id")
    route = task_router.classify(task.get("category"), task.get("prompt") or "")
    if dry_run:
        log.info("[试运行] id=%s 分类=%s -> %s", tid, task.get("category"), route)
        return route

    if route == task_router.VIDEO:
        p = write_video(video_root, task)
        if not p:
            return ""
        log.info("[分拣] id=%s 分类=%s -> 视频队列", tid, task.get("category"))
        audit(cfg, {"id": tid, "route": "video", "category": task.get("category"),
                    "at": time.strftime("%Y-%m-%d %H:%M:%S")})
        return "video"

    # 图片 / 判不出来 —— 都交给图片机，判不出来的进 hold/ 不自动出图
    p = task_router.forward_image_task(cfg, task, reason=route, log=log)
    if not p:
        return ""
    log.info("[分拣] id=%s 分类=%s -> 图片队列%s",
             tid, task.get("category"), "（待人工确认）" if route == "unknown" else "")
    audit(cfg, {"id": tid, "route": route, "category": task.get("category"),
                "at": time.strftime("%Y-%m-%d %H:%M:%S")})
    return route


# ----------------------------------------------------------------------
# 统计
# ----------------------------------------------------------------------
def stats(cfg):
    vq, iq = queue_paths(cfg)
    out = {}
    for name, root in (("视频队列", vq), ("图片队列", iq)):
        row = {}
        for sub in ("inbox", "done", "failed", "hold", "working"):
            d = os.path.join(root, sub)
            try:
                n = len([x for x in os.listdir(d) if not x.endswith(".tmp")]) if os.path.isdir(d) else 0
            except Exception:
                n = -1
            row[sub] = n
        out[name] = row
        log.info("%s  inbox=%s working=%s done=%s failed=%s hold=%s", name,
                 row.get("inbox"), row.get("working"), row.get("done"),
                 row.get("failed"), row.get("hold"))
    return out


# ----------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="中台取单分发器（按类型分进两条 NAS 队列）")
    ap.add_argument("--limit", type=int, default=0, help="本次最多分拣多少单（0=不限，领空即止）")
    ap.add_argument("--once", action="store_true", help="领到空队列就退出，不常驻")
    ap.add_argument("--dry-run", action="store_true", help="只判定不写文件（会消耗单子，谨慎）")
    ap.add_argument("--stats", action="store_true", help="只看两条队列存量，不领单")
    ap.add_argument("--sleep", type=float, default=0.1, help="每单之间的间隔秒数（默认 0.1）")
    ap.add_argument("--idle", type=float, default=20.0, help="队列空时多久再看一次（默认 20 秒）")
    args = ap.parse_args()

    cfg = load_config() if load_config else json.load(open(os.path.join(BASE_DIR, "config.json"),
                                                          encoding="utf-8"))
    if setup_logging:
        setup_logging(cfg)
    configure_logging(cfg)

    vq, iq = queue_paths(cfg)
    log.info("=" * 70)
    log.info("分发器启动  中台=%s", (cfg.get("api") or {}).get("base"))
    log.info("视频队列=%s", vq)
    log.info("图片队列=%s", iq)
    log.info("=" * 70)

    if args.stats:
        stats(cfg)
        return 0

    ensure_dirs(vq, iq)
    cloud = CloudClient(cfg["api"])
    poll = float((cfg.get("api") or {}).get("poll_interval") or 5)

    n_video = n_image = n_unknown = n_empty = 0
    t0 = time.time()
    while True:
        try:
            task = cloud.claim()
        except requests.HTTPError as e:
            log.error("claim HTTP 错误 %s：%s", getattr(e.response, "status_code", None), e)
            time.sleep(max(poll, 5))
            continue
        except Exception as e:
            log.error("claim 异常：%s", e)
            time.sleep(max(poll, 5))
            continue

        if not task:
            n_empty += 1
            if args.once:
                log.info("[完成] 队列已空")
                break
            if args.limit and (n_video + n_image + n_unknown) >= args.limit:
                break
            time.sleep(args.idle)
            continue

        route = dispatch_one(cfg, task, vq, iq, dry_run=args.dry_run)
        if route == "video":
            n_video += 1
        elif route == "image":
            n_image += 1
        elif route == "unknown":
            n_unknown += 1
        else:
            log.error("[分拣] id=%s 投递失败，已跳过（该单留在中台处理中，需人工重排）",
                      task.get("id"))

        total = n_video + n_image + n_unknown
        if total % 25 == 0 and total:
            log.info("[进度] 已分拣 %d 单（视频 %d / 图片 %d / 待确认 %d），用时 %.0f 秒",
                     total, n_video, n_image, n_unknown, time.time() - t0)

        if args.limit and total >= args.limit:
            log.info("[到达上限] 本次已分拣 %d 单，停手", total)
            break
        if args.sleep:
            time.sleep(args.sleep)

    log.info("[汇总] 视频 %d / 图片 %d / 待确认 %d / 队列空 %d 次，用时 %.0f 秒",
             n_video, n_image, n_unknown, n_empty, time.time() - t0)
    stats(cfg)
    return 0


if __name__ == "__main__":
    sys.exit(main())

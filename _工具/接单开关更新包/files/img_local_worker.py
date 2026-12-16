# -*- coding: utf-8 -*-
"""
img_local_worker.py
===================
图片机主程序（B 方案：云端出提示词，本地 ComfyUI 出图）。

和视频线的关系：**完全不碰「视频生成中台」的 claim**。
12-08 那场事故（图片机按顺序领走 49 单视频任务、跑成 jpg）根因是
中台那张任务表图文混在一起、且 claim 不认 type；所以图片线改成
从 prompt_source 取单，一个字节都不发给中台。

链路：

    prompt_source（NAS 投单 / 直读灵境批次）
        -> image_pipeline（选工作流、注入 prompt/negative/seed、SaveImageFree）
        -> NAS 生图库/<分类>/task_<id>_<n>.jpg
        -> 完成记录/<实例>.jsonl（看板直接就能读到）
        -> prompt_source.ack（回执：NAS 写 .result.json / 灵境记已处理）

用法：
    python img_local_worker.py --check          只体检：配置、ComfyUI、来源、能取到几单
    python img_local_worker.py --once           跑一轮就退（调试用）
    python img_local_worker.py --dry-run        只取单不出图
    python img_local_worker.py                  常驻
"""

import argparse
import copy
import json
import logging
import os
import sys
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

log = logging.getLogger("worker")


def deep_merge(base, extra):
    out = copy.deepcopy(base)
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_cfg():
    with open(os.path.join(BASE_DIR, "config.json"), "r", encoding="utf-8-sig") as f:
        cfg = json.load(f)
    # img_config.json     全图片机通用的覆盖（工作流、生图库、取单来源）
    # img_config.local.json 只有本机才有的差异（比如本机要不要写心跳），
    #                     最后合并，优先级最高；不放这个文件也能跑。
    overlay = os.path.join(BASE_DIR, "img_config.json")
    if os.path.exists(overlay):
        with open(overlay, "r", encoding="utf-8-sig") as f:
            cfg = deep_merge(cfg, json.load(f))
    else:
        log.warning("没有 img_config.json，图片线的工作流/生图库都没配，可能跑不起来")
    local = os.path.join(BASE_DIR, "img_config.local.json")
    if os.path.exists(local):
        with open(local, "r", encoding="utf-8-sig") as f:
            cfg = deep_merge(cfg, json.load(f))
    cfg.setdefault("runtime", {})["kind"] = "image"
    return cfg


def setup_log(cfg):
    log_dir = os.path.join(BASE_DIR, (cfg.get("runtime") or {}).get("log_dir") or "logs")
    os.makedirs(log_dir, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-5s %(message)s", "%m-%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for h in list(root.handlers):
        root.removeHandler(h)
    fh = logging.FileHandler(os.path.join(log_dir, "img_local_worker.log"), encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    root.addHandler(sh)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="跑一轮就退出")
    ap.add_argument("--check", action="store_true", help="只体检")
    ap.add_argument("--dry-run", action="store_true", help="只取单不出图")
    ap.add_argument("--limit", type=int, default=4, help="一轮最多取几单")
    ap.add_argument("--interval", type=int, default=20, help="空转时的轮询间隔（秒）")
    ap.add_argument("--source", default="", choices=["", "nas", "lingjing"],
                    help="临时覆盖取单来源（默认读 img_config.json 里的 source.mode）")
    ap.add_argument("--recover", type=int, default=0, metavar="分钟",
                    help="把卡住超过 N 分钟的 .working 单子放回队列")
    args = ap.parse_args()

    cfg = load_cfg()
    setup_log(cfg)

    import prompt_source
    import task_router
    src_cfg = ((cfg.get("image") or {}).get("source") or {})
    if args.source:
        src_cfg = dict(src_cfg, mode=args.source)
    source = prompt_source.build(src_cfg)
    log.info("[启动] 取单来源=%s  生图库=%s",
             type(source).__name__, cfg["nas"]["root"])

    # ---------- 体检 ----------
    if args.recover:
        n = source.recover(minutes=args.recover)
        log.info("[解锁] 把 %d 张卡住超过 %d 分钟的单子放回队列", n, args.recover)
        return 0

    if args.check:
        import urllib.request
        ok = True
        try:
            with urllib.request.urlopen(cfg["comfy"]["url"] + "/system_stats", timeout=6) as r:
                d = json.loads(r.read())
            dev = (d.get("devices") or [{}])[0]
            log.info("[体检] ComfyUI OK %s  显存 %.1fG 可用 %.1fG",
                     d.get("system", {}).get("comfyui_version"),
                     dev.get("vram_total", 0) / 1024 ** 3, dev.get("vram_free", 0) / 1024 ** 3)
        except Exception as e:
            ok = False
            log.error("[体检] ComfyUI 连不上 %s：%s", cfg["comfy"]["url"], e)
        wf = ((cfg.get("image") or {}).get("workflows") or {})
        for name, spec in wf.items():
            p = spec.get("file") or ""
            p = p if os.path.isabs(p) else os.path.join(BASE_DIR, p)
            log.info("[体检] 工作流 %s -> %s %s", name, p, "存在" if os.path.exists(p) else "❌缺失")
            ok = ok and os.path.exists(p)
        if isinstance(source, prompt_source.LingjingSource):
            log.info("[体检] 灵境 cookie=%s（%s 字节）",
                     source.cookie_file, len(source.cookie()))
        tasks = source.preview(limit=args.limit)
        log.info("[体检] 当前可取 %d 单", len(tasks))
        for t in tasks[:5]:
            log.info("        - id=%s 工作流=%s 分类=%s prompt=%s",
                     t["id"], t.get("workflow"), t.get("category"),
                     (t.get("prompt") or "")[:50].replace("\n", " "))
        return 0 if ok else 2

    # ---------- 起 worker ----------
    from comfy_video_worker import Worker, is_paused, PAUSE_FILE

    worker = Worker(cfg)
    pipe = worker.image
    if pipe is None:
        log.error("image_pipeline 没加载起来，检查 runtime.kind")
        return 2

    # 回执策略（很关键）：
    #   视频机转交来的单（from_queue=True）—— 必须回写中台，
    #       否则那单会永远停在「处理中」，等于被吃掉一张；
    #   NAS 投单 / 灵境批次 —— 没有中台排队号，只记本地账。
    sent = {}
    origin_complete = worker.complete_with_retry
    CUR = {"from_queue": False}

    def _complete(task_id, url, attempts=5, rel=None, fallback_url=None, extra=""):
        try:
            tid = int(str(task_id))
        except Exception:
            tid = task_id
        if CUR["from_queue"]:
            ok = origin_complete(tid, url, attempts=attempts, rel=rel,
                                 fallback_url=fallback_url, extra=extra)
            log.info("[回执] 任务 %s 已回写中台完成", tid)
            return ok
        sent[str(task_id)] = {"url": url, "rel": rel, "extra": extra}
        log.info("[回执] 任务 %s 产物 %s（非队列单，只记本地）", task_id, rel or url)
        return True

    worker.complete_with_retry = _complete

    log.info("[启动] 工作流=%s  单轮上限=%d  间隔=%ds",
             ", ".join(pipe.workflows.keys()) or "(空)", args.limit, args.interval)

    rounds = 0
    idle = 0

    def comfy_alive():
        """ComfyUI 连不上就别取单 —— 取下来画不了只能报废，单子留在队列里最安全。"""
        import urllib.request
        try:
            with urllib.request.urlopen(cfg["comfy"]["url"] + "/system_stats", timeout=6) as r:
                r.read(1)
            return True
        except Exception:
            return False

    def is_infra_error(e):
        """连接/超时这类是环境问题，不该把云端任务判死。"""
        s = "%s %s" % (type(e).__name__, e)
        return any(k in s for k in ("Connection", "Timeout", "timed out",
                                    "Max retries", "NewConnectionError", "RemoteDisconnected"))

    _down = False
    _sw_off = False      # 看板「接单开关」当前是否关着
    monitor_dir = worker.monitor.root or ""
    while True:
        rounds += 1
        # 看板开关：关着就不领新单（进程不退出，恢复后下一轮继续）
        if is_paused(monitor_dir, worker.instance):
            worker.monitor.paused()
            if not _sw_off:
                log.warning("[暂停] 看板把本机接单关了，不再领新单；"
                            "点看板开关或去掉「%s」里的本机名即恢复", PAUSE_FILE)
            _sw_off = True
            time.sleep(min(5, args.interval))
            continue
        if _sw_off:
            log.info("[暂停] 看板已恢复本机接单，继续领单")
            _sw_off = False
        worker.monitor.idle()      # 心跳状态别再一直停在 starting
        if not comfy_alive():
            if not _down:
                log.warning("[ComfyUI] 连不上 %s，暂停取单（队列里的单会原地等着）", cfg["comfy"]["url"])
                _down = True
            time.sleep(args.interval)
            continue
        if _down:
            log.info("[ComfyUI] 已恢复，继续取单")
            _down = False
        try:
            tasks = source.poll(limit=args.limit)
        except Exception as e:
            log.error("[取单] 异常：%s", e)
            tasks = []

        if not tasks:
            idle += 1
            if args.once:
                log.info("[空转] 本轮没有可画的单子")
                break
            if idle % 15 == 1:
                log.info("[空转] 暂时没有新提示词，%ds 后再看", args.interval)
            time.sleep(args.interval)
            continue
        idle = 0

        for task in tasks:
            task_id = task.get("id")
            log.info(">>> 取到 id=%s 分类=%s 工作流=%s 提示词=%s",
                     task_id, task.get("category"), task.get("workflow"),
                     (task.get("prompt") or "")[:70].replace("\n", " "))

            # 二次分诊：只有「明确是图片」才画。
            # 视频机转过来但判不出类型的（unknown），停进 hold/ 等人看一眼，
            # 绝不硬画 —— 反过来把视频单画成 jpg 就是 12-08 那场事故。
            CUR["from_queue"] = bool(task.get("from_queue"))
            if task.get("from_queue") and not task_router.is_image_like(
                    task.get("category"), task.get("prompt")):
                moved = source.hold(task, "分类无法判定为图片：%r" % (task.get("category"),))
                log.warning("[挂起] 任务 %s 分类=%r 判不出是图片，%s",
                            task_id, task.get("category"),
                            "已移入 hold/ 待确认" if moved else "移入失败，请人工检查")
                continue

            if args.dry_run:
                log.info("[演练] 不出图，仅展示。来源=%s", task.get("_source"))
                source.ack(task, False, "dry-run")
                continue

            worker.monitor.working(task)
            t0 = time.time()
            try:
                url = pipe.process(task)
                secs = time.time() - t0
                worker.monitor.done(task, secs, url or "")
                source.ack(task, True, "ok", result={"url": url or "", "seconds": round(secs, 1)})
                log.info("<<< 完成 id=%s 耗时 %.1fs", task_id, secs)
            except Exception as e:
                secs = time.time() - t0
                log.exception("[失败] id=%s：%s", task_id, e)
                worker.monitor.failed(task, secs, e)
                source.ack(task, False, str(e)[:300])
                # 队列单必须给个结果，否则它会一直挂在「处理中」。
                # 但如果是 ComfyUI 掉线/超时这类环境问题，不能判死 ——
                # 挪进 hold/ 留着重跑，别把云端的活报废掉。
                if CUR["from_queue"] and task.get("task_id") is not None:
                    if is_infra_error(e):
                        source.hold(task, "环境问题（ComfyUI 掉线/超时）：%s" % str(e)[:120])
                        log.warning("[挂起] 任务 %s 是环境问题，已移入 hold/ 留待重跑（未上报失败）",
                                    task.get("task_id"))
                    else:
                        try:
                            worker.cloud.fail(task.get("task_id"), "图片机出图失败：%s" % str(e)[:200])
                            log.info("[回执] 任务 %s 已上报失败", task.get("task_id"))
                        except Exception as fe:
                            log.warning("[回执] 上报失败接口不可用：%s", fe)

        if args.once:
            break

    return 0


if __name__ == "__main__":
    sys.exit(main())

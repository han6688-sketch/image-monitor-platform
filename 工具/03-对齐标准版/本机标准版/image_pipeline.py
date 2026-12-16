# -*- coding: utf-8 -*-
"""
image_pipeline.py
=================
图片任务流水线（MOSS 文生图 + 二采）。

只在 config.json 里 `runtime.kind = "image"` 时才会被 comfy_video_worker.py 加载，
视频线的代码路径一行都不碰。

流程：
    领任务(type=image) -> 选工作流(横版/竖版) -> 注入提示词/负面/seed
    -> SaveImageFree 落到「本任务专属目录」-> 扫该目录得确切产物
    -> 按 分类/task_<id>_<序号>.jpg 搬到 NAS -> 回调

为什么用「每任务一个目录」：
    SaveImageFree 不把产物写回 history（return 空），拿不到文件名，
    只能靠扫盘。若扫公共 output 目录，多任务/多 worker 会扫到别人的图；
    把 output_path 指到空目录后，扫到的必然是这一单的产物。
"""

import glob
import json
import logging
import os
import random
import shutil
import time

import workflow_convert as wc

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
log = logging.getLogger("worker")



class WrongTaskType(RuntimeError):
    """领到的不是图片任务。worker 见到这个异常要停手，且不要把它报成失败。"""

IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp")


def _abs(p):
    return p if os.path.isabs(p) else os.path.join(BASE_DIR, p)


def _safe_name(s):
    """与主 worker 完全一致的分类名清洗规则（不引入第二套实现）。"""
    from comfy_video_worker import safe_name
    return safe_name(s)


class ImagePipeline:
    def __init__(self, worker):
        self.w = worker
        self.cfg = worker.cfg
        self.icfg = self.cfg.get("image") or {}
        self.workflows = self.icfg.get("workflows") or {}
        self.default_wf = self.icfg.get("default_workflow") or "横版"
        self.inbox = _abs(self.icfg.get("inbox_dir") or os.path.join("tmp", "incoming"))
        self.timeout = float(self.icfg.get("timeout") or self.cfg["comfy"].get("timeout") or 900)
        self.max_count = max(1, int(self.icfg.get("max_count") or 4))
        os.makedirs(self.inbox, exist_ok=True)
        self._cache = {}

    # ---------------- 选择工作流 ----------------
    def resolve(self, task):
        """返回 (工作流名, 该工作流的注入点配置)。

        优先级：任务里明确指定 -> 分类名关键字 -> 默认工作流。
        """
        keys = list(self.workflows.keys())
        if not keys:
            raise RuntimeError("config.image.workflows 为空，没有可用的图片工作流")

        want = str(task.get("workflow") or "").strip()
        if want:
            for k in keys:
                if want == k or want in k or k in want:
                    return k, self.workflows[k]
            log.warning("[图片] 任务指定的工作流 %r 不在配置里（可选：%s），按分类自动匹配",
                        want, ", ".join(keys))

        cat = str(task.get("category") or "")
        for kw, name in (self.icfg.get("category_keywords") or {}).items():
            if kw and kw in cat:
                for k in keys:
                    if k == name:
                        return k, self.workflows[k]

        for k in keys:
            if k == self.default_wf:
                return k, self.workflows[k]
        return keys[0], self.workflows[keys[0]]

    # ---------------- 内部工具 ----------------
    def task_dir(self, task_id):
        return os.path.join(self.inbox, _safe_name(str(task_id)))

    def _reset_dir(self, d):
        if os.path.isdir(d):
            shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d, exist_ok=True)

    def _load_api(self, path):
        """带 mtime 缓存地读工作流，返回的数据由调用方深拷贝后再改。"""
        st = os.stat(path)
        key = (st.st_mtime, st.st_size)
        hit = self._cache.get(path)
        if hit and hit[0] == key:
            return hit[1]
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        self._cache[path] = (key, data)
        return data

    @staticmethod
    def _count_of(task, limit):
        for k in ("count", "num", "batch", "imgs"):
            if task.get(k) not in (None, ""):
                try:
                    return max(1, min(limit, int(float(task[k]))))
                except (TypeError, ValueError):
                    break
        return 1

    # ---------------- 组装 API 工作流 ----------------
    def build_api(self, task):
        wf_name, spec = self.resolve(task)
        path = _abs(spec.get("file") or "")
        if not os.path.exists(path):
            raise FileNotFoundError(f"[图片] 工作流文件不存在: {path}")

        api = json.loads(json.dumps(self._load_api(path)))     # 深拷贝，缓存不被污染

        task_id = str(task.get("id"))
        prompt = (task.get("prompt") or task.get("content") or "").strip()
        if not prompt:
            raise ValueError("任务缺少 prompt 字段")

        pnode = str(spec.get("prompt_node") or "")
        pfield = spec.get("prompt_field") or "text"
        if not pnode or pnode not in api:
            raise RuntimeError(f"[图片] 工作流 {wf_name} 的 prompt_node={pnode!r} 不在图里")
        api[pnode]["inputs"][pfield] = prompt

        neg = (task.get("negative") or "").strip()
        nnode = str(spec.get("negative_node") or "")
        if neg and nnode and nnode in api:
            api[nnode]["inputs"][pfield] = neg
        elif neg:
            log.warning("[图片] 任务给了负面词，但工作流 %s 没配 negative_node，已忽略", wf_name)

        # seed：不传就每单随机（rgthree 的 Seed 节点接受整数，-1 表示它自己随机）
        seed = task.get("seed")
        try:
            seed = int(seed) if seed not in (None, "") else None
        except (TypeError, ValueError):
            seed = None
        if seed is None:
            seed = random.randint(0, 2 ** 48 - 1)
        sfield = spec.get("seed_field") or "seed"
        for sid in (spec.get("seed_nodes") or []):
            sid = str(sid)
            if sid in api and sfield in api[sid].get("inputs", {}):
                api[sid]["inputs"][sfield] = seed
            else:
                log.warning("[图片] seed 节点 %s 不存在或没有 %s 字段，跳过", sid, sfield)

        count = self._count_of(task, self.max_count)
        bnode = str(spec.get("batch_node") or "")
        if count > 1 and bnode and bnode in api and "batch_size" in api[bnode].get("inputs", {}):
            api[bnode]["inputs"]["batch_size"] = count
            log.info("[图片] 本单要 %d 张（节点 %s.batch_size）", count, bnode)
        elif count > 1:
            log.warning("[图片] 任务要 %d 张，但工作流没配 batch_node，只能出 1 张", count)

        # 产物落到本任务专属目录，prefix 带任务号，日期戳关掉
        tdir = self.task_dir(task_id)
        snode = str(spec.get("save_node") or "")
        node = api.get(snode)
        if not node:
            node = next((n for n in api.values() if n.get("class_type") == "SaveImageFree"), None)
            snode = next((k for k, n in api.items() if n is node), snode)
        if not node:
            raise RuntimeError(f"[图片] 工作流 {wf_name} 里找不到保存节点（SaveImageFree）")
        ins = node.setdefault("inputs", {})
        ins["output_path"] = tdir
        ins["filename_prefix"] = f"task_{task_id}"
        if "include_date" in ins:
            ins["include_date"] = False
        fmt = str(task.get("format") or "").strip().lower()
        if fmt in ("jpg", "jpeg", "png", "webp") and "format" in ins:
            ins["format"] = "jpeg" if fmt == "jpeg" else fmt

        api = wc.prune_api(api, root_types=("SaveImageFree",), log=log.info)
        log.info("[图片] 工作流=%s 节点=%d seed=%s 输出目录=%s", wf_name, len(api), seed, tdir)
        return api

    # ---------------- 取片 ----------------
    def _collect(self, tdir):
        files = []
        for ext in IMAGE_EXT:
            files += glob.glob(os.path.join(tdir, "*" + ext))
            files += glob.glob(os.path.join(tdir, "*" + ext.upper()))
        files = [f for f in set(files) if not f.endswith(".part")]
        files.sort(key=lambda p: (os.path.getmtime(p), os.path.basename(p)))
        return files

    # ---------------- 单任务 ----------------
    def process(self, task):
        task_id = str(task.get("id"))
        category = task.get("category") or self.cfg["nas"]["default_category"]
        # 硬门槛：必须能证明这单是图片任务，证明不了就拒跑。
        # 注意「字段缺失」不等于「没说类型」，等于「无法证明」，同样拒跑。
        # 12-08 事故就是放行了缺字段的任务，39+ 个视频任务被跑成 jpg。
        ttype = str(task.get("type") or task.get("taskType") or "").strip().lower()
        if not ttype:
            raise WrongTaskType(
                f"任务 id={task_id} 里没有 type 字段，无法证明它是图片任务；"
                f"说明后端 claim 还没真正按 ?type=image 过滤（本机已停止接单）")
        allowed = tuple(self.cfg.get("runtime", {}).get("accepted_types")
                        or ("image", "img", "图片", "image_task"))
        if ttype not in allowed:
            raise WrongTaskType(f"领到的是 {ttype!r} 类型任务（id={task_id}），不是图片任务；"
                                f"说明后端 claim 还没真正按 ?type=image 过滤")
        wf_name, _ = self.resolve(task)
        prompt = (task.get("prompt") or task.get("content") or "").strip()
        if not prompt:
            raise ValueError("任务缺少 prompt 字段")

        log.info(">>> [图片] 领取任务 id=%s 工作流=%s 分类=%s 提示词=%s",
                 task_id, wf_name, category, prompt[:60].replace("\n", " "))

        tdir = self.task_dir(task_id)
        self._reset_dir(tdir)
        api = self.build_api(task)
        pid = self.w.comfy.submit(api)
        log.info("[图片] 已入队 prompt_id=%s", pid)

        t0 = time.time()
        media, _ = self.w.comfy.wait_for(pid, timeout=self.timeout,
                                         poll=self.cfg["comfy"]["poll_interval"])
        log.info("[图片] 出图完成，耗时 %.1fs", time.time() - t0)

        files = self._collect(tdir)
        if not files and media and media.get("filename"):
            # 兜底：节点没认 output_path，但 history 给了文件名 -> 走 /view 下载
            ext = os.path.splitext(media["filename"])[1] or ".jpg"
            local = os.path.join(self.w.work_dir, f"task_{task_id}_dl{ext}")
            self.w.comfy.download(media, local)
            files = [local]
            log.warning("[图片] 指定目录无产物，已用 history 文件名兜底下载: %s", media["filename"])
        if not files:
            raise RuntimeError(f"任务完成但 {tdir} 里没有图片，"
                               f"检查 SaveImageFree 的 output_path 是否被节点忽略")

        saved = []
        for i, src in enumerate(files, 1):
            ext = os.path.splitext(src)[1].lower() or ".jpg"
            name = f"task_{task_id}_{i}{ext}"
            self.w.nas.save(src, category, name)
            saved.append(name)

        cat = _safe_name(category or self.cfg["nas"]["default_category"])
        rel = f"{cat}/{saved[0]}"
        path_val = self.w._nas_unc(rel)
        mode = (self.cfg["nas"].get("callback_mode") or "path").lower()
        if mode == "url":
            primary, fallback = self.w.publish_url(category, saved[0], task_id), path_val
        else:
            primary, fallback = path_val, None

        shown = ", ".join(saved[:8]) + ("..." if len(saved) > 8 else "")
        extra = f"共 {len(saved)} 张，全部：{shown}"

        if not self.cfg["runtime"].get("keep_local_copy"):
            shutil.rmtree(tdir, ignore_errors=True)

        self.w.complete_with_retry(task_id, primary, rel=rel, fallback_url=fallback, extra=extra)
        log.info("[图片] 任务 %s 完成：%s", task_id, rel)
        return primary

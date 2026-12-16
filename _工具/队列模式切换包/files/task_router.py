# -*- coding: utf-8 -*-
"""
task_router.py
==============
任务分诊：从中台共享队列领到的任务，到底是「视频」还是「图片」。

背景（12-08 事故）
------------------
中台只有一张任务表 `video-processing/tasks`，图片单和视频单混在一起；
后端 `claim` 完全不认 `?type=`（图片机配了 claim_type=image，照样领走
49 单视频任务并跑成 jpg）。所以类型判断只能放在客户端做。

为什么不用 type 字段
--------------------
早上那 49 单事故的直接原因就是「任务里没有 type，代码把缺字段放行了」。
payload 里唯一稳定存在的是 `category`（每台机器的日志都在打印它），
所以这里以 category 为唯一判据，并且**默认拒绝**：判不出来的一律不跑视频。

判据来自 1950 条真实历史记录（_监控/完成记录 全量统计）

    视频（9 种，占 100%）    风景类-旅游风光 / 创意类-微观世界 / 萌宠类-拟人化
                            解压类-沉浸式 / 萌宠类-真实宠物 / 萌宠类-超广角
                            萌宠类-双主体 / 风景类-唯美 / 创意类-裸眼3D
    视频（老命名）           01_自然风光与旅游宣传 … 09_唯美梦幻天象与柔和夜空
    图片                    行业/类型/版式，如「百万医疗险/插画/竖版」
                            —— 视频分类里从来不会出现斜杠

三级判定
--------
    video    明确命中视频指纹          -> 视频机正常跑
    image    明确命中图片指纹（含 /）  -> 转交图片机
    unknown  都判不出来                -> 转交图片机，但图片机只收进 hold/，
                                          不自动出图，等人确认（防呆：万一
                                          中台新增了视频分类，也不会被做成图）
"""

import json
import os
import re
import time

# 视频分类前缀（定长、稳定，来自全量历史统计）
VIDEO_PREFIXES = ("风景类-", "萌宠类-", "创意类-", "解压类-")
# 老命名：01_xxx ~ 09_xxx，也是视频
LEGACY_VIDEO_RE = re.compile(r"^\d{2}_")
# 图片分类里的版式词
IMAGE_WORDS = ("插画", "海报", "竖版", "横版", "方版", "主图", "详情页", "banner")

VIDEO = "video"
IMAGE = "image"
UNKNOWN = "unknown"


def classify(category, prompt=""):
    """返回 'video' / 'image' / 'unknown'。只有明确是视频才返回 video。"""
    c = (category or "").strip()
    if not c:
        return UNKNOWN
    # 图片三段式：行业/类型/版式 —— 视频分类从不含斜杠
    if "/" in c or "\\" in c:
        return IMAGE
    for p in VIDEO_PREFIXES:
        if c.startswith(p):
            return VIDEO
    if LEGACY_VIDEO_RE.match(c):
        return VIDEO
    if any(w in c for w in IMAGE_WORDS):
        return IMAGE
    return UNKNOWN


def is_image_like(category, prompt=""):
    """图片机侧的二次判定：只有明确是图片才自动出图。"""
    return classify(category, prompt) == IMAGE


# ---------------------------------------------------------------------
def queue_dir(cfg):
    """图片队列共享目录（inbox/done/failed/hold 都在这下面）。"""
    rt = (cfg or {}).get("runtime") or {}
    d = (rt.get("image_queue_dir") or "").strip()
    if d:
        return d
    img = ((cfg or {}).get("image") or {}).get("source") or {}
    d = (img.get("nas_dir") or "").strip()
    if d:
        return d
    return r"\\192.168.202.11\设计素材交付专用\素材Agent\_监控\图片队列"


def _atomic_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def forward_image_task(cfg, task, reason="", log=None):
    """把「不是视频」的任务转交给图片机。

    关键点：**不调用 complete，也不调用 fail**。
    任务留在中台「处理中」，由图片机出完图后用同一个 task_id 调 complete，
    这样后台记录才是准确的（产物 = 那张图），视频机也能立刻去领下一条。

    返回写出的 json 路径；失败返回空串。
    """
    tid = task.get("id")
    if tid is None:
        return ""
    root = queue_dir(cfg)
    inbox = os.path.join(root, "inbox")
    try:
        os.makedirs(inbox, exist_ok=True)
    except Exception as e:
        if log:
            log.error("[分诊] 建图片队列目录失败 %s：%s", inbox, e)
        return ""

    dst = os.path.join(inbox, "task_%s.json" % tid)
    if os.path.exists(dst):
        return dst  # 已经转过了，别覆盖

    route = classify(task.get("category"), task.get("prompt"))
    job = {
        "id": str(tid),          # 保持排队号 -> 出完图用这个号回调 complete
        "task_id": tid,
        "from_queue": True,
        "prompt": task.get("prompt") or task.get("content") or "",
        "negative": task.get("negativePrompt") or task.get("negative") or "",
        "category": task.get("category") or "",
        "size": task.get("size") or task.get("imageSize") or "",
        "count": 1,
        "route": route,
        "forwarded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "forwarded_by": ((cfg.get("runtime") or {}).get("instance_name") or ""),
        "reason": reason or route,
    }
    try:
        _atomic_json(dst, job)
    except Exception as e:
        if log:
            log.error("[分诊] 写图片队列失败 %s：%s", dst, e)
        return ""
    return dst

# -*- coding: utf-8 -*-
"""
prompt_source.py
================
给本地出图 worker 提供「这一单要画什么」。

和视频线的根本区别：视频线从「视频生成中台」的 claim 取单，
图片线不再碰中台，改成直接向云端要提示词 —— 这是 12-08 那场
"图片机抢到 49 单视频任务"事故之后定下的方向：
**中台那张任务表图文混在一起，且 claim 不认 type，图片机永远不该去碰它。**

两种来源：

  nas       云端/人工把 <名字>.json 丢进共享目录，本机 watch 取单。
            最稳，不依赖任何登录态，也不受中台接口改动影响。

  lingjing  直接读灵境（junbo-cy）的出图批次，取「还没出图」的任务的 prompt。
            prompt 在批次创建时就已渲染好、存在 task 表里，
            所以拿到的是最终提示词，不是模板。

产出统一的 task 字典（与 image_pipeline.ImagePipeline.process 对齐）：

    {
      "id":       "唯一任务号"（灵境队列号 / NAS 文件名），
      "type":     "image"，                    # 过 pipeline 的类型守卫
      "prompt":   "正向提示词",
      "negative": "负向提示词",
      "category": "分类名（落 NAS 的子目录）",
      "count":    1,                           # 一单几张
      "workflow": "竖版" / "横版",              # 选哪个工作流
      "seed":     None,
    }
"""

import glob
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("worker")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# 批次里没出完的状态；灵境不同版本用词不一致，这里按"不像已完成"来判断更稳
DONE_STATES = {"completed", "complete", "success", "succeeded", "done", "cancelled", "canceled"}
BAD_STATES = {"failed", "fail", "error"}


def _now():
    return time.strftime("%H:%M:%S")


def guess_workflow(size, name=""):
    """按尺寸/名字推横竖版。推理不出来就交给 config 的 default_workflow。"""
    s = f"{size or ''} {name or ''}".lower()
    if "1080x1920" in s or "1920x1080" in s.split() or "9:16" in s or "竖" in s:
        return "竖版"
    if "1280x720" in s or "16:9" in s or "横" in s:
        return "横版"
    try:
        w, h = re.findall(r"\d+", size or "")[:2]
        return "竖版" if int(h) > int(w) else "横版"
    except Exception:
        return ""


# =====================================================================
# 来源一：NAS 共享目录投单
# =====================================================================
class NasSource:
    """
    目录约定（都在同一个共享目录下）：

        <dir>/inbox/*.json      待处理。本机取单时先 rename 成 *.working（原子抢占，
                                多台图片机同时盯也不会重复取）
        <dir>/done/             处理完的原始单 + 同名 .result.json（成功/失败/产物路径）
        <dir>/failed/           处理不了的原始单

    单文件格式（最少只要 prompt）：

        {
          "id": "3426",                      # 可选，不写就用文件名
          "prompt": "画面描述……",
          "negative": "worst quality, ...",  # 可选
          "category": "保险/插画/竖版",       # 可选，落 NAS 的子目录
          "count": 1,                        # 可选
          "workflow": "竖版",                # 可选，不写按尺寸/分类推
          "size": "1080x1920",               # 可选
          "seed": null
        }
    """

    def __init__(self, root):
        self.root = root
        self.inbox = os.path.join(root, "inbox")
        self.done = os.path.join(root, "done")
        self.failed = os.path.join(root, "failed")
        for d in (self.inbox, self.done, self.failed):
            os.makedirs(d, exist_ok=True)

    def _take(self, path):
        """原子抢占：rename 失败说明别的机器已经拿走了，直接跳过。"""
        target = path[: -len(".json")] + ".working"
        try:
            os.rename(path, target)
            return target
        except OSError:
            return None

    def preview(self, limit=8):
        """只看不抢：给 --check 用，绝不 rename，也就不会把单子锁死。"""
        out = []
        for path in sorted(glob.glob(os.path.join(self.inbox, "*.json")))[:limit]:
            try:
                with open(path, "r", encoding="utf-8-sig") as f:
                    raw = json.load(f)
            except Exception:
                continue
            name = os.path.splitext(os.path.basename(path))[0]
            out.append({
                "id": str(raw.get("id") or name),
                "type": "image",
                "prompt": (raw.get("prompt") or raw.get("content") or "").strip(),
                "negative": (raw.get("negative") or raw.get("negativePrompt") or "").strip(),
                "category": (raw.get("category") or "").strip(),
                "count": raw.get("count") or 1,
                "workflow": raw.get("workflow") or guess_workflow(raw.get("size"), raw.get("category")),
                "seed": raw.get("seed"),
                "_source": "nas",
                "_origin": path,
            })
        return out

    def recover(self, minutes=10):
        """把卡住的 *.working 放回 inbox（进程被杀/崩溃会留下）。返回释放条数。"""
        n = 0
        cutoff = time.time() - minutes * 60
        for path in glob.glob(os.path.join(self.inbox, "*.working")):
            try:
                if os.path.getmtime(path) > cutoff:
                    continue
                os.rename(path, path[: -len(".working")] + ".json")
                n += 1
            except OSError:
                pass
        return n

    def poll(self, limit=8):
        out = []
        for path in sorted(glob.glob(os.path.join(self.inbox, "*.json"))):
            if len(out) >= limit:
                break
            locked = self._take(path)
            if not locked:
                continue
            try:
                with open(locked, "r", encoding="utf-8-sig") as f:
                    raw = json.load(f)
            except Exception as e:
                log.error("[取单] %s 解析失败：%s，移到 failed/", os.path.basename(path), e)
                try:
                    os.replace(locked, os.path.join(self.failed, os.path.basename(locked)))
                except OSError:
                    pass
                continue

            name = os.path.splitext(os.path.basename(path))[0]
            task = {
                "id": str(raw.get("id") or name),
                # 视频机分诊转过来的单会带这两个字段：task_id = 中台排队号，
                # 出完图要用它回调 complete，否则那单会永远停在「处理中」。
                "task_id": raw.get("task_id"),
                "from_queue": bool(raw.get("from_queue")),
                "route": (raw.get("route") or ""),
                "type": "image",
                "prompt": (raw.get("prompt") or raw.get("content") or "").strip(),
                "negative": (raw.get("negative") or raw.get("negativePrompt") or "").strip(),
                "category": (raw.get("category") or "").strip(),
                "count": raw.get("count") or 1,
                "workflow": (raw.get("workflow") or guess_workflow(raw.get("size"), raw.get("category"))),
                "seed": raw.get("seed"),
                "_source": "nas",
                "_origin": path,
                "_locked": locked,
            }
            if not task["prompt"]:
                log.error("[取单] %s 没有 prompt 字段，移到 failed/", name)
                try:
                    os.replace(locked, os.path.join(self.failed, os.path.basename(locked)))
                except OSError:
                    pass
                continue
            out.append(task)
        return out

    def hold(self, task, why=""):
        """判不出类型的单子不画，挪到 hold/ 等人确认。

        防呆：万一中台将来新增了视频分类，它会被视频机转过来，
        这里再不认它，就停住 —— 绝不会出现「视频单被画成 jpg」。
        """
        locked = task.get("_locked")
        if not locked:
            return False
        d = os.path.join(self.root, "hold")
        try:
            os.makedirs(d, exist_ok=True)
            base = os.path.splitext(os.path.basename(locked))[0]
            with open(os.path.join(d, base + ".reason.txt"), "w", encoding="utf-8") as f:
                f.write("未识别类型，暂缓出图\n时间：%s\n原因：%s\n分类：%s\n"
                        % (time.strftime("%Y-%m-%d %H:%M:%S"), why, task.get("category")))
            os.replace(locked, os.path.join(d, base + ".json"))
            return True
        except OSError as e:
            log.warning("[取单] 移到 hold/ 失败：%s", e)
            return False

    def ack(self, task, ok, detail="", result=None):
        locked = task.get("_locked")
        if not locked:
            return
        base = os.path.splitext(os.path.basename(locked))[0]
        payload = {"id": task.get("id"), "ok": bool(ok), "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "detail": detail}
        if result:
            payload["result"] = result
        try:
            with open(os.path.join(self.done, base + ".result.json"), "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=1)
            dest = self.done if ok else self.failed
            os.replace(locked, os.path.join(dest, base + ".json"))
        except OSError as e:
            log.warning("[取单] 回写结果失败：%s", e)


# =====================================================================
# 来源二：直读灵境出图批次
# =====================================================================
class LingjingSource:
    """
    灵境（RuoYi/Thymeleaf）出图批次里，每张图的 prompt 在批次创建时就已渲染好，
    存在 aimaterial_generation_task 表里：GET /aimaterial/generation/preview/{batchId}
    返回 queueId / prompt / negativePrompt / status。

    所以我们只要盯住"还没出完"的批次，把里面 status 非完成的任务捞出来，
    就是"云端提示词"。图片机本地画完，不经过中台。

    ⚠ 前提：这个 cookie 对应的账号能看到目标批次。
      灵境对非管理员是**按登录人硬过滤**的（playground/list 只回自己的批次），
      所以要用「谁建的单就用谁的账号」——素材 Agent 后台用的是服务账号。
    """

    def __init__(self, cfg):
        self.base = (cfg.get("base") or "").rstrip("/")
        self.cookie_file = cfg.get("cookie_file") or ""
        self.state_file = cfg.get("state_file") or ""
        self.page_size = int(cfg.get("page_size") or 60)
        self.max_batches = int(cfg.get("max_batches") or 60)
        self._cookie = ""
        self._cookie_mtime = 0
        self.seen = self._load_seen()

    # ---------- 基础设施 ----------
    def _load_seen(self):
        try:
            with open(self.state_file, "r", encoding="utf-8") as f:
                return set(json.load(f))
        except Exception:
            return set()

    def _save_seen(self):
        if not self.state_file:
            return
        items = list(self.seen)[-5000:]
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.state_file)), exist_ok=True)
            with open(self.state_file, "w", encoding="utf-8") as f:
                json.dump(items, f, ensure_ascii=False)
        except Exception as e:
            log.warning("[灵境] 已处理清单写盘失败：%s", e)

    def cookie(self):
        try:
            mt = os.path.getmtime(self.cookie_file)
            if mt != self._cookie_mtime:
                with open(self.cookie_file, "r", encoding="utf-8-sig") as f:
                    self._cookie = f.read().strip()
                self._cookie_mtime = mt
        except Exception:
            pass
        return self._cookie

    def _req(self, path, form=None):
        headers = {"User-Agent": UA, "Accept": "application/json",
                   "Cookie": self.cookie(), "X-Requested-With": "XMLHttpRequest"}
        data = None
        if form is not None:
            data = urllib.parse.urlencode(form).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
        req = urllib.request.Request(self.base + path, data=data, headers=headers,
                                     method="POST" if form is not None else "GET")
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode("utf-8", "replace")
        try:
            return json.loads(body)
        except Exception:
            raise RuntimeError(f"返回不是 JSON（可能登录态失效）：{body[:200]}")

    # ---------- 取单 ----------
    def poll(self, limit=8):
        if not self.cookie():
            log.warning("[灵境] 缺少 cookie 文件 %s，跳过", self.cookie_file)
            return []
        try:
            d = self._req("/aimaterial/generation/playground/list",
                          {"pageNum": 1, "pageSize": self.page_size, "sku": ""})
        except Exception as e:
            log.warning("[灵境] 拉批次失败：%s", e)
            return []
        batches = d.get("rows") or []
        todo = [b for b in batches
                if str(b.get("status") or "").lower() not in DONE_STATES
                or int(b.get("completedCount") or 0) < int(b.get("totalCount") or 0)]

        out = []
        for b in todo[: self.max_batches]:
            if len(out) >= limit:
                break
            bid = b.get("batchId")
            try:
                det = self._req(f"/aimaterial/generation/preview/{bid}")
            except Exception as e:
                log.warning("[灵境] 批次 %s 明细读取失败：%s", bid, e)
                continue
            size = b.get("imageSize") or ""
            for t in (det.get("data") or []):
                if len(out) >= limit:
                    break
                st = str(t.get("status") or "").lower()
                if st in DONE_STATES or st in BAD_STATES:
                    continue
                prompt = (t.get("prompt") or "").strip()
                qid = t.get("queueId")
                if not prompt or qid is None:
                    continue
                key = f"{bid}:{qid}"
                if key in self.seen:
                    continue
                out.append({
                    "id": str(qid),
                    "type": "image",
                    "prompt": prompt,
                    "negative": (t.get("negativePrompt") or "").strip(),
                    "category": (b.get("batchName") or b.get("batchCode") or "灵境图片").strip(),
                    "count": 1,
                    "workflow": guess_workflow(size, b.get("batchName")),
                    "seed": None,
                    "_source": "lingjing",
                    "_batch_id": bid,
                    "_queue_id": qid,
                    "_key": key,
                })
        return out

    def ack(self, task, ok, detail="", result=None):
        """灵境的回写接口还没开放，这里只记本地账；产物照样落 NAS、看板照样显示。"""
        key = task.get("_key")
        if key and ok:
            self.seen.add(key)
            self._save_seen()
        if not ok:
            log.warning("[灵境] 任务 %s 失败未回写（灵境暂无可用的结果回写接口）：%s",
                        task.get("id"), detail)

    def preview(self, limit=8):
        """灵境来源本身是只读的（不落锁），preview 直接复用 poll。"""
        return self.poll(limit=limit)

    def recover(self, minutes=10):
        return 0


# =====================================================================
def build(cfg):
    mode = str((cfg or {}).get("mode") or "nas").strip().lower()
    if mode == "lingjing":
        return LingjingSource(cfg.get("lingjing") or {})
    return NasSource(cfg.get("nas_dir") or "")

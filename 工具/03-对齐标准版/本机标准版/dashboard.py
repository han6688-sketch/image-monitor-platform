# -*- coding: utf-8 -*-
"""视频生成中台看板

读取每台 worker 写在 NAS 上的心跳 JSON，汇总成一个静态 HTML 页面。
页面自带 15 秒自动刷新，纯 HTML（无外链、无 CDN），双击就能看。

用法：
    python dashboard.py                 # 生成一次
    python dashboard.py --loop 15       # 常驻，每 15 秒重写一次（计划任务用这个）
    python dashboard.py --dir <心跳目录> --out <输出html>

心跳目录默认取 config.json 的 runtime.monitor.dir；本脚本可放在 worker 目录旁边。
机器备注写在心跳根目录的「机器备注.txt」里，格式 实例名=备注，一行一台。
"""
import argparse
import html
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DIR = r"\\192.168.202.11\设计素材交付专用\素材Agent\_监控"
ONLINE_SECONDS = 45          # 超过这个时间没心跳就算离线（心跳 10 秒一次）
REFRESH_SECONDS = 15
ALIAS_FILE = "机器备注.txt"
HISTORY_DIR = "完成记录"      # 各机 worker 追加写的完成记录（每台一个 jsonl）
HISTORY_MAX = 3000          # 单个文件最多读最后多少行
RECENT_LIMIT = 800          # 最近完成最多保留多少条（前端再按页切）
VIDEO_PAGE = "看板.html"
IMAGE_PAGE = "图片看板.html"
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".bmp")
IMAGE_NAME_FILE = "图片机器.txt"   # 每行一个实例名；新版 worker 会自己在心跳里写 kind


def load_monitor_dir():
    try:
        with open(os.path.join(BASE_DIR, "config.json"), "r", encoding="utf-8") as f:
            cfg = json.load(f)
        d = ((cfg.get("runtime") or {}).get("monitor") or {}).get("dir") or ""
        if d.strip():
            return d.strip()
    except Exception:
        pass
    return DEFAULT_DIR


def load_config():
    try:
        with open(os.path.join(BASE_DIR, "config.json"), "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def load_nas_root():
    """出片根目录，用来把「分类 + 文件名」还原成完整 NAS 路径。"""
    cfg = load_config()
    root = ((cfg.get("nas") or {}).get("root") or "").strip()
    return root


def load_queue_cfg():
    cfg = load_config().get("queue") or {}
    return ((cfg.get("pending_api") or "").strip(),
            (cfg.get("pending_field") or "").strip())


# 统计缓存：不要每 15 秒生成一次就多打一次云端
STATS_CACHE = {"at": 0.0, "data": None}
STATS_TTL = 5


def _pick_number(obj, field=""):
    """从接口返回里挑出条数。兼容 12 / "12" / {data:12} / {data:{pending:12}} / [..]。"""
    if isinstance(obj, bool):
        return None
    if isinstance(obj, (int, float)):
        return int(obj)
    if isinstance(obj, str):
        s = obj.strip()
        return int(s) if s.isdigit() else None
    if isinstance(obj, dict):
        keys = ([field] if field else []) + [
            "pending", "pendingCount", "pending_count", "waiting", "queue", "count", "total"]
        for k in keys:
            if k and k in obj:
                v = _pick_number(obj[k], "")
                if v is not None:
                    return v
        for k in ("data", "result", "payload", "rows"):
            if k in obj:
                v = _pick_number(obj[k], field)
                if v is not None:
                    return v
        # 再往下钻一层，兼容 {data:{stats:{pending:4}}} 这种包法
        for k, v in obj.items():
            if k in ("code", "status", "msg", "message", "success", "error"):
                continue
            if isinstance(v, (dict, list)):
                n = _pick_number(v, field)
                if n is not None:
                    return n
    if isinstance(obj, list):
        return len(obj)
    return None


def fetch_stats(machines, now):
    """云端四件套：待处理 / 处理中 / 已处理 / 总数。

    有统计接口（config 的 queue.pending_api）就取实数；取不到时降级：
    「待机且 ComfyUI 正常」的机器每 5 秒抢一次单，它还是待机就说明队列刚被清空，
    此时待处理能确定是 0，其余三项显示 —（不猜）。
    """
    api, field = load_queue_cfg()
    empty = {"pending": None, "processing": None, "completed": None, "total": None}
    if api:
        if STATS_CACHE["data"] is not None and (now - STATS_CACHE["at"]) < STATS_TTL:
            return STATS_CACHE["data"]
        try:
            req = urllib.request.Request(api, headers={"User-Agent": "video-dashboard/1.0"})
            with urllib.request.urlopen(req, timeout=3) as resp:
                raw = resp.read(256 * 1024).decode("utf-8", "ignore")
            obj = json.loads(raw)
            d = obj
            if isinstance(obj, dict) and isinstance(obj.get("data"), dict):
                d = obj["data"]
            if not isinstance(d, dict):
                raise ValueError("返回结构不对")

            def num(k):
                v = d.get(k)
                if isinstance(v, bool):
                    return None
                if isinstance(v, (int, float)):
                    return max(0, int(v))
                if isinstance(v, str) and v.strip().isdigit():
                    return int(v.strip())
                return None

            st = empty.copy()
            for k in ("pending", "processing", "completed", "total"):
                st[k] = num(k)
            if field and st.get("pending") is None:
                st["pending"] = num(field)
            if all(st[k] is None for k in st):
                raise ValueError("返回里没有条数字段")
            if st["total"] is None:
                parts = [st[k] for k in ("pending", "processing", "completed") if st[k] is not None]
                st["total"] = sum(parts) if parts else None
            st.update({"note": "云端实时", "exact": True})
            STATS_CACHE.update({"at": now, "data": st})
            return st
        except Exception:
            STATS_CACHE.update({"at": now, "data": None})

    # 没有接口 / 接口不通：靠心跳推断待处理
    for m in machines:
        if m.get("status") != "idle" or not m.get("comfy"):
            continue
        age = now - float(m.get("updated_at") or 0)
        if 0 <= age <= 30:
            st = empty.copy()
            st.update({"pending": 0, "note": "队列已空（心跳推断）", "exact": False})
            return st
    st = empty.copy()
    st.update({"note": ("统计接口不通" if api else "需云端统计接口"), "exact": False})
    return st


def load_aliases(folder):
    """机器备注：实例名=备注。容错解析，注释用 # 开头。"""
    out = {}
    path = os.path.join(folder, ALIAS_FILE)
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            for ln in f:
                ln = ln.strip()
                if not ln or ln.startswith("#"):
                    continue
                for sep in ("=", "＝", "\t"):
                    if sep in ln:
                        k, v = ln.split(sep, 1)
                        k, v = k.strip(), v.strip()
                        if k:
                            out[k] = v
                        break
    except Exception:
        pass
    return out


def read_heartbeats(folder):
    items = []
    if not os.path.isdir(folder):
        return items
    for name in os.listdir(folder):
        if not name.lower().endswith(".json"):
            continue
        path = os.path.join(folder, name)
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and data.get("instance"):
                items.append(data)
        except Exception:
            continue          # 正在写的半截文件，跳过
    return items


def fmt_clock(ts):
    if not ts:
        return "-"
    return time.strftime("%H:%M:%S", time.localtime(ts))


def fmt_ago(seconds):
    seconds = max(0, int(seconds))
    if seconds < 60:
        return "%d 秒前" % seconds
    if seconds < 3600:
        return "%d 分钟前" % (seconds // 60)
    return "%d 小时前" % (seconds // 3600)


def fmt_dur(seconds):
    seconds = max(0, int(seconds))
    m, s = divmod(seconds, 60)
    if m < 60:
        return "%d:%02d" % (m, s)
    h, m = divmod(m, 60)
    return "%d:%02d:%02d" % (h, m, s)


def is_image_ev(ev):
    """一条完成记录是不是图片产物：看扩展名，其次看路径落在生图库。"""
    f = (ev.get("file") or "").lower()
    p = (ev.get("path") or "").lower()
    if f.endswith(IMAGE_EXT) or p.endswith(IMAGE_EXT):
        return True
    return "生图库" in (ev.get("path") or "")


def load_image_machines(folder):
    """图片机器名单（过渡用）。老版 worker 心跳里没有 kind，靠这个文件认。"""
    names = set()
    try:
        with open(os.path.join(folder, IMAGE_NAME_FILE), "r", encoding="utf-8-sig") as f:
            for ln in f:
                ln = ln.split("#")[0].strip()
                if ln:
                    names.add(ln)
    except OSError:
        pass
    return names


def is_image_machine(m, image_names=None):
    k = str(m.get("kind") or "").strip().lower()
    if k:
        return k in ("image", "img", "图片")
    return (m.get("instance") or "") in (image_names or set())


def esc(v):
    return html.escape("" if v is None else str(v))


def join_nas(root, category, filename):
    if not filename:
        return ""
    if not root:
        return filename
    cat = (category or "").strip()
    return os.path.join(root, cat, filename) if cat else os.path.join(root, filename)


def rel_nas(root, path):
    if root and path and path.lower().startswith(root.lower()):
        return path[len(root):].lstrip("\\/")
    return path or ""


def file_href(path):
    """把 UNC 路径转成浏览器能点的 file:// 链接。"""
    if not path:
        return ""
    p = path.replace("\\", "/")
    if p.startswith("//"):
        p = "///" + p.lstrip("/")
    elif not p.startswith("/"):
        p = "/" + p
    return "file://" + p


def build_rows(machines, now, aliases=None, kind="video", image_names=None):
    aliases = aliases or {}
    # 图片页只列图片机；视频页保持原样（4 台全列，不改现有观感）
    if kind == "image":
        machines = [m for m in machines if is_image_machine(m, image_names)]
    rows = []
    for m in machines:
        age = now - float(m.get("updated_at") or 0)
        online = age <= ONLINE_SECONDS
        status = (m.get("status") or "").lower()
        if not online:
            key, label, cls = 3, "离线", "off"
        elif status == "working":
            key, label, cls = 0, "运行中", "run"
        elif m.get("comfy") is False:
            key, label, cls = 2, "ComfyUI 未就绪", "warn"
        else:
            key, label, cls = 1, "待机", "idle"

        gpu = m.get("gpu") or {}
        vram = ""
        vram_pct = 0
        if gpu.get("vram_total"):
            vram_pct = int(round(gpu["vram_used"] * 100.0 / gpu["vram_total"]))
            vram = "%.1f/%.0f GB" % (gpu["vram_used"] / 1024.0, gpu["vram_total"] / 1024.0)

        started = m.get("started_at") or 0
        elapsed = (now - started) if (status == "working" and started) else 0

        # 单条耗时：优先 last_done，其次最近一条成功记录（按时间取最新，不依赖顺序）
        recent = m.get("recent") or []
        last = m.get("last_done")
        if not last:
            ok_events = [e for e in recent if e.get("ok")]
            last = max(ok_events, key=lambda e: float(e.get("at") or 0)) if ok_events else None
        last_seconds = float(last.get("seconds") or 0) if last else 0
        last_task = last.get("task_id") if last else None
        last_at = float(last.get("at") or 0) if last else 0

        inst = m.get("instance") or "-"
        rows.append({
            "sort": (key, inst),
            "instance": inst,
            "alias": (aliases.get(inst) or "").strip(),
            "label": label,
            "cls": cls,
            "online": online,
            "task_id": m.get("task_id"),
            "category": m.get("category") or "",
            "prompt": (m.get("prompt") or "").strip(),
            "started": started,
            "elapsed": elapsed,
            "gpu_util": gpu.get("util"),
            "vram": vram,
            "vram_pct": vram_pct,
            "done": int(m.get("done_today") or 0),
            "failed": int(m.get("failed_today") or 0),
            "age": age,
            "last_seconds": last_seconds,
            "last_task": last_task,
            "last_at": last_at,
            "recent": recent,
        })
    rows.sort(key=lambda r: r["sort"])
    return rows


def load_history(folder):
    """读 NAS 上的完成记录（每台一个 jsonl，追加写）。

    返回的 key 是 (实例名, 任务号)。文件不存在、某行损坏、老 worker 不写这个文件，
    都只是少读几条，不影响其它来源——调用方会再用心跳里的 recent 补上。
    """
    out = {}
    hdir = os.path.join(folder, HISTORY_DIR)
    try:
        names = sorted(n for n in os.listdir(hdir) if n.lower().endswith(".jsonl"))
    except OSError:
        return out
    for name in names:
        try:
            with open(os.path.join(hdir, name), "r", encoding="utf-8", errors="ignore") as f:
                lines = f.readlines()[-HISTORY_MAX:]
        except OSError:
            continue
        for ln in lines:
            ln = ln.strip()
            if not ln:
                continue
            try:
                ev = json.loads(ln)
            except Exception:
                continue          # 断电/写一半的行，跳过
            if not isinstance(ev, dict):
                continue
            key = (ev.get("instance") or name[:-6], ev.get("task_id"))
            try:
                at = float(ev.get("at") or 0)
            except (TypeError, ValueError):
                at = 0.0
            if key in out and float(out[key].get("at") or 0) >= at:
                continue
            ev["at"] = at
            out[key] = ev
    return out


def build_recent(machines, now, aliases=None, nas_root="", limit=RECENT_LIMIT, folder="",
                 kind="video", image_names=None):
    """合并三种来源：NAS 完成记录（主）> 心跳 recent（老版本兜底）> 日志（看板机兜底）。"""
    aliases = aliases or {}
    events = []
    seen = set()

    if folder:
        for key, ev in load_history(folder).items():
            ev = dict(ev)
            ev["instance"] = key[0]
            ev["task_id"] = key[1]
            events.append(ev)
            seen.add(key)

    for m in machines:
        inst = m.get("instance")
        for ev in (m.get("recent") or []):
            key = (inst, ev.get("task_id"))
            if key in seen:
                continue          # 完成记录里已有，用更完整的那份
            seen.add(key)
            ev = dict(ev)
            ev["instance"] = inst
            events.append(ev)

    for ev in events:
        ev["alias"] = (aliases.get(ev.get("instance")) or "").strip()
        path = (ev.get("path") or "").strip()
        if not path and ev.get("file"):
            path = join_nas(nas_root, ev.get("category"), ev.get("file"))
        ev["full_path"] = path
        ev["rel_path"] = rel_nas(nas_root, path)

    if kind == "image":
        events = [e for e in events if is_image_ev(e)]
    events.sort(key=lambda e: float(e.get("at") or 0), reverse=True)
    return events[:limit]


def load_all_records(folder):
    """把 NAS 上所有完成记录读成 {key: ev}，同一任务保留时间最新的一条。"""
    hdir = os.path.join(folder, HISTORY_DIR)
    try:
        names = sorted(n for n in os.listdir(hdir) if n.lower().endswith(".jsonl"))
    except OSError:
        return {}
    out = {}
    for name in names:
        try:
            with open(os.path.join(hdir, name), "r", encoding="utf-8", errors="ignore") as f:
                lines = f.readlines()
        except OSError:
            continue
        for ln in lines:
            ln = ln.strip()
            if not ln:
                continue
            try:
                ev = json.loads(ln)
            except Exception:
                continue
            if not isinstance(ev, dict):
                continue
            key = (ev.get("instance") or name[:-6], ev.get("task_id"))
            try:
                at = float(ev.get("at") or 0)
            except (TypeError, ValueError):
                at = 0.0
            ev["at"] = at
            if key in out and float(out[key].get("at") or 0) >= at:
                continue
            out[key] = ev
    return out


def build_cat_stats(folder, kind="video"):
    """按 日期 + 分类 聚合产量。

    全量统计（不受"最近完成"只留 800 条的限制），失败也计入。
    返回 {"days": {"2026-12-04": {"分类名": {"n","ok","fail","avg"}}}, "all": {...}}
    """
    days = {}
    total = {}
    for ev in load_all_records(folder).values():
        if kind == "image" and not is_image_ev(ev):
            continue
        at = float(ev.get("at") or 0)
        if at <= 0:
            continue
        day = time.strftime("%Y-%m-%d", time.localtime(at))
        cat = (ev.get("category") or "").strip() or "未分类"
        try:
            sec = float(ev.get("seconds") or 0)
        except (TypeError, ValueError):
            sec = 0.0
        ok = bool(ev.get("ok"))
        for bucket in (days.setdefault(day, {}), total):
            a = bucket.setdefault(cat, [0, 0, 0, 0.0, 0])
            a[0] += 1
            if ok:
                a[1] += 1
            else:
                a[2] += 1
            if ok and sec > 0:
                a[3] += sec
                a[4] += 1

    def finish(bucket):
        return {k: {"n": v[0], "ok": v[1], "fail": v[2],
                    "avg": (v[3] / v[4]) if v[4] else 0}
                for k, v in bucket.items()}

    return {"days": {d: finish(c) for d, c in days.items()}, "all": finish(total)}


CSS = """
:root{
  --bg:#f5f7fa; --card:#ffffff; --line:#e6e9ef; --text:#111827; --sub:#6b7280;
  --run:#2563eb; --runbg:#e8f0fe; --idle:#15803d; --idlebg:#e7f6ec;
  --off:#9ca3af; --offbg:#f1f3f5; --warn:#b45309; --warnbg:#fdf3e3;
  --ok:#047857; --okbg:#e7f5ef; --bad:#b42318; --badbg:#fdeceb;
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);
  font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif;}
.wrap{max-width:1240px;margin:0 auto;padding:26px 20px 40px}
header{display:flex;align-items:flex-end;justify-content:space-between;gap:16px;flex-wrap:wrap;margin-bottom:20px}
h1{font-size:21px;margin:0 0 4px;letter-spacing:.2px}
.sub{color:var(--sub);font-size:12.5px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:14px;margin-bottom:18px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:15px 17px}
.card .k{color:var(--sub);font-size:12.5px;margin-bottom:6px}
.card .v{font-size:29px;font-weight:650;letter-spacing:-.5px}
.card .u{font-size:13px;color:var(--sub);font-weight:400;margin-left:3px}
.card.run .v{color:var(--run)} .card.idle .v{color:var(--idle)}
.card.off .v{color:var(--off)} .card.done .v{color:var(--text)}
.card.wait .v{color:var(--warn)} .card.ok .v{color:var(--ok)}
.card.bad .v{color:var(--bad)} .card.total .v{color:var(--text)}
.card .v.unknown{color:var(--sub);font-size:24px}
.panel{background:var(--card);border:1px solid var(--line);border-radius:12px;overflow:hidden;margin-bottom:16px}
.panel h2{font-size:14px;margin:0;padding:14px 18px;border-bottom:1px solid var(--line);font-weight:600;
  display:flex;align-items:center;justify-content:space-between;gap:10px}
.panel h2 .hint{font-weight:400;font-size:12px;color:var(--sub)}
table{width:100%;border-collapse:collapse}
th{font-size:12px;color:var(--sub);font-weight:500;text-align:left;padding:10px 14px;
  background:#fafbfc;border-bottom:1px solid var(--line);white-space:nowrap}
td{padding:12px 14px;border-bottom:1px solid #f2f4f7;vertical-align:middle}
tr:last-child td{border-bottom:none}
.name{font-weight:600}
.alias{font-weight:600}
.idname{color:var(--sub);font-size:11.5px;margin-top:2px}
.pill{display:inline-flex;align-items:center;gap:6px;padding:3px 10px;border-radius:999px;font-size:12.5px;white-space:nowrap}
.pill.run{background:var(--runbg);color:var(--run)} .pill.idle{background:var(--idlebg);color:var(--idle)}
.pill.off{background:var(--offbg);color:var(--off)} .pill.warn{background:var(--warnbg);color:var(--warn)}
.dot{width:7px;height:7px;border-radius:50%;background:currentColor}
.pill.run .dot{animation:pulse 1.4s infinite}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.25}}
.mono{font-variant-numeric:tabular-nums;font-feature-settings:"tnum"}
.task{font-size:13px}
.prompt{color:var(--sub);font-size:12px;max-width:330px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.bar{height:5px;background:#eef1f5;border-radius:3px;overflow:hidden;width:76px;margin-top:5px}
.bar>i{display:block;height:100%;background:var(--run);border-radius:3px}
.muted{color:var(--sub)}
.empty{padding:34px;text-align:center;color:var(--sub)}
.recent td{font-size:13px}
.tag{font-size:12px;padding:2px 8px;border-radius:6px;background:#f3f4f6;color:#4b5563}
.path{color:#2563eb;text-decoration:none;display:inline-block;max-width:100%;
  white-space:normal;overflow-wrap:anywhere;word-break:break-all;vertical-align:bottom;
  font-size:12px;line-height:1.5;font-family:Consolas,"Courier New","Microsoft YaHei",monospace}
.recent td.nowrap{white-space:nowrap}
.path:hover{text-decoration:underline}
.pager{display:flex;align-items:center;gap:10px;padding:11px 18px;border-top:1px solid var(--line);
  background:#fcfcfd;font-size:12.5px;color:var(--sub);flex-wrap:wrap}
.pager .spacer{flex:1}
.pager button{border:1px solid var(--line);background:#fff;border-radius:8px;padding:5px 12px;
  font-size:12.5px;cursor:pointer;color:var(--text);font-family:inherit}
.pager button:hover:not(:disabled){border-color:#c9d2e0}
.pager button:disabled{opacity:.4;cursor:default}
.pager select{border:1px solid var(--line);border-radius:8px;padding:4px 8px;background:#fff;
  font-size:12.5px;font-family:inherit;color:var(--text)}
.pager .pinfo{min-width:56px;text-align:center;color:var(--text);font-variant-numeric:tabular-nums}
.dbar{display:flex;align-items:center;gap:7px;flex-wrap:wrap;font-weight:400}
.dbar .sep,.sbar .sep{width:1px;height:15px;background:var(--line);margin:0 2px}
.dbar .chip,.sbar .chip{border:1px solid var(--line);background:#fff;border-radius:999px;padding:3px 10px;
  font:inherit;font-size:12px;color:var(--text);cursor:pointer;line-height:1.5}
.dbar .chip:hover,.sbar .chip:hover{border-color:#c9d2e0}
.sbar .chip.on,.dbar .chip.on{background:var(--runbg);border-color:#bfd3f7;color:var(--run);font-weight:600}
.dbar input[type=date],.sbar input[type=date]{border:1px solid var(--line);border-radius:8px;padding:2px 8px;
  font:inherit;font-size:12px;color:var(--text);background:#fff;height:26px}
.dbar input[type=date]:focus{outline:none;border-color:#bfd3f7;box-shadow:0 0 0 2px var(--runbg)}
.dbar #fsum{color:var(--sub);font-size:12px;white-space:nowrap}
@media (max-width:860px){.dbar{gap:6px}.dbar #fsum{display:none}}
footer{color:var(--sub);font-size:12px;margin-top:8px;line-height:1.8}
.vmask{position:fixed;inset:0;background:rgba(15,23,42,.55);display:none;z-index:99;
  align-items:center;justify-content:center;padding:24px}
.vmask.on{display:flex}
.vbox{background:#0b1220;border-radius:14px;overflow:hidden;width:100%;max-width:960px;
  box-shadow:0 24px 60px rgba(0,0,0,.45);color:#e5e7eb}
.vhead{display:flex;align-items:flex-start;gap:12px;padding:11px 14px;background:#111827}
.vmeta{flex:1;min-width:0}
.vtitle{font-size:13.5px;font-weight:600;color:#f9fafb}
.vpath{font-size:11.5px;color:#9ca3af;line-height:1.5;margin-top:3px;word-break:break-all;
  font-family:Consolas,"Courier New",monospace}
.vclose{margin-left:auto;border:0;background:transparent;color:#9ca3af;font-size:22px;
  line-height:1;cursor:pointer;padding:0 2px}
.vclose:hover{color:#fff}
.vmask video{display:block;width:100%;max-height:70vh;background:#000}
.vfoot{display:flex;align-items:center;gap:14px;padding:9px 14px;font-size:12px;color:#9ca3af;flex-wrap:wrap}
.vfoot a{color:#93c5fd;text-decoration:none}
.vfoot a:hover{text-decoration:underline}
.cat td{font-size:13px}
.cat .cbar{height:8px;background:#eef1f5;border-radius:4px;overflow:hidden;min-width:110px}
.cat .cbar>i{display:block;height:100%;border-radius:4px;
  background:linear-gradient(90deg,#93c5fd,#2563eb)}
.cat .num{font-variant-numeric:tabular-nums;white-space:nowrap}
.cat .pct{color:var(--sub);font-size:12px;margin-left:7px;font-variant-numeric:tabular-nums}
.hd-right{display:flex;align-items:center;gap:12px;flex-wrap:wrap;justify-content:flex-end}
.btn-sum{border:1px solid #bfd3f7;background:var(--runbg);color:var(--run);border-radius:9px;
  padding:7px 15px;font:inherit;font-size:13px;font-weight:600;cursor:pointer;white-space:nowrap}
.btn-sum:hover{background:#dbe7fd}
.nav{display:flex;gap:7px;margin:0 0 15px}
.nav a{padding:7px 16px;border-radius:9px;border:1px solid var(--line);background:var(--card);
  color:var(--sub);text-decoration:none;font-size:13px;font-weight:600}
.nav a:hover{border-color:#bfd3f7;color:var(--run)}
.nav a.on{background:var(--runbg);border-color:#bfd3f7;color:var(--run);cursor:default}
.btn-sum:active{transform:translateY(1px)}
.smask{position:fixed;inset:0;background:rgba(15,23,42,.45);display:none;z-index:98;
  align-items:flex-start;justify-content:center;padding:44px 20px;overflow:auto}
.smask.on{display:flex}
.sbox{background:var(--card);border-radius:14px;width:100%;max-width:900px;overflow:hidden;
  box-shadow:0 26px 64px rgba(15,23,42,.3)}
.shead{display:flex;align-items:center;gap:10px;padding:14px 18px;border-bottom:1px solid var(--line)}
.shead h3{margin:0;font-size:15px;font-weight:650}
.shead .hint{font-size:12px;color:var(--sub)}
.sclose{margin-left:auto;border:0;background:transparent;color:var(--sub);font-size:22px;
  line-height:1;cursor:pointer;padding:0 2px}
.sclose:hover{color:var(--text)}
.sbar{display:flex;align-items:center;gap:7px;flex-wrap:wrap;padding:11px 18px;
  background:#fcfcfd;border-bottom:1px solid var(--line)}
.skpi{display:grid;grid-template-columns:repeat(5,1fr);gap:1px;background:var(--line);
  border-bottom:1px solid var(--line)}
.skpi>div{background:var(--card);padding:12px 16px}
.skpi .k{font-size:12px;color:var(--sub)}
.skpi .v{font-size:20px;font-weight:650;margin-top:2px;font-variant-numeric:tabular-nums}
.skpi .v.bad{color:var(--bad)}
.sbody{max-height:54vh;overflow:auto}
.sbody th{position:sticky;top:0;z-index:1}
.sfoot{padding:10px 18px;border-top:1px solid var(--line);background:#fcfcfd;
  font-size:12px;color:var(--sub);line-height:1.7}
@media (max-width:700px){.skpi{grid-template-columns:repeat(2,1fr)}.smask{padding:16px 10px}}
.qbox{position:relative;display:inline-flex;align-items:center}
.dbar input#q{border:1px solid var(--line);border-radius:8px;padding:2px 22px 2px 9px;
  font:inherit;font-size:12px;color:var(--text);background:#fff;height:26px;width:210px}
.dbar input#q::placeholder{color:#9aa2ae}
.dbar input#q:focus{outline:none;border-color:#bfd3f7;box-shadow:0 0 0 2px var(--runbg)}
.qclr{position:absolute;right:3px;border:0;background:transparent;color:var(--sub);cursor:pointer;
  font-size:14px;line-height:1;padding:2px 5px;display:none;border-radius:5px}
.qclr.on{display:block}
.qclr:hover{color:var(--text);background:#eef1f5}
.fth{position:relative;white-space:nowrap}
.fbtn{border:1px solid transparent;background:transparent;color:#9aa6b6;cursor:pointer;
  margin-left:5px;padding:1px 4px;border-radius:5px;line-height:1;vertical-align:middle;
  display:inline-flex;align-items:center}
.fbtn svg{display:block}
.fbtn:hover{background:#eef1f5;color:var(--text)}
.fbtn.on{color:var(--run);background:var(--runbg);border-color:#bfd3f7}
.fpop{position:fixed;z-index:120;background:#fff;border:1px solid var(--line);border-radius:10px;
  box-shadow:0 14px 34px rgba(15,23,42,.18);min-width:200px;max-width:290px;font-weight:400;
  text-align:left;color:var(--text)}
.fpop .fh{display:flex;align-items:center;gap:6px;padding:8px 12px;border-bottom:1px solid var(--line)}
.fpop .fh b{font-size:12px;color:var(--sub);font-weight:500}
.fpop .fh button{margin-left:auto;border:0;background:transparent;color:var(--run);font:inherit;
  font-size:11.5px;cursor:pointer;padding:0 3px;white-space:nowrap}
.fpop .fh button:hover{text-decoration:underline}
.fpop .fl{max-height:246px;overflow:auto;padding:5px 0}
.fpop label{display:flex;align-items:center;gap:8px;padding:5px 12px;font-size:12.5px;cursor:pointer}
.fpop label:hover{background:#f6f8fb}
.fpop label input{margin:0;accent-color:#2563eb;flex:none}
.fpop label span.v{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.fpop .fc{color:var(--sub);font-size:11.5px;margin-left:auto;font-variant-numeric:tabular-nums}
.fpop .fn{padding:10px 12px;color:var(--sub);font-size:12px}
@media (max-width:860px){.cards{grid-template-columns:repeat(2,1fr)}.prompt{max-width:160px}.path{font-size:11.5px}
  .dbar input#q{width:150px}}
"""

JS = """
(function(){
  function tick(){
    document.querySelectorAll('[data-start]').forEach(function(el){
      var s=parseFloat(el.getAttribute('data-start')||'0');
      if(!s) return;
      var d=Math.max(0,Math.floor(Date.now()/1000-s));
      var h=Math.floor(d/3600), m=Math.floor((d%3600)/60), sec=d%60;
      el.textContent=(h>0? h+':'+String(m).padStart(2,'0'):m)+':'+String(sec).padStart(2,'0');
    });
  }
  tick(); setInterval(tick,1000);

  // ---------- 自动刷新（保留滚动位置与页码）：放最前面，没数据时也要刷新 ----------
  window.addEventListener('beforeunload',function(){
    try{ sessionStorage.setItem('vid_dash_scroll',String(window.scrollY||0)); }catch(e){}
  });
  try{
    var y=parseInt(sessionStorage.getItem('vid_dash_scroll')||'0',10);
    if(y>0){ setTimeout(function(){ window.scrollTo(0,y); },40); }
  }catch(e){}
  // 弹窗打开时暂停自动刷新，否则视频播到一半页面就重载了
  // 正在选日期 / 改每页条数时也暂停，否则原生日期面板会被刷新关掉
  setInterval(function(){
    if(vidOpen() || sumOpen() || fpop) return;
    var ae=document.activeElement;
    if(ae && (ae.id==='q' || ae.id==='sdate')) return;
    if(ae && (ae.id==='fdate' || ae.tagName==='SELECT')) return;
    location.reload();
  }, REFRESH_MS);

  // ---------- NAS 路径：页内小窗播放，不跳页面 ----------
  var vmask=null, vvideo=null, vtitle=null, vpath=null, vlink=null, vhint=null;

  function vidOpen(){ return !!(vmask && vmask.classList.contains('on')); }

  function closeVid(){
    if(!vmask) return;
    vmask.classList.remove('on');
    document.body.style.overflow='';
    try{ vvideo.pause(); vvideo.removeAttribute('src'); vvideo.load(); }catch(e){}
  }

  function buildVid(){
    vmask=document.createElement('div'); vmask.className='vmask';
    var box=document.createElement('div'); box.className='vbox';

    var head=document.createElement('div'); head.className='vhead';
    var meta=document.createElement('div'); meta.className='vmeta';
    vtitle=document.createElement('div'); vtitle.className='vtitle';
    vpath=document.createElement('div'); vpath.className='vpath';
    meta.appendChild(vtitle); meta.appendChild(vpath);
    var btn=document.createElement('button');
    btn.className='vclose'; btn.type='button'; btn.textContent='\u00d7';
    btn.title='关闭（Esc）';
    head.appendChild(meta); head.appendChild(btn);

    vvideo=document.createElement('video');
    vvideo.controls=true; vvideo.autoplay=true; vvideo.preload='auto';
    vvideo.addEventListener('error', function(){
      if(vhint) vhint.textContent='这个浏览器不让内嵌播放，点「新标签页打开」';
    });

    var foot=document.createElement('div'); foot.className='vfoot';
    vlink=document.createElement('a'); vlink.target='_blank'; vlink.rel='noopener';
    vlink.textContent='新标签页打开';
    vhint=document.createElement('span');
    vhint.textContent='Esc 或点空白处关闭；弹窗开着时看板不自动刷新';
    foot.appendChild(vlink); foot.appendChild(vhint);

    box.appendChild(head); box.appendChild(vvideo); box.appendChild(foot);
    vmask.appendChild(box);

    btn.addEventListener('click', closeVid);
    vmask.addEventListener('click', function(e){ if(e.target===vmask) closeVid(); });
    document.addEventListener('keydown', function(e){
      if(e.key==='Escape' || e.keyCode===27) closeVid();
    });
    document.body.appendChild(vmask);
  }

  function openVid(title, path, href){
    if(!vmask) buildVid();
    vtitle.textContent=title||'';
    vpath.textContent=path||'';
    vlink.href=href||'#';
    vhint.textContent='Esc 或点空白处关闭；弹窗开着时看板不自动刷新';
    vvideo.src=href||'';
    try{ var pr=vvideo.play(); if(pr && pr.catch) pr.catch(function(){}); }catch(e){}
    vmask.classList.add('on');
    document.body.style.overflow='hidden';
  }

  // 左键直接点 = 页内小窗；按住 Ctrl/Cmd/Shift 点 = 走原链接（新标签页）
  document.addEventListener('click', function(e){
    if(e.ctrlKey || e.metaKey || e.shiftKey || e.button!==0) return;
    var a=e.target.closest ? e.target.closest('a.path') : null;
    if(!a) return;
    e.preventDefault();
    openVid(a.getAttribute('data-title')||'',
            a.getAttribute('data-path')||a.textContent||'',
            a.getAttribute('href')||'');
  });

  // ---------- 生产汇总：顶部按钮 → 弹窗 ----------
  var catData={};
  try{ catData=JSON.parse((document.getElementById('cat-data')||{}).textContent||'{}'); }catch(e){ catData={}; }

  var smask=document.getElementById('smask');
  var sChips=[].slice.call(document.querySelectorAll('.sbar [data-daysel]'));
  var sDateInput=document.getElementById('sdate');
  var sDate='today';

  function sumOpen(){ return !!(smask && smask.classList.contains('on')); }
  function sDayStr(off){
    var d=new Date(); d.setDate(d.getDate()+(off||0));
    return d.getFullYear()+'-'+String(d.getMonth()+1).padStart(2,'0')+'-'+String(d.getDate()).padStart(2,'0');
  }
  function sDur(sec){
    sec=Math.round(sec||0);
    var h=Math.floor(sec/3600), m=Math.floor((sec%3600)/60), x=sec%60;
    return (h>0? h+':'+String(m).padStart(2,'0') : m)+':'+String(x).padStart(2,'0');
  }
  function sActive(){
    if(sDate==='today') return sDayStr(0);
    if(sDate==='yesterday') return sDayStr(-1);
    if(sDate==='all') return '';
    return sDate;
  }
  function sEl(tag,cls,txt){ var e=document.createElement(tag); if(cls)e.className=cls; if(txt!=null)e.textContent=txt; return e; }

  function renderSummary(){
    if(!smask) return;
    var d=sActive();
    var agg = d ? ((catData.days||{})[d]||{}) : (catData.all||{});
    var list=Object.keys(agg).map(function(k){ return {name:k,v:agg[k]}; })
      .sort(function(a,b){ return (b.v.n-a.v.n) || a.name.localeCompare(b.name); });

    var n=0, ok=0, fail=0, wsum=0, wok=0;
    list.forEach(function(x){
      n+=x.v.n; ok+=x.v.ok; fail+=x.v.fail;
      if(x.v.avg){ wsum+=x.v.avg*x.v.ok; wok+=x.v.ok; }
    });

    var sub=document.getElementById('ssub');
    if(sub){
      sub.textContent = (d? d : '全部时间') + ' · ' + list.length + ' 个分类';
      sub.style.marginLeft='2px';
    }

    var kpi=document.getElementById('skpi');
    if(kpi){
      kpi.innerHTML='';
      var cards=[
        ['总计', n+' 条', ''],
        ['成功', String(ok), ''],
        ['失败', String(fail), fail? 'bad':''],
        ['成功率', (n? (ok/n*100).toFixed(1):'0.0')+'%', ''],
        ['平均耗时', wok? sDur(wsum/wok) : '—', '']
      ];
      cards.forEach(function(c){
        var cell=sEl('div');
        cell.appendChild(sEl('div','k',c[0]));
        cell.appendChild(sEl('div','v '+c[2],c[1]));
        kpi.appendChild(cell);
      });
    }

    var body=document.getElementById('cat-body');
    if(!body) return;
    body.innerHTML='';
    if(!list.length){
      var tr0=document.createElement('tr');
      var td0=sEl('td','empty','这段时间还没有完成记录');
      td0.colSpan=6; td0.style.textAlign='center'; td0.style.padding='30px';
      tr0.appendChild(td0); body.appendChild(tr0);
      return;
    }
    var maxN=list[0].v.n;
    list.forEach(function(x){
      var tr=document.createElement('tr');
      tr.appendChild(sEl('td','',x.name));
      var tdb=document.createElement('td');
      var bar=sEl('div','cbar');
      var fill=document.createElement('i');
      fill.style.width=(maxN? Math.max(3,Math.round(x.v.n/maxN*100)) : 0)+'%';
      bar.appendChild(fill); tdb.appendChild(bar); tr.appendChild(tdb);
      var tdn=sEl('td','num',String(x.v.n));
      tdn.appendChild(sEl('span','pct',(n? (x.v.n/n*100).toFixed(0):0)+'%'));
      tr.appendChild(tdn);
      tr.appendChild(sEl('td','num',String(x.v.ok)));
      var tdf=sEl('td','num',String(x.v.fail));
      if(x.v.fail>0) tdf.style.color='var(--bad)';
      tr.appendChild(tdf);
      tr.appendChild(sEl('td','num', x.v.avg? sDur(x.v.avg) : '—'));
      body.appendChild(tr);
    });
  }

  function syncChips(){
    sChips.forEach(function(c){ c.classList.toggle('on', c.getAttribute('data-daysel')===sDate); });
    sDateInput.value = (sDate==='today'||sDate==='yesterday'||sDate==='all')? '' : sDate;
  }

  function openSummary(){
    if(!smask) return;
    // 默认看今天；今天没数据就退到全部
    if(!((catData.days||{})[sDayStr(0)])) sDate='all';
    syncChips();
    renderSummary();
    smask.classList.add('on');
    document.body.style.overflow='hidden';
  }
  function closeSummary(){
    if(!smask) return;
    smask.classList.remove('on');
    document.body.style.overflow='';
  }

  (function(){
    var btn=document.getElementById('btn-sum');
    if(btn) btn.addEventListener('click', openSummary);
    var cl=document.getElementById('sclose');
    if(cl) cl.addEventListener('click', closeSummary);
    if(smask) smask.addEventListener('click', function(e){ if(e.target===smask) closeSummary(); });
    document.addEventListener('keydown', function(e){
      if((e.key==='Escape' || e.keyCode===27) && sumOpen()) closeSummary();
    });
    sChips.forEach(function(c){
      c.addEventListener('click', function(){
        sDate=c.getAttribute('data-daysel');
        syncChips(); renderSummary();
      });
    });
    if(sDateInput){
      var days=Object.keys(catData.days||{}).sort();
      if(days.length){ sDateInput.min=days[0]; sDateInput.max=days[days.length-1]; }
      sDateInput.addEventListener('change', function(){
        sDate = this.value || 'all';
        syncChips(); renderSummary();
        this.blur();
      });
    }
    syncChips();
  })();

  // ---------- 最近完成：分页 ----------
  var box=document.getElementById('recent-data');
  if(!box) return;
  var rows=[];
  try{ rows=JSON.parse(box.textContent||'[]'); }catch(e){ rows=[]; }

  var tbody=document.getElementById('recent-body');
  var psize=document.getElementById('psize');
  var prev=document.getElementById('prev'), next=document.getElementById('next');
  var pinfo=document.getElementById('pinfo'), ptotal=document.getElementById('ptotal');
  var fdate=document.getElementById('fdate'), fsum=document.getElementById('fsum');
  var chips=[].slice.call(document.querySelectorAll('.dbar .chip'));
  var KEYS='vid_dash_psize', KEYP='vid_dash_page', KEYD='vid_dash_date';
  var size=parseInt(localStorage.getItem(KEYS)||'10',10)||10;
  if([10,50,100].indexOf(size)<0) size=10;
  psize.value=String(size);
  var page=parseInt(localStorage.getItem(KEYP)||'1',10)||1;

  // ---------- 日期筛选 ----------
  function dayStr(off){
    var d=new Date(); d.setDate(d.getDate()+(off||0));
    return d.getFullYear()+'-'+String(d.getMonth()+1).padStart(2,'0')+'-'+String(d.getDate()).padStart(2,'0');
  }
  var sel='';
  try{ sel=localStorage.getItem(KEYD)||'all'; }catch(e){ sel='all'; }
  var dayCount={};
  rows.forEach(function(r){ if(r.d){ dayCount[r.d]=(dayCount[r.d]||0)+1; } });
  var days=Object.keys(dayCount).sort();
  if(days.length){ fdate.min=days[0]; fdate.max=days[days.length-1]; }
  if(sel!=='all' && sel!=='today' && sel!=='yesterday' && days.indexOf(sel)<0) sel='all';
  var view=rows.slice();
  var scoped=rows.slice();

  function activeDate(){
    if(sel==='today') return dayStr(0);
    if(sel==='yesterday') return dayStr(-1);
    if(sel==='all') return '';
    return sel;
  }
  function fmtSec(s){
    s=Math.round(s||0);
    var h=Math.floor(s/3600), m=Math.floor((s%3600)/60), x=s%60;
    return (h>0? h+':'+String(m).padStart(2,'0') : m)+':'+String(x).padStart(2,'0');
  }
  function applyFilter(){
    var d=activeDate();
    scoped = d ? rows.filter(function(r){ return r.d===d; }) : rows.slice();
    view = scoped.filter(passRow);
    fdate.value = d || '';
    chips.forEach(function(c){ c.classList.toggle('on', c.getAttribute('data-day')===sel); });
    var okN=0,badN=0,sum=0,cnt=0;
    view.forEach(function(r){ if(r.ok){okN++;}else{badN++;} if(r.sec>0){sum+=r.sec;cnt++;} });
    var bits=[];
    if(d) bits.push('成功 '+okN+' · 失败 '+badN+(cnt? ' · 平均 '+fmtSec(sum/cnt) : ''));
    if(hasFilter()) bits.push('筛选后 '+view.length+' 条');
    fsum.textContent = bits.join(' · ');
    ptotal.textContent=view.length;
    ptotal.title = hasFilter() ? ('筛选后 '+view.length+' 条 / 共 '+scoped.length+' 条') : '';
    try{ localStorage.setItem(KEYD,sel); }catch(e){}
    refreshFilterUI();
  }
  // ---------- 搜索 + 表头列筛选 ----------
  var qInput=document.getElementById('q'), qClr=document.getElementById('qclr');
  var fClear=document.getElementById('fclear');
  var fState={machine:{}, category:{}, ok:{}};
  var FKEYS=['machine','category','ok'];
  var fpop=null, fpopTh=null;

  function hasFilter(){
    if(qInput && qInput.value.trim()) return true;
    for(var i=0;i<FKEYS.length;i++){ if(Object.keys(fState[FKEYS[i]]).length) return true; }
    return false;
  }
  function loadFilterState(){
    try{
      var q=sessionStorage.getItem('vid_dash_q')||'';
      if(q && qInput) qInput.value=q;
      var f=JSON.parse(sessionStorage.getItem('vid_dash_f')||'{}');
      FKEYS.forEach(function(k){ if(f[k] && typeof f[k]==='object') fState[k]=f[k]; });
    }catch(e){}
  }
  function saveFilterState(){
    try{
      sessionStorage.setItem('vid_dash_q', qInput? qInput.value : '');
      sessionStorage.setItem('vid_dash_f', JSON.stringify(fState));
    }catch(e){}
  }
  function okKey(r){ return r.ok? 'ok':'bad'; }
  function passRow(r, skip){
    if(!r) return false;
    if(skip!=='machine' && Object.keys(fState.machine).length && !fState.machine[r.machine||'']) return false;
    if(skip!=='category' && Object.keys(fState.category).length && !fState.category[r.category||'']) return false;
    if(skip!=='ok' && Object.keys(fState.ok).length && !fState.ok[okKey(r)]) return false;
    var q=qInput? qInput.value.trim().toLowerCase() : '';
    if(q){
      var hay=String(r.machine||'')+' '+String(r.category||'')+' #'+r.task+' '+
              String(r.task||'')+' '+(r.path||'')+' '+(r.short||'');
      if(hay.toLowerCase().indexOf(q)<0) return false;
    }
    return true;
  }
  function refreshFilterUI(){
    FKEYS.forEach(function(k){
      var th=document.querySelector(".fth[data-f='"+k+"']");
      if(!th) return;
      var b=th.querySelector('.fbtn');
      if(b) b.classList.toggle('on', Object.keys(fState[k]).length>0);
    });
    if(qClr) qClr.classList.toggle('on', !!(qInput && qInput.value));
    if(fClear) fClear.style.display = hasFilter()? '' : 'none';
  }
  function closeFpop(){
    if(fpop && fpop.parentNode) fpop.parentNode.removeChild(fpop);
    fpop=null; fpopTh=null;
  }
  function openFpop(th){
    if(fpopTh===th){ closeFpop(); return; }
    closeFpop();
    fpopTh=th;
    var key=th.getAttribute('data-f');
    var btn=th.querySelector('.fbtn');
    var rect=btn.getBoundingClientRect();

    // 菜单里的数量按「当前搜索 + 其它列筛选」统计，但不含自己这一列
    var base=(scoped||[]).filter(function(r){ return passRow(r, key); });
    var cnt={};
    base.forEach(function(r){
      var v = (key==='ok')? okKey(r) : (r[key]||'');
      cnt[v]=(cnt[v]||0)+1;
    });
    var list=Object.keys(cnt).map(function(v){ return {v:v,n:cnt[v]}; })
      .sort(function(a,b){ return (b.n-a.n) || String(a.v).localeCompare(String(b.v)); });

    function label(k,v){ return k==='ok'? (v==='ok'?'完成':'失败') : (v===''? '(空)': v); }

    fpop=document.createElement('div'); fpop.className='fpop';
    var fh=document.createElement('div'); fh.className='fh';
    var tt=document.createElement('b');
    tt.textContent = key==='machine'? '按机器筛选' : (key==='category'? '按分类筛选' : '按结果筛选');
    var all=document.createElement('button'); all.type='button'; all.textContent='全选';
    var clr=document.createElement('button'); clr.type='button'; clr.textContent='清空';
    fh.appendChild(tt); fh.appendChild(all); fh.appendChild(clr);

    var fl=document.createElement('div'); fl.className='fl';
    var boxes=[];
    if(!list.length){
      var em=document.createElement('div'); em.className='fn'; em.textContent='这段时间没有可筛的项';
      fl.appendChild(em);
    }
    list.forEach(function(it){
      var lb=document.createElement('label');
      var cb=document.createElement('input'); cb.type='checkbox';
      cb.checked=!!fState[key][it.v];
      var sp=document.createElement('span'); sp.className='v'; sp.textContent=label(key,it.v);
      var cn=document.createElement('span'); cn.className='fc'; cn.textContent=it.n;
      cb.addEventListener('change', function(){
        if(cb.checked) fState[key][it.v]=true; else delete fState[key][it.v];
        saveFilterState(); page=1; applyFilter(); draw();
      });
      lb.appendChild(cb); lb.appendChild(sp); lb.appendChild(cn);
      fl.appendChild(lb);
      boxes.push({v:it.v, cb:cb});
    });
    all.addEventListener('click', function(){
      boxes.forEach(function(b){ b.cb.checked=true; fState[key][b.v]=true; });
      saveFilterState(); page=1; applyFilter(); draw();
    });
    clr.addEventListener('click', function(){
      boxes.forEach(function(b){ b.cb.checked=false; delete fState[key][b.v]; });
      saveFilterState(); page=1; applyFilter(); draw();
    });

    fpop.appendChild(fh); fpop.appendChild(fl);
    document.body.appendChild(fpop);

    var w=fpop.offsetWidth, h=fpop.offsetHeight;
    var left=rect.left, top=rect.bottom+6;
    if(left+w > window.innerWidth-10) left=Math.max(10, window.innerWidth-10-w);
    if(top+h > window.innerHeight-10) top=Math.max(10, rect.top-6-h);
    fpop.style.left=left+'px'; fpop.style.top=top+'px';
  }

  document.querySelectorAll('.fth .fbtn').forEach(function(b){
    b.addEventListener('click', function(e){
      e.stopPropagation();
      openFpop(b.parentNode);
    });
  });
  document.addEventListener('mousedown', function(e){
    if(!fpop) return;
    if(fpop.contains(e.target)) return;
    if(fpopTh && fpopTh.contains(e.target)) return;
    closeFpop();
  });
  window.addEventListener('scroll', function(){ if(fpop) closeFpop(); }, true);
  window.addEventListener('resize', function(){ if(fpop) closeFpop(); });

  if(qInput){
    var qTimer=null;
    qInput.addEventListener('input', function(){
      if(qTimer) clearTimeout(qTimer);
      qTimer=setTimeout(function(){
        saveFilterState(); page=1; applyFilter(); draw();
      }, 120);
    });
    qInput.addEventListener('keydown', function(e){
      if(e.key==='Escape'){ qInput.value=''; saveFilterState(); page=1; applyFilter(); draw(); qInput.blur(); }
    });
  }
  if(qClr){
    qClr.addEventListener('click', function(){
      if(qInput) qInput.value='';
      saveFilterState(); page=1; applyFilter(); draw();
    });
  }
  if(fClear){
    fClear.addEventListener('click', function(){
      if(qInput) qInput.value='';
      FKEYS.forEach(function(k){ fState[k]={}; });
      closeFpop();
      saveFilterState(); page=1; applyFilter(); draw();
    });
  }
  loadFilterState();

  function pageCount(){ return Math.max(1, Math.ceil(view.length/size)); }
  function mkEl(tag,cls,txt){ var e=document.createElement(tag); if(cls)e.className=cls; if(txt!=null)e.textContent=txt; return e; }

  function build(r){
    var tr=document.createElement('tr');
    var d=activeDate();
    var td0=document.createElement('td');
    td0.className='mono muted nowrap';
    td0.appendChild(document.createTextNode(r.t||r.at));
    if(!d && r.d){
      var dsub=document.createElement('div');
      dsub.className='sub';
      dsub.textContent=r.d.slice(5);
      td0.appendChild(dsub);
    }
    tr.appendChild(td0);
    tr.appendChild(mkEl('td','nowrap',r.machine));
    tr.appendChild(mkEl('td','mono nowrap','#'+r.task));
    tr.appendChild(mkEl('td','nowrap',r.category||'-'));
    tr.appendChild(mkEl('td','mono nowrap',r.dur));
    var tdp=document.createElement('td');
    if(r.path){
      var a=document.createElement('a');
      a.className='path'; a.href=r.href||'#'; a.title=r.path;
      a.textContent=r.path||r.short;
      a.setAttribute('data-title','任务 #'+r.task+(r.category? ' \u00b7 '+r.category : ''));
      a.setAttribute('data-path',r.path||'');
      tdp.appendChild(a);
    }else{
      tdp.className='muted'; tdp.textContent='—';
    }
    tr.appendChild(tdp);
    var tdr=document.createElement('td');
    tdr.className='nowrap';
    var sp=document.createElement('span');
    if(r.ok){ sp.className='pill idle'; sp.textContent='完成'; }
    else { sp.className='pill warn'; sp.textContent='失败'; sp.title=r.error||''; }
    tdr.appendChild(sp); tr.appendChild(tdr);
    return tr;
  }

  function draw(){
    var p=Math.min(Math.max(1,page),pageCount()); page=p;
    var frag=document.createDocumentFragment();
    var s=(p-1)*size, e=Math.min(s+size, view.length);
    for(var i=s;i<e;i++){ frag.appendChild(build(view[i])); }
    tbody.innerHTML='';
    if(!view.length){
      var tr=document.createElement('tr');
      var td=mkEl('td','muted center', hasFilter()? '没有匹配的记录，试试换个关键词或清空筛选' : '这天没有完成记录');
      td.colSpan=7; td.style.padding='26px'; td.style.textAlign='center';
      tr.appendChild(td); frag.appendChild(tr);
    }else{
      tbody.appendChild(frag);
    }
    pinfo.textContent=p+' / '+pageCount();
    prev.disabled=(p<=1); next.disabled=(p>=pageCount());
    try{ localStorage.setItem(KEYS,String(size)); localStorage.setItem(KEYP,String(p)); }catch(e){}
  }

  chips.forEach(function(c){
    c.addEventListener('click', function(){ sel=c.getAttribute('data-day'); page=1; applyFilter(); draw(); });
  });
  fdate.addEventListener('change', function(){
    var v=this.value;
    if(!v) sel='all';
    else if(v===dayStr(0)) sel='today';
    else if(v===dayStr(-1)) sel='yesterday';
    else sel=v;
    page=1; applyFilter(); draw();
    this.blur();
  });
  psize.addEventListener('change',function(){ size=parseInt(this.value,10)||10; page=1; draw(); this.blur(); });
  prev.addEventListener('click',function(){ page--; draw(); });
  next.addEventListener('click',function(){ page++; draw(); });
  applyFilter();
  draw();
})();
"""


def render(machines, folder, now, aliases=None, nas_root="", stats=None, kind="video"):
    aliases = aliases or {}
    stats = stats or {}
    image_names = load_image_machines(folder)
    is_img = (kind == "image")
    page_title = "图片生成中台" if is_img else "视频生成中台"
    other_href = VIDEO_PAGE if is_img else IMAGE_PAGE
    other_name = "视频生成中台" if is_img else "图片生成中台"
    rows = build_rows(machines, now, aliases, kind=kind, image_names=image_names)
    total = len(rows)
    running = sum(1 for r in rows if r["cls"] == "run")
    idle = sum(1 for r in rows if r["cls"] == "idle")
    offline = sum(1 for r in rows if r["cls"] == "off")
    done_today = sum(r["done"] for r in rows)
    failed_today = sum(r["failed"] for r in rows)

    parts = []
    parts.append("<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'>")
    parts.append("<title>%s</title><style>%s</style></head><body><div class='wrap'>"
                 % (page_title, CSS))
    parts.append("<header><div><h1>%s</h1>" % page_title)
    parts.append("<div class='sub'>共 %d 台接入 · 数据来自各机器心跳（每台 10 秒一次）</div></div>" % total)
    parts.append("<div class='hd-right'><div class='sub'>更新于 %s · 每 %d 秒自动刷新</div>"
                 "<button class='btn-sum' type='button' id='btn-sum'>%s</button></div></header>"
                 % (fmt_clock(now), REFRESH_SECONDS, "图片汇总" if is_img else "生产汇总"))
    # 顶部页签：两个页面互相跳
    _self = IMAGE_PAGE if is_img else VIDEO_PAGE
    parts.append("<div class='nav'><a class='on' href='%s'>%s</a>"
                 "<a href='%s'>%s</a></div>"
                 % (esc(_self), "图片" if is_img else "视频",
                    esc(other_href), "视频" if is_img else "图片"))

    def num_or_dash(v):
        return ("<div class='v unknown'>—</div>" if v is None
                else "<div class='v'>%d<span class='u'>条</span></div>" % int(v))

    def card(cls, label, value, sub, tip=""):
        return ("<div class='card %s' title='%s'><div class='k'>%s</div>%s"
                "<div class='sub' style='margin-top:6px'>%s</div></div>"
                % (cls, esc(tip), esc(label), num_or_dash(value), esc(sub)))

    pending = stats.get("pending")
    processing = stats.get("processing")
    completed = stats.get("completed")
    cloud_total = stats.get("total")
    note = stats.get("note") or "未知"
    exact = bool(stats.get("exact"))
    total_sub = ("含处理中 %d" % processing) if processing is not None else "待处理+处理中+已处理"

    def card_raw(cls, label, value_html, sub, tip=""):
        return ("<div class='card %s' title='%s'><div class='k'>%s</div><div class='v'>%s</div>"
                "<div class='sub' style='margin-top:6px'>%s</div></div>"
                % (cls, esc(tip), esc(label), value_html, esc(sub)))

    if is_img:
        # 云端还没有类型维度，拿不到"图片待处理"，所以这一页只统计我们自己的产出
        _all = [e for e in load_all_records(folder).values() if is_image_ev(e)]
        _today = time.strftime("%Y-%m-%d", time.localtime(now))

        def _day(e):
            try:
                return time.strftime("%Y-%m-%d", time.localtime(float(e.get("at") or 0)))
            except (TypeError, ValueError):
                return ""

        _t = [e for e in _all if _day(e) == _today]
        _ok_t = [e for e in _t if e.get("ok")]
        _bad_t = [e for e in _t if not e.get("ok")]
        _ok_a = [e for e in _all if e.get("ok")]
        _avg = (sum(float(e.get("seconds") or 0) for e in _ok_t) / len(_ok_t)) if _ok_t else 0
        parts.append("<div class='cards'>")
        parts.append(card_raw("wait", "今日产出", "%d<span class='u'>张</span>" % len(_ok_t),
                              "今日成功出图", "今天所有图片机成功出图的张数"))
        parts.append(card_raw("ok", "累计产出", "%d<span class='u'>张</span>" % len(_ok_a),
                              "历史全部", "所有图片机累计成功出图的张数"))
        parts.append(card_raw("bad", "失败数", "%d<span class='u'>条</span>" % len(_bad_t),
                              "今日各机上报", "今天图片任务失败的条数"))
        parts.append(card_raw("total", "平均耗时", fmt_dur(_avg),
                              "今日成功任务", "今天成功出图任务的平均用时"))
        parts.append("</div>")
    else:
        parts.append("<div class='cards'>")
        parts.append(card("wait", "待处理", pending,
                      ("云端 PENDING" if exact else note),
                      "云端还没被任何机器领走的条数"))
        parts.append(card("ok", "已处理", completed, "云端 COMPLETED",
                          "云端已完成的任务总数"))
        parts.append(card("bad", "失败数", failed_today, "今日各机上报",
                          "各机器心跳里上报的今日失败条数（云端接口没有失败字段）"))
        parts.append(card("total", "总数", cloud_total, total_sub,
                          "云端任务总数 = 待处理 + 处理中 + 已处理"))
        parts.append("</div>")

    # ---------------- 机器状态 ----------------
    parts.append("<div class='panel'><h2>机器状态"
                 "<span class='hint'>运行中 %d · 待机 %d · 离线 %d ｜ 备注在「%s」里改</span></h2>"
                 % (running, idle, offline, esc(ALIAS_FILE)))
    if not rows:
        parts.append("<div class='empty'>还没有机器上报心跳。<br>"
                     "确认机器已安装并启动接单程序，心跳目录：%s</div>" % esc(folder))
    else:
        parts.append("<table><thead><tr><th>实例</th><th>状态</th><th>当前任务</th>"
                     "<th>已用时</th><th>单条耗时</th><th>GPU</th><th>今日</th></tr></thead><tbody>")
        for r in rows:
            parts.append("<tr>")
            if r["alias"]:
                parts.append("<td><div class='alias'>%s</div><div class='idname'>%s</div></td>"
                             % (esc(r["alias"]), esc(r["instance"])))
            else:
                parts.append("<td><div class='name' title='最后心跳 %s'>%s</div></td>"
                             % (esc(fmt_ago(r["age"])), esc(r["instance"])))
            parts.append("<td><span class='pill %s'><i class='dot'></i>%s</span></td>" % (r["cls"], r["label"]))
            if r["cls"] == "run":
                task_txt = "任务 #%s" % esc(r["task_id"])
                if r["category"]:
                    task_txt += " <span class='tag'>%s</span>" % esc(r["category"])
                prompt = esc(r["prompt"])
                parts.append("<td class='task'>%s<div class='prompt' title='%s'>%s</div></td>"
                             % (task_txt, prompt, prompt or "&nbsp;"))
            elif r["cls"] == "off":
                parts.append("<td class='muted'>—</td>")
            else:
                parts.append("<td class='muted'>等任务中</td>")

            if r["cls"] == "run":
                parts.append("<td class='mono' data-start='%s'>%s</td>" % (r["started"], fmt_dur(r["elapsed"])))
            else:
                parts.append("<td class='muted'>—</td>")

            if r["last_seconds"]:
                parts.append("<td class='mono'>%s<div class='sub'>#%s · %s</div></td>"
                             % (fmt_dur(r["last_seconds"]), esc(r["last_task"]), esc(fmt_ago(now - r["last_at"]))))
            else:
                parts.append("<td class='muted'>—</td>")

            if r["vram"]:
                util = "GPU %s%%" % r["gpu_util"] if r["gpu_util"] is not None else "GPU -"
                parts.append("<td class='mono'>%s<div class='sub'>%s</div>"
                             "<div class='bar'><i style='width:%d%%'></i></div></td>"
                             % (util, esc(r["vram"]), min(100, r["vram_pct"])))
            else:
                parts.append("<td class='muted'>—</td>")

            parts.append("<td class='mono'>%d</td>" % r["done"])
            parts.append("</tr>")
        parts.append("</tbody></table>")
    parts.append("</div>")

    # ---------------- 生产汇总（顶部按钮 → 弹窗） ----------------
    cats = build_cat_stats(folder, kind=kind)
    parts.append("<script id='cat-data' type='application/json'>%s</script>"
                 % json.dumps(cats, ensure_ascii=False).replace("</", "<\\/"))
    parts.append(
        "<div class='smask' id='smask'><div class='sbox' role='dialog' aria-modal='true'>"
        "<div class='shead'><h3>生产汇总</h3><span class='hint' id='ssub'></span>"
        "<button class='sclose' type='button' id='sclose' title='关闭（Esc）'>&times;</button></div>"
        "<div class='sbar'>"
        "<button class='chip on' type='button' data-daysel='today'>今天</button>"
        "<button class='chip' type='button' data-daysel='yesterday'>昨天</button>"
        "<button class='chip' type='button' data-daysel='all'>全部</button>"
        "<span class='sep'></span>"
        "<input type='date' id='sdate' title='按日期查看'>"
        "</div>"
        "<div class='skpi' id='skpi'></div>"
        "<div class='sbody'><table class='cat'><thead><tr><th>分类</th>"
        "<th style='width:32%'>占比</th><th>条数</th><th>成功</th><th>失败</th>"
        "<th>平均耗时</th></tr></thead><tbody id='cat-body'></tbody></table></div>"
        "<div class='sfoot'>数字来自全部完成记录，不受「最近完成」分页限制；"
        "平均耗时只统计成功的任务（失败重试会把均值拉飞）。Esc 或点空白处关闭。</div>"
        "</div></div>")

    # ---------------- 最近完成 ----------------
    recent = build_recent(machines, now, aliases, nas_root, folder=folder,
                          kind=kind, image_names=image_names)
    dbar = ("<div class='dbar'>"
            "<span class='qbox'><input type='text' id='q' autocomplete='off' "
            "placeholder='搜索 机器 / 分类 / 任务 / 文件名'>"
            "<button class='qclr' type='button' id='qclr' title='清空'>\u00d7</button></span>"
            "<span class='sep'></span>"
            "<button class='chip on' type='button' data-day='all'>全部</button>"
            "<button class='chip' type='button' data-day='today'>今天</button>"
            "<button class='chip' type='button' data-day='yesterday'>昨天</button>"
            "<span class='sep'></span>"
            "<input type='date' id='fdate' title='按日期筛选'>"
            "<button class='chip' type='button' id='fclear' style='display:none'>清除筛选</button>"
            "<span id='fsum'></span>"
            "</div>") if recent else ""
    parts.append("<div class='panel'><h2><div>最近完成"
                 "<span class='hint' style='margin-left:8px'>共 <b id='ptotal'>%d</b> 条</span></div>"
                 "%s</h2>" % (len(recent), dbar))
    if not recent:
        parts.append("<div class='empty'>暂无记录</div>")
    else:
        parts.append("<table class='recent'><thead><tr><th>时间</th>"
                     "<th class='fth' data-f='machine'>机器<button class='fbtn' type='button' "
                     "title='筛选机器'><svg viewBox='0 0 10 10' width='9' height='9' aria-hidden='true'><path d='M1 2h8L6 5.6V9L4 7.7V5.6z' fill='currentColor'/></svg></button></th>"
                     "<th>任务</th>"
                     "<th class='fth' data-f='category'>分类<button class='fbtn' type='button' "
                     "title='筛选分类'><svg viewBox='0 0 10 10' width='9' height='9' aria-hidden='true'><path d='M1 2h8L6 5.6V9L4 7.7V5.6z' fill='currentColor'/></svg></button></th>"
                     "<th>耗时</th><th>NAS 路径</th>"
                     "<th class='fth' data-f='ok'>结果<button class='fbtn' type='button' "
                     "title='筛选结果'><svg viewBox='0 0 10 10' width='9' height='9' aria-hidden='true'><path d='M1 2h8L6 5.6V9L4 7.7V5.6z' fill='currentColor'/></svg></button></th></tr></thead>"
                     "<tbody id='recent-body'></tbody></table>")
        parts.append("<div class='pager'>")
        parts.append("<span>每页</span><select id='psize'>"
                     "<option value='10'>10 条</option><option value='50'>50 条</option>"
                     "<option value='100'>100 条</option></select>")
        parts.append("<span class='spacer'></span>")
        parts.append("<button id='prev' type='button'>上一页</button>")
        parts.append("<span class='pinfo' id='pinfo'>1 / 1</span>")
        parts.append("<button id='next' type='button'>下一页</button>")
        parts.append("</div>")

        data = []
        for ev in recent:
            full = ev.get("full_path") or ""
            at_raw = float(ev.get("at") or 0)
            data.append({
                "at": fmt_clock(at_raw),
                "t": fmt_clock(at_raw),
                "d": time.strftime("%Y-%m-%d", time.localtime(at_raw)) if at_raw else "",
                "sec": int(round(float(ev.get("seconds") or 0))),
                "machine": ev.get("alias") or ev.get("instance") or "-",
                "task": ev.get("task_id"),
                "category": ev.get("category") or "",
                "dur": fmt_dur(ev.get("seconds") or 0),
                "path": full,
                "short": ev.get("rel_path") or full,
                "href": file_href(full),
                "ok": bool(ev.get("ok")),
                "error": ev.get("error") or "",
            })
        payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
        parts.append("<script id='recent-data' type='application/json'>%s</script>" % payload)
    parts.append("</div>")

    parts.append("<footer>心跳目录：%s<br>"
                 "待处理 = 云端 PENDING（已提交、还没被机器领走）；已处理 = COMPLETED；"
                 "总数 = 待处理 + 处理中 + 已处理。前两项来自云端统计接口，取不到时显示 —。<br>"
                 "失败数 = 各机器心跳上报的今日失败条数（云端统计接口没有失败字段）。<br>"
                 "单条耗时 = 该机器最近一条任务的生成耗时（首次启动会明显偏长，属正常）。</footer>" % esc(folder))
    parts.append("<script>var REFRESH_MS=%d;%s</script></div></body></html>" % (REFRESH_SECONDS * 1000, JS))
    return "".join(parts)


# ---------------------------------------------------------------- 本机兜底
# 场景：本机的 worker 还是老版本（不写心跳），或者心跳文件丢了。
# 看板机自己就有 worker 日志，直接从日志推算一台的状态，省得看板空着。
LOG_CLAIM = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) .*?>>> 领取任务 id=(\d+) 分类=(\S*) 提示词=(.*)$")
LOG_DONE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) .*?\[回调成功\] taskId=(\d+)(?: videoUrl=(.*))?$")
LOG_FAIL = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) .*?\[任务失败\] id=(\d+)")
LOG_STALE = 180
LOG_HEAD = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) ")


def _parse_ts(s):
    try:
        return time.mktime(time.strptime(s, "%Y-%m-%d %H:%M:%S"))
    except Exception:
        return None


def _tail(path, size=1200 * 1024):
    try:
        total = os.path.getsize(path)
        with open(path, "rb") as f:
            if total > size:
                f.seek(total - size)
            return f.read().decode("utf-8", "ignore").splitlines()
    except Exception:
        return []


def _gpu():
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total",
             "--format=csv,noheader,nounits"],
            timeout=4, creationflags=0x08000000 if os.name == "nt" else 0,
        ).decode("utf-8", "ignore").strip().splitlines()[0]
        util, used, total = [x.strip() for x in out.split(",")]
        return {"util": int(float(util)), "vram_used": int(float(used)),
                "vram_total": int(float(total))}
    except Exception:
        return None


def _comfy_alive():
    try:
        import urllib.request
        with urllib.request.urlopen("http://127.0.0.1:8188/system_stats", timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def _local_record(worker_dir, now):
    log_path = os.path.join(worker_dir, "logs", "comfy_video_worker.log")
    if not os.path.isfile(log_path):
        return None
    lines = _tail(log_path)
    if not lines:
        return None

    try:
        with open(os.path.join(worker_dir, "config.json"), "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        cfg = {}
    instance = (((cfg.get("runtime") or {}).get("instance_name")) or "").strip() or socket.gethostname()

    today = time.strftime("%Y-%m-%d")
    done_today = failed_today = 0
    events = []
    last_claim = None          # (ts, id, category, prompt)
    last_ts = None
    claim_ts = {}              # task_id -> 领取时间，用来算耗时

    for ln in lines:
        head = LOG_HEAD.match(ln)
        if head:                       # 任何一行都算「还活着」，不只领单/收尾
            ts = _parse_ts(head.group(1))
            if ts:
                last_ts = ts if last_ts is None else max(last_ts, ts)
        m = LOG_CLAIM.match(ln)
        if m:
            ts = _parse_ts(m.group(1))
            last_claim = (ts, m.group(2), m.group(3), m.group(4).strip())
            claim_ts[m.group(2)] = ts
            continue
        m = LOG_DONE.match(ln)
        if m:
            ts = _parse_ts(m.group(1))
            if m.group(1).startswith(today):
                done_today += 1
            st = claim_ts.get(m.group(2))
            url = (m.group(3) or "").strip().strip('"')
            events.append({"task_id": int(m.group(2)), "ok": True, "at": ts or 0,
                           "category": "", "seconds": (ts - st) if (ts and st) else 0,
                           "file": os.path.basename(url) if url else "",
                           "path": url, "error": ""})
            continue
        m = LOG_FAIL.match(ln)
        if m:
            ts = _parse_ts(m.group(1))
            if m.group(1).startswith(today):
                failed_today += 1
            st = claim_ts.get(m.group(2))
            events.append({"task_id": int(m.group(2)), "ok": False, "at": ts or 0,
                           "category": "", "seconds": (ts - st) if (ts and st) else 0,
                           "file": "", "path": "", "error": ln.strip()[-80:]})

    if last_ts is None:
        try:
            last_ts = os.path.getmtime(log_path)
        except OSError:
            last_ts = now

    # 最后一次领取的任务是否已经收尾
    state = "idle"
    task_id = category = None
    prompt = ""
    started = None
    if last_claim:
        cts, cid, ccat, cprompt = last_claim
        finished = any(e["task_id"] == int(cid) for e in events if e["at"] and cts and e["at"] >= cts - 2)
        if not finished:
            state = "working"
            task_id, category, prompt, started = int(cid), ccat, cprompt, cts

    # 顺手把「完成事件」补上分类名，便于最近完成表显示
    claims = {}
    for ln in lines:
        m = LOG_CLAIM.match(ln)
        if m:
            claims[m.group(2)] = m.group(3)
    for e in events:
        e["category"] = claims.get(str(e["task_id"]), "")

    return {
        "instance": instance,
        "status": state,
        "task_id": task_id,
        "category": category,
        "prompt": prompt,
        "started_at": started,
        "updated_at": last_ts,
        "pid": None,
        "comfy": _comfy_alive() if now - last_ts < LOG_STALE else None,
        "done_today": done_today,
        "failed_today": failed_today,
        "gpu": _gpu() if now - last_ts < LOG_STALE else None,
        "recent": events[-RECENT_LIMIT:],
        "uptime": 0,
        "source": "log",
    }


# ---------------------------------------------------------------- 飞书通知
# 只在跑看板的那台机器上发（dashboard_enabled=true），避免多台重复推送。
NOTIFY_STATE = "notify_state.json"


def load_notify_cfg():
    cfg = load_config().get("notify") or {}
    return cfg if isinstance(cfg, dict) else {}


def feishu_send(url, text):
    """发一条文本消息。失败只打印，不抛异常，别把看板搞挂。"""
    body = json.dumps({"msg_type": "text", "content": {"text": text}},
                      ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            raw = r.read().decode("utf-8", "ignore")
    except Exception as e:
        print("[notify] 飞书发送异常：%s" % e)
        return False
    try:
        data = json.loads(raw) if raw.strip().startswith("{") else {}
    except Exception:
        data = {}
    code = data.get("code", data.get("StatusCode", 0))
    if code not in (0, None):
        print("[notify] 飞书返回失败：%s" % raw[:200])
        return False
    return True


def _dur_text(sec):
    sec = int(round(sec or 0))
    h, m, s = sec // 3600, (sec % 3600) // 60, sec % 60
    return ("%d:%02d:%02d" % (h, m, s)) if h else ("%d:%02d" % (m, s))


def _daily_text(day, cats, machines, stats):
    tot = sum(v["n"] for v in cats.values())
    ok = sum(v["ok"] for v in cats.values())
    fail = tot - ok
    sec_sum = sum(v["avg"] * v["n"] for v in cats.values())
    fail_ct = sum(v["fail"] for v in cats.values())
    lines = ["📊 视频生成日报 · %s" % day,
             "总计 %d 条 ｜ 成功 %d ｜ 失败 %d" % (tot, ok, fail)]
    if tot:
        lines.append("平均单条 %s ｜ 成功率 %.1f%%"
                     % (_dur_text(sec_sum / tot), ok * 100.0 / tot))
    # 分类新旧命名并存（"萌宠类-真实宠物" 与 "04_真实萌宠趣味玩耍"），
    # 日报按主类汇总，只列大头，明细留给看板。
    grp = {}
    for name, v in cats.items():
        if re.match(r"^\d+_", name):
            head = "早期编号分类"
        else:
            head = name.split("-")[0] if "-" in name else name
        g = grp.setdefault(head, [0, 0, 0.0, 0])
        g[0] += v["n"]
        g[1] += v["fail"]
        g[2] += v["avg"] * v["ok"]
        g[3] += v["ok"]
    rows = sorted(grp.items(), key=lambda kv: -kv[1][0])
    lines.append("")
    lines.append("【分类产量】")
    for head, g in rows[:10]:
        avg = ("  均 %s" % _dur_text(g[2] / g[3])) if g[3] else ""
        bad = ("  失败 %d" % g[1]) if g[1] else ""
        lines.append("· %s  %d 条%s%s" % (head, g[0], avg, bad))
    if len(rows) > 10:
        rest = sum(g[0] for _, g in rows[10:])
        lines.append("· 其他 %d 类  %d 条" % (len(rows) - 10, rest))
    if fail_ct:
        lines.append("")
        lines.append("失败合计 %d 条，明细见看板。" % fail_ct)
    if stats:
        p, c = stats.get("pending"), stats.get("completed")
        if p is not None or c is not None:
            lines.append("")
            lines.append("云端：待处理 %s ｜ 已完成 %s" % (p if p is not None else "—",
                                                     c if c is not None else "—"))
    return "\n".join(lines)


def _fail_text(items, aliases):
    lines = ["⚠️ 生成失败 %d 条" % len(items)]
    for ev in items[:8]:
        inst = ev.get("instance") or "-"
        name = (aliases.get(inst) or "").strip() or inst
        cat = (ev.get("category") or "").strip() or "未分类"
        when = time.strftime("%H:%M", time.localtime(float(ev.get("at") or 0)))
        err = (ev.get("error") or "").strip()[:60]
        lines.append("· %s ｜ #%s %s ｜ %s%s"
                     % (name, ev.get("task_id"), cat, when, ("｜" + err) if err else ""))
    if len(items) > 8:
        lines.append("…另有 %d 条，看板可查" % (len(items) - 8))
    return "\n".join(lines)


def _ok_text(ev, aliases):
    inst = ev.get("instance") or "-"
    name = (aliases.get(inst) or "").strip() or inst
    cat = (ev.get("category") or "").strip() or "未分类"
    return "✅ %s ｜ #%s %s ｜ %s" % (name, ev.get("task_id"), cat,
                                    _dur_text(float(ev.get("seconds") or 0)))


def notify_once(folder, now, machines=None, stats=None):
    """新完成/新失败 → 推送。首次运行只建基线，不倒灌历史。"""
    cfg = load_notify_cfg()
    if not cfg.get("enabled"):
        return
    url = (cfg.get("feishu_webhook") or "").strip()
    if not url.startswith("http"):
        return

    state_dir = os.path.join(BASE_DIR, "state")
    state_path = os.path.join(state_dir, NOTIFY_STATE)
    st = {"sent": [], "last_daily": ""}
    try:
        with open(state_path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            st.update(loaded)
    except Exception:
        pass
    sent = set(str(x) for x in (st.get("sent") or []))

    recs = load_all_records(folder)
    if not recs:
        return
    keys = {"%s|%s" % (inst, tid): ev for (inst, tid), ev in recs.items()}

    # 第一次运行：把现有记录全部记成已发，只发送之后的新记录
    if not os.path.exists(state_path):
        st["sent"] = list(keys)[-2000:]
        try:
            os.makedirs(state_dir, exist_ok=True)
            with open(state_path, "w", encoding="utf-8") as f:
                json.dump(st, f, ensure_ascii=False)
        except Exception:
            pass
        print("[notify] 首次运行，已建立基线 %d 条，不推送历史" % len(keys))
        return

    aliases = load_aliases(folder)
    new_fail = [(k, ev) for k, ev in keys.items() if k not in sent and not ev.get("ok")]
    new_ok = [(k, ev) for k, ev in keys.items() if k not in sent and ev.get("ok")]
    new_ok.sort(key=lambda kv: float(kv[1].get("at") or 0))
    new_fail.sort(key=lambda kv: float(kv[1].get("at") or 0))

    pushed = False
    if new_fail and cfg.get("fail_alert", True):
        if feishu_send(url, _fail_text([ev for _, ev in new_fail], aliases)):
            sent.update(k for k, _ in new_fail)
            pushed = True

    if new_ok and cfg.get("per_task"):
        for k, ev in new_ok[-10:]:
            if feishu_send(url, _ok_text(ev, aliases)):
                sent.add(k)
                pushed = True

    daily_at = (cfg.get("daily_at") or "").strip()
    if daily_at:
        today = time.strftime("%Y-%m-%d", time.localtime(now))
        try:
            hh, mm = [int(x) for x in daily_at.split(":")[:2]]
        except ValueError:
            hh, mm = 20, 0
        due = time.localtime(now)
        if (due.tm_hour, due.tm_min) >= (hh, mm) and st.get("last_daily") != today:
            cats = build_cat_stats(folder).get("days", {}).get(today) or {}
            if cats:
                if feishu_send(url, _daily_text(today, cats, machines, stats)):
                    st["last_daily"] = today
                    pushed = True

    st["sent"] = list(sent)[-2000:]
    try:
        os.makedirs(state_dir, exist_ok=True)
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
    except Exception:
        pass
    if pushed:
        print("[notify] 已推送飞书消息")


def write_once(folder, out_path, fallback_dir=None, kind="video", shared=None, notify=True):
    now = time.time()
    aliases = load_aliases(folder)
    nas_root = load_nas_root()
    shared = shared if shared is not None else {}
    if shared.get("machines") is not None:
        machines = shared["machines"]
        stats = shared["stats"]
        doc = render(machines, folder, now, aliases, nas_root, stats, kind=kind)
        tmp = out_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(doc)
        os.replace(tmp, out_path)
        return len(machines)
    machines = read_heartbeats(os.path.join(folder, "heartbeat"))
    if fallback_dir:
        try:
            rec = _local_record(fallback_dir, now)
        except Exception:
            rec = None
        if rec:
            fresh = any(
                m.get("instance") == rec["instance"]
                and (now - float(m.get("updated_at") or 0)) < ONLINE_SECONDS
                for m in machines
            )
            if not fresh:
                machines = [m for m in machines if m.get("instance") != rec["instance"]] + [rec]
    stats = {"pending": None, "processing": None, "completed": None, "total": None,
             "note": "未知", "exact": False}
    try:
        stats = fetch_stats(machines, now)
    except Exception as e:
        stats["note"] = "统计失败：%s" % str(e)[:40]
    shared["machines"] = machines
    shared["stats"] = stats
    doc = render(machines, folder, now, aliases, nas_root, stats, kind=kind)
    tmp = out_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(doc)
    os.replace(tmp, out_path)
    # 只有正式跑看板时才推送；--dir 测试模式不推，免得刷群
    if fallback_dir is not None and notify:
        try:
            notify_once(folder, now, machines, stats)
        except Exception as e:
            print("[notify] 跳过：%s" % e)
    return len(machines)


def is_fresh(out_path, window):
    """多台机器同时跑看板时，谁发现文件还新就别重复写，避免互相覆盖。"""
    try:
        age = time.time() - os.path.getmtime(out_path)
        return 0 <= age < window
    except OSError:
        return False


def main():
    ap = argparse.ArgumentParser(description="视频生成中台看板")
    ap.add_argument("--dir", default=None, help="心跳根目录（默认读 config.json）")
    ap.add_argument("--out", default=None, help="输出 HTML 路径")
    ap.add_argument("--loop", type=int, default=0, help="常驻模式，每 N 秒重写一次")
    args = ap.parse_args()

    folder = args.dir or load_monitor_dir()
    out_path = args.out or os.path.join(folder, "看板.html")
    # 只有用默认目录（真跑看板）时才启用本机日志兜底；--dir 测试模式不掺和
    fallback = None if args.dir else BASE_DIR
    try:
        os.makedirs(folder, exist_ok=True)
    except Exception as e:
        print("心跳目录不可用：%s (%s)" % (folder, e))
        return 1

    out_img = os.path.join(os.path.dirname(out_path) or ".", IMAGE_PAGE)

    def _round():
        shared = {}
        n = write_once(folder, out_path, fallback, kind="video", shared=shared)
        write_once(folder, out_img, fallback, kind="image", shared=shared, notify=False)
        return n

    if args.loop and args.loop > 0:
        print("看板生成中：%s + %s，每 %d 秒刷新"
              % (out_path, os.path.basename(out_img), args.loop))
        window = max(5, int(args.loop) - 3)
        while True:
            try:
                if is_fresh(out_path, window) and is_fresh(out_img, window):
                    time.sleep(3)
                    continue
                n = _round()
                print("[%s] 已更新，%d 台在线数据" % (time.strftime("%H:%M:%S"), n))
            except Exception as e:
                print("[%s] 生成失败：%s" % (time.strftime("%H:%M:%S"), e))
            time.sleep(max(5, args.loop))
    else:
        n = _round()
        print("已生成：%s 和 %s（%d 台）" % (out_path, out_img, n))
    return 0


if __name__ == "__main__":
    sys.exit(main())

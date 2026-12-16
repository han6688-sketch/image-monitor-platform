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


def build_rows(machines, now, aliases=None):
    aliases = aliases or {}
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


def build_recent(machines, now, aliases=None, nas_root="", limit=RECENT_LIMIT, folder=""):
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

    events.sort(key=lambda e: float(e.get("at") or 0), reverse=True)
    return events[:limit]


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
.dbar .sep{width:1px;height:15px;background:var(--line);margin:0 2px}
.dbar .chip{border:1px solid var(--line);background:#fff;border-radius:999px;padding:3px 10px;
  font:inherit;font-size:12px;color:var(--text);cursor:pointer;line-height:1.5}
.dbar .chip:hover{border-color:#c9d2e0}
.dbar .chip.on{background:var(--runbg);border-color:#bfd3f7;color:var(--run);font-weight:600}
.dbar input[type=date]{border:1px solid var(--line);border-radius:8px;padding:2px 8px;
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
@media (max-width:860px){.cards{grid-template-columns:repeat(2,1fr)}.prompt{max-width:160px}.path{font-size:11.5px}}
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
    if(vidOpen()) return;
    var ae=document.activeElement;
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
    view = d ? rows.filter(function(r){ return r.d===d; }) : rows.slice();
    fdate.value = d || '';
    chips.forEach(function(c){ c.classList.toggle('on', c.getAttribute('data-day')===sel); });
    var okN=0,badN=0,sum=0,cnt=0;
    view.forEach(function(r){ if(r.ok){okN++;}else{badN++;} if(r.sec>0){sum+=r.sec;cnt++;} });
    fsum.textContent = d ? ('成功 '+okN+' · 失败 '+badN+(cnt? ' · 平均 '+fmtSec(sum/cnt) : '')) : '';
    ptotal.textContent=view.length;
    try{ localStorage.setItem(KEYD,sel); }catch(e){}
  }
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
      var td=mkEl('td','muted center','这天没有完成记录');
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


def render(machines, folder, now, aliases=None, nas_root="", stats=None):
    aliases = aliases or {}
    stats = stats or {}
    rows = build_rows(machines, now, aliases)
    total = len(rows)
    running = sum(1 for r in rows if r["cls"] == "run")
    idle = sum(1 for r in rows if r["cls"] == "idle")
    offline = sum(1 for r in rows if r["cls"] == "off")
    done_today = sum(r["done"] for r in rows)
    failed_today = sum(r["failed"] for r in rows)

    parts = []
    parts.append("<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'>")
    parts.append("<title>视频生成中台</title><style>%s</style></head><body><div class='wrap'>" % CSS)
    parts.append("<header><div><h1>视频生成中台</h1>")
    parts.append("<div class='sub'>共 %d 台接入 · 数据来自各机器心跳（每台 10 秒一次）</div></div>" % total)
    parts.append("<div class='sub'>更新于 %s · 每 %d 秒自动刷新</div></header>" % (fmt_clock(now), REFRESH_SECONDS))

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

    # ---------------- 最近完成 ----------------
    recent = build_recent(machines, now, aliases, nas_root, folder=folder)
    dbar = ("<div class='dbar'>"
            "<button class='chip on' type='button' data-day='all'>全部</button>"
            "<button class='chip' type='button' data-day='today'>今天</button>"
            "<button class='chip' type='button' data-day='yesterday'>昨天</button>"
            "<span class='sep'></span>"
            "<input type='date' id='fdate' title='按日期筛选'>"
            "<span id='fsum'></span>"
            "</div>") if recent else ""
    parts.append("<div class='panel'><h2><div>最近完成"
                 "<span class='hint' style='margin-left:8px'>共 <b id='ptotal'>%d</b> 条</span></div>"
                 "%s</h2>" % (len(recent), dbar))
    if not recent:
        parts.append("<div class='empty'>暂无记录</div>")
    else:
        parts.append("<table class='recent'><thead><tr><th>时间</th><th>机器</th><th>任务</th>"
                     "<th>分类</th><th>耗时</th><th>NAS 路径</th><th>结果</th></tr></thead>"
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


def write_once(folder, out_path, fallback_dir=None):
    now = time.time()
    aliases = load_aliases(folder)
    nas_root = load_nas_root()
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
    doc = render(machines, folder, now, aliases, nas_root, stats)
    tmp = out_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(doc)
    os.replace(tmp, out_path)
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

    if args.loop and args.loop > 0:
        print("看板生成中：%s -> %s，每 %d 秒刷新" % (folder, out_path, args.loop))
        window = max(5, int(args.loop) - 3)
        while True:
            try:
                if is_fresh(out_path, window):
                    time.sleep(3)
                    continue
                n = write_once(folder, out_path, fallback)
                print("[%s] 已更新，%d 台在线数据" % (time.strftime("%H:%M:%S"), n))
            except Exception as e:
                print("[%s] 生成失败：%s" % (time.strftime("%H:%M:%S"), e))
            time.sleep(max(5, args.loop))
    else:
        n = write_once(folder, out_path, fallback)
        print("已生成：%s（%d 台）" % (out_path, n))
    return 0


if __name__ == "__main__":
    sys.exit(main())

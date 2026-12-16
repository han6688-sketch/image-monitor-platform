# -*- coding: utf-8 -*-
"""把图片机的出片根目录改成新的 NAS 目录（v2：全盘扫描 + 宽松匹配 + 日志上报）。

在每台图片机上双击「改根目录.bat」运行。
结果会写到 NAS 共享目录的 诊断\\改路径日志\\<机器名>.txt，方便管理员远程排查。
"""
import json
import os
import re
import shutil
import socket
import sys
import time

NEW = r"\\192.168.202.11\设计素材交付专用\素材Agent\元素库\图片区"
OLD_SIGN = "1A新一代"          # 只要路径里含这个标记就算旧根目录
CFG_NAMES = ("config.json", "img_config.json", "img_config.local.json")
LOG_DIR = r"\\192.168.202.11\设计素材交付专用\素材Agent\_监控\诊断\改路径日志"
HOST = socket.gethostname()
_log = []


def log(msg):
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    _log.append(line)
    try:
        print(line)
    except Exception:
        pass


def flush_log():
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        p = os.path.join(LOG_DIR, HOST + ".txt")
        with open(p, "a", encoding="utf-8") as f:
            f.write("===== %s =====\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
            f.write("\n".join(_log) + "\n")
        log("日志已上报: " + p)
    except Exception as e:
        log("日志上报失败（不影响改路径）: %s" % e)


def is_old(v):
    return isinstance(v, str) and OLD_SIGN in v and "home" in v.lower()


def replace_old(v):
    """把整条旧根路径换成新根路径，保留后面的分类/文件名。"""
    if not is_old(v):
        return v, False
    m = re.search(r"^\\\\192\.168\.202\.11\\home\\[^\\]+\\[^\\]+(.*)$", v)
    if m:
        return NEW + m.group(1), True
    # 兜底：按 1A新一代 之前截断
    idx = v.find(OLD_SIGN)
    if idx > 0:
        cut = v.rfind("\\", 0, idx)
        if cut > 0:
            return NEW + v[cut:], True
    return NEW, True


def find_worker_dirs():
    """扫描所有盘符下的 comfy-worker 目录。"""
    found = []
    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        for name in ("comfy-worker", "comfy-worker-master"):
            p = letter + ":\\" + name
            if os.path.isdir(p) and p.lower() not in [x.lower() for x in found]:
                found.append(p)
    return found


def patch_json(path):
    try:
        data = json.load(open(path, encoding="utf-8-sig"))
    except Exception as e:
        log("  [跳过] 读不了 %s: %s" % (path, e))
        return 0
    changed = [0]

    def walk(obj):
        if isinstance(obj, dict):
            for k, v in obj.items():
                if isinstance(v, str) and is_old(v):
                    nv, ok = replace_old(v)
                    if ok:
                        obj[k] = nv
                        changed[0] += 1
                else:
                    walk(v)
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                if isinstance(v, str) and is_old(v):
                    nv, ok = replace_old(v)
                    if ok:
                        obj[i] = nv
                        changed[0] += 1
                else:
                    walk(v)

    walk(data)
    if changed[0] == 0:
        return 0
    bak = path + ".bak-" + time.strftime("%Y%m%d-%H%M%S")
    try:
        shutil.copy2(path, bak)
        open(path, "w", encoding="utf-8", newline="\n").write(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        log("  [已改] %s  (替换 %d 处)" % (path, changed[0]))
        log("         备份: %s" % bak)
    except Exception as e:
        log("  [失败] 写入 %s: %s" % (path, e))
        return 0
    return changed[0]


def main():
    log("=== 开始改根目录: %s ===" % HOST)
    log("目标: " + NEW)
    dirs = find_worker_dirs()
    log("扫描到 worker 目录: " + (", ".join(dirs) if dirs else "无"))
    if not dirs:
        log("[错误] 没找到 comfy-worker 目录，请确认脚本在图片机上运行")
        flush_log()
        return 1
    total = 0
    for base in dirs:
        log("[目录] " + base)
        for name in CFG_NAMES:
            p = os.path.join(base, name)
            if os.path.isfile(p):
                total += patch_json(p)
        wf = os.path.join(base, "api_workflows")
        if os.path.isdir(wf):
            for fn in os.listdir(wf):
                if fn.lower().endswith(".json"):
                    total += patch_json(os.path.join(wf, fn))
    log("=== 完成，共替换 %d 处 ===" % total)
    if total == 0:
        log("提示: 一处都没改。可能已经是新路径，或脚本跑在了错误的机器上。")
    flush_log()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        log("[异常] %s" % e)
        flush_log()
        sys.exit(1)

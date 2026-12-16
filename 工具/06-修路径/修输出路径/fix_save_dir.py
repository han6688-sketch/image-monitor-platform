# -*- coding: utf-8 -*-
"""把保存节点的输出目录置空 -> 成片落回本机 ComfyUI\\output。

为什么这么做：
    原先节点直接写 NAS 共享目录，三台机器往同一个文件夹里写。
    worker 取片靠"扫这个共享目录里最新的 mp4"，谁先扫到谁拿走，
    晚扫的就拿不到 -> 判失败 -> 重提 -> 耗时翻倍，还可能取到别人的片子。
    把目录置空后每台机器写自己的本地 output，worker 从本地取，
    取完自动删本地副本，跨机竞争彻底消失。

源码依据：video_save_by_txt.py 的 resolve_dir() 对空字符串返回
    folder_paths.get_output_directory()，即 ComfyUI 自己的 output 目录。

生效时机：worker 每个任务都会重新读取工作流文件，改完立刻生效，不需要重启。
"""
import json
import os
import shutil
import sys
import time

SENTINEL = "SaveImagesByTxt"
BASES = [r"C:\comfy-worker", r"D:\comfy-worker"]
WF_FALLBACK = [
    r"C:\cmofyui\ComfyUI-aki-v1.6\ComfyUI\user\default\workflows\minimax_h3_t2v-固定生成-精简版.json",
    r"D:\cmofyui\ComfyUI-aki-v1.6\ComfyUI\user\default\workflows\minimax_h3_t2v-固定生成-精简版.json",
]


def find_cfg():
    for b in BASES:
        p = os.path.join(b, "config.json")
        if os.path.isfile(p):
            try:
                return json.load(open(p, encoding="utf-8-sig")), p
            except Exception:
                pass
    return None, None


def find_workflow(cfg):
    cands = []
    if cfg:
        try:
            cands.append(cfg["comfy"]["workflow"])
        except Exception:
            pass
    cands.extend(WF_FALLBACK)
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


def patch_ui(data):
    hits = 0
    for n in data.get("nodes") or []:
        if str(n.get("type")) != SENTINEL:
            continue
        wv = n.get("widgets_values")
        if not isinstance(wv, list) or len(wv) < 3:
            continue
        old = wv[2]
        if old == "":
            print("[SKIP] 节点 %s 输出目录已经是空（本地 output）" % n.get("id"))
            continue
        wv[2] = ""
        n["widgets_values"] = wv
        print("[FIX] 节点 %s 输出目录:" % n.get("id"))
        print("        改前: %s" % old)
        print("        改后: (空) -> 本机 ComfyUI\\output\\<分类>\\")
        hits += 1
    return hits


def patch_api(data):
    hits = 0
    for nid, node in data.items():
        if not isinstance(node, dict):
            continue
        if str(node.get("class_type")) != SENTINEL:
            continue
        ins = node.get("inputs") or {}
        old = ins.get("output_dir")
        if old == "":
            print("[SKIP] 节点 %s 输出目录已经是空" % nid)
            continue
        ins["output_dir"] = ""
        node["inputs"] = ins
        print("[FIX] 节点 %s 输出目录: %s -> (空)" % (nid, old))
        hits += 1
    return hits


def main():
    cfg, cfg_path = find_cfg()
    wf = find_workflow(cfg)
    if not wf:
        print("[ERR] 没找到工作流 json")
        return 1
    print("[读取] %s" % wf)

    raw = open(wf, "rb").read()
    data = json.loads(raw.decode("utf-8-sig"))

    bak = wf + ".bak-" + time.strftime("%y%m%d-%H%M%S")
    shutil.copy2(wf, bak)
    print("[备份] %s" % bak)
    print("")

    if isinstance(data, dict) and "nodes" in data:
        hits = patch_ui(data)
    elif isinstance(data, dict):
        hits = patch_api(data)
    else:
        print("[ERR] 不认识的 json 结构")
        return 1

    if hits == 0:
        print("")
        print("没有需要改的节点，工作流已经是本机写盘模式。")
        return 0

    out = json.dumps(data, ensure_ascii=False, indent=2)
    open(wf, "w", encoding="utf-8", newline="\n").write(out)

    print("")
    print("已保存。worker 下一个任务会重新读取该文件，改完立刻生效，不需要重启。")
    print("成片先落本机 output\\<分类>\\，取到 NAS 后自动删本地副本。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

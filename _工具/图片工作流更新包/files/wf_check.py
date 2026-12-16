# -*- coding: utf-8 -*-
"""图片工作流上线前校验：只读，不改任何文件。

用法: python wf_check.py <工作目录> <包内files目录> <报告txt路径>

检查四件事：
  1) 新图里每个节点的类型，这台机器的 ComfyUI 是否真的装了这个节点
  2) 节点上的下拉值（模型名/采样器/分辨率档）是否在这台机器的可选项里
  3) img_config 里配的注入点（提示词/负向词/张数/保存）在新图里是否还存在
  4) 有没有指向不存在节点的连线
退出码：0 通过 / 1 没通过 / 2 连不上 ComfyUI
"""
import json
import os
import sys
import urllib.request

OUT = []


def say(s=""):
    OUT.append(str(s))
    print(s)


def load_json(p):
    with open(p, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def fetch_object_info(url):
    u = url.rstrip("/") + "/object_info"
    with urllib.request.urlopen(u, timeout=25) as r:
        return json.loads(r.read().decode("utf-8"))


def enum_of(spec):
    """从 object_info 的输入定义里取出可选值列表；不是下拉就返回 None。"""
    if isinstance(spec, list) and spec and isinstance(spec[0], list):
        return spec[0]
    return None


def main():
    if len(sys.argv) < 4:
        say("参数不足")
        return 2
    tgt, pkg, report = sys.argv[1], sys.argv[2], sys.argv[3]
    try:
        cfg = load_json(os.path.join(tgt, "img_config.json"))
        base = load_json(os.path.join(tgt, "config.json"))
    except Exception as e:
        say("读配置失败：%s" % e)
        write(report)
        return 2

    url = ((base.get("comfy") or {}).get("url") or "http://127.0.0.1:8188")
    say("ComfyUI = %s" % url)
    try:
        oi = fetch_object_info(url)
    except Exception as e:
        say("[失败] 连不上 ComfyUI：%s" % e)
        write(report)
        return 2
    say("节点定义 = %d 条" % len(oi))

    wfs = ((cfg.get("image") or {}).get("workflows") or {})
    if not wfs:
        say("[失败] img_config.json 里没有 image.workflows")
        write(report)
        return 1

    ok = True
    for name, spec in wfs.items():
        fn = os.path.basename(str(spec.get("file") or ""))
        new = os.path.join(pkg, "api_workflows", fn)
        if not os.path.exists(new):
            say("[跳过] %s：包里没有 %s" % (name, fn))
            continue
        api = load_json(new)
        say("")
        say("== %s -> %s（%d 个节点）" % (name, fn, len(api)))

        # 1) 节点类型
        miss = [(k, v.get("class_type")) for k, v in api.items() if v.get("class_type") not in oi]
        for k, ct in miss:
            say("   [失败] 节点 %s 的类型 %s 这台机器没装" % (k, ct))
            ok = False
        if not miss:
            say("   节点类型：全部存在")

        # 2) 下拉值
        bad = []
        for k, v in api.items():
            ct = v.get("class_type")
            meta = (oi.get(ct) or {}).get("input") or {}
            decl = {}
            decl.update(meta.get("required") or {})
            decl.update(meta.get("optional") or {})
            for field, val in (v.get("inputs") or {}).items():
                if isinstance(val, list) and len(val) == 2 and isinstance(val[0], str):
                    continue
                allow = enum_of(decl.get(field))
                if allow and val not in allow:
                    bad.append((k, ct, field, val))
        for k, ct, field, val in bad:
            say("   [失败] 节点 %s(%s).%s = %r 不在这台机器的可选项里" % (k, ct, field, val))
            ok = False
        if not bad:
            say("   模型/下拉值：全部匹配")

        # 3) 注入点
        points = (("prompt_node", "提示词"), ("negative_node", "负向词"),
                  ("batch_node", "张数"), ("save_node", "保存"))
        for key, label in points:
            nid = str(spec.get(key) or "")
            if not nid:
                continue
            if nid not in api:
                say("   [失败] 配置里 %s（%s）指向节点 %s，新图里没有这个节点" % (key, label, nid))
                ok = False
        if ok:
            say("   注入点：提示词 %s / 负向 %s / 张数 %s / 保存 %s 均在图中"
                % (spec.get("prompt_node"), spec.get("negative_node"),
                   spec.get("batch_node"), spec.get("save_node")))

        # 种子节点（启动时会自动改写，这里只提示）
        old_seeds = [str(x) for x in (spec.get("seed_nodes") or [])]
        gone = [s for s in old_seeds if s not in api]
        if gone:
            say("   [提示] 旧种子节点 %s 新图里没有，替换时会自动改写" % gone)

        # 4) 悬空连线
        dang = [(k, kk, vv) for k, v in api.items() for kk, vv in (v.get("inputs") or {}).items()
                if isinstance(vv, list) and len(vv) == 2 and isinstance(vv[0], str) and vv[0] not in api]
        for k, kk, vv in dang:
            say("   [失败] 节点 %s.%s 连到不存在的节点 %s" % (k, kk, vv[0]))
            ok = False
        if not dang:
            say("   连线：无悬空引用")

    say("")
    say("结论：%s" % ("通过，可以替换" if ok else "没通过，请不要替换"))
    write(report)
    return 0 if ok else 1


def write(report):
    try:
        with open(report, "w", encoding="utf-8") as f:
            f.write("\n".join(OUT) + "\n")
    except Exception:
        pass


if __name__ == "__main__":
    sys.exit(main())

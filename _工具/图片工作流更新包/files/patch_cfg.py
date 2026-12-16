# -*- coding: utf-8 -*-
"""按新工作流自动改写 img_config.json 里的 seed_nodes。

新图可能去掉了原来第二段采样的种子节点（比如 120/232），
配置里还留着就会每单打印「seed 节点不存在」的警告；
横版更麻烦：唯一采样器的种子会一直是固定值，同一提示词出同一张图。

做法：找出所有 KSampler / KSamplerAdvanced 的 seed、noise_seed 连线来源节点，
把这些节点写回 seed_nodes。

用法: python patch_cfg.py <工作目录> <包内files目录> <报告txt路径>
"""
import json
import os
import sys

OUT = []


def say(s=""):
    OUT.append(str(s))
    print(s)


def load(p):
    with open(p, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def seed_sources(api):
    """采样器的种子来自哪个节点（保持出现顺序）。"""
    out = []
    for k in sorted(api, key=lambda x: (len(str(x)), str(x))):
        v = api[k]
        if v.get("class_type") not in ("KSampler", "KSamplerAdvanced"):
            continue
        ins = v.get("inputs") or {}
        for field in ("seed", "noise_seed"):
            val = ins.get(field)
            if isinstance(val, list) and len(val) == 2 and isinstance(val[0], str):
                if val[0] not in out:
                    out.append(val[0])
    return out


def main():
    tgt, pkg, report = sys.argv[1], sys.argv[2], sys.argv[3]
    p = os.path.join(tgt, "img_config.json")
    cfg = load(p)
    wfs = ((cfg.get("image") or {}).get("workflows") or {})
    changed = False

    for name, spec in wfs.items():
        fn = os.path.basename(str(spec.get("file") or ""))
        new = os.path.join(pkg, "api_workflows", fn)
        if not os.path.exists(new):
            say("[跳过] %s：包里没有 %s" % (name, fn))
            continue
        want = seed_sources(load(new))
        old = [str(x) for x in (spec.get("seed_nodes") or [])]
        if not want:
            say("[注意] %s 新图里没找到采样器种子连线，保持原样 %s" % (name, old))
            continue
        if want != old:
            spec["seed_nodes"] = want
            changed = True
            say("%s 种子节点 %s -> %s" % (name, old, want))
        else:
            say("%s 种子节点 %s 无需改动" % (name, want))

    if changed:
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.write("\n")
        chk = load(p)
        say("已写入并复核：%s" % {k: [str(x) for x in (v.get("seed_nodes") or [])]
                              for k, v in ((chk.get("image") or {}).get("workflows") or {}).items()})
    else:
        say("配置无需改动")

    try:
        with open(report, "w", encoding="utf-8") as f:
            f.write("\n".join(OUT) + "\n")
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())

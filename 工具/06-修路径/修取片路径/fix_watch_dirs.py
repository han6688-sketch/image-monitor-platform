# -*- coding: utf-8 -*-
"""规范 comfy.watch_dirs：只保留本机 ComfyUI\\output，去掉 NAS 共享项。

历史背景：
  早期保存节点 SaveImagesByTxt 把成片直接写到 NAS 输出目录，
  所以 watch_dirs 里塞了这个共享路径做"扫盘兜底"。
  后来改成各机写本地 output（多台共写会互相抢片、甚至拿错片），
  这个 NAS 项就变成了隐患：扫盘兜底会认领到别的机器/历史遗留的片子。

本脚本做的事：把 watch_dirs 收敛成本机 output 一项，改前自动备份。
注意：worker 在启动时读配置，改完要重启 worker 才生效。
"""
import json
import os
import shutil
import sys
import time

BASES = ["C:\\comfy-worker", "D:\\comfy-worker", "E:\\comfy-worker"]
SHARED_PREFIXES = ("\\\\", "//")


def is_shared(p):
    return isinstance(p, str) and p.startswith(SHARED_PREFIXES)


def main():
    paths = [os.path.join(b, "config.json") for b in BASES]
    paths = [p for p in paths if os.path.isfile(p)]
    if not paths:
        print("[ERR] 没找到 config.json（C:\\comfy-worker 或 D:\\comfy-worker）")
        return 1

    rc = 0
    for p in paths:
        try:
            with open(p, encoding="utf-8-sig") as f:
                cfg = json.load(f)
        except Exception as e:
            print("[ERR] 读不了 %s: %s" % (p, e))
            rc = 1
            continue

        comfy = cfg.get("comfy") or {}
        root = (cfg.get("runtime") or {}).get("comfy_root") or ""
        out_dir = comfy.get("output_dir") or (
            os.path.join(root, "ComfyUI", "output") if root else ""
        )
        old = comfy.get("watch_dirs") or []
        if not isinstance(old, list):
            old = [old]

        keep = [str(out_dir)] if out_dir else []
        for item in old:
            if is_shared(item):
                continue
            if out_dir and os.path.normcase(str(item)) == os.path.normcase(str(out_dir)):
                continue
            keep.append(item)

        dropped = [x for x in old if is_shared(x)]
        print("=" * 56)
        print("配置：" + p)
        print("  目标目录：" + (str(out_dir) or "<空>"))
        for d in dropped:
            print("  移除共享项：" + str(d))
        if keep == old:
            print("  [OK] 已经是干净的（只含本机目录），未改动")
            continue
        if not keep:
            print("  [ERR] 算不出本机 output 目录，跳过（检查 comfy.output_dir / runtime.comfy_root）")
            rc = 1
            continue

        bak = p + ".bak_" + time.strftime("%Y%m%d_%H%M%S")
        shutil.copy2(p, bak)
        comfy["watch_dirs"] = keep
        cfg["comfy"] = comfy
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        print("  [FIX] 已改为：" + " | ".join(keep))
        print("  备份：" + os.path.basename(bak))

    print("")
    print("提示：worker 启动时读配置，改完要重启 worker（或重启电脑）才生效。")
    return rc


if __name__ == "__main__":
    sys.exit(main())

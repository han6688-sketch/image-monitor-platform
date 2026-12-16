# -*- coding: utf-8 -*-
"""只读校验工作流，不影响正在生成的任务。

它做的事和 worker 领单前一样：
  1. 读本机 config.json 里 comfy.workflow 指向的 json
  2. UI 格式就转成 API 格式（要 GET 一次 ComfyUI 的 /object_info，只读）
  3. 往提示词节点写一段测试提示词
  4. 静态校验每个节点的输入
  5. 打印关键参数：步数、比例、帧数、LoRA 强度、保存目录

不占单实例锁、不入队、不产生任务，机器在跑的时候也能执行。
可以从 NAS 直接运行，会自动找本机的 config.json。

用法：
    python wf_check.py
    python wf_check.py --config D:\\comfy-worker\\config.json
"""
import argparse
import json
import os
import sys

DEFAULT_BASES = [r"D:\comfy-worker", r"C:\comfy-worker", r"E:\comfy-worker"]

# 这些参数直接决定速度和画质，改完值得核对一遍
# 注意：MiniMaxH3ImageToVideo 的宽高有连线（来自 ResolutionSelector），
# widget 里的宽高不生效，所以这里只报真正起作用的帧数。
WATCH = {
    "BasicScheduler": ("采样步数", (1,)),
    "ResolutionSelector": ("比例 / 百万像素 / 对齐", (0, 1, 2)),
    "MiniMaxH3ImageToVideo": ("帧数", (3,)),
    "LoraLoaderModelOnly": ("LoRA / 强度", (0, 1)),
    "RandomNoise": ("seed 模式", (1,)),
    "SaveImagesByTxt": ("保存目录 / 命名前缀", (2, 0)),
}


def find_config(explicit):
    if explicit:
        return explicit
    for b in DEFAULT_BASES:
        p = os.path.join(b, "config.json")
        if os.path.isfile(p):
            return p
    return os.path.join(DEFAULT_BASES[0], "config.json")


def load_cfg(path):
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def fmt(v):
    if isinstance(v, str):
        return v if v else "<空>"
    return json.dumps(v, ensure_ascii=False)


def main():
    ap = argparse.ArgumentParser(description="只读校验工作流")
    ap.add_argument("--config", default=None, help="默认自动找 D:/C: 下的 comfy-worker\\config.json")
    args = ap.parse_args()

    cfg_path = find_config(args.config)
    if not os.path.isfile(cfg_path):
        print("找不到 config.json:", cfg_path)
        print("这台机器可能还没装接单程序。")
        return 1

    base = os.path.dirname(os.path.abspath(cfg_path))
    if base not in sys.path:
        sys.path.insert(0, base)

    cfg = load_cfg(cfg_path)
    ccfg = cfg["comfy"]
    wf = ccfg["workflow"]
    url = ccfg["url"]

    print("=" * 68)
    print("工作流校验   （只读，不影响正在跑的生成）")
    print("=" * 68)
    print("配置:", cfg_path)
    print("文件:", wf)
    if not os.path.exists(wf):
        print("  [FAIL] 文件不存在")
        return 1

    try:
        import workflow_convert as wc
    except Exception as e:
        print("  [FAIL] 导入 workflow_convert 失败:", e)
        return 1

    try:
        data = wc.load_workflow(wf)
    except Exception as e:
        print("  [FAIL] 读取失败:", e)
        return 1

    is_api = wc.is_api_format(data)
    print("  格式:", "API" if is_api else ("UI" if wc.is_ui_format(data) else "未知"))
    if not is_api and not wc.is_ui_format(data):
        print("  [FAIL] 既不是 UI 也不是 API 格式，文件可能存坏了")
        return 1

    # ---- 关键参数（从 UI 结构里直接读，改完最容易核对） ----
    if not is_api:
        print()
        print("当前关键参数")
        for n in data.get("nodes") or []:
            t = n.get("type")
            if t not in WATCH:
                continue
            label, idxs = WATCH[t]
            wv = n.get("widgets_values")
            if not isinstance(wv, list):
                continue
            vals = [fmt(wv[i]) if i < len(wv) else "?" for i in idxs]
            print("  %-24s 节点%-4s %s = %s" % (t, n.get("id"), label, " / ".join(vals)))

    # ---- 模拟 worker 转换 ----
    print()
    print("模拟 worker 领单")
    try:
        if is_api:
            api = json.loads(json.dumps(data))
        else:
            oi = wc.fetch_object_info(url)
            print("  已取到节点定义 %d 条" % len(oi))
            api = wc.ui_to_api(data, oi, cfg=ccfg.get("convert"))
    except Exception as e:
        print("  [FAIL] 转换失败:", e)
        return 1

    pid = str(ccfg["prompt_node_id"])
    field = ccfg.get("prompt_field", "prompt")
    try:
        wc.inject_prompt(api, pid, field, "校验用提示词", log=lambda m: print("  " + m))
    except Exception as e:
        print("  [FAIL] 提示词注入失败:", e)
        print("        config 里 comfy.prompt_node_id 是 %s，改过节点 id 就得同步改配置" % pid)
        return 1

    if ccfg.get("randomize_seed") and ccfg.get("seed_node_id"):
        ok = wc.inject_seed(api, ccfg["seed_node_id"], 12345)
        print("  seed 节点 %s: %s" % (ccfg["seed_node_id"], "可注入" if ok else "注入失败（字段不匹配）"))

    api = wc.prune_api(api, root_types=None, log=lambda m: print("  " + m))

    # ---- 保存节点检查：output_dir 必须为空 ----
    problem = 0
    saves = [(nid, nd) for nid, nd in api.items() if "output_dir" in (nd.get("inputs") or {})]
    print()
    print("保存节点")
    if not saves:
        print("  [WARN] 没有找到带 output_dir 的节点，成片可能落到 ComfyUI 默认 output")
    for nid, nd in saves:
        ins = nd["inputs"]
        od = ins.get("output_dir")
        name = ins.get(ccfg.get("name_field") or "name")
        print("  节点%s %s" % (nid, nd.get("class_type")))
        print("    output_dir = %s" % (od if od else "<空>  <- 正确，各机写本地"))
        print("    name       = %s  （worker 会覆盖成云端分类名）" % (name if name else "<空>"))
        if od:
            problem += 1
            print("    [FAIL] output_dir 不能填路径！多台机器会互抢成片、耗时翻倍")
            print("           用工具台 [8] 修输出路径，或把这一格清空后重存")

    # ---- 静态校验 ----
    print()
    print("静态校验")
    try:
        oi = wc.fetch_object_info(url)
        issues = wc.validate_api(api, oi, log=lambda m: print("  " + m))
    except Exception as e:
        print("  [FAIL] 校验失败:", e)
        return 1

    print()
    print("=" * 68)
    if issues or problem:
        print("结论: 有问题 %d 处，先别上线" % (len(issues) + problem))
        return 1
    print("结论: 通过。共 %d 个节点，可以被 worker 正常使用。" % len(api))
    print("提醒: 三台各读自己本机这个 json，改一台只影响一台；要全部生效得三台都改。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

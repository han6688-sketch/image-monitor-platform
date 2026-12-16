# -*- coding: utf-8 -*-
"""
selftest_image.py
=================
图片流水线静态自检（不占 GPU、不入队、不落 NAS）：

    python selftest_image.py                      # 用 config.json
    python selftest_image.py --config config.test.json
    python selftest_image.py --wf 竖版 --prompt "一只橘猫"
    python selftest_image.py --report 报告.txt     # 同时把结论写成 UTF-8 文件

做四件事：
    1. 读全部图片工作流，确认文件存在、是 API 格式、节点能对上 /object_info
    2. 用假任务注入提示词/负面/seed，检查每个注入点是否真的写进去了
    3. 校验 SaveImageFree 的 output_path 是否被改成「本任务专属目录」
    4. 用 workflow_convert.validate_api 做全图静态校验（类型/必填/连线/枚举）

任何一项不对就返回非 0，方便装机后先跑一遍再启动服务。
--report 是为了绕开 Windows 控制台 GBK 编码：装机器时脚本读这个文件来显示，
中文不会变乱码。
"""

import argparse
import io
import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

import workflow_convert as wc          # noqa: E402
from comfy_video_worker import load_config, setup_logging   # noqa: E402

OK = "[OK]  "
BAD = "[FAIL]"
LINES = []


def say(text=""):
    print(text, flush=True)
    LINES.append(text)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=os.path.join(BASE_DIR, "config.json"))
    ap.add_argument("--prompt", default="自检提示词：一只橘猫坐在窗台上，自然光")
    ap.add_argument("--negative", default="")
    ap.add_argument("--wf", default="", help="只测某个工作流（横版/竖版）")
    ap.add_argument("--report", default="", help="把结论另外写成 UTF-8 文本")
    args = ap.parse_args()

    code = _run(args)

    if args.report:
        try:
            fh = io.open(args.report, "w", encoding="utf-8-sig", newline="")
            fh.write("\r\n".join(LINES) + "\r\n")
            fh.close()
        except Exception as e:
            print(f"报告写入失败: {e}")
    return code


def _run(args):
    cfg = load_config(args.config)
    setup_logging(cfg)
    kind = str((cfg.get("runtime") or {}).get("kind") or "video").lower()
    image_cfg = cfg.get("image") or {}
    wfs = image_cfg.get("workflows") or {}

    say("=" * 74)
    say(f"图片流水线自检   配置={args.config}   kind={kind}")
    say(f"ComfyUI        = {cfg['comfy']['url']}")
    say(f"NAS 根目录      = {cfg['nas']['root']}")
    say(f"工作流          = {', '.join(wfs) or '(空)'}")
    say("=" * 74)

    fails = 0
    if kind != "image":
        say(f"{BAD} runtime.kind={kind!r}，这份配置不是图片机配置")
        fails += 1
    if not wfs:
        say(f"{BAD} config.image.workflows 为空")
        return 1

    try:
        oi = wc.fetch_object_info(cfg["comfy"]["url"])
        say(f"{OK} ComfyUI 可达，节点定义 {len(oi)} 条")
    except Exception as e:
        say(f"{BAD} 连不上 ComfyUI {cfg['comfy']['url']}: {e}")
        return 1

    # 借用 ImagePipeline，但不起心跳/锁/回调
    import image_pipeline
    from comfy_video_worker import CloudClient, ComfyClient, NasStore

    class _Stub:
        pass

    stub = _Stub()
    stub.cfg = cfg
    stub.comfy = ComfyClient(cfg["comfy"])
    stub.cloud = CloudClient(cfg["api"])
    stub.nas = NasStore(cfg["nas"])
    stub.work_dir = os.path.join(BASE_DIR, cfg["runtime"]["work_dir"])
    stub._nas_unc = lambda rel: (os.path.join(cfg["nas"]["root"], rel) if rel else "")
    stub.instance = cfg["runtime"].get("instance_name") or "selftest"
    try:
        os.makedirs(stub.work_dir, exist_ok=True)
    except Exception:
        pass

    pipe = image_pipeline.ImagePipeline(stub)

    for name, spec in wfs.items():
        if args.wf and args.wf not in name:
            continue
        say("-" * 74)
        say(f"工作流「{name}」  {spec.get('file')}")
        task = {"id": "999999", "prompt": args.prompt,
                "category": "自检类", "workflow": name,
                "negative": args.negative or None, "seed": 123456789}
        try:
            api = pipe.build_api(task)
            wf_name, _ = pipe.resolve(task)
        except Exception as e:
            say(f"{BAD} 组装失败: {e}")
            fails += 1
            continue

        if wf_name != name:
            say(f"{BAD} 路由串了：指定「{name}」却选了「{wf_name}」")
            fails += 1

        pnode = str(spec.get("prompt_node"))
        got = (api.get(pnode, {}).get("inputs") or {}).get(spec.get("prompt_field") or "text")
        if got == args.prompt:
            say(f"{OK} 正向提示词 -> 节点 {pnode}")
        else:
            say(f"{BAD} 正向提示词没写进节点 {pnode}（现在是 {str(got)[:40]!r}）")
            fails += 1

        nnode = str(spec.get("negative_node") or "")
        if nnode:
            got = (api.get(nnode, {}).get("inputs") or {}).get(spec.get("prompt_field") or "text")
            if args.negative:
                if got == args.negative:
                    say(f"{OK} 负面提示词 -> 节点 {nnode}")
                else:
                    say(f"{BAD} 负面提示词没写进节点 {nnode}")
                    fails += 1
            else:
                say(f"{OK} 负面提示词留工作流默认（{str(got)[:30]!r}...）")

        for sid in spec.get("seed_nodes") or []:
            val = (api.get(str(sid), {}).get("inputs") or {}).get(spec.get("seed_field") or "seed")
            if str(val) == "123456789":
                say(f"{OK} seed -> 节点 {sid}")
            else:
                say(f"{BAD} seed 没写进节点 {sid}（现在是 {val!r}）")
                fails += 1

        snode = str(spec.get("save_node"))
        sins = (api.get(snode, {}) or {}).get("inputs") or {}
        want_dir = pipe.task_dir("999999")
        if sins.get("output_path") == want_dir:
            say(f"{OK} 产物目录 -> {want_dir}")
        else:
            say(f"{BAD} output_path 不对: {sins.get('output_path')!r} != {want_dir!r}")
            fails += 1
        if sins.get("filename_prefix") == "task_999999":
            say(f"{OK} 文件名前缀 -> task_999999，日期戳={sins.get('include_date')}")
        else:
            say(f"{BAD} filename_prefix 不对: {sins.get('filename_prefix')!r}")
            fails += 1
        if sins.get("include_date") is not False:
            say(f"{BAD} include_date 应为 False，现在是 {sins.get('include_date')!r}"
                f"（文件名会带日期，和约定不一致）")
            fails += 1

        problems = wc.validate_api(api, oi, log=lambda m: None)
        if problems:
            say(f"{BAD} 静态校验 {len(problems)} 处问题：")
            for p in problems[:10]:
                say("        - " + p)
            fails += 1
        else:
            say(f"{OK} 静态校验通过（{len(api)} 节点，根节点 SaveImageFree）")

    say("=" * 74)
    say("结论: " + ("全部通过" if fails == 0 else f"有 {fails} 项失败"))
    return 0 if fails == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

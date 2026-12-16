# -*- coding: utf-8 -*-
"""图片机环境体检：ComfyUI 连得上吗、版本够不够、节点齐吗、三个模型在不在、NAS 通不通。

只读，不装任何东西、不改任何文件。

用法：
    python check_image_env.py                       # 用默认地址 127.0.0.1:8188
    python check_image_env.py --url http://x:8188
    python check_image_env.py --report D:\\out.txt   # 报告写这个文件（UTF-8）
    python check_image_env.py --comfy-root D:\\ComfyUI-aki-v1.6

退出码：0 = 全部通过；2 = 有缺项
"""
import argparse
import glob
import io
import json
import os
import re
import sys
import urllib.request

# 工作流里用到的节点：缺一个就没法出图
NODES = [
    "UNETLoader", "CLIPLoader", "VAELoader",
    "CLIPTextEncode", "EmptyLatentImage", "KSampler", "VAEDecode",
    "ResolutionSelector", "ModelAttentionBackend", "SkipLayerGuidanceDiTSimple",
    "SpectrumMOSSImageAdaptive", "SaveImageFree", "SaveImagesByName",
    "Seed (rgthree)", "easy cleanGpuUsed", "easy imageScaleDown",
]
# 缺了也能跑、只是效果/清理差一点的节点
NODES_OPTIONAL = ["PreviewImage"]

# 三个模型：(显示名, 加载器节点, 输入字段, 文件名, 归属插件/目录)
MODELS = [
    ("主模型 UNET", "UNETLoader", "unet_name", "moss_image_sft_int8_convrot.safetensors", "models\\diffusion_models"),
    ("文本编码器", "CLIPLoader", "clip_name", "qwen3.5_9b_int8_convrot.safetensors", "models\\text_encoders"),
    ("VAE", "VAELoader", "vae_name", "flux2-vae_small.safetensors", "models\\vae"),
]

# 节点 -> (要装的位置, 相对 ComfyUI 目录的磁盘判定路径)
PLUGINS = {
    "SpectrumMOSSImageAdaptive": ("custom_nodes\\ComfyUI-Spectrum-MOSS", "custom_nodes\\ComfyUI-Spectrum-MOSS"),
    "SaveImageFree": ("custom_nodes\\save_image_custom.py", "custom_nodes\\save_image_custom.py"),
    "SaveImagesByName": ("custom_nodes\\image_save_by_name.py", "custom_nodes\\image_save_by_name.py"),
    "Seed (rgthree)": ("custom_nodes\\rgthree-comfy", "custom_nodes\\rgthree-comfy"),
    "easy cleanGpuUsed": ("custom_nodes\\comfyui-easy-use", "custom_nodes\\comfyui-easy-use"),
}

QUEUE_PATH = r"\\192.168.202.11\设计素材交付专用\素材Agent\_监控\图片队列"
# 仅在读不到 workflows 时兜底：现在 API 工作流保存在 元素库\图片区
DEFAULT_OUTPUT_PATH = r"\\192.168.202.11\设计素材交付专用\素材Agent\元素库\图片区"

# ComfyUI 核心最低要求：MOSS-Image 核心模块 & Spectrum 插件需要 0.42.0；
# ModelAttentionBackend 节点从 0.32.0 才有。推荐与图片机一致的 0.47.2。
MIN_CORE_VERSION = (0, 42, 0)
ATTENTION_NODE_MIN = (0, 32, 0)
RECOMMENDED_CORE_VERSION = "0.47.2"


class Report(object):
    def __init__(self):
        self.lines = []
        self.bad = 0

    def add(self, level, text):
        mark = {"ok": "[OK]  ", "warn": "[注意]", "fail": "[失败]"}[level]
        if level == "fail":
            self.bad += 1
        self.lines.append(mark + " " + text)
        print(mark + " " + text.encode("ascii", "replace").decode("ascii"))

    def blank(self):
        self.lines.append("")
        print("")


def get_json(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": "comfy-img-env/1.1"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


def parse_version(text):
    parts = re.findall(r"\d+", str(text or ""))
    if len(parts) >= 3:
        try:
            return tuple(int(x) for x in parts[:3])
        except Exception:
            return None
    return None


def version_lt(left, right):
    if not left or not right:
        return False
    return left < right


def disk_comfy_version(comfy_root):
    if not comfy_root:
        return ""
    path = os.path.join(comfy_root, "ComfyUI", "comfyui_version.py")
    try:
        with io.open(path, "r", encoding="utf-8", errors="ignore") as fh:
            text = fh.read()
        m = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', text)
        return m.group(1).strip() if m else ""
    except Exception:
        return ""


def workflow_output_paths():
    """从随包的工作流里取出真实的存图目录，避免体检路径和工作流不一致。"""
    paths = []
    wf_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "api_workflows")
    for fp in sorted(glob.glob(os.path.join(wf_dir, "*.json"))):
        try:
            with io.open(fp, "r", encoding="utf-8") as fh:
                doc = json.load(fh)
        except Exception:
            continue
        if not isinstance(doc, dict):
            continue
        for node in doc.values():
            if not isinstance(node, dict):
                continue
            inputs = node.get("inputs") or {}
            if not isinstance(inputs, dict):
                continue
            for key in ("output_path", "output_dir"):
                val = inputs.get(key)
                if not isinstance(val, str):
                    continue
                val = val.strip()
                if val.startswith("\\\\") and val not in paths:
                    paths.append(val)
    if not paths:
        paths.append(DEFAULT_OUTPUT_PATH)
    return paths


def plugin_on_disk(comfy_root, rel):
    if not comfy_root or not rel:
        return False
    try:
        return os.path.exists(os.path.join(comfy_root, "ComfyUI", rel))
    except Exception:
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--report", default="")
    ap.add_argument("--comfy-root", default="")
    args = ap.parse_args()
    base = args.url.rstrip("/")
    rep = Report()

    rep.add("ok", "体检地址 " + base)
    rep.blank()

    # ---------- 1 ComfyUI ----------
    try:
        st = get_json(base + "/system_stats")
    except Exception as e:
        rep.add("fail", "ComfyUI 连不上（%s）：%s" % (base, e))
        rep.add("warn", "先手动启动一次 ComfyUI，能打开 http://127.0.0.1:8188 再跑这个体检")
        return finish(rep, args.report)

    sysinfo = st.get("system") or {}
    dev = (st.get("devices") or [{}])[0]
    api_version = str(sysinfo.get("comfyui_version") or "?")
    run_ver = parse_version(api_version)
    rep.add("ok", "ComfyUI 版本 %s，Python %s" % (
        api_version, str(sysinfo.get("python_version") or "?").split()[0]))
    if version_lt(run_ver, MIN_CORE_VERSION):
        rep.add("fail", "ComfyUI 核心版本太旧：当前 %s，至少需要 %s，推荐 %s（MOSS 核心模块和 Spectrum 节点都依赖新版核心）" % (
            api_version, ".".join(str(x) for x in MIN_CORE_VERSION), RECOMMENDED_CORE_VERSION))
        rep.add("warn", "补法：回到 NAS 接入包重新双击「③ 在新机上导入环境.bat」（新版会自带核心升级），随后必须重启 ComfyUI 再跑 ①")
    elif version_lt(run_ver, parse_version(RECOMMENDED_CORE_VERSION)):
        rep.add("warn", "ComfyUI 版本 %s 偏旧，建议升到 %s（重跑 ③ 导入环境会自动升级）" % (
            api_version, RECOMMENDED_CORE_VERSION))

    disk_ver = disk_comfy_version(args.comfy_root)
    disk_tuple = parse_version(disk_ver)
    if disk_ver and api_version and disk_ver != api_version:
        if disk_tuple and run_ver and disk_tuple > run_ver:
            rep.add("fail", "磁盘上的 ComfyUI 已是 %s，但当前运行的是 %s：重启 ComfyUI 后新核心才会生效" % (
                disk_ver, api_version))
        else:
            rep.add("warn", "磁盘 ComfyUI 版本 %s 与正在运行的 %s 不一致" % (disk_ver, api_version))

    vram = (dev.get("vram_total") or 0) / 1024.0 ** 3
    rep.add("ok" if vram >= 10 else "warn",
            "显卡 %s，显存 %.1f GB%s" % (
                dev.get("name") or "?", vram,
                "" if vram >= 10 else "（低于 10G，MOSS 可能爆显存）"))
    rep.blank()

    # ---------- 2 节点 ----------
    try:
        oi = get_json(base + "/object_info", timeout=120)
    except Exception as e:
        rep.add("fail", "读不到节点定义 /object_info：%s" % e)
        return finish(rep, args.report)

    rep.add("ok", "节点定义共 %d 条" % len(oi))
    miss = [n for n in NODES if n not in oi]
    for n in NODES:
        if n in oi:
            continue
        reason = ""
        if n == "ModelAttentionBackend":
            if version_lt(run_ver, ATTENTION_NODE_MIN):
                reason = "（ComfyUI 核心太旧：该节点从 v%s 才有，当前 %s；重跑 ③ 升级核心并重启）" % (
                    ".".join(str(x) for x in ATTENTION_NODE_MIN), api_version)
            else:
                reason = "（新版核心应自带：检查 ComfyUI 启动日志是否加载失败）"
        elif n in PLUGINS:
            install_path, disk_rel = PLUGINS[n]
            if plugin_on_disk(args.comfy_root, disk_rel):
                if version_lt(run_ver, MIN_CORE_VERSION):
                    reason = "（插件文件已在 %s，但当前核心 %s 太旧（需 ≥%s），加载不了；重跑 ③ 升级核心并重启）" % (
                        install_path, api_version, ".".join(str(x) for x in MIN_CORE_VERSION))
                elif disk_ver and disk_ver != api_version:
                    reason = "（插件已在 %s，但当前运行的还是旧核心/旧进程：重启 ComfyUI 后生效）" % install_path
                else:
                    reason = "（插件已在 %s，但当前 ComfyUI 没加载：重启 ComfyUI；仍缺就看启动日志里该插件的报错）" % install_path
            else:
                reason = "（要装 %s；回到 NAS 接入包重跑 ③ 导入环境会自动补上）" % install_path
        else:
            reason = "（ComfyUI 核心自带节点缺失：可能需要升级核心或重启）"
        rep.add("fail", "缺节点 %s%s" % (n, reason))
    if not miss:
        rep.add("ok", "工作流用到的 %d 个节点齐全" % len(NODES))
    for n in NODES_OPTIONAL:
        if n not in oi:
            rep.add("warn", "可选节点 %s 不存在（不影响出图）" % n)
    rep.blank()

    # ---------- 3 模型 ----------
    for label, node, field, fname, where in MODELS:
        items = []
        try:
            req = ((oi.get(node) or {}).get("input") or {}).get("required") or {}
            spec = req.get(field) or []
            if spec and isinstance(spec[0], list):
                items = spec[0]
        except Exception:
            items = []
        if not items:
            rep.add("fail", "%s：读不到 %s 的可选列表（节点本身可能就不在）" % (label, node))
        elif fname in items:
            rep.add("ok", "%s %s" % (label, fname))
        else:
            near = [x for x in items if fname.split(".")[0][:12].lower() in x.lower()]
            rep.add("fail", "%s 缺文件 %s（放 %s；现有相近：%s）" % (
                label, fname, where, ", ".join(near[:3]) if near else "无"))
    rep.blank()

    # ---------- 4 NAS ----------
    nas_paths = [("图片队列", QUEUE_PATH)] + [("生图库", p) for p in workflow_output_paths()]
    for label, p in nas_paths:
        if os.path.isdir(p):
            rep.add("ok", "%s 可访问 %s" % (label, p))
        else:
            rep.add("fail", "%s 打不开 %s（在资源管理器地址栏粘贴该路径确认能进；进不去就让管理员给这台机器登录的账号授权）" % (label, p))
    if os.path.isdir(QUEUE_PATH):
        inbox = os.path.join(QUEUE_PATH, "inbox")
        if os.path.isdir(inbox):
            n = len([x for x in os.listdir(inbox) if x.lower().endswith(".json")])
            rep.add("ok", "图片队列当前待领 %d 单" % n)
    rep.blank()

    if rep.bad:
        rep.add("fail", "有 %d 项没过，先补齐再装接单程序" % rep.bad)
    else:
        rep.add("ok", "全部通过，可以装接单程序了")
    return finish(rep, args.report)


def finish(rep, path):
    if path:
        d = os.path.dirname(os.path.abspath(path))
        if d:
            os.makedirs(d, exist_ok=True)
        io.open(path, "w", encoding="utf-8", newline="").write("\r\n".join(rep.lines) + "\r\n")
    return 0 if rep.bad == 0 else 2


if __name__ == "__main__":
    sys.exit(main())

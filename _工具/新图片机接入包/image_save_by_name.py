"""
按预设名字建文件夹保存图片，文件夹内按序号排列。

节点（分类：图像工具/保存）：
  保存图片（按名字建文件夹+序号）  —— 输入 IMAGE（可批量），自动建文件夹、按序号落盘

特性：
  · 名字（name）就是文件夹名：E:/出图 + 名字"风景类-旅游风光" -> E:/出图/风景类-旅游风光/
  · 文件夹不存在则创建，已存在则直接往里写（同名归到同一个文件夹）
  · 文件夹内文件名按序号排列：0001.png、0002.png ……（也可选 名字_0001.png）
  · 序号自动接续：文件夹里已有 0001~0005，下次从 0006 开始，绝不覆盖已有图
  · 支持 png / jpg / webp，可接可选 mask 存成 png 透明通道
  · 名字自动去掉 .txt 后缀、清洗 Windows 非法字符；名字为空退回时间戳命名，不中断出图
"""

import os
import re
import datetime

import numpy as np
from PIL import Image

try:
    import folder_paths
except Exception:  # 便于脱离 ComfyUI 单独测试
    folder_paths = None

_ILLEGAL = re.compile(r'[\\/:*?"<>|\r\n\t]')
_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {"COM%d" % i for i in range(1, 10)} | {"LPT%d" % i for i in range(1, 10)}

FOLDER_MODES = ["按名字建子文件夹（同名归到一起）", "平铺在同一目录"]
NAMING = ["序号（0001.png）", "名字_序号（风景_0001.png）"]
FORMATS = ["png", "jpg", "webp"]

_NAME_TIP = "名字 = 文件夹名。可接线（如「随机提示词抽一条」的 filename），自动去掉 .txt 后缀"
_DIR_TIP = "保存根目录，填绝对路径如 E:/出图。留空=ComfyUI 的 output 目录。支持 {date} {time} {datetime}"
_FOLDER_TIP = "按名字建子文件夹：名字去掉末尾的下划线序号（风景类-旅游风光_001 → 风景类-旅游风光/）"
_NAMING_TIP = "文件夹内的文件命名方式：纯序号，或 名字_序号"
_PAD_TIP = "序号位数，4 = 0001.png"
_AUTO_TIP = "开：自动接着文件夹里已有的最大序号往下排（不覆盖）。关：从「起始序号」开始，会覆盖同名文件"
_FMT_TIP = "png 无损、可带透明；jpg 体积小；webp 两者兼顾"
_Q_TIP = "jpg / webp 的画质，1-100，越大越清晰。png 忽略此项（始终无损）"
_KB_TIP = "体积上限（KB），0 = 不限。填了会自动压画质、必要时缩尺寸，保证不超过这个大小"


# ---------------------------------------------------------------- 小工具

def _base_dir():
    return folder_paths.get_output_directory() if folder_paths else os.getcwd()


def _long(path):
    """Windows 超长路径加 \\\\?\\ 前缀，避免深层中文目录报错。"""
    if os.name == "nt" and len(path) > 240 and not path.startswith("\\\\?\\"):
        if os.path.isabs(path):
            return "\\\\?\\" + path
    return path


def sanitize(name):
    """清掉 Windows 非法字符、合并连续下划线、去掉首尾点和空格。"""
    name = _ILLEGAL.sub("_", str(name))
    name = re.sub(r"_{2,}", "_", name)
    name = name.strip().strip("._- ")
    if not name:
        return "untitled"
    if name.upper() in _RESERVED or name.split(".")[0].upper() in _RESERVED:
        name = name + "_"
    return name


def _strip_ext(name):
    """取末段并去掉 .txt / .md 之类的后缀。"""
    base = os.path.basename(str(name).strip())
    for ext in (".txt", ".md", ".json", ".csv", ".text"):
        if base.lower().endswith(ext):
            return base[: -len(ext)]
    return base


def _timestamp():
    return datetime.datetime.now().strftime("%Y%m%d_%H%M%S")


def _expand_vars(text):
    now = datetime.datetime.now()
    return (text.replace("{date}", now.strftime("%Y-%m-%d"))
                .replace("{time}", now.strftime("%H%M%S"))
                .replace("{datetime}", now.strftime("%Y%m%d_%H%M%S")))


def resolve_dir(output_dir):
    output_dir = _expand_vars((output_dir or "").strip().strip('"'))
    if not output_dir:
        return _base_dir()
    output_dir = os.path.expandvars(os.path.expanduser(output_dir))
    if not os.path.isabs(output_dir):
        output_dir = os.path.join(_base_dir(), output_dir)
    return os.path.normpath(output_dir)


def _folder_name(stem):
    """文件夹名去掉末尾的下划线序号：风景类-旅游风光_001 -> 风景类-旅游风光
    纯数字的时间戳（20261210_091631）不能被当成序号砍掉，否则文件夹只剩日期。"""
    base = re.sub(r"_\d+$", "", stem).strip()
    if not base or base.isdigit():
        return stem
    return base


def _is_blank(s):
    """去掉非法字符和首尾分隔符后是否啥也不剩。"""
    return not _ILLEGAL.sub("", str(s or "")).strip(" ._-")


def _prepare_folder(name, output_dir, name_prefix, name_suffix, folder_mode):
    """算出目标文件夹 + 文件名主干，返回 (folder, stem, 警告)。命名环节永不抛异常。"""
    warn = ""
    raw = _expand_vars(_strip_ext(name or ""))
    if _is_blank(raw):
        raw = _timestamp()
        warn = "名字是空的，本次文件夹用「%s」" % raw
    stem = sanitize(_expand_vars("%s%s%s" % (name_prefix or "", raw, name_suffix or "")))
    if stem == "untitled":
        stem = _timestamp()
        warn = "名字是空的，本次文件夹用「%s」" % stem

    base = resolve_dir(output_dir)
    folder = os.path.join(base, _folder_name(stem)) if folder_mode.startswith("按名字") else base
    os.makedirs(_long(folder), exist_ok=True)
    return folder, stem, warn


_IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff")


def _next_index(folder, stem, naming):
    """扫文件夹里已有的同系列图片，返回下一个序号（没有则 1）。
    只认图片文件，文件夹和别的文件不算，否则会被时间戳目录名带偏。"""
    try:
        names = os.listdir(_long(folder))
    except Exception:
        return 1
    if naming.startswith("序号"):
        pat = re.compile(r"^(\d+)$")
    else:
        pat = re.compile(r"^%s_(\d+)$" % re.escape(stem), re.IGNORECASE)
    top = 0
    for f in names:
        base, ext = os.path.splitext(f)
        if ext.lower() not in _IMAGE_EXT:
            continue
        if not os.path.isfile(_long(os.path.join(folder, f))):
            continue
        m = pat.match(base)
        if m:
            try:
                top = max(top, int(m.group(1)))
            except ValueError:
                pass
    return top + 1


# ---------------------------------------------------------------- 图像转换 / 落盘

def _to_numpy(t):
    if hasattr(t, "detach"):
        t = t.detach().cpu().numpy()
    return np.asarray(t)


def _to_pil(img_t, mask_t=None):
    arr = _to_numpy(img_t)
    if arr.dtype != np.uint8:
        arr = np.clip(arr * 255.0, 0, 255).astype(np.uint8)
    if arr.ndim == 2:
        arr = arr[..., None]
    ch = arr.shape[-1]
    if ch == 1:
        im = Image.fromarray(arr[..., 0], "L")
    elif ch == 3:
        im = Image.fromarray(arr[..., :3], "RGB")
    else:
        im = Image.fromarray(arr[..., :4], "RGBA")

    if mask_t is not None:
        m = _to_numpy(mask_t)
        if m.dtype != np.uint8:
            m = np.clip(m * 255.0, 0, 255).astype(np.uint8)
        if m.ndim == 3:
            m = m[..., 0]
        mi = Image.fromarray(m, "L")
        if mi.size != im.size:
            mi = mi.resize(im.size, Image.LANCZOS)
        im = im.convert("RGBA")
        im.putalpha(mi)
    return im


def _fits(path, limit_kb):
    return limit_kb <= 0 or os.path.getsize(path) <= limit_kb * 1024


def _shrink(im, path, fmt, quality, limit_kb):
    """体积超限时：先降画质，再降尺寸，直到塞进 limit_kb。"""
    if fmt != "png":
        lo, hi, best = 1, max(1, int(quality)), None
        while lo <= hi:
            mid = (lo + hi) // 2
            _save_raw(im, path, fmt, mid)
            if os.path.getsize(path) <= limit_kb * 1024:
                best = mid
                lo = mid + 1
            else:
                hi = mid - 1
        if best is not None:
            _save_raw(im, path, fmt, best)
            return
        _save_raw(im, path, fmt, 1)
    cur = im
    for _ in range(8):
        if _fits(path, limit_kb):
            return
        w, h = cur.size
        if w < 32 or h < 32:
            break
        cur = cur.resize((max(1, int(w * 0.85)), max(1, int(h * 0.85))), Image.LANCZOS)
        _save_raw(cur, path, fmt, 1 if fmt != "png" else quality)


def _save_one(im, path, fmt, quality, limit_kb=0):
    _save_raw(im, path, fmt, quality)
    if limit_kb and not _fits(path, limit_kb):
        _shrink(im, path, fmt, quality, limit_kb)


def _save_raw(im, path, fmt, quality):
    if fmt == "png":
        im.save(_long(path), format="PNG", compress_level=6)
    elif fmt == "jpg":
        if im.mode == "RGBA":  # 透明铺白底
            bg = Image.new("RGB", im.size, (255, 255, 255))
            bg.paste(im, mask=im.split()[-1])
            im = bg
        q = max(1, min(100, int(quality)))
        if q >= 90:
            # 高画质走 4:4:4 不抽样；注意有些 Pillow 版本 subsampling=0 和 optimize 会冲突
            im.convert("RGB").save(_long(path), format="JPEG", quality=q, subsampling=0)
        else:
            im.convert("RGB").save(_long(path), format="JPEG", quality=q,
                                   subsampling=2, optimize=True)
    else:
        im.save(_long(path), format="WEBP", quality=max(1, int(quality)), method=4)


# ---------------------------------------------------------------- 节点

class SaveImagesByName:
    """IMAGE（可批量）→ 按名字建文件夹，文件夹内按序号保存。"""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "images": ("IMAGE",),
                "name": ("STRING", {"default": "", "multiline": False, "tooltip": _NAME_TIP}),
                "output_dir": ("STRING", {"default": "", "multiline": False, "tooltip": _DIR_TIP}),
                "folder_mode": (FOLDER_MODES, {"default": FOLDER_MODES[0], "tooltip": _FOLDER_TIP}),
                "naming": (NAMING, {"default": NAMING[0], "tooltip": _NAMING_TIP}),
                "format": (FORMATS, {"default": "png", "tooltip": _FMT_TIP}),
                "quality": ("INT", {"default": 95, "min": 1, "max": 100, "step": 1, "tooltip": _Q_TIP}),
                "max_size_kb": ("INT", {"default": 0, "min": 0, "max": 100000, "step": 10, "tooltip": _KB_TIP}),
                "index_padding": ("INT", {"default": 4, "min": 1, "max": 8, "step": 1, "tooltip": _PAD_TIP}),
                "auto_index": ("BOOLEAN", {"default": True, "tooltip": _AUTO_TIP}),
                "start_index": ("INT", {"default": 1, "min": 1, "max": 999999, "step": 1,
                                        "tooltip": "关闭自动接续时从这里开始"}),
                "name_prefix": ("STRING", {"default": "", "tooltip": "加在名字最前面（同时作用于文件夹名和文件名）"}),
                "name_suffix": ("STRING", {"default": "", "tooltip": "加在名字最后面"}),
            },
            "optional": {
                "mask": ("MASK", {"tooltip": "可选，接遮罩会存成 png 的透明通道"}),
            },
        }

    RETURN_TYPES = ("IMAGE", "STRING", "STRING")
    RETURN_NAMES = ("images", "folder", "files")
    FUNCTION = "save"
    CATEGORY = "图像工具/保存"
    OUTPUT_NODE = True

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        return float("NaN")

    def save(self, images, name, output_dir, folder_mode, naming, format, quality, max_size_kb,
             index_padding, auto_index, start_index, name_prefix, name_suffix, mask=None):
        folder, stem, warn = _prepare_folder(name, output_dir, name_prefix, name_suffix, folder_mode)

        pad = max(1, int(index_padding))
        idx = _next_index(folder, stem, naming) if auto_index else max(1, int(start_index))

        batch = len(images) if hasattr(images, "__len__") else 1
        paths, errors = [], []
        for i in range(batch):
            img_t = images[i]
            mask_t = None
            if mask is not None:
                try:
                    if hasattr(mask, "__len__") and len(mask) == batch:
                        mask_t = mask[i]
                    else:
                        mask_t = mask[0] if (hasattr(mask, "__len__") and len(mask) > 0) else mask
                except Exception:
                    mask_t = None

            num = idx + i
            fname = ("%0*d.%s" % (pad, num, format)) if naming.startswith("序号") \
                else ("%s_%0*d.%s" % (stem, pad, num, format))
            path = os.path.join(folder, fname)
            try:
                im = _to_pil(img_t, mask_t)
                _save_one(im, path, format, quality, int(max_size_kb or 0))
                paths.append(path)
            except Exception as e:
                errors.append("%s ← %s" % (fname, e))

        head = "[保存图片] "
        lines = []
        if warn:
            lines.append("[注意] " + warn)
            print(head + warn)
        if paths:
            lines.append("已保存 %d 张 → %s" % (len(paths), folder))
            lines.append("序号 %0*d.%s ~ %0*d.%s" % (pad, idx, format, pad, idx + len(paths) - 1, format))
            print(head + "已保存 %d 张到 %s" % (len(paths), folder))
        else:
            lines.append("没有图片被保存")
            print(head + "没有图片被保存")
        if errors:
            lines.append("失败 %d 张：" % len(errors))
            lines.extend("  " + e for e in errors)
            print(head + "失败 %d 张\n  %s" % (len(errors), "\n  ".join(errors)))

        return {"ui": {"text": ["\n".join(lines)]},
                "result": (images, folder, "\n".join(paths))}


NODE_CLASS_MAPPINGS = {
    "SaveImagesByName": SaveImagesByName,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "SaveImagesByName": "保存图片（按名字建文件夹+序号）",
}

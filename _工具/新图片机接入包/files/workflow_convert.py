# -*- coding: utf-8 -*-
"""
workflow_convert.py
===================
把 ComfyUI 的「UI 画布工作流 JSON」转换成「API 格式（prompt 字典）」，
并支持把正向提示词强制注入指定节点。

为什么需要它：
  ComfyUI 的 /prompt 接口只接受 API 格式（每个节点一个 class_type + inputs）。
  而 ComfyUI 界面里"保存"出来的 .json 是 UI 画布格式（nodes / links），
  两者结构完全不同，必须转换。

转换规则（基于本机 ComfyUI 导出的 UI JSON 实测）：
  1. 节点 inputs 中带 widget 标记的（widget 参数），值取自 widgets_values，
     按顺序对齐；并自动跳过 seed 后面的 fixed / randomize 等控制附加值。
  2. 带 link 的输入，转成 ["源节点ID", 输出槽位]。
  3. mode=4（bypass 旁路）与 mode=2（mute 静音）的节点会被裁剪或穿透。
  4. 只保留从输出节点向上游可达的节点，避免提交无用分支。
  5. 提交前按 /object_info 白名单清洗 inputs（去掉前端才会有的
     format.codec 这类派生键），避免 "unexpected input" 报错。
"""

import json
import urllib.request

CONTROL_VALUES = {"fixed", "increment", "decrement", "randomize"}

# 视为"产物输出"的节点类型
DEFAULT_OUTPUT_TYPES = {
    "SaveVideo",
    "VHS_VideoCombine",
    "SaveImage",
    "SaveImageFree",
    "PreviewImage",
    "SaveImagesByTxt",
}

# 纯前端展示 / 与落盘无关的节点类型，转换时直接丢弃
DISPLAY_ONLY_TYPES = {
    "Note",
    "MarkdownNote",
    "ShowText|pysssss",
    "easy cleanGpuUsed",
    "easy showAnything",
    # 随机取词节点：云端路径下提示词由 /claim 注入，它必须断开，
    # 否则会去扫本地 txt 目录（目录没配好就 FileNotFoundError 直接拖死整个图）
    "PromptRandomPick",
}


class ConvertError(RuntimeError):
    pass


# ----------------------------------------------------------------------
# ComfyUI 元信息
# ----------------------------------------------------------------------
def fetch_object_info(comfy_url, timeout=60):
    """拉取本机 ComfyUI 的节点定义（含每个节点的输入名与类型）。"""
    url = comfy_url.rstrip("/") + "/object_info"
    req = urllib.request.Request(url, headers={"User-Agent": "comfy-video-worker"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


# ----------------------------------------------------------------------
# 判断格式
# ----------------------------------------------------------------------
def is_api_format(data):
    """API 格式：顶层就是 {节点ID: {class_type, inputs}}。"""
    if not isinstance(data, dict) or not data:
        return False
    if "nodes" in data and isinstance(data.get("nodes"), list):
        return False
    return all(
        isinstance(v, dict) and "class_type" in v for v in data.values()
    )


def is_ui_format(data):
    return isinstance(data, dict) and isinstance(data.get("nodes"), list)


# ----------------------------------------------------------------------
# 图手术：开关输出节点、补线、删节点
# ----------------------------------------------------------------------
class Graph:
    def __init__(self, ui):
        self.ui = ui
        self.nodes = {n["id"]: n for n in ui.get("nodes", [])}
        # link_id -> (origin_id, origin_slot)
        self.links = {}
        for l in ui.get("links", []):
            if isinstance(l, list) and len(l) >= 5:
                self.links[l[0]] = (l[1], l[2])
            elif isinstance(l, dict):
                self.links[l["id"]] = (l["origin_id"], l["origin_slot"])
        self._next_link = max([l[0] for l in ui.get("links", []) if isinstance(l, list)] + [0]) + 1

    def by_type(self, *types):
        return [n for n in self.ui["nodes"] if n.get("type") in types]

    def set_mode(self, node, mode):
        node["mode"] = mode

    def connect(self, src_node, src_slot, dst_node, dst_slot):
        """在 dst_node 的第 dst_slot 个输入上建立一条来自 src_node 的连线。"""
        lid = self._next_link
        self._next_link += 1
        self.ui["links"].append([lid, src_node["id"], src_slot, dst_node["id"], dst_slot, "*"])
        self.links[lid] = (src_node["id"], src_slot)
        # 目标输入：清掉旧 link 并指向新 link
        if dst_slot < len(dst_node.get("inputs") or []):
            old_lid = dst_node["inputs"][dst_slot].get("link")
            if old_lid is not None:
                self._drop_link_from_source(old_lid)
            dst_node["inputs"][dst_slot]["link"] = lid
        # 源输出：登记
        outs = src_node.get("outputs") or []
        if src_slot < len(outs):
            outs[src_slot].setdefault("links", [])
            if outs[src_slot]["links"] is None:
                outs[src_slot]["links"] = []
            outs[src_slot]["links"].append(lid)

    def _drop_link_from_source(self, lid):
        src = self.links.get(lid)
        if src:
            node = self.nodes.get(src[0])
            if node:
                for o in node.get("outputs") or []:
                    if o.get("links") and lid in o["links"]:
                        o["links"].remove(lid)

    def remove_nodes(self, ids):
        ids = set(ids)
        self.ui["nodes"] = [n for n in self.ui["nodes"] if n["id"] not in ids]
        self.ui["links"] = [
            l for l in self.ui.get("links", [])
            if not (isinstance(l, list) and (l[1] in ids or l[3] in ids))
        ]
        for i in ids:
            self.nodes.pop(i, None)
        # 清掉残留的 link 引用
        for n in self.ui["nodes"]:
            for inp in n.get("inputs") or []:
                if inp.get("link") is not None and inp["link"] not in {
                    l[0] for l in self.ui["links"] if isinstance(l, list)
                }:
                    inp["link"] = None


def _bypass_node(g, node):
    """删除节点之前，把它上游接给下游，避免链路被切断。

    适用场景：被丢弃的节点其实是"直通"性质的（例如 easy cleanGpuUsed 清显存、
    easy showAnything 透传），下游还等着它喂数据。直接删掉会让下游输入变空，
    整条链断在这里，表现出来就是转换后只剩几个孤立节点。

    返回重连的连线数。找不到上游（或节点本身是终端出口）时返回 0，等于原样删除。
    """
    nid = node["id"]
    up = None
    for inp in node.get("inputs") or []:
        lid = inp.get("link")
        if lid is not None and lid in g.links:
            up = g.links[lid]
            break
    if up is None:
        return 0
    src = g.nodes.get(up[0])
    if not src:
        return 0
    # 收集这个节点所有输出被谁用了
    targets = []
    for o in node.get("outputs") or []:
        for lid in (o.get("links") or []):
            for l in g.ui.get("links", []):
                if isinstance(l, list) and l[0] == lid:
                    targets.append((l[3], l[4]))
                    break
    n = 0
    seen = set()
    for dst_id, dst_slot in targets:
        if dst_id == nid or (dst_id, dst_slot) in seen:
            continue
        seen.add((dst_id, dst_slot))
        dst = g.nodes.get(dst_id)
        if not dst:
            continue
        g.connect(src, up[1], dst, dst_slot)
        n += 1
    return n


def prepare_ui(ui, cfg=None, log=print):
    """
    针对「10 秒 t2v」工作流做标准化手术：
      - 启用被旁路的 CreateVideo / SaveVideo，并接好线
      - 丢弃会重复落盘的 SaveImagesByTxt / VHS_VideoCombine
      - 丢弃纯展示节点与下游清理节点
    这样产物统一由 SaveVideo 输出，worker 再去 /view 下载，避免双写 NAS。
    """
    cfg = cfg or {}
    g = Graph(ui)
    save_video = g.by_type("SaveVideo")
    create_video = g.by_type("CreateVideo")
    save_by_txt = g.by_type("SaveImagesByTxt")

    # VHS 会额外吐一个 gif，展示类节点不参与生成，一律丢掉。
    # SaveImagesByTxt 只在"已有 SaveVideo 出口"时丢掉（否则会双写）；
    # 如果工作流本来就靠它落盘（用户简化后的版本），必须保留。
    drop_types = {"VHS_VideoCombine"} | DISPLAY_ONLY_TYPES
    if save_video:
        drop_types.add("SaveImagesByTxt")
    drop_types |= set(cfg.get("drop_node_types") or [])

    # 1) 启用输出链
    for n in save_video + create_video:
        if n.get("mode", 0) != 0:
            log(f"[convert] 启用被旁路的节点 {n['id']}({n['type']})")
            g.set_mode(n, 0)

    # 2) SaveVideo 的上游若还是空的，接到 CreateVideo
    for sv in save_video:
        inputs = sv.get("inputs") or []
        if inputs and inputs[0].get("link") is None and create_video:
            log(f"[convert] 把 SaveVideo({sv['id']}) 接到 CreateVideo({create_video[0]['id']})")
            g.connect(create_video[0], 0, sv, 0)

    # 3) CreateVideo 的 images 输入若为空，接到最末端的图像节点
    for cv in create_video:
        inputs = cv.get("inputs") or []
        if inputs and inputs[0].get("link") is None:
            master = _find_image_src(g, save_by_txt)
            if master:
                log(f"[convert] 把 CreateVideo({cv['id']}).images 接到 {master['id']}({master['type']})")
                g.connect(master, 0, cv, 0)

    # 4) 删除重复落盘 / 纯展示节点（删除前先旁路，别把链断掉）
    rm = [n["id"] for n in g.by_type(*drop_types) if n["type"] != "SaveVideo"]
    if rm:
        bypassed = []
        for nid in list(rm):
            node = g.nodes.get(nid)
            if not node:
                continue
            k = _bypass_node(g, node)
            if k:
                bypassed.append(f"{nid}({node['type']})->{k}")
        if bypassed:
            log(f"[convert] 直通旁路: {', '.join(bypassed)}")
        log(f"[convert] 丢弃节点: {rm}")
        g.remove_nodes(rm)

    return ui


def _find_image_src(g, save_by_txt):
    """从 SaveImagesByTxt 的 images 输入往上找，拿它原本吃的那个图像节点。"""
    for n in save_by_txt:
        for inp in n.get("inputs") or []:
            if inp.get("name") == "images" and inp.get("link") is not None:
                src = g.links.get(inp["link"])
                if src:
                    return g.nodes.get(src[0])
    # 兜底：取 VAEDecode 的下游链末端（LayerColor 之类）
    for t in ("LayerColor: Brightness & Contrast", "easy imageScaleDown", "VAEDecode"):
        cand = g.by_type(t)
        if cand:
            return cand[0]
    return None


# ----------------------------------------------------------------------
# UI -> API
# ----------------------------------------------------------------------
def _widget_values(node):
    wv = node.get("widgets_values")
    if wv is None:
        return []
    if isinstance(wv, dict):
        return wv  # 有些节点（如 VHS）直接存 dict
    return list(wv)


def _build_inputs(node, g, log, info=None):
    """把一个 UI 节点转成 API 的 inputs 字典。"""
    inputs = {}
    wv = _widget_values(node)
    vi = 0
    widget_inputs = [x for x in (node.get("inputs") or []) if x.get("widget")]

    if isinstance(wv, dict):
        # dict 形态：键名即参数名
        for k, v in wv.items():
            inputs[k] = v
    else:
        for inp in widget_inputs:
            if vi >= len(wv):
                break
            val = wv[vi]
            vi += 1
            inputs[inp["name"]] = val
            # 跳过 seed 之后的 fixed/randomize 等控制值
            if vi < len(wv) and isinstance(wv[vi], str) and wv[vi] in CONTROL_VALUES:
                vi += 1
        # 兜底：有些自定义节点（如 rgthree 的 Seed）在序列化时干脆不写 inputs，
        # 只留一串 widgets_values，按 UI 顺序对不上任何槽位。这时改按 /object_info
        # 的必填参数顺序填字面值，否则节点会带着空 inputs 提交，报"缺少必填参数"。
        if not widget_inputs and wv and info:
            spec = (info.get("input") or {}).get("required") or {}
            for name, decl in spec.items():
                if vi >= len(wv):
                    break
                t = decl[0] if isinstance(decl, (list, tuple)) and decl else None
                if isinstance(t, list) or t == "COMBO":
                    continue  # 下拉/连线型的参数不会以裸值形式存在
                inputs[name] = wv[vi]
                vi += 1
                if vi < len(wv) and isinstance(wv[vi], str) and wv[vi] in CONTROL_VALUES:
                    vi += 1
        if vi < len(wv):
            log(f"[convert] 节点 {node['id']}({node['type']}) 有 {len(wv) - vi} 个未对齐的控件值，已忽略")

    # 连线输入（含被转成输入的 widget）覆盖字面值
    for inp in node.get("inputs") or []:
        if inp.get("link") is None:
            continue
        src = g.links.get(inp["link"])
        if not src:
            continue
        name = inp["name"]
        if "." in name:
            # 前端派生的动态子控件（format.codec 之类），API 里不存在
            continue
        inputs[name] = [str(src[0]), src[1]]
    return inputs


def _prune_unreachable(api, roots):
    """只保留从 roots 向上游可达的节点。"""
    keep = set()
    stack = [r for r in roots if r in api]
    while stack:
        nid = stack.pop()
        if nid in keep:
            continue
        keep.add(nid)
        for v in api[nid].get("inputs", {}).values():
            if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str):
                if v[0] in api and v[0] not in keep:
                    stack.append(v[0])
    return {k: v for k, v in api.items() if k in keep}


def _sanitize_against_object_info(api, object_info, log):
    """按节点定义白名单清洗 inputs，去掉非法键、补告警。"""
    for nid, node in api.items():
        ctype = node.get("class_type")
        info = object_info.get(ctype)
        if not info:
            log(f"[convert] 警告：本机没有节点类型 {ctype}（节点 {nid}），提交可能失败")
            continue
        spec = info.get("input") or {}
        allowed = set(spec.get("required") or {}) | set(spec.get("optional") or {})
        required = set(spec.get("required") or {})
        bad = [k for k in node["inputs"] if k not in allowed]
        for k in bad:
            node["inputs"].pop(k, None)
        if bad:
            log(f"[convert] 节点 {nid}({ctype}) 移除非法参数: {bad}")
        missing = [k for k in required if k not in node["inputs"]]
        if missing:
            log(f"[convert] 警告：节点 {nid}({ctype}) 缺少必填参数: {missing}")
    return api


def ui_to_api(ui, object_info, *, cfg=None, log=print):
    """UI 工作流字典 -> API prompt 字典。"""
    cfg = cfg or {}
    ui = prepare_ui(json.loads(json.dumps(ui)), cfg=cfg, log=log)  # 深拷贝后手术
    g = Graph(ui)

    # 正常参与执行的节点
    api = {}
    for n in ui["nodes"]:
        if n.get("mode", 0) in (2, 4):  # mute / bypass
            continue
        api[str(n["id"])] = {
            "class_type": n["type"],
            "inputs": _build_inputs(n, g, log, object_info.get(n["type"])),
            "_meta": {"title": n.get("title") or n["type"]},
        }

    # 输出根节点：优先 SaveVideo，其次 SaveImagesByTxt（工作流简化后常见），再退到通用输出类型
    out_types = set(cfg.get("output_node_types") or [])
    if not out_types:
        present = {n.get("type") for n in ui["nodes"]}
        for t in ("SaveVideo", "SaveImagesByTxt", "SaveImageFree", "SaveImage"):
            if t in present:
                out_types.add(t)
                break
    roots = [str(n["id"]) for n in ui["nodes"]
             if n.get("type") in out_types and str(n["id"]) in api]
    if not roots:
        roots = [nid for nid, nd in api.items()
                 if nd["class_type"] in DEFAULT_OUTPUT_TYPES]
    if not roots:
        raise ConvertError("工作流里找不到输出节点（SaveVideo / SaveImagesByTxt / SaveImage 等）")

    api = _prune_unreachable(api, roots)
    api = _sanitize_against_object_info(api, object_info, log)
    log(f"[convert] 转换完成：{len(api)} 个节点，输出根={roots}")
    return api


# ----------------------------------------------------------------------
# 提示词注入
# ----------------------------------------------------------------------
def inject_prompt(api, node_id, field, text, log=print):
    """把提示词写进指定节点的指定字段（强制覆盖连线）。"""
    node_id = str(node_id)
    if node_id not in api:
        raise ConvertError(
            f"提示词节点 {node_id} 不在转换结果里（可能被裁剪了），当前节点: {list(api)[:15]}"
        )
    inputs = api[node_id].setdefault("inputs", {})
    if field not in inputs:
        # 常见同义字段兜底
        for alt in ("text", "prompt", "positive", "string", "value"):
            if alt in inputs:
                log(f"[convert] 节点 {node_id} 没有 {field}，改用 {alt}")
                field = alt
                break
        else:
            raise ConvertError(f"节点 {node_id} 里没有可写入的提示词字段，现有: {list(inputs)}")
    inputs[field] = text
    log(f"[convert] 提示词已注入节点 {node_id}.{field}（{len(text)} 字）")
    return field


def inject_seed(api, node_id, seed, field="noise_seed"):
    node_id = str(node_id)
    if node_id in api and field in api[node_id].get("inputs", {}):
        api[node_id]["inputs"][field] = seed
        return True
    return False


# ----------------------------------------------------------------------
# 对外入口
# ----------------------------------------------------------------------
def load_workflow(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def detect_root_types(api):
    """按当前 API 图推断该用哪个输出节点做剪枝根。"""
    types = {nd.get("class_type") for nd in api.values()}
    for t in ("SaveVideo", "SaveImagesByTxt", "SaveImageFree", "SaveImage"):
        if t in types:
            return (t,)
    return tuple(t for t in DEFAULT_OUTPUT_TYPES if t in types) or ("SaveVideo",)


def prune_api(api, root_types=None, log=print):
    """注入提示词后再剪一次枝：把因断开连线而孤立的节点去掉。"""
    if not root_types:
        root_types = detect_root_types(api)
    roots = [nid for nid, nd in api.items() if nd["class_type"] in root_types]
    if not roots:
        return api
    before = len(api)
    api = _prune_unreachable(api, roots)
    if len(api) != before:
        dropped = before - len(api)
        log(f"[convert] 二次剪枝：移除 {dropped} 个孤立节点，剩 {len(api)} 个")
    return api


def validate_api(api, object_info, log=print):
    """
    纯静态校验：不向 ComfyUI 提交任何任务，只对照 /object_info 检查
      - 节点类型是否存在
      - 必填参数是否齐全
      - 连线指向的节点/槽位是否存在
      - 枚举值是否在允许范围内
    返回问题列表（空列表表示通过）。
    """
    problems = []
    for nid, node in api.items():
        ctype = node.get("class_type")
        info = object_info.get(ctype)
        if not info:
            problems.append(f"节点 {nid}: 本机不存在节点类型 {ctype}")
            continue
        spec = info.get("input") or {}
        required = spec.get("required") or {}
        optional = spec.get("optional") or {}
        allowed = set(required) | set(optional)

        for k in node.get("inputs", {}):
            if k not in allowed:
                problems.append(f"节点 {nid}({ctype}): 多出非法参数 {k}")
        for k in required:
            if k not in node.get("inputs", {}):
                problems.append(f"节点 {nid}({ctype}): 缺少必填参数 {k}")

        for k, v in node.get("inputs", {}).items():
            if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str):
                src_id, src_slot = v[0], v[1]
                if src_id not in api:
                    problems.append(f"节点 {nid}({ctype}).{k}: 连线指向不存在的节点 {src_id}")
                    continue
                outs = (object_info.get(api[src_id]["class_type"]) or {}).get("output") or []
                if isinstance(src_slot, int) and src_slot >= len(outs):
                    problems.append(
                        f"节点 {nid}({ctype}).{k}: 源节点 {src_id}({api[src_id]['class_type']}) 只有 {len(outs)} 个输出"
                    )
            else:
                # 字面值 -> 枚举校验
                rule = required.get(k) or optional.get(k)
                if isinstance(rule, list) and rule and isinstance(rule[0], list):
                    if v not in rule[0]:
                        problems.append(f"节点 {nid}({ctype}).{k}: 值 {v!r} 不在可选范围 {rule[0][:8]}")

    if problems:
        for p in problems:
            log(f"[校验] {p}")
    else:
        log(f"[校验] 静态校验通过：{len(api)} 个节点，参数与连线均合法")
    return problems


def build_api_prompt(workflow_path, comfy_url, prompt_text, *,
                     prompt_node_id="130", prompt_field="prompt",
                     seed=None, seed_node_id=None, cfg=None, log=print):
    """读取工作流文件（UI 或 API 均可），返回可直接 POST /prompt 的 prompt 字典。"""
    data = load_workflow(workflow_path)
    if is_api_format(data):
        api = data
        log("[convert] 已是 API 格式，跳过转换")
    elif is_ui_format(data):
        log("[convert] 检测到 UI 画布格式，开始转换 -> API")
        api = ui_to_api(data, fetch_object_info(comfy_url), cfg=cfg, log=log)
    else:
        raise ConvertError("无法识别的工作流 JSON 格式（既不是 nodes/links，也不是 class_type 映射）")

    inject_prompt(api, prompt_node_id, prompt_field, prompt_text, log=log)
    if seed is not None and seed_node_id:
        if inject_seed(api, seed_node_id, seed):
            log(f"[convert] seed 已设为 {seed}")
    api = prune_api(api, root_types=None, log=log)
    # 清掉 _meta 以外的前端字段，避免个别节点校验报错
    for nid, nd in api.items():
        if "_meta" in nd:
            nd["_meta"] = {"title": (nd.get("_meta") or {}).get("title", nd["class_type"])}
    return api


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="ComfyUI UI 工作流 -> API 格式")
    ap.add_argument("workflow")
    ap.add_argument("-o", "--output", default=None)
    ap.add_argument("--comfy", default="http://127.0.0.1:8188")
    ap.add_argument("--prompt-node", default="130")
    ap.add_argument("--prompt-field", default="prompt")
    ap.add_argument("--text", default="测试提示词")
    args = ap.parse_args()

    api = build_api_prompt(
        args.workflow, args.comfy, args.text,
        prompt_node_id=args.prompt_node, prompt_field=args.prompt_field,
    )
    out = args.output or "api_workflows/converted_api.json"
    with open(out, "w", encoding="utf-8") as f:
        json.dump(api, f, ensure_ascii=False, indent=2)
    print(f"已写入 {out}")

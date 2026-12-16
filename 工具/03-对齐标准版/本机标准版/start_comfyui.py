"""无窗口启动 ComfyUI（部署包通用版）。

配置来源：同目录 config.json
  runtime.comfy_root  ComfyUI 安装根（含 python\\ 与 ComfyUI\\main.py）
  runtime.comfy_args  启动参数

开机自启和看门狗拉起都走这里。若同目录 state\\autostart.off 存在，
说明用户用「看门狗开关.bat」关掉了自启，则直接跳过（--force 可绕过）。

用法：
  pythonw start_comfyui.py     # 正常启动（已在跑则跳过）
  python  start_comfyui.py --check   # 只检查路径与参数，不启动
  python  start_comfyui.py --force   # 忽略停用标记（人工手动拉起）
"""
import json
import os
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_ROOT = r"C:\cmofyui\ComfyUI-aki-v1.6"
DEFAULT_ARGS = ["--listen", "--preview-method", "none", "--reserve-vram", "2.0", "--cache-none"]


def load_runtime():
    """返回 (comfy_root, args)。配置缺失时退回默认值。"""
    root, args = DEFAULT_ROOT, list(DEFAULT_ARGS)
    cfg_path = os.path.join(HERE, "config.json")
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        runtime = cfg.get("runtime") or {}
        r = (runtime.get("comfy_root") or "").strip()
        if r:
            root = r
        a = runtime.get("comfy_args")
        if isinstance(a, list) and a:
            args = [str(x) for x in a]
    except Exception:
        pass
    return root, args


ROOT, ARGS = load_runtime()
EXE = os.path.join(ROOT, "python", "python.exe")
MAIN = os.path.join(ROOT, "ComfyUI", "main.py")
LOG = os.path.join(ROOT, "comfyui_autostart.log")
PAUSE = os.path.join(HERE, "state", "autostart.off")
CREATE_NO_WINDOW = 0x08000000
CHECK = "--check" in sys.argv
FORCE = "--force" in sys.argv


def already_running(port=8188, host="127.0.0.1", timeout=2.0):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        return s.connect_ex((host, port)) == 0


def log(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] [autostart] {msg}\n")
    except Exception:
        pass


def check():
    """给安装脚本做前置体检，输出全 ASCII，避免控制台 GBK 乱码。"""
    e_ok, m_ok = os.path.exists(EXE), os.path.exists(MAIN)
    print("comfy_root : %s" % ROOT)
    print("python.exe : %s" % ("OK" if e_ok else "MISSING -> " + EXE))
    print("main.py    : %s" % ("OK" if m_ok else "MISSING -> " + MAIN))
    print("args       : %s" % " ".join(ARGS))
    print("paused     : %s" % ("YES" if os.path.exists(PAUSE) else "no"))
    return 0 if (e_ok and m_ok) else 1


def main():
    if CHECK:
        return check()
    if os.path.exists(PAUSE) and not FORCE:
        log("自启已关闭（state\\autostart.off 存在），本次不启动 ComfyUI")
        return 0
    if already_running():
        log("ComfyUI 已在运行（8188 端口可连），跳过启动")
        return 0
    if not os.path.exists(EXE) or not os.path.exists(MAIN):
        log(f"启动文件缺失 ROOT={ROOT} EXE={os.path.exists(EXE)} MAIN={os.path.exists(MAIN)}")
        return 1

    cmd = [EXE, MAIN] + ARGS
    log("启动 ComfyUI: " + " ".join(cmd))
    with open(LOG, "a", encoding="utf-8", errors="ignore") as out:
        p = subprocess.Popen(
            cmd, cwd=ROOT, stdout=out, stderr=subprocess.STDOUT,
            creationflags=CREATE_NO_WINDOW,
        )
    # 等它把端口起来，最多 180 秒，便于日志里留下结论
    for _ in range(180):
        if already_running():
            log(f"ComfyUI 已就绪 PID={p.pid}")
            return 0
        if p.poll() is not None:
            log(f"ComfyUI 启动后退出，returncode={p.returncode}")
            return 1
        time.sleep(1)
    log(f"180 秒内未监听 8188，PID={p.pid} 仍在运行")
    return 0


if __name__ == "__main__":
    sys.exit(main())

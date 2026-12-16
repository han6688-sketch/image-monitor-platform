"""ComfyUI 看门狗：8188 掉了自动拉起，拉起后 worker 会自己恢复领单。

由计划任务每 2 分钟调用一次，只做三件事：
  1. 探测 http://127.0.0.1:8188/system_stats
  2. 判定"真死了"：端口压根没监听，且不是在启动中的静默期
  3. 调 start_comfyui.py 拉起，等端口就绪，结果写日志 + 飞书

设计原则：宁可不动作，也不误杀。所以：
  * 端口在监听但 HTTP 不响应 → 只告警，绝不重启（可能是显卡在算，也可能卡死）
  * comfyui_autostart.log 近 3 分钟有写入 → 认为正在启动，跳过
  * 两次拉起之间至少冷却 10 分钟，避免崩了又崩时疯狂刷进程
  * 独占锁文件，防止两个计划任务实例同时拉起
  * state\\autostart.off 存在 → 整体停用（连启动器也一起停），一个文件控制

ComfyUI 路径和端口都从同目录 config.json 读（runtime.comfy_root / comfy.url），
不再写死 C:\\cmofyui\\...，所以视频机、图片机共用同一份文件。

用法：
  pythonw comfy_watchdog.py            # 正常巡检（计划任务用）
  python comfy_watchdog.py --dry-run   # 只看结论，不动手
  python comfy_watchdog.py --force     # 忽略冷却、静默期和停用标记（人工排障）
  python comfy_watchdog.py --status    # 打印配置与当前状态，不动手
"""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(BASE, "config.json")
START_SCRIPT = os.path.join(BASE, "start_comfyui.py")
LOG_DIR = os.path.join(BASE, "logs")
LOG = os.path.join(LOG_DIR, "watchdog.log")
STATE_DIR = os.path.join(BASE, "state")
STATE = os.path.join(STATE_DIR, "watchdog_state.json")
LOCK = os.path.join(STATE_DIR, "watchdog.lock")
# 停用标记：存在即表示"不要自启、也不要自动拉起"
PAUSE = os.path.join(STATE_DIR, "autostart.off")

DEFAULT_COMFY_ROOT = r"C:\cmofyui\ComfyUI-aki-v1.6"


def load_cfg():
    """返回 (host, port, comfy_root)。配置读不到就用默认值。"""
    host, port, root = "127.0.0.1", 8188, DEFAULT_COMFY_ROOT
    try:
        with open(CONFIG, encoding="utf-8-sig") as f:
            cfg = json.load(f)
    except Exception:
        return host, port, root
    try:
        u = urllib.parse.urlparse((cfg.get("comfy") or {}).get("url") or "")
        if u.hostname:
            host = u.hostname
        if u.port:
            port = int(u.port)
    except Exception:
        pass
    r = ((cfg.get("runtime") or {}).get("comfy_root") or "").strip()
    if r:
        # 统一成反斜杠，避免 status 里出现 D:/x/y\z 这种混合样式
        root = os.path.normpath(r)
    return host, port, root


HOST, PORT, COMFY_ROOT = load_cfg()
COMFY_LOG = os.path.join(COMFY_ROOT, "comfyui_autostart.log")

COOLDOWN = 600          # 两次拉起的最小间隔（秒）
STARTUP_GRACE = 180     # 启动日志有写入的静默期（秒）
HTTP_TIMEOUT = 6
WAIT_READY = 240        # 拉起后最多等多久（秒），图片模型加载偏慢，给足

DRY = "--dry-run" in sys.argv
FORCE = "--force" in sys.argv
STATUS = "--status" in sys.argv


# ------------------------------------------------------------------ 基础设施
def log(msg):
    line = "[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line)
    try:
        if not os.path.isdir(LOG_DIR):
            os.makedirs(LOG_DIR)
        if os.path.exists(LOG) and os.path.getsize(LOG) > 1_500_000:
            try:
                os.replace(LOG, LOG + ".1")
            except Exception:
                pass
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def load_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"last_launch": 0, "launches": 0, "last_alert": 0, "down_since": 0}


def save_state(st):
    try:
        if not os.path.isdir(STATE_DIR):
            os.makedirs(STATE_DIR)
        tmp = STATE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
        os.replace(tmp, STATE)
    except Exception:
        pass


def pid_alive(pid):
    try:
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
        if not h:
            return False
        ctypes.windll.kernel32.CloseHandle(h)
        return True
    except Exception:
        return True


def take_lock():
    """独占锁，避免并发拉起。写进 PID，宿主进程已死则立刻接管。"""
    try:
        if not os.path.isdir(STATE_DIR):
            os.makedirs(STATE_DIR)
        if os.path.exists(LOCK):
            old = ""
            try:
                with open(LOCK, encoding="utf-8") as f:
                    old = f.read().strip()
            except Exception:
                pass
            alive = old.isdigit() and pid_alive(old)
            if alive and (time.time() - os.path.getmtime(LOCK)) < 600:
                return None
            try:
                os.remove(LOCK)
            except Exception:
                return None
        fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        return fd
    except FileExistsError:
        return None
    except Exception:
        return None


def drop_lock(fd):
    try:
        if fd is not None:
            os.close(fd)
    except Exception:
        pass
    try:
        os.remove(LOCK)
    except Exception:
        pass


# ------------------------------------------------------------------ 探测
def http_ok(timeout=None):
    """能拿到 /system_stats 才算真活着（端口在但算不动的情况探测不到）。"""
    try:
        with urllib.request.urlopen("http://%s:%d/system_stats" % (HOST, PORT),
                                    timeout=timeout or HTTP_TIMEOUT) as r:
            return r.status == 200
    except Exception:
        return False


def port_open():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(2.0)
    try:
        return s.connect_ex((HOST, PORT)) == 0
    finally:
        s.close()


def startup_in_progress():
    """正在启动中的判据：日志最近有写入，且尾部还有 start_comfyui 写的启动标记。

    只按 mtime 判断会把"刚崩掉"误当成"正在启动"（崩之前日志一直在写），
    所以再看一眼尾部有没有 "启动 ComfyUI" 这行——它只在启动那一刻写入，
    正常出片时的进度条会很快把它顶出尾部。
    """
    try:
        if (time.time() - os.path.getmtime(COMFY_LOG)) >= STARTUP_GRACE:
            return False
        with open(COMFY_LOG, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 4000))
            tail = f.read().decode("utf-8", "ignore")
        return "启动 ComfyUI" in tail
    except Exception:
        return False


def seconds_since_log():
    try:
        return int(time.time() - os.path.getmtime(COMFY_LOG))
    except Exception:
        return -1


def paused():
    return os.path.exists(PAUSE)


def pause_reason():
    try:
        with open(PAUSE, encoding="utf-8-sig") as f:
            return f.read().strip().replace("\n", " ")
    except Exception:
        return ""


# ------------------------------------------------------------------ 通知
def feishu(text):
    try:
        with open(CONFIG, encoding="utf-8-sig") as f:
            cfg = json.load(f)
    except Exception:
        return
    n = cfg.get("notify") or {}
    hook = (n.get("feishu_webhook") or "").strip()
    if not n.get("enabled") or not hook:
        return
    inst = ((cfg.get("runtime") or {}).get("instance_name") or "").strip()
    body = json.dumps({"msg_type": "text",
                       "content": {"text": ("【%s】" % inst if inst else "") + text}},
                      ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(hook, data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=8).read()
    except Exception as e:
        log("飞书通知失败: %s" % e)


# ------------------------------------------------------------------ 主流程
def show_status():
    st = load_state()
    print("看门狗状态")
    print("  程序目录    : %s" % BASE)
    print("  ComfyUI 根  : %s" % COMFY_ROOT)
    print("  探测地址    : http://%s:%d" % (HOST, PORT))
    if paused():
        r = pause_reason()
        print("  自启看守    : 已停用（state\\autostart.off%s）" % ("：" + r if r else ""))
    else:
        print("  自启看守    : 已启用")
    print("  端口        : %s" % ("在监听" if port_open() else "未监听"))
    print("  HTTP 探测   : %s" % ("正常" if http_ok() else "无响应"))
    if st.get("down_since"):
        print("  停机自      : %s（已 %d 分钟）"
              % (time.strftime("%m-%d %H:%M", time.localtime(st["down_since"])),
                 int((time.time() - st["down_since"]) / 60)))
    print("  累计拉起    : %d 次；上次拉起 %s"
          % (st.get("launches", 0),
             time.strftime("%m-%d %H:%M", time.localtime(st["last_launch"]))
             if st.get("last_launch") else "从未"))
    print("  启动日志    : %s（%d 秒前写入）" % (COMFY_LOG, seconds_since_log()))
    return 0


def main():
    if STATUS:
        return show_status()

    if paused() and not FORCE:
        if DRY:
            print("结论: 已停用（state\\autostart.off），跳过")
            return 0
        # 停用期间静默退出，最多每小时记一条，别把日志刷满
        st = load_state()
        if time.time() - st.get("last_pause_log", 0) > 3600:
            r = pause_reason()
            log("自启看守已停用（state\\autostart.off%s），本轮跳过；恢复请双击「看门狗开关.bat」"
                % ("：" + r if r else ""))
            st["last_pause_log"] = time.time()
            save_state(st)
        return 0

    fd = take_lock()
    if fd is None:
        log("另一个看门狗实例在跑，本轮跳过")
        return 0

    st = load_state()
    now = time.time()
    try:
        # 1. 正常
        if http_ok():
            if st.get("down_since"):
                log("ComfyUI 已恢复正常（8188 可访问），停机 %d 秒"
                    % int(now - st["down_since"]))
                feishu("ComfyUI 已恢复正常，继续领单")
                st["down_since"] = 0
                st["last_ping"] = now
            elif now - st.get("last_ping", 0) > 1800:
                # 正常时每 30 分钟留一条心跳，方便确认看门狗还活着
                log("巡检正常：8188 可访问")
                st["last_ping"] = now
            save_state(st)
            if DRY:
                print("结论: 正常，无需处理")
            return 0

        # 2. 异常
        if not st.get("down_since"):
            st["down_since"] = now
        down_min = int((now - st["down_since"]) / 60)

        if port_open():
            log("警告: 8188 端口在监听但 HTTP 不响应（可能卡死，已停机 %d 分钟），本轮不重启"
                % down_min)
            if now - st.get("last_alert", 0) > 1800:
                feishu("ComfyUI 端口在但不响应（已 %d 分钟），疑似卡死，请人工看一下" % down_min)
                st["last_alert"] = now
            save_state(st)
            return 0

        silent = seconds_since_log()
        cooling = int(COOLDOWN - (now - st.get("last_launch", 0)))

        if DRY:
            print("结论: 8188 未监听（端口都没起）")
            print("  启动日志最后写入: %s 秒前" % silent)
            if startup_in_progress() and not FORCE:
                print("  判断: 正在启动中，跳过")
            elif cooling > 0 and not FORCE:
                print("  判断: 冷却中，还剩 %d 秒" % cooling)
            else:
                print("  判断: 判定死亡，应当拉起")
            return 0

        if startup_in_progress() and not FORCE:
            log("8188 未监听，但日志尾部有启动标记（%d 秒前有写入），判定正在启动，跳过" % silent)
            save_state(st)
            return 0

        if cooling > 0 and not FORCE:
            log("8188 未监听，冷却中（还剩 %d 秒），跳过" % cooling)
            save_state(st)
            return 0

        # 3. 拉起
        if not os.path.exists(START_SCRIPT):
            log("找不到 start_comfyui.py，无法拉起: " + START_SCRIPT)
            save_state(st)
            return 1

        # 先确认安装路径对，否则拉起必然失败，还会白等 WAIT_READY 秒
        main_py = os.path.join(COMFY_ROOT, "ComfyUI", "main.py")
        comfy_py = os.path.join(COMFY_ROOT, "python", "python.exe")
        if not (os.path.exists(main_py) and os.path.exists(comfy_py)):
            log("ComfyUI 路径不对，放弃拉起：%s（main.py=%s python.exe=%s）"
                "—— 请检查 config.json 的 runtime.comfy_root"
                % (COMFY_ROOT, os.path.exists(main_py), os.path.exists(comfy_py)))
            if now - st.get("last_alert", 0) > 1800:
                feishu("ComfyUI 掉了，但本机找不到安装目录（%s），无法自动拉起" % COMFY_ROOT)
                st["last_alert"] = now
            save_state(st)
            return 1

        log("8188 未监听，已停机约 %d 分钟，开始拉起 ComfyUI" % down_min)
        st["last_launch"] = now
        st["launches"] = st.get("launches", 0) + 1
        save_state(st)

        py = sys.executable or "python.exe"
        t0 = time.time()
        try:
            r = subprocess.run([py, START_SCRIPT], cwd=BASE,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               timeout=WAIT_READY + 60,
                               creationflags=0x08000000)  # CREATE_NO_WINDOW
            tail = (r.stdout or b"").decode("utf-8", "ignore").strip().splitlines()
            if tail:
                log("start_comfyui 输出: " + tail[-1])
        except Exception as e:
            log("调用 start_comfyui.py 失败: %s" % e)

        # 4. 验收
        ok = False
        deadline = time.time() + WAIT_READY
        while time.time() < deadline:
            if http_ok(timeout=3):
                ok = True
                break
            time.sleep(2)
        cost = int(time.time() - t0)

        if ok:
            log("自愈成功: ComfyUI 已就绪，用时 %d 秒（累计第 %d 次拉起）"
                % (cost, st["launches"]))
            feishu("ComfyUI 掉了（停机约 %d 分钟），已自动重启成功，用时 %d 秒"
                   % (down_min, cost))
            st["down_since"] = 0
        else:
            log("自愈失败: %d 秒内 8188 仍未就绪（累计第 %d 次）" % (cost, st["launches"]))
            feishu("ComfyUI 自动重启失败（%d 秒内未就绪），需要人工介入" % cost)
        save_state(st)
        return 0 if ok else 1
    finally:
        drop_lock(fd)


if __name__ == "__main__":
    sys.exit(main())

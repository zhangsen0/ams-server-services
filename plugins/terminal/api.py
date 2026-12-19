#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AMS Web 终端插件后端 —— 瘦客户端，真正的 shell 在 daemon.py 里。

这里只做三件事：
  1. 把前端的请求转给 unix socket（daemon 挂掉就自动拉起一次）；
  2. 用插件配置（P_ENABLED 等）控制「终端总开关」；
  3. 把 daemon 的异常翻译成人话，别把 traceback 丢给用户。
"""

import json
import os
import socket
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "_shared"))
from ams_api import Ams, AmsError  # noqa: E402

a = Ams("terminal")
HERE = os.path.dirname(os.path.abspath(__file__))


def sock_path():
    return a.conf("P_SOCKET", "") or os.environ.get("AMS_TERM_SOCKET") or "/run/ams-terminal.sock"


def enabled():
    return a.conf_bool("P_ENABLED", False)


def call(req, timeout=15, auto_start=True):
    path = sock_path()
    for attempt in (0, 1):
        try:
            sk = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sk.settimeout(timeout)
            sk.connect(path)
            sk.sendall((json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
            data = b""
            while b"\n" not in data:
                chunk = sk.recv(65536)
                if not chunk:
                    break
                data += chunk
            sk.close()
            break
        except (OSError, socket.timeout) as exc:
            if attempt == 0 and auto_start:
                start_daemon()
                continue
            raise AmsError("终端服务不可用（%s）：%s" % (path, exc))
    try:
        resp = json.loads(data.decode("utf-8", "replace"))
    except ValueError:
        raise AmsError("终端服务返回了非 JSON 内容")
    if resp.get("error"):
        raise AmsError(resp["error"])
    return resp


def daemon_state():
    pid = 0
    pidfile = os.path.join(a.state_dir, "ams-terminal.pid")
    try:
        with open(pidfile, encoding="ascii") as fh:
            pid = int(fh.read().strip() or 0)
    except (OSError, ValueError):
        pid = 0
    return {"pid": pid, "alive": a.pid_alive(pid), "socket": sock_path(),
            "socket_exists": os.path.exists(sock_path())}


def start_daemon():
    if daemon_state()["alive"]:
        return {"ok": True, "detail": "已在运行"}
    if not a.conf_bool("P_ENABLED", False):
        raise AmsError("终端未启用：先把插件参数「启用终端」设为 1")
    env = dict(os.environ)
    env.update({"AMS_TERM_SOCKET": sock_path(), "AMS_TERM_ENABLED": "1",
                "AMS_TERM_MAX": str(a.conf_int("P_MAX_SESSIONS", 3, 1, 20)),
                "AMS_TERM_IDLE": str(a.conf_int("P_IDLE", 1800, 60, 86400))})
    logdir = os.path.join(a.log_dir, "terminal")
    a.mkdir(logdir)
    logfile = open(os.path.join(logdir, "daemon.log"), "ab")
    proc = subprocess.Popen([sys.executable, os.path.join(HERE, "daemon.py")],
                            stdout=logfile, stderr=logfile, env=env,
                            cwd=HERE, start_new_session=True, close_fds=True)
    time.sleep(0.6)
    if proc.poll() is not None:
        raise AmsError("终端守护进程启动失败，见 %s/daemon.log" % logdir)
    a.mkdir(a.state_dir)
    with open(os.path.join(a.state_dir, "ams-terminal.pid"), "w", encoding="ascii") as fh:
        fh.write(str(proc.pid))
    return {"ok": True, "pid": proc.pid, "detail": "终端服务已启动"}


def stop_daemon():
    st = daemon_state()
    if not st["alive"]:
        return {"ok": True, "detail": "本来就没在跑"}
    try:
        os.kill(st["pid"], 15)
    except OSError as exc:
        raise AmsError("停止失败：" + str(exc))
    time.sleep(0.3)
    return {"ok": True, "detail": "已停止"}


# ---------------------------------------------------------------- 端点
def ep_status(_p):
    st = daemon_state()
    info = {"enabled": enabled(), "max_sessions": a.conf_int("P_MAX_SESSIONS", 3),
            "idle": a.conf_int("P_IDLE", 1800), "shell": a.conf("P_SHELL", "/bin/bash"),
            "sessions": [], "sessions_total": 0, "warn": ""}
    info.update(st)
    if st["socket_exists"] and st["alive"]:
        try:
            resp = call({"op": "ping"}, timeout=5, auto_start=False)
            info["daemon"] = resp
            listed = call({"op": "list"}, timeout=5, auto_start=False)
            info["sessions"] = listed.get("items") or []
            info["sessions_total"] = len(info["sessions"])
        except AmsError as exc:
            info["error"] = str(exc)
    if not enabled():
        info["warn"] = ("终端默认关闭。开启后任何登录面板的人都能拿到 root shell —— 只在必要时打开，用完关掉。"
                        " 打开方式：插件「参数」里把「启用终端」设为 1。")
    return info


def ep_start(_p):
    a.need_root()
    return start_daemon()


def ep_stop(_p):
    a.need_root()
    return stop_daemon()


def ep_open(p):
    if not enabled():
        raise AmsError("终端未启用：先把插件参数「启用终端」设为 1")
    req = {"op": "open", "shell": str(p.get("shell") or a.conf("P_SHELL", "/bin/bash")),
           "cwd": str(p.get("cwd") or "/root"),
           "rows": int(p.get("rows") or 24), "cols": int(p.get("cols") or 80)}
    if not p.get("cwd") and a.conf("P_CWD", ""):
        req["cwd"] = a.conf("P_CWD", "")
    return call(req, timeout=20)


def ep_read(p):
    return call({"op": "read", "id": p.get("id"), "off": int(p.get("off") or 0)}, timeout=15)


def ep_write(p):
    data = str(p.get("data") or "")
    if len(data) > 8192:
        raise AmsError("单次输入太长（上限 8192 字符）")
    return call({"op": "write", "id": p.get("id"), "data": data}, timeout=15)


def ep_resize(p):
    return call({"op": "resize", "id": p.get("id"),
                 "rows": int(p.get("rows") or 24), "cols": int(p.get("cols") or 80)})


def ep_close(p):
    return call({"op": "close", "id": p.get("id")}, timeout=10)


ROUTES = {
    "status": ep_status,
    "start": ep_start,
    "stop": ep_stop,
    "open": ep_open,
    "read": ep_read,
    "write": ep_write,
    "resize": ep_resize,
    "close": ep_close,
}

if __name__ == "__main__":
    a.main(ROUTES)

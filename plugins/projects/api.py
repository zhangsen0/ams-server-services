#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AMS 项目管理器 —— Node / Python / Java / Go / 静态 / shell 项目托管。

对标宝塔的「Node / Python / Java / Go 项目管理器 + Supervisor 管理器」：
  * 真源 `<confdir>/plugins/projects/<id>.json`（元数据）+ `<id>.env`（环境变量，600）
    + `<id>.cmd`（真正的启动命令，shell 文件，避开 systemd 的引号/% 转义地狱）；
  * 守护：有 systemd 写 `ams-proj-<id>.service`，没有则 Popen + pidfile（同一套 pidfile
    路径，所以 svc_state 两种模式都能判活）；
  * 运行时（node/npm、python3-venv、JRE、golang）由面板按钮 apt 安装，装不装、装几个
    是用户的事 —— 这里只提示占用。

安全边界：项目命令以 root 运行，等同宝塔项目管理器。面板账号 = root，别开弱密码。
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "_shared"))
from ams_api import Ams, AmsError  # noqa: E402

a = Ams("projects")

PROJ = os.path.join(a.conf_dir, "plugins", "projects")
UNIT_DIR = os.environ.get("AMS_PROJ_UNIT_DIR") or "/etc/systemd/system"
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,23}$")
KINDS = ("node", "python", "java", "go", "static", "shell")
BAD_CWD = ("/proc", "/sys", "/dev", "/boot")

RUNTIME = {
    "node": ("Node.js", ["nodejs", "npm"], "node", ["-v"], 128),
    "python": ("Python", ["python3", "python3-venv", "python3-pip"], "python3", ["-V"], 64),
    "java": ("JRE", ["default-jre-headless"], "java", ["-version"], 256),
    "go": ("Go", ["golang-go"], "go", ["version"], 96),
}

DEFAULT_CMD = {
    "node": "node app.js",
    "python": "python3 main.py",
    "java": "java -jar app.jar",
    "go": "./main",
    "static": "python3 -m http.server 8081 --directory .",
    "shell": "",
}


# ------------------------------------------------------------------ 基础
def use_systemd():
    if os.environ.get("AMS_PROJ_SYSTEMD") == "0":
        return False
    return a.have("systemctl") and os.path.isdir("/run/systemd/system")


def unit_name(pid):
    return "ams-proj-" + pid


def paths(pid):
    return {
        "meta": os.path.join(PROJ, pid + ".json"),
        "env": os.path.join(PROJ, pid + ".env"),
        "cmd": os.path.join(PROJ, pid + ".cmd"),
        "log": os.path.join(a.log_dir, "proj-" + pid + ".log"),
        "pid": os.path.join(a.state_dir, unit_name(pid) + ".pid"),
    }


def load(pid):
    if not ID_RE.match(pid or ""):
        raise AmsError("非法项目 ID")
    try:
        with open(paths(pid)["meta"], encoding="utf-8") as fh:
            return json.load(fh)
    except OSError:
        raise AmsError("项目不存在：%s" % pid)
    except ValueError:
        raise AmsError("项目配置损坏：%s" % pid)


def save_meta(pid, data):
    a.mkdir(PROJ, 0o700)
    path = paths(pid)["meta"]
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def all_ids():
    try:
        names = os.listdir(PROJ)
    except OSError:
        return []
    return sorted(n[:-5] for n in names if n.endswith(".json") and ID_RE.match(n[:-5]))


def parse_env(text):
    """校验并规整 KEY=VALUE 多行文本；非法键名在落盘前就拒绝。"""
    lines = []
    for raw in str(text or "").splitlines():
        raw = raw.strip()
        if not raw or raw.startswith("#") or "=" not in raw:
            continue
        key, val = raw.split("=", 1)
        key = key.strip()
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$", key):
            raise AmsError("环境变量名非法：%s" % key)
        lines.append("%s=%s" % (key, val.strip()))
    return lines


def write_runtime_files(p):
    """把环境变量与启动命令落成两个文件：env 给 systemd 用，cmd 给 sh 用。"""
    per = paths(p["id"])
    lines = parse_env(p.get("env"))
    a.write_text(per["env"], "\n".join(lines) + ("\n" if lines else ""), 0o600)
    cmd = str(p.get("cmd") or "").strip()
    if not cmd:
        raise AmsError("启动命令不能为空")
    a.write_text(per["cmd"], "#!/bin/sh\n# AMS 项目管理器生成：%s\n%s\nexit $?\n" % (p["name"], cmd), 0o700)


def write_unit(p):
    per = paths(p["id"])
    unit = unit_name(p["id"])
    restart = "always" if p.get("auto_restart", True) else "no"
    body = (
        "[Unit]\n"
        "Description=AMS project %s (%s)\n"
        "After=network-online.target\n\n"
        "[Service]\n"
        "Type=simple\n"
        "WorkingDirectory=%s\n"
        "EnvironmentFile=-%s\n"
        "ExecStart=/bin/sh %s\n"
        "Restart=%s\n"
        "RestartSec=5\n"
        "LimitNOFILE=65535\n"
        "StandardOutput=append:%s\n"
        "StandardError=append:%s\n\n"
        "[Install]\n"
        "WantedBy=multi-user.target\n"
    ) % (p["name"], p["id"], p["cwd"], per["env"], per["cmd"], restart, per["log"], per["log"])
    path = os.path.join(UNIT_DIR, unit + ".service")
    a.write_text(path, body, 0o644)
    return unit


def env_for(p):
    env = dict(os.environ)
    env.setdefault("LANG", "C.UTF-8")
    try:
        with open(paths(p["id"])["env"], encoding="utf-8") as fh:
            for line in fh:
                if "=" in line:
                    k, v = line.rstrip("\n").split("=", 1)
                    env[k] = v
    except OSError:
        pass
    return env


def log_open(p):
    a.mkdir(a.log_dir, 0o755)
    return open(paths(p["id"])["log"], "ab", buffering=0)


def start(p):
    per = paths(p["id"])
    write_runtime_files(p)
    a.mkdir(p["cwd"], 0o755) if not os.path.isdir(p["cwd"]) else None
    if use_systemd():
        unit = write_unit(p)
        a.run(["/bin/systemctl", "daemon-reload"], timeout=60)
        res = a.run(["/bin/systemctl", "restart", unit + ".service"], timeout=120)
        if not res.ok:
            raise AmsError("启动失败：" + (res.first_line() or "systemctl 出错"))
        return {"ok": True, "mode": "systemd", "unit": unit}
    if pid_alive(p["id"]):
        return {"ok": True, "mode": "nohup", "msg": "已在运行"}
    fh = log_open(p)
    try:
        proc = subprocess.Popen(["/bin/sh", per["cmd"]], cwd=p["cwd"], env=env_for(p),
                                stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                start_new_session=True)
    finally:
        fh.close()
    a.mkdir(a.state_dir, 0o755)
    with open(per["pid"], "w", encoding="ascii") as fh:
        fh.write(str(proc.pid))
    time.sleep(0.6)
    if proc.poll() is not None:
        try:
            os.unlink(per["pid"])
        except OSError:
            pass
        tail = a.tail(per["log"], 8)
        raise AmsError("启动后立即退出（退出码 %s）：%s" % (proc.returncode, tail or "无日志"))
    return {"ok": True, "mode": "nohup", "pid": proc.pid}


def stop(p):
    per = paths(p["id"])
    if use_systemd():
        a.run(["/bin/systemctl", "stop", unit_name(p["id"]) + ".service"], timeout=90)
    pid = read_pid(p["id"])
    if pid and a.pid_alive(pid):
        try:
            os.killpg(pid, 15) if os.getpgid(pid) == pid else os.kill(pid, 15)
        except OSError:
            pass
        for _ in range(20):
            if not a.pid_alive(pid):
                break
            time.sleep(0.1)
        if a.pid_alive(pid):
            try:
                os.kill(pid, 9)
            except OSError:
                pass
    try:
        os.unlink(per["pid"])
    except OSError:
        pass
    return {"ok": True}


def read_pid(pid):
    try:
        with open(paths(pid)["pid"], encoding="ascii") as fh:
            return int(fh.read().strip() or 0)
    except (OSError, ValueError):
        return 0


def pid_alive(pid):
    num = read_pid(pid)
    return a.pid_alive(num)


def state(p):
    if use_systemd():
        st = a.svc_state(unit_name(p["id"]))
        if st:
            return st
    return "active" if pid_alive(p["id"]) else "inactive"


def runtime_versions():
    out = {}
    for key, (label, pkgs, binary, argv, _mem) in RUNTIME.items():
        path = a.which(binary)
        out[key] = {"label": label, "installed": bool(path), "version": "", "packages": pkgs}
        if path:
            res = a.run([path] + argv, timeout=15)
            out[key]["version"] = res.first_line()[:80]
    return out


# ------------------------------------------------------------------ 端点
def ep_status(payload):
    rows = []
    for pid in all_ids():
        try:
            p = load(pid)
        except AmsError:
            continue
        rows.append({"id": pid, "name": p.get("name", ""), "kind": p.get("kind", ""),
                     "state": state(p), "port": p.get("port", 0)})
    running = sum(1 for r in rows if r["state"] in ("active", "running"))
    return {
        "ok": True, "total": len(rows), "running": running,
        "mode": "systemd" if use_systemd() else "nohup",
        "runtimes": runtime_versions(), "warn": a.mem_hint(128, "常驻项目进程"),
    }


def ep_list(payload):
    rows = []
    for pid in all_ids():
        try:
            p = load(pid)
        except AmsError:
            continue
        rows.append({
            "id": pid, "name": p.get("name", ""), "kind": p.get("kind", ""),
            "cwd": p.get("cwd", ""), "cmd": p.get("cmd", ""), "port": p.get("port", 0),
            "auto_restart": bool(p.get("auto_restart", True)),
            "state": state(p), "pid": read_pid(pid),
            "updated": p.get("updated", ""), "note": p.get("note", ""),
        })
    return {"ok": True, "rows": rows, "total": len(rows), "dir": PROJ}


def ep_save(payload):
    a.need_root()
    name = a.need_str(payload, "name", None, 64)
    pid = str(payload.get("id") or "").strip().lower()
    if not pid:
        base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:16] or "app"
        pid = base
        n = 1
        while pid in all_ids():
            n += 1
            pid = "%s-%d" % (base, n)
    if not ID_RE.match(pid):
        raise AmsError("项目 ID 只能用小写字母/数字/减号，24 字符以内")
    kind = str(payload.get("kind") or "node").lower()
    if kind not in KINDS:
        raise AmsError("类型只能是：%s" % " / ".join(KINDS))
    cwd = str(payload.get("cwd") or "").strip()
    if not cwd.startswith("/"):
        raise AmsError("项目目录必须是绝对路径")
    cwd = os.path.normpath(cwd)
    if cwd == "/" or cwd in BAD_CWD or cwd.startswith(tuple(b + "/" for b in BAD_CWD)):
        raise AmsError("项目目录不能是系统目录：%s" % cwd)
    if payload.get("create_dir", True) and not os.path.isdir(cwd):
        a.mkdir(cwd, 0o755)
    if not os.path.isdir(cwd):
        raise AmsError("项目目录不存在：%s" % cwd)
    cmd = str(payload.get("cmd") or "").strip() or DEFAULT_CMD.get(kind, "")
    if not cmd:
        raise AmsError("启动命令不能为空")
    if len(cmd) > 1000:
        raise AmsError("启动命令太长")
    port = int(payload.get("port") or 0)
    if port < 0 or port > 65535:
        raise AmsError("端口范围 0–65535")
    parse_env(payload.get("env"))          # 先校验，别把半截配置落盘
    existed = pid in all_ids()
    data = {
        "id": pid, "name": name, "kind": kind, "cwd": cwd, "cmd": cmd,
        "port": port, "env": str(payload.get("env") or "")[:8000],
        "auto_restart": bool(payload.get("auto_restart", True)),
        "note": str(payload.get("note") or "")[:120],
        "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    save_meta(pid, data)
    write_runtime_files(data)
    out = {"ok": True, "id": pid, "created": not existed}
    if existed and state(data) in ("active", "running"):
        start(data)
        out["restarted"] = True
    return out


def ep_remove(payload):
    a.need_root()
    pid = str(payload.get("id") or "")
    p = load(pid)
    if str(payload.get("confirm") or "") != pid:
        raise AmsError("需要输入项目 ID 确认删除")
    stop(p)
    if use_systemd():
        unit = unit_name(pid) + ".service"
        a.run(["/bin/systemctl", "disable", unit], timeout=60)
        try:
            os.unlink(os.path.join(UNIT_DIR, unit))
        except OSError:
            pass
        a.run(["/bin/systemctl", "daemon-reload"], timeout=60)
    for key in ("meta", "env", "cmd", "pid"):
        try:
            os.unlink(paths(pid)[key])
        except OSError:
            pass
    return {"ok": True, "removed": pid}


def ep_svc(payload):
    a.need_root()
    pid = str(payload.get("id") or "")
    p = load(pid)
    action = str(payload.get("action") or "")
    if action == "start":
        out = start(p)
    elif action in ("stop", "restart"):
        if action == "restart":
            stop(p)
            out = start(p)
        else:
            out = stop(p)
    else:
        raise AmsError("action 只能是 start/stop/restart")
    out.update({"ok": True, "id": pid, "state": state(p)})
    return out


def ep_logs(payload):
    p = load(str(payload.get("id") or ""))
    lines = a.conf_int("P_LOG_LINES", 200, 10, 2000)
    return {"ok": True, "path": paths(p["id"])["log"], "text": a.tail(paths(p["id"])["log"], lines)}


def ep_log_clear(payload):
    p = load(str(payload.get("id") or ""))
    path = paths(p["id"])["log"]
    a.write_text(path, "", 0o644)
    return {"ok": True, "path": path}


def ep_runtime_install(payload):
    a.need_root()
    which = str(payload.get("runtime") or "").lower()
    if which not in RUNTIME:
        raise AmsError("runtime 只能是：%s" % " / ".join(RUNTIME))
    label, pkgs, binary, argv, mem = RUNTIME[which]
    hint = a.mem_hint(mem, label)
    if a.which(binary):
        return {"ok": True, "already": True, "msg": "%s 已安装" % label, "hint": hint}
    a.pkg_install(pkgs)
    if not a.which(binary):
        raise AmsError("%s 安装后仍找不到 %s 命令（看 apt 输出）" % (label, binary))
    res = a.run([a.which(binary)] + argv, timeout=20)
    return {"ok": True, "msg": "%s 已安装" % label, "version": res.first_line()[:80], "hint": hint}


def ep_deps(payload):
    a.need_root()
    p = load(str(payload.get("id") or ""))
    kind = p["kind"]
    cwd = p["cwd"]
    env = env_for(p)
    if kind == "node":
        npm = a.which("npm")
        if not npm:
            raise AmsError("没装 npm：先在上方「运行时」里装 Node.js")
        res = a.run([npm, "install", "--no-audit", "--no-fund"], cwd=cwd, env=env, timeout=900)
    elif kind == "python":
        py = a.which("python3")
        if not py:
            raise AmsError("没装 python3")
        venv = os.path.join(cwd, ".venv")
        if not os.path.isdir(venv):
            res = a.run([py, "-m", "venv", venv], cwd=cwd, timeout=300)
            if not res.ok:
                raise AmsError("创建 venv 失败（装 python3-venv）：" + res.first_line())
        pip = os.path.join(venv, "bin", "pip")
        req = os.path.join(cwd, "requirements.txt")
        if os.path.isfile(req):
            res = a.run([pip, "install", "-r", "requirements.txt"], cwd=cwd, env=env, timeout=1800)
        else:
            res = a.run([pip, "install", "--upgrade", "pip"], cwd=cwd, env=env, timeout=300)
    elif kind == "go":
        go = a.which("go")
        if not go:
            raise AmsError("没装 Go")
        res = a.run([go, "build", "-o", "main", "."], cwd=cwd, env=env, timeout=900)
    else:
        raise AmsError("%s 类型不需要装依赖（静态站点用 nginx，Java 请自行打包 jar）" % kind)
    if not res.ok:
        raise AmsError("依赖安装失败：" + (res.first_line() or "见日志"))
    return {"ok": True, "tail": "\n".join(res.text().strip().splitlines()[-12:])}


def ep_ports(payload):
    ss = a.which("ss")
    if not ss:
        return {"ok": True, "rows": []}
    res = a.run([ss, "-ltnH"], timeout=15)
    rows = []
    for line in (res.out or "").splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        addr = parts[3]
        port = addr.rsplit(":", 1)[-1]
        if port.isdigit():
            rows.append({"port": int(port), "addr": addr})
    return {"ok": True, "rows": sorted(rows, key=lambda r: r["port"])}


ROUTES = {
    "status": ep_status, "list": ep_list, "save": ep_save, "remove": ep_remove,
    "svc": ep_svc, "logs": ep_logs, "log_clear": ep_log_clear,
    "runtime_install": ep_runtime_install, "deps": ep_deps, "ports": ep_ports,
}

if __name__ == "__main__":
    sys.exit(a.main(ROUTES))

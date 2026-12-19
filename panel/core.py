#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""面板基础层：路径/配置常量与无业务语义的工具函数。

panel.py、plugins.py 都从这里取，本模块不反向依赖它们。
"""

import base64
import hashlib
import hmac
import ipaddress
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, unquote, urlparse


APP_DIR = os.path.dirname(os.path.abspath(__file__))
PREFIX = os.environ.get("AMS_PREFIX") or os.path.dirname(APP_DIR)
ENV_FILE = os.environ.get("AMS_PANEL_ENV", "/etc/ams/panel.env")


def load_env(path):
    data = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                val = val.strip()
                if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
                    val = val[1:-1]
                data[key.strip()] = val
    except OSError:
        pass
    return data


_FILE_ENV = load_env(ENV_FILE)


def cfg(key, default=""):
    return os.environ.get(key, _FILE_ENV.get(key, default))


BIND = cfg("PANEL_BIND", "0.0.0.0")
PORT = int(cfg("PANEL_PORT", "18080"))
PANEL_USER = cfg("PANEL_USER", "admin")
PASS_HASH = cfg("PANEL_PASS_HASH", "")
SESSION_SECRET = cfg("SESSION_SECRET", "")
SUB_TOKEN = cfg("SUB_TOKEN", "")
AGS_HOME = cfg("AMS_HOME", os.path.expanduser("~/agsbx"))
ET_HOME = cfg("ET_HOME", os.path.join(PREFIX, "easytier"))
AMS_CONF = cfg("AMS_CONF", "/etc/ams/nodes.env")
AMS_BIN = cfg("AMS_BIN", os.path.join(PREFIX, "bin", "ams"))
DRY_RUN = cfg("AMS_DRY_RUN", "0") == "1"
SESSION_TTL = 8 * 3600
MAX_BODY = 64 * 1024

HAS_SYSTEMD = bool(shutil.which("systemctl")) and os.path.isdir("/run/systemd/system")

VERSION = "dev"
try:
    with open(os.path.join(PREFIX, "VERSION"), encoding="utf-8") as _fh:
        VERSION = _fh.read().strip() or VERSION
except OSError:
    pass

# 面板自身的服务是唯一硬编码项；其余服务全部由插件清单的 services 字段声明。
CORE_SERVICES = [
    {"name": "panel", "label": "管理面板", "unit": "ams-panel", "match": "panel.py", "plugin": "core"},
]

PROTOCOLS = []
try:
    with open(os.path.join(PREFIX, "lib", "protocols.tsv"), encoding="utf-8") as _fh:
        for _line in _fh:
            if _line.startswith("#") or not _line.strip():
                continue
            p = _line.rstrip("\n").split("\t")
            if len(p) >= 7:
                PROTOCOLS.append(
                    {
                        "key": p[0],
                        "label": p[1],
                        "engine": p[2],
                        "port_file": p[3],
                        "default_port": int(p[4]),
                        "default": p[5] == "1",
                        "group": p[6],
                    }
                )
except OSError:
    pass

PROTO_KEYS = {p["key"] for p in PROTOCOLS}
JOB = {"proc": None, "started": 0, "log": "/var/log/ams/apply.log", "dry_done": False, "code": None}
JOB_LOCK = threading.Lock()
FAILS = {}
FAILS_LOCK = threading.Lock()

# ---------------------------------------------------------------- utils
def run(cmd, timeout=6, cwd=None, env=None):
    # 面板可能从已删除的目录启动（升级时 /opt/src/ams.old 被 rm），
    # 子进程继承坏 cwd 会报 getcwd: cannot access parent directories，统一落到 /
    try:
        try:
            return subprocess.run(
                cmd, capture_output=True, text=True, timeout=timeout,
                cwd=cwd or "/", errors="replace", env=env
            )
        except TypeError:
            # Python 3.6 不支持 capture_output / text
            return subprocess.run(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                universal_newlines=True, encoding="utf-8", errors="replace",
                timeout=timeout, cwd=cwd or "/", env=env
            )
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(cmd, 127, "", str(exc))


# ---------------------------------------------------------------- 本机 IP
PUBLIC_IP_URLS = (
    "https://api.cloudflare.com/cdn-cgi/trace",
    "https://api.ipify.org",
    "https://ifconfig.me/ip",
)
_PUBLIC_IP = {"value": "", "at": 0.0, "busy": False, "err": ""}
_PUBLIC_IP_LOCK = threading.Lock()


def _valid_ip(text):
    try:
        ipaddress.ip_address((text or "").strip())
        return True
    except ValueError:
        return False


def _probe_public_ip():
    """按顺序问三个公开服务取出口 IP；全部失败返回空串。"""
    for url in PUBLIC_IP_URLS:
        res = run(["curl", "-fsS", "-m", "5", url], timeout=8)
        txt = (res.stdout or "").strip()
        if res.returncode != 0 or not txt:
            continue
        if "cdn-cgi/trace" in url:
            m = re.search(r"^ip=(.+)$", txt, re.M)
            ip = m.group(1).strip() if m else ""
        else:
            ip = txt.split()[0] if txt.split() else ""
        if _valid_ip(ip):
            return ip
    return ""


def public_ip_cached(ttl=600):
    """读缓存的公网出口 IP；过期就丢给后台线程刷新，绝不阻塞请求。"""
    now = time.time()
    with _PUBLIC_IP_LOCK:
        val = _PUBLIC_IP["value"]
        if _PUBLIC_IP["busy"]:
            return val
        if val and now - _PUBLIC_IP["at"] <= ttl:
            return val
        if not val and now - _PUBLIC_IP["at"] <= 60:   # 失败后 60s 内不重试
            return val
        _PUBLIC_IP["busy"] = True

    def _work():
        got = _probe_public_ip()
        with _PUBLIC_IP_LOCK:
            if got:
                _PUBLIC_IP.update({"value": got, "at": time.time(), "err": ""})
            else:
                _PUBLIC_IP.update({"err": "查询超时或不可达", "at": time.time()})
            _PUBLIC_IP["busy"] = False

    threading.Thread(target=_work, daemon=True).start()
    return val


def local_ips():
    """本机业务 IPv4：默认路由源地址优先，跳过 docker/cni 网桥与保留段。"""
    out = []
    res = run(["ip", "-4", "route", "get", "1.1.1.1"], timeout=2)
    m = re.search(r"\bsrc (\d+\.\d+\.\d+\.\d+)", res.stdout or "")
    if m and _valid_ip(m.group(1)):
        out.append(m.group(1))
    res = run(["ip", "-4", "-o", "addr", "show", "scope", "global"], timeout=2)
    for line in (res.stdout or "").splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        iface, addr = parts[1].split("@")[0], parts[3]
        if re.match(r"^(docker|br-|veth|virbr|cni|flannel|tun|tap|wg|tailscale|zt)", iface):
            continue
        ip = addr.split("/")[0]
        if not _valid_ip(ip) or ip.startswith("198.18.") or ip.startswith("169.254."):
            continue
        if ip not in out:
            out.append(ip)
    if not out:
        res = run(["hostname", "-I"], timeout=2)
        for tok in (res.stdout or "").split():
            if _valid_ip(tok) and tok not in out:
                out.append(tok)
    return out


def read_text(path, limit=2 * 1024 * 1024):
    try:
        with open(path, "rb") as fh:
            data = fh.read(limit)
        return data.decode("utf-8", "replace")
    except OSError:
        return ""


def panel_env_set(key, value):
    """原子写 /etc/ams/panel.env 的单键，保留其它行与注释（600）。"""
    lines = []
    found = False
    try:
        with open(ENV_FILE, encoding="utf-8") as fh:
            for line in fh:
                if line.startswith(key + "="):
                    lines.append("%s=%s\n" % (key, value))
                    found = True
                else:
                    lines.append(line)
    except OSError:
        lines = []
    if not found:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.append("%s=%s\n" % (key, value))
    parent = os.path.dirname(ENV_FILE)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = ENV_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.writelines(lines)
    os.chmod(tmp, 0o600)
    os.replace(tmp, ENV_FILE)


def public_host(handler):
    host = handler.headers.get("Host", "")
    if host:
        return host
    ip = run(["hostname", "-I"], timeout=2).stdout.split()
    return f"{ip[0]}:{PORT}" if ip else f"127.0.0.1:{PORT}"


def scheme(handler):
    proto = handler.headers.get("X-Forwarded-Proto", "")
    return proto if proto in ("http", "https") else "http"


def sub_base(handler):
    """订阅对外地址：AMS_SUB_BASE 优先，否则按当前请求的 scheme+Host。**

    服务器 IP 被墙时把这里指到 Cloudflare 隧道/代理域名，订阅链接才拉得到。
    """
    base = (load_env(ENV_FILE).get("AMS_SUB_BASE") or "").strip().rstrip("/")
    if base:
        return base
    return "%s://%s" % (scheme(handler), public_host(handler))


def sub_base_ok(value):
    if not value:
        return True
    if len(value) > 200 or any(ch in value for ch in " \t\r\n\"'<>"):
        return False
    if "@" in value:
        return False
    return re.match(r"^https?://[A-Za-z0-9.\-:]+(/[A-Za-z0-9._~%\-/]*)?$", value) is not None


def read_int(path, default=0):
    try:
        with open(path, encoding="ascii") as fh:
            return int(fh.read().strip())
    except (OSError, ValueError):
        return default


def tail(path, lines=120):
    data = read_text(path)
    if not data:
        return ""
    rows = data.splitlines()
    return "\n".join(rows[-lines:])


def human_bytes(num):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num < 1024 or unit == "TB":
            return f"{num:.1f}{unit}" if unit != "B" else f"{num}B"
        num /= 1024.0
    return f"{num:.1f}TB"


def proc_list():
    items = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                cmd = fh.read().replace(b"\0", b" ").decode("utf-8", "replace")
            rss = 0
            with open(f"/proc/{pid}/status", encoding="ascii") as fh:
                for line in fh:
                    if line.startswith("VmRSS:"):
                        rss = int(line.split()[1])
                        break
            items.append((int(pid), cmd, rss))
        except (OSError, ValueError):
            continue
    return items


def match_procs(needle):
    rows = []
    for pid, cmd, rss in proc_list():
        if needle == "panel.py":
            hit = "panel.py" in cmd
        else:
            hit = needle in cmd and "panel.py" not in cmd
        if hit:
            rows.append((pid, rss))
    return rows


def service_state(svc):
    state = "unknown"
    pid = None
    rss = 0
    unit = svc.get("unit")
    if HAS_SYSTEMD and unit:
        res = run(["systemctl", "is-active", unit], timeout=4)
        state = (res.stdout or res.stderr).strip() or "unknown"
    procs = match_procs(svc.get("match") or svc["name"])
    if procs:
        pid = procs[0][0]
        rss = sum(r for _, r in procs)
        if state in ("unknown", "inactive"):
            state = "running"
    elif state == "active":
        state = "active"
    elif not HAS_SYSTEMD:
        state = "inactive"
    return {"name": svc["name"], "label": svc["label"], "state": state, "pid": pid, "rss_kb": rss}


def port_of(row):
    return read_text(os.path.join(AGS_HOME, row["port_file"]), 32).strip()


def protocol_states():
    out = []
    for row in PROTOCOLS:
        port = port_of(row)
        item = dict(row)
        item["port"] = port
        item["enabled"] = bool(port)
        out.append(item)
    return out


def read_conf():
    data = {}
    for line in read_text(AMS_CONF).splitlines():
        if "=" in line and not line.strip().startswith("#"):
            key, val = line.split("=", 1)
            val = val.strip().strip("\"'")
            data[key.strip()] = val
    return data



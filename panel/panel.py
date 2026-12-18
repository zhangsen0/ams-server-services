#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AMS 轻量管理面板（小内存服务器）

只依赖 Python 3 标准库；默认监听 0.0.0.0:18080。
功能：概览 / 服务启停 / 节点与订阅 / 日志 / 重新部署 / 改密码。
"""

import base64
import hashlib
import html
import hmac
import ipaddress
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import socketserver
try:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
except ImportError:  # Python 3.6（CentOS 7）没有 ThreadingHTTPServer
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class ThreadingHTTPServer(socketserver.ThreadingMixIn, HTTPServer):
        daemon_threads = True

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

# ---- EasyTier 中继（复用 vendored etmgr.py 的采集/配置逻辑）
ET_ENV_FILE = cfg("ET_ENV", "/etc/ams/easytier.env")
ET_INSTALL_LIB = os.path.join(PREFIX, "lib", "easytier-install.sh")
RELAY_JOB = {"proc": None, "started": 0, "log": "/var/log/ams/easytier-install.log", "code": None}
_RELAY = {"mod": None, "err": ""}
_RELAY_LOCK = threading.Lock()


def et_cfg(key, default=""):
    """EasyTier 参数：进程环境 > /etc/ams/easytier.env > 默认值。"""
    if key in os.environ and os.environ[key] != "":
        return os.environ[key]
    val = load_env(ET_ENV_FILE).get(key, "")
    return val or default


def relay_installed():
    # 只认「ams 装过」：配置 + 二进制都在。否则残留的 easytier-core 会让插件误判为已安装，
    # 面板既不让重装、菜单又打不开（中途失败后常见）。
    return (os.path.isfile(ET_ENV_FILE)
            and os.path.isfile(os.path.join(ET_HOME, "bin", "easytier-core")))


def relay_module():
    """按需加载 $ET_HOME/etmgr.py；未安装时返回 None 并记录原因。"""
    with _RELAY_LOCK:
        if _RELAY["mod"] is not None:
            return _RELAY["mod"]
        if _RELAY["err"]:
            return None
        path = os.path.join(ET_HOME, "etmgr.py")
        if not os.path.isfile(path):
            _RELAY["err"] = "EasyTier 组件未安装（缺少 etmgr.py）"
            return None
        os.environ.setdefault("ET_HOME", ET_HOME)
        os.environ["AMS_PANEL_PORT"] = str(PORT)
        for key in ("ET_PORT", "ETMGR_PORT", "ET_RPC_PORT", "PUBLIC_HOST", "PUBLIC_IP"):
            val = et_cfg(key, "")
            if val:
                os.environ.setdefault(key, val)
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location("ams_etmgr", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        except Exception as exc:  # noqa: BLE001
            _RELAY["err"] = "加载 etmgr.py 失败：%s" % exc
            return None
        _RELAY["mod"] = mod
        return mod


def relay_reset_module():
    """安装/升级后重新加载模块。"""
    with _RELAY_LOCK:
        _RELAY["mod"] = None
        _RELAY["err"] = ""


def relay_status():
    mod = relay_module()
    data = {
        "installed": relay_installed(),
        "component": mod is not None,
        "et_home": ET_HOME,
        "et_port": int(et_cfg("ET_PORT", "30168") or 30168),
        "etmgr_port": int(et_cfg("ETMGR_PORT", "30291") or 30291),
    }
    if mod is None:
        data.update({"core_up": False, "error": _RELAY["err"]})
        return data
    if not data["installed"]:
        data.update({"core_up": False, "error": "未检测到 easytier-core，点击安装"})
        return data
    try:
        ov = mod.collect_overview()
    except Exception as exc:  # noqa: BLE001
        data.update({"core_up": False, "error": str(exc)})
        return data
    data["core_up"] = bool(ov.get("core_up"))
    data["overview"] = ov
    return data


def relay_detail():
    mod = relay_module()
    empty = {"peers": [], "routes": [], "stats": {"networks": [], "total": {}}, "conns": [], "processes": []}
    if mod is None:
        return empty

    def safe(fn, default):
        try:
            return fn()
        except Exception:  # noqa: BLE001
            return default

    def procs():
        rows = []
        for label, marker in (("ams 管理面板", "/panel/panel.py"),
                              ("中继 core", mod.CORE)):
            pid, cmd = mod.find_pid(marker)
            inf = mod.proc_info(pid) or {}
            rows.append({"name": label, "pid": pid, "up": bool(pid),
                         "uptime": inf.get("uptime"),
                         "rss": mod.human((inf.get("rss_kb") or 0) * 1024) if inf.get("rss_kb") else None,
                         "cmd": cmd})
        return rows

    return {
        "peers": safe(lambda: mod.cli("peer") or [], []),
        "routes": safe(lambda: mod.cli("route") or [], []),
        "stats": safe(lambda: mod.aggregate_stats(mod.cli("stats") or []), empty["stats"]),
        "conns": safe(lambda: mod.conns_to(int(mod.load_conf()["node"].get("port", 30168))), []),
        "processes": safe(procs, []),
    }


def port_listening(port, proto="tcp"):
    """读 /proc/net 判断本机端口是否在监听（不依赖 ss/netstat）。"""
    paths = ("/proc/net/tcp", "/proc/net/tcp6") if proto == "tcp" else ("/proc/net/udp", "/proc/net/udp6")
    want = "0A" if proto == "tcp" else "07"
    for path in paths:
        try:
            with open(path, encoding="ascii") as fh:
                next(fh, None)
                for line in fh:
                    cols = line.split()
                    if len(cols) > 3 and int(cols[1].split(":")[1], 16) == port and cols[3] == want:
                        return True
        except (OSError, ValueError):
            continue
    return False


def relay_health():
    """面板自成一套自检（不再检查 etmgr 管理服务，因为它已不单独运行）。"""
    mod = relay_module()
    checks = []

    def add(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": str(detail)})

    if mod is None:
        add("EasyTier 组件", False, _RELAY["err"] or "未安装")
        return {"checks": checks, "pass": 0, "fail": len(checks), "total": len(checks)}

    pid, _ = mod.find_pid(mod.CORE)
    add("中继 core 进程", pid, "pid=%s" % pid if pid else "未运行")
    try:
        conf = mod.load_conf()
        relay_port = int(conf["node"].get("port", 30168))
    except Exception:  # noqa: BLE001
        relay_port = int(et_cfg("ET_PORT", "30168") or 30168)
    add("tcp/%d 监听" % relay_port, port_listening(relay_port, "tcp"),
        "正常" if port_listening(relay_port, "tcp") else "未监听")
    add("udp/%d 监听" % relay_port, port_listening(relay_port, "udp"),
        "正常" if port_listening(relay_port, "udp") else "未监听")
    try:
        node = mod.cli("node")
        add("easytier-cli RPC", bool(node.get("peer_id")), "peer_id=%s" % node.get("peer_id"))
    except Exception as exc:  # noqa: BLE001
        add("easytier-cli RPC", False, exc)
    apid, _ = mod.find_pid("/panel/panel.py")
    add("ams 管理面板进程", apid, "pid=%s" % apid if apid else "未运行")
    bad = [ln for ln in mod.tail("core.log", 300) if "panic" in ln.lower()]
    add("core 日志无 panic", not bad, bad[-1][:120] if bad else "正常")
    ok = sum(1 for c in checks if c["ok"])
    return {"checks": checks, "pass": ok, "fail": len(checks) - ok, "total": len(checks)}


def relay_conf_payload():
    mod = relay_module()
    if mod is None:
        return {"error": _RELAY["err"], "config": {}, "args": [], "templates": {}}
    conf = mod.load_conf()
    out = {"config": conf, "args": mod.gen_args(conf["node"]), "templates": {}}
    try:
        out["templates"] = mod.client_templates()
    except Exception:  # noqa: BLE001
        pass
    return out


NODE_BOOL_KEYS = {
    "listen_tcp", "listen_udp", "dhcp", "no_tun", "no_listener", "proxy_forward_by_system",
    "enable_exit_node", "latency_first", "accept_dns", "private_mode", "secure_mode",
    "relay_all_peer_rpc", "p2p_only", "lazy_p2p", "disable_p2p", "need_p2p",
    "disable_udp_hole_punching", "disable_tcp_hole_punching", "disable_sym_hole_punching",
    "disable_upnp", "disable_encryption", "multi_thread", "disable_ipv6", "use_smoltcp",
    "enable_kcp_proxy", "disable_kcp_input", "enable_quic_proxy", "disable_quic_input",
    "disable_relay_kcp", "disable_relay_quic", "enable_relay_foreign_network_kcp",
    "enable_relay_foreign_network_quic", "ipv6_public_addr_provider", "ipv6_public_addr_auto",
}
NODE_INT_KEYS = {"port", "multi_thread_count", "mtu", "foreign_relay_bps_limit",
                 "instance_recv_bps_limit"}
NODE_LIST_KEYS = {"listeners", "mapped_listeners", "peers", "proxy_networks", "manual_routes",
                  "exit_nodes", "port_forward", "tcp_whitelist", "udp_whitelist",
                  "stun_servers", "stun_servers_v6", "extra_args"}
NODE_STR_KEYS = {
    "hostname", "machine_id", "instance_name", "network_name", "network_secret",
    "ipv4", "ipv6", "external_node", "default_protocol", "vpn_portal", "socks5",
    "tld_dns_zone", "local_private_key", "local_public_key", "credential", "credential_file",
    "relay_network_whitelist", "encryption_algorithm", "compression", "dev_name",
    "rpc_portal", "rpc_portal_whitelist", "ipv6_public_addr_prefix", "mode",
}
ALLOWED_NODE_KEYS = (NODE_BOOL_KEYS | NODE_INT_KEYS | NODE_LIST_KEYS | NODE_STR_KEYS
                     | {"config_toml"})

RE_CIDR = re.compile(r"^[0-9A-Fa-f:.]{1,64}(/[0-9]{1,3})?$")
RE_PEER = re.compile(r"^(tcp|udp|ws|wss|quic|wg|ring|http|https)://[^\s]{1,200}$")


def cidr_ok(cidr):
    """网段校验：IPv4 每段 0-255、掩码 ≤32；IPv6 只做字符与掩码 ≤128 的宽松校验。"""
    if not RE_CIDR.match(cidr or ""):
        return False
    addr, _, mask = cidr.partition("/")
    if ":" in addr:
        return not mask or 0 <= int(mask) <= 128
    parts = addr.split(".")
    if len(parts) != 4 or any(not p.isdigit() or not 0 <= int(p) <= 255 for p in parts):
        return False
    return not mask or 0 <= int(mask) <= 32


def node_validate(node):
    """校验并规范化前端提交的组网字段，非法直接抛 ValueError（不让坏配置落盘）。"""
    out = {}
    for key, val in node.items():
        if key not in ALLOWED_NODE_KEYS:
            continue
        if key in NODE_BOOL_KEYS:
            out[key] = bool(val)
        elif key in NODE_INT_KEYS:
            try:
                num = int(str(val).strip() or 0)
            except (TypeError, ValueError):
                raise ValueError("%s 必须是整数" % key)
            if key == "port" and not 1 <= num <= 65535:
                raise ValueError("中继端口无效")
            if key == "mtu" and not 0 <= num <= 65535:
                raise ValueError("MTU 必须在 1-65535 之间")
            if num < 0:
                raise ValueError("%s 不能为负数" % key)
            out[key] = num
        elif key in NODE_LIST_KEYS:
            if isinstance(val, str):
                val = [x for x in re.split(r"[\s,]+", val) if x]
            if not isinstance(val, list) or len(val) > 64:
                raise ValueError("%s 必须是数组（最多 64 项）" % key)
            items = []
            for x in val:
                x = str(x).strip()
                if not x:
                    continue
                if "\n" in x or len(x) > 300:
                    raise ValueError("%s 里有非法条目" % key)
                items.append(x)
            out[key] = items
        elif key == "config_toml":
            val = str(val)
            if len(val) > 65536:
                raise ValueError("TOML 配置过大（上限 64KB）")
            out[key] = val
        else:
            out[key] = str(val)[:300].strip()
    if out.get("mode") not in (None, "", "relay", "custom"):
        raise ValueError("组网模式只能是 relay 或 custom")
    if out.get("ipv4") and not cidr_ok(out["ipv4"]):
        raise ValueError("虚拟 IPv4 格式不正确，例如 10.144.144.1 或 10.144.144.1/24")
    if out.get("ipv6") and not RE_CIDR.match(out["ipv6"]):
        raise ValueError("虚拟 IPv6 格式不正确")
    if out.get("socks5") and not re.match(r"^[0-9]{1,5}$", out["socks5"]):
        raise ValueError("Socks5 端口必须是 1-65535 的数字")
    if out.get("socks5") and not 1 <= int(out["socks5"]) <= 65535:
        raise ValueError("Socks5 端口必须是 1-65535 的数字")
    for key in ("proxy_networks", "manual_routes"):
        for item in out.get(key) or []:
            if not cidr_ok(item):
                raise ValueError("%s 里的「%s」不是合法网段" % (key, item))
    for key in ("peers",):
        for item in out.get(key) or []:
            if not RE_PEER.match(item):
                raise ValueError("对端地址要带协议，例如 tcp://1.2.3.4:11010")
    ext = out.get("external_node")
    if ext and not (RE_PEER.match(ext) or re.match(r"^[A-Za-z0-9._-]+(:[0-9]{1,5})?$", ext)):
        raise ValueError("公共节点地址格式不正确")
    for key in ("listeners", "mapped_listeners"):
        for item in out.get(key) or []:
            if not (re.match(r"^[0-9]{1,5}$", item) or re.match(r"^[a-z]{2,6}://", item)
                    or re.match(r"^[a-z]{2,6}:[0-9]{1,5}$", item)):
                raise ValueError("%s 里的「%s」不是合法监听地址" % (key, item))
    for item in out.get("port_forward") or []:
        if not re.match(r"^(tcp|udp)://[^\s/]+/[^\s]+$", item):
            raise ValueError("端口转发格式示例：udp://0.0.0.0:12345/10.126.126.1:23456")
    return out


def relay_save(body):
    mod = relay_module()
    if mod is None:
        raise ValueError(_RELAY["err"] or "EasyTier 未安装")
    if not isinstance(body, dict):
        raise ValueError("请求格式错误")
    conf = mod.load_conf()
    node = body.get("node") or {}
    if not isinstance(node, dict):
        raise ValueError("node 必须是对象")
    conf["node"].update(node_validate(node))
    if "listen_port" in body:
        port = int(str(body["listen_port"]).strip() or 0)
        if not 1 <= port <= 65535:
            raise ValueError("管理页端口无效")
        conf["listen_port"] = port
    for key in ("public_domain", "public_ip"):
        if key in body:
            val = str(body[key]).strip()[:253]
            if val and key == "public_domain" and not re.match(r"^[A-Za-z0-9.-]+$", val):
                raise ValueError("对外域名格式不正确")
            conf[key] = val
    auth = body.get("auth") or {}
    if isinstance(auth, dict):
        if auth.get("username"):
            conf["auth"]["username"] = str(auth["username"])[:64]
        if auth.get("password"):
            conf["auth"]["password_sha256"] = mod.pw_hash(str(auth["password"]))
            conf.pop("password", None)
    mod.save_conf(conf)
    mod.write_args(conf["node"])
    res = {"ok": True, "args": mod.gen_args(conf["node"]),
           "note": "已保存，重启核心后生效"}
    if body.get("apply"):
        # 保存并重启：真起一遍才知道参数对不对，失败时把退出信息带回面板
        try:
            pid, _ = mod.find_pid(mod.CORE)
            if pid:
                os.kill(pid, 15)
                for _ in range(60):
                    time.sleep(0.25)
                    if not mod.find_pid(mod.CORE)[0]:
                        break
            subprocess.Popen(["bash", os.path.join(ET_HOME, "start.sh")],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd="/")
            # 建 TUN / 起网络可能要几秒，轮询而不是固定 sleep
            np = 0
            for _ in range(40):
                time.sleep(0.5)
                np, _ = mod.find_pid(mod.CORE)
                if np:
                    break
            res["core_up"] = bool(np)
            res["note"] = "已保存并重启，核心运行中" if np else "已保存但核心未起来，请查看日志"
        except Exception as exc:  # noqa: BLE001
            res["note"] = "已保存，但重启失败：%s" % exc
    return res


def relay_action(do):
    mod = relay_module()
    if mod is None:
        raise ValueError(_RELAY["err"] or "EasyTier 未安装")
    pid, _ = mod.find_pid(mod.CORE)
    if do == "stop":
        if pid:
            os.kill(pid, 15)
        return {"ok": True, "msg": "已发送停止信号", "core_up": False}
    if do == "start":
        if pid:
            return {"ok": True, "msg": "已在运行", "core_up": True}
        subprocess.Popen(["bash", os.path.join(ET_HOME, "start.sh")],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd="/")
        time.sleep(2)
        return {"ok": bool(mod.find_pid(mod.CORE)[0]), "msg": "已触发启动"}
    if do == "restart":
        if pid:
            os.kill(pid, 15)
            for _ in range(60):
                time.sleep(0.25)
                if not mod.find_pid(mod.CORE)[0]:
                    break
            p2, _ = mod.find_pid(mod.CORE)
            if p2:
                os.kill(p2, 9)
                time.sleep(1)
        subprocess.Popen(["bash", os.path.join(ET_HOME, "start.sh")],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd="/")
        time.sleep(2)
        np, _ = mod.find_pid(mod.CORE)
        return {"ok": bool(np), "msg": "已重启", "pid": np}
    raise ValueError("未知操作")


def relay_job_state():
    proc = RELAY_JOB["proc"]
    running = proc is not None and proc.poll() is None
    code = None
    if proc is not None and not running:
        code = proc.returncode
    return {"running": running, "exit": code, "started": RELAY_JOB["started"],
            "log": tail(RELAY_JOB["log"], 200)}


def start_relay_install(et_port=0, etmgr_port=0, source=""):
    with JOB_LOCK:
        proc = RELAY_JOB["proc"]
        if proc is not None and proc.poll() is None:
            raise RuntimeError("已有 EasyTier 安装任务在运行")
        if not os.path.isfile(ET_INSTALL_LIB):
            raise RuntimeError("缺少安装脚本：%s（请重新运行 install.sh）" % ET_INSTALL_LIB)
        cmd = [AMS_BIN, "easytier-install"]
        if source:
            cmd += ["--source", source]
        if et_port:
            cmd += ["--et-port", str(et_port)]
        if etmgr_port:
            cmd += ["--etmgr-port", str(etmgr_port)]
        os.makedirs(os.path.dirname(RELAY_JOB["log"]), exist_ok=True)
        with open(RELAY_JOB["log"], "wb") as fh:
            fh.write(("$ " + " ".join(cmd) + "\n\n").encode())
        RELAY_JOB["started"] = int(time.time())
        RELAY_JOB["code"] = None
        if DRY_RUN:
            with open(RELAY_JOB["log"], "ab") as fh:
                fh.write(b"[dry-run] command not executed\n")
            RELAY_JOB["proc"] = None
            RELAY_JOB["code"] = 0
            return
        logf = open(RELAY_JOB["log"], "ab")
        try:
            RELAY_JOB["proc"] = subprocess.Popen(
                cmd, stdout=logf, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, start_new_session=True, cwd="/",
            )
        finally:
            logf.close()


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


# ---------------------------------------------------------------- 插件宿主
# 面板 = 服务器管理员；其余能力全部以插件（plugins/<id>/plugin.json）声明：
#   probe    状态探测（kind: nodes|argo|warp|easytier|generic）
#   actions  启停/重启/卸载等固定 argv（面板只按数组 exec，不拼 shell）
#   panel    插件注册的菜单页签（未安装则菜单不出现）
#   logs     可在面板查看的日志文件
# 规范见 docs/plugins.md
PLUGIN_DIR = os.path.join(PREFIX, "plugins")
PLUGIN_ENV_DIR = cfg("AMS_PLUGIN_ENV_DIR", "/etc/ams/plugins")
PLUGIN_STATE_DIR = os.path.join(PLUGIN_ENV_DIR, "state")
FW_SCRIPT = os.path.join(PLUGIN_DIR, "firewall", "run.sh")
FW_ENV = os.path.join(PLUGIN_ENV_DIR, "firewall.env")
SOURCES_ENV = cfg("AMS_SOURCES_ENV", "/etc/ams/sources.env")
LOG_DIR = os.environ.get("AMS_LOG_DIR", "/var/log/ams")
LOG_ALLOW = (LOG_DIR, PREFIX, "/etc/ams", AGS_HOME, ET_HOME)
_PLUGINS = {"at": 0, "data": None}
_PLUGINS_LOCK = threading.Lock()


def _expand(tpl):
    if not isinstance(tpl, str):
        return tpl
    return (tpl.replace("{{prefix}}", PREFIX)
               .replace("{{ams}}", AMS_BIN)
               .replace("{{ags_home}}", AGS_HOME)
               .replace("{{et_home}}", ET_HOME)
               .replace("{{confdir}}", os.path.dirname(AMS_CONF) or "/etc/ams")
               .replace("{{logdir}}", LOG_DIR)
               .replace("{{conf}}", AMS_CONF))


def load_plugins(force=False):
    """扫描 plugins/*/plugin.json；缓存 3 秒避免每次请求都读盘。"""
    now = time.time()
    with _PLUGINS_LOCK:
        if not force and _PLUGINS["data"] is not None and now - _PLUGINS["at"] < 3:
            return _PLUGINS["data"]
        out = {}
        try:
            names = sorted(os.listdir(PLUGIN_DIR))
        except OSError:
            names = []
        for name in names:
            if name.startswith("_") or name.startswith("."):
                continue
            path = os.path.join(PLUGIN_DIR, name, "plugin.json")
            if not os.path.isfile(path):
                continue
            try:
                man = json.loads(read_text(path, 128 * 1024))
            except (ValueError, OSError):
                continue
            if not isinstance(man, dict) or not man.get("id"):
                continue
            man["source"] = "builtin"
            man["_file"] = path
            out[str(man["id"])] = man
        _PLUGINS["data"] = out
        _PLUGINS["at"] = now
        return out


def _caps_of(man):
    """capabilities 允许写成字符串或 {label,hint}，统一成 [{label,hint}]。"""
    out = []
    for raw in man.get("capabilities") or []:
        if isinstance(raw, str) and raw.strip():
            out.append({"label": raw.strip(), "hint": ""})
        elif isinstance(raw, dict) and raw.get("label"):
            out.append({"label": str(raw["label"]), "hint": str(raw.get("hint") or "")})
    return out


def _dep_state(man, mans):
    missing, busy = [], []
    for rid in man.get("requires") or []:
        local = mans.get(str(rid))
        if local is None or not _state_of(local)["installed"]:
            missing.append(str(rid))
    for cid in man.get("conflicts") or []:
        local = mans.get(str(cid))
        if local is not None and _state_of(local)["installed"]:
            busy.append(str(cid))
    return missing, busy


def _dep_block(man, mans):
    """返回阻塞原因（空串=可安装）。requires/conflicts 是强校验，不只是提示。"""
    missing, busy = _dep_state(man, mans)
    if missing:
        names = [(mans[m].get("name") or m) if m in mans else m for m in missing]
        return "需要先安装：%s" % "、".join(names)
    if busy:
        names = [(mans[c].get("name") or c) for c in busy]
        return "与已安装插件冲突：%s" % "、".join(names)
    return ""


# ---- 插件参数（settings）：面板写 env 文件（600），插件脚本自己读，不经 shell
def _psettings_spec(man):
    spec = man.get("settings") or {}
    return spec if isinstance(spec, dict) else {}


def _psettings_form(man, mans=None):
    spec = _psettings_spec(man)
    form = [f for f in (spec.get("form") or []) if isinstance(f, dict) and f.get("key")]
    if form:
        return form
    # form_ref: "install" 复用本插件安装表单，或指向另一个插件的安装表单
    ref = str(spec.get("form_ref") or "")
    if not ref:
        return []
    src = man if ref == "install" else (mans or {}).get(ref)
    if src is None:
        return []
    return [f for f in ((src.get("install") or {}).get("form") or []) if isinstance(f, dict) and f.get("key")]


def _psettings_env_key(field):
    return str(field.get("env") or ("P_" + str(field.get("key") or "").upper()))


def _psettings_path(man):
    raw = str(_psettings_spec(man).get("file") or "").strip()
    if raw:
        return _expand(raw)
    return os.path.join(PLUGIN_ENV_DIR, "%s.env" % man["id"])


def _env_parse(text):
    data = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, raw = line.split("=", 1)
        key = key.strip()
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", key):
            continue
        try:
            parts = shlex.split(raw)
        except ValueError:
            parts = [raw]
        data[key] = parts[0] if parts else ""
    return data


def _env_quote(val):
    text = str(val)
    if text and re.match(r"^[A-Za-z0-9._~+/=:@%,-]+$", text):
        return text
    return "'" + text.replace("'", "'\\''") + "'"


def _env_write(path, data):
    lines = ["# 由 AMS 面板写入，权限 600"]
    for key in sorted(data):
        lines.append("%s=%s" % (key, _env_quote(data[key])))
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, mode=0o700, exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def _apply_settings_values(conf, form):
    """节点类插件的参数回填：协议/端口/名称/argo/warp 全部来自 nodes.env。"""
    protos = conf_words(conf.get("AMS_PROTOCOLS"))
    ports = {p["key"]: p["port"] for p in _ports_pairs(conf.get("AMS_PORTS"))}
    vals = {
        "protocols": protos,
        "ports": ports,
        "uuid": conf.get("AMS_UUID") or read_text(os.path.join(AGS_HOME, "uuid"), 80).strip(),
        "name": conf.get("AMS_NAME") or "",
        "argo": conf.get("AMS_ARGO") or "",
        "argo_domain": conf.get("AMS_ARGO_DOMAIN") or "",
        "argo_token": "",          # 密码不回显，留空=保持原值
        "cdnym": conf.get("AMS_CDNYM") or "",
        "warp": conf.get("AMS_WARP") or "",
    }
    out = {}
    for field in form:
        key = str(field.get("key") or "")
        if not key:
            continue
        if key == "source":
            continue
        out[key] = vals.get(key, field.get("default", ""))
    return out


def plugin_settings_state(pid):
    mans = load_plugins(force=True)
    man = mans.get(pid)
    if man is None:
        raise ValueError("未知插件")
    spec = _psettings_spec(man)
    form = _psettings_form(man, mans)
    if not form:
        raise ValueError("该插件没有声明可配置项")
    if spec.get("kind") == "apply":
        return {"id": pid, "name": man.get("name") or pid, "form": form,
                "values": _apply_settings_values(read_conf(), form),
                "hint": spec.get("hint") or "",
                "file": "", "kind": "apply", "reload": True}
    values = _env_parse(read_text(_psettings_path(man), 64 * 1024))
    out_form, out_vals = [], {}
    for field in form:
        item = dict(field)
        key, env = str(field["key"]), _psettings_env_key(field)
        if field.get("type") == "password":
            item["placeholder"] = field.get("placeholder") or ("已保存，留空不修改" if values.get(env) else "")
            out_vals[key] = ""
        else:
            out_vals[key] = values.get(env, field.get("default", ""))
        out_form.append(item)
    return {"id": pid, "name": man.get("name") or pid, "form": out_form,
            "values": out_vals, "hint": _psettings_spec(man).get("hint") or "",
            "file": _psettings_path(man), "reload": bool(_psettings_spec(man).get("reload"))}


def _apply_settings_save(man, raw, form):
    conf = read_conf()
    protos = raw.get("protocols")
    if not isinstance(protos, list) or not protos:
        raise ValueError("至少选择一个节点")
    protos = [str(x) for x in protos]
    # 参数页不暴露逐协议端口输入：未提交的端口沿用 nodes.env 现有值，
    # 新选的协议没有历史端口时用 protocols.tsv 的默认端口，避免「保存=端口无效」。
    cur_ports = {p["key"]: p["port"] for p in _ports_pairs(conf.get("AMS_PORTS"))}
    default_ports = {p["key"]: str(p.get("default_port") or "") for p in PROTOCOLS}
    ports = raw.get("ports") if isinstance(raw.get("ports"), dict) else {}
    ports = {str(k): str(v).strip() for k, v in ports.items() if str(v).strip()}
    for proto in protos:
        if not ports.get(proto):
            ports[proto] = cur_ports.get(proto) or default_ports.get(proto, "")
    data = dict(_form_validate(form, raw))
    data["protocols"] = protos
    data["ports"] = ports
    # 密码框留空 = 沿用已保存的 Argo Token / 域名，避免只改端口却把隧道关掉
    if not str(data.get("argo_token") or "").strip():
        data["argo_token"] = conf.get("AMS_ARGO_TOKEN") or ""
    if not str(data.get("argo_domain") or "").strip():
        data["argo_domain"] = conf.get("AMS_ARGO_DOMAIN") or ""
    payload = _apply_payload(data)
    start_apply(payload)
    return {"ok": True, "kind": "apply", "message": "参数已保存，正在重建节点",
            "job_source": "apply", "job": job_state(),
            "output": "参数已保存，正在按新参数重建节点（会短暂中断）"}


def plugin_settings_save(pid, values):
    mans = load_plugins(force=True)
    man = mans.get(pid)
    if man is None:
        raise ValueError("未知插件")
    form = _psettings_form(man)
    if not form:
        raise ValueError("该插件没有声明可配置项")
    if not _state_of(man)["installed"]:
        raise ValueError("插件尚未安装，参数请走安装向导")
    raw = values if isinstance(values, dict) else {}

    # 节点类插件：参数即「重建配置」，保存后跑一次 apply（后台 job）
    if _psettings_spec(man).get("kind") == "apply":
        return _apply_settings_save(man, raw, form)
    # 密码留空表示「保持原值」：既不做 required 校验，也不写回空值
    eff = {}
    eff_form = []
    for field in form:
        key = str(field.get("key") or "")
        blank_pw = field.get("type") == "password" and not str(raw.get(key) or "").strip()
        if blank_pw:
            eff_form.append({k: v for k, v in field.items() if k != "required"})
        else:
            eff_form.append(field)
            if key in raw:
                eff[key] = raw[key]
    checked = _form_validate(eff_form, eff)
    path = _psettings_path(man)
    data = _env_parse(read_text(path, 64 * 1024))
    secrets = []
    for field in form:
        key = str(field["key"])
        if key not in checked:
            continue
        val = str(checked[key])
        if field.get("type") == "password":
            if not val:
                continue
            secrets.append(val)
        data[_psettings_env_key(field)] = val
    _env_write(path, data)

    out = ["配置已保存：%s" % path]
    for cmd in _cmds_of(_psettings_spec(man).get("reload") or []):
        argv = [_expand(str(tok)) for tok in cmd]
        if not argv:
            continue
        out.append("$ " + mask_cmd(argv))
        if DRY_RUN:
            out.append("[dry-run] command not executed")
            continue
        res = run(argv, timeout=180)
        text = ((res.stdout or "") + (res.stderr or "")).strip()
        for sec in secrets:
            text = text.replace(sec, "****")
        if text:
            out.append(text)
        if res.returncode != 0:
            out.append("[失败] 退出码 %d" % res.returncode)
            load_plugins(force=True)
            return {"ok": False, "output": "\n".join(out), **plugin_states()}
    load_plugins(force=True)
    return {"ok": True, "output": "\n".join(out), **plugin_states()}


def declared_services():
    """面板核心服务 + 全部插件声明的服务（无论是否安装）。"""
    out = [dict(x) for x in CORE_SERVICES]
    for man in load_plugins().values():
        for raw in man.get("services") or []:
            if not isinstance(raw, dict) or not raw.get("name"):
                continue
            svc = dict(raw)
            svc["plugin"] = man["id"]
            svc.setdefault("label", svc["name"])
            svc.setdefault("match", svc["name"])
            out.append(svc)
    return out


def visible_services():
    """服务页只显示已安装插件声明的工作负载（面板自身始终显示）。"""
    out = [dict(x) for x in CORE_SERVICES]
    for man in load_plugins().values():
        if not _state_of(man)["installed"]:
            continue
        for raw in man.get("services") or []:
            if not isinstance(raw, dict) or not raw.get("name"):
                continue
            svc = dict(raw)
            svc["plugin"] = man["id"]
            svc["plugin_name"] = man.get("name") or man["id"]
            svc.setdefault("label", svc["name"])
            svc.setdefault("match", svc["name"])
            out.append(svc)
    return out


def traffic_payload():
    """traffic 插件的累计收发流量（插件未安装时 installed=False）。"""
    envf = os.path.join(PLUGIN_ENV_DIR, "traffic.env")
    statef = os.path.join(PLUGIN_STATE_DIR, "traffic.state")
    if not os.path.exists(envf):
        return {"installed": False}
    every = 0
    for line in read_text(envf).splitlines():
        if line.startswith("P_EVERY="):
            try:
                every = int(line.split("=", 1)[1].strip().strip("'\""))
            except ValueError:
                every = 0
            break
    raw = read_text(statef).split()
    rx = tx = total_rx = total_tx = 0
    if len(raw) >= 4:
        try:
            rx, tx, total_rx, total_tx = (int(x) for x in raw[:4])
        except ValueError:
            pass
    try:
        updated = int(os.path.getmtime(statef))
    except OSError:
        updated = 0
    return {
        "installed": True,
        "every": every,
        "rx": rx,
        "tx": tx,
        "total_rx": total_rx,
        "total_tx": total_tx,
        "updated": updated,
    }


def services_payload():
    out = []
    for svc in visible_services():
        item = service_state(svc)
        item["plugin"] = svc.get("plugin") or "core"
        item["plugin_name"] = svc.get("plugin_name") or ""
        out.append(item)
    return out


def _svc_state(name):
    svc = next((s for s in declared_services() if s["name"] == name), None)
    if svc is None:
        return {"state": "inactive", "pid": None, "rss_kb": 0}
    return service_state(svc)


def conf_words(raw):
    """nodes.env 的 AMS_PROTOCOLS / AMS_PORTS 由 ams 用 printf %q 落盘，
    空格会写成「反斜杠+空格」、行尾还带一个反斜杠，读的时候统一还原成空格再拆。"""
    return [x for x in (raw or "").replace("\\", " ").split() if x]


def _ports_pairs(raw):
    """解析 AMS_PORTS：ams 用 printf %q 落盘，空格会写成反斜杠+空格，
    所以先去掉转义反斜杠，再按空白拆成 key=port。"""
    out = []
    for item in (raw or "").replace("\\", " ").split():
        if "=" not in item:
            continue
        key, port = item.split("=", 1)
        key, port = key.strip(), port.strip()
        if key and port.isdigit():
            out.append({"key": key, "port": port})
    return out


def nodes_state():
    conf = read_conf()
    protos = conf_words(conf.get("AMS_PROTOCOLS"))
    xr, sb = _svc_state("xr"), _svc_state("sb")
    running = bool(xr["pid"] or sb["pid"])
    installed = bool(protos) or bool(xr["rss_kb"] or sb["rss_kb"])
    ports = _ports_pairs(conf.get("AMS_PORTS"))
    if ports:
        summary = "%d 个节点 · %s" % (len(protos) or len(ports), "、".join("%s:%s" % (p["key"], p["port"]) for p in ports))
    elif protos:
        summary = "%d 个节点（未记录端口）" % len(protos)
    else:
        summary = "未部署任何节点"
    return {
        "installed": installed,
        "running": running,
        "summary": summary,
        "rss_kb": (xr["rss_kb"] or 0) + (sb["rss_kb"] or 0),
        "protocols": protos,
        "ports": ports,
        "services": [dict(xr, name="xr"), dict(sb, name="sb")],
    }


def argo_state():
    conf = read_conf()
    proto = (conf.get("AMS_ARGO") or "").strip()
    domain = (conf.get("AMS_ARGO_DOMAIN") or "").strip()
    binp = os.path.isfile(os.path.join(AGS_HOME, "cloudflared"))
    st = _svc_state("argo")
    installed = bool(binp and proto)
    if not installed:
        summary = "未启用"
    elif domain:
        summary = "协议 %s · 固定域名 %s" % (proto, domain)
    else:
        summary = "协议 %s · 临时 trycloudflare 域名" % proto
    return {
        "installed": installed,
        "running": bool(st["pid"]),
        "summary": summary,
        "rss_kb": st["rss_kb"] or 0,
        "services": [dict(st, name="argo")],
    }


def warp_state():
    """WARP 是否启用只认 /etc/ams/nodes.env 的 AMS_WARP（ams apply --warp 写入）。

    注意：argosbx 生成的 xr.json / sb.json 里总带一个 warp-out 出站模板，
    以前用「配置里出现 warp 字样」判断会把没装 WARP 的机器误报成已安装。
    """
    mode = (read_conf().get("AMS_WARP") or "").strip()
    installed = bool(mode)
    return {
        "installed": installed,
        "running": installed,
        "summary": ("模式 %s" % mode) if mode else "未启用",
        "rss_kb": 0,
        "services": [],
    }


def easytier_state():
    try:
        rs = relay_status()
    except Exception:  # noqa: BLE001
        rs = {"installed": False, "core_up": False}
    installed = bool(rs.get("installed"))
    ov = rs.get("overview") or {}
    summary = ("中继端口 %s · RSS %s" % (et_cfg("ET_PORT", "30168"), ov.get("rss") or "-")) if installed else "未安装"
    return {
        "installed": installed,
        "running": bool(rs.get("core_up")),
        "summary": summary,
        "rss_kb": 0,
        "services": [],
    }


def generic_state(man):
    """第三方插件的通用探测：文件 / 配置键 / 服务进程 / 文本匹配。"""
    probe = man.get("probe") or {}
    conf = read_conf()
    known = {x["name"] for x in declared_services()}
    services = [s for s in (probe.get("services") or []) if s in known]
    states = [_svc_state(s) for s in services]
    has_file = any(os.path.exists(_expand(p)) for p in (probe.get("files") or []))
    has_key = any((conf.get(k) or "").strip() for k in (probe.get("config_keys") or []))
    has_grep = False
    for g in probe.get("grep") or []:
        pat = str(g.get("pattern") or "")
        if pat and pat in read_text(_expand(g.get("path", ""))):
            has_grep = True
            break
    installed = bool(has_file or has_key or has_grep)
    running = any(s.get("pid") for s in states) if services else installed
    rss = sum(s.get("rss_kb") or 0 for s in states)
    return {
        "installed": installed,
        "running": bool(running),
        "summary": ("运行中" if running else "已安装 · 未运行") if installed else "未安装",
        "rss_kb": rss,
        "services": [dict(s, name=n) for s, n in zip(states, services)],
    }


# ---- 防火墙插件（plugins/firewall）：规则与端口探测全部在插件脚本里，面板只做渲染与转发
FW_MODE_LABELS = {"deny": "拒绝（白名单）", "allow": "允许（黑名单）"}


def _fw_child_env():
    env = dict(os.environ)
    env["AMS_PREFIX"] = PREFIX
    env["AMS_CONF_DIR"] = os.path.dirname(PLUGIN_ENV_DIR.rstrip("/")) or "/etc/ams"
    env["AMS_LOG_DIR"] = LOG_DIR
    env["AMS_CONF"] = AMS_CONF
    env["AMS_DRY_RUN"] = "1" if DRY_RUN else "0"
    return env


def _fw_run(args, timeout=15):
    if not os.path.isfile(FW_SCRIPT):
        return None
    return run([FW_SCRIPT] + list(args), timeout=timeout, env=_fw_child_env())


def _fw_api():
    res = _fw_run(["api"])
    if res is None or res.returncode != 0:
        return None
    try:
        data = json.loads(res.stdout or "")
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def firewall_payload():
    """防火墙页数据：脚本可用时直接用它的 JSON，否则按 env 给出降级视图。"""
    installed = os.path.exists(FW_ENV)
    if not installed:
        return {"installed": False}
    api = _fw_api()
    if api is None:
        env = load_env(FW_ENV)
        mode = "allow" if env.get("P_MODE") == "allow" else "deny"
        api = {
            "backend": "", "available": False,
            "enabled": str(env.get("P_ENABLED", "1")) == "1",
            "active": False, "ipv6_active": False, "mode": mode,
            "policy": "UNKNOWN", "allow": env.get("P_ALLOW", ""),
            "deny": env.get("P_DENY", ""), "safety": "",
            "ports": [], "rules": [], "rules_count": 0,
            "ports_total": 0, "ports_allowed": 0, "listening_public": 0,
        }
    out = {"installed": True}
    out.update(api)
    out["mode_label"] = FW_MODE_LABELS.get(str(out.get("mode") or "deny"), str(out.get("mode") or ""))
    return out


def firewall_state():
    if not os.path.exists(FW_ENV):
        return {"installed": False, "running": False, "summary": "未安装", "rss_kb": 0, "services": []}
    fw = firewall_payload()
    enabled = bool(fw.get("enabled"))
    mode = "拒绝模式" if fw.get("mode") == "deny" else "允许模式"
    total = int(fw.get("ports_total") or 0)
    allowed = int(fw.get("ports_allowed") or 0)
    summary = "%s · %s · 放行 %d/%d 个端口" % ("已启用" if enabled else "已停用", mode, allowed, total)
    return {"installed": True, "running": enabled, "summary": summary, "rss_kb": 0, "services": []}


def firewall_action(action, spec=""):
    action = str(action or "")
    spec = str(spec or "").strip()
    if not os.path.exists(FW_ENV) or not os.path.isfile(FW_SCRIPT):
        raise ValueError("防火墙插件未安装")
    args = []
    if action in ("auto", "apply", "enable", "disable", "prune"):
        args = [action]
    elif action == "mode":
        if spec not in ("deny", "allow"):
            raise ValueError("默认策略只能是 deny 或 allow")
        args = ["set-mode", spec]
    elif action in ("allow", "unallow", "deny", "undeny"):
        if not re.match(r"^[0-9]{1,5}(-[0-9]{1,5})?/(tcp|udp)(@[0-9a-fA-F:./]{1,64})?$", spec):
            raise ValueError("端口格式示例：8080/tcp、8000-8010/udp、22/tcp@10.0.0.0/8")
        args = [action, spec]
    else:
        raise ValueError("未知操作")
    if DRY_RUN:
        return {"ok": True, "output": "[dry-run] firewall " + " ".join(args), "firewall": firewall_payload()}
    res = _fw_run(args, timeout=30)
    out = (((res.stdout or "") + (res.stderr or "")).strip() if res is not None else "")
    ok = res is not None and res.returncode == 0
    return {"ok": ok, "output": out or ("操作完成" if ok else "执行失败"), "firewall": firewall_payload()}

# ---- 升级（面板 + 插件）：拉同一个源的发布包，只覆盖程序文件
UPGRADE_LOG = os.path.join(LOG_DIR, "upgrade.log")
UPGRADE_ACTIONS = ("check", "panel", "plugins", "all", "plugin")


def upgrade_running():
    res = run(["pgrep", "-f", "ams[ ]upgrade"], timeout=5)
    return res.returncode == 0


def upgrade_state():
    plugins = []
    for man in load_plugins().values():
        st = _state_of(man)
        plugins.append({
            "id": man["id"],
            "name": man.get("name") or man["id"],
            "version": man.get("version") or "",
            "installed": bool(st.get("installed")),
        })
    plugins.sort(key=lambda x: x["id"])
    return {
        "current": read_text(os.path.join(PREFIX, "VERSION"), 32).strip() or "dev",
        "plugins": plugins,
        "sources": sources_state(),
        "running": upgrade_running(),
        "log": tail(UPGRADE_LOG, 120),
    }


def upgrade_check(src=""):
    """跑 `ams upgrade --check --json`：唯一一次联网/读盘，之后升级直接复用同一源。"""
    args = [AMS_BIN, "upgrade", "--check", "--json"]
    if src:
        args += ["--source", src]
    res = run(args, timeout=150)
    out = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
    data = None
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                data = json.loads(line)
                break
            except ValueError:
                continue
    if data is None:
        raise ValueError("检查更新失败：" + (out[-300:] or "无输出"))
    data["running"] = upgrade_running()
    return data


def upgrade_start(action, src="", pid=""):
    if action == "plugin":
        if not pid:
            raise ValueError("缺少插件 ID")
        args = [AMS_BIN, "upgrade", "--plugins", "--only", pid]
        label = "升级插件：%s" % pid
    elif action == "plugins":
        args = [AMS_BIN, "upgrade", "--plugins"]
        label = "升级全部插件"
    elif action == "panel":
        args = [AMS_BIN, "upgrade", "--panel"]
        label = "升级面板（完成后自动重启）"
    else:
        args = [AMS_BIN, "upgrade"]
        label = "升级面板与插件"
    if src:
        args += ["--source", src]
    if DRY_RUN:
        return {"ok": True, "output": "[dry-run] " + " ".join(args), "running": False}
    os.makedirs(LOG_DIR, exist_ok=True)
    try:
        with open(UPGRADE_LOG, "wb") as fh:
            fh.write((label + "\n").encode("utf-8"))
    except OSError:
        pass
    shell = "%s >>%s 2>&1" % (" ".join(shlex.quote(a) for a in args), shlex.quote(UPGRADE_LOG))
    if HAS_SYSTEMD:
        unit = "ams-upgrade-%d" % int(time.time())
        res = run(["systemd-run", "--unit", unit, "--collect", "/bin/sh", "-c", shell], timeout=15)
        if res.returncode == 0:
            return {"ok": True, "output": label + "：已启动", "log": UPGRADE_LOG, "running": True}
    try:
        subprocess.Popen(
            ["/bin/sh", "-c", shell], cwd="/",
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            preexec_fn=os.setsid, env=os.environ.copy(),
        )
    except OSError as exc:
        raise ValueError("启动升级任务失败：" + str(exc))
    return {"ok": True, "output": label + "：已启动", "log": UPGRADE_LOG, "running": True}


def _state_of(man):
    kind = (man.get("probe") or {}).get("kind", "generic")
    if kind == "nodes":
        return nodes_state()
    if kind == "argo":
        return argo_state()
    if kind == "warp":
        return warp_state()
    if kind == "easytier":
        return easytier_state()
    if kind == "firewall":
        return firewall_state()
    return generic_state(man)


def _cmds_of(value):
    """action 规范 → [[可执行, 参数...], ...]。字符串数组合法，全部展开占位符。"""
    if isinstance(value, dict):
        value = value.get("cmd") or []
    if not value:
        return []
    if all(isinstance(x, str) for x in value):
        return [[_expand(x) for x in value]]
    out = []
    for cmd in value:
        if isinstance(cmd, list) and all(isinstance(x, str) for x in cmd):
            out.append([_expand(x) for x in cmd])
    return out


def _confirm_of(value):
    if isinstance(value, dict):
        return str(value.get("confirm") or "")
    return ""


# 内核源表单：单一真源。前端由 /api/sources 返回这份 schema 渲染，不写死字段。
# show_if 支持级联：只显示当前选择需要的输入框。
ACCEL_DEFAULT = "https://gh-proxy.com/#${ams-url}"

SOURCES_FORM = [
    {"key": "default", "type": "select", "label": "默认源", "default": "upstream",
     "options": [
         {"value": "upstream", "label": "官方上游"},
         {"value": "custom", "label": "自定义源"},
         {"value": "offline", "label": "离线"},
     ], "hint": "仅公开仓库"},
    {"key": "custom", "type": "text", "label": "地址",
     "placeholder": "https://example.com/bins",
     "show_if": {"key": "default", "in": ["custom"]}},
    {"key": "offline", "type": "text", "label": "目录",
     "placeholder": "/opt/ams/vendor/bin",
     "show_if": {"key": "default", "in": ["offline"]}},
    {"key": "accelerator", "type": "text", "label": "加速代理",
     "default": ACCEL_DEFAULT, "placeholder": ACCEL_DEFAULT,
     "hint": "GitHub 下载加速模板：${ams-url} 会被替换成真实地址（如 https://gh-proxy.com/#${ams-url}、"
             "https://gh-proxy.com?url=${ams-url}）；不含占位符则当作前缀拼接；填 off 关闭；"
             "加速失败自动回退直连"},
]


def sources_state():
    """内核源清单：顺序固定，ready 表示该源当前是否可用（地址已配置/目录存在）。"""
    env = load_env(SOURCES_ENV)
    default = (env.get("AMS_SOURCE_DEFAULT") or "upstream").strip() or "upstream"
    offline_dir = env.get("AMS_SOURCE_OFFLINE_DIR") or os.path.join(PREFIX, "vendor", "bin")
    items = [
        {"id": "upstream", "label": "官方上游", "kind": "upstream", "base": "",
         "ready": True, "detail": "argosbx / EasyTier 官方 GitHub"},
        {"id": "custom", "label": "自定义源", "kind": "http",
         "base": env.get("AMS_SOURCE_CUSTOM_BASE", ""),
         "ready": bool(env.get("AMS_SOURCE_CUSTOM_BASE", "")),
         "detail": "公开 HTTP 目录（需放同名文件）"},
        {"id": "offline", "label": "离线（本机）", "kind": "dir", "base": offline_dir,
         "ready": os.path.isdir(offline_dir), "detail": "只读本机目录，全程不联网"},
    ]
    if default not in {x["id"] for x in items}:
        default = "upstream"
    accel = (env.get("AMS_ACCEL_TEMPLATE") or "").strip() or ACCEL_DEFAULT
    return {"default": default, "items": items, "form": SOURCES_FORM,
            "accelerator": accel}


def _check_source(src):
    st = sources_state()
    item = next((x for x in st["items"] if x["id"] == src), None)
    if item is None:
        raise ValueError("未知内核源")
    if not item["ready"]:
        raise ValueError("内核源「%s」未配置，请到 设置 → 内核源 查看说明（%s）"
                         % (item["label"], SOURCES_ENV))


_SOURCE_KEYS = {
    "default": "AMS_SOURCE_DEFAULT",
    "custom": "AMS_SOURCE_CUSTOM_BASE",
    "offline": "AMS_SOURCE_OFFLINE_DIR",
    "accelerator": "AMS_ACCEL_TEMPLATE",
}


def sources_save(payload):
    """写 /etc/ams/sources.env（600）。

    字段空字符串 = 清空该键（upstream 不需要地址）。
    只支持公开仓库：没有 token，任何私有 release 都必须先转存为公开地址。
    """
    if not isinstance(payload, dict):
        raise ValueError("请求体格式错误")
    unknown = [k for k in payload if k not in _SOURCE_KEYS]
    if unknown:
        raise ValueError("未知字段：%s" % ",".join(sorted(unknown)))
    clean = {}
    for k, env_key in _SOURCE_KEYS.items():
        if k not in payload:
            continue
        val = str(payload.get(k) or "").strip()
        # 加速代理是模板，允许 $ { } # ? = 等占位符字符；其余字段仍按严格白名单
        bad = "\n\r\0'\"`\\" if k != "accelerator" else "\n\r\0'\"`\\<> "
        if any(ch in val for ch in bad):
            raise ValueError("内核源参数含非法字符：%s" % k)
        if k == "custom" and val and not (
                val.startswith("http://") or val.startswith("https://")):
            raise ValueError("地址必须以 http:// 或 https:// 开头：%s" % k)
        if k == "offline" and val and not val.startswith("/"):
            raise ValueError("离线源必须是绝对路径：%s" % k)
        if k == "accelerator":
            low = val.lower()
            if val and low not in ("off", "none") and not (
                    val.startswith("http://") or val.startswith("https://")):
                raise ValueError("加速代理模板必须以 http:// 或 https:// 开头（或 off 关闭）")
            if len(val) > 512:
                raise ValueError("加速代理模板过长")
        if k == "default" and val and val not in {"upstream", "custom", "offline"}:
            # 允许直接写地址 / 目录作为默认源
            if not (val.startswith("http://") or val.startswith("https://") or val.startswith("/")):
                raise ValueError("未知默认源：%s" % val)
        clean[env_key] = val
    if not clean:
        return {"ok": True, "message": "无改动"}
    lines = []
    try:
        with open(SOURCES_ENV, encoding="utf-8") as fh:
            lines = fh.readlines()
    except OSError:
        lines = []
    for env_key, val in clean.items():
        entry = "%s='%s'\n" % (env_key, val)
        hit = False
        out = []
        for ln in lines:
            if ln.startswith(env_key + "="):
                if not hit:
                    out.append(entry)
                    hit = True
                continue
            out.append(ln)
        if not hit:
            out.append(entry)
        lines = out
    if not lines or lines[-1] != "\n":
        pass
    parent = os.path.dirname(SOURCES_ENV)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = SOURCES_ENV + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.writelines(lines)
    os.chmod(tmp, 0o600)
    os.replace(tmp, SOURCES_ENV)
    return {"ok": True, "message": "内核源已保存", "sources": sources_state()}


def _source_field(man):
    """插件声明 install.sources 时，自动追加一个「内核源」下拉（表单复用，不写死）。"""
    install = man.get("install") or {}
    allowed = install.get("sources")
    if not allowed or not isinstance(allowed, list):
        return []
    st = sources_state()
    opts = []
    for item in st["items"]:
        if item["id"] not in allowed:
            continue
        label = item["label"] + ("" if item["ready"] else "（未配置）")
        opts.append({"value": item["id"], "label": label})
    if not opts:
        return []
    default = st["default"] if st["default"] in allowed else opts[0]["value"]
    return [{"key": "source", "type": "select", "label": "内核源", "default": default,
             "options": opts}]


def _form_of(man, mans):
    install = man.get("install") or {}
    form = install.get("form") or []
    ref = install.get("form_ref") or ""
    if ref and ref in mans:
        form = ((mans[ref].get("install") or {}).get("form")) or form
    form = list(form)
    form += _source_field(man)
    return form


def plugin_entry(man, mans):
    st = _state_of(man)
    acts = []
    install = man.get("install") or {}
    if not st["installed"]:
        if install:
            acts.append("install")
    else:
        spec = man.get("actions") or {}
        for name in ("start", "restart", "stop", "uninstall"):
            if spec.get(name):
                acts.append(name)
    item = {
        "id": man["id"],
        "name": man.get("name") or man["id"],
        "version": str(man.get("version") or ""),
        "description": man.get("description") or "",
        "category": man.get("category") or "other",
        "requires": man.get("requires") or [],
        "conflicts": man.get("conflicts") or [],
        "capabilities": [c["label"] for c in _caps_of(man)],
        "has_settings": bool(_psettings_form(man)),
        "blocked": "" if st["installed"] else _dep_block(man, mans),
        "panel_tabs": (man.get("panel") or {}).get("tabs") or [],
        "actions": acts,
        "source": man.get("source", "builtin"),
        "install": {
            "kind": install.get("kind") or "",
            "hint": install.get("hint") or "",
            "preset": install.get("preset") or {},
            "form": _form_of(man, mans),
            "default_port": install.get("default_port") or 0,
        },
        "logs": [{"label": str(x.get("label") or "")} for x in (man.get("logs") or [])],
        "has_stats": bool((man.get("stats") or {}).get("cmd")),
    }
    item.update({k: st[k] for k in ("installed", "running", "summary", "rss_kb")})
    return item


def plugin_states():
    mans = load_plugins()
    items = []
    for man in mans.values():
        try:
            items.append(plugin_entry(man, mans))
        except Exception as exc:  # noqa: BLE001
            items.append({"id": man.get("id", "?"), "name": man.get("name", "?"),
                          "installed": False, "running": False,
                          "summary": "探测失败：%s" % exc, "rss_kb": 0,
                          "actions": [], "panel_tabs": [], "source": "builtin"})
    items.sort(key=lambda x: (x.get("category", ""), x["name"]))
    return {"items": items, "systemd": HAS_SYSTEMD}


def _run_with_input(cmd, stdin_text, timeout=20):
    """执行插件命令并写入 stdin；3.6 兼容。"""
    try:
        return subprocess.run(cmd, input=stdin_text, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True,
                              encoding="utf-8", errors="replace", timeout=timeout, cwd="/")
    except TypeError:  # Python 3.6 的 encoding 参数组合可能不支持
        return subprocess.run(cmd, input=stdin_text, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=timeout, cwd="/")
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(cmd, 127, "", str(exc))


def plugin_api(pid, ep, body):
    """通用插件 API 通道。

    插件在自己的 plugin.json 里声明 "api": {"<name>": {"cmd": [...]}}，
    面板只负责：校验插件已安装 → 执行命令 → stdin 写 JSON → stdout 读 JSON。
    业务逻辑、参数校验、错误文案全部留在插件内，面板不感知具体功能，
    新插件要加功能只需在 plugin.json + 插件脚本里实现，无需改面板核心。
    """
    mans = load_plugins(force=True)
    man = mans.get(pid)
    if man is None:
        raise ValueError("未知插件")
    if not ep or not re.match(r"^[a-z0-9_]{1,32}$", ep):
        raise ValueError("接口名不合法")
    spec = (man.get("api") or {}).get(ep)
    if not spec:
        raise ValueError("插件未声明接口：%s" % ep)
    if not _state_of(man)["installed"]:
        raise ValueError("插件尚未安装")
    cmds = _cmds_of(spec)
    if not cmds:
        raise ValueError("接口未定义可执行命令")
    payload = json.dumps(body if isinstance(body, (dict, list)) else {}, ensure_ascii=False)
    res = _run_with_input(cmds[0], payload, timeout=int((spec or {}).get("timeout") or 20))
    text = (res.stdout or "").strip()
    if not text:
        raise RuntimeError((res.stderr or "插件接口没有输出").strip()[:300])
    try:
        data = json.loads(text)
    except ValueError:
        raise RuntimeError("插件接口返回非 JSON：%s" % text[:200])
    if isinstance(data, dict) and data.get("error"):
        raise ValueError(str(data["error"]))
    return data


def plugin_action(pid, action, confirm=""):
    mans = load_plugins(force=True)
    man = mans.get(pid)
    if man is None:
        raise ValueError("未知插件")
    if action == "install":
        raise ValueError("安装请走安装向导（/api/plugin/install）")
    elif action in ("start", "stop", "restart", "uninstall"):
        value = (man.get("actions") or {}).get(action)
        if not value:
            raise ValueError("该插件不支持此操作")
        st = _state_of(man)
        if not st["installed"]:
            raise ValueError("插件尚未安装")
    else:
        raise ValueError("未知操作")

    want = _confirm_of(value)
    if action == "uninstall" and want and confirm != want:
        raise ValueError("确认词不正确，已取消卸载")

    cmds = _cmds_of(value)
    if not cmds:
        raise ValueError("插件动作未定义可执行命令")

    out = []
    for cmd in cmds:
        out.append("$ " + mask_cmd(cmd))
        if DRY_RUN:
            out.append("[dry-run] command not executed")
            continue
        res = run(cmd, timeout=180)
        text = ((res.stdout or "") + (res.stderr or "")).strip()
        if text:
            out.append(text)
        if res.returncode != 0:
            out.append("[失败] 退出码 %d" % res.returncode)
            load_plugins(force=True)
            return {"ok": False, "output": "\n".join(out), **plugin_states()}
    load_plugins(force=True)
    return {"ok": True, "output": "\n".join(out), **plugin_states()}


# ---- 插件安装向导（表单 schema 驱动的通用渲染与校验）
def _form_check(field, value):
    ftype = field.get("type", "text")
    label = field.get("label") or field.get("key") or "参数"
    if ftype == "number":
        try:
            num = int(str(value).strip())
        except (TypeError, ValueError):
            raise ValueError("%s 必须是数字" % label) from None
        lo = int(field.get("min", 0))
        hi = int(field.get("max", 65535))
        if not lo <= num <= hi:
            raise ValueError("%s 需在 %d-%d 之间" % (label, lo, hi))
        return num
    if ftype == "select":
        allowed = [str(o.get("value")) for o in (field.get("options") or [])]
        text = str(value if value is not None else "")
        if text not in allowed:
            raise ValueError("%s 取值无效" % label)
        return text
    if ftype == "checkbox":
        return bool(value)
    text = str(value if value is not None else "").strip()
    if len(text) > 512:
        raise ValueError("%s 过长" % label)
    if field.get("required") and not text:
        raise ValueError("%s 必填" % label)
    pattern = field.get("pattern")
    if text and pattern and not re.match(pattern, text):
        raise ValueError("%s 格式不正确" % label)
    if ftype == "password" and text and not re.match(r"^[A-Za-z0-9._~+/=-]{1,4096}$", text):
        raise ValueError("%s 含非法字符" % label)
    return text


def _form_validate(form, data):
    out = {}
    for field in form:
        key = str(field.get("key") or "")
        if not key:
            continue
        ftype = field.get("type", "text")
        if ftype == "protocols":
            continue
        if key not in data or data[key] is None:
            if field.get("default") not in (None, ""):
                out[key] = field["default"]
            elif field.get("required"):
                raise ValueError("%s 必填" % (field.get("label") or key))
            continue
        out[key] = _form_check(field, data[key])
    return out


def _subst_values(tokens, data):
    out = []
    for tok in tokens:
        holder = {}

        def rep(m):
            holder["hit"] = True
            return str(data.get(m.group(1), ""))

        text = re.sub(r"\{\{([A-Za-z0-9_]+)\}\}", rep, tok)
        if holder.get("hit") and text.strip() == "":
            continue
        out.append(text)
    return out


def _apply_payload(data):
    """把表单值整理成 start_apply 的载荷（安装向导与参数编辑共用）。"""
    payload = {
        "protocols": data.get("protocols") or [],
        "ports": data.get("ports") or {},
        "uuid": data.get("uuid") or "",
        "name": data.get("name") or "",
        "argo": data.get("argo") or "",
        "argo_domain": data.get("argo_domain") or "",
        "argo_token": data.get("argo_token") or "",
        "cdnym": data.get("cdnym") or "",
        "warp": data.get("warp") or "",
    }
    src = str(data.get("source") or "").strip()
    if src:
        _check_source(src)
        payload["source"] = src
    if not payload["argo"]:
        payload["argo_domain"] = ""
        payload["argo_token"] = ""
    return payload


def plugin_install(pid, values):
    mans = load_plugins(force=True)
    man = mans.get(pid)
    if man is None:
        raise ValueError("未知插件")
    install = man.get("install") or {}
    if not install:
        raise ValueError("该插件没有声明安装入口")
    st = _state_of(man)
    if st["installed"]:
        raise ValueError("插件已安装，如需改动请重新部署或先卸载")
    block = _dep_block(man, mans)
    if block:
        raise ValueError(block)

    kind = install.get("kind") or ""
    form = _form_of(man, mans)
    data = dict(install.get("preset") or {})
    data.update(values or {})

    if kind == "apply":
        start_apply(_apply_payload(data))
        return {"ok": True, "kind": kind, "message": "部署任务已启动",
                "job_source": "apply", "job": job_state(),
                "output": "部署任务已启动，日志见下方"}

    checked = _form_validate(form, data)

    if kind == "easytier":
        port = checked.get("et_port") or install.get("default_port") or 30168
        src = (checked.get("source") or "").strip()
        if src:
            _check_source(src)
        start_relay_install(int(port), 0, src)
        relay_reset_module()
        return {"ok": True, "kind": kind, "message": "EasyTier 安装任务已启动",
                "job_source": "relay", "job": relay_job_state(),
                "output": "EasyTier 安装任务已启动，完成后会自动出现 EasyTier 菜单"}

    if kind == "cmd":
        cmds = _cmds_of(install.get("cmd"))
        out = []
        for cmd in cmds:
            argv = _subst_values(cmd, checked)
            if not argv:
                continue
            out.append("$ " + mask_cmd(argv))
            if DRY_RUN:
                out.append("[dry-run] command not executed")
                continue
            res = run(argv, timeout=180)
            text = ((res.stdout or "") + (res.stderr or "")).strip()
            if text:
                out.append(text)
            if res.returncode != 0:
                out.append("[失败] 退出码 %d" % res.returncode)
                load_plugins(force=True)
                return {"ok": False, "kind": kind, "output": "\n".join(out), **plugin_states()}
        load_plugins(force=True)
        return {"ok": True, "kind": kind, "output": "\n".join(out) or "安装完成", **plugin_states()}

    raise ValueError("该插件未声明安装方式")


def _cmds_of_raw(value):
    if isinstance(value, dict):
        value = value.get("cmd") or []
    if not value:
        return []
    if all(isinstance(x, str) for x in value):
        return [list(value)]
    return [list(c) for c in value if isinstance(c, list)]


def _log_ok(path):
    real = os.path.realpath(path)
    for base in LOG_ALLOW:
        b = os.path.realpath(base)
        if real == b or real.startswith(b.rstrip("/") + "/"):
            return True
    return False


_STATS_CACHE = {}
_STATS_CACHE_TTL = 60


def plugin_stats(pid, force=False):
    """插件自报状态（plugin.json stats.cmd 的输出），只取前若干行给插件卡展示。"""
    now = time.time()
    hit = _STATS_CACHE.get(pid)
    if not force and hit and now - hit[0] < _STATS_CACHE_TTL:
        return hit[1]
    mans = load_plugins(force=True)
    man = mans.get(pid)
    if man is None:
        raise ValueError("未知插件")
    if not _state_of(man)["installed"]:
        raise ValueError("插件未安装")
    cmds = _cmds_of(man.get("stats"))
    if not cmds:
        raise ValueError("该插件未声明状态输出")
    out = []
    for cmd in cmds:
        if not cmd or not shutil.which(cmd[0]):
            continue
        res = run(cmd, timeout=4)
        text = ((res.stdout or "") + (res.stderr or "")).strip()
        if text:
            out.append(text)
    text = "\n".join(out)
    rows = [x for x in text.splitlines() if x.strip()][:8]
    payload = {"id": pid, "label": man.get("name") or pid, "text": "\n".join(rows)}
    _STATS_CACHE[pid] = (now, payload)
    return payload


def plugin_logs(pid, index, lines=80):
    mans = load_plugins(force=True)
    man = mans.get(pid)
    if man is None:
        raise ValueError("未知插件")
    entries = man.get("logs") or []
    try:
        idx = int(index or 0)
    except ValueError:
        idx = 0
    if idx < 0 or idx >= len(entries):
        raise ValueError("日志项不存在")
    entry = entries[idx]
    path = _expand(str(entry.get("path") or ""))
    if not path or not _log_ok(path):
        raise ValueError("日志路径不在允许范围")
    try:
        lines = max(1, min(2000, int(lines)))
    except ValueError:
        lines = 80
    text = tail(path, lines)
    if not text.strip():
        # systemd 单元的输出默认进 journal（老 systemd 不支持 StandardOutput=append），
        # 声明的文件不存在时回退读 journal，插件日志页才不会空白。
        unit = ""
        for svc in man.get("services") or []:
            if svc.get("unit"):
                unit = str(svc["unit"])
                break
        if unit:
            res = run(["journalctl", "-u", unit, "-n", str(lines), "--no-pager", "-o", "cat"], timeout=5)
            j = ((res.stdout or "") + (res.stderr or "")).strip()
            if res.returncode == 0 and j:
                text = j
    return {"label": entry.get("label") or path, "path": path, "text": text}


def public_host(handler):
    host = handler.headers.get("Host", "")
    if host:
        return host
    ip = run(["hostname", "-I"], timeout=2).stdout.split()
    return f"{ip[0]}:{PORT}" if ip else f"127.0.0.1:{PORT}"


def scheme(handler):
    proto = handler.headers.get("X-Forwarded-Proto", "")
    return proto if proto in ("http", "https") else "http"


# ---------------------------------------------------------------- auth
def password_ok(password):
    if not PASS_HASH:
        return False
    try:
        algo, salt, digest = PASS_HASH.split("$", 2)
    except ValueError:
        return False
    if algo != "sha256":
        return False
    calc = hashlib.sha256((salt + password).encode()).hexdigest()
    return hmac.compare_digest(calc, digest)


def b64e(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def b64d(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def sign(payload):
    return hmac.new(SESSION_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()[:40]


def make_session():
    payload = f"{int(time.time()) + SESSION_TTL}:{PANEL_USER}"
    return b64e(payload.encode()) + "." + sign(payload)


def check_session(cookie):
    if not cookie or "." not in cookie or not SESSION_SECRET:
        return None
    payload_b64, sig = cookie.rsplit(".", 1)
    try:
        payload = b64d(payload_b64).decode()
        exp, user = payload.split(":", 1)
    except (ValueError, UnicodeDecodeError):
        return None
    if not hmac.compare_digest(sign(payload), sig):
        return None
    try:
        expired = int(exp) < time.time()
    except ValueError:
        return None
    if expired:
        return None
    return user


def csrf_for(cookie):
    return hmac.new(SESSION_SECRET.encode(), ("csrf:" + cookie).encode(), hashlib.sha256).hexdigest()[:24]


def login_allowed(ip):
    now = time.time()
    with FAILS_LOCK:
        item = FAILS.get(ip)
        if not item or now > item[1] + 300:
            FAILS[ip] = [0, now]
            return True
        return item[0] < 6


def login_failed(ip):
    with FAILS_LOCK:
        if ip in FAILS:
            FAILS[ip][0] += 1


# ---------------------------------------------------------------- jobs
def job_state():
    with JOB_LOCK:
        proc = JOB["proc"]
        running = proc is not None and proc.poll() is None
        code = None
        if proc is not None and not running:
            code = proc.returncode
        elif JOB["dry_done"]:
            code = 0
        return {
            "running": running,
            "exit": code,
            "started": JOB["started"],
            "log": tail(JOB["log"], 160),
            "dry_run": DRY_RUN,
        }


SECRET_ARGS = {"--argo-token", "--panel-pass", "--etmgr-pass"}


SECRET_ASSIGN = re.compile(r"^(P_[A-Z0-9_]*(?:TOKEN|PASS|SECRET)[A-Z0-9_]*)=(.+)$")


def mask_cmd(cmd):
    """日志里隐去敏感参数值，避免 token 明文落盘。"""
    out = []
    hide = False
    for item in cmd:
        if hide:
            out.append("****")
            hide = False
            continue
        m = SECRET_ASSIGN.match(str(item))
        if m:
            out.append(m.group(1) + "=****")
            continue
        out.append(item)
        if item in SECRET_ARGS:
            hide = True
    return " ".join(out)


def start_apply(payload):
    protocols = payload.get("protocols") or []
    if not isinstance(protocols, list) or not protocols:
        raise ValueError("至少选择一个节点")
    protocols = [str(p) for p in protocols]
    for key in protocols:
        if key not in PROTO_KEYS:
            raise ValueError(f"未知协议：{key}")
    ports = payload.get("ports") or {}
    if not isinstance(ports, dict):
        raise ValueError("ports 必须是对象")
    seen = set()
    cmd = [AMS_BIN, "apply", "--protocols", ",".join(protocols)]
    src = str(payload.get("source") or "").strip()
    if src:
        if not re.match(r"^[A-Za-z0-9._/-]{1,64}$", src):
            raise ValueError("内核源名称不合法")
        cmd += ["--source", src]
    for key in protocols:
        raw = ports.get(key, "")
        try:
            port = int(str(raw).strip()) if str(raw).strip() else 0
        except ValueError:
            raise ValueError(f"{key} 端口不是数字") from None
        if port < 1 or port > 65535:
            raise ValueError(f"{key} 端口无效")
        if port in seen:
            raise ValueError(f"端口 {port} 重复")
        seen.add(port)
        cmd += ["--port", f"{key}={port}"]

    uuid = str(payload.get("uuid", "")).strip()
    if uuid and not re.match(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$", uuid):
        raise ValueError("UUID 格式不正确")
    if uuid:
        cmd += ["--uuid", uuid]
    name = str(payload.get("name", "")).strip()
    if name:
        if not re.match(r"^[A-Za-z0-9._-]{1,32}$", name):
            raise ValueError("名称前缀只能包含字母、数字、点、下划线、连字符")
        cmd += ["--name", name]
    argo = str(payload.get("argo", "")).strip()
    if argo and argo not in ("vmpt", "vwpt", "vxpt"):
        raise ValueError("Argo 协议无效")
    if argo:
        if argo not in protocols:
            raise ValueError("Argo 所用协议未被选中")
        cmd += ["--argo", argo]
        domain = str(payload.get("argo_domain", "")).strip()
        token = str(payload.get("argo_token", "")).strip()
        if domain or token:
            if not (domain and token):
                raise ValueError("固定隧道需要域名和 Token")
            if not re.match(r"^[A-Za-z0-9.-]{1,253}$", domain):
                raise ValueError("Argo 域名格式不正确")
            if not re.match(r"^[A-Za-z0-9._~+/=-]{1,4096}$", token):
                raise ValueError("Argo Token 含非法字符")
            cmd += ["--argo-domain", domain, "--argo-token", token]
    else:
        cmd.append("--no-argo")
    warp = str(payload.get("warp", "")).strip()
    if warp:
        if not re.match(r"^[a-z0-9]{1,8}$", warp):
            raise ValueError("WARP 参数无效")
        cmd += ["--warp", warp]
    else:
        cmd.append("--no-warp")
    # ws/CDN 回源域名：域名解析到 CF 时，订阅里的 ws host 用它替代服务器 IP
    cdnym = str(payload.get("cdnym", "")).strip()
    if cdnym:
        if not re.match(r"^[A-Za-z0-9.-]{1,253}$", cdnym) or "." not in cdnym:
            raise ValueError("ws/CDN 域名格式不正确")
        cmd += ["--cdnym", cdnym]
    else:
        cmd.append("--no-cdnym")

    with JOB_LOCK:
        proc = JOB["proc"]
        if proc is not None and proc.poll() is None:
            raise RuntimeError("已有部署任务在运行")
        if not DRY_RUN and not os.access(AMS_BIN, os.X_OK):
            raise RuntimeError(f"找不到可执行的 ams：{AMS_BIN}")
        os.makedirs(os.path.dirname(JOB["log"]), exist_ok=True)
        with open(JOB["log"], "wb") as fh:
            fh.write(("$ " + mask_cmd(cmd) + "\n\n").encode())
        JOB["started"] = int(time.time())
        JOB["dry_done"] = False
        JOB["code"] = None
        if DRY_RUN:
            with open(JOB["log"], "ab") as fh:
                fh.write(b"[dry-run] command not executed\n")
            JOB["proc"] = None
            JOB["dry_done"] = True
            JOB["code"] = 0
            return
        logf = open(JOB["log"], "ab")
        try:
            JOB["proc"] = subprocess.Popen(
                cmd,
                stdout=logf,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
                cwd="/",
            )
        finally:
            logf.close()


# ---------------------------------------------------------------- handler
class Handler(BaseHTTPRequestHandler):
    server_version = "AMS/" + VERSION
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stdout.write("%s - - [%s] %s\n" % (self.address_string(), self.log_date_time_string(), fmt % args))

    # -- response helpers
    def _headers(self, code, ctype, length, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
        )
        # extra 里显式给了 Cache-Control 就以它为准，避免同一响应出现两个头
        extra = extra or {}
        if "Cache-Control" not in extra:
            self.send_header("Cache-Control", "no-store")
        for key, val in extra.items():
            self.send_header(key, val)
        self.end_headers()

    def send_bytes(self, code, body, ctype="text/plain; charset=utf-8", extra=None):
        self._headers(code, ctype, len(body), extra)
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_text(self, code, text, ctype="text/plain; charset=utf-8", extra=None):
        self.send_bytes(code, text.encode("utf-8"), ctype, extra)

    def send_json(self, code, obj):
        self.send_bytes(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def redirect(self, location, extra=None):
        headers = {"Location": location}
        if extra:
            headers.update(extra)
        self.send_bytes(303, b"", "text/plain; charset=utf-8", headers)

    def cookie(self):
        raw = self.headers.get("Cookie", "")
        for part in raw.split(";"):
            if "=" in part:
                key, val = part.split("=", 1)
                if key.strip() == "ams_session":
                    return unquote(val.strip())
        return ""

    def authed(self):
        return check_session(self.cookie())

    def require_auth(self):
        user = self.authed()
        if not user:
            self.send_json(401, {"error": "未登录"})
            return None
        return user

    def require_csrf(self):
        token = self.headers.get("X-CSRF", "")
        expected = csrf_for(self.cookie())
        if not token or not hmac.compare_digest(token, expected):
            self.send_json(403, {"error": "CSRF 校验失败，请刷新页面"})
            return False
        return True

    def body_json(self):
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length <= 0 or length > MAX_BODY:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}

    def body_form(self):
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length <= 0 or length > MAX_BODY:
            return {}
        raw = self.rfile.read(length).decode("utf-8", "replace")
        parsed = parse_qs(raw)
        return {k: v[0] for k, v in parsed.items() if v}

    # -- pages
    def login_page(self, error=""):
        html = LOGIN_HTML.replace("__ERROR__", error)
        self.send_text(200 if not error else 401, html, "text/html; charset=utf-8")

    def app_page(self):
        csrf = csrf_for(self.cookie())
        page = (
            APP_HTML.replace("__CSRF__", csrf)
            .replace("__USER__", html.escape(PANEL_USER))
            .replace("__VERSION__", VERSION)
        )
        self.send_text(200, page, "text/html; charset=utf-8")

    # -- routing
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/healthz":
                self.send_text(200, "ok")
            elif path == "/login":
                if self.authed():
                    self.redirect("/")
                else:
                    self.login_page("")
            elif path == "/":
                if self.authed():
                    self.app_page()
                else:
                    self.redirect("/login")
            elif path.startswith("/sub/"):
                self.serve_sub(path)
            elif path == "/api/status":
                if self.require_auth():
                    self.send_json(200, self.status_payload())
            elif path == "/api/services":
                if self.require_auth():
                    self.send_json(200, {"services": services_payload(), "systemd": HAS_SYSTEMD})
            elif path in ("/api/plugins", "/api/components"):
                if self.require_auth():
                    self.send_json(200, plugin_states())
            elif path == "/api/plugin/settings":
                if self.require_auth():
                    q = parse_qs(urlparse(self.path).query)
                    try:
                        self.send_json(200, plugin_settings_state((q.get("id") or [""])[0]))
                    except ValueError as exc:
                        self.send_json(400, {"error": str(exc)})
            elif path == "/api/plugin/stats":
                q = parse_qs(urlparse(self.path).query)
                if self.require_auth():
                    try:
                        self.send_json(200, plugin_stats((q.get("id") or [""])[0]))
                    except ValueError as exc:
                        self.send_json(400, {"error": str(exc)})
            elif path == "/api/plugin/logs":
                q = parse_qs(urlparse(self.path).query)
                if self.require_auth():
                    try:
                        self.send_json(200, plugin_logs(
                            (q.get("id") or [""])[0],
                            (q.get("i") or ["0"])[0],
                            (q.get("lines") or ["80"])[0],
                        ))
                    except ValueError as exc:
                        self.send_json(400, {"error": str(exc)})
            elif path == "/api/nodes":
                if self.require_auth():
                    self.send_json(200, self.nodes_payload())
            elif path == "/api/logs":
                if self.require_auth():
                    qs = parse_qs(parsed.query)
                    name = (qs.get("name") or ["panel"])[0]
                    if name not in {x["name"] for x in visible_services()}:
                        self.send_json(400, {"error": "未知服务或所属插件未安装"})
                        return
                    try:
                        lines = max(20, min(500, int((qs.get("lines") or ["120"])[0])))
                    except ValueError:
                        lines = 120
                    self.send_json(200, {"name": name, "text": self.logs_payload(name, lines)})
            elif path == "/api/job":
                if self.require_auth():
                    self.send_json(200, job_state())
            elif path == "/api/sources":
                if self.require_auth():
                    self.send_json(200, sources_state())
            elif path == "/api/settings":
                if self.require_auth():
                    self.send_json(200, self.settings_payload())
            elif path == "/api/relay":
                if self.require_auth():
                    self.send_json(200, relay_status())
            elif path == "/api/relay/detail":
                if self.require_auth():
                    self.send_json(200, relay_detail())
            elif path == "/api/relay/config":
                if self.require_auth():
                    self.send_json(200, relay_conf_payload())
            elif path == "/api/relay/health":
                if self.require_auth():
                    self.send_json(200, relay_health())
            elif path == "/api/relay/logs":
                if self.require_auth():
                    mod = relay_module()
                    qs = parse_qs(parsed.query)
                    src = (qs.get("src") or ["core"])[0]
                    try:
                        lines = max(20, min(1000, int((qs.get("lines") or ["200"])[0])))
                    except ValueError:
                        lines = 200
                    name = {"core": "core.log", "etmgr": "etmgr.log"}.get(src, "core.log")
                    text = mod.tail(name, lines) if mod is not None else ""
                    self.send_json(200, {"src": src, "text": text})
            elif path == "/api/relay/job":
                if self.require_auth():
                    self.send_json(200, relay_job_state())
            elif path == "/api/firewall":
                if self.require_auth():
                    self.send_json(200, firewall_payload())
            elif path == "/api/upgrade":
                if self.require_auth():
                    self.send_json(200, upgrade_state())
            else:
                self.send_text(404, "not found")
        except BrokenPipeError:
            pass
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write(f"GET {path} error: {exc}\n")
            self.send_json(500, {"error": "服务端错误"})

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/login":
                form = self.body_form()
                ip = self.client_address[0]
                if not login_allowed(ip) or not password_ok(form.get("password", "")):
                    login_failed(ip)
                    time.sleep(0.4)
                    self.login_page("账号或密码错误（或尝试过于频繁）")
                    return
                cookie = make_session()
                extra = {"Set-Cookie": f"ams_session={cookie}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_TTL}"}
                if scheme(self) == "https":
                    extra["Set-Cookie"] += "; Secure"
                self.redirect("/", extra)
                return
            if path == "/logout":
                self.send_bytes(303, b"", "text/plain; charset=utf-8",
                                {"Location": "/login", "Set-Cookie": "ams_session=; Path=/; Max-Age=0; SameSite=Strict"})
                return
            if not self.require_auth() or not self.require_csrf():
                return

            if path == "/api/service":
                body = self.body_json()
                name = str(body.get("name", ""))
                action = str(body.get("action", ""))
                self.send_json(200, self.service_action(name, action))
            elif path == "/api/apply":
                try:
                    start_apply(self.body_json())
                except (ValueError, RuntimeError) as exc:
                    self.send_json(400, {"error": str(exc)})
                    return
                self.send_json(200, {"ok": True, "job": job_state()})
            elif path == "/api/plugin/install":
                body = self.body_json()
                pid = str(body.get("name") or body.get("id") or "")
                values = body.get("values") or {}
                if not isinstance(values, dict):
                    self.send_json(400, {"error": "values 必须是对象"})
                    return
                try:
                    self.send_json(200, plugin_install(pid, values))
                except ValueError as exc:
                    self.send_json(400, {"error": str(exc)})
                except RuntimeError as exc:
                    self.send_json(409, {"error": str(exc)})
            elif path in ("/api/plugin", "/api/component"):
                body = self.body_json()
                pid = str(body.get("name") or body.get("id") or "")
                action = str(body.get("action", ""))
                confirm = str(body.get("confirm", ""))
                try:
                    self.send_json(200, plugin_action(pid, action, confirm))
                except ValueError as exc:
                    self.send_json(400, {"error": str(exc)})
                except RuntimeError as exc:
                    self.send_json(409, {"error": str(exc)})
            elif path == "/api/plugin/settings":
                body = self.body_json()
                pid = str(body.get("name") or body.get("id") or "")
                values = body.get("values") or {}
                if not isinstance(values, dict):
                    self.send_json(400, {"error": "values 必须是对象"})
                    return
                try:
                    self.send_json(200, plugin_settings_save(pid, values))
                except ValueError as exc:
                    self.send_json(400, {"error": str(exc)})
                except RuntimeError as exc:
                    self.send_json(409, {"error": str(exc)})
            elif path == "/api/firewall":
                body = self.body_json()
                action = str(body.get("action") or "")
                spec = str(body.get("spec") or body.get("value") or "")
                try:
                    self.send_json(200, firewall_action(action, spec))
                except ValueError as exc:
                    self.send_json(400, {"error": str(exc)})
            elif path == "/api/upgrade":
                body = self.body_json()
                action = str(body.get("action") or "").strip()
                source = str(body.get("source") or "").strip()
                pid = str(body.get("id") or "").strip()
                try:
                    if action == "check":
                        self.send_json(200, upgrade_check(source))
                    elif action in ("panel", "plugins", "all", "plugin"):
                        self.send_json(200, upgrade_start(action, source, pid))
                    else:
                        self.send_json(400, {"error": "未知操作"})
                except ValueError as exc:
                    self.send_json(400, {"error": str(exc)})
            elif path == "/api/password":
                body = self.body_json()
                old = str(body.get("old", ""))
                new = str(body.get("new", ""))
                if not password_ok(old):
                    self.send_json(400, {"error": "原密码不正确"})
                    return
                if len(new) < 8:
                    self.send_json(400, {"error": "新密码至少 8 位"})
                    return
                self.save_password(new)
                self.send_json(200, {"ok": True, "message": "密码已保存，下次登录生效"})
            elif path == "/api/sources":
                try:
                    self.send_json(200, sources_save(self.body_json()))
                except ValueError as exc:
                    self.send_json(400, {"error": str(exc)})
            elif path == "/api/settings":
                body = self.body_json()
                value = str(body.get("sub_base", "")).strip().rstrip("/")
                if not sub_base_ok(value):
                    self.send_json(400, {"error": "对外地址必须是 http(s)://域名[:端口]，不能带账号或空格"})
                    return
                try:
                    panel_env_set("AMS_SUB_BASE", value)
                except OSError as exc:
                    self.send_json(500, {"error": "写入 panel.env 失败：%s" % exc})
                    return
                self.send_json(200, {
                    "ok": True,
                    "message": "已保存" if value else "已清空，改用当前访问地址",
                    "sub_base": value,
                    "sub_effective": sub_base(self),
                })
            elif path == "/api/relay/action":
                body = self.body_json()
                do = str(body.get("do", ""))
                if do == "install":
                    try:
                        et_port = int(str(body.get("et_port") or 0).strip() or 0)
                        etmgr_port = int(str(body.get("etmgr_port") or 0).strip() or 0)
                    except ValueError:
                        self.send_json(400, {"error": "端口必须是数字"})
                        return
                    for p in (et_port, etmgr_port):
                        if p and not 1 <= p <= 65535:
                            self.send_json(400, {"error": "端口超出范围"})
                            return
                    src = str(body.get("source") or "").strip()
                    if src and src not in {x["id"] for x in sources_state()["items"]}:
                        self.send_json(400, {"error": "未知内核源"})
                        return
                    try:
                        start_relay_install(et_port, etmgr_port, src)
                    except RuntimeError as exc:
                        self.send_json(409, {"error": str(exc)})
                        return
                    relay_reset_module()
                    self.send_json(200, {"ok": True, "job": relay_job_state()})
                else:
                    try:
                        self.send_json(200, relay_action(do))
                    except ValueError as exc:
                        self.send_json(400, {"error": str(exc)})
            elif path == "/api/relay/config":
                try:
                    self.send_json(200, relay_save(self.body_json()))
                except ValueError as exc:
                    self.send_json(400, {"error": str(exc)})
            elif path == "/api/plugin/api":
                body = self.body_json()
                pid = str(body.get("id") or body.get("name") or "")
                ep = str(body.get("ep") or body.get("endpoint") or "")
                payload = body.get("payload")
                if payload is None:
                    payload = {k: v for k, v in body.items()
                               if k not in ("id", "name", "ep", "endpoint")}
                try:
                    self.send_json(200, plugin_api(pid, ep, payload))
                except ValueError as exc:
                    self.send_json(400, {"error": str(exc)})
                except RuntimeError as exc:
                    self.send_json(409, {"error": str(exc)})
            else:
                self.send_text(404, "not found")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write(f"POST {path} error: {exc}\n")
            self.send_json(500, {"error": "服务端错误"})

    # -- API payloads
    def status_payload(self):
        meminfo = {}
        for line in read_text("/proc/meminfo").splitlines():
            if ":" in line:
                key, val = line.split(":", 1)
                meminfo[key] = int(val.strip().split()[0]) if val.strip().split() else 0
        total = meminfo.get("MemTotal", 0)
        avail = meminfo.get("MemAvailable", meminfo.get("MemFree", 0))
        used = max(0, total - avail)
        swap_total = meminfo.get("SwapTotal", 0)
        swap_free = meminfo.get("SwapFree", 0)
        load = os.getloadavg() if hasattr(os, "getloadavg") else (0, 0, 0)
        disk = shutil.disk_usage("/")
        uptime = float(read_text("/proc/uptime").split()[0] or 0) if read_text("/proc/uptime") else 0
        host = read_text("/etc/hostname").strip() or os.uname().nodename
        ips = local_ips()
        ip = ips[0] if ips else ""
        public_ip = public_ip_cached()
        return {
            "host": host,
            "kernel": os.uname().release,
            "uptime": int(uptime),
            "load": [round(x, 2) for x in load],
            "memory": {
                "total_kb": total,
                "used_kb": used,
                "available_kb": avail,
                "percent": round(used * 100.0 / total, 1) if total else 0,
            },
            "swap": {
                "total_kb": swap_total,
                "used_kb": max(0, swap_total - swap_free),
            },
            "disk": {
                "total": disk.total,
                "used": disk.used,
                "free": disk.free,
                "percent": round(disk.used * 100.0 / disk.total, 1),
            },
            "ip": ip,
            "ips": ips,
            "public_ip": public_ip,
            "services": services_payload(),
            "traffic": traffic_payload(),
            "protocols": protocol_states(),
            "job": job_state(),
            "systemd": HAS_SYSTEMD,
            "version": VERSION,
        }

    def nodes_payload(self):
        links = [x for x in read_text(os.path.join(AGS_HOME, "jhsub.txt")).splitlines() if x.strip()]
        uuid = read_text(os.path.join(AGS_HOME, "uuid"), 80).strip()
        base = f"{sub_base(self)}/sub/{SUB_TOKEN}"
        conf = read_conf()
        try:
            updated = int(os.path.getmtime(os.path.join(AGS_HOME, "jhsub.txt")))
        except OSError:
            updated = 0
        return {
            "uuid": uuid,
            "updated": updated,
            "name": conf.get("AMS_NAME", ""),
            "links": links[:200],
            "subs": {
                "clash": f"{base}/clash.yaml",
                "singbox": f"{base}/singbox.json",
                "links": f"{base}/links.txt",
                "base64": f"{base}/base64.txt",
            },
            "files": {
                "clash": os.path.isfile(os.path.join(AGS_HOME, "clmi.yaml")),
                "singbox": os.path.isfile(os.path.join(AGS_HOME, "sbox.json")),
            },
        }

    def logs_payload(self, name, lines):
        # 交给 ams 统一取日志（systemd / nohup / 文件都由它决定），面板不写死路径
        res = run([AMS_BIN, "logs", name, str(int(lines))], timeout=10)
        text = ((res.stdout or "") + (res.stderr or "")).strip()
        return text or "暂无日志（服务可能未启动）"

    def settings_payload(self):
        data = {
            "bind": BIND,
            "port": PORT,
            "user": PANEL_USER,
            "home": AGS_HOME,
            "conf": AMS_CONF,
            "bin": AMS_BIN,
            "dry_run": DRY_RUN,
            "version": VERSION,
            "systemd": HAS_SYSTEMD,
            "sources": sources_state(),
            "sub_base": (load_env(ENV_FILE).get("AMS_SUB_BASE") or "").strip().rstrip("/"),
            "sub_effective": sub_base(self),
        }
        nodes_env = load_env(AMS_CONF)
        data["argo"] = {
            "protocol": nodes_env.get("AMS_ARGO", ""),
            "domain": nodes_env.get("AMS_ARGO_DOMAIN", ""),
            "has_token": bool(nodes_env.get("AMS_ARGO_TOKEN", "")),
        }
        if any(man["id"] == "easytier" for man in load_plugins().values()):
            et_env = load_env(cfg("AMS_ET_ENV", "/etc/ams/easytier.env"))
            data["easytier"] = {
                "port": et_env.get("ET_PORT", "30168"),
                "installed": os.path.isdir(os.path.join(ET_HOME, "bin")),
            }
        return data

    def service_action(self, name, action):
        svc = next((s for s in visible_services() if s["name"] == name), None)
        if not svc:
            return {"error": "未知服务或所属插件未安装"}
        if name == "panel":
            return {"error": "面板自身请在 SSH 中用 systemctl restart ams-panel"}
        if action not in ("start", "stop", "restart"):
            return {"error": "未知操作"}
        if not HAS_SYSTEMD:
            return {"error": "当前系统没有 systemd，请用 ams 命令管理"}
        if DRY_RUN:
            return {"ok": True, "output": f"[dry-run] systemctl {action} {svc['unit']}"}
        res = run(["systemctl", action, svc["unit"]], timeout=15)
        time.sleep(1)
        state = service_state(svc)
        return {
            "ok": res.returncode == 0,
            "output": (res.stdout + res.stderr).strip() or "(无输出)",
            "state": state,
        }

    def save_password(self, new_password):
        global PASS_HASH
        salt = os.urandom(8).hex()
        digest = hashlib.sha256((salt + new_password).encode()).hexdigest()
        PASS_HASH = f"sha256${salt}${digest}"
        lines = []
        found = False
        try:
            with open(ENV_FILE, encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith("PANEL_PASS_HASH="):
                        lines.append(f"PANEL_PASS_HASH={PASS_HASH}\n")
                        found = True
                    else:
                        lines.append(line)
        except OSError:
            lines = []
        if not found:
            lines.append(f"PANEL_PASS_HASH={PASS_HASH}\n")
        tmp = ENV_FILE + ".tmp"
        parent = os.path.dirname(ENV_FILE)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.writelines(lines)
        os.chmod(tmp, 0o600)
        os.replace(tmp, ENV_FILE)

    # -- subscription files
    def serve_sub(self, path):
        parts = path.split("/")
        if len(parts) != 4 or parts[1] != "sub":
            self.send_text(404, "not found")
            return
        token, filename = parts[2], parts[3]
        if not SUB_TOKEN or not hmac.compare_digest(token, SUB_TOKEN):
            self.send_text(404, "not found")
            return
        mapping = {
            "links.txt": ("jhsub.txt", "text/plain; charset=utf-8"),
            "clash.yaml": ("clmi.yaml", "text/yaml; charset=utf-8"),
            "singbox.json": ("sbox.json", "application/json; charset=utf-8"),
        }
        if filename == "base64.txt":
            raw = read_text(os.path.join(AGS_HOME, "jhsub.txt")).encode()
            if not raw:
                self.send_text(404, "not ready")
                return
            self.send_text(200, base64.b64encode(raw).decode())
            return
        if filename not in mapping:
            self.send_text(404, "not found")
            return
        src, ctype = mapping[filename]
        data = read_text(os.path.join(AGS_HOME, src))
        if not data:
            self.send_text(404, "not ready")
            return
        # 订阅必须每次现取：任何中间层缓存都会让客户端一直拿到旧节点
        self.send_text(200, data, ctype, {
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
            "Vary": "*",
        })


# ---------------------------------------------------------------- pages
LOGIN_HTML = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AMS 登录</title>
<style>
html{color-scheme:light}
:root{--bg:#f6f8fb;--box:#ffffff;--line:#e3e8ef;--text:#0f172a;--muted:#64748b;--label:#475569;--input:#ffffff;--err-fg:#b91c1c;--err-bd:#fecaca;--err-bg:#fef2f2;--shadow:0 18px 50px rgba(15,23,42,.10)}
html[data-theme="dark"]{color-scheme:dark;--bg:#0b1020;--box:#121a2e;--line:#24304d;--text:#e6edf3;--muted:#8b9bb4;--label:#a9b7cc;--input:#0b1222;--err-fg:#ffb4bf;--err-bd:#6b1f2b;--err-bg:#3b1219;--shadow:0 20px 60px rgba(0,0,0,.45)}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center;background:var(--bg);color:var(--text);font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,"PingFang SC","Microsoft YaHei",sans-serif}
.box{width:min(360px,92vw);background:var(--box);border:1px solid var(--line);border-radius:14px;padding:28px;box-shadow:var(--shadow)}
h1{margin:0 0 4px;font-size:20px}
p.sub{margin:0 0 22px;color:var(--muted);font-size:12px}
label{display:block;font-size:12px;color:var(--label);margin-bottom:6px}
input{width:100%;padding:11px 12px;border-radius:9px;border:1px solid var(--line);background:var(--input);color:var(--text);font-size:14px;outline:none}
input:focus{border-color:#2563eb}
button{margin-top:16px;width:100%;padding:11px;border:0;border-radius:9px;background:#2563eb;color:#fff;font-weight:600;font-size:14px;cursor:pointer}
button:hover{background:#1d4ed8}
.err{margin:0 0 14px;padding:9px 11px;border-radius:8px;background:var(--err-bg);border:1px solid var(--err-bd);color:var(--err-fg);font-size:12px}
.foot{margin-top:18px;color:var(--muted);font-size:11px;text-align:center}
.theme{position:fixed;right:14px;top:12px;background:transparent;border:1px solid var(--line);color:var(--muted);width:auto;margin:0;padding:5px 10px;font-weight:400;font-size:12px}
.theme:hover{background:transparent;border-color:var(--muted)}
</style>
<script>try{if(localStorage.getItem("ams-theme")==="dark")document.documentElement.dataset.theme="dark"}catch(e){}</script>
</head>
<body>
<button class="theme" id="themeBtn" type="button">🌙 暗色</button>
<form class="box" method="post" action="/login">
  <h1>AMS 管理面板</h1>
  <p class="sub">小内存服务器 · 节点与服务管理</p>
  __ERROR__
  <label for="password">登录密码</label>
  <input id="password" name="password" type="password" autocomplete="current-password" autofocus required>
  <button type="submit">登录</button>
  <div class="foot">默认用户 admin · 密码见 /root/ams-panel.txt</div>
</form>
<script>
(function(){var b=document.getElementById("themeBtn");function paint(){var d=document.documentElement.dataset.theme==="dark";b.textContent=d?"☀️ 亮色":"🌙 暗色";}paint();b.onclick=function(){var t=document.documentElement.dataset.theme==="dark"?"light":"dark";try{localStorage.setItem("ams-theme",t)}catch(e){}document.documentElement.dataset.theme=t==="dark"?"dark":"";paint();};})();
</script>
</body></html>
"""

APP_HTML = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AMS 管理面板</title>
<style>
html{color-scheme:light}
:root{--bg:#f6f8fb;--card:#ffffff;--line:#e3e8ef;--text:#0f172a;--muted:#64748b;
--head:#ffffff;--btn:#f1f5f9;--btn-hover:#e2e8f0;--input:#ffffff;--pre:#f8fafc;--th:#f1f5f9;--bar:#e2e8f0;
--blue:#2563eb;--green:#16a34a;--red:#dc2626;--amber:#d97706;
--pill-ok-fg:#15803d;--pill-ok-bd:#bbf7d0;--pill-ok-bg:#f0fdf4;
--pill-bad-fg:#b91c1c;--pill-bad-bd:#fecaca;--pill-bad-bg:#fef2f2;
--danger-fg:#b91c1c;--danger-bd:#fecaca;--danger-bg:#fef2f2;
--toast-bg:#ffffff;--toast-bd:#cbd5e1;--toast-fg:#0f172a}
html[data-theme="dark"]{color-scheme:dark;--bg:#0b1020;--card:#121a2e;--line:#24304d;--text:#e6edf3;--muted:#8b9bb4;
--head:#0e1526;--btn:#18233c;--btn-hover:#1d2a47;--input:#0b1222;--pre:#080d19;--th:#0f172a;--bar:#1e293b;
--blue:#3b82f6;--green:#22c55e;--red:#ef4444;--amber:#f59e0b;
--pill-ok-fg:#86efac;--pill-ok-bd:#14532d;--pill-ok-bg:#052e16;
--pill-bad-fg:#fca5a5;--pill-bad-bd:#7f1d1d;--pill-bad-bg:#2a0b0b;
--danger-fg:#ffb4bf;--danger-bd:#6b1f2b;--danger-bg:#3b1219;
--toast-bg:#13233f;--toast-bd:#2b4670;--toast-fg:#dbeafe}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,"PingFang SC","Microsoft YaHei",sans-serif}
header{display:flex;align-items:center;gap:14px;padding:14px 20px;border-bottom:1px solid var(--line);background:var(--head);position:sticky;top:0;z-index:5}
header h1{margin:0;font-size:16px;font-weight:700;letter-spacing:.2px}
header h1 span{color:var(--muted);font-weight:400;font-size:12px;margin-left:6px}
header .grow{flex:1}
.pill{font-size:11px;padding:3px 9px;border-radius:99px;border:1px solid var(--line);color:var(--muted)}
.pill.ok{color:var(--pill-ok-fg);border-color:var(--pill-ok-bd);background:var(--pill-ok-bg)}
.pill.bad{color:var(--pill-bad-fg);border-color:var(--pill-bad-bd);background:var(--pill-bad-bg)}
button{font:inherit;cursor:pointer;border:1px solid var(--line);background:var(--btn);color:var(--text);padding:7px 12px;border-radius:8px}
button:hover{border-color:var(--muted);background:var(--btn-hover)}
button.primary{background:#2563eb;border-color:#2563eb;color:#fff}
button.primary:hover{background:#1d4ed8}
button.danger{background:var(--danger-bg);border-color:var(--danger-bd);color:var(--danger-fg)}
button.mini{padding:4px 9px;font-size:12px}
nav{display:flex;gap:2px;padding:0 14px;border-bottom:1px solid var(--line);background:var(--head);overflow:auto}
nav a{padding:11px 14px;color:var(--muted);text-decoration:none;font-size:13px;border-bottom:2px solid transparent;white-space:nowrap}
nav a.on{color:var(--text);border-bottom-color:var(--blue)}
main{padding:20px;max-width:1100px;margin:0 auto}
section{display:none}
section.on{display:block}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:15px}
.card h3{margin:0 0 8px;font-size:12px;color:var(--muted);font-weight:500}
.card .big{font-size:22px;font-weight:700}
.card .small{font-size:11px;color:var(--muted);margin-top:2px}
.bar{height:6px;border-radius:99px;background:var(--bar);margin-top:9px;overflow:hidden}
.bar i{display:block;height:100%;background:linear-gradient(90deg,#3b82f6,#22d3ee)}
.bar.warn i{background:linear-gradient(90deg,#f59e0b,#ef4444)}
table{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);border-radius:12px;overflow:hidden}
th,td{text-align:left;padding:10px 12px;border-bottom:1px solid var(--line);font-size:13px;vertical-align:middle}
th{color:var(--muted);font-weight:500;font-size:11px;text-transform:uppercase;letter-spacing:.5px;background:var(--th)}
tr:last-child td{border-bottom:0}
.dot{display:inline-block;width:7px;height:7px;border-radius:99px;margin-right:6px;background:#64748b}
.dot.ok{background:var(--green)}.dot.bad{background:var(--red)}.dot.warn{background:var(--amber)}
.tag{display:inline-block;padding:1px 7px;margin:0 4px 4px 0;border:1px solid var(--line);border-radius:99px;font-size:11px;color:var(--muted)}
code,pre{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
pre{background:var(--pre);border:1px solid var(--line);border-radius:10px;padding:13px;overflow:auto;max-height:420px;font-size:12px;white-space:pre-wrap;word-break:break-all}
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.row>*{margin:0}
/* 同一行控件统一高度：输入框/下拉/按钮不再一大一小 */
.row>input:not([type=checkbox]):not([type=radio]),.row>select,.row>button{height:37px;box-sizing:border-box;font-size:13px}
.row>input:not([type=checkbox]):not([type=radio]),.row>select{flex:0 1 auto;min-width:190px;max-width:420px;padding:0 10px}
.row>select{padding-right:32px;line-height:35px}
.row>button,.row>button.mini{padding:0 13px;line-height:35px}
.spacer{flex:1}
.muted{color:var(--muted)}
.small{font-size:12px}
.linkbox{display:flex;gap:8px;margin-top:6px}
.linkbox input{flex:1;min-width:0;padding:7px 9px;border-radius:7px;border:1px solid var(--line);background:var(--input);color:var(--text);font-size:12px}
.protos{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:8px;margin:10px 0 16px}
.proto{display:flex;align-items:center;gap:9px;background:var(--th);border:1px solid var(--line);border-radius:9px;padding:9px 11px}
.proto input[type=checkbox]{width:16px;height:16px;accent-color:#2563eb}
.proto .name{flex:1;font-size:12px}
.proto input[type=number]{width:76px;padding:5px 7px;border-radius:6px;border:1px solid var(--line);background:var(--input);color:var(--text);font-size:12px}
.field{display:flex;flex-direction:column;gap:5px;margin-bottom:11px;min-width:0}
.field label{font-size:12px;color:var(--muted);line-height:1.4}
.field input,.field select{margin-top:auto;width:100%;max-width:420px;padding:8px 10px;border-radius:8px;border:1px solid var(--line);background:var(--input);color:var(--text);font:inherit;line-height:1.55;box-sizing:border-box}
.field input[type=checkbox]{width:16px;height:16px;margin:0;padding:0;accent-color:#2563eb}
/* 通用输入框：不在 .field/.linkbox/.proto 里的裸 input 也要跟主题一致（此前用浏览器原生样式，行内与按钮对不齐） */
:where(input:not([type=checkbox]):not([type=radio]),textarea){font:inherit;padding:8px 10px;border-radius:8px;border:1px solid var(--line);background:var(--input);color:var(--text);line-height:1.55;box-sizing:border-box}
select{font:inherit;line-height:1.55;padding:8px 32px 8px 10px;border-radius:8px;border:1px solid var(--line);background-color:var(--input);color:var(--text);max-width:100%;-webkit-appearance:none;appearance:none;background-image:url("data:image/svg+xml;charset=utf8,%3Csvg xmlns='http://www.w3.org/2000/svg' width='14' height='14' viewBox='0 0 24 24' fill='none' stroke='%2364748b' stroke-width='2.2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpolyline points='6 9 12 15 18 9'/%3E%3C/svg%3E");background-repeat:no-repeat;background-position:right 11px center;cursor:pointer;transition:border-color .15s,box-shadow .15s}
select:hover{border-color:var(--muted)}
select:focus,input:focus{outline:none;border-color:var(--blue);box-shadow:0 0 0 3px rgba(37,99,235,.16)}
select option{background:var(--card);color:var(--text)}
h2{font-size:15px;margin:0 0 12px}
h3.sec{font-size:12px;color:var(--muted);margin:18px 0 8px;text-transform:uppercase;letter-spacing:.5px}
.toast{position:fixed;right:16px;bottom:16px;background:var(--toast-bg);border:1px solid var(--toast-bd);color:var(--toast-fg);box-shadow:0 8px 24px rgba(15,23,42,.14);padding:10px 14px;border-radius:9px;font-size:12px;opacity:0;transform:translateY(8px);transition:.2s;z-index:20;max-width:70vw}
.toast.on{opacity:1;transform:none}
@media(max-width:600px){main{padding:12px}header{padding:12px}th:nth-child(3),td:nth-child(3){display:none}}
</style>
<script>try{if(localStorage.getItem("ams-theme")==="dark")document.documentElement.dataset.theme="dark"}catch(e){}</script>
</head>
<body>
<header>
  <h1>AMS<span>小服务器管理面板</span></h1>
  <span class="pill" id="statePill">连接中</span>
  <div class="grow"></div>
  <span class="small muted" id="userBox">__USER__</span>
  <button class="mini" id="themeBtn" title="切换亮色/暗色">🌙 暗色</button>
  <button class="mini" id="logout">退出</button>
</header>
<nav>
  <a href="#" data-tab="overview" class="on">概览</a>
  <a href="#" data-tab="services">服务</a>
  <a href="#" data-tab="plugins">插件</a>
  <a href="#" data-tab="firewall" data-plugin="firewall" hidden>防火墙</a>
  <a href="#" data-tab="nodes" data-plugin="nodes" hidden>节点</a>
  <a href="#" data-tab="logs">日志</a>
  <a href="#" data-tab="relay" data-plugin="easytier" hidden>EasyTier</a>
  <a href="#" data-tab="upgrade">升级</a>
  <a href="#" data-tab="settings">设置</a>
</nav>
<main>
<section id="tab-overview" class="on">
  <div class="grid">
    <div class="card"><h3>内存</h3><div class="big" id="memBig">-</div><div class="bar" id="memBar"><i style="width:0"></i></div><div class="small" id="memSmall">-</div></div>
    <div class="card"><h3>负载（1/5/15 分钟）</h3><div class="big" id="loadBig">-</div><div class="small" id="loadSmall">-</div></div>
    <div class="card"><h3>磁盘</h3><div class="big" id="diskBig">-</div><div class="bar" id="diskBar"><i style="width:0"></i></div><div class="small" id="diskSmall">-</div></div>
    <div class="card"><h3>运行时间</h3><div class="big" id="uptimeBig">-</div><div class="small" id="hostSmall">-</div></div>
    <div class="card"><h3>本机 IP</h3><div class="big" id="ipBig">-</div><div class="small" id="ipSmall">-</div></div>
    <div class="card" id="trCard" style="display:none"><h3>流量统计</h3><div class="big" id="trBig">-</div><div class="small" id="trSmall">-</div></div>
  </div>
  <h3 class="sec">服务状态</h3>
  <table><thead><tr><th>服务</th><th>状态</th><th>PID</th><th>内存</th></tr></thead><tbody id="svcMini"></tbody></table>
  <h3 class="sec">节点</h3>
  <table><thead><tr><th>协议</th><th>端口</th><th>状态</th></tr></thead><tbody id="nodeMini"></tbody></table>
</section>

<section id="tab-services">
  <h2>服务</h2>
  <p class="small muted">只列出面板自身与<b>已安装插件</b>声明的服务；插件未安装则不占位。启停通常由插件页统一管理。</p>
  <table><thead><tr><th>服务</th><th>所属插件</th><th>状态</th><th>PID</th><th>内存</th><th>操作</th></tr></thead><tbody id="svcRows"></tbody></table>
</section>

<section id="tab-plugins">
  <h2>插件管理</h2>
  <p class="small muted">面板只做服务器管理（资源、服务、网络、账号）。节点、Argo、WARP、EasyTier 等都是插件：安装后才会出现对应菜单，卸载后菜单自动消失。卸载会停止服务并删除其配置与数据，需输入插件 ID 确认。</p>
  <h3 class="sec">已安装</h3>
  <div class="grid" id="pluginGrid"><div class="card"><div class="small muted">加载中…</div></div></div>
  <h3 class="sec">插件市场</h3>
  <p class="small muted">仓库内置插件；把插件目录放进 <code>plugins/&lt;id&gt;/plugin.json</code> 后刷新即可出现在这里。</p>
  <div class="grid" id="marketGrid"></div>
  <h3 class="sec">插件日志</h3>
  <div class="row">
    <select id="pluginLogSel"></select>
    <select id="pluginLogLines"><option>60</option><option selected>200</option><option>500</option></select>
    <button class="mini" id="pluginLogBtn">刷新</button>
    <span class="small muted" id="pluginLogMeta"></span>
  </div>
  <pre id="pluginLog">-</pre>
  <h3 class="sec">操作输出</h3>
  <pre id="pluginOut">-</pre>
</section>

<section id="tab-relay">
  <h2>EasyTier 中继</h2>
  <div id="relayGate" class="card" style="display:none">
    <h3>未安装</h3>
    <p class="small muted" id="relayGateMsg">-</p>
    <div class="row" style="margin-top:10px">
      <div class="field"><label>中继端口（TCP+UDP）</label><input id="etInstallPort" type="number" value="30168" min="1" max="65535"></div>
      <button class="primary" id="etInstallBtn">安装 EasyTier</button>
    </div>
    <pre id="etInstallLog" style="display:none;margin-top:12px">-</pre>
  </div>

  <div id="relayMain" style="display:none">
    <div class="grid">
      <div class="card"><h3>核心状态</h3><div class="big" id="etState">-</div><div class="small" id="etPid">-</div></div>
      <div class="card"><h3>虚拟 IP / NAT</h3><div class="big" id="etIp">-</div><div class="small" id="etNat">-</div></div>
      <div class="card"><h3>对端 / 连接</h3><div class="big" id="etPeers">-</div><div class="small" id="etConns">-</div></div>
      <div class="card"><h3>流量（收 / 发）</h3><div class="big" id="etRx">-</div><div class="small" id="etTx">-</div></div>
    </div>
    <div class="row" style="margin-top:12px">
      <button class="primary mini" id="etStart">启动</button>
      <button class="mini" id="etRestart">重启</button>
      <button class="danger mini" id="etStop">停止</button>
      <button class="mini" id="etRefresh">刷新</button>
      <span class="spacer"></span><span class="small muted" id="etMeta"></span>
    </div>

    <h3 class="sec">对端</h3>
    <table><thead><tr><th>主机</th><th>虚拟 IP</th><th>延迟</th><th>丢包</th><th>收</th><th>发</th><th>NAT</th><th>版本</th></tr></thead><tbody id="etPeerRows"></tbody></table>

    <h3 class="sec">路由</h3>
    <table><thead><tr><th>虚拟 IP</th><th>主机</th><th>代理网段</th><th>下一跳</th><th>跳数</th><th>延迟</th></tr></thead><tbody id="etRouteRows"></tbody></table>

    <h3 class="sec">网络流量</h3>
    <table><thead><tr><th>网络</th><th>接收</th><th>发送</th><th>转发</th><th>自身收</th><th>自身发</th></tr></thead><tbody id="etNetRows"></tbody></table>

    <h3 class="sec">监听端口（/proc 实测）</h3>
    <div class="row" id="etPortTags"><span class="small muted">-</span></div>

    <h3 class="sec">当前连接</h3>
    <table><thead><tr><th>远端</th><th>状态</th><th>本地</th></tr></thead><tbody id="etConnRows"></tbody></table>

    <h3 class="sec">接入模板</h3>
    <p class="small muted">在客户端机器上执行即可接入本中继（需先在参数里填对外域名或公网 IP）。</p>
    <div id="etTemplates"><span class="small muted">-</span></div>

    <h3 class="sec">自检</h3>
    <div class="row"><button class="mini" id="etHealthBtn">运行自检</button><span class="small muted" id="etHealthMeta"></span></div>
    <table><thead><tr><th>检查项</th><th>结果</th><th>详情</th></tr></thead><tbody id="etHealthRows"><tr><td colspan="3" class="muted">点「运行自检」</td></tr></tbody></table>

    <h3 class="sec">进程</h3>
    <table><thead><tr><th>进程</th><th>状态</th><th>PID</th><th>内存</th><th>已运行</th></tr></thead><tbody id="etProcRows"></tbody></table>

    <h3 class="sec">组网配置</h3>
    <p class="small muted">中继模式只转发流量、不建 TUN；自定义组网可分配虚拟 IP、代理网段、接入对端，表单覆盖 easytier-core 官方全部组网参数；也可直接贴官方 TOML。</p>
    <div class="grid">
      <div class="field"><label>组网模式</label><select id="etMode"><option value="relay">中继（仅转发，默认）</option><option value="custom">自定义组网（建 TUN / 分配 IP）</option></select></div>
      <div class="field"><label>主机名</label><input id="etHost"></div>
      <div class="field"><label>网络名称</label><input id="etNetName"></div>
      <div class="field"><label>网络密钥</label><input id="etNetSecret" type="password" autocomplete="new-password" placeholder="留空不修改"></div>
      <div class="field"><label>转发白名单</label><input id="etWhitelist" placeholder="* 或 net1,net2"></div>
      <div class="field"><label>监听端口（TCP+UDP）</label><input id="etPort" type="number" min="1" max="65535"></div>
      <div class="field"><label>RPC 端口</label><input id="etRpc" placeholder="127.0.0.1:15888"></div>
      <div class="field"><label>对外域名（接入模板用）</label><input id="etPublicDomain" placeholder="例如 relay.example.com"></div>
      <div class="field"><label>对外 IP（接入模板用）</label><input id="etPublicIp" placeholder="可留空"></div>
      <div class="field"><label>额外参数（空格分隔）</label><input id="etExtra" placeholder="可选"></div>
    </div>
    <div class="row">
      <label class="small muted"><input type="checkbox" id="etTcp" style="width:14px;height:14px;vertical-align:-2px"> 监听 TCP</label>
      <label class="small muted"><input type="checkbox" id="etUdp" style="width:14px;height:14px;vertical-align:-2px"> 监听 UDP</label>
      <label class="small muted"><input type="checkbox" id="etNoTun" style="width:14px;height:14px;vertical-align:-2px"> 不创建 TUN（仅转发）</label>
    </div>
    <div id="etAdv"></div>
    <details style="margin-top:10px"><summary class="small muted">高级：官方 TOML 配置（填写后优先于上面的表单）</summary>
      <p class="small muted">直接粘贴 easytier-core 官方配置文件全文；留空则使用表单参数。保存时会写入 data/custom.toml（600）并以 --config-file 启动。</p>
      <textarea id="etToml" rows="12" spellcheck="false" style="width:100%;font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12px"></textarea>
      <div class="row"><button class="mini" id="etTomlParse">解析到表单</button><span class="small muted" id="etTomlMeta">把官方 TOML 反向填入上面的表单，可视化改完再保存</span></div>
    </details>
    <div class="row">
      <button class="primary" id="etSave">保存参数</button>
      <button class="mini" id="etApply">保存并重启</button>
      <span class="small muted">保存后需重启核心生效</span>
    </div>

    <h3 class="sec">启动参数</h3>
    <pre id="etArgs">-</pre>

    <h3 class="sec">日志</h3>
    <div class="row">
      <select id="etLogSrc"><option value="core">core.log</option><option value="etmgr">etmgr.log</option></select>
      <select id="etLogLines"><option>60</option><option selected>200</option><option>500</option></select>
      <button class="mini" id="etLoadLog">刷新</button>
      <span class="small muted" id="etLogMeta"></span>
    </div>
    <pre id="etLog">-</pre>
  </div>
</section>

<section id="tab-nodes">
  <h2>节点与订阅</h2>
  <div class="row"><button id="refreshNodes" class="mini">刷新</button><span class="small muted" id="nodeMeta"></span></div>
  <h3 class="sec">订阅地址</h3>
  <div id="subBox"></div>
  <h3 class="sec">分享链接</h3>
  <pre id="linksBox">-</pre>
</section>

<section id="tab-firewall">
  <h2>防火墙</h2>
  <p class="small muted">自实现端口防火墙（iptables 内核接口，不依赖 firewalld/ufw/宝塔）：只维护自有链 AMS_FW，默认拒绝时仅放行清单与基础保护端口可达。SSH 与当前面板端口始终保留，规则一次写入内核，零常驻。</p>
  <div class="grid">
    <div class="card"><h3>状态</h3><div class="big" id="fwState">-</div><div class="small" id="fwMeta">-</div><div class="small muted" style="margin-top:2px" id="fwTune">-</div></div>
    <div class="card"><h3>默认策略</h3>
      <div class="row" style="margin-top:2px"><select id="fwMode"><option value="deny">拒绝（仅放行清单）</option><option value="allow">允许（仅封禁清单）</option></select><button class="mini" id="fwModeBtn">切换</button></div>
      <div class="small muted" id="fwModeHint">拒绝模式：未列出的端口全部丢弃，封禁清单优先级最高；允许模式：只丢弃封禁清单中的端口。</div>
    </div>
  </div>
  <div class="row" style="margin-top:12px">
    <button class="primary" id="fwAuto">一键放行插件端口</button>
    <button class="mini" id="fwPrune" title="移除无声明、无监听的历史放行项">清理残留</button>
    <button class="mini" id="fwEnable">启用</button>
    <button class="mini" id="fwDisable">停用</button>
    <button class="mini" id="fwRefresh">刷新</button>
    <span class="small muted" id="fwMsg"></span>
  </div>
  <h3 class="sec">暴露端口</h3>
  <table><thead><tr><th>端口</th><th>协议</th><th>来源</th><th>监听</th><th>状态</th><th>操作</th></tr></thead><tbody id="fwRows"></tbody></table>
  <div class="row" style="margin-top:8px">
    <input id="fwAddSpec" placeholder="端口/协议，如 8080/tcp 或 8000-8010/udp，可加 @CIDR 限制来源">
    <button class="mini" id="fwAddAllow">放行</button>
    <button class="mini danger" id="fwAddDeny">封禁</button>
  </div>
  <h3 class="sec">规则快照（AMS_FW）</h3>
  <pre id="fwRules">-</pre>
</section>

<section id="tab-logs">
  <h2>日志</h2>
  <div class="row">
    <select id="logName"></select>
    <select id="logLines"><option>60</option><option selected>120</option><option>300</option></select>
    <button id="loadLogs" class="mini">刷新</button>
    <span class="small muted" id="logMeta"></span>
  </div>
  <pre id="logBox">加载中…</pre>
</section>

<section id="tab-install">
  <h2 id="installTitle">安装插件</h2>
  <p class="small muted" id="installHint">表单由插件清单声明，面板统一渲染与校验。</p>
  <div id="installCaps" class="small muted" style="margin-bottom:10px"></div>
  <div class="grid" id="installForm"></div>
  <div class="row" style="margin-top:14px">
    <button class="primary" id="installBtn">开始安装</button>
    <button class="mini" id="installCancel">返回</button>
    <span class="small muted" id="installMeta"></span>
  </div>
  <h3 class="sec">安装日志</h3>
  <pre id="installLog">-</pre>
</section>

<section id="tab-psettings">
  <h2 id="psettingsTitle">插件参数</h2>
  <p class="small muted" id="psettingsHint">参数保存到插件自己的 env 文件（600），保存后按插件声明自动重载。</p>
  <div class="grid" id="psettingsForm"></div>
  <div class="row" style="margin-top:14px">
    <button class="primary" id="psettingsSave">保存</button>
    <button class="mini" id="psettingsBack">返回插件</button>
    <span class="small muted" id="psettingsMeta"></span>
  </div>
  <h3 class="sec">输出</h3>
  <pre id="psettingsOut">-</pre>
</section>

<section id="tab-upgrade">
  <h2>升级</h2>
  <p class="small muted">面板与插件从同一个源升级（官方上游 / 自定义源 / 离线目录）。只替换程序文件：<code>/etc/ams</code> 下的配置、面板密码、插件 env 与数据不受影响；插件服务升级后自动重启，面板升级后自动重启面板。</p>
  <div class="card">
    <h3>面板与源</h3>
    <div class="row">
      <select id="upSource"></select>
      <button class="mini" id="upCheck">检查更新</button>
      <button class="primary" id="upPanelBtn">升级面板并重启</button>
      <span class="small muted" id="upPanelMeta">当前 -</span>
    </div>
    <div class="small muted" id="upSourceHint" style="margin-top:8px"></div>
  </div>
  <h3 class="sec">插件</h3>
  <table><thead><tr><th>插件</th><th>当前</th><th>最新</th><th>状态</th><th>操作</th></tr></thead><tbody id="upRows"></tbody></table>
  <div class="row" style="margin-top:8px">
    <button class="primary" id="upAllBtn">升级全部插件</button>
    <span class="small muted" id="upMsg"></span>
  </div>
  <h3 class="sec">升级日志</h3>
  <pre id="upLog">-</pre>
</section>

<section id="tab-settings">
  <h2>设置</h2>
  <div class="card">
    <h3>修改面板密码</h3>
    <div class="field"><label>原密码</label><input id="oldPass" type="password" autocomplete="current-password"></div>
    <div class="field"><label>新密码（至少 8 位）</label><input id="newPass" type="password" autocomplete="new-password"></div>
    <button class="primary" id="savePass">保存</button>
  </div>
  <div class="card">
    <h3>订阅对外地址</h3>
    <p class="small muted">客户端拉取订阅用的地址。服务器 IP 被墙、或经 Cloudflare 隧道/代理访问时，填对外域名（如 <code>https://ams.example.com</code>）；留空则用浏览器当前访问的主机名。</p>
    <div class="field"><label>对外地址</label><input id="subBase" placeholder="https://ams.example.com"></div>
    <button class="primary" id="saveSubBase">保存</button>
    <div class="small muted" id="subBaseHint"></div>
  </div>
  <div class="card">
    <h3>内核源</h3>
    <p class="small muted">安装插件时下载内核的来源，仅公开仓库。</p>
    <div id="srcForm"></div>
    <button class="primary" id="saveSources">保存</button>
    <div class="small muted" id="srcHint"></div>
  </div>
  <h3 class="sec">运行信息</h3>
  <pre id="settingsBox">-</pre>
</section>
</main>
<div class="toast" id="toast"></div>
<script>
const CSRF="__CSRF__";
const $=s=>document.querySelector(s);
const esc=s=>String(s==null?"":s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
let lastStatus=null, jobTimer=null;

// ---------------- 通用表单渲染：schema + show_if 级联（插件安装表单与设置页共用） ----------------
function formVisible(f, vals){
  const c=f.show_if;
  if(!c)return true;
  const v=vals[c.key]==null?"":String(vals[c.key]);
  if(c.in)return c.in.map(String).indexOf(v)>=0;
  if(c.not_in)return c.not_in.map(String).indexOf(v)<0;
  if(c.equals!==undefined)return v===String(c.equals);
  return true;
}
function renderForm(host, fields, values, opts){
  opts=opts||{};
  fields=fields||[];
  const state=Object.assign({},values||{});
  function html(f){
    const key=esc(f.key), label=esc(f.label||f.key);
    const hint=f.hint?` <span class="small muted">${esc(f.hint)}</span>`:"";
    if(f.type==="protocols")
      return `<div class="field" style="grid-column:1/-1"><label>${label}${hint}</label><div data-custom="${key}"></div></div>`;
    if(f.type==="select"){
      const cur=state[f.key]==null?(f.default==null?"":f.default):state[f.key];
      const os=(f.options||[]).map(o=>`<option value="${esc(o.value)}"${String(o.value)===String(cur)?" selected":""}>${esc(o.label)}</option>`).join("");
      return `<div class="field"><label>${label}${hint}</label><select data-f="${key}">${os}</select></div>`;
    }
    const type=f.type==="password"?"password":f.type==="number"?"number":"text";
    const attrs=[`data-f="${key}"`,`type="${type}"`,`value="${esc(state[f.key]==null?(f.default==null?"":f.default):state[f.key])}"`];
    if(f.type==="number"){attrs.push(`min="${f.min??1}"`,`max="${f.max??65535}"`);}
    if(f.placeholder)attrs.push(`placeholder="${esc(f.placeholder)}"`);
    if(f.readonly)attrs.push("readonly");
    return `<div class="field"><label>${label}${hint}</label><input ${attrs.join(" ")}></div>`;
  }
  host.innerHTML=fields.map(html).join("");
  fields.forEach((f,i)=>{
    const row=host.children[i];
    if(!row)return;
    const el=row.querySelector(`[data-f="${f.key}"]`);
    if(el){
      const sync=()=>{state[f.key]=el.value;refresh();};
      el.oninput=sync;el.onchange=sync;
    }
    const box=row.querySelector(`[data-custom="${f.key}"]`);
    if(box&&opts.custom)opts.custom(f,box,state,()=>refresh());
  });
  function refresh(){
    fields.forEach((f,i)=>{const row=host.children[i];if(row)row.style.display=formVisible(f,state)?"":"none";});
    if(opts.onChange)opts.onChange(state);
  }
  refresh();
  return {state:state, fields:fields, refresh:refresh, values:()=>Object.assign({},state)};
}

function formMissing(ctl,opts){
  opts=opts||{};
  if(!ctl||!ctl.fields)return "";
  for(const f of ctl.fields){
    if(f.type==="protocols")continue;
    if(!f.required)continue;
    if(opts.skipPassword&&f.type==="password")continue;
    if(typeof formVisible==="function"&&!formVisible(f,ctl.state))continue;
    const v=String(ctl.state[f.key]==null?(f.default==null?"":f.default):ctl.state[f.key]).trim();
    if(!v)return f.label||f.key;
  }
  return "";
}
function toast(msg,ms=2600){const t=$("#toast");t.textContent=msg;t.classList.add("on");clearTimeout(t._t);t._t=setTimeout(()=>t.classList.remove("on"),ms);}
async function fetchR(path,opts){
  // 网络层抖动（代理/高负载主机）会让 fetch 直接抛 TypeError；重试两次再放弃
  let last;
  for(let i=0;i<3;i++){
    try{return await fetch(path,opts);}
    catch(e){last=e;if(i<2)await new Promise(r=>setTimeout(r,600*(i+1)));}
  }
  throw last;
}
async function api(path,opts={}){
  opts.headers=Object.assign({},opts.headers||{});
  if(opts.method&&opts.method!=="GET") opts.headers["X-CSRF"]=CSRF;
  if(opts.body&&typeof opts.body!=="string"){opts.headers["Content-Type"]="application/json";opts.body=JSON.stringify(opts.body);}
  const r=await fetchR(path,opts);
  if(r.status===401){location="/login";throw new Error("未登录");}
  const txt=await r.text();
  let data; try{data=JSON.parse(txt);}catch(e){data=txt;}
  if(!r.ok) throw new Error((data&&data.error)||txt||("HTTP "+r.status));
  return data;
}
function fmtBytes(kb){if(!kb)return"0 MB";const mb=kb/1024;return mb>=1024?(mb/1024).toFixed(1)+" GB":mb.toFixed(0)+" MB";}
function fmtDur(sec){sec=Math.max(0,sec|0);const d=Math.floor(sec/86400),h=Math.floor(sec%86400/3600),m=Math.floor(sec%3600/60);return d?`${d}天 ${h}小时`:(h?`${h}小时 ${m}分`:`${m}分钟`);}
function stateDot(s){const ok=["active","running","active (running)"].includes(s);const bad=["failed","inactive","dead"].includes(s);return `<span class="dot ${ok?"ok":bad?"bad":"warn"}"></span>${esc(s)}`;}

// ---- 主题：默认亮色，暗色存 localStorage
function paintTheme(){const b=document.getElementById("themeBtn");if(b)b.textContent=document.documentElement.dataset.theme==="dark"?"☀️ 亮色":"🌙 暗色";}
paintTheme();
document.getElementById("themeBtn").onclick=()=>{
  const dark=document.documentElement.dataset.theme==="dark";
  const t=dark?"light":"dark";
  try{localStorage.setItem("ams-theme",t);}catch(e){}
  document.documentElement.dataset.theme=dark?"":"dark";
  paintTheme();
};

// ---- 插件管理（面板只做服务器管理，业务能力全部插件化）
const PLUGIN_VERBS={install:["primary","安装"],start:["","启动"],restart:["","重启"],stop:["","停止"],uninstall:["danger","卸载"]};
let PLUGINS=[];
function escAttr(x){return esc(x);}
function pluginButtons(p){
  const btns=(p.actions||[]).map(a=>{
    const m=PLUGIN_VERBS[a]||["",a];
    const off=a==="install"&&p.blocked;
    return `<button class="mini ${m[0]}" data-pid="${escAttr(p.id)}" data-pact="${a}" data-plabel="${escAttr(p.name)}"${off?" disabled title=\""+escAttr(p.blocked)+"\"":""}>${m[1]}</button>`;
  });
  if(p.installed&&p.has_settings)
    btns.unshift(`<button class="mini" data-pid="${escAttr(p.id)}" data-pact="settings" data-plabel="${escAttr(p.name)}">参数</button>`);
  return btns.join(" ")||`<span class="small muted">无可用操作</span>`;
}
function pluginCard(p){
  const dot=p.running?"ok":p.installed?"warn":"bad";
  const state=p.running?"运行中":p.installed?"已安装 · 未运行":"未安装";
  const meta=[p.version?"v"+p.version:"",p.rss_kb?fmtBytes(p.rss_kb):""].filter(Boolean).join(" · ");
  const caps=(p.capabilities||[]).map(c=>`<span class="tag">${esc(c)}</span>`).join(" ");
  const block=p.blocked?`<div class="small" style="margin-top:2px;color:#b45309">${esc(p.blocked)}</div>`:"";
  const trs=(p.id==="traffic"&&p.installed&&lastStatus&&lastStatus.traffic&&lastStatus.traffic.installed)?lastStatus.traffic:null;
  const trLine=trs?`<div class="small" style="margin-top:2px">\u7d2f\u8ba1\u6536 ${fmtBytes(trs.total_rx/1024)} \u00b7 \u53d1 ${fmtBytes(trs.total_tx/1024)}${trs.updated?" \u00b7 \u66f4\u65b0\u4e8e "+new Date(trs.updated*1000).toLocaleTimeString():""}</div>`:"";
  return `<div class="card">
    <h3>${esc(p.name)}</h3>
    <div class="big"><span class="dot ${dot}"></span>${state}</div>
    <div class="small">${esc(p.summary||"")}</div>
    <div class="small muted" style="margin-top:2px">${esc(p.description||"")}</div>
    <div class="small muted" style="margin-top:2px">${esc(meta)}</div>
    ${trLine}
    ${(p.installed&&p.has_stats)?`<div class="small" style="margin-top:2px;white-space:pre-line" id="pstat-${p.id}">\u72b6\u6001\u8bfb\u53d6\u4e2d\u2026</div>`:""}
    ${caps?`<div class="small" style="margin-top:6px">${caps}</div>`:""}
    ${block}
    <div class="row" style="margin-top:10px">${pluginButtons(p)}</div>
  </div>`;
}
function applyPluginTabs(){
  document.querySelectorAll("nav a[data-plugin]").forEach(a=>{
    const p=PLUGINS.find(x=>x.id===a.dataset.plugin);
    const tabs=(p&&p.panel_tabs)||[];
    const show=!!(p&&p.installed&&tabs.some(t=>t.id===a.dataset.tab));
    a.hidden=!show;
    if(!show&&a.classList.contains("on"))setTab("plugins");
  });
}
function fillPluginLogs(){
  const sel=document.getElementById("pluginLogSel");
  if(!sel)return;
  const opts=[];
  PLUGINS.filter(p=>p.installed).forEach(p=>{
    (p.logs||[]).forEach((l,i)=>opts.push(`<option value="${escAttr(p.id)}:${i}">${esc(p.name)} · ${esc(l.label)}</option>`));
  });
  sel.innerHTML=opts.join("")||`<option value="">暂无插件日志</option>`;
}
function renderPlugins(d){
  PLUGINS=d.items||[];
  const grid=document.getElementById("pluginGrid");
  const market=document.getElementById("marketGrid");
  const installed=PLUGINS.filter(p=>p.installed);
  const rest=PLUGINS.filter(p=>!p.installed);
  grid.innerHTML=installed.map(pluginCard).join("")||`<div class="card"><div class="small muted">还没有安装任何插件</div></div>`;
  market.innerHTML=rest.map(pluginCard).join("")||`<div class="card"><div class="small muted">全部已安装</div></div>`;
  document.querySelectorAll("#pluginGrid button[data-pid],#marketGrid button[data-pid]").forEach(b=>{
    b.onclick=()=>pluginClick(b.dataset.pid,b.dataset.pact,b.dataset.plabel);
  });
  applyPluginTabs();
  fillPluginLogs();
  fillPluginStats();
}
async function fillPluginStats(){
  const list=(PLUGINS||[]).filter(p=>p.installed&&p.has_stats);
  await Promise.all(list.map(async p=>{
    const el=document.getElementById("pstat-"+p.id);
    if(!el)return;
    try{
      const d=await api("/api/plugin/stats?id="+encodeURIComponent(p.id));
      el.textContent=d.text||"\u6682\u65e0\u8f93\u51fa";
    }catch(e){el.textContent="\u72b6\u6001\u8bfb\u53d6\u5931\u8d25\uff1a"+e.message;}
  }));
}
async function loadPlugins(){
  try{renderPlugins(await api("/api/plugins"));}catch(e){toast("插件列表读取失败："+e.message);}
}
async function loadPluginLog(){
  const sel=document.getElementById("pluginLogSel");
  if(!sel||!sel.value){document.getElementById("pluginLog").textContent="没有可查看的插件日志";return;}
  const [pid,idx]=sel.value.split(":");
  const lines=document.getElementById("pluginLogLines").value;
  document.getElementById("pluginLogMeta").textContent="加载中…";
  try{
    const d=await api(`/api/plugin/logs?id=${encodeURIComponent(pid)}&i=${idx}&lines=${lines}`);
    document.getElementById("pluginLog").textContent=d.text||"（空）";
    document.getElementById("pluginLogMeta").textContent=d.label+" · "+new Date().toLocaleTimeString();
  }catch(e){
    document.getElementById("pluginLog").textContent="读取失败："+e.message;
    document.getElementById("pluginLogMeta").textContent="";
  }
}
async function pluginClick(pid,action,label){
  const p=PLUGINS.find(x=>x.id===pid);
  if(!p)return;
  const out=document.getElementById("pluginOut");
  if(action==="install"){openInstall(pid);return;}
  if(action==="settings"){openPluginSettings(pid);return;}
  const verb=PLUGIN_VERBS[action]?PLUGIN_VERBS[action][1]:action;
  if(action==="uninstall"){
    const typed=prompt(`卸载「${label}」会停止服务并删除其配置与数据。\n\n请输入插件 ID ${pid} 确认：`);
    if(typed===null)return;
    if(typed.trim()!==pid){toast("确认词不匹配，已取消");return;}
    if(!confirm(`最后确认：立即卸载「${label}」？此操作不可撤销。`))return;
  }else if(!confirm(`确定${verb}「${label}」？`))return;
  out.textContent="执行中…";
  try{
    const r=await api("/api/plugin",{method:"POST",body:{name:pid,action,confirm:action==="uninstall"?pid:""}});
    out.textContent=r.output||"完成";
    if(r.items)renderPlugins({items:r.items});
    toast(r.ok?verb+"完成":verb+"失败，见输出");
    loadStatus();
  }catch(e){
    out.textContent="失败："+e.message;
    toast("失败："+e.message);
  }
}
document.getElementById("pluginLogBtn").onclick=loadPluginLog;
document.getElementById("pluginLogSel").onchange=loadPluginLog;
document.getElementById("pluginLogLines").onchange=loadPluginLog;

// ---- 插件参数（settings）：渲染/保存都走通用表单
let PSETTINGS={pid:"",ctl:null,kind:""};
async function openPluginSettings(pid){
  const out=document.getElementById("psettingsOut");
  out.textContent="-";
  try{
    const d=await api("/api/plugin/settings?id="+encodeURIComponent(pid));
    PSETTINGS.pid=pid;
    document.getElementById("psettingsTitle").textContent="参数 · "+d.name;
    document.getElementById("psettingsHint").textContent=d.hint||"参数保存到插件自己的 env 文件（600），保存后按插件声明自动重载。";
    PSETTINGS.kind=d.kind||"";
    PSETTINGS.ctl=renderForm(document.getElementById("psettingsForm"),d.form,d.values,{
      custom:(f,host,state,refresh)=>renderInstallProtos(host,state,refresh)
    });
    document.getElementById("psettingsMeta").textContent=d.file||"";
    document.getElementById("psettingsForm").dataset.pid=pid;
    setTab("psettings");
  }catch(e){toast("读取参数失败："+e.message);}
}
document.getElementById("psettingsSave").onclick=async()=>{
  if(!PSETTINGS.ctl||!PSETTINGS.pid)return;
  const out=document.getElementById("psettingsOut");
  const miss=formMissing(PSETTINGS.ctl,{skipPassword:true});
  if(miss){out.textContent="请先填写："+miss;toast("请先填写："+miss);return;}
  const vals=PSETTINGS.ctl.values();
  if(PSETTINGS.kind==="apply"){
    const protocols=[],ports={};
    document.querySelectorAll("#psettingsForm [data-key]").forEach(c=>{if(c.checked)protocols.push(c.dataset.key);});
    if(!protocols.length){out.textContent="至少选择一个节点";toast("至少选择一个节点");return;}
    protocols.forEach(k=>{const el=document.querySelector(`#psettingsForm input[data-port="${k}"]`);ports[k]=el?el.value:"";});
    vals.protocols=protocols;vals.ports=ports;
  }
  out.textContent="保存中…";
  try{
    const r=await api("/api/plugin/settings",{method:"POST",body:{name:PSETTINGS.pid,values:vals}});
    out.textContent=r.output||"已保存";
    if(r.items)renderPlugins({items:r.items});
    if(r.job_source==="apply")startInstallJobPoll("/api/job","psettingsOut");
    toast(r.ok?(r.kind==="apply"?"正在重建节点":"参数已保存"):"保存失败，见输出");
  }catch(e){out.textContent="保存失败："+e.message;toast("保存失败："+e.message);}
};
document.getElementById("psettingsBack").onclick=()=>{loadPlugins();setTab("plugins");};

// ---- 防火墙（插件 firewall，规则由插件脚本维护）
let FW={installed:false};
function fwCellRow(p){
  const acts=[];
  if(!p.allowed)acts.push(`<button class="mini" data-fwact="allow" data-spec="${escAttr(p.spec)}">放行</button>`);
  else if(!p.safety)acts.push(`<button class="mini" data-fwact="unallow" data-spec="${escAttr(p.spec)}">移除</button>`);
  if(p.denied)acts.push(`<button class="mini" data-fwact="undeny" data-spec="${escAttr(p.spec)}">解封</button>`);
  else acts.push(`<button class="mini danger" data-fwact="deny" data-spec="${escAttr(p.spec)}">封禁</button>`);
  const lis=p.listening==="public"?`<span class="dot ok"></span>对外监听`:p.listening==="local"?`<span class="dot warn"></span>仅回环`:`<span class="dot"></span>未监听`;
  const tags=[];
  if(p.safety)tags.push(`<span class="tag">基础保护</span>`);
  else if(p.allowed)tags.push(`<span class="dot ok"></span>已放行`);
  else tags.push(`<span class="dot bad"></span>未放行`);
  if(p.denied)tags.push(`<span class="tag">已封禁</span>`);
  const scope=p.scope?`<div class="small muted">@${esc(p.scope)}</div>`:"";
  return `<tr><td><code>${esc(p.port)}</code></td><td>${esc(p.proto)}${scope}</td><td class="small">${esc(p.source||"-")}</td><td class="small">${lis}</td><td class="small">${tags.join(" ")}</td><td>${acts.join(" ")}</td></tr>`;
}
function renderFirewall(d){
  FW=d||{};
  const state=document.getElementById("fwState");
  if(!state)return;
  if(!FW.installed){
    state.textContent="未安装";
    document.getElementById("fwMeta").textContent="-";
    document.getElementById("fwTune").textContent="-";
    document.getElementById("fwRows").innerHTML='<tr><td colspan="6" class="muted">防火墙插件未安装</td></tr>';
    document.getElementById("fwRules").textContent="-";
    return;
  }
  const on=!!FW.enabled, act=!!FW.active;
  state.innerHTML=(on?'<span class="dot ok"></span>':'<span class="dot bad"></span>')+(on?'已启用':'已停用')+(on&&!act?'<div class="small muted">内核规则未生效</div>':"");
  document.getElementById("fwMeta").textContent=(FW.mode_label||"")+" · 后端 "+(FW.backend||"无")+" · 规则 "+(FW.rules_count||0)+" 条 · 系统 INPUT "+(FW.policy||"-")+(FW.ipv6_active?" · IPv6 已启用":"");
  document.getElementById("fwTune").textContent="已放行 "+(FW.ports_allowed||0)+" / "+(FW.ports_total||0)+" 个端口 · 对外监听 "+(FW.listening_public||0)+" 个"+(FW.stale_count?" · 残留放行 "+FW.stale_count+" 项（点「清理残留」）":"")+(FW.available?"":" · iptables 不可用");
  document.getElementById("fwMode").value=FW.mode||"deny";
  const rows=FW.ports||[];
  document.getElementById("fwRows").innerHTML=rows.map(fwCellRow).join("")||'<tr><td colspan="6" class="muted">暂无可展示的端口</td></tr>';
  document.querySelectorAll("#fwRows button[data-fwact]").forEach(b=>{b.onclick=()=>fwAction(b.dataset.fwact,{spec:b.dataset.spec});});
  document.getElementById("fwRules").textContent=(FW.rules||[]).join("\n")||"（无规则：未启用或尚未应用）";
}
async function loadFirewall(){
  try{renderFirewall(await api("/api/firewall"));}catch(e){toast("防火墙读取失败："+e.message);}
}
async function fwAction(action,extra){
  const msg=document.getElementById("fwMsg");
  if(msg)msg.textContent="执行中…";
  try{
    const r=await api("/api/firewall",{method:"POST",body:Object.assign({action},extra||{})});
    if(r.firewall)renderFirewall(r.firewall);
    const last=String(r.output||"").trim().split("\n").filter(Boolean).pop()||"";
    toast(r.ok?"操作完成"+(last?"："+last:""):"失败："+(last||r.error||""));
    if(msg)msg.textContent=r.ok?"操作完成："+(last||""):"失败："+(last||r.error||"");
    if(!r.ok)loadFirewall();
  }catch(e){toast("失败："+e.message);if(msg)msg.textContent="失败："+e.message;loadFirewall();}
}
document.getElementById("fwAuto").onclick=()=>fwAction("auto");
document.getElementById("fwPrune").onclick=()=>fwAction("prune");
document.getElementById("fwEnable").onclick=()=>fwAction("enable");
document.getElementById("fwDisable").onclick=()=>fwAction("disable");
document.getElementById("fwRefresh").onclick=loadFirewall;
document.getElementById("fwModeBtn").onclick=()=>fwAction("mode",{spec:document.getElementById("fwMode").value});
document.getElementById("fwAddAllow").onclick=()=>{const i=document.getElementById("fwAddSpec");if(!i.value.trim())return toast("请输入端口");fwAction("allow",{spec:i.value.trim()});i.value="";};
document.getElementById("fwAddDeny").onclick=()=>{const i=document.getElementById("fwAddSpec");if(!i.value.trim())return toast("请输入端口");fwAction("deny",{spec:i.value.trim()});i.value="";};

// ---- 升级（面板 + 插件；源与「设置 → 内核源」共用）
let UP={state:null,check:null,timer:null};
function upRender(){
  const st=UP.state||{},ck=UP.check||{},pl=ck.plugins||{};
  const meta=document.getElementById("upPanelMeta");
  if(meta)meta.textContent="当前 "+(st.current||"-")+(ck.panel?` · 最新 ${ck.panel.latest}${ck.panel.update?"（可升级）":"（已最新）"}`:"");
  const sel=document.getElementById("upSource");
  const src=st.sources||{};
  if(sel){
    const prev=sel.value;
    sel.innerHTML=(src.items||[]).map(s=>`<option value="${escAttr(s.id)}">${esc(s.label)}${s.ready?"":"（未配置）"}</option>`).join("");
    sel.value=prev||src.default||"upstream";
  }
  const item=((src.items||[]).find(x=>x.id===(sel&&sel.value)))||{};
  const hint=document.getElementById("upSourceHint");
  if(hint)hint.textContent=["源："+(item.label||"-"),item.detail||"",item.kind==="upstream"?"发布包：GitHub main 归档":(item.base?"位置："+item.base:"")].filter(Boolean).join(" · ");
  const rows=(st.plugins||[]).map(p=>{
    const c=pl[p.id],can=!!(c&&c.update);
    const latest=c?c.latest:'<span class="small muted">-</span>';
    const btn=`<button class="mini${can?" primary":""}" data-uppid="${escAttr(p.id)}">${can?"升级":"同步"}</button>`;
    return `<tr><td>${esc(p.name)}</td><td><code>${esc(p.version||"-")}</code></td><td>${c?"<code>"+esc(c.latest)+"</code>":latest}</td><td>${p.installed?'<span class="dot ok"></span>已安装':'<span class="dot"></span>未安装'}</td><td>${btn}</td></tr>`;
  }).join("");
  const body=document.getElementById("upRows");
  if(body){
    body.innerHTML=rows||'<tr><td colspan="5" class="muted">无插件</td></tr>';
    body.querySelectorAll("button[data-uppid]").forEach(b=>b.onclick=()=>upStart("plugin",{id:b.dataset.uppid}));
  }
}
async function upLoad(){
  try{
    UP.state=await api("/api/upgrade");
    upRender();
    const box=document.getElementById("upLog");
    if(box)box.textContent=UP.state.log||"-";
    if(UP.state.running)upPoll();
  }catch(e){toast("读取升级信息失败："+e.message);}
}
async function upCheck(){
  const src=document.getElementById("upSource").value;
  const msg=document.getElementById("upMsg");
  if(msg)msg.textContent="检查中…";
  try{
    UP.check=await api("/api/upgrade",{method:"POST",body:{action:"check",source:src}});
    upRender();
    const up=(UP.check.panel&&UP.check.panel.update)?"面板有新版本":(Object.values(UP.check.plugins||{}).filter(x=>x.update).length+" 个插件有新版本");
    if(msg)msg.textContent="检查完成："+up;
  }catch(e){if(msg)msg.textContent="";toast("检查失败："+e.message);}
}
function upPoll(){
  if(UP.timer)return;
  UP.timer=setInterval(async()=>{
    try{
      const d=await api("/api/upgrade");
      UP.state=d;upRender();
      const box=document.getElementById("upLog");
      if(box)box.textContent=d.log||"-";
      if(!d.running){clearInterval(UP.timer);UP.timer=null;upLoad();}
    }catch(e){clearInterval(UP.timer);UP.timer=null;}
  },3000);
}
async function upStart(action,extra){
  const src=document.getElementById("upSource").value;
  const body=Object.assign({action,source:src},extra||{});
  if(action==="panel"||action==="all"){
    if(!confirm("升级面板会替换程序文件并重启面板，页面会短暂中断，继续？"))return;
  }
  const msg=document.getElementById("upMsg");
  if(msg)msg.textContent="启动中…";
  try{
    const r=await api("/api/upgrade",{method:"POST",body});
    toast(r.output||"已启动");
    if(msg)msg.textContent=r.output||"已启动";
    upPoll();
    if(action==="panel"||action==="all")setTimeout(()=>location.reload(),15000);
  }catch(e){if(msg)msg.textContent="";toast("升级失败："+e.message);}
}
document.getElementById("upCheck").onclick=upCheck;
document.getElementById("upPanelBtn").onclick=()=>upStart("panel");
document.getElementById("upAllBtn").onclick=()=>upStart("plugins");
document.getElementById("upSource").onchange=()=>{UP.check=null;upRender();};

function setTab(name){
  document.querySelectorAll("nav a").forEach(a=>a.classList.toggle("on",a.dataset.tab===name));
  document.querySelectorAll("main section").forEach(s=>s.classList.toggle("on",s.id==="tab-"+name));
  if(name==="logs")loadLogs();
  if(name==="nodes")loadNodes();
  if(name==="settings")loadSettings();
  if(name==="plugins")loadPlugins();
  if(name==="relay")loadRelay();
  if(name==="firewall")loadFirewall();
  if(name==="upgrade")upLoad();
}
document.querySelectorAll("nav a").forEach(a=>a.onclick=e=>{e.preventDefault();if(a.hidden)return;setTab(a.dataset.tab);});

async function loadStatus(){
  let d;
  try{d=await api("/api/status");}catch(e){$("#statePill").className="pill bad";$("#statePill").textContent="断开";return;}
  lastStatus=d;
  $("#statePill").className="pill ok";$("#statePill").textContent="运行中";
  const m=d.memory,mb=m.total_kb/1024;
  $("#memBig").textContent=(m.used_kb/1024).toFixed(0)+" / "+mb.toFixed(0)+" MB";
  $("#memSmall").textContent=m.percent+"% 已用 · 可用 "+fmtBytes(m.available_kb);
  const bar=$("#memBar");bar.classList.toggle("warn",m.percent>85);bar.querySelector("i").style.width=Math.min(100,m.percent)+"%";
  $("#loadBig").textContent=d.load.join("  ");
  $("#loadSmall").textContent="1 / 5 / 15 分钟平均";
  $("#diskBig").textContent=fmtBytes(d.disk.used/1024)+" / "+fmtBytes(d.disk.total/1024);
  $("#diskSmall").textContent=d.disk.percent+"% 已用 · 剩余 "+fmtBytes(d.disk.free/1024);
  $("#diskBar").querySelector("i").style.width=d.disk.percent+"%";
  $("#uptimeBig").textContent=fmtDur(d.uptime);
  $("#hostSmall").textContent=d.host+" · "+d.kernel;
  $("#ipBig").textContent=d.public_ip||"检测中…";
  $("#ipSmall").textContent="内网 "+(((d.ips||[]).join(" · "))||d.ip||"-");
  const tr=d.traffic||{};
  const trCard=document.getElementById("trCard");
  if(trCard){
    if(tr.installed){
      trCard.style.display="";
      $("#trBig").textContent="\u2193 "+fmtBytes(tr.total_rx/1024)+"\u3000\u2191 "+fmtBytes(tr.total_tx/1024);
      const up=tr.updated?new Date(tr.updated*1000).toLocaleTimeString():"\u5c1a\u672a\u91c7\u6837";
      $("#trSmall").textContent="\u7d2f\u8ba1\u6536\u53d1 \u00b7 \u6bcf "+(tr.every||"-")+" \u5206\u949f\u91c7\u6837 \u00b7 "+up;
    }else{
      trCard.style.display="none";
    }
  }
  $("#svcMini").innerHTML=d.services.map(s=>svcRow(s,false)).join("")||`<tr><td colspan="4" class="muted">暂无服务</td></tr>`;
  $("#svcRows").innerHTML=d.services.map(s=>svcRow(s,true)).join("")||`<tr><td colspan="6" class="muted">暂无服务</td></tr>`;
  $("#nodeMini").innerHTML=d.protocols.filter(p=>p.enabled).map(p=>`<tr><td>${esc(p.label)}</td><td><code>${esc(p.port)}</code></td><td><span class="dot ok"></span>已启用</td></tr>`).join("")||`<tr><td colspan="3" class="muted">尚未部署</td></tr>`;
  $("#svcRows").querySelectorAll("button[data-svc]").forEach(b=>b.onclick=()=>svcAction(b.dataset.svc,b.dataset.act));
  fillLogOptions(d.services);
  if(d.job&&d.job.running)startJobPoll();
}
function svcRow(s,withActions){
  const owner=esc(s.plugin_name||(s.plugin==="core"?"面板":"插件"));
  const cells=[`<td>${esc(s.label)}</td>`];
  if(withActions)cells.push(`<td class="small muted">${owner}</td>`);
  cells.push(`<td>${stateDot(s.state)}</td>`,`<td>${s.pid||"-"}</td>`,`<td>${s.rss_kb?fmtBytes(s.rss_kb):"-"}</td>`);
  if(withActions){
    cells.push(`<td>${s.name==="panel"?'<span class="small muted">-</span>':
      `<button class="mini" data-svc="${esc(s.name)}" data-act="restart">重启</button> <button class="mini" data-svc="${esc(s.name)}" data-act="stop">停止</button> <button class="mini" data-svc="${esc(s.name)}" data-act="start">启动</button>`}</td>`);
  }
  return "<tr>"+cells.join("")+"</tr>";
}
function fillLogOptions(services){
  const sel=document.getElementById("logName");
  if(!sel||!services)return;
  const cur=sel.value;
  sel.innerHTML=services.map(s=>`<option value="${esc(s.name)}">${esc(s.label)}</option>`).join("");
  if(cur&&services.some(s=>s.name===cur))sel.value=cur;
}
async function svcAction(name,action){
  if(!confirm(`确定 ${action} ${name}？`))return;
  try{const r=await api("/api/service",{method:"POST",body:{name,action}});toast(r.ok?"操作完成":("失败："+(r.output||r.error)));}catch(e){toast("失败："+e.message);}
  loadStatus();
}
async function loadNodes(){
  try{
    const d=await api("/api/nodes");
    const stamp=d.updated?new Date(d.updated*1000).toLocaleString():"未知";
    $("#nodeMeta").textContent=(d.uuid?("UUID "+d.uuid+(d.name?" · 前缀 "+d.name:"")):"尚未部署")
      +(d.updated?" · 订阅生成于 "+stamp+"（客户端显示旧节点请强制更新订阅）":"");
    const subs=[
      ["Clash / mihomo",d.subs.clash,d.files.clash],
      ["Sing-box",d.subs.singbox,d.files.singbox],
      ["分享链接",d.subs.links,true],
      ["Base64 订阅",d.subs.base64,true],
    ];
    $("#subBox").innerHTML=subs.map(([n,u,ok])=>`<div class="linkbox"><span class="small" style="width:110px">${esc(n)}</span><input readonly value="${esc(u)}" ${ok?"":"disabled"}><button class="mini" data-copy="${esc(u)}">复制</button></div>`).join("");
    $("#subBox").querySelectorAll("button[data-copy]").forEach(b=>b.onclick=()=>copy(b.dataset.copy,b));
  $("#subBox").querySelectorAll("input").forEach(i=>i.onclick=()=>i.select());
    $("#linksBox").textContent=d.links.length?d.links.join("\n"):"尚未生成节点链接";
  }catch(e){toast("节点读取失败："+e.message);}
}
async function copy(text,btn){
  // 面板常跑在 http://host:port（非安全上下文），navigator.clipboard 不可用，必须有回退
  if(window.isSecureContext&&navigator.clipboard&&navigator.clipboard.writeText){
    try{await navigator.clipboard.writeText(text);toast("已复制");return;}catch(e){}
  }
  const ta=document.createElement("textarea");
  ta.value=text;ta.setAttribute("readonly","");
  ta.style.cssText="position:fixed;top:-1000px;left:-1000px;opacity:0";
  document.body.appendChild(ta);
  ta.focus();ta.select();
  if(ta.setSelectionRange)ta.setSelectionRange(0,text.length);
  let ok=false;
  try{ok=document.execCommand("copy");}catch(e){ok=false;}
  document.body.removeChild(ta);
  if(ok){toast("已复制");return;}
  // 兜底：选中同一行的输入框，让用户自己按 Ctrl+C
  const row=btn&&btn.closest(".linkbox");
  const inp=row&&row.querySelector("input");
  if(inp){inp.focus();inp.select();toast("请按 Ctrl+C 复制（已为你选中）");}
  else toast("复制失败，请手动选择文本");
}
async function loadLogs(){
  const name=$("#logName").value,lines=$("#logLines").value;
  if(!name){$("#logBox").textContent="请选择服务";return;}
  $("#logMeta").textContent="加载中…";
  try{const d=await api(`/api/logs?name=${encodeURIComponent(name)}&lines=${lines}`);$("#logBox").textContent=d.text;$("#logMeta").textContent=new Date().toLocaleTimeString();}
  catch(e){$("#logBox").textContent="读取失败："+e.message;$("#logMeta").textContent="";}
}
$("#loadLogs").onclick=loadLogs;$("#logName").onchange=loadLogs;$("#logLines").onchange=loadLogs;
$("#refreshNodes").onclick=loadNodes;

// ---------------- 通用安装向导（插件 form schema 驱动）
let INSTALL={pid:null, man:null, timer:null};
function renderInstallProtos(host, state, refresh){
  if(!host)return;
  if(!lastStatus){setTimeout(()=>{if(document.body.contains(host))renderInstallProtos(host,state,refresh);},300);return;}
  const want=(state&&state.protocols)||[];
  host.className="protos";
  host.innerHTML=lastStatus.protocols.map(p=>{
    const on=(want.length?want.indexOf(p.key)>=0:p.default)?"checked":"";
    return `<label class="proto"><input type="checkbox" data-key="${esc(p.key)}" ${on}><span class="name">${esc(p.label)}<br><span class="muted small">${esc(p.key)} · ${esc(p.engine)}</span></span><input type="number" min="1" max="65535" data-port="${esc(p.key)}" value="${esc(p.port||p.default_port)}"></label>`;
  }).join("");
}
function openInstall(pid){
  const p=PLUGINS.find(x=>x.id===pid);
  if(!p||!p.install)return;
  INSTALL.pid=pid;INSTALL.man=p;
  const form=p.install.form||[];
  const preset=Object.assign({},p.install.preset||{});
  document.getElementById("installTitle").textContent="安装 · "+p.name;
  document.getElementById("installHint").textContent=p.install.hint||"表单由插件清单声明，面板统一渲染与校验。";
  const caps=p.capabilities||[];
  const reqs=p.requires||[];
  document.getElementById("installCaps").innerHTML=[
    caps.length?"将获得："+caps.map(c=>`<span class="tag">${esc(c)}</span>`).join(""):"",
    reqs.length?`依赖：<code>${esc(reqs.join("、"))}</code>`:"",
    p.blocked?`<span style="color:#b45309">${esc(p.blocked)}</span>`:""
  ].filter(Boolean).join("　");
  document.getElementById("installLog").textContent="-";
  INSTALL.ctl=renderForm(document.getElementById("installForm"), form, preset, {
    custom:(f,host,state,refresh)=>renderInstallProtos(host,state,refresh)
  });
  setTab("install");
  document.querySelectorAll("nav a").forEach(a=>a.classList.remove("on"));
}
function startInstallJobPoll(path,targetId){
  if(INSTALL.timer)clearInterval(INSTALL.timer);
  const box=()=>document.getElementById(targetId||"installLog");
  const tick=async()=>{
    let j;try{j=await api(path);}catch(e){return;}
    if(box())box().textContent=j.log||"等待输出…";
    if(!j.running){
      clearInterval(INSTALL.timer);INSTALL.timer=null;
      toast(j.exit===0?"完成":"失败，退出码 "+j.exit);
      await loadPlugins();loadStatus();
      if(j.exit===0&&!targetId)setTab("plugins");
    }
  };
  INSTALL.timer=setInterval(tick,1200);
  tick();
}
async function submitInstall(){
  const p=INSTALL.man;if(!p)return;
  const form=p.install.form||[];
  const values=INSTALL.ctl?INSTALL.ctl.values():{};
  const protoField=form.some(f=>f.type==="protocols");
  if(protoField){
    const protocols=[],ports={};
    document.querySelectorAll("#installForm [data-key]").forEach(c=>{if(c.checked)protocols.push(c.dataset.key);});
    if(!protocols.length){toast("至少选择一个协议");return;}
    protocols.forEach(k=>{const el=document.querySelector(`#installForm input[data-port="${k}"]`);ports[k]=el?el.value:"";});
    values.protocols=protocols;values.ports=ports;
  }
  if(p.blocked){toast(p.blocked);return;}
  const miss=formMissing(INSTALL.ctl,{});
  if(miss){document.getElementById("installLog").textContent="请先填写："+miss;toast("请先填写："+miss);return;}
  const capText=(p.capabilities||[]).length?"\n\n将获得：\n- "+(p.capabilities||[]).join("\n- "):"";
  if(!confirm(`开始安装「${p.name}」？现有服务可能短暂中断。${capText}`))return;
  const btn=document.getElementById("installBtn");
  btn.disabled=true;
  document.getElementById("installLog").textContent="提交中…";
  try{
    const r=await api("/api/plugin/install",{method:"POST",body:{name:p.id,values}});
    document.getElementById("installLog").textContent=r.output||r.message||"已提交";
    toast(r.message||"已提交");
    if(r.job_source==="apply")startInstallJobPoll("/api/job");
    else if(r.job_source==="relay")startInstallJobPoll("/api/relay/job");
    else{await loadPlugins();setTab("plugins");}
  }catch(e){
    const msg=String(e&&e.message||e);
    // 网络层失败（TypeError: Failed to fetch）不代表任务没开始：去查 job 真实状态
    if(!/未登录|^HTTP \d+/.test(msg)){
      document.getElementById("installLog").textContent="网络中断（"+msg+"），正在确认后台任务…";
      toast("网络中断，正在确认后台任务状态");
      startInstallJobPoll("/api/job");
    }else{
      document.getElementById("installLog").textContent="失败："+msg;
      toast("失败："+msg);
    }
  }finally{btn.disabled=false;}
}
document.getElementById("installBtn").onclick=submitInstall;
document.getElementById("installCancel").onclick=()=>setTab("plugins");
async function loadSettings(){
  try{
    const d=await api("/api/settings");
    $("#settingsBox").textContent=JSON.stringify(d,null,2);
    fillSources(d.sources||{});
    const sb=$("#subBase");
    if(sb){
      sb.value=d.sub_base||"";
      $("#subBaseHint").textContent="当前生效："+(d.sub_effective||"-");
    }
  }catch(e){$("#settingsBox").textContent="读取失败："+e.message;}
}
async function saveSubBase(){
  const v=($("#subBase").value||"").trim();
  try{
    const r=await api("/api/settings",{method:"POST",body:{sub_base:v}});
    toast(r.message||"已保存");
    $("#subBase").value=r.sub_base||"";
    $("#subBaseHint").textContent="当前生效："+(r.sub_effective||"-");
    loadNodes().catch(()=>{});
  }catch(e){toast("保存失败："+e.message);}
}
$("#saveSubBase").onclick=saveSubBase;
let SRC_CTL=null;
function fillSources(st){
  const items=st.items||[];
  const pick=id=>items.find(x=>x.id===id)||{};
  const vals={default:st.default||"upstream",custom:pick("custom").base||"",offline:pick("offline").base||""};
  SRC_CTL=renderForm($("#srcForm"), st.form||[], vals, {onChange:v=>{
    const it=items.find(x=>x.id===v.default)||{};
    $("#srcHint").textContent = it.ready ? "" : "未配置，安装前请先填写。";
  }});
}
$("#saveSources").onclick=async()=>{
  const body=SRC_CTL?SRC_CTL.values():{};
  try{
    const r=await api("/api/sources",{method:"POST",body});
    toast(r.message||"已保存");
    fillSources(r.sources||{});
  }catch(e){toast("保存失败："+e.message);}
};
// ---------------- EasyTier 中继 ----------------
let relayTimer=null, relayCfgLoaded=false, relayJobTimer=null;
async function loadRelay(){
  let d;
  try{d=await api("/api/relay");}catch(e){toast("EasyTier 状态读取失败："+e.message);return;}
  const gate=$("#relayGate"), main=$("#relayMain");
  if(!d.component||!d.installed){
    gate.style.display="block";main.style.display="none";
    $("#relayGateMsg").textContent=d.error||(d.component?"未检测到 easytier-core 二进制":"缺少 etmgr 组件，请先重新运行 install.sh");
    return;
  }
  gate.style.display="none";main.style.display="block";
  const ov=d.overview||{};
  $("#etState").innerHTML=d.core_up?'<span class="dot ok"></span>运行中':'<span class="dot bad"></span>已停止';
  $("#etPid").textContent=d.core_up?("PID "+(ov.core_pid||"-")+" · "+(ov.rss||"-")+" · 线程 "+(ov.threads||"-")+" · 已运行 "+fmtDur(ov.uptime||0)):"核心未运行";
  $("#etIp").textContent=ov.public_ipv4||ov.hostname||"-";
  const nat=(ov.stun_type&&ov.stun_type!=="None")?ov.stun_type:"-";
  $("#etNat").textContent=(ov.hostname||"-")+" · NAT "+nat+" · 版本 "+(ov.version||"-");
  $("#etPeers").textContent=(ov.peer_count==null?"-":ov.peer_count);
  $("#etConns").textContent=(ov.conn_count==null?"-":ov.conn_count)+" 条已建立连接";
  const tr=ov.traffic||{};
  $("#etRx").textContent=tr.rx||"0 B";$("#etTx").textContent="发送 "+(tr.tx||"0 B")+(tr.forwarded?" · 转发 "+tr.forwarded:"");
  $("#etMeta").textContent="中继端口 "+d.et_port+" · 管理页已内置于面板 · 更新于 "+new Date().toLocaleTimeString();
  $("#etPortTags").innerHTML=(ov.ports||[]).map(p=>`<span class="pill ${p.up?"ok":"bad"}">${esc(p.port)} ${p.up?"LISTEN":"DOWN"}</span>`).join("")||`<span class="small muted">-</span>`;
  if(!relayCfgLoaded){relayCfgLoaded=true;loadRelayConfig();}
  loadRelayDetail();
  clearTimeout(relayTimer);
  relayTimer=setTimeout(()=>{if(document.visibilityState==="visible"&&$("#tab-relay").classList.contains("on"))loadRelay();},5000);
}
async function loadRelayDetail(){
  let d;try{d=await api("/api/relay/detail");}catch(e){return;}
  const peerCols=[r=>r.hostname||r.ipv4,r=>r.ipv4,r=>r.lat_ms==null?"-":r.lat_ms+" ms",r=>r.loss_rate==null?"-":r.loss_rate,r=>r.rx_bytes,r=>r.tx_bytes,r=>r.nat_type,r=>r.version];
  $("#etPeerRows").innerHTML=(d.peers||[]).map(r=>"<tr>"+peerCols.map(f=>`<td>${esc(f(r)??"-")}</td>`).join("")+"</tr>").join("")||`<tr><td colspan="8" class="muted">当前没有对端</td></tr>`;
  const routeCols=[r=>r.ipv4,r=>r.hostname,r=>r.proxy_cidrs,r=>r.next_hop_hostname,r=>r.path_len,r=>r.path_latency];
  $("#etRouteRows").innerHTML=(d.routes||[]).map(r=>"<tr>"+routeCols.map(f=>`<td>${esc(f(r)??"-")}</td>`).join("")+"</tr>").join("")||`<tr><td colspan="6" class="muted">没有路由</td></tr>`;
  const nets=(d.stats&&d.stats.networks)||[];
  $("#etNetRows").innerHTML=nets.map(r=>`<tr><td>${esc(r.network)}</td><td>${esc(r.rx)}</td><td>${esc(r.tx)}</td><td>${esc(r.forwarded)}</td><td>${esc(r.self_rx)}</td><td>${esc(r.self_tx)}</td></tr>`).join("")||`<tr><td colspan="6" class="muted">暂无统计</td></tr>`;
  $("#etConnRows").innerHTML=(d.conns||[]).map(r=>`<tr><td>${esc(r.remote)}</td><td>${esc(r.state)}</td><td>${esc(r.local)}</td></tr>`).join("")||`<tr><td colspan="3" class="muted">此刻没有连到中继端口的 TCP 连接</td></tr>`;
  $("#etProcRows").innerHTML=(d.processes||[]).map(r=>`<tr><td>${esc(r.name)}</td><td><span class="dot ${r.up?"ok":"bad"}"></span>${r.up?"运行中":"未运行"}</td><td>${esc(r.pid||"-")}</td><td>${esc(r.rss||"-")}</td><td>${esc(r.uptime?fmtDur(r.uptime):"-")}</td></tr>`).join("")||`<tr><td colspan="5" class="muted">-</td></tr>`;
}
const ET_ADV=[
 ["虚拟 IP 与网段",[
  ["ipv4","虚拟 IPv4","text","10.144.144.1 或 10.144.144.1/24"],
  ["ipv6","虚拟 IPv6","text","fd00::1/64"],
  ["dhcp","自动分配 IP（DHCP）","check"],
  ["dev_name","TUN 网卡名","text","easytier0"],
  ["mtu","MTU","number","1360"],
  ["proxy_networks","子网代理网段","list","10.168.1.0/24,10.168.99.0/24"],
  ["proxy_forward_by_system","代理网段由系统内核转发","check"],
  ["manual_routes","手动路由网段","list","192.168.0.0/16"],
  ["exit_nodes","出口节点虚拟 IP","list","10.144.144.1"],
  ["enable_exit_node","允许本机作为出口节点","check"],
  ["latency_first","延迟优先选路","check"],
  ["use_smoltcp","使用 smoltcp 栈","check"]
 ]],
 ["对端与发现",[
  ["peers","初始对端","list","tcp://1.2.3.4:11010 udp://5.6.7.8:11010"],
  ["external_node","公共共享节点","text","tcp://public.easytier.top:11010"],
  ["no_listener","不监听任何端口","check"],
  ["listeners","自定义监听地址","list","tcp://0.0.0.0:11010 ws://0.0.0.0:11011"],
  ["mapped_listeners","公网映射地址","list","tcp://1.2.3.4:11223"],
  ["default_protocol","默认连接协议","select",["tcp","udp","ws","wss","quic","wg"]],
  ["instance_name","实例名","text","default"]
 ]],
 ["穿透与中继",[
  ["relay_all_peer_rpc","转发所有对端 RPC","check"],
  ["p2p_only","仅 P2P 直连","check"],
  ["lazy_p2p","按需建立 P2P","check"],
  ["disable_p2p","禁用自动 P2P","check"],
  ["need_p2p","主动要求对端建 P2P","check"],
  ["disable_udp_hole_punching","禁用 UDP 打洞","check"],
  ["disable_tcp_hole_punching","禁用 TCP 打洞","check"],
  ["disable_sym_hole_punching","禁用对称 NAT 打洞","check"],
  ["disable_upnp","禁用 UPnP 端口映射","check"],
  ["disable_relay_kcp","禁止转发 KCP","check"],
  ["disable_relay_quic","禁止转发 QUIC","check"],
  ["enable_relay_foreign_network_kcp","允许转发外网 KCP","check"],
  ["enable_relay_foreign_network_quic","允许转发外网 QUIC","check"],
  ["foreign_relay_bps_limit","外网转发限速（B/s）","number","0 = 不限"],
  ["instance_recv_bps_limit","实例总收速限（B/s）","number","0 = 不限"]
 ]],
 ["协议与性能",[
  ["compression","压缩算法","select",["none","zstd"]],
  ["multi_thread","多线程运行时","check"],
  ["multi_thread_count","线程数","number","> 2 生效"],
  ["disable_ipv6","禁用 IPv6","check"],
  ["enable_kcp_proxy","KCP 代理 TCP","check"],
  ["disable_kcp_input","禁止他人用 KCP 连本机","check"],
  ["enable_quic_proxy","QUIC 代理 TCP","check"],
  ["disable_quic_input","禁止他人用 QUIC 连本机","check"],
  ["tcp_whitelist","TCP 端口白名单","list","80,8000-9000"],
  ["udp_whitelist","UDP 端口白名单","list","53,5000-6000"],
  ["stun_servers","STUN 服务器","list","stun.miwifi.com"],
  ["stun_servers_v6","IPv6 STUN 服务器","list",""],
  ["ipv6_public_addr_provider","共享本机公网 IPv6","check"],
  ["ipv6_public_addr_auto","自动获取公网 IPv6","check"],
  ["ipv6_public_addr_prefix","公网 IPv6 前缀","text","2001:db8::/64"]
 ]],
 ["安全与凭据",[
  ["private_mode","私有模式（校验网络密钥）","check"],
  ["secure_mode","安全模式","check"],
  ["disable_encryption","关闭加密","check"],
  ["encryption_algorithm","加密算法","select",["xor","aes-gcm","aes-256-gcm","chacha20"]],
  ["local_private_key","本机私钥","text","留空自动生成"],
  ["local_public_key","本机公钥","text",""],
  ["credential","入网凭据","text","base64 私钥，可替代网络密钥"],
  ["credential_file","凭据存储文件","text","/opt/ams/easytier/data/credential"],
  ["rpc_portal_whitelist","RPC 访问白名单","text","127.0.0.1,::1"]
 ]],
 ["对外入口与 DNS",[
  ["vpn_portal","VPN Portal","text","wg://0.0.0.0:11010/10.14.14.0/24"],
  ["socks5","Socks5 端口","number","1080"],
  ["port_forward","端口转发","list","udp://0.0.0.0:12345/10.126.126.1:23456"],
  ["accept_dns","启用 Magic DNS","check"],
  ["tld_dns_zone","Magic DNS 顶级域","text","et.net."]
 ]]
];
const ET_LIST_KEYS=/^(peers|listeners|mapped_listeners|proxy_networks|manual_routes|exit_nodes|port_forward|tcp_whitelist|udp_whitelist|stun_servers|stun_servers_v6)$/;
const ET_SECRET_KEYS=/^(local_private_key|local_public_key|credential)$/;
function etAdvRender(){
  const box=$("#etAdv");
  if(!box||box.dataset.done)return;
  box.dataset.done="1";
  box.innerHTML=ET_ADV.map(([sec,fields])=>
    `<details class="card" style="margin-top:8px"><summary style="cursor:pointer"><b>${esc(sec)}</b></summary><div class="grid" style="margin-top:8px">`+
    fields.map(([k,label,type,ph])=>{
      const id="eta_"+k;
      if(type==="check")return `<label class="small muted" style="display:flex;align-items:center;gap:6px;padding-top:18px"><input type="checkbox" id="${id}" style="width:14px;height:14px">${esc(label)}</label>`;
      if(type==="select"){
        const opts=(Array.isArray(ph)?ph:[]).map(v=>`<option value="${esc(v)}">${esc(v)}</option>`).join("");
        return `<div class="field"><label>${esc(label)}</label><select id="${id}"><option value="">默认</option>${opts}</select></div>`;
      }
      const t=type==="number"?"number":"text";
      return `<div class="field"><label>${esc(label)}</label><input id="${id}" type="${t}" placeholder="${esc(ph||"")}"></div>`;
    }).join("")+`</div></details>`).join("");
}
function etAdvFill(n){
  etAdvRender();
  ET_ADV.forEach(([sec,fields])=>fields.forEach(([k,label,type])=>{
    const el=$("#eta_"+k); if(!el)return;
    const v=n[k];
    if(type==="check")el.checked=!!v;
    else if(type==="select")el.value=v||"";
    else if(Array.isArray(v))el.value=v.join(" ");
    else el.value=(v===undefined||v===null)?"":v;
  }));
}
// 插件自带 API：面板只做通用转发，业务逻辑在插件内（plugin.json 的 api 声明）
async function etApi(ep,payload){
  return api("/api/plugin/api",{method:"POST",body:{id:"easytier",ep,payload:payload||{}}});
}
function etAdvCollect(){
  const o={};
  ET_ADV.forEach(([sec,fields])=>fields.forEach(([k,label,type])=>{
    const el=$("#eta_"+k); if(!el)return;
    const v=(el.value||"").trim();
    if(type==="check"){o[k]=el.checked;return;}
    if(type==="number"){o[k]=v?parseInt(v,10)||0:0;return;}
    if(type==="select"){o[k]=v;return;}
    if(ET_LIST_KEYS.test(k)){o[k]=v?v.split(/[\s,]+/).filter(Boolean):[];return;}
    if(ET_SECRET_KEYS.test(k)&&!v)return;
    o[k]=v;
  }));
  return o;
}
async function loadRelayConfig(){
  let d;try{d=await api("/api/relay/config");}catch(e){return;}
  const c=d.config||{},n=c.node||{};
  etFormFill(n);
  $("#etNetSecret").value="";
  $("#etPublicDomain").value=c.public_domain||"";$("#etPublicIp").value=c.public_ip||"";
  $("#etMode").value=n.mode==="custom"?"custom":"relay";
  $("#etToml").value=n.config_toml||"";
  $("#etArgs").textContent=(d.args||[]).join(" ");
  const tpl=d.templates||[];
  $("#etTemplates").innerHTML=tpl.length?tpl.map(t=>`<div class="linkbox"><span class="small" style="width:190px">${esc(t.label)}</span><input readonly value="${esc(t.cmd)}"><button class="mini" data-tpl="${esc(t.cmd)}">复制</button></div>`).join(""):
    `<span class="small muted">先填写「对外域名」或「对外 IP」并保存，才能生成接入模板。</span>`;
  $("#etTemplates").querySelectorAll("button[data-tpl]").forEach(b=>b.onclick=()=>copy(b.dataset.tpl,b));
  $("#etTemplates").querySelectorAll("input").forEach(i=>i.onclick=()=>i.select());
}
function etFormFill(n){
  $("#etHost").value=n.hostname||"";$("#etNetName").value=n.network_name||"";
  $("#etNetSecret").value=n.network_secret||"";
  $("#etWhitelist").value=n.relay_network_whitelist||"";
  $("#etPort").value=n.port||"";$("#etRpc").value=n.rpc_portal||"";
  $("#etExtra").value=(n.extra_args||[]).join(" ");
  $("#etTcp").checked=n.listen_tcp!==false;$("#etUdp").checked=n.listen_udp!==false;
  $("#etNoTun").checked=!!n.no_tun;
  etAdvFill(n);
}
$("#etTomlParse").onclick=async()=>{
  const text=($("#etToml").value||"").trim();
  if(!text){toast("先粘贴官方 TOML");return;}
  $("#etTomlMeta").textContent="解析中…";
  try{
    const d=await etApi("toml_parse",{toml:text});
    etFormFill(d.node||{});
    const un=d.unmapped||[],warn=d.warnings||[];
    if(un.length){
      $("#etTomlMeta").textContent=`已填 ${d.fields} 项；${un.length} 个键无法映射，TOML 原文保留以不丢配置：${un.join(", ")}`;
    }else{
      $("#etToml").value="";
      $("#etTomlMeta").textContent=`已把 ${d.fields} 项填进表单，TOML 已清空；保存后按表单参数运行`;
    }
    if(warn.length)toast(warn.join("；"));
  }catch(e){$("#etTomlMeta").textContent="";toast("解析失败："+e.message);}
};
async function relayAction(doit){
  if(doit!=="start"&&!confirm(`确定 ${doit} EasyTier 中继？组网会短暂中断。`))return;
  try{const r=await api("/api/relay/action",{method:"POST",body:{do:doit}});toast(r.msg||"已执行");}
  catch(e){toast("失败："+e.message);}
  setTimeout(loadRelay,1500);
}
$("#etStart").onclick=()=>relayAction("start");
$("#etRestart").onclick=()=>relayAction("restart");
$("#etStop").onclick=()=>relayAction("stop");
$("#etRefresh").onclick=loadRelay;
async function etSave(apply){
  const node=Object.assign({}, etAdvCollect(), {
    mode:$("#etMode").value, hostname:$("#etHost").value.trim(), network_name:$("#etNetName").value.trim(),
    relay_network_whitelist:$("#etWhitelist").value.trim(), port:$("#etPort").value,
    rpc_portal:$("#etRpc").value.trim(), listen_tcp:$("#etTcp").checked, listen_udp:$("#etUdp").checked,
    no_tun:$("#etNoTun").checked, config_toml:$("#etToml").value,
    extra_args:$("#etExtra").value.trim()?$("#etExtra").value.trim().split(/\s+/):[]});
  if($("#etNetSecret").value)node.network_secret=$("#etNetSecret").value;
  const body={node,public_domain:$("#etPublicDomain").value.trim(),public_ip:$("#etPublicIp").value.trim()};
  if(apply)body.apply=true;
  try{
    const r=await api("/api/relay/config",{method:"POST",body});
    toast(r.note||"已保存");$("#etArgs").textContent=(r.args||[]).join(" ");$("#etNetSecret").value="";
    loadRelayConfig();
    if(apply)setTimeout(loadRelay,1500);
  }catch(e){toast("保存失败："+e.message);}
}
$("#etSave").onclick=()=>etSave(false);
$("#etApply").onclick=()=>etSave(true);
$("#etHealthBtn").onclick=async()=>{
  $("#etHealthMeta").textContent="检查中…";
  try{
    const d=await api("/api/relay/health");
    $("#etHealthRows").innerHTML=(d.checks||[]).map(c=>`<tr><td>${esc(c.name)}</td><td><span class="dot ${c.ok?"ok":"bad"}"></span>${c.ok?"通过":"失败"}</td><td class="small muted">${esc(c.detail||"")}</td></tr>`).join("")||`<tr><td colspan="3" class="muted">-</td></tr>`;
    $("#etHealthMeta").textContent=`通过 ${d.pass} / 总计 ${d.total}`;
  }catch(e){$("#etHealthMeta").textContent="失败："+e.message;}
};
$("#etInstallBtn").onclick=async()=>{
  $("#etInstallLog").style.display="block";
  try{
    await api("/api/relay/action",{method:"POST",body:{do:"install",et_port:$("#etInstallPort").value}});
    relayJobPoll();
  }catch(e){$("#etInstallLog").textContent="提交失败："+e.message;}
};
async function relayJobPoll(){
  if(relayJobTimer)return;
  const tick=async()=>{
    let j;try{j=await api("/api/relay/job");}catch(e){return;}
    $("#etInstallLog").textContent=j.log||"等待输出…";
    if(!j.running){
      clearInterval(relayJobTimer);relayJobTimer=null;
      $("#etInstallBtn").disabled=false;
      toast(j.exit===0?"EasyTier 安装完成":"安装结束，退出码 "+j.exit);
      relayCfgLoaded=false;loadRelay();
    }
  };
  $("#etInstallBtn").disabled=true;
  relayJobTimer=setInterval(tick,1500);
  await tick();
}
async function loadRelayLogs(){
  const src=$("#etLogSrc").value,lines=$("#etLogLines").value;
  $("#etLogMeta").textContent="加载中…";
  try{const d=await api(`/api/relay/logs?src=${encodeURIComponent(src)}&lines=${lines}`);$("#etLog").textContent=d.text||"（空）";$("#etLogMeta").textContent=new Date().toLocaleTimeString();}
  catch(e){$("#etLog").textContent="读取失败："+e.message;$("#etLogMeta").textContent="";}
}
$("#etLoadLog").onclick=loadRelayLogs;
$("#etLogSrc").onchange=loadRelayLogs;
$("#etLogLines").onchange=loadRelayLogs;

$("#savePass").onclick=async()=>{
  const old=$("#oldPass").value,neo=$("#newPass").value;
  if(neo.length<8){toast("新密码至少 8 位");return;}
  try{const r=await api("/api/password",{method:"POST",body:{old,new:neo}});toast(r.message||"已保存");$("#oldPass").value="";$("#newPass").value="";}
  catch(e){toast("失败："+e.message);}
};
$("#logout").onclick=async()=>{await fetch("/logout",{method:"POST"});location="/login";};

loadStatus();
loadPlugins();
setInterval(()=>{if(document.visibilityState==="visible")loadStatus();},5000);
setInterval(()=>{if(document.visibilityState==="visible"&&$("#tab-logs").classList.contains("on"))loadLogs();},10000);
</script>
</body></html>
"""


def main():
    if not SESSION_SECRET or not PASS_HASH:
        sys.stderr.write("缺少 SESSION_SECRET / PANEL_PASS_HASH，请先运行 install.sh\n")
        sys.exit(2)
    httpd = ThreadingHTTPServer((BIND, PORT), Handler)
    httpd.daemon_threads = True
    sys.stdout.write(f"AMS panel listening on {BIND}:{PORT}\n")
    sys.stdout.flush()
    # 面板端口可能被重装改过：启动后异步重应用一次防火墙，确保新面板端口进基础保护，避免锁死
    if not DRY_RUN and os.path.exists(FW_ENV):
        def _fw_sync():
            try:
                _fw_run(["apply"], timeout=20)
            except Exception:  # noqa: BLE001
                pass
        threading.Thread(target=_fw_sync, daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

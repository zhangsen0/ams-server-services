#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""EasyTier 中继的宿主侧逻辑：配置读写、节点校验、健康检查、安装任务。

真正干活的部分在 relay.py（920+ 行），这里只做面板需要的组装与校验。"""

import os
import re
import subprocess
import time

from core import *  # noqa: F401,F403

# ---- EasyTier 中继（逻辑在同目录 relay.py）
ET_ENV_FILE = cfg("ET_ENV", "/etc/ams/easytier.env")
ET_INSTALL_LIB = os.path.join(PREFIX, "lib", "easytier-install.sh")
RELAY_JOB = {"proc": None, "started": 0, "log": "/var/log/ams/easytier-install.log", "code": None}
RELAY_ERR = "EasyTier 中继未安装（面板「组件」页可一键安装）"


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
    """EasyTier 逻辑模块（panel/relay.py）；未安装中继时返回 None。"""
    if not relay_installed():
        return None
    import relay
    return relay


def relay_status():
    mod = relay_module()
    data = {
        "installed": relay_installed(),
        "component": mod is not None,
        "et_home": ET_HOME,
        "et_port": int(et_cfg("ET_PORT", "30168") or 30168),
    }
    if mod is None:
        data.update({"core_up": False, "error": RELAY_ERR})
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
    """面板自检：中继 core、RPC、端口、日志 panic。"""
    mod = relay_module()
    checks = []

    def add(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": str(detail)})

    if mod is None:
        add("EasyTier 组件", False, RELAY_ERR)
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
        return {"error": RELAY_ERR, "config": {}, "args": [], "templates": {}}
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
        raise ValueError(RELAY_ERR)
    if not isinstance(body, dict):
        raise ValueError("请求格式错误")
    conf = mod.load_conf()
    node = body.get("node") or {}
    if not isinstance(node, dict):
        raise ValueError("node 必须是对象")
    conf["node"].update(node_validate(node))
    for key in ("public_domain", "public_ip"):
        if key in body:
            val = str(body[key]).strip()[:253]
            if val and key == "public_domain" and not re.match(r"^[A-Za-z0-9.-]+$", val):
                raise ValueError("对外域名格式不正确")
            conf[key] = val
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
        raise ValueError(RELAY_ERR)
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


def start_relay_install(et_port=0, source=""):
    with JOB_LOCK:
        proc = RELAY_JOB["proc"]
        if proc is not None and proc.poll() is None:
            raise RuntimeError("已有 EasyTier 安装任务在运行")
        if not os.path.isfile(ET_INSTALL_LIB):
            raise RuntimeError("缺少安装脚本：%s（请重新运行 install.sh）" % ET_INSTALL_LIB)
        cmd = [AMS_BIN, "et", "install"]
        if source:
            cmd += ["--source", source]
        if et_port:
            cmd += ["--et-port", str(et_port)]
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

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
etmgr —— EasyTier 中继节点管理服务
=====================================
只用 Python 标准库，无第三方依赖，不需要 systemd / Docker。

替代 easytier-web-embed 的位置（默认 30291），但管理对象是**中继本身**：
  概览 / 对端 / 路由 / 流量 / 连接 / 日志 / 参数编辑 / 启停重启 / 接入模板 / 自检

数据全部来自本机：
  easytier-cli -o json  (RPC 127.0.0.1:15888)
  /proc                  (进程、内存、端口、连接、运行时长)
  $ET/logs/*.log         (日志)

启动：
  python3 etmgr.py                 前台运行
  setsid python3 etmgr.py &        后台运行（start.sh 里就是这么干的）
  python3 etmgr.py --check         只做自检并打印 JSON，不监听
"""
import base64
import json
import os
import re
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

ET = os.environ.get("ET_HOME", "/opt/ams/easytier")
CORE = os.path.join(ET, "bin", "easytier-core")
CLI = os.path.join(ET, "bin", "easytier-cli")
CONF = os.path.join(ET, "etmgr.json")
ARGS = os.path.join(ET, "data", "relay.args")
LOGDIR = os.path.join(ET, "logs")

AMS_PANEL_PORT = int(os.environ.get("AMS_PANEL_PORT", "18080"))

DEFAULT_CONF = {
    "listen_host": "0.0.0.0",
    "listen_port": int(os.environ.get("ETMGR_PORT", "30291")),
    "auth": {
        "username": os.environ.get("ETMGR_USER", "admin"),
        # 只存 sha256，不落明文；由 install.sh 写入 ETMGR_PASS_SHA256
        "password_sha256": os.environ.get("ETMGR_PASS_SHA256", ""),
    },
    "node": {
        "hostname": "ams-relay-01",
        "machine_id": "ams-relay-01",
        "port": int(os.environ.get("ET_PORT") or os.environ.get("EASYTIER_PORT") or "30168"),
        "listen_tcp": True,
        "listen_udp": True,
        "network_name": "default",
        "network_secret": "",
        "relay_network_whitelist": "*",
        "rpc_portal": os.environ.get("ET_RPC_PORTAL", "127.0.0.1:15888"),
        "extra_args": [],
    },
    "public_domain": os.environ.get("PUBLIC_HOST", ""),
    "public_ip": os.environ.get("PUBLIC_IP", ""),
}


# ----------------------------------------------------------------- 配置
def load_conf():
    try:
        with open(CONF, "r", encoding="utf-8") as f:
            c = json.load(f)
    except Exception:
        c = json.loads(json.dumps(DEFAULT_CONF))
    for k, v in DEFAULT_CONF.items():
        c.setdefault(k, v)
    # auth 也要补默认值：环境变量里的 ETMGR_PASS_SHA256 不能被文件里的空 auth 覆盖掉
    if not isinstance(c.get("auth"), dict):
        c["auth"] = {}
    for k, v in DEFAULT_CONF["auth"].items():
        c["auth"].setdefault(k, v)
    if not isinstance(c.get("node"), dict):
        c["node"] = {}
    for k, v in DEFAULT_CONF["node"].items():
        c["node"].setdefault(k, v)
    return c


def pw_hash(pw):
    import hashlib
    return hashlib.sha256(("etmgr:" + pw).encode("utf-8")).hexdigest()


def check_pw(conf_auth, pw):
    expect = (conf_auth.get("password_sha256") or "").strip().lower()
    if expect:
        return pw_hash(pw) == expect
    legacy = conf_auth.get("password") or ""
    return bool(legacy) and legacy == pw


def save_conf(c):
    tmp = CONF + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(c, f, indent=2, ensure_ascii=False)
    os.replace(tmp, CONF)


def gen_args(node):
    """把 node 配置翻译成 easytier-core 的参数列表（一行一个，供 start.sh mapfile 读）"""
    a = ["--no-tun"]
    port = int(node.get("port") or 30168)
    ls = []
    if node.get("listen_tcp", True):
        ls.append("tcp://0.0.0.0:%d" % port)
    if node.get("listen_udp", True):
        ls.append("udp://0.0.0.0:%d" % port)
    if ls:
        a += ["--listeners"] + ls
    if node.get("relay_network_whitelist"):
        a += ["--relay-network-whitelist", str(node["relay_network_whitelist"])]
    if node.get("hostname"):
        a += ["--hostname", str(node["hostname"])]
    if node.get("machine_id"):
        a += ["--machine-id", str(node["machine_id"])]
    if node.get("network_name"):
        a += ["--network-name", str(node["network_name"])]
    # 密钥为空时直接不传，避免命令行出现空字符串参数
    if str(node.get("network_secret") or "").strip() != "":
        a += ["--network-secret", str(node["network_secret"])]
    a += ["--rpc-portal", str(node.get("rpc_portal") or "127.0.0.1:15888")]
    for x in (node.get("extra_args") or []):
        a.append(str(x))
    return a


def write_args(node):
    os.makedirs(os.path.dirname(ARGS), exist_ok=True)
    with open(ARGS, "w", encoding="utf-8") as f:
        f.write("\n".join(gen_args(node)) + "\n")


# ----------------------------------------------------------------- /proc
def find_pid(marker):
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open("/proc/%s/cmdline" % pid, "rb") as f:
                raw = f.read()
        except Exception:
            continue
        if marker.encode() in raw:
            return int(pid), raw.replace(b"\0", b" ").decode("utf-8", "replace").strip()
    return None, ""


def proc_info(pid):
    if not pid:
        return None
    out = {}
    try:
        with open("/proc/uptime") as f:
            up = float(f.read().split()[0])
        with open("/proc/%d/stat" % pid) as f:
            parts = f.read().split()
        st = int(parts[21]) / os.sysconf("SC_CLK_TCK")
        out["uptime"] = int(up - st)
    except Exception:
        out["uptime"] = None
    try:
        with open("/proc/%d/status" % pid) as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    out["rss_kb"] = int(line.split()[1])
                elif line.startswith("Threads:"):
                    out["threads"] = int(line.split()[1])
    except Exception:
        pass
    return out


def listen_ports():
    """返回 {(proto, port), ...}，直接读 /proc/net（容器里没有 ss）"""
    res = set()
    for proto, path in (("tcp", "/proc/net/tcp"), ("tcp", "/proc/net/tcp6"),
                        ("udp", "/proc/net/udp"), ("udp", "/proc/net/udp6")):
        try:
            with open(path) as f:
                next(f, None)
                for line in f:
                    p = line.split()
                    if len(p) < 4:
                        continue
                    if proto == "tcp" and p[3] != "0A":
                        continue
                    if proto == "udp" and p[3] != "07":
                        continue
                    port = int(p[1].split(":")[1], 16)
                    res.add((proto, port))
        except Exception:
            pass
    return res


def hex_ip(h):
    if len(h) == 8:
        v = int(h, 16)
        return "%d.%d.%d.%d" % (v & 255, (v >> 8) & 255, (v >> 16) & 255, (v >> 24) & 255)
    if len(h) == 32:
        return ":".join(h[i:i + 4] for i in range(0, 32, 4))
    return h


STATE = {"01": "ESTABLISHED", "02": "SYN_SENT", "06": "TIME_WAIT", "08": "CLOSE_WAIT",
         "0A": "LISTEN"}


def conns_to(port):
    """列出本地落在 port 上的已建立 TCP 连接"""
    out = []
    for path in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(path) as f:
                next(f, None)
                for line in f:
                    p = line.split()
                    if len(p) < 10:
                        continue
                    lip, lport = p[1].split(":")
                    rip, rport = p[2].split(":")
                    if int(lport, 16) != port:
                        continue
                    st = STATE.get(p[3], p[3])
                    if st in ("LISTEN",):
                        continue
                    out.append({
                        "local": "%s:%d" % (hex_ip(lip), int(lport, 16)),
                        "remote": "%s:%d" % (hex_ip(rip), int(rport, 16)),
                        "state": st,
                        "inode": p[9],
                    })
        except Exception:
            pass
    return out


def tail(name, n=200):
    path = os.path.join(LOGDIR, name)
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            blk = min(size, 512 * 1024)
            f.seek(size - blk)
            data = f.read()
    except Exception:
        return []
    return data.decode("utf-8", "replace").splitlines()[-n:]


# ----------------------------------------------------------------- CLI
def cli(*args, timeout=10):
    conf = load_conf()
    cmd = [CLI, "-p", conf["node"].get("rpc_portal", "127.0.0.1:15888"), "-o", "json"] + list(args)
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout).decode("utf-8", "replace").strip()[:400])
    return json.loads(p.stdout.decode("utf-8", "replace") or "null")


def ipv4_from_int(v):
    if v is None:
        return None
    try:
        return "%d.%d.%d.%d" % ((v >> 24) & 255, (v >> 16) & 255, (v >> 8) & 255, v & 255)
    except Exception:
        return None


NAT_TYPE = {
    0: "Unknown", 1: "OpenInternet", 2: "NoPAT", 3: "FullCone", 4: "Restricted",
    5: "PortRestricted", 6: "Symmetric", 7: "SymUdpFirewall",
    8: "SymmetricEasyInc", 9: "SymmetricHardInc",
}


def nat_name(v):
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        v = v.get("type", v.get("value"))
    try:
        return NAT_TYPE.get(int(v), "类型%s" % v)
    except Exception:
        return str(v)


def human(n):
    try:
        n = float(n)
    except Exception:
        return str(n)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return ("%.2f %s" % (n, u)) if u != "B" else ("%d B" % n)
        n /= 1024.0


# ----------------------------------------------------------------- 采集
def collect_overview():
    conf = load_conf()
    pid, cmdline = find_pid(CORE)
    info = proc_info(pid) or {}
    ports = listen_ports()
    node = {}
    err = None
    try:
        node = cli("node")
    except Exception as e:
        err = str(e)

    stun = (node.get("stun_info") or {})
    pub = ipv4_from_int(((node.get("ip_list") or {}).get("public_ipv4") or {}).get("addr"))
    peers = []
    try:
        peers = cli("peer") or []
    except Exception:
        pass
    stats = {}
    try:
        stats = aggregate_stats(cli("stats") or [])
    except Exception:
        pass

    return {
        "core_up": bool(pid),
        "core_pid": pid,
        "core_args": cmdline,
        "uptime": info.get("uptime"),
        "rss": human((info.get("rss_kb") or 0) * 1024) if info.get("rss_kb") else None,
        "threads": info.get("threads"),
        "hostname": node.get("hostname") or conf["node"].get("hostname"),
        "version": node.get("version"),
        "peer_id": node.get("peer_id"),
        "inst_id": node.get("inst_id"),
        "public_ipv4": pub,
        "stun_type": nat_name(stun.get("udp_nat_type") or (stun.get("udp") or {}).get("nat_type")),
        "listeners": node.get("listeners") or [],
        "tunnel_public": pub,
        "peer_count": max(0, len([p for p in peers if p.get("cost") != "Local"])),
        "conn_count": len([c for c in conns_to(int(conf["node"].get("port", 30168)))
                           if c["state"] == "ESTABLISHED"]),
        "ports": [{"port": "%s/%d" % (proto, p), "up": (proto, p) in ports}
                  for proto, p in (("tcp", AMS_PANEL_PORT),
                                   ("tcp", int(conf["node"].get("port", 30168))),
                                   ("udp", int(conf["node"].get("port", 30168))),
                                   ("tcp", int(conf["listen_port"])))],
        "traffic": stats.get("total", {}),
        "networks": stats.get("networks", []),
        "cli_error": err,
        "ts": int(time.time()),
    }


def aggregate_stats(metrics):
    nets = {}
    for m in metrics:
        net = (m.get("labels") or {}).get("network_name", "-")
        d = nets.setdefault(net, {})
        d[m["name"]] = d.get(m["name"], 0) + int(m.get("value") or 0)
    total = {}
    for d in nets.values():
        for k, v in d.items():
            total[k] = total.get(k, 0) + v
    rows = []
    for net, d in sorted(nets.items()):
        rows.append({
            "network": net,
            "rx": human(d.get("traffic_bytes_rx", 0)),
            "tx": human(d.get("traffic_bytes_tx", 0)),
            "forwarded": human(d.get("traffic_bytes_forwarded", 0)),
            "self_rx": human(d.get("traffic_bytes_self_rx", 0)),
            "self_tx": human(d.get("traffic_bytes_self_tx", 0)),
            "rx_raw": d.get("traffic_bytes_rx", 0),
            "tx_raw": d.get("traffic_bytes_tx", 0),
            "forwarded_raw": d.get("traffic_bytes_forwarded", 0),
        })
    t = {
        "rx": human(total.get("traffic_bytes_rx", 0)),
        "tx": human(total.get("traffic_bytes_tx", 0)),
        "forwarded": human(total.get("traffic_bytes_forwarded", 0)),
        "rx_raw": total.get("traffic_bytes_rx", 0),
        "tx_raw": total.get("traffic_bytes_tx", 0),
        "forwarded_raw": total.get("traffic_bytes_forwarded", 0),
    }
    return {"networks": rows, "total": t}


def collect_health():
    conf = load_conf()
    checks = []

    def add(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": str(detail)})

    pid, _ = find_pid(CORE)
    add("中继 core 进程", pid, "pid=%s" % pid if pid else "未运行")

    mpid, _ = find_pid("etmgr.py")
    add("etmgr 管理服务进程", mpid, "pid=%s" % mpid if mpid else "未运行")

    ports = listen_ports()
    for proto, port in (("tcp", AMS_PANEL_PORT),
                        ("tcp", int(conf["node"].get("port", 30168))),
                        ("udp", int(conf["node"].get("port", 30168))),
                        ("tcp", int(conf["listen_port"]))):
        add("%s/%d 监听" % (proto, port), (proto, port) in ports, "正常" if (proto, port) in ports else "未监听")

    try:
        n = cli("node")
        add("easytier-cli RPC", bool(n.get("peer_id")), "peer_id=%s" % n.get("peer_id"))
    except Exception as e:
        add("easytier-cli RPC", False, e)

    ap, _ = find_pid("/panel/panel.py")
    add("ams 管理面板进程", ap, "pid=%s" % ap if ap else "未运行")

    bad = [l for l in tail("core.log", 300) if "panic" in l.lower()]
    add("core 日志无 panic", not bad, bad[-1][:120] if bad else "正常")

    ok = sum(1 for c in checks if c["ok"])
    return {"checks": checks, "pass": ok, "fail": len(checks) - ok, "total": len(checks)}


def client_templates():
    conf = load_conf()
    d = conf.get("public_domain")
    ipaddr = conf.get("public_ip")
    port = conf["node"].get("port", 30168)
    net = conf["node"].get("network_name") or "default"
    sec = conf["node"].get("network_secret") or ""
    out = []
    seen = set()
    for host in [d, ipaddr]:
        if not host or host in seen:
            continue
        seen.add(host)
        out.append({
            "label": "直连中继 · %s" % host,
            "cmd": "easytier-core -d --network-name %s --network-secret \"%s\" "
                   "--peers tcp://%s:%d" % (net, sec, host, port),
        })
        out.append({
            "label": "直连中继（UDP）· %s" % host,
            "cmd": "easytier-core -d --network-name %s --network-secret \"%s\" "
                   "--peers udp://%s:%d" % (net, sec, host, port),
        })
    return out


# ----------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "etmgr/1.0"

    def log_message(self, fmt, *a):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % a))

    # --- 工具
    def _auth(self):
        c = load_conf()["auth"]
        h = self.headers.get("Authorization", "")
        if h.startswith("Basic "):
            try:
                u, p = base64.b64decode(h[6:]).decode("utf-8").split(":", 1)
                if u == c["username"] and check_pw(c, p):
                    return True
            except Exception:
                pass
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="etmgr"')
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write("需要登录".encode())
        return False

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _html(self, text):
        body = text.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path in ("/", "/index.html"):
            return self._html(PAGE)
        if not self._auth():
            return
        try:
            if u.path == "/api/overview":
                return self._json(collect_overview())
            if u.path == "/api/peers":
                return self._json(cli("peer") or [])
            if u.path == "/api/routes":
                return self._json(cli("route") or [])
            if u.path == "/api/stats":
                return self._json(aggregate_stats(cli("stats") or []))
            if u.path == "/api/conns":
                return self._json(conns_to(int(load_conf()["node"].get("port", 30168))))
            if u.path == "/api/logs":
                n = int(q.get("n", ["200"])[0])
                src = q.get("src", ["core"])[0]
                name = {"core": "core.log", "etmgr": "etmgr.log", "watchdog": "watchdog.log"}.get(
                    src, "core.log")
                return self._json({"src": src, "lines": tail(name, n)})
            if u.path == "/api/config":
                c = load_conf()
                return self._json({"config": c, "args": gen_args(c["node"])})
            if u.path == "/api/health":
                return self._json(collect_health())
            if u.path == "/api/templates":
                return self._json(client_templates())
            if u.path == "/api/processes":
                rows = []
                for label, marker in (("ams 管理面板", "/panel/panel.py"),
                                      ("中继 core", CORE), ("etmgr", "etmgr.py")):
                    pid, cmd = find_pid(marker)
                    inf = proc_info(pid) or {}
                    rows.append({"name": label, "pid": pid, "up": bool(pid),
                                 "uptime": inf.get("uptime"), "rss": human((inf.get("rss_kb") or 0) * 1024) if inf.get("rss_kb") else None,
                                 "cmd": cmd})
                return self._json(rows)
            self._json({"error": "not found"}, 404)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def do_POST(self):
        u = urlparse(self.path)
        if not self._auth():
            return
        ln = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(ln) if ln else b"{}"
        try:
            body = json.loads(raw.decode() or "{}")
        except Exception:
            return self._json({"error": "bad json"}, 400)

        try:
            if u.path == "/api/config":
                c = load_conf()
                node = body.get("node") or {}
                allowed = {"hostname", "machine_id", "port", "listen_tcp", "listen_udp",
                           "network_name", "network_secret", "relay_network_whitelist",
                           "rpc_portal", "extra_args"}
                for k, v in node.items():
                    if k in allowed:
                        c["node"][k] = v
                if "auth" in body:
                    au = body["auth"]
                    if au.get("username"):
                        c["auth"]["username"] = au["username"]
                    if au.get("password"):
                        c["auth"]["password_sha256"] = pw_hash(au["password"])
                        c["auth"].pop("password", None)
                for k in ("public_domain", "public_ip", "listen_port"):
                    if k in body:
                        c[k] = body[k]
                save_conf(c)
                write_args(c["node"])
                return self._json({"ok": True, "args": gen_args(c["node"]),
                                   "note": "已保存并生成启动参数，重启 core 后生效"})

            if u.path == "/api/action":
                act = (body.get("do") or "").strip()
                pid, _ = find_pid(CORE)
                if act == "stop":
                    if pid:
                        os.kill(pid, 15)
                    return self._json({"ok": True, "msg": "已发送停止信号"})
                if act == "start":
                    if pid:
                        return self._json({"ok": True, "msg": "已在运行"})
                    subprocess.Popen(["bash", os.path.join(ET, "start.sh")],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return self._json({"ok": True, "msg": "已触发启动"})
                if act == "restart":
                    if pid:
                        os.kill(pid, 15)
                        for _ in range(60):
                            time.sleep(0.25)
                            if not find_pid(CORE)[0]:
                                break
                        p2, _ = find_pid(CORE)
                        if p2:
                            os.kill(p2, 9)
                            time.sleep(1)
                    subprocess.Popen(["bash", os.path.join(ET, "start.sh")],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    time.sleep(2)
                    np, _ = find_pid(CORE)
                    return self._json({"ok": bool(np), "msg": "已重启", "pid": np})
                return self._json({"error": "未知操作"}, 400)

            self._json({"error": "not found"}, 404)
        except Exception as e:
            self._json({"error": str(e)}, 500)


PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>中继管理 · ams-relay-01</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
:root{--bg:#0e1319;--panel:#151d25;--panel2:#1b2530;--line:#26333f;--tx:#dbe6ef;
--mut:#7d8f9f;--acc:#35c4a0;--warn:#e8a45c;--err:#e2585c}
body{background:var(--bg);color:var(--tx);font:14px/1.55 ui-sans-serif,system-ui,"Segoe UI",
"Microsoft YaHei",sans-serif;-webkit-font-smoothing:antialiased}
a{color:var(--acc);text-decoration:none}
header{display:flex;align-items:center;gap:14px;padding:14px 20px;border-bottom:1px solid var(--line);
background:var(--panel);position:sticky;top:0;z-index:9;flex-wrap:wrap}
h1{font-size:15px;font-weight:600;letter-spacing:.3px}
.dot{width:8px;height:8px;border-radius:50%;display:inline-block;background:var(--err)}
.dot.on{background:var(--acc);box-shadow:0 0 0 3px rgba(53,196,160,.15)}
.meta{color:var(--mut);font-size:12px;font-family:ui-monospace,Consolas,monospace}
.spacer{flex:1}
button{background:var(--panel2);color:var(--tx);border:1px solid var(--line);border-radius:6px;
padding:6px 12px;font-size:13px;cursor:pointer;transition:.15s}
button:hover{border-color:var(--acc);color:var(--acc)}
button.danger:hover{border-color:var(--err);color:var(--err)}
nav{display:flex;gap:2px;padding:0 16px;border-bottom:1px solid var(--line);background:var(--panel);
overflow-x:auto}
nav b{padding:11px 14px;font-weight:500;color:var(--mut);cursor:pointer;border-bottom:2px solid transparent;
white-space:nowrap;font-size:13.5px}
nav b.act{color:var(--acc);border-bottom-color:var(--acc)}
main{padding:18px 20px 60px;max-width:1360px}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:12px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:9px;padding:13px 15px}
.card .k{color:var(--mut);font-size:12px;margin-bottom:5px}
.card .v{font-size:17px;font-weight:600;font-family:ui-monospace,Consolas,monospace;
word-break:break-all;line-height:1.35}
.card .v.sm{font-size:14px}
table{width:100%;border-collapse:collapse;background:var(--panel);border:1px solid var(--line);
border-radius:9px;overflow:hidden;font-size:13px}
th{background:var(--panel2);text-align:left;padding:9px 12px;color:var(--mut);font-weight:500;
white-space:nowrap;font-size:12px}
td{padding:9px 12px;border-top:1px solid var(--line);font-family:ui-monospace,Consolas,monospace;
word-break:break-all}
tr:hover td{background:rgba(255,255,255,.02)}
pre{background:#0a0f14;border:1px solid var(--line);border-radius:9px;padding:13px 15px;
overflow:auto;font:12.5px/1.6 ui-monospace,Consolas,monospace;max-height:64vh;white-space:pre-wrap;
word-break:break-all}
.hint{color:var(--mut);font-size:12.5px;margin:10px 0}
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin:12px 0}
label.f{display:block;margin-bottom:12px}
label.f span{display:block;color:var(--mut);font-size:12px;margin-bottom:5px}
input[type=text],input[type=number],input[type=password]{width:100%;max-width:460px;
background:#0a0f14;border:1px solid var(--line);color:var(--tx);border-radius:6px;padding:8px 11px;
font:13px ui-monospace,Consolas,monospace}
input:focus{outline:none;border-color:var(--acc)}
.chk{display:flex;gap:8px;align-items:center;margin-bottom:10px;color:var(--tx)}
.ok{color:var(--acc)}.bad{color:var(--err)}.warn{color:var(--warn)}
.tag{display:inline-block;padding:1px 7px;border-radius:4px;font-size:11.5px;
background:rgba(53,196,160,.12);color:var(--acc);margin-left:6px}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:9px;padding:16px;margin-bottom:14px}
.panel h3{font-size:13px;color:var(--mut);font-weight:500;margin-bottom:12px}
.code{background:#0a0f14;border:1px solid var(--line);border-radius:6px;padding:10px 12px;
font:12.5px ui-monospace,Consolas,monospace;white-space:pre-wrap;word-break:break-all;
display:flex;gap:10px;align-items:flex-start;margin-bottom:9px}
.code .t{flex:1}
.code button{padding:3px 9px;font-size:12px;flex:none}
</style></head><body>

<header>
  <h1>中继节点管理</h1>
  <span class="dot" id="dot"></span>
  <span class="meta" id="hdr">连接中…</span>
  <span class="spacer"></span>
  <span class="meta" id="clock"></span>
  <button onclick="refreshAll()">刷新</button>
</header>

<nav>
  <b data-t="ov" class="act">概览</b><b data-t="peers">对端</b><b data-t="routes">路由</b>
  <b data-t="traffic">流量</b><b data-t="conns">连接</b><b data-t="logs">日志</b>
  <b data-t="cfg">参数</b><b data-t="client">接入</b><b data-t="health">自检</b>
</nav>

<main>
  <section id="ov"></section>
  <section id="peers" hidden></section>
  <section id="routes" hidden></section>
  <section id="traffic" hidden></section>
  <section id="conns" hidden></section>
  <section id="logs" hidden></section>
  <section id="cfg" hidden></section>
  <section id="client" hidden></section>
  <section id="health" hidden></section>
</main>

<script>
const $=s=>document.querySelector(s), EL=(t,c,h)=>{const e=document.createElement(t);
  if(c)e.className=c; if(h!==undefined)e.innerHTML=h; return e;};
const esc=s=>String(s==null?'':s).replace(/[&<>"]/g,m=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[m]));
const dur=s=>{if(s==null)return '-';s=+s;const d=Math.floor(s/86400),h=Math.floor(s%86400/3600),
  m=Math.floor(s%3600/60);return d?`${d}天${h}时`:h?`${h}时${m}分`:`${m}分${s%60}秒`;};
async function J(p,opt){const r=await fetch(p,opt);if(r.status===401){location.reload();throw 0;}
  const j=await r.json();if(!r.ok)throw new Error(j.error||r.status);return j;}
let cur='ov', timer=null, cfgCache=null;

function tab(t){cur=t;document.querySelectorAll('nav b').forEach(b=>b.classList.toggle('act',b.dataset.t===t));
  document.querySelectorAll('main section').forEach(s=>s.hidden=s.id!==t);
  clearInterval(timer); load(t);
  if(t==='ov'||t==='peers'||t==='traffic'||t==='conns') timer=setInterval(()=>load(t), 4000);}
function refreshAll(){load(cur);loadHealthBadge();}

async function load(t){
  if(t==='ov')return loadOv();
  if(t==='peers')return loadPeers();
  if(t==='routes')return loadRoutes();
  if(t==='traffic')return loadTraffic();
  if(t==='conns')return loadConns();
  if(t==='logs')return loadLogs();
  if(t==='cfg')return loadCfg();
  if(t==='client')return loadClient();
  if(t==='health')return loadHealth();
}

async function loadOv(){
  let d; try{ d=await J('/api/overview'); }catch(e){ $('#ov').innerHTML='<p class="bad">'+esc(e.message)+'</p>'; return; }
  $('#dot').className='dot'+(d.core_up?' on':'');
  $('#hdr').textContent=(d.hostname||'-')+' · v'+(d.version||'?')+' · PID '+(d.core_pid||'-');
  const c=[['主机名',d.hostname],['Peer ID',d.peer_id],['版本',d.version],
    ['公网 IPv4',d.public_ipv4],['NAT 类型',d.stun_type],['运行时长',dur(d.uptime)],
    ['内存',d.rss],['线程',d.threads],['远程对端',d.peer_count],['活动连接',d.conn_count],
    ['转发流量',(d.traffic||{}).forwarded],['收 / 发',((d.traffic||{}).rx||'-')+' / '+((d.traffic||{}).tx||'-')]];
  let h='<div class="cards">'+c.map(([k,v])=>`<div class="card"><div class="k">${k}</div>
    <div class="v${String(v||'').length>16?' sm':''}">${esc(v==null?'-':v)}</div></div>`).join('')+'</div>';
  h+='<div class="panel" style="margin-top:14px"><h3>监听地址</h3>'+
     (d.listeners||[]).map(x=>`<div class="code"><span class="t">${esc(x)}</span></div>`).join('')+
     '<h3 style="margin-top:14px">监听端口（/proc 实测）</h3><div class="row">'+
     (d.ports||[]).map(p=>`<span class="tag ${p.up?'ok':'bad'}">${esc(p.port)} ${p.up?'UP':'DOWN'}</span>`).join('')+
     '</div></div>';
  if(d.cli_error) h+='<p class="bad">RPC 异常：'+esc(d.cli_error)+'</p>';
  h+='<div class="row"><button onclick="act('+JSON.stringify('restart')+')">重启 core</button>'+
     '<button class="danger" onclick="act('+JSON.stringify('stop')+')">停止 core</button>'+
     '<button onclick="act('+JSON.stringify('start')+')">启动 core</button></div>';
  $('#ov').innerHTML=h;
}

async function loadPeers(){
  let d; try{ d=await J('/api/peers'); }catch(e){ return; }
  if(!d.length){ $('#peers').innerHTML='<p class="hint">当前没有对端。</p>'; return; }
  const cols=['ipv4','hostname','cost','lat_ms','loss_rate','rx_bytes','tx_bytes','tunnel_proto','nat_type','version','id'];
  $('#peers').innerHTML='<p class="hint">数据来自 easytier-cli peer，4 秒自动刷新。'+
    '<span class="tag">共 '+d.length+' 行</span></p><table><tr>'+
    cols.map(c=>`<th>${c}</th>`).join('')+'</tr>'+
    d.map(r=>'<tr>'+cols.map(c=>`<td>${esc(r[c])}</td>`).join('')+'</tr>').join('')+'</table>';
}

async function loadRoutes(){
  let d; try{ d=await J('/api/routes'); }catch(e){ return; }
  const cols=['ipv4','hostname','proxy_cidrs','next_hop_hostname','path_len','path_latency','version'];
  $('#routes').innerHTML='<p class="hint">数据来自 easytier-cli route。</p><table><tr>'+
    cols.map(c=>`<th>${c}</th>`).join('')+'</tr>'+
    d.map(r=>'<tr>'+cols.map(c=>`<td>${esc(r[c])}</td>`).join('')+'</tr>').join('')+'</table>';
}

async function loadTraffic(){
  let d; try{ d=await J('/api/stats'); }catch(e){ return; }
  let h='<div class="cards">'+[['总接收',d.total.rx],['总发送',d.total.tx],['中继转发',d.total.forwarded]]
    .map(([k,v])=>`<div class="card"><div class="k">${k}</div><div class="v">${esc(v)}</div></div>`).join('')+'</div>';
  h+='<p class="hint" style="margin-top:14px">按网络拆分（中继可能同时为多个网络转发）：</p><table><tr>'+
    ['network','rx','tx','forwarded','self_rx','self_tx'].map(c=>`<th>${c}</th>`).join('')+'</tr>'+
    (d.networks||[]).map(r=>'<tr>'+['network','rx','tx','forwarded','self_rx','self_tx']
      .map(c=>`<td>${esc(r[c])}</td>`).join('')+'</tr>').join('')+'</table>';
  $('#traffic').innerHTML=h;
}

async function loadConns(){
  let d; try{ d=await J('/api/conns'); }catch(e){ return; }
  if(!d.length){ $('#conns').innerHTML='<p class="hint">此刻没有连到中继端口的 TCP 连接。</p>'; return; }
  $('#conns').innerHTML='<p class="hint">读 /proc/net/tcp，4 秒刷新。</p><table><tr>'+
    ['remote','state','local'].map(c=>`<th>${c}</th>`).join('')+'</tr>'+
    d.map(r=>`<tr><td>${esc(r.remote)}</td><td>${esc(r.state)}</td><td>${esc(r.local)}</td></tr>`).join('')+'</table>';
}

async function loadLogs(){
  const n=$('#logN')?$('#logN').value:200, src=$('#logSrc')?$('#logSrc').value:'core';
  let d; try{ d=await J('/api/logs?n='+n+'&src='+src); }catch(e){ return; }
  $('#logs').innerHTML='<div class="row">'+
    '<select id="logSrc" onchange="loadLogs()" style="background:#0a0f14;color:#dbe6ef;border:1px solid #26333f;border-radius:6px;padding:6px 10px">'+
    ['core','etmgr','watchdog'].map(s=>`<option value="${s}" ${s===src?'selected':''}>${s}.log</option>`).join('')+'</select>'+
    '<input type="number" id="logN" value="'+n+'" min="20" max="3000" style="width:100px;background:#0a0f14;color:#dbe6ef;border:1px solid #26333f;border-radius:6px;padding:6px 10px">'+
    '<button onclick="loadLogs()">加载</button></div><pre>'+esc(d.lines.join('\n'))+'</pre>';
}

async function loadCfg(){
  let d; try{ d=await J('/api/config'); }catch(e){ return; }
  cfgCache=d; const n=d.config.node, a=d.config.auth;
  const f=(k,label,val,type)=>`<label class="f"><span>${label}</span>
    <input type="${type||'text'}" id="c_${k}" value="${esc(val)}"></label>`;
  let h='<div class="panel"><h3>中继参数</h3>'+
    f('hostname','主机名 hostname',n.hostname)+
    f('machine_id','机器 ID machine_id',n.machine_id)+
    f('port','中继端口 port（TCP+UDP）',n.port,'number')+
    f('network_name','网络名 network_name',n.network_name)+
    f('network_secret','网络密钥 network_secret（留空=无）',n.network_secret,'password')+
    f('relay_network_whitelist','relay-network-whitelist（* = 允许为任意网络中继）',n.relay_network_whitelist)+
    f('rpc_portal','RPC 地址 rpc_portal',n.rpc_portal)+
    f('extra_args','附加参数（空格分隔）',(n.extra_args||[]).join(' '))+
    '<div class="chk"><input type="checkbox" id="c_listen_tcp" '+(n.listen_tcp?'checked':'')+'><label for="c_listen_tcp">监听 TCP</label></div>'+
    '<div class="chk"><input type="checkbox" id="c_listen_udp" '+(n.listen_udp?'checked':'')+'><label for="c_listen_udp">监听 UDP</label></div>'+
    '</div>';
  h+='<div class="panel"><h3>本服务 / 对外信息</h3>'+
    f('listen_port','本服务端口',d.config.listen_port,'number')+
    f('public_domain','对外域名',d.config.public_domain)+
    f('public_ip','对外 IP',d.config.public_ip)+
    f('auth_user','登录用户名',a.username)+
    f('auth_pass','登录密码（留空=不改）','','password')+'</div>';
  h+='<div class="row"><button onclick="saveCfg()">保存参数</button>'+
     '<button onclick="act('+JSON.stringify('restart')+')">保存并重启 core</button></div>'+
     '<p class="hint">保存只会写入配置并重新生成启动参数文件；<b>重启 core 后生效</b>。</p>'+
     '<div class="panel" style="margin-top:14px"><h3>当前生成的启动参数（start.sh 会读这个文件）</h3>'+
     '<pre style="max-height:280px">'+esc((d.args||[]).join('\n'))+'</pre></div>';
  $('#cfg').innerHTML=h;
}

async function saveCfg(thenRestart){
  const g=k=>$('#c_'+k)?$('#c_'+k).value:undefined;
  const body={node:{
    hostname:g('hostname'), machine_id:g('machine_id'), port:+g('port'),
    network_name:g('network_name'), network_secret:g('network_secret'),
    relay_network_whitelist:g('relay_network_whitelist'), rpc_portal:g('rpc_portal'),
    extra_args:(g('extra_args')||'').split(/\s+/).filter(Boolean),
    listen_tcp:$('#c_listen_tcp').checked, listen_udp:$('#c_listen_udp').checked},
    listen_port:+g('listen_port'), public_domain:g('public_domain'), public_ip:g('public_ip'),
    auth:{username:g('auth_user'), password:g('auth_pass')||undefined}};
  if(!g('port')||+g('port')<1||+g('port')>65535){alert('端口不合法');return;}
  try{ const r=await J('/api/config',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify(body)});
    alert('已保存。'+(r.note||''));
    if(thenRestart) await act('restart');
    else loadCfg();
  }catch(e){ alert('保存失败：'+e.message); }
}

async function act(what){
  const label={restart:'重启 core（会短暂断开所有连接）',stop:'停止 core',start:'启动 core'}[what];
  if(what!=='start' && !confirm(label+'，确定？')) return;
  try{ const r=await J('/api/action',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({do:what})});
    if(!r.ok) alert('操作返回异常：'+(r.msg||r.error||''));
    else if(what!=='stop') alert(r.msg||'完成');
  }catch(e){ alert('失败：'+e.message); }
  setTimeout(refreshAll,1200);
}

async function loadClient(){
  let d; try{ d=await J('/api/templates'); }catch(e){ return; }
  let h='<p class="hint">复制到客户端执行即可。<b>网络名/密钥必须与中继一致</b>（当前：default / 空）。</p>';
  d.forEach(t=>{ h+=`<div class="panel" style="padding:12px 14px"><h3 style="margin-bottom:8px">${esc(t.label)}</h3>
    <div class="code"><span class="t">${esc(t.cmd)}</span><button onclick="cp(this)">复制</button></div></div>`; });
  h+='<div class="panel"><h3>说明</h3><p class="hint" style="margin:0">'+
    '节点连上后，中继会出现在对端列表里；中继只负责转发，本身不分配虚拟 IP。<br>'+
    '若对端列表一直为空，检查客户端的 <b>network-name / network-secret</b> 是否与服务端一致。'+
    '</p></div>';
  $('#client').innerHTML=h;
}
function cp(btn){ const t=btn.parentNode.querySelector('.t').textContent;
  navigator.clipboard.writeText(t).then(()=>{btn.textContent='已复制';setTimeout(()=>btn.textContent='复制',1200)}); }

async function loadHealth(){
  let d; try{ d=await J('/api/health'); }catch(e){ return; }
  $("#health").innerHTML='<p class="hint">通过 <b class="ok">'+d.pass+'</b> / 失败 <b class="'+
    (d.fail?'bad':'ok')+'">'+d.fail+'</b>（共 '+d.total+' 项）</p><table><tr><th>检查项</th><th>结果</th><th>详情</th></tr>'+
    d.checks.map(c=>`<tr><td>${esc(c.name)}</td><td class="${c.ok?'ok':'bad'}">${c.ok?'PASS':'FAIL'}</td>
      <td>${esc(c.detail)}</td></tr>`).join('')+'</table>';
}
async function loadHealthBadge(){}
document.querySelectorAll('nav b').forEach(b=>b.onclick=()=>tab(b.dataset.t));
setInterval(()=>{ $('#clock').textContent=new Date().toLocaleTimeString('zh-CN'); },1000);
tab('ov');
</script></body></html>
"""


def main():
    conf = load_conf()
    if "--check" in sys.argv:
        print(json.dumps(collect_health(), ensure_ascii=False, indent=2))
        return 0
    if "--gen-args" in sys.argv:
        print(json.dumps(gen_args(conf["node"]), ensure_ascii=False))
        return 0
    if not os.path.exists(ARGS):
        write_args(conf["node"])
    host = conf.get("listen_host", "0.0.0.0")
    port = int(conf.get("listen_port", 30291))
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.daemon_threads = True
    sys.stderr.write("etmgr listening on %s:%d\n" % (host, port))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""EasyTier 中继：配置读写、启动参数生成、进程/连接/统计采集。

纯标准库实现，由 ams 面板以同目录模块方式导入（没有独立的 Web 服务）。
  $ET_HOME/relay.json        配置（600）
  $ET_HOME/data/relay.args   启动参数（一行一个）
  $ET_HOME/logs/*.log        日志
数据来源：easytier-cli -o json、/proc、日志文件。
"""
import base64
import json
import os
import re
import subprocess
import sys
import time

ET = os.environ.get("ET_HOME", "/opt/ams/easytier")
CORE = os.path.join(ET, "bin", "easytier-core")
CLI = os.path.join(ET, "bin", "easytier-cli")
CONF = os.path.join(ET, "relay.json")
ARGS = os.path.join(ET, "data", "relay.args")
LOGDIR = os.path.join(ET, "logs")

DEFAULT_CONF = {
    "node": {
        # 组网模式：relay=纯中继（只转发，不建 TUN）；custom=自定义组网（可分配虚拟 IP、代理网段）
        "mode": "relay",
        "hostname": "ams-relay-01",
        "machine_id": "ams-relay-01",
        "instance_name": "",
        "port": int(os.environ.get("ET_PORT") or os.environ.get("EASYTIER_PORT") or "30168"),
        "listen_tcp": True,
        "listen_udp": True,
        "listeners": [],
        "mapped_listeners": [],
        "network_name": "default",
        "network_secret": "",
        "ipv4": "",
        "ipv6": "",
        "dhcp": False,
        "no_tun": False,
        "peers": [],
        "external_node": "",
        "no_listener": False,
        "proxy_networks": [],
        "proxy_forward_by_system": False,
        "manual_routes": [],
        "exit_nodes": [],
        "enable_exit_node": False,
        "latency_first": False,
        "vpn_portal": "",
        "socks5": "",
        "port_forward": [],
        "accept_dns": False,
        "tld_dns_zone": "",
        "private_mode": False,
        "secure_mode": False,
        "local_private_key": "",
        "local_public_key": "",
        "credential": "",
        "credential_file": "",
        "relay_network_whitelist": "*",
        "relay_all_peer_rpc": False,
        "p2p_only": False,
        "lazy_p2p": False,
        "disable_p2p": False,
        "need_p2p": False,
        "disable_udp_hole_punching": False,
        "disable_tcp_hole_punching": False,
        "disable_sym_hole_punching": False,
        "disable_upnp": False,
        "disable_encryption": False,
        "encryption_algorithm": "",
        "compression": "",
        "default_protocol": "",
        "multi_thread": False,
        "multi_thread_count": 0,
        "disable_ipv6": False,
        "dev_name": "",
        "mtu": 0,
        "use_smoltcp": False,
        "enable_kcp_proxy": False,
        "disable_kcp_input": False,
        "enable_quic_proxy": False,
        "disable_quic_input": False,
        "disable_relay_kcp": False,
        "disable_relay_quic": False,
        "enable_relay_foreign_network_kcp": False,
        "enable_relay_foreign_network_quic": False,
        "foreign_relay_bps_limit": 0,
        "instance_recv_bps_limit": 0,
        "tcp_whitelist": [],
        "udp_whitelist": [],
        "stun_servers": [],
        "stun_servers_v6": [],
        "ipv6_public_addr_provider": False,
        "ipv6_public_addr_auto": False,
        "ipv6_public_addr_prefix": "",
        "rpc_portal": os.environ.get("ET_RPC_PORTAL", "127.0.0.1:15888"),
        # 云厂商常把 lo 出向 SNAT 成本机私网 IP（腾讯云 POSTROUTING -d 127.0.0.1/32 -j MASQUERADE），
        # 只放 127.0.0.0/8 会导致 easytier-cli RPC 被拒；RPC 仍只监听 127.0.0.1，放开私网段无额外暴露。
        "rpc_portal_whitelist": "127.0.0.0/8,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16",
        "extra_args": [],
        # 非空时直接用官方 TOML 配置（优先于上面的表单参数）
        "config_toml": "",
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
    if not isinstance(c.get("node"), dict):
        c["node"] = {}
    for k, v in DEFAULT_CONF["node"].items():
        c["node"].setdefault(k, v)
    return c


def save_conf(c):
    tmp = CONF + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(c, f, indent=2, ensure_ascii=False)
    os.replace(tmp, CONF)


TOML_FILE = os.path.join(ET, "data", "custom.toml")


def _str(node, key, default=""):
    val = node.get(key)
    if val is None:
        return default
    return str(val).strip()


def _list(node, key):
    val = node.get(key)
    if isinstance(val, str):
        val = [x for x in re.split(r"[\s,]+", val) if x]
    if not isinstance(val, (list, tuple)):
        return []
    return [str(x).strip() for x in val if str(x).strip()]


def gen_args(node):
    """把 node 配置翻译成 easytier-core 参数列表（一行一个，供 run-core.sh mapfile 读）。

    1) 填了 config_toml 时直接用官方 TOML（--config-file），只额外补 rpc-portal；
    2) 否则按表单字段生成 CLI 参数，覆盖 easytier-core 2.6 官方全部组网选项；
    3) mode=relay 保持纯中继（--no-tun），mode=custom 才允许建 TUN / 分配虚拟 IP。
    """
    a = []
    rpc = _str(node, "rpc_portal") or "127.0.0.1:15888"
    if str(node.get("config_toml") or "").strip():
        return ["--config-file", TOML_FILE, "--rpc-portal", rpc]

    mode = "custom" if _str(node, "mode") == "custom" else "relay"
    if mode == "relay" or node.get("no_tun"):
        a.append("--no-tun")

    # 监听：自定义 listeners 优先，否则用「中继端口 + TCP/UDP 开关」拼
    ls = _list(node, "listeners")
    if not ls:
        port = int(node.get("port") or 30168)
        if node.get("listen_tcp", True):
            ls.append("tcp://0.0.0.0:%d" % port)
        if node.get("listen_udp", True):
            ls.append("udp://0.0.0.0:%d" % port)
    if node.get("no_listener"):
        a.append("--no-listener")
    elif ls:
        a += ["--listeners"] + ls
    mapped = _list(node, "mapped_listeners")
    if mapped:
        a += ["--mapped-listeners"] + mapped

    # 身份与网络
    for key, flag in (("hostname", "--hostname"), ("machine_id", "--machine-id"),
                      ("instance_name", "--instance-name"),
                      ("network_name", "--network-name")):
        val = _str(node, key)
        if val:
            a += [flag, val]
    # 密钥类：为空时直接不传，避免命令行出现空字符串参数
    for key, flag in (("network_secret", "--network-secret"),
                      ("local_private_key", "--local-private-key"),
                      ("local_public_key", "--local-public-key"),
                      ("credential", "--credential"),
                      ("credential_file", "--credential-file")):
        val = _str(node, key)
        if val:
            a += [flag, val]

    # 虚拟 IP / DHCP
    for key, flag in (("ipv4", "--ipv4"), ("ipv6", "--ipv6"), ("dev_name", "--dev-name")):
        val = _str(node, key)
        if val:
            a += [flag, val]
    if node.get("dhcp"):
        a.append("--dhcp")

    # 对端与发现
    peers = _list(node, "peers")
    if peers:
        a += ["--peers"] + peers
    ext = _str(node, "external_node")
    if ext:
        a += ["--external-node", ext]
    if _str(node, "default_protocol"):
        a += ["--default-protocol", _str(node, "default_protocol")]

    # 子网代理与路由
    pn = _list(node, "proxy_networks")
    if pn:
        a += ["--proxy-networks", ",".join(pn)]
    if node.get("proxy_forward_by_system"):
        a.append("--proxy-forward-by-system")
    mr = _list(node, "manual_routes")
    if mr:
        a += ["--manual-routes"] + mr
    en = _list(node, "exit_nodes")
    if en:
        a += ["--exit-nodes"] + en
    if node.get("enable_exit_node"):
        a.append("--enable-exit-node")
    if node.get("latency_first"):
        a.append("--latency-first")

    # 对外入口
    vp = _str(node, "vpn_portal")
    if vp:
        a += ["--vpn-portal", vp]
    s5 = _str(node, "socks5")
    if s5:
        a += ["--socks5", s5]
    pf = _list(node, "port_forward")
    if pf:
        a += ["--port-forward"] + pf

    # DNS（accept-dns 是必填值参数，必须显式给 true）
    if node.get("accept_dns"):
        a += ["--accept-dns", "true"]
    tz = _str(node, "tld_dns_zone")
    if tz:
        a += ["--tld-dns-zone", tz]

    # 中继与穿透
    whitelist = _str(node, "relay_network_whitelist")
    if whitelist:
        a += ["--relay-network-whitelist", whitelist]
    for key, flag in (("relay_all_peer_rpc", "--relay-all-peer-rpc"),
                      ("p2p_only", "--p2p-only"), ("lazy_p2p", "--lazy-p2p"),
                      ("disable_p2p", "--disable-p2p"), ("need_p2p", "--need-p2p"),
                      ("disable_udp_hole_punching", "--disable-udp-hole-punching"),
                      ("disable_tcp_hole_punching", "--disable-tcp-hole-punching"),
                      ("disable_sym_hole_punching", "--disable-sym-hole-punching"),
                      ("disable_upnp", "--disable-upnp"),
                      ("disable_relay_kcp", "--disable-relay-kcp"),
                      ("disable_relay_quic", "--disable-relay-quic"),
                      ("enable_relay_foreign_network_kcp", "--enable-relay-foreign-network-kcp"),
                      ("enable_relay_foreign_network_quic", "--enable-relay-foreign-network-quic")):
        if node.get(key):
            a.append(flag)
    for key, flag in (("foreign_relay_bps_limit", "--foreign-relay-bps-limit"),
                      ("instance_recv_bps_limit", "--instance-recv-bps-limit")):
        try:
            val = int(node.get(key) or 0)
        except (TypeError, ValueError):
            val = 0
        if val > 0:
            a += [flag, str(val)]

    # 安全（private-mode / secure-mode 是必填值参数，必须显式给 true）
    if node.get("private_mode"):
        a += ["--private-mode", "true"]
    if node.get("secure_mode"):
        a += ["--secure-mode", "true"]
    if node.get("disable_encryption"):
        a.append("--disable-encryption")
    ea = _str(node, "encryption_algorithm")
    if ea:
        a += ["--encryption-algorithm", ea]

    # 协议与性能
    comp = _str(node, "compression")
    if comp:
        a += ["--compression", comp]
    if node.get("multi_thread"):
        a.append("--multi-thread")
        try:
            cnt = int(node.get("multi_thread_count") or 0)
        except (TypeError, ValueError):
            cnt = 0
        if cnt > 2:
            a += ["--multi-thread-count", str(cnt)]
    for key, flag in (("disable_ipv6", "--disable-ipv6"),
                      ("use_smoltcp", "--use-smoltcp"),
                      ("enable_kcp_proxy", "--enable-kcp-proxy"),
                      ("disable_kcp_input", "--disable-kcp-input"),
                      ("enable_quic_proxy", "--enable-quic-proxy"),
                      ("disable_quic_input", "--disable-quic-input"),
                      ("ipv6_public_addr_provider", "--ipv6-public-addr-provider"),
                      ("ipv6_public_addr_auto", "--ipv6-public-addr-auto")):
        if node.get(key):
            a.append(flag)
    pfx = _str(node, "ipv6_public_addr_prefix")
    if pfx:
        a += ["--ipv6-public-addr-prefix", pfx]
    try:
        mtu = int(node.get("mtu") or 0)
    except (TypeError, ValueError):
        mtu = 0
    if mtu > 0:
        a += ["--mtu", str(mtu)]

    # 端口白名单 / STUN
    for key, flag in (("tcp_whitelist", "--tcp-whitelist"),
                      ("udp_whitelist", "--udp-whitelist"),
                      ("stun_servers", "--stun-servers"),
                      ("stun_servers_v6", "--stun-servers-v6")):
        vals = _list(node, key)
        if vals:
            a += [flag] + vals

    # 管理
    a += ["--rpc-portal", rpc]
    rw = _str(node, "rpc_portal_whitelist")
    if rw:
        a += ["--rpc-portal-whitelist", rw]

    for x in (node.get("extra_args") or []):
        x = str(x).strip()
        if x:
            a.append(x)
    return a


# --------------------------------------------------- 官方 TOML → 表单字段
# 官方配置是 serde 反序列化的嵌套结构，键名 = CLI 参数名的下划线版。
# 这里做单向映射：能映射的填表单，映射不了的键原样报出来（不丢配置）。

TOML_TOP_MAP = {
    "instance_name": "instance_name",
    "hostname": "hostname",
    "instance_id": "machine_id",
    "ipv4": "ipv4",
    "ipv6": "ipv6",
    "dhcp": "dhcp",
    "listeners": "listeners",
    "mapped_listeners": "mapped_listeners",
    "no_listener": "no_listener",
    "rpc_portal": "rpc_portal",
    "rpc_portal_whitelist": "rpc_portal_whitelist",
    "exit_nodes": "exit_nodes",
    "enable_exit_node": "enable_exit_node",
    "vpn_portal": "vpn_portal",
    "socks5_proxy": "socks5",
}

TOML_FLAG_KEYS = set((
    "default_protocol", "dev_name", "mtu", "latency_first", "use_smoltcp",
    "multi_thread", "multi_thread_count", "private_mode", "disable_p2p",
    "need_p2p", "p2p_only", "lazy_p2p", "relay_all_peer_rpc",
    "relay_network_whitelist", "disable_udp_hole_punching",
    "disable_tcp_hole_punching", "disable_sym_hole_punching", "disable_upnp",
    "disable_relay_kcp", "disable_relay_quic",
    "enable_relay_foreign_network_kcp", "enable_relay_foreign_network_quic",
    "foreign_relay_bps_limit", "instance_recv_bps_limit",
    "proxy_forward_by_system", "compression", "enable_kcp_proxy",
    "disable_kcp_input", "enable_quic_proxy", "disable_quic_input",
    "ipv6_public_addr_provider", "ipv6_public_addr_auto",
    "ipv6_public_addr_prefix", "tcp_whitelist", "udp_whitelist",
    "stun_servers", "stun_servers_v6", "accept_dns", "tld_dns_zone",
    "encryption_algorithm",
))


class TomlParseError(ValueError):
    pass


def _toml_unescape(s):
    out = []
    i = 0
    while i < len(s):
        ch = s[i]
        if ch != "\\" or i + 1 >= len(s):
            out.append(ch)
            i += 1
            continue
        nxt = s[i + 1]
        table = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f",
                 '"': '"', "\\": "\\"}
        if nxt in table:
            out.append(table[nxt])
            i += 2
        elif nxt == "u" and i + 6 <= len(s):
            try:
                out.append(chr(int(s[i + 2:i + 6], 16)))
                i += 6
            except ValueError:
                raise TomlParseError("非法 \\u 转义")
        elif nxt == "U" and i + 10 <= len(s):
            try:
                out.append(chr(int(s[i + 2:i + 10], 16)))
                i += 10
            except ValueError:
                raise TomlParseError("非法 \\U 转义")
        else:
            out.append(nxt)
            i += 2
    return "".join(out)


def _toml_strip_comment(line):
    out = []
    quote = ""
    i = 0
    while i < len(line):
        ch = line[i]
        if quote:
            out.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < len(line):
                out.append(line[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
        elif ch == "#":
            break
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _toml_split_top(text, sep):
    out = []
    buf = []
    depth = 0
    quote = ""
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < len(text):
                buf.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif ch in "[{":
            depth += 1
            buf.append(ch)
        elif ch in "]}":
            depth -= 1
            buf.append(ch)
        elif ch == sep and depth == 0:
            out.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    if buf:
        out.append("".join(buf))
    return out


def _toml_balanced(text):
    """括号 / 三引号 / 普通引号是否都已闭合（用于判断跨行值）。"""
    depth = 0
    i = 0
    while i < len(text):
        if text.startswith('"""', i) or text.startswith("'''", i):
            q = text[i:i + 3]
            j = text.find(q, i + 3)
            if j < 0:
                return False
            i = j + 3
            continue
        ch = text[i]
        if ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch in ('"', "'"):
            q = ch
            i += 1
            closed = False
            while i < len(text):
                if text[i] == "\\" and q == '"':
                    i += 2
                    continue
                if text[i] == q:
                    closed = True
                    break
                i += 1
            if not closed:
                return False
        i += 1
    return depth <= 0


def _toml_value(s):
    s = s.strip()
    if not s:
        raise TomlParseError("值为空")
    if s[0] in ('"', "'"):
        multi = s[:3] in ('"""', "'''")
        if multi:
            if len(s) < 6 or not s.endswith(s[:3]):
                raise TomlParseError("多行字符串未闭合")
            body = s[3:-3]
            if body.startswith("\n"):
                body = body[1:]
            return body if s[0] == "'" else _toml_unescape(body)
        if len(s) < 2 or s[-1] != s[0]:
            raise TomlParseError("字符串未闭合")
        body = s[1:-1]
        return body if s[0] == "'" else _toml_unescape(body)
    if s[0] == "[":
        if not s.endswith("]"):
            raise TomlParseError("数组未闭合")
        return [_toml_value(x) for x in _toml_split_top(s[1:-1], ",") if x.strip()]
    if s[0] == "{":
        if not s.endswith("}"):
            raise TomlParseError("行内表未闭合")
        d = {}
        for part in _toml_split_top(s[1:-1], ","):
            if not part.strip():
                continue
            if "=" not in part:
                raise TomlParseError("行内表缺少 =")
            k, v = part.split("=", 1)
            d[k.strip().strip('"').strip("'")] = _toml_value(v)
        return d
    low = s.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if re.match(r"^[+-]?\d+$", s):
        return int(s)
    if re.match(r"^[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$", s):
        return float(s)
    return s  # 日期时间等按字符串保留


def _toml_assign(table, key, val):
    parts = [x.strip().strip('"').strip("'") for x in key.split(".")]
    cur = table
    for p in parts[:-1]:
        nxt = cur.get(p)
        if nxt is None:
            nxt = {}
            cur[p] = nxt
        if not isinstance(nxt, dict):
            raise TomlParseError("键 %s 冲突" % key)
        cur = nxt
    cur[parts[-1]] = val


def toml_parse(text):
    """极简 TOML 解析（标准库，3.6 可用）：表 / 数组表 / 点号键 / 数组 / 行内表。"""
    root = {}
    cur = root
    lines = (text or "").replace("\r\n", "\n").split("\n")
    i = 0
    while i < len(lines):
        line = _toml_strip_comment(lines[i]).strip()
        i += 1
        if not line:
            continue
        if line.startswith("[[") and line.endswith("]]"):
            key = line[2:-2].strip()
            arr = root.setdefault(key, [])
            if not isinstance(arr, list):
                raise TomlParseError("[[%s]] 与已有键冲突" % key)
            tbl = {}
            arr.append(tbl)
            cur = tbl
            continue
        if line.startswith("[") and line.endswith("]"):
            key = line[1:-1].strip()
            cur = root
            for part in [x.strip().strip('"').strip("'") for x in key.split(".")]:
                nxt = cur.get(part)
                if nxt is None:
                    nxt = {}
                    cur[part] = nxt
                elif not isinstance(nxt, dict):
                    raise TomlParseError("[%s] 与已有键冲突" % key)
                cur = nxt
            continue
        if "=" not in line:
            raise TomlParseError("无法解析的行：%s" % line[:60])
        k, v = line.split("=", 1)
        val_text = v.strip()
        while not _toml_balanced(val_text) and i < len(lines):
            val_text += "\n" + _toml_strip_comment(lines[i]).strip()
            i += 1
        _toml_assign(cur, k.strip(), _toml_value(val_text))
    return root


def toml_to_node(text):
    """官方 TOML → 面板表单字段。返回 (node, unmapped, warnings)。"""
    data = toml_parse(text)
    node = {}
    unmapped = []
    warnings = []

    def put(key, val):
        node[key] = val

    def map_flags(k, v):
        if k == "enable_encryption":
            if v is False:
                put("disable_encryption", True)
            return
        if k == "enable_ipv6":
            if v is False:
                put("disable_ipv6", True)
            return
        if k in TOML_FLAG_KEYS:
            put(k, v)
            return
        unmapped.append("flags." + k)

    for k, v in data.items():
        if k in TOML_TOP_MAP:
            dst = TOML_TOP_MAP[k]
            if dst == "rpc_portal_whitelist" and isinstance(v, list):
                v = ",".join(str(x) for x in v)
            if dst == "socks5" and isinstance(v, (int, float)):
                v = str(v)
            if dst == "vpn_portal" and isinstance(v, dict):
                proto = v.get("proto") or "wg"
                bind = v.get("bind_addr") or ""
                cidr = v.get("network") or v.get("cidr") or ""
                if bind:
                    put("vpn_portal", "%s://%s%s" % (proto, bind, ("/" + str(cidr)) if cidr else ""))
                else:
                    unmapped.append("vpn_portal")
                for kk in v:
                    if kk not in ("proto", "bind_addr", "network", "cidr"):
                        unmapped.append("vpn_portal." + kk)
                continue
            put(dst, v)
            continue
        if k == "network_identity" and isinstance(v, dict):
            for kk, vv in v.items():
                if kk == "network_name":
                    put("network_name", str(vv))
                elif kk == "network_secret":
                    put("network_secret", str(vv))
                else:
                    unmapped.append("network_identity." + kk)
            continue
        if k in ("peer", "peers") and isinstance(v, list):
            peers = []
            for item in v:
                if isinstance(item, dict) and item.get("uri"):
                    peers.append(str(item["uri"]))
                    for kk in item:
                        if kk != "uri":
                            unmapped.append("peer." + kk)
                elif isinstance(item, str):
                    peers.append(item)
            put("peers", peers)
            continue
        if k in ("proxy_network", "proxy_networks") and isinstance(v, list):
            nets = []
            for item in v:
                if isinstance(item, dict) and item.get("cidr"):
                    nets.append(str(item["cidr"]))
                    for kk in item:
                        if kk != "cidr":
                            unmapped.append("proxy_network." + kk)
                elif isinstance(item, str):
                    nets.append(item)
            put("proxy_networks", nets)
            continue
        if k in ("port_forward", "port_forwards") and isinstance(v, list):
            pfs = []
            for item in v:
                if isinstance(item, dict):
                    proto = str(item.get("proto") or "tcp")
                    bind = str(item.get("bind_addr") or "")
                    dst = str(item.get("dst_addr") or "")
                    if bind and dst:
                        pfs.append("%s://%s/%s" % (proto, bind, dst))
                    for kk in item:
                        if kk not in ("proto", "bind_addr", "dst_addr"):
                            unmapped.append("port_forward." + kk)
                elif isinstance(item, str):
                    pfs.append(item)
            put("port_forward", pfs)
            continue
        if k == "flags" and isinstance(v, dict):
            for kk, vv in v.items():
                map_flags(kk, vv)
            continue
        if k in ("file_logger", "console_logger", "log", "logging"):
            unmapped.append(k)
            continue
        unmapped.append(k)

    if "ipv4" in node or node.get("dhcp") or node.get("proxy_networks"):
        warnings.append("配置含虚拟 IP / 子网代理，建议把「组网模式」切到自定义组网")
    if isinstance(node.get("listeners"), list) and node["listeners"]:
        warnings.append("TOML 已自带 listeners，表单里的监听端口/开关不生效")
    return node, unmapped, warnings


def write_toml(node):
    """把官方 TOML 配置写到 data/custom.toml（可能含密钥，权限 600）。"""
    toml = str(node.get("config_toml") or "")
    os.makedirs(os.path.dirname(TOML_FILE), exist_ok=True)
    tmp = TOML_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(toml if toml.endswith("\n") else toml + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, TOML_FILE)


def write_args(node):
    os.makedirs(os.path.dirname(ARGS), exist_ok=True)
    if str(node.get("config_toml") or "").strip():
        write_toml(node)
    else:
        try:
            os.remove(TOML_FILE)
        except OSError:
            pass
    with open(ARGS, "w", encoding="utf-8") as f:
        f.write("\n".join(gen_args(node)) + "\n")


def check_node(node):
    """用 easytier-core --check-config 校验参数/TOML，返回 (ok, 输出)。"""
    try:
        if str(node.get("config_toml") or "").strip():
            write_toml(node)
        p = subprocess.Popen([CORE, "--check-config"] + gen_args(node),
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = p.communicate(timeout=20)[0].decode("utf-8", "replace")
        return p.returncode == 0, out.strip()
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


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
                  for proto, p in (("tcp", int(conf["node"].get("port", 30168))),
                                   ("udp", int(conf["node"].get("port", 30168))))],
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

    ports = listen_ports()
    for proto, port in (("tcp", int(conf["node"].get("port", 30168))),
                        ("udp", int(conf["node"].get("port", 30168)))):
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


def _main():
    if "--toml-parse" in sys.argv:
        # 面板通用插件 API 调用：stdin 收 {"toml": "..."}，stdout 回映射结果
        try:
            raw = "" if sys.stdin.isatty() else sys.stdin.read()
            body = json.loads(raw or "{}")
            node, unmapped, warnings = toml_to_node(str(body.get("toml") or ""))
            print(json.dumps({"ok": True, "node": node, "unmapped": unmapped,
                              "warnings": warnings, "fields": len(node)},
                             ensure_ascii=False))
            return 0
        except ValueError as exc:
            print(json.dumps({"error": "TOML 解析失败：%s" % exc}, ensure_ascii=False))
            return 2
    if "--check" in sys.argv:
        print(json.dumps(collect_health(), ensure_ascii=False, indent=2))
        return 0
    if "--gen-args" in sys.argv:
        print(json.dumps(gen_args(load_conf()["node"]), ensure_ascii=False))
        return 0
    print("用法：relay.py --toml-parse|--check|--gen-args", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(_main())

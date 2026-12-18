#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""订阅隧道节点注入器。

服务器 IP 被墙时，把 ws 类节点额外生成本地一份「隧道版」：客户端地址换成
Cloudflare 隧道域名（443 + TLS），由 CF 边缘回源到本机原始端口。

约定：
  - 只处理 ws / xhttp 传输且原本没有 TLS 的节点（vmess-ws、vless-ws 等）。
  - 生成的节点名/tag 统一加 ``-cdn`` 后缀，重跑时先清掉旧的再重建，保持幂等。
  - 三个文件都要改：jhsub.txt（分享链接）、clmi.yaml（Clash）、sbox.json（sing-box）。
  - 任何一步失败都只回滚自己改过的文件，不影响 argosbx 生成的原始订阅。

用法：subtunnel.py <ags_home> <tunnel_domain>
"""

import base64
import json
import os
import re
import sys

SUFFIX = "-cdn"


# ---------------------------------------------------------------- helpers
def read_text(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def write_atomic(path, text):
    tmp = path + ".tunnel.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def b64d(s):
    s = s.strip()
    s += "=" * (-len(s) % 4)
    return base64.b64decode(s.encode()).decode("utf-8", "replace")


def b64e(s):
    return base64.b64encode(s.encode("utf-8")).decode()


# ---------------------------------------------------------------- jhsub.txt
def vmess_twin(payload, domain):
    """vmess JSON 节点 → 隧道版；不是 ws/无 tls 就返回 None。"""
    if payload.get("net") != "ws":
        return None
    if str(payload.get("tls") or "").strip().lower() in ("tls", "reality"):
        return None
    if str(payload.get("host") or "") == domain:
        return None  # 已经是按本域名生成的 CDN 变体，再转一次只是重复
    out = dict(payload)
    port = str(payload.get("port") or "")
    out["add"] = domain
    out["port"] = "443"
    out["tls"] = "tls"
    out["sni"] = domain
    out["host"] = domain
    out["alpn"] = ""
    out["fp"] = "chrome"
    out["ps"] = "%s%s" % (payload.get("ps") or "vm", SUFFIX)
    if not port:
        return None
    return out


VLESS_SKIP = {"security", "sni", "host", "fp", "alpn", "allowInsecure", "insecure"}


def vless_twin(link, domain):
    """vless:// 链接 → 隧道版；只处理 ws/xhttp 且无 TLS 的。"""
    body = link[len("vless://"):]
    if "#" in body:
        body, frag = body.split("#", 1)
    else:
        frag = ""
    if "?" in body:
        head, query = body.split("?", 1)
    else:
        return None
    params = {}
    order = []
    for item in query.split("&"):
        if not item:
            continue
        key = item.split("=", 1)[0]
        val = item.split("=", 1)[1] if "=" in item else ""
        if key in VLESS_SKIP:
            continue
        params[key] = val
        order.append(key)
    if params.get("type") not in ("ws", "xhttp"):
        return None
    if "security" in query and "tls" in query.split("security=")[1][:6]:
        return None
    # 地址换成域名、端口 443
    userhost = head.split("@", 1)
    if len(userhost) != 2:
        return None
    user = userhost[0]
    params["security"] = "tls"
    params["sni"] = domain
    params["host"] = domain
    params["fp"] = "chrome"
    for key in ("security", "sni", "host", "fp"):
        if key not in order:
            order.append(key)
    query = "&".join("%s=%s" % (k, params.get(k, "")) for k in order if k in params)
    name = frag or "vless"
    return "vless://%s@%s:443?%s#%s%s" % (user, domain, query, name, SUFFIX)


def link_name(raw):
    """取链接的显示名（vmess 取 ps，vless 取 # 后面）。"""
    if raw.startswith("vmess://"):
        try:
            return str(json.loads(b64d(raw[len("vmess://"):])).get("ps") or "")
        except Exception:
            return ""
    if "#" in raw:
        return raw.split("#", 1)[1]
    return ""


def rewrite_links(text, domain):
    """原节点后紧跟隧道节点；重跑时旧隧道节点先丢弃，保证幂等。"""
    out = []
    for line in text.splitlines():
        raw = line.strip()
        if not raw:
            continue
        name = link_name(raw)
        if name.endswith(SUFFIX):
            continue  # 旧隧道节点，按本次域名重建
        out.append(line)
        twin = None
        if raw.startswith("vmess://"):
            try:
                payload = json.loads(b64d(raw[len("vmess://"):]))
            except Exception:
                payload = None
            if payload:
                t = vmess_twin(payload, domain)
                if t:
                    twin = "vmess://" + b64e(json.dumps(t, ensure_ascii=False))
        elif raw.startswith("vless://"):
            twin = vless_twin(raw, domain)
        if twin:
            out.append(twin)
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- clmi.yaml
NAME_RE = re.compile(r"^- name:\s*(\S.*?)\s*$")


def clash_twin(block, domain):
    """单个 proxies 段的条目 → 隧道版文本；不支持就返回 None。"""
    if "tls: true" in block or "network: ws" not in block:
        return None
    lines = block.splitlines()
    name = None
    for ln in lines:
        m = NAME_RE.match(ln)
        if m:
            name = m.group(1)
            break
    if not name:
        return None
    out = []
    replaced = 0
    in_ws = False
    for ln in lines:
        if NAME_RE.match(ln):
            out.append("- name: %s%s" % (name, SUFFIX))
            continue
        stripped = ln.strip()
        if stripped.startswith("server:"):
            out.append("  server: %s" % domain)
            replaced += 1
            continue
        if stripped.startswith("port:"):
            out.append("  port: 443")
            continue
        if stripped == "tls: false":
            out.append("  tls: true")
            out.append("  skip-cert-verify: false")
            out.append("  servername: %s" % domain)
            continue
        if stripped.startswith("servername:"):
            continue
        if stripped.startswith("ws-opts:"):
            in_ws = True
            out.append(ln)
            continue
        if in_ws and stripped.startswith("Host:"):
            out.append("      Host: %s" % domain)
            in_ws = False
            continue
        out.append(ln)
    if not replaced:
        return None
    return "\n".join(out)


def rewrite_clash(text, domain):
    if "proxies:" not in text:
        return text
    lines = text.splitlines()
    try:
        start = lines.index("proxies:")
    except ValueError:
        return text
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if lines[i] and not lines[i].startswith((" ", "-", "\t")):
            end = i
            break

    # 切出 proxies 段，按 "- name:" 分块
    block = lines[start + 1:end]
    chunks, cur = [], []
    for ln in block:
        if ln.startswith("- ") or ln == "-":
            if cur:
                chunks.append(cur)
            cur = [ln]
        else:
            cur.append(ln)
    if cur:
        chunks.append(cur)
    chunks = [c for c in chunks if any(x.strip() for x in c)]

    kept, twins, twin_names = [], [], []
    for chunk in chunks:
        text_block = "\n".join(chunk)
        m = NAME_RE.match(chunk[0])
        name = m.group(1) if m else ""
        if name.endswith(SUFFIX):
            continue  # 旧隧道节点，丢弃后重建
        kept.append(text_block)
        twin = clash_twin(text_block, domain)
        if twin:
            twins.append(twin)
            twin_names.append(name + SUFFIX)

    if not twins:
        return text

    head = lines[:start + 1]
    tail = lines[end:]
    # 先把旧隧道节点名从各组里清掉
    cleaned_tail = []
    for ln in tail:
        stripped = ln.strip()
        if stripped.startswith("- ") and stripped[2:].strip().endswith(SUFFIX):
            continue
        cleaned_tail.append(ln)
    # 分组里出现的原节点名，紧跟其后补隧道节点名
    final_tail = []
    for ln in cleaned_tail:
        final_tail.append(ln)
        stripped = ln.strip()
        if stripped.startswith("- "):
            ref = stripped[2:].strip()
            if ref in [n for n in twin_names] or ref.endswith(SUFFIX):
                continue
            if ref + SUFFIX in twin_names:
                indent = ln[:len(ln) - len(ln.lstrip())]
                final_tail.append("%s- %s" % (indent, ref + SUFFIX))

    return "\n".join(head + kept + twins + final_tail) + "\n"


# ---------------------------------------------------------------- sbox.json
def rewrite_sbox(text, domain):
    try:
        data = json.loads(text)
    except ValueError:
        return text
    outs = data.get("outbounds")
    if not isinstance(outs, list) or not outs:
        return text
    base = []
    for ob in outs:
        tag = str(ob.get("tag") or "")
        if tag.endswith(SUFFIX):
            continue
        base.append(ob)
    twins = []
    for ob in base:
        if ob.get("type") != "vmess":
            continue
        transport = ob.get("transport") or {}
        if transport.get("type") != "ws":
            continue
        if (ob.get("tls") or {}).get("enabled"):
            continue
        tag = str(ob.get("tag") or "")
        if not tag:
            continue
        twin = json.loads(json.dumps(ob))
        twin["tag"] = tag + SUFFIX
        twin["server"] = domain
        twin["server_port"] = 443
        twin["tls"] = {
            "enabled": True,
            "server_name": domain,
            "insecure": False,
            "utls": {"enabled": True, "fingerprint": "chrome"},
        }
        headers = (transport.get("headers") or {})
        headers["Host"] = [domain]
        twin["transport"] = {"type": "ws", "path": transport.get("path") or "/", "headers": headers}
        twins.append(twin)
    if not twins:
        return text

    new_tags = [t["tag"] for t in twins]
    orig_to_twin = {t["tag"][:-len(SUFFIX)]: t["tag"] for t in twins}
    final = []
    for ob in base:
        # selector / urltest 里补上隧道节点
        members = ob.get("outbounds")
        if isinstance(members, list):
            merged = []
            for name in members:
                if name in merged:
                    continue
                merged.append(name)
                if name in orig_to_twin and orig_to_twin[name] not in merged:
                    merged.append(orig_to_twin[name])
            for t in new_tags:
                if t not in merged:
                    merged.append(t)
            ob = json.loads(json.dumps(ob))
            ob["outbounds"] = merged
        final.append(ob)
    final.extend(twins)
    data["outbounds"] = final
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


# ---------------------------------------------------------------- main
def main():
    if len(sys.argv) != 3:
        sys.stderr.write("用法：subtunnel.py <ags_home> <tunnel_domain>\n")
        return 2
    home, domain = sys.argv[1], sys.argv[2].strip()
    if not re.match(r"^[A-Za-z0-9.-]{1,253}$", domain) or "." not in domain:
        sys.stderr.write("隧道域名不合法：%s\n" % domain)
        return 2
    if not os.path.isdir(home):
        sys.stderr.write("目录不存在：%s\n" % home)
        return 2

    jobs = [
        ("jhsub.txt", rewrite_links),
        ("clmi.yaml", rewrite_clash),
        ("sbox.json", rewrite_sbox),
    ]
    touched = []
    for name, fn in jobs:
        path = os.path.join(home, name)
        src = read_text(path)
        if not src:
            continue
        try:
            out = fn(src, domain)
        except Exception as exc:  # 单个文件失败不影响其余
            sys.stderr.write("%s 处理失败：%s\n" % (name, exc))
            continue
        if out != src:
            write_atomic(path, out)
            touched.append(name)
    if touched:
        sys.stdout.write("订阅已注入隧道节点（%s）：%s\n" % (domain, ", ".join(touched)))
    else:
        sys.stdout.write("订阅无需注入隧道节点（没有可转换的 ws 节点）\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

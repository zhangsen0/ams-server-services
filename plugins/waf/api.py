#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AMS 网站防火墙 —— IP/UA/URL/CC 规则 + 文件防篡改 + 木马查杀。

对标宝塔的「Nginx 防火墙」「网站防篡改」「木马查杀」三个模块：
  * 规则真源 `<confdir>/plugins/waf/sites/<site>.json`；
  * 生效方式：生成 nginx include 片段 `<confdir>/plugins/waf/sites/<site>.conf`，
    由 site 插件渲染 vhost 时 `include` 进去（改了规则要先在站点页保存一次，
    或者点这里的「应用」，它会同时 reload nginx）；
  * CC 限流需要 http 级 limit_req_zone：写到探测到的 conf.d 下的 ams-waf.conf，
    探测不到就只上 IP/UA/URL 规则并明确告警，不假装生效；
  * 防篡改 = sha256 基线快照 + 差异比对；木马查杀 = 特征正则扫描（都是本地文件活，
    不依赖 nginx）。

安全边界：所有进入 nginx 配置的值都先过白名单校验（IP 走 ipaddress，UA/URL 只允许
安全字符），避免把用户输入拼进配置造成指令注入。
"""

import hashlib
import ipaddress
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "_shared"))
from ams_api import Ams, AmsError  # noqa: E402

a = Ams("waf")

WAF = os.path.join(a.conf_dir, "plugins", "waf")
SITE_DIR = os.path.join(WAF, "sites")
TAMPER = os.path.join(WAF, "tamper")

SITE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
UA_RE = re.compile(r"^[A-Za-z0-9 _\-|().\[\]+*?^$\\,/:@#]{1,200}$")
URL_RE = re.compile(r"^[A-Za-z0-9 _\-|().\[\]+*?^$\\=/%&,:@#.]{1,200}$")
SCAN_EXT = (".php", ".phtml", ".php5", ".jsp", ".jspx", ".html", ".htm", ".js")
SCAN_MAX_BYTES = 2 * 1024 * 1024
SCAN_MAX_FILES = 5000

SIGS = [
    ("PHP 一句话", re.compile(rb"eval\s*\(\s*\$_(POST|GET|REQUEST|COOKIE|SERVER)")),
    ("base64 一句话", re.compile(rb"eval\s*\(\s*base64_decode")),
    ("assert 后门", re.compile(rb"assert\s*\(\s*\$_(POST|GET|REQUEST|COOKIE)")),
    ("preg_replace /e", re.compile(rb"preg_replace\s*\([^;]{0,200}/e")),
    ("压缩混淆后门", re.compile(rb"gzinflate\s*\(\s*base64_decode")),
    ("命令执行后门", re.compile(rb"(system|passthru|shell_exec|popen|exec)\s*\(\s*\$_(POST|GET|REQUEST|COOKIE)")),
    ("变量函数后门", re.compile(rb"\$\{\s*[\"']?_")),
    ("JSP 后门", re.compile(rb"Runtime\.getRuntime\(\)\.exec")),
    ("隐蔽 eval", re.compile(rb"@\s*eval\s*\(")),
    ("文件管理器木马", re.compile(rb"\$_(POST|GET)\s*\[\s*[\"'](cmd|command|shell)[\"']\s*\]")),
]

DEFAULTS = {
    "ip_black": "", "ip_white": "", "ua_black": "", "url_black": "",
    "cc_on": False, "cc_rate": 20, "cc_burst": 40,
    "body_limit_mb": 0, "deny_methods": "", "enabled": True,
}


# ------------------------------------------------------------------ 站点
def site_names():
    """站点清单：优先 site 插件的真源，其次扫 vhost 目录里的 server_name。"""
    names = []
    src = os.path.join(a.conf_dir, "plugins", "site", "sites.json")
    try:
        with open(src, encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            names = sorted(data.keys())
        elif isinstance(data, list):
            names = sorted(str(x.get("name")) for x in data if isinstance(x, dict) and x.get("name"))
    except (OSError, ValueError):
        pass
    if names:
        return names
    for cand in ("/www/server/panel/vhost/nginx", "/etc/nginx/conf.d", "/etc/nginx/sites-enabled"):
        try:
            for fn in os.listdir(cand):
                if fn.endswith(".conf"):
                    names.append(fn[:-5].replace("ams-", ""))
        except OSError:
            continue
    return sorted(set(n for n in names if SITE_RE.match(n)))


def site_json(name):
    return os.path.join(SITE_DIR, name + ".json")


def site_conf(name):
    return os.path.join(SITE_DIR, name + ".conf")


def load_rules(name):
    if not SITE_RE.match(name or ""):
        raise AmsError("非法站点名")
    data = dict(DEFAULTS)
    try:
        with open(site_json(name), encoding="utf-8") as fh:
            data.update(json.load(fh) or {})
    except (OSError, ValueError):
        pass
    data["name"] = name
    return data


def save_rules(name, data):
    a.mkdir(SITE_DIR, 0o755)
    path = site_json(name)
    tmp = path + ".part"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def split_lines(raw):
    return [x.strip() for x in re.split(r"[\s,;]+", str(raw or "")) if x.strip()]


def check_ips(raw, label):
    out = []
    for item in split_lines(raw):
        try:
            net = ipaddress.ip_network(item, strict=False)
        except ValueError:
            raise AmsError("%s 里有非法 IP/CIDR：%s" % (label, item))
        out.append(str(net))
    return out


def check_patterns(raw, regex, label):
    out = []
    for item in split_lines(raw):
        if not regex.match(item):
            raise AmsError("%s 里有非法字符：%s（只允许字母数字和 _ - | ( ) . [ ] + * ? ^ $ \\ = / %% & , : @ #）" % (label, item))
        out.append(item)
    return out


# ------------------------------------------------------------------ nginx
def nginx_bin():
    return os.environ.get("AMS_WAF_NGINX_BIN") or a.which("nginx")


def conf_path():
    env = os.environ.get("AMS_WAF_NGINX_CONF")
    if env:
        return env
    for cand in ("/www/server/nginx/conf/nginx.conf", "/etc/nginx/nginx.conf",
                 "/usr/local/nginx/conf/nginx.conf"):
        if os.path.isfile(cand):
            return cand
    return ""


def http_include_dir():
    """找 nginx.conf 的 **http 块内** `include <dir>/*.conf;`，返回可写目录。

    必须区分 http / stream 两个上下文：宝塔的 stream 块也 include 一个 */tcp/*.conf，
    把 limit_req_zone 写进去会直接让 nginx reload 失败（整站挂）。所以：
      * 只在块栈正好是 ["http"] 时采集；
      * 目录名必须以 .d 结尾（conf.d 这类约定），且路径里不能有 tcp/stream 段。
    """
    path = conf_path()
    if not path:
        return ""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return ""
    stack = []
    candidates = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        hit = re.match(r"include\s+(\S+)/(\*)\.conf\s*;", line)
        if hit and stack == ["http"]:
            candidates.append(hit.group(1))
        last = ""
        for tok in re.findall(r"[{}]|[A-Za-z_][A-Za-z0-9_]*", line):
            if tok == "{":
                stack.append(last or "<anon>")
            elif tok == "}":
                if stack:
                    stack.pop()
            else:
                last = tok
    for d in candidates:
        base = os.path.basename(d.rstrip("/"))
        low = d.lower()
        if "/tcp/" in low or "/stream/" in low or "stream" in base:
            continue
        if not (base.endswith(".d") or base == "conf.d"):
            continue
        if os.path.isdir(d) and os.access(d, os.W_OK):
            return d
    return ""


def render_rules(r):
    """把规则渲染成 server 级 nginx 片段。所有值都已白名单校验过。"""
    L = ["# AMS WAF · 站点 %s · %s" % (r["name"], time.strftime("%Y-%m-%d %H:%M:%S"))]
    black = check_ips(r.get("ip_black"), "IP 黑名单")
    white = check_ips(r.get("ip_white"), "IP 白名单")
    if white:
        L.append("# 白名单（先放行，不再受后续规则限制）")
        for ip in white:
            L.append("allow %s;" % ip)
    if black:
        L.append("# 黑名单")
        for ip in black:
            L.append("deny %s;" % ip)
    uas = check_patterns(r.get("ua_black"), UA_RE, "UA 黑名单")
    if uas:
        L.append("if ($http_user_agent ~* \"(%s)\") { return 403; }" % "|".join(uas))
    urls = check_patterns(r.get("url_black"), URL_RE, "URL 黑名单")
    if urls:
        L.append("if ($request_uri ~* \"(%s)\") { return 444; }" % "|".join(urls))
    methods = check_patterns(r.get("deny_methods"), URL_RE, "方法黑名单")
    if methods:
        L.append("if ($request_method ~* \"^(%s)$\") { return 405; }" % "|".join(m.upper() for m in methods))
    limit = int(r.get("body_limit_mb") or 0)
    if limit > 0:
        L.append("client_max_body_size %dm;" % limit)
    if r.get("cc_on"):
        rate = max(1, min(int(r.get("cc_rate") or 20), 1000))
        burst = max(0, min(int(r.get("cc_burst") or 40), 5000))
        L.append("# CC 限流（zone 在 ams-waf.conf，需 http 上下文）")
        L.append("limit_req zone=ams_cc_%s burst=%d nodelay;" % (r["name"], burst))
        L.append("limit_req_status 429;")
        L.append("limit_conn ams_conn_%s 32;" % r["name"])
    L.append("")
    return "\n".join(L)


def render_http_zones(sites):
    L = ["# AMS WAF 全局 zone —— 由面板生成，改这里会被覆盖"]
    for name, r in sites:
        if not r.get("cc_on"):
            continue
        rate = max(1, min(int(r.get("cc_rate") or 20), 1000))
        L.append("limit_req_zone $binary_remote_addr zone=ams_cc_%s:10m rate=%dr/s;" % (name, rate))
        L.append("limit_conn_zone $binary_remote_addr zone=ams_conn_%s:10m;" % name)
    L.append("")
    return "\n".join(L)


def nginx_test():
    binp = nginx_bin()
    if not binp:
        return {"ok": False, "msg": "没找到 nginx 可执行文件"}
    conf = conf_path()
    argv = [binp, "-t"]
    if os.environ.get("AMS_WAF_NGINX_CONF"):
        argv += ["-c", conf]
    res = a.run(argv, timeout=60)
    return {"ok": res.ok, "msg": (res.text() or "").strip()[-800:]}


def nginx_reload():
    binp = nginx_bin()
    if not binp:
        raise AmsError("没找到 nginx")
    argv = [binp, "-s", "reload"]
    if os.environ.get("AMS_WAF_NGINX_CONF"):
        argv += ["-c", conf_path()]
    res = a.run(argv, timeout=60)
    if not res.ok:
        raise AmsError("nginx reload 失败：" + (res.first_line() or "看 nginx 错误日志"))
    return True


# ------------------------------------------------------------------ 端点
def ep_status(payload):
    names = site_names()
    rows = []
    for name in names:
        r = load_rules(name)
        rows.append({"name": name, "enabled": bool(r.get("enabled")),
                     "applied": os.path.isfile(site_conf(name)),
                     "rules": sum(1 for k in ("ip_black", "ip_white", "ua_black", "url_black", "deny_methods")
                                  if split_lines(r.get(k))),
                     "cc": bool(r.get("cc_on"))})
    return {"ok": True, "sites": rows, "total": len(rows),
            "nginx": bool(nginx_bin()), "conf": conf_path(), "http_dir": http_include_dir(),
            "warn": "" if nginx_bin() else "没装 nginx：规则能存，但不会生效（先装 nginx/site 插件）"}


def ep_get(payload):
    name = str(payload.get("site") or "")
    r = load_rules(name)
    return {"ok": True, "rules": r, "applied": os.path.isfile(site_conf(name)),
            "preview": render_rules(r) if os.path.isfile(site_conf(name)) else ""}


def ep_save(payload):
    a.need_root()
    name = str(payload.get("site") or "")
    if not SITE_RE.match(name):
        raise AmsError("非法站点名")
    if name not in site_names():
        # 允许给还没在 site 插件里建的站点预配置？不：拒绝，避免拼出没人 include 的片段
        raise AmsError("没有这个站点：%s（先在「网站」里创建）" % name)
    cur = load_rules(name)
    for key in ("ip_black", "ip_white", "ua_black", "url_black", "deny_methods"):
        if key in payload:
            cur[key] = str(payload.get(key) or "")[:4000]
    for key in ("cc_rate", "cc_burst", "body_limit_mb"):
        if key in payload:
            try:
                cur[key] = max(0, int(payload.get(key) or 0))
            except (TypeError, ValueError):
                raise AmsError("%s 必须是数字" % key)
    for key in ("cc_on", "enabled"):
        if key in payload:
            cur[key] = bool(payload.get(key))
    cur.pop("name", None)
    check_ips(cur["ip_black"], "IP 黑名单")
    check_ips(cur["ip_white"], "IP 白名单")
    check_patterns(cur["ua_black"], UA_RE, "UA 黑名单")
    check_patterns(cur["url_black"], URL_RE, "URL 黑名单")
    check_patterns(cur["deny_methods"], URL_RE, "方法黑名单")
    save_rules(name, cur)
    return {"ok": True, "site": name, "msg": "规则已保存；点「应用」写入 nginx 并重载"}


def ep_apply(payload):
    a.need_root()
    name = str(payload.get("site") or "")
    if name and not SITE_RE.match(name):
        raise AmsError("非法站点名")
    targets = [name] if name else [n for n in site_names() if load_rules(n).get("enabled")]
    a.mkdir(SITE_DIR, 0o755)
    applied, warns = [], []
    for site in targets:
        r = load_rules(site)
        path = site_conf(site)
        if not r.get("enabled"):
            try:
                os.unlink(path)
            except OSError:
                pass
            continue
        body = render_rules(r)
        tmp = path + ".part"
        a.write_text(tmp, body, 0o644)
        os.replace(tmp, path)
        applied.append(site)
        if r.get("cc_on") and not http_include_dir():
            warns.append("%s 开了 CC 限流，但没找到可写的 http 级 include 目录，"
                         "limit_req_zone 未生成（IP/UA/URL 规则不受影响）" % site)
    zones_dir = http_include_dir()
    if zones_dir:
        zones = [(s, load_rules(s)) for s in targets]
        a.write_text(os.path.join(zones_dir, "ams-waf.conf"), render_http_zones(zones), 0o644)
    test = nginx_test()
    if not test["ok"]:
        raise AmsError("nginx -t 未通过，已保留配置但不重载：%s" % test["msg"])
    reloaded = False
    if applied and nginx_bin():
        nginx_reload()
        reloaded = True
    return {"ok": True, "applied": applied, "reloaded": reloaded, "warns": warns,
            "test": test["msg"] or "nginx -t ok"}


def ep_tamper_baseline(payload):
    a.need_root()
    name = str(payload.get("site") or "")
    root = str(payload.get("root") or "").strip()
    if not root:
        raise AmsError("需要站点根目录")
    if not root.startswith("/") or not os.path.isdir(root):
        raise AmsError("站点根目录不存在：%s" % root)
    a.mkdir(TAMPER, 0o700)
    files = {}
    count = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in (".git", "node_modules", "vendor")]
        for fn in filenames:
            if count >= 20000:
                break
            full = os.path.join(dirpath, fn)
            if os.path.islink(full):
                continue
            try:
                st = os.stat(full)
                if st.st_size > 8 * 1024 * 1024:
                    continue
                with open(full, "rb") as fh:
                    digest = hashlib.sha256(fh.read()).hexdigest()
            except OSError:
                continue
            files[os.path.relpath(full, root)] = [digest, st.st_size, int(st.st_mtime)]
            count += 1
    data = {"site": name or os.path.basename(root), "root": root,
            "created": time.strftime("%Y-%m-%d %H:%M:%S"), "files": files}
    a.write_text(os.path.join(TAMPER, (name or "root") + ".json"),
                 json.dumps(data, ensure_ascii=False), 0o600)
    return {"ok": True, "files": len(files), "site": data["site"], "root": root}


def ep_tamper_check(payload):
    name = str(payload.get("site") or "")
    path = os.path.join(TAMPER, (name or "root") + ".json")
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        raise AmsError("还没有基线：先「建立基线」")
    root = data["root"]
    old = data.get("files") or {}
    changed, added, removed = [], [], []
    seen = set()
    for rel in old:
        full = os.path.join(root, rel)
        seen.add(rel)
        try:
            with open(full, "rb") as fh:
                digest = hashlib.sha256(fh.read()).hexdigest()
        except OSError:
            removed.append(rel)
            continue
        if digest != old[rel][0]:
            changed.append(rel)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in (".git", "node_modules", "vendor")]
        for fn in filenames:
            rel = os.path.relpath(os.path.join(dirpath, fn), root)
            if rel not in seen and not os.path.islink(os.path.join(dirpath, fn)):
                added.append(rel)
    return {"ok": True, "site": data["site"], "baseline": data["created"],
            "changed": sorted(changed)[:500], "added": sorted(added)[:500],
            "removed": sorted(removed)[:500],
            "counts": {"changed": len(changed), "added": len(added), "removed": len(removed)}}


def ep_malware_scan(payload):
    root = str(payload.get("root") or "").strip()
    if not root.startswith("/") or not os.path.isdir(root):
        raise AmsError("扫描目录不存在：%s" % (root or "（空）"))
    max_files = max(1, min(int(payload.get("max_files") or SCAN_MAX_FILES), 50000))
    hits = []
    scanned = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in (".git", "node_modules", "vendor")]
        for fn in filenames:
            if scanned >= max_files or len(hits) >= 200:
                break
            if not fn.lower().endswith(SCAN_EXT):
                continue
            full = os.path.join(dirpath, fn)
            try:
                if os.path.islink(full) or os.path.getsize(full) > SCAN_MAX_BYTES:
                    continue
                with open(full, "rb") as fh:
                    blob = fh.read()
            except OSError:
                continue
            scanned += 1
            for label, rgx in SIGS:
                m = rgx.search(blob)
                if not m:
                    continue
                line = blob[:m.start()].count(b"\n") + 1
                hits.append({"file": full, "line": line, "sig": label,
                             "snippet": blob[max(0, m.start() - 30):m.start() + 60].decode("utf-8", "replace")})
                break
    return {"ok": True, "root": root, "scanned": scanned, "hits": hits,
            "sigs": len(SIGS), "warn": "" if scanned else "没扫到可扫描的文件（只扫 php/jsp/html/js）"}


def ep_logs(payload):
    name = str(payload.get("site") or "")
    if not SITE_RE.match(name):
        raise AmsError("非法站点名")
    for cand in ("/www/wwwlogs/%s.access.log" % name, "/var/log/nginx/%s.access.log" % name,
                 "/www/wwwlogs/%s.log" % name):
        if os.path.isfile(cand):
            text = a.tail(cand, 400)
            blocked = [ln for ln in text.splitlines() if re.search(r'" (403|405|429|444) ', ln)]
            return {"ok": True, "path": cand, "blocked": len(blocked),
                    "recent": blocked[-50:], "text": ""}
    return {"ok": True, "path": "", "blocked": 0, "recent": [],
            "msg": "没找到站点访问日志（站点可能还没跑起来）"}


def ep_disable(payload):
    a.need_root()
    name = str(payload.get("site") or "")
    if not SITE_RE.match(name):
        raise AmsError("非法站点名")
    cur = load_rules(name)
    cur["enabled"] = False
    save_rules(name, cur)
    try:
        os.unlink(site_conf(name))
    except OSError:
        pass
    return {"ok": True, "site": name, "msg": "已停用该站 WAF（片段已删，nginx 重载后生效）"}


ROUTES = {
    "status": ep_status, "get": ep_get, "save": ep_save, "apply": ep_apply,
    "disable": ep_disable, "logs": ep_logs,
    "tamper_baseline": ep_tamper_baseline, "tamper_check": ep_tamper_check,
    "malware_scan": ep_malware_scan,
}

if __name__ == "__main__":
    sys.exit(a.main(ROUTES))

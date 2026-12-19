#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AMS 网站插件后端 —— nginx 站点体系（对标宝塔「网站」页）。

真源：<confdir>/plugins/sites/<name>.json
落地：<vhost>/ams-<name>.conf （由站点 JSON 生成，手改会被下次保存覆盖）
生成 → nginx -t → 失败自动回滚 → reload，绝不让面板把 nginx 配挂。

站点类型：php（fastcgi 到 php-fpm）/ static / proxy（反代，含 WebSocket）/ redirect。
附加能力：多域名、伪静态模板、SSL（上传证书 + Let's Encrypt）、强制 HTTPS、HSTS、
防盗链、目录保护、限速、访问/错误日志、启停、删除。
"""

import json
import os
import re
import shutil
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "_shared"))
from ams_api import Ams, AmsError  # noqa: E402

a = Ams("site")

SITES = os.path.join(a.conf_dir, "plugins", "sites")
CERTS = os.path.join(a.conf_dir, "plugins", "site-certs")
NGLOG = os.path.join(a.log_dir, "nginx")
SITE_ROOT = a.conf("P_SITE_ROOT", "/www/wwwroot")
DOMAIN_RE = re.compile(r"^(?:\*\.)?(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,24}$")
LOCAL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,252}$")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,30}$")

REWRITES = {
    "none": ("不使用", ""),
    "wordpress": ("WordPress", "location / {\n    try_files $uri $uri/ /index.php?$args;\n}"),
    "laravel": ("Laravel / Lumen", "location / {\n    try_files $uri $uri/ /index.php?$query_string;\n}"),
    "thinkphp": ("ThinkPHP", "location / {\n    if (!-e $request_filename) {\n        rewrite ^(.*)$ /index.php?s=$1 last;\n    }\n}"),
    "typecho": ("Typecho", "location / {\n    try_files $uri $uri/ /index.php$is_args$args;\n}"),
    "nextcloud": ("Nextcloud", "location / {\n    try_files $uri $uri/ /index.php$request_uri;\n}"),
    "discuz": ("Discuz", "\n".join([
        r"location / {",
        r"    rewrite ^([^\.]*)/topic-(.+)\.html$ $1/portal.php?mod=topic&topic=$2 last;",
        r"    rewrite ^([^\.]*)/forum-(\w+)-([0-9]+)\.html$ $1/forum.php?mod=forumdisplay&fid=$2&page=$3 last;",
        r"    rewrite ^([^\.]*)/thread-([0-9]+)-([0-9]+)-([0-9]+)\.html$ $1/forum.php?mod=viewthread&tid=$2&extra=page%3D$4&page=$3 last;",
        r"    rewrite ^([^\.]*)/([a-z]+)-([0-9]+)\.html$ $1/$2.php?id=$3 last;",
        r"    if (!-e $request_filename) {",
        r"        rewrite ^/(.*)$ /index.php?$1 last;",
        r"    }",
        r"}",
    ])),
    "single": ("单页应用 SPA", "location / {\n    try_files $uri $uri/ /index.html;\n}"),
}


# ---------------------------------------------------------------- nginx 基础
def nginx_bin():
    fixed = a.conf("P_NGINX_BIN", "")
    if fixed == "none":          # 显式声明「本机没有 nginx」，不再猜路径
        return ""
    for cand in (fixed, "/usr/sbin/nginx", "/www/server/nginx/sbin/nginx"):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return a.which("nginx")


def vhost_dir():
    """找到被 nginx.conf 包含的 vhost 目录（宝塔/apt/源码三种布局都认）。"""
    fixed = a.conf("P_VHOST_DIR", "")
    if fixed:
        return fixed
    conf = "/etc/nginx/nginx.conf"
    if os.path.isfile(conf):
        text = a.read_text(conf, 64 * 1024)
        for d in ("/etc/nginx/conf.d", "/etc/nginx/sites-enabled"):
            if re.search(r"include\s+%s/\*" % re.escape(d), text) and os.path.isdir(d):
                return d
    for d in ("/www/server/nginx/conf/vhost", "/etc/nginx/conf.d", "/etc/nginx/sites-enabled"):
        if os.path.isdir(d):
            return d
    return ""


def nginx_test():
    bin_path = nginx_bin()
    if not bin_path:
        return False, "没找到 nginx 可执行文件"
    res = a.run([bin_path, "-t"], timeout=25)
    return res.code == 0, (res.err or res.out).strip()


def nginx_reload():
    ok, detail = nginx_test()
    if not ok:
        raise AmsError("nginx 配置校验失败，未重载：\n" + detail)
    if os.environ.get("AMS_NGINX_DRY_RELOAD") == "1":   # 测试注入：只校验不碰真 nginx
        return True
    if a.have("systemctl") and os.path.isdir("/run/systemd/system") and os.path.exists("/etc/systemd/system/nginx.service"):
        res = a.run(["systemctl", "reload", "nginx"], timeout=40)
    elif a.have("service") and os.path.exists("/etc/init.d/nginx"):
        res = a.run(["service", "nginx", "reload"], timeout=40)
    else:
        res = a.run([nginx_bin(), "-s", "reload"], timeout=30)
    if not res.ok:
        raise AmsError("reload 失败：" + (res.err or res.out).strip()[:400])
    return True


# ---------------------------------------------------------------- 站点读写
def site_file(name):
    if not NAME_RE.match(str(name or "")):
        raise AmsError("站点名不合法（小写字母/数字/_/-，1-31 位）")
    return os.path.join(SITES, name + ".json")


def load_site(name):
    path = site_file(name)
    if not os.path.isfile(path):
        raise AmsError("站点不存在：" + str(name))
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise AmsError("站点配置损坏：%s" % exc)
    return normalise(data)


def all_sites():
    out = []
    if not os.path.isdir(SITES):
        return out
    for fn in sorted(os.listdir(SITES)):
        if not fn.endswith(".json"):
            continue
        try:
            out.append(load_site(fn[:-5]))
        except AmsError:
            continue
    return out


def normalise(raw):
    """把前端/历史数据收敛成固定结构，缺省值一次补齐（模板里就不用层层 get）。"""
    s = dict(raw or {})
    s["name"] = str(s.get("name") or "")
    doms = s.get("domains") or []
    if isinstance(doms, str):
        doms = re.split(r"[\s,]+", doms)
    s["domains"] = [d.strip().lower() for d in doms if str(d).strip()]
    s["type"] = s.get("type") if s.get("type") in ("php", "static", "proxy", "redirect") else "php"
    s["root"] = str(s.get("root") or os.path.join(SITE_ROOT, s["name"]))
    s["index"] = str(s.get("index") or "index.html index.htm index.php")
    s["listen"] = int(s.get("listen") or 80)
    s["php"] = str(s.get("php") or "")
    s["rewrite"] = s.get("rewrite") if s.get("rewrite") in REWRITES else "none"
    s["rewrite_custom"] = str(s.get("rewrite_custom") or "")
    s["proxy"] = dict(s.get("proxy") or {})
    s["proxy"]["target"] = str(s["proxy"].get("target") or "")
    s["proxy"]["ws"] = bool(s["proxy"].get("ws"))
    s["redirect"] = dict(s.get("redirect") or {})
    s["redirect"]["target"] = str(s["redirect"].get("target") or "")
    s["redirect"]["code"] = int(s["redirect"].get("code") or 301)
    ssl = dict(s.get("ssl") or {})
    s["ssl"] = {
        "enabled": bool(ssl.get("enabled")),
        "cert": str(ssl.get("cert") or ""),
        "key": str(ssl.get("key") or ""),
        "force": bool(ssl.get("force")),
        "hsts": bool(ssl.get("hsts")),
        "issuer": str(ssl.get("issuer") or ""),
    }
    s["gzip"] = bool(s.get("gzip", True))
    s["limit_rate"] = int(s.get("limit_rate") or 0)
    s["hotlink"] = {"enabled": bool((s.get("hotlink") or {}).get("enabled")),
                    "allow": str((s.get("hotlink") or {}).get("allow") or ""),
                    "ext": str((s.get("hotlink") or {}).get("ext") or "jpg,jpeg,png,gif,webp,mp4,mp3")}
    dirs = s.get("deny_dirs") or []
    if isinstance(dirs, str):
        dirs = re.split(r"[\s,]+", dirs)
    s["deny_dirs"] = [d.strip().strip("/") for d in dirs if str(d).strip().strip("/")]
    s["remark"] = str(s.get("remark") or "")
    s["enabled"] = bool(s.get("enabled", True))
    s["created"] = int(s.get("created") or 0)
    s["updated"] = int(s.get("updated") or 0)
    return s


def save_site(site):
    a.mkdir(SITES, 0o700)
    site["updated"] = int(time.time())
    if not site.get("created"):
        site["created"] = site["updated"]
    path = site_file(site["name"])
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(site, fh, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return site


def conf_path(name, enabled=True):
    d = vhost_dir()
    if not d:
        raise AmsError("没找到 nginx 的 vhost 目录：先装 nginx（软件商店 → Nginx），"
                       "或到「参数」里指定 vhost 目录")
    a.mkdir(d)
    return os.path.join(d, "ams-%s.conf%s" % (name, "" if enabled else ".disabled"))


# ---------------------------------------------------------------- 生成配置
def render(site):
    name = site["name"]
    sn = " ".join(site["domains"]) or "_"
    ssl = site["ssl"]
    ssl_on = bool(ssl["enabled"] and ssl["cert"] and ssl["key"])
    port = site["listen"] or 80
    logdir = NGLOG
    acc = os.path.join(logdir, name + ".access.log")
    err = os.path.join(logdir, name + ".error.log")
    L = []
    add = L.append
    add("# AMS 站点 %s —— 由面板生成，改这里会在下次保存时被覆盖" % name)
    add("# type=%s root=%s update=%s" % (site["type"], site["root"], time.strftime("%Y-%m-%d %H:%M:%S")))

    if ssl_on:
        add("server {")
        add("    listen %d ssl http2;" % (443 if port == 80 else port))
        add("    listen [::]:%d ssl http2;" % (443 if port == 80 else port))
        add("    server_name %s;" % sn)
        add("    ssl_certificate %s;" % ssl["cert"])
        add("    ssl_certificate_key %s;" % ssl["key"])
        add("    ssl_protocols TLSv1.2 TLSv1.3;")
        add("    ssl_ciphers ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384:ECDHE-ECDSA-CHACHA20-POLY1305:ECDHE-RSA-CHACHA20-POLY1305;")
        add("    ssl_prefer_server_ciphers on;")
        add("    ssl_session_cache shared:AMS_SSL:10m;")
        add("    ssl_session_timeout 10m;")
        if ssl["hsts"]:
            add('    add_header Strict-Transport-Security "max-age=31536000" always;')
        add("")
    else:
        add("server {")
        add("    listen %d;" % port)
        add("    listen [::]:%d;" % port)
        add("    server_name %s;" % sn)
        add("")

    if ssl_on and ssl["force"]:
        add("    # 强制 HTTPS")
        add("    if ($scheme = http) {")
        add("        return 301 https://$host$request_uri;")
        add("    }")
        add("")

    if site["type"] == "redirect" and site["redirect"]["target"]:
        add("    return %d %s$request_uri;" % (site["redirect"]["code"], site["redirect"]["target"]))
        add("}")
        add("")
        return "\n".join(L)

    add("    root %s;" % site["root"])
    add("    index %s;" % site["index"])
    add("    access_log %s;" % acc)
    add("    error_log %s;" % err)
    waf_snip = os.path.join(a.conf_dir, "plugins", "waf", "sites", name + ".conf")
    if os.path.isfile(waf_snip):
        add("    include %s;   # AMS WAF 规则（waf 插件生成）" % waf_snip)
    add("")
    if site["gzip"]:
        add("    gzip on;")
        add("    gzip_min_length 1k;")
        add("    gzip_comp_level 5;")
        add("    gzip_types text/plain text/css text/javascript application/javascript application/json application/xml image/svg+xml;")
        add("")
    add("    # 禁止访问隐藏文件（.git/.env 等），保留 ACME 校验")
    add(r"    location ~ /\.(?!well-known/) { deny all; }")
    add("")
    for d in site["deny_dirs"]:
        if re.search(r"[^A-Za-z0-9._-]", d):
            continue
        add('    location ^~ /%s/ { deny all; }' % d)
    if site["deny_dirs"]:
        add("")
    if site["limit_rate"] > 0:
        add("    limit_rate %dk;" % site["limit_rate"])
        add("")
    if site["hotlink"]["enabled"]:
        allow = " ".join("*.%s" % re.sub(r"^\*?\.?", "", d.strip())
                         for d in re.split(r"[\s,]+", site["hotlink"]["allow"]) if d.strip())
        ext = "|".join(re.escape(e) for e in re.split(r"[\s,]+", site["hotlink"]["ext"]) if e.strip())
        add("    # 防盗链")
        add("    location ~* \\.(%s)$ {" % (ext or "jpg|png"))
        add("        valid_referers none blocked server_names %s;" % allow)
        add("        if ($invalid_referer) { return 403; }")
        add("        expires 7d;")
        add("    }")
        add("")

    rewrite = site["rewrite_custom"] if site["rewrite"] == "custom" else REWRITES[site["rewrite"]][1]
    if site["rewrite"] == "custom":
        rewrite = sanitize_rewrite(rewrite)
    if rewrite:
        add("    # 伪静态（%s）" % site["rewrite"])
        for line in rewrite.splitlines():
            add("    " + line.rstrip())
        add("")

    if site["type"] == "proxy":
        target = site["proxy"]["target"]
        if not target:
            raise AmsError("反向代理站点必须填后端地址，例如 http://127.0.0.1:8080")
        add("    location / {")
        add("        proxy_pass %s;" % target)
        add("        proxy_http_version 1.1;")
        add("        proxy_set_header Host $host;")
        add("        proxy_set_header X-Real-IP $remote_addr;")
        add("        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;")
        add("        proxy_set_header X-Forwarded-Proto $scheme;")
        if site["proxy"]["ws"]:
            add("        # WebSocket")
            add("        proxy_set_header Upgrade $http_upgrade;")
            add('        proxy_set_header Connection "upgrade";')
        add("        proxy_read_timeout 3600s;")
        add("        proxy_send_timeout 3600s;")
        add("        client_max_body_size 512m;")
        add("    }")
    elif site["type"] == "php":
        sock = php_sock(site["php"])
        add("    location ~ [^/]\\.php(/|$) {")
        add("        fastcgi_split_path_info ^(.+?\\.php)(/.*)$;")
        add("        set $path_info $fastcgi_path_info;")
        add("        fastcgi_param PATH_INFO $path_info;")
        add("        fastcgi_param SCRIPT_FILENAME $document_root$fastcgi_script_name;")
        add("        fastcgi_param DOCUMENT_ROOT $document_root;")
        add("        fastcgi_index index.php;")
        add("        include fastcgi_params;")
        add("        fastcgi_pass unix:%s;" % sock)
        add("        fastcgi_read_timeout 300s;")
        add("    }")
    else:
        add("    location / {")
        add("        try_files $uri $uri/ =404;")
        add("    }")
    add("}")
    add("")

    if ssl_on and ssl["force"]:
        L.append("server {")
        L.append("    listen %d;" % port)
        L.append("    listen [::]:%d;" % port)
        L.append("    server_name %s;" % sn)
        L.append("    return 301 https://$host$request_uri;")
        L.append("}")
        L.append("")
    return "\n".join(L)


def sanitize_rewrite(text):
    """自定义伪静态只允许 http 上下文里的普通指令块，挡住逃逸 server 的写法。"""
    text = str(text or "").replace("\r\n", "\n")
    if len(text) > 8192:
        raise AmsError("伪静态规则太长（上限 8KB）")
    depth = 0
    for line in text.splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#"):
            continue
        if re.search(r"\b(include|load_module|proxy_pass\s+https?://[^\s]*@|auth_pam)\b", raw):
            raise AmsError("伪静态里不允许出现 %s" % raw.split()[0])
        depth += raw.count("{") - raw.count("}")
        if depth < 0:
            raise AmsError("伪静态花括号不配对")
    if depth != 0:
        raise AmsError("伪静态花括号不配对")
    return text


def php_sock(ver):
    """选一个 php-fpm socket：站点指定的版本优先，否则挑本机最新的。"""
    cands = []
    envdir = os.environ.get("AMS_PHP_RUN_DIR")
    roots = (envdir,) if envdir else ("/run/php", "/var/run/php", "/tmp")
    for root in roots:
        if not os.path.isdir(root):
            continue
        for fn in os.listdir(root):
            if fn.startswith("php") and fn.endswith("-fpm.sock"):
                cands.append(os.path.join(root, fn))
    if ver:
        for path in cands:
            if ("php%s-fpm.sock" % ver) in path:
                return path
        guess = "/run/php/php%s-fpm.sock" % ver
        if not os.path.exists(guess):
            raise AmsError("找不到 PHP %s 的 php-fpm socket（先到「PHP」页安装该版本）" % ver)
        return guess
    if cands:
        return sorted(cands)[-1]
    raise AmsError("本机没有 php-fpm socket：先到「PHP」页安装 PHP 并启动 php-fpm，"
                   "或把站点类型改成「静态」")


def apply_site(site, reload=True):
    """写 conf → nginx -t → 失败回滚。返回写出的路径。"""
    text = render(site)
    a.mkdir(NGLOG)
    target = conf_path(site["name"], site["enabled"])
    backup = None
    if os.path.isfile(target):
        backup = a.read_text(target, 512 * 1024)
    a.write_text(target, text, 0o644)
    if reload:
        ok, detail = nginx_test()
        if not ok:
            if backup is not None:
                a.write_text(target, backup, 0o644)
            else:
                try:
                    os.remove(target)
                except OSError:
                    pass
            raise AmsError("配置校验失败，已回滚：\n" + detail[:1200])
        nginx_reload()
    return target


def drop_conf(name):
    for path in (conf_path(name, True), conf_path(name, False)):
        try:
            os.remove(path)
        except OSError:
            pass


def cert_expiry(path):
    if not path or not os.path.isfile(path):
        return {}
    res = a.run(["openssl", "x509", "-in", path, "-noout", "-subject", "-enddate", "-issuer"], timeout=10)
    info = {}
    for line in res.out.splitlines():
        if line.startswith("notAfter="):
            info["not_after"] = line.split("=", 1)[1].strip()
        elif line.startswith("subject="):
            info["subject"] = line.split("=", 1)[1].strip()
        elif line.startswith("issuer="):
            info["issuer"] = line.split("=", 1)[1].strip()
    return info


# ---------------------------------------------------------------- 端点
def ep_nginx(_p):
    bin_path = nginx_bin()
    vd = vhost_dir()
    ok, detail = (False, "nginx 未安装")
    if bin_path:
        ok, detail = nginx_test()
    ver = ""
    if bin_path:
        res = a.run([bin_path, "-v"], timeout=10)
        ver = (res.err or res.out).strip()
    warn = a.mem_hint(200, "nginx")
    return {
        "installed": bool(bin_path),
        "bin": bin_path,
        "version": ver,
        "vhost_dir": vd,
        "site_root": SITE_ROOT,
        "test_ok": ok,
        "test_detail": detail,
        "mem_total_mb": a.mem_total_mb(),
        "warn": warn,
        "rewrites": [{"value": k, "label": v[0]} for k, v in REWRITES.items()],
    }


def ep_list(_p):
    rows = []
    for s in all_sites():
        item = {
            "name": s["name"],
            "domains": s["domains"],
            "type": s["type"],
            "root": s["root"],
            "listen": s["listen"],
            "php": s["php"],
            "enabled": s["enabled"],
            "ssl": s["ssl"]["enabled"],
            "ssl_force": s["ssl"]["force"],
            "remark": s["remark"],
            "updated": s["updated"],
            "rewrite": s["rewrite"],
        }
        if s["type"] == "proxy":
            item["target"] = s["proxy"]["target"]
        if s["type"] == "redirect":
            item["target"] = s["redirect"]["target"]
        rows.append(item)
    return {"items": rows, "total": len(rows), "vhost_dir": vhost_dir()}


def ep_get(p):
    s = load_site(p.get("name"))
    out = dict(s)
    try:
        out["conf"] = render(s)
    except AmsError as exc:
        out["conf"] = "# 生成失败：%s" % exc
    out["conf_path"] = (conf_path(s["name"], True) if vhost_dir() else "")
    if s["ssl"]["enabled"]:
        out["cert_info"] = cert_expiry(s["ssl"]["cert"])
    return out


def ep_save(p):
    a.need_root()
    name = str(p.get("name") or "").strip().lower()
    if not NAME_RE.match(name):
        raise AmsError("站点名只能用小写字母、数字、下划线、减号（1-31 位）")
    old = None
    try:
        old = load_site(name)
    except AmsError:
        old = None

    site = normalise(p)
    site["name"] = name
    if old:
        site["created"] = old["created"]
    if not site["domains"]:
        raise AmsError("至少要绑定一个域名")
    for d in site["domains"]:
        if not (DOMAIN_RE.match(d) or LOCAL_RE.match(d)):
            raise AmsError("域名不合法：" + d)
    if site["listen"] < 1 or site["listen"] > 65535:
        raise AmsError("监听端口不合法")
    if site["type"] in ("php", "static") or site["type"] == "proxy":
        if not os.path.isdir(site["root"]) and site["type"] != "proxy":
            if p.get("create_root"):
                a.mkdir(site["root"])
            else:
                raise AmsError("网站根目录不存在：%s（勾选「创建目录」可以自动建）" % site["root"])
    tgt = site["proxy"]["target"] or site["redirect"]["target"]
    if site["type"] in ("proxy", "redirect"):
        if not re.match(r"^https?://[A-Za-z0-9._:\-\[\]/@%~]+$", tgt):
            raise AmsError("目标地址必须是 http(s):// 开头的合法 URL")
    if site["ssl"]["enabled"]:
        if not (site["ssl"]["cert"] and os.path.isfile(site["ssl"]["cert"])):
            raise AmsError("证书文件不存在：" + site["ssl"]["cert"])
        if not (site["ssl"]["key"] and os.path.isfile(site["ssl"]["key"])):
            raise AmsError("私钥文件不存在：" + site["ssl"]["key"])

    site = save_site(site)
    # 端口/启用状态变了要把旧 conf 清掉，避免同域名两份 server 抢
    drop_conf(name)
    path = apply_site(site)
    return {"ok": True, "name": name, "conf_path": path, "site": site}


def ep_toggle(p):
    a.need_root()
    s = load_site(p.get("name"))
    want = bool(p.get("enabled", True))
    s["enabled"] = want
    drop_conf(s["name"])
    path = ""
    try:
        path = apply_site(s)      # 停用时写 ams-<name>.conf.disabled，便于查看/直接改回
    except AmsError:
        if want:
            raise
    save_site(s)
    return {"ok": True, "enabled": want, "conf_path": path}


def ep_remove(p):
    a.need_root()
    s = load_site(p.get("name"))
    if str(p.get("confirm") or "") != s["name"]:
        raise AmsError("请输入站点名确认删除")
    drop_conf(s["name"])
    nginx_reload_if_possible()
    try:
        os.remove(site_file(s["name"]))
    except OSError:
        pass
    removed_root = False
    if p.get("delete_root") and s["root"].startswith(SITE_ROOT) and os.path.isdir(s["root"]):
        shutil.rmtree(s["root"], ignore_errors=True)
        removed_root = True
    if s["ssl"]["enabled"]:
        shutil.rmtree(os.path.join(CERTS, s["name"]), ignore_errors=True)
    return {"ok": True, "deleted_root": removed_root}


def nginx_reload_if_possible():
    try:
        nginx_reload()
    except AmsError:
        pass


def ep_reload(_p):
    a.need_root()
    ok, detail = nginx_test()
    if not ok:
        raise AmsError("配置校验失败：\n" + detail[:1200])
    nginx_reload()
    return {"ok": True}


def ep_logs(p):
    s = load_site(p.get("name"))
    kind = p.get("kind") or "access"
    lines = max(20, min(1000, int(p.get("lines") or 200)))
    path = os.path.join(NGLOG, "%s.%s.log" % (s["name"], "access" if kind == "access" else "error"))
    size = 0
    try:
        size = os.path.getsize(path)
    except OSError:
        pass
    return {"path": path, "text": a.tail(path, lines), "size": size}


def ep_log_clear(p):
    a.need_root()
    s = load_site(p.get("name"))
    for kind in ("access", "error"):
        path = os.path.join(NGLOG, "%s.%s.log" % (s["name"], kind))
        try:
            with open(path, "w", encoding="utf-8"):
                pass
        except OSError:
            pass
    return {"ok": True}


def ep_cert_upload(p):
    a.need_root()
    s = load_site(p.get("name"))
    cert = str(p.get("cert") or "").strip()
    key = str(p.get("key") or "").strip()
    if "BEGIN CERTIFICATE" not in cert:
        raise AmsError("证书内容不合法（缺少 BEGIN CERTIFICATE）")
    if "PRIVATE KEY" not in key:
        raise AmsError("私钥内容不合法（缺少 PRIVATE KEY）")
    d = os.path.join(CERTS, s["name"])
    a.mkdir(d, 0o700)
    cert_path = os.path.join(d, "fullchain.pem")
    key_path = os.path.join(d, "privkey.pem")
    a.write_text(cert_path, cert + "\n", 0o600)
    a.write_text(key_path, key + "\n", 0o600)
    # 自检：证书与私钥必须配对
    res = a.run(["openssl", "x509", "-noout", "-modulus", "-in", cert_path], timeout=10)
    res2 = a.run(["openssl", "rsa", "-noout", "-modulus", "-in", key_path], timeout=10)
    if res.out and res2.out and res.out.strip() != res2.out.strip():
        raise AmsError("证书与私钥不匹配")
    s["ssl"].update({"enabled": True, "cert": cert_path, "key": key_path, "issuer": "upload"})
    save_site(s)
    drop_conf(s["name"])
    apply_site(s)
    return {"ok": True, "cert": cert_path, "info": cert_expiry(cert_path)}


def ep_cert_le(p):
    """Let's Encrypt：走 certbot webroot，不中断 nginx。"""
    a.need_root()
    s = load_site(p.get("name"))
    email = str(p.get("email") or "").strip()
    if not re.match(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$", email):
        raise AmsError("请填写有效的邮箱（Let's Encrypt 需要）")
    dom = [d for d in s["domains"] if not d.startswith("*.")]
    if not dom:
        raise AmsError("泛域名需要 DNS-01 验证，这里只支持普通域名")
    if not a.have("certbot"):
        raise AmsError("本机没有 certbot：先执行 apt-get install -y certbot（软件商店 → 组件里有）")
    a.mkdir(s["root"])
    cmd = [a.which("certbot"), "certonly", "--webroot", "-w", s["root"],
           "--non-interactive", "--agree-tos", "--keep-until-expiring",
           "-m", email, "--cert-name", "ams-" + s["name"]]
    for d in dom:
        cmd += ["-d", d]
    res = a.run(cmd, timeout=180)
    if not res.ok:
        raise AmsError("申请失败：" + (res.err or res.out).strip()[-800:])
    live = "/etc/letsencrypt/live/ams-%s" % s["name"]
    s["ssl"].update({"enabled": True, "cert": os.path.join(live, "fullchain.pem"),
                     "key": os.path.join(live, "privkey.pem"), "issuer": "letsencrypt"})
    save_site(s)
    drop_conf(s["name"])
    apply_site(s)
    return {"ok": True, "output": res.out.strip()[-1500:], "info": cert_expiry(s["ssl"]["cert"])}


def ep_cert_off(p):
    a.need_root()
    s = load_site(p.get("name"))
    s["ssl"].update({"enabled": False, "force": False, "hsts": False})
    save_site(s)
    drop_conf(s["name"])
    apply_site(s)
    return {"ok": True}


def ep_php_versions(_p):
    found = {}
    for root in ("/run/php", "/var/run/php", "/tmp"):
        if not os.path.isdir(root):
            continue
        for fn in os.listdir(root):
            m = re.match(r"^php([0-9]+\.[0-9]+)-fpm\.sock$", fn)
            if m:
                found[m.group(1)] = os.path.join(root, fn)
    out = []
    for ver in sorted(found):
        out.append({"version": ver, "sock": found[ver]})
    return {"items": out}


def ep_dirs(_p):
    """站点根目录下的一级目录，供「创建目录」时参考。"""
    a.mkdir(SITE_ROOT)
    rows = []
    for fn in sorted(os.listdir(SITE_ROOT)):
        full = os.path.join(SITE_ROOT, fn)
        if os.path.isdir(full):
            rows.append({"name": fn, "path": full})
    return {"root": SITE_ROOT, "items": rows, "free_mb": a.disk_free_mb(SITE_ROOT)}


def ep_install_nginx(_p):
    a.need_root()
    warn = a.mem_hint(200, "nginx")
    if a.which("nginx"):
        return {"ok": True, "skipped": True, "detail": "nginx 已安装", "warn": warn}
    a.pkg_install(["nginx"])
    for d in ("/etc/nginx/conf.d", NGLOG, SITE_ROOT):
        a.mkdir(d)
    if a.have("systemctl") and os.path.isdir("/run/systemd/system"):
        a.run(["systemctl", "enable", "--now", "nginx"], timeout=90)
    ok, detail = nginx_test()
    if not ok:
        raise AmsError("nginx 装了但配置校验失败：" + detail[:600])
    return {"ok": True, "detail": "nginx 已安装并启动", "warn": warn, "vhost_dir": vhost_dir()}


def ep_install_certbot(_p):
    a.need_root()
    if a.which("certbot"):
        res = a.run([a.which("certbot"), "--version"], timeout=15)
        return {"ok": True, "skipped": True, "version": res.out.strip() or res.err.strip()}
    a.pkg_install(["certbot"])
    return {"ok": True, "version": (a.run([a.which("certbot"), "--version"], timeout=15).out or "").strip()}


ROUTES = {
    "nginx": ep_nginx,
    "list": ep_list,
    "get": ep_get,
    "save": ep_save,
    "toggle": ep_toggle,
    "remove": ep_remove,
    "reload": ep_reload,
    "logs": ep_logs,
    "log_clear": ep_log_clear,
    "cert_upload": ep_cert_upload,
    "cert_le": ep_cert_le,
    "cert_off": ep_cert_off,
    "php_versions": ep_php_versions,
    "dirs": ep_dirs,
    "install_nginx": ep_install_nginx,
    "install_certbot": ep_install_certbot,
}

if __name__ == "__main__":
    a.main(ROUTES)

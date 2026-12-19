#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AMS PHP 插件后端 —— PHP-FPM 版本 / 扩展 / 配置 / 进程池（对标宝塔「软件商店·PHP」+ LNMP）。

设计要点：
  * 不碰系统 php.ini：所有面板写入的配置都落到 conf.d/99-ams.ini（可用 settings 关掉）；
  * ini 键、扩展名都走白名单，值走正则校验，杜绝把任意内容塞进 conf；
  * 多版本共存靠扫描 /etc/php/*（apt 装几个就用几个），安装走 apt；
  * 依赖内存/磁盘只做提示（warn 字段），不拦截安装。
"""

import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "_shared"))
from ams_api import Ams, AmsError  # noqa: E402

a = Ams("php")

PHP_ROOT = os.environ.get("AMS_PHP_ROOT") or "/etc/php"
BIN_DIRS = [d for d in (os.environ.get("AMS_PHP_BIN_DIR"), "/usr/bin", "/usr/local/bin") if d]
VER_RE = re.compile(r"^\d\.\d$")
INI_ALLOW = {
    "memory_limit": (r"^\d{1,5}[KMG]?$", "内存上限，如 256M"),
    "upload_max_filesize": (r"^\d{1,5}[KMG]?$", "上传单文件上限，如 64M"),
    "post_max_size": (r"^\d{1,5}[KMG]?$", "POST 上限，需 ≥ upload_max_filesize"),
    "max_execution_time": (r"^\d{1,5}$", "脚本最长执行秒数"),
    "max_input_time": (r"^\d{1,5}$", "输入解析超时秒数"),
    "max_input_vars": (r"^\d{1,6}$", "最多接收变量数"),
    "display_errors": (r"^(On|Off)$", "是否把错误输出到页面"),
    "log_errors": (r"^(On|Off)$", "是否写错误日志"),
    "error_reporting": (r"^[A-Za-z0-9_ &|~]{1,80}$", "错误级别，如 E_ALL & ~E_DEPRECATED"),
    "date.timezone": (r"^[A-Za-z_/]{1,40}$", "时区，如 Asia/Shanghai"),
    "short_open_tag": (r"^(On|Off)$", "短标签"),
    "opcache.enable": (r"^[01]$", "OPcache 总开关"),
    "opcache.memory_consumption": (r"^\d{1,5}$", "OPcache 内存 MB"),
    "opcache.max_accelerated_files": (r"^\d{1,7}$", "OPcache 缓存文件数"),
}
EXT_ALLOW = ("bcmath", "bz2", "curl", "gd", "gmp", "imagick", "imap", "intl", "ldap",
             "mbstring", "mysqli", "opcache", "pdo-mysql", "pdo-pgsql", "redis",
             "soap", "sqlite3", "xml", "xsl", "zip", "swoole", "yaml", "igbinary")
DEFAULT_EXT = ("cli", "fpm", "common", "mysql", "mbstring", "curl", "gd", "xml", "zip",
               "bcmath", "opcache")


# ---------------------------------------------------------------- 探测
def versions():
    out = []
    if not os.path.isdir(PHP_ROOT):
        return out
    for name in sorted(os.listdir(PHP_ROOT)):
        if not VER_RE.match(name):
            continue
        base = os.path.join(PHP_ROOT, name)
        if not os.path.isdir(base):
            continue
        fpm = os.path.join(base, "fpm")
        out.append({
            "version": name,
            "bin": php_bin(name),
            "fpm_bin": fpm_bin(name),
            "sock": fpm_sock(name),
            "fpm": bool(fpm) and os.path.isdir(fpm),
            "ini": os.path.join(fpm if os.path.isdir(fpm) else base, "php.ini"),
            "ams_ini": ams_ini(name),
            "unit": unit_of(name),
            "state": fpm_state(name),
        })
    return out


def php_bin(ver):
    return first_exist([os.path.join(d, "php" + ver) for d in BIN_DIRS])


def fpm_bin(ver):
    return first_exist([os.path.join(d, "php-fpm" + ver) for d in BIN_DIRS + ["/usr/sbin"]])


def first_exist(paths):
    for p in paths:
        if os.path.exists(p):
            return p
    return ""


def need_ver(ver):
    text = str(ver or "").strip()
    if not VER_RE.match(text) or not os.path.isdir(os.path.join(PHP_ROOT, text)):
        raise AmsError("没有这个 PHP 版本：%s（已装：%s）"
                       % (text, ", ".join(v["version"] for v in versions()) or "无"))
    return text


def ams_ini(ver):
    for base in (os.path.join(PHP_ROOT, ver, "fpm", "conf.d"),
                 os.path.join(PHP_ROOT, ver, "conf.d")):
        if os.path.isdir(base):
            return os.path.join(base, "99-ams.ini")
    return os.path.join(PHP_ROOT, ver, "fpm", "conf.d", "99-ams.ini")


def fpm_sock(ver):
    custom = a.conf("P_SOCK_" + ver.replace(".", "_"), "")
    if custom:
        return custom
    for path in ("/run/php/php%s-fpm.sock" % ver, "/var/run/php/php%s-fpm.sock" % ver,
                 "/run/php/php%s-fpm.pid" % ver):
        if os.path.exists(path):
            return path
    return "/run/php/php%s-fpm.sock" % ver


def unit_of(ver):
    for unit in ("php%s-fpm" % ver, "php-fpm%s" % ver, "php-fpm"):
        res = a.run(["systemctl", "list-unit-files", unit + ".service"], timeout=8)
        if res.ok and unit + ".service" in res.out:
            return unit
    return "php%s-fpm" % ver


def fpm_state(ver):
    unit = unit_of(ver)
    return a.svc_state(unit) or "unknown"


# ---------------------------------------------------------------- 端点
def ep_status(_p):
    items = versions()
    warn = ""
    if not items:
        warn = "本机没有装 PHP。" + a.mem_hint(280, "PHP-FPM（单版本约 30-60MB 常驻）")
    else:
        warn = a.mem_hint(80, "每个 PHP-FPM 版本池")
    sysinfo = {"php_root": PHP_ROOT, "default": "", "php_cli": a.which("php") or ""}
    res = a.run(["php", "-r", "echo PHP_VERSION;"], timeout=10)
    if res.ok:
        sysinfo["default"] = res.out.strip()
    return {"items": items, "total": len(items), "sys": sysinfo, "warn": warn,
            "ini_keys": [{"key": k, "hint": v[1]} for k, v in sorted(INI_ALLOW.items())],
            "ext_allow": list(EXT_ALLOW)}


def ep_install(p):
    a.need_root()
    ver = str(p.get("version") or "").strip()
    warn = a.mem_hint(280, "PHP-FPM")
    pkgs = []
    if ver:
        if not VER_RE.match(ver):
            raise AmsError("版本号格式应为 8.2 这样：%s" % ver)
        pkgs += ["php%s-fpm" % ver, "php%s-cli" % ver]
        pkgs += ["php%s-%s" % (ver, e) for e in DEFAULT_EXT
                 if e not in ("cli", "fpm", "common", "mysql")
                 and e != "pdo-mysql"]
        pkgs += ["php%s-mysql" % ver]
    else:
        pkgs = ["php-fpm", "php-cli", "php-mysql", "php-mbstring", "php-curl",
                "php-gd", "php-xml", "php-zip", "php-bcmath", "php-opcache"]
    a.pkg_install(pkgs)
    unit = unit_of(ver) if ver else "php-fpm"
    a.run(["systemctl", "enable", "--now", unit], timeout=120)
    return {"ok": True, "installed": pkgs, "unit": unit, "warn": warn,
            "detail": "已安装 %d 个包；到「站点」里把 PHP 版本选上即可生效" % len(pkgs)}


def ep_ini_get(p):
    ver = need_ver(p.get("version"))
    path = ams_ini(ver)
    current = {}
    if os.path.isfile(path):
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                m = re.match(r"^\s*([A-Za-z0-9_.]+)\s*=\s*(.*?)\s*$", line)
                if m:
                    current[m.group(1)] = m.group(2).strip('"\'')
    effective = {}
    binp = php_bin(ver) or a.which("php")
    if binp:
        keys = list(INI_ALLOW)
        code = ";".join(['echo "%s=", ini_get("%s"), "\\n";' % (k, k) for k in keys])
        res = a.run([binp, "-r", code], timeout=15)
        if res.ok:
            for line in res.out.splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    effective[k] = v
    return {"version": ver, "path": path, "exists": os.path.isfile(path),
            "override": current, "effective": effective,
            "content": a.read_text(path, 20000) if os.path.isfile(path) else ""}


def ep_ini_set(p):
    a.need_root()
    ver = need_ver(p.get("version"))
    values = p.get("values") or {}
    if not isinstance(values, dict):
        raise AmsError("values 必须是对象")
    path = ams_ini(ver)
    current = {}
    if os.path.isfile(path):
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                m = re.match(r"^\s*([A-Za-z0-9_.]+)\s*=\s*(.*?)\s*$", line)
                if m:
                    current[m.group(1)] = m.group(2).strip('"\'')
    changed = []
    for key, raw in values.items():
        if key not in INI_ALLOW:
            raise AmsError("不允许修改这个配置项：%s（可改：%s）"
                           % (key, ", ".join(sorted(INI_ALLOW))))
        val = str(raw).strip()
        if val == "":
            current.pop(key, None)
            changed.append({"key": key, "value": ""})
            continue
        if not re.match(INI_ALLOW[key][0], val):
            raise AmsError("%s 的值不合法：%s（%s）" % (key, val, INI_ALLOW[key][1]))
        current[key] = val
        changed.append({"key": key, "value": val})
    lines = ["; 由 AMS 面板生成，改这里会在下次保存时被覆盖\n",
             "; 生成时间：%s\n" % a.now()]
    for key in sorted(current):
        lines.append("%s = %s\n" % (key, current[key]))
    a.mkdir(os.path.dirname(path))
    a.write_text(path, "".join(lines), 0o644)
    test = a.run([fpm_bin(ver) or "php-fpm" + ver, "-t"], timeout=20)
    if test.code not in (0,) and test.code != 127:
        raise AmsError("php-fpm 配置检查失败：" + test.first_line())
    a.run(["systemctl", "reload", unit_of(ver)], timeout=60)
    return {"ok": True, "version": ver, "path": path, "changed": changed,
            "reloaded": True, "warn": a.mem_hint(80, "PHP-FPM 池")}


def ep_ext_list(p):
    ver = need_ver(p.get("version"))
    loaded, available = set(), set()
    binp = php_bin(ver)
    if binp:
        res = a.run([binp, "-m"], timeout=20)
        if res.ok:
            for line in res.out.splitlines():
                line = line.strip()
                if line and not line.startswith("["):
                    loaded.add(line.lower())
    mods = os.path.join(PHP_ROOT, ver, "mods-available")
    if os.path.isdir(mods):
        for name in os.listdir(mods):
            available.add(name.rsplit(".", 1)[0].lower())
    return {"version": ver, "loaded": sorted(loaded), "available": sorted(available),
            "allow_install": [e for e in EXT_ALLOW if e not in loaded],
            "cli": binp}


def ep_ext_install(p):
    a.need_root()
    ver = need_ver(p.get("version"))
    ext = str(p.get("ext") or "").strip().lower()
    if ext not in EXT_ALLOW:
        raise AmsError("不在白名单里的扩展：%s" % ext)
    pkg = "php%s-%s" % (ver, ext)
    a.pkg_install([pkg])
    a.run(["systemctl", "reload", unit_of(ver)], timeout=60)
    return {"ok": True, "package": pkg, "version": ver, "ext": ext,
            "warn": a.mem_hint(60, ext + " 扩展")}


def ep_fpm_control(p):
    a.need_root()
    ver = need_ver(p.get("version"))
    action = str(p.get("action") or "").strip()
    if action not in ("start", "stop", "restart", "reload"):
        raise AmsError("action 只能是 start/stop/restart/reload")
    unit = unit_of(ver)
    res = a.run(["systemctl", action, unit], timeout=120)
    state = a.svc_state(unit)
    if not res.ok and state not in ("active", "activating"):
        raise AmsError("%s %s 失败：%s" % (action, unit, res.first_line()))
    return {"ok": True, "unit": unit, "action": action, "state": state}


def ep_pools(p):
    ver = need_ver(p.get("version"))
    base = os.path.join(PHP_ROOT, ver, "fpm", "pool.d")
    items = []
    if os.path.isdir(base):
        for name in sorted(os.listdir(base)):
            if not name.endswith(".conf"):
                continue
            path = os.path.join(base, name)
            text = a.read_text(path, 200000) or ""
            kv = {}
            for line in text.splitlines():
                m = re.match(r"^\s*([A-Za-z0-9_.]+)\s*=\s*(.*?)\s*$", line)
                if m:
                    kv[m.group(1)] = m.group(2).strip('"\'')
            items.append({
                "name": name[:-5], "file": path,
                "user": kv.get("user", ""), "group": kv.get("group", ""),
                "listen": kv.get("listen", ""),
                "pm": kv.get("pm", ""),
                "max_children": int(kv.get("pm.max_children", "0") or 0),
                "start_servers": int(kv.get("pm.start_servers", "0") or 0),
                "max_requests": int(kv.get("pm.max_requests", "0") or 0),
            })
    return {"version": ver, "items": items, "total": len(items), "pool_dir": base}


def ep_logs(p):
    ver = str(p.get("version") or "").strip() or ""
    lines = max(20, min(2000, int(p.get("lines") or 200)))
    cands = []
    if VER_RE.match(ver):
        cands.append("/var/log/php%s-fpm.log" % ver)
        cands.append("/var/log/php-fpm/php%s-fpm.log" % ver)
    cands += ["/var/log/php-fpm.log", "/var/log/php-fpm/error.log",
              "/var/log/php%s-fpm.log" % (ver or "")]
    path = next((c for c in cands if c and os.path.isfile(c)), "")
    if not path:
        return {"path": "", "text": "", "size": 0,
                "detail": "没找到 php-fpm 日志（检查 pool 里的 catch_workers_output / error_log）"}
    return {"path": path, "text": a.tail(path, lines), "size": a.file_size(path)}


ROUTES = {
    "status": ep_status,
    "install": ep_install,
    "ini_get": ep_ini_get,
    "ini_set": ep_ini_set,
    "ext_list": ep_ext_list,
    "ext_install": ep_ext_install,
    "fpm_control": ep_fpm_control,
    "pools": ep_pools,
    "logs": ep_logs,
}

if __name__ == "__main__":
    a.main(ROUTES)

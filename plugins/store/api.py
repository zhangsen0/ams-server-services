#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AMS 软件商店后端 —— ① 系统组件（apt 一键装）② 插件包（tar.gz 安装/卸载）。

两条硬底线：
  * 组件只允许白名单里的包名，绝不拼接用户输入到 shell（全部走 argv）；
  * 插件包必须能通过结构校验（单顶层目录、目录名=plugin.json 的 id、无路径穿越、
    无符号链接/设备文件），解压时逐成员检查，不用 extractall。

内存/磁盘只做提示（warn 字段），不拦安装。
"""

import base64
import io
import json
import os
import re
import shutil
import sys
import tarfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "_shared"))
from ams_api import Ams, AmsError  # noqa: E402

a = Ams("store")

PKG_ID = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
COMPONENTS = [
    {"id": "nginx", "name": "Nginx", "packages": ["nginx"],
     "bin": "nginx", "unit": ["nginx"], "mem": 30,
     "desc": "Web 服务器 / 反代，站点插件的底座", "size_mb": 12},
    {"id": "mariadb", "name": "MariaDB", "packages": ["mariadb-server", "mariadb-client"],
     "bin": "mariadbd", "unit": ["mariadb", "mysql"], "mem": 600,
     "desc": "MySQL 兼容数据库，db 插件可直接接", "size_mb": 180},
    {"id": "php", "name": "PHP-FPM", "packages": ["php-fpm", "php-cli", "php-mysql", "php-mbstring",
                                                 "php-curl", "php-gd", "php-xml", "php-zip"],
     "bin": "php-fpm", "unit": ["php-fpm", "php8.2-fpm", "php8.3-fpm"], "mem": 280,
     "desc": "PHP 运行环境，php 插件负责多版本与扩展", "size_mb": 60},
    {"id": "redis", "name": "Redis", "packages": ["redis-server"],
     "bin": "redis-server", "unit": ["redis-server", "redis"], "mem": 40,
     "desc": "内存缓存 / 队列，注意它吃的是内存", "size_mb": 8},
    {"id": "certbot", "name": "Certbot", "packages": ["certbot"],
     "bin": "certbot", "unit": [], "mem": 40,
     "desc": "Let's Encrypt 免费证书，站点插件的一键 SSL 用", "size_mb": 40},
    {"id": "git", "name": "Git", "packages": ["git"], "bin": "git", "unit": [], "mem": 0,
     "desc": "拉代码 / 部署", "size_mb": 30},
    {"id": "ffmpeg", "name": "FFmpeg", "packages": ["ffmpeg"], "bin": "ffmpeg", "unit": [],
     "mem": 60, "desc": "音视频转码（磁盘和 CPU 大户）", "size_mb": 260},
    {"id": "htop", "name": "htop", "packages": ["htop"], "bin": "htop", "unit": [], "mem": 5,
     "desc": "交互式进程查看", "size_mb": 2},
    {"id": "sqlite3", "name": "SQLite3", "packages": ["sqlite3"], "bin": "sqlite3", "unit": [],
     "mem": 0, "desc": "单文件数据库命令行", "size_mb": 3},
    {"id": "composer", "name": "Composer", "packages": ["composer"], "bin": "composer", "unit": [],
     "mem": 0, "desc": "PHP 依赖管理", "size_mb": 6},
]

# ---------------------------------------------------------------- 组件


def comp_by_id(cid):
    for item in COMPONENTS:
        if item["id"] == cid:
            return item
    raise AmsError("未知组件：%s" % cid)


def version_of(item):
    binp = a.which(item["bin"])
    if not binp:
        return ""
    res = a.run([binp, "-v"], timeout=10)
    line = res.first_line() or res.text().strip().splitlines()[:1]
    if isinstance(line, list):
        line = line[0] if line else ""
    return line[:120]


def ep_components(_p):
    items = []
    for item in COMPONENTS:
        installed = bool(a.which(item["bin"]))
        state = ""
        for unit in item.get("unit") or []:
            st = a.svc_state(unit)
            if st and st != "inactive":
                state = "%s:%s" % (unit, st)
                break
        rows = dict(item)
        rows.update({"installed": installed, "version": version_of(item) if installed else "",
                     "service": state, "warn": a.mem_hint(item.get("mem", 0), item["name"])})
        rows.pop("packages", None)
        items.append(rows)
    return {"items": items, "total": len(items),
            "disk_free_mb": a.disk_free_mb("/"), "mem_total_mb": a.mem_total_mb()}


def ep_component_install(p):
    a.need_root()
    item = comp_by_id(str(p.get("id") or ""))
    pkgs = item["packages"]
    warn = a.mem_hint(item.get("mem", 0), item["name"])
    if a.which(item["bin"]):
        return {"ok": True, "skipped": True, "detail": "%s 已安装" % item["name"], "warn": warn}
    a.pkg_install(pkgs)
    started = []
    for unit in item.get("unit") or []:
        res = a.run(["systemctl", "enable", "--now", unit], timeout=120)
        if res.ok:
            started.append(unit)
            break
    return {"ok": True, "id": item["id"], "packages": pkgs, "started": started,
            "warn": warn, "detail": "%s 已安装（%s）" % (item["name"], ", ".join(pkgs)),
            "version": version_of(item)}


# ---------------------------------------------------------------- 插件包
def pkg_dirs():
    out = [os.path.join(a.conf_dir, "plugins", "store", "pkgs"),
           os.path.join(a.prefix, "packages"),
           "/opt/ams/packages"]
    uniq = []
    for d in out:
        if d not in uniq:
            uniq.append(d)
    return uniq


def installed_plugins():
    base = os.path.join(a.prefix, "plugins")
    items = []
    if os.path.isdir(base):
        for name in sorted(os.listdir(base)):
            if name.startswith("_"):
                continue
            meta = os.path.join(base, name, "plugin.json")
            if not os.path.isfile(meta):
                continue
            try:
                with open(meta, encoding="utf-8") as fh:
                    data = json.load(fh)
            except (OSError, ValueError):
                data = {}
            items.append({"id": name, "name": data.get("name") or name,
                          "version": data.get("version") or "", "dir": os.path.join(base, name),
                          "builtin": True})
    return items


def scan_packages():
    items = []
    for d in pkg_dirs():
        if not os.path.isdir(d):
            continue
        for name in sorted(os.listdir(d)):
            if not name.endswith((".tar.gz", ".tgz", ".tar")):
                continue
            path = os.path.join(d, name)
            items.append({"file": name, "path": path, "size": a.file_size(path),
                          "size_h": a.human_bytes(a.file_size(path)),
                          "mtime": time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(path)))})
    return items


def ep_packages(_p):
    return {"items": scan_packages(), "dirs": pkg_dirs(),
            "installed": installed_plugins(), "disk_free_mb": a.disk_free_mb("/")}


def safe_members(tar):
    """只允许普通文件和目录，且都在单顶层目录下。"""
    tops = set()
    for m in tar.getmembers():
        name = m.name
        if name.startswith("/") or ".." in name.split("/"):
            raise AmsError("插件包里有非法路径：%s" % name)
        if m.issym() or m.islnk() or m.isdev() or m.isfifo():
            raise AmsError("插件包里有不允许的文件类型（链接/设备）：%s" % name)
        if not (m.isfile() or m.isdir()):
            raise AmsError("插件包里有不支持的类型：%s" % name)
        if m.size > 20 * 1024 * 1024:
            raise AmsError("单个文件超过 20MB：%s" % name)
        parts = [x for x in name.split("/") if x]
        if parts:
            tops.add(parts[0])
    if len(tops) != 1:
        raise AmsError("插件包结构不对：必须只有一个顶层目录，实际 %s" % (", ".join(sorted(tops)) or "空"))
    return list(tops)[0]


def read_meta(tar, top):
    try:
        member = tar.getmember(top + "/plugin.json")
    except KeyError:
        raise AmsError("插件包里没有 %s/plugin.json" % top)
    fh = tar.extractfile(member)
    if not fh:
        raise AmsError("读不出 plugin.json")
    raw = fh.read(512 * 1024).decode("utf-8", "replace")
    try:
        meta = json.loads(raw)
    except ValueError:
        raise AmsError("plugin.json 不是合法 JSON")
    if not isinstance(meta, dict):
        raise AmsError("plugin.json 必须是对象")
    pid = str(meta.get("id") or "")
    if not PKG_ID.match(pid):
        raise AmsError("plugin.json 的 id 不合法：%s" % pid)
    if pid != top:
        raise AmsError("顶层目录名（%s）必须等于 plugin.json 的 id（%s）" % (top, pid))
    for key in ("name", "version"):
        if not meta.get(key):
            raise AmsError("plugin.json 缺少字段：%s" % key)
    return meta


def extract(tar, top, dest):
    tmp = dest + ".part%d" % os.getpid()
    if os.path.isdir(tmp):
        shutil.rmtree(tmp)
    os.makedirs(tmp, 0o755)
    count = 0
    for m in tar.getmembers():
        parts = [x for x in m.name.split("/") if x]
        if not parts or parts[0] != top:
            continue
        rel = parts[1:]
        if not rel:
            continue
        target = os.path.join(tmp, *rel)
        real = os.path.realpath(target)
        if not real.startswith(os.path.realpath(tmp) + os.sep) and real != os.path.realpath(tmp):
            raise AmsError("解压路径越界：%s" % m.name)
        if m.isdir():
            os.makedirs(target, 0o755, exist_ok=True)
            continue
        os.makedirs(os.path.dirname(target) or tmp, 0o755, exist_ok=True)
        src = tar.extractfile(m)
        with open(target, "wb") as dst:
            shutil.copyfileobj(src, dst, 1024 * 256)
        mode = m.mode & 0o777 or 0o644
        if not mode & 0o400:
            mode |= 0o400
        os.chmod(target, mode)
        count += 1
    return tmp, count


def ep_package_install(p):
    a.need_root()
    path = str(p.get("path") or "").strip()
    force = bool(p.get("force"))
    if not path or not os.path.isfile(path):
        raise AmsError("找不到插件包：%s" % path)
    if not path.endswith((".tar.gz", ".tgz", ".tar")):
        raise AmsError("只支持 .tar.gz / .tgz / .tar")
    if os.path.getsize(path) > 64 * 1024 * 1024:
        raise AmsError("插件包超过 64MB")
    base = os.path.join(a.prefix, "plugins")
    a.mkdir(base)
    with tarfile.open(path, "r:*") as tar:
        top = safe_members(tar)
        meta = read_meta(tar, top)
        dest = os.path.join(base, top)
        if os.path.exists(dest):
            if not force:
                raise AmsError("插件 %s 已存在；确需覆盖请勾选 force" % top)
            if str(p.get("confirm") or "") != top:
                raise AmsError("覆盖插件必须输入插件 id 确认：%s" % top)
        tmp, count = extract(tar, top, dest)
    if os.path.isdir(dest):
        shutil.rmtree(dest)
    os.replace(tmp, dest)
    for script in ("run.sh", "api.py", "daemon.py"):
        sp = os.path.join(dest, script)
        if os.path.isfile(sp):
            os.chmod(sp, 0o755)
    auto = ""
    run = os.path.join(dest, "run.sh")
    form = ((meta.get("install") or {}).get("form") or [])
    if os.path.isfile(run) and meta.get("install", {}).get("kind") == "cmd" and not form:
        res = a.run([run, "install"], timeout=180)
        auto = "已自动执行 run.sh install" if res.ok else ("安装脚本失败：" + (res.first_line() or ""))
    return {"ok": True, "id": top, "name": meta.get("name"), "version": meta.get("version"),
            "files": count, "dir": dest, "auto": auto,
            "detail": "插件 %s %s 已安装%s" % (meta.get("name"), meta.get("version"),
                                             ("；" + auto) if auto else "；到插件页面点「安装」完成配置")}


def ep_package_remove(p):
    a.need_root()
    pid = str(p.get("id") or "").strip()
    if not PKG_ID.match(pid):
        raise AmsError("插件 id 不合法")
    if str(p.get("confirm") or "") != pid:
        raise AmsError("请输入插件 id 确认卸载")
    dest = os.path.join(a.prefix, "plugins", pid)
    if not os.path.isdir(dest):
        raise AmsError("插件不存在：%s" % pid)
    run = os.path.join(dest, "run.sh")
    detail = ""
    if os.path.isfile(run):
        res = a.run([run, "uninstall"], timeout=120)
        detail = res.first_line() if not res.ok else "已执行 run.sh uninstall"
    trash = os.path.join(a.conf_dir, "plugins", "store", "trash")
    a.mkdir(trash)
    os.replace(dest, os.path.join(trash, "%s-%s" % (pid, time.strftime("%Y%m%d%H%M%S"))))
    return {"ok": True, "id": pid, "detail": detail or "已卸载", "trash": trash}


def ep_upload(p):
    a.need_root()
    name = os.path.basename(str(p.get("name") or "").strip())
    data = str(p.get("data") or "")
    if not name.endswith((".tar.gz", ".tgz", ".tar")):
        raise AmsError("文件名必须以 .tar.gz / .tgz / .tar 结尾")
    if not re.match(r"^[A-Za-z0-9._-]{3,80}\.tar(\.gz)?$", name) and not name.endswith(".tgz"):
        raise AmsError("文件名只能用字母、数字、点、下划线、减号")
    try:
        blob = base64.b64decode(data, validate=True)
    except (ValueError, TypeError):
        raise AmsError("上传内容不是合法 base64")
    if not blob:
        raise AmsError("上传内容为空")
    if len(blob) > 700 * 1024:
        raise AmsError("单次上传上限 700KB（受面板请求体限制）：大包请用 scp 传到 %s"
                       % pkg_dirs()[1])
    dest_dir = pkg_dirs()[0]
    a.mkdir(dest_dir)
    path = os.path.join(dest_dir, name)
    tmp = path + ".part"
    with open(tmp, "wb") as fh:
        fh.write(blob)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return {"ok": True, "path": path, "size": len(blob), "size_h": a.human_bytes(len(blob))}


def ep_status(_p):
    comps = [c for c in COMPONENTS if a.which(c["bin"])]
    pkgs = scan_packages()
    return {"components_installed": len(comps), "components_total": len(COMPONENTS),
            "plugins_installed": len(installed_plugins()), "packages_available": len(pkgs),
            "package_dirs": pkg_dirs(), "disk_free_mb": a.disk_free_mb("/"),
            "mem_total_mb": a.mem_total_mb(), "mem_avail_mb": a.mem_avail_mb(),
            "prefix": a.prefix, "conf_dir": a.conf_dir}


ROUTES = {
    "status": ep_status,
    "components": ep_components,
    "component_install": ep_component_install,
    "packages": ep_packages,
    "package_install": ep_package_install,
    "package_remove": ep_package_remove,
    "upload": ep_upload,
}

if __name__ == "__main__":
    a.main(ROUTES)

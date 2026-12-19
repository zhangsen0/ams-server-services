#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AMS 文件管理插件后端。

面板通过 /api/plugin/api 调这里：stdin 收一个 JSON，stdout 回一个 JSON。
端点见 plugin.json 的 "api" 段，面板只做转发，不认识任何文件语义。

安全边界：
  * 所有路径 realpath 后必须落在 P_ROOT（默认 /）之内，软链接不能逃逸；
  * 系统关键目录自身（/、/usr、/etc …）禁止删除/改名/改权限，其内部文件不限制；
  * 上传走 /tmp 临时文件 + 原子 rename，不会写出半截目标文件；
  * 删除默认进回收站（同分区 rename，不占额外空间），可恢复 / 彻底删除 / 清空，
    permanent=true 或关掉 P_TRASH 才真删。
"""

import base64
import grp
import json
import os
import pwd
import shutil
import stat as statmod
import sys
import tarfile
import time
import uuid
import zipfile

CONF_DIR = os.environ.get("AMS_CONF_DIR", "/etc/ams")
ENV_FILE = os.path.join(CONF_DIR, "plugins", "file.env")
UPLOAD_DIR = os.environ.get("AMS_UPLOAD_DIR", "/tmp")

READ_LIMIT = 512 * 1024        # 编辑器单次读取上限
READ_MAX = 4 * 1024 * 1024
WRITE_LIMIT = 900 * 1024       # 面板请求体上限 1MB，留余量
CHUNK_MAX = 768 * 1024

PROTECTED = {
    "/", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/usr", "/boot", "/etc",
    "/proc", "/sys", "/dev", "/run", "/var", "/opt", "/home", "/root", "/tmp",
}
NO_WRITE_FS = ("/proc", "/sys", "/dev")


class Err(Exception):
    pass


# ----------------------------------------------------------------- 基础工具
def env_get(key, default=""):
    """读 /etc/ams/plugins/file.env（KEY='VALUE' 格式）。"""
    try:
        with open(ENV_FILE, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() != key:
                    continue
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                    v = v[1:-1]
                return v
    except OSError:
        pass
    return default


def root():
    return os.path.realpath(env_get("P_ROOT", "/") or "/")


def resolve(path, must_exist=True):
    raw = str(path or "").strip()
    if not raw:
        raw = "/"
    if not raw.startswith("/"):
        raise Err("需要绝对路径：%s" % raw)
    real = os.path.realpath(raw)
    base = root()
    if base != "/" and not (real == base or real.startswith(base + os.sep)):
        raise Err("路径超出允许范围（%s）：%s" % (base, raw))
    if must_exist and not os.path.exists(real):
        raise Err("路径不存在：%s" % real)
    return real


def resolve_target(path):
    """写操作的目标：允许尚不存在，用父目录做越界校验。"""
    raw = str(path or "").strip()
    if not raw.startswith("/"):
        raise Err("需要绝对路径：%s" % raw)
    parent = resolve(os.path.dirname(raw.rstrip("/")) or "/", must_exist=True)
    real = os.path.join(parent, os.path.basename(raw.rstrip("/")))
    if real == "/":
        raise Err("拒绝操作根目录")
    base = root()
    if base != "/" and not (real == base or real.startswith(base + os.sep)):
        raise Err("路径超出允许范围（%s）" % base)
    return os.path.realpath(os.path.dirname(real)) + "/" + os.path.basename(real)


# ----------------------------------------------------------------- 回收站
def conf_bool(key, default="yes"):
    return env_get(key, default).strip().lower() in ("1", "yes", "true", "on")


def trash_enabled():
    return conf_bool("P_TRASH", "yes")


def trash_root():
    """回收站目录：默认 <confdir>/plugins/state/file-trash（和 /etc 同分区，rename 即可）。"""
    raw = env_get("P_TRASH_DIR", "") or os.path.join(CONF_DIR, "plugins", "state", "file-trash")
    real = os.path.realpath(raw)
    base = root()
    if base != "/" and (real == base or not real.startswith(base + os.sep)):
        raise Err("回收站目录必须在限制根目录 %s 之内：%s" % (base, real))
    return real


def trash_prepare():
    tr = trash_root()
    try:
        os.makedirs(tr, 0o700, exist_ok=True)
    except OSError as exc:
        raise Err("回收站目录不可写（%s）：%s" % (tr, exc))
    return tr


def new_trash_id():
    return time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]


def dir_size(path, limit=20000):
    """递归算体积；文件数超 limit 就停下返回已统计值（避免大目录卡住面板）。"""
    total = 0
    seen = 0
    if not os.path.isdir(path) or os.path.islink(path):
        try:
            return os.lstat(path).st_size
        except OSError:
            return 0
    for base, dirs, files in os.walk(path, onerror=lambda e: None):
        for name in files:
            try:
                total += os.lstat(os.path.join(base, name)).st_size
            except OSError:
                pass
            seen += 1
            if seen >= limit:
                return total
    return total


def fmt_size(num):
    try:
        num = float(num)
    except (TypeError, ValueError):
        return "?"
    if num < 0:
        return "?"
    for unit in ("B", "K", "M", "G", "T"):
        if num < 1024 or unit == "T":
            return ("%d%s" % (num, unit)) if unit == "B" else ("%.1f%s" % (num, unit))
        num /= 1024.0
    return "?"


def move_to_trash(real):
    """把 real 挪进回收站。同分区走 os.replace（原子、瞬间），跨分区退化为拷贝。"""
    tr = trash_prepare()
    tid = new_trash_id()
    entry = os.path.join(tr, tid)
    os.makedirs(entry, 0o700, exist_ok=True)
    data = os.path.join(entry, "data")
    try:
        os.replace(real, data)
    except OSError:
        try:
            shutil.move(real, data)
        except (OSError, shutil.Error) as exc:
            shutil.rmtree(entry, ignore_errors=True)
            raise Err("移入回收站失败（跨分区或权限）：%s" % exc)
    if os.path.islink(real) or os.path.isfile(real):
        pass
    is_dir = os.path.isdir(data) and not os.path.islink(data)
    meta = {"id": tid, "orig": real, "name": os.path.basename(real.rstrip("/")) or real,
            "kind": "dir" if is_dir else ("link" if os.path.islink(data) else "file"),
            "size": dir_size(data), "time": int(time.time()),
            # ts 是高精度写入时刻：同一秒内连续删多个文件时，靠它才能稳定排出「谁最旧」。
            # time 只保留秒级，用于界面展示。
            "ts": round(time.time(), 6)}
    with open(os.path.join(entry, "meta.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False)
    os.chmod(os.path.join(entry, "meta.json"), 0o600)
    trim_trash(tr)
    return meta


def trim_trash(tr=None):
    """条数 / 体积超限就从最旧的开始清（P_TRASH_KEEP / P_TRASH_MAX_MB）。"""
    tr = tr or trash_root()
    try:
        keep = int(env_get("P_TRASH_KEEP", "200") or 200)
    except ValueError:
        keep = 200
    try:
        maxmb = int(env_get("P_TRASH_MAX_MB", "2048") or 2048)
    except ValueError:
        maxmb = 2048
    items = list_trash_entries(tr)
    total = sum(it["size"] for it in items)
    removed = []
    while items and (len(items) > keep or total > maxmb * 1024 * 1024):
        oldest = items.pop()          # items 按时间倒序，尾部最旧
        total -= oldest["size"]
        if purge_entry(oldest["id"], tr):
            removed.append(oldest["id"])
    return removed


def list_trash_entries(tr=None):
    tr = tr or trash_root()
    rows = []
    try:
        names = os.listdir(tr)
    except OSError:
        return rows
    for tid in names:
        meta_path = os.path.join(tr, tid, "meta.json")
        try:
            with open(meta_path, encoding="utf-8") as fh:
                meta = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(meta, dict) or "orig" not in meta:
            continue
        meta.setdefault("id", tid)
        meta["size"] = int(meta.get("size") or 0)
        meta["human_size"] = fmt_size(meta["size"])
        meta["time_str"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(meta.get("time") or 0))
        rows.append(meta)
    rows.sort(key=lambda m: (m.get("ts") or m.get("time") or 0, m["id"]), reverse=True)
    return rows


def purge_entry(tid, tr=None):
    """彻底删掉一条回收站记录。tid 只允许出现在回收站目录下，防路径穿越。"""
    tr = tr or trash_root()
    tid = os.path.basename(str(tid or "").strip())
    if not tid or tid in (".", ".."):
        return False
    entry = os.path.join(tr, tid)
    if os.path.dirname(os.path.realpath(entry)) != os.path.realpath(tr):
        return False
    if not os.path.isdir(entry):
        return False
    shutil.rmtree(entry, ignore_errors=True)
    return True


def guard_write(real, what="修改"):
    if any(real == p or real.startswith(p + os.sep) for p in NO_WRITE_FS):
        raise Err("不允许%s内核/设备目录：%s" % (what, real))
    if real in PROTECTED:
        raise Err("系统关键目录禁止%s：%s" % (what, real))


def human(mode):
    return statmod.filemode(mode)


def owner(path):
    st = os.lstat(path)
    try:
        user = pwd.getpwuid(st.st_uid).pw_name
    except KeyError:
        user = str(st.st_uid)
    try:
        group = grp.getgrgid(st.st_gid).gr_name
    except KeyError:
        group = str(st.st_gid)
    return user, group


def entry_of(path, show_hidden=True):
    st = os.lstat(path)
    name = os.path.basename(path.rstrip("/")) or "/"
    if not show_hidden and name.startswith("."):
        return None
    if statmod.S_ISLNK(st.st_mode):
        kind = "link"
        try:
            target = os.readlink(path)
        except OSError:
            target = ""
    elif statmod.S_ISDIR(st.st_mode):
        kind, target = "dir", ""
    else:
        kind, target = "file", ""
    user, group = owner(path)
    return {
        "name": name,
        "path": path,
        "type": kind,
        "size": int(st.st_size),
        "mtime": int(st.st_mtime),
        "mode": oct(st.st_mode & 0o777)[2:].rjust(3, "0"),
        "perm": human(st.st_mode),
        "owner": "%s:%s" % (user, group),
        "target": target,
        "writable": os.access(path, os.W_OK),
    }


def parent_of(real):
    if real == "/":
        return "/"
    return os.path.dirname(real) or "/"


# ----------------------------------------------------------------- 端点实现
def ep_roots(_payload):
    base = root()
    cands = [base, "/", "/root", "/home", "/opt", "/var/log", "/tmp",
             os.environ.get("AMS_PREFIX", "/opt/ams"), CONF_DIR]
    seen, out = set(), []
    for c in cands:
        try:
            real = os.path.realpath(c)
        except OSError:
            continue
        if not os.path.isdir(real) or real in seen:
            continue
        if base != "/" and not (real == base or real.startswith(base + os.sep)):
            continue
        seen.add(real)
        out.append({"path": real, "label": real})
    return {"root": base, "items": out}


def ep_list(payload):
    real = resolve(payload.get("path") or "/")
    if not os.path.isdir(real):
        raise Err("不是目录：%s" % real)
    show_hidden = bool(payload.get("hidden", True))
    try:
        names = os.listdir(real)
    except PermissionError:
        raise Err("没有读取权限：%s" % real)
    items = []
    for name in names:
        if not show_hidden and name.startswith("."):
            continue
        try:
            ent = entry_of(os.path.join(real, name), show_hidden)
        except OSError:
            continue
        if ent:
            items.append(ent)
    items.sort(key=lambda x: (x["type"] != "dir", x["name"].lower()))
    du = None
    try:
        st = os.statvfs(real)
        du = {"total": st.f_blocks * st.f_frsize, "free": st.f_bavail * st.f_frsize}
    except OSError:
        pass
    return {"path": real, "parent": parent_of(real), "root": root(),
            "items": items, "disk": du}


def ep_stat(payload):
    real = resolve(payload.get("path"))
    return {"item": entry_of(real)}


def ep_read(payload):
    real = resolve(payload.get("path"))
    if os.path.isdir(real):
        raise Err("这是目录")
    limit = int(payload.get("limit") or READ_LIMIT)
    limit = max(1024, min(limit, READ_MAX))
    st = os.stat(real)
    if st.st_size > limit:
        limit_used, truncated = limit, True
    else:
        limit_used, truncated = st.st_size, False
    try:
        with open(real, "rb") as fh:
            raw = fh.read(limit_used)
    except PermissionError:
        raise Err("没有读取权限：%s" % real)
    binary = b"\x00" in raw[:8192]
    text = "" if binary else raw.decode("utf-8", "replace")
    return {"path": real, "size": st.st_size, "text": text, "binary": binary,
            "truncated": truncated, "mtime": int(st.st_mtime),
            "mode": oct(st.st_mode & 0o777)[2:].rjust(3, "0")}


def ep_write(payload):
    real = resolve_target(payload.get("path"))
    guard_write(real)
    text = payload.get("text")
    if not isinstance(text, str):
        raise Err("缺少 text")
    raw = text.encode("utf-8")
    if len(raw) > WRITE_LIMIT:
        raise Err("内容过大（%d 字节，上限 %d）" % (len(raw), WRITE_LIMIT))
    mode = payload.get("mode")
    tmp = real + ".ams-tmp"
    try:
        with open(tmp, "wb") as fh:
            fh.write(raw)
        if mode:
            try:
                os.chmod(tmp, int(str(mode), 8))
            except ValueError:
                pass
        elif os.path.exists(real):
            shutil.copystat(real, tmp)
        os.replace(tmp, real)
    except PermissionError:
        raise Err("没有写入权限：%s" % real)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return {"path": real, "size": len(raw)}


def ep_mkdir(payload):
    real = resolve_target(payload.get("path"))
    guard_write(real)
    if os.path.exists(real):
        raise Err("已存在：%s" % real)
    mode = int(str(payload.get("mode") or "755"), 8)
    os.makedirs(real, mode=mode, exist_ok=False)
    return {"path": real}


def ep_touch(payload):
    real = resolve_target(payload.get("path"))
    guard_write(real)
    if os.path.exists(real):
        raise Err("已存在：%s" % real)
    with open(real, "a", encoding="utf-8"):
        pass
    os.chmod(real, int(str(payload.get("mode") or "644"), 8))
    return {"path": real}


def ep_rename(payload):
    src = resolve(payload.get("path"))
    dst = resolve_target(payload.get("to"))
    guard_write(src, "改名")
    guard_write(dst, "改名")
    if os.path.exists(dst):
        raise Err("目标已存在：%s" % dst)
    os.rename(src, dst)
    return {"path": dst}


def ep_copy(payload):
    src = resolve(payload.get("path"))
    dst = resolve_target(payload.get("to"))
    guard_write(dst, "复制")
    if os.path.isdir(src):
        shutil.copytree(src, dst, symlinks=True)
    else:
        if os.path.exists(dst):
            raise Err("目标已存在：%s" % dst)
        shutil.copy2(src, dst)
    return {"path": dst}


def ep_chmod(payload):
    real = resolve(payload.get("path"))
    guard_write(real, "改权限")
    raw = str(payload.get("mode") or "").strip()
    if not raw or not all(c in "01234567" for c in raw) or len(raw) > 4:
        raise Err("权限格式应为八进制，如 644 / 0755")
    os.chmod(real, int(raw, 8))
    return {"path": real, "mode": oct(int(raw, 8))[2:].rjust(3, "0")}


def ep_delete(payload):
    real = resolve(payload.get("path"))
    guard_write(real, "删除")
    recursive = bool(payload.get("recursive"))
    if os.path.isdir(real) and not os.path.islink(real):
        try:
            empty = not os.listdir(real)
        except PermissionError:
            empty = False
        if not empty and not recursive:
            raise Err("目录非空，需要确认递归删除")
    permanent = bool(payload.get("permanent")) or not trash_enabled()
    if permanent:
        if os.path.isdir(real) and not os.path.islink(real):
            if recursive:
                shutil.rmtree(real)
            else:
                os.rmdir(real)
        else:
            os.unlink(real)
        return {"path": real, "permanent": True}
    meta = move_to_trash(real)
    return {"path": real, "trash": True, "id": meta["id"],
            "msg": "已移入回收站（可恢复），彻底删除请到回收站操作"}


def ep_trash_list(_payload):
    tr = trash_root()
    rows = list_trash_entries(tr)
    total = sum(r["size"] for r in rows)
    return {"ok": True, "rows": rows, "total": len(rows),
            "size": total, "human_size": fmt_size(total), "dir": tr,
            "enabled": trash_enabled(),
            "keep": env_get("P_TRASH_KEEP", "200"), "max_mb": env_get("P_TRASH_MAX_MB", "2048")}


def ep_trash_restore(payload):
    ids = payload.get("ids") or ([payload.get("id")] if payload.get("id") else [])
    if not ids:
        raise Err("没有选中要恢复的条目")
    tr = trash_root()
    done, skipped = [], []
    for tid in ids:
        tid = os.path.basename(str(tid or "").strip())
        entry = os.path.join(tr, tid)
        try:
            with open(os.path.join(entry, "meta.json"), encoding="utf-8") as fh:
                meta = json.load(fh)
        except (OSError, ValueError):
            skipped.append({"id": tid, "why": "条目不存在或已损坏"})
            continue
        orig = str(meta.get("orig") or "")
        if not orig.startswith("/"):
            skipped.append({"id": tid, "why": "原路径无效"})
            continue
        # 原路径仍必须在允许范围内（防止改过 P_ROOT 后借恢复越界）
        try:
            parent = resolve(os.path.dirname(orig.rstrip("/")) or "/", must_exist=False)
        except Err as exc:
            skipped.append({"id": tid, "why": str(exc)})
            continue
        if not os.path.isdir(parent):
            try:
                os.makedirs(parent, 0o755, exist_ok=True)
            except OSError as exc:
                skipped.append({"id": tid, "why": "原目录建不回来：%s" % exc})
                continue
        if os.path.lexists(orig) and not payload.get("overwrite"):
            skipped.append({"id": tid, "why": "原位置已有同名文件：%s" % orig})
            continue
        data = os.path.join(entry, "data")
        if not os.path.lexists(data):
            skipped.append({"id": tid, "why": "回收站里的内容丢了"})
            continue
        if os.path.lexists(orig):
            shutil.rmtree(orig, ignore_errors=True) if os.path.isdir(orig) else os.unlink(orig)
        try:
            os.replace(data, orig)
        except OSError:
            try:
                shutil.move(data, orig)
            except (OSError, shutil.Error) as exc:
                skipped.append({"id": tid, "why": str(exc)})
                continue
        purge_entry(tid, tr)
        done.append({"id": tid, "path": orig})
    return {"ok": True, "restored": done, "skipped": skipped,
            "msg": "恢复 %d 条%s" % (len(done), ("，跳过 %d 条" % len(skipped)) if skipped else "")}


def ep_trash_purge(payload):
    ids = payload.get("ids") or ([payload.get("id")] if payload.get("id") else [])
    if not ids:
        raise Err("没有选中要删除的条目")
    if str(payload.get("confirm") or "") != "DELETE":
        raise Err("彻底删除后无法恢复，确认词要输 DELETE")
    tr = trash_root()
    n = 0
    for tid in ids:
        if purge_entry(tid, tr):
            n += 1
    return {"ok": True, "purged": n}


def ep_trash_clear(payload):
    if str(payload.get("confirm") or "") != "清空":
        raise Err("清空回收站要输确认词「清空」")
    tr = trash_root()
    rows = list_trash_entries(tr)
    n = sum(1 for r in rows if purge_entry(r["id"], tr))
    return {"ok": True, "purged": n}


def ep_compress(payload):
    paths = [resolve(p) for p in (payload.get("paths") or [])]
    if not paths:
        raise Err("没有选中文件")
    dst = resolve_target(payload.get("to"))
    guard_write(dst, "打包")
    if os.path.exists(dst):
        raise Err("目标已存在：%s" % dst)
    base_dir = os.path.dirname(paths[0])
    fmt = "zip" if dst.endswith(".zip") else "tar.gz"
    if fmt == "zip":
        with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zf:
            for p in paths:
                if os.path.isdir(p):
                    for cur, _dirs, files in os.walk(p):
                        for f in files:
                            full = os.path.join(cur, f)
                            zf.write(full, os.path.relpath(full, base_dir))
                else:
                    zf.write(p, os.path.relpath(p, base_dir))
    else:
        with tarfile.open(dst, "w:gz") as tf:
            for p in paths:
                tf.add(p, arcname=os.path.relpath(p, base_dir))
    return {"path": dst, "size": os.path.getsize(dst)}


def ep_extract(payload):
    src = resolve(payload.get("path"))
    dst = resolve_target(payload.get("to") or os.path.dirname(src))
    guard_write(dst, "解压")
    if not os.path.isdir(dst):
        raise Err("目标目录不存在：%s" % dst)
    dst_real = os.path.realpath(dst)
    lower = src.lower()
    if lower.endswith(".zip"):
        with zipfile.ZipFile(src) as zf:
            for name in zf.namelist():
                target = os.path.realpath(os.path.join(dst_real, name))
                if not target.startswith(dst_real + os.sep):
                    raise Err("压缩包内含越界路径：%s" % name)
            zf.extractall(dst_real)
    else:
        with tarfile.open(src) as tf:
            for member in tf.getmembers():
                target = os.path.realpath(os.path.join(dst_real, member.name))
                if not target.startswith(dst_real + os.sep) and target != dst_real:
                    raise Err("压缩包内含越界路径：%s" % member.name)
                if member.issym() or member.islnk():
                    link = os.path.realpath(os.path.join(dst_real, os.path.dirname(member.name),
                                                         member.linkname))
                    if not link.startswith(dst_real):
                        raise Err("压缩包内含越界软链接：%s" % member.name)
            try:
                tf.extractall(dst_real, filter="data")
            except TypeError:      # Python < 3.12 没有 filter 参数
                tf.extractall(dst_real)
    return {"path": dst}


def ep_search(payload):
    base = resolve(payload.get("path") or "/")
    needle = str(payload.get("q") or "").strip().lower()
    if not needle:
        raise Err("缺少搜索关键字")
    depth_max = int(payload.get("depth") or 4)
    limit = int(payload.get("limit") or 300)
    out = []
    base_depth = base.rstrip("/").count("/")
    for cur, dirs, files in os.walk(base, followlinks=False):
        if cur.rstrip("/").count("/") - base_depth >= depth_max:
            dirs[:] = []
        for name in dirs + files:
            if needle in name.lower():
                try:
                    ent = entry_of(os.path.join(cur, name))
                except OSError:
                    continue
                if ent:
                    out.append(ent)
                if len(out) >= limit:
                    return {"items": out, "truncated": True}
    out.sort(key=lambda x: (x["type"] != "dir", x["name"].lower()))
    return {"items": out, "truncated": False}


def ep_usage(payload):
    real = resolve(payload.get("path") or "/")
    total, files, dirs = 0, 0, 0
    deadline = time.time() + 8
    for cur, dnames, fnames in os.walk(real, followlinks=False):
        dirs += len(dnames)
        for f in fnames:
            try:
                total += os.lstat(os.path.join(cur, f)).st_size
                files += 1
            except OSError:
                pass
        if time.time() > deadline:
            return {"size": total, "files": files, "dirs": dirs, "partial": True}
    return {"size": total, "files": files, "dirs": dirs, "partial": False}


# ----------------------------------------------------------------- 上传/下载
def _meta_path(uid):
    return os.path.join(UPLOAD_DIR, ".ams-upload-%s.json" % uid)


def _part_path(uid):
    return os.path.join(UPLOAD_DIR, ".ams-upload-%s.part" % uid)


def ep_upload_begin(payload):
    target_dir = resolve(payload.get("path") or "/")
    if not os.path.isdir(target_dir):
        raise Err("目标不是目录：%s" % target_dir)
    name = os.path.basename(str(payload.get("name") or "").strip())
    if not name or name in (".", "..") or "/" in name:
        raise Err("文件名不合法")
    dst = resolve_target(os.path.join(target_dir, name))
    guard_write(dst, "上传")
    uid = uuid.uuid4().hex
    open(_part_path(uid), "wb").close()
    with open(_meta_path(uid), "w", encoding="utf-8") as fh:
        json.dump({"dst": dst, "size": int(payload.get("size") or 0)}, fh)
    return {"upload_id": uid, "path": dst}


def ep_upload_chunk(payload):
    uid = str(payload.get("upload_id") or "")
    if not uid or not all(c in "0123456789abcdef" for c in uid):
        raise Err("upload_id 不合法")
    meta_f, part_f = _meta_path(uid), _part_path(uid)
    if not os.path.exists(meta_f) or not os.path.exists(part_f):
        raise Err("上传会话不存在或已过期")
    with open(meta_f, encoding="utf-8") as fh:
        meta = json.load(fh)
    data = payload.get("data") or ""
    if len(data) > CHUNK_MAX * 2:
        raise Err("分片过大")
    raw = base64.b64decode(data, validate=False)
    offset = int(payload.get("offset") or 0)
    cur = os.path.getsize(part_f)
    if offset != cur:
        raise Err("分片顺序错误（期望 %d，收到 %d）" % (cur, offset))
    with open(part_f, "ab") as fh:
        fh.write(raw)
        fh.flush()
        os.fsync(fh.fileno())
    return {"offset": cur + len(raw), "dst": meta.get("dst")}


def ep_upload_end(payload):
    uid = str(payload.get("upload_id") or "")
    if not uid or not all(c in "0123456789abcdef" for c in uid):
        raise Err("upload_id 不合法")
    meta_f, part_f = _meta_path(uid), _part_path(uid)
    if not os.path.exists(meta_f):
        raise Err("上传会话不存在或已过期")
    with open(meta_f, encoding="utf-8") as fh:
        meta = json.load(fh)
    dst = resolve_target(meta.get("dst"))
    guard_write(dst, "上传")
    size = os.path.getsize(part_f) if os.path.exists(part_f) else 0
    want = int(payload.get("size") or meta.get("size") or 0)
    if want and size != want:
        raise Err("大小不一致（收到 %d / 期望 %d），请重试" % (size, want))
    os.replace(part_f, dst)
    os.chmod(dst, 0o644)
    for f in (meta_f,):
        try:
            os.unlink(f)
        except OSError:
            pass
    return {"path": dst, "size": size}


def ep_download_chunk(payload):
    real = resolve(payload.get("path"))
    if os.path.isdir(real):
        raise Err("这是目录，请先打包")
    size = os.path.getsize(real)
    offset = max(0, int(payload.get("offset") or 0))
    limit = max(1, min(int(payload.get("limit") or CHUNK_MAX), CHUNK_MAX))
    with open(real, "rb") as fh:
        fh.seek(offset)
        raw = fh.read(limit)
    return {"data": base64.b64encode(raw).decode("ascii"), "offset": offset,
            "size": size, "eof": offset + len(raw) >= size}


HANDLERS = {
    "roots": ep_roots,
    "list": ep_list,
    "stat": ep_stat,
    "read": ep_read,
    "write": ep_write,
    "mkdir": ep_mkdir,
    "touch": ep_touch,
    "rename": ep_rename,
    "copy": ep_copy,
    "chmod": ep_chmod,
    "delete": ep_delete,
    "trash_list": ep_trash_list,
    "trash_restore": ep_trash_restore,
    "trash_purge": ep_trash_purge,
    "trash_clear": ep_trash_clear,
    "compress": ep_compress,
    "extract": ep_extract,
    "search": ep_search,
    "usage": ep_usage,
    "upload_begin": ep_upload_begin,
    "upload_chunk": ep_upload_chunk,
    "upload_end": ep_upload_end,
    "download_chunk": ep_download_chunk,
}


def main():
    ep = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
    except ValueError:
        payload = {}
    fn = HANDLERS.get(ep)
    try:
        if fn is None:
            raise Err("未知接口：%s" % ep)
        out = fn(payload) or {}
    except Err as exc:
        out = {"error": str(exc)}
    except PermissionError as exc:
        out = {"error": "权限不足：%s" % exc}
    except FileNotFoundError as exc:
        out = {"error": "路径不存在：%s" % exc}
    except OSError as exc:
        out = {"error": "文件系统错误：%s" % exc}
    except Exception as exc:  # noqa: BLE001
        out = {"error": "%s: %s" % (type(exc).__name__, exc)}
    sys.stdout.write(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()

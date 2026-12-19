#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AMS 文件管理插件后端。

面板通过 /api/plugin/api 调这里：stdin 收一个 JSON，stdout 回一个 JSON。
端点见 plugin.json 的 "api" 段，面板只做转发，不认识任何文件语义。

安全边界：
  * 所有路径 realpath 后必须落在 P_ROOT（默认 /）之内，软链接不能逃逸；
  * 系统关键目录自身（/、/usr、/etc …）禁止删除/改名/改权限，其内部文件不限制；
  * 上传走 /tmp 临时文件 + 原子 rename，不会写出半截目标文件。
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
        if recursive:
            shutil.rmtree(real)
        else:
            os.rmdir(real)
    else:
        os.unlink(real)
    return {"path": real}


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

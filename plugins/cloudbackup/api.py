#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AMS 云存储备份 —— rclone 封装：远端管理、目录浏览、上传/下载/同步任务。

对标宝塔的「文件备份到云存储」：
  * 远端配置 = `<confdir>/plugins/cloudbackup/rclone.conf`（600，含各家密钥）；
  * 任务 = `<confdir>/plugins/cloudbackup/jobs.json`；运行历史 `runs.jsonl`；
  * 定时不在这里做：交给「计划任务」插件跑
    `ams plugin-api cloudbackup job_run '{"name":"xxx"}'`，避免两套调度打架；
  * 只做 copy/sync/lsf/about 这类安全动词，不做 delete/purge；
  * 凭据文件权限 600，列表接口对 key/secret/pass/token 一律打码。
"""

import json
import os
import re
import shutil
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "_shared"))
from ams_api import Ams, AmsError  # noqa: E402

a = Ams("cloudbackup")

DIR = os.path.join(a.conf_dir, "plugins", "cloudbackup")
RCONF = os.path.join(DIR, "rclone.conf")
JOBS = os.path.join(DIR, "jobs.json")
RUNS = os.path.join(DIR, "runs.jsonl")

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$")
PARAM_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
SECRET_WORDS = ("key", "secret", "pass", "token", "credential")
TYPES = ("s3", "b2", "webdav", "sftp", "ftp", "drive", "onedrive", "dropbox", "s3_compatible")
REQUIRED = {
    "s3": ("provider",), "b2": ("account", "key"), "webdav": ("url", "vendor"),
    "sftp": ("host", "user"), "ftp": ("host", "user"), "drive": (), "onedrive": (),
    "dropbox": (), "s3_compatible": ("endpoint",),
}
MODE_LABEL = {"sync": "同步（删多余）", "copy": "增量复制", "move": "移动"}


def rclone_bin():
    override = os.environ.get("AMS_RCLONE_BIN")
    if override:
        return override if os.path.isfile(override) and os.access(override, os.X_OK) else ""
    return a.which("rclone")


def child_env():
    """rclone 需要 HOME 和代理变量；SDK 的 run() 不继承父环境，这里显式传。"""
    keep = ("HOME", "RCLONE_CONFIG_PASS", "http_proxy", "https_proxy", "no_proxy",
            "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    for key, val in os.environ.items():
        if key.startswith("MOCK_"):
            env[key] = val
    return env


def cli(*args, **kw):
    binp = rclone_bin()
    if not binp:
        raise AmsError("没找到 rclone：先装（apt install rclone 或官方 install.sh）")
    timeout = kw.get("timeout", 60)
    argv = [binp, "--config", RCONF, "--no-check-certificate=false"]
    argv += [str(x) for x in args]
    return a.run(argv, timeout=timeout, env=child_env())


def parse_conf():
    """rclone.conf 是 ini：段名 = remote 名，段内 key = value。"""
    out = {}
    cur = None
    try:
        with open(RCONF, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return out
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            cur = line[1:-1].strip()
            out[cur] = {}
        elif "=" in line and cur:
            key, val = line.split("=", 1)
            out[cur][key.strip()] = val.strip()
    return out


def write_conf(data):
    a.mkdir(DIR, 0o700)
    lines = []
    for name in sorted(data):
        lines.append("[%s]" % name)
        for key in sorted(data[name]):
            lines.append("%s = %s" % (key, data[name][key]))
        lines.append("")
    tmp = RCONF + ".part"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    os.chmod(tmp, 0o600)
    os.replace(tmp, RCONF)


def mask_params(params):
    out = {}
    for key, val in params.items():
        if any(word in key for word in SECRET_WORDS) and val:
            out[key] = "******"
        else:
            out[key] = val
    return out


def load_jobs():
    try:
        with open(JOBS, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = {}
    return data if isinstance(data, dict) else {}


def save_jobs(data):
    a.mkdir(DIR, 0o700)
    tmp = JOBS + ".part"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, JOBS)


def push_run(entry):
    a.mkdir(DIR, 0o700)
    entry["ts"] = time.strftime("%Y-%m-%d %H:%M:%S")
    lines = []
    try:
        with open(RUNS, encoding="utf-8") as fh:
            lines = fh.read().splitlines()[-200:]
    except OSError:
        pass
    lines.append(json.dumps(entry, ensure_ascii=False))
    a.write_text(RUNS, "\n".join(lines[-200:]) + "\n", 0o600)


def human(size):
    try:
        return a.human_bytes(int(size))
    except (TypeError, ValueError):
        return "?"


# ------------------------------------------------------------------ 远端
def ep_status(payload):
    conf = parse_conf()
    ok = bool(rclone_bin())
    ver = ""
    if ok:
        res = cli("version", timeout=20)
        for line in res.out.splitlines():
            if line.startswith("rclone v"):
                ver = line.strip()
                break
    runs = []
    try:
        with open(RUNS, encoding="utf-8") as fh:
            for line in fh.read().splitlines()[-5:]:
                try:
                    runs.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return {"ok": True, "installed": ok, "version": ver, "remotes": len(conf),
            "jobs": len(load_jobs()), "recent": runs,
            "conf": RCONF, "conf_mode": oct(os.stat(RCONF).st_mode & 0o777)[2:] if os.path.isfile(RCONF) else "",
            "warn": "" if ok else "没装 rclone：远端能配但传不了文件，先 apt install rclone"}


def ep_remotes(payload):
    conf = parse_conf()
    rows = []
    for name in sorted(conf):
        params = conf[name]
        rows.append({"name": name, "type": params.get("type", ""),
                     "params": mask_params(params),
                     "required": list(REQUIRED.get(params.get("type", ""), ()))})
    return {"ok": True, "rows": rows, "total": len(rows), "types": list(TYPES)}


def ep_remote_save(payload):
    a.need_root()
    name = str(payload.get("name") or "").strip()
    if not NAME_RE.match(name):
        raise AmsError("远端名只能字母数字 _ . -（32 内，不能有空格）")
    kind = str(payload.get("type") or "").lower()
    if kind not in TYPES:
        raise AmsError("类型只能是：%s" % " / ".join(TYPES))
    params = payload.get("params") or {}
    if not isinstance(params, dict):
        raise AmsError("params 必须是键值对象")
    conf = parse_conf()
    old = conf.get(name, {})
    clean = {"type": kind}
    for key, val in params.items():
        key = str(key).strip()
        if not PARAM_RE.match(key):
            raise AmsError("参数名不合法：%s（只允许小写字母数字下划线）" % key)
        val = str(val).strip()
        if "\n" in val or "\r" in val:
            raise AmsError("参数 %s 不能含换行" % key)
        if len(val) > 500:
            raise AmsError("参数 %s 太长" % key)
        if any(word in key for word in SECRET_WORDS) and val == "******":
            if key in old:
                clean[key] = old[key]
            continue
        clean[key] = val
    for key, val in old.items():              # 未提交的旧参数保留
        if key not in clean and key != "type":
            clean[key] = val
    for need in REQUIRED[kind]:
        if not clean.get(need):
            raise AmsError("%s 类型必须填 %s" % (kind, need))
    conf[name] = clean
    write_conf(conf)
    return {"ok": True, "name": name, "msg": "已写入 rclone.conf（600）"}


def ep_remote_remove(payload):
    a.need_root()
    name = str(payload.get("name") or "")
    conf = parse_conf()
    if name not in conf:
        raise AmsError("没有这个远端：%s" % name)
    if str(payload.get("confirm") or "") != name:
        raise AmsError("需要输入远端名确认删除")
    used = [job for job, cfg in load_jobs().items() if str(cfg.get("remote", "")).split(":")[0] == name]
    if used and not payload.get("force"):
        raise AmsError("还有任务在用这个远端：%s（先删任务或加 force）" % "、".join(used))
    conf.pop(name)
    write_conf(conf)
    return {"ok": True, "removed": name}


def ep_ls(payload):
    remote = str(payload.get("remote") or "")
    if ":" not in remote:
        raise AmsError("远端路径要写成 name:bucket/path")
    name = remote.split(":", 1)[0]
    if name not in parse_conf() and name not in ("", "local"):
        raise AmsError("没有这个远端：%s" % name)
    path = remote.split(":", 1)[1]
    res = cli("lsf", remote, "--max-depth", "1", "--dirs-only", timeout=60)
    dirs = [x.rstrip("/") for x in res.out.splitlines() if x.strip()]
    res2 = cli("lsf", remote, "--max-depth", "1", "--files-only", "--format", "pst", timeout=60)
    files = []
    for line in res2.out.splitlines():
        parts = line.split(";")
        files.append({"path": parts[0] if parts else line,
                      "size": human(parts[1]) if len(parts) > 1 else "?",
                      "time": parts[2] if len(parts) > 2 else ""})
    return {"ok": True, "remote": remote, "dirs": dirs[:200], "files": files[:200],
            "err": "" if res.ok else res.first_line(), "path": path}


# ------------------------------------------------------------------ 任务
def ep_jobs(payload):
    data = load_jobs()
    rows = []
    for name in sorted(data):
        job = dict(data[name])
        job["name"] = name
        rows.append(job)
    return {"ok": True, "rows": rows, "total": len(rows), "modes": MODE_LABEL}


def ep_job_save(payload):
    a.need_root()
    name = str(payload.get("name") or "").strip()
    if not NAME_RE.match(name):
        raise AmsError("任务名只能字母数字 _ . -（32 内）")
    remote = str(payload.get("remote") or "").strip()
    local = str(payload.get("local") or "").strip()
    mode = str(payload.get("mode") or "copy").lower()
    if mode not in MODE_LABEL:
        raise AmsError("方向只能是：%s" % " / ".join(MODE_LABEL))
    if ":" not in remote:
        raise AmsError("远端路径要写成 name:bucket/path")
    rname = remote.split(":", 1)[0]
    if rname not in parse_conf():
        raise AmsError("远端 %s 还没配置" % rname)
    if not local.startswith("/"):
        raise AmsError("本地目录要用绝对路径")
    if not os.path.isdir(local):
        raise AmsError("本地目录不存在：%s" % local)
    data = load_jobs()
    data[name] = {"remote": remote, "local": local, "mode": mode,
                  "direction": str(payload.get("direction") or "upload"),
                  "enabled": bool(payload.get("enabled", True)),
                  "note": str(payload.get("note") or "")[:200]}
    save_jobs(data)
    return {"ok": True, "name": name}


def ep_job_remove(payload):
    a.need_root()
    name = str(payload.get("name") or "")
    data = load_jobs()
    if name not in data:
        raise AmsError("没有这个任务：%s" % name)
    if str(payload.get("confirm") or "") != name:
        raise AmsError("需要输入任务名确认删除")
    data.pop(name)
    save_jobs(data)
    return {"ok": True, "removed": name}


def ep_job_run(payload):
    a.need_root()
    name = str(payload.get("name") or "")
    data = load_jobs()
    if name not in data:
        raise AmsError("没有这个任务：%s" % name)
    job = data[name]
    if not job.get("enabled", True):
        raise AmsError("任务已停用")
    mode = job.get("mode", "copy")
    direction = job.get("direction", "upload")
    src, dst = (job["local"], job["remote"]) if direction == "upload" else (job["remote"], job["local"])
    if direction == "download":
        a.mkdir(job["local"], 0o755)
    start = time.time()
    verbose = ["--stats-one-line", "--stats", "10s", "--transfers", "4", "--checkers", "8"]
    res = cli(mode, src, dst, *verbose, timeout=1800)
    took = round(time.time() - start, 1)
    ok = res.ok
    push_run({"job": name, "mode": mode, "direction": direction, "ok": ok, "secs": took,
              "src": src, "dst": dst, "error": "" if ok else (res.text()[-300:] or "失败")})
    if not ok:
        raise AmsError("rclone %s 失败（%ss）：%s" % (mode, took, res.text()[-300:] or res.first_line()))
    return {"ok": True, "job": name, "secs": took,
            "stats": res.text()[-800:] if res.out else ""}


def ep_runs(payload):
    rows = []
    try:
        with open(RUNS, encoding="utf-8") as fh:
            lines = fh.read().splitlines()[-100:]
    except OSError:
        lines = []
    for line in reversed(lines):
        try:
            rows.append(json.loads(line))
        except ValueError:
            pass
    return {"ok": True, "rows": rows, "total": len(rows)}


def ep_install_rclone(payload):
    """apt 装 rclone（约 30MB），装完立刻复验。"""
    a.need_root()
    if rclone_bin():
        return {"ok": True, "msg": "已经装了：%s" % rclone_bin()}
    a.pkg_install("rclone")
    found = rclone_bin()
    if not found:
        raise AmsError("apt 装完还是找不到 rclone：可能源里没有，用官方脚本 curl https://rclone.org/install.sh | bash")
    return {"ok": True, "path": found}


ROUTES = {
    "status": ep_status, "remotes": ep_remotes, "remote_save": ep_remote_save,
    "remote_remove": ep_remote_remove, "ls": ep_ls, "jobs": ep_jobs,
    "job_save": ep_job_save, "job_remove": ep_job_remove, "job_run": ep_job_run,
    "runs": ep_runs, "install_rclone": ep_install_rclone,
}

if __name__ == "__main__":
    sys.exit(a.main(ROUTES))

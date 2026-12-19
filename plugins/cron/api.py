#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AMS 计划任务插件后端（crontab 投影）。

真源是 /etc/ams/plugins/cron.json，crontab 只是它的投影：
  * 每次 save/delete/toggle 都重写 crontab —— 保留用户自己的行，只替换带 # ams:<id> 标记的行；
  * 禁用的任务不写进 crontab，但配置留着，随时可再启用；
  * 面板不认识 cron 语义，只按 plugin.json 的 api 段转发 JSON。
"""

import json
import os
import re
import shlex
import subprocess
import sys
import time
import uuid

CONF_DIR = os.environ.get("AMS_CONF_DIR", "/etc/ams")
STORE = os.path.join(CONF_DIR, "plugins", "cron.json")
LOG_DIR = os.environ.get("AMS_LOG_DIR", "/var/log/ams") + "/cron"
MARK = "# ams:"
# 本插件写入的行长这样：<cron> (<cmd>) >> <log> 2>&1 # ams:<8位id>|<名称>
# 只认这个格式，避免误伤 timer_install 写的 "# ams:<tag>" 行
TASK_MARK_RE = re.compile(r"# ams:([0-9a-f]{8})\|")
FIELD_RE = re.compile(r"^(\*|\d{1,2}(-\d{1,2})?)(/\d{1,3})?(,(\*|\d{1,2}(-\d{1,2})?)(/\d{1,3})?)*$")
NAME_RE = re.compile(r"^[A-Za-z0-9_\u4e00-\u9fa5][A-Za-z0-9_\-. \u4e00-\u9fa5]{0,31}$")

PRESETS = [
    {"value": "* * * * *", "label": "每分钟"},
    {"value": "*/5 * * * *", "label": "每 5 分钟"},
    {"value": "*/10 * * * *", "label": "每 10 分钟"},
    {"value": "0 * * * *", "label": "每小时"},
    {"value": "0 3 * * *", "label": "每天 03:00"},
    {"value": "0 3 * * 1", "label": "每周一 03:00"},
    {"value": "0 3 1 * *", "label": "每月 1 日 03:00"},
    {"value": "0 3 * * *", "label": "每天备份"},
]


class Err(Exception):
    pass


def have(name):
    path = os.environ.get("PATH", "") + ":/usr/sbin:/sbin:/usr/bin:/bin"
    for p in path.split(":"):
        if p and os.path.exists(os.path.join(p, name)):
            return True
    return False


def crontab_bin():
    # AMS_CRONTAB 可指向一个假 crontab，便于测试时不碰真实 crontab
    override = os.environ.get("AMS_CRONTAB", "").strip()
    if override:
        return override
    for p in ("/usr/bin/crontab", "/usr/sbin/crontab", "/bin/crontab"):
        if os.path.exists(p):
            return p
    raise Err("系统没有 crontab 命令（需先安装 cron）")


def cron_available():
    try:
        return os.access(crontab_bin(), os.X_OK)
    except Err:
        return False


def load():
    try:
        with open(STORE, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("tasks", [])
    return data


def save(data):
    os.makedirs(os.path.dirname(STORE) or ".", exist_ok=True)
    tmp = STORE + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, STORE)
    os.chmod(STORE, 0o600)


def read_crontab():
    ct = crontab_bin()
    try:
        res = subprocess.run([ct, "-l"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             timeout=10, universal_newlines=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Err("读取 crontab 失败：%s" % exc)
    if res.returncode != 0 and "no crontab" not in (res.stderr or "").lower():
        raise Err("读取 crontab 失败：%s" % (res.stderr or "").strip()[:200])
    return (res.stdout or "").splitlines()


def write_crontab(lines):
    ct = crontab_bin()
    body = "\n".join(lines).strip("\n") + "\n"
    try:
        res = subprocess.run([ct, "-"], input=body, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             timeout=15, universal_newlines=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Err("写入 crontab 失败：%s" % exc)
    if res.returncode != 0:
        raise Err("写入 crontab 失败：%s" % (res.stderr or "").strip()[:200])


def check_schedule(expr):
    parts = (expr or "").split()
    if len(parts) != 5:
        raise Err("cron 表达式必须是 5 段：分 时 日 月 周")
    for field in parts:
        if not FIELD_RE.match(field):
            raise Err("cron 字段不合法：%s" % field)
    return " ".join(parts)


def log_path(task_id):
    return os.path.join(LOG_DIR, "%s.log" % task_id)


def task_line(task):
    cmd = task["cmd"].strip()
    return "%s (%s) >> %s 2>&1 %s%s|%s" % (
        task["schedule"], cmd, shlex.quote(log_path(task["id"])), MARK, task["id"], task["name"])


def project(data):
    """把启用中的任务投影到 crontab，保留用户自己的行。"""
    mine = [t for t in data["tasks"] if t.get("enabled")]
    keep = [ln for ln in read_crontab() if not TASK_MARK_RE.search(ln)]
    keep = [ln for ln in keep if ln.strip()]
    lines = keep + [task_line(t) for t in mine]
    write_crontab(lines)


# ----------------------------------------------------------------- 端点
def ep_list(_payload):
    data = load()
    out = []
    for t in data["tasks"]:
        lp = log_path(t["id"])
        try:
            st = os.stat(lp)
            last = st.st_mtime
            log_size = st.st_size
        except OSError:
            last, log_size = 0, 0
        out.append({"id": t["id"], "name": t["name"], "schedule": t["schedule"],
                    "cmd": t["cmd"], "enabled": bool(t.get("enabled")),
                    "last_run": int(last), "log_size": log_size,
                    "created": t.get("created", 0)})
    out.sort(key=lambda x: (not x["enabled"], x["name"]))
    return {"tasks": out, "cron": cron_available(), "store": STORE,
            "presets": PRESETS}


def ep_save(payload):
    name = str(payload.get("name") or "").strip()
    cmd = str(payload.get("cmd") or "").strip()
    schedule = check_schedule(str(payload.get("schedule") or ""))
    if not NAME_RE.match(name):
        raise Err("任务名不合法（1-32 字，字母数字下划线中文）")
    if not cmd:
        raise Err("命令不能为空")
    if "\n" in cmd or MARK in cmd:
        raise Err("命令不能包含换行或 # ams: 标记")
    if len(cmd) > 1000:
        raise Err("命令过长")

    data = load()
    tid = str(payload.get("id") or "").strip()
    enabled = bool(payload.get("enabled", True))
    now = int(time.time())
    target = None
    for t in data["tasks"]:
        if t["id"] == tid:
            target = t
            break
    if target is None:
        target = {"id": uuid.uuid4().hex[:8], "created": now}
        data["tasks"].append(target)
    target.update({"name": name, "cmd": cmd, "schedule": schedule, "enabled": enabled,
                   "updated": now})
    os.makedirs(LOG_DIR, exist_ok=True)
    save(data)
    project(data)
    return {"id": target["id"], "tasks": ep_list({})["tasks"]}


def ep_delete(payload):
    tid = str(payload.get("id") or "")
    data = load()
    before = len(data["tasks"])
    data["tasks"] = [t for t in data["tasks"] if t["id"] != tid]
    if len(data["tasks"]) == before:
        raise Err("任务不存在")
    save(data)
    project(data)
    try:
        os.unlink(log_path(tid))
    except OSError:
        pass
    return {"tasks": ep_list({})["tasks"]}


def ep_toggle(payload):
    tid = str(payload.get("id") or "")
    enabled = bool(payload.get("enabled"))
    data = load()
    hit = False
    for t in data["tasks"]:
        if t["id"] == tid:
            t["enabled"] = enabled
            hit = True
    if not hit:
        raise Err("任务不存在")
    save(data)
    project(data)
    return {"tasks": ep_list({})["tasks"]}


def ep_run(payload):
    tid = str(payload.get("id") or "")
    data = load()
    task = None
    for t in data["tasks"]:
        if t["id"] == tid:
            task = t
    if task is None:
        raise Err("任务不存在")
    os.makedirs(LOG_DIR, exist_ok=True)
    lp = log_path(tid)
    cmd = "cd / && ( %s ) >> %s 2>&1" % (task["cmd"], shlex.quote(lp))
    try:
        subprocess.Popen(["/bin/sh", "-c", cmd], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        raise Err("执行失败：%s" % exc)
    time.sleep(0.6)
    return {"id": tid, "started": True}


def ep_logs(payload):
    tid = str(payload.get("id") or "")
    if not tid or not re.match(r"^[a-f0-9]{1,16}$", tid):
        raise Err("任务 id 不合法")
    lp = log_path(tid)
    lines = max(20, min(int(payload.get("lines") or 200), 2000))
    if not os.path.exists(lp):
        return {"text": "", "path": lp}
    try:
        with open(lp, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            back = min(size, 256 * 1024)
            fh.seek(size - back)
            raw = fh.read().decode("utf-8", "replace")
    except OSError as exc:
        raise Err("读取日志失败：%s" % exc)
    return {"text": "\n".join(raw.splitlines()[-lines:]), "path": lp, "size": size}


def ep_presets(_payload):
    return {"presets": PRESETS}


def ep_export(_payload):
    """导出为 crontab 片段，方便迁移到别的机器。"""
    data = load()
    return {"text": "\n".join(task_line(t) for t in data["tasks"] if t.get("enabled"))}


HANDLERS = {
    "list": ep_list,
    "save": ep_save,
    "delete": ep_delete,
    "toggle": ep_toggle,
    "run": ep_run,
    "logs": ep_logs,
    "presets": ep_presets,
    "export": ep_export,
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
    except Exception as exc:  # noqa: BLE001
        out = {"error": "%s: %s" % (type(exc).__name__, exc)}
    sys.stdout.write(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()

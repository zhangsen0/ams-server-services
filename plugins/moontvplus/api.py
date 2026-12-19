#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MoonTVPlus 插件后端：用 Docker Engine API 编排 moontv-core + 存储后端。

只做两件事：把配置变成两个容器（core + Kvrocks/Redis），把结果读回来。
不走 docker CLI，也不写 compose 文件 —— 容器参数全在这里，改配置 = 重建容器。

约定：
  * 容器名固定 moontv-core / moontv-kvrocks / moontv-redis，label ams.plugin=moontvplus
  * 网络 moontv-net（bridge）；core 用 KVROCKS_URL=redis://moontv-kvrocks:6666 找后端
  * 数据只落 P_DATA_DIR/<storage>，重建容器不动数据
  * 密码只出现在容器 env 与 600 的 moontvplus.env 里，回给前端一律打码
"""

import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "_shared"))
from ams_api import Ams, AmsError  # noqa: E402
from docker_client import Dockerd, Err, demux, q  # noqa: E402

a = Ams("moontvplus")

CORE = "moontv-core"
PLUGIN = "moontvplus"
NET = "moontv-net"
LABELS = {"ams.plugin": PLUGIN}

# 三种存储后端：upstash 是外部的，没有容器
BACKENDS = {
    "kvrocks": {"name": "moontv-kvrocks", "image": "apache/kvrocks:2.11",
                "data": "/var/lib/kvrocks", "url_key": "KVROCKS_URL",
                "url": "redis://moontv-kvrocks:6666", "port": 6666},
    "redis": {"name": "moontv-redis", "image": "redis:7-alpine",
              "data": "/data", "url_key": "REDIS_URL",
              "url": "redis://moontv-redis:6379", "port": 6379},
}
ALL_BACKEND_NAMES = [b["name"] for b in BACKENDS.values()]

# 与 docker 插件共用 P_HOST（同一个守护进程）；没装 docker 插件时回落默认 unix socket
D = Dockerd(os.path.join(a.conf_dir, "plugins", "docker.env"), default_timeout=20)

LOG_MAX = 64 * 1024
SECRET_KEYS = ("password", "cron_pass", "upstash_token")


# ---------------------------------------------------------------- 配置
def conf():
    """读 moontvplus.env；缺省值与 install 表单一致。"""
    storage = a.conf("P_STORAGE", "kvrocks").strip().lower()
    return {
        "port": a.conf_int("P_PORT", 3000, 1, 65535),
        "storage": storage,
        "user": a.conf("P_USER", "admin"),
        "password": a.conf("P_PASSWORD", ""),
        "site_name": a.conf("P_SITE_NAME", "MoonTV"),
        "site_base": a.conf("P_SITE_BASE", ""),
        "announce": a.conf("P_ANNOUNCE", ""),
        "data_dir": a.conf("P_DATA_DIR", os.path.join(a.prefix, "moontv-data")),
        "image": a.conf("P_IMAGE", "ghcr.io/mtvpls/moontvplus:latest"),
        "backend_image": a.conf("P_BACKEND_IMAGE", ""),
        "cron_pass": a.conf("P_CRON_PASS", ""),
        "upstash_url": a.conf("P_UPSTASH_URL", ""),
        "upstash_token": a.conf("P_UPSTASH_TOKEN", ""),
    }


def public_conf(c):
    """给前端的配置：密钥只看有没有，不给值。"""
    out = dict(c)
    for key in SECRET_KEYS:
        out[key] = "***" if c.get(key) else ""
    return out


def _installed():
    if not os.path.isfile(a.env_file):
        raise AmsError("插件还没安装")


# ---------------------------------------------------------------- Engine API
def _err(exc, what):
    msg = str(exc)
    if "socket 不存在" in msg or "连不上守护进程" in msg:
        return AmsError("%s：Docker 守护进程连不上（dockerd 没跑？）%s" % (what, msg))
    return AmsError("%s：%s" % (what, msg))


def inspect(name):
    """拿一个容器（可能不存在 → None）。"""
    try:
        _, data = D.call("GET", "/containers/%s/json" % q(name), timeout=15, ok_codes=(200,))
    except Err as exc:
        if "→ 404" in str(exc):
            return None
        raise _err(exc, "查询容器 %s" % name) from None
    try:
        return json.loads(data.decode("utf-8", "replace"))
    except ValueError:
        raise AmsError("inspect %s 返回的不是 JSON" % name) from None


def brief(name):
    """容器状态摘要（给 status 用）。"""
    if not name:
        return {"name": "", "exists": False, "state": "external", "running": False}
    data = inspect(name)
    if not data:
        return {"name": name, "exists": False, "state": "absent", "running": False}
    st = data.get("State") or {}
    cfg = data.get("Config") or {}
    running = bool(st.get("Running"))
    return {
        "name": name,
        "exists": True,
        "state": "running" if running else (st.get("Status") or "exited"),
        "running": running,
        "image": cfg.get("Image") or data.get("Image") or "",
        "started_at": st.get("StartedAt") or "",
        "exit_code": st.get("ExitCode", 0),
        "oom": bool(st.get("OOMKilled")),
    }


def split_image(image):
    if "@" in image:
        return image.split("@", 1)
    tail = image.rsplit("/", 1)[-1]
    if ":" in tail:
        return image.rsplit(":", 1)
    return image, "latest"


def pull(image, timeout=600):
    repo, tag = split_image(image)
    path = "/images/create?fromImage=%s&tag=%s" % (q(repo), q(tag))
    try:
        _, data = D.call("POST", path, timeout=timeout, raw_limit=4 * 1024 * 1024)
    except Err as exc:
        raise _err(exc, "拉取 %s" % image) from None
    status, err, layers = "", "", set()
    for line in data.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if obj.get("error"):
            err = str(obj["error"])[:300]
        if obj.get("errorDetail"):
            err = str((obj.get("errorDetail") or {}).get("message") or err)[:300]
        if obj.get("status"):
            status = str(obj["status"])
        if obj.get("id"):
            layers.add(str(obj["id"]))
    if err:
        raise AmsError("拉取 %s 失败：%s" % (image, err))
    return {"image": image, "layers": len(layers), "status": status or "完成"}


def ensure_network():
    try:
        D.call("POST", "/networks/create",
               {"Name": NET, "Driver": "bridge", "CheckDuplicate": True},
               timeout=30, ok_codes=(200, 201, 409))
    except Err as exc:
        raise _err(exc, "建网络 %s" % NET) from None


def create_container(name, body):
    try:
        res = D.call_json("POST", "/containers/create?name=%s" % q(name), body,
                          timeout=60, ok_codes=(201,))
    except Err as exc:
        msg = str(exc)
        if "→ 409" in msg:
            raise AmsError("容器 %s 已存在（同名冲突）：先卸载或换名字" % name) from None
        raise _err(exc, "创建容器 %s" % name) from None
    return res.get("Id", "")


def remove_container(name, timeout=60):
    if inspect(name) is None:
        return False
    try:
        D.call("DELETE", "/containers/%s?force=1" % q(name), timeout=timeout, ok_codes=(200, 204, 404))
    except Err as exc:
        raise _err(exc, "删除容器 %s" % name) from None
    return True


def start_container(name, timeout=60):
    try:
        D.call("POST", "/containers/%s/start" % q(name), timeout=timeout, ok_codes=(204, 304))
    except Err as exc:
        raise _err(exc, "启动 %s" % name) from None


def stop_container(name, timeout=60):
    try:
        D.call("POST", "/containers/%s/stop?t=10" % q(name), timeout=timeout, ok_codes=(204, 304))
    except Err as exc:
        raise _err(exc, "停止 %s" % name) from None


def restart_container(name, timeout=90):
    try:
        D.call("POST", "/containers/%s/restart?t=10" % q(name), timeout=timeout, ok_codes=(204, 304))
    except Err as exc:
        raise _err(exc, "重启 %s" % name) from None


# ---------------------------------------------------------------- 容器参数
def core_env(c):
    env = [
        "USERNAME=%s" % c["user"],
        "PASSWORD=%s" % c["password"],
        "NEXT_PUBLIC_STORAGE_TYPE=%s" % c["storage"],
        "NEXT_PUBLIC_SITE_NAME=%s" % c["site_name"],
        "CRON_PASSWORD=%s" % c["cron_pass"],
    ]
    be = BACKENDS.get(c["storage"])
    if be:
        env.append("%s=%s" % (be["url_key"], be["url"]))
    if c["storage"] == "upstash":
        env.append("UPSTASH_URL=%s" % c["upstash_url"])
        if c["upstash_token"]:
            env.append("UPSTASH_TOKEN=%s" % c["upstash_token"])
    if c["site_base"]:
        env.append("SITE_BASE=%s" % c["site_base"])
    if c["announce"]:
        env.append("ANNOUNCEMENT=%s" % c["announce"])
    return env


def core_body(c):
    return {
        "Image": c["image"],
        "Env": core_env(c),
        "Labels": dict(LABELS, **{"ams.role": "core"}),
        "ExposedPorts": {"3000/tcp": {}},
        "HostConfig": {
            "PortBindings": {"3000/tcp": [{"HostIp": "0.0.0.0", "HostPort": str(c["port"])}]},
            "RestartPolicy": {"Name": "unless-stopped"},
            "NetworkMode": NET,
        },
        "NetworkingConfig": {"EndpointsConfig": {NET: {"Aliases": [CORE]}}},
    }


def backend_body(c, be):
    bdir = os.path.join(c["data_dir"], c["storage"])
    return {
        "Image": c["backend_image"] or be["image"],
        "Labels": dict(LABELS, **{"ams.role": "backend"}),
        "ExposedPorts": {"%d/tcp" % be["port"]: {}},
        "HostConfig": {
            "Binds": ["%s:%s" % (bdir, be["data"])],
            "RestartPolicy": {"Name": "unless-stopped"},
            "NetworkMode": NET,
        },
        "NetworkingConfig": {"EndpointsConfig": {NET: {"Aliases": [be["name"]]}}},
    }


def do_deploy(c, pull_images=True):
    """建网络 → 清旧容器 → 起后端 → 起 core。幂等：重复调用就是重建。"""
    if not c["password"]:
        raise AmsError("还没设置站长密码：先保存配置")
    if c["storage"] not in ("kvrocks", "redis", "upstash"):
        raise AmsError("存储后端不合法：%s" % c["storage"])
    if c["storage"] == "upstash" and not c["upstash_url"]:
        raise AmsError("存储后端 upstash 需要 UPSTASH_URL")
    be = BACKENDS.get(c["storage"])
    steps = []

    if pull_images:
        images = [c["image"]] + ([c["backend_image"] or be["image"]] if be else [])
        for img in images:
            r = pull(img)
            steps.append("拉取 %s（%d 层）" % (img, r["layers"]))

    ensure_network()
    steps.append("网络 %s 就绪" % NET)

    os.makedirs(c["data_dir"], 0o700, exist_ok=True)
    if be:
        os.makedirs(os.path.join(c["data_dir"], c["storage"]), 0o700, exist_ok=True)

    for name in [CORE] + ALL_BACKEND_NAMES:
        if remove_container(name):
            steps.append("移除旧容器 %s" % name)

    if be:
        create_container(be["name"], backend_body(c, be))
        start_container(be["name"])
        steps.append("启动 %s（%s）" % (be["name"], c["backend_image"] or be["image"]))

    create_container(CORE, core_body(c))
    start_container(CORE)
    steps.append("启动 %s（端口 %d）" % (CORE, c["port"]))
    return steps


# ---------------------------------------------------------------- HTTP 探活
def http_probe(port, timeout=3):
    t0 = time.time()
    req = urllib.request.Request("http://127.0.0.1:%d/" % port, method="GET",
                                 headers={"User-Agent": "ams-moontvplus/1.0"})
    try:
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                code = resp.status
        except urllib.error.HTTPError as exc:
            code = exc.code
        return {"ok": 200 <= code < 500, "code": code,
                "ms": int((time.time() - t0) * 1000)}
    except Exception as exc:  # noqa: BLE001 - 探活失败就是失败，别抛栈
        return {"ok": False, "code": 0, "ms": int((time.time() - t0) * 1000),
                "error": str(exc)[:120]}


# ---------------------------------------------------------------- 端点
def ep_status(_payload):
    c = conf()
    installed = bool(a.env_all())
    core = brief(CORE)
    be = BACKENDS.get(c["storage"])
    backend = brief(be["name"]) if be else {"name": "", "exists": False,
                                            "state": "external", "running": False}
    deployed = bool(core.get("running")) and (bool(backend.get("running")) if be else True)
    out = {
        "installed": installed,
        "deployed": deployed,
        "storage": c["storage"],
        "port": c["port"],
        "site_name": c["site_name"],
        "url": "http://127.0.0.1:%d" % c["port"],
        "core": core,
        "backend": backend,
        "config": public_conf(c),
    }
    if deployed:
        out["http"] = http_probe(c["port"])
    return out


def ep_config(_payload):
    return {"config": public_conf(conf()), "installed": bool(a.env_all())}


def ep_deploy(_payload):
    a.need_root()
    _installed()
    c = conf()
    steps = do_deploy(c, pull_images=True)
    return {"ok": True, "steps": steps, "status": ep_status({})}


def ep_upgrade(_payload):
    a.need_root()
    _installed()
    c = conf()
    steps = do_deploy(c, pull_images=True)
    return {"ok": True, "steps": steps, "status": ep_status({})}


def ep_probe(_payload):
    c = conf()
    core = brief(CORE)
    out = {"core": core, "port": c["port"]}
    if core.get("running"):
        out["http"] = http_probe(c["port"])
    else:
        out["http"] = {"ok": False, "code": 0, "ms": 0, "error": "容器没在跑"}
    return out


def ep_svc(payload):
    a.need_root()
    _installed()
    act = str(payload.get("action") or "").strip().lower()
    if act not in ("start", "stop", "restart"):
        raise AmsError("action 只能是 start / stop / restart")
    c = conf()
    be = BACKENDS.get(c["storage"])
    order = ([be["name"]] if be else []) + [CORE]      # 后端起在前、停在后
    if act == "stop":
        order = list(reversed(order))
    done, missing = [], []
    for name in order:
        if inspect(name) is None:
            missing.append(name)
            continue
        if act == "start":
            start_container(name)
        elif act == "stop":
            stop_container(name)
        else:
            restart_container(name)
        done.append(name)
    if not done:
        raise AmsError("容器还没部署（%s）：先在面板点「部署站点」" % ", ".join(missing))
    return {"ok": True, "action": act, "done": done, "missing": missing}


def ep_logs(payload):
    _installed()
    role = str(payload.get("role") or "core").strip().lower()
    if role not in ("core", "backend"):
        raise AmsError("role 只能是 core / backend")
    c = conf()
    if role == "core":
        name = CORE
    else:
        be = BACKENDS.get(c["storage"])
        if not be:
            raise AmsError("当前存储后端 %s 在外部，没有本地日志" % c["storage"])
        name = be["name"]
    try:
        tail = int(payload.get("tail") or 200)
    except (TypeError, ValueError):
        tail = 200
    tail = max(20, min(2000, tail))
    if inspect(name) is None:
        raise AmsError("容器 %s 不存在" % name)
    try:
        _, data = D.call("GET", "/containers/%s/logs?stdout=1&stderr=1&tail=%d&timestamps=0"
                         % (q(name), tail), timeout=25)
    except Err as exc:
        raise _err(exc, "读日志 %s" % name) from None
    stdout, stderr = demux(data)
    text = (stdout + stderr)[-LOG_MAX:]
    return {"name": name, "tail": tail, "stdout": stdout[-LOG_MAX:],
            "stderr": stderr[-LOG_MAX:], "text": text}


def _pick(payload, key, current):
    """表单值：缺失或打码占位（***）时沿用当前值。"""
    if key not in payload or payload[key] is None:
        return current
    val = str(payload[key]).strip()
    if key in SECRET_KEYS and val in ("", "***"):
        return current
    return val


def ep_save_config(payload):
    """把表单写回 env 并重建容器（不拉镜像，快）。"""
    a.need_root()
    _installed()
    cur = conf()
    args = ["run.sh", "install"]
    for key in ("port", "storage", "user", "password", "site_name", "site_base", "announce",
                "data_dir", "image", "backend_image", "cron_pass", "upstash_url", "upstash_token"):
        args.append("P_%s=%s" % (key.upper(), _pick(payload, key, cur[key])))
    run_sh = os.path.join(a.prefix, "plugins", "moontvplus", "run.sh")
    res = a.run([run_sh] + args[1:], timeout=60, env={
        "AMS_CONF_DIR": a.conf_dir, "AMS_PREFIX": a.prefix,
        "AMS_LOG_DIR": a.log_dir, "AMS_DRY_RUN": "0",
    })
    if not res.ok:
        raise AmsError(res.first_line() or "配置保存失败")
    a._env = None                     # 让 conf() 重新读
    c = conf()
    steps = do_deploy(c, pull_images=False)
    return {"ok": True, "steps": steps, "status": ep_status({})}


def ep_uninstall(payload):
    a.need_root()
    _installed()
    if str(payload.get("confirm") or "") != PLUGIN:
        raise AmsError("卸载不可恢复：把确认词 %s 填进确认框再提交" % PLUGIN)
    keep_data = payload.get("keep_data", True)
    steps = []
    for name in [CORE] + ALL_BACKEND_NAMES:
        if remove_container(name):
            steps.append("删除容器 %s" % name)
    try:
        D.call("DELETE", "/networks/%s" % q(NET), timeout=30, ok_codes=(200, 204, 404))
        steps.append("删除网络 %s" % NET)
    except Err as exc:
        if "→ 404" not in str(exc):
            raise _err(exc, "删除网络 %s" % NET) from None
    data_dir = conf()["data_dir"]
    removed = ""
    if not keep_data:
        if len(data_dir.strip("/").split("/")) < 2:
            raise AmsError("数据目录太靠近根（%s），拒绝删除" % data_dir)
        if os.path.isdir(data_dir):
            shutil.rmtree(data_dir, ignore_errors=True)
            removed = data_dir
            steps.append("删除数据目录 %s" % data_dir)
    return {"ok": True, "steps": steps, "kept_data": bool(keep_data),
            "data_dir": data_dir, "removed_data_dir": removed}


ROUTES = {
    "status": ep_status,
    "config": ep_config,
    "deploy": ep_deploy,
    "upgrade": ep_upgrade,
    "svc": ep_svc,
    "logs": ep_logs,
    "save_config": ep_save_config,
    "probe_http": ep_probe,
    "uninstall": ep_uninstall,
}

if __name__ == "__main__":
    a.main(ROUTES)

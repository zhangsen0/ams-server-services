#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""长任务（apply / 部署 / 升级）：一个后台进程 + 一份脱敏日志 + 状态查询。

任务本身是一次 subprocess，面板只负责起、看、停，不解析业务输出。"""

import os
import re
import subprocess
import time

from core import *  # noqa: F401,F403

# ---------------------------------------------------------------- jobs
def job_state():
    with JOB_LOCK:
        proc = JOB["proc"]
        running = proc is not None and proc.poll() is None
        code = None
        if proc is not None and not running:
            code = proc.returncode
        elif JOB["dry_done"]:
            code = 0
        return {
            "running": running,
            "exit": code,
            "started": JOB["started"],
            "log": tail(JOB["log"], 160),
            "dry_run": DRY_RUN,
        }


SECRET_ARGS = {"--argo-token", "--panel-pass"}


SECRET_ASSIGN = re.compile(r"^(P_[A-Z0-9_]*(?:TOKEN|PASS|SECRET)[A-Z0-9_]*)=(.+)$")


def mask_cmd(cmd):
    """日志里隐去敏感参数值，避免 token 明文落盘。"""
    out = []
    hide = False
    for item in cmd:
        if hide:
            out.append("****")
            hide = False
            continue
        m = SECRET_ASSIGN.match(str(item))
        if m:
            out.append(m.group(1) + "=****")
            continue
        out.append(item)
        if item in SECRET_ARGS:
            hide = True
    return " ".join(out)


def start_apply(payload):
    protocols = payload.get("protocols") or []
    if not isinstance(protocols, list) or not protocols:
        raise ValueError("至少选择一个节点")
    protocols = [str(p) for p in protocols]
    for key in protocols:
        if key not in PROTO_KEYS:
            raise ValueError(f"未知协议：{key}")
    ports = payload.get("ports") or {}
    if not isinstance(ports, dict):
        raise ValueError("ports 必须是对象")
    seen = set()
    cmd = [AMS_BIN, "apply", "--protocols", ",".join(protocols)]
    src = str(payload.get("source") or "").strip()
    if src:
        if not re.match(r"^[A-Za-z0-9._/-]{1,64}$", src):
            raise ValueError("内核源名称不合法")
        cmd += ["--source", src]
    for key in protocols:
        raw = ports.get(key, "")
        try:
            port = int(str(raw).strip()) if str(raw).strip() else 0
        except ValueError:
            raise ValueError(f"{key} 端口不是数字") from None
        if port < 1 or port > 65535:
            raise ValueError(f"{key} 端口无效")
        if port in seen:
            raise ValueError(f"端口 {port} 重复")
        seen.add(port)
        cmd += ["--port", f"{key}={port}"]

    uuid = str(payload.get("uuid", "")).strip()
    if uuid and not re.match(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$", uuid):
        raise ValueError("UUID 格式不正确")
    if uuid:
        cmd += ["--uuid", uuid]
    name = str(payload.get("name", "")).strip()
    if name:
        if not re.match(r"^[A-Za-z0-9._-]{1,32}$", name):
            raise ValueError("名称前缀只能包含字母、数字、点、下划线、连字符")
        cmd += ["--name", name]
    argo = str(payload.get("argo", "")).strip()
    if argo and argo not in ("vmpt", "vwpt", "vxpt"):
        raise ValueError("Argo 协议无效")
    if argo:
        if argo not in protocols:
            raise ValueError("Argo 所用协议未被选中")
        cmd += ["--argo", argo]
        domain = str(payload.get("argo_domain", "")).strip()
        token = str(payload.get("argo_token", "")).strip()
        if domain or token:
            if not (domain and token):
                raise ValueError("固定隧道需要域名和 Token")
            if not re.match(r"^[A-Za-z0-9.-]{1,253}$", domain):
                raise ValueError("Argo 域名格式不正确")
            if not re.match(r"^[A-Za-z0-9._~+/=-]{1,4096}$", token):
                raise ValueError("Argo Token 含非法字符")
            cmd += ["--argo-domain", domain, "--argo-token", token]
    else:
        cmd.append("--no-argo")
    warp = str(payload.get("warp", "")).strip()
    if warp:
        if not re.match(r"^[a-z0-9]{1,8}$", warp):
            raise ValueError("WARP 参数无效")
        cmd += ["--warp", warp]
    else:
        cmd.append("--no-warp")
    # ws/CDN 回源域名：域名解析到 CF 时，订阅里的 ws host 用它替代服务器 IP
    cdnym = str(payload.get("cdnym", "")).strip()
    if cdnym:
        if not re.match(r"^[A-Za-z0-9.-]{1,253}$", cdnym) or "." not in cdnym:
            raise ValueError("ws/CDN 域名格式不正确")
        cmd += ["--cdnym", cdnym]
    else:
        cmd.append("--no-cdnym")

    with JOB_LOCK:
        proc = JOB["proc"]
        if proc is not None and proc.poll() is None:
            raise RuntimeError("已有部署任务在运行")
        if not DRY_RUN and not os.access(AMS_BIN, os.X_OK):
            raise RuntimeError(f"找不到可执行的 ams：{AMS_BIN}")
        os.makedirs(os.path.dirname(JOB["log"]), exist_ok=True)
        with open(JOB["log"], "wb") as fh:
            fh.write(("$ " + mask_cmd(cmd) + "\n\n").encode())
        JOB["started"] = int(time.time())
        JOB["dry_done"] = False
        JOB["code"] = None
        if DRY_RUN:
            with open(JOB["log"], "ab") as fh:
                fh.write(b"[dry-run] command not executed\n")
            JOB["proc"] = None
            JOB["dry_done"] = True
            JOB["code"] = 0
            return
        logf = open(JOB["log"], "ab")
        try:
            JOB["proc"] = subprocess.Popen(
                cmd,
                stdout=logf,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
                cwd="/",
            )
        finally:
            logf.close()

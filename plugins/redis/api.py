#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AMS Redis 管理 —— 状态、键浏览、慢日志、白名单配置、密码与持久化。

对标宝塔的「Redis」模块，但**只管连接和配置**，不内置可视化 IDE：
  * 连接信息真源 `<confdir>/plugins/redis.env`（600）；密码只经 REDISCLI_AUTH
    环境变量传给 redis-cli，**不进 argv**（ps 看不到）；
  * 能改的配置走白名单（maxmemory / maxmemory-policy / timeout / save /
    appendonly），避免把 datadir、bind、protected-mode 改坏导致实例起不来；
  * flushdb / del 这类破坏性操作要显式确认词；
  * 用系统 redis-server（apt 装），不自己编译。
"""

import json
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "_shared"))
from ams_api import Ams, AmsError  # noqa: E402

a = Ams("redis")

UNIT = os.environ.get("AMS_REDIS_UNIT") or "redis-server"
KEY_PATTERNS = {
    "maxmemory": r"^\d+([kmg]b)?$|^0$",
    "maxmemory-policy": r"^(noeviction|allkeys-lru|allkeys-lfu|allkeys-random|volatile-lru|volatile-lfu|volatile-random|volatile-ttl)$",
    "timeout": r"^\d{1,5}$",
    "save": r"^(\d+ \d+ ?)*$",
    "appendonly": r"^(yes|no)$",
}
POLICIES = ["noeviction", "allkeys-lru", "allkeys-lfu", "allkeys-random",
            "volatile-lru", "volatile-lfu", "volatile-random", "volatile-ttl"]


def envget(key, default=""):
    try:
        with open(a.env_file, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() == key:
                    return v.strip().strip("'\"")
    except OSError:
        pass
    return default


def envput(pairs):
    """原子写回 env（600），只覆盖给定键，保留其它行。"""
    lines, seen = [], set()
    try:
        with open(a.env_file, encoding="utf-8") as fh:
            for line in fh.read().splitlines():
                key = line.split("=", 1)[0].strip() if "=" in line else ""
                if key in pairs:
                    lines.append("%s=%s" % (key, pairs[key]))
                    seen.add(key)
                elif line.strip():
                    lines.append(line)
    except OSError:
        pass
    for key, val in pairs.items():
        if key not in seen:
            lines.append("%s=%s" % (key, val))
    a.write_text(a.env_file, "\n".join(lines) + "\n", 0o600)


def host():
    return envget("P_HOST", "127.0.0.1") or "127.0.0.1"


def port():
    try:
        return max(1, min(int(envget("P_PORT", "6379")), 65535))
    except ValueError:
        return 6379


def password():
    return envget("P_PASSWORD", "")


def cli_bin():
    override = os.environ.get("AMS_REDIS_CLI_BIN")
    if override:
        return override if os.path.isfile(override) and os.access(override, os.X_OK) else ""
    return a.which("redis-cli")


def cli(*args, **kw):
    binp = cli_bin()
    if not binp:
        raise AmsError("没找到 redis-cli：先在「软件商店」装 redis（apt install redis-tools）")
    timeout = kw.get("timeout", 15)
    env = dict(os.environ)
    pw = password()
    if pw:
        env["REDISCLI_AUTH"] = pw          # 密码走环境变量，不进 argv
    argv = [binp, "-h", host(), "-p", str(port()), "--no-auth-warning"] + [str(x) for x in args]
    return a.run(argv, timeout=timeout, env=env)


def cli_ok(*args, **kw):
    res = cli(*args, **kw)
    if not res.ok:
        msg = (res.first_line() or res.err.strip() or "redis-cli 执行失败")
        low = msg.lower()
        if "noauth" in low or "wrongpass" in low or "invalid password" in low:
            raise AmsError("Redis 认证失败：密码不对（去「设置」改连接密码）")
        if "connection refused" in low or "could not connect" in low:
            raise AmsError("连不上 Redis %s:%d，先确认服务在跑" % (host(), port()))
        raise AmsError("Redis 错误：%s" % msg)
    return res


def info_dict():
    res = cli_ok("INFO")
    out = {}
    for line in res.out.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        key, val = line.split(":", 1)
        out[key] = val
    return out


def human_rate(hits, misses):
    try:
        total = int(hits) + int(misses)
        return round(100.0 * int(hits) / total, 1) if total else 0.0
    except (TypeError, ValueError):
        return 0.0


# ------------------------------------------------------------------ 端点
def ep_status(payload):
    if not cli_bin():
        return {"ok": True, "installed": False, "running": False,
                "warn": "没装 redis：apt install redis-server（或到「软件商店」装），装完回这页刷新"}
    ping = cli("PING")
    running = ping.ok and "PONG" in ping.out
    if not running:
        return {"ok": True, "installed": True, "running": False,
                "state": a.svc_state(UNIT),
                "warn": "Redis 没响应：%s" % (ping.first_line() or ping.err.strip() or "PING 失败")}
    try:
        info = info_dict()
    except AmsError as exc:
        return {"ok": True, "installed": True, "running": False, "state": a.svc_state(UNIT),
                "warn": str(exc)}
    db = cli("DBSIZE")
    try:
        keys = int(db.out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        keys = 0
    used = int(info.get("used_memory") or 0)
    return {
        "ok": True, "installed": True, "running": True, "state": a.svc_state(UNIT),
        "host": host(), "port": port(), "auth": bool(password()),
        "version": info.get("redis_version") or "",
        "mode": info.get("redis_mode") or "",
        "uptime_days": round(int(info.get("uptime_in_seconds") or 0) / 86400.0, 1),
        "used_memory": used, "used_memory_human": info.get("used_memory_human") or a.human_bytes(used),
        "maxmemory": int(info.get("maxmemory") or 0),
        "maxmemory_policy": info.get("maxmemory_policy") or "",
        "keys": keys, "expires": int(info.get("expires") or 0),
        "connected_clients": int(info.get("connected_clients") or 0),
        "total_commands": int(info.get("total_commands_processed") or 0),
        "hit_rate": human_rate(info.get("keyspace_hits"), info.get("keyspace_misses")),
        "evicted": int(info.get("evicted_keys") or 0),
        "rejected": int(info.get("rejected_connections") or 0),
    }


def ep_keys(payload):
    pattern = str(payload.get("match") or "*")[:200]
    try:
        count = max(1, min(int(payload.get("count") or 100), 1000))
    except (TypeError, ValueError):
        count = 100
    cursor = str(payload.get("cursor") or "0")
    res = cli_ok("SCAN", cursor, "MATCH", pattern, "COUNT", count)
    lines = res.out.splitlines()
    if len(lines) < 2:
        return {"ok": True, "cursor": "0", "keys": [], "rows": []}
    keys = lines[1:]
    rows = []
    if keys and payload.get("meta"):
        for key in keys[:20]:            # 逐个 TYPE/TTL，20 个以内控制延迟
            rows.append({"key": key,
                         "type": cli("TYPE", key).out.strip() or "?",
                         "ttl": cli("TTL", key).out.strip() or "-1"})
    else:
        rows = [{"key": k, "type": "", "ttl": ""} for k in keys]
    return {"ok": True, "cursor": lines[0].strip(), "keys": keys, "rows": rows,
            "total": len(keys)}


def ep_key_get(payload):
    key = a.need_str(payload, "key", maxlen=512)
    kind = cli_ok("TYPE", key).out.strip().splitlines()[-1]
    if kind == "none":
        raise AmsError("键不存在：%s" % key)
    ttl = cli("TTL", key).out.strip().splitlines()[-1]
    limit = 200
    if kind == "string":
        val = cli_ok("GET", key).out
    elif kind == "hash":
        val = cli_ok("HGETALL", key).out
    elif kind == "list":
        val = cli_ok("LRANGE", key, 0, limit - 1).out
    elif kind == "set":
        val = cli_ok("SMEMBERS", key).out
    elif kind == "zset":
        val = cli_ok("ZRANGE", key, 0, limit - 1, "WITHSCORES").out
    elif kind == "stream":
        val = cli_ok("XRANGE", key, "-", "+", "COUNT", limit).out
    else:
        val = cli_ok("DUMP", key).out
    return {"ok": True, "key": key, "type": kind, "ttl": ttl,
            "value": val[:20000], "truncated": len(val) > 20000, "bytes": len(val)}


def ep_key_set(payload):
    a.need_root()
    key = a.need_str(payload, "key", maxlen=512)
    val = str(payload.get("value") or "")
    try:
        ttl = int(payload.get("ttl") or 0)
    except (TypeError, ValueError):
        raise AmsError("TTL 必须是秒数")
    kind = cli_ok("TYPE", key).out.strip().splitlines()[-1]
    if kind not in ("none", "string"):
        raise AmsError("这个键是 %s 类型，面板只改 string，别的手动用 redis-cli" % kind)
    if ttl > 0:
        cli_ok("SETEX", key, ttl, val)
    else:
        cli_ok("SET", key, val)
    return {"ok": True, "key": key}


def ep_key_del(payload):
    a.need_root()
    keys = payload.get("keys") or []
    if isinstance(keys, str):
        keys = [x for x in re.split(r"[\s,]+", keys) if x]
    if not keys:
        raise AmsError("没指定要删的键")
    if len(keys) > 200:
        raise AmsError("一次最多删 200 个键")
    if str(payload.get("confirm") or "") != "DELETE":
        raise AmsError("删除键不可恢复：请在确认框里输入 DELETE")
    res = cli_ok("DEL", *keys)
    return {"ok": True, "deleted": res.out.strip().splitlines()[-1], "keys": keys}


def ep_slowlog(payload):
    try:
        n = max(1, min(int(payload.get("count") or 30), 128))
    except (TypeError, ValueError):
        n = 30
    res = cli_ok("SLOWLOG", "GET", n)
    rows = []
    lines = [ln.strip() for ln in res.out.splitlines() if ln.strip()]
    idx = 0
    while idx < len(lines):
        if not lines[idx].isdigit():
            idx += 1
            continue
        entry = {"id": lines[idx]}
        idx += 1
        if idx < len(lines) and lines[idx].isdigit():
            entry["ts"] = lines[idx]
            idx += 1
        if idx < len(lines) and re.match(r"^\d+(\.\d+)?$", lines[idx]):
            entry["usec"] = lines[idx]
            idx += 1
        cmds = []
        while idx < len(lines) and not lines[idx].isdigit():
            cmds.append(lines[idx])
            idx += 1
        entry["cmd"] = " ".join(cmds)[:300]
        rows.append(entry)
    return {"ok": True, "rows": rows, "total": len(rows)}


def ep_config(payload):
    out = {}
    for key in KEY_PATTERNS:
        res = cli("CONFIG", "GET", key)
        lines = [ln for ln in res.out.splitlines() if ln.strip()]
        out[key] = lines[-1].strip() if len(lines) >= 2 else ""
    out["policies"] = POLICIES
    out["appendonly"] = out.get("appendonly") or "no"
    return {"ok": True, "config": out}


def ep_save_config(payload):
    a.need_root()
    items = payload.get("items") or {}
    if not isinstance(items, dict) or not items:
        raise AmsError("没提交要改的配置")
    for key, val in items.items():
        if key not in KEY_PATTERNS:
            raise AmsError("不在白名单里，拒绝修改：%s（可改：%s）" % (key, " / ".join(KEY_PATTERNS)))
        val = str(val).strip()
        if not re.match(KEY_PATTERNS[key], val):
            raise AmsError("%s 的值不合法：%s" % (key, val))
    changed = []
    for key, val in items.items():
        res = cli("CONFIG", "SET", key, str(val).strip())
        if not res.ok:
            raise AmsError("改 %s 失败：%s" % (key, res.first_line()))
        changed.append(key)
    cli("CONFIG", "REWRITE")     # 落了配置文件，重启不丢
    return {"ok": True, "changed": changed,
            "msg": "已修改并 CONFIG REWRITE；如果 REWRITE 失败（配置文件不可写），重启后会丢"}


def ep_set_password(payload):
    a.need_root()
    new = str(payload.get("password") or "")
    if new and len(new) < 8:
        raise AmsError("密码至少 8 位")
    old = password()
    if new == old:
        return {"ok": True, "msg": "密码没变"}
    res = cli("CONFIG", "SET", "requirepass", new)
    if not res.ok:
        raise AmsError("改密码失败：%s" % res.first_line())
    envput({"P_PASSWORD": new})
    cli("CONFIG", "REWRITE")
    return {"ok": True, "auth": bool(new),
            "msg": "密码已更新（面板已记新密码；清空等于关掉认证，别在公网实例上这么干）"}


def ep_flush(payload):
    a.need_root()
    db = str(payload.get("db") or "0")
    if not re.match(r"^\d{1,2}$", db) or int(db) > 15:
        raise AmsError("库号只能是 0–15")
    if str(payload.get("confirm") or "") != db:
        raise AmsError("清库不可恢复：请把库号 %s 原样输入确认" % db)
    res = cli_ok("-n", db, "FLUSHDB")
    return {"ok": True, "db": db, "msg": (res.out.strip() or "OK")}


def ep_svc(payload):
    a.need_root()
    action = str(payload.get("action") or "")
    if action not in ("start", "stop", "restart"):
        raise AmsError("动作只能是 start/stop/restart")
    if not a.have("systemctl"):
        raise AmsError("这台机器没有 systemd：用 apt 的 init 脚本手动管 redis")
    probe = a.run(["systemctl", "cat", UNIT], timeout=20)
    if not probe.ok:
        raise AmsError("没有 %s 这个服务：先 apt install redis-server" % UNIT)
    a.svc_ctl(UNIT, action)
    state = a.svc_state(UNIT)
    if action == "start" and state != "active":
        raise AmsError("启动后状态是 %s，看日志：journalctl -u %s -n 50" % (state, UNIT))
    return {"ok": True, "action": action, "state": state}


ROUTES = {
    "status": ep_status, "keys": ep_keys, "key_get": ep_key_get, "key_set": ep_key_set,
    "key_del": ep_key_del, "slowlog": ep_slowlog, "config": ep_config,
    "save_config": ep_save_config, "set_password": ep_set_password,
    "flush": ep_flush, "svc": ep_svc,
}

if __name__ == "__main__":
    sys.exit(a.main(ROUTES))

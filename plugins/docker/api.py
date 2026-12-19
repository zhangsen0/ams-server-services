#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AMS Docker 管理插件后端。

面板通过 /api/plugin/api 调这里：stdin 收一个 JSON，stdout 回一个 JSON。
端点见 plugin.json 的 "api" 段，面板只做转发。

设计：
  * 直连 Docker Engine HTTP API（unix socket 或 tcp），**不依赖 docker CLI**，
    也不安装 dockerd —— 小机器只要能被面板摸到守护进程就行（本机 socket 或远端）。
  * 只读端点全部结构化返回；写操作（启停/删除/创建/拉取/清理/exec）逐个显式，
    不做「执行任意 docker 命令」的后门。
  * 环境变量、标签里看起来是密码的值默认打码，要明文得显式 reveal=1。
  * 内核版本无版本前缀（Docker 官方约定：不带 /vX.Y 即最新 API），
    `version` 端点会回报守护进程的 ApiVersion，便于排查兼容性。
"""

import json
import os
import re
import socket
import ssl
import sys
import time
import http.client
from urllib.parse import quote

CONF_DIR = os.environ.get("AMS_CONF_DIR", "/etc/ams")
ENV_FILE = os.path.join(CONF_DIR, "plugins", "docker.env")

DEFAULT_HOST = "unix:///var/run/docker.sock"
READ_MAX = 4 * 1024 * 1024          # 单次响应读取上限（列表/df 可能很大）
LOG_MAX = 256 * 1024                # 日志正文上限
EXEC_MAX = 64 * 1024                # exec 输出上限
PULL_MAX = 4 * 1024 * 1024          # 拉取进度流上限

SECRET_HINT = re.compile(r"(PASS|PASSWD|SECRET|TOKEN|KEY|CREDENTIAL|AUTH|COOKIE|PRIVATE)", re.I)
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,254}$")
PROTO_OK = ("tcp", "udp", "sctp")


class Err(Exception):
    pass


# ------------------------------------------------------------------ 配置
def env_get(key, default=""):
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


def daemon():
    """解析 P_HOST：unix:///path 或 tcp://host:port（可带 https）。"""
    host = (env_get("P_HOST", DEFAULT_HOST) or DEFAULT_HOST).strip()
    if host.startswith("unix://"):
        path = host[len("unix://"):]
        if not path.startswith("/"):
            raise Err("unix socket 路径不合法：%s" % host)
        return {"kind": "unix", "path": path, "endpoint": host, "remote": False}
    if host.startswith(("tcp://", "http://", "https://")):
        secure = host.startswith("https://")
        rest = host.split("://", 1)[1].rstrip("/")
        if "/" in rest:
            rest = rest.split("/", 1)[0]
        if ":" in rest:
            hostname, _, port = rest.rpartition(":")
        else:
            hostname, port = rest, ("2376" if secure else "2375")
        if not hostname:
            raise Err("tcp 地址缺少主机名：%s" % host)
        try:
            port_n = int(port)
        except ValueError:
            raise Err("tcp 端口不合法：%s" % host) from None
        return {"kind": "https" if secure else "tcp", "host": hostname, "port": port_n,
                "endpoint": "%s://%s:%d" % ("https" if secure else "tcp", hostname, port_n),
                "remote": hostname not in ("127.0.0.1", "localhost", "::1")}
    raise Err("P_HOST 只支持 unix:// 或 tcp://，当前：%s" % host)


def timeout_of(default=15):
    """端点自然超时 = default；env 里的 P_TIMEOUT 只能把它加长（3..180 秒）。

    单容器/列表这类快操作给 15s，df 这种要遍历全部层的给 110s ——
    一个全局值把 df 压到 15s 只会得到假超时（fuse-overlayfs 上尤其明显）。
    """
    try:
        val = int(env_get("P_TIMEOUT", "") or 0)
    except ValueError:
        val = 0
    return max(3, min(180, max(int(default), val)))


def allow_exec():
    return env_get("P_ALLOW_EXEC", "0") == "1"


# ------------------------------------------------------------------ HTTP
class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout=15):
        http.client.HTTPConnection.__init__(self, "localhost", timeout=timeout)
        self._unix_path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._unix_path)
        self.sock = sock


def _connect(d, timeout):
    if d["kind"] == "unix":
        return _UnixConnection(d["path"], timeout=timeout)
    if d["kind"] == "https":
        ctx = ssl.create_default_context()
        cert_path = env_get("P_CERT_PATH", "")
        if cert_path:
            ca = os.path.join(cert_path, "ca.pem")
            crt = os.path.join(cert_path, "cert.pem")
            key = os.path.join(cert_path, "key.pem")
            if os.path.isfile(ca):
                ctx.load_verify_locations(ca)
            if os.path.isfile(crt) and os.path.isfile(key):
                ctx.load_cert_chain(crt, key)
        return http.client.HTTPSConnection(d["host"], d["port"], timeout=timeout, context=ctx)
    return http.client.HTTPConnection(d["host"], d["port"], timeout=timeout)


def call(method, path, body=None, timeout=None, raw_limit=READ_MAX, ok_codes=(200, 201, 204, 304)):
    """发一个 Engine API 请求，返回 (status, bytes)。"""
    d = daemon()
    tmo = timeout or timeout_of()
    payload = None
    headers = {"Host": "docker", "Accept": "application/json",
               "Content-Type": "application/json", "User-Agent": "ams-docker/1.0"}
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
    conn = _connect(d, tmo)
    try:
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        data = resp.read(raw_limit) if method != "HEAD" else b""
    except (socket.timeout, TimeoutError):
        raise Err("守护进程响应超时（%ss）：%s" % (tmo, d["endpoint"])) from None
    except FileNotFoundError:
        raise Err("socket 不存在：%s（dockerd 没跑？）" % d.get("path", "")) from None
    except (ConnectionError, OSError) as exc:
        raise Err("连不上守护进程 %s：%s" % (d["endpoint"], exc)) from None
    except http.client.HTTPException as exc:
        raise Err("守护进程返回异常：%s" % exc) from None
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    if resp.status not in ok_codes:
        raise Err("Docker API %s %s → %d：%s" % (method, path, resp.status, _api_error(data)))
    return resp.status, data


def _api_error(data):
    text = (data or b"").decode("utf-8", "replace").strip()
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return str(obj.get("message") or text)[:300]
    except ValueError:
        pass
    return text[:300] or "无返回内容"


def call_json(method, path, body=None, timeout=None, ok_codes=(200, 201, 204, 304)):
    _, data = call(method, path, body, timeout=timeout, ok_codes=ok_codes)
    if not data:
        return {}
    try:
        return json.loads(data.decode("utf-8", "replace"))
    except ValueError:
        raise Err("守护进程返回的不是 JSON：%s" % data[:200]) from None


# ------------------------------------------------------------------ 工具
def demux(blob):
    """拆 Docker 的 multiplexed stream：8 字节头（stream,0,0,0,len）+ payload。"""
    out = []
    i = 0
    size = len(blob)
    while i + 8 <= size:
        stream = blob[i]
        length = int.from_bytes(blob[i + 4:i + 8], "big")
        if length < 0 or i + 8 + length > size:
            break
        out.append((stream, blob[i + 8:i + 8 + length]))
        i += 8 + length
    if not out:                      # TTY 容器是纯文本，没有帧头
        return blob.decode("utf-8", "replace"), ""
    stdout = b"".join(p for s, p in out if s == 1).decode("utf-8", "replace")
    stderr = b"".join(p for s, p in out if s == 2).decode("utf-8", "replace")
    return stdout, stderr


def mask_value(key, value, reveal):
    if reveal or not isinstance(value, str):
        return value
    if SECRET_HINT.search(key or ""):
        return "" if not value else "***"
    # 形如 MYSQL_ROOT_PASSWORD=hunter2 的整串（"A=B" 形式的环境变量值）
    if "=" in value:
        head, _, rest = value.partition("=")
        if SECRET_HINT.search(head) and rest:
            return head + "=***"
    return value


def split_env(pairs, reveal):
    out = []
    for item in pairs or []:
        if not isinstance(item, str):
            continue
        key, _, val = item.partition("=")
        item = "%s=%s" % (key, mask_value(key, val, reveal))
        out.append(item)
    return out


def human_bytes(num):
    try:
        num = float(num)
    except (TypeError, ValueError):
        return "0 B"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num < 1024 or unit == "TB":
            return ("%.0f %s" % (num, unit)) if unit == "B" else ("%.1f %s" % (num, unit))
        num /= 1024.0
    return "%.1f TB" % num


def health_of(status_text, state):
    text = status_text or ""
    if "(healthy)" in text:
        return "healthy"
    if "(unhealthy)" in text:
        return "unhealthy"
    if "(health: starting)" in text:
        return "starting"
    return ""


def port_list(ports):
    out = []
    for p in ports or []:
        if not isinstance(p, dict):
            continue
        out.append({
            "host": p.get("PublicPort") or 0,
            "container": p.get("PrivatePort") or 0,
            "type": p.get("Type") or "tcp",
            "ip": p.get("IP") or "",
        })
    seen, uniq = set(), []
    for item in out:                      # daemon 会把同一映射报成 0.0.0.0 与 :: 两条
        key = (item["host"], item["container"], item["type"])
        if key in seen:
            continue
        seen.add(key)
        uniq.append(item)
    uniq.sort(key=lambda x: (x["container"], x["type"]))
    return uniq


def compose_project(labels):
    return ((labels or {}).get("com.docker.compose.project") or "")


# ------------------------------------------------------------------ 端点：只读
def ep_version(_payload):
    d = daemon()
    _, data = call("GET", "/version", timeout=timeout_of(6), ok_codes=(200,))
    info = {}
    try:
        info = json.loads(data.decode("utf-8", "replace"))
    except ValueError:
        info = {}
    counts = {"containers": 0, "running": 0, "paused": 0, "images": 0}
    try:
        for c in call_json("GET", "/containers/json?all=1"):
            counts["containers"] += 1
            state = c.get("State") or ""
            if state == "running":
                counts["running"] += 1
            elif state == "paused":
                counts["paused"] += 1
    except Err:
        pass
    try:
        imgs = call_json("GET", "/images/json")
        counts["images"] = len(imgs) if isinstance(imgs, list) else 0
    except Err:
        pass
    return {
        "endpoint": d["endpoint"],
        "remote": d["remote"],
        "plaintext": d["kind"] == "tcp" and d["remote"],
        "version": info.get("Version") or "",
        "api_version": info.get("ApiVersion") or "",
        "os": info.get("Os") or "",
        "arch": info.get("Arch") or "",
        "kernel": info.get("KernelVersion") or "",
        "exec_enabled": allow_exec(),
        "allow_exec": allow_exec(),
        "counts": counts,
    }


def ep_list(_payload):
    d = daemon()
    raw = call_json("GET", "/containers/json?all=1")
    items = []
    for c in raw if isinstance(raw, list) else []:
        labels = c.get("Labels") or {}
        state = c.get("State") or ""
        items.append({
            "id": (c.get("Id") or "")[:12],
            "name": (c.get("Names") or ["/?"])[0].lstrip("/"),
            "image": c.get("Image") or "",
            "state": state,
            "status": c.get("Status") or "",
            "health": health_of(c.get("Status"), state),
            "created": c.get("Created") or 0,
            "ports": port_list(c.get("Ports")),
            "project": compose_project(labels),
            "service": labels.get("com.docker.compose.service") or "",
        })
    items.sort(key=lambda x: (0 if x["state"] == "running" else 1, x["name"]))
    return {"endpoint": d["endpoint"], "remote": d["remote"], "items": items}


def _find_container(ref):
    """接受完整 ID、12 位短 ID 或名字。"""
    ref = str(ref or "").strip()
    if not ref:
        raise Err("缺少容器 ID")
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$", ref):
        raise Err("容器标识不合法：%s" % ref)
    return ref


def ep_inspect(payload):
    ref = _find_container(payload.get("id"))
    reveal = bool(payload.get("reveal"))
    info = call_json("GET", "/containers/%s/json" % ref)
    state = info.get("State") or {}
    config = info.get("Config") or {}
    hc = info.get("HostConfig") or {}
    nets = info.get("NetworkSettings") or {}
    mounts = []
    for m in info.get("Mounts") or []:
        mounts.append({
            "type": m.get("Type") or "",
            "src": m.get("Source") or m.get("Name") or "",
            "dst": m.get("Destination") or "",
            "mode": m.get("Mode") or "",
            "rw": bool(m.get("RW")),
        })
    ips = {}
    for name, net in (nets.get("Networks") or {}).items():
        ips[name] = net.get("IPAddress") or ""
    labels = {k: mask_value(k, v, reveal) for k, v in (config.get("Labels") or {}).items()}
    return {
        "id": (info.get("Id") or "")[:12],
        "name": (info.get("Name") or "").lstrip("/"),
        "image": config.get("Image") or "",
        "image_id": (info.get("Image") or "")[:19],
        "state": state.get("Status") or "",
        "running": bool(state.get("Running")),
        "started": state.get("StartedAt") or "",
        "finished": state.get("FinishedAt") or "",
        "exit_code": state.get("ExitCode"),
        "oom": bool(state.get("OOMKilled")),
        "restart_count": info.get("RestartCount") or 0,
        "restart_policy": (hc.get("RestartPolicy") or {}).get("Name") or "no",
        "cmd": config.get("Cmd") or [],
        "entrypoint": config.get("Entrypoint") or [],
        "workdir": config.get("WorkingDir") or "",
        "env": split_env(config.get("Env"), reveal),
        "ports": port_list(_ports_from_inspect(nets)),
        "mounts": mounts,
        "networks": ips,
        "labels": labels,
        "project": compose_project(config.get("Labels")),
        "log_path": info.get("LogPath") or "",
        "masked": not reveal,
    }


def _ports_from_inspect(nets):
    """把 NetworkSettings.Ports 转成 containers/json 的 Ports 形状。"""
    out = []
    for key, binds in (nets.get("Ports") or {}).items():
        port_s, _, proto = key.partition("/")
        try:
            private = int(port_s)
        except ValueError:
            continue
        if not binds:
            out.append({"PrivatePort": private, "Type": proto or "tcp"})
            continue
        for b in binds:
            try:
                public = int(b.get("HostPort") or 0)
            except (TypeError, ValueError):
                public = 0
            out.append({"PrivatePort": private, "PublicPort": public,
                        "IP": b.get("HostIp") or "", "Type": proto or "tcp"})
    return out


def ep_logs(payload):
    ref = _find_container(payload.get("id"))
    try:
        tail = int(payload.get("tail") or 200)
    except (TypeError, ValueError):
        tail = 200
    tail = max(1, min(5000, tail))
    qs = "stdout=1&stderr=1&tail=%d&timestamps=0" % tail
    _, data = call("GET", "/containers/%s/logs?%s" % (ref, qs), timeout=timeout_of(20),
                   raw_limit=LOG_MAX)
    info = call_json("GET", "/containers/%s/json" % ref)
    tty = bool((info.get("Config") or {}).get("Tty"))
    if tty:
        text, err = data.decode("utf-8", "replace"), ""
    else:
        text, err = demux(data)
    return {"id": ref, "tty": tty, "stdout": text, "stderr": err,
            "truncated": len(data) >= LOG_MAX, "bytes": len(data)}


def _stats_frames(ref, need=2, budget=9):
    """读 stats 流的前 N 帧。

    ?stream=false 只给单帧，precpu 为空 → CPU% 没法算（首帧算出来永远是 0）；
    标准做法是读两帧相减。daemon 每秒推一帧，所以这里最多等 budget 秒。
    """
    d = daemon()
    conn = _connect(d, timeout_of(20))
    frames, buf = [], ""
    dec = json.JSONDecoder()
    started = time.time()
    try:
        conn.request("GET", "/containers/%s/stats?stream=true" % ref,
                     headers={"Host": "docker", "Accept": "application/json"})
        resp = conn.getresponse()
        if resp.status != 200:
            raise Err("stats 返回 %d" % resp.status)
        while len(frames) < need and time.time() - started < budget:
            chunk = resp.read1(8192) if hasattr(resp, "read1") else resp.read(8192)
            if not chunk:
                break
            buf += chunk.decode("utf-8", "replace")
            while True:
                text = buf.lstrip()
                if not text:
                    buf = ""
                    break
                try:
                    obj, end = dec.raw_decode(text)
                except ValueError:
                    buf = text
                    break
                frames.append(obj if isinstance(obj, dict) else {})
                buf = text[end:]
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    return frames


MEM_PARTS = ("anon", "file", "kernel_stack", "sock", "shmem", "slab")


def _mem_used_bytes(mem):
    """优先用 usage；cgroup 记账不全的 daemon（容器内嵌套）只给 stats，只能自己加。

    返回 (已用字节, 数字是否可信)。全 0 的 stats 说明这个 daemon 根本不记账
    （Droidspaces/LXC 里跑 docker 常见），要标不可信，别把 0 当真实占用。
    """
    stats = mem.get("stats") or {}
    cache = stats.get("inactive_file", stats.get("cache", 0)) or 0
    usage = mem.get("usage")
    if usage is None:
        parts = sum(int(stats.get(k) or 0) for k in MEM_PARTS)
        return max(0, parts - int(cache)), bool(parts)
    return max(0, int(usage) - int(cache)), True


def ep_stats(payload):
    ref = _find_container(payload.get("id"))
    frames = _stats_frames(ref, need=2)
    if len(frames) == 2:
        pre, cur = frames[0], frames[1]
        sampled = "double"
    else:
        pre, cur = {}, (frames[-1] if frames else {})
        if not cur:
            raise Err("拿不到 stats（容器未运行？）")
        sampled = "single"
    cpu = cur.get("cpu_stats") or {}
    pre_cpu = pre.get("cpu_stats") or pre.get("precpu_stats") or {}
    usage = cpu.get("cpu_usage") or {}
    pre_usage = pre_cpu.get("cpu_usage") or {}
    online = cpu.get("online_cpus") or len(usage.get("percpu_usage") or []) or 1
    cpu_pct = None
    try:
        delta_total = float(usage.get("total_usage") or 0) - float(pre_usage.get("total_usage") or 0)
        delta_sys = float(cpu.get("system_cpu_usage") or 0) - float(pre_cpu.get("system_cpu_usage") or 0)
        if delta_total >= 0 and delta_sys > 0:
            cpu_pct = round(delta_total / delta_sys * online * 100.0, 1)
    except (TypeError, ValueError):
        cpu_pct = None
    mem = cur.get("memory_stats") or {}
    mem_used, mem_known = _mem_used_bytes(mem)
    mem_limit = int(mem.get("limit") or 0)
    rx = tx = 0
    for net in (cur.get("networks") or {}).values():
        rx += net.get("rx_bytes") or 0
        tx += net.get("tx_bytes") or 0
    blk_read = blk_write = 0
    for item in ((cur.get("blkio_stats") or {}).get("io_service_bytes_recursive") or []):
        if item.get("op") == "read":
            blk_read += item.get("value") or 0
        elif item.get("op") == "write":
            blk_write += item.get("value") or 0
    pids = (cur.get("pids_stats") or {}).get("current") or 0
    return {
        "id": ref,
        "sampled": sampled,
        "cpu_pct": cpu_pct,
        "cpu_known": cpu_pct is not None,
        "mem_used": mem_used,
        "mem_limit": mem_limit,
        "mem_pct": round(mem_used / mem_limit * 100.0, 1) if mem_limit else 0.0,
        "mem_used_h": human_bytes(mem_used),
        "mem_limit_h": human_bytes(mem_limit) if mem_limit else "未限制",
        "mem_known": bool(mem_known and (mem_used or mem_limit)),
        "net_rx_h": human_bytes(rx),
        "net_tx_h": human_bytes(tx),
        "blk_read_h": human_bytes(blk_read),
        "blk_write_h": human_bytes(blk_write),
        "pids": pids,
    }


def ep_images(_payload):
    raw = call_json("GET", "/images/json")
    items = []
    for img in raw if isinstance(raw, list) else []:
        tags = img.get("RepoTags") or []
        items.append({
            "id": (img.get("Id") or "").replace("sha256:", "")[:12],
            "tags": [t for t in tags] or ["<none>:<none>"],
            "size": img.get("Size") or 0,
            "size_h": human_bytes(img.get("Size") or 0),
            "created": img.get("Created") or 0,
            "containers": img.get("Containers") or 0,
            "dangling": not tags,
        })
    items.sort(key=lambda x: x["created"], reverse=True)
    return {"items": items}


def ep_networks(_payload):
    raw = call_json("GET", "/networks")
    items = []
    for net in raw if isinstance(raw, list) else []:
        items.append({
            "id": (net.get("Id") or "")[:12],
            "name": net.get("Name") or "",
            "driver": net.get("Driver") or "",
            "scope": net.get("Scope") or "",
            "builtin": (net.get("Name") or "") in ("bridge", "host", "none"),
            "containers": len(net.get("Containers") or {}),
        })
    items.sort(key=lambda x: (0 if x["builtin"] else 1, x["name"]))
    return {"items": items}


def ep_volumes(_payload):
    raw = call_json("GET", "/volumes")
    items = []
    for vol in (raw.get("Volumes") or []) if isinstance(raw, dict) else []:
        items.append({
            "name": vol.get("Name") or "",
            "driver": vol.get("Driver") or "",
            "mount": vol.get("Mountpoint") or "",
            "created": (vol.get("CreatedAt") or "")[:19],
        })
    items.sort(key=lambda x: x["name"])
    return {"items": items}


DF_TTL = 300
DF_CACHE = os.path.join(CONF_DIR, "plugins", "state", "docker-df.json")


def _df_cache_read():
    try:
        age = time.time() - os.path.getmtime(DF_CACHE)
        if age > DF_TTL:
            return None
        with open(DF_CACHE, encoding="utf-8") as fh:
            data = json.load(fh)
        data["cached"] = True
        data["age"] = int(age)
        return data
    except (OSError, ValueError):
        return None


def _df_cache_write(data):
    try:
        os.makedirs(os.path.dirname(DF_CACHE), mode=0o700, exist_ok=True)
        tmp = DF_CACHE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.chmod(tmp, 0o600)
        os.replace(tmp, DF_CACHE)
    except OSError:
        pass


def ep_rmnetwork(payload):
    ref = str(payload.get("id") or "").strip()
    if not ref or not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$", ref):
        raise Err("网络标识不合法：%s" % ref)
    if ref in ("bridge", "host", "none"):
        raise Err("%s 是内置网络，不能删除" % ref)
    call("DELETE", "/networks/%s" % _q(ref), timeout=timeout_of(30))
    return {"ok": True, "id": ref}


def ep_rmvolume(payload):
    name = str(payload.get("name") or "").strip()
    if not name or not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,255}$", name):
        raise Err("卷名不合法：%s" % name)
    if payload.get("confirm") != name:
        raise Err("删除数据卷不可恢复，请把卷名填进确认框再提交")
    call("DELETE", "/volumes/%s?force=%d" % (_q(name), 1 if payload.get("force") else 0),
         timeout=timeout_of(40))
    return {"ok": True, "name": name}


def ep_df(payload):
    """磁盘占用。daemon 端要遍历所有层，fuse-overlayfs 上可能几十秒，故缓存 5 分钟。"""
    if not payload.get("fresh"):
        cached = _df_cache_read()
        if cached:
            return cached
    raw = call_json("GET", "/system/df", timeout=timeout_of(110))
    layers = raw.get("LayersSize") or 0
    images = sum((i.get("Size") or 0) for i in (raw.get("Images") or []))
    volumes = 0
    for v in raw.get("Volumes") or []:
        usage = v.get("UsageData") or {}
        volumes += usage.get("Size") or 0
    containers = 0
    for c in raw.get("Containers") or []:
        containers += c.get("SizeRw") or 0
    result = {
        "layers": layers, "layers_h": human_bytes(layers),
        "images": images, "images_h": human_bytes(images),
        "containers": containers, "containers_h": human_bytes(containers),
        "volumes": volumes, "volumes_h": human_bytes(volumes),
        "total_h": human_bytes(layers + containers + volumes),
        "build_cache": raw.get("BuildCacheSize") or 0,
        "cached": False,
        "age": 0,
    }
    _df_cache_write({k: v for k, v in result.items() if k not in ("cached", "age")})
    return result


# ------------------------------------------------------------------ 端点：写
ACTIONS = ("start", "stop", "restart", "pause", "unpause", "kill", "remove")


def ep_action(payload):
    ref = _find_container(payload.get("id"))
    act = str(payload.get("action") or "")
    if act not in ACTIONS:
        raise Err("不支持的操作：%s（可选 %s）" % (act, "/".join(ACTIONS)))
    if act == "remove":
        confirm = str(payload.get("confirm") or "")
        if not confirm:
            raise Err("删除容器需要确认词（容器名或短 ID）")
        info = call_json("GET", "/containers/%s/json" % ref)
        name = (info.get("Name") or "").lstrip("/")
        cid = (info.get("Id") or "")[:12]
        if confirm not in (name, cid, ref):
            raise Err("确认词不匹配（应为 %s）" % (name or cid))
        try:
            code = int(payload.get("time") or 10)
        except (TypeError, ValueError):
            code = 10
        path = "/containers/%s?force=%d&v=1" % (ref, 1 if payload.get("force") else 0)
        call("DELETE", path, timeout=timeout_of(40))
        return {"ok": True, "id": ref, "action": act, "name": name, "force": bool(payload.get("force")), "timeout": code}
    if not payload.get("force") and act in ("stop", "restart"):
        try:
            tmo = int(payload.get("time") or 10)
        except (TypeError, ValueError):
            tmo = 10
        path = "/containers/%s/%s?t=%d" % (ref, act, max(0, min(300, tmo)))
    else:
        path = "/containers/%s/%s" % (ref, act)
    call("POST", path, timeout=timeout_of(60))
    return {"ok": True, "id": ref, "action": act}


def ep_pull(payload):
    image = str(payload.get("image") or "").strip()
    if not IMAGE_RE.match(image):
        raise Err("镜像名不合法：%s" % image)
    tag = "latest"
    repo = image
    if "@" in image:
        repo, tag = image.split("@", 1)
    elif ":" in image.rsplit("/", 1)[-1]:
        repo, tag = image.rsplit(":", 1)
    path = "/images/create?fromImage=%s&tag=%s" % (_q(repo), _q(tag))
    _, data = call("POST", path, timeout=timeout_of(180), raw_limit=PULL_MAX)
    status, error = "", ""
    layers = set()
    for line in data.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if obj.get("error"):
            error = str(obj.get("error"))[:300]
        if obj.get("errorDetail"):
            error = str((obj.get("errorDetail") or {}).get("message") or error)[:300]
        if obj.get("status"):
            status = str(obj["status"])
        if obj.get("id"):
            layers.add(str(obj["id"]))
    if error:
        raise Err("拉取失败：%s" % error)
    return {"ok": True, "image": image, "status": status or "完成", "layers": len(layers)}


def _q(text):
    return quote(str(text), safe="")


def ep_rmi(payload):
    ref = str(payload.get("image") or "").strip()
    if not IMAGE_RE.match(ref):
        raise Err("镜像标识不合法：%s" % ref)
    call("DELETE", "/images/%s?force=%d&noprune=0" % (_q(ref), 1 if payload.get("force") else 0),
         timeout=timeout_of(60))
    return {"ok": True, "image": ref}


PRUNE_TARGETS = ("containers", "images", "volumes", "networks", "builder")


def ep_prune(payload):
    what = str(payload.get("what") or "")
    if what not in PRUNE_TARGETS:
        raise Err("不支持清理目标：%s" % what)
    paths = {
        "containers": ("POST", "/containers/prune"),
        "images": ("POST", "/images/prune"),
        "volumes": ("POST", "/volumes/prune"),
        "networks": ("POST", "/networks/prune"),
        "builder": ("POST", "/build/prune"),
    }
    method, path = paths[what]
    data = call_json(method, path, timeout=timeout_of(60))
    deleted = []
    for key in ("ContainersDeleted", "ImagesDeleted", "VolumesDeleted", "NetworksDeleted",
                "CachesDeleted"):
        for item in data.get(key) or []:
            if isinstance(item, dict):
                deleted.append(item.get("Deleted") or item.get("ID") or "")
            else:
                deleted.append(str(item))
    return {"ok": True, "what": what, "deleted": [x for x in deleted if x],
            "space_h": human_bytes(data.get("SpaceReclaimed") or 0),
            "space": data.get("SpaceReclaimed") or 0}


def _check_port(item):
    if not isinstance(item, (list, tuple)) or len(item) < 2:
        raise Err("端口映射格式应为 [宿主端口, 容器端口] 或 [宿主, 容器, 协议]")
    try:
        host = int(item[0])
        cont = int(item[1])
    except (TypeError, ValueError):
        raise Err("端口必须是数字：%r" % (item,)) from None
    proto = str(item[2] if len(item) > 2 else "tcp").lower()
    if proto not in PROTO_OK:
        raise Err("端口协议只支持 tcp/udp/sctp：%s" % proto)
    for port in (host, cont):
        if not 0 < port < 65536:
            raise Err("端口超出范围：%d" % port)
    return host, cont, proto


def ep_create(payload):
    image = str(payload.get("image") or "").strip()
    if not IMAGE_RE.match(image):
        raise Err("镜像名不合法：%s" % image)
    name = str(payload.get("name") or "").strip()
    if name and not NAME_RE.match(name):
        raise Err("容器名不合法（字母数字开头，允许 _ . -）：%s" % name)
    expose, bindings = {}, {}
    for item in payload.get("ports") or []:
        host, cont, proto = _check_port(item)
        key = "%d/%s" % (cont, proto)
        expose[key] = {}
        bindings.setdefault(key, []).append({"HostIp": "", "HostPort": str(host)})
    env = []
    for item in payload.get("env") or []:
        if isinstance(item, (list, tuple)) and len(item) == 2:
            k, v = str(item[0]), str(item[1])
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$", k):
                raise Err("环境变量名不合法：%s" % k)
            env.append("%s=%s" % (k, v))
        elif isinstance(item, str) and "=" in item:
            env.append(item)
    binds = []
    for item in payload.get("binds") or []:
        if not isinstance(item, str) or ":" not in item:
            raise Err("目录映射格式应为 宿主路径:容器路径[:ro]")
        src, _, rest = item.partition(":")
        if not src.startswith("/"):
            raise Err("宿主路径必须是绝对路径：%s" % src)
        binds.append(item)
    restart = str(payload.get("restart") or "no")
    if restart not in ("no", "always", "unless-stopped", "on-failure"):
        raise Err("重启策略不支持：%s" % restart)
    cmd = payload.get("cmd") or []
    if isinstance(cmd, str):
        cmd = [cmd]
    if not isinstance(cmd, list):
        raise Err("启动命令格式应为字符串数组")
    network = str(payload.get("network") or "")
    hc = {"PortBindings": bindings, "Binds": binds, "RestartPolicy": {"Name": restart}}
    if network:
        hc["NetworkMode"] = network
    body = {"Image": image, "Env": env, "ExposedPorts": expose, "HostConfig": hc}
    if cmd:
        body["Cmd"] = [str(x) for x in cmd]
    labels = payload.get("labels") or {}
    if isinstance(labels, dict) and labels:
        body["Labels"] = {str(k): str(v) for k, v in labels.items()}
    path = "/containers/create"
    if name:
        path += "?name=%s" % _q(name)
    created = call_json("POST", path, body=body, timeout=timeout_of(60), ok_codes=(201,))
    cid = created.get("Id") or ""
    if payload.get("start", True):
        call("POST", "/containers/%s/start" % cid, timeout=timeout_of(60))
    return {"ok": True, "id": cid[:12], "name": name or cid[:12],
            "started": bool(payload.get("start", True)), "warnings": created.get("Warnings") or []}


def ep_exec(payload):
    if not allow_exec():
        raise Err("命令执行已关闭（设置页打开「允许容器内执行命令」后可用）")
    ref = _find_container(payload.get("id"))
    cmd = payload.get("cmd")
    if isinstance(cmd, str):
        cmd = cmd.split() if cmd.strip() else []
    if not isinstance(cmd, list) or not cmd:
        raise Err("需要命令（字符串数组，如 [\"ls\",\"/\"]）")
    cmd = [str(x) for x in cmd]
    if any("\x00" in x for x in cmd):
        raise Err("命令包含非法字符")
    try:
        limit = int(payload.get("timeout") or 20)
    except (TypeError, ValueError):
        limit = 20
    limit = max(3, min(120, limit))
    created = call_json("POST", "/containers/%s/exec" % ref,
                        body={"Cmd": cmd, "AttachStdout": True, "AttachStderr": True,
                              "Tty": False}, timeout=timeout_of(15), ok_codes=(201,))
    eid = created.get("Id") or ""
    if not eid:
        raise Err("守护进程没有返回 exec ID")
    _, data = call("POST", "/exec/%s/start" % eid,
                   body={"Detach": False, "Tty": False}, timeout=limit, raw_limit=EXEC_MAX)
    out, err = demux(data)
    detail = {}
    try:
        detail = call_json("GET", "/exec/%s/json" % eid, timeout=timeout_of(8))
    except Err:
        detail = {}
    code = detail.get("ExitCode")
    return {"ok": code in (0, None), "exit_code": code if code is not None else -1,
            "stdout": out, "stderr": err, "truncated": len(data) >= EXEC_MAX, "cmd": cmd}


def ep_compose(payload):
    """按 compose 项目批量启停（不依赖 compose 二进制，纯 API）。"""
    project = str(payload.get("project") or "").strip()
    act = str(payload.get("action") or "")
    if not project:
        raise Err("缺少项目名")
    if act not in ("start", "stop", "restart"):
        raise Err("只支持 start/stop/restart")
    raw = call_json("GET", "/containers/json?all=1")
    done, failed = [], []
    for c in raw if isinstance(raw, list) else []:
        labels = c.get("Labels") or {}
        if (labels.get("com.docker.compose.project") or "") != project:
            continue
        cid = (c.get("Id") or "")[:12]
        name = (c.get("Names") or ["/?"])[0].lstrip("/")
        state = c.get("State") or ""
        if act == "start" and state == "running":
            continue
        if act == "stop" and state != "running":
            continue
        try:
            call("POST", "/containers/%s/%s" % (cid, act), timeout=timeout_of(60))
            done.append(name)
        except Err as exc:
            failed.append("%s：%s" % (name, exc))
    return {"ok": not failed, "project": project, "action": act,
            "done": done, "failed": failed}


ENDPOINTS = {
    "version": ep_version,
    "list": ep_list,
    "inspect": ep_inspect,
    "logs": ep_logs,
    "stats": ep_stats,
    "images": ep_images,
    "networks": ep_networks,
    "volumes": ep_volumes,
    "df": ep_df,
    "rmnetwork": ep_rmnetwork,
    "rmvolume": ep_rmvolume,
    "action": ep_action,
    "pull": ep_pull,
    "rmi": ep_rmi,
    "prune": ep_prune,
    "create": ep_create,
    "exec": ep_exec,
    "compose": ep_compose,
}


def main():
    ep = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        raw = sys.stdin.read(READ_MAX) if not sys.stdin.isatty() else ""
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {"value": payload}
    except ValueError:
        print(json.dumps({"error": "请求不是合法 JSON"}, ensure_ascii=False))
        return 1
    fn = ENDPOINTS.get(ep)
    if fn is None:
        print(json.dumps({"error": "未知端点：%s" % ep}, ensure_ascii=False))
        return 1
    try:
        result = fn(payload or {})
    except Err as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 1
    except Exception as exc:  # noqa: BLE001 —— 任何意外都要回一个 JSON，别让面板吞栈
        print(json.dumps({"error": "%s: %s" % (type(exc).__name__, exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

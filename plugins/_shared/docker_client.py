#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Docker Engine API 最小客户端（纯标准库，零 CLI 依赖）。

给需要「遥控容器」的插件共用：`docker`（通用管理）、`moontvplus`（应用编排）等。

设计：
  * 只实现需要的部分：端点解析、请求封装、错误文案、multiplexed stream 拆包、
    环境变量/标签里的密钥打码。不做「执行任意 docker 命令」的后门。
  * 不依赖 docker CLI，也不安装 dockerd —— 小机器只要能摸到守护进程就行。
  * 内核版本无版本前缀（Docker 官方约定：不带 /vX.Y 即最新 API）。

用法：
    from docker_client import Dockerd, Err, demux, mask_value, split_env
    d = Dockerd(os.path.join(CONF_DIR, "plugins", "docker.env"))
    d.call_json("GET", "/version")
"""

import http.client
import json
import os
import re
import socket
import ssl
from urllib.parse import quote

DEFAULT_HOST = "unix:///var/run/docker.sock"
READ_MAX = 4 * 1024 * 1024          # 单次响应读取上限（列表/df 可能很大）
PULL_MAX = 4 * 1024 * 1024          # 拉取进度流上限

SECRET_HINT = re.compile(r"(PASS|PASSWD|SECRET|TOKEN|KEY|CREDENTIAL|AUTH|COOKIE|PRIVATE)", re.I)


class Err(Exception):
    """面向用户的错误：message 直接进面板提示，不 print 栈。"""


def read_env(path, key, default=""):
    """从 'KEY=VALUE' 的单引号 env 文件里读一个键（不 source，避免 $ 展开）。"""
    try:
        with open(path, encoding="utf-8") as fh:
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


def q(text):
    return quote(str(text), safe="")


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout=15):
        http.client.HTTPConnection.__init__(self, "localhost", timeout=timeout)
        self._unix_path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._unix_path)
        self.sock = sock


class Dockerd:
    """一个配置好的 Engine API 客户端（每个插件实例一份，指向自己的 env 文件）。"""

    def __init__(self, env_file, default_timeout=15, host_key="P_HOST",
                 default_host=DEFAULT_HOST, timeout_key="P_TIMEOUT"):
        self.env_file = env_file
        self.default_timeout = default_timeout
        self.host_key = host_key
        self.default_host = default_host
        self.timeout_key = timeout_key

    # -------------------------------------------------------------- 配置
    def env_get(self, key, default=""):
        return read_env(self.env_file, key, default)

    def daemon(self):
        """解析端点：unix:///path 或 tcp://host:port（可带 https）。"""
        host = (self.env_get(self.host_key, self.default_host) or self.default_host).strip()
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
        raise Err("%s 只支持 unix:// 或 tcp://，当前：%s" % (self.host_key, host))

    def timeout_of(self, default=None):
        """端点自然超时 = default；env 里的超时键只能把它加长（3..180 秒）。

        单容器/列表这类快操作给 15s，df 这种要遍历全部层的给 110s ——
        一个全局值把 df 压到 15s 只会得到假超时（fuse-overlayfs 上尤其明显）。
        """
        base = self.default_timeout if default is None else default
        try:
            val = int(self.env_get(self.timeout_key, "") or 0)
        except ValueError:
            val = 0
        return max(3, min(180, max(int(base), val)))

    # -------------------------------------------------------------- 请求
    def _connect(self, d, timeout):
        if d["kind"] == "unix":
            return _UnixConnection(d["path"], timeout=timeout)
        if d["kind"] == "https":
            ctx = ssl.create_default_context()
            cert_path = self.env_get("P_CERT_PATH", "")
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

    def call(self, method, path, body=None, timeout=None, raw_limit=READ_MAX,
             ok_codes=(200, 201, 204, 304)):
        """发一个 Engine API 请求，返回 (status, bytes)。"""
        d = self.daemon()
        tmo = timeout or self.timeout_of()
        payload = None
        headers = {"Host": "docker", "Accept": "application/json",
                   "Content-Type": "application/json", "User-Agent": "ams-dockercli/1.0"}
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
        conn = self._connect(d, tmo)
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
            raise Err("Docker API %s %s → %d：%s"
                      % (method, path, resp.status, api_error(data)))
        return resp.status, data

    def call_json(self, method, path, body=None, timeout=None,
                  ok_codes=(200, 201, 204, 304)):
        _, data = self.call(method, path, body, timeout=timeout, ok_codes=ok_codes)
        if not data:
            return {}
        try:
            return json.loads(data.decode("utf-8", "replace"))
        except ValueError:
            raise Err("守护进程返回的不是 JSON：%s" % data[:200]) from None

    def get_json(self, path, **kw):
        return self.call_json("GET", path, **kw)


# ------------------------------------------------------------------ 工具
def api_error(data):
    text = (data or b"").decode("utf-8", "replace").strip()
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return str(obj.get("message") or text)[:300]
    except ValueError:
        pass
    return text[:300] or "无返回内容"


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
        out.append("%s=%s" % (key, mask_value(key, val, reveal)))
    return out


def human_bytes(num):
    try:
        num = float(num)
    except (TypeError, ValueError):
        return "-"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(num) < 1024 or unit == "TB":
            return ("%.0f %s" % (num, unit)) if unit == "B" else ("%.1f %s" % (num, unit))
        num /= 1024.0
    return "-"

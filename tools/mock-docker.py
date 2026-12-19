#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""极简 Docker Engine API 模拟器 —— 只服务 tools/test-docker-api.sh。

为什么要有它：插件后端必须有测试，但测试绝不能连真实 daemon（会动到线上容器）。
这里起一个 unix socket HTTP 服务，实现 api.py 用到的那部分端点，数据全是固定的假容器。
顺带把收到的请求逐行写进日志文件，好断言「确实发了正确的 METHOD + PATH」。

用法：python3 mock-docker.py --socket /tmp/x/docker.sock --log /tmp/x/req.log
"""

import argparse
import json
import os
import socketserver
import sys
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler


def frame(stream, text):
    """Docker multiplexed stream 的一帧：1 字节流号 + 3 字节 0 + 4 字节大端长度。"""
    payload = text.encode("utf-8")
    return bytes([stream, 0, 0, 0]) + len(payload).to_bytes(4, "big") + payload


CONTAINERS = [
    {
        "Id": "a" * 64, "Names": ["/web1"], "Image": "nginx:alpine",
        "State": "running", "Status": "Up 2 hours (healthy)", "Created": 1700000000,
        "Labels": {"com.docker.compose.project": "demo", "com.docker.compose.service": "web"},
        # 同一个映射报两条（0.0.0.0 与 ::），后端必须去重
        "Ports": [
            {"IP": "0.0.0.0", "PrivatePort": 80, "PublicPort": 8080, "Type": "tcp"},
            {"IP": "::", "PrivatePort": 80, "PublicPort": 8080, "Type": "tcp"},
            {"PrivatePort": 443, "Type": "tcp"},
        ],
    },
    {
        "Id": "b" * 64, "Names": ["/db1"], "Image": "mysql:8",
        "State": "running", "Status": "Up 2 hours", "Created": 1700000500,
        "Labels": {"com.docker.compose.project": "demo", "com.docker.compose.service": "db"},
        "Ports": [{"IP": "127.0.0.1", "PrivatePort": 3306, "PublicPort": 13306, "Type": "tcp"}],
    },
    {
        "Id": "c" * 64, "Names": ["/old1"], "Image": "busybox:latest",
        "State": "exited", "Status": "Exited (0) 3 days ago", "Created": 1699000000,
        "Labels": {}, "Ports": [],
    },
]

INSPECT_EXTRA = {
    "a" * 64: {
        "Config": {
            "Image": "nginx:alpine", "Tty": False,
            "Env": ["PATH=/usr/bin", "TZ=Asia/Shanghai"],
            "Labels": {"com.docker.compose.project": "demo"},
            "Cmd": ["nginx", "-g", "daemon off;"],
            "Entrypoint": ["/docker-entrypoint.sh"], "WorkingDir": "/",
        },
        "HostConfig": {"RestartPolicy": {"Name": "unless-stopped"}},
        "Mounts": [{"Type": "bind", "Source": "/srv/web", "Destination": "/usr/share/nginx/html",
                    "Mode": "rw", "RW": True}],
        "NetworkSettings": {"Networks": {"bridge": {"IPAddress": "172.17.0.2"}},
                            "Ports": {"80/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8080"},
                                                 {"HostIp": "::", "HostPort": "8080"}],
                                      "443/tcp": None}},
    },
    "b" * 64: {
        "Config": {
            "Image": "mysql:8", "Tty": False,
            "Env": ["MYSQL_ROOT_PASSWORD=hunter2", "MYSQL_DATABASE=app",
                    "AWS_SECRET_ACCESS_KEY=abc123", "PLAIN=visible"],
            "Labels": {"com.docker.compose.project": "demo"},
            "Cmd": ["mysqld"], "Entrypoint": [], "WorkingDir": "",
        },
        "HostConfig": {"RestartPolicy": {"Name": "always"}},
        "Mounts": [{"Type": "volume", "Name": "dbdata", "Destination": "/var/lib/mysql",
                    "Mode": "rw", "RW": True}],
        "NetworkSettings": {"Networks": {"bridge": {"IPAddress": "172.17.0.3"}}, "Ports": {}},
    },
    "c" * 64: {
        "Config": {"Image": "busybox:latest", "Tty": True, "Env": [], "Labels": {},
                   "Cmd": ["sh"], "Entrypoint": [], "WorkingDir": ""},
        "HostConfig": {"RestartPolicy": {"Name": "no"}},
        "Mounts": [],
        "NetworkSettings": {"Networks": {}, "Ports": {}},
    },
}

IMAGES = [
    {"Id": "sha256:" + "1" * 64, "RepoTags": ["nginx:alpine"], "Size": 20 * 1024 * 1024,
     "Created": 1700000000, "Containers": 1},
    {"Id": "sha256:" + "2" * 64, "RepoTags": ["mysql:8"], "Size": 600 * 1024 * 1024,
     "Created": 1700000100, "Containers": 1},
    {"Id": "sha256:" + "3" * 64, "RepoTags": None, "Size": 5 * 1024 * 1024,
     "Created": 1699000000, "Containers": 0},
]

NETWORKS = [
    {"Id": "n" * 64, "Name": "bridge", "Driver": "bridge", "Scope": "local", "Containers": {}},
    {"Id": "m" * 64, "Name": "demo_default", "Driver": "bridge", "Scope": "local",
     "Containers": {"x": {}}},
]

VOLUMES = {"Volumes": [
    {"Name": "dbdata", "Driver": "local", "Mountpoint": "/var/lib/docker/volumes/dbdata/_data",
     "CreatedAt": "2026-01-01T00:00:00Z"},
]}

# 两帧 stats，数值造得可验证：
#   cpu: (3M-1M)/(26M-10M)*4核 = 0.125*4 = 50.0%
#   mem: anon 100M + file 50M - inactive_file 20M = 130M（没有 usage 字段，走兜底）
STATS_FRAME_1 = {
    "cpu_stats": {"cpu_usage": {"total_usage": 1000000}, "system_cpu_usage": 10000000,
                  "online_cpus": 4},
    "precpu_stats": {}, "memory_stats": {"stats": {}},
    "networks": {"eth0": {"rx_bytes": 100, "tx_bytes": 200}},
}
STATS_FRAME_2 = {
    "cpu_stats": {"cpu_usage": {"total_usage": 3000000}, "system_cpu_usage": 26000000,
                  "online_cpus": 4},
    "precpu_stats": STATS_FRAME_1["cpu_stats"],
    "memory_stats": {"stats": {"anon": 100 * 1024 * 1024, "file": 50 * 1024 * 1024,
                               "inactive_file": 20 * 1024 * 1024}},
    "networks": {"eth0": {"rx_bytes": 5000, "tx_bytes": 6000}},
    "blkio_stats": {"io_service_bytes_recursive": [
        {"op": "read", "value": 4096}, {"op": "write", "value": 8192}]},
    "pids_stats": {"current": 7},
}

DF = {"LayersSize": 900 * 1024 * 1024,
      "Images": [{"Size": 20 * 1024 * 1024}, {"Size": 600 * 1024 * 1024}],
      "Containers": [{"SizeRw": 1024 * 1024}],
      "Volumes": [{"UsageData": {"Size": 2048 * 1024}}],
      "BuildCacheSize": 0}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "mock-docker/1.0"

    def log_message(self, *_args):
        pass

    # ---------------------------------------------------------------- 基础
    def _note(self):
        log = self.server.req_log
        if log:
            with open(log, "a", encoding="utf-8") as fh:
                fh.write("%s %s\n" % (self.command, self.path))

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except ValueError:
            return {}

    def _cid(self):
        path = self.path.split("?")[0]
        parts = [p for p in path.split("/") if p]
        return parts[1] if len(parts) > 1 else ""

    def _find(self, ref):
        ref = (ref or "").lstrip("/")
        if self.server.stateful:
            st = self.server.state["containers"]
            if ref in st:
                return st[ref]
            for c in st.values():
                if ref in (c["Id"], c["Id"][:12]):
                    return c
            return None
        for c in CONTAINERS:
            if ref in (c["Id"], c["Id"][:12], c["Names"][0].lstrip("/")):
                return c
        return None

    def _note_action(self, act, name):
        """stateful 模式下把动作顺序写进 req.log，方便断言「后端先起、core 先停」。"""
        log = self.server.req_log
        if log:
            with open(log, "a", encoding="utf-8") as fh:
                fh.write("ACTION %s %s\n" % (act, name))

    def _sf_brief(self, c):
        return {"Id": c["Id"], "Names": c["Names"], "Image": c["Image"], "State": c["State"],
                "Status": c.get("Status", ""), "Created": c.get("Created", 0),
                "Labels": c.get("Labels") or {}, "Ports": []}

    def _sf_inspect(self, c):
        hc = c.get("HostConfig") or {}
        mounts = []
        for bind in hc.get("Binds") or []:
            parts = bind.split(":")
            if len(parts) >= 2:
                mounts.append({"Type": "bind", "Source": parts[0], "Destination": parts[1],
                               "Mode": "rw", "RW": True})
        running = c["State"] == "running"
        return {
            "Id": c["Id"], "Name": c["Names"][0], "Image": "sha256:" + "9" * 64,
            "RestartCount": 0,
            "Config": {"Image": c["Image"], "Env": c.get("Env") or [],
                       "Labels": c.get("Labels") or {}, "Cmd": c.get("Cmd") or [],
                       "Entrypoint": [], "WorkingDir": "", "Tty": False},
            "HostConfig": hc,
            "Mounts": mounts,
            "State": {"Status": c["State"], "Running": running,
                      "StartedAt": "2026-01-01T00:00:00Z" if running else "",
                      "FinishedAt": "" if running else "2026-01-01T00:00:00Z",
                      "ExitCode": 0, "OOMKilled": False},
            "NetworkSettings": {"Networks": {k: {} for k in
                                             ((c.get("NetworkingConfig") or {}).get("EndpointsConfig") or {})},
                                "Ports": {}},
        }

    # ----------------------------------------------------------------- GET
    def do_GET(self):
        self._note()
        path = self.path.split("?")[0]
        if path == "/version":
            return self._send(200, {"Version": "24.0.7", "ApiVersion": "1.43", "Os": "linux",
                                    "Arch": "amd64", "KernelVersion": "6.1.0-mock"})
        if path == "/containers/json":
            if self.server.stateful:
                return self._send(200, [self._sf_brief(c) for c in
                                        self.server.state["containers"].values()])
            return self._send(200, CONTAINERS)
        if path == "/images/json":
            return self._send(200, IMAGES)
        if path == "/networks":
            if self.server.stateful:
                return self._send(200, [{"Id": "net-" + n, "Name": n, "Driver": "bridge",
                                         "Scope": "local", "Containers": {}}
                                        for n in sorted(self.server.state["networks"])])
            return self._send(200, NETWORKS)
        if path == "/volumes":
            return self._send(200, VOLUMES)
        if path == "/system/df":
            return self._send(200, DF)
        if path.startswith("/containers/") and path.endswith("/json"):
            c = self._find(self._cid())
            if not c:
                return self._send(404, {"message": "No such container: %s" % self._cid()})
            if self.server.stateful:
                return self._send(200, self._sf_inspect(c))
            base = {"Id": c["Id"], "Name": c["Names"][0], "Image": "sha256:" + "9" * 64,
                    "RestartCount": 1, "LogPath": "/var/lib/docker/containers/x/x-json.log"}
            state = {"Status": c["State"], "Running": c["State"] == "running",
                     "StartedAt": "2026-01-01T00:00:00Z", "FinishedAt": "0001-01-01T00:00:00Z",
                     "ExitCode": 0 if c["State"] == "running" else 0, "OOMKilled": False}
            merged = dict(INSPECT_EXTRA.get(c["Id"], {}))
            merged.update(base)
            merged["State"] = state
            return self._send(200, merged)
        if path.startswith("/containers/") and path.endswith("/logs"):
            ref = self._cid()
            c = self._find(ref)
            if not c:
                return self._send(404, {"message": "No such container"})
            if c["Id"] == "c" * 64:          # TTY 容器：纯文本，没有帧头
                return self._send(200, b"tty line 1\ntty line 2\n", "text/plain")
            blob = frame(1, "hello stdout\n") + frame(2, "oops stderr\n")
            return self._send(200, blob, "application/vnd.docker.raw-stream")
        if path.startswith("/containers/") and path.endswith("/stats"):
            ref = self._cid()
            if not self._find(ref):
                return self._send(404, {"message": "No such container"})
            blob = json.dumps(STATS_FRAME_1) + "\n" + json.dumps(STATS_FRAME_2) + "\n"
            return self._send(200, blob.encode("utf-8"))
        if path.startswith("/exec/") and path.endswith("/json"):
            return self._send(200, {"ExitCode": 0, "Running": False})
        return self._send(404, {"message": "mock 未实现：GET %s" % self.path})

    # ---------------------------------------------------------------- POST
    def do_POST(self):
        self._note()
        path, _, query = self.path.partition("?")
        if path == "/containers/create":
            body = self._body()
            if not body.get("Image"):
                return self._send(400, {"message": "config 里缺 Image"})
            name = ""
            for part in query.split("&"):
                if part.startswith("name="):
                    name = urllib.parse.unquote(part[5:])
            if not name:
                name = str(body.get("name") or "")
            self.server.last_create = body
            self.server.last_create_name = name
            if self.server.req_log:      # 把 create 的 body 也留档，供断言检查
                with open(self.server.req_log, "a", encoding="utf-8") as fh:
                    fh.write("BODY-CREATE %s %s\n"
                             % (name, json.dumps(body, sort_keys=True)))
            if self.server.stateful:
                st = self.server.state
                if name in st["containers"]:
                    return self._send(409, {"message":
                        'Conflict. The container name "/%s" is already in use' % name})
                st["seq"] = st.get("seq", 0) + 1
                cid = "%064x" % st["seq"]
                st["containers"][name] = {
                    "Id": cid, "Names": ["/" + name], "Image": body["Image"],
                    "State": "created", "Status": "Created", "Created": int(time.time()),
                    "Labels": body.get("Labels") or {}, "Env": body.get("Env") or [],
                    "HostConfig": body.get("HostConfig") or {},
                    "NetworkingConfig": body.get("NetworkingConfig") or {},
                    "Cmd": body.get("Cmd") or [],
                }
                return self._send(201, {"Id": cid, "Warnings": []})
            return self._send(201, {"Id": "d" * 64, "Warnings": []})
        if path == "/networks/create":
            body = self._body()
            name = str((body or {}).get("Name") or "")
            if not name:
                return self._send(400, {"message": "缺 Name"})
            self.server.last_network = name
            if self.server.stateful:
                st = self.server.state
                if name in st["networks"]:
                    return self._send(409, {"message":
                        "network with name %s already exists" % name})
                st["networks"].add(name)
            return self._send(201, {"Id": "net-" + name, "Warning": ""})
        if path == "/images/create":
            self.server.last_pull = query
            if "fromImage=nosuch" in query:
                lines = [{"errorDetail": {"message": "pull access denied"},
                          "error": "pull access denied"}]
            else:
                lines = [{"status": "Pulling from library/nginx", "id": "latest"},
                         {"status": "Downloading", "id": "abc123"},
                         {"status": "Status: Downloaded newer image for nginx:alpine"}]
            blob = "\n".join(json.dumps(x) for x in lines).encode("utf-8")
            return self._send(200, blob)
        if path.startswith("/containers/") and path.endswith("/exec"):
            self.server.last_exec = self._body()
            return self._send(201, {"Id": "e" * 64})
        if path.startswith("/exec/") and path.endswith("/start"):
            return self._send(200, frame(1, "total 0\n") + frame(2, "warn\n"),
                              "application/vnd.docker.raw-stream")
        if path.endswith("/prune"):
            key = {"containers": "ContainersDeleted", "images": "ImagesDeleted",
                   "volumes": "VolumesDeleted", "networks": "NetworksDeleted",
                   "build": "CachesDeleted"}[path.split("/")[1]]
            return self._send(200, {key: ["gone1", "gone2"], "SpaceReclaimed": 12345678})
        if path.startswith("/containers/") and path.rsplit("/", 1)[-1] in (
                "start", "stop", "restart"):
            ref = self._cid()
            c = self._find(ref)
            if not c:
                return self._send(404, {"message": "No such container: %s" % ref})
            act = path.rsplit("/", 1)[-1]
            if self.server.stateful:
                if act == "start":
                    if c["State"] == "running":
                        return self._send(304, b"")
                    c["State"] = "running"
                    c["Status"] = "Up 1 second"
                elif act == "stop":
                    c["State"] = "exited"
                    c["Status"] = "Exited (0) just now"
                else:
                    c["State"] = "running"
                    c["Status"] = "Up 1 second"
                self._note_action(act, c["Names"][0].lstrip("/"))
            return self._send(204, b"")
        if path.startswith("/containers/"):
            c = self._find(self._cid())
            if not c:
                return self._send(404, {"message": "No such container"})
            if self.server.stateful:
                name = c["Names"][0].lstrip("/")
                self.server.state["containers"].pop(name, None)
                self._note_action("rm", name)
            return self._send(204, b"")
        return self._send(404, {"message": "mock 未实现：POST %s" % self.path})

    # -------------------------------------------------------------- DELETE
    def do_DELETE(self):
        self._note()
        path = self.path.split("?")[0]
        if path.startswith("/containers/"):
            c = self._find(self._cid())
            if not c:
                return self._send(404, {"message": "No such container"})
            if self.server.stateful:
                name = c["Names"][0].lstrip("/")
                self.server.state["containers"].pop(name, None)
                self._note_action("rm", name)
            return self._send(204, b"")
        if path.startswith("/images/"):
            if "nosuch" in path:
                return self._send(404, {"message": "No such image"})
            return self._send(200, [{"Deleted": path.rsplit("/", 1)[-1]}])
        if path.startswith("/networks/"):
            name = self._cid()
            if name in ("bridge", "host", "none"):
                return self._send(403, {"message": "内置网络"})
            if self.server.stateful:
                if name not in self.server.state["networks"]:
                    return self._send(404, {"message": "network %s not found" % name})
                self.server.state["networks"].discard(name)
                self._note_action("netrm", name)
            return self._send(204, b"")
        if path.startswith("/volumes/"):
            return self._send(204, b"")
        return self._send(404, {"message": "mock 未实现：DELETE %s" % self.path})


class UnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--socket", required=True)
    ap.add_argument("--log", default="")
    ap.add_argument("--stateful", action="store_true",
                    help="从空环境开始，create/start/stop/rm 真的改内存态（供部署类插件测试）")
    args = ap.parse_args()
    if os.path.exists(args.socket):
        os.unlink(args.socket)
    srv = UnixServer(args.socket, Handler)
    srv.req_log = args.log
    srv.stateful = bool(args.stateful)
    srv.state = {"containers": {}, "seq": 0,
                 "networks": {"bridge", "host", "none"}, "images": set()}
    srv.last_create = None
    srv.last_create_name = ""
    srv.last_network = ""
    srv.last_pull = ""
    srv.last_exec = None
    os.chmod(args.socket, 0o600)
    sys.stderr.write("mock docker ready at %s\n" % args.socket)
    sys.stderr.flush()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()

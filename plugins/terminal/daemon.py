#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AMS Web 终端守护进程 —— pty + unix socket，标准库实现。

安全模型（和宝塔「终端」一致，必须理解后再开）：
  * 只监听 **unix socket**（默认 /run/ams-terminal.sock，0600，root only），不开 TCP 端口；
  * 面板侧所有调用都要登录态 + CSRF，所以攻击面 = 面板本身；
  * 拿到这个 socket 就等于拿到 root shell —— 所以 P_ENABLED 默认 0，显式开启才可用；
  * 会话数有上限，空闲超时自动 kill，进程退出即回收。

协议：一条连接 = 一个 JSON 请求 + 一个 JSON 响应（换行分隔）：
  {"op":"ping"}
  {"op":"open","shell":"/bin/bash","cwd":"/root","rows":24,"cols":80}  -> {"id":1,...}
  {"op":"read","id":1,"off":0}          -> {"data":"...","off":123,"exited":false}
  {"op":"write","id":1,"data":"ls\\n"}
  {"op":"resize","id":1,"rows":30,"cols":100}
  {"op":"close","id":1}
  {"op":"list"}                          -> 会话列表
"""

import errno
import fcntl
import json
import os
import pty
import select
import signal
import socket
import struct
import sys
import termios
import time
import traceback

SOCK = os.environ.get("AMS_TERM_SOCKET") or "/run/ams-terminal.sock"
ENABLED = os.environ.get("AMS_TERM_ENABLED", "1") == "1"
MAX_SESSIONS = int(os.environ.get("AMS_TERM_MAX", "3") or 3)
IDLE = int(os.environ.get("AMS_TERM_IDLE", "1800") or 1800)
BUF_LIMIT = 512 * 1024
BUF_TRIM = 256 * 1024
MAX_LINE = 64 * 1024

SESSIONS = {}
NEXT_ID = [0]


def log(msg):
    sys.stdout.write("[%s] %s\n" % (time.strftime("%F %T"), msg))
    sys.stdout.flush()


def die(msg):
    log("ERROR " + msg)
    sys.exit(1)


class Session(object):
    def __init__(self, sid, pid, fd, rows, cols, shell):
        self.id = sid
        self.pid = pid
        self.fd = fd
        self.buf = bytearray()
        self.base = 0          # buf[0] 对应的全局偏移
        self.rows = rows
        self.cols = cols
        self.shell = shell
        self.created = time.time()
        self.used = time.time()
        self.exited = False
        os.set_blocking(fd, False)

    def pump(self):
        """把 pty 上可读的东西读干净，追加进环形缓冲。"""
        if self.exited:
            return
        while True:
            try:
                chunk = os.read(self.fd, 65536)
            except OSError as exc:
                if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                    return
                self.exited = True
                return
            if not chunk:
                self.exited = True
                return
            self.buf.extend(chunk)
            if len(self.buf) > BUF_LIMIT:
                drop = len(self.buf) - BUF_TRIM
                del self.buf[:drop]
                self.base += drop

    @property
    def end(self):
        return self.base + len(self.buf)

    def read_from(self, off):
        off = max(self.base, min(int(off or 0), self.end))
        data = bytes(self.buf[off - self.base:])
        return data, self.end

    def kill(self):
        for sig in (signal.SIGHUP, signal.SIGTERM):
            try:
                os.kill(self.pid, sig)
            except OSError:
                pass
            time.sleep(0.05)
            if not alive(self.pid):
                break
        try:
            os.kill(self.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            os.close(self.fd)
        except OSError:
            pass
        try:
            os.waitpid(self.pid, os.WNOHANG)
        except OSError:
            pass

    def info(self):
        return {"id": self.id, "pid": self.pid, "shell": self.shell,
                "rows": self.rows, "cols": self.cols, "exited": self.exited,
                "age": int(time.time() - self.created), "idle": int(time.time() - self.used),
                "bytes": self.end}


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def set_winsize(fd, rows, cols):
    rows = max(2, min(int(rows or 24), 400))
    cols = max(10, min(int(cols or 80), 500))
    try:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    except OSError:
        pass
    return rows, cols


def spawn(req):
    if len(SESSIONS) >= MAX_SESSIONS:
        raise RuntimeError("会话数已达上限 %d，先关掉一个" % MAX_SESSIONS)
    shell = str(req.get("shell") or os.environ.get("AMS_TERM_SHELL") or "/bin/bash")
    if not os.path.isfile(shell):
        shell = "/bin/sh"
    cwd = str(req.get("cwd") or "/root")
    if not os.path.isdir(cwd):
        cwd = "/"
    env = dict(os.environ)
    env.update({"TERM": "xterm-256color", "LANG": env.get("LANG", "C.UTF-8"),
                "COLORTERM": "truecolor"})
    pid, fd = pty.fork()
    if pid == 0:                                   # 子进程
        try:
            os.chdir(cwd)
            os.execvpe(shell, [shell, "-l"], env)
        finally:
            os._exit(1)
    rows, cols = set_winsize(fd, req.get("rows"), req.get("cols"))
    NEXT_ID[0] += 1
    sid = NEXT_ID[0]
    ses = Session(sid, pid, fd, rows, cols, shell)
    SESSIONS[sid] = ses
    log("open #%d pid=%d shell=%s" % (sid, pid, shell))
    return ses


def get(req):
    sid = int(req.get("id") or 0)
    ses = SESSIONS.get(sid)
    if not ses:
        raise RuntimeError("会话 #%s 不存在（可能已超时回收）" % sid)
    ses.used = time.time()
    return ses


def handle(req):
    op = str(req.get("op") or "")
    if op == "ping" or op == "":
        return {"ok": True, "pong": time.time(), "enabled": ENABLED,
                "sessions": len(SESSIONS), "max": MAX_SESSIONS, "idle": IDLE}
    if not ENABLED:
        raise RuntimeError("终端未启用：把插件参数「启用终端」设为 1")
    if op == "open":
        ses = spawn(req)
        ses.pump()
        return dict({"ok": True}, **ses.info())
    if op == "read":
        ses = get(req)
        ses.pump()
        data, end = ses.read_from(req.get("off") or 0)
        return {"ok": True, "id": ses.id, "off": end, "exited": ses.exited,
                "data": data.decode("utf-8", "replace")}
    if op == "write":
        ses = get(req)
        text = str(req.get("data") or "")
        if len(text) > 8192:
            raise RuntimeError("单次输入太长（上限 8192 字符）")
        try:
            os.write(ses.fd, text.encode("utf-8"))
        except OSError as exc:
            raise RuntimeError("写入失败：" + str(exc))
        return {"ok": True, "id": ses.id}
    if op == "resize":
        ses = get(req)
        ses.rows, ses.cols = set_winsize(ses.fd, req.get("rows"), req.get("cols"))
        return {"ok": True, "id": ses.id, "rows": ses.rows, "cols": ses.cols}
    if op == "close":
        ses = SESSIONS.pop(get(req).id, None)
        if ses:
            ses.kill()
            log("close #%d" % ses.id)
        return {"ok": True}
    if op == "list":
        return {"ok": True, "items": [s.info() for s in SESSIONS.values()]}
    if op == "shutdown":
        for ses in list(SESSIONS.values()):
            ses.kill()
        SESSIONS.clear()
        return {"ok": True, "detail": "所有会话已关闭"}
    raise RuntimeError("不支持的 op：%s" % op)


def reap_idle():
    now = time.time()
    for ses in list(SESSIONS.values()):
        ses.pump()
        if ses.exited and now - ses.used > 5:
            SESSIONS.pop(ses.id, None)
            ses.kill()
            log("reap #%d（进程已退出）" % ses.id)
        elif now - ses.used > IDLE:
            SESSIONS.pop(ses.id, None)
            ses.kill()
            log("reap #%d（空闲 %ds）" % (ses.id, IDLE))


def serve_conn(conn):
    conn.settimeout(5)
    data = b""
    while b"\n" not in data and len(data) < MAX_LINE:
        chunk = conn.recv(8192)
        if not chunk:
            break
        data += chunk
    try:
        req = json.loads(data.decode("utf-8", "replace") or "{}")
        if not isinstance(req, dict):
            raise ValueError("请求必须是 JSON 对象")
        resp = handle(req)
    except Exception as exc:                       # noqa: BLE001 —— 单请求失败不影响 daemon
        resp = {"error": str(exc)}
        if os.environ.get("AMS_TERM_DEBUG"):
            resp["trace"] = traceback.format_exc()
    try:
        conn.sendall((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
    except OSError:
        pass
    finally:
        try:
            conn.close()
        except OSError:
            pass


def main():
    if os.path.exists(SOCK):
        try:
            os.unlink(SOCK)
        except OSError:
            die("无法删除旧 socket：" + SOCK)
    parent = os.path.dirname(SOCK)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, 0o755)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(SOCK)
    os.chmod(SOCK, 0o600)
    srv.listen(16)
    srv.setblocking(False)
    log("listening %s enabled=%d max=%d idle=%ds" % (SOCK, ENABLED, MAX_SESSIONS, IDLE))

    def bye(_sig, _frm):
        log("收到退出信号，清理会话")
        for ses in list(SESSIONS.values()):
            ses.kill()
        try:
            os.unlink(SOCK)
        except OSError:
            pass
        sys.exit(0)

    signal.signal(signal.SIGTERM, bye)
    signal.signal(signal.SIGINT, bye)

    last_reap = 0
    while True:
        try:
            rlist = [srv] + [s.fd for s in SESSIONS.values() if not s.exited]
            ready, _, _ = select.select(rlist, [], [], 1.0)
        except OSError:
            ready = []
        for fd in ready:
            if fd is srv:
                try:
                    conn, _ = srv.accept()
                except OSError:
                    continue
                serve_conn(conn)
            else:
                for ses in SESSIONS.values():
                    if ses.fd == fd:
                        ses.pump()
        now = time.time()
        if now - last_reap > 5:
            reap_idle()
            last_reap = now


if __name__ == "__main__":
    main()

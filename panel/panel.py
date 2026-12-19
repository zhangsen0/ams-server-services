#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AMS 轻量管理面板（小内存服务器）

只依赖 Python 3 标准库；默认监听 0.0.0.0:18080。
功能：概览 / 服务启停 / 节点与订阅 / 日志 / 重新部署 / 改密码。
"""

import base64
import hashlib
import html
import hmac
import ipaddress
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import socketserver
try:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
except ImportError:  # Python 3.6（CentOS 7）没有 ThreadingHTTPServer
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class ThreadingHTTPServer(socketserver.ThreadingMixIn, HTTPServer):
        daemon_threads = True

from urllib.parse import parse_qs, unquote, urlparse

from core import *  # noqa: F401,F403  路径/配置常量与工具函数
from ui import APP_HTML, LOGIN_HTML

from auth import (check_session, csrf_for, login_allowed, login_failed,
                   make_session, password_ok)
import totp
from jobs import job_state, start_apply
from relay_host import (et_cfg, relay_action, relay_conf_payload, relay_detail, relay_health,
                        relay_job_state, relay_module, relay_save, relay_status,
                        start_relay_install)
from plugins_host import (FW_ENV, PLUGIN_API_MAX, UI_CSP, _fw_run, firewall_action,
                          firewall_payload, load_plugins, plugin_action, plugin_api,
                          plugin_install, plugin_logs, plugin_settings_save,
                          plugin_settings_state, plugin_states, plugin_stats,
                          plugin_ui_file, services_payload, sources_save, sources_state,
                          traffic_payload, upgrade_check, upgrade_start, upgrade_state,
                          visible_services)

# ---------------------------------------------------------------- handler
class Handler(BaseHTTPRequestHandler):
    server_version = "AMS/" + VERSION
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stdout.write("%s - - [%s] %s\n" % (self.address_string(), self.log_date_time_string(), fmt % args))

    # -- response helpers
    def _headers(self, code, ctype, length, extra=None):
        """统一响应头。extra 覆盖默认值（同键不重复发送），值为 list 时逐条发送。"""
        base = {
            "Content-Type": ctype,
            "Content-Length": str(length),
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": (
                "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
            ),
            "Cache-Control": "no-store",
        }
        for key, val in (extra or {}).items():
            base[key] = val
        self.send_response(code)
        for key, val in base.items():
            if isinstance(val, (list, tuple)):
                for item in val:
                    self.send_header(key, item)
            elif val is not None:
                self.send_header(key, val)
        self.end_headers()

    def send_bytes(self, code, body, ctype="text/plain; charset=utf-8", extra=None):
        self._headers(code, ctype, len(body), extra)
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_text(self, code, text, ctype="text/plain; charset=utf-8", extra=None):
        self.send_bytes(code, text.encode("utf-8"), ctype, extra)

    def send_json(self, code, obj, extra=None):
        self.send_bytes(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8", extra)

    def redirect(self, location, extra=None):
        headers = {"Location": location}
        if extra:
            headers.update(extra)
        self.send_bytes(303, b"", "text/plain; charset=utf-8", headers)

    def cookie(self):
        raw = self.headers.get("Cookie", "")
        for part in raw.split(";"):
            if "=" in part:
                key, val = part.split("=", 1)
                if key.strip() == "ams_session":
                    return unquote(val.strip())
        return ""

    def authed(self):
        return check_session(self.cookie())

    def require_auth(self):
        user = self.authed()
        if not user:
            self.send_json(401, {"error": "未登录"})
            return None
        return user

    def require_csrf(self):
        token = self.headers.get("X-CSRF", "")
        expected = csrf_for(self.cookie())
        if not token or not hmac.compare_digest(token, expected):
            self.send_json(403, {"error": "CSRF 校验失败，请刷新页面"})
            return False
        return True

    def body_json(self, limit=None):
        cap = MAX_BODY if limit is None else max(MAX_BODY, int(limit))
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length <= 0 or length > cap:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}

    def body_form(self):
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length <= 0 or length > MAX_BODY:
            return {}
        raw = self.rfile.read(length).decode("utf-8", "replace")
        parsed = parse_qs(raw)
        return {k: v[0] for k, v in parsed.items() if v}

    # -- pages
    def login_page(self, error="", otp=None):
        if otp is None:
            otp = totp.enabled()
        field = ""
        if otp:
            field = ('<label for="otp">二步验证码</label>'
                     '<input id="otp" name="otp" type="text" inputmode="numeric" autocomplete="one-time-code" '
                     'pattern="[0-9A-Za-z ]*" placeholder="6 位数字，或恢复码" autofocus>')
        html = (LOGIN_HTML.replace("__ERROR__", error).replace("__OTP_FIELD__", field))
        self.send_text(200 if not error else 401, html, "text/html; charset=utf-8")

    def app_page(self):
        csrf = csrf_for(self.cookie())
        page = (
            APP_HTML.replace("__CSRF__", csrf)
            .replace("__USER__", html.escape(PANEL_USER))
            .replace("__VERSION__", VERSION)
        )
        self.send_text(200, page, "text/html; charset=utf-8")

    # -- routing
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/healthz":
                self.send_text(200, "ok")
            elif path == "/login":
                if self.authed():
                    self.redirect("/")
                else:
                    self.login_page("")
            elif path == "/":
                if self.authed():
                    self.app_page()
                else:
                    self.redirect("/login")
            elif path.startswith("/sub/"):
                self.serve_sub(path)
            elif path.startswith("/plugin-ui/"):
                if not self.require_auth():
                    return
                pid, _, rel = path[len("/plugin-ui/"):].partition("/")
                try:
                    blob, ctype = plugin_ui_file(pid, rel)
                except ValueError as exc:
                    self.send_text(404, str(exc))
                    return
                self.send_bytes(200, blob, ctype, {
                    # 同源 iframe：只允许面板自己嵌，仍然禁止外部站点框本站
                    "X-Frame-Options": "SAMEORIGIN",
                    "Content-Security-Policy": UI_CSP,
                    "Cache-Control": "no-cache",
                })
            elif path == "/api/csrf":
                if self.require_auth():
                    self.send_json(200, {"csrf": csrf_for(self.cookie())})
            elif path == "/api/totp":
                if self.require_auth():
                    self.send_json(200, totp.state(PANEL_USER))
            elif path == "/api/status":
                if self.require_auth():
                    self.send_json(200, self.status_payload())
            elif path == "/api/services":
                if self.require_auth():
                    self.send_json(200, {"services": services_payload(), "systemd": HAS_SYSTEMD})
            elif path in ("/api/plugins", "/api/components"):
                if self.require_auth():
                    self.send_json(200, plugin_states())
            elif path == "/api/plugin/settings":
                if self.require_auth():
                    q = parse_qs(urlparse(self.path).query)
                    try:
                        self.send_json(200, plugin_settings_state((q.get("id") or [""])[0]))
                    except ValueError as exc:
                        self.send_json(400, {"error": str(exc)})
            elif path == "/api/plugin/stats":
                q = parse_qs(urlparse(self.path).query)
                if self.require_auth():
                    try:
                        self.send_json(200, plugin_stats((q.get("id") or [""])[0]))
                    except ValueError as exc:
                        self.send_json(400, {"error": str(exc)})
            elif path == "/api/plugin/logs":
                q = parse_qs(urlparse(self.path).query)
                if self.require_auth():
                    try:
                        self.send_json(200, plugin_logs(
                            (q.get("id") or [""])[0],
                            (q.get("i") or ["0"])[0],
                            (q.get("lines") or ["80"])[0],
                        ))
                    except ValueError as exc:
                        self.send_json(400, {"error": str(exc)})
            elif path == "/api/nodes":
                if self.require_auth():
                    self.send_json(200, self.nodes_payload())
            elif path == "/api/logs":
                if self.require_auth():
                    qs = parse_qs(parsed.query)
                    name = (qs.get("name") or ["panel"])[0]
                    if name not in {x["name"] for x in visible_services()}:
                        self.send_json(400, {"error": "未知服务或所属插件未安装"})
                        return
                    try:
                        lines = max(20, min(500, int((qs.get("lines") or ["120"])[0])))
                    except ValueError:
                        lines = 120
                    self.send_json(200, {"name": name, "text": self.logs_payload(name, lines)})
            elif path == "/api/job":
                if self.require_auth():
                    self.send_json(200, job_state())
            elif path == "/api/sources":
                if self.require_auth():
                    self.send_json(200, sources_state())
            elif path == "/api/settings":
                if self.require_auth():
                    self.send_json(200, self.settings_payload())
            elif path == "/api/relay":
                if self.require_auth():
                    self.send_json(200, relay_status())
            elif path == "/api/relay/detail":
                if self.require_auth():
                    self.send_json(200, relay_detail())
            elif path == "/api/relay/config":
                if self.require_auth():
                    self.send_json(200, relay_conf_payload())
            elif path == "/api/relay/health":
                if self.require_auth():
                    self.send_json(200, relay_health())
            elif path == "/api/relay/logs":
                if self.require_auth():
                    mod = relay_module()
                    qs = parse_qs(parsed.query)
                    src = (qs.get("src") or ["core"])[0]
                    try:
                        lines = max(20, min(1000, int((qs.get("lines") or ["200"])[0])))
                    except ValueError:
                        lines = 200
                    name = "core.log"
                    text = mod.tail(name, lines) if mod is not None else ""
                    self.send_json(200, {"src": src, "text": text})
            elif path == "/api/relay/job":
                if self.require_auth():
                    self.send_json(200, relay_job_state())
            elif path == "/api/firewall":
                if self.require_auth():
                    self.send_json(200, firewall_payload())
            elif path == "/api/upgrade":
                if self.require_auth():
                    self.send_json(200, upgrade_state())
            else:
                self.send_text(404, "not found")
        except BrokenPipeError:
            pass
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write(f"GET {path} error: {exc}\n")
            self.send_json(500, {"error": "服务端错误"})

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/login":
                form = self.body_form()
                ip = self.client_address[0]
                if not login_allowed(ip) or not password_ok(form.get("password", "")):
                    login_failed(ip)
                    time.sleep(0.4)
                    self.login_page("账号或密码错误（或尝试过于频繁）")
                    return
                if totp.enabled():
                    code = (form.get("otp") or "").strip()
                    if not code:
                        self.login_page("请输入二步验证码", otp=True)
                        return
                    if not totp.verify(code):
                        login_failed(ip)
                        time.sleep(0.4)
                        self.login_page("验证码不对，或这个码已经用过", otp=True)
                        return
                cookie = make_session()
                extra = {"Set-Cookie": f"ams_session={cookie}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_TTL}"}
                if scheme(self) == "https":
                    extra["Set-Cookie"] += "; Secure"
                self.redirect("/", extra)
                return
            if path == "/logout":
                self.send_bytes(303, b"", "text/plain; charset=utf-8",
                                {"Location": "/login", "Set-Cookie": "ams_session=; Path=/; Max-Age=0; SameSite=Strict"})
                return
            if not self.require_auth() or not self.require_csrf():
                return

            cap = PLUGIN_API_MAX if path == "/api/plugin/api" else MAX_BODY
            try:
                length = int(self.headers.get("Content-Length", 0) or 0)
            except ValueError:
                length = 0
            if length > cap:
                # 超限不读 body（避免被大包拖死），直接关连接，避免残留字节污染下一个请求
                self.close_connection = True
                self.send_json(413, {"error": f"请求体过大（{path} 上限 {cap // 1024}KB）"},
                               extra={"Connection": "close"})
                return

            if path == "/api/service":
                body = self.body_json()
                name = str(body.get("name", ""))
                action = str(body.get("action", ""))
                self.send_json(200, self.service_action(name, action))
            elif path == "/api/apply":
                try:
                    start_apply(self.body_json())
                except (ValueError, RuntimeError) as exc:
                    self.send_json(400, {"error": str(exc)})
                    return
                self.send_json(200, {"ok": True, "job": job_state()})
            elif path == "/api/plugin/install":
                body = self.body_json()
                pid = str(body.get("name") or body.get("id") or "")
                values = body.get("values") or {}
                if not isinstance(values, dict):
                    self.send_json(400, {"error": "values 必须是对象"})
                    return
                try:
                    self.send_json(200, plugin_install(pid, values))
                except ValueError as exc:
                    self.send_json(400, {"error": str(exc)})
                except RuntimeError as exc:
                    self.send_json(409, {"error": str(exc)})
            elif path in ("/api/plugin", "/api/component"):
                body = self.body_json()
                pid = str(body.get("name") or body.get("id") or "")
                action = str(body.get("action", ""))
                confirm = str(body.get("confirm", ""))
                try:
                    self.send_json(200, plugin_action(pid, action, confirm))
                except ValueError as exc:
                    self.send_json(400, {"error": str(exc)})
                except RuntimeError as exc:
                    self.send_json(409, {"error": str(exc)})
            elif path == "/api/plugin/settings":
                body = self.body_json()
                pid = str(body.get("name") or body.get("id") or "")
                values = body.get("values") or {}
                if not isinstance(values, dict):
                    self.send_json(400, {"error": "values 必须是对象"})
                    return
                try:
                    self.send_json(200, plugin_settings_save(pid, values))
                except ValueError as exc:
                    self.send_json(400, {"error": str(exc)})
                except RuntimeError as exc:
                    self.send_json(409, {"error": str(exc)})
            elif path == "/api/firewall":
                body = self.body_json()
                action = str(body.get("action") or "")
                spec = str(body.get("spec") or body.get("value") or "")
                try:
                    self.send_json(200, firewall_action(action, spec))
                except ValueError as exc:
                    self.send_json(400, {"error": str(exc)})
            elif path == "/api/upgrade":
                body = self.body_json()
                action = str(body.get("action") or "").strip()
                source = str(body.get("source") or "").strip()
                pid = str(body.get("id") or "").strip()
                try:
                    if action == "check":
                        self.send_json(200, upgrade_check(source))
                    elif action in ("panel", "plugins", "all", "plugin"):
                        self.send_json(200, upgrade_start(action, source, pid))
                    else:
                        self.send_json(400, {"error": "未知操作"})
                except ValueError as exc:
                    self.send_json(400, {"error": str(exc)})
            elif path == "/api/totp":
                body = self.body_json()
                action = str(body.get("action") or "").strip()
                code = str(body.get("code") or "")
                try:
                    if action == "setup":
                        out = totp.begin_setup(PANEL_USER)
                        out["message"] = "用验证器扫码或手输密钥，再填一个当前验证码启用"
                    elif action == "enable":
                        out = totp.enable(code)
                        out["message"] = "二步验证已启用，下次登录要验证码"
                    elif action == "disable":
                        out = totp.disable(code, password_ok=password_ok(str(body.get("password") or "")))
                        out["message"] = "二步验证已关闭"
                    elif action == "recovery":
                        out = {"recovery": totp.regen_recovery(code), "message": "新的恢复码已生成，旧的作废"}
                    else:
                        self.send_json(400, {"error": "未知操作"})
                        return
                    out["state"] = totp.state(PANEL_USER)
                    self.send_json(200, out)
                except totp.TotpError as exc:
                    self.send_json(400, {"error": str(exc)})
                except OSError as exc:
                    self.send_json(500, {"error": "读写 %s 失败：%s" % (totp.FILE, exc)})
            elif path == "/api/password":
                body = self.body_json()
                old = str(body.get("old", ""))
                new = str(body.get("new", ""))
                if not password_ok(old):
                    self.send_json(400, {"error": "原密码不正确"})
                    return
                if len(new) < 8:
                    self.send_json(400, {"error": "新密码至少 8 位"})
                    return
                self.save_password(new)
                self.send_json(200, {"ok": True, "message": "密码已保存，下次登录生效"})
            elif path == "/api/sources":
                try:
                    self.send_json(200, sources_save(self.body_json()))
                except ValueError as exc:
                    self.send_json(400, {"error": str(exc)})
            elif path == "/api/settings":
                body = self.body_json()
                value = str(body.get("sub_base", "")).strip().rstrip("/")
                if not sub_base_ok(value):
                    self.send_json(400, {"error": "对外地址必须是 http(s)://域名[:端口]，不能带账号或空格"})
                    return
                try:
                    panel_env_set("AMS_SUB_BASE", value)
                except OSError as exc:
                    self.send_json(500, {"error": "写入 panel.env 失败：%s" % exc})
                    return
                self.send_json(200, {
                    "ok": True,
                    "message": "已保存" if value else "已清空，改用当前访问地址",
                    "sub_base": value,
                    "sub_effective": sub_base(self),
                })
            elif path == "/api/relay/action":
                body = self.body_json()
                do = str(body.get("do", ""))
                if do == "install":
                    try:
                        et_port = int(str(body.get("et_port") or 0).strip() or 0)
                    except ValueError:
                        self.send_json(400, {"error": "端口必须是数字"})
                        return
                    for p in (et_port,):
                        if p and not 1 <= p <= 65535:
                            self.send_json(400, {"error": "端口超出范围"})
                            return
                    src = str(body.get("source") or "").strip()
                    if src and src not in {x["id"] for x in sources_state()["items"]}:
                        self.send_json(400, {"error": "未知内核源"})
                        return
                    try:
                        start_relay_install(et_port, src)
                    except RuntimeError as exc:
                        self.send_json(409, {"error": str(exc)})
                        return
                    self.send_json(200, {"ok": True, "job": relay_job_state()})
                else:
                    try:
                        self.send_json(200, relay_action(do))
                    except ValueError as exc:
                        self.send_json(400, {"error": str(exc)})
            elif path == "/api/relay/config":
                try:
                    self.send_json(200, relay_save(self.body_json()))
                except ValueError as exc:
                    self.send_json(400, {"error": str(exc)})
            elif path == "/api/plugin/api":
                # 插件接口：文件/日志这类 payload 会比普通表单大，单独放宽请求体上限
                body = self.body_json(limit=PLUGIN_API_MAX)
                pid = str(body.get("id") or body.get("name") or "")
                ep = str(body.get("ep") or body.get("endpoint") or "")
                payload = body.get("payload")
                if payload is None:
                    payload = {k: v for k, v in body.items()
                               if k not in ("id", "name", "ep", "endpoint")}
                try:
                    self.send_json(200, plugin_api(pid, ep, payload))
                except ValueError as exc:
                    self.send_json(400, {"error": str(exc)})
                except RuntimeError as exc:
                    self.send_json(409, {"error": str(exc)})
            else:
                self.send_text(404, "not found")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write(f"POST {path} error: {exc}\n")
            self.send_json(500, {"error": "服务端错误"})

    # -- API payloads
    def status_payload(self):
        meminfo = {}
        for line in read_text("/proc/meminfo").splitlines():
            if ":" in line:
                key, val = line.split(":", 1)
                meminfo[key] = int(val.strip().split()[0]) if val.strip().split() else 0
        total = meminfo.get("MemTotal", 0)
        avail = meminfo.get("MemAvailable", meminfo.get("MemFree", 0))
        used = max(0, total - avail)
        swap_total = meminfo.get("SwapTotal", 0)
        swap_free = meminfo.get("SwapFree", 0)
        load = os.getloadavg() if hasattr(os, "getloadavg") else (0, 0, 0)
        disk = shutil.disk_usage("/")
        uptime = float(read_text("/proc/uptime").split()[0] or 0) if read_text("/proc/uptime") else 0
        host = read_text("/etc/hostname").strip() or os.uname().nodename
        ips = local_ips()
        ip = ips[0] if ips else ""
        public_ip = public_ip_cached()
        return {
            "host": host,
            "kernel": os.uname().release,
            "uptime": int(uptime),
            "load": [round(x, 2) for x in load],
            "memory": {
                "total_kb": total,
                "used_kb": used,
                "available_kb": avail,
                "percent": round(used * 100.0 / total, 1) if total else 0,
            },
            "swap": {
                "total_kb": swap_total,
                "used_kb": max(0, swap_total - swap_free),
            },
            "disk": {
                "total": disk.total,
                "used": disk.used,
                "free": disk.free,
                "percent": round(disk.used * 100.0 / disk.total, 1),
            },
            "ip": ip,
            "ips": ips,
            "public_ip": public_ip,
            "services": services_payload(),
            "traffic": traffic_payload(),
            "protocols": protocol_states(),
            "job": job_state(),
            "systemd": HAS_SYSTEMD,
            "version": VERSION,
        }

    def nodes_payload(self):
        links = [x for x in read_text(os.path.join(AGS_HOME, "jhsub.txt")).splitlines() if x.strip()]
        uuid = read_text(os.path.join(AGS_HOME, "uuid"), 80).strip()
        base = f"{sub_base(self)}/sub/{SUB_TOKEN}"
        conf = read_conf()
        try:
            updated = int(os.path.getmtime(os.path.join(AGS_HOME, "jhsub.txt")))
        except OSError:
            updated = 0
        return {
            "uuid": uuid,
            "updated": updated,
            "name": conf.get("AMS_NAME", ""),
            "links": links[:200],
            "subs": {
                "clash": f"{base}/clash.yaml",
                "singbox": f"{base}/singbox.json",
                "links": f"{base}/links.txt",
                "base64": f"{base}/base64.txt",
            },
            "files": {
                "clash": os.path.isfile(os.path.join(AGS_HOME, "clmi.yaml")),
                "singbox": os.path.isfile(os.path.join(AGS_HOME, "sbox.json")),
            },
        }

    def logs_payload(self, name, lines):
        # 交给 ams 统一取日志（systemd / nohup / 文件都由它决定），面板不写死路径
        res = run([AMS_BIN, "logs", name, str(int(lines))], timeout=10)
        text = ((res.stdout or "") + (res.stderr or "")).strip()
        return text or "暂无日志（服务可能未启动）"

    def settings_payload(self):
        data = {
            "bind": BIND,
            "port": PORT,
            "user": PANEL_USER,
            "home": AGS_HOME,
            "conf": AMS_CONF,
            "bin": AMS_BIN,
            "dry_run": DRY_RUN,
            "version": VERSION,
            "systemd": HAS_SYSTEMD,
            "sources": sources_state(),
            "sub_base": (load_env(ENV_FILE).get("AMS_SUB_BASE") or "").strip().rstrip("/"),
            "sub_effective": sub_base(self),
        }
        nodes_env = load_env(AMS_CONF)
        data["argo"] = {
            "protocol": nodes_env.get("AMS_ARGO", ""),
            "domain": nodes_env.get("AMS_ARGO_DOMAIN", ""),
            "has_token": bool(nodes_env.get("AMS_ARGO_TOKEN", "")),
        }
        if any(man["id"] == "easytier" for man in load_plugins().values()):
            et_env = load_env(cfg("AMS_ET_ENV", "/etc/ams/easytier.env"))
            data["easytier"] = {
                "port": et_env.get("ET_PORT", "30168"),
                "installed": os.path.isdir(os.path.join(ET_HOME, "bin")),
            }
        return data

    def service_action(self, name, action):
        svc = next((s for s in visible_services() if s["name"] == name), None)
        if not svc:
            return {"error": "未知服务或所属插件未安装"}
        if name == "panel":
            return {"error": "面板自身请在 SSH 中用 systemctl restart ams-panel"}
        if action not in ("start", "stop", "restart"):
            return {"error": "未知操作"}
        if not HAS_SYSTEMD:
            return {"error": "当前系统没有 systemd，请用 ams 命令管理"}
        if DRY_RUN:
            return {"ok": True, "output": f"[dry-run] systemctl {action} {svc['unit']}"}
        res = run(["systemctl", action, svc["unit"]], timeout=15)
        time.sleep(1)
        state = service_state(svc)
        return {
            "ok": res.returncode == 0,
            "output": (res.stdout + res.stderr).strip() or "(无输出)",
            "state": state,
        }

    def save_password(self, new_password):
        global PASS_HASH
        salt = os.urandom(8).hex()
        digest = hashlib.sha256((salt + new_password).encode()).hexdigest()
        PASS_HASH = f"sha256${salt}${digest}"
        lines = []
        found = False
        try:
            with open(ENV_FILE, encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith("PANEL_PASS_HASH="):
                        lines.append(f"PANEL_PASS_HASH={PASS_HASH}\n")
                        found = True
                    else:
                        lines.append(line)
        except OSError:
            lines = []
        if not found:
            lines.append(f"PANEL_PASS_HASH={PASS_HASH}\n")
        tmp = ENV_FILE + ".tmp"
        parent = os.path.dirname(ENV_FILE)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.writelines(lines)
        os.chmod(tmp, 0o600)
        os.replace(tmp, ENV_FILE)

    # -- subscription files
    def serve_sub(self, path):
        parts = path.split("/")
        if len(parts) != 4 or parts[1] != "sub":
            self.send_text(404, "not found")
            return
        token, filename = parts[2], parts[3]
        if not SUB_TOKEN or not hmac.compare_digest(token, SUB_TOKEN):
            self.send_text(404, "not found")
            return
        mapping = {
            "links.txt": ("jhsub.txt", "text/plain; charset=utf-8"),
            "clash.yaml": ("clmi.yaml", "text/yaml; charset=utf-8"),
            "singbox.json": ("sbox.json", "application/json; charset=utf-8"),
        }
        if filename == "base64.txt":
            raw = read_text(os.path.join(AGS_HOME, "jhsub.txt")).encode()
            if not raw:
                self.send_text(404, "not ready")
                return
            self.send_text(200, base64.b64encode(raw).decode())
            return
        if filename not in mapping:
            self.send_text(404, "not found")
            return
        src, ctype = mapping[filename]
        data = read_text(os.path.join(AGS_HOME, src))
        if not data:
            self.send_text(404, "not ready")
            return
        # 订阅必须每次现取：任何中间层缓存都会让客户端一直拿到旧节点
        self.send_text(200, data, ctype, {
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
            "Vary": "*",
        })


# ---------------------------------------------------------------- pages


def main():
    if not SESSION_SECRET or not PASS_HASH:
        sys.stderr.write("缺少 SESSION_SECRET / PANEL_PASS_HASH，请先运行 install.sh\n")
        sys.exit(2)
    httpd = ThreadingHTTPServer((BIND, PORT), Handler)
    httpd.daemon_threads = True
    sys.stdout.write(f"AMS panel listening on {BIND}:{PORT}\n")
    sys.stdout.flush()
    # 面板端口可能被重装改过：启动后异步重应用一次防火墙，确保新面板端口进基础保护，避免锁死
    if not DRY_RUN and os.path.exists(FW_ENV):
        def _fw_sync():
            try:
                _fw_run(["apply"], timeout=20)
            except Exception:  # noqa: BLE001
                pass
        threading.Thread(target=_fw_sync, daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

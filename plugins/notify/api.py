#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AMS 通知渠道 —— SMTP / Telegram / 钉钉 / 企业微信 / 通用 Webhook。

对标宝塔的「消息通道」：告警、备份结果、证书到期都从这里出去。
其他插件（healthcheck / backup / cloudbackup）通过 `send` 端点复用同一个渠道。

设计：
  * 真源 `<confdir>/plugins/notify/channels.json`（600，含密钥；接口返回一律打码）；
  * 历史 `<confdir>/plugins/notify/history.jsonl`（只留最近 200 条，含失败原因）；
  * 只用标准库 urllib/smtplib，不装依赖；
  * 发信是**对外动作**，所以面板侧必须在 UI 上点了「发送测试」才会真发，
    `send` 端点也要求显式 channel 或 all，不会因为读状态就发请求。
"""

import base64
import hashlib
import hmac
import json
import os
import re
import smtplib
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from email.header import Header
from email.mime.text import MIMEText
from email.utils import formataddr

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "_shared"))
from ams_api import Ams, AmsError  # noqa: E402

a = Ams("notify")

DIR = os.path.join(a.conf_dir, "plugins", "notify")
CHANNELS = os.path.join(DIR, "channels.json")
HISTORY = os.path.join(DIR, "history.jsonl")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$")
KINDS = ("smtp", "telegram", "dingtalk", "wecom", "webhook")
SECRET_KEYS = ("password", "token", "secret", "key", "webhook")
MASK = "******"


def timeout():
    try:
        return max(3, min(int(a.conf("P_TIMEOUT", "10")), 60))
    except ValueError:
        return 10


def load():
    try:
        with open(CHANNELS, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = {}
    return data if isinstance(data, dict) else {}


def save(data):
    a.mkdir(DIR, 0o700)
    tmp = CHANNELS + ".part"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, CHANNELS)


def masked(ch):
    out = {}
    for key, val in ch.items():
        if any(s in key for s in SECRET_KEYS) and val:
            out[key] = MASK
        else:
            out[key] = val
    return out


def push_history(entry):
    a.mkdir(DIR, 0o700)
    entry["ts"] = time.strftime("%Y-%m-%d %H:%M:%S")
    lines = []
    try:
        with open(HISTORY, encoding="utf-8") as fh:
            lines = fh.read().splitlines()[-200:]
    except OSError:
        pass
    lines.append(json.dumps(entry, ensure_ascii=False))
    a.write_text(HISTORY, "\n".join(lines[-200:]) + "\n", 0o600)


# ------------------------------------------------------------------ 发送
def http_post_json(url, payload, headers=None):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json; charset=utf-8")
    req.add_header("User-Agent", "AMS-notify/1.0")
    for key, val in (headers or {}).items():
        req.add_header(key, val)
    try:
        with urllib.request.urlopen(req, timeout=timeout()) as resp:
            raw = resp.read(4096).decode("utf-8", "replace")
            return resp.status, raw
    except urllib.error.HTTPError as exc:
        return exc.code, (exc.read(2048).decode("utf-8", "replace") if exc.fp else "")
    except (urllib.error.URLError, OSError) as exc:
        raise AmsError("连不上 %s：%s" % (urllib.parse.urlsplit(url).netloc, exc))


def send_smtp(ch, title, body):
    host = ch.get("host") or ""
    if not host:
        raise AmsError("SMTP 渠道缺 host")
    try:
        port = int(ch.get("port") or (465 if ch.get("ssl") else 587))
    except (TypeError, ValueError):
        raise AmsError("SMTP 端口不是数字")
    if not (1 <= port <= 65535):
        raise AmsError("SMTP 端口越界")
    sender = ch.get("from") or ch.get("user") or ""
    if not sender:
        raise AmsError("SMTP 渠道缺发件地址")
    to = [x.strip() for x in re.split(r"[\s,;]+", str(ch.get("to") or "")) if x.strip()]
    if not to:
        raise AmsError("SMTP 渠道缺收件地址")
    for addr in to:
        if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", addr):
            raise AmsError("收件地址不合法：%s" % addr)
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = Header(title, "utf-8")
    msg["From"] = formataddr((str(Header("AMS", "utf-8")), sender))
    msg["To"] = ", ".join(to)
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE if ch.get("insecure") else ssl.CERT_REQUIRED
    try:
        if ch.get("ssl"):
            srv = smtplib.SMTP_SSL(host, port, timeout=timeout(), context=ctx)
        else:
            srv = smtplib.SMTP(host, port, timeout=timeout())
        try:
            if ch.get("starttls") and not ch.get("ssl"):
                srv.starttls(context=ctx)
            if ch.get("user"):
                srv.login(ch.get("user"), ch.get("password") or "")
            srv.sendmail(sender, to, msg.as_string())
        finally:
            try:
                srv.quit()
            except Exception:  # noqa: BLE001
                pass
    except smtplib.SMTPAuthenticationError:
        raise AmsError("SMTP 认证失败（看账号/授权码，很多邮箱要专用授权码）")
    except (smtplib.SMTPException, OSError) as exc:
        raise AmsError("SMTP 发送失败：%s" % exc)
    return "已投递 %d 个收件人" % len(to)


def check_hook(url, label):
    """钉钉/企业微信官方 webhook 只有 https；本地回环放行，方便自建中转和联调。"""
    if url.startswith("https://"):
        return url
    if re.match(r"^http://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?/", url):
        return url
    raise AmsError("%s webhook 必须是 https 地址（只有本地回环允许 http）" % label)


def send_telegram(ch, title, body):
    token = ch.get("token") or ""
    chat = str(ch.get("chat_id") or "")
    if not token or not chat:
        raise AmsError("Telegram 渠道缺 token / chat_id")
    url = "https://api.telegram.org/bot%s/sendMessage" % token
    code, raw = http_post_json(url, {"chat_id": chat, "text": "%s\n%s" % (title, body)})
    if code != 200:
        raise AmsError("Telegram 返回 %d：%s" % (code, raw[:200]))
    return "Telegram 已发送"


def send_dingtalk(ch, title, body):
    hook = ch.get("webhook") or ""
    secret = ch.get("secret") or ""
    check_hook(hook, "钉钉")
    url = hook
    if secret:
        ts = str(int(time.time() * 1000))
        digest = hmac.new(secret.encode("utf-8"), ("%s\n%s" % (ts, secret)).encode("utf-8"),
                          hashlib.sha256).digest()
        sign = urllib.parse.quote_plus(base64.b64encode(digest))
        url = "%s&timestamp=%s&sign=%s" % (hook, ts, sign)
    code, raw = http_post_json(url, {"msgtype": "text", "text": {"content": "%s\n%s" % (title, body)}})
    if code != 200 or '"errcode":0' not in raw.replace(" ", ""):
        raise AmsError("钉钉返回 %d：%s" % (code, raw[:200]))
    return "钉钉已发送%s" % ("（已加签）" if secret else "")


def send_wecom(ch, title, body):
    hook = ch.get("webhook") or ""
    check_hook(hook, "企业微信")
    code, raw = http_post_json(hook, {"msgtype": "text", "text": {"content": "%s\n%s" % (title, body)}})
    if code != 200 or '"errcode":0' not in raw.replace(" ", ""):
        raise AmsError("企业微信返回 %d：%s" % (code, raw[:200]))
    return "企业微信已发送"


def send_webhook(ch, title, body):
    url = ch.get("webhook") or ch.get("url") or ""
    if not url.startswith(("http://", "https://")):
        raise AmsError("webhook 地址必须是 http(s)")
    headers = {}
    if ch.get("token"):
        headers["Authorization"] = "Bearer %s" % ch["token"]
    code, raw = http_post_json(url, {"title": title, "body": body,
                                     "ts": int(time.time()), "source": "ams"}, headers)
    if code < 200 or code >= 300:
        raise AmsError("webhook 返回 %d：%s" % (code, raw[:200]))
    return "webhook 已推送（%d）" % code


SENDERS = {"smtp": send_smtp, "telegram": send_telegram, "dingtalk": send_dingtalk,
           "wecom": send_wecom, "webhook": send_webhook}


def do_send(name, ch, title, body):
    try:
        detail = SENDERS[ch["type"]](ch, title, body)
    except AmsError as exc:
        push_history({"channel": name, "type": ch.get("type"), "title": title,
                      "ok": False, "error": str(exc)[:300]})
        raise
    push_history({"channel": name, "type": ch.get("type"), "title": title, "ok": True, "detail": detail})
    return detail


# ------------------------------------------------------------------ 端点
def ep_status(payload):
    data = load()
    hist = []
    try:
        with open(HISTORY, encoding="utf-8") as fh:
            for line in fh.read().splitlines()[-5:]:
                try:
                    hist.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return {"ok": True, "total": len(data),
            "enabled": sum(1 for c in data.values() if c.get("enabled", True)),
            "kinds": sorted(set(c.get("type") for c in data.values())),
            "recent": hist, "timeout": timeout(),
            "warn": "发信是对外动作：测试消息会真的发出去，注意别把测试机变成垃圾邮件源"}


def ep_channels(payload):
    data = load()
    rows = []
    for name in sorted(data):
        ch = masked(data[name])
        ch["name"] = name
        rows.append(ch)
    return {"ok": True, "rows": rows, "total": len(rows), "kinds": list(KINDS)}


def ep_save(payload):
    a.need_root()
    name = str(payload.get("name") or "").strip()
    if not NAME_RE.match(name):
        raise AmsError("渠道名只能用字母数字 _ . -（32 内）")
    kind = str(payload.get("type") or "").lower()
    if kind not in KINDS:
        raise AmsError("渠道类型只能是：%s" % " / ".join(KINDS))
    data = load()
    old = data.get(name, {})
    ch = {"type": kind, "enabled": bool(payload.get("enabled", True))}
    for key in ("host", "user", "password", "from", "to", "token", "secret", "chat_id",
                "webhook", "url", "port", "ssl", "starttls", "insecure", "note"):
        if key not in payload:
            if key in old:
                ch[key] = old[key]
            continue
        val = payload[key]
        if key in SECRET_KEYS and val in (MASK, ""):
            if key in old:                     # 前端回传打码值 = 不改
                ch[key] = old[key]
            continue
        if key in ("ssl", "starttls", "insecure"):
            ch[key] = bool(val)
        elif key == "port":
            try:
                ch[key] = int(val or 0)
            except (TypeError, ValueError):
                raise AmsError("端口必须是数字")
        else:
            ch[key] = str(val)[:2000]
    if kind == "smtp" and not ch.get("host"):
        raise AmsError("SMTP 渠道必须填服务器地址")
    if kind in ("dingtalk", "wecom", "webhook") and not (ch.get("webhook") or ch.get("url")):
        raise AmsError("%s 渠道必须填 webhook 地址" % kind)
    if kind == "telegram" and not (ch.get("token") and ch.get("chat_id")):
        raise AmsError("Telegram 渠道必须填 token 和 chat_id")
    data[name] = ch
    save(data)
    return {"ok": True, "name": name, "msg": "已保存"}


def ep_remove(payload):
    a.need_root()
    name = str(payload.get("name") or "")
    data = load()
    if name not in data:
        raise AmsError("没有这个渠道：%s" % name)
    if str(payload.get("confirm") or "") != name:
        raise AmsError("需要输入渠道名确认删除")
    data.pop(name)
    save(data)
    return {"ok": True, "removed": name}


def ep_test(payload):
    name = str(payload.get("name") or "")
    data = load()
    if name not in data:
        raise AmsError("没有这个渠道：%s" % name)
    ch = data[name]
    if not ch.get("enabled", True):
        raise AmsError("该渠道是停用状态")
    detail = do_send(name, ch, payload.get("title") or "AMS 测试消息",
                     payload.get("body") or "这是一条来自 AMS 面板的测试消息，收到即渠道可用。")
    return {"ok": True, "name": name, "detail": detail}


def ep_send(payload):
    """供其他插件调用：channel=名字 或 all=true。"""
    title = str(payload.get("title") or "AMS 通知")[:200]
    body = str(payload.get("body") or "")[:8000]
    data = load()
    targets = []
    if payload.get("all"):
        targets = [n for n, c in data.items() if c.get("enabled", True)]
    else:
        name = str(payload.get("channel") or "")
        if name not in data:
            raise AmsError("没有这个渠道：%s" % name)
        targets = [name]
    if not targets:
        raise AmsError("没有可用渠道")
    results, errors = [], []
    for name in targets:
        try:
            results.append({"channel": name, "detail": do_send(name, data[name], title, body)})
        except AmsError as exc:
            errors.append({"channel": name, "error": str(exc)})
    if errors and not results:
        raise AmsError("；".join("%s：%s" % (e["channel"], e["error"]) for e in errors))
    return {"ok": True, "sent": results, "errors": errors}


def ep_history(payload):
    try:
        with open(HISTORY, encoding="utf-8") as fh:
            lines = fh.read().splitlines()[-100:]
    except OSError:
        lines = []
    rows = []
    for line in reversed(lines):
        try:
            rows.append(json.loads(line))
        except ValueError:
            pass
    return {"ok": True, "rows": rows, "total": len(rows)}


def ep_clear_history(payload):
    a.write_text(HISTORY, "", 0o600)
    return {"ok": True}


ROUTES = {
    "status": ep_status, "channels": ep_channels, "save": ep_save, "remove": ep_remove,
    "test": ep_test, "send": ep_send, "history": ep_history, "clear_history": ep_clear_history,
}

if __name__ == "__main__":
    sys.exit(a.main(ROUTES))

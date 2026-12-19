#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""面板认证：密码校验、会话 cookie 签名、CSRF、登录失败限速。

独立成模块是为了让「认证」只有一处实现，路由层只判断 authed()。"""

import base64
import hashlib
import hmac
import time

from core import *  # noqa: F401,F403

# ---------------------------------------------------------------- auth
def password_ok(password):
    if not PASS_HASH:
        return False
    try:
        algo, salt, digest = PASS_HASH.split("$", 2)
    except ValueError:
        return False
    if algo != "sha256":
        return False
    calc = hashlib.sha256((salt + password).encode()).hexdigest()
    return hmac.compare_digest(calc, digest)


def b64e(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def b64d(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def sign(payload):
    return hmac.new(SESSION_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()[:40]


def make_session():
    payload = f"{int(time.time()) + SESSION_TTL}:{PANEL_USER}"
    return b64e(payload.encode()) + "." + sign(payload)


def check_session(cookie):
    if not cookie or "." not in cookie or not SESSION_SECRET:
        return None
    payload_b64, sig = cookie.rsplit(".", 1)
    try:
        payload = b64d(payload_b64).decode()
        exp, user = payload.split(":", 1)
    except (ValueError, UnicodeDecodeError):
        return None
    if not hmac.compare_digest(sign(payload), sig):
        return None
    try:
        expired = int(exp) < time.time()
    except ValueError:
        return None
    if expired:
        return None
    return user


def csrf_for(cookie):
    return hmac.new(SESSION_SECRET.encode(), ("csrf:" + cookie).encode(), hashlib.sha256).hexdigest()[:24]


def login_allowed(ip):
    now = time.time()
    with FAILS_LOCK:
        item = FAILS.get(ip)
        if not item or now > item[1] + 300:
            FAILS[ip] = [0, now]
            return True
        return item[0] < 6


def login_failed(ip):
    with FAILS_LOCK:
        if ip in FAILS:
            FAILS[ip][0] += 1

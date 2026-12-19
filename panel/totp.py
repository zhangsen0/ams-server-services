#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TOTP 二步验证（RFC 6238）：HMAC-SHA1 / 30 秒 / 6 位，带防重放与一次性恢复码。

配置独立成 `/etc/ams/panel-totp.json`（600），不动 panel.env：
  {"secret": "...", "enabled": true, "last_step": 12345,
   "recovery": ["<sha256 hex>", ...], "created": 1700000000}

安全约定：
  * 密钥只落在 600 文件里，接口在已启用后**不再回显** secret；
  * 每个时间步只能成功一次（last_step 单调递增），同一码重放无效；
  * 恢复码只存 sha256，用掉即从列表移除；
  * 允许 ±1 步漂移（30s），再多就要求校时。
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import time

FILE = os.environ.get("AMS_TOTP_FILE", "/etc/ams/panel-totp.json")
STEP = 30
DIGITS = 6
WINDOW = 1
RECOVERY_COUNT = 10
B32 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"


class TotpError(Exception):
    pass


# ---------------------------------------------------------------- 存储
def load():
    try:
        with open(FILE, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save(data):
    folder = os.path.dirname(FILE)
    if folder:
        os.makedirs(folder, mode=0o700, exist_ok=True)
    tmp = FILE + ".part"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, FILE)


def enabled():
    data = load()
    return bool(data.get("enabled") and data.get("secret"))


# ---------------------------------------------------------------- 算法
def b32encode(raw):
    return base64.b32encode(raw).decode().rstrip("=")


def b32decode(text):
    clean = "".join(c for c in str(text or "").upper() if c in B32)
    if not clean:
        raise TotpError("密钥为空")
    return base64.b32decode(clean + "=" * (-len(clean) % 8))


def hotp(secret, counter):
    key = b32decode(secret)
    mac = hmac.new(key, struct.pack(">Q", int(counter)), hashlib.sha1).digest()
    offset = mac[-1] & 0x0F
    code = (struct.unpack(">I", mac[offset:offset + 4])[0] & 0x7FFFFFFF) % (10 ** DIGITS)
    return str(code).rjust(DIGITS, "0")


def step_now():
    return int(time.time() // STEP)


def match(secret, code, window=WINDOW):
    """返回命中的时间步（int），不匹配返回 None。"""
    code = "".join(c for c in str(code or "") if c.isdigit())
    if len(code) != DIGITS:
        return None
    now = step_now()
    for delta in range(-window, window + 1):
        cand = now + delta
        if hmac.compare_digest(hotp(secret, cand), code):
            return cand
    return None


def new_secret():
    return b32encode(secrets.token_bytes(20))


def uri(secret, user="admin", issuer="AMS"):
    from urllib.parse import quote
    label = quote("%s:%s" % (issuer, user))
    return ("otpauth://totp/%s?secret=%s&issuer=%s&algorithm=SHA1&digits=%d&period=%d"
            % (label, secret, quote(issuer), DIGITS, STEP))


# ---------------------------------------------------------------- 恢复码
def gen_recovery(count=RECOVERY_COUNT):
    """返回 (明文列表, sha256 列表)——明文只在生成时给用户看一次。"""
    plain, hashed = [], []
    for _ in range(count):
        raw = "".join(secrets.choice(B32) for _ in range(8))
        code = raw[:4] + "-" + raw[4:]
        plain.append(code)
        hashed.append(hashlib.sha256(code.replace("-", "").encode()).hexdigest())
    return plain, hashed


def _norm(code):
    return str(code or "").strip().upper().replace("-", "").replace(" ", "")


def use_recovery(code):
    """匹配恢复码，命中就把它从列表里删掉（一次性）。"""
    data = load()
    target = _norm(code)
    if not target:
        return False
    digest = hashlib.sha256(target.encode()).hexdigest()
    left = list(data.get("recovery") or [])
    if digest not in left:
        return False
    left.remove(digest)
    data["recovery"] = left
    save(data)
    return True


# ---------------------------------------------------------------- 生命周期
def begin_setup(user="admin"):
    """生成待确认的密钥（enabled 仍为 false，直到用户输入一个有效码）。"""
    data = load()
    if data.get("enabled"):
        raise TotpError("二步验证已启用，先关闭再重新配置")
    secret = new_secret()
    plain, hashed = gen_recovery()
    data.update({"secret": secret, "enabled": False, "recovery": hashed,
                 "created": int(time.time()), "last_step": 0, "user": user})
    save(data)
    return {"secret": secret, "uri": uri(secret, user), "recovery": plain}


def enable(code):
    data = load()
    if data.get("enabled"):
        return {"already": True}
    secret = data.get("secret")
    if not secret:
        raise TotpError("先点「生成密钥」再来启用")
    hit = match(secret, code, window=2)
    if hit is None:
        raise TotpError("验证码不对：确认手机时间准确（误差 30 秒内）")
    data["enabled"] = True
    data["last_step"] = hit
    save(data)
    return {"enabled": True}


def disable(code="", password_ok=False):
    data = load()
    if not data.get("enabled"):
        return {"enabled": False}
    if not password_ok:
        if not verify(code, window=2):
            raise TotpError("要关闭二步验证，请输入当前的 6 位验证码（或恢复码）")
    try:
        os.unlink(FILE)
    except OSError:
        pass
    return {"enabled": False}


def verify(code, window=WINDOW):
    """登录/敏感操作用校验：先试 TOTP（强制单调递增防重放），再试一次性恢复码。"""
    data = load()
    if not data.get("enabled"):
        return True
    secret = data.get("secret") or ""
    hit = match(secret, code, window=window)
    if hit is not None:
        last = int(data.get("last_step") or 0)
        if hit <= last:
            return False              # 该时间步的码已经被用过
        data["last_step"] = hit
        save(data)
        return True
    return use_recovery(code)


def state(user="admin"):
    data = load()
    pend = bool(data.get("secret")) and not data.get("enabled")
    out = {"enabled": bool(data.get("enabled")), "pending": pend,
           "recovery_left": len(data.get("recovery") or []) if data.get("enabled") else 0,
           "file": FILE}
    if pend:
        out["secret"] = data["secret"]
        out["uri"] = uri(data["secret"], user)
    return out


def regen_recovery(code):
    if not verify(code, window=2):
        raise TotpError("验证码不对")
    plain, hashed = gen_recovery()
    data = load()
    data["recovery"] = hashed
    save(data)
    return plain

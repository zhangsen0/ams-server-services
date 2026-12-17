#!/usr/bin/env python3
"""fail2ban-lite：按 auth 日志增量统计失败登录，超阈值用 iptables/ip6tables 封禁。"""
import json
import os
import re
import subprocess
import sys
import time

ENVF = sys.argv[1]
STATE = sys.argv[2]
LOGS = ("/var/log/auth.log", "/var/log/secure", "/var/log/messages")

RE_FAIL = re.compile(r"Failed (?:password|publickey) for (?:invalid user )?\S+ from ([0-9a-fA-F:.]+)")
RE_INVALID = re.compile(r"Invalid user \S+ from ([0-9a-fA-F:.]+)")


def env(key, default=""):
    try:
        with open(ENVF, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line.startswith(key + "="):
                    val = line.split("=", 1)[1].strip()
                    if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
                        val = val[1:-1]
                    return val
    except OSError:
        pass
    return default


def load():
    try:
        with open(STATE, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {"offset": 0, "counts": {}, "banned": {}}


def save(st):
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(st, fh)
    os.replace(tmp, STATE)
    os.chmod(STATE, 0o600)


def ban(ip):
    for cmd in (["iptables", "-I", "INPUT", "1", "-s", ip, "-j", "DROP"],
                ["ip6tables", "-I", "INPUT", "1", "-s", ip, "-j", "DROP"]):
        try:
            if subprocess.run(cmd, capture_output=True, timeout=6).returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


def unban(ip):
    for cmd in (["iptables", "-D", "INPUT", "-s", ip, "-j", "DROP"],
                ["ip6tables", "-D", "INPUT", "-s", ip, "-j", "DROP"]):
        try:
            subprocess.run(cmd, capture_output=True, timeout=6)
        except (OSError, subprocess.SubprocessError):
            pass


def main():
    st = load()
    max_fail = int(env("P_MAX", "5") or 5)
    window = int(env("P_WINDOW", "10") or 10) * 60
    bantime = int(env("P_BANTIME", "60") or 60) * 60
    now = time.time()

    path = next((p for p in LOGS if os.path.exists(p)), "")
    if path:
        size = os.path.getsize(path)
        offset = st.get("offset") or 0
        if offset > size:
            offset = 0
        with open(path, "rb") as fh:
            fh.seek(offset)
            chunk = fh.read(512 * 1024)
            st["offset"] = fh.tell()
        for line in chunk.decode("utf-8", "replace").splitlines():
            hit = RE_FAIL.search(line) or RE_INVALID.search(line)
            if not hit:
                continue
            ip = hit.group(1)
            rec = st["counts"].get(ip) or {"n": 0, "at": now}
            if now - rec["at"] > window:
                rec = {"n": 0, "at": now}
            rec["n"] += 1
            st["counts"][ip] = rec
            if rec["n"] >= max_fail and ip not in st["banned"]:
                if ban(ip):
                    st["banned"][ip] = now + bantime
                    print("封禁 %s（%d 次失败）" % (ip, rec["n"]))

    for ip, until in list(st["banned"].items()):
        if now >= until:
            unban(ip)
            st["banned"].pop(ip, None)
            st["counts"].pop(ip, None)
            print("解封 %s" % ip)

    for ip, rec in list(st["counts"].items()):
        if now - rec["at"] > window:
            st["counts"].pop(ip, None)

    save(st)
    print("当前封禁 %d 个 IP" % len(st["banned"]))


if __name__ == "__main__":
    main()

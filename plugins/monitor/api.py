#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AMS 监控插件后端：纯 /proc 解析，不依赖 psutil（128M 小机器要省内存）。

端点：
  snapshot  当前快照（负载/CPU/内存/swap/磁盘/网络/TOP 进程/监听端口）
  history   历史采样点（jsonl，由 tick.py 定时写入）
  sample    采样一次并落盘（tick 用，也可手动）
  usage     指定目录占用（给「概览」页复用）
"""

import json
import os
import sys
import time

LOG_DIR = os.environ.get("AMS_LOG_DIR", "/var/log/ams")
HIST = os.path.join(LOG_DIR, "monitor.jsonl")
HIST_MAX = 2016          # 5 分钟一条 ≈ 7 天
CLK_TCK = 100
TIMEOUT = 3.0


class Err(Exception):
    pass


def read(path, default=""):
    try:
        with open(path, "rb") as fh:
            return fh.read().decode("utf-8", "replace")
    except OSError:
        return default


def uptime():
    try:
        return float(read("/proc/uptime").split()[0])
    except (IndexError, ValueError):
        return 0.0


def loadavg():
    parts = read("/proc/loadavg").split()
    try:
        return [float(parts[0]), float(parts[1]), float(parts[2])]
    except (IndexError, ValueError):
        return [0.0, 0.0, 0.0]


def cpu_times():
    line = read("/proc/stat").splitlines()[0] if read("/proc/stat") else ""
    vals = [int(x) for x in line.split()[1:] if x.isdigit()]
    if len(vals) < 5:
        return None
    idx = vals[:8] + [0] * (8 - len(vals[:8]))
    user, nice, system, idle, iowait, irq, softirq, steal = idx
    total = user + nice + system + idle + iowait + irq + softirq + steal
    busy = total - idle - iowait
    return {"total": total, "busy": busy, "idle": idle, "iowait": iowait}


def cpu_usage(window=0.25):
    a = cpu_times()
    if not a:
        return {"usage": 0.0, "iowait": 0.0, "cores": os.cpu_count() or 1}
    time.sleep(min(max(window, 0.05), 1.0))
    b = cpu_times() or a
    dt = max(b["total"] - a["total"], 1)
    return {"usage": round((b["busy"] - a["busy"]) / dt * 100, 1),
            "iowait": round((b["iowait"] - a["iowait"]) / dt * 100, 1),
            "cores": os.cpu_count() or 1}


def meminfo():
    out = {}
    for line in read("/proc/meminfo").splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        try:
            out[k.strip()] = int(v.strip().split()[0]) * 1024
        except (IndexError, ValueError):
            continue
    total = out.get("MemTotal", 0)
    avail = out.get("MemAvailable", out.get("MemFree", 0))
    return {
        "total": total,
        "used": max(total - avail, 0),
        "free": out.get("MemFree", 0),
        "available": avail,
        "buffers": out.get("Buffers", 0),
        "cached": out.get("Cached", 0),
        "swap_total": out.get("SwapTotal", 0),
        "swap_used": max(out.get("SwapTotal", 0) - out.get("SwapFree", 0), 0),
        "pct": round((total - avail) / total * 100, 1) if total else 0.0,
    }


def disk():
    seen_dev = {}
    out = []
    for line in read("/proc/mounts").splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        dev, mp, fstype = parts[0], parts[1], parts[2]
        if fstype in ("proc", "sysfs", "devtmpfs", "cgroup", "cgroup2", "tmpfs", "devpts",
                      "debugfs", "tracefs", "securityfs", "pstore", "bpf", "autofs", "mqueue",
                      "hugetlbfs", "configfs", "fusectl", "ramfs", "binfmt_misc", "overlay"):
            continue
        if fstype.startswith("fuse"):     # docker/fuse-overlayfs 的 merged 挂载点，重复且无意义
            continue
        if not mp.startswith("/"):
            continue
        try:
            st = os.statvfs(mp)
            dev_id = os.stat(mp).st_dev
        except OSError:
            continue
        total = st.f_blocks * st.f_frsize
        if total <= 0:
            continue
        # 同一块设备可能被 bind mount 多次：只保留挂载路径最短的那个
        prev = seen_dev.get(dev_id)
        if prev is not None and len(prev[0]) <= len(mp):
            continue
        free = st.f_bavail * st.f_frsize
        used = total - st.f_bfree * st.f_frsize
        entry = {"mount": mp, "dev": dev, "fstype": fstype, "total": total,
                 "used": used, "free": free,
                 "pct": round(used / total * 100, 1) if total else 0.0}
        seen_dev[dev_id] = (mp, entry)
    out = [v[1] for v in seen_dev.values()]
    out.sort(key=lambda x: -x["used"])
    return out[:8]


def net():
    out = []
    for line in read("/proc/net/dev").splitlines()[2:]:
        if ":" not in line:
            continue
        name, rest = line.split(":", 1)
        cols = rest.split()
        if len(cols) < 9 or name.strip() == "lo":
            continue
        out.append({"iface": name.strip(), "rx": int(cols[0]), "tx": int(cols[8])})
    return out


def net_rate(window=0.5):
    a = {x["iface"]: x for x in net()}
    time.sleep(min(max(window, 0.1), 2.0))
    b = net()
    res = []
    for item in b:
        prev = a.get(item["iface"])
        rx = item["rx"] - prev["rx"] if prev else 0
        tx = item["tx"] - prev["tx"] if prev else 0
        res.append({"iface": item["iface"], "rx": item["rx"], "tx": item["tx"],
                    "rx_rate": max(rx, 0), "tx_rate": max(tx, 0)})
    return res


def _proc_cmd(pid):
    try:
        with open("/proc/%s/cmdline" % pid, "rb") as fh:
            raw = fh.read(4096)
    except OSError:
        return ""
    parts = [p.decode("utf-8", "replace") for p in raw.split(b"\0") if p]
    return " ".join(parts)[:120]


def top_procs(limit=12):
    up = uptime() or 1.0
    rows = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open("/proc/%s/stat" % pid, "rb") as fh:
                stat = fh.read().decode("utf-8", "replace")
        except OSError:
            continue
        try:
            ridx = stat.rfind(")")
            comm = stat[stat.find("(") + 1:ridx]
            fields = stat[ridx + 2:].split()
            utime, stime = int(fields[11]), int(fields[12])
            rss_pages = int(fields[21])
            state = fields[0]
        except (IndexError, ValueError):
            continue
        if state == "Z":
            continue
        try:
            rss = rss_pages * os.sysconf("SC_PAGE_SIZE")
        except (ValueError, OSError):
            rss = rss_pages * 4096
        owner = ""
        try:
            with open("/proc/%s/status" % pid, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if line.startswith("Uid:"):
                        import pwd
                        uid = int(line.split()[1])
                        try:
                            owner = pwd.getpwuid(uid).pw_name
                        except KeyError:
                            owner = str(uid)
                        break
        except OSError:
            pass
        rows.append({"pid": int(pid), "name": comm[:32], "user": owner,
                     "cpu": round((utime + stime) / CLK_TCK / up * 100, 1),
                     "mem": rss, "cmd": _proc_cmd(pid)})
    rows.sort(key=lambda x: (-x["cpu"], -x["mem"]))
    return rows[:limit]


def ports():
    """监听中的 TCP 端口 + 关联进程。"""
    inode_map = {}
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        fd_dir = "/proc/%s/fd" % pid
        try:
            fds = os.listdir(fd_dir)
        except OSError:
            continue
        for fd in fds:
            try:
                link = os.readlink(os.path.join(fd_dir, fd))
            except OSError:
                continue
            if link.startswith("socket:["):
                inode_map[link[8:-1]] = int(pid)
    out = []
    for proto, path in (("tcp", "/proc/net/tcp"), ("tcp6", "/proc/net/tcp6"),
                        ("udp", "/proc/net/udp")):
        for line in read(path).splitlines()[1:]:
            cols = line.split()
            if len(cols) < 10:
                continue
            local, state, inode = cols[1], cols[3], cols[9]
            if proto.startswith("tcp") and state != "0A":
                continue
            try:
                addr_hex, port_hex = local.split(":")
                port = int(port_hex, 16)
            except (ValueError, IndexError):
                continue
            if len(addr_hex) == 8:
                ip = ".".join(str(int(addr_hex[i:i + 2], 16)) for i in (6, 4, 2, 0))
                if ip == "0.0.0.0":
                    ip = "*"
            else:
                ip = "::" if set(addr_hex) == {"0"} else "[v6]"
            pid = inode_map.get(inode, 0)
            name = ""
            if pid:
                try:
                    with open("/proc/%d/comm" % pid, encoding="utf-8", errors="replace") as fh:
                        name = fh.read().strip()
                except OSError:
                    name = ""
            out.append({"proto": proto, "addr": ip, "port": port, "pid": pid, "name": name})
    out.sort(key=lambda x: x["port"])
    return out


def snapshot(deep=True):
    snap = {
        "time": int(time.time()),
        "uptime": int(uptime()),
        "load": loadavg(),
        "mem": meminfo(),
        "disk": disk(),
        "net": net_rate(0.2) if deep else net(),
        "cpu": cpu_usage(0.2) if deep else {"usage": 0.0, "iowait": 0.0,
                                            "cores": os.cpu_count() or 1},
        "host": os.uname().nodename,
    }
    if deep:
        snap["top"] = top_procs()
        snap["ports"] = ports()
    return snap


def sample():
    """轻量采样（给 tick 用）：只取曲线需要的字段，写 jsonl。"""
    cpu = cpu_usage(0.2)
    mem = meminfo()
    n = net_rate(0.2)
    return {
        "t": int(time.time()),
        "load1": loadavg()[0],
        "cpu": cpu["usage"],
        "mem": mem["pct"],
        "swap": round(mem["swap_used"] / mem["swap_total"] * 100, 1) if mem["swap_total"] else 0.0,
        "rx": sum(x["rx_rate"] for x in n),
        "tx": sum(x["tx_rate"] for x in n),
        "disk": max([d["pct"] for d in disk()] or [0.0]),
    }


def append_hist(point):
    os.makedirs(LOG_DIR, exist_ok=True)
    lines = read(HIST).splitlines()
    lines.append(json.dumps(point, ensure_ascii=False))
    if len(lines) > HIST_MAX:
        lines = lines[-HIST_MAX:]
    tmp = HIST + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    os.replace(tmp, HIST)


# ----------------------------------------------------------------- 端点
def ep_snapshot(_payload):
    return snapshot(True)


def ep_sample(_payload):
    point = sample()
    try:
        append_hist(point)
    except OSError as exc:
        raise Err("写入历史失败：%s" % exc)
    return {"point": point, "file": HIST}


def ep_history(payload):
    limit = max(10, min(int(payload.get("limit") or 288), 2016))
    try:
        with open(HIST, encoding="utf-8") as fh:
            lines = fh.read().splitlines()[-limit:]
    except OSError:
        lines = []
    points = []
    for line in lines:
        try:
            points.append(json.loads(line))
        except ValueError:
            continue
    return {"points": points, "file": HIST, "max": HIST_MAX}


def ep_usage(payload):
    path = str(payload.get("path") or "/").strip()
    if not path.startswith("/"):
        raise Err("路径必须是绝对路径")
    st = os.statvfs(path)
    total = st.f_blocks * st.f_frsize
    free = st.f_bavail * st.f_frsize
    return {"path": path, "total": total, "free": free, "used": total - free,
            "pct": round((total - free) / total * 100, 1) if total else 0.0}


HANDLERS = {"snapshot": ep_snapshot, "sample": ep_sample,
            "history": ep_history, "usage": ep_usage}


def main():
    ep = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
    except ValueError:
        payload = {}
    try:
        fn = HANDLERS.get(ep)
        if fn is None:
            raise Err("未知接口：%s" % ep)
        out = fn(payload) or {}
    except Err as exc:
        out = {"error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        out = {"error": "%s: %s" % (type(exc).__name__, exc)}
    sys.stdout.write(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()

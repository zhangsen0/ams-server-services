#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""插件宿主：扫描 plugin.json、渲染入口/表单、转发插件 API、插件参数与升级。

面板本身不认识任何具体插件；这里只认 plugin.json 的契约（见 docs/plugin-arch.md）。"""

import html
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import threading
import time

from core import *  # noqa: F401,F403

from jobs import job_state, mask_cmd, start_apply
from relay_host import et_cfg, relay_job_state, relay_status, start_relay_install

# ---------------------------------------------------------------- 插件宿主
# 面板 = 服务器管理员；其余能力全部以插件（plugins/<id>/plugin.json）声明：
#   probe    状态探测（kind: nodes|argo|warp|easytier|generic）
#   actions  启停/重启/卸载等固定 argv（面板只按数组 exec，不拼 shell）
#   panel    插件注册的菜单页签（未安装则菜单不出现）
#   logs     可在面板查看的日志文件
# 规范见 docs/plugins.md
PLUGIN_DIR = os.path.join(PREFIX, "plugins")
PLUGIN_ENV_DIR = cfg("AMS_PLUGIN_ENV_DIR", "/etc/ams/plugins")
PLUGIN_STATE_DIR = os.path.join(PLUGIN_ENV_DIR, "state")
PLUGIN_API_MAX = 1024 * 1024   # 插件接口请求体上限（上传分片/大文本）
FW_SCRIPT = os.path.join(PLUGIN_DIR, "firewall", "run.sh")
FW_ENV = os.path.join(PLUGIN_ENV_DIR, "firewall.env")
SOURCES_ENV = cfg("AMS_SOURCES_ENV", "/etc/ams/sources.env")
LOG_DIR = os.environ.get("AMS_LOG_DIR", "/var/log/ams")
LOG_ALLOW = (LOG_DIR, PREFIX, "/etc/ams", AGS_HOME, ET_HOME)
_PLUGINS = {"at": 0, "data": None}
_PLUGINS_LOCK = threading.Lock()


def _expand(tpl):
    if not isinstance(tpl, str):
        return tpl
    return (tpl.replace("{{prefix}}", PREFIX)
               .replace("{{ams}}", AMS_BIN)
               .replace("{{ags_home}}", AGS_HOME)
               .replace("{{et_home}}", ET_HOME)
               .replace("{{confdir}}", os.path.dirname(AMS_CONF) or "/etc/ams")
               .replace("{{logdir}}", LOG_DIR)
               .replace("{{conf}}", AMS_CONF))


# ------------------------------------------------------- 插件自带前端（plugin UI）
# 插件要把「表单装不下的东西」（文件树、任务列表、图表……）做进面板，就走这里：
#   "panel": {"tabs": [{"id": "file", "label": "文件", "ui": "ui/index.html"}]}
# 面板只做三件事：把 <prefix>/plugins/<id>/ui/* 当静态文件发出去、注册一个页签、
# 提供 /api/plugin/api 通道。面板核心不认识任何业务，功能全在插件目录里。
UI_MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
}
UI_MAX_BYTES = 4 * 1024 * 1024
UI_PID_RE = re.compile(r"^[a-z0-9_][a-z0-9_-]{0,31}$")
UI_CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
    "connect-src 'self'; form-action 'none'; base-uri 'none'; frame-ancestors 'self'"
)
# 插件自带 UI 允许放行的根：仓库内 plugins 目录（含 _shared），不允许指向别处
UI_ROOT = os.path.realpath(PLUGIN_DIR)


def plugin_tabs_of(man):
    """规范化清单里的 panel.tabs：带 ui 的补上 iframe 地址与唯一 key。"""
    pid = str(man.get("id") or "")
    out = []
    for tab in (man.get("panel") or {}).get("tabs") or []:
        if not isinstance(tab, dict):
            continue
        tid = str(tab.get("id") or "").strip()
        if not re.match(r"^[a-z0-9_-]{1,32}$", tid):
            continue
        item = {"id": tid, "label": str(tab.get("label") or tid)}
        ui = str(tab.get("ui") or "").strip().lstrip("/")
        if ui and not ui.startswith("..") and "/../" not in ui:
            key = "u-%s-%s" % (pid, tid)
            item["ui"] = ui
            item["key"] = key
            item["ui_url"] = "/plugin-ui/%s/%s" % (pid, ui)
        out.append(item)
    return out


def plugin_ui_file(pid, rel):
    """解析 /plugin-ui/<pid>/<rel>：只允许 plugins 目录内的白名单类型文件。"""
    if not UI_PID_RE.match(pid or ""):
        raise ValueError("插件 ID 不合法")
    mans = load_plugins()
    if pid != "_shared" and pid not in mans:
        raise ValueError("未知插件")
    rel = unquote(rel or "").lstrip("/")
    if not rel or rel.endswith("/"):
        rel += "index.html"
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise ValueError("路径不合法")
    ctype = UI_MIME.get(os.path.splitext(rel)[1].lower())
    if not ctype:
        raise ValueError("不允许的文件类型")
    path = os.path.realpath(os.path.join(PLUGIN_DIR, pid, rel))
    if not path.startswith(UI_ROOT + os.sep):
        raise ValueError("路径不合法")
    if not os.path.isfile(path):
        raise ValueError("文件不存在")
    if os.path.getsize(path) > UI_MAX_BYTES:
        raise ValueError("文件过大")
    with open(path, "rb") as fh:
        return fh.read(), ctype


def load_plugins(force=False):
    """扫描 plugins/*/plugin.json；缓存 3 秒避免每次请求都读盘。"""
    now = time.time()
    with _PLUGINS_LOCK:
        if not force and _PLUGINS["data"] is not None and now - _PLUGINS["at"] < 3:
            return _PLUGINS["data"]
        out = {}
        try:
            names = sorted(os.listdir(PLUGIN_DIR))
        except OSError:
            names = []
        for name in names:
            if name.startswith("_") or name.startswith("."):
                continue
            path = os.path.join(PLUGIN_DIR, name, "plugin.json")
            if not os.path.isfile(path):
                continue
            try:
                man = json.loads(read_text(path, 128 * 1024))
            except (ValueError, OSError):
                continue
            if not isinstance(man, dict) or not man.get("id"):
                continue
            man["source"] = "builtin"
            man["_file"] = path
            out[str(man["id"])] = man
        _PLUGINS["data"] = out
        _PLUGINS["at"] = now
        return out


def _caps_of(man):
    """capabilities 允许写成字符串或 {label,hint}，统一成 [{label,hint}]。"""
    out = []
    for raw in man.get("capabilities") or []:
        if isinstance(raw, str) and raw.strip():
            out.append({"label": raw.strip(), "hint": ""})
        elif isinstance(raw, dict) and raw.get("label"):
            out.append({"label": str(raw["label"]), "hint": str(raw.get("hint") or "")})
    return out


def _dep_state(man, mans):
    missing, busy = [], []
    for rid in man.get("requires") or []:
        local = mans.get(str(rid))
        if local is None or not _state_of(local)["installed"]:
            missing.append(str(rid))
    for cid in man.get("conflicts") or []:
        local = mans.get(str(cid))
        if local is not None and _state_of(local)["installed"]:
            busy.append(str(cid))
    return missing, busy


def _dep_block(man, mans):
    """返回阻塞原因（空串=可安装）。requires/conflicts 是强校验，不只是提示。"""
    missing, busy = _dep_state(man, mans)
    if missing:
        names = [(mans[m].get("name") or m) if m in mans else m for m in missing]
        return "需要先安装：%s" % "、".join(names)
    if busy:
        names = [(mans[c].get("name") or c) for c in busy]
        return "与已安装插件冲突：%s" % "、".join(names)
    return ""


# ---- 插件参数（settings）：面板写 env 文件（600），插件脚本自己读，不经 shell
def _psettings_spec(man):
    spec = man.get("settings") or {}
    return spec if isinstance(spec, dict) else {}


def _psettings_form(man, mans=None):
    spec = _psettings_spec(man)
    form = [f for f in (spec.get("form") or []) if isinstance(f, dict) and f.get("key")]
    if form:
        return form
    # form_ref: "install" 复用本插件安装表单，或指向另一个插件的安装表单
    ref = str(spec.get("form_ref") or "")
    if not ref:
        return []
    src = man if ref == "install" else (mans or {}).get(ref)
    if src is None:
        return []
    return [f for f in ((src.get("install") or {}).get("form") or []) if isinstance(f, dict) and f.get("key")]


def _psettings_env_key(field):
    return str(field.get("env") or ("P_" + str(field.get("key") or "").upper()))


def _psettings_path(man):
    raw = str(_psettings_spec(man).get("file") or "").strip()
    if raw:
        return _expand(raw)
    return os.path.join(PLUGIN_ENV_DIR, "%s.env" % man["id"])


def _env_parse(text):
    data = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, raw = line.split("=", 1)
        key = key.strip()
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", key):
            continue
        try:
            parts = shlex.split(raw)
        except ValueError:
            parts = [raw]
        data[key] = parts[0] if parts else ""
    return data


def _env_quote(val):
    text = str(val)
    if text and re.match(r"^[A-Za-z0-9._~+/=:@%,-]+$", text):
        return text
    return "'" + text.replace("'", "'\\''") + "'"


def _env_write(path, data):
    lines = ["# 由 AMS 面板写入，权限 600"]
    for key in sorted(data):
        lines.append("%s=%s" % (key, _env_quote(data[key])))
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, mode=0o700, exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def _apply_settings_values(conf, form):
    """节点类插件的参数回填：协议/端口/名称/argo/warp 全部来自 nodes.env。"""
    protos = conf_words(conf.get("AMS_PROTOCOLS"))
    ports = {p["key"]: p["port"] for p in _ports_pairs(conf.get("AMS_PORTS"))}
    vals = {
        "protocols": protos,
        "ports": ports,
        "uuid": conf.get("AMS_UUID") or read_text(os.path.join(AGS_HOME, "uuid"), 80).strip(),
        "name": conf.get("AMS_NAME") or "",
        "argo": conf.get("AMS_ARGO") or "",
        "argo_domain": conf.get("AMS_ARGO_DOMAIN") or "",
        "argo_token": "",          # 密码不回显，留空=保持原值
        "cdnym": conf.get("AMS_CDNYM") or "",
        "warp": conf.get("AMS_WARP") or "",
    }
    out = {}
    for field in form:
        key = str(field.get("key") or "")
        if not key:
            continue
        if key == "source":
            continue
        out[key] = vals.get(key, field.get("default", ""))
    return out


def plugin_settings_state(pid):
    mans = load_plugins(force=True)
    man = mans.get(pid)
    if man is None:
        raise ValueError("未知插件")
    spec = _psettings_spec(man)
    form = _psettings_form(man, mans)
    if not form:
        raise ValueError("该插件没有声明可配置项")
    if spec.get("kind") == "apply":
        return {"id": pid, "name": man.get("name") or pid, "form": form,
                "values": _apply_settings_values(read_conf(), form),
                "hint": spec.get("hint") or "",
                "file": "", "kind": "apply", "reload": True}
    values = _env_parse(read_text(_psettings_path(man), 64 * 1024))
    out_form, out_vals = [], {}
    for field in form:
        item = dict(field)
        key, env = str(field["key"]), _psettings_env_key(field)
        if field.get("type") == "password":
            item["placeholder"] = field.get("placeholder") or ("已保存，留空不修改" if values.get(env) else "")
            out_vals[key] = ""
        else:
            out_vals[key] = values.get(env, field.get("default", ""))
        out_form.append(item)
    return {"id": pid, "name": man.get("name") or pid, "form": out_form,
            "values": out_vals, "hint": _psettings_spec(man).get("hint") or "",
            "file": _psettings_path(man), "reload": bool(_psettings_spec(man).get("reload"))}


def _apply_settings_save(man, raw, form):
    conf = read_conf()
    protos = raw.get("protocols")
    if not isinstance(protos, list) or not protos:
        raise ValueError("至少选择一个节点")
    protos = [str(x) for x in protos]
    # 参数页不暴露逐协议端口输入：未提交的端口沿用 nodes.env 现有值，
    # 新选的协议没有历史端口时用 protocols.tsv 的默认端口，避免「保存=端口无效」。
    cur_ports = {p["key"]: p["port"] for p in _ports_pairs(conf.get("AMS_PORTS"))}
    default_ports = {p["key"]: str(p.get("default_port") or "") for p in PROTOCOLS}
    ports = raw.get("ports") if isinstance(raw.get("ports"), dict) else {}
    ports = {str(k): str(v).strip() for k, v in ports.items() if str(v).strip()}
    for proto in protos:
        if not ports.get(proto):
            ports[proto] = cur_ports.get(proto) or default_ports.get(proto, "")
    data = dict(_form_validate(form, raw))
    data["protocols"] = protos
    data["ports"] = ports
    # 密码框留空 = 沿用已保存的 Argo Token / 域名，避免只改端口却把隧道关掉
    if not str(data.get("argo_token") or "").strip():
        data["argo_token"] = conf.get("AMS_ARGO_TOKEN") or ""
    if not str(data.get("argo_domain") or "").strip():
        data["argo_domain"] = conf.get("AMS_ARGO_DOMAIN") or ""
    payload = _apply_payload(data)
    start_apply(payload)
    return {"ok": True, "kind": "apply", "message": "参数已保存，正在重建节点",
            "job_source": "apply", "job": job_state(),
            "output": "参数已保存，正在按新参数重建节点（会短暂中断）"}


def plugin_settings_save(pid, values):
    mans = load_plugins(force=True)
    man = mans.get(pid)
    if man is None:
        raise ValueError("未知插件")
    form = _psettings_form(man)
    if not form:
        raise ValueError("该插件没有声明可配置项")
    if not _state_of(man)["installed"]:
        raise ValueError("插件尚未安装，参数请走安装向导")
    raw = values if isinstance(values, dict) else {}

    # 节点类插件：参数即「重建配置」，保存后跑一次 apply（后台 job）
    if _psettings_spec(man).get("kind") == "apply":
        return _apply_settings_save(man, raw, form)
    # 密码留空表示「保持原值」：既不做 required 校验，也不写回空值
    eff = {}
    eff_form = []
    for field in form:
        key = str(field.get("key") or "")
        blank_pw = field.get("type") == "password" and not str(raw.get(key) or "").strip()
        if blank_pw:
            eff_form.append({k: v for k, v in field.items() if k != "required"})
        else:
            eff_form.append(field)
            if key in raw:
                eff[key] = raw[key]
    checked = _form_validate(eff_form, eff)
    path = _psettings_path(man)
    data = _env_parse(read_text(path, 64 * 1024))
    secrets = []
    for field in form:
        key = str(field["key"])
        if key not in checked:
            continue
        val = str(checked[key])
        if field.get("type") == "password":
            if not val:
                continue
            secrets.append(val)
        data[_psettings_env_key(field)] = val
    _env_write(path, data)

    out = ["配置已保存：%s" % path]
    for cmd in _cmds_of(_psettings_spec(man).get("reload") or []):
        argv = [_expand(str(tok)) for tok in cmd]
        if not argv:
            continue
        out.append("$ " + mask_cmd(argv))
        if DRY_RUN:
            out.append("[dry-run] command not executed")
            continue
        res = run(argv, timeout=180, env=_plugin_child_env())
        text = ((res.stdout or "") + (res.stderr or "")).strip()
        for sec in secrets:
            text = text.replace(sec, "****")
        if text:
            out.append(text)
        if res.returncode != 0:
            out.append("[失败] 退出码 %d" % res.returncode)
            load_plugins(force=True)
            return {"ok": False, "output": "\n".join(out), **plugin_states()}
    load_plugins(force=True)
    return {"ok": True, "output": "\n".join(out), **plugin_states()}


def declared_services():
    """面板核心服务 + 全部插件声明的服务（无论是否安装）。"""
    out = [dict(x) for x in CORE_SERVICES]
    for man in load_plugins().values():
        for raw in man.get("services") or []:
            if not isinstance(raw, dict) or not raw.get("name"):
                continue
            svc = dict(raw)
            svc["plugin"] = man["id"]
            svc.setdefault("label", svc["name"])
            svc.setdefault("match", svc["name"])
            out.append(svc)
    return out


def visible_services():
    """服务页只显示已安装插件声明的工作负载（面板自身始终显示）。"""
    out = [dict(x) for x in CORE_SERVICES]
    for man in load_plugins().values():
        if not _state_of(man)["installed"]:
            continue
        for raw in man.get("services") or []:
            if not isinstance(raw, dict) or not raw.get("name"):
                continue
            svc = dict(raw)
            svc["plugin"] = man["id"]
            svc["plugin_name"] = man.get("name") or man["id"]
            svc.setdefault("label", svc["name"])
            svc.setdefault("match", svc["name"])
            out.append(svc)
    return out


def traffic_payload():
    """traffic 插件的累计收发流量（插件未安装时 installed=False）。"""
    envf = os.path.join(PLUGIN_ENV_DIR, "traffic.env")
    statef = os.path.join(PLUGIN_STATE_DIR, "traffic.state")
    if not os.path.exists(envf):
        return {"installed": False}
    every = 0
    for line in read_text(envf).splitlines():
        if line.startswith("P_EVERY="):
            try:
                every = int(line.split("=", 1)[1].strip().strip("'\""))
            except ValueError:
                every = 0
            break
    raw = read_text(statef).split()
    rx = tx = total_rx = total_tx = 0
    if len(raw) >= 4:
        try:
            rx, tx, total_rx, total_tx = (int(x) for x in raw[:4])
        except ValueError:
            pass
    try:
        updated = int(os.path.getmtime(statef))
    except OSError:
        updated = 0
    return {
        "installed": True,
        "every": every,
        "rx": rx,
        "tx": tx,
        "total_rx": total_rx,
        "total_tx": total_tx,
        "updated": updated,
    }


def services_payload():
    out = []
    for svc in visible_services():
        item = service_state(svc)
        item["plugin"] = svc.get("plugin") or "core"
        item["plugin_name"] = svc.get("plugin_name") or ""
        out.append(item)
    return out


def _svc_state(name):
    svc = next((s for s in declared_services() if s["name"] == name), None)
    if svc is None:
        return {"state": "inactive", "pid": None, "rss_kb": 0}
    return service_state(svc)


def conf_words(raw):
    """nodes.env 的 AMS_PROTOCOLS / AMS_PORTS 由 ams 用 printf %q 落盘，
    空格会写成「反斜杠+空格」、行尾还带一个反斜杠，读的时候统一还原成空格再拆。"""
    return [x for x in (raw or "").replace("\\", " ").split() if x]


def _ports_pairs(raw):
    """解析 AMS_PORTS：ams 用 printf %q 落盘，空格会写成反斜杠+空格，
    所以先去掉转义反斜杠，再按空白拆成 key=port。"""
    out = []
    for item in (raw or "").replace("\\", " ").split():
        if "=" not in item:
            continue
        key, port = item.split("=", 1)
        key, port = key.strip(), port.strip()
        if key and port.isdigit():
            out.append({"key": key, "port": port})
    return out


def nodes_state():
    conf = read_conf()
    protos = conf_words(conf.get("AMS_PROTOCOLS"))
    xr, sb = _svc_state("xr"), _svc_state("sb")
    running = bool(xr["pid"] or sb["pid"])
    installed = bool(protos) or bool(xr["rss_kb"] or sb["rss_kb"])
    ports = _ports_pairs(conf.get("AMS_PORTS"))
    if ports:
        summary = "%d 个节点 · %s" % (len(protos) or len(ports), "、".join("%s:%s" % (p["key"], p["port"]) for p in ports))
    elif protos:
        summary = "%d 个节点（未记录端口）" % len(protos)
    else:
        summary = "未部署任何节点"
    return {
        "installed": installed,
        "running": running,
        "summary": summary,
        "rss_kb": (xr["rss_kb"] or 0) + (sb["rss_kb"] or 0),
        "protocols": protos,
        "ports": ports,
        "services": [dict(xr, name="xr"), dict(sb, name="sb")],
    }


def argo_state():
    conf = read_conf()
    proto = (conf.get("AMS_ARGO") or "").strip()
    domain = (conf.get("AMS_ARGO_DOMAIN") or "").strip()
    binp = os.path.isfile(os.path.join(AGS_HOME, "cloudflared"))
    st = _svc_state("argo")
    installed = bool(binp and proto)
    if not installed:
        summary = "未启用"
    elif domain:
        summary = "协议 %s · 固定域名 %s" % (proto, domain)
    else:
        summary = "协议 %s · 临时 trycloudflare 域名" % proto
    return {
        "installed": installed,
        "running": bool(st["pid"]),
        "summary": summary,
        "rss_kb": st["rss_kb"] or 0,
        "services": [dict(st, name="argo")],
    }


def warp_state():
    """WARP 是否启用只认 /etc/ams/nodes.env 的 AMS_WARP（ams apply --warp 写入）。

    注意：argosbx 生成的 xr.json / sb.json 里总带一个 warp-out 出站模板，
    以前用「配置里出现 warp 字样」判断会把没装 WARP 的机器误报成已安装。
    """
    mode = (read_conf().get("AMS_WARP") or "").strip()
    installed = bool(mode)
    return {
        "installed": installed,
        "running": installed,
        "summary": ("模式 %s" % mode) if mode else "未启用",
        "rss_kb": 0,
        "services": [],
    }


def easytier_state():
    try:
        rs = relay_status()
    except Exception:  # noqa: BLE001
        rs = {"installed": False, "core_up": False}
    installed = bool(rs.get("installed"))
    ov = rs.get("overview") or {}
    summary = ("中继端口 %s · RSS %s" % (et_cfg("ET_PORT", "30168"), ov.get("rss") or "-")) if installed else "未安装"
    return {
        "installed": installed,
        "running": bool(rs.get("core_up")),
        "summary": summary,
        "rss_kb": 0,
        "services": [],
    }


def generic_state(man):
    """第三方插件的通用探测：文件 / 配置键 / 服务进程 / 文本匹配。"""
    probe = man.get("probe") or {}
    conf = read_conf()
    known = {x["name"] for x in declared_services()}
    services = [s for s in (probe.get("services") or []) if s in known]
    states = [_svc_state(s) for s in services]
    has_file = any(os.path.exists(_expand(p)) for p in (probe.get("files") or []))
    has_key = any((conf.get(k) or "").strip() for k in (probe.get("config_keys") or []))
    has_grep = False
    for g in probe.get("grep") or []:
        pat = str(g.get("pattern") or "")
        if pat and pat in read_text(_expand(g.get("path", ""))):
            has_grep = True
            break
    installed = bool(has_file or has_key or has_grep)
    running = any(s.get("pid") for s in states) if services else installed
    rss = sum(s.get("rss_kb") or 0 for s in states)
    return {
        "installed": installed,
        "running": bool(running),
        "summary": ("运行中" if running else "已安装 · 未运行") if installed else "未安装",
        "rss_kb": rss,
        "services": [dict(s, name=n) for s, n in zip(states, services)],
    }


# ---- 防火墙插件（plugins/firewall）：规则与端口探测全部在插件脚本里，面板只做渲染与转发
FW_MODE_LABELS = {"deny": "拒绝（白名单）", "allow": "允许（黑名单）"}


def _plugin_child_env():
    """插件进程的环境：把面板的路径配置显式传下去。

    插件运行时库 `_shared/lib.sh` 用 AMS_CONF_DIR / AMS_LOG_DIR / AMS_PREFIX 定位
    `/etc/ams/plugins`、`/var/log/ams`；不传就会回落到默认路径，把开发机/测试机
    的真实 /etc 当生产目录写（曾经踩过）。所有起插件进程的地方都必须带这个 env。
    """
    env = dict(os.environ)
    env["AMS_PREFIX"] = PREFIX
    env["AMS_CONF_DIR"] = os.path.dirname(PLUGIN_ENV_DIR.rstrip("/")) or "/etc/ams"
    env["AMS_LOG_DIR"] = LOG_DIR
    env["AMS_CONF"] = AMS_CONF
    env["AMS_DRY_RUN"] = "1" if DRY_RUN else "0"
    return env


_fw_child_env = _plugin_child_env  # 兼容旧名


def _fw_run(args, timeout=15):
    if not os.path.isfile(FW_SCRIPT):
        return None
    return run([FW_SCRIPT] + list(args), timeout=timeout, env=_fw_child_env())


def _fw_api():
    res = _fw_run(["api"])
    if res is None or res.returncode != 0:
        return None
    try:
        data = json.loads(res.stdout or "")
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def firewall_payload():
    """防火墙页数据：脚本可用时直接用它的 JSON，否则按 env 给出降级视图。"""
    installed = os.path.exists(FW_ENV)
    if not installed:
        return {"installed": False}
    api = _fw_api()
    if api is None:
        env = load_env(FW_ENV)
        mode = "allow" if env.get("P_MODE") == "allow" else "deny"
        api = {
            "backend": "", "available": False,
            "enabled": str(env.get("P_ENABLED", "1")) == "1",
            "active": False, "ipv6_active": False, "mode": mode,
            "policy": "UNKNOWN", "allow": env.get("P_ALLOW", ""),
            "deny": env.get("P_DENY", ""), "safety": "",
            "ports": [], "rules": [], "rules_count": 0,
            "ports_total": 0, "ports_allowed": 0, "listening_public": 0,
        }
    out = {"installed": True}
    out.update(api)
    out["mode_label"] = FW_MODE_LABELS.get(str(out.get("mode") or "deny"), str(out.get("mode") or ""))
    return out


def firewall_state():
    if not os.path.exists(FW_ENV):
        return {"installed": False, "running": False, "summary": "未安装", "rss_kb": 0, "services": []}
    fw = firewall_payload()
    enabled = bool(fw.get("enabled"))
    mode = "拒绝模式" if fw.get("mode") == "deny" else "允许模式"
    total = int(fw.get("ports_total") or 0)
    allowed = int(fw.get("ports_allowed") or 0)
    summary = "%s · %s · 放行 %d/%d 个端口" % ("已启用" if enabled else "已停用", mode, allowed, total)
    return {"installed": True, "running": enabled, "summary": summary, "rss_kb": 0, "services": []}


def firewall_action(action, spec=""):
    action = str(action or "")
    spec = str(spec or "").strip()
    if not os.path.exists(FW_ENV) or not os.path.isfile(FW_SCRIPT):
        raise ValueError("防火墙插件未安装")
    args = []
    if action in ("auto", "apply", "enable", "disable", "prune"):
        args = [action]
    elif action == "mode":
        if spec not in ("deny", "allow"):
            raise ValueError("默认策略只能是 deny 或 allow")
        args = ["set-mode", spec]
    elif action in ("allow", "unallow", "deny", "undeny"):
        if not re.match(r"^[0-9]{1,5}(-[0-9]{1,5})?/(tcp|udp)(@[0-9a-fA-F:./]{1,64})?$", spec):
            raise ValueError("端口格式示例：8080/tcp、8000-8010/udp、22/tcp@10.0.0.0/8")
        args = [action, spec]
    else:
        raise ValueError("未知操作")
    if DRY_RUN:
        return {"ok": True, "output": "[dry-run] firewall " + " ".join(args), "firewall": firewall_payload()}
    res = _fw_run(args, timeout=30)
    out = (((res.stdout or "") + (res.stderr or "")).strip() if res is not None else "")
    ok = res is not None and res.returncode == 0
    return {"ok": ok, "output": out or ("操作完成" if ok else "执行失败"), "firewall": firewall_payload()}

# ---- 升级（面板 + 插件）：拉同一个源的发布包，只覆盖程序文件
UPGRADE_LOG = os.path.join(LOG_DIR, "upgrade.log")
UPGRADE_ACTIONS = ("check", "panel", "plugins", "all", "plugin")


def upgrade_running():
    res = run(["pgrep", "-f", "ams[ ]upgrade"], timeout=5)
    return res.returncode == 0


def upgrade_state():
    plugins = []
    for man in load_plugins().values():
        st = _state_of(man)
        plugins.append({
            "id": man["id"],
            "name": man.get("name") or man["id"],
            "version": man.get("version") or "",
            "installed": bool(st.get("installed")),
        })
    plugins.sort(key=lambda x: x["id"])
    return {
        "current": read_text(os.path.join(PREFIX, "VERSION"), 32).strip() or "dev",
        "plugins": plugins,
        "sources": sources_state(),
        "running": upgrade_running(),
        "log": tail(UPGRADE_LOG, 120),
    }


def upgrade_check(src=""):
    """跑 `ams upgrade --check --json`：唯一一次联网/读盘，之后升级直接复用同一源。"""
    args = [AMS_BIN, "upgrade", "--check", "--json"]
    if src:
        args += ["--source", src]
    res = run(args, timeout=150)
    out = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
    data = None
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                data = json.loads(line)
                break
            except ValueError:
                continue
    if data is None:
        raise ValueError("检查更新失败：" + (out[-300:] or "无输出"))
    data["running"] = upgrade_running()
    return data


def upgrade_start(action, src="", pid=""):
    if action == "plugin":
        if not pid:
            raise ValueError("缺少插件 ID")
        args = [AMS_BIN, "upgrade", "--plugins", "--only", pid]
        label = "升级插件：%s" % pid
    elif action == "plugins":
        args = [AMS_BIN, "upgrade", "--plugins"]
        label = "升级全部插件"
    elif action == "panel":
        args = [AMS_BIN, "upgrade", "--panel"]
        label = "升级面板（完成后自动重启）"
    else:
        args = [AMS_BIN, "upgrade"]
        label = "升级面板与插件"
    if src:
        args += ["--source", src]
    if DRY_RUN:
        return {"ok": True, "output": "[dry-run] " + " ".join(args), "running": False}
    os.makedirs(LOG_DIR, exist_ok=True)
    try:
        with open(UPGRADE_LOG, "wb") as fh:
            fh.write((label + "\n").encode("utf-8"))
    except OSError:
        pass
    shell = "%s >>%s 2>&1" % (" ".join(shlex.quote(a) for a in args), shlex.quote(UPGRADE_LOG))
    if HAS_SYSTEMD:
        unit = "ams-upgrade-%d" % int(time.time())
        res = run(["systemd-run", "--unit", unit, "--collect", "/bin/sh", "-c", shell], timeout=15)
        if res.returncode == 0:
            return {"ok": True, "output": label + "：已启动", "log": UPGRADE_LOG, "running": True}
    try:
        subprocess.Popen(
            ["/bin/sh", "-c", shell], cwd="/",
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            preexec_fn=os.setsid, env=os.environ.copy(),
        )
    except OSError as exc:
        raise ValueError("启动升级任务失败：" + str(exc))
    return {"ok": True, "output": label + "：已启动", "log": UPGRADE_LOG, "running": True}


def _state_of(man):
    kind = (man.get("probe") or {}).get("kind", "generic")
    if kind == "nodes":
        return nodes_state()
    if kind == "argo":
        return argo_state()
    if kind == "warp":
        return warp_state()
    if kind == "easytier":
        return easytier_state()
    if kind == "firewall":
        return firewall_state()
    return generic_state(man)


def _cmds_of(value):
    """action 规范 → [[可执行, 参数...], ...]。字符串数组合法，全部展开占位符。"""
    if isinstance(value, dict):
        value = value.get("cmd") or []
    if not value:
        return []
    if all(isinstance(x, str) for x in value):
        return [[_expand(x) for x in value]]
    out = []
    for cmd in value:
        if isinstance(cmd, list) and all(isinstance(x, str) for x in cmd):
            out.append([_expand(x) for x in cmd])
    return out


def _confirm_of(value):
    if isinstance(value, dict):
        return str(value.get("confirm") or "")
    return ""


# 内核源表单：单一真源。前端由 /api/sources 返回这份 schema 渲染，不写死字段。
# show_if 支持级联：只显示当前选择需要的输入框。
ACCEL_DEFAULT = "https://gh-proxy.com/#${ams-url}"

SOURCES_FORM = [
    {"key": "default", "type": "select", "label": "默认源", "default": "upstream",
     "options": [
         {"value": "upstream", "label": "官方上游"},
         {"value": "custom", "label": "自定义源"},
         {"value": "offline", "label": "离线"},
     ], "hint": "仅公开仓库"},
    {"key": "custom", "type": "text", "label": "地址",
     "placeholder": "https://example.com/bins",
     "show_if": {"key": "default", "in": ["custom"]}},
    {"key": "offline", "type": "text", "label": "目录",
     "placeholder": "/opt/ams/vendor/bin",
     "show_if": {"key": "default", "in": ["offline"]}},
    {"key": "accelerator", "type": "text", "label": "加速代理",
     "default": ACCEL_DEFAULT, "placeholder": ACCEL_DEFAULT,
     "hint": "GitHub 下载加速模板：${ams-url} 会被替换成真实地址（如 https://gh-proxy.com/#${ams-url}、"
             "https://gh-proxy.com?url=${ams-url}）；不含占位符则当作前缀拼接；填 off 关闭；"
             "加速失败自动回退直连"},
]


def sources_state():
    """内核源清单：顺序固定，ready 表示该源当前是否可用（地址已配置/目录存在）。"""
    env = load_env(SOURCES_ENV)
    default = (env.get("AMS_SOURCE_DEFAULT") or "upstream").strip() or "upstream"
    offline_dir = env.get("AMS_SOURCE_OFFLINE_DIR") or os.path.join(PREFIX, "vendor", "bin")
    items = [
        {"id": "upstream", "label": "官方上游", "kind": "upstream", "base": "",
         "ready": True, "detail": "argosbx / EasyTier 官方 GitHub"},
        {"id": "custom", "label": "自定义源", "kind": "http",
         "base": env.get("AMS_SOURCE_CUSTOM_BASE", ""),
         "ready": bool(env.get("AMS_SOURCE_CUSTOM_BASE", "")),
         "detail": "公开 HTTP 目录（需放同名文件）"},
        {"id": "offline", "label": "离线（本机）", "kind": "dir", "base": offline_dir,
         "ready": os.path.isdir(offline_dir), "detail": "只读本机目录，全程不联网"},
    ]
    if default not in {x["id"] for x in items}:
        default = "upstream"
    accel = (env.get("AMS_ACCEL_TEMPLATE") or "").strip() or ACCEL_DEFAULT
    return {"default": default, "items": items, "form": SOURCES_FORM,
            "accelerator": accel}


def _check_source(src):
    st = sources_state()
    item = next((x for x in st["items"] if x["id"] == src), None)
    if item is None:
        raise ValueError("未知内核源")
    if not item["ready"]:
        raise ValueError("内核源「%s」未配置，请到 设置 → 内核源 查看说明（%s）"
                         % (item["label"], SOURCES_ENV))


_SOURCE_KEYS = {
    "default": "AMS_SOURCE_DEFAULT",
    "custom": "AMS_SOURCE_CUSTOM_BASE",
    "offline": "AMS_SOURCE_OFFLINE_DIR",
    "accelerator": "AMS_ACCEL_TEMPLATE",
}


def sources_save(payload):
    """写 /etc/ams/sources.env（600）。

    字段空字符串 = 清空该键（upstream 不需要地址）。
    只支持公开仓库：没有 token，任何私有 release 都必须先转存为公开地址。
    """
    if not isinstance(payload, dict):
        raise ValueError("请求体格式错误")
    unknown = [k for k in payload if k not in _SOURCE_KEYS]
    if unknown:
        raise ValueError("未知字段：%s" % ",".join(sorted(unknown)))
    clean = {}
    for k, env_key in _SOURCE_KEYS.items():
        if k not in payload:
            continue
        val = str(payload.get(k) or "").strip()
        # 加速代理是模板，允许 $ { } # ? = 等占位符字符；其余字段仍按严格白名单
        bad = "\n\r\0'\"`\\" if k != "accelerator" else "\n\r\0'\"`\\<> "
        if any(ch in val for ch in bad):
            raise ValueError("内核源参数含非法字符：%s" % k)
        if k == "custom" and val and not (
                val.startswith("http://") or val.startswith("https://")):
            raise ValueError("地址必须以 http:// 或 https:// 开头：%s" % k)
        if k == "offline" and val and not val.startswith("/"):
            raise ValueError("离线源必须是绝对路径：%s" % k)
        if k == "accelerator":
            low = val.lower()
            if val and low not in ("off", "none") and not (
                    val.startswith("http://") or val.startswith("https://")):
                raise ValueError("加速代理模板必须以 http:// 或 https:// 开头（或 off 关闭）")
            if len(val) > 512:
                raise ValueError("加速代理模板过长")
        if k == "default" and val and val not in {"upstream", "custom", "offline"}:
            # 允许直接写地址 / 目录作为默认源
            if not (val.startswith("http://") or val.startswith("https://") or val.startswith("/")):
                raise ValueError("未知默认源：%s" % val)
        clean[env_key] = val
    if not clean:
        return {"ok": True, "message": "无改动"}
    lines = []
    try:
        with open(SOURCES_ENV, encoding="utf-8") as fh:
            lines = fh.readlines()
    except OSError:
        lines = []
    for env_key, val in clean.items():
        entry = "%s='%s'\n" % (env_key, val)
        hit = False
        out = []
        for ln in lines:
            if ln.startswith(env_key + "="):
                if not hit:
                    out.append(entry)
                    hit = True
                continue
            out.append(ln)
        if not hit:
            out.append(entry)
        lines = out
    if not lines or lines[-1] != "\n":
        pass
    parent = os.path.dirname(SOURCES_ENV)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = SOURCES_ENV + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.writelines(lines)
    os.chmod(tmp, 0o600)
    os.replace(tmp, SOURCES_ENV)
    return {"ok": True, "message": "内核源已保存", "sources": sources_state()}


def _source_field(man):
    """插件声明 install.sources 时，自动追加一个「内核源」下拉（表单复用，不写死）。"""
    install = man.get("install") or {}
    allowed = install.get("sources")
    if not allowed or not isinstance(allowed, list):
        return []
    st = sources_state()
    opts = []
    for item in st["items"]:
        if item["id"] not in allowed:
            continue
        label = item["label"] + ("" if item["ready"] else "（未配置）")
        opts.append({"value": item["id"], "label": label})
    if not opts:
        return []
    default = st["default"] if st["default"] in allowed else opts[0]["value"]
    return [{"key": "source", "type": "select", "label": "内核源", "default": default,
             "options": opts}]


def _form_of(man, mans):
    install = man.get("install") or {}
    form = install.get("form") or []
    ref = install.get("form_ref") or ""
    if ref and ref in mans:
        form = ((mans[ref].get("install") or {}).get("form")) or form
    form = list(form)
    form += _source_field(man)
    return form


def plugin_entry(man, mans):
    st = _state_of(man)
    acts = []
    install = man.get("install") or {}
    if not st["installed"]:
        if install:
            acts.append("install")
    else:
        spec = man.get("actions") or {}
        for name in ("start", "restart", "stop", "uninstall"):
            if spec.get(name):
                acts.append(name)
    item = {
        "id": man["id"],
        "name": man.get("name") or man["id"],
        "version": str(man.get("version") or ""),
        "description": man.get("description") or "",
        "category": man.get("category") or "other",
        "requires": man.get("requires") or [],
        "conflicts": man.get("conflicts") or [],
        "capabilities": [c["label"] for c in _caps_of(man)],
        "has_settings": bool(_psettings_form(man)),
        "blocked": "" if st["installed"] else _dep_block(man, mans),
        "panel_tabs": plugin_tabs_of(man),
        "actions": acts,
        "source": man.get("source", "builtin"),
        "install": {
            "kind": install.get("kind") or "",
            "hint": install.get("hint") or "",
            "preset": install.get("preset") or {},
            "form": _form_of(man, mans),
            "default_port": install.get("default_port") or 0,
        },
        "logs": [{"label": str(x.get("label") or "")} for x in (man.get("logs") or [])],
        "has_stats": bool((man.get("stats") or {}).get("cmd")),
    }
    item.update({k: st[k] for k in ("installed", "running", "summary", "rss_kb")})
    return item


def plugin_states():
    mans = load_plugins()
    items = []
    for man in mans.values():
        try:
            items.append(plugin_entry(man, mans))
        except Exception as exc:  # noqa: BLE001
            items.append({"id": man.get("id", "?"), "name": man.get("name", "?"),
                          "installed": False, "running": False,
                          "summary": "探测失败：%s" % exc, "rss_kb": 0,
                          "actions": [], "panel_tabs": [], "source": "builtin"})
    items.sort(key=lambda x: (x.get("category", ""), x["name"]))
    return {"items": items, "systemd": HAS_SYSTEMD}


def _run_with_input(cmd, stdin_text, timeout=20):
    """执行插件命令并写入 stdin；3.6 兼容。"""
    env = _plugin_child_env()
    try:
        return subprocess.run(cmd, input=stdin_text, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, universal_newlines=True,
                              encoding="utf-8", errors="replace", timeout=timeout,
                              cwd="/", env=env)
    except TypeError:  # Python 3.6 的 encoding 参数组合可能不支持
        return subprocess.run(cmd, input=stdin_text, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=timeout, cwd="/", env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(cmd, 127, "", str(exc))


def plugin_api(pid, ep, body):
    """通用插件 API 通道。

    插件在自己的 plugin.json 里声明 "api": {"<name>": {"cmd": [...]}}，
    面板只负责：校验插件已安装 → 执行命令 → stdin 写 JSON → stdout 读 JSON。
    业务逻辑、参数校验、错误文案全部留在插件内，面板不感知具体功能，
    新插件要加功能只需在 plugin.json + 插件脚本里实现，无需改面板核心。
    """
    mans = load_plugins(force=True)
    man = mans.get(pid)
    if man is None:
        raise ValueError("未知插件")
    if not ep or not re.match(r"^[a-z0-9_]{1,32}$", ep):
        raise ValueError("接口名不合法")
    spec = (man.get("api") or {}).get(ep)
    if not spec:
        raise ValueError("插件未声明接口：%s" % ep)
    if not _state_of(man)["installed"]:
        raise ValueError("插件尚未安装")
    cmds = _cmds_of(spec)
    if not cmds:
        raise ValueError("接口未定义可执行命令")
    payload = json.dumps(body if isinstance(body, (dict, list)) else {}, ensure_ascii=False)
    res = _run_with_input(cmds[0], payload, timeout=int((spec or {}).get("timeout") or 20))
    text = (res.stdout or "").strip()
    if not text:
        raise RuntimeError((res.stderr or "插件接口没有输出").strip()[:300])
    try:
        data = json.loads(text)
    except ValueError:
        raise RuntimeError("插件接口返回非 JSON：%s" % text[:200])
    if isinstance(data, dict) and data.get("error"):
        raise ValueError(str(data["error"]))
    return data


def plugin_action(pid, action, confirm=""):
    mans = load_plugins(force=True)
    man = mans.get(pid)
    if man is None:
        raise ValueError("未知插件")
    if action == "install":
        raise ValueError("安装请走安装向导（/api/plugin/install）")
    elif action in ("start", "stop", "restart", "uninstall"):
        value = (man.get("actions") or {}).get(action)
        if not value:
            raise ValueError("该插件不支持此操作")
        st = _state_of(man)
        if not st["installed"]:
            raise ValueError("插件尚未安装")
    else:
        raise ValueError("未知操作")

    want = _confirm_of(value)
    if action == "uninstall" and want and confirm != want:
        raise ValueError("确认词不正确，已取消卸载")

    cmds = _cmds_of(value)
    if not cmds:
        raise ValueError("插件动作未定义可执行命令")

    out = []
    for cmd in cmds:
        out.append("$ " + mask_cmd(cmd))
        if DRY_RUN:
            out.append("[dry-run] command not executed")
            continue
        res = run(cmd, timeout=180, env=_plugin_child_env())
        text = ((res.stdout or "") + (res.stderr or "")).strip()
        if text:
            out.append(text)
        if res.returncode != 0:
            out.append("[失败] 退出码 %d" % res.returncode)
            load_plugins(force=True)
            return {"ok": False, "output": "\n".join(out), **plugin_states()}
    load_plugins(force=True)
    return {"ok": True, "output": "\n".join(out), **plugin_states()}


# ---- 插件安装向导（表单 schema 驱动的通用渲染与校验）
def _form_check(field, value):
    ftype = field.get("type", "text")
    label = field.get("label") or field.get("key") or "参数"
    if ftype == "number":
        try:
            num = int(str(value).strip())
        except (TypeError, ValueError):
            raise ValueError("%s 必须是数字" % label) from None
        lo = int(field.get("min", 0))
        hi = int(field.get("max", 65535))
        if not lo <= num <= hi:
            raise ValueError("%s 需在 %d-%d 之间" % (label, lo, hi))
        return num
    if ftype == "select":
        allowed = [str(o.get("value")) for o in (field.get("options") or [])]
        text = str(value if value is not None else "")
        if text not in allowed:
            raise ValueError("%s 取值无效" % label)
        return text
    if ftype == "checkbox":
        return bool(value)
    text = str(value if value is not None else "").strip()
    if len(text) > 512:
        raise ValueError("%s 过长" % label)
    if field.get("required") and not text:
        raise ValueError("%s 必填" % label)
    pattern = field.get("pattern")
    if text and pattern and not re.match(pattern, text):
        raise ValueError("%s 格式不正确" % label)
    if ftype == "password" and text and not re.match(r"^[A-Za-z0-9._~+/=-]{1,4096}$", text):
        raise ValueError("%s 含非法字符" % label)
    return text


def _form_validate(form, data):
    out = {}
    for field in form:
        key = str(field.get("key") or "")
        if not key:
            continue
        ftype = field.get("type", "text")
        if ftype == "protocols":
            continue
        if key not in data or data[key] is None:
            if field.get("default") not in (None, ""):
                out[key] = field["default"]
            elif field.get("required"):
                raise ValueError("%s 必填" % (field.get("label") or key))
            continue
        out[key] = _form_check(field, data[key])
    return out


def _subst_values(tokens, data):
    out = []
    for tok in tokens:
        holder = {}

        def rep(m):
            holder["hit"] = True
            return str(data.get(m.group(1), ""))

        text = re.sub(r"\{\{([A-Za-z0-9_]+)\}\}", rep, tok)
        if holder.get("hit") and text.strip() == "":
            continue
        out.append(text)
    return out


def _apply_payload(data):
    """把表单值整理成 start_apply 的载荷（安装向导与参数编辑共用）。"""
    payload = {
        "protocols": data.get("protocols") or [],
        "ports": data.get("ports") or {},
        "uuid": data.get("uuid") or "",
        "name": data.get("name") or "",
        "argo": data.get("argo") or "",
        "argo_domain": data.get("argo_domain") or "",
        "argo_token": data.get("argo_token") or "",
        "cdnym": data.get("cdnym") or "",
        "warp": data.get("warp") or "",
    }
    src = str(data.get("source") or "").strip()
    if src:
        _check_source(src)
        payload["source"] = src
    if not payload["argo"]:
        payload["argo_domain"] = ""
        payload["argo_token"] = ""
    return payload


def plugin_install(pid, values):
    mans = load_plugins(force=True)
    man = mans.get(pid)
    if man is None:
        raise ValueError("未知插件")
    install = man.get("install") or {}
    if not install:
        raise ValueError("该插件没有声明安装入口")
    st = _state_of(man)
    if st["installed"]:
        raise ValueError("插件已安装，如需改动请重新部署或先卸载")
    block = _dep_block(man, mans)
    if block:
        raise ValueError(block)

    kind = install.get("kind") or ""
    form = _form_of(man, mans)
    data = dict(install.get("preset") or {})
    data.update(values or {})

    if kind == "apply":
        start_apply(_apply_payload(data))
        return {"ok": True, "kind": kind, "message": "部署任务已启动",
                "job_source": "apply", "job": job_state(),
                "output": "部署任务已启动，日志见下方"}

    checked = _form_validate(form, data)

    if kind == "easytier":
        port = checked.get("et_port") or install.get("default_port") or 30168
        src = (checked.get("source") or "").strip()
        if src:
            _check_source(src)
        start_relay_install(int(port), src)
        return {"ok": True, "kind": kind, "message": "EasyTier 安装任务已启动",
                "job_source": "relay", "job": relay_job_state(),
                "output": "EasyTier 安装任务已启动，完成后会自动出现 EasyTier 菜单"}

    if kind == "cmd":
        cmds = _cmds_of(install.get("cmd"))
        out = []
        for cmd in cmds:
            argv = _subst_values(cmd, checked)
            if not argv:
                continue
            out.append("$ " + mask_cmd(argv))
            if DRY_RUN:
                out.append("[dry-run] command not executed")
                continue
            res = run(argv, timeout=180, env=_plugin_child_env())
            text = ((res.stdout or "") + (res.stderr or "")).strip()
            if text:
                out.append(text)
            if res.returncode != 0:
                out.append("[失败] 退出码 %d" % res.returncode)
                load_plugins(force=True)
                return {"ok": False, "kind": kind, "output": "\n".join(out), **plugin_states()}
        load_plugins(force=True)
        return {"ok": True, "kind": kind, "output": "\n".join(out) or "安装完成", **plugin_states()}

    raise ValueError("该插件未声明安装方式")


def _cmds_of_raw(value):
    if isinstance(value, dict):
        value = value.get("cmd") or []
    if not value:
        return []
    if all(isinstance(x, str) for x in value):
        return [list(value)]
    return [list(c) for c in value if isinstance(c, list)]


def _log_ok(path):
    real = os.path.realpath(path)
    for base in LOG_ALLOW:
        b = os.path.realpath(base)
        if real == b or real.startswith(b.rstrip("/") + "/"):
            return True
    return False


_STATS_CACHE = {}
_STATS_CACHE_TTL = 60


def plugin_stats(pid, force=False):
    """插件自报状态（plugin.json stats.cmd 的输出），只取前若干行给插件卡展示。"""
    now = time.time()
    hit = _STATS_CACHE.get(pid)
    if not force and hit and now - hit[0] < _STATS_CACHE_TTL:
        return hit[1]
    mans = load_plugins(force=True)
    man = mans.get(pid)
    if man is None:
        raise ValueError("未知插件")
    if not _state_of(man)["installed"]:
        raise ValueError("插件未安装")
    cmds = _cmds_of(man.get("stats"))
    if not cmds:
        raise ValueError("该插件未声明状态输出")
    out = []
    for cmd in cmds:
        if not cmd or not shutil.which(cmd[0]):
            continue
        res = run(cmd, timeout=4, env=_plugin_child_env())
        text = ((res.stdout or "") + (res.stderr or "")).strip()
        if text:
            out.append(text)
    text = "\n".join(out)
    rows = [x for x in text.splitlines() if x.strip()][:8]
    payload = {"id": pid, "label": man.get("name") or pid, "text": "\n".join(rows)}
    _STATS_CACHE[pid] = (now, payload)
    return payload


def plugin_logs(pid, index, lines=80):
    mans = load_plugins(force=True)
    man = mans.get(pid)
    if man is None:
        raise ValueError("未知插件")
    entries = man.get("logs") or []
    try:
        idx = int(index or 0)
    except ValueError:
        idx = 0
    if idx < 0 or idx >= len(entries):
        raise ValueError("日志项不存在")
    entry = entries[idx]
    path = _expand(str(entry.get("path") or ""))
    if not path or not _log_ok(path):
        raise ValueError("日志路径不在允许范围")
    try:
        lines = max(1, min(2000, int(lines)))
    except ValueError:
        lines = 80
    text = tail(path, lines)
    if not text.strip():
        # systemd 单元的输出默认进 journal（老 systemd 不支持 StandardOutput=append），
        # 声明的文件不存在时回退读 journal，插件日志页才不会空白。
        unit = ""
        for svc in man.get("services") or []:
            if svc.get("unit"):
                unit = str(svc["unit"])
                break
        if unit:
            res = run(["journalctl", "-u", unit, "-n", str(lines), "--no-pager", "-o", "cat"], timeout=5)
            j = ((res.stdout or "") + (res.stderr or "")).strip()
            if res.returncode == 0 and j:
                text = j
    return {"label": entry.get("label") or path, "path": path, "text": text}

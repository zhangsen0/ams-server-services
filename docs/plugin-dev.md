# 插件开发手册（AMS 1.9.0+）

面向要给 AMS 面板加功能的人。读完能写出一个**能被面板安装、启停、改参数、看日志、卸载**的插件，
并且知道怎么自测、怎么验收。

> 设计前提：面板只是服务器管理员，**不认识任何具体插件**。插件 = 一个目录 + 一份 `plugin.json`，
> 面板读清单、渲染表单、按固定 argv 执行。你不需要写前端，也不需要改 `panel.py`。

---

## 0. 五分钟：从零写一个能装的插件

以「给机器加一个每天清理 /tmp 的任务」为例。

### 第 1 步：建目录

```bash
mkdir -p plugins/tmpclean
```

目录名就是插件 id，**必须**与 `plugin.json` 的 `id` 一致；以下划线开头的目录（如 `_template`）不会被加载。

### 第 2 步：写 `plugins/tmpclean/plugin.json`

```json
{
  "id": "tmpclean",
  "name": "临时目录清理",
  "version": "1.0.0",
  "category": "system",
  "description": "按天清理 /tmp 下超过 N 天的文件",
  "capabilities": ["定时清理", "零常驻"],
  "requires": [],
  "conflicts": [],
  "probe": {"files": ["{{confdir}}/plugins/tmpclean.env"]},
  "install": {
    "kind": "cmd",
    "hint": "面板会把表单值以 P_<KEY>=<值> 传给 run.sh",
    "form": [
      {"key": "days", "type": "number", "label": "保留天数", "default": 3, "min": 1, "max": 30},
      {"key": "every", "type": "number", "label": "执行间隔（分钟）", "default": 1440, "min": 60, "max": 10080}
    ],
    "cmd": [["{{prefix}}/plugins/tmpclean/run.sh", "install", "P_DAYS={{days}}", "P_EVERY={{every}}"]]
  },
  "settings": {
    "file": "{{confdir}}/plugins/tmpclean.env",
    "form": [
      {"key": "days", "type": "number", "label": "保留天数", "min": 1, "max": 30},
      {"key": "every", "type": "number", "label": "执行间隔（分钟）", "min": 60, "max": 10080}
    ],
    "reload": [["{{prefix}}/plugins/tmpclean/run.sh", "apply"]]
  },
  "actions": {
    "uninstall": {
      "cmd": [["{{prefix}}/plugins/tmpclean/run.sh", "uninstall"]],
      "confirm": "tmpclean",
      "label": "卸载清理任务"
    }
  }
}
```

### 第 3 步：写 `plugins/tmpclean/run.sh`

```bash
#!/usr/bin/env bash
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"      # 公共运行库：env / 服务 / 定时器
ID=tmpclean
ENVF=$(env_file "$ID")

do_tick() {
  local days; days=$(env_get "$ENVF" P_DAYS 3)
  is_dry && { say "[dry-run] 清理超过 ${days} 天的文件"; return 0; }
  find /tmp -mindepth 1 -mtime +"$days" -delete 2>/dev/null || true
  say "已清理 /tmp 中超过 ${days} 天的文件"
}

do_apply() {
  local every; every=$(env_get "$ENVF" P_EVERY 1440)
  timer_install ams-tmpclean "$every" "$DIR/run.sh" tick
}

do_uninstall() {
  timer_remove ams-tmpclean
  rm -f "$ENVF"
  say "tmpclean 已卸载"
}

case "${1:-}" in
  install)
    shift; kv_parse "$@"; need_root
    env_save "$ENVF" P_DAYS "$(kv days 3)" P_EVERY "$(kv every 1440)"
    do_apply; do_tick || true ;;
  apply)     do_apply ;;
  tick)      do_tick ;;
  uninstall) do_uninstall ;;
  *) die "用法：run.sh install|apply|tick|uninstall" ;;
esac
```

```bash
chmod 0755 plugins/tmpclean/run.sh
```

### 第 4 步：本地自测（不碰系统）

```bash
cd /path/to/ams-server-services
export AMS_PREFIX=$(mktemp -d) AMS_CONF_DIR=$(mktemp -d) AMS_LOG_DIR=$(mktemp -d) AMS_DRY_RUN=1
cp -a plugins "$AMS_PREFIX/plugins"

bash plugins/tmpclean/run.sh install P_DAYS=7 P_EVERY=60   # 全是 [dry-run]，退出码 0
bash plugins/tmpclean/run.sh status || true               # status 必须能跑
bash -n plugins/tmpclean/run.sh
```

### 第 5 步：放进面板

把目录放到 `$PREFIX/plugins/`（默认 `/opt/ams/plugins/`），刷新面板「插件」页 → 出现在市场区 →
点「安装」→ 填表单 → 装完卡片上出现「参数」按钮。

### 第 6 步：跑验收

```bash
bash tools/test-plugins.sh    # 清单/语法/status/install dry-run/env 读写
bash tools/smoke.sh           # 面板接口冒烟（改过 panel.py 才需要）
```

搞定。下面是要点详解。

---

## 1. 目录结构

```
plugins/<id>/
├── plugin.json      # 必填，清单
├── run.sh           # 约定入口（也可叫别的名字，cmd 里写清楚即可）
├── tick.py          # 可选，复杂定时逻辑用 Python（面板已依赖 python3）
└── README.md        # 可选，说明这个插件干什么
```

- 安装时会**整个目录**拷到 `$PREFIX/plugins/<id>/`，所以脚本可以带资源文件。
- `.sh` / `.py` 会被自动 `chmod 0755`，`plugin.json` 保持 0644。
- 需要和别的插件共享代码？放 `plugins/_shared/`（下划线开头不当插件加载），用
  `. "$DIR/../_shared/lib.sh"` 引用。

---

## 2. `plugin.json` 字段全表

| 字段 | 必填 | 说明 |
|---|---|---|
| `id` | 是 | 唯一 ID，也是卸载确认词、API 参数；必须等于目录名 |
| `name` | 是 | 显示名 |
| `version` | 否 | 显示版本 |
| `category` | 否 | 分组：`network` / `system` / `security` / `monitor` / `other` |
| `description` | 否 | 一句话说明（卡片上显示） |
| `capabilities` | 建议 | 能力清单，字符串或 `{label,hint}`：卡片、安装向导、确认框都会展示 |
| `requires` | 否 | 依赖插件 ID：**安装前强校验**，缺一个就 400 并禁用按钮 |
| `conflicts` | 否 | 互斥插件 ID：任一已安装则拒绝安装 |
| `provides` | 否 | 提供的能力名（文档/展示用，不校验） |
| `probe` | 是 | 怎么判断「已安装」，见 §4 |
| `panel` | 否 | 注册顶栏页签，见 §5 |
| `install` | 否 | 安装入口，见 §6；缺省 = 只能手工部署 |
| `settings` | 否 | 装后改参数，见 §7 |
| `actions` | 否 | 启停/重启/卸载，见 §8 |
| `logs` | 否 | 面板可查看的日志，见 §9 |
| `services` | 否 | 声明服务，出现在「服务」页与日志下拉 |

> 安全边界：清单即信任边界。面板只按清单里的**数组**执行，不拼 shell；
> 能改 `/opt/ams/plugins/*/plugin.json` 的人等于能 root 执行命令，别把写权限乱给。

---

## 3. 占位符

清单里的路径与命令字符串支持占位符，面板读取时展开：

| 占位符 | 展开为 |
|---|---|
| `{{prefix}}` | 安装前缀，默认 `/opt/ams` |
| `{{confdir}}` | 配置目录，默认 `/etc/ams` |
| `{{logdir}}` | 日志目录，默认 `/var/log/ams` |
| `{{ams}}` | `$PREFIX/bin/ams` |
| `{{conf}}` | `nodes.env` 完整路径 |
| `{{ags_home}}` | 节点数据目录（默认 `~/agsbx`） |
| `{{et_home}}` | EasyTier 目录（默认 `$PREFIX/easytier`） |

脚本里对应 `lib.sh` 的 `$PREFIX` / `$CONF_DIR` / `$PLOG`，两边保持一致。

---

## 4. `probe`：判断是否已安装

```json
"probe": {"files": ["{{confdir}}/plugins/foo.env"]}
```

| 键 | 含义 |
|---|---|
| `files` | 任一文件存在 → 已安装 |
| `config_keys` | `nodes.env` 里任一键非空 → 已安装 |
| `grep` | `[{"path": "...", "pattern": "..."}]`，任一命中 → 已安装 |
| `services` | 声明的服务名，任一在跑 → running |
| `kind` | 内置探测：`nodes` / `argo` / `warp` / `easytier` / `generic` |

最省事的做法：**用 `settings.file` 作为 `probe.files`**——安装第一步就是写这个 env 文件，装完即已安装。

---

## 5. `panel`：注册菜单（两种页签）

```json
"panel": {"tabs": [{"id": "foo", "label": "Foo"}]}                 // 内置页签
"panel": {"tabs": [{"id": "foo", "label": "Foo", "ui": "ui/index.html"}]}  // 插件自带 UI
```

- **不带 `ui`**：页签渲染成空 `<section id="tab-foo">`，内容必须写进 `panel/ui.py` 的 `APP_HTML`。
  这只适合面板内置功能（概览、节点、防火墙…）。**第三方插件不要用。**
- **带 `ui`**：插件目录下自带一个静态页面，面板用同源 iframe 加载，路由是
  `GET /plugin-ui/<插件 id>/<相对路径>`。页签与 iframe 由面板前端按 `panel_tabs` 动态生成，
  首次点开才加载（懒加载），你不需要改 `panel.py`/`ui.py` 一行。

插件自带 UI 的完整规范（静态资源白名单、CSP、SDK、分片上传下载、`/api/csrf`）
见 [plugin-ui.md](plugin-ui.md)。三个参考实现：

| 插件 | 页面 | 说明 |
|---|---|---|
| `plugins/file` | 文件管理 | 面包屑、多选、分片上传/下载、内置编辑器、打包解压、chmod |
| `plugins/cron` | 计划任务 | crontab 真源 + 投影、启停、立即执行、日志弹窗 |
| `plugins/monitor` | 系统监控 | /proc 解析、canvas 折线、TOP 进程与监听端口 |
| `plugins/docker` | Docker 管理 | 子页签 + 弹窗 + 轮询；零依赖直连 Engine API，数据打码/确认词/exec 开关在服务端 |

---

## 6. `install`：安装入口

### 6.1 三种 kind

| `kind` | 用途 | 面板行为 |
|---|---|---|
| `cmd` | 自定义脚本 | 把 `{{key}}` 替换成表单值，逐个 argv 执行，返回输出 |
| `deploy` | 节点类 | 表单转 `ams deploy` payload，走统一 job 与实时日志 |
| `easytier` | EasyTier 中继 | 取 `et_port` 调中继安装流程 |

新插件一律用 `cmd`。

### 6.2 表单字段类型

| type | 渲染 | 校验 |
|---|---|---|
| `text` | 单行输入 | `required` / `pattern` / 长度 ≤512 |
| `password` | 密码框 | 同上 + 字符集限制；不回显 |
| `number` | 数字 | `min` / `max`（默认 1–65535） |
| `select` | 下拉 | 值必须在 `options` 内；`default` 写默认 |
| `checkbox` | 复选框 | 布尔（传 `True`/`False`，脚本判断要小心，优先用 select） |
| `protocols` | 协议勾选 | 仅节点类插件用 |

`show_if` 做级联显示（隐藏字段的值仍会提交）：

```json
{"key": "mode", "type": "select", "default": "token",
 "options": [{"value": "token", "label": "Token"}, {"value": "quick", "label": "临时域名"}]},
{"key": "token", "type": "password", "label": "隧道 Token",
 "show_if": {"key": "mode", "equals": "token"}}
```

支持 `in` / `not_in` / `equals` 三种条件。

### 6.3 argv 约定：为什么用 `P_KEY=VALUE`

面板会把命令里空的 `{{key}}` 整段丢掉，所以**不要用位置参数**。统一写成：

```json
"cmd": [["{{prefix}}/plugins/foo/run.sh", "install", "P_PORT={{port}}", "P_TOKEN={{token}}"]]
```

脚本侧：

```bash
shift; kv_parse "$@"          # 设 KV_PORT / KV_TOKEN
port=$(kv port 8080)          # 取不到给默认值
env_save "$ENVF" P_PORT "$port" P_TOKEN "$(kv token)"
```

`P_` 前缀还会被 `env_get` 自动回落到本次 argv——dry-run 不写文件也能跑通安装流程。

### 6.4 面板会做的校验

- 表单类型/范围/必填/正则；
- `requires` 全部已安装、`conflicts` 全部未安装（否则 400）；
- 已安装的插件拒绝重复安装。

---

## 7. `settings`：装后改参数

```json
"settings": {
  "file": "{{confdir}}/plugins/foo.env",
  "hint": "保存后自动重启服务",
  "form": [
    {"key": "port", "type": "number", "label": "端口", "min": 1, "max": 65535},
    {"key": "token", "type": "password", "label": "Token（留空不修改）"}
  ],
  "reload": [["{{prefix}}/plugins/foo/run.sh", "apply"]]
}
```

行为：

- `GET /api/plugin/settings?id=foo` 返回 schema + 当前值（password 恒为空）；
- 保存时按 `P_<KEY>` **原子写**到 `settings.file`，权限 600，未提交的键原样保留；
- password 留空 = 不修改；保存后按 `reload` 执行一次，输出里出现的密码替换为 `****`；
- 字段类型、校验、`show_if` 与安装表单完全一致（同一个渲染器）。

### 7.1 `kind: "apply"`：节点类插件复用安装表单

节点内核这种「参数即整套部署配置」的插件，不需要单独的 `form`/`file`，直接复用安装表单，
保存后按新参数跑一次部署任务（后台 job，约 20-40 秒，会短暂中断）：

```json
"settings": {
  "kind": "apply",
  "form_ref": "install",
  "hint": "保存后按新参数重建节点"
}
```

- `form_ref: "install"` = 复用本插件 `install.form`；也可以写别的插件 id 复用其安装表单；
- `GET /api/plugin/settings?id=nodes` 的值从 `/etc/ams/nodes.env` 回填（协议/端口/名称/argo/warp），
  `password` 恒为空，保存时留空沿用已保存值；
- 保存接口直接返回 `job_source: "apply"`，前端自动轮询 `/api/job` 展示日志；
- 至少选一个协议，端口由 `start_apply` 统一校验（1-65535、不可重复）。

---

## 8. `actions`：启停 / 卸载

```json
"actions": {
  "start": [["{{prefix}}/plugins/foo/run.sh", "start"]],
  "restart": [["{{prefix}}/plugins/foo/run.sh", "restart"]],
  "stop": [["{{prefix}}/plugins/foo/run.sh", "stop"]],
  "uninstall": {
    "cmd": [["{{prefix}}/plugins/foo/run.sh", "uninstall"]],
    "confirm": "foo",
    "label": "卸载 Foo"
  }
}
```

- 只认 `start` / `stop` / `restart` / `uninstall`，其余 400。
- 未安装时不允许执行 actions。
- `confirm` 要求前端输入插件 ID，后端再校验一次。

---

## 8.1 `api`：插件自带接口（面板只做转发）

面板核心不认业务功能。插件要在面板里提供「安装向导表单之外的任何能力」（解析配置文件、
批量导入、连通性探测、生成模板……），用 `api` 声明，自己实现命令：

```json
"api": {
  "toml_parse": {
    "cmd": ["python3", "{{prefix}}/panel/relay.py", "--toml-parse"],
    "timeout": 20,
    "desc": "官方 TOML 反向解析为表单字段"
  }
}
```

调用约定：

```text
POST /api/plugin/api
{"id": "<插件 id>", "ep": "toml_parse", "payload": { ...任意 JSON... }}
→ 200  插件 stdout 的 JSON（必须是一个 JSON 对象）
→ 400  未安装 / 未声明该接口 / 插件返回 {"error": "..."}
→ 409  命令失败或 stdout 不是 JSON
```

- 面板把 `payload` 序列化成 JSON 写进进程 **stdin**，读 **stdout** 当结果；
- 命令里拿到的是 JSON，不拼 shell、不做字符串插值，天然免注入；
- **业务逻辑、参数校验、错误文案都放在插件内**：加功能只改 `plugin.json` + 插件脚本，
  面板核心零改动；
- 未安装的插件接口一律 400（`probe` 判定），避免调用到半装状态。

请求体上限：

| 路由 | 上限 |
|---|---|
| 其余所有 POST | 64 KB（`MAX_BODY`） |
| `POST /api/plugin/api` | **1 MB**（`PLUGIN_API_MAX`），给文件类操作留余量 |

超限直接返回 **413**（`{"error": "请求体过大（<路由> 上限 NKB）"}`）并关闭连接，不读 body。

超过 1MB 的传输必须分片——参考 `plugins/file/api.py` 的 `upload_begin/upload_chunk/upload_end`
与 `download_chunk`（默认 256KB 一片上传、512KB 一片下载，base64 编码）。

插件页要用这些接口，需要 CSRF 令牌：`GET /api/csrf → {"csrf": "..."}`，请求带 `X-CSRF` 头。
`plugins/_shared/ui/ams.js` 已经把这套封装成 `Ams.api()`，插件页不用自己管。

参考实现：`plugins/easytier/plugin.json` 的 `toml_parse` → `panel/relay.py --toml-parse`
（stdin 收 `{"toml": "..."}`，stdout 回 `{"node": {...}, "unmapped": [...], "warnings": [...]}`）。

---

## 9. `logs` 与 `services`

```json
"logs": [{"label": "运行日志", "path": "{{logdir}}/foo.log"}],
"services": [{"name": "foo", "label": "Foo 服务", "unit": "foo", "match": "foo/daemon"}]
```

- 日志路径 realpath 后必须落在 `/var/log/ams`、`/etc/ams`、`$PREFIX` 内，否则拒绝读取；
- `match` 是 `pgrep -f` 的模式，用于无 systemd 环境判活；`unit` 用于 systemd 环境。

---

## 10. 运行时库 `plugins/_shared/lib.sh`

直接 source，不要重复造轮子：

| 函数 | 作用 |
|---|---|
| `say` / `warn` / `die` | 输出；`die` 退出码 1 |
| `have <cmd>` | 命令是否存在 |
| `is_dry` / `do_run <cmd...>` | `AMS_DRY_RUN=1` 时只打印 |
| `need_root` | 非 root 直接失败 |
| `kv_parse "$@"` / `kv <key> [默认]` | 解析 `P_KEY=VALUE` argv |
| `env_file <id>` | `/etc/ams/plugins/<id>.env` |
| `env_get <file> <KEY> [默认]` | 读单个键（会回落到本次 argv） |
| `env_save <file> K V [K V ...]` | 合并写入，权限 600，单引号转义 |
| `unit_write <unit> <desc> <wd> <envfile> <cmd...>` | 写 systemd unit 并 enable |
| `svc_start/stop/restart <name> [log] [cmd...]` | 有 systemd 用 unit，否则 nohup + pidfile |
| `svc_state <name>` | `active` / `running` / `inactive` |
| `timer_install <name> <分钟> <cmd...>` | systemd timer，无 systemd 退化 crontab |
| `timer_remove <name>` | 移除定时任务 |
| `pkg_install <pkg...>` | apt 装包（dry-run 只打印） |
| `public_ip` / `mem_used_pct` / `disk_used_pct` | 常用探测 |

### 10.1 Python 插件用 `_shared/ams_api.py`（1.16.0 起）

带 UI 的插件后端统一是「读一个 JSON、吐一个 JSON」的小程序。别再手抄样板，直接 import：

```python
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "_shared"))
from ams_api import Ams, AmsError       # noqa: E402

a = Ams("demo")                          # prefix / conf_dir / log_dir / state_dir 自动解析

def ep_status(payload):
    return {"ok": True, "total": a.mem_total_mb(), "warn": a.mem_hint(512, "MariaDB")}

def ep_cat(payload):
    path = a.safe_path("/etc", payload.get("rel", ""), must_exist=True)   # 越界抛 AmsError
    return {"ok": True, "text": a.read_text(path)}

def ep_restart(payload):
    a.need_root()
    res = a.run([a.which("nginx") or "nginx", "-t"], timeout=10)          # 不拼 shell
    return {"ok": res.ok, "code": res.code, "out": res.out, "err": res.err}

if __name__ == "__main__":
    sys.exit(a.main({"status": ep_status, "cat": ep_cat, "restart": ep_restart}))
```

`a.main(routes)` 的约定：`argv[1]` 是端点名，路由函数**接收 payload 参数**；
`AmsError` → `{"error": ...}` 且退出码 1，其它异常也转成 error（不把 traceback 丢给前端）。

| 分组 | 方法 |
|---|---|
| 入口 | `payload()`（stdin JSON，坏输入当 `{}`）、`ok()` / `fail(msg)` / `emit(obj)` / `main(routes)` |
| 配置 | `env_all()` / `conf(key, default)` / `conf_int(key, default, lo, hi)` / `conf_bool(key, default)` |
| 校验 | `need(cond, msg)` / `need_str(payload, key, maxlen, pattern)` / `need_name(value, label)` / `need_root()` |
| 执行 | `run(cmd, input_text=None, timeout=30, cwd="/", env=None, check=False)` → `Proc(ok/out/err/code/first_line)`；`which(name)` / `have(name)` / `pkg_install([...])` |
| 文件 | `safe_path(base, rel, must_exist)` / `read_text(path)` / `write_text(path, text, mode)` / `mkdir` / `tail` / `file_size` |
| 状态 | `state_read/state_write(name, obj)`、`cached(key, ttl, producer)`、`pid_alive(pid)`、`svc_state(unit)` / `svc_ctl(unit, action)` |
| 展示 | `human_bytes` / `human_secs` / `mask_value(key, value, reveal)` / `mem_hint(mb, what)`（只提示不拦截） |

写插件时守住三条：**密码/Token 不进 argv**（临时 600 文件或 stdin）、**payload 只取白名单键**、
**宿主命令一律 `run([...])`**。完整契约见 [插件架构](plugin-arch.md)。

### 10.2 前端用 `_shared/ui/ams.js`（1.16.0 起）

```html
<link rel="stylesheet" href="/plugin-ui/_shared/ui/ams.css">
<script src="/plugin-ui/_shared/ui/ams.js"></script>
<script>
// 全局名是 Ams，脚本加载时会自己 Ams.init()（插件 id 从 ?plugin= 或路径推断）
Ams.api("list", {path: "/root"}).then(function (d) {
  Ams.table(document.getElementById("box"), {
    cols: [{key: "name", label: "名称"},
           {key: "size", label: "大小", render: function (r) { return Ams.esc(Ams.bytes(r.size)); }}],
    rows: d.items,
    empty: "还没有数据"
  });
});
Ams.confirm("删除站点?", {danger: true, needWord: "shop"})
   .then(function (v) { if (v) Ams.api("remove", {name: "shop"}); });
</script>
```

导出：`Ams.api(ep, payload)`（自带 CSRF、错误 toast）/ `post` / `uploadFile` / `downloadFile` / `csrf` /
`Ams.table` / `form` / `formData` / `modal` / `confirm` / `closeModal` / `poll` / `busy` /
`copy` / `pill` / `esc` / `toast` / `bytes` / `time` / `sleep` / `applyTheme`。
分片上传下载的端点约定写在 `ams.js` 头部注释里。

### 10.3 依赖从哪来

插件需要的资源分三类，别混用：

| 类型 | 例子 | 怎么拿 |
|---|---|---|
| 自己下载的常驻二进制 | cloudflared | **先** `"$PREFIX/bin/ams" bins stage --only agsbx --require <id>`（跟随 `sources.env` 的默认源：custom/offline 可用），落到 `~/agsbx/<name>` 后再 copy 到自己目录；拿不到才回退官方 `releases/latest` |
| 发行版包 | iptables / rsync / logrotate / chrony / openssh-client | `have x || pkg_install pkg`，失败再 `die`；不要假设镜像自带 |
| 面板已有的运行时 | python3 / curl / openssl / tar | 基础依赖，`install.sh --auto` 已补齐，直接用 |

`lib/binaries.tsv` 是二进制单一真源（xray / sing-box / cloudflared / easytier，各 amd64+arm64），
资产发布在 GitHub release `bins-v1`，**不要**再往仓库里塞二进制。

约定：

- 配置统一存 `/etc/ams/plugins/<id>.env`，键名 `P_<KEY>`；
- 常驻服务用 `svc_*`，定时任务用 `timer_install`；
- 能在定时任务里做的，不要常驻（128M 机器）。

---

## 11. 调试步骤

```bash
# 1) 语法
bash -n plugins/foo/run.sh

# 2) 隔离环境手动跑（不写真实目录）
export AMS_PREFIX=$(mktemp -d) AMS_CONF_DIR=$(mktemp -d) AMS_LOG_DIR=$(mktemp -d) AMS_DRY_RUN=1
cp -a plugins "$AMS_PREFIX/plugins"
bash plugins/foo/run.sh install P_KEY=value

# 3) 真正落地（在测试机上，别在生产）
unset AMS_DRY_RUN
bash plugins/foo/run.sh install P_KEY=value
bash plugins/foo/run.sh status

# 4) 面板里看
#    「插件」页 → 卡片状态 / 参数 / 日志 / 操作输出

# 5) 回归
bash tools/test-plugins.sh
bash tools/smoke.sh          # 改过 panel.py 必须跑
```

面板日志：`/var/log/ams/panel.log`；装了插件后 `journalctl -u <unit>` 或 `{{logdir}}/<id>.log`。

---

## 12. 验收清单

- [ ] `plugin.json` 合法，`id` 与目录名一致
- [ ] `capabilities` 写清楚（用户安装前能看到会得到什么）
- [ ] `requires` / `conflicts` 正确（不要用「提示」心态，面板会真的拦）
- [ ] `install` 与 `settings` 用同一套字段名，脚本都用 `kv`/`env_get` 读
- [ ] `password` 字段不进日志、不回显
- [ ] 所有路径走占位符，不硬编码 `/opt/ams`
- [ ] 有 `uninstall`，且能重复安装/卸载
- [ ] `status` 在任何状态下退出码都是 0
- [ ] `run.sh` 在 `AMS_DRY_RUN=1` 下可完整跑通
- [ ] 常驻进程有内存上限或干脆不常驻
- [ ] `tools/test-plugins.sh` 全绿

---

## 13. 发布与分发

当前**没有在线插件市场**，分发就是「把目录放进仓库」：

1. 目录提交到 `plugins/<id>/`；
2. `bash install.sh --yes` 会 `cp -a` 整个目录到 `$PREFIX/plugins/`；
3. 已装机器升级：拉新代码 → 重跑 `install.sh` → 面板刷新即可看到新插件；
4. 只想补一个插件：`scp -r plugins/<id> root@host:/opt/ams/plugins/`，再 `chmod 0755` 里面的脚本。

第三方插件同样适用——你**自己**对放进去的脚本负责，面板会以 root 执行它们。

---

## 14. 常见坑

| 现象 | 原因 / 处理 |
|---|---|
| 安装后表单值全是空 | 用了位置参数；改成 `P_KEY={{key}}` + `kv_parse` |
| `Unit not found` | 容器/OpenVZ 没有 systemd；`svc_*` 会自动退化 nohup，别自己写 `systemctl` |
| 定时任务不跑 | 无 systemd 时用 crontab，确认 `crontab -l` 有 `# ams:<name>` 标记 |
| 面板看不到日志 | 路径不在白名单；用 `{{logdir}}` |
| 装了但显示未安装 | `probe.files` 与 `settings.file` 不一致 |
| 密码变成空 | `password` 字段留空即不改；前端不要预填 |
| 卸载后重装失败 | `uninstall` 没清 env 文件，或服务名被占用 |
| 插件互相抢端口 | 用 `requires`/`conflicts` 表达，别在脚本里猜 |
| 离线/自定义源装 cf-tunnel 失败 | 旧版直接 curl GitHub；现在先走 `ams bins stage --require cloudflared` |
| `svc_start` 启动后没进程 | 无 systemd 时必须显式传启动命令：`svc_start <name> <log> <cmd...>` |
| 测试时真实 `/etc/ams` 被建出来 | 面板起插件进程必须带 `_plugin_child_env()`（注入 `AMS_CONF_DIR` 等）；`_shared/lib.sh` 顶部会 `mkdir -p $CONF_DIR/plugins`，不传就写到默认路径。`tools/smoke.sh` 有哨兵：本机原本没有 `/etc/ams` 却出现了会告警并清理 |

---

## 15. 参考实现

| 插件 | 适合看什么 |
|---|---|
| `plugins/bbr` | 最小 `cmd` 插件：表单 → sysctl 文件 → apply |
| `plugins/hosts` | 幂等改写系统文件（标记段） |
| `plugins/fail2ban-lite` | 定时任务 + Python `tick.py` + 封禁状态机 |
| `plugins/cf-tunnel` | 下载二进制、systemd/nohup 双路径、密码型参数、外部 API 调用 |
| `plugins/_template` | 可直接复制的骨架（`plugin.json` + `run.sh` + `api.py` + `ui/index.html`） |
| `plugins/site` | 完整带 UI 插件：真源 JSON + 渲染 → 校验 → 失败回滚 + 证书上传 |
| `plugins/db` | 危险操作的写法：密码走临时 600 文件、SQL 走 stdin、超时与行数上限 |
| `plugins/terminal` | 常驻小守护进程（unix socket）+ 瘦客户端，含 pidfile 与空闲回收 |
| `plugins/store` | 文件系统安全：tar 成员校验、`realpath` 边界、原子安装、trash 回滚 |

## 8.2 隧道节点（ws/CDN 域名）

服务器 IP 被墙时，用 Cloudflare 隧道把节点暴露到一个域名：`ams deploy --cdnym ws.example.com`
（面板「节点 → 参数 → ws/CDN 回源域名」同义）。

- `cdnym` 传给 argosbx 作 CDN Host；`ams` 在部署完成后调用 `lib/subtunnel.py`
  给所有 ws/xhttp 且无 TLS 的节点补一份隧道版：
  客户端地址换成该域名、端口 443、开 TLS、SNI/Host 也指向域名。
- 三个订阅文件同时更新：`jhsub.txt`（分享链接）、`clmi.yaml`（Clash）、`sbox.json`（sing-box）；
  隧道节点名/tag 统一带 `-cdn` 后缀，重跑先清后建，幂等。
- 隧道侧配置：`cf-tunnel` 插件的 ingress 把该域名指向本地原端口（如 `wsnode.example.com → http://127.0.0.1:29404`）。

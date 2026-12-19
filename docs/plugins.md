# 插件规范（AMS 1.18.0）

AMS 面板是**服务器管理员**：只管资源概览、系统服务、网络、账号、部署向导。
其余一切业务能力（节点内核、Argo、WARP、EasyTier……）都是**插件**。

- 插件 = `plugins/<id>/plugin.json`（声明式清单）+ 可选脚本/二进制。
- 面板启动时扫描 `$PREFIX/plugins/*/plugin.json`（`$PREFIX` 默认 `/opt/ams`，缓存 3 秒）。
- 插件**只有安装后**其菜单页签才出现在顶栏；卸载后自动消失。
- 面板内存占用与插件数量无关：只在请求时读清单与探测状态，不常驻插件进程。

---

## 1. 目录结构

```
plugins/
  nodes/plugin.json        节点内核（Xray / Sing-box）
  argo/plugin.json         Argo 隧道
  warp/plugin.json         WARP 出站
  easytier/plugin.json     EasyTier 中继
  file/plugin.json         文件管理（自带 UI）
  cron/plugin.json         计划任务（自带 UI）
  monitor/plugin.json      系统监控（自带 UI）
  docker/plugin.json       Docker 管理（自带 UI，直连 Engine API）
  site/plugin.json         nginx 站点体系（自带 UI：站点/反代/伪静态/SSL/日志）
  db/plugin.json           MySQL/MariaDB 管理（自带 UI：库/用户/导入导出/执行 SQL）
  php/plugin.json          PHP 运行环境（自带 UI：配置/扩展/进程池/日志）
  terminal/plugin.json     Web 终端（自带 UI：pty + unix socket，默认关闭）
  store/plugin.json        软件商店（自带 UI：组件 apt 安装 + 插件包安装/卸载）
  ftp/plugin.json          FTP 服务（自带 UI：虚拟用户/家目录/TLS/配额）
  projects/plugin.json     网站项目托管（自带 UI：Node/Python/Java/Go/静态/shell）
  waf/plugin.json          站点防护（自带 UI：nginx 规则/防篡改/木马查杀）
  notify/plugin.json       消息通知（自带 UI：SMTP/Telegram/钉钉/企业微信/Webhook）
  redis/plugin.json        Redis 管理（自带 UI：指标/键/slowlog/配置/密码/按库清空）
  cloudbackup/plugin.json  云存储备份（自带 UI：rclone 远端与备份任务）
  _shared/                 插件共用运行库（lib.sh）、后端 SDK（ams_api.py）与前端 SDK（ui/ams.js）
  _template/               可复制的参考实现（api.py + run.sh + ui/index.html）
  _template/plugin.json    模板（下划线开头的目录被跳过）
```

`install.sh` 会把 `plugins/*/plugin.json` 铺到 `$PREFIX/plugins/<id>/`。
新增插件：在仓库 `plugins/<id>/` 放入清单与脚本（或把脚本放到 `$PREFIX/plugins/<id>/`），
刷新面板管理页即可看到它出现在「插件市场」。

---

## 2. plugin.json 字段

| 字段 | 必填 | 说明 |
|---|---|---|
| `id` | 是 | 唯一 ID，也是卸载确认词与 API 参数 |
| `name` | 是 | 显示名 |
| `version` | 否 | 显示版本 |
| `category` | 否 | 分组，如 `network` / `storage` / `other` |
| `description` | 否 | 一句话说明 |
| `requires` | 否 | 依赖插件 ID 列表：**安装前强校验**，缺任一依赖直接 400 并禁用安装按钮 |
| `conflicts` | 否 | 互斥插件 ID 列表：**安装前强校验**，任一已安装则拒绝 |
| `capabilities` | 否 | 能力清单（字符串或 `{label,hint}`）：安装确认框、插件卡片、市场均展示 |
| `provides` | 否 | 提供的能力名（文档 / 市场展示） |
| `probe` | 是 | 状态探测规则，见 §3 |
| `panel` | 否 | 注册的菜单页签，见 §4 |
| `install` | 否 | 安装入口；缺省表示不能由面板安装 |
| `actions` | 否 | `start` / `stop` / `restart` / `uninstall`，见 §5 |
| `logs` | 否 | 可在面板查看的日志，见 §6 |
| `stats` | 否 | 插件卡片上的状态行：`{"cmd": [[...]]}`，见 §6.1 |
| `api` | 否 | 插件自带接口端点，见 [plugin-dev.md §8.1](plugin-dev.md) |
| `settings` | 否 | 装后参数：`file` + `form` + `reload`，见 §5.4 |

### 占位符

清单里的路径/命令字符串支持以下占位符，面板在读取时展开：

| 占位符 | 值 |
|---|---|
| `{{prefix}}` | 安装前缀（默认 `/opt/ams`） |
| `{{ams}}` | `$PREFIX/bin/ams` |
| `{{ags_home}}` | 节点数据目录（默认 `~/agsbx`） |
| `{{et_home}}` | EasyTier 目录（默认 `$PREFIX/easytier`） |
| `{{conf}}` | `nodes.env` |
| `{{confdir}}` | 配置目录（默认 `/etc/ams`） |

---

## 3. probe（状态探测）

```json
"probe": {"kind": "nodes"}
```

`kind` 可选：

| kind | 含义 |
|---|---|
| `nodes` | 复用内置节点探测（协议/端口/Xray、Sing-box 进程） |
| `argo` | 复用 Argo 探测 |
| `warp` | 复用 WARP 探测 |
| `easytier` | 复用 EasyTier 探测 |
| `generic` | 通用探测，用下面的字段自行判断 |

通用探测字段（全部可选，任一命中即视为已安装）：

```json
"probe": {
  "kind": "generic",
  "services": ["xr", "sb"],          // 已注册服务名，有进程即视为运行中
  "files": ["{{prefix}}/example/bin"], // 文件/目录存在
  "config_keys": ["AMS_EXAMPLE"],    // nodes.env 中该键非空
  "grep": [{"path": "{{ags_home}}/xr.json", "pattern": "warp"}] // 文件包含文本
}
```

运行中判断：声明了 `services` 时看是否有进程；否则 `installed` 即 `running`。

---

## 4. panel（菜单）

```json
"panel": {"tabs": [{"id": "nodes", "label": "节点"}]}
"panel": {"tabs": [{"id": "file", "label": "文件", "ui": "ui/index.html"}]}
```

- 面板顶栏的页签 `id` 若被某个已安装插件的 `tabs` 声明，就显示该页签；否则隐藏。
- **内置页签**（不带 `ui`）：渲染器在 `panel/ui.py` 里，目前是 `nodes`（节点）、`relay`（EasyTier）。
  第三方插件不要用这种。
- **插件自带 UI**（带 `ui`）：面板用同源 iframe 加载 `GET /plugin-ui/<id>/<ui>`，
  页签与 iframe 由前端按 `panel_tabs` 动态生成（懒加载，点开才请求）。
  规范见 [插件自带 UI 规范](plugin-ui.md)。
- 未安装的插件不显示任何页签，安装入口统一在「插件」页的卡片按钮上。

---

## 5. install / actions（可执行动作）

### 5.1 安装入口：声明表单，面板统一渲染

> 内核来源（官方上游 / 自定义 / 离线，**仅公开仓库**）见 `docs/sources.md`，插件只需在 `install.sources` 里声明允许的源。

面板没有固定的「部署」页。未安装插件的卡片点「安装」会打开**通用安装向导**，
表单完全由 `install.form` 描述，渲染、校验、提交都是同一套代码——这就是安装表单的复用。

```json
"install": {
  "kind": "apply",
  "form": [
    {"key": "protocols", "type": "protocols", "label": "节点协议", "required": true},
    {"key": "uuid", "type": "uuid", "label": "UUID", "placeholder": "留空自动生成"},
    {"key": "argo", "type": "select", "label": "Argo 隧道", "default": "",
     "options": [{"value": "", "label": "关闭"}, {"value": "vmpt", "label": "Vmess-ws"}]}
  ]
}
```

复用其他插件的表单（避免重复维护）：

```json
"install": {"kind": "apply", "form_ref": "nodes", "preset": {"argo": "vmpt"},
            "hint": "复用节点安装表单，默认选中 Vmess-ws 隧道"}
```

`preset` 会作为表单初值，用户在向导里仍可修改。

#### 字段类型

| type | 渲染 | 校验 |
|---|---|---|
| `text` | 单行输入 | `required` / `pattern` / 长度 ≤512 |
| `password` | 密码框 | 同上 + 字符集限制 |
| `number` | 数字输入 | `min` / `max`（默认 1–65535） |
| `select` | 下拉 | 值必须在 `options` 内 |
| `checkbox` | 复选框 | 布尔 |
| `protocols` | 协议勾选 + 端口 | 复用 `lib/protocols.tsv`，交给 `ams deploy` 校验 |

#### 级联显示（show_if）

任何字段都可加 `show_if`，面板用**同一个** `renderForm()` 渲染（设置页的内核源表单也是这套），
切换下拉时只显示相关字段：

```json
{"key": "argo", "type": "select", "label": "Argo 隧道", "default": "",
 "options": [{"value": "", "label": "关闭"}, {"value": "vmpt", "label": "Vmess-ws"}]},
{"key": "argo_domain", "type": "text", "label": "固定隧道域名",
 "show_if": {"key": "argo", "not_in": [""]}},
{"key": "argo_token", "type": "password", "label": "隧道 Token",
 "show_if": {"key": "argo", "not_in": [""]}}
```

条件写法：`{"key": "<其它字段>", "in": [...]}` / `"not_in": [...]` / `"equals": "值"`。
隐藏字段仍保留已填的值（不会被清空），后端按字段名校验。

#### 后端如何执行

| `kind` | 行为 |
|---|---|
| `deploy` | 表单值转成 `ams deploy` 的 payload，走统一 job（日志在向导页轮询） |
| `easytier` | 取 `et_port` 调 EasyTier 安装流程，返回 relay job |
| `cmd` | 表单值替换到 `install.cmd` 的 `{{key}}`，逐个 argv 执行，不拼接 shell |

已安装的插件拒绝再次安装；`cmd` 的表单值只作为独立 argv 传入，且限制在 `[A-Za-z0-9._:/=+@-]`。

`cmd` 类插件约定把参数写成 `P_<KEY>={{key}}`，空值也不会丢位置；脚本里用
`plugins/_shared/lib.sh` 的 `kv_parse "$@"` + `kv <key> <默认值>` 读取，再 `env_save` 落到
`/etc/ams/plugins/<id>.env`（600）。该 env 文件同时是默认的 `probe.files`，装完即视为已安装。

#### 依赖与能力（强校验）

```json
"requires": ["nodes"],
"conflicts": ["easytier"],
"capabilities": ["WARP 出站", "降低落地风控"]
```

- `requires` / `conflicts` 在**安装前**校验：缺依赖或冲突已装时，`POST /api/plugin/install`
  直接 400，卡片上的安装按钮置灰并显示原因（`blocked` 字段），不是提示文案。
- `capabilities` 会出现在插件卡片、安装向导顶部和确认框里，安装前即可看到会得到什么能力。

### 5.4 settings（装后改参数）

```json
"settings": {
  "file": "{{confdir}}/plugins/bbr.env",
  "hint": "保存后立即 sysctl --system 生效",
  "form": [
    {"key": "cong", "type": "select", "label": "拥塞控制", "default": "bbr",
     "options": [{"value": "bbr", "label": "bbr"}, {"value": "cubic", "label": "cubic"}]},
    {"key": "secret", "type": "password", "label": "密钥（留空不修改）"}
  ],
  "reload": [["{{prefix}}/plugins/bbr/run.sh", "apply"]]
}
```

- 字段类型、校验、`show_if` 与安装表单**完全一致**（同一个 `renderForm()`）。
- 值以 `P_<KEY>` 写入 `settings.file`（原子写、600）；`password` 类型不回显，留空表示不修改。
- 保存后按 `reload` 的固定 argv 重载一次；输出里出现的密码值会被替换成 `****`。
- 插件卡片出现「参数」按钮的充要条件：已安装且声明了 `settings.form`。

### 5.2 动作

值可以是：

- **单条命令**：字符串数组 `["{{ams}}", "start", "xr"]`
- **多条命令**：数组的数组 `[["{{ams}}","start","xr"],["{{ams}}","start","sb"]]`
- **带确认的对象**：`{"cmd": [...], "confirm": "nodes", "label": "卸载节点"}`

只支持 `start` / `stop` / `restart` / `uninstall`，其余一律拒绝。
面板直接用 `execve` 执行展开后的 argv 数组，**不经过 shell**，不拼接用户输入。

### 5.3 安全约定

- `uninstall` 若声明了 `confirm`，面板前端会要求操作者输入**插件 ID** 作为确认词，后端再次校验。
- 已安装状态才允许执行 `actions`；未安装直接 400。
- 卸载类动作一律走 `ams` 的 `--yes` 子命令（`rm nodes|argo|warp|et`）。
- 插件清单即信任边界：清单里声明的命令会以面板进程身份（通常 root）执行，只放可信插件。

---

## 6. logs

```json
"logs": [
  {"label": "core.log", "path": "{{et_home}}/logs/core.log"},
  {"label": "argo.log", "path": "{{ags_home}}/argo.log"}
]
```

面板 `/api/plugin/logs?id=<pid>&i=<index>&lines=<n>` 读取日志尾部。
路径先 `realpath`，再校验必须落在 `/var/log/ams`、`/etc/ams` 或 `$PREFIX` 之内，越界直接拒绝。

### 6.1 stats（插件卡状态行）

```json
"stats": {"cmd": ["{{prefix}}/plugins/ddns/run.sh", "status"]}
```

已安装插件才会执行；面板把 stdout/stderr 去掉空行后取前 8 行，显示在插件卡片的能力标签上方。
用途：定时类插件（备份/DDNS/证书/封禁/自检/流量）把「上次结果」直接摆在卡片上，不用翻日志。
执行超时 4s，命令来自插件清单，与 `actions` 同一信任级别。

---

## 7. API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/plugins` | 全部插件（已安装 + 市场）及状态 |
| POST | `/api/plugin` | `{"name":"<id>","action":"install\|start\|stop\|restart\|uninstall","confirm":"<id>"}` |
| GET | `/api/plugin/logs?id=&i=&lines=` | 插件日志尾部 |
| GET | `/api/plugin/stats?id=<id>` | 插件卡状态行（`stats.cmd` 输出，未安装/未声明 400） |
| GET | `/api/plugin/settings?id=<id>` | 插件参数 schema + 当前值（密码不回显） |
| POST | `/api/plugin/settings` | `{"name":"<id>","values":{"<key>":"<value>"}}`，保存并按 `reload` 重载 |

兼容别名：`/api/components`、`/api/component`（旧版组件接口）。

---

## 8. 插件市场（本地）

面板不联网拉索引。市场就是 `$PREFIX/plugins/` 目录本身：

- 仓库内置 30 个插件，`install.sh` 会把整个 `plugins/` 目录拷到 `$PREFIX/plugins/`；
- 未安装的插件自动列在「插件市场」区域，点「安装」走通用向导；
- 自己写插件只要把目录放进去（`plugins/<id>/plugin.json` + 可选 `run.sh`），刷新页面即可出现；
- 卸载只清服务/配置，不删插件目录，随时可重装。

手工放进服务器的两种方式：

```bash
# 方式一：随仓库安装（推荐）
git clone https://github.com/zhangsen0/ams-server-services.git
cd ams-server-services && bash install.sh --yes

# 方式二：只补一个插件
scp -r my-plugin/ root@host:/opt/ams/plugins/my-plugin/
chmod 0755 /opt/ams/plugins/my-plugin/*.sh
# 面板「插件」页刷新即可看到
```

### 8.1 十六个带 UI 的内置功能插件

| 插件 | 页签 | 后端 | 说明 |
|---|---|---|---|
| `file` | 文件 | `plugins/file/api.py` | 目录浏览/编辑/上传下载/打包解压/chmod/搜索；根目录由 `P_ROOT` 限定，默认 `/`。**删除默认进回收站**（可恢复/彻底删/清空，`P_TRASH=no` 或 `permanent:true` 才真删） |
| `cron` | 计划任务 | `plugins/cron/api.py` | 真源 `/etc/ams/plugins/cron.json`，crontab 是投影；只替换 `# ams:<8位id>\|` 标记行 |
| `monitor` | 监控 | `plugins/monitor/api.py` | 纯 `/proc` 解析，无 psutil；`tick.sh` 定时采样到 `/var/log/ams/monitor.jsonl` |
| `docker` | Docker | `plugins/docker/api.py` | 直连 Engine API（unix/tcp/https），零依赖；18 个端点，默认只读 + 受控写；`P_HOST` 可指向远端 daemon |
| `site` | 网站 | `plugins/site/api.py` | nginx 站点：PHP/静态/反代(含 WS)/跳转，7 种伪静态模板，`nginx -t` 失败自动回滚，LE/自传证书，按站点切分日志 |
| `db` | 数据库 | `plugins/db/api.py` | MySQL/MariaDB：库与用户管理、导入导出、受控 SQL（默认关闭）。密码走临时 `--defaults-file`，**不进 argv、不进日志** |
| `php` | PHP | `plugins/php/api.py` | 多版本探测、fpm 启停、`conf.d/99-ams.ini` 白名单改配置、扩展 apt 安装、进程池与日志 |
| `terminal` | 终端 | `plugins/terminal/daemon.py` + `api.py` | 真 pty（`pty.fork` + bash），单线程 select，unix socket 0600，**默认关闭**，最多 3 会话、30 分钟空闲回收 |
| `store` | 软件商店 | `plugins/store/api.py` | 10 个系统组件一键 apt 安装 + 插件包（`.tar.gz`）上传/结构校验/安装/卸载（卸载进 trash 可恢复） |
| `ftp` | FTP | `plugins/ftp/api.py` | pure-ftpd 虚拟用户（`pure-pw`）：增删用户、改密码、家目录、带宽/磁盘配额、TLS 三档；密码走 stdin，不进 argv |
| `projects` | 项目 | `plugins/projects/api.py` | Node/Python/Java/Go/静态/shell 六类托管：运行时 apt 装、端口与启动命令、systemd（无 systemd 退化 nohup）、env 校验 |
| `waf` | 防护 | `plugins/waf/api.py` | 按站点生成 nginx 规则（IP 黑白名单+CIDR、UA/URL/方法、CC、上传体积），`nginx -t` 失败回滚；文件防篡改 sha256 基线；木马查杀 |
| `notify` | 通知 | `plugins/notify/api.py` | SMTP(SSL/STARTTLS)、Telegram、钉钉(HMAC 加签)、企业微信、Webhook；渠道 600、字段打码、历史 200 条 |
| `redis` | Redis | `plugins/redis/api.py` | INFO 指标、SCAN 分页、按类型读值 / string 写值、slowlog、5 键白名单改配置、改密码、按库 flush（确认词=库号） |
| `cloudbackup` | 云备份 | `plugins/cloudbackup/api.py` | rclone 封装：9 类后端、远端浏览、copy/sync/move 任务与运行历史；`rclone.conf` 600；只做 copy/sync/move |
| `moontvplus` | MoonTVPlus | `plugins/moontvplus/api.py` | 业务型插件（非宿主组件）：`moontv-core` + Kvrocks/Redis/Upstash，独占网络 `moontv-net`；9 个端点（status/config/deploy/upgrade/svc/logs/save_config/probe_http/uninstall）。Docker 访问复用 `plugins/_shared/docker_client.py` 的 `Dockerd` |

共同点：**没有常驻进程**（`terminal` 的 daemon 只在打开终端时存在，关掉即退），
面板只在请求时起一次 python（RSS ≈ 10–30MB，毫秒级退出）。分片上传/下载把单次请求体压在 1MB 以内。
新插件的后端一律用 `plugins/_shared/ams_api.py`（`Ams` 类：配置/协议/校验/执行/文件/缓存/展示）；
要动容器的插件再 import `plugins/_shared/docker_client.py`（`Dockerd`：`call/call_json/daemon` + `demux` 多路复用）
而不是自己拼 HTTP —— 常量 `DEFAULT_HOST/READ_MAX/PULL_MAX/SECRET_HINT` 一起去那里拿；
前端用 `plugins/_shared/ui/ams.js`（`table/form/modal/confirm/poll`），
契约见 [插件架构](plugin-arch.md)，可复制实现见 `plugins/_template/`。

与宝塔面板的功能对照见 [宝塔功能对照](baota-parity.md)——1.17.0 起已无「做不了」的功能，
重组件只是把代价（磁盘/内存）写在安装确认框里。

插件开发（目录结构、字段全表、运行时库、调试与验收步骤）见
[插件开发手册](plugin-dev.md)；自带 UI 见 [插件自带 UI 规范](plugin-ui.md)。

---

## 9. 最小示例

```json
{
  "id": "example",
  "name": "示例插件",
  "version": "0.1.0",
  "probe": {"kind": "generic", "files": ["{{prefix}}/example/bin"], "config_keys": ["AMS_EXAMPLE"]},
  "install": {"cmd": [["{{prefix}}/example/install.sh"]]},
  "actions": {
    "start": [["{{prefix}}/example/ctl", "start"]],
    "stop": [["{{prefix}}/example/ctl", "stop"]],
    "uninstall": {"cmd": [["{{prefix}}/example/ctl", "uninstall", "--yes"]], "confirm": "example"}
  },
  "logs": [{"label": "example.log", "path": "/var/log/ams/example.log"}]
}
```

---

## 10. 内存与依赖策略（1.16.0 起）

- **只提示，不拦截**：插件不再用 `need_mem` 硬卡安装。代价写进 `capabilities` 与
  后端返回的 `warn` 字段（`Ams.mem_hint(mb, name)`），由用户自己权衡。
- 安装任何重组件（MariaDB / PHP / dockerd）前，界面上必须先显示：装什么包、占多少磁盘、建议多少内存。
- 仍不建议在 128M 机器上跑数据库/容器；但那由内存说话，不由面板替用户决定。
- 不要在插件里常驻 Python 类进程；面板不加载插件代码，只读 JSON。
- 插件动作执行超时 180 秒，输出汇总到「操作输出」，不落额外状态文件。
- 插件探测只做文件 `stat` / 进程匹配 / 读小文件，避免每次刷新都跑重命令。
- 依赖可以自由引入（apt / 系统二进制 / pip），但必须可降级：缺依赖时报一条人话错误，
  而不是抛 traceback（各插件的 `which`/`have` 分支即为此）。
- 「提示」的三种落地方式（1.17.0 全部在用）：
  1. `capabilities` 里写 `{"label": "...", "hint": "装 pure-ftpd，磁盘 ≈3MB，常驻 2–5MB"}` ——安装确认框直接显示；
  2. 后端返回 `warn` 字段（`Ams.mem_hint(mb, name)`，按 `mem_avail_mb()` 判断）——装完在输出里提一句；
  3. 安装表单字段的 `hint` ——填参数时就看见代价。

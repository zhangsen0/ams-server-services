# 插件规范（AMS 1.4.1+）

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
```

- 面板顶栏的页签 `id` 若被某个已安装插件的 `tabs` 声明，就显示该页签；否则隐藏。
- 目前可用的页签 `id` 与渲染器是**内置**的：`nodes`（节点）、`deploy`（部署，固定显示）、
  `relay`（EasyTier 页）。第三方插件可声明已有 `id` 以复用页面，或只做「插件」页里的卡片。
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
| `protocols` | 协议勾选 + 端口 | 复用 `lib/protocols.tsv`，交给 `ams apply` 校验 |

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
| `apply` | 表单值转成 `ams apply` 的 payload，走统一 job（日志在向导页轮询） |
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
- 卸载类动作一律走 `ams` 的 `--yes` 子命令（`nodes-remove` / `argo-remove` / `warp-remove` / `easytier-remove`）。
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

---

## 7. API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/plugins` | 全部插件（已安装 + 市场）及状态 |
| POST | `/api/plugin` | `{"name":"<id>","action":"install\|start\|stop\|restart\|uninstall","confirm":"<id>"}` |
| GET | `/api/plugin/logs?id=&i=&lines=` | 插件日志尾部 |
| GET | `/api/plugin/settings?id=<id>` | 插件参数 schema + 当前值（密码不回显） |
| POST | `/api/plugin/settings` | `{"name":"<id>","values":{"<key>":"<value>"}}`，保存并按 `reload` 重载 |
| GET | `/api/market[?refresh=1]` | 合并多索引源后的市场列表（按 `arch` / `min_panel` 过滤） |
| POST | `/api/market/install` | `{"name":"<id>"}` 下载 → 校验 sha256 → 解包到 `$PREFIX/plugins/<id>` |

兼容别名：`/api/components`、`/api/component`（旧版组件接口）。

---

## 8. 插件市场

两个层次：

1. **本地市场**：扫描 `$PREFIX/plugins/`，未安装的插件自动列在「插件市场」区域，点安装走通用向导。
2. **在线市场**：`PLUGIN_INDEX_URLS`（逗号/空格分隔，可多个源）指向 `index.json`，
   面板合并去重后按 `arch` 与 `min_panel` 过滤；同一 id 以先出现的源为准。

索引格式（`tools/gen-market.sh` 生成）：

```json
{
  "schema": 1,
  "plugins": [
    {
      "id": "bbr",
      "name": "内核网络调优",
      "version": "1.0.0",
      "category": "system",
      "description": "开启 BBR 与 fq 队列",
      "capabilities": ["BBR 拥塞控制"],
      "requires": [],
      "conflicts": [],
      "arch": ["any"],
      "min_panel": "1.7.0",
      "url": "plugins/bbr-1.0.0.tar.gz",
      "sha256": "…64 位十六进制…",
      "size": 1699
    }
  ]
}
```

安装流程与约束：

- 只接受 `http(s)` 包地址；https 索引下拒绝明文 http 包。
- **必须**有 `sha256`，下载后逐字节校验，不匹配直接 400，不解包。
- 解包前检查成员路径（拒绝绝对路径与 `..`）、只允许普通文件/目录。
- 包内 `plugin.json` 的 `id` 必须与索引条目一致。
- 不执行未校验的第三方脚本；装完只出现在插件列表里，仍需手动点安装并确认能力。
- `arch` 缺省为 `any`；`x86_64` / `aarch64` 分别匹配 `amd64` / `arm64`。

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

## 10. 小内存约束

- 不要在插件里常驻 Python/Panel 类进程；面板不加载插件代码，只读 JSON。
- 插件动作执行超时 180 秒，输出汇总到「操作输出」，不落额外状态文件。
- 插件探测只做文件 `stat` / 进程匹配 / 读小文件，避免每次刷新都跑重命令。

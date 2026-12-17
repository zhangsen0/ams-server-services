# 内核源（可插拔）

面板与安装器都**不写死**内核下载地址。二进制来源称为「内核源」，共三类：

| 源 | 含义 | 联网 | 配置键 |
|---|---|---|---|
| `upstream` | 官方上游（argosbx / EasyTier 的 GitHub） | 是 | 无（默认） |
| `custom` | 自定义源（任意**公开** HTTP 目录） | 是 | `AMS_SOURCE_CUSTOM_BASE` |
| `offline` | 离线目录（只读本机） | 否 | `AMS_SOURCE_OFFLINE_DIR` |

> **只支持公开仓库/目录**：面板与 `ams` 不带任何鉴权，下载一律普通 `curl -L`。
> 私有 release 请先转存成公开地址（或 fork 一个公开镜像仓库），再配到 `custom`。

配置文件：`/etc/ams/sources.env`（600）：

```sh
AMS_SOURCE_DEFAULT='custom'          # 默认源：upstream | custom | offline
AMS_SOURCE_CUSTOM_BASE='https://example.com/bins'
AMS_SOURCE_OFFLINE_DIR='/opt/ams/vendor/bin'
```

装完就有的默认值：`AMS_SOURCE_CUSTOM_BASE` = 官方公开镜像
`https://github.com/zhangsen0/ams-server-services/releases/download/bins-v1`。

## 面板里的表单（schema 驱动 + 级联）

「设置 → 内核源」不是写死的 HTML，而是 `panel.py` 里的 `SOURCES_FORM` 数组，经 `GET /api/sources` 返回给前端，
由通用渲染器 `renderForm()` 画出来——和插件安装向导共用同一个渲染器。

```json
[
  {"key": "default", "type": "select", "label": "默认源", "default": "upstream",
   "options": [{"value": "upstream", "label": "官方上游（GitHub）"},
               {"value": "custom", "label": "自定义源（公开 HTTP 目录）"},
               {"value": "offline", "label": "离线（本机目录）"}]},
  {"key": "custom", "type": "text", "label": "自定义源地址",
   "placeholder": "https://example.com/bins",
   "show_if": {"key": "default", "in": ["custom"]}},
  {"key": "offline", "type": "text", "label": "离线目录",
   "placeholder": "/opt/ams/vendor/bin",
   "show_if": {"key": "default", "in": ["offline"]}}
]
```

- `show_if` 支持 `in` / `not_in` / `equals` 三种条件，切换下拉时只显示相关输入框（级联）。
- 表单字段类型：`text` / `password` / `number` / `select` / `protocols`（协议复选，自定义渲染）。
- 保存时后端只认 `default` / `custom` / `offline` 三个键，多余字段（例如旧版的 `self` / `token`）直接 400。

## 插件如何声明

插件清单里声明可选源，面板安装向导会自动多出一个「内核源」下拉（前端零改动）：

```json
"install": {
  "kind": "apply",
  "sources": ["upstream", "custom", "offline"]
}
```

数组第一项为优先，实际默认值取 `AMS_SOURCE_DEFAULT`（若在该数组内）。未配置地址的源在下拉里显示「（未配置）」，
选中会直接报错，不会偷偷回退到上游。

## 文件命名

见 `lib/binaries.tsv`：`id / section / relpath / arch / mirror_name / sha256`。

| 文件 | 用途 |
|---|---|
| `xray-amd64` / `xray-arm64` | Xray 内核 |
| `sing-box-amd64` / `sing-box-arm64` | Sing-box 内核 |
| `cloudflared-linux-amd64` / `cloudflared-linux-arm64` | Argo 隧道 |
| `easytier-linux-x86_64.zip` / `easytier-linux-aarch64.zip` | EasyTier（解包取 core+cli） |

镜像里已经填好 sha256（`lib/binaries.tsv`），来源基准：xray / sing-box / cloudflared 2026-12-17 上游快照，EasyTier v2.6.4。
`custom` / `offline` 指向「整份上游资产转存」时文件名与上游一致（`xray-amd64`、`cloudflared-linux-amd64`…），
EasyTier 例外：先找稳定名 `easytier-linux-<arch>.zip`，找不到再退回 `easytier-linux-<arch>-<TAG>.zip`。

`sha256` 列填了就强制校验；留空时支持同目录 `xxx.sha256`（首列哈希）。两者都没有会告警但继续，便于自定义源先跑通。

## 命令行

```bash
ams bins list                                  # 看每个二进制是否就位
ams bins stage --source offline --require xray # 从离线目录放 xray（其它不动）
ams apply --protocols vlpt --source custom     # 指定源部署
install.sh --auto --source offline             # 安装期全离线
install.sh --source-custom https://example.com/bins
```

`apply` 会按所选协议的引擎只 stage 真正需要的二进制（xray / sing-box，选 Argo 才要 cloudflared），缺文件直接失败，不会回退联网。

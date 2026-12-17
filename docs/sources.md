# 内核源（可插拔）

面板与安装器都**不写死**内核下载地址。二进制来源称为「内核源」，共四类，可在安装向导里按插件选择：

| 源 | 含义 | 联网 | 配置键 |
|---|---|---|---|
| `upstream` | 官方上游（argosbx / EasyTier 的 GitHub） | 是 | 无（默认） |
| `self` | 自建源（自己的 release / 镜像） | 是 | `AMS_SOURCE_SELF_BASE` |
| `custom` | 自定义源（任意 HTTP 目录） | 是 | `AMS_SOURCE_CUSTOM_BASE` |
| `offline` | 离线目录（只读本机） | 否 | `AMS_SOURCE_OFFLINE_DIR` |

配置文件：`/etc/ams/sources.env`（600），键示例：

```sh
AMS_SOURCE_DEFAULT='custom'          # 默认源
AMS_SOURCE_SELF_BASE='https://github.com/<你>/<repo>/releases/download/bins-v1'
AMS_SOURCE_CUSTOM_BASE='https://example.com/bins'
AMS_SOURCE_OFFLINE_DIR='/opt/ams/vendor/bin'
AMS_SOURCE_TOKEN='...'               # 仅私有 release 需要；只对 github.com 域名生效
```

装完就有的默认值：`AMS_SOURCE_CUSTOM_BASE` = 官方自建镜像
`https://github.com/zhangsen0/ams-server-services/releases/download/bins-v1`
（**公开 release，可直接下载，不需要 Token**）。面板：设置 → 内核源，可直接改这四项 + Token（Token 只写不回显，填 `-` 清除）。

## 私有 release 的下载方式（仅私有仓库需要）

公开 release 走普通 `curl -L` 即可。私有仓库的 `https://github.com/<o>/<r>/releases/download/<tag>/<file>` 即使带 `Authorization` 也返回 **404**。
`lib/gh_fetch.sh` 会把这类地址自动改写为：

1. `GET https://api.github.com/repos/<o>/<r>/releases/tags/<tag>` 取 asset id（结果缓存在 `$TMPDIR`）
2. `GET https://api.github.com/repos/<o>/<r>/releases/assets/<id>`，头部 `Accept: application/octet-stream`

只在 `AMS_SOURCE_TOKEN` 非空时启用；返回码 `2` 表示不适用（走普通 curl），其他失败一律报错，**不回退上游**。
bin/ams 的 `fetch_url` 与 EasyTier 的 `et_curl` 都复用它。

## 插件如何声明

插件清单里声明可选源，面板安装向导会自动多出一个「内核源」下拉（前端零改动）：

```json
"install": {
  "kind": "apply",
  "sources": ["upstream", "self", "custom", "offline"]
}
```

数组第一项为优先，实际默认值取 `AMS_SOURCE_DEFAULT`（若在该数组内）。未配置地址的源在下拉里显示「（未配置）」，选中会直接报错，不会偷偷回退到上游。

## 文件命名（self / custom / offline）

见 `lib/binaries.tsv`：`id / section / relpath / arch / mirror_name / sha256`。

| 文件 | 用途 |
|---|---|
| `xray-amd64` / `xray-arm64` | Xray 内核 |
| `sing-box-amd64` / `sing-box-arm64` | Sing-box 内核 |
| `cloudflared-amd64` / `cloudflared-arm64` | Argo 隧道 |
| `easytier-linux-x86_64.zip` / `easytier-linux-aarch64.zip` | EasyTier（解包取 core+cli） |

镜像里已经填好 sha256（`lib/binaries.tsv`），来源基准：xray / sing-box / cloudflared 2026-12-17 上游快照，EasyTier v2.6.4。
`self` / `custom` 指向「整份上游资产转存」时文件名与上游一致（`xray-amd64`、`cloudflared-linux-amd64`…），
EasyTier 例外：先找稳定名 `easytier-linux-<arch>.zip`，找不到再退回 `easytier-linux-<arch>-<TAG>.zip`。

`sha256` 列填了就强制校验；留空时支持同目录 `xxx.sha256`（首列哈希）。两者都没有会告警但继续，便于自建源先跑通。

## 命令行

```bash
ams bins list                                  # 看每个二进制是否就位
ams bins stage --source offline --require xray # 从离线目录放 xray（其它不动）
ams apply --protocols vlpt --source custom     # 指定源部署
install.sh --auto --source offline             # 安装期全离线
install.sh --source-custom https://... --source-token ghp_xxx
```

`apply` 会按所选协议的引擎只 stage 真正需要的二进制（xray / sing-box，选 Argo 才要 cloudflared），缺文件直接失败，不会回退联网。

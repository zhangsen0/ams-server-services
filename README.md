# ams-server-services · 小内存服务器管理面板

面向 **128M 内存** 小 VPS / NAT 小鸡的节点服务器方案：原生 **Xray + Sing-box** 双内核，加一个**只做服务器管理**的轻量面板；节点、Argo、WARP、EasyTier 全部是**可插拔插件**，内核二进制来自**可选、可自定义、可离线**的「内核源」（只支持公开仓库）。

不装宝塔、不装 gost、不跑 watchdog。Docker 与数据库从 1.16.0 起**可以管**（`docker` / `db` 插件），
但默认一样都不装——把内存留给内核，重组件按需再上。

```text
实测 RSS（Debian 12 精简容器）：面板 20MB + Xray 28MB + Sing-box 45MB
128M 小鸡建议只开 2 个协议（vlpt + hypt ≈ 93MB）
```

**1.14.0 起支持「插件自带 UI」**：文件管理、计划任务、系统监控、Docker 管理四个功能插件带完整前端页面，
面板用同源 iframe 加载（`/plugin-ui/<id>/<path>`），`panel.py` 零改动。

**1.15.0 起 Docker 管理也插件化**：`docker` 插件直连 Docker Engine HTTP API（unix socket / tcp / https），
**不装 docker CLI、不装 dockerd**——所以既能管本机的 daemon，也能让 128M 的小面板去管隔壁大机器的 daemon
（`P_HOST=tcp://10.0.0.5:2375`）。覆盖容器/镜像/网络/卷/存储五类资源、按 compose 项目批量启停、
日志与实时 stats、可选的受控 `exec`。宝塔式功能覆盖情况见 [宝塔功能对照](docs/baota-parity.md)。

**1.16.0 起对齐宝塔全部主要功能**：新增五个功能插件——`site`（nginx 站点/反代/伪静态/SSL）、
`db`（MySQL/MariaDB）、`php`（PHP-FPM 运行时）、`terminal`（真 pty Web 终端）、`store`（软件商店 + 插件包）。
同时抽出公共后端 SDK `plugins/_shared/ams_api.py` 与前端组件 `plugins/_shared/ui/ams.js`，
并把 `panel/panel.py` 从 2739 行拆成 4 个模块（剩 727 行）。

**1.17.0 起，宝塔那边已经没有「不做」的功能了**：新增六个功能插件——`ftp`（pure-ftpd 虚拟用户）、
`projects`（Node/Python/Java/Go/静态/shell 托管）、`waf`（站点防护 + 防篡改 + 木马查杀）、
`notify`（SMTP/Telegram/钉钉/企业微信/Webhook）、`redis`（指标/键/slowlog/配置/密码/按库清空）、
`cloudbackup`（rclone 远端与备份任务）；`file` 增加**回收站**（删除默认可恢复）；
面板增加**二步验证**（TOTP，RFC 6238，防重放 + 10 个恢复码）。

**1.18.0 起加一个业务型插件**：`moontvplus`——MoonTVPlus 影视聚合站（`ghcr.io/mtvpls/moontvplus`），
独占网络 `moontv-net` + `moontv-core` + 存储后端三选一（Kvrocks / Redis / 外部 Upstash），
部署 / 启停 / 改配置重建 / 升级镜像 / 双容器日志 / 卸载（保留数据目录）**全在一个页面里**。
同时把 `docker` 插件的 Engine API 客户端抽成公共库 `plugins/_shared/docker_client.py`，
`docker` 插件后端 1004 → 817 行，新增插件不再复写一套 socket/HTTP/多路复用逻辑。

**内存策略**：不再用 `need_mem` 硬拦安装，「装不下」改成安装确认框里的显式代价提示
（装什么包 / 占多少磁盘 / 建议多少内存），装不装由你决定。详见 [宝塔功能对照](docs/baota-parity.md)。

当前版本 **1.18.0**（以仓库根目录 `VERSION` 为准）。

---

## 目录

- [一、设计原则](#一设计原则)
- [二、快速开始](#二快速开始)
- [三、内核源（可插拔）](#三内核源可插拔)
- [四、插件体系](#四插件体系)
  - [Cloudflare 隧道组网](#cloudflare-隧道组网cf-tunnel)
  - [插件开发手册](docs/plugin-dev.md)
  - [插件自带 UI 规范](docs/plugin-ui.md)
  - [宝塔功能对照](docs/baota-parity.md)
- [五、管理面板](#五管理面板)
- [六、协议与端口](#六协议与端口)
- [七、测试](#七测试)
- [八、常用命令](#八常用命令)
- [九、路径与目录](#九路径与目录)
- [十、内存怎么省的](#十内存怎么省的)
- [十一、安全提醒](#十一安全提醒)
- [十二、升级与卸载](#十二升级与卸载)
- [十三、致谢与许可](#十三致谢与许可)

---

## 一、设计原则

| 角色 | 承担什么 |
|---|---|
| **面板**（`panel/panel.py`） | 纯服务器管理员：概览、系统服务、插件管理、日志、设置。**不含任何业务逻辑** |
| **插件**（`plugins/<id>/plugin.json`） | 节点内核、Argo 隧道、WARP 出站、EasyTier 中继……一切业务能力 |
| **内核源**（`/etc/ams/sources.env`） | 内核二进制从哪来：官方上游 / 自定义 / 离线 |
| **CLI**（`bin/ams`） | 面板与安装器共用的唯一执行层，面板只按固定 argv 调用，不拼 shell |

三条硬约束：

1. **不依赖别人的东西**：内核可走自己的公开镜像或离线目录，默认源只是「官方上游」这个选项。
2. **内存优先**：面板只用标准库、按层拆成 4 个文件（不改依赖）；业务进程按需启停；不常驻插件进程。
3. **不写死**：菜单、服务、日志、安装表单全部由插件清单声明，面板不认识具体插件。

---

## 二、快速开始

```bash
git clone https://github.com/zhangsen0/ams-server-services.git
cd ams-server-services
sudo bash install.sh
```

交互模式只有 4 个问题：节点编号 / 面板端口 / EasyTier 中继 / 确认安装。直接回车 = **只装管理面板**；
Argo 与 WARP 不占用交互，用 `--argo` / `--warp` 显式开启。

全自动（推荐，无交互 + 自动补依赖 + 端口被占自动让位 + 启动自检）：

```bash
bash install.sh --auto --panel-port 26220 --public-host us-lax01.example.com
```

其他常用形态：

```bash
bash install.sh --dry-run --yes                 # 只看摘要，不落盘
bash install.sh --yes --deps-only               # 只补依赖
bash install.sh --yes --all                     # 面板 + 5 个推荐节点
bash install.sh --yes --protocols vlpt,hypt --ports 29401,29400
bash install.sh --yes --reapply                 # 按 /etc/ams/nodes.env 重建节点
bash install.sh --auto --source offline --source-offline /opt/ams/vendor/bin   # 全程不联网
```

要点：

- **依赖全自动**：缺 `curl/python3/openssl/tar/gzip/coreutils/util-linux/procps` 等命令时按缺失项精确补包（apt / apk / dnf / yum），装完复验。
- **`--public-host`**：只在打印地址/订阅时使用。NAT 或端口映射机器必填，否则会打印探测到的出口 IP（往往是错的）。
- **重装幂等**：默认沿用原密码、会话密钥与订阅 Token，且**不重建节点、不改端口**；要重建显式 `--reapply`，要重置凭据显式 `--force`。
- **凭据位置**：面板地址、账号、随机密码打印到终端并写入 `/root/ams-panel.txt`（600）。

装完即可：

```bash
ams status        # 节点 + 服务 + 内存
ams nodes         # 分享链接
ams sub           # 订阅地址
```

---

## 三、内核源（可插拔）

面板与安装器**不写死**任何下载地址。三种源，可全局设默认，也可每个插件单独选：

| 源 | 含义 | 联网 | 配置键 |
|---|---|---|---|
| `upstream` | 官方上游（argosbx / EasyTier 的 GitHub） | 是 | 无 |
| `custom` | 自定义源（任意**公开** HTTP 目录） | 是 | `AMS_SOURCE_CUSTOM_BASE` |
| `offline` | 离线目录（只读本机，零联网） | 否 | `AMS_SOURCE_OFFLINE_DIR` |

也可以直接传 `https://...` 或绝对目录。配置集中在 `/etc/ams/sources.env`（600），面板「设置 → 内核源」可在线修改。
**面板只支持公开仓库**：不带任何鉴权，私有 release 请先转存成公开地址。

内核源表单是 schema 驱动的（`SOURCES_FORM` → `GET /api/sources` → 前端 `renderForm()`），
和插件安装向导共用同一个渲染器；下拉切换时用 `show_if` 级联，只显示当前源需要的输入框。

```bash
ams bins list                                     # 看每个内核二进制是否就位
ams bins stage --source offline --require xray    # 只放真正需要的那个
ams deploy --protocols vlpt --source custom        # 指定源部署
```

- 清单单一真源：`lib/binaries.tsv`（`id / section / relpath / arch / mirror_name / sha256`）。
- `sha256` 填了就**强制校验**；留空时读同目录 `xxx.sha256`；都没有则告警继续。
- `deploy` 按协议引擎只取需要的二进制（选 Argo 才要 cloudflared），缺文件直接失败，**不回退上游**。
- 官方公开镜像：`https://github.com/zhangsen0/ams-server-services/releases/download/bins-v1`
  （xray / sing-box / cloudflared / EasyTier 的 amd64 + arm64，附 `.sha256`）。

> 本仓库及其 release 均为**公开**，`releases/download/...` 直接可下，**不需要 Token**。
> 面板与 `ams` 不实现鉴权下载：私有 release 一律先转存成公开地址（换镜像仓库或自定义目录）。

细节见 [docs/sources.md](docs/sources.md)。

---

## 四、插件体系

插件 = `plugins/<id>/plugin.json`（声明式清单）+ 可选脚本/二进制。面板启动时扫描 `$PREFIX/plugins/*/plugin.json`，**只有装了的插件才出现在顶栏**，卸载后自动消失；面板内存占用与插件数量无关。

内置 37 个插件（`plugins/_template` 是模板、`plugins/_shared` 是共用库，都不当作插件加载）：

| 插件 | 说明 | 常驻 |
|---|---|---|
| `nodes` | 节点内核（Xray / Sing-box，15 种协议） | 按需 |
| `argo` | Cloudflare Argo 隧道（固定域名 + Token） | 有 |
| `warp` | WARP 出站（s / s4 / s6） | 无 |
| `easytier` | EasyTier 中继 / 组网（面板内管理页） | 有 |
| `cf-tunnel` | **Cloudflare 隧道组网**：cloudflared 隧道 + Zero Trust 私网路由，WARP 客户端接入内网 | 有 |
| `bbr` | BBR + fq + 缓冲区调优 | 无 |
| `swap` | 交换文件 | 无 |
| `ddns` | Cloudflare DDNS（A/AAAA 自动更新） | 无 |
| `backup` | 配置定时打包 + 滚动保留 | 无 |
| `sync` | rsync 定时同步 | 无 |
| `fail2ban-lite` | SSH 防爆破（失败统计 + iptables 封禁） | 无 |
| `portfwd` | 内核 NAT 端口转发 | 无 |
| `firewall` | 自实现端口防火墙（iptables 内核接口，不依赖 firewalld/ufw/宝塔）：默认拒绝 + 白名单、一键放行已装插件端口（面板管理页） | 无 |
| `ssh-harden` | SSH 端口 / 密码 / root 策略加固 | 无 |
| `sshtunnel` | 反向 SSH 隧道（无公网 IP 场景） | 有 |
| `healthcheck` | 内存 / 磁盘 / 面板可达性自检 + webhook | 无 |
| `traffic` | 收发流量累计 | 无 |
| `cert` | 自签证书签发与续期 | 无 |
| `logrotate` | 日志轮转 | 无 |
| `timesync` | NTP 时间同步 | 无 |
| `hosts` | /etc/hosts 自定义段 | 无 |
| `file` | **文件管理**（自带 UI）：浏览、在线编辑、分片上传下载、打包解压、chmod、递归搜索 | 无 |
| `cron` | **计划任务**（自带 UI）：crontab 增删改查、启停、立即执行、输出日志 | 无 |
| `monitor` | **系统监控**（自带 UI）：负载/CPU/内存/磁盘/网卡、TOP 进程、监听端口、历史折线 | 无 |
| `docker` | **Docker 管理**（自带 UI）：直连 Engine API（不装 docker CLI / dockerd），容器/镜像/网络/卷/存储、按项目批量启停、日志与 stats、受控 exec、创建容器；可管远端 daemon | 无 |
| `site` | **网站管理**（自带 UI）：nginx 站点 PHP/静态/反代(含 WS)/跳转，7 种伪静态模板，`nginx -t` 失败自动回滚，自传证书 + LE 签发，按站点切分日志 | 无 |
| `db` | **数据库**（自带 UI）：MySQL/MariaDB 库与用户、导入导出、受控 SQL（默认关）；密码只走临时 defaults-file，不进 argv | 目标进程 |
| `php` | **PHP 运行时**（自带 UI）：多版本探测/安装、PHP-FPM 启停、`99-ams.ini` 白名单改配置、扩展安装、进程池与日志 | 目标进程 |
| `terminal` | **Web 终端**（自带 UI）：真 pty + `bash -l`，unix socket 0600，窗口 resize，3 会话 / 30 分钟空闲回收；**默认关闭** | 按需 |
| `store` | **软件商店**（自带 UI）：10 个系统组件一键装 + 插件包上传/结构校验/安装/卸载（卸载进 trash 可恢复） | 无 |
| `ftp` | **FTP 服务**（自带 UI）：pure-ftpd 虚拟用户、家目录锁定、带宽/磁盘配额、TLS 三档；默认控制端口 2121，密码走 stdin 不进 argv | 目标进程 |
| `projects` | **项目托管**（自带 UI）：Node/Python/Java/Go/静态/shell 六类，运行时 apt 装，端口与启动命令托管，systemd（无 systemd 退化 nohup） | 目标进程 |
| `waf` | **站点防护**（自带 UI）：IP 黑白名单/UA/URL/方法/CC/上传体积规则，`nginx -t` 失败回滚；文件防篡改（sha256 基线）、木马查杀 | 无 |
| `notify` | **消息通知**（自带 UI）：SMTP(SSL/STARTTLS)、Telegram、钉钉(加签)、企业微信、Webhook；渠道 600、字段打码、历史 200 条 | 无 |
| `redis` | **Redis 管理**（自带 UI）：INFO 指标、SCAN 分页、按类型读值、string 写值、slowlog、白名单改配置、改密码、按库清空 | 目标进程 |
| `cloudbackup` | **云存储备份**（自带 UI）：rclone 9 类后端、远端浏览、copy/sync/move 任务与运行历史；`rclone.conf` 600；只做 copy/sync/move | 无 |
| `moontvplus` | **MoonTVPlus 影视站**（自带 UI）：`moontv-core` + Kvrocks/Redis/Upstash 存储，部署/启停/改配置重建/升级镜像/双容器日志/卸载；站点建在 `moontv-net`；密码在 env 里打码回显 | 容器 |

清单关键字段：

| 字段 | 作用 |
|---|---|
| `probe` | 判断插件是否已安装（文件 / 配置键 / 节点探测） |
| `panel.tabs` | 注册顶栏页签；带 `ui` 表示插件自带前端页面（iframe 加载） |
| `api` | 插件自带接口：面板只转发 `{id, ep, payload}` 到插件命令（stdin/stdout 都是 JSON） |
| `install` | 安装向导：`kind`（`deploy` / `easytier` / `cmd`）、`form` 表单、`sources` 允许的内核源、`preset` |
| `settings` | 装后参数：`file` + `form` + `reload`，复用同一个表单渲染器 |
| `requires` / `conflicts` | **安装前强校验**：缺依赖或冲突已装直接拒绝（按钮置灰 + 400） |
| `capabilities` | 能力清单（`字符串` 或 `{label,hint}`），安装确认框与卡片上直接展示，**hint 里写代价** |
| `actions` | `start` / `stop` / `restart` / `uninstall`（卸载需输入插件 ID 确认） |
| `logs` | 面板可查看的日志路径 |
| `stats` | 插件卡状态行（`cmd` 输出前 8 行） |
| `services` | 声明该插件拥有的 systemd 服务（服务页与日志下拉据此生成） |

- 面板只执行清单里的**固定 argv**，不拼 shell；日志路径 realpath 后必须落在 `/var/log/ams`、`/etc/ams`、`$PREFIX` 内。
- 安装表单由面板统一渲染（`form` / `form_ref` / `preset`），插件作者不写前端。
- 「插件市场」就是本地 `plugins/` 目录：未安装的内置插件自动列出，点安装走统一向导；自己写的插件放进去即可出现（不联网拉索引）。
- 插件怎么写、怎么调试、怎么验收：见 [插件开发手册](docs/plugin-dev.md)。
- 插件自带页面（iframe、静态路由、`/api/csrf`、分片上传下载）：见 [插件自带 UI 规范](docs/plugin-ui.md)。

接口：`GET /api/plugins`、`POST /api/plugin`、`GET /api/plugin/settings`、`POST /api/plugin/settings`、`GET /api/plugin/logs?id=&i=&lines=`、`GET /api/plugin/stats?id=`、
`GET /api/csrf`、`POST /api/plugin/api`、`GET /plugin-ui/<id>/<path>`。

### Cloudflare 隧道组网（`cf-tunnel`）

它不只是「把端口藏到隧道后面」，装了并配好就能**组网**：

1. 安装时填隧道 Token（Zero Trust → Networks → Tunnels 复制），插件下载官方 `cloudflared` 并常驻隧道；
2. 在「参数」里补账号 ID、API Token（权限 `Zero Trust: Tunnel Routes:Edit`）、隧道 ID 和私网网段（如 `192.168.1.0/24,10.0.0.0/8`）；
3. 保存后插件调用 Cloudflare teamnet routes 接口**自动下发路由**；
4. 任意设备用 WARP 客户端登录同一 Zero Trust 团队，即可直接访问这些私网地址——和 EasyTier 是两条互补的组网路径（一个走 Cloudflare 边缘，一个走 P2P）。

公网域名映射（`domain` + `local`）在 Zero Trust 控制台指向本隧道即可，面板只负责隧道本身与路由下发。

完整规范（占位符、探测类型、表单类型、日志白名单）见 [docs/plugins.md](docs/plugins.md)；从零写一个插件见 [插件开发手册](docs/plugin-dev.md)。

---

## 五、管理面板

默认 `http://<公网IP>:18080/`，账号 `admin`，密码见 `/root/ams-panel.txt`。支持亮色 / 暗色主题（默认亮色，选择存浏览器本地）。

| 页签 | 内容 |
|---|---|
| 概览 | 内存 / 负载 / 磁盘 / 运行时间 / **本机 IP**（公网出口 IP 自动探测，10 分钟缓存；内网地址跳过 docker/cni 网桥），服务与节点状态 |
| 服务 | 只显示**已安装插件声明的服务**（未装插件不占位），PID + RSS + 启停重启 |
| 插件 | 本地插件市场 + 安装向导（表单由清单生成，可看实时日志）+ 装后参数 / 启停 / 卸载 / 日志 |
| 节点 | 仅装 `nodes` 后出现：分享链接、Clash / Sing-box / Base64 订阅、一键复制 |
| 日志 | 只列已安装插件的日志，可切内核与行数 |
| EasyTier | 仅装 `easytier` 后出现：概览 / 对端 / 路由 / 流量 / 端口实测 / 连接 / 接入模板 / 自检 / 进程 / 参数 / 日志；组网配置支持中继 / 自定义组网双模式 + 官方 TOML（支持把 TOML 反向解析回表单） |
| 设置 | 改密码、**内核源（官方上游 / 自定义 / 离线，级联表单）**、**订阅对外地址**、运行信息 |

订阅直接由面板输出，不额外跑 httpd：

```text
<订阅对外地址>/sub/<SUB_TOKEN>/clash.yaml | singbox.json | links.txt | base64.txt
```

订阅对外地址默认取浏览器访问的 scheme + Host；服务器 IP 被墙、或经 Cloudflare 隧道 / 代理域名访问时，在设置页填对外域名（写入 `/etc/ams/panel.env` 的 `AMS_SUB_BASE`，`ams sub` 同样生效），否则客户端拉订阅会连到被封的 IP。

安全基线：HMAC 会话 Cookie + CSRF（所有写操作）+ 登录限速 + CSP + 无 shell 拼接 + 全量 JSON 错误。

只想本机访问：

```bash
bash install.sh --yes --panel-bind 127.0.0.1
ssh -L 18080:127.0.0.1:18080 root@你的服务器
```

精简取舍：面板**不含**文件管理、Web 终端、数据库、计划任务——128M 机器上用 SSH/SFTP 更稳。

详见 [docs/panel.md](docs/panel.md)。

---

## 六、协议与端口

协议真源：`lib/protocols.tsv`（`key / label / engine / port_file / default_port / default / group`）。

| key | 协议 | 默认端口 | 内核 | 默认装 |
|---|---|---|---|---|
| `vlpt` | Vless-tcp-reality-vision | 29401 | Xray | ✅ |
| `vxpt` | Vless-xhttp-enc | 29402 | Xray | ✅ |
| `hypt` | Hysteria2（UDP） | 29400 | Sing-box | ✅ |
| `arpt` | Any-reality | 29403 | Sing-box | ✅ |
| `vmpt` | Vmess-ws | 29404 | Auto | ✅ |
| `xhpt` | Vless-xhttp-reality-enc | 29405 | Xray | |
| `vwpt` | Vless-ws-enc | 29406 | Xray | |
| `xupt` | Vless-xhttp-tls-UDP | 29407 | Xray | |
| `xcpt` | Vless-xhttp-tls-TCP | 29408 | Xray | |
| `tupt` | Tuic | 29409 | Sing-box | |
| `anpt` | AnyTLS | 29410 | Sing-box | |
| `sspt` | Shadowsocks-2022 | 29411 | Sing-box | |
| `nopt` | Naiveproxy | 29413 | Sing-box | |
| `snpt` | Snell-V6 | 29414 | Sing-box | |
| `sopt` | Socks5 | 29412 | Auto | |

```bash
awk -F'\t' '$1!~/^#/{printf "%-6s %-34s %s\n",$1,$2,$5}' lib/protocols.tsv
```

| 组件 | 默认端口 | 改法 |
|---|---|---|
| 管理面板 | 18080 | `--panel-port` |
| EasyTier 中继 | 30168（TCP+UDP） | `--et-port` |

- 所有节点端口都要在服务商 / 防火墙放行；NAT 小鸡必须用商家映射的端口。
- Hysteria2 走 **UDP**；其余默认 TCP。
- Argo 隧道不需要放行入站端口，但会多一个 cloudflared 进程（15–25MB）。
- EasyTier 管理页已并入面板，**不单独监听端口**（数据层 `panel/relay.py`）。

详见 [docs/protocols.md](docs/protocols.md)、[docs/easytier.md](docs/easytier.md)。

---

## 七、测试

改动安装器、`ams`、面板或插件后按这六层跑（前 3 层必跑，后 3 层动了插件/前端时跑）：

```bash
# 1) 语法层
bash -n install.sh bin/ams lib/easytier-install.sh tools/*.sh
python3 -c "import ast;ast.parse(open('panel/panel.py',encoding='utf-8').read())"

# 2) 内核源机制（离线，17 条断言；--live 额外实测真实 release 下载）
bash tools/test-sources.sh
bash tools/test-sources.sh --live

# 3) 面板接口冒烟（临时端口 + 临时 HOME，任何 5xx 即失败）
bash tools/smoke.sh

# 4) 插件清单与脚本（数量、静态检查、status、install dry-run、env 读写）
bash tools/test-plugins.sh

# 5) 基础功能插件的后端接口（file/cron/monitor；cron 用假 crontab，绝不碰真实 crontab）
bash tools/test-plugins-api.sh

# 5b) 其余功能插件的后端接口（全部对着 mock CLI / 临时目录）
for t in docker site db php terminal store ftp projects waf notify redis cloudbackup file; do
    bash tools/test-$t-api.sh
done

# 6) 插件自带 UI 端到端（/plugin-ui 路由、iframe 头、CSRF、1MB 大请求体）
bash tools/test-plugin-ui.sh
```

`tools/test-sources.sh` 覆盖：`--require` 只放所需、已存在不覆盖、sha256 不符拒绝、缺文件报错、清单 sha 优先、
无 sha 告警继续、zip 解包、未配置源不回退上游、未知源（含已删除的 `self`）报错、upstream 跳过、离线目录不存在。

`tools/smoke.sh` 覆盖：`/api/status|settings|sources|services|plugins|nodes|logs|job|relay*|plugin/logs`，
以及内核源读写、600 权限、Token 写入/清除、非法默认源 / 非法协议 / 引号注入必须 400。

`tools/test-plugins-api.sh` 覆盖 `file`（越界读写/目录穿越/受保护路径/分片上传乱序/打包解压到不存在目录/删除默认进回收站/permanent 直删不进）、
`cron`（表达式与名称校验、命令换行拒绝、停用后从 crontab 移除且保留用户行、立即执行与日志、导出）、
`monitor`（快照字段、采样落盘、历史读取、usage 参数校验）。

`tools/test-plugin-ui.sh` 覆盖：`panel_tabs[].ui_url` 生成、四个 UI 入口 200 + `X-Frame-Options: SAMEORIGIN`、
`_shared` 静态资源、未登录 401、`..` 穿越 404、非白名单扩展名 404、`GET /api/csrf`、300KB 请求体写入。

`tools/test-docker-api.sh` 覆盖 `docker` 插件全部 18 个端点（对着 `tools/mock-docker.py` 的假 Engine API，
绝不连真实 daemon）：镜像/容器/日志解复用/stats 双帧 CPU/内存兜底/df 缓存、删除需确认词、
create 拒绝 privileged 与相对路径、exec 默认关闭、compose 只按 label 分组、连接异常有明确文案；
`--live` 才额外对本机真实 socket 做只读冒烟。

1.16.0 / 1.17.0 新增的测试（全部对着 mock 或临时目录，不碰宿主）：

| 脚本 | 断言 | 覆盖 |
|---|---|---|
| `tools/test-site-api.sh` | 47 | 渲染/伪静态/反代 WS/`nginx -t` 失败回滚/启停/日志/证书上传/无 nginx 分支 |
| `tools/test-db-api.sh` | 47 | 库与用户校验/密码不进 argv/导入导出/SQL 开关与超时/危险语句拒绝 |
| `tools/test-php-api.sh` | 32 | 版本探测/`99-ams.ini` 白名单/扩展安装/fpm 控制/池与日志 |
| `tools/test-store-api.sh` | 55 | 10 组件清单/恶意包五种（穿越、符号链接、双顶层、坏 id、缺 meta）/覆盖需 force+confirm/卸载进 trash/上传各色拒绝 |
| `tools/test-terminal-api.sh` | 26 | 默认关闭拒绝/真 bash 输出/增量游标/resize/会话上限/超长输入拒绝/停服后自动拉起 |
| `tools/test-ftp-api.sh` | 47 | 端口与 TLS 校验/用户名与家目录约束/密码走 stdin 不进 argv/配额/黑白名单/越界路径拒绝（mock `pure-pw`/`pure-ftpd`） |
| `tools/test-projects-api.sh` | 52 | 六类运行时映射/端口与命令校验/`.env` 落盘前校验/启停与状态/systemd 缺失时退化 nohup/删除需确认 |
| `tools/test-waf-api.sh` | 52 | 规则渲染（IP/UA/URL/方法/CC/体积）/非法值拒绝/`nginx -t` 失败回滚/防篡改基线/木马特征命中/**绝不写进 stream 块** |
| `tools/test-notify-api.sh` | 44 | 五个渠道参数校验/钉钉 HMAC 加签/渠道 600/敏感字段打码与 `******` 保旧值/历史裁剪（mock webhook + 本地 SMTP） |
| `tools/test-redis-api.sh` | 53 | INFO 解析/SCAN 分页/按类型读值/string 写值/slowlog/白名单改配置 + `CONFIG REWRITE`/改密码/按库 flush 确认（mock `redis-cli`，密码走 `REDISCLI_AUTH`） |
| `tools/test-cloudbackup-api.sh` | 53 | 9 类后端必填校验/`rclone.conf` 600/密钥打码/远端浏览/任务跑取与历史/被引用远端拒删/只允许 copy-sync-move（mock `rclone`） |
| `tools/test-file-api.sh` | 45 | 回收站全流程：移入/元数据/列表/恢复（原目录重建、同名跳过、overwrite 覆盖）/彻底删除需确认词/清空/条数与体积上限自动清理/`P_TRASH=no` 直删 |
| `tools/test-moontvplus-api.sh` | 107 | 安装校验（端口/后端/密码/路径/账号）/600 落盘/密码打码**不泄漏**/部署顺序（拉镜像→建网络→后端先起→核心）/env 注入（`KVROCKS_URL` 等）/端口映射/日志多路复用/**save_config 不重复拉镜像且打码不覆盖密码**/切 upstash 不建后端/卸载确认词/`run.sh uninstall` 连 env 一起清 |

现状（1.18.0）：`smoke.sh` 全通过（含 TOTP 端到端 17 条）、`test-plugins.sh` 37 个插件全通过、
`test-docker-api.sh` 93 项、`test-plugins-api.sh`、`test-plugin-ui.sh` 46 项、`test-sources.sh` 17 项、
`test-cli.sh` 全通过，以及上表 13 个功能插件后端测试共 **660 条断言全绿**。

**测试全部在本机跑**（`bash tools/test-*.sh`），2026-12-19 实跑 20 个脚本 + `smoke.sh` 全绿；
跑完把临时目录（`/etc/ams`、`/var/log/ams`、`/tmp/ams-*`）清干净，本机不留测试记录。

---

## 八、常用命令

```bash
ams                                # 不带参数：节点 + 服务 + 面板地址
ams help [命令]                    # 分组帮助，如 ams help deploy
ams status                         # 节点 + 服务 + 内存

# 节点
ams deploy --protocols vlpt,hypt --port vlpt=29401 --port hypt=29400 --name hk
ams deploy --dry-run ...           # 只打印将执行的 argosbx 命令，不动系统
ams nodes / ams sub                # 分享链接 / 订阅地址

# 服务
ams start|stop|restart [panel|xr|sb|argo|et|all]
ams logs xr 100                    # 默认 xr，80 行

# 面板
ams panel                          # 端口 / 地址 / 改法
ams panel port 26220               # 改端口：自动重启 + 自检，失败自动回滚
ams panel restart
ams panel url

# EasyTier 中继
ams et                             # 状态
ams et install --et-port 30168 --source custom
ams et rm --yes

# 卸载组件
ams rm nodes --yes                 # 节点（Xray/Sing-box/Argo），保留面板
ams rm argo --yes
ams rm warp --yes
ams rm et --yes

# 内核源
ams bins list
ams bins stage --source custom --require xray,cloudflared

# 整体
ams upgrade | up                   # 升级面板 + 插件
ams version
ams uninstall                      # 删节点/EasyTier/单元/配置，保留 /opt/ams
ams uninstall --purge              # 再删 /opt/ams
```

> 1.12.0 起命令按用途分组（`deploy` / `panel` / `et` / `rm`），不带参数直接看状态。

> 1.12.1 起安装时按本机 systemd 版本裁剪单元指令（CentOS 7 / systemd 219 不再刷 `Unknown lvalue`，`lib/unit-compat.sh`）。
> 旧写法 `deploy`、`panel-port`、`et install`、`easytier-remove`、`nodes-remove`、
> `argo-remove`、`warp-remove` 全部保留为兼容别名（面板与插件内部仍在使用），不会失效。

---

## 九、路径与目录

```text
/opt/ams/                    程序：bin/ams、panel/*、lib/*、plugins/*、vendor/argosbx、extras/easytier
/opt/ams/lib/binaries.tsv    内核清单（含 sha256）
/etc/ams/panel.env           面板配置（600）
/etc/ams/nodes.env           节点配置（600）
/etc/ams/sources.env         内核源（600）
/etc/ams/panel-totp.json     二步验证密钥与恢复码（600，启用后才有）
/etc/ams/plugins/<id>.env    插件参数（600）
/etc/ams/plugins/state/      插件状态（回收站、上传暂存、基线等）
/etc/ams/easytier.env        中继配置（600，装了才有）
/root/agsbx/                 argosbx 运行目录（配置、内核、订阅产物）
/root/ams-panel.txt          面板地址与密码（600）
/var/log/ams/                面板、部署、内核日志
```

仓库结构：

```text
install.sh                  安装器（交互 / 非交互 / --auto / 内核源参数）
bin/ams                     CLI：部署、状态、日志、订阅、内核源、卸载
lib/protocols.tsv           协议单一真源
lib/binaries.tsv            内核二进制清单（id/relpath/arch/镜像名/sha256）
lib/easytier-install.sh     EasyTier 安装逻辑
panel/panel.py              面板 HTTP 层：路由分发 + 页面渲染入口（727 行）
panel/auth.py               认证：密码校验、会话 cookie 签名、CSRF、登录限速
panel/jobs.py               长任务：后台 subprocess + 脱敏日志 + 状态查询
panel/relay_host.py         EasyTier 中继的宿主侧逻辑（校验/健康检查/安装任务）
panel/plugins_host.py       插件宿主：扫描清单、渲染入口、转发插件 API、插件参数与升级
panel/core.py               基础层：路径/配置常量 + 工具函数
panel/ui.py                 前端：登录页与单页应用（纯静态字符串）
panel/relay.py              EasyTier 数据层：配置、TOML 映射、参数生成
panel/totp.py               二步验证：RFC 6238 TOTP + 恢复码（纯 stdlib）
plugins/<id>/plugin.json    插件清单
extras/easytier/            中继控制：etctl / run-core.sh
systemd/                    ams-panel.service、et.service
vendor/argosbx/             原样集成的 argosbx（GPL-3.0）
tools/smoke.sh              面板接口冒烟
tools/test-cli.sh           CLI 命令树与错误路径
tools/test-plugins.sh       插件清单与脚本自检
tools/test-sources.sh       内核源单元测试
tools/test-{site,db,php,store,terminal}-api.sh   1.16.0 功能插件测试
tools/test-{ftp,projects,waf,notify,redis,cloudbackup,file}-api.sh   1.17.0 功能插件测试
tools/test-moontvplus-api.sh                                        1.18.0 功能插件测试（含 --stateful mock）
plugins/_shared/docker_client.py    Docker Engine API 公共客户端（docker / moontvplus 共用）
tools/mock-mysql.py         假 MySQL 客户端（db 插件测试用）
tools/mock-redis-cli.py     假 redis-cli（redis 插件测试用）
tools/mock-rclone.py        假 rclone（cloudbackup 插件测试用）
tools/mock-webhook.py       本地 webhook / SMTP 收信端（notify 插件测试用）
config/                     env 样例
docs/                       protocols / panel / memory / easytier / plugins / sources
```

---

## 十、内存怎么省的

| 组件 | 常态 RSS | systemd 上限 |
|---|---|---|
| 管理面板 | 20MB | 48M |
| Xray（1 个 reality 节点） | 28MB | 56M |
| Sing-box（1 个 hy2 节点） | 45MB | 56M |
| Cloudflared（可选） | 15–25MB | 40M |
| EasyTier core（可选） | ~54MB | 96M |

- 不装宝塔（原版面板 400MB+）、不装 gost、不跑 watchdog 轮询。
- 用 systemd `Restart=always` 代替守护脚本；无 systemd 时回退 nohup。
- Go 内核加 `GOMEMLIMIT`，GC 更积极。
- 订阅由面板直接输出，省掉 busybox httpd。
- 128M 实测建议：面板 + `vlpt` + `hypt` ≈ 93MB；5 个全开约 105–120MB，会触发 OOM。
- EasyTier 中继与节点不建议同机：core 常驻约 54MB。
- 1.16.0 起 MariaDB / PHP-FPM / dockerd **可以装**，但只给提示不拦截：
  建议内存分别在 1G / 512M / 512M 以上（`db` / `php` / `store` 插件安装时会写明代价）。

详见 [docs/memory.md](docs/memory.md)。

---

## 十一、安全提醒

- 面板密码是随机 16 位十六进制，不要改成弱口令；`/root/ams-panel.txt` 不要外发。
- `sources.env` 只放公开地址，权限 600；不要把任何私有仓库地址/凭据写进去（面板不支持鉴权下载）。
- 节点分享链接等同于密码；订阅 Token（`SUB_TOKEN`）泄露就等于泄露全部节点。
- 公网面板建议加防火墙白名单，或 `--panel-bind 127.0.0.1` 走 SSH 隧道。
- 卸载插件必须输入插件 ID；面板不执行任何 shell 拼接的字符串。

---

## 十二、升级与卸载

面板「升级」页签可直接升级面板与插件，源与内核源共用（官方上游 / 自定义源 / 离线目录）：

```bash
ams upgrade --check                 # 只看有没有新版本
ams upgrade                         # 升级面板 + 插件（面板自动重启）
ams upgrade --panel                 # 只升级面板
ams upgrade --plugins               # 只升级插件（不动面板）
ams upgrade --plugins --only nodes  # 只升级某个插件
ams upgrade --source offline        # 指定源：upstream|custom|offline|URL|目录
```

升级只替换程序文件（`bin/ lib/ panel/ plugins/ systemd/ extras/ vendor/ VERSION`），
`/etc/ams` 下的配置、面板密码与插件 env 一律不动；被替换的插件目录会备份到 `/var/backups/ams/upgrade-<时间>/`。

自定义源/离线目录里放 `ams.tar.gz`（可选同名 `.sha256`），目录结构就是仓库根：

```bash
tar czf ams.tar.gz -C ams-server-services .
sha256sum ams.tar.gz | awk '{print $1}' > ams.tar.gz.sha256
```

也可以按老办法从源码重装（不动节点配置、不改端口、沿用凭据）：

```bash
git pull && sudo bash install.sh --yes
```

```bash
ams uninstall            # 删除节点、EasyTier、systemd 单元、/etc/ams
ams uninstall --purge    # 再删除 /opt/ams
```

---

## 十三、致谢与许可

- 节点安装逻辑来自 [yonggekkk/argosbx](https://github.com/yonggekkk/argosbx)（V26.11.20），原样放在 `vendor/argosbx/`，未修改。
- argosbx 与本项目均以 **GPL-3.0** 发布，见 [LICENSE](LICENSE) 与 [vendor/argosbx/LICENSE](vendor/argosbx/LICENSE)。
- 面板、CLI、安装器、插件规范、内核源机制为本仓库原创。

> 本项目只做服务器部署与运维，不提供任何节点或翻墙服务；请遵守所在地法律法规。

# 宝塔功能对照（AMS 1.15.0）

目标不是「复制宝塔」，而是：**在 128M–512M 的小机器上，用同样的操作习惯覆盖真正用得上的功能**。
宝塔的重活（MySQL / PHP / 软件商店）不是没写，而是这台机器根本装不下——先看第 3 节的内存账。
Docker 是个例外：1.15.0 起**管理能力**有了，但**跑容器的代价**没有变——插件只管已有的 daemon。

图例：✅ 已覆盖　🟡 部分覆盖 / 换了个做法　⛔ 明确不做（内存或架构不允许）

---

## 1. 覆盖矩阵

| 宝塔功能 | 状态 | AMS 插件 | 做法 |
|---|---|---|---|
| 文件管理 | ✅ | `file` | 面包屑浏览、在线编辑、分片上传下载、打包解压、chmod、递归搜索 |
| 计划任务 | ✅ | `cron` | 5 段表达式/周期预设、启停、立即执行、输出日志；保留用户自己的 crontab 行 |
| 系统监控 | ✅ | `monitor` | 负载/CPU/内存/swap/磁盘/网卡、TOP 进程、监听端口、历史折线 |
| 防火墙 | ✅ | `firewall` | 端口与规则管理（ufw/iptables 只读展示 + 受控增删） |
| SSH 安全 | ✅ | `ssh-harden` | 禁用密码登录、改端口、限制 root |
| 端口转发 | ✅ | `portfwd` | TCP/UDP 转发规则 |
| 日志切割 | ✅ | `logrotate` | logrotate 配置生成 |
| 时区 / 时间同步 | ✅ | `timesync` | NTP 与 `timedatectl` |
| hosts | ✅ | `hosts` | 编辑 `/etc/hosts` |
| SWAP | ✅ | `swap` | 创建/启停 swapfile（小内存必备） |
| BBR / 拥塞控制 | ✅ | `bbr` | sysctl |
| 站点/服务自检 | ✅ | `healthcheck` | 定时探测端口与 HTTP，异常记录 |
| 流量统计 | ✅ | `traffic` | 网卡/进程流量汇总 |
| 面板备份 | ✅ | `backup` + `sync` | 配置打包、异地同步 |
| SSL 证书 | 🟡 | `cert` | 证书申请/续期统一走 `ams` 流程；**不是**宝塔那种「站点绑定证书」的 UI |
| CDN / 隧道 | ✅ | `cf-tunnel`、`argo`、`sshtunnel` | Cloudflare Tunnel、Argo、SSH 隧道 |
| 内网穿透 | ✅ | `easytier` | EasyTier 中继/节点 |
| DDNS | ✅ | `ddns` | 定时更新域名解析 |
| WARP 出站 | ✅ | `warp` | WARP 网络 |
| 节点内核 | ✅ | `nodes` | Xray / Sing-box，15 协议，订阅输出 |
| fail2ban | 🟡 | `fail2ban-lite` | 轻量版：只做 SSH 爆破封禁，不装完整 fail2ban |
| Web 终端 | ⛔ | — | 面板无 WebSocket；需要命令行请用 SSH。降级方案（受控命令执行）在排期里 |
| nginx 站点管理 | ⛔ | — | 需要 nginx + 站点/反代/伪静态模板体系。见 §4 分期第 2 期 |
| 数据库（MySQL/MariaDB） | ⛔ | — | 内存账不通过：见 §3 |
| PHP / LNMP 一键部署 | ⛔ | — | 同上 |
| Docker 管理 | 🟡 | `docker` | **直连 Engine API，零依赖**（不装 docker CLI / dockerd）：容器/镜像/网络/卷/存储、按 compose 项目批量启停、日志与实时 stats、受控 `exec`、创建容器。**管的是已有的 daemon**：本机 128M 仍不建议装 dockerd（自身 80–120MB），但 `P_HOST=tcp://…` 可以拿小面板管大机器 |
| 软件商店 | ⛔ | — | 与「零依赖、可离线发布」的设计目标冲突 |
| FTP | ⛔ | — | 用 sftp（走已加固的 sshd） |
| 进程守护（supervisor） | 🟡 | 内建 | `_shared/lib.sh` 的 `svc_*`：systemd 优先，无 systemd 退化 nohup + pidfile |
| 面板 SSL / 绑定域名 / 二步验证 | 🟡 | 内建 | `panel.env` 里配 `PANEL_TLS_*`、反代到 443；二步验证未做 |

---

## 2. 和宝塔的取舍（为什么有些功能「不做」）

1. **不做软件商店**：AMS 的卖点是单文件、零依赖、离线可发布，一个能一键装 LNMP 的商店会把
   仓库体积和信任边界一起搞崩。
2. **不做 Web 终端**：面板是 `http.server` 单线程 + stdlib，加 WebSocket 要引入协议实现；
   而且「root 终端挂公网面板」本身是高风险面。要终端请 SSH。
3. **不做站点体系**：宝塔的网站管理值钱在模板（伪静态、反代、HTTPS 一键、日志按站点切分）。
   半吊子实现不如不做；真要做，第 2 期按「nginx 反代单站点」起步。
4. **数据库彻底不做**：128M 机器上 mysqld 起来就 OOM，装了也用不了。

---

## 3. 内存账（实测 / 估算）

| 组件 | 常驻 RSS | 128M 可行性 |
|---|---|---|
| AMS 面板（python3 stdlib） | 20 MB | ✅ |
| Xray（1–2 个节点） | 28 MB | ✅ |
| Sing-box（1 个节点） | 45 MB | ✅（和 Xray 二选一更稳） |
| EasyTier core | 26 MB | 🟡 与节点同机不推荐 |
| `file` / `cron` / `monitor` / `docker` 的 api 调用 | ≈10 MB，毫秒级退出 | ✅ 无常驻 |
| nginx（静态 + 反代） | 8–15 MB | ✅ 可行 |
| supervisor | ~6 MB | ✅ 但已由 `svc_*` 覆盖 |
| PHP-FPM（1 池） | 30–60 MB | ⛔ 与节点争内存 |
| MariaDB / MySQL | 250 MB+ | ⛔ |
| dockerd + containerd | 80–120 MB | ⛔（`docker` 插件不含它） |

结论：**面板 + 文件 + 计划任务 + 监控 + 1–2 个节点**在 128M 上是可跑的；
任何带数据库、PHP、容器的组合都不行。这也是上面矩阵里 ⛔ 那一组的唯一原因。
`docker` 插件只是「遥控器」：它自己不占内存，但遥控的那头必须有 daemon 在跑。

参考实测（Debian 12 精简容器，128M 档）：只装面板 20.7 MB；面板 + `vlpt` + `hypt` ≈93 MB。

---

## 4. 分期路线

**第 1 期（已完成，1.14.0）**
- 插件自带 UI 框架：`/plugin-ui/<id>/<path>` 静态路由、iframe 页签懒加载、`/api/csrf`、1MB 插件接口上限
- `file`：文件管理全套
- `cron`：计划任务
- `monitor`：系统监控

**第 1.5 期（已完成，1.15.0）**
- `docker`：直连 Engine API 的容器管理（18 个端点），密码/密钥打码、删除要确认词、`exec` 默认关闭、
  create 不给 privileged / host pid / cap；`df` 结果缓存 5 分钟（fuse-overlayfs 上首次要 70–90 秒）
- 已在 `us-lax01` 真机与本机 Docker 29.10.1（API 1.57）上做过只读冒烟

**第 2 期（下一个）**
- `site`：nginx 单站点/反代/伪静态模板，带「内存 ≥256M」的安装前硬校验
- `cert` 集成到 `site`：一键签发并在反代站点上启用
- `terminal`：受控命令执行（白名单命令 + 审计日志），不做交互式 PTY

**第 3 期（看需求）**
- `db`：SQLite 管理（128M 可行）；MySQL 只做「远程实例连接」，不在本机装
- `appstore`：仍然不做，改为 `docs/recipes/` 里的可复制命令清单

---

## 5. 安装与升级

```bash
# 全新安装（默认只装面板；所有插件目录都会铺到 /opt/ams/plugins，但不会自动启用）
bash install.sh --yes --panel-port 18080

# 单机补一个插件目录（不重装、不动面板）
scp -r plugins/file root@host:/opt/ams/plugins/
chmod 0755 /opt/ams/plugins/file/run.sh

# 升级到新版本（保留 panel.env 与已有插件配置）
bash install.sh --yes
```

装完在面板「插件」页点安装即可，装好后顶栏出现「文件 / 计划任务 / 监控」页签。

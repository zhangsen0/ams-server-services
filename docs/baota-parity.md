# 宝塔功能对照（AMS 1.16.0）

目标：**在 128M–512M 的小机器上，用宝塔的操作习惯覆盖它的全部主要功能**。
1.16.0 起，「小内存装不下」不再是拒做的理由——重组件照样做成插件，
代价（磁盘 + 建议内存）在安装确认框里直接写给你看，装不装由你决定。

图例：✅ 已覆盖　🟡 部分覆盖 / 换了个做法　⛔ 明确不做（架构性原因，不是内存原因）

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
| **nginx 站点管理** | ✅ | `site` | PHP/静态/反代(含 WebSocket)/跳转四类站点；7 种伪静态模板（WordPress/Laravel/ThinkPHP/Typecho/Nextcloud/Discuz/自定义）；`nginx -t` 失败自动回滚不 reload；自传证书 + Let's Encrypt 签发；按站点切分访问/错误日志 |
| **SSL 证书** | ✅ | `site` + `cert` | 站点内一键签发/续期/启停 HTTPS；`cert` 插件负责全局证书与 acme 流程 |
| **数据库（MySQL/MariaDB）** | ✅ | `db` | 库/用户/权限、导入导出（gzip）、受控 SQL 执行（默认关）；一键装 MariaDB 走「服务器 → apt → systemd」标准路径。密码只进临时 `--defaults-file`(600)，不进 argv、不进日志 |
| **PHP / LNMP** | ✅ | `php` | 多版本探测与 apt 安装、PHP-FPM 启停、`conf.d/99-ams.ini` 白名单改配置（不动系统 php.ini）、扩展安装、进程池与慢日志 |
| **软件商店** | ✅ | `store` | 10 个系统组件一键装（nginx/mariadb/php/redis/certbot/git/ffmpeg/htop/sqlite3/composer，含包名/二进制/服务名/建议内存/磁盘）；插件包 `.tar.gz` 上传 → 结构校验 → 安装 → 卸载（进 trash 可恢复） |
| **Web 终端** | ✅ | `terminal` | 真 pty（`pty.fork` + `bash -l`）、单线程 select、unix socket 0600、窗口 resize、最多 3 会话/30 分钟空闲回收；**默认关闭**，开关在插件参数里 |
| Docker 管理 | ✅ | `docker` | **直连 Engine API，零 CLI 依赖**：容器/镜像/网络/卷/存储、按 compose 项目批量启停、日志与实时 stats、受控 `exec`、创建容器。`P_HOST=tcp://…` 可用小面板管大机器的 daemon |
| 进程守护（supervisor） | 🟡 | 内建 | `_shared/lib.sh` 的 `svc_*`：systemd 优先，无 systemd 退化 nohup + pidfile |
| 面板 SSL / 绑定域名 | 🟡 | 内建 | `panel.env` 里配 `PANEL_TLS_*`，或反代到 443 |
| 二步验证 | ⛔ | — | 面板只监听回环 + 反代 Basic Auth 是等价防护；TOTP 要引入额外状态与时钟依赖，暂不做 |
| FTP | ⛔ | — | 用 sftp（走已加固的 sshd）；FTP 是明文协议，不提供 |

30 个插件目录、9 个带独立 UI 的功能插件，面板侧**零改动**（全部由 `plugin.json` 声明驱动）。

---

## 2. 取舍：从「拒做」改成「报价」

1.15.0 及以前，数据库 / PHP / 容器一律标 ⛔，理由是 128M 装不下。
1.16.0 改法：**功能照做，代价说清**。

| 组件 | 装它的真实代价 | 面板怎么提示 |
|---|---|---|
| MariaDB | 磁盘 150–250MB，常驻 250MB+ | 安装确认框写建议内存；不足时接口返回 `warn`，不阻断 |
| PHP-FPM（1 池） | 磁盘 40–80MB，常驻 30–60MB | 同上 |
| dockerd + containerd | 磁盘 500MB+，常驻 80–120MB | `docker` 插件不含 dockerd；`store` 装 dockerd 时明示 |
| nginx | 磁盘 5–10MB，常驻 8–15MB | 直接推荐（128M 也能跑） |
| redis | 磁盘 10–20MB，常驻 10–30MB（取决于数据） | 提示 |

**仍然不做**的只有两类，与内存无关：

- **FTP**：明文协议，有 sftp 就够了。
- **二步验证**：面板默认只监听 `127.0.0.1`，公网入口靠反代加认证；TOTP 引入时钟依赖与恢复码管理，收益不抵复杂度。

---

## 3. 内存账（仍然保留，但只是参考）

实测 / 估算，Debian 12 精简环境：

| 组件 | 常驻 RSS | 磁盘 | 128M 可行性 |
|---|---|---|---|
| AMS 面板（python3 stdlib） | 20 MB | 2 MB | ✅ |
| Xray（1–2 个节点） | 28 MB | 40 MB | ✅ |
| Sing-box（1 个节点） | 45 MB | 50 MB | ✅（和 Xray 二选一更稳） |
| 各插件 `api.py` 调用 | ≈10–30 MB，毫秒级退出 | — | ✅ 无常驻 |
| `terminal` daemon | ≈8 MB / 会话 | — | ✅ 用完即退 |
| EasyTier core | 26 MB | 26 MB | 🟡 与节点同机不推荐 |
| nginx | 8–15 MB | 8 MB | ✅ |
| PHP-FPM（1 池） | 30–60 MB | 60 MB | 🟡 512M 起更稳 |
| MariaDB / MySQL | 250 MB+ | 200 MB | 🟡 建议 ≥1G 或放到隔壁大机 |
| dockerd + containerd | 80–120 MB | 500 MB+ | 🟡 同上 |
| redis-server | 10–30 MB | 15 MB | ✅ |

结论：**128M 上能稳跑的是「面板 + 文件 + 计划任务 + 监控 + 1–2 个节点」**。
要跑数据库/PHP/容器，请给自己 512M 以上，或者用 `docker`/`db` 插件**远程**管别的机器。
这些数字现在只影响安装确认框里的提示，不再阻止安装。

参考实测（Debian 12 精简容器，128M 档）：只装面板 20.7 MB；面板 + `vlpt` + `hypt` ≈93 MB。

---

## 4. 分期路线

**第 1 期（已完成，1.14.0）**
- 插件自带 UI 框架：`/plugin-ui/<id>/<path>` 静态路由、iframe 页签懒加载、`/api/csrf`、1MB 插件接口上限
- `file` / `cron` / `monitor`

**第 1.5 期（已完成，1.15.0）**
- `docker`：直连 Engine API（18 端点），密码打码、删除要确认词、`exec` 默认关闭、不给 privileged / host pid / cap
- 已在 `us-lax01` 真机与本机 Docker 29.10.1（API 1.57）上做过只读冒烟

**第 2 期（已完成，1.16.0）——宝塔功能补齐**
- 公共层：`plugins/_shared/ams_api.py`（后端 SDK）、`plugins/_shared/ui/ams.js`（前端组件）、`plugins/_template/`（参考实现）
- `site`：nginx 站点体系，`nginx -t` 失败回滚，伪静态模板，证书上传与 LE 签发
- `db`：MySQL/MariaDB，密码走临时 defaults-file，SQL 默认关（20s / 200 行）
- `php`：PHP-FPM 运行时，只写 `99-ams.ini`
- `terminal`：真 pty + unix socket，默认关闭
- `store`：组件一键装 + 插件包安装/卸载（结构校验、trash 可恢复）
- 面板重构：`panel.py` 2739 → 727 行，拆出 `auth.py` / `jobs.py` / `relay_host.py` / `plugins_host.py`

**第 3 期（看需求）**
- `db` 增加「远程实例纳管」的凭据加密存储（当前是明文 `db.env`，600 权限）
- `site` 支持多站点共享证书与 HTTP/3
- 面板二步验证（TOTP）——仅当面板真的暴露到公网时才值得做

---

## 5. 安装与升级

```bash
# 全新安装（默认只装面板；所有插件目录都会铺到 /opt/ams/plugins，但不会自动启用）
bash install.sh --yes --panel-port 18080

# 单机补一个插件目录（不重装、不动面板）
scp -r plugins/site root@host:/opt/ams/plugins/
chmod 0755 /opt/ams/plugins/site/run.sh

# 升级到新版本（保留 panel.env 与已有插件配置）
bash install.sh --yes
```

装完在面板「插件」页点安装即可。带 UI 的插件（`file`/`cron`/`monitor`/`docker`/`site`/`db`/`php`/`terminal`/`store`）
装好后顶栏直接出现对应页签，不需要重启面板。

---

## 6. 安全边界（重组件尤其要看）

| 面 | 约束 |
|---|---|
| 数据库密码 | 只写临时 `--defaults-file`（600，`finally` 删除），SQL 走 stdin；`SHOW` 结果里的 `*HASH` 打码 |
| 受控 SQL | `P_ALLOW_SQL` 默认 `0`；开启后限 20 秒 / 200 行，禁 `INTO OUTFILE`、`LOAD_FILE` |
| PHP 配置 | 只写 `conf.d/99-ams.ini`，15 项白名单 + 值正则；不动系统 `php.ini` |
| 伪静态 | 拒绝 `include` / `load_module` / `auth_pam`，变量白名单替换 |
| 站点配置 | 渲染 → `nginx -t` → 失败回滚 → reload；`.conf.disabled` 表示已停用 |
| Web 终端 | 默认关闭；unix socket 0600；单次输入 8KB 上限；空闲 30 分钟回收；最多 3 会话 |
| 插件包 | 拒绝对路径 / `..` / 符号链接 / 硬链接 / 设备 / FIFO / 单文件 >20MB / 非单顶层目录；`id` 必须等于顶层目录名 |
| 删除类操作 | 站点、数据库、用户、容器、插件包卸载都要确认词（输入 id 才能删） |

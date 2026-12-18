# 管理面板

## 访问

- 地址：`http://<服务器IP>:<PANEL_PORT>/`，默认端口 `18080`
- 账号：`admin`
- 密码：安装时随机生成，保存在 `/root/ams-panel.txt`（600）
- 改密码：面板「设置」页，或重新安装时传 `AMS_PANEL_PASS=...`

密码只以 `sha256$salt$hash` 形式写入 `/etc/ams/panel.env`，面板不保存明文。

## 功能

| 页面 | 内容 |
|---|---|
| 概览 | 内存 / 负载 / 磁盘 / 运行时间、服务状态、已启用节点 |
| 服务 | Xray、Sing-box、Cloudflared 的启动 / 停止 / 重启，PID 与 RSS；装了 EasyTier 时还会出现「EasyTier 中继 / etmgr 管理页」两行 |
| 节点 | UUID、分享链接、Clash / Sing-box / Base64 订阅地址，一键复制 |
| 日志 | journald 尾部日志，可切换服务与行数（20–500）；源含 xr/sb/argo/panel/et/etmgr 以及全部已装插件声明的服务（cf-tunnel / openclaw-node / ams-sshtunnel …，`ams logs <name>` 未知名字按 unit 名直查） |
| 部署 | 勾选协议、改端口、UUID、名称前缀、Argo、WARP，实时部署日志 |
| 升级 | 面板与插件升级：源自「设置 → 内核源」，检查更新 / 升级面板并重启 / 单个或全部插件升级 / 实时升级日志 |
| 设置 | 改密码、查看程序路径与运行参数 |

## 订阅

面板直接读取 argosbx 生成的文件并输出，不额外启动 busybox httpd：

```text
/sub/<SUB_TOKEN>/clash.yaml     Clash / mihomo
/sub/<SUB_TOKEN>/singbox.json   Sing-box
/sub/<SUB_TOKEN>/links.txt      分享链接
/sub/<SUB_TOKEN>/base64.txt     Base64 订阅
```

Token 在 `/etc/ams/panel.env` 的 `SUB_TOKEN`，随机 32 位十六进制。订阅地址本身等同密码，别公开。

## 安全模型

- 会话：HMAC-SHA256 签名 Cookie，8 小时过期，`HttpOnly`、`SameSite=Strict`；HTTPS 下自动加 `Secure`。
- CSRF：所有写接口要求 `X-CSRF`，值由会话 Cookie 派生。
- 登录限速：同一 IP 5 分钟内最多 6 次失败。
- 响应头：CSP、`X-Frame-Options: DENY`、`nosniff`、`no-referrer`、`no-store`。
- 命令执行：只调用固定的 `ams` / `systemctl` / `journalctl`，参数经过白名单和范围校验，不拼接 shell。
- 文件访问：订阅只暴露固定四个文件名，无目录遍历。
- 面板以 root 运行（需要 systemctl 和读 `/root/agsbx`），systemd 单元已加 `NoNewPrivileges`、`ProtectKernel*`、`PrivateTmp`、内存上限。

### 更安全的暴露方式

```bash
# 只监听回环
sudo bash install.sh --yes --panel-bind 127.0.0.1
# 本地转发
ssh -L 18080:127.0.0.1:18080 root@服务器
```

或在云防火墙 / 服务商安全组只放行自己的 IP。

## 接口

所有 `/api/*` 需要登录 Cookie；写接口额外需要 `X-CSRF`。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/status` | 内存、负载、磁盘、服务、协议、任务 |
| GET | `/api/services` | 服务列表 |
| GET | `/api/nodes` | UUID、链接、订阅地址 |
| GET | `/api/logs?name=xr&lines=120` | 日志 |
| GET | `/api/job` | 当前部署任务状态与日志 |
| GET | `/api/settings` | 面板运行参数 |
| POST | `/api/service` | `{"name":"xr","action":"restart"}` |
| POST | `/api/apply` | 重新部署 |
| POST | `/api/password` | `{"old":"...","new":"..."}` |
| GET | `/api/firewall` | 防火墙状态、暴露端口与规则快照（插件未装返回 `installed=false`） |
| POST | `/api/firewall` | `{"action":"auto\|apply\|enable\|disable\|mode\|allow\|unallow\|deny\|undeny","spec":"8080/tcp"}` |
| GET | `/healthz` | 探活，无需登录 |

`/api/apply` 请求体：

```json
{
  "protocols": ["vlpt", "hypt"],
  "ports": {"vlpt": 29401, "hypt": 29400},
  "uuid": "",
  "name": "hk",
  "argo": "",
  "argo_domain": "",
  "argo_token": "",
  "warp": ""
}
```

## 运维

```bash
systemctl status ams-panel
journalctl -u ams-panel -n 50 --no-pager
systemctl restart ams-panel
```

日志页读不到内容时：

1. 确认 `systemctl status xr` / `sb` / `argo` 有运行；
2. 无 systemd 的系统，argosbx 用 nohup，日志写 `/dev/null`，面板只能显示 `/var/log/ams/*.log`；
3. `journalctl -u xr -n 20` 手动确认。

## 内存

- 面板 `python3 -S` 实测 RSS 约 20MB。
- systemd 单元：`MemoryHigh=32M`、`MemoryMax=48M`。
- 状态页每 5 秒刷新一次；离开页面后不轮询业务接口，只保留 5 秒状态刷新（浏览器可见时）。

# EasyTier 中继（可选组件）

给内网穿透 / 组网用的中继节点：`easytier-core --no-tun` 只做转发，不动系统路由，
再配一个自写的 `etmgr` 管理页（Python 标准库，无第三方依赖）。

**默认不安装**，因为中继 + 管理页会多吃 50–80MB；128M 机器上请只在专用中继机上开。

## 安装

```bash
# 交互式：会问「安装 EasyTier 中继？」并按 Y 后询问端口
sudo bash install.sh

# 非交互
sudo bash install.sh --yes --easytier --et-port 30168 --etmgr-port 30291
```

| 参数 | 说明 |
|---|---|
| `--easytier` | 安装中继 core + etmgr 管理页 |
| `--no-easytier` | 不安装（默认）。已装过的机器加这个可跳过 |
| `--et-port PORT` | 中继端口，TCP+UDP 同号，默认 `30168` |
| `--etmgr-port PORT` | 管理页端口，默认 `30291` |
| `--et-version vX.Y.Z` | 固定 EasyTier 版本；默认取上游最新 release |

端口全部可改，安装时会检查是否与节点端口 / 面板端口冲突。
如果上次已经装过，重跑安装器会自动沿用 `/etc/ams/easytier.env` 里的端口。

## 安装后

| 路径 | 说明 |
|---|---|
| `/opt/ams/easytier/bin/easytier-core` | 中继核心（安装时从 GitHub release 下载） |
| `/opt/ams/easytier/bin/easytier-cli` | 命令行客户端 |
| `/opt/ams/easytier/etmgr.py` | 管理页 |
| `/opt/ams/easytier/etctl` | 管理入口，软链 `/usr/local/bin/etctl` |
| `/opt/ams/easytier/etmgr.json` | 管理页配置（600，只存密码 sha256） |
| `/opt/ams/easytier/data/relay.args` | 中继启动参数（管理页保存后生成） |
| `/etc/ams/easytier.env` | 端口与密码哈希（600） |
| `systemd/et.service`、`etmgr.service` | systemd 单元（无 systemd 时走 nohup） |

管理页地址与密码写在 `/root/ams-panel.txt`，也可以在 ams 面板「设置」页看到入口。

## 命令

```bash
etctl status            # 进程 / 端口 / 节点 / 管理页状态
etctl start|stop|restart
etctl logs core 80      # 或 etctl logs etmgr
etctl args              # 当前中继启动参数

ams status              # 装了 EasyTier 会多出 et / etmgr 两行
ams restart et          # 等价于 etctl restart
ams logs etmgr
```

## 管理页能干什么

- 概览：peer_id、公网 IP、NAT 类型、监听端口、在线对端数、流量
- 对端 / 路由 / 连接 / 流量：直接读 `easytier-cli -o json`
- 日志：core / etmgr 尾部
- 参数：hostname、machine_id、端口、network_name/secret、whitelist、rpc_portal，保存后生成 `relay.args`
- 启停重启核心、接入模板（给客户端直接复制的 `--peers` 命令）、自检

## 安全提醒

- etmgr 用 **HTTP Basic 认证 + 明文 HTTP**，只适合放在内网或前面套 Nginx/Cloudflare Tunnel；
  直接暴露公网时，密码等同于明文传输。
- 密码只以 `sha256` 存 `etmgr.json`，但 Basic 头本身没加密。
- 中继默认 `--relay-network-whitelist "*"`，即任何网络都能用你的中继；
  想收紧就在管理页改成指定网络名。

## 内存

| 进程 | 常态 RSS | systemd 上限 |
|---|---|---|
| easytier-core（纯中继） | 实测 26MB | `MemoryHigh=64M` / `MemoryMax=96M` |
| etmgr | 实测 20MB | `MemoryHigh=32M` / `MemoryMax=48M` |

所以 128M 机器上：**要么跑节点，要么跑中继**，不要同时开。

# EasyTier 中继（可选组件）

给内网穿透 / 组网用的中继节点：`easytier-core --no-tun` 只做转发，不动系统路由，
管理功能已**内置于 ams 面板的 EasyTier 页签**（复用 `etmgr.py` 的数据层，不再单独监听端口）。

**默认不安装**，中继本身约 50MB；128M 机器上请只在专用中继机上开。

## 安装

```bash
# 交互式：会问「安装 EasyTier 中继？」并按 Y 后询问端口
sudo bash install.sh

# 非交互
sudo bash install.sh --yes --easytier --et-port 30168
```

| 参数 | 说明 |
|---|---|
| `--easytier` | 安装中继 core（管理页在面板内） |
| `--no-easytier` | 不安装（默认）。已装过的机器加这个可跳过 |
| `--et-port PORT` | 中继端口，TCP+UDP 同号，默认 `30168` |
| `--et-version vX.Y.Z` | 固定 EasyTier 版本；默认取上游最新 release |

端口全部可改，安装时会检查是否与节点端口 / 面板端口冲突。
如果上次已经装过，重跑安装器会自动沿用 `/etc/ams/easytier.env` 里的端口。

## 安装后

| 路径 | 说明 |
|---|---|
| `/opt/ams/easytier/bin/easytier-core` | 中继核心（安装时从 GitHub release 下载） |
| `/opt/ams/easytier/bin/easytier-cli` | 命令行客户端 |
| `/opt/ams/easytier/etmgr.py` | 数据层，供面板直接调用（不监听端口） |
| `/opt/ams/easytier/etctl` | 管理入口，软链 `/usr/local/bin/etctl` |
| `/opt/ams/easytier/etmgr.json` | 中继配置（600） |
| `/opt/ams/easytier/data/relay.args` | 中继启动参数（面板保存后生成） |
| `/etc/ams/easytier.env` | 端口与密码哈希（600） |
| `systemd/et.service` | 中继 systemd 单元（无 systemd 时走 nohup） |

入口在 ams 面板顶部导航的 **EasyTier** 页，用面板账号登录即可。

## 命令

```bash
etctl status            # 进程 / 端口 / 节点状态
etctl start|stop|restart
etctl logs core 80      # 或 etctl logs etmgr
etctl args              # 当前中继启动参数

ams status              # 装了 EasyTier 会多出 et 一行
ams restart et          # 等价于 etctl restart
```

## 面板里的 EasyTier 页能干什么

- 概览：peer_id、公网 IP、NAT 类型、监听端口、在线对端数、流量
- 对端 / 路由 / 连接 / 流量：直接读 `easytier-cli -o json`
- 日志：core / etmgr 尾部；接入模板、自检、进程
- 参数：hostname、machine_id、端口、network_name/secret、whitelist、rpc_portal，保存后生成 `relay.args`
- 启停重启核心、接入模板（给客户端直接复制的 `--peers` 命令）、自检

## 安全提醒

- 面板是 **HTTP + 会话 Cookie**，公网暴露建议加白名单或反代 TLS；
  直接暴露公网时，密码等同于明文传输。
- 中继配置里的 network_secret 会写进 `relay.args`（600），别把该文件发出去。
- 中继默认 `--relay-network-whitelist "*"`，即任何网络都能用你的中继；
  想收紧就在管理页改成指定网络名。

## 内存

| 进程 | 常态 RSS | systemd 上限 |
|---|---|---|
| easytier-core（纯中继） | 实测 26MB | `MemoryHigh=64M` / `MemoryMax=96M` |

所以 128M 机器上：**要么跑节点，要么跑中继**，不要同时开。

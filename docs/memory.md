# 128M 小内存调优

## 结论

- 实测（Debian 12 精简容器，`vlpt` + `hypt`）：面板 20MB + Xray 28MB + Sing-box 45MB ≈ **93MB**。
- 默认安装只有面板（≈20MB）；`--all` 的 5 节点全开约 **105–120MB**，128M 机器会非常紧张，随时 OOM。
- 推荐 128M 只开 **2 个协议**（`vlpt` + `hypt`），留 30MB 余量给系统与突发流量。
- 不要在小鸡上开 Argo + WARP + 全部 15 协议，那是 512M 起步的玩法。

## 组成与内存

| 组件 | 常态 RSS | systemd 限制 | 说明 |
|---|---|---|---|
| 面板 | 20MB | `MemoryHigh=32M` / `MemoryMax=48M` | Python 标准库，`-S` 启动 |
| Xray | 28MB（1 节点） | `MemoryHigh=40M` / `MemoryMax=56M` | `GOMEMLIMIT=32MiB` |
| Sing-box | 45MB（1 节点） | 同上 | `GOMEMLIMIT=32MiB` |
| Cloudflared | 15–25MB | `MemoryHigh=28M` / `MemoryMax=40M` | 仅 Argo 时启动 |
| 系统 | 20–35MB | — | Alpine / 精简 Debian 更低 |

上限是“防爆”不是“预占”，不会一启动就吃满。

## systemd 保护

`ams deploy` 会写：

```text
/etc/systemd/system/xr.service.d/ams-memory.conf
/etc/systemd/system/sb.service.d/ams-memory.conf
/etc/systemd/system/argo.service.d/ams-memory.conf
```

内容：

```ini
[Service]
Environment=GOMEMLIMIT=32MiB
MemoryHigh=40M
MemoryMax=56M
Restart=always
RestartSec=3
```

查看实际占用：

```bash
systemctl show xr -p MemoryCurrent
systemctl show sb -p MemoryCurrent
systemctl show ams-panel -p MemoryCurrent
ps -eo pid,rss,comm,args --sort=-rss | head
```

## 选型建议

| 内存 | 建议 |
|---|---|
| 128M | 只装面板，或 2–3 个协议；优先 `vlpt` + `hypt`；关 Argo、关 WARP |
| 256M | `--all` 的 5 个；可加 Argo |
| 512M+ | 按需增加，仍不建议全开 |

- Reality 系（`vlpt` / `arpt`）不需要证书，内存稳定。
- Hysteria2 是 UDP，注意商家是否放行 UDP。
- Naiveproxy、Snell 需要额外证书 / 客户端支持，非必要不加。
- `sopt` / `vmpt` 是“自动”归属：只选 Xray 协议时不会启动 Sing-box。

## 其他省内存手段

1. 用 Alpine 或 Debian minimal，别用带桌面/面板的镜像。
2. 不要装宝塔、1Panel、Docker、MySQL；这套方案一个都不需要。
3. 关掉不需要的系统服务（如 snapd、unattended-upgrades 的常驻部分）。
4. 有 swap 的话保留 128–256MB 兜底，但别把 swap 当内存用。
5. 面板不使用时可以 `systemctl stop ams-panel`，需要时再开；节点不受影响。

## 常见内存问题

**OOM 杀进程**

```bash
dmesg | grep -i -E 'oom|killed process'
```

优先减少协议数量，而不是调大 `MemoryMax`。

**内核反复重启**

```bash
journalctl -u sb -n 80 --no-pager
```

如果是配置错误，`ams deploy` 重新生成；如果是内存被 `MemoryMax` 卡住，降低协议数。

**面板打开慢**

公网链路问题，不是面板逻辑；面板单页 18KB，无外部资源。可绑回环走 SSH 隧道。

## 无 systemd 的系统

OpenVZ / 部分 LXC 没有 systemd，argosbx 会回退 nohup + `@reboot` crontab：

- 没有 `Restart=always`，进程挂了不会自动拉起；
- 面板「服务」页无法启停，只能用 `ams start/stop/restart`；
- 内存限制只能靠系统 cgroup（如果容器允许）。

这种情况下更建议只开 2 个协议。

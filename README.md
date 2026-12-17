# ams-server-services · 小服务器搭建

面向 **128M 内存** 小 VPS / NAT 小鸡的节点服务器方案：原生 **Xray + Sing-box** 双内核 + **轻量管理面板**。

不装宝塔、不装 gost、不跑 watchdog、不用 Docker、不引入数据库——把内存留给内核。

```text
实测（Debian 12 精简容器，RSS）：面板 20MB + Xray 28MB + Sing-box 45MB
128M 小鸡建议只开 2 个协议（如 vlpt + hypt），常驻约 90MB，仍有约 35MB 余量。
```

---

## 一、这套东西是什么

| 组成 | 说明 |
|---|---|
| 节点内核 | [argosbx](https://github.com/yonggekkk/argosbx)（V26.11.20，原样集成，GPL-3.0） |
| 协议 | Vless / Vmess / Hysteria2 / Tuic / AnyTLS / Any-reality / Shadowsocks-2022 / Socks5 / Naiveproxy / Snell-V6 等 15 种 |
| 管理面板 | `panel/panel.py`，Python 标准库单文件，RSS 约 20MB；面板 = 服务器管理员，业务能力全部插件化 |
| 插件体系 | `plugins/<id>/plugin.json` 声明式清单：探测、菜单、动作、日志；未安装的插件不出现在菜单里 |
| 进程管理 | systemd（无 systemd 时回退 nohup） |
| 订阅 | 面板直接输出 Clash / Sing-box / 分享链接 / Base64，不额外跑 busybox httpd |
| 内存保护 | `GOMEMLIMIT` + `MemoryHigh/MemoryMax`，防止内核吃爆小鸡 |
| EasyTier 中继（可选） | `easytier-core --no-tun`，作为插件安装，管理页已并入面板 |

**默认安装只装管理面板，不装任何节点**（128M 机器先把面板跑稳，节点按需再加）。
需要节点时用 `--all` 装图中的推荐组合，或用 `--protocols` 自选：

| key | 协议 | 默认端口 | 内核 |
|---|---|---|---|
| `vlpt` | Vless-tcp-reality-vision | 29401 | Xray |
| `vxpt` | Vless-xhttp-enc | 29402 | Xray |
| `hypt` | Hysteria2 | 29400（UDP） | Sing-box |
| `arpt` | Any-reality | 29403 | Sing-box |
| `vmpt` | Vmess-ws | 29404 | Sing-box |

> 端口只是脚本默认值，NAT 小鸡请换成服务商实际放行的端口。
>
> 默认用 **原生二进制** 而不是 Docker 镜像：128M 机器光 Docker 守护进程就超过 100MB。
> 如果确实想用镜像方式，可直接使用上游镜像 `ygkkk/argosbx`，但本项目不把它作为默认路径。

**EasyTier 中继是可选组件**（默认不装）：适合需要内网穿透 / 组网的机器。
它的管理页已**并入 ams 面板的 EasyTier 页签**（不单独占端口）：概览 / 对端 / 路由 / 流量 / 连接 / 接入模板 / 自检 / 参数 / 日志。详见 [docs/easytier.md](docs/easytier.md)。

---

## 二、快速开始

```bash
git clone https://github.com/zhangsen0/ams-server-services.git
cd ams-server-services
sudo bash install.sh
```

交互模式会让你选节点（**直接回车 = 不装节点，仅面板**）、填端口、决定是否装 Argo / WARP。

全自动安装（服务器上一条命令装完，无交互、自动补依赖、端口被占自动让位、启动后自检）：

```bash
bash install.sh --auto --panel-port 26220 --public-host us-lax01.altare.global
```

- 依赖全自动：缺 `curl/python3/openssl/tar/gzip` 及 `coreutils/util-linux/procps` 等命令时，按缺失项精确补对应包（apt / apk / dnf / yum），装完复验。
- `--public-host` 只在打印地址/订阅时使用，NAT 或端口映射机器必填（否则退回探测到的出口公网 IP）。
- 重跑幂等：默认沿用已装配置的密码与会话密钥；要重置密码用 `--force` 或 `--panel-pass 新密码`。
- 重装默认**不动已部署节点**（不重建配置、不改端口）；要按现有 `/etc/ams/nodes.env` 重建，显式加 `--reapply`。
- 只装依赖：`bash install.sh --deps-only`。

非交互安装（推荐先 `--dry-run` 看一眼）：

```bash
# 仅面板
sudo bash install.sh --yes

# 先看摘要不落盘
sudo bash install.sh --dry-run --yes

# 面板 + 推荐 5 节点
sudo bash install.sh --yes --all --panel-port 18080

# 面板 + 自选节点 / 端口
sudo bash install.sh --yes \
  --protocols vlpt,hypt --ports 29401,29400 --panel-port 18080
```

装完面板后补装节点：`sudo /opt/ams/bin/ams apply --protocols vlpt,hypt`（面板里也能看到服务状态）。

安装完成后：

```bash
ams status        # 节点 + 服务 + 内存
ams nodes         # 分享链接
ams sub           # 订阅地址
```

面板地址、账号、随机密码会打印在终端，并保存到 `/root/ams-panel.txt`（600）。

---

## 三、自定义节点

### 安装时选择

```bash
# 只要两个节点，不装面板
sudo bash install.sh --yes --protocols vlpt,hypt --ports 29401,29400 --no-panel

# 全部节点（128M 不建议）
sudo bash install.sh --yes --protocols vlpt,xhpt,vxpt,vwpt,xupt,xcpt,hypt,tupt,anpt,arpt,sspt,nvpt,snpt,sopt,vmpt

# 固定 UUID / 名称前缀
sudo bash install.sh --yes --uuid 11111111-2222-3333-4444-555555555555 --name hk
```

### 安装后重配

```bash
ams apply --protocols vlpt,hypt,vmpt \
  --port vlpt=29401 --port hypt=29400 --port vmpt=29404 \
  --name hk
```

也可以直接在面板「部署」页勾选节点、改端口、提交。重建会短暂中断，约 10–40 秒。

全部协议 key：

```bash
awk -F'\t' '$1!~/^#/{printf "%-6s %-32s %s\n",$1,$2,$5}' lib/protocols.tsv
```

详见 [docs/protocols.md](docs/protocols.md)。

---

## 四、插件体系

面板只负责服务器管理：概览、系统服务、网络、账号、部署向导。
节点内核、Argo 隧道、WARP 出站、EasyTier 中继都是**插件**，在面板「插件」页安装 / 启停 / 卸载 / 看日志。

- 插件清单：`plugins/<id>/plugin.json`，声明状态探测、菜单页签、可执行动作、日志路径。
- 菜单随插件增减：没装节点就没有「节点」页签，没装 EasyTier 就没有「EasyTier」页签。
- 卸载必须输入插件 ID 确认；面板只按清单里的固定 argv 执行，不拼 shell。
- 新增插件：把 `plugins/<id>/plugin.json` 放进仓库（或直接放到 `$PREFIX/plugins/<id>/`），刷新面板即可。

完整规范见 [docs/plugins.md](docs/plugins.md)。

---

## 五、管理面板

默认 `http://<公网IP>:18080/`，账号 `admin`，密码见 `/root/ams-panel.txt`。

- **概览**：内存 / 负载 / 磁盘 / 运行时间、服务状态、节点状态
- **服务**：Xray / Sing-box / Cloudflared 启停与重启，显示 PID 和 RSS
- **EasyTier**：中继一键安装 / 启停 / 重启，概览、对端、路由、流量、连接、端口实测、接入模板、自检、进程、参数编辑与日志——原 etmgr 管理页的全部功能已并入面板，**不再单独监听端口**
- **节点**：分享链接、Clash / Sing-box / Base64 订阅地址，一键复制
- **日志**：journald 日志尾部，可切换内核与行数
- **部署**：勾选协议、改端口、改 UUID/前缀、Argo/WARP，实时查看部署日志
- **设置**：改面板密码、查看运行路径

面板只依赖 Python 3 标准库，没有前端构建、没有 CDN、没有数据库：

```text
HMAC 会话 Cookie + CSRF + 登录限速 + CSP + 无 shell 拼接
```

为了省内存，面板**不包含**文件管理、Web 终端、数据库、计划任务这些重功能；
需要改文件请用 SSH/SFTP，这也是 128M 机器更稳妥的做法。

如果不想把面板暴露公网：

```bash
sudo bash install.sh --yes --panel-bind 127.0.0.1
# 然后本地：ssh -L 18080:127.0.0.1:18080 root@你的服务器
```

详见 [docs/panel.md](docs/panel.md)。

---

## 六、内存怎么省的

| 组件 | 实测/常态 RSS | systemd 上限 |
|---|---|---|
| 管理面板 | 20MB | 48M |
| Xray（1 个 reality 节点） | 28MB | 56M |
| Sing-box（1 个 hy2 节点） | 45MB | 56M |
| Cloudflared（可选） | 15–25MB | 40M |

- 不装宝塔（原版光面板就 400MB+）、不装 gost、不跑 watchdog 轮询。
- 用 systemd `Restart=always` 代替守护脚本。
- Go 内核加 `GOMEMLIMIT=32MiB`，GC 更积极。
- 订阅由面板直接输出，省掉 busybox httpd。
- 默认只装面板（20MB）；加节点后 **128M 建议实际只开 2 个**（`vlpt` + `hypt` ≈ 93MB）；
  `--all` 的 5 个全开约 105–120MB，加上系统会直接触发 OOM。

详见 [docs/memory.md](docs/memory.md)。

---

## 七、常用命令

```bash
ams status                 # 总览
ams start|stop|restart xr  # 单服务（sb / argo / panel / all）
ams logs xr 100            # 日志
ams nodes                  # 分享链接
ams sub                    # 订阅地址
ams apply --dry-run ...    # 只打印将执行的 argosbx 命令
ams uninstall              # 卸载节点，保留 /opt/ams
ams uninstall --purge      # 连 /opt/ams 一起删
```

安装路径：

```text
/opt/ams/            程序（bin/ams、panel、vendor/argosbx、lib/protocols.tsv）
/etc/ams/nodes.env   节点配置（600）
/etc/ams/panel.env   面板配置（600）
/root/agsbx/         argosbx 运行目录（配置、内核、链接）
/var/log/ams/        面板与部署日志
```

---

## 八、端口与 NAT

- 所有节点端口都要在服务商 / 防火墙放行；NAT 小鸡必须使用商家映射的端口。
- Hysteria2 走 **UDP**；其余默认 TCP（xhttp-tls-UDP 例外）。
- Argo 隧道不需要放行入站端口，但会增加一个 cloudflared 进程和 15–25MB 内存，默认关闭。
- WARP 出站会多一个 WireGuard 出站，默认关闭。
- 装了 EasyTier 中继时，只需放行 **中继端口（默认 30168，TCP+UDP）**；管理页已内置于面板，不再单独占用端口。

| 组件 | 默认端口 | 可改 |
|---|---|---|
| 管理面板 | 18080 | `--panel-port` |
| EasyTier 中继 | 30168 (TCP+UDP) | `--et-port` |
| EasyTier RPC | 15888（仅 127.0.0.1） | `/etc/ams/easytier.env` |

---

## 九、安全提醒

- 面板密码是随机 16 位，别改成弱口令；不要把 `/root/ams-panel.txt` 发到公开场合。
- 节点分享链接等同于密码，泄露后任何人都能用你的出口。
- 公网面板建议加防火墙白名单，或绑定 `127.0.0.1` 走 SSH 隧道。
- 本仓库不保存任何节点口令；`/etc/ams/*.env` 在服务器上，权限 600。

---

## 十、升级与卸载

```bash
# 更新仓库后重新铺设程序（不动节点配置）
git pull && sudo bash install.sh --yes   # 会按当前 nodes.env 重建
# 或只更新面板
sudo install -m644 panel/panel.py /opt/ams/panel/panel.py
sudo systemctl restart ams-panel
```

```bash
ams uninstall            # 删除节点、EasyTier、systemd 单元、/etc/ams
ams uninstall --purge    # 再删 /opt/ams（含 easytier 二进制）
```

---

## 十一、目录结构

```text
install.sh                 一键安装 / 交互选择
bin/ams                    CLI：部署、状态、日志、订阅、卸载
lib/protocols.tsv          协议单一真源（key/内核/端口文件/默认端口）
lib/easytier-install.sh    EasyTier 安装逻辑（仅 --easytier 时调用）
panel/panel.py             单文件管理面板（插件宿主）
plugins/<id>/plugin.json   插件清单：探测/菜单/动作/日志
extras/easytier/           可选：中继 core 包装 + etmgr 数据层（供面板调用） + etctl
systemd/ams-panel.service  面板单元（内存上限 48M）
systemd/et.service         中继单元（可选，内存上限 96M）
vendor/argosbx/            原样集成的 argosbx（GPL-3.0）
config/                    配置样例
docs/                      协议、面板、内存、EasyTier、插件规范
```

---

## 十二、致谢与许可

- 节点安装逻辑来自 [yonggekkk/argosbx](https://github.com/yonggekkk/argosbx)，版本 `V26.11.20`，原样放在 `vendor/argosbx/`，未修改。
- argosbx 与本项目均以 **GPL-3.0** 发布，见 [LICENSE](LICENSE) 与 [vendor/argosbx/LICENSE](vendor/argosbx/LICENSE)。
- 面板、CLI、安装器为本仓库原创。

> 本项目只做服务器部署与运维，不提供任何节点或翻墙服务；请遵守所在地法律法规。

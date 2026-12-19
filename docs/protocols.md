# 协议与端口

单一真源：`lib/protocols.tsv`。安装器、CLI、面板都读它，改端口默认值只改这一处。

| key | 协议 | 内核 | 默认端口 | 传输 | 备注 |
|---|---|---|---|---|---|
| `vlpt` | Vless-tcp-reality-vision | Xray | 29401/TCP | TCP + Reality | **默认**；无需域名，Reality 伪装 |
| `xhpt` | Vless-xhttp-reality-enc | Xray | 29405/TCP | XHTTP + Reality | ENC 加密，抗量子 |
| `vxpt` | Vless-xhttp-enc | Xray | 29402/TCP | XHTTP | **默认**；支持 CDN |
| `vwpt` | Vless-ws-enc | Xray | 29406/TCP | WebSocket | 可套 CDN / Argo |
| `xupt` | Vless-xhttp-tls-UDP | Xray | 29407/UDP | XHTTP over TLS | 自签或 IP 证书 |
| `xcpt` | Vless-xhttp-tls-TCP | Xray | 29408/TCP | XHTTP over TLS | 自签或 IP 证书 |
| `hypt` | Hysteria2 | Sing-box | 29400/UDP | QUIC | **默认**；UDP 必须放行 |
| `tupt` | Tuic | Sing-box | 29409/UDP | QUIC | UDP |
| `anpt` | AnyTLS | Sing-box | 29410/TCP | TLS | 自签证书 |
| `arpt` | Any-reality | Sing-box | 29403/TCP | Reality | **默认** |
| `sspt` | Shadowsocks-2022 | Sing-box | 29411/TCP | TCP/UDP | 兼容性好 |
| `nvpt` | Naiveproxy | Sing-box | 29413/TCP | HTTP/2、HTTP/3 | 需要可信证书（IP 证书） |
| `snpt` | Snell-V6 | Sing-box | 29414/TCP | TCP | 客户端支持有限 |
| `sopt` | Socks5 | 自动 | 29412/TCP | TCP | 仅 Xray 或仅 Sing-box 时自动归属 |
| `vmpt` | Vmess-ws | 自动 | 29404/TCP | WebSocket | **默认**；可套 CDN / Argo |

## 推荐组合（`--all`）

图片中勾选的 5 个。**`install.sh` 不带参数时默认不装节点，只装面板**；要一次装齐这 5 个用 `--all`：

```text
vlpt 29401  Vless-tcp-reality-vision  Xray
vxpt 29402  Vless-xhttp-enc           Xray
hypt 29400  Hysteria2                 Sing-box
arpt 29403  Any-reality              Sing-box
vmpt 29404  Vmess-ws                  Sing-box
```

同时选中 Xray 与 Sing-box 协议时，两个内核都会启动；只选 Xray 协议时只启动 Xray，反之亦然（由 argosbx 自动判断）。

## 端口规则

1. 端口 1–65535，所有已选协议之间不能重复。
2. NAT 小鸡必须使用服务商已映射的端口，否则本机监听正常但公网不通。
3. Hysteria2 / Tuic / xhttp-tls-UDP 是 UDP，记得放行 UDP。
4. 改端口用 `ams deploy --port key=端口` 或面板「部署」页；改完会自动重建配置并重启内核。

## 需要域名 / 证书的协议

- `xhpt`、`vlpt`、`vxpt`、`arpt` 默认用 Reality，不需要自己的域名。
- `xupt`、`xcpt`、`anpt`、`nvpt` 使用 TLS，默认自签证书；Naiveproxy 需要客户端信任，建议用 IP 证书或域名证书。
- Argo 固定隧道需要 Cloudflare 域名 + Tunnel Token；临时隧道不需要。

## 客户端

- Clash / mihomo：面板「节点」页的 Clash 订阅
- Sing-box：面板「节点」页的 Sing-box 订阅
- V2rayN / v2rayNG / Throne / Shadowrocket：复制分享链接导入
- Snell-V6、Naiveproxy 仅部分客户端支持

> 协议行为由 argosbx 决定；本仓库只负责选择、部署和展示，不修改协议实现。

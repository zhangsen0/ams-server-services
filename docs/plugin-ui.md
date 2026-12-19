# 插件自带 UI 规范（AMS 1.14.0+，1.15.0 增补 docker 参考实现）

面板只做两件事：把插件的静态页按同源 iframe 塞进面板，把 `POST /api/plugin/api` 转发到插件的
命令。**页面长什么样、怎么交互、有什么校验，全在插件目录里。**

结果就是：加一个「文件管理」这种完整功能页，`panel.py` 一行都不用改。

---

## 1. 一眼看懂的数据流

```text
浏览器
  └─ iframe: GET /plugin-ui/file/ui/index.html
        └─ GET /plugin-ui/_shared/ui/ams.js      （SDK）
        └─ GET /api/csrf                         （拿 CSRF 令牌）
        └─ POST /api/plugin/api  {id, ep, payload}
              └─ 面板按 plugin.json 的 api[ep].cmd 起进程
                    └─ stdin=payload JSON, stdout=结果 JSON
```

- 面板不解析业务字段，**只认 `id` / `ep` / `payload`**；
- 插件返回 `{"error": "..."}` → 面板转 400，前端 `Ams.api()` 抛异常并 toast；
- 命令失败 / stdout 不是 JSON → 409。

---

## 2. 目录约定

```text
plugins/<id>/
├── plugin.json
├── run.sh              # 可选，install/apply/status/uninstall
├── api.py              # 可选，api 端点的实现（建议用 python3 标准库）
└── ui/
    ├── index.html      # 入口，plugin.json 里写 "ui": "ui/index.html"
    ├── app.js
    └── style.css
```

`plugin.json` 的最小声明：

```json
{
  "id": "file",
  "panel": {"tabs": [{"id": "file", "label": "文件", "ui": "ui/index.html"}]},
  "api": {
    "list": {"cmd": ["python3", "{{prefix}}/plugins/file/api.py", "list"], "timeout": 20}
  }
}
```

面板会自动给页签补两个字段（前端用它渲染，不要自己写死）：

```json
{"id": "file", "label": "文件", "ui": "ui/index.html",
 "key": "u-file-file", "ui_url": "/plugin-ui/file/ui/index.html"}
```

---

## 3. 静态资源路由 `GET /plugin-ui/<pid>/<rel>`

| 约束 | 值 |
|---|---|
| 插件范围 | 已安装或已登记的插件（`probe` 判定）+ `_shared` 共享目录 |
| 路径 | `realpath` 后必须落在 `plugins/<pid>/` 内，`..` 逃逸 → 404 |
| 扩展名白名单 | `.html .htm .css .js .mjs .json .svg .png .jpg .jpeg .gif .webp .ico .woff .woff2 .ttf .txt .map` |
| 单文件上限 | 4 MB |
| 缓存 | `Cache-Control: no-cache`（改完刷新生效，别指望浏览器缓存） |
| 安全头 | `X-Frame-Options: SAMEORIGIN` + `frame-ancestors 'self'` + CSP |

CSP 实际值：

```text
default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline';
img-src 'self' data: blob:; connect-src 'self'; form-action 'none'; base-uri 'none';
frame-ancestors 'self'
```

也就是说：**能内联 `<script>`/`<style>`，但不能引 CDN、不能发跨域请求**。
所以插件页要么零依赖，要么把库文件拷进 `ui/` 目录。

> 面板其余页面的 CSP 是 `frame-ancestors 'none'`（禁止被嵌）。允许 iframe 只针对
> `/plugin-ui/*`，且只允许同源嵌——不要把面板主页面拿去嵌。

---

## 4. 前端 SDK：`plugins/_shared/ui/ams.js`

```html
<link rel="stylesheet" href="/plugin-ui/_shared/ui/ams.css">
<script src="/plugin-ui/_shared/ui/ams.js"></script>
<script src="/plugin-ui/file/ui/app.js"></script>
```

加载顺序很重要：`ams.js` 先，业务脚本后。

### 4.1 API

| 方法 | 说明 |
|---|---|
| `Ams.pluginId` | 从 URL 的 `?plugin=<id>` 解析出的插件 id（面板会自动带上） |
| `Ams.init(opts)` | 可选；不调也能用，调了会补齐主题与 CSRF |
| `await Ams.api(ep, payload)` | 调 `POST /api/plugin/api`，返回 JSON；失败抛 `Error`（含 `status`） |
| `await Ams.uploadFile(dir, file, onProgress)` | 分片上传（默认 256KB/片），`onProgress(done, total)` |
| `await Ams.downloadFile(path, onProgress)` | 分片下载（512KB/片）并触发浏览器保存 |
| `Ams.csrf()` | 取/缓存 CSRF 令牌 |
| `Ams.toast(msg, ms)` | 右下角提示 |
| `Ams.esc(s)` | HTML 转义（拼 innerHTML 必须用） |
| `Ams.bytes(n)` | `1536 → 1.5 KB` |
| `Ams.time(ts)` | `1797674659 → 2026-12-19 18:04` |
| `Ams.applyTheme()` | 跟随面板的亮/暗主题 |

`Ams.api()` 遇到 401 会自动 `top.location = "/login"`，插件页不用处理登录态。

### 4.2 样式

`ams.css` 提供面板同款变量与组件：`.card` `.row` `.grow` `.small` `.muted` `.mono`
`.pill`（`.ok` / `.bad`）`.bar>i` `.mask`/`.dialog` `.empty` `.toolbar` `.mini`
（`.primary` / `.danger`）`table`。暗色是默认，`html[data-theme=light]` 切亮色。

自己写局部样式放 `ui/style.css`，别改 `_shared`（多插件共用）。

---

## 5. 分片上传 / 下载

面板请求体上限 1MB（超限 413 并断连），传输必须分片。参考实现 `plugins/file/api.py`：

```text
upload_begin  {path: 目标目录, name: 文件名, size: 总字节}
              → {upload_id, path}
upload_chunk  {upload_id, offset: 已写字节数, data: base64}
              → {offset: 新的已写字节数, dst}
              乱序（offset != 当前大小）直接报错，前端要按顺序发
upload_end    {upload_id, size}
              → {path, size}
download_chunk {path, offset, limit}
              → {data: base64, offset, size, eof}
```

要点：

- 服务端把分片追加到 `/tmp/.ams-upload-<id>.part`，`upload_end` 才 `os.replace` 到目标路径
  （原子落盘，不会出现半个文件）；
- `offset` 必须等于当前已写长度，避免并发/乱序把文件写坏；
- 大文件请走这条路，**不要**想着调大 1MB 上限。

---

## 6. 安全边界（写插件前必须认）

1. **插件代码等于 root**。面板以 root 跑，`api.cmd` 起的进程也是 root。装第三方插件前必须读一遍
   它的 `api.py`/`run.sh`——没有沙箱。
2. **不做字符串拼 shell**。业务参数一律走 stdin JSON；确实要拼命令时用 `shlex.quote`（python）
   或数组 argv（`subprocess.run([...])`，`shell=False`）。
3. **路径必须 realpath 后校验前缀**。软链接会逃逸，`os.path.realpath` + `startswith(root + "/")`；
   参考 `plugins/file/api.py` 的 `resolve()` / `guard_write()`。
4. **受保护路径**：`/proc /sys /dev` 只读，`/etc/shadow`、`/etc/sudoers`、`/boot`、`/root/.ssh` 等
   默认禁写（`PROTECTED` 集合），要放开得改代码，不能靠前端隐藏。
5. **压缩包炸弹/越界**：解压前逐个 member 校验 `realpath` 落在目标目录内，软链接再校一次；
   参考 `ep_extract`。
6. **CSP 禁止外链**：不要试图加载 CDN 脚本，会静默失败。

---

## 7. 自测

```bash
# 后端接口（不碰真实系统）
bash tools/test-plugins-api.sh

# 端到端：起临时面板，验证 /plugin-ui 路由、CSRF、大请求体、iframe 头
bash tools/test-plugin-ui.sh
```

`test-plugin-ui.sh` 会断言：

- `/api/plugins` 里 file/cron/monitor/docker 的 `panel_tabs[]` 都带 `ui_url`；
- 四个 UI 入口 200 且 `X-Frame-Options: SAMEORIGIN`；
- `_shared` 静态资源 200；
- 未登录访问 401、`..` 穿越 404、非白名单扩展名 404；
- `GET /api/csrf` 可用、`POST /api/plugin/api` 300KB 请求体成功。

---

## 8. 常见坑

| 现象 | 原因 |
|---|---|
| 页签点开空白 | `ui` 路径写错，或页面 404；`curl` 手测 `/plugin-ui/<id>/<ui>` |
| iframe 里 `fetch` 全部 403/401 | 忘了带 `X-CSRF`，或用 `Ams.api()` 之外的方式请求 |
| 引用 CDN 的库不生效 | CSP `default-src 'self'`；把库文件放进 `ui/` |
| 上传大文件 413 | 请求体超 1MB，必须分片 |
| `Ams.api` 一直报 400 | 插件未安装（`probe` 不通过）→ 面板拒绝转发 |
| 改了 js/css 不生效 | 静态资源 `no-cache`，但 iframe 可能还开着旧页面，`Ctrl+F5` 或重开页签 |
| `_shared` 资源 404 | 插件 id 正则不允许乱写；`_shared` 是白名单里的固定 id |

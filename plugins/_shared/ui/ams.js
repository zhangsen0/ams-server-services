/* AMS 插件前端 SDK —— 零依赖，iframe 内运行。
 *
 *   <link rel="stylesheet" href="/plugin-ui/_shared/ui/ams.css">
 *   <script src="/plugin-ui/_shared/ui/ams.js"></script>
 *   <script>
 *     Ams.init();                                  // 插件 id 从 ?plugin= 自动识别
 *     Ams.api("list", {path:"/root"}).then(d=>...); // → POST /api/plugin/api
 *   </script>
 *
 * 约定端点（可选实现，SDK 会自动用分片方式跑）：
 *   upload_begin {path,name,size} → {upload_id}
 *   upload_chunk {upload_id,offset,data} → {offset}
 *   upload_end   {upload_id} → {...}
 *   download_chunk {path,offset,limit} → {data,size,eof}
 */
(function (global) {
  "use strict";

  var state = { pid: "", csrf: "", theme: "" };

  function fromUrl() {
    try {
      var q = new URLSearchParams(location.search);
      if (q.get("plugin")) return q.get("plugin");
    } catch (e) {}
    var m = /^\/plugin-ui\/([a-z0-9_-]+)\//.exec(location.pathname || "");
    return m ? m[1] : "";
  }

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function toast(msg, ms) {
    var el = document.getElementById("toast");
    if (!el) {
      el = document.createElement("div");
      el.id = "toast";
      document.body.appendChild(el);
    }
    el.textContent = String(msg);
    el.classList.add("on");
    clearTimeout(el._t);
    el._t = setTimeout(function () { el.classList.remove("on"); }, ms || 2600);
  }

  function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }

  function applyTheme() {
    var t = "";
    try { t = localStorage.getItem("ams-theme") || ""; } catch (e) {}
    document.documentElement.dataset.theme = t === "dark" ? "dark" : "";
    state.theme = t;
  }

  async function csrfToken() {
    if (state.csrf) return state.csrf;
    var r = await fetch("/api/csrf", { credentials: "same-origin" });
    if (r.status === 401) { top.location = "/login"; throw new Error("未登录"); }
    if (!r.ok) throw new Error("无法获取会话令牌，请重新登录面板");
    var d = await r.json();
    state.csrf = d.csrf || "";
    return state.csrf;
  }

  async function post(path, payload) {
    var headers = { "Content-Type": "application/json" };
    if (path !== "/api/csrf") headers["X-CSRF"] = await csrfToken();
    var r = await fetch(path, {
      method: "POST",
      credentials: "same-origin",
      headers: headers,
      body: JSON.stringify(payload)
    });
    if (r.status === 401) { top.location = "/login"; throw new Error("未登录"); }
    var txt = await r.text(), data;
    try { data = JSON.parse(txt); } catch (e) { data = { error: txt }; }
    if (!r.ok || (data && data.error)) throw new Error((data && data.error) || ("HTTP " + r.status));
    return data;
  }

  async function api(ep, payload, opt) {
    var pid = (opt && opt.pid) || state.pid;
    if (!pid) throw new Error("Ams.init(插件id) 未调用");
    return post("/api/plugin/api", { id: pid, ep: ep, payload: payload == null ? {} : payload });
  }

  function b64ToBytes(b64) {
    var bin = atob(b64), out = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  function bytesToB64(bytes) {
    var s = "", step = 0x8000;
    for (var i = 0; i < bytes.length; i += step) {
      s += String.fromCharCode.apply(null, bytes.subarray(i, i + step));
    }
    return btoa(s);
  }

  /* 分片上传（默认 256KB/片）：任何插件只要实现 upload_begin/chunk/end 就能复用 */
  async function uploadFile(path, file, onProgress, chunkSize) {
    var CHUNK = chunkSize || 256 * 1024;
    var begin = await api("upload_begin", { path: path, name: file.name, size: file.size });
    var id = begin.upload_id;
    var offset = 0;
    while (offset < file.size) {
      var slice = file.slice(offset, Math.min(offset + CHUNK, file.size));
      var buf = new Uint8Array(await slice.arrayBuffer());
      await api("upload_chunk", { upload_id: id, offset: offset, data: bytesToB64(buf) });
      offset += buf.length;
      if (onProgress) onProgress(offset, file.size);
    }
    return api("upload_end", { upload_id: id, size: file.size });
  }

  /* 分片下载：先问总大小，再按片取，最后拼成 Blob 触发保存 */
  async function downloadFile(path, onProgress) {
    var CHUNK = 512 * 1024, parts = [], offset = 0, size = 0;
    for (;;) {
      var d = await api("download_chunk", { path: path, offset: offset, limit: CHUNK });
      var bytes = b64ToBytes(d.data || "");
      parts.push(bytes);
      offset += bytes.length;
      size = d.size || offset;
      if (onProgress) onProgress(offset, size);
      if (d.eof || !bytes.length) break;
    }
    var blob = new Blob(parts, { type: "application/octet-stream" });
    var a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = path.split("/").filter(Boolean).pop() || "download.bin";
    document.body.appendChild(a);
    a.click();
    setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
    return size;
  }

  function bytes(n) {
    n = Number(n || 0);
    if (n >= 1 << 30) return (n / (1 << 30)).toFixed(1) + " GB";
    if (n >= 1 << 20) return (n / (1 << 20)).toFixed(1) + " MB";
    if (n >= 1024) return (n / 1024).toFixed(0) + " KB";
    return n + " B";
  }

  function time(ts) {
    if (!ts) return "-";
    var d = new Date(Number(ts) * 1000);
    function p(x) { return (x < 10 ? "0" : "") + x; }
    return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate()) +
      " " + p(d.getHours()) + ":" + p(d.getMinutes());
  }

  function init(pid) {
    state.pid = pid || fromUrl();
    applyTheme();
    try {
      window.addEventListener("storage", function (e) { if (e.key === "ams-theme") applyTheme(); });
    } catch (e) {}
    return state.pid;
  }

  global.Ams = {
    init: init,
    get pluginId() { return state.pid; },
    api: api,
    post: post,
    uploadFile: uploadFile,
    downloadFile: downloadFile,
    csrf: csrfToken,
    esc: esc,
    toast: toast,
    bytes: bytes,
    time: time,
    sleep: sleep,
    applyTheme: applyTheme
  };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () { init(); });
  } else {
    init();
  }
})(window);

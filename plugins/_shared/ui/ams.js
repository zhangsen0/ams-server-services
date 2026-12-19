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

  /* ------------------------------------------------------------ 组件区
   * 目标：插件页面只写「数据 + 动作」，表格、表单、弹窗、轮询全用这里，
   * 每个插件 UI 控制在 200~300 行，不再各抄一套。
   */

  /* 表格：cols=[{k,label,w,cls,fmt(v,row)}]，fmt 返回值按 HTML 插入（调用方负责转义） */
  function table(opt) {
    opt = opt || {};
    var cols = opt.cols || [], rows = opt.rows || [];
    var head = cols.map(function (c) {
      return '<th' + (c.w ? ' style="width:' + esc(c.w) + '"' : "") + ">" + esc(c.label || c.k) + "</th>";
    }).join("");
    if (!rows.length) {
      return '<table><thead><tr>' + head + "</tr></thead><tbody><tr><td colspan=\"" +
        Math.max(1, cols.length) + '"><div class="empty">' + esc(opt.empty || "暂无数据") +
        "</div></td></tr></tbody></table>";
    }
    var body = rows.map(function (row) {
      return "<tr>" + cols.map(function (c) {
        var val = c.fmt ? c.fmt(row[c.k], row) : esc(row[c.k] == null ? "" : row[c.k]);
        return '<td' + (c.cls ? ' class="' + esc(c.cls) + '"' : "") + ">" + (val == null ? "" : val) + "</td>";
      }).join("") + "</tr>";
    }).join("");
    return '<table><thead><tr>' + head + "</tr></thead><tbody>" + body + "</tbody></table>";
  }

  /* 表单：spec=[{k,label,type,value,placeholder,hint,options,rows,required,mono}]
   * type: text/password/number/select/textarea/checkbox/static/hidden */
  function form(spec, values) {
    values = values || {};
    return (spec || []).map(function (f) {
      var k = esc(f.k), v = values[f.k] !== undefined ? values[f.k] : (f.value !== undefined ? f.value : "");
      var lab = f.label ? '<label for="f-' + k + '">' + esc(f.label) + (f.required ? ' <span class="danger-text">*</span>' : "") + "</label>" : "";
      var input;
      if (f.type === "textarea") {
        input = '<textarea id="f-' + k + '" data-k="' + k + '"' + (f.rows ? "" : ' style="min-height:90px"') + ">" + esc(v) + "</textarea>";
      } else if (f.type === "select") {
        input = '<select id="f-' + k + '" data-k="' + k + '">' + (f.options || []).map(function (o) {
          var ov = typeof o === "string" ? o : o.value, ol = typeof o === "string" ? o : (o.label || o.value);
          return '<option value="' + esc(ov) + '"' + (String(ov) === String(v) ? " selected" : "") + ">" + esc(ol) + "</option>";
        }).join("") + "</select>";
      } else if (f.type === "checkbox") {
        input = '<label class="row small" style="color:var(--text)"><input type="checkbox" data-k="' + k +
          '" style="width:auto"' + (v ? " checked" : "") + "> " + esc(f.hint || "启用") + "</label>";
        lab = f.label ? '<label>' + esc(f.label) + "</label>" : "";
      } else if (f.type === "static") {
        input = '<div class="mono small" style="padding:4px 0">' + esc(v) + "</div>";
      } else if (f.type === "hidden") {
        input = '<input type="hidden" data-k="' + k + '" value="' + esc(v) + '">';
        lab = "";
      } else {
        input = '<input id="f-' + k + '" data-k="' + k + '" type="' + esc(f.type || "text") + '" value="' + esc(v) +
          '"' + (f.placeholder ? ' placeholder="' + esc(f.placeholder) + '"' : "") +
          (f.mono ? ' class="mono"' : "") + ">";
      }
      return '<div class="field">' + lab + input +
        (f.hint && f.type !== "checkbox" ? '<div class="small muted">' + esc(f.hint) + "</div>" : "") + "</div>";
    }).join("");
  }

  /* 收集表单值：数字类型自动转 Number，需要保留空串的用 data-keep */
  function formData(root) {
    var out = {};
    (root || document).querySelectorAll("[data-k]").forEach(function (el) {
      var k = el.getAttribute("data-k");
      if (el.type === "checkbox") out[k] = el.checked;
      else if (el.type === "number") out[k] = el.value === "" ? "" : Number(el.value);
      else out[k] = el.value;
    });
    return out;
  }

  function closeModal() {
    var m = document.getElementById("ams-mask");
    if (m) m.classList.remove("on");
    if (state.pollTimer) { clearInterval(state.pollTimer); state.pollTimer = 0; }
    return false;
  }

  /* 弹窗：{title, body(HTML), buttons:[{text,cls,onClick,keep}], wide, onOpen} */
  function modal(opt) {
    opt = opt || {};
    var mask = document.getElementById("ams-mask");
    if (!mask) {
      mask = document.createElement("div");
      mask.id = "ams-mask";
      mask.className = "mask";
      mask.addEventListener("click", function (e) { if (e.target === mask) closeModal(); });
      document.body.appendChild(mask);
    }
    var btns = (opt.buttons || [{ text: "关闭" }]).map(function (b, i) {
      return '<button class="' + esc(b.cls || "") + '" data-btn="' + i + '">' + esc(b.text) + "</button>";
    }).join("");
    mask.innerHTML = '<div class="dialog' + (opt.wide ? ' wide' : "") + '">' +
      (opt.title ? "<h3>" + esc(opt.title) + "</h3>" : "") +
      '<div class="dlg-body">' + (opt.body || "") + "</div>" +
      '<div class="row" style="justify-content:flex-end;margin-top:14px">' + btns + "</div></div>";
    (opt.buttons || []).forEach(function (b, i) {
      mask.querySelector('[data-btn="' + i + '"]').addEventListener("click", function () {
        var self = this;
        if (b.onClick) {
          var r = b.onClick(mask);
          if (r && r.then) return busy(self, r);
          if (r === false) return;
        }
        if (!b.keep) closeModal();
      });
    });
    mask.classList.add("on");
    var first = mask.querySelector("input:not([type=hidden]),textarea,select");
    if (first && !opt.noFocus) setTimeout(function () { try { first.focus(); } catch (e) {} }, 30);
    if (opt.onOpen) opt.onOpen(mask);
    return mask;
  }

  /* 确认框：danger 用红按钮；needWord 要求输入指定词才能提交（删库/删站点用） */
  function confirmBox(opt) {
    opt = opt || {};
    var needWord = opt.needWord || "";
    var body = '<div style="margin-bottom:' + (needWord ? "10" : "0") + 'px">' + (opt.text || "确定继续？") + "</div>" +
      (needWord ? '<input data-k="__word" placeholder="输入 ' + esc(needWord) + ' 确认">' : "");
    return modal({
      title: opt.title || "确认操作",
      body: body,
      buttons: [
        { text: opt.cancel || "取消" },
        {
          text: opt.ok || "确定", cls: opt.danger ? "danger" : "primary",
          onClick: function (m) {
            if (needWord) {
              var box = m.querySelector('[data-k="__word"]');
              if (!box || box.value.trim() !== needWord) { toast("请准确输入 " + needWord); return false; }
            }
            return opt.onConfirm ? opt.onConfirm(m) : true;
          }
        }
      ]
    });
  }

  /* 轮询：页面不可见时自动暂停，回来立刻补一次 */
  function poll(fn, ms) {
    var stopped = false, timer = 0;
    var period = Math.max(1000, ms || 3000);
    function tick() {
      if (stopped) return;
      if (document.hidden) return;
      try { fn(); } catch (e) { console.error(e); }
    }
    timer = setInterval(tick, period);
    state.pollTimer = timer;
    function onVis() { if (!document.hidden) tick(); }
    document.addEventListener("visibilitychange", onVis);
    tick();
    return function stop() {
      stopped = true;
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onVis);
    };
  }

  /* 按钮忙碌态：禁用 + 转圈文案，promise 结束后恢复并 toast 错误 */
  function busy(btn, promise) {
    if (!btn || !btn.tagName) return promise;
    var html = btn.innerHTML;
    btn.disabled = true;
    btn.innerHTML = '<span class="spin"></span>' + html;
    var done = function (err) {
      btn.disabled = false;
      btn.innerHTML = html;
      if (err) toast(err.message || String(err), 4200);
    };
    if (promise && promise.then) return promise.then(function (r) { done(); return r; }, function (e) { done(e); throw e; });
    return promise;
  }

  function copy(text) {
    var s = String(text == null ? "" : text);
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(s).then(function () { toast("已复制"); }, function () { toast("复制失败，请手动选中"); });
    }
    var ta = document.createElement("textarea");
    ta.value = s; ta.style.position = "fixed"; ta.style.opacity = "0";
    document.body.appendChild(ta); ta.select();
    try { document.execCommand("copy"); toast("已复制"); } catch (e) { toast("复制失败"); }
    ta.remove();
  }

  /* 状态色块：map 把后端状态映射到 ok/bad，未命中落默认灰 */
  function pill(text, kind) {
    var k = kind === true ? "ok" : kind === false ? "bad" : (kind || "");
    return '<span class="pill ' + esc(k) + '">' + esc(text) + "</span>";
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
    applyTheme: applyTheme,
    // 组件区
    table: table,
    form: form,
    formData: formData,
    modal: modal,
    confirm: confirmBox,
    closeModal: closeModal,
    poll: poll,
    busy: busy,
    copy: copy,
    pill: pill
  };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () { init(); });
  } else {
    init();
  }
})(window);

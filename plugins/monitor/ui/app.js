/* 监控页：数据全部来自 plugins/monitor/api.py，前端不引任何第三方库。 */
(function () {
  "use strict";
  var $ = function (s) { return document.querySelector(s); };
  var esc = Ams.esc;
  var snap = null;
  var points = [];
  var timer = null;
  var busy = false;

  function bar(el, pct) {
    el.style.width = Math.min(100, Math.max(0, pct)) + "%";
    el.className = pct >= 90 ? "bad" : pct >= 75 ? "warn" : "";
  }

  /* -------------------------------------------------------- canvas 折线 */
  function drawChart(canvas, series, maxHint) {
    var dpr = window.devicePixelRatio || 1;
    var w = canvas.clientWidth || 300;
    var h = parseInt(canvas.getAttribute("height"), 10) || 120;
    canvas.width = w * dpr;
    canvas.height = h * dpr;
    var ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    // 网格
    ctx.strokeStyle = "rgba(255,255,255,.08)";
    ctx.lineWidth = 1;
    for (var g = 1; g < 4; g++) {
      var gy = h * g / 4;
      ctx.beginPath(); ctx.moveTo(0, gy); ctx.lineTo(w, gy); ctx.stroke();
    }
    var n = points.length;
    if (!n) {
      ctx.fillStyle = "rgba(255,255,255,.35)";
      ctx.font = "12px sans-serif";
      ctx.fillText("暂无历史采样（等第一个采样周期，或点「立即采样」）", 10, h / 2);
      return;
    }
    var max = maxHint || 100;
    series.forEach(function (s) { s.values.forEach(function (v) { if (v > max) max = v; }); });
    max = Math.max(max, 1);
    series.forEach(function (s) {
      ctx.strokeStyle = s.color;
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      s.values.forEach(function (v, i) {
        var x = n === 1 ? 0 : i / (n - 1) * (w - 2) + 1;
        var y = h - 2 - (v / max) * (h - 6);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      ctx.stroke();
    });
    ctx.fillStyle = "rgba(255,255,255,.45)";
    ctx.font = "11px sans-serif";
    ctx.fillText(max.toFixed(0), 4, 12);
  }

  function chartSeries() {
    return {
      c1: [
        { color: "#e35d6a", values: points.map(function (p) { return p.cpu || 0; }) },
        { color: "#4c8dff", values: points.map(function (p) { return p.mem || 0; }) }
      ],
      c2: [
        { color: "#3fbf7f", values: points.map(function (p) { return (p.rx || 0) / 1024; }) },
        { color: "#e8a33d", values: points.map(function (p) { return (p.tx || 0) / 1024; }) }
      ]
    };
  }

  function redraw() {
    var s = chartSeries();
    drawChart($("#c1"), s.c1, 100);
    drawChart($("#c2"), s.c2, 0);
  }

  /* ------------------------------------------------------------- 渲染 */
  function renderSnap(d) {
    snap = d;
    $("#cpu").textContent = d.cpu.usage.toFixed(1) + "%";
    bar($("#cpuBar"), d.cpu.usage);
    $("#cpuSub").textContent = d.cpu.cores + " 核 · iowait " + d.cpu.iowait + "% · 运行 " +
      Math.floor(d.uptime / 86400) + "d " + Math.floor(d.uptime % 86400 / 3600) + "h";

    $("#mem").textContent = d.mem.pct + "%";
    bar($("#memBar"), d.mem.pct);
    $("#memSub").textContent = Ams.bytes(d.mem.used) + " / " + Ams.bytes(d.mem.total) +
      (d.mem.swap_total ? " · swap " + Ams.bytes(d.mem.swap_used) + "/" + Ams.bytes(d.mem.swap_total) : " · 无 swap");

    $("#load").textContent = d.load.map(function (x) { return x.toFixed(2); }).join(" / ");
    $("#loadSub").textContent = "1 / 5 / 15 分钟";

    var worst = (d.disk || [])[0];
    if (worst) {
      $("#disk").textContent = worst.pct + "%";
      bar($("#diskBar"), worst.pct);
      $("#diskSub").textContent = worst.mount + " · 剩 " + Ams.bytes(worst.free);
    }
    $("#updated").textContent = "更新于 " + Ams.time(d.time).split(" ").pop();

    renderProcs();
    renderPorts(d.ports || []);
  }

  function renderProcs() {
    if (!snap) return;
    var key = $("#sortBy").value;
    var list = (snap.top || []).slice().sort(function (a, b) { return b[key] - a[key]; }).slice(0, 12);
    $("#procs").innerHTML = list.length ? list.map(function (p) {
      return "<tr><td class='mono small'>" + p.pid + "</td>" +
        "<td title=\"" + esc(p.cmd) + "\">" + esc(p.name) + "</td>" +
        "<td class='small muted'>" + esc(p.user || "-") + "</td>" +
        "<td>" + p.cpu.toFixed(1) + "</td>" +
        "<td>" + Ams.bytes(p.mem) + "</td></tr>";
    }).join("") : '<tr><td colspan="5" class="empty">无数据</td></tr>';
  }

  function renderPorts(list) {
    $("#portInfo").textContent = list.length + " 个";
    $("#ports").innerHTML = list.length ? list.map(function (p) {
      return "<tr><td class='mono'>" + p.port + "</td>" +
        "<td class='small muted'>" + p.proto + "</td>" +
        "<td class='mono small'>" + esc(p.addr) + "</td>" +
        "<td>" + (p.name ? esc(p.name) + ' <span class="small muted">#' + p.pid + "</span>" : "-") + "</td></tr>";
    }).join("") : '<tr><td colspan="4" class="empty">无监听端口</td></tr>';
  }

  function renderHist(d) {
    points = d.points || [];
    $("#histInfo").textContent = points.length ? points.length + " 点 · 最新 " +
      Ams.time(points[points.length - 1].t) : "无历史";
    redraw();
  }

  /* ------------------------------------------------------------- 拉取 */
  async function refresh(silent) {
    if (busy) return;
    busy = true;
    try {
      var d = await Ams.api("snapshot", {});
      renderSnap(d);
      if (!silent) Ams.toast("已刷新");
    } catch (e) {
      if (!silent) Ams.toast(e.message);
    }
    try { renderHist(await Ams.api("history", { limit: 288 })); } catch (e) { /* ignore */ }
    busy = false;
  }

  function autoOn() {
    var on = $("#auto").checked && !document.hidden;
    if (timer) { clearInterval(timer); timer = null; }
    if (on) timer = setInterval(function () { if (!document.hidden) refresh(true); }, 10000);
  }

  $("#refresh").onclick = function () { refresh(false); };
  $("#sampleBtn").onclick = async function () {
    try {
      await Ams.api("sample", {});
      renderHist(await Ams.api("history", { limit: 288 }));
      Ams.toast("已采样");
    } catch (e) { Ams.toast(e.message); }
  };
  $("#auto").onchange = autoOn;
  $("#sortBy").onchange = renderProcs;
  window.addEventListener("resize", redraw);
  document.addEventListener("visibilitychange", autoOn);

  refresh(true);
  autoOn();
})();

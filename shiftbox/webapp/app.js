/* 顺序换挡图形入口前端：薄客户端，所有仿真在 Python 核心按固定步长结算。 */
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const GEAR_COLORS = { 1: "#4f8cff", 2: "#22c3a6", 3: "#f5a623" };
  const TICKS_PER_BATCH = 6; // 100ms 一批 = 6 * (1/60)s

  let state = null;
  let expected = null;
  let running = true;
  let timer = null;
  let lastPulseCount = 0;
  let flashUntil = 0;
  let flashGear = null;
  let logPinned = true;
  let throttlePointer = false;
  let throttleKey = false;

  // ---------------------------------------------------------------- API
  async function api(path, body) {
    const opts = body === undefined
      ? { method: "GET" }
      : {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body || {}),
        };
    const res = await fetch(path, opts);
    const data = await res.json();
    if (!data.ok) throw new Error(data.error || "请求失败");
    return data;
  }

  let toastTimer = null;
  function toast(msg, isError) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.toggle("error", !!isError);
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.textContent = ""; }, 3200);
  }

  // ------------------------------------------------------------ rendering
  function fmt(n, digits) {
    if (n === null || n === undefined) return "—";
    return Number(n).toFixed(digits === undefined ? 1 : digits);
  }

  function render(s) {
    state = s;
    $("hud-tick").textContent = "tick " + s.tick;
    $("hud-time").textContent = s.time_s.toFixed(2) + " s";
    $("hud-distance").textContent = s.x_m.toFixed(1) + " / " + s.track_length_m + " m";
    $("hud-finish").classList.toggle("hidden", !s.finished);
    $("hud-speed").textContent = s.speed_kmh.toFixed(1);
    $("hud-rpm").textContent = Math.round(s.rpm).toString();
    $("hud-redline").textContent = Math.round(s.redline_rpm).toString();

    const gearBadge = $("hud-gear");
    gearBadge.textContent = s.gear;
    gearBadge.className = "gear-badge g" + s.gear + (s.phase === "shifting" ? " shift-pulse" : "");

    const phase = $("hud-phase");
    if (s.phase === "shifting") {
      phase.textContent = "离合分离 · 断扭";
      phase.className = "phase-badge shifting";
      $("hud-clutch-detail").textContent =
        "换挡周期剩余 " + s.shift_ticks_left + "/" + s.shift_cycle_ticks + " 步";
    } else {
      phase.textContent = "离合接合";
      phase.className = "phase-badge engaged";
      $("hud-clutch-detail").textContent =
        s.throttle > 0 ? "传动锁定 · 输出牵引" : "传动锁定 · 松油/制动";
    }

    const rpmPct = Math.max(0, Math.min(100, (s.rpm / s.redline_rpm) * 100));
    const fill = $("rpm-fill");
    fill.style.width = rpmPct + "%";
    fill.style.background = s.rpm > s.redline_rpm * 0.92
      ? "linear-gradient(90deg,#f5a623,#ff5470)"
      : "linear-gradient(90deg,#22c3a6,#4f8cff 60%,#f5a623 88%)";

    // 请求台账
    $("led-active").textContent = s.active
      ? s.active.from_gear + "→" + s.active.target_gear +
        "（" + s.active.input_id + "，预测 " + Math.round(s.active.predicted_rpm || 0) + " rpm）"
      : "无";
    $("led-queued").textContent = s.queued
      ? s.queued.from_gear + "→" + s.queued.target_gear + "（" + s.queued.input_id + "）"
      : "无";
    $("led-coalesced").textContent = s.queued_extra_presses + " 次";
    $("led-generation").textContent = "第 " + (s.clutch_generation || 0) + " 代";
    $("led-resent").textContent = (s.resent_edge_count || 0) + " 次";
    $("led-timer").textContent = s.phase === "shifting"
      ? s.shift_ticks_left + " 步" : "—";
    $("led-bound").textContent = s.gear_bound_input_id
      ? s.gear_bound_input_id + "（当前 " + s.gear + " 挡）"
      : "起步一挡（无换挡输入）";

    // 油门按钮高亮（键盘或指针按住，或服务端保持开度）
    const throttleActive = throttlePointer || throttleKey || s.live_throttle > 0.01;
    $("btn-throttle").classList.toggle("active", throttleActive);

    // 脉冲列表
    const pulseBox = $("pulse-list");
    if (s.pulses.length === 0) {
      pulseBox.innerHTML = '<div class="empty">尚无啮合脉冲</div>';
    } else {
      pulseBox.innerHTML = s.pulses.slice(-12).reverse().map((p) => (
        '<div class="pulse-item g' + p.gear + '">' +
          '<div class="p-head"><span>#' + p.pulse_seq + ' · t=' + p.tick + ' · 啮合 ' + p.gear + ' 挡</span>' +
          '<span>' + Math.round(p.reengage_rpm) + ' rpm</span></div>' +
          '<div class="p-sub">F=' + Math.round(p.wheel_force_n) + ' N · v=' + p.speed_mps.toFixed(2) +
          ' m/s · 输入 ' + p.input_id + '</div>' +
        '</div>'
      )).join("");
    }
    if (s.pulses.length > lastPulseCount) {
      const newest = s.pulses[s.pulses.length - 1];
      flashUntil = performance.now() + 550;
      flashGear = newest.gear;
    }
    lastPulseCount = s.pulses.length;

    // 事件日志（保留滚动位置）
    const log = $("event-log");
    const nearBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
    log.innerHTML = s.events.slice(-140).map((e) => (
      '<div class="log-line">' +
        '<span class="log-tick">t=' + e.tick + '</span>' +
        '<span class="log-kind kind-' + e.kind + '">' + e.kind + '</span>' +
        '<span class="log-msg">' + escapeHtml(e.message) + '</span>' +
      '</div>'
    )).join("");
    if (logPinned || nearBottom) log.scrollTop = log.scrollHeight;

    drawTrack(s);
  }

  function escapeHtml(str) {
    return String(str).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }

  // -------------------------------------------------------------- canvas
  const canvas = $("track-canvas");
  const ctx = canvas.getContext("2d");

  function resizeCanvas() {
    const dpr = window.devicePixelRatio || 1;
    const w = canvas.clientWidth || 900;
    const h = canvas.clientHeight || 240;
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }
  window.addEventListener("resize", () => { resizeCanvas(); if (state) drawTrack(state); });

  function drawTrack(s) {
    const W = canvas.clientWidth || 900;
    const H = canvas.clientHeight || 240;
    ctx.clearRect(0, 0, W, H);

    const x0 = 56, x1 = W - 40;
    const roadTop = H * 0.52, roadBottom = H * 0.86;
    const roadH = roadBottom - roadTop;

    // 背景网格
    ctx.fillStyle = "#0c1119";
    ctx.fillRect(0, 0, W, H);

    // 路面
    roundRect(ctx, x0 - 14, roadTop - 10, (x1 - x0) + 28, roadH + 20, 12);
    ctx.fillStyle = "#232a36";
    ctx.fill();

    // 距离刻度（每 10 m）
    const L = s.track_length_m || 120;
    ctx.font = "10px " + 'Consolas, monospace';
    ctx.textAlign = "center";
    for (let d = 0; d <= L; d += 10) {
      const x = x0 + (d / L) * (x1 - x0);
      ctx.strokeStyle = d === 0 || d === L ? "#e6edf7" : "#3a465c";
      ctx.lineWidth = d === 0 || d === L ? 3 : 1;
      ctx.beginPath();
      ctx.moveTo(x, roadTop - 4);
      ctx.lineTo(x, roadBottom + 4);
      ctx.stroke();
      ctx.fillStyle = "#8fa0b8";
      ctx.fillText(d + "m", x, roadBottom + 20);
    }

    // 中央虚线
    ctx.strokeStyle = "#4a5872";
    ctx.lineWidth = 2;
    ctx.setLineDash([14, 12]);
    ctx.beginPath();
    ctx.moveTo(x0, (roadTop + roadBottom) / 2);
    ctx.lineTo(x1, (roadTop + roadBottom) / 2);
    ctx.stroke();
    ctx.setLineDash([]);

    // 终点棋盘
    const fx = x1;
    const cell = 6;
    for (let r = 0; r < Math.ceil(roadH / cell); r++) {
      for (let c = 0; c < 2; c++) {
        ctx.fillStyle = ((r + c) % 2 === 0) ? "#e6edf7" : "#10151e";
        ctx.fillRect(fx - 2 + c * cell, roadTop + r * cell, cell, cell);
      }
    }
    ctx.fillStyle = "#cdd9ec";
    ctx.font = "bold 11px sans-serif";
    ctx.textAlign = "center";
    ctx.fillText("终点 " + L + "m", fx - 6, roadTop - 16);
    ctx.fillStyle = "#8fa0b8";
    ctx.font = "11px sans-serif";
    ctx.fillText("起点", x0 + 4, roadTop - 16);

    // 三个挡位提示旗（颜色与挡位一致）
    const flags = [
      { g: 1, at: 0.12, label: "一挡" },
      { g: 2, at: 0.42, label: "二挡" },
      { g: 3, at: 0.72, label: "三挡" },
    ];
    flags.forEach((f) => {
      const x = x0 + f.at * (x1 - x0);
      ctx.strokeStyle = GEAR_COLORS[f.g];
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.moveTo(x, roadTop - 8);
      ctx.lineTo(x, roadTop - 34);
      ctx.stroke();
      ctx.fillStyle = GEAR_COLORS[f.g];
      roundRect(ctx, x - 22, roadTop - 52, 44, 20, 6);
      ctx.fill();
      ctx.fillStyle = "#0b1018";
      ctx.font = "bold 11px sans-serif";
      ctx.fillText(f.label, x, roadTop - 38);
    });

    // 车辆位置
    const frac = Math.max(0, Math.min(1, s.x_m / L));
    const cx = x0 + frac * (x1 - x0);
    const cy = (roadTop + roadBottom) / 2;
    drawCar(cx, cy, s);

    // 啮合脉冲扩散环
    const now = performance.now();
    if (now < flashUntil) {
      const k = 1 - (flashUntil - now) / 550;
      ctx.strokeStyle = GEAR_COLORS[flashGear || s.gear];
      ctx.globalAlpha = 1 - k;
      ctx.lineWidth = 3;
      ctx.beginPath();
      ctx.arc(cx, cy, 26 + k * 34, 0, Math.PI * 2);
      ctx.stroke();
      ctx.globalAlpha = 1;
    }

    // 断扭标签
    if (s.phase === "shifting") {
      const a = 0.65 + 0.35 * Math.sin(now / 90);
      ctx.globalAlpha = a;
      ctx.fillStyle = "#f5a623";
      roundRect(ctx, cx - 40, cy - 66, 80, 22, 8);
      ctx.fill();
      ctx.fillStyle = "#1a1205";
      ctx.font = "bold 12px sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("断扭换挡中", cx, cy - 51);
      ctx.globalAlpha = 1;
    }
  }

  function drawCar(cx, cy, s) {
    const color = GEAR_COLORS[s.gear] || "#4f8cff";
    const w = 58, h = 20;
    ctx.save();
    ctx.translate(cx, cy);
    if (s.phase === "shifting") {
      ctx.setLineDash([5, 4]);
      ctx.strokeStyle = "rgba(245,166,35,.9)";
      ctx.lineWidth = 2;
      roundRect(ctx, -w / 2 - 3, -h / 2 - 4, w + 6, h + 8, 9);
      ctx.stroke();
      ctx.setLineDash([]);
    }
    // 车身
    const grad = ctx.createLinearGradient(0, -h / 2, 0, h / 2);
    grad.addColorStop(0, color);
    grad.addColorStop(1, shade(color, -28));
    roundRect(ctx, -w / 2, -h / 2, w, h, 8);
    ctx.fillStyle = grad;
    ctx.fill();
    // 座舱
    roundRect(ctx, -12, -h / 2 - 9, 26, 12, 5);
    ctx.fillStyle = "rgba(10,15,23,.85)";
    ctx.fill();
    // 车轮
    ctx.fillStyle = "#0a0f17";
    [-w / 2 + 10, w / 2 - 10].forEach((wx) => {
      ctx.beginPath();
      ctx.arc(wx, h / 2 + 2, 7, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = "#3a465c";
      ctx.beginPath();
      ctx.arc(wx, h / 2 + 2, 3, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = "#0a0f17";
    });
    // 挡位字
    ctx.fillStyle = "#0b1018";
    ctx.font = "bold 13px monospace";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(String(s.gear), 0, 1);
    ctx.restore();
    ctx.textBaseline = "alphabetic";
  }

  function roundRect(c, x, y, w, h, r) {
    r = Math.min(r, w / 2, h / 2);
    c.beginPath();
    c.moveTo(x + r, y);
    c.arcTo(x + w, y, x + w, y + h, r);
    c.arcTo(x + w, y + h, x, y + h, r);
    c.arcTo(x, y + h, x, y, r);
    c.arcTo(x, y, x + w, y, r);
    c.closePath();
  }

  function shade(hex, amt) {
    const n = parseInt(hex.slice(1), 16);
    let r = (n >> 16) + amt, g = ((n >> 8) & 255) + amt, b = (n & 255) + amt;
    r = Math.max(0, Math.min(255, r)); g = Math.max(0, Math.min(255, g)); b = Math.max(0, Math.min(255, b));
    return "#" + ((1 << 24) + (r << 16) + (g << 8) + b).toString(16).slice(1);
  }

  // --------------------------------------------------------- expected UI
  function renderExpected(data) {
    expected = data;
    const d = data.derived;
    const a = data.anchors;
    const rpmGroup = (title, key) => {
      const map = d[key] || {};
      return '<div class="exp-group"><h3>' + title + '</h3>' +
        [1, 2, 3].map((g) => {
          const v = map[g] ?? map[String(g)];
          const over = key === "locked_22_rpm_by_gear" && g === 1;
          return '<div class="exp-row"><span>' + g + ' 挡接合转速</span>' +
            '<b class="' + (over ? "over" : "") + '">' + (v ? Number(v).toFixed(2) : "—") + ' rpm' +
            (over ? " 超红线" : "") + '</b></div>';
        }).join("") + '</div>';
    };
    const forceGroup = '<div class="exp-group"><h3>平台扭矩 190 N·m 牵引脉冲力</h3>' +
      [1, 2, 3].map((g) => '<div class="exp-row"><span>' + g + ' 挡（总齿比 ' + d.total_ratios[g] + '）</span>' +
        '<b>' + Number(d.plateau_pulse_force_n_by_gear[g] || d.plateau_pulse_force_n_by_gear[String(g)]).toFixed(2) + ' N</b></div>').join("") +
      '<div class="exp-row"><span>锚点 二挡 / 三挡</span><b>' + a.plateau_force_gear2_n + ' / ' + a.plateau_force_gear3_n + ' N</b></div></div>';
    const constGroup = '<div class="exp-group"><h3>场景常量</h3>' +
      '<div class="exp-row"><span>轮径 / 轮半径</span><b>' + d.wheel_diameter_m + ' / ' + d.wheel_radius_m + ' m</b></div>' +
      '<div class="exp-row"><span>变速箱齿比 1/2/3</span><b>' + d.gearbox_ratios[1] + ' / ' + d.gearbox_ratios[2] + ' / ' + d.gearbox_ratios[3] + '</b></div>' +
      '<div class="exp-row"><span>换挡周期</span><b>' + d.shift_cycle_ticks + ' 步（0.30 s）</b></div>' +
      '<div class="exp-row"><span>红线 / 锚点 20 m/s 二挡</span><b>' + d.redline_rpm + ' / ' + a.locked_20_gear2_rpm + ' rpm</b></div></div>';
    $("expected-table").innerHTML = constGroup +
      rpmGroup("锁速 15 m/s（54 km/h）", "locked_15_rpm_by_gear") +
      rpmGroup("锁速 20 m/s（72 km/h）", "locked_20_rpm_by_gear") +
      rpmGroup("锁速 22 m/s（79.2 km/h）", "locked_22_rpm_by_gear") +
      forceGroup;
  }

  async function refreshSaves() {
    try {
      const data = await api("/api/saves");
      const sel = $("save-slot-select");
      const current = sel.value;
      sel.innerHTML = data.slots.length === 0
        ? '<option value="">（暂无存档）</option>'
        : data.slots.map((s) => '<option value="' + escapeHtml(s.name) + '">' +
            escapeHtml(s.name) + " · t=" + (s.tick ?? "?") + " · " + (s.gear ?? "?") + "挡</option>").join("");
      if (current && [...sel.options].some((o) => o.value === current)) sel.value = current;
    } catch (err) { /* 存档列表非关键 */ }
  }

  // ------------------------------------------------------------- actions
  async function shift(direction) {
    try {
      const s = await api("/api/shift", { direction });
      render(s);
    } catch (err) { toast(err.message, true); }
  }

  async function setThrottle(v) {
    try { await api("/api/throttle", { value: v }); } catch (err) { toast(err.message, true); }
  }

  function setRunning(next) {
    running = next;
    $("btn-pause").textContent = running ? "暂停（空格）" : "继续（空格）";
    if (running && !timer) {
      timer = setInterval(tickLoop, 100);
    } else if (!running && timer) {
      clearInterval(timer);
      timer = null;
    }
  }

  async function tickLoop() {
    if (!running) return;
    try {
      const s = await api("/api/advance", { ticks: TICKS_PER_BATCH });
      render(s);
    } catch (err) { /* 网络抖动时保留画面 */ }
  }

  async function doStep() {
    setRunning(false);
    try { render(await api("/api/step", {})); } catch (err) { toast(err.message, true); }
  }

  async function doReset() {
    try {
      throttlePointer = throttleKey = false;
      render(await api("/api/reset", {}));
      setRunning(true);
      toast("已重置到连续三挡短直道起点");
      refreshSaves();
    } catch (err) { toast(err.message, true); }
  }

  async function doSave() {
    const name = ($("save-name").value || "quicksave").trim();
    try {
      const s = await api("/api/save", { name });
      render(s);
      toast("已保存局面到 saves/" + name + ".json（tick=" + s.tick + "，" + s.gear + " 挡）");
      refreshSaves();
    } catch (err) { toast(err.message, true); }
  }

  async function doLoad(name) {
    try {
      const s = await api("/api/load", { name });
      render(s);
      setRunning(false);
      toast("已载入存档 " + name + "：实际 " + s.gear + " 挡，绑定 " + (s.gear_bound_input_id || "无"));
    } catch (err) { toast(err.message, true); }
  }

  async function playScript() {
    const key = $("script-select").value;
    try {
      const s = await api("/api/play-script", { key });
      render(s);
      setRunning(true);
      toast("开始播放练习脚本：" + key);
    } catch (err) { toast(err.message, true); }
  }

  // -------------------------------------------------------------- wiring
  function bind() {
    $("btn-up").addEventListener("click", (e) => { shift(1); e.currentTarget.blur(); });
    $("btn-down").addEventListener("click", (e) => { shift(-1); e.currentTarget.blur(); });
    $("btn-pause").addEventListener("click", (e) => { setRunning(!running); e.currentTarget.blur(); });
    $("btn-step").addEventListener("click", (e) => { doStep(); e.currentTarget.blur(); });
    $("btn-reset").addEventListener("click", (e) => { doReset(); e.currentTarget.blur(); });
    $("btn-save").addEventListener("click", doSave);
    $("btn-load-slot").addEventListener("click", () => {
      const name = $("save-slot-select").value || $("save-name").value || "quicksave";
      doLoad(name);
    });
    $("btn-play-script").addEventListener("click", (e) => { playScript(); e.currentTarget.blur(); });

    const throttleBtn = $("btn-throttle");
    throttleBtn.addEventListener("pointerdown", (e) => {
      e.preventDefault();
      throttlePointer = true;
      throttleBtn.setPointerCapture && throttleBtn.setPointerCapture(e.pointerId);
      setThrottle(1);
      if (state) { state.live_throttle = 1; render(state); }
    });
    const releasePointer = () => {
      if (!throttlePointer) return;
      throttlePointer = false;
      if (!throttleKey) setThrottle(0);
      if (state) { state.live_throttle = throttleKey ? 1 : 0; render(state); }
    };
    throttleBtn.addEventListener("pointerup", releasePointer);
    throttleBtn.addEventListener("pointercancel", releasePointer);
    throttleBtn.addEventListener("pointerleave", releasePointer);

    $("event-log").addEventListener("scroll", () => {
      const log = $("event-log");
      logPinned = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
    });

    document.addEventListener("keydown", (e) => {
      const tag = (e.target && e.target.tagName) || "";
      if (tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA") return;
      if (e.code === "ArrowUp" || e.code === "KeyU") {
        e.preventDefault();
        if (!e.repeat) shift(1);
      } else if (e.code === "ArrowDown" || e.code === "KeyD") {
        e.preventDefault();
        if (!e.repeat) shift(-1);
      } else if (e.code === "KeyW") {
        e.preventDefault();
        if (!e.repeat) {
          throttleKey = true;
          setThrottle(1);
          if (state) { state.live_throttle = 1; render(state); }
        }
      } else if (e.code === "Space") {
        e.preventDefault();
        if (!e.repeat) setRunning(!running);
      } else if (e.code === "KeyN") {
        e.preventDefault();
        if (!e.repeat) doStep();
      } else if (e.code === "KeyR") {
        e.preventDefault();
        if (!e.repeat) doReset();
      }
    });
    document.addEventListener("keyup", (e) => {
      if (e.code === "KeyW") {
        throttleKey = false;
        if (!throttlePointer) setThrottle(0);
        if (state) { state.live_throttle = throttlePointer ? 1 : 0; render(state); }
      }
    });
    window.addEventListener("blur", () => {
      throttlePointer = throttleKey = false;
      setThrottle(0);
    });
  }

  // ------------------------------------------------------------- bootstrap
  async function boot() {
    resizeCanvas();
    bind();
    try {
      const [s, exp] = await Promise.all([api("/api/state"), api("/api/expected")]);
      renderExpected(exp);
      render(s);
    } catch (err) {
      toast("无法连接仿真服务：" + err.message, true);
    }
    refreshSaves();
    setRunning(true); // 打开即开始：仿真按固定步长运行，等待玩家输入
  }

  document.addEventListener("DOMContentLoaded", boot);
})();

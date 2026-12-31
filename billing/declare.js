"use strict";

/**
 * 用量申报面板：21 根粗条（可调，5% 粒度）+ 100 根细条（PCHIP 插值预览，只读）。
 * 插值预览用 billing/pchip.js 在本地实时计算；权威插值与优化在服务端完成。
 */

(() => {
  const KNOT_COUNT = 21; // 0%, 5%, ..., 100%
  const KNOT_STEP = 5;
  const MIN_VALUE = 1;
  const MAX_VALUE = 100;
  const RESULT_POINTS = 101;

  const get = id => document.getElementById(id);
  const loginSection = get("login-section");
  const appSection = get("app-section");
  const loginForm = get("login-form");
  const loginUsername = get("login-username");
  const loginPassword = get("login-password");
  const loginButton = get("login-button");
  const loginStatus = get("login-status");
  const helloLine = get("hello-line");
  const notice = get("notice");
  const logoutButton = get("logout-button");
  const declarePanel = get("declare-panel");
  const declareState = get("declare-state");
  const chart = get("chart");
  const chartBadge = get("chart-badge");
  const nodeEditor = get("node-editor");
  const knotPrev = get("knot-prev");
  const knotNext = get("knot-next");
  const knotTitle = get("knot-title");
  const knotValue = get("knot-value");
  const knotRange = get("knot-range");
  const knotDec = get("knot-dec");
  const knotInc = get("knot-inc");
  const submitButton = get("submit-button");
  const clearButton = get("clear-button");
  const saveStatus = get("save-status");
  const publishedPanel = get("published-panel");
  const publishedMeta = get("published-meta");
  const publishedBody = get("published-body");

  let me = null;
  let values = defaultValues();
  let savedValues = null; // 服务器上已保存的值；null 表示从未提交过
  let savedUpdatedAt = null;
  let submitting = false;
  let ledgerColors = null; // memberId -> 看板配色（账本可读时才有）
  const bars = []; // 101 个 bar 元素，index = 百分比点
  const compactChart = window.matchMedia("(max-width: 44rem), (pointer: coarse)");
  let selectedKnot = 10; // 窄屏调节器当前选中的 5% 节点
  let dragging = -1;
  let chartRect = null;

  // 与账单看板（index.html）完全一致的颜色逻辑：按账本成员顺序取色板。
  const PALETTE = ["#368357", "#4b78ba", "#d58c32", "#8661a2", "#b95771", "#38888d", "#897940", "#67788d"];

  function node(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text != null) {
      if (text instanceof Node) element.append(text);
      else element.textContent = text;
    }
    return element;
  }

  function defaultValues() {
    // 默认曲线：50% 用量处完全满意，其余都是 1%。
    return Array.from({ length: KNOT_COUNT }, (_, index) => (index === 10 ? 100 : 1));
  }

  function colorForIndex(index) {
    return PALETTE[index] || `hsl(${Math.round(index * 137.5) % 360} 48% 45%)`;
  }

  async function loadLedgerColors() {
    // 尽力对齐看板配色：账本可读（未设看板共享密码）时按成员顺序取色；否则回退。
    try {
      const response = await fetch("api/ledger", { cache: "no-store" });
      if (!response.ok) return;
      const data = await response.json();
      const map = new Map();
      (data.members || []).forEach((member, index) => map.set(member.id, colorForIndex(index)));
      ledgerColors = map;
    } catch {
      ledgerColors = null;
    }
  }

  function colorForUser(username, memberIds, participants) {
    const memberId = memberIds ? memberIds[username] : null;
    if (ledgerColors && memberId && ledgerColors.has(memberId)) return ledgerColors.get(memberId);
    // 回退：按参与者用户名排序着色（稳定，但可能与看板不同）。
    const sorted = [...participants].sort();
    return colorForIndex(sorted.indexOf(username));
  }

  function clamp(value, low, high) {
    return Math.min(high, Math.max(low, value));
  }

  function fmtPct(value) {
    // 0.9487 -> "94.9%"；0.55 -> "55%"
    return `${Math.round(value * 1000) / 10}%`;
  }

  function fmtTime(iso) {
    const date = new Date(iso);
    return Number.isNaN(date.getTime()) ? iso : date.toLocaleString("zh-CN", { hour12: false });
  }

  function showNotice(message, tone = "") {
    notice.textContent = message;
    notice.dataset.tone = tone;
    notice.hidden = !message;
  }

  // ---- 图表 ----

  // 数值徽标：拖动、键盘聚焦或窄屏选中粗条时，在柱上方显示精确满意度（读屏走 aria-valuetext，徽标对读屏隐藏）。
  function showBadge(bar) {
    if (!bar || !chart.offsetParent) return;
    const knot = Number(bar.dataset.knot);
    if (Number.isNaN(knot)) return;
    chartBadge.textContent = `${values[knot]}%`;
    chartBadge.hidden = false;
    const rect = chart.getBoundingClientRect();
    const barRect = bar.getBoundingClientRect();
    const maxLeft = chart.clientWidth - chartBadge.offsetWidth - 3;
    const left = barRect.left + barRect.width / 2 - rect.left - chartBadge.offsetWidth / 2;
    chartBadge.style.left = `${clamp(Math.round(left), 3, Math.max(3, maxLeft))}px`;
    let top = barRect.top - rect.top - chartBadge.offsetHeight - 4;
    if (top < 3) top = 3;
    chartBadge.style.top = `${Math.round(top)}px`;
  }

  // 窄屏调节器：图只负责总览与点选，具体数值由原生 range / 加减按钮修改。
  function syncNodeEditor() {
    const knot = selectedKnot;
    const value = values[knot];
    knotTitle.textContent = `${knot * KNOT_STEP}% 用量处`;
    knotValue.textContent = `${value}%`;
    knotRange.value = String(value);
    knotRange.style.setProperty("--range-fill", `${((value - MIN_VALUE) / (MAX_VALUE - MIN_VALUE)) * 100}%`);
    knotRange.setAttribute("aria-label", `${knot * KNOT_STEP}% 用量处的满意度`);
    knotPrev.disabled = knot <= 0;
    knotNext.disabled = knot >= KNOT_COUNT - 1;
    knotDec.disabled = value <= MIN_VALUE;
    knotInc.disabled = value >= MAX_VALUE;
  }

  function selectKnot(knot, { badge = true } = {}) {
    selectedKnot = clamp(Math.round(knot), 0, KNOT_COUNT - 1);
    for (let index = 0; index < KNOT_COUNT; index += 1) {
      bars[index * KNOT_STEP].classList.toggle("selected", index === selectedKnot);
    }
    syncNodeEditor();
    if (compactChart.matches && badge) showBadge(bars[selectedKnot * KNOT_STEP]);
  }

  function applyChartMode() {
    const compact = compactChart.matches;
    chart.classList.toggle("is-compact", compact);
    nodeEditor.hidden = !compact;
    dragging = -1;
    chartRect = null;
    if (compact) {
      selectKnot(selectedKnot);
    } else {
      chartBadge.hidden = true;
    }
  }

  function buildChart() {
    for (let point = 0; point < RESULT_POINTS; point += 1) {
      const major = point % KNOT_STEP === 0;
      const bar = node("div", major ? "bar major" : "bar minor");
      bar.style.height = "1%";
      if (major) {
        const knot = point / KNOT_STEP;
        bar.dataset.knot = String(knot);
        bar.tabIndex = 0;
        bar.setAttribute("role", "slider");
        bar.setAttribute("aria-valuemin", String(MIN_VALUE));
        bar.setAttribute("aria-valuemax", String(MAX_VALUE));
        bar.setAttribute("aria-label", `用量比例 ${point}% 处的满意度`);
        bar.setAttribute("aria-orientation", "vertical");
        bar.addEventListener("focus", () => {
          selectKnot(knot, { badge: false });
          showBadge(bar);
        });
        bar.addEventListener("blur", () => {
          if (!compactChart.matches) chartBadge.hidden = true;
        });
        bar.addEventListener("keydown", event => {
          const delta = event.key === "ArrowUp" || event.key === "ArrowRight" ? 1
            : event.key === "ArrowDown" || event.key === "ArrowLeft" ? -1
              : event.key === "PageUp" ? KNOT_STEP : event.key === "PageDown" ? -KNOT_STEP : 0;
          const adjust = value => {
            setValue(knot, value);
            showBadge(bar);
          };
          if (delta) {
            event.preventDefault();
            adjust(clamp(values[knot] + delta, MIN_VALUE, MAX_VALUE));
          } else if (event.key === "Home") {
            event.preventDefault();
            adjust(MIN_VALUE);
          } else if (event.key === "End") {
            event.preventDefault();
            adjust(MAX_VALUE);
          }
        });
      }
      chart.append(bar);
      bars.push(bar);
    }

    // 桌面指针拖动：按住任意位置即开始，nearest 粗条跟随高度变化。
    // 窄屏 / 触屏不走这里：点选交给 click，避免和页面滚动、误触打架。
    const nearestKnot = clientX => {
      const ratio = ((clientX - chartRect.left) / chartRect.width) * 100;
      return clamp(Math.round(ratio / KNOT_STEP), 0, KNOT_COUNT - 1);
    };

    const valueAt = clientY =>
      clamp(Math.round(((chartRect.bottom - clientY) / chartRect.height) * 100), MIN_VALUE, MAX_VALUE);

    chart.addEventListener("pointerdown", event => {
      if (!me || submitting || compactChart.matches) return;
      chartRect = chart.getBoundingClientRect();
      const knot = event.target.dataset && event.target.dataset.knot != null
        ? Number(event.target.dataset.knot)
        : nearestKnot(event.clientX);
      dragging = knot;
      selectKnot(knot, { badge: false });
      chart.setPointerCapture(event.pointerId);
      setValue(knot, valueAt(event.clientY));
      showBadge(bars[knot * KNOT_STEP]);
      event.preventDefault();
    });

    chart.addEventListener("pointermove", event => {
      if (dragging < 0 || !chartRect) return;
      setValue(dragging, valueAt(event.clientY));
      showBadge(bars[dragging * KNOT_STEP]);
    });

    const stopDrag = () => {
      dragging = -1;
      chartRect = null;
      if (!compactChart.matches) chartBadge.hidden = true;
    };

    chart.addEventListener("pointerup", stopDrag);
    chart.addEventListener("pointercancel", stopDrag);

    chart.addEventListener("click", event => {
      if (!compactChart.matches || !me || submitting) return;
      chartRect = chart.getBoundingClientRect();
      const knot = event.target.dataset && event.target.dataset.knot != null
        ? Number(event.target.dataset.knot)
        : nearestKnot(event.clientX);
      selectKnot(knot);
    });
  }

  function setValue(knot, value) {
    value = clamp(Math.round(value), MIN_VALUE, MAX_VALUE);
    if (values[knot] === value) return;
    values[knot] = value;
    renderChart();
  }

  function renderChart() {
    // 粗条：申报值；细条：PCHIP 插值（百分比域，与 0-1 域等比）。
    const knotsX = [];
    for (let index = 0; index < KNOT_COUNT; index += 1) knotsX.push(index * KNOT_STEP);
    const targets = [];
    for (let point = 0; point < RESULT_POINTS; point += 1) targets.push(point);
    const curve = window.Pchip.evaluate(knotsX, values.slice(), targets);

    for (let point = 0; point < RESULT_POINTS; point += 1) {
      const bar = bars[point];
      const height = point % KNOT_STEP === 0 ? values[point / KNOT_STEP] : curve[point];
      bar.style.height = `${clamp(height, 0, 100)}%`;
      if (point % KNOT_STEP === 0) {
        const knot = point / KNOT_STEP;
        bar.setAttribute("aria-valuenow", String(values[knot]));
        bar.setAttribute("aria-valuetext", `${values[knot]}%`);
      }
    }

    const clean = savedValues !== null && values.every((value, index) => value === savedValues[index]);
    submitButton.disabled = clean || submitting;
    declareState.textContent = savedValues === null
      ? "尚未提交过申报"
      : clean ? "与服务器一致" : "有未保存的修改";
    syncNodeEditor();
    if (compactChart.matches) showBadge(bars[selectedKnot * KNOT_STEP]);
  }

  // ---- 公布结果 ----

  function renderPublished(published) {
    publishedMeta.textContent = "";
    publishedBody.textContent = "";
    if (!published) {
      publishedBody.append(node("p", "muted",
        "还没有公布的优化结果。提交申报后，管理员可手动发布，或等每天定时发布。"));
      return;
    }
    publishedMeta.textContent =
      `公布于 ${fmtTime(published.at)} · ${published.trigger === "auto" ? "定时发布" : "管理员手动发布"}`;

    const result = published.result || {};
    const chips = node("p", "summary-chips");
    const add = (label, value) => {
      const item = node("span", "summary-chip");
      item.append(node("span", "", label), node("b", "", value));
      chips.append(item);
    };
    add("总体满意度（几何平均）：", fmtPct(result.geomean ?? 0));
    add("最小个人满意度：", fmtPct(result.minSatisfaction ?? 0));
    add("参与人数：", String((result.participants || []).length));
    publishedBody.append(chips);

    // 与账单看板同款的水平比例条：一根条按各人分配比例堆叠多色（q 为整数百分点，合计 100），
    // 具体数字放在条下方的图例里，配色与看板成员保持一致。
    const participants = result.participants || [];
    if (!participants.length) return;
    const bar = node("div", "result-bar");
    bar.setAttribute("aria-hidden", "true");
    const legend = node("ul", "result-legend");
    for (const username of participants) {
      const q = (result.q || {})[username] ?? 0;
      const satisfaction = (result.satisfaction || {})[username] ?? 0;
      const color = colorForUser(username, result.memberIds, participants);
      if (q > 0) {
        const segment = node("span", "segment");
        segment.style.width = `${q}%`;
        segment.style.setProperty("--member-color", color);
        bar.append(segment);
      }
      const item = node("li", username === (me && me.username) ? "result-identity self" : "result-identity", username);
      item.style.setProperty("--member-color", color);
      item.append(node("span", "points-label", `${q}% · 满意度 ${fmtPct(satisfaction)}`));
      legend.append(item);
    }
    const list = node("div", "result-list");
    list.append(bar, legend);
    publishedBody.append(list);
  }

  // ---- 数据加载与提交 ----

  async function readJson(response) {
    try {
      return await response.json();
    } catch {
      return null;
    }
  }

  async function loadMe() {
    let response;
    try {
      response = await fetch("api/declare/me", { cache: "no-store" });
    } catch {
      showNotice("无法连接服务器。", "error");
      return;
    }
    if (response.status === 401) {
      enterLoggedOut();
      return;
    }
    if (!response.ok) {
      showNotice(`加载失败（HTTP ${response.status}）。`, "error");
      return;
    }
    me = await response.json();
    await enterLoggedIn();
  }

  function enterLoggedOut() {
    me = null;
    appSection.hidden = true;
    loginSection.hidden = false;
    loginPassword.value = "";
    loginUsername.focus();
  }

  async function enterLoggedIn() {
    loginSection.hidden = true;
    appSection.hidden = false;
    showNotice("");
    helloLine.textContent = `已登录：${me.username}。`;

    const declaration = me.declaration;
    if (declaration && Array.isArray(declaration.values)) {
      values = declaration.values.map(value => clamp(Math.round(value), MIN_VALUE, MAX_VALUE));
      savedValues = values.slice();
      savedUpdatedAt = declaration.updatedAt || null;
    } else {
      values = defaultValues();
      savedValues = null;
      savedUpdatedAt = null;
    }
    saveStatus.textContent = savedUpdatedAt ? `上次提交：${fmtTime(savedUpdatedAt)}` : "";
    // 打开面板时把调节器定位到当前最满意的节点（通常是 100% 那一档）。
    selectedKnot = Math.max(0, values.indexOf(Math.max(...values)));

    const canDeclare = Boolean(me.memberId);
    declarePanel.hidden = !canDeclare;
    if (!canDeclare) {
      showNotice("当前账户未绑定成员，只能查看公布结果；如需申报请联系管理员。", "error");
    }
    applyChartMode();
    renderChart();
    await loadLedgerColors();
    renderPublished(me.published);
  }

  loginForm.addEventListener("submit", async event => {
    event.preventDefault();
    if (loginButton.disabled) return;
    const username = loginUsername.value.trim();
    const password = loginPassword.value;
    loginPassword.value = "";
    loginButton.disabled = true;
    loginStatus.dataset.tone = "";
    loginStatus.textContent = "正在登录…";
    try {
      const response = await fetch("api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password }),
      });
      if (response.status === 429) {
        loginStatus.dataset.tone = "error";
        loginStatus.textContent = "尝试次数过多，请稍后再试。";
        return;
      }
      if (response.status === 401) {
        loginStatus.dataset.tone = "error";
        loginStatus.textContent = "用户名或密码不正确。";
        return;
      }
      if (!response.ok) {
        loginStatus.dataset.tone = "error";
        loginStatus.textContent = `登录失败（HTTP ${response.status}）。`;
        return;
      }
      loginStatus.textContent = "";
      await loadMe();
    } catch {
      loginStatus.dataset.tone = "error";
      loginStatus.textContent = "无法连接服务器。";
    } finally {
      loginButton.disabled = false;
    }
  });

  clearButton.addEventListener("click", () => {
    if (submitting || !me || !me.memberId) return;
    values = values.map(() => MIN_VALUE);
    renderChart();
  });

  submitButton.addEventListener("click", async () => {
    if (submitButton.disabled || submitting) return;
    if (!values.includes(100)) {
      saveStatus.dataset.tone = "error";
      saveStatus.textContent = "至少要有一个用量比例的满意度为 100%。";
      return;
    }
    submitting = true;
    submitButton.disabled = true;
    saveStatus.dataset.tone = "";
    saveStatus.textContent = "正在提交…";
    try {
      const response = await fetch("api/declare/me", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ values }),
      });
      if (response.status === 401) {
        saveStatus.dataset.tone = "error";
        saveStatus.textContent = "";
        showNotice("登录已过期，请重新登录。", "error");
        enterLoggedOut();
        return;
      }
      if (response.status === 400) {
        const info = await readJson(response);
        saveStatus.dataset.tone = "error";
        saveStatus.textContent = info?.error || "申报数据无效。";
        return;
      }
      if (!response.ok) {
        saveStatus.dataset.tone = "error";
        saveStatus.textContent = `提交失败（HTTP ${response.status}）。`;
        return;
      }
      const info = await readJson(response);
      savedValues = values.slice();
      savedUpdatedAt = info?.declaration?.updatedAt || savedUpdatedAt;
      saveStatus.textContent = `已保存 ${fmtTime(savedUpdatedAt || new Date().toISOString())}`;
      renderChart();
    } catch {
      saveStatus.dataset.tone = "error";
      saveStatus.textContent = "无法连接服务器，提交未完成。";
    } finally {
      submitting = false;
      renderChart();
    }
  });

  logoutButton.addEventListener("click", async () => {
    try {
      await fetch("api/auth/logout", { method: "POST" });
    } catch {
      // 无所谓：本地状态照常清除
    }
    location.reload();
  });

  // 窄屏节点调节器
  knotPrev.addEventListener("click", () => selectKnot(selectedKnot - 1));
  knotNext.addEventListener("click", () => selectKnot(selectedKnot + 1));
  knotRange.addEventListener("input", () => setValue(selectedKnot, Number(knotRange.value)));
  knotDec.addEventListener("click", () => setValue(selectedKnot, values[selectedKnot] - 1));
  knotInc.addEventListener("click", () => setValue(selectedKnot, values[selectedKnot] + 1));
  if (compactChart.addEventListener) compactChart.addEventListener("change", applyChartMode);
  else compactChart.addListener(applyChartMode);

  let resizeFrame = 0;
  window.addEventListener("resize", () => {
    if (!compactChart.matches || resizeFrame) return;
    resizeFrame = requestAnimationFrame(() => {
      resizeFrame = 0;
      if (compactChart.matches) showBadge(bars[selectedKnot * KNOT_STEP]);
    });
  });

  window.addEventListener("beforeunload", event => {
    const clean = savedValues !== null && values.every((value, index) => value === savedValues[index]);
    if (me && me.memberId && !clean) {
      event.preventDefault();
      event.returnValue = "";
    }
  });

  buildChart();
  applyChartMode();
  loadMe();
})();

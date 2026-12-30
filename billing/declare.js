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
  const adminLink = get("admin-link");
  const helloLine = get("hello-line");
  const notice = get("notice");
  const logoutButton = get("logout-button");
  const declarePanel = get("declare-panel");
  const declareState = get("declare-state");
  const chart = get("chart");
  const submitButton = get("submit-button");
  const saveStatus = get("save-status");
  const publishedPanel = get("published-panel");
  const publishedMeta = get("published-meta");
  const publishedBody = get("published-body");

  let me = null;
  let values = defaultValues();
  let savedValues = null; // 服务器上已保存的值；null 表示从未提交过
  let savedUpdatedAt = null;
  let submitting = false;
  const bars = []; // 121 个 bar 元素，index = 百分比点

  function node(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text != null) element.textContent = text;
    return element;
  }

  function defaultValues() {
    // 默认曲线：满意度 ≈ 自己拿到的比例（0% 处夹到最小值 1%）。
    return Array.from({ length: KNOT_COUNT }, (_, index) =>
      Math.min(MAX_VALUE, Math.max(MIN_VALUE, index * KNOT_STEP)));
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
        bar.addEventListener("keydown", event => {
          const delta = event.key === "ArrowUp" || event.key === "ArrowRight" ? 1
            : event.key === "ArrowDown" || event.key === "ArrowLeft" ? -1
              : event.key === "PageUp" ? KNOT_STEP : event.key === "PageDown" ? -KNOT_STEP : 0;
          if (delta) {
            event.preventDefault();
            setValue(knot, clamp(values[knot] + delta, MIN_VALUE, MAX_VALUE));
          } else if (event.key === "Home") {
            event.preventDefault();
            setValue(knot, MIN_VALUE);
          } else if (event.key === "End") {
            event.preventDefault();
            setValue(knot, MAX_VALUE);
          }
        });
      }
      chart.append(bar);
      bars.push(bar);
    }

    // 指针拖动：按住任意位置即开始，nearest 粗条跟随高度变化。
    let dragging = -1;
    let chartRect = null;

    const nearestKnot = clientX => {
      const ratio = ((clientX - chartRect.left) / chartRect.width) * 100;
      return clamp(Math.round(ratio / KNOT_STEP), 0, KNOT_COUNT - 1);
    };

    const valueAt = clientY =>
      clamp(Math.round(((chartRect.bottom - clientY) / chartRect.height) * 100), MIN_VALUE, MAX_VALUE);

    chart.addEventListener("pointerdown", event => {
      if (!me || submitting) return;
      chartRect = chart.getBoundingClientRect();
      const knot = event.target.dataset && event.target.dataset.knot != null
        ? Number(event.target.dataset.knot)
        : nearestKnot(event.clientX);
      dragging = knot;
      chart.setPointerCapture(event.pointerId);
      setValue(knot, valueAt(event.clientY));
      event.preventDefault();
    });

    chart.addEventListener("pointermove", event => {
      if (dragging < 0 || !chartRect) return;
      setValue(dragging, valueAt(event.clientY));
    });

    const stopDrag = () => {
      dragging = -1;
      chartRect = null;
    };

    chart.addEventListener("pointerup", stopDrag);
    chart.addEventListener("pointercancel", stopDrag);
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
    chips.append(
      node("span", "", "总体满意度（几何平均）："), node("b", "", fmtPct(result.geomean ?? 0)),
      node("span", "", "最小个人满意度："), node("b", "", fmtPct(result.minSatisfaction ?? 0)),
      node("span", "", "参与人数："), node("b", "", String((result.participants || []).length)),
    );
    publishedBody.append(chips);

    const table = node("table");
    const head = node("tr");
    for (const label of ["用户", "分配比例", "所得满意度"]) {
      const cell = node("th", label === "用户" ? "" : "num", label);
      cell.scope = "col";
      head.append(cell);
    }
    const thead = node("thead");
    thead.append(head);
    table.append(thead);
    const tbody = node("tbody");
    for (const username of result.participants || []) {
      const row = node("tr", username === (me && me.username) ? "self" : "");
      row.append(
        node("td", "", username),
        node("td", "num", `${result.q ? result.q[username] : 0}%`),
        node("td", "num", fmtPct((result.satisfaction || {})[username] ?? 0)),
      );
      tbody.append(row);
    }
    table.append(tbody);
    publishedBody.append(table);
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
    enterLoggedIn();
  }

  function enterLoggedOut() {
    me = null;
    appSection.hidden = true;
    loginSection.hidden = false;
    loginPassword.value = "";
    loginUsername.focus();
  }

  function enterLoggedIn() {
    loginSection.hidden = true;
    appSection.hidden = false;
    showNotice("");
    adminLink.hidden = me.role !== "admin";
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

    const canDeclare = Boolean(me.memberId);
    declarePanel.hidden = !canDeclare;
    if (!canDeclare) {
      showNotice("当前账户未绑定成员，只能查看公布结果；如需申报请联系管理员。", "error");
    }
    renderChart();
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

  submitButton.addEventListener("click", async () => {
    if (submitButton.disabled || submitting) return;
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

  window.addEventListener("beforeunload", event => {
    const clean = savedValues !== null && values.every((value, index) => value === savedValues[index]);
    if (me && me.memberId && !clean) {
      event.preventDefault();
      event.returnValue = "";
    }
  });

  buildChart();
  loadMe();
})();

"use strict";

/**
 * 申报管理面板：账户管理、申报一览、优化结果预览与发布、发布历史。
 * 与账本录入面板（admin.html）相互独立，只共享账户系统与静态资源风格。
 */

(() => {
  const get = id => document.getElementById(id);
  const loginSection = get("login-section");
  const appSection = get("app-section");
  const loginForm = get("login-form");
  const loginUsername = get("login-username");
  const loginPassword = get("login-password");
  const loginButton = get("login-button");
  const loginStatus = get("login-status");
  const notice = get("notice");
  const logoutButton = get("logout-button");
  const draftBody = get("draft-body");
  const publishButton = get("publish-button");
  const publishedBody = get("published-body");
  const publishHour = get("publish-hour");
  const publishHourSave = get("publish-hour-save");
  const historyBody = get("history-body");
  const accountsBody = get("accounts-body");
  const accountForm = get("account-form");
  const newUsername = get("new-username");
  const newPassword = get("new-password");
  const newRole = get("new-role");
  const newMember = get("new-member");
  const newMemberField = get("new-member-field");
  const accountCreate = get("account-create");
  const declarationsBody = get("declarations-body");
  const declarationsMeta = get("declarations-meta");
  const passwordDialog = get("password-dialog");
  const passwordForm = get("password-form");
  const passwordTarget = get("password-target");
  const passwordInput = get("password-input");
  const passwordStatus = get("password-status");
  const passwordSave = get("password-save");
  const passwordCancel = get("password-cancel");

  let me = null;
  let overview = null;
  let ledgerMembers = []; // [{id, name}]
  let memberColors = new Map(); // memberId -> 看板配色（按账本成员顺序）
  let resetTarget = null;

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

  function colorForIndex(index) {
    return PALETTE[index] || `hsl(${Math.round(index * 137.5) % 360} 48% 45%)`;
  }

  function fmtPct(value) {
    return `${Math.round((value ?? 0) * 1000) / 10}%`;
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

  async function readJson(response) {
    try {
      return await response.json();
    } catch {
      return null;
    }
  }

  function memberName(memberId) {
    if (!memberId) return "—";
    const member = ledgerMembers.find(item => item.id === memberId);
    return member ? `${member.name}（${memberId}）` : memberId;
  }

  // ---- 通用表格 ----

  function buildTable(headers, rows) {
    const table = node("table");
    const thead = node("thead");
    const headRow = node("tr");
    for (const [label, className] of headers) {
      const cell = node("th", className, label);
      cell.scope = "col";
      headRow.append(cell);
    }
    headRow.append(node("th", "actions-cell", ""));
    thead.append(headRow);
    table.append(thead, node("tbody"));
    const tbody = table.querySelector("tbody");
    for (const row of rows) tbody.append(row);
    const wrap = node("div", "table-wrap");
    wrap.append(table);
    return wrap;
  }

  function summaryChips(result, extraLabel, extraValue) {
    const chips = node("p", "summary-chips");
    const add = (label, value) => {
      const item = node("span", "summary-chip");
      item.append(node("span", "", label), node("b", "", value));
      chips.append(item);
    };
    add("总体满意度（几何平均）：", fmtPct(result.geomean));
    add("最小个人满意度：", fmtPct(result.minSatisfaction));
    add("参与人数：", String((result.participants || []).length));
    if (extraLabel) add(extraLabel, extraValue);
    return chips;
  }

  // 与账单看板同款的水平比例条：一根条按各人分配比例堆叠多色（q 为整数百分点，合计 100），
  // 具体数字放在条下方的图例里，配色与账本成员保持一致。
  function resultList(result) {
    const wrap = node("div", "result-list");
    const participants = result.participants || [];
    const sorted = [...participants].sort();
    if (!participants.length) return wrap;
    const bar = node("div", "result-bar");
    bar.setAttribute("aria-hidden", "true");
    const legend = node("ul", "result-legend");
    for (const username of participants) {
      const memberId = result.memberIds ? result.memberIds[username] : null;
      const color = (memberId && memberColors.get(memberId)) || colorForIndex(sorted.indexOf(username));
      const q = (result.q || {})[username] || 0;
      if (q > 0) {
        const segment = node("span", "segment");
        segment.style.width = `${q}%`;
        segment.style.setProperty("--member-color", color);
        bar.append(segment);
      }
      const item = node("li", username === (me && me.username) ? "result-identity self" : "result-identity", username);
      item.style.setProperty("--member-color", color);
      item.append(node("span", "points-label", `${q}% · 满意度 ${fmtPct((result.satisfaction || {})[username])}`));
      legend.append(item);
    }
    wrap.append(bar, legend);
    return wrap;
  }

  // ---- 渲染 ----

  function renderDraft() {
    draftBody.textContent = "";
    const draft = overview.draft;
    if (!draft) {
      draftBody.append(node("p", "muted", "还没有任何申报，无法计算优化结果。"));
      return;
    }
    if (draft.error) {
      draftBody.append(node("p", "muted", `计算失败：${draft.error}`));
      return;
    }
    draftBody.append(summaryChips(draft));
    draftBody.append(resultList(draft));
  }

  function renderPublished() {
    publishedBody.textContent = "";
    const published = overview.published;
    if (!published) {
      publishedBody.append(node("p", "muted", "尚未发布过优化结果。可点击「立即发布」，或等每日定时发布。"));
      return;
    }
    publishedBody.append(node("p", "muted",
      `公布于 ${fmtTime(published.at)} · ${published.trigger === "auto" ? "定时发布" : "管理员手动发布"}`));
    publishedBody.append(summaryChips(published.result, "快照申报份数",
      String(Object.keys(published.inputs || {}).length)));
    publishedBody.append(resultList(published.result));
  }

  function renderHistory() {
    historyBody.textContent = "";
    const history = overview.history || [];
    if (!history.length) {
      historyBody.append(node("p", "muted", "还没有发布记录。"));
      return;
    }
    const rows = history.map(entry => {
      const row = node("tr");
      row.append(
        node("td", "", fmtTime(entry.at)),
        node("td", "", entry.trigger === "auto" ? "定时" : "手动"),
        node("td", "num", fmtPct(entry.geomean)),
        node("td", "num", fmtPct(entry.minSatisfaction)),
        node("td", "num", String(entry.count)),
      );
      return row;
    });
    historyBody.append(buildTable(
      [["时间", ""], ["方式", ""], ["总体满意度", "num"], ["最小个人满意度", "num"], ["参与人数", "num"]],
      rows,
    ));
  }

  function renderSettings() {
    if (publishHour.options.length === 0) {
      for (let hour = 0; hour < 24; hour += 1) {
        const option = node("option", "", `${String(hour).padStart(2, "0")}:00`);
        option.value = String(hour);
        publishHour.append(option);
      }
    }
    publishHour.value = String(overview.settings.publishHourLocal);
  }

  function renderAccounts() {
    accountsBody.textContent = "";
    const users = overview.users || [];
    const memberUsers = users.filter(user => user.role === "member");
    const rows = users.map(user => {
      const row = node("tr");
      row.append(
        node("td", "", user.username),
        node("td", "", user.role === "admin" ? "管理员" : "成员"),
        node("td", "", user.role === "member" ? memberName(user.memberId) : (user.memberId ? memberName(user.memberId) : "—")),
        node("td", "", node("span", user.disabled ? "state-off" : "state-ok", user.disabled ? "已禁用" : "正常")),
        node("td", "", fmtTime(user.createdAt)),
      );
      const actions = node("td", "actions-cell");
      const resetButton = node("button", "link-button", "重置密码");
      resetButton.type = "button";
      resetButton.addEventListener("click", () => openPasswordDialog(user.username));
      actions.append(resetButton);
      const toggleButton = node("button", "link-button", user.disabled ? "启用" : "停用");
      toggleButton.type = "button";
      toggleButton.addEventListener("click", async () => {
        await postJson(`api/admin/users/${encodeURIComponent(user.username)}/enabled`,
          { enabled: user.disabled });
      });
      actions.append(toggleButton);
      if (user.username !== me.username) {
        const deleteButton = node("button", "link-button danger", "删除");
        deleteButton.type = "button";
        deleteButton.addEventListener("click", async () => {
          if (deleteButton.dataset.confirming !== "1") {
            deleteButton.dataset.confirming = "1";
            deleteButton.textContent = "确认删除？";
            setTimeout(() => {
              deleteButton.dataset.confirming = "";
              deleteButton.textContent = "删除";
            }, 3000);
            return;
          }
          await fetch(`api/admin/users/${encodeURIComponent(user.username)}`, { method: "DELETE" });
          await refresh();
        });
        actions.append(deleteButton);
      }
      row.append(actions);
      return row;
    });
    accountsBody.append(buildTable(
      [["用户名", ""], ["角色", ""], ["绑定成员", ""], ["状态", ""], ["创建时间", ""]],
      rows,
    ));
    if (!users.some(user => user.role === "member")) {
      accountsBody.append(node("p", "muted", "还没有成员账户：在下方为账本成员各创建一个，成员即可登录申报面板。"));
    }

    // 角色切换时显示/隐藏成员绑定下拉
    newMemberField.hidden = newRole.value !== "member";
  }

  function renderDeclarations() {
    declarationsBody.textContent = "";
    const memberUsers = (overview.users || []).filter(user => user.role === "member");
    const declarations = overview.declarations || {};
    const declared = memberUsers.filter(user => declarations[user.username]);
    declarationsMeta.textContent = `${declared.length}/${memberUsers.length} 名成员已申报`;
    if (!memberUsers.length) {
      declarationsBody.append(node("p", "muted", "还没有成员账户。"));
      return;
    }
    const rows = memberUsers.map(user => {
      const entry = declarations[user.username];
      const row = node("tr");
      row.append(
        node("td", "", user.username),
        node("td", "", memberName(user.memberId)),
        node("td", "", entry
          ? node("span", "state-ok", `已申报 · ${fmtTime(entry.updatedAt)}`)
          : node("span", "state-off", "未申报（不参与优化）")),
      );
      const detail = node("td", "actions-cell");
      if (entry) {
        const details = node("details");
        const summary = node("summary", "muted", "查看 21 个申报值");
        const list = node("ul", "values-list");
        entry.values.forEach((value, index) => {
          const item = node("li");
          item.append(node("b", "", `${index * 5}% `), document.createTextNode(`${value}%`));
          list.append(item);
        });
        details.append(summary, list);
        detail.append(details);
      }
      row.append(detail);
      return row;
    });
    declarationsBody.append(buildTable([["用户名", ""], ["绑定成员", ""], ["申报状态", ""]], rows));
  }

  function renderAll() {
    renderDraft();
    renderPublished();
    renderHistory();
    renderSettings();
    renderAccounts();
    renderDeclarations();
  }

  // ---- 数据 ----

  async function refresh() {
    let response;
    try {
      response = await fetch("api/admin/declare/overview", { cache: "no-store" });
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
    overview = await response.json();
    showNotice("");
    renderAll();
  }

  async function loadLedgerMembers() {
    try {
      const response = await fetch("api/admin/ledger", { cache: "no-store" });
      if (!response.ok) return;
      const data = await response.json();
      ledgerMembers = (data.ledger && data.ledger.members) || [];
      memberColors = new Map(ledgerMembers.map((member, index) => [member.id, colorForIndex(index)]));
    } catch {
      ledgerMembers = [];
      memberColors = new Map();
    }
  }

  function fillMemberSelect() {
    newMember.textContent = "";
    for (const member of ledgerMembers) {
      const option = node("option", "", `${member.name}（${member.id}）`);
      option.value = member.id;
      newMember.append(option);
    }
    if (!ledgerMembers.length) {
      newMember.append(node("option", "", "（账本暂无成员，可先到管理员录入页添加）"));
      newMember.value = "";
    }
  }

  async function postJson(path, body) {
    let response;
    try {
      response = await fetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
    } catch {
      showNotice("无法连接服务器。", "error");
      return null;
    }
    if (response.status === 401) {
      enterLoggedOut();
      return null;
    }
    if (!response.ok) {
      const info = await readJson(response);
      showNotice(info?.error || `操作失败（HTTP ${response.status}）。`, "error");
      return null;
    }
    return await response.json();
  }

  async function refreshAfterAction(doneMessage) {
    await refresh();
    if (doneMessage) showNotice(doneMessage);
  }

  // ---- 登录 / 登出 ----

  function enterLoggedOut() {
    me = null;
    overview = null;
    appSection.hidden = true;
    loginSection.hidden = false;
    loginPassword.value = "";
    loginUsername.focus();
  }

  function enterLoggedIn() {
    loginSection.hidden = true;
    appSection.hidden = false;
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
    me = await response.json();
    if (me.role !== "admin") {
      enterLoggedOut();
      loginStatus.dataset.tone = "error";
      loginStatus.textContent = "该账户不是管理员，请使用管理员账户登录。";
      return;
    }
    enterLoggedIn();
    await Promise.all([loadLedgerMembers(), refresh()]);
    fillMemberSelect();
    renderAccounts(); // 成员名单加载完后重画（绑定成员列需要名字）
    renderDeclarations();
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

  logoutButton.addEventListener("click", async () => {
    try {
      await fetch("api/auth/logout", { method: "POST" });
    } catch {
      // 忽略
    }
    location.reload();
  });

  // ---- 发布 ----

  publishButton.addEventListener("click", async () => {
    publishButton.disabled = true;
    try {
      const response = await fetch("api/admin/declare/publish", { method: "POST" });
      if (response.status === 401) {
        enterLoggedOut();
        return;
      }
      const info = await readJson(response);
      if (!response.ok) {
        showNotice(info?.message || info?.error || `发布失败（HTTP ${response.status}）。`, "error");
        return;
      }
      await refreshAfterAction(
        `已发布：总体满意度 ${fmtPct(info.published.result.geomean)}，最小个人满意度 ${fmtPct(info.published.result.minSatisfaction)}。`);
    } catch {
      showNotice("无法连接服务器，发布未完成。", "error");
    } finally {
      publishButton.disabled = false;
    }
  });

  publishHourSave.addEventListener("click", async () => {
    publishHourSave.disabled = true;
    try {
      const response = await fetch("api/admin/declare/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ publishHourLocal: Number(publishHour.value) }),
      });
      if (response.status === 401) {
        enterLoggedOut();
        return;
      }
      if (!response.ok) {
        const info = await readJson(response);
        showNotice(info?.error || "保存失败。", "error");
        return;
      }
      overview.settings.publishHourLocal = Number(publishHour.value);
      showNotice(`已保存：每天 ${publishHour.value}:00 自动发布。`);
    } catch {
      showNotice("无法连接服务器。", "error");
    } finally {
      publishHourSave.disabled = false;
    }
  });

  // ---- 账户管理 ----

  newRole.addEventListener("change", () => {
    newMemberField.hidden = newRole.value !== "member";
  });

  accountForm.addEventListener("submit", async event => {
    event.preventDefault();
    if (accountCreate.disabled) return;
    const role = newRole.value;
    const body = {
      username: newUsername.value.trim(),
      password: newPassword.value,
      role,
    };
    if (role === "member") body.memberId = newMember.value;
    accountCreate.disabled = true;
    const info = await postJson("api/admin/users", body);
    accountCreate.disabled = false;
    if (!info) return;
    newUsername.value = "";
    newPassword.value = "";
    await refreshAfterAction(`已创建账户 ${body.username}。`);
  });

  function openPasswordDialog(username) {
    resetTarget = username;
    passwordTarget.textContent = `为 ${username} 设置新密码；重置后该账户的现有登录会立即失效。`;
    passwordInput.value = "";
    passwordStatus.textContent = "";
    passwordDialog.showModal();
    passwordInput.focus();
  }

  passwordCancel.addEventListener("click", () => passwordDialog.close());

  passwordForm.addEventListener("submit", async event => {
    event.preventDefault();
    if (!resetTarget) return;
    passwordSave.disabled = true;
    const info = await postJson(
      `api/admin/users/${encodeURIComponent(resetTarget)}/password`, { password: passwordInput.value });
    passwordSave.disabled = false;
    if (!info) {
      passwordStatus.dataset.tone = "error";
      passwordStatus.textContent = notice.textContent;
      return;
    }
    passwordDialog.close();
    await refreshAfterAction(`已重置 ${resetTarget} 的密码。`);
  });

  // ---- 启动 ----

  loadMe();
})();

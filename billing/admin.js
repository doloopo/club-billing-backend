"use strict";

(() => {
  const get = id => document.getElementById(id);
  const periodPicker = get("period-picker");
  const periodEditor = get("period-editor");
  const memberList = get("member-list");
  const importFile = get("import-file");
  const importButton = get("import-button");
  const exportButton = get("export-button");
  const saveButton = get("save-button");
  const loginButton = get("login-button");
  const loginDialog = get("login-dialog");
  const loginForm = get("login-form");
  const loginUsername = get("login-username");
  const loginPassword = get("login-password");
  const loginSubmitButton = get("login-submit-button");
  const loginStatus = get("login-status");
  const whoami = get("whoami");
  const logoutButton = get("logout-button");
  const sampleFlag = get("sample-flag");
  const notice = get("notice");
  const importDialog = get("import-dialog");
  const importPassword = get("import-password");
  const importUnlockButton = get("import-unlock-button");
  const importStatus = get("import-status");
  const usageFile = get("usage-file");
  const usageDialog = get("usage-import-dialog");
  const usageStatus = get("usage-import-status");
  const usageResults = get("usage-import-results");
  const syncRunButton = get("sync-run");
  const syncDaysInput = get("sync-days");
  const syncCycleInput = get("sync-cycle");
  const syncNoExtendInput = get("sync-no-extend");
  const syncStatusLine = get("sync-status");
  const syncAutoEnabled = get("sync-auto-enabled");
  const syncIntervalInput = get("sync-interval");
  const syncAutoDaysInput = get("sync-auto-days");
  const syncAutoNoExtend = get("sync-auto-no-extend");
  const syncSaveButton = get("sync-save-settings");
  const syncReportDialog = get("sync-report-dialog");
  const syncReportStatus = get("sync-report-status");
  const syncReportResults = get("sync-report-results");

  let ledger = { members: [], periods: [] };
  let revision = 0;
  let loadedFromServer = false;
  let pendingImport = null;
  let selectedPeriodId = "";
  let dirty = false;
  let refreshCycleChoices = [];
  let usageSelections = [];
  let syncPollTimer = null;
  const removeMemberButtons = new Map();
  // Cycle cards fold by default; this set remembers which ones the admin has expanded.
  const openCycles = new Set();

  function node(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text != null) element.textContent = text;
    return element;
  }

  function button(label, onClick, style = "button") {
    const element = node("button", style, label);
    element.type = "button";
    element.addEventListener("click", onClick);
    return element;
  }

  function field(label, control) {
    const wrapper = node("label", "field");
    wrapper.append(node("span", "", label), control);
    return wrapper;
  }

  function inputField(label, value, onInput, { type = "text", mode = "", hint = "" } = {}) {
    const input = node("input");
    input.type = type;
    input.value = value ?? "";
    if (mode) input.inputMode = mode;
    if (hint) input.placeholder = hint;
    input.addEventListener("input", () => onInput(input.value));
    return field(label, input);
  }

  function panel(title, action) {
    const section = node("section", "panel");
    const heading = node("div", "section-heading");
    heading.append(node("h2", "", title), action);
    section.append(heading);
    return section;
  }

  function showNotice(message, tone = "") {
    if (notice.textContent !== message) notice.textContent = message;
    notice.dataset.tone = tone;
  }

  function warnBeforeLeaving(event) {
    event.preventDefault();
    event.returnValue = "";
  }

  function markEdited() {
    if (!dirty) window.addEventListener("beforeunload", warnBeforeLeaving);
    dirty = true;
    showNotice("有尚未保存到服务器的修改。");
  }

  function markClean() {
    dirty = false;
    window.removeEventListener("beforeunload", warnBeforeLeaving);
  }

  function edit(record, key, value) {
    record[key] = value;
    markEdited();
  }

  function remove(items, item) {
    const index = items.indexOf(item);
    if (index !== -1) items.splice(index, 1);
    markEdited();
  }

  function nextId(prefix, records) {
    const ids = new Set(records.map(({ id }) => id));
    let number = records.length + 1;
    while (ids.has(`${prefix}-${number}`)) number += 1;
    return `${prefix}-${number}`;
  }

  function refreshRosterBindings() {
    const used = new Set(ledger.periods.flatMap(period =>
      period.cycles.flatMap(cycle => cycle.allocations.map(row => row.memberId)),
    ));
    for (const [id, removeButton] of removeMemberButtons) {
      removeButton.hidden = used.has(id);
    }
    const labels = Billing.memberLabels(ledger.members);
    for (const updateChoices of refreshCycleChoices) updateChoices(labels);
  }

  function renderMembers() {
    memberList.replaceChildren();
    removeMemberButtons.clear();
    if (!ledger.members.length) memberList.append(node("p", "muted", "暂无成员。"));
    ledger.members.forEach((member, index) => {
      const row = node("div", "member-row");
      row.append(inputField(`成员 ${index + 1}`, member.name, value => {
        edit(member, "name", value);
        refreshRosterBindings();
      }, { hint: "成员姓名" }));

      const actions = node("div", "member-actions");
      const state = node("span", "member-state");
      const archive = button("", () => {
        edit(member, "inactive", !member.inactive);
        updateArchiveLabel();
        refreshRosterBindings();
      }, "link-button");
      const deleteMember = button("删除", () => {
        remove(ledger.members, member);
        renderMembers();
      }, "link-button remove");
      removeMemberButtons.set(member.id, deleteMember);

      function updateArchiveLabel() {
        state.textContent = member.inactive ? "已离队" : "在队";
        archive.textContent = member.inactive ? "恢复在队" : "标为离队";
      }

      updateArchiveLabel();
      actions.append(state, archive, deleteMember);
      row.append(actions);
      memberList.append(row);
    });
    refreshRosterBindings();
  }

  function newestFirst() {
    return [...ledger.periods].sort((a, b) => Billing.byDateRange(b, a));
  }

  function renderPeriodPicker() {
    const options = newestFirst().map(period => {
      const label = Billing.formatRange(period);
      return new Option(`周期 ${ledger.periods.indexOf(period) + 1} · ${label}`, period.id);
    });
    periodPicker.replaceChildren(...(options.length ? options : [new Option("暂无主要周期")]));
    periodPicker.disabled = options.length === 0;
    if (options.length) periodPicker.value = selectedPeriodId;
  }

  // datetime-local inputs need a full date and time; whole-day values load as their boundary time.
  // Values with seconds are truncated for display only - an untouched field exports unchanged.
  function toDatetimeInput(value, isEnd) {
    if (typeof value !== "string" || !value) return "";
    if (value.length === 10) return isEnd ? `${value}T23:59` : `${value}T00:00`;
    return value.slice(0, 16);
  }

  function datetimeFields(record, onChange) {
    const fields = node("div", "fields");
    for (const [key, name] of [["start", "开始时间"], ["end", "结束时间"]]) {
      fields.append(inputField(name, toDatetimeInput(record[key], key === "end"), value => {
        edit(record, key, value);
        if (onChange) onChange();
      }, { type: "datetime-local" }));
    }
    return fields;
  }

  function expensesPanel(period) {
    const rows = node("div", "entries");
    const addExpense = button("＋ 新增费用", () => {
      period.expenses.push({ date: "", description: "", amount: "" });
      markEdited();
      renderExpenses();
      rows.lastElementChild.querySelector("input").focus();
    });

    function renderExpenses() {
      rows.replaceChildren();
      if (!period.expenses.length) rows.append(node("p", "muted", "本期暂无费用。"));
      for (const expense of period.expenses) {
        const row = node("div", "expense-row");
        row.append(
          inputField("发生日期", expense.date, value => edit(expense, "date", value), { type: "date" }),
          inputField("费用事项", expense.description, value => edit(expense, "description", value), { hint: "例如：购买网球" }),
          inputField("金额（元）", expense.amount, value => edit(expense, "amount", value), { mode: "decimal" }),
          button("移除", () => {
            remove(period.expenses, expense);
            renderExpenses();
          }, "link-button remove"),
        );
        rows.append(row);
      }
    }

    const section = panel("费用明细", addExpense);
    section.append(rows);
    renderExpenses();
    return section;
  }

  function cycleEditor(cycle, index, onRemove) {
    const card = node("details", "cycle-editor");
    card.open = openCycles.has(cycle);
    card.addEventListener("toggle", () => {
      if (card.open) openCycles.add(cycle);
      else openCycles.delete(cycle);
    });

    const summary = node("summary", "cycle-summary");
    summary.append(node("h3", "cycle-summary-title", `次要周期 ${index + 1}`));
    const summaryStatus = node("span", "cycle-summary-status");
    summary.append(summaryStatus);
    summary.append(button("移除", event => {
      event.preventDefault();
      event.stopPropagation();
      onRemove();
    }, "link-button remove"));

    const rows = node("div", "entries");
    const total = node("p", "cycle-total");
    total.setAttribute("aria-live", "polite");
    const usage = node("p", "cycle-total");
    usage.setAttribute("aria-live", "polite");
    usage.hidden = true;
    let allocationFields = [];
    let summaryQuota = null;

    const addAllocation = button("＋ 添加分配", () => {
      cycle.allocations.push({ memberId: "" });
      markEdited();
      renderAllocations();
      refreshRosterBindings();
      rows.lastElementChild.querySelector("select").focus();
    });

    function updatePointTotal() {
      const inputs = cycle.allocations.map(row => row.points?.trim() || "");
      const allocated = Billing.sumPoints(inputs.map(value => Billing.decimal(value || "0", "分配用量额度")));
      summaryQuota = cycle.allocations.length ? allocated : null;
      const entered = cycle.totalPoints?.trim();
      if (inputs.includes("") || cycle.allocations.some(row => !row.memberId)) {
        total.textContent = `已录入 ${allocated} 美元，仍有分配待填写。`;
      } else if (entered && Billing.decimal(entered, "商定总用量额度") !== allocated) {
        total.textContent = `已分配 ${allocated} 美元，与商定总用量额度 ${entered} 不符。`;
        total.dataset.tone = "error";
      } else {
        total.textContent = `已分配 ${allocated} 美元。`;
      }
      updateUsageTotal(allocated);
    }

    function updatePercentageTotal() {
      const entered = cycle.totalPoints?.trim();
      const totalPoints = entered ? Billing.decimal(entered, "总用量额度") : null;
      summaryQuota = totalPoints;
      const values = allocationFields.map(({ row }, index) => {
        const value = row.percentage?.trim();
        return value ? Billing.percentage(value, `分配 ${index + 1} 的占比`) : null;
      });
      for (const [index, { preview }] of allocationFields.entries()) {
        const share = values[index];
        const points = share !== null && totalPoints !== null ? Billing.pointsFromPercentage(totalPoints, share) : "—";
        preview.textContent = `折合 ${points} 美元`;
      }

      const { allocated, remaining, excess } = Billing.percentageBalance(values.map(value => value ?? "0"));
      const balance = excess === null ? `剩余 ${remaining}%` : `超出 ${excess}%`;
      const messages = [`已分配 ${allocated}%，${balance}。`];
      if (totalPoints === null) messages.push("请填写总用量额度。");
      if (values.includes(null) || cycle.allocations.some(row => !row.memberId)) messages.push("仍有分配待填写。");
      total.textContent = messages.join(" ");
      if (excess !== null) total.dataset.tone = "error";
      updateUsageTotal(totalPoints);
    }

    // Actual usage is informational only: totals may sit below or above the quota.
    function updateUsageTotal(quota) {
      const recorded = [];
      for (const row of cycle.allocations) {
        const value = Billing.optionalDecimal(row.actualPoints, "实际用量");
        if (value !== undefined) recorded.push(value);
      }
      usage.hidden = recorded.length === 0;
      if (!recorded.length) return;
      const sum = Billing.sumPoints(recorded);
      usage.textContent = quota ? `实际合计 ${sum} 美元 · 限额 ${quota} 美元。` : `实际合计 ${sum} 美元。`;
    }

    function updateSummary() {
      const parts = [Billing.formatRange(cycle)];
      parts.push(summaryQuota === null ? "限额待填写" : `限额 ${summaryQuota} 美元`);
      const recorded = [];
      let pending = false;
      for (const row of cycle.allocations) {
        try {
          const value = Billing.optionalDecimal(row.actualPoints, "实际用量");
          if (value !== undefined) recorded.push(value);
        } catch {
          pending = true;
        }
      }
      if (pending) parts.push("实际待填写");
      else if (cycle.allocations.length) {
        parts.push(recorded.length ? `实际 ${Billing.sumPoints(recorded)} 美元` : "实际未录入");
      }
      summaryStatus.textContent = parts.join(" · ");
    }

    function updateTotal() {
      total.dataset.tone = "";
      usage.hidden = true;
      summaryQuota = null;
      try {
        if (cycle.allocationMode === "percentage") updatePercentageTotal();
        else updatePointTotal();
      } catch (error) {
        for (const { preview } of allocationFields) {
          if (preview) preview.textContent = "折合 — 美元";
        }
        total.textContent = error.message;
        total.dataset.tone = "error";
      }
      updateSummary();
    }

    function updateChoices(labels) {
      const used = new Set(cycle.allocations.map(row => row.memberId));
      const members = [...ledger.members].sort((a, b) => Number(Boolean(a.inactive)) - Number(Boolean(b.inactive)));
      for (const { select, row } of allocationFields) {
        const options = members.map(member => {
          const label = labels.get(member.id) + (member.inactive ? " · 已离队" : "");
          const option = new Option(label, member.id);
          option.disabled = used.has(member.id) && row.memberId !== member.id;
          return option;
        });
        select.replaceChildren(new Option("选择成员", ""), ...options);
        select.value = row.memberId;
      }
      addAllocation.disabled = used.has("") || members.every(member => used.has(member.id));
    }

    function renderAllocations() {
      const byPercentage = cycle.allocationMode === "percentage";
      const key = byPercentage ? "percentage" : "points";
      const label = byPercentage ? "占比（%）" : "用量额度";
      rows.replaceChildren();
      allocationFields = [];
      if (!cycle.allocations.length) {
        rows.append(node("p", "muted", byPercentage ? "选择本期参与的成员并填写占比。" : "选择本期参与的成员并填写用量额度。"));
      }
      for (const row of cycle.allocations) {
        const entry = node("div", "allocation-row");
        const select = node("select");
        const preview = byPercentage ? node("p", "allocation-preview muted") : null;
        allocationFields.push({ select, row, preview });
        select.addEventListener("change", () => {
          edit(row, "memberId", select.value);
          refreshRosterBindings();
          updateTotal();
        });
        entry.append(
          field("成员", select),
          inputField(label, row[key], value => {
            edit(row, key, value);
            updateTotal();
          }, { mode: "decimal" }),
          inputField("实际用量", row.actualPoints, value => {
            edit(row, "actualPoints", value);
            updateTotal();
          }, { mode: "decimal", hint: "周期结束后录入" }),
          button("移除", () => {
            remove(cycle.allocations, row);
            renderAllocations();
            refreshRosterBindings();
          }, "link-button remove"),
        );
        if (preview) entry.append(preview);
        rows.append(entry);
      }
      updateTotal();
    }

    const modePicker = node("select");
    modePicker.append(new Option("按用量额度", "points"), new Option("按百分比", "percentage"));
    modePicker.value = cycle.allocationMode ?? "points";
    const totalField = inputField("", cycle.totalPoints, value => {
      edit(cycle, "totalPoints", value);
      updateTotal();
    }, { mode: "decimal" });
    const totalInput = totalField.querySelector("input");
    const settings = datetimeFields(cycle, updateSummary);
    settings.append(field("录入方式", modePicker), totalField);

    function renderMode() {
      const byPercentage = cycle.allocationMode === "percentage";
      totalField.firstElementChild.textContent = byPercentage ? "总用量额度（必填）" : "商定总用量额度（选填）";
      totalInput.required = byPercentage;
      totalInput.placeholder = byPercentage ? "输入本期总用量额度" : "留空则自动合计";
      renderAllocations();
    }

    modePicker.addEventListener("change", () => {
      edit(cycle, "allocationMode", modePicker.value);
      renderMode();
      refreshRosterBindings();
    });
    const footer = node("div", "cycle-footer");
    const totals = node("div", "cycle-totals");
    totals.append(total, usage);
    footer.append(totals, addAllocation);
    const body = node("div", "cycle-body");
    body.append(settings, rows, footer);
    card.append(summary, body);
    refreshCycleChoices.push(updateChoices);
    renderMode();
    return card;
  }

  function cyclesPanel(period) {
    const list = node("div", "entries");
    const importUsage = button("从 CSV 导入实际用量", () => usageFile.click());
    const addCycle = button("＋ 新增次要周期", () => {
      const cycle = { start: "", end: "", allocations: [] };
      period.cycles.push(cycle);
      openCycles.add(cycle);
      markEdited();
      renderCycles();
      list.lastElementChild.querySelector("input").focus();
    });

    function renderCycles() {
      list.replaceChildren();
      refreshCycleChoices = [];
      importUsage.disabled = !period.cycles.length;
      if (!period.cycles.length) list.append(node("p", "muted", "本期暂无次要周期。"));
      period.cycles.forEach((cycle, index) => {
        const editor = cycleEditor(cycle, index, () => {
          if (cycle.allocations.length && !window.confirm("移除这个次要周期和其中的用量额度记录？")) return;
          openCycles.delete(cycle);
          remove(period.cycles, cycle);
          renderCycles();
        });
        list.append(editor);
      });
      refreshRosterBindings();
    }

    const actions = node("div", "actions");
    actions.append(importUsage, addCycle);
    const section = panel("次要周期", actions);
    section.append(list);
    renderCycles();
    return section;
  }

  function renderPeriodEditor() {
    periodEditor.replaceChildren();
    refreshCycleChoices = [];
    const period = ledger.periods.find(item => item.id === selectedPeriodId);
    if (!period) {
      periodEditor.append(node("p", "panel muted", "新增一个主要周期后，就可以录入费用和次要周期。"));
      return;
    }

    const deletePeriod = button("移除主要周期", () => {
      if ((period.expenses.length || period.cycles.length) &&
          !window.confirm("移除这个主要周期和其中的所有费用及用量额度记录？")) return;
      remove(ledger.periods, period);
      selectedPeriodId = newestFirst()[0]?.id || "";
      renderPeriodPicker();
      renderPeriodEditor();
      refreshRosterBindings();
    }, "link-button remove");
    const dates = panel("起止时间", deletePeriod);
    dates.append(datetimeFields(period, renderPeriodPicker));
    periodEditor.append(dates, expensesPanel(period), cyclesPanel(period));
  }

  get("add-member").addEventListener("click", () => {
    ledger.members.push({ id: nextId("member", ledger.members), name: "" });
    markEdited();
    renderMembers();
    memberList.lastElementChild.querySelector("input").focus();
  });

  get("add-period").addEventListener("click", () => {
    selectedPeriodId = nextId("period", ledger.periods);
    ledger.periods.push({ id: selectedPeriodId, start: "", end: "", expenses: [], cycles: [] });
    markEdited();
    renderPeriodPicker();
    renderPeriodEditor();
    periodEditor.querySelector("input").focus();
  });

  periodPicker.addEventListener("change", () => {
    selectedPeriodId = periodPicker.value;
    openCycles.clear();
    renderPeriodEditor();
  });

  sampleFlag.addEventListener("change", () => edit(ledger, "sample", sampleFlag.checked));

  // ---- 服务器加载 / 登录 / 保存 ----
  // The ledger lives on the server; editing stays local until “保存到看板”.
  // Buttons and the editor stay locked until the server copy is loaded, so a
  // blank local edit can never be saved over the server ledger by accident.

  function setLoadedState(loaded) {
    loadedFromServer = loaded;
    loginButton.hidden = loaded;
    importButton.disabled = !loaded;
    exportButton.disabled = !loaded;
    saveButton.disabled = !loaded;
    sampleFlag.disabled = !loaded;
    syncControlsEnabled(loaded);
    get("editor-layout").inert = !loaded;
    if (loaded) {
      refreshSyncStatus();
      refreshSignedInState();
    }
  }

  // 会话有效时在页头显示当前账户与「退出登录」。
  async function refreshSignedInState() {
    try {
      const response = await fetch("api/declare/me", { cache: "no-store" });
      const info = response.ok ? await readJsonBody(response) : null;
      if (info && info.role === "admin") {
        setSignedIn(info.username);
        return;
      }
    } catch {
      // 无会话或网络问题：不显示登录状态
    }
    whoami.hidden = true;
    logoutButton.hidden = true;
  }

  function syncControlsEnabled(enabled) {
    for (const element of [syncRunButton, syncDaysInput, syncCycleInput, syncNoExtendInput,
      syncAutoEnabled, syncIntervalInput, syncAutoDaysInput, syncAutoNoExtend, syncSaveButton]) {
      element.disabled = !enabled;
    }
  }

  function setFileOperationBusy(busy) {
    importFile.disabled = busy;
    importButton.disabled = busy || !loadedFromServer;
    exportButton.disabled = busy || !loadedFromServer;
    saveButton.disabled = busy || !loadedFromServer;
    sampleFlag.disabled = busy || !loadedFromServer;
    get("editor-layout").inert = busy || !loadedFromServer;
  }

  async function readJsonBody(response) {
    try {
      return await response.json();
    } catch {
      return null;
    }
  }

  async function loadFromServer() {
    let response;
    try {
      response = await fetch("api/admin/ledger", { cache: "no-store" });
    } catch {
      showNotice("无法连接服务器，账本未加载。", "error");
      return;
    }
    if (response.status === 401) {
      openLoginDialog();
      return;
    }
    if (!response.ok) {
      showNotice(`账本加载失败（HTTP ${response.status}）。`, "error");
      return;
    }
    let data;
    try {
      data = await response.json();
      revision = data.revision;
      setLedgerData(Billing.readLedger(data.ledger));
    } catch (error) {
      showNotice(`服务器上的账本无法解析：${error.message}`, "error");
      return;
    }
    markClean();
    setLoadedState(true);
    showNotice(`已加载服务器账本：${ledger.periods.length} 个主要周期、${ledger.members.length} 位成员。`);
  }

  function setLoginBusy(busy) {
    loginUsername.disabled = busy;
    loginPassword.disabled = busy;
    loginSubmitButton.disabled = busy;
  }

  function openLoginDialog() {
    loginStatus.textContent = "";
    loginStatus.dataset.tone = "";
    loginPassword.value = "";
    loginDialog.showModal();
    loginUsername.focus();
  }

  loginButton.addEventListener("click", openLoginDialog);

  loginForm.addEventListener("submit", async event => {
    event.preventDefault();
    if (loginSubmitButton.disabled) return;
    const username = loginUsername.value.trim();
    const password = loginPassword.value;
    loginPassword.value = "";
    setLoginBusy(true);
    loginStatus.dataset.tone = "";
    loginStatus.textContent = "正在登录…";
    try {
      const response = await fetch("api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password }),
      });
      if (response.status === 429) {
        loginStatus.textContent = "尝试次数过多，请稍后再试。";
        return;
      }
      if (response.status === 401) {
        loginStatus.dataset.tone = "error";
        loginStatus.textContent = "用户名或密码不正确。";
        return;
      }
      const info = await readJsonBody(response);
      if (!response.ok) {
        loginStatus.dataset.tone = "error";
        loginStatus.textContent = `登录失败（HTTP ${response.status}）。`;
        return;
      }
      if (info && info.role !== "admin") {
        loginStatus.dataset.tone = "error";
        loginStatus.textContent = "该账户不是管理员，请使用管理员账户登录。";
        return;
      }
      loginDialog.close();
      if (info) setSignedIn(info.username);
      if (loadedFromServer) showNotice("已重新登录，请再次点击“保存到看板”。");
      else loadFromServer();
    } catch {
      loginStatus.dataset.tone = "error";
      loginStatus.textContent = "无法连接服务器。";
    } finally {
      setLoginBusy(false);
      if (loginDialog.open) loginPassword.focus();
    }
  });

  function setSignedIn(username) {
    whoami.textContent = `已登录：${username}`;
    whoami.hidden = false;
    logoutButton.hidden = false;
  }

  logoutButton.addEventListener("click", async () => {
    try {
      await fetch("api/auth/logout", { method: "POST" });
    } catch {
      // 忽略：照常回到未加载状态
    }
    location.reload();
  });

  async function saveToServer() {
    if (saveButton.disabled) return;
    if (!loadedFromServer) {
      openLoginDialog();
      return;
    }
    let data;
    try {
      data = Billing.readLedger(ledger);
    } catch (error) {
      showNotice(`请检查录入内容：${error.message}`, "error");
      return;
    }

    setFileOperationBusy(true);
    showNotice("正在保存账本…");
    try {
      const response = await fetch("api/admin/ledger", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ revision, ledger: data }),
      });
      if (response.status === 401) {
        showNotice("登录已过期，请重新登录后再保存。", "error");
        openLoginDialog();
        return;
      }
      if (response.status === 409) {
        // Keep the stale revision so a retry without reloading keeps failing -
        // overwriting someone else's edit should be a conscious decision.
        showNotice("保存被拒绝：服务器上的账本已被其他修改更新（例如同步脚本或另一个窗口）。建议先“导出备份 JSON”保留当前编辑，再刷新页面加载最新账本。", "error");
        return;
      }
      if (response.status === 400) {
        const info = await readJsonBody(response);
        showNotice(`服务端校验失败：${info?.error || "账本数据无效。"}`, "error");
        return;
      }
      if (!response.ok) {
        showNotice(`保存失败（HTTP ${response.status}）。`, "error");
        return;
      }
      const info = await readJsonBody(response);
      revision = info?.revision ?? revision + 1;
      markClean();
      showNotice(`已保存（版本 ${revision}），看板即时生效。`);
    } catch {
      showNotice("无法连接服务器，保存未完成。", "error");
    } finally {
      setFileOperationBusy(false);
    }
  }

  saveButton.addEventListener("click", saveToServer);

  // ---- 用量同步（CPA 请求事件 → 实际用量） ----
  // 点击「立即同步」后任务在服务器后台执行，这里轮询进度；完成后弹报告。
  // 同步成功意味着服务器账本已变化：干净状态自动重载，有未保存修改则提示先备份。

  function formatSyncTime(iso) {
    const date = new Date(iso);
    return Number.isNaN(date.getTime()) ? iso : date.toLocaleString("zh-CN", { hour12: false });
  }

  async function refreshSyncStatus() {
    if (!loadedFromServer) return;
    let response;
    try {
      response = await fetch("api/admin/sync", { cache: "no-store" });
    } catch {
      syncStatusLine.textContent = "无法连接服务器。";
      return;
    }
    if (response.status === 401) {
      openLoginDialog();
      return;
    }
    if (response.status === 503) {
      syncControlsEnabled(false);
      const info = await readJsonBody(response);
      syncStatusLine.textContent = info?.message || "同步功能未启用（未配置 CPA_MANAGEMENT_KEY）。";
      return;
    }
    if (!response.ok) {
      syncStatusLine.textContent = `同步状态加载失败（HTTP ${response.status}）。`;
      return;
    }
    const data = await response.json();
    syncControlsEnabled(true);
    applySyncSettings(data.settings);
    renderSyncStatus(data);
    return data;
  }

  function applySyncSettings(settings) {
    if (!settings) return;
    syncAutoEnabled.value = settings.autoEnabled ? "on" : "off";
    syncIntervalInput.value = settings.intervalMinutes;
    syncAutoDaysInput.value = settings.days;
    syncAutoNoExtend.checked = Boolean(settings.noNewCycle);
    // 手动运行的默认天数跟随设置；正在输入时不要打断。
    if (document.activeElement !== syncDaysInput) syncDaysInput.value = settings.days;
  }

  function renderSyncStatus(data) {
    if (data.running) {
      const progress = data.progress;
      syncStatusLine.textContent = progress && progress.total
        ? `正在同步… 已获取 ${progress.entries}/${progress.total} 条事件`
        : "正在同步…";
      return;
    }
    const last = data.lastRun;
    if (!last) {
      syncStatusLine.textContent = "尚未同步过。填写参数后点「立即同步」，或在下方开启自动同步。";
      return;
    }
    const outcome = last.ok ? "成功" : `失败（${last.error}）`;
    let text = `上次同步：${formatSyncTime(last.at)} · ${outcome} · ${last.trigger === "auto" ? "自动" : "手动"} · 拉取 ${last.days} 天`;
    const target = last.report?.targetCycle;
    if (target) text += ` · 目标：次要周期 ${target.index}（${target.reason}）`;
    syncStatusLine.textContent = text;
  }

  syncSaveButton.addEventListener("click", async () => {
    if (syncSaveButton.disabled) return;
    const body = {
      autoEnabled: syncAutoEnabled.value === "on",
      intervalMinutes: Number(syncIntervalInput.value) || 30,
      days: Number(syncAutoDaysInput.value) || 10,
      noNewCycle: syncAutoNoExtend.checked,
    };
    syncSaveButton.disabled = true;
    try {
      const response = await fetch("api/admin/sync/settings", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (response.status === 401) {
        openLoginDialog();
        return;
      }
      if (!response.ok) {
        const info = await readJsonBody(response);
        syncStatusLine.textContent = info?.message || `设置保存失败（HTTP ${response.status}）。`;
        syncStatusLine.dataset.tone = "error";
        return;
      }
      const data = await response.json();
      applySyncSettings(data.settings);
      syncStatusLine.dataset.tone = "";
      syncStatusLine.textContent = `自动同步设置已保存：${data.settings.autoEnabled ? `每 ${data.settings.intervalMinutes} 分钟` : "关闭"}。`;
    } catch {
      syncStatusLine.textContent = "无法连接服务器。";
      syncStatusLine.dataset.tone = "error";
    } finally {
      if (loadedFromServer) syncSaveButton.disabled = false;
    }
  });

  syncRunButton.addEventListener("click", async () => {
    if (syncRunButton.disabled) return;
    const body = {
      days: Number(syncDaysInput.value) || null,
      cycle: syncCycleInput.value ? Number(syncCycleInput.value) : null,
      noNewCycle: syncNoExtendInput.checked || null,
    };
    let response;
    try {
      response = await fetch("api/admin/sync", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
    } catch {
      syncStatusLine.textContent = "无法连接服务器。";
      return;
    }
    if (response.status === 401) {
      openLoginDialog();
      return;
    }
    if (response.status === 409) {
      syncStatusLine.textContent = "已有同步在进行中，请等它完成。";
      return;
    }
    if (!response.ok) {
      const info = await readJsonBody(response);
      syncStatusLine.textContent = info?.message || `同步启动失败（HTTP ${response.status}）。`;
      return;
    }
    syncStatusLine.textContent = "正在同步…";
    if (!syncPollTimer) syncPollTimer = setInterval(pollSyncOnce, 2000);
    pollSyncOnce();
  });

  async function pollSyncOnce() {
    let response;
    try {
      response = await fetch("api/admin/sync", { cache: "no-store" });
    } catch {
      return; // 网络抖动：下一轮轮询继续
    }
    if (!response.ok) return;
    const data = await response.json();
    renderSyncStatus(data);
    if (data.running) return;
    clearInterval(syncPollTimer);
    syncPollTimer = null;
    const last = data.lastRun;
    if (last && last.ok && last.report) {
      showSyncReport(last.report);
      handleLedgerChangedBySync();
    } else if (last && !last.ok) {
      showNotice(`用量同步失败：${last.error}`, "error");
    }
  }

  function handleLedgerChangedBySync() {
    if (dirty) {
      showNotice("同步已更新服务器账本。当前有未保存的修改：建议先「导出备份 JSON」，再刷新页面重新加载。", "error");
    } else {
      loadFromServer();
    }
  }

  function showSyncReport(report) {
    syncReportResults.replaceChildren();
    syncReportStatus.textContent = report.revision != null
      ? `账本已保存（版本 ${report.revision}）。`
      : "";
    if (report.note) syncReportResults.append(node("p", "muted", report.note));
    const target = report.targetCycle;
    if (target) {
      const section = node("section", "usage-group");
      section.append(node("p", "usage-group-head",
        `目标：次要周期 ${target.index} · ${Billing.formatRange(target)}（${target.reason}）`));
      const rows = node("ul", "usage-rows");
      const applied = report.applied || [];
      for (const item of applied) {
        const item_node = node("li");
        const label = node("label");
        label.append(node("span", "", `${item.name} · 实际用量 ${item.sum} 美元`
          + (item.previous != null ? `（原 ${item.previous}）` : "")));
        item_node.append(label);
        rows.append(item_node);
      }
      if (!applied.length) rows.append(node("li", "", "没有可填入的成员用量。"));
      section.append(rows);
      syncReportResults.append(section);
    }
    for (const warning of report.warnings || []) {
      syncReportResults.append(node("p", "usage-warn", `⚠ ${warning}`));
    }
    for (const [label, count] of report.unmatched || []) {
      syncReportResults.append(node("p", "usage-unmatched", `未归属用量：${label}（${count} 行）`));
    }
    for (const cycle of report.extended || []) {
      syncReportResults.append(node("p", "usage-unmatched", `已自动顺延次要周期：${Billing.formatRange(cycle)}`));
    }
    syncReportDialog.showModal();
  }

  get("sync-report-close").addEventListener("click", () => syncReportDialog.close());
  syncReportDialog.addEventListener("cancel", event => {
    event.preventDefault();
    syncReportDialog.close();
  });

  function setLedgerData(imported) {
    ledger = imported;
    sampleFlag.checked = Boolean(ledger.sample);
    get("sample-setting").hidden = !ledger.sample;
    selectedPeriodId = newestFirst()[0]?.id || "";
    openCycles.clear();
    renderPeriodPicker();
    renderPeriodEditor();
    renderMembers();
  }

  // Importing a file only changes the local copy - it still needs an explicit
  // “保存到看板” to reach the server (and the stored revision stays untouched).
  function applyImportedLedger(imported) {
    if (dirty && !window.confirm("导入会替换当前尚未保存的修改。是否继续？")) return;
    setLedgerData(imported);
    markEdited();
    let status = `已导入 ${ledger.periods.length} 个主要周期、${ledger.members.length} 位成员，点击“保存到看板”后生效。`;
    if (ledger.sample) status += "这是示例账本。";
    showNotice(status);
  }

  function setImportUnlockBusy(busy) {
    importPassword.disabled = busy;
    importUnlockButton.disabled = busy;
  }

  function closeImportDialog() {
    pendingImport = null;
    importDialog.close();
    importPassword.value = "";
    setImportUnlockBusy(false);
    importStatus.textContent = "";
    importStatus.dataset.tone = "";
  }

  importButton.addEventListener("click", () => importFile.click());
  importFile.addEventListener("change", async () => {
    const file = importFile.files[0];
    if (!file || importButton.disabled) return;
    setFileOperationBusy(true);
    try {
      const imported = Billing.readLedgerFile(await file.text());
      if (imported.encrypted) {
        pendingImport = imported.encrypted;
        importDialog.showModal();
      } else {
        applyImportedLedger(imported.ledger);
      }
    } catch (error) {
      showNotice(`导入失败：${error.message}`, "error");
    } finally {
      importFile.value = "";
      setFileOperationBusy(false);
    }
  });

  get("cancel-import").addEventListener("click", closeImportDialog);
  importDialog.addEventListener("cancel", event => {
    event.preventDefault();
    closeImportDialog();
  });
  get("import-unlock-form").addEventListener("submit", async event => {
    event.preventDefault();
    const source = pendingImport;
    if (!source || importUnlockButton.disabled) return;
    const password = importPassword.value;
    importPassword.value = "";
    setImportUnlockBusy(true);
    importStatus.dataset.tone = "";
    importStatus.textContent = "正在解锁账本…";
    try {
      const imported = await Billing.decryptLedger(source, password);
      if (source !== pendingImport) return;
      applyImportedLedger(imported);
      closeImportDialog();
    } catch (error) {
      if (source !== pendingImport) return;
      importStatus.textContent = error.message;
      importStatus.dataset.tone = "error";
      setImportUnlockBusy(false);
      importPassword.focus();
    }
  });

  // ---- CSV import of actual usage ----

  function closeUsageDialog() {
    usageSelections = [];
    usageResults.replaceChildren();
    usageStatus.textContent = "";
    get("usage-apply").disabled = false;
    usageDialog.close();
  }

  // The CSV is parsed locally into per-cycle totals; this dialog only previews them. Cycles the CSV
  // does not fully cover default to unchecked so partial data is never applied by accident.
  function showUsageResults(parsed, period) {
    const names = Billing.memberLabels(ledger.members);
    const statusParts = [`共 ${parsed.totalRows} 行，有效 ${parsed.validRows} 行`];
    if (parsed.skippedRows) statusParts.push(`跳过 ${parsed.skippedRows} 行无效数据`);
    if (parsed.rangeStart) {
      statusParts.push(`时间 ${Billing.formatDate(parsed.rangeStart)} – ${Billing.formatDate(parsed.rangeEnd)}`);
    }
    usageStatus.textContent = statusParts.join(" · ");

    usageResults.replaceChildren();
    usageSelections = [];
    let selectableGroups = 0;
    period.cycles.forEach((cycle, index) => {
      const group = parsed.groups[index];
      if (!group.selectable) {
        usageResults.append(node("p", "usage-unmatched",
          `次要周期 ${index + 1}（${Billing.formatRange(cycle)}）：${group.reasons.join("；")}，未统计。`));
        return;
      }
      const section = node("section", "usage-group");
      const head = node("label", "usage-group-head");
      const groupCheck = node("input");
      groupCheck.type = "checkbox";
      groupCheck.checked = group.covered;
      head.append(groupCheck,
        node("span", "", `次要周期 ${index + 1}`),
        node("span", "muted", Billing.formatRange(cycle)));
      if (group.warnings.length) {
        head.append(node("span", "usage-warn", `⚠ ${group.warnings.join("；")}`));
      }
      section.append(head);
      const rows = node("ul", "usage-rows");
      const entries = [];
      for (const { memberId, sum } of group.sums) {
        const row = cycle.allocations.find(item => item.memberId === memberId);
        let current = "未录入";
        try {
          const value = Billing.optionalDecimal(row.actualPoints, "实际用量");
          if (value !== undefined) current = `${value} 美元`;
        } catch {
          current = "现有值无效";
        }
        const item = node("li");
        const label = node("label");
        const check = node("input");
        check.type = "checkbox";
        check.checked = group.covered;
        label.append(check,
          node("span", "", `${names.get(memberId)} · 合计 ${sum} 美元`),
          node("span", "muted", `现有 ${current}`));
        item.append(label);
        rows.append(item);
        entries.push({ row, sum, check });
      }
      groupCheck.addEventListener("change", () => {
        for (const { check } of entries) check.checked = groupCheck.checked;
      });
      const syncGroup = () => {
        const checked = entries.filter(({ check }) => check.checked).length;
        groupCheck.checked = checked === entries.length;
        groupCheck.indeterminate = checked > 0 && checked < entries.length;
      };
      for (const { check } of entries) check.addEventListener("change", syncGroup);
      syncGroup();
      section.append(rows);
      usageResults.append(section);
      usageSelections.push(entries);
      selectableGroups += 1;
    });
    if (parsed.unmatched.length) {
      const list = parsed.unmatched.map(([label, count]) => `${label}（${count} 行）`).join("、");
      usageResults.append(node("p", "usage-unmatched",
        `以下用量未填入（队员不在名单，或所在周期无其分配行）：${list}`));
    }
    get("usage-apply").disabled = selectableGroups === 0;
    usageDialog.showModal();
  }

  usageFile.addEventListener("change", async () => {
    const file = usageFile.files[0];
    if (!file) return;
    usageFile.value = "";
    const period = ledger.periods.find(item => item.id === selectedPeriodId);
    if (!period || !period.cycles.length) {
      showNotice("当前主要周期还没有可统计的次要周期。", "error");
      return;
    }
    let parsed;
    try {
      parsed = UsageCsv.parse(await file.text(), {
        members: ledger.members,
        cycles: period.cycles.map(cycle => ({
          start: cycle.start,
          end: cycle.end,
          memberIds: cycle.allocations.map(row => row.memberId).filter(Boolean),
        })),
      });
    } catch (error) {
      showNotice(`CSV 解析失败：${error.message}`, "error");
      return;
    }
    showUsageResults(parsed, period);
  });

  get("usage-cancel").addEventListener("click", closeUsageDialog);
  usageDialog.addEventListener("cancel", event => {
    event.preventDefault();
    closeUsageDialog();
  });
  get("usage-import-form").addEventListener("submit", event => {
    event.preventDefault();
    let applied = 0;
    for (const entries of usageSelections) {
      for (const { row, sum, check } of entries) {
        if (!check.checked) continue;
        row.actualPoints = sum;
        applied += 1;
      }
    }
    closeUsageDialog();
    if (!applied) {
      showNotice("未勾选任何要填入的结果。");
      return;
    }
    markEdited();
    renderPeriodEditor();
    showNotice(`已从 CSV 填入 ${applied} 项实际用量。`);
  });

  // Export stays as a plain-file backup / migration tool; the ledger on the
  // server is always plaintext, so there is nothing to encrypt here anymore.
  exportButton.addEventListener("click", () => {
    if (exportButton.disabled) return;
    let data;
    try {
      data = Billing.readLedger(ledger);
    } catch (error) {
      showNotice(`请检查录入内容：${error.message}`, "error");
      return;
    }

    setFileOperationBusy(true);
    try {
      const contents = `${JSON.stringify(data, null, 2)}\n`;
      const url = URL.createObjectURL(new Blob([contents], { type: "application/json" }));
      const link = node("a");
      link.href = url;
      link.download = "billing.json";
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      showNotice("已导出账本备份 JSON（明文）。");
    } catch (error) {
      showNotice(`导出失败：${error.message}`, "error");
    } finally {
      setFileOperationBusy(false);
    }
  });

  setLoadedState(false);
  renderPeriodPicker();
  renderPeriodEditor();
  renderMembers();
  loadFromServer();
})();

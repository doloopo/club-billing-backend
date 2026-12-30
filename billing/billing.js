"use strict";

const Billing = (() => {
  const integerFormat = new Intl.NumberFormat("zh-CN");
  const encryptedFormat = "club-billing-encrypted";
  // Version 1 uses PBKDF2-SHA-256 with 600,000 rounds and AES-256-GCM.
  const encryptionVersion = 1;
  const passwordIterations = 600_000;
  const saltLength = 16;
  const ivLength = 12;

  function record(value, label) {
    if (!value || typeof value !== "object" || Array.isArray(value)) {
      throw new Error(`${label}的格式不正确。`);
    }
    return value;
  }

  function list(value, label) {
    if (!Array.isArray(value)) throw new Error(`${label}必须是列表。`);
    return value;
  }

  function text(value, label) {
    if (typeof value !== "string" || !value.trim()) throw new Error(`请填写${label}。`);
    return value.trim();
  }

  function addUnique(ids, id, label) {
    if (ids.has(id)) throw new Error(`${label}重复。`);
    ids.add(id);
  }

  function date(value, label) {
    if (typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value) && !value.startsWith("0000-")) {
      const parsed = new Date(`${value}T00:00:00Z`);
      if (!Number.isNaN(parsed.getTime()) && parsed.toISOString().slice(0, 10) === value) return value;
    }
    throw new Error(`${label}必须是有效日期（YYYY-MM-DD）。`);
  }

  // A boundary may be a whole day or carry a time precise to the minute or second.
  function datetime(value, label) {
    if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?)?$/.test(value)) {
      throw new Error(`${label}必须是有效日期或日期时间（YYYY-MM-DD 或 YYYY-MM-DDTHH:MM[:SS]）。`);
    }
    date(value.slice(0, 10), label);
    const time = value.slice(11);
    if (time) {
      const [hour, minute, second = "00"] = time.split(":");
      if (Number(hour) > 23 || Number(minute) > 59 || Number(second) > 59) {
        throw new Error(`${label}的时分秒超出范围。`);
      }
    }
    return value;
  }

  // Whole-day starts mean midnight; whole-day ends cover the entire day. Seconds are padded so the
  // fixed-width strings compare lexicographically.
  function expandStart(value) {
    if (!value) return value;
    if (value.length === 10) return `${value}T00:00:00`;
    return value.length === 16 ? `${value}:00` : value;
  }

  function expandEnd(value) {
    if (!value) return value;
    if (value.length === 10) return `${value}T23:59:59`;
    return value.length === 16 ? `${value}:00` : value;
  }

  function range(source, label) {
    const start = datetime(source.start, `${label}的开始时间`);
    const end = datetime(source.end, `${label}的结束时间`);
    if (expandStart(start) > expandEnd(end)) throw new Error(`${label}的结束时间不能早于开始时间。`);
    return { start, end };
  }

  function decimal(value, label) {
    const raw = typeof value === "number" ? String(value) : value;
    if (typeof raw !== "string" || !/^(?:\d+(?:\.\d*)?|\.\d+)$/.test(raw.trim())) {
      throw new Error(`${label}必须是非负数字。`);
    }
    const [integer, fraction = ""] = raw.trim().split(".");
    const whole = integer.replace(/^0+(?=\d)/, "") || "0";
    const places = fraction.replace(/0+$/, "");
    return places ? `${whole}.${places}` : whole;
  }

  // Actual usage is display-only: blank means "not recorded" and is omitted entirely.
  function optionalDecimal(value, label) {
    if (value == null || (typeof value === "string" && !value.trim())) return undefined;
    return decimal(value, label);
  }

  function decimalPlaces(value) {
    return (value.split(".")[1] || "").length;
  }

  function maxPlaces(values) {
    return values.reduce((max, value) => Math.max(max, decimalPlaces(value)), 0);
  }

  function toUnits(value, places) {
    const [whole, fraction = ""] = value.split(".");
    return BigInt(whole + fraction.padEnd(places, "0"));
  }

  // When the ledger carries more precision than the caller wants to show, scale down with
  // round-half-up before formatting; the default keeps the value's own precision.
  function formatPoints(units, places, maxPlaces = places) {
    if (places > maxPlaces) {
      const divisor = 10n ** BigInt(places - maxPlaces);
      units = (units + divisor / 2n) / divisor;
      places = maxPlaces;
    }
    if (!places) return units.toString();
    const digits = units.toString().padStart(places + 1, "0");
    const fraction = digits.slice(-places).replace(/0+$/, "");
    const whole = digits.slice(0, -places);
    return fraction ? `${whole}.${fraction}` : whole;
  }

  function sumPoints(values) {
    const places = maxPlaces(values);
    const units = values.reduce((sum, value) => sum + toUnits(value, places), 0n);
    return formatPoints(units, places);
  }

  function percentage(value, label) {
    const raw = typeof value === "string" ? value.trim().replace(/[%％]$/, "") : value;
    const result = decimal(raw, label);
    const places = decimalPlaces(result);
    if (toUnits(result, places) > toUnits("100", places)) throw new Error(`${label}不能超过 100%。`);
    return result;
  }

  function percentageBalance(values) {
    const allocated = sumPoints(values);
    const places = decimalPlaces(allocated);
    const balance = toUnits("100", places) - toUnits(allocated, places);
    return {
      allocated,
      remaining: balance >= 0n ? formatPoints(balance, places) : null,
      excess: balance < 0n ? formatPoints(-balance, places) : null,
    };
  }

  function pointsFromPercentage(total, share) {
    const totalPlaces = decimalPlaces(total);
    const sharePlaces = decimalPlaces(share);
    const units = toUnits(total, totalPlaces) * toUnits(share, sharePlaces);
    return formatPoints(units, totalPlaces + sharePlaces + 2);
  }

  function formatPercentage(points, total) {
    if (total === 0n) return "—";
    const scaled = points * 10_000n;
    const rounded = (scaled + total / 2n) / total;
    const label = `${formatPoints(rounded, 2)}%`;
    return scaled % total === 0n ? label : `约 ${label}`;
  }

  function formatMoney(cents) {
    const yuan = integerFormat.format(cents / 100n);
    const change = (cents % 100n).toString().padStart(2, "0");
    return `¥${yuan}.${change}`;
  }

  function readCycle(source, label, period, memberIds) {
    const cycle = record(source, label);
    const { start, end } = range(cycle, label);
    if (expandStart(start) < expandStart(period.start) || expandEnd(end) > expandEnd(period.end)) {
      throw new Error(`${label}必须落在所属主要周期内。`);
    }

    const mode = cycle.allocationMode ?? "points";
    if (mode !== "points" && mode !== "percentage") throw new Error(`${label}的录入方式不正确。`);
    const byPercentage = mode === "percentage";
    const expected = cycle.totalPoints;
    const missingTotal = expected == null || (typeof expected === "string" && !expected.trim());
    if (byPercentage && missingTotal) throw new Error(`${label}：请填写总用量额度。`);

    const usedMembers = new Set();
    const allocations = list(cycle.allocations, `${label}的成员分配`).map((sourceRow, index) => {
      const rowLabel = `${label} · 分配 ${index + 1}`;
      const row = record(sourceRow, rowLabel);
      const memberId = text(row.memberId, `${rowLabel}的成员`);
      if (!memberIds.has(memberId)) throw new Error(`${rowLabel}引用的成员不存在。`);
      addUnique(usedMembers, memberId, `${label}的分配成员`);
      const allocation = byPercentage
        ? { memberId, percentage: percentage(row.percentage, `${rowLabel}的占比`) }
        : { memberId, points: decimal(row.points, `${rowLabel}的用量额度`) };
      const actualPoints = optionalDecimal(row.actualPoints, `${rowLabel}的实际用量`);
      if (actualPoints !== undefined) allocation.actualPoints = actualPoints;
      return allocation;
    });

    const result = { start, end, allocations };
    if (byPercentage) {
      const totalPoints = decimal(expected, `${label}的总用量额度`);
      const allocated = sumPoints(allocations.map(row => row.percentage));
      if (allocated !== "100") {
        throw new Error(`${label}：已分配 ${allocated}%，各成员的占比合计必须为 100%。`);
      }
      return { ...result, allocationMode: mode, totalPoints };
    }
    if (missingTotal) return result;

    const declared = decimal(expected, `${label}的商定总用量额度`);
    const actual = sumPoints(allocations.map(({ points }) => points));
    if (declared !== actual) {
      throw new Error(`${label}：商定 ${declared} 美元，已分配 ${actual} 美元，两者需要一致。`);
    }
    result.totalPoints = declared;
    return result;
  }

  function readPeriod(source, label, periodIds, memberIds) {
    const period = record(source, label);
    const id = text(period.id, `${label}的编号`);
    addUnique(periodIds, id, `主要周期编号“${id}”`);
    const dates = range(period, label);
    const expenses = list(period.expenses, `${label}的费用`).map((sourceExpense, index) => {
      const expenseLabel = `${label} · 费用 ${index + 1}`;
      const expense = record(sourceExpense, expenseLabel);
      const expenseDate = date(expense.date, `${expenseLabel}的发生日期`);
      // Expenses are day-granular, so compare them against the boundary dates only.
      if (expenseDate < dates.start.slice(0, 10) || expenseDate > dates.end.slice(0, 10)) {
        throw new Error(`${expenseLabel}的发生日期必须落在所属主要周期内。`);
      }
      const [yuan, fraction = ""] = decimal(expense.amount, `${expenseLabel}的金额`).split(".");
      if (fraction.length > 2) throw new Error(`${expenseLabel}的金额最多有两位小数。`);
      return {
        date: expenseDate,
        description: text(expense.description, `${expenseLabel}的事项`),
        amount: `${yuan}.${fraction.padEnd(2, "0")}`,
      };
    });
    const cycles = list(period.cycles, `${label}的次要周期`).map((cycle, index) =>
      readCycle(cycle, `${label} · 次要周期 ${index + 1}`, dates, memberIds),
    );
    return { id, ...dates, expenses, cycles };
  }

  function readLedger(source) {
    const data = record(source, "账本");
    const memberIds = new Set();
    const members = list(data.members, "成员名单").map((sourceMember, index) => {
      const label = `成员 ${index + 1}`;
      const member = record(sourceMember, label);
      const id = text(member.id, `${label}的编号`);
      addUnique(memberIds, id, `成员编号“${id}”`);
      const result = { id, name: text(member.name, `${label}的姓名`) };
      if (member.inactive === true) result.inactive = true;
      return result;
    });
    const periodIds = new Set();
    const periods = list(data.periods, "主要周期").map((period, index) =>
      readPeriod(period, `主要周期 ${index + 1}`, periodIds, memberIds),
    );
    return data.sample === true ? { sample: true, members, periods } : { members, periods };
  }

  function parseJson(contents) {
    try {
      return JSON.parse(contents.replace(/^\uFEFF/, ""));
    } catch {
      throw new Error("账本不是有效的 JSON 文件。");
    }
  }

  function parseLedger(contents) {
    return readLedger(parseJson(contents));
  }

  function encodeBytes(bytes) {
    const chunkSize = 16_384;
    let binary = "";
    for (let start = 0; start < bytes.length; start += chunkSize) {
      binary += String.fromCharCode(...bytes.subarray(start, start + chunkSize));
    }
    return btoa(binary);
  }

  function decodeBytes(value) {
    if (typeof value !== "string") throw new Error("加密账本的格式不正确。");
    try {
      return Uint8Array.from(atob(value), character => character.charCodeAt(0));
    } catch {
      throw new Error("加密账本的格式不正确。");
    }
  }

  function readLedgerFile(contents) {
    const data = parseJson(contents);
    if (data?.format !== encryptedFormat) return { ledger: readLedger(data) };
    if (data.version !== encryptionVersion) throw new Error("当前页面不支持这个加密账本版本。");

    const salt = decodeBytes(data.salt);
    const iv = decodeBytes(data.iv);
    const ciphertext = decodeBytes(data.ciphertext);
    if (salt.length !== saltLength || iv.length !== ivLength || ciphertext.length <= 16) {
      throw new Error("加密账本的格式不正确或文件已损坏。");
    }
    return { encrypted: { salt, iv, ciphertext } };
  }

  function webCrypto() {
    const crypto = globalThis.crypto;
    if (!crypto?.subtle) throw new Error("当前页面无法使用加密功能，请通过 HTTPS 或 localhost 打开。");
    return crypto;
  }

  async function deriveLedgerKey(crypto, password, salt, usage) {
    if (typeof password !== "string" || !password.length) throw new Error("请输入账本密码。");
    const bytes = new TextEncoder().encode(password);
    const base = await crypto.subtle.importKey("raw", bytes, "PBKDF2", false, ["deriveKey"]);
    return crypto.subtle.deriveKey(
      { name: "PBKDF2", salt, iterations: passwordIterations, hash: "SHA-256" },
      base,
      { name: "AES-GCM", length: 256 },
      false,
      [usage],
    );
  }

  async function encryptLedger(ledger, password) {
    const crypto = webCrypto();
    const salt = crypto.getRandomValues(new Uint8Array(saltLength));
    const iv = crypto.getRandomValues(new Uint8Array(ivLength));
    const key = await deriveLedgerKey(crypto, password, salt, "encrypt");
    const plaintext = new TextEncoder().encode(JSON.stringify(ledger));
    const ciphertext = await crypto.subtle.encrypt({ name: "AES-GCM", iv }, key, plaintext);
    return {
      format: encryptedFormat,
      version: encryptionVersion,
      salt: encodeBytes(salt),
      iv: encodeBytes(iv),
      ciphertext: encodeBytes(new Uint8Array(ciphertext)),
    };
  }

  async function decryptLedger({ salt, iv, ciphertext }, password) {
    const crypto = webCrypto();
    const key = await deriveLedgerKey(crypto, password, salt, "decrypt");
    let plaintext;
    try {
      plaintext = await crypto.subtle.decrypt({ name: "AES-GCM", iv }, key, ciphertext);
    } catch {
      throw new Error("密码不正确，或账本文件已损坏。");
    }
    return parseLedger(new TextDecoder("utf-8", { fatal: true }).decode(plaintext));
  }

  function memberLabels(members) {
    const names = members.map(({ name }) => name.trim() || "未命名成员");
    const counts = new Map();
    for (const name of names) counts.set(name, (counts.get(name) || 0) + 1);
    return new Map(members.map(({ id }, index) => {
      const name = names[index];
      return [id, counts.get(name) > 1 ? `${name}（成员 ${index + 1}）` : name];
    }));
  }

  function formatDate(value) {
    const [day, time = ""] = value.split("T");
    const label = day.replaceAll("-", ".");
    if (!time) return label;
    const [hour, minute, second = "00"] = time.split(":");
    if (hour === "00" && minute === "00" && second === "00") return label;
    const clock = second === "00" ? `${hour}:${minute}` : `${hour}:${minute}:${second}`;
    return `${label} ${clock}`;
  }

  function formatRange({ start, end }) {
    return `${formatDate(start || "待填写")} – ${formatDate(end || "待填写")}`;
  }

  function byDateRange(a, b) {
    return expandStart(a.start).localeCompare(expandStart(b.start)) ||
      expandEnd(a.end).localeCompare(expandEnd(b.end));
  }

  function allocateCents(cents, pointsByMember, totalPoints) {
    if (totalPoints === 0n) return [];

    const shares = Array.from(pointsByMember, ([memberId, points]) => {
      const weighted = cents * points;
      return { memberId, points, cents: weighted / totalPoints, remainder: weighted % totalPoints };
    });
    const unpaid = cents - shares.reduce((sum, share) => sum + share.cents, 0n);
    if (unpaid > 0n) {
      // Give spare cents to the largest remainders; the member ID breaks ties consistently.
      const ranked = [...shares].sort((a, b) => {
        if (a.remainder !== b.remainder) return a.remainder > b.remainder ? -1 : 1;
        if (a.memberId === b.memberId) return 0;
        return a.memberId < b.memberId ? -1 : 1;
      });
      for (let index = 0; index < Number(unpaid); index += 1) ranked[index].cents += 1n;
    }
    return shares;
  }

  function summarize(period) {
    const pointCycles = period.cycles.map(cycle => {
      if (cycle.allocationMode !== "percentage") return cycle;
      const allocations = cycle.allocations.map(({ memberId, percentage, actualPoints }) => {
        const allocation = { memberId, points: pointsFromPercentage(cycle.totalPoints, percentage) };
        if (actualPoints !== undefined) allocation.actualPoints = actualPoints;
        return allocation;
      });
      return { ...cycle, allocations };
    });
    const places = maxPlaces(pointCycles.flatMap(cycle =>
      cycle.allocations.flatMap(row => [row.points, row.actualPoints].filter(value => value !== undefined)),
    ));
    const pointsByMember = new Map();
    const cycles = pointCycles.sort(byDateRange).map(cycle => {
      let total = 0n;
      let actualTotal = 0n;
      let hasActual = false;
      const allocations = cycle.allocations.map(({ memberId, points, actualPoints }) => {
        const units = toUnits(points, places);
        if (units > 0n) pointsByMember.set(memberId, (pointsByMember.get(memberId) || 0n) + units);
        total += units;
        const allocation = { memberId, points: units };
        if (actualPoints !== undefined) {
          allocation.actual = toUnits(actualPoints, places);
          actualTotal += allocation.actual;
          hasActual = true;
        }
        return allocation;
      });
      return { ...cycle, allocations, points: total, actual: actualTotal, hasActual };
    });
    const expenses = [...period.expenses].sort((a, b) => a.date.localeCompare(b.date)).map(expense => ({
      ...expense,
      cents: toUnits(expense.amount, 2),
    }));
    const cents = expenses.reduce((sum, expense) => sum + expense.cents, 0n);
    const points = cycles.reduce((sum, cycle) => sum + cycle.points, 0n);
    return { places, cycles, expenses, cents, points, shares: allocateCents(cents, pointsByMember, points) };
  }

  return {
    byDateRange, decimal, decryptLedger, encryptLedger, formatDate, formatMoney, formatPercentage, formatPoints,
    formatRange, memberLabels, optionalDecimal, parseLedger, percentage, percentageBalance, pointsFromPercentage,
    readLedger, readLedgerFile, summarize, sumPoints,
  };
})();

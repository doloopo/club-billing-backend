"use strict";

// Parses usage CSV exports into per-cycle, per-member totals. Pure logic with no DOM access so it
// can be unit-tested outside the browser. Times in the CSV are UTC (with Z or an explicit offset);
// cycle boundaries are local wall-clock strings, so both are compared as absolute milliseconds.
const UsageCsv = (() => {
  const costPattern = /^(?:\d+(?:\.\d*)?|\.\d+)$/;
  const atPattern = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(Z|[+-]\d{2}:?\d{2})?$/;
  const boundaryPattern = /^\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?)?$/;

  function sniffDelimiter(headerLine) {
    let delimiter = ",";
    let best = 0;
    for (const candidate of [",", ";", "\t"]) {
      const count = headerLine.split(candidate).length - 1;
      if (count > best) {
        best = count;
        delimiter = candidate;
      }
    }
    return delimiter;
  }

  // Whole-file scan. The fast path handles the common no-quotes case; the careful path is a small
  // state machine that also copes with delimiters and newlines inside quoted fields.
  function eachRow(contents, delimiter, onRow) {
    if (!contents.includes('"')) {
      const lines = contents.split(/\r\n|\n|\r/);
      for (let index = 0; index < lines.length; index += 1) {
        const line = lines[index];
        if (line) onRow(line.split(delimiter));
      }
      return;
    }
    let row = [];
    let field = "";
    let quoted = false;
    for (let index = 0; index < contents.length; index += 1) {
      const character = contents[index];
      if (quoted) {
        if (character === '"') {
          if (contents[index + 1] === '"') {
            field += '"';
            index += 1;
          } else {
            quoted = false;
          }
        } else {
          field += character;
        }
      } else if (character === '"') {
        quoted = true;
      } else if (character === delimiter) {
        row.push(field);
        field = "";
      } else if (character === "\n" || character === "\r") {
        row.push(field);
        field = "";
        onRow(row);
        row = [];
        if (character === "\r" && contents[index + 1] === "\n") index += 1;
      } else {
        field += character;
      }
    }
    if (field !== "" || row.length) {
      row.push(field);
      onRow(row);
    }
  }

  // Returns the event's absolute time in ms, or null when the value is malformed. Fractional seconds
  // beyond milliseconds are truncated; a missing zone suffix is treated as UTC.
  function parseEventMs(raw) {
    if (typeof raw !== "string") return null;
    const match = atPattern.exec(raw.trim());
    if (!match) return null;
    const month = Number(match[2]);
    const day = Number(match[3]);
    const hour = Number(match[4]);
    const minute = Number(match[5]);
    const second = Number(match[6]);
    if (month < 1 || month > 12 || day < 1 || day > 31) return null;
    if (hour > 23 || minute > 59 || second > 59) return null;
    let ms = Date.UTC(Number(match[1]), month - 1, day, hour, minute, second);
    const zone = match[7];
    if (zone && zone !== "Z") {
      const zoneHours = Number(zone.slice(1, 3));
      const zoneMinutes = Number(zone.slice(-2));
      if (zoneHours > 23 || zoneMinutes > 59) return null;
      ms += (zone[0] === "-" ? 1 : -1) * (zoneHours * 60 + zoneMinutes) * 60_000;
    }
    return ms;
  }

  // Cycle boundaries are local wall-clock strings; a date-only start means midnight and a
  // date-only end covers the entire day, matching the ledger's validation semantics.
  function boundaryMs(value, isEnd) {
    if (typeof value !== "string" || !boundaryPattern.test(value)) return null;
    const [day, time = isEnd ? "23:59:59" : "00:00:00"] = value.split("T");
    const [year, month, date] = day.split("-").map(Number);
    if (month < 1 || month > 12 || date < 1 || date > 31) return null;
    const [hour = 0, minute = 0, second = 0] = time.split(":").map(Number);
    if (hour > 23 || minute > 59 || second > 59) return null;
    const ms = new Date(year, month - 1, date, hour, minute, second).getTime();
    return Number.isNaN(ms) ? null : ms;
  }

  function formatLocalMoment(ms) {
    const date = new Date(ms);
    const pad = value => String(value).padStart(2, "0");
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
      `T${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
  }

  // Imported sums are rounded (half up) to a fixed number of decimal places so the filled value
  // never carries a long tail; the dialog shows exactly what would be filled in.
  const maxSumPlaces = 4;

  function roundedSum(value) {
    const [whole, fraction = ""] = value.split(".");
    if (fraction.length <= maxSumPlaces) return value;
    const rest = fraction.slice(maxSumPlaces);
    const units = BigInt(whole + fraction.slice(0, maxSumPlaces)) + (rest[0] >= "5" ? 1n : 0n);
    const digits = units.toString().padStart(maxSumPlaces + 1, "0");
    const kept = digits.slice(-maxSumPlaces).replace(/0+$/, "");
    return kept ? `${digits.slice(0, -maxSumPlaces)}.${kept}` : digits.slice(0, -maxSumPlaces);
  }

  // members: [{ id, name }]; cycles: [{ start, end, memberIds }] in display order.
  // Labels match member names exactly (trimmed); duplicate roster names never match, and rows that
  // fall inside a cycle but cannot be attributed are counted per label instead of silently dropped.
  function parse(contents, { members, cycles }) {
    const text = typeof contents === "string" ? contents.replace(/^\uFEFF/, "") : "";
    if (!text.trim()) throw new Error("文件内容为空。");
    const firstNewline = text.indexOf("\n");
    const headerLine = (firstNewline === -1 ? text : text.slice(0, firstNewline)).replace(/[\r\n]+$/, "");
    const delimiter = sniffDelimiter(headerLine);

    const nameToId = new Map();
    const nameCounts = new Map();
    for (const { id, name } of members) {
      const key = typeof name === "string" ? name.trim() : "";
      if (!key) continue;
      nameCounts.set(key, (nameCounts.get(key) || 0) + 1);
      nameToId.set(key, id);
    }
    for (const [key, count] of nameCounts) {
      if (count > 1) nameToId.delete(key);
    }

    const groups = cycles.map(({ start, end, memberIds }) => {
      const startMs = boundaryMs(start, false);
      const endMs = boundaryMs(end, true);
      const uniqueIds = [...new Set(memberIds.filter(Boolean))];
      const reasons = [];
      if (startMs === null || endMs === null) reasons.push("起止未填或不合法");
      if (!uniqueIds.length) reasons.push("无分配行");
      return {
        startMs,
        endMs,
        memberIds: uniqueIds,
        reasons,
        selectable: reasons.length === 0,
        insideCount: 0,
        buckets: new Map(),
      };
    });

    let sawHeader = false;
    let atColumn = -1;
    let labelColumn = -1;
    let costColumn = -1;
    let totalRows = 0;
    let skippedRows = 0;
    let csvMinMs = Infinity;
    let csvMaxMs = -Infinity;
    const unmatched = new Map();

    eachRow(text, delimiter, fields => {
      if (!sawHeader) {
        sawHeader = true;
        for (let index = 0; index < fields.length; index += 1) {
          const name = fields[index].trim();
          if (name === "at") atColumn = index;
          else if (name === "label") labelColumn = index;
          else if (name === "cost") costColumn = index;
        }
        if (atColumn < 0 || labelColumn < 0 || costColumn < 0) {
          throw new Error("表头缺少 at / label / cost 列。");
        }
        return;
      }
      totalRows += 1;
      const atMs = parseEventMs(fields[atColumn]);
      const costRaw = fields[costColumn];
      const cost = typeof costRaw === "string" ? costRaw.trim() : "";
      if (atMs === null || !cost || !costPattern.test(cost)) {
        skippedRows += 1;
        return;
      }
      const label = typeof fields[labelColumn] === "string" ? fields[labelColumn].trim() : "";
      if (atMs < csvMinMs) csvMinMs = atMs;
      if (atMs > csvMaxMs) csvMaxMs = atMs;
      const memberId = nameToId.get(label);
      let insideAny = false;
      let attributed = false;
      for (const group of groups) {
        if (!group.selectable || atMs < group.startMs || atMs > group.endMs) continue;
        group.insideCount += 1;
        insideAny = true;
        if (memberId === undefined || !group.memberIds.includes(memberId)) continue;
        let bucket = group.buckets.get(memberId);
        if (!bucket) {
          bucket = [];
          group.buckets.set(memberId, bucket);
        }
        bucket.push(cost);
        attributed = true;
      }
      if (insideAny && !attributed) {
        const key = label || "（空）";
        unmatched.set(key, (unmatched.get(key) || 0) + 1);
      }
    });
    if (!sawHeader) throw new Error("表头缺少 at / label / cost 列。");

    const result = {
      totalRows,
      skippedRows,
      validRows: totalRows - skippedRows,
      rangeStart: csvMinMs === Infinity ? null : formatLocalMoment(csvMinMs),
      rangeEnd: csvMaxMs === -Infinity ? null : formatLocalMoment(csvMaxMs),
      groups: [],
      unmatched: [...unmatched.entries()],
    };
    for (const group of groups) {
      if (!group.selectable) {
        result.groups.push({ selectable: false, reasons: group.reasons });
        continue;
      }
      const warnings = [];
      if (group.insideCount === 0) {
        warnings.push("周期内无数据");
      } else {
        if (csvMinMs > group.startMs) warnings.push("数据未覆盖周期开始");
        if (csvMaxMs < group.endMs) warnings.push("数据未覆盖周期结束");
      }
      result.groups.push({
        selectable: true,
        reasons: [],
        covered: warnings.length === 0,
        warnings,
        sums: group.memberIds.map(memberId => ({
          memberId,
          sum: roundedSum(Billing.sumPoints(group.buckets.get(memberId) || [])),
        })),
      });
    }
    return result;
  }

  return { parse };
})();

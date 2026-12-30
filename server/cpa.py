"""CPA 用量同步（移植自 export_request_events.py）。

第 1 部分（拉取事件 → 构建与网页导出一致的 CSV）与第 2 部分（CSV 汇总 →
填写实际用量 → 自动顺延周期）逐字保留脚本行为；区别只有三点：

1. 不再读写本地文件、不再跑 Hexo —— 管线止于返回规范化账本 + 报告，
   落盘交给 server.store（原子写 / 备份 / revision）。
2. 失败以 CpaError 异常上报，不再 sys.exit —— 由后台任务统一记录。
3. fetch_events 依赖可注入（base_url / management_key / on_progress），
   便于在测试中 mock 上游接口。

注意：usage_parse / boundary_ms 沿用脚本语义 —— 周期起止是「本地挂钟时间」，
与 CSV 的绝对时间比较依赖进程时区。容器必须以 TZ=Asia/Shanghai 运行
（见 docker-compose.yml），否则边界归档会偏移时区差。
"""

import calendar
import os
import re
import time
from datetime import datetime, timedelta, timezone

import requests

from .ledger import LedgerError, expand_end, expand_start, js_number_str, sum_points

__all__ = ["CpaError", "DEFAULT_BASE_URL", "build_event_csv", "apply_usage", "fetch_events"]

DEFAULT_BASE_URL = "https://ai.gongxiangjiayuan.abrdns.com"
EVENTS_PATH = "/v0/management/plugins/cpa-key-billing/events"
PAGE_SIZE = 1000
MAX_RETRIES = 3
RETRY_WAIT = 3


class CpaError(Exception):
    """CPA 接口访问失败（认证、网络、响应格式）。"""


# ---------------------------------------------------------------------------
# 与网页端导出逐字节一致的 CSV 构建（对应脚本第 1 部分）
# ---------------------------------------------------------------------------

EVENT_CSV_COLUMNS = [
    "at", "preview", "label", "billing_model", "upstream_model", "executor_type",
    "request_id", "trace_id", "session_id", "parent_session_id", "access_provider",
    "is_native_key", "base_url", "credential_ref", "endpoint", "transport", "stream",
    "credential", "reasoning_effort", "service_tier", "effective_service_tier",
    "response_service_tier", "failed", "ttft_ms", "latency_ms", "output_tps",
    "input_tokens", "billed_output_tokens", "reasoning_tokens", "cache_read_tokens",
    "cache_write_tokens", "cache_write_5m_tokens", "cache_write_1h_tokens",
    "image_input_tokens", "image_cache_read_tokens", "image_output_tokens",
    "audio_input_tokens", "audio_cache_read_tokens", "audio_output_tokens",
    "multiplier", "currency", "cost", "user_agent", "x_forwarded_for",
    "generate", "selection_id", "measurements",
]


def csv_cell(value):
    """网页端 csvCell：null/undefined → 裸空串；其余值恒加引号。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, (int, float)):
        text = js_number_str(value)
    else:
        text = str(value)
    return '"' + text.replace('"', '""') + '"'


def _num(value):
    return 0 if value is None else value


def request_input_tokens(cost):
    """网页端 requestInputTokens：JS 里 null 相加按 0 处理。"""
    return _num(cost.get("uncached_input_tokens")) + _num(cost.get("cache_read_tokens")) + _num(cost.get("cache_write_tokens"))


def output_tps(cost, latency_ms, measured):
    """网页端 outputTPS。"""
    if measured and latency_ms and latency_ms > 0:
        return (cost.get("billed_output_tokens") or 0) * 1000 / latency_ms
    return None


def build_event_csv(entries):
    """复刻网页端 eventCSV(entries, "events", null)：BOM + CRLF + 全列引号。"""
    lines = [",".join(csv_cell(col) for col in EVENT_CSV_COLUMNS)]
    for entry in entries:
        cost = entry.get("cost") or {}
        execution = entry.get("execution") or {}
        measured = entry.get("accounting_quality") == "complete"
        measurements = execution.get("measurements")
        row = dict(entry)
        row.update(cost)
        row.update(execution)
        row["measurements"] = (
            json_dumps_compact(measurements) if measurements else None
        )
        row["multiplier"] = cost.get("multiplier") or 1
        row["cost"] = cost.get("total")
        row["input_tokens"] = request_input_tokens(cost)
        row["output_tps"] = output_tps(cost, entry.get("latency_ms"), measured)
        lines.append(",".join(
            csv_cell(None if (col.endswith("_tokens") and not measured) else row.get(col))
            for col in EVENT_CSV_COLUMNS
        ))
    return "\ufeff" + "\r\n".join(lines) + "\r\n"


def json_dumps_compact(value):
    import json
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def iso_z(dt):
    """2026-12-13T13:15:08.766Z 格式，与网页端一致。"""
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# 拉取事件（分页 + 重试；依赖可注入）
# ---------------------------------------------------------------------------

def _fetch_page(session, url, params, timeout, max_retries, retry_wait):
    for attempt in range(1, max_retries + 1):
        try:
            response = session.get(url, params=params, timeout=timeout)
            if response.status_code == 401:
                raise CpaError("认证失败(401)，请检查 CPA_MANAGEMENT_KEY 是否正确。")
            if response.status_code == 403:
                raise CpaError("权限不足(403)，该密钥可能不是管理密钥。")
            response.raise_for_status()
            return response.json()
        except CpaError:
            raise
        except (requests.RequestException, ValueError) as exc:
            if attempt == max_retries:
                raise CpaError(f"请求 CPA 接口失败：{exc}") from exc
            time.sleep(retry_wait)


def fetch_events(days, *, base_url=None, management_key=None, on_progress=None,
                 page_size=PAGE_SIZE, max_retries=MAX_RETRIES, retry_wait=RETRY_WAIT,
                 timeout=60):
    """按 snapshot_id 分页拉取最近 days 天的事件（与网页端导出行为相同）。"""
    base = (base_url or os.environ.get("CPA_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    key = management_key if management_key is not None else os.environ.get("CPA_MANAGEMENT_KEY", "")
    if not key:
        raise CpaError("未配置 CPA_MANAGEMENT_KEY（管理密钥）。")

    session = requests.Session()
    session.headers.update({
        "Accept": "*/*",
        "User-Agent": "billing-server-sync/1.0",
        "Authorization": key,
    })

    to = datetime.now(timezone.utc)
    frm = to - timedelta(days=days)
    snapshot_id = None
    total = None
    offset = 0
    collected = []

    while True:
        params = {"from": iso_z(frm), "to": iso_z(to), "limit": page_size, "offset": offset}
        if snapshot_id:
            params["snapshot_id"] = snapshot_id
        data = _fetch_page(session, base + EVENTS_PATH, params, timeout, max_retries, retry_wait)

        if snapshot_id is None:  # 第一页：记录快照与总数
            snapshot_id = data.get("snapshot_id")
            total = data.get("total", 0)

        entries = data.get("entries", [])
        collected.extend(entries)
        offset += len(entries)
        if on_progress:
            on_progress(len(collected), total or 0)

        if not entries or (total is not None and len(collected) >= total):
            break

    return collected


# ---------------------------------------------------------------------------
# CSV 汇总 → 实际用量（对应脚本第 2 部分；纯逻辑，无 IO）
# ---------------------------------------------------------------------------

AT_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(Z|[+-]\d{2}:?\d{2})?$"
)
BOUNDARY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?)?$")
COST_RE = re.compile(r"^(?:\d+(?:\.\d*)?|\.\d+)$")
MAX_SUM_PLACES = 4


def sniff_delimiter(header_line):
    best, delimiter = 0, ","
    for candidate in [",", ";", "\t"]:
        count = header_line.count(candidate)
        if count > best:
            best, delimiter = count, candidate
    return delimiter


def each_row(contents, delimiter, on_row):
    """usage-csv.js eachRow 的逐字移植（含引号状态机）。"""
    if '"' not in contents:
        for line in re.split(r"\r\n|\n|\r", contents):
            if line:
                on_row(line.split(delimiter))
        return
    row, field, quoted = [], "", False
    index, length = 0, len(contents)
    while index < length:
        character = contents[index]
        if quoted:
            if character == '"':
                if index + 1 < length and contents[index + 1] == '"':
                    field += '"'
                    index += 1
                else:
                    quoted = False
            else:
                field += character
        elif character == '"':
            quoted = True
        elif character == delimiter:
            row.append(field)
            field = ""
        elif character in "\n\r":
            row.append(field)
            field = ""
            on_row(row)
            row = []
            if character == "\r" and index + 1 < length and contents[index + 1] == "\n":
                index += 1
        else:
            field += character
        index += 1
    if field != "" or row:
        row.append(field)
        on_row(row)


def parse_event_ms(raw):
    """CSV 事件时间 → 绝对毫秒（UTC）；与 JS 一致：小数秒直接截断。"""
    if not isinstance(raw, str):
        return None
    match = AT_RE.match(raw.strip())
    if not match:
        return None
    year, month, day, hour, minute, second = (int(match[i]) for i in range(1, 7))
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    if hour > 23 or minute > 59 or second > 59:
        return None
    try:
        ms = calendar.timegm((year, month, day, hour, minute, second, 0, 0, 0)) * 1000
    except Exception:
        return None
    zone = match[7]
    if zone and zone != "Z":
        zone_hours, zone_minutes = int(zone[1:3]), int(zone[-2:])
        if zone_hours > 23 or zone_minutes > 59:
            return None
        ms += (1 if zone[0] == "-" else -1) * (zone_hours * 60 + zone_minutes) * 60_000
    return ms


def boundary_ms(value, is_end):
    """账本周期边界（本地挂钟时间）→ 绝对毫秒；对应 JS new Date(...) 本地时区语义。

    依赖进程时区：容器内必须 TZ=Asia/Shanghai，与原脚本/浏览器的行为一致。
    """
    if not isinstance(value, str) or not BOUNDARY_RE.match(value):
        return None
    day, _, time_part = value.partition("T")
    time_part = time_part or ("23:59:59" if is_end else "00:00:00")
    parts = [int(p) for p in day.split("-")]
    if len(parts) != 3 or not (1 <= parts[1] <= 12 and 1 <= parts[2] <= 31):
        return None
    clock = [int(p) for p in time_part.split(":")]
    while len(clock) < 3:
        clock.append(0)
    year, month, day_num = parts
    hour, minute, second = clock
    if hour > 23 or minute > 59 or second > 59:
        return None
    try:
        dt = datetime(year, month, day_num, hour, minute, second)
    except ValueError:
        return None
    return int(dt.timestamp() * 1000)


def format_local_moment(ms):
    dt = datetime.fromtimestamp(ms / 1000)
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def rounded_sum(value):
    """usage-csv.js roundedSum：保留原精度，超出 4 位时四舍五入（half up）。"""
    whole, _, fraction = value.partition(".")
    if len(fraction) <= MAX_SUM_PLACES:
        return value
    rest = fraction[MAX_SUM_PLACES:]
    units = int(whole + fraction[:MAX_SUM_PLACES]) + (1 if rest[0] >= "5" else 0)
    digits = str(units).zfill(MAX_SUM_PLACES + 1)
    kept = digits[-MAX_SUM_PLACES:].rstrip("0")
    return digits[:-MAX_SUM_PLACES] if not kept else f"{digits[:-MAX_SUM_PLACES]}.{kept}"


class UsageGroup:
    def __init__(self, cycle):
        self.cycle = cycle
        self.start_ms = boundary_ms(cycle.get("start"), False)
        self.end_ms = boundary_ms(cycle.get("end"), True)
        self.member_ids = []
        seen = set()
        for allocation in cycle.get("allocations", []):
            member_id = allocation.get("memberId")
            if member_id and member_id not in seen:
                seen.add(member_id)
                self.member_ids.append(member_id)
        self.reasons = []
        if self.start_ms is None or self.end_ms is None:
            self.reasons.append("起止未填或不合法")
        if not self.member_ids:
            self.reasons.append("无分配行")
        self.selectable = not self.reasons
        self.inside_count = 0
        self.buckets = {}


def usage_parse(contents, members, cycles):
    """UsageCsv.parse 的移植；返回 (parsed, report, groups)。"""
    text = contents[1:] if contents.startswith("\ufeff") else contents
    if not text.strip():
        raise LedgerError("文件内容为空。")
    first_newline = text.find("\n")
    header_line = (text if first_newline == -1 else text[:first_newline]).rstrip("\r\n")
    delimiter = sniff_delimiter(header_line)

    name_to_id = {}
    name_counts = {}
    for member in members:
        key = member.get("name", "").strip() if isinstance(member.get("name"), str) else ""
        if not key:
            continue
        name_counts[key] = name_counts.get(key, 0) + 1
        name_to_id[key] = member["id"]
    name_to_id = {key: mid for key, mid in name_to_id.items() if name_counts[key] == 1}

    groups = [UsageGroup(cycle) for cycle in cycles]

    saw_header = False
    at_column = label_column = cost_column = -1
    total_rows = skipped_rows = 0
    csv_min_ms, csv_max_ms = float("inf"), float("-inf")
    unmatched = {}

    def handle_row(fields):
        nonlocal saw_header, at_column, label_column, cost_column
        nonlocal total_rows, skipped_rows, csv_min_ms, csv_max_ms
        if not saw_header:
            saw_header = True
            for index, field in enumerate(fields):
                name = field.strip()
                if name == "at":
                    at_column = index
                elif name == "label":
                    label_column = index
                elif name == "cost":
                    cost_column = index
            if at_column < 0 or label_column < 0 or cost_column < 0:
                raise LedgerError("表头缺少 at / label / cost 列。")
            return
        total_rows += 1
        at_ms = parse_event_ms(fields[at_column]) if at_column < len(fields) else None
        cost = fields[cost_column].strip() if cost_column < len(fields) else ""
        if at_ms is None or not cost or not COST_RE.match(cost):
            skipped_rows += 1
            return
        label = fields[label_column].strip() if label_column < len(fields) else ""
        csv_min_ms = min(csv_min_ms, at_ms)
        csv_max_ms = max(csv_max_ms, at_ms)
        member_id = name_to_id.get(label)
        inside_any = attributed = False
        for group in groups:
            if not group.selectable or at_ms < group.start_ms or at_ms > group.end_ms:
                continue
            group.inside_count += 1
            inside_any = True
            if member_id is None or member_id not in group.member_ids:
                continue
            group.buckets.setdefault(member_id, []).append(cost)
            attributed = True
        if inside_any and not attributed:
            key = label or "（空）"
            unmatched[key] = unmatched.get(key, 0) + 1

    each_row(text, delimiter, handle_row)
    if not saw_header:
        raise LedgerError("表头缺少 at / label / cost 列。")

    result = {
        "total_rows": total_rows,
        "skipped_rows": skipped_rows,
        "valid_rows": total_rows - skipped_rows,
        "range_start": None if csv_min_ms == float("inf") else format_local_moment(csv_min_ms),
        "range_end": None if csv_max_ms == float("-inf") else format_local_moment(csv_max_ms),
        "unmatched": sorted(unmatched.items()),
    }
    report = []
    for group in groups:
        entry = {"selectable": group.selectable, "reasons": group.reasons}
        if group.selectable:
            warnings = []
            if group.inside_count == 0:
                warnings.append("周期内无数据")
            else:
                if csv_min_ms > group.start_ms:
                    warnings.append("数据未覆盖周期开始")
                if csv_max_ms < group.end_ms:
                    warnings.append("数据未覆盖周期结束")
            entry["covered"] = not warnings
            entry["warnings"] = warnings
            entry["sums"] = [
                {"memberId": member_id, "sum": rounded_sum(sum_points(group.buckets.get(member_id, [])))}
                for member_id in group.member_ids
            ]
        report.append(entry)
    return result, report, groups


# ---------------------------------------------------------------------------
# 目标周期选择与自动顺延
# ---------------------------------------------------------------------------

def cycle_sort_key(cycle):
    return (expand_start(cycle.get("start") or ""), expand_end(cycle.get("end") or ""))


def boundary_datetime(value, is_end):
    ms = boundary_ms(value, is_end)
    return None if ms is None else datetime.fromtimestamp(ms / 1000)


def format_boundary(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def maybe_extend_cycles(period, now, allow_new):
    """最近的次要周期已结束且当前时间越过它时，自动顺延新的周期（沿用成员与额度）。

    返回新建周期的 [{"start", "end"}] 列表（脚本版本为打印，这里改为返回供报告使用）。
    """
    created = []
    if not allow_new:
        return created
    while True:
        latest = max(period["cycles"], key=cycle_sort_key)
        end_dt = boundary_datetime(latest["end"], True)
        if end_dt is None or end_dt >= now:
            break
        start_dt = end_dt + timedelta(seconds=1)
        prev_start = boundary_datetime(latest["start"], False)
        length = (end_dt - prev_start) + timedelta(seconds=1) if prev_start else timedelta(days=7)
        new_end = start_dt + length - timedelta(seconds=1)
        allocations = []
        for row in latest["allocations"]:
            clone = {"memberId": row["memberId"]}
            clone["percentage" if "percentage" in row else "points"] = row.get("percentage", row.get("points"))
            allocations.append(clone)
        new_cycle = {"start": format_boundary(start_dt), "end": format_boundary(new_end), "allocations": allocations}
        if latest.get("allocationMode"):
            new_cycle["allocationMode"] = latest["allocationMode"]
        if latest.get("totalPoints") is not None:
            new_cycle["totalPoints"] = latest["totalPoints"]
        period["cycles"].append(new_cycle)
        # 次要周期必须落在主要周期内，必要时顺延主要周期结束时间
        period_end = boundary_datetime(period["end"], True)
        if period_end is None or new_end > period_end:
            period["end"] = format_boundary(new_end)
        created.append({"start": new_cycle["start"], "end": new_cycle["end"]})
    return created


def _covered_by_data(cycle, csv_min_ms, csv_max_ms):
    return (csv_min_ms is not None
            and csv_min_ms <= boundary_ms(cycle["start"], False)
            and csv_max_ms >= boundary_ms(cycle["end"], True))


def choose_target_cycle(period, now, csv_min_ms, csv_max_ms, cycle_override):
    """选择要填入的次要周期（只会选一个），保留脚本的四级选择逻辑：
    1. 显式指定 cycle N：按时间从近到远第 N 个；
    2. 最近一个已结束、还没录入过实际用量、且 CSV 完整覆盖它的周期（补录上一期）；
    3. 包含“现在”的周期（进行中的当期）；
    4. 兜底：时间最近的一个。
    """
    ordered = sorted(period["cycles"], key=cycle_sort_key, reverse=True)
    if cycle_override:
        if cycle_override > len(ordered):
            raise LedgerError(f"指定目标周期 {cycle_override}：该主要周期只有 {len(ordered)} 个次要周期。")
        return ordered[cycle_override - 1], "指定周期"

    for candidate in ordered:
        end_dt = boundary_datetime(candidate["end"], True)
        if end_dt and end_dt < now and not any("actualPoints" in row for row in candidate["allocations"]) \
                and _covered_by_data(candidate, csv_min_ms, csv_max_ms):
            return candidate, "最近一个已结束且未录入的周期（补录）"
    for candidate in ordered:
        start_dt, end_dt = boundary_datetime(candidate["start"], False), boundary_datetime(candidate["end"], True)
        if start_dt and end_dt and start_dt <= now <= end_dt:
            return candidate, "进行中的当期"
    return ordered[0], "时间最近的一个周期"


def member_labels(members):
    names = [m.get("name", "").strip() or "未命名成员" for m in members]
    counts = {}
    for name in names:
        counts[name] = counts.get(name, 0) + 1
    return {
        m["id"]: (names[i] + (f"（成员 {i + 1}）" if counts[names[i]] > 1 else ""))
        for i, m in enumerate(members)
    }


def _data_min_ms(parsed):
    if not parsed["range_start"]:
        return None
    return boundary_ms(parsed["range_start"], False)


def _data_max_ms(parsed):
    if not parsed["range_end"]:
        return None
    return boundary_ms(parsed["range_end"], True)


def apply_usage(csv_text, ledger_raw, cycle_override=None, no_new_cycle=False, now=None):
    """对应脚本 sync_billing 的账本部分（无文件 IO）。

    输入原始账本 + CSV 文本，输出 (validate_ledger 规范化的新账本, 报告 dict)。
    """
    from .ledger import validate_ledger

    ledger = validate_ledger(ledger_raw)
    periods_sorted = sorted(
        ledger["periods"],
        key=lambda p: (expand_start(p["start"]), expand_end(p["end"])),
        reverse=True,
    )
    if not periods_sorted:
        raise LedgerError("账本里还没有主要周期。")
    period = periods_sorted[0]
    if not period["cycles"]:
        raise LedgerError(f"当前主要周期（{period['id']}）还没有可统计的次要周期。")

    now = now or datetime.now()
    extended = maybe_extend_cycles(period, now, not no_new_cycle)

    parsed, report, _groups = usage_parse(csv_text, ledger["members"], period["cycles"])
    target, reason = choose_target_cycle(
        period, now, _data_min_ms(parsed), _data_max_ms(parsed), cycle_override,
    )
    index = period["cycles"].index(target)
    entry = report[index]
    if not entry.get("selectable"):
        raise LedgerError(
            f"该次要周期无法统计：{'；'.join(entry['reasons'])}。请先在管理员页面完善成员分配。"
        )

    labels = member_labels(ledger["members"])
    applied = []
    for item in entry["sums"]:
        member_id, total = item["memberId"], item["sum"]
        row = next((r for r in target["allocations"] if r.get("memberId") == member_id), None)
        if row is not None:
            previous = row.get("actualPoints")
            row["actualPoints"] = total
            applied.append({
                "memberId": member_id,
                "name": labels.get(member_id, member_id),
                "sum": total,
                "previous": previous,
            })

    final = validate_ledger(ledger)
    cycle_report = {
        "targetCycle": {"index": index + 1, "start": target["start"], "end": target["end"], "reason": reason},
        "csv": {
            "totalRows": parsed["total_rows"],
            "validRows": parsed["valid_rows"],
            "skippedRows": parsed["skipped_rows"],
            "rangeStart": parsed["range_start"],
            "rangeEnd": parsed["range_end"],
        },
        "applied": applied,
        "warnings": entry.get("warnings", []),
        "unmatched": parsed["unmatched"],
        "extended": extended,
    }
    return final, cycle_report

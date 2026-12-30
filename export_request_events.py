#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CPA Key Billing 用量同步工具（备用手段）
================================
> 【注意】常规用量同步已内置到账本服务的管理面板（服务器端 server/cpa.py，
> 支持手动运行与定时自动运行，直接写入服务端账本）。本脚本仅作为服务器
> 不可用时的本地手动出账备用手段保留。
>
> 它读写的是本目录的 billing/billing.json 并依赖 Hexo 发布，与服务端账本
> 是两份独立数据。混用前请先在管理面板「导出备份 JSON」覆盖本地文件，
> 同步结果再通过管理面板「导入账本 + 保存到看板」回传，避免两边分叉。

一条流水线完成两件事：

  第 1 步（对应网页操作）：
    登录 gongxiangjiayuan.abrdns.com/usage（管理密钥认证）
    -> Request events 视图 -> 时间范围「天 / 10天」
    -> 右上角三个点 -> Export
    产出与网页导出**逐字节一致**的 CSV（BOM + CRLF + 全列引号，at/label/cost 列齐全）。

  第 2 步（对应 billing/admin.html 的「从 CSV 导入实际用量」）：
    读取 billing/billing.json 账本 -> 找到最近一个次要周期
    -> 把该周期窗口内的 cost 按成员名（= API Key 标签）求和
    -> 四舍五入 4 位小数后填入各分配行的 actualPoints
    -> 走与 admin.html 导出完全相同的校验/规范化（Billing.readLedger）
    -> 覆盖写回 billing/billing.json（先备份为 .bak）

  第 3 步（发布）：
    在脚本所在目录依次运行 `npx hexo generate` 和 `npx hexo deploy`，
    把更新后的账本/看板发布出去。用 --no-deploy 可跳过。

认证方式（实测确认）：HTTP 头 `Authorization: <管理密钥>`
  - 直接填裸密钥，不要加 "Bearer " 前缀（加了会 401）

用法：
  $env:CPA_MANAGEMENT_KEY = "你的管理密钥"
  python export_request_events.py                 # 导出最近 10 天 + 同步账本 + Hexo 发布
  python export_request_events.py --days 3        # 只导最近 3 天
  python export_request_events.py --no-billing    # 只导出 CSV，不动账本（仍会发布）
  python export_request_events.py --no-deploy     # 不执行 Hexo 发布
  python export_request_events.py --keep-csv      # 保留临时 CSV（默认成功后自动删除）
  python export_request_events.py --cycle 2       # 填入倒数第 2 个次要周期（如刚重置后补上一周）
  python export_request_events.py --no-new-cycle  # 禁止自动顺延新的次要周期

账本说明：
  - 若 billing.json 是加密格式（club-billing-encrypted），脚本会用 --billing-password
    或交互式输入的密码解密，更新后用同一密码重新加密。
  - 最近一个次要周期如果已经结束，脚本会自动顺延出新的周周期（成员与额度沿用上一期），
    可用 --no-new-cycle 关闭。
"""

import argparse
import base64
import calendar
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

# Windows 下让 print 正常输出中文（管道/重定向时默认是 GBK）
for _stream in (sys.stdout, sys.stderr):
    if _stream and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

# ========================= 配置 =========================
BASE_URL = "https://ai.gongxiangjiayuan.abrdns.com"
MANAGEMENT_KEY = os.environ.get("CPA_MANAGEMENT_KEY", "")
DEFAULT_DAYS = 10        # 对应网页上的「天 - 10天」
PAGE_SIZE = 1000         # 每页条数，与网页端导出一致
EVENTS_PATH = "/v0/management/plugins/cpa-key-billing/events"
MAX_RETRIES = 3
RETRY_WAIT = 3           # 秒，失败重试等待

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
BILLING_DIR = os.path.join(SCRIPT_DIR, "billing")
BILLING_JSON = os.path.join(BILLING_DIR, "billing.json")
# ========================================================

SESSION = requests.Session()
SESSION.headers.update({
    "Accept": "*/*",
    "User-Agent": "python-events-exporter/1.0",
})


# ---------------------------------------------------------------------------
# 第 1 部分：从 CPA 网站导出 CSV（与网页导出逐字节一致）
# ---------------------------------------------------------------------------

# 与网页端 EVENT_CSV_COLUMNS.events 完全一致（管理员视图保留全部列）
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


def js_number_str(value):
    """ECMAScript Number::toString —— 让 Python 浮点数与 JS String(n) 输出一致。"""
    if value != value:
        return "NaN"
    if value == float("inf"):
        return "Infinity"
    if value == float("-inf"):
        return "-Infinity"
    if isinstance(value, int):
        return str(value)
    if value == int(value) and abs(value) < 1e21:
        return str(int(value))
    text = repr(float(value))
    sign = "-" if text.startswith("-") else ""
    text = text.lstrip("-")
    if "e" in text or "E" in text:
        mantissa, exp_text = re.split("[eE]", text, maxsplit=1)
        exp = int(exp_text)
    else:
        mantissa, exp = text, 0
    if "." in mantissa:
        int_part, frac_part = mantissa.split(".")
    else:
        int_part, frac_part = mantissa, ""
    digits = (int_part + frac_part).lstrip("0")
    if not digits:
        return sign + "0"
    digits = digits.rstrip("0") or "0"
    leading_zeros = len(int_part + frac_part) - len((int_part + frac_part).lstrip("0"))
    k = len(digits)
    if exp:
        n = exp + 1 - leading_zeros
    else:
        n = len(int_part) - leading_zeros
        if n < 1 and digits:
            # 纯小数（如 0.026…）时 n 按有效数字位置推算
            n = 1 - leading_zeros
    if k <= n <= 21:
        body = digits + "0" * (n - k)
    elif 0 < n <= 21:
        body = digits[:n] + "." + digits[n:]
    elif -6 < n <= 0:
        body = "0." + "0" * (-n) + digits
    else:
        e = n - 1
        mant = digits[0] + ("." + digits[1:] if k > 1 else "")
        return sign + mant + "e" + ("+" if e >= 0 else "-") + str(abs(e))
    return sign + body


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


def request_input_tokens(cost):
    """网页端 requestInputTokens：JS 里 null 相加按 0 处理。"""
    def num(v):
        return 0 if v is None else v
    return num(cost.get("uncached_input_tokens")) + num(cost.get("cache_read_tokens")) + num(cost.get("cache_write_tokens"))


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
            json.dumps(measurements, separators=(",", ":"), ensure_ascii=False) if measurements else None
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


def iso_z(dt):
    """2026-12-13T13:15:08.766Z 格式，与网页端一致。"""
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def fetch_page(params):
    """带重试的 GET 一页。"""
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            r = SESSION.get(BASE_URL + EVENTS_PATH, params=params, timeout=60)
            if r.status_code == 401:
                sys.exit("错误：认证失败(401)，请检查管理密钥是否正确。")
            if r.status_code == 403:
                sys.exit("错误：权限不足(403)，该密钥可能不是管理密钥。")
            r.raise_for_status()
            return r.json()
        except (requests.RequestException, ValueError) as exc:
            if attempt == MAX_RETRIES:
                raise
            print(f"  第 {attempt} 次请求失败（{exc}），{RETRY_WAIT}s 后重试...")
            time.sleep(RETRY_WAIT)


def fetch_all_events(days):
    """按 snapshot_id 分页拉取全部事件（与网页端导出行为相同）。"""
    to = datetime.now(timezone.utc)
    frm = to - timedelta(days=days)
    print(f"时间范围: {iso_z(frm)}  ->  {iso_z(to)}")

    snapshot_id = None
    total = None
    offset = 0
    all_entries = []

    while True:
        params = {"from": iso_z(frm), "to": iso_z(to), "limit": PAGE_SIZE, "offset": offset}
        if snapshot_id:
            params["snapshot_id"] = snapshot_id
        data = fetch_page(params)

        if snapshot_id is None:  # 第一页：记录快照与总数
            snapshot_id = data.get("snapshot_id")
            total = data.get("total", 0)
            print(f"事件总数: {total} (snapshot {snapshot_id})")

        entries = data.get("entries", [])
        all_entries.extend(entries)
        offset += len(entries)
        pct = f"{len(all_entries) / total * 100:.0f}%" if total else ""
        print(f"  已获取 {len(all_entries)}/{total} ({pct})")

        if not entries or (total is not None and len(all_entries) >= total):
            break

    return all_entries


# ---------------------------------------------------------------------------
# 第 2 部分：billing.json 账本（复刻 billing.js / usage-csv.js 的逻辑）
# ---------------------------------------------------------------------------

class LedgerError(Exception):
    pass


ENCRYPTED_FORMAT = "club-billing-encrypted"
ENCRYPTION_VERSION = 1
PASSWORD_ITERATIONS = 600_000

DECIMAL_RE = re.compile(r"(?:\d+(?:\.\d*)?|\.\d+)")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?)?$")


def record(value, label):
    if not isinstance(value, dict) or isinstance(value, list):
        raise LedgerError(f"{label}的格式不正确。")
    return value


def lst(value, label):
    if not isinstance(value, list):
        raise LedgerError(f"{label}必须是列表。")
    return value


def text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise LedgerError(f"请填写{label}。")
    return value.strip()


def date_str(value, label):
    if isinstance(value, str) and DATE_RE.match(value) and not value.startswith("0000-"):
        try:
            parsed = datetime.strptime(value, "%Y-%m-%d")
            if parsed.strftime("%Y-%m-%d") == value:
                return value
        except ValueError:
            pass
    raise LedgerError(f"{label}必须是有效日期（YYYY-MM-DD）。")


def datetime_str(value, label):
    if not isinstance(value, str) or not DATETIME_RE.match(value):
        raise LedgerError(f"{label}必须是有效日期或日期时间（YYYY-MM-DD 或 YYYY-MM-DDTHH:MM[:SS]）。")
    date_str(value[:10], label)
    time_part = value[11:]
    if time_part:
        parts = time_part.split(":")
        hour, minute = int(parts[0]), int(parts[1])
        second = int(parts[2]) if len(parts) > 2 else 0
        if hour > 23 or minute > 59 or second > 59:
            raise LedgerError(f"{label}的时分秒超出范围。")
    return value


def expand_start(value):
    if not value:
        return value
    if len(value) == 10:
        return value + "T00:00:00"
    return value + ":00" if len(value) == 16 else value


def expand_end(value):
    if not value:
        return value
    if len(value) == 10:
        return value + "T23:59:59"
    return value + ":00" if len(value) == 16 else value


def range_of(source, label):
    start = datetime_str(source.get("start"), f"{label}的开始时间")
    end = datetime_str(source.get("end"), f"{label}的结束时间")
    if expand_start(start) > expand_end(end):
        raise LedgerError(f"{label}的结束时间不能早于开始时间。")
    return start, end


def decimal_str(value, label):
    raw = js_number_str(value) if isinstance(value, float) else (str(value) if isinstance(value, int) else value)
    if not isinstance(raw, str) or not DECIMAL_RE.fullmatch(raw.strip()):
        raise LedgerError(f"{label}必须是非负数字。")
    whole, _, fraction = raw.strip().partition(".")
    whole = re.sub(r"^0+(?=\d)", "", whole) or "0"
    fraction = fraction.rstrip("0")
    return f"{whole}.{fraction}" if fraction else whole


def optional_decimal(value, label):
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return decimal_str(value, label)


def decimal_places(value):
    return len(value.split(".")[1]) if "." in value else 0


def format_points(units, places):
    if not places:
        return str(units)
    digits = str(units).zfill(places + 1)
    fraction = digits[-places:].rstrip("0")
    whole = digits[:-places]
    return f"{whole}.{fraction}" if fraction else whole


def to_units(value, places):
    whole, _, fraction = value.partition(".")
    return int(whole + fraction.ljust(places, "0"))


def sum_points(values):
    places = max((decimal_places(v) for v in values), default=0)
    units = sum(to_units(v, places) for v in values) if values else 0
    return format_points(units, places)


def percentage_str(value, label):
    raw = value.strip().rstrip("%％") if isinstance(value, str) else value
    result = decimal_str(raw, label)
    places = decimal_places(result)
    if to_units(result, places) > to_units("100", places):
        raise LedgerError(f"{label}不能超过 100%。")
    return result


def read_cycle(source, label, period_start, period_end, member_ids):
    cycle = record(source, label)
    start, end = range_of(cycle, label)
    if expand_start(start) < expand_start(period_start) or expand_end(end) > expand_end(period_end):
        raise LedgerError(f"{label}必须落在所属主要周期内。")

    mode = cycle.get("allocationMode")
    mode = "points" if mode is None else mode
    if mode not in ("points", "percentage"):
        raise LedgerError(f"{label}的录入方式不正确。")
    by_percentage = mode == "percentage"
    expected = cycle.get("totalPoints")
    missing_total = expected is None or (isinstance(expected, str) and not expected.strip())
    if by_percentage and missing_total:
        raise LedgerError(f"{label}：请填写总用量额度。")

    used_members = set()
    allocations = []
    for index, source_row in enumerate(lst(cycle.get("allocations"), f"{label}的成员分配")):
        row_label = f"{label} · 分配 {index + 1}"
        row = record(source_row, row_label)
        member_id = text(row.get("memberId"), f"{row_label}的成员")
        if member_id in used_members:
            raise LedgerError(f"{label}的分配成员重复。")
        used_members.add(member_id)
        if member_id not in member_ids:
            raise LedgerError(f"{row_label}引用的成员不存在。")
        allocation = {"memberId": member_id}
        if by_percentage:
            allocation["percentage"] = percentage_str(row.get("percentage"), f"{row_label}的占比")
        else:
            allocation["points"] = decimal_str(row.get("points"), f"{row_label}的用量额度")
        actual = optional_decimal(row.get("actualPoints"), f"{row_label}的实际用量")
        if actual is not None:
            allocation["actualPoints"] = actual
        allocations.append(allocation)

    result = {"start": start, "end": end, "allocations": allocations}
    if by_percentage:
        total_points = decimal_str(expected, f"{label}的总用量额度")
        allocated = sum_points([row["percentage"] for row in allocations])
        if allocated != "100":
            raise LedgerError(f"{label}：已分配 {allocated}%，各成员的占比合计必须为 100%。")
        result["allocationMode"] = mode
        result["totalPoints"] = total_points
        return result
    if missing_total:
        return result
    declared = decimal_str(expected, f"{label}的商定总用量额度")
    actual = sum_points([row["points"] for row in allocations])
    if declared != actual:
        raise LedgerError(f"{label}：商定 {declared} 美元，已分配 {actual} 美元，两者需要一致。")
    result["totalPoints"] = declared
    return result


def read_period(source, label, period_ids, member_ids):
    period = record(source, label)
    period_id = text(period.get("id"), f"{label}的编号")
    if period_id in period_ids:
        raise LedgerError(f"主要周期编号“{period_id}”重复。")
    period_ids.add(period_id)
    start, end = range_of(period, label)
    expenses = []
    for index, source_expense in enumerate(lst(period.get("expenses"), f"{label}的费用")):
        expense_label = f"{label} · 费用 {index + 1}"
        expense = record(source_expense, expense_label)
        expense_date = date_str(expense.get("date"), f"{expense_label}的发生日期")
        if expense_date < start[:10] or expense_date > end[:10]:
            raise LedgerError(f"{expense_label}的发生日期必须落在所属主要周期内。")
        yuan, _, fraction = decimal_str(expense.get("amount"), f"{expense_label}的金额").partition(".")
        if len(fraction) > 2:
            raise LedgerError(f"{expense_label}的金额最多有两位小数。")
        expenses.append({
            "date": expense_date,
            "description": text(expense.get("description"), f"{expense_label}的事项"),
            "amount": f"{yuan}.{fraction.ljust(2, '0')}",
        })
    cycles = [
        read_cycle(cycle, f"{label} · 次要周期 {index + 1}", start, end, member_ids)
        for index, cycle in enumerate(lst(period.get("cycles"), f"{label}的次要周期"))
    ]
    return {"id": period_id, "start": start, "end": end, "expenses": expenses, "cycles": cycles}


def validate_ledger(source):
    """复刻 Billing.readLedger：校验并规范化，输出与网页导出同构的数据。"""
    data = record(source, "账本")
    member_ids = set()
    members = []
    for index, source_member in enumerate(lst(data.get("members"), "成员名单")):
        label = f"成员 {index + 1}"
        member = record(source_member, label)
        member_id = text(member.get("id"), f"{label}的编号")
        if member_id in member_ids:
            raise LedgerError(f"成员编号“{member_id}”重复。")
        member_ids.add(member_id)
        result = {"id": member_id, "name": text(member.get("name"), f"{label}的姓名")}
        if member.get("inactive") is True:
            result["inactive"] = True
        members.append(result)

    period_ids = set()
    periods = [
        read_period(period, f"主要周期 {index + 1}", period_ids, member_ids)
        for index, period in enumerate(lst(data.get("periods"), "主要周期"))
    ]
    if data.get("sample") is True:
        return {"sample": True, "members": members, "periods": periods}
    return {"members": members, "periods": periods}


# ---- 账本文件的加密/解密（对应 billing.js 的加密格式） ----

def decrypt_ledger(blob, password):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        raise LedgerError("需要 cryptography 库才能解密账本：pip install cryptography")
    if blob.get("version") != ENCRYPTION_VERSION:
        raise LedgerError("当前脚本不支持这个加密账本版本。")
    try:
        salt = base64.b64decode(blob["salt"])
        iv = base64.b64decode(blob["iv"])
        ciphertext = base64.b64decode(blob["ciphertext"])
    except Exception:
        raise LedgerError("加密账本的格式不正确。")
    if len(salt) != 16 or len(iv) != 12 or len(ciphertext) <= 16:
        raise LedgerError("加密账本的格式不正确或文件已损坏。")
    key = derive_key(password, salt)
    try:
        plaintext = AESGCM(key).decrypt(iv, ciphertext, None)
    except Exception:
        raise LedgerError("密码不正确，或账本文件已损坏。")
    try:
        return json.loads(plaintext.decode("utf-8"))
    except Exception:
        raise LedgerError("账本不是有效的 JSON 文件。")


def encrypt_ledger(ledger, password):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    salt = os.urandom(16)
    iv = os.urandom(12)
    key = derive_key(password, salt)
    plaintext = json.dumps(ledger, ensure_ascii=False).encode("utf-8")
    ciphertext = AESGCM(key).encrypt(iv, plaintext, None)
    return {
        "format": ENCRYPTED_FORMAT,
        "version": ENCRYPTION_VERSION,
        "salt": base64.b64encode(salt).decode(),
        "iv": base64.b64encode(iv).decode(),
        "ciphertext": base64.b64encode(ciphertext).decode(),
    }


def derive_key(password, salt):
    import hashlib
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS)


def load_ledger(path, password=None):
    """读取账本；加密账本自动解密。返回 (账本数据, 加密密码或 None)。"""
    if not os.path.exists(path):
        raise LedgerError(
            f"找不到账本文件 {path}。请先用 billing/admin.html 制作账本并导出到该位置，"
            f"或用 --ledger 指定账本路径。"
        )
    with open(path, "r", encoding="utf-8-sig") as f:
        data = json.loads(f.read())
    if isinstance(data, dict) and data.get("format") == ENCRYPTED_FORMAT:
        if not password:
            password = getpass.getpass("账本已加密，请输入账本密码：")
        return decrypt_ledger(data, password), password
    return data, None


def dump_ledger(data, password=None):
    """与网页导出一致：JSON.stringify(data, null, 2) + 换行；有密码则加密。"""
    payload = encrypt_ledger(data, password) if password else data
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


# ---- 复刻 usage-csv.js 的解析逻辑 ----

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
    """账本周期边界（本地挂钟时间）→ 绝对毫秒；对应 JS new Date(...) 本地时区语义。"""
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
    """UsageCsv.parse 的移植；这里只需要一个 group（目标次要周期）。"""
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


# ---- 账本同步主流程 ----

def cycle_sort_key(cycle):
    return (expand_start(cycle.get("start") or ""), expand_end(cycle.get("end") or ""))


def boundary_datetime(value, is_end):
    ms = boundary_ms(value, is_end)
    return None if ms is None else datetime.fromtimestamp(ms / 1000)


def format_boundary(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def maybe_extend_cycles(period, now, allow_new):
    """最近的次要周期已结束且当前时间越过它时，自动顺延新的周期（沿用成员与额度）。"""
    if not allow_new:
        return
    created = 0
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
        created += 1
        print(f"  已自动顺延次要周期：{new_cycle['start']} – {new_cycle['end']}")
    if created:
        print(f"  共顺延 {created} 个次要周期（成员与额度沿用上一期）")


def choose_target_cycle(period, now, csv_min_ms, csv_max_ms, cycle_override, no_new_cycle):
    """选择要填入的次要周期（只会选一个）：
    1. 显式 --cycle N：按时间从近到远第 N 个；
    2. 最近一个已结束、还没录入过实际用量、且 CSV 完整覆盖它的周期（补录上一期）；
    3. 包含“现在”的周期（进行中的当期）；
    4. 兜底：时间最近的一个。
    """
    ordered = sorted(period["cycles"], key=cycle_sort_key, reverse=True)
    if cycle_override:
        if cycle_override > len(ordered):
            raise LedgerError(f"--cycle {cycle_override}：该主要周期只有 {len(ordered)} 个次要周期。")
        return ordered[cycle_override - 1], "（--cycle 指定）"

    covered = lambda c: (csv_min_ms is not None
                         and csv_min_ms <= boundary_ms(c["start"], False)
                         and csv_max_ms >= boundary_ms(c["end"], True))
    for candidate in ordered:
        end_dt = boundary_datetime(candidate["end"], True)
        if end_dt and end_dt < now and not any("actualPoints" in row for row in candidate["allocations"]) \
                and covered(candidate):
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


def sync_billing(csv_text, ledger_path, billing_password=None, no_new_cycle=False, cycle_override=None):
    ledger_raw, encrypted_password = load_ledger(ledger_path, billing_password)
    ledger = validate_ledger(ledger_raw)

    periods_sorted = sorted(ledger["periods"], key=lambda p: (expand_start(p["start"]), expand_end(p["end"])), reverse=True)
    if not periods_sorted:
        raise LedgerError("账本里还没有主要周期。")
    period = periods_sorted[0]
    if not period["cycles"]:
        raise LedgerError(f"当前主要周期（{period['id']}）还没有可统计的次要周期。")

    now = datetime.now()
    maybe_extend_cycles(period, now, not no_new_cycle)

    parsed, report, groups = usage_parse(csv_text, ledger["members"], period["cycles"])
    print(f"CSV 解析：共 {parsed['total_rows']} 行，有效 {parsed['valid_rows']} 行"
          + (f"，跳过 {parsed['skipped_rows']} 行无效数据" if parsed["skipped_rows"] else ""))
    if parsed["range_start"]:
        print(f"数据时间：{parsed['range_start']} – {parsed['range_end']}")

    target, reason = choose_target_cycle(
        period, now, _data_min_ms(parsed), _data_max_ms(parsed), cycle_override, no_new_cycle
    )
    index = period["cycles"].index(target)
    entry = report[index]
    print(f"目标次要周期 {index + 1}：{target['start']} – {target['end']}（{reason}）")
    if not entry.get("selectable"):
        raise LedgerError(f"该次要周期无法统计：{'；'.join(entry['reasons'])}。请先在 admin.html 里完善成员分配。")
    for warning in entry.get("warnings", []):
        print(f"  ⚠ {warning}")

    labels = member_labels(ledger["members"])
    applied = 0
    for item in entry["sums"]:
        member_id, total = item["memberId"], item["sum"]
        row = next((r for r in target["allocations"] if r.get("memberId") == member_id), None)
        previous = row.get("actualPoints") if row else None
        if row is not None:
            row["actualPoints"] = total
            applied += 1
        name = labels.get(member_id, member_id)
        print(f"  {name} · 实际用量 {total} 美元" + (f"（原 {previous}）" if previous is not None else ""))
    if parsed["unmatched"]:
        listing = "、".join(f"{label}（{count} 行）" for label, count in parsed["unmatched"])
        print(f"  以下用量未填入（队员不在名单，或在该周期无分配行）：{listing}")

    final = validate_ledger(ledger)
    contents = dump_ledger(final, encrypted_password)

    if os.path.exists(ledger_path):
        backup = ledger_path + ".bak"
        shutil.copy2(ledger_path, backup)
        print(f"  已备份原账本 -> {backup}")
    with open(ledger_path, "w", encoding="utf-8", newline="") as f:
        f.write(contents)
    print(f"账本已更新并写回：{ledger_path}（填入 {applied} 项实际用量）")


def _data_min_ms(parsed):
    if not parsed["range_start"]:
        return None
    return boundary_ms(parsed["range_start"], False)


def _data_max_ms(parsed):
    if not parsed["range_end"]:
        return None
    return boundary_ms(parsed["range_end"], True)


# ---------------------------------------------------------------------------
# 第 3 部分：Hexo 发布
# ---------------------------------------------------------------------------

def run_hexo():
    """在脚本所在目录依次执行 npx hexo generate 与 npx hexo deploy。"""
    for cmd in ("npx hexo generate", "npx hexo deploy"):
        print(f"\n> {cmd}  (cwd: {SCRIPT_DIR})")
        result = subprocess.run(cmd, shell=True, cwd=SCRIPT_DIR)
        if result.returncode != 0:
            raise RuntimeError(f"{cmd} 失败（退出码 {result.returncode}）")


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="导出 CPA 请求事件 CSV 并同步到 billing.json 账本")
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS, help=f"导出最近 N 天（默认 {DEFAULT_DAYS}）")
    parser.add_argument("--out", default=None, help="输出 CSV 路径")
    parser.add_argument("--json", action="store_true", help="同时保存原始 JSON")
    parser.add_argument("--no-billing", action="store_true", help="只导出 CSV，不更新账本")
    parser.add_argument("--no-deploy", action="store_true", help="不执行 npx hexo generate / deploy")
    parser.add_argument("--keep-csv", action="store_true", help="保留导出的 CSV（默认在流水线成功后自动删除）")
    parser.add_argument("--ledger", default=BILLING_JSON, help=f"账本路径（默认 {BILLING_JSON}）")
    parser.add_argument("--billing-password", default=None, help="账本密码（加密账本用）")
    parser.add_argument("--no-new-cycle", action="store_true", help="禁止自动顺延新的次要周期")
    parser.add_argument("--cycle", type=int, default=None, metavar="N", help="填入倒数第 N 个次要周期（默认自动选择）")
    args = parser.parse_args()

    key = os.environ.get("CPA_MANAGEMENT_KEY", MANAGEMENT_KEY)
    if not key:
        sys.exit("错误：请设置环境变量 CPA_MANAGEMENT_KEY（管理密钥）。")
    SESSION.headers["Authorization"] = key

    print(f"目标: {BASE_URL}/usage  (管理密钥认证)")
    entries = fetch_all_events(args.days)
    if not entries:
        print("该时间范围内没有事件。")
        return

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%S")
    csv_path = args.out or os.path.join(SCRIPT_DIR, f"cpa-key-billing-request-events-{stamp}.csv")
    csv_text = build_event_csv(entries)
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        f.write(csv_text)
    print(f"\n完成！CSV 已保存: {csv_path}  共 {len(entries)} 条（与网页导出格式一致）")

    if args.json:
        json_path = csv_path.rsplit(".", 1)[0] + ".json"
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(entries, f, ensure_ascii=False, indent=1)
        print(f"原始 JSON 已保存: {json_path}")

    if args.no_billing:
        return

    print("\n--- 同步 billing.json 账本 ---")
    try:
        sync_billing(csv_text, args.ledger, args.billing_password, args.no_new_cycle, args.cycle)
    except LedgerError as exc:
        print(f"账本同步失败：{exc}", file=sys.stderr)
        sys.exit(1)

    if args.no_deploy:
        print("\n（--no-deploy：跳过 Hexo 发布）")
    else:
        print("\n--- 发布（Hexo）---")
        try:
            run_hexo()
        except RuntimeError as exc:
            print(f"发布失败：{exc}", file=sys.stderr)
            sys.exit(1)

    # 收尾：删除本次导出的临时 CSV（CSV 内容已被账本消费；--no-billing 时 CSV 是交付物，保留）
    if args.keep_csv or args.no_billing:
        return
    try:
        os.remove(csv_path)
        print(f"\n临时 CSV 已删除: {csv_path}")
    except OSError as exc:
        print(f"\n警告：临时 CSV 删除失败（{exc}），文件保留：{csv_path}")


if __name__ == "__main__":
    main()

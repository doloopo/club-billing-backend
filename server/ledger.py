"""账本校验与规范化（服务端）。

逻辑提取自 export_request_events.py，与 billing.js 的 Billing.readLedger 逐行为对齐：
同样的数据要么在两边都通过并规范化为相同的输出，要么抛出相同口径的错误信息
（LedgerError 的 message 面向用户，可直接展示）。纯函数、无 IO，供保存账本时
做服务端校验；前端在保存前也会跑一遍同构的客户端校验，这里是 API 的兜底。
"""

import re
from datetime import datetime

__all__ = ["LedgerError", "validate_ledger", "ENCRYPTED_FORMAT"]


class LedgerError(Exception):
    """账本数据校验失败。"""


ENCRYPTED_FORMAT = "club-billing-encrypted"

DECIMAL_RE = re.compile(r"(?:\d+(?:\.\d*)?|\.\d+)")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?)?$")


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
    """校验并规范化账本；输出与网页端 Billing.readLedger 的导出同构。"""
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

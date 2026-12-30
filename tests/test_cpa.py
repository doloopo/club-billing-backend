"""cpa.py 纯逻辑：CSV 构建、解析汇总、周期选择、自动顺延。

在 TZ=Asia/Shanghai 下运行（见 conftest），与容器内一致。
"""

from datetime import datetime

from server import cpa
from server.ledger import LedgerError, validate_ledger

from conftest import SAMPLE_LEDGER


def make_csv(rows):
    """rows: [(at, label, cost)]；表头至少含 at/label/cost，CRLF + 引号。"""
    lines = ['"at","preview","label","cost"']
    for at, label, cost in rows:
        lines.append(f'"{at}","预览","{label}","{cost}"')
    return "﻿" + "\r\n".join(lines) + "\r\n"


# ---- CSV 构建 ----

def test_build_event_csv_shape():
    entries = [{
        "at": "2026-01-02T03:00:00.123Z",
        "label": "甲",
        "cost": {"total": 1.5, "billed_output_tokens": 100, "uncached_input_tokens": 2,
                 "cache_read_tokens": 3, "cache_write_tokens": 4, "multiplier": None},
        "execution": {"latency_ms": 250},
        "accounting_quality": "complete",
    }]
    csv_text = cpa.build_event_csv(entries)
    assert csv_text.startswith("﻿")
    assert csv_text.endswith("\r\n")
    lines = csv_text.split("\r\n")
    assert lines[0][0] == "﻿"                    # BOM
    assert lines[0][1:].split(",")[0] == '"at"'
    assert lines[0][1:].split(",")[41] == '"cost"'  # cost 列位置与网页端一致
    assert '"1.5"' in lines[1]                  # cost = cost.total
    assert '"100"' in lines[1]                  # billed_output_tokens（measured 时保留）
    assert lines[2] == ""                       # 末尾 CRLF


# ---- boundary_ms 的本地时区语义 ----

def test_boundary_ms_uses_local_timezone():
    # 2026-01-01 00:00:00 东八区 == 2025-12-31 16:00:00 UTC
    assert cpa.boundary_ms("2026-01-01T00:00:00", False) == 1767196800000
    # 纯日期默认：start 当日零点，end 覆盖整天
    assert cpa.boundary_ms("2026-01-01", False) == cpa.boundary_ms("2026-01-01T00:00:00", False)
    assert cpa.boundary_ms("2026-01-01", True) == cpa.boundary_ms("2026-01-01T23:59:59", True)


# ---- usage_parse ----

MEMBERS = [{"id": "m1", "name": "甲"}, {"id": "m2", "name": "乙"}]
CYCLES = [{
    "start": "2026-01-01",
    "end": "2026-01-07T23:59:59",
    "allocations": [{"memberId": "m1"}, {"memberId": "m2"}],
}]


def test_usage_parse_sums_and_unmatched():
    csv_text = make_csv([
        ("2026-01-02T03:00:00Z", "甲", "1.5"),
        ("2026-01-03T10:00:00Z", "乙", "2.25"),
        ("2026-01-02T04:00:00Z", "丙", "3"),       # 周期内但不在名单 → 未归属
        ("2026-01-10T00:00:00Z", "甲", "9"),       # 周期外
        ("2026-01-02T05:00:00Z", "甲", "坏数据"),   # 无效行 → 跳过
    ])
    parsed, report, _groups = cpa.usage_parse(csv_text, MEMBERS, CYCLES)
    assert parsed["total_rows"] == 5
    assert parsed["skipped_rows"] == 1
    assert parsed["valid_rows"] == 4
    sums = {item["memberId"]: item["sum"] for item in report[0]["sums"]}
    assert sums == {"m1": "1.5", "m2": "2.25"}
    assert parsed["unmatched"] == [("丙", 1)]
    assert "数据未覆盖周期开始" in report[0]["warnings"]
    assert "数据未覆盖周期结束" not in report[0]["warnings"]


def test_usage_parse_requires_header():
    import pytest
    with pytest.raises(LedgerError, match="表头"):
        cpa.usage_parse("garbage", MEMBERS, CYCLES)


# ---- choose_target_cycle 的四级选择 ----

def build_period(cycles):
    ledger = validate_ledger({**SAMPLE_LEDGER, "periods": [{**SAMPLE_LEDGER["periods"][0], "cycles": cycles}]})
    return ledger["periods"][0]


def test_choose_target_cycle_explicit_override():
    period = build_period([
        {"start": "2026-01-01", "end": "2026-01-07", "allocations": [{"memberId": "member-1", "points": "60"}]},
        {"start": "2026-01-08", "end": "2026-01-14", "allocations": [{"memberId": "member-1", "points": "60"}]},
    ])
    now = datetime(2026, 1, 20)
    # 倒数第 1 个 = 时间最近（2026-01-08）；倒数第 2 个 = 2026-01-01
    target, _ = cpa.choose_target_cycle(period, now, 1, 2, cycle_override=1)
    assert target["start"] == "2026-01-08"
    target, reason = cpa.choose_target_cycle(period, now, 1, 2, cycle_override=2)
    assert target["start"] == "2026-01-01"
    assert "指定" in reason


def test_choose_target_cycle_backfills_finished_unfilled():
    period = build_period([
        {"start": "2026-01-01", "end": "2026-01-07", "allocations": [{"memberId": "member-1", "points": "60"}]},
    ])
    now = datetime(2026, 1, 20)
    # CSV 数据完整覆盖周期 → 补录
    target, reason = cpa.choose_target_cycle(period, now, cpa.boundary_ms("2026-01-01", False),
                                             cpa.boundary_ms("2026-01-08", True), None)
    assert target["start"] == "2026-01-01"
    assert "补录" in reason
    # 数据不覆盖 → 跳过补录，走兜底
    target, reason = cpa.choose_target_cycle(period, now, None, None, None)
    assert "时间最近" in reason


def test_choose_target_cycle_prefers_current():
    period = build_period([
        {"start": "2026-01-01", "end": "2026-01-07", "allocations": [{"memberId": "member-1", "points": "60"}]},
        {"start": "2026-01-15", "end": "2026-01-21", "allocations": [{"memberId": "member-1", "points": "60"}]},
    ])
    now = datetime(2026, 1, 18)  # 处于第二个周期内
    target, _reason = cpa.choose_target_cycle(period, now, 1, 2, None)
    assert target["start"] == "2026-01-15"


def test_choose_target_cycle_override_out_of_range():
    import pytest
    period = build_period([
        {"start": "2026-01-01", "end": "2026-01-07", "allocations": [{"memberId": "member-1", "points": "60"}]},
    ])
    with pytest.raises(LedgerError, match="只有 1 个"):
        cpa.choose_target_cycle(period, datetime(2026, 1, 20), 1, 2, cycle_override=2)


# ---- maybe_extend_cycles ----

def test_maybe_extend_cycles_creates_next_week():
    period = build_period([
        {"start": "2026-01-01T00:00:00", "end": "2026-01-07T23:59:59",
         "allocations": [{"memberId": "member-1", "points": "60"}]},
    ])
    created = cpa.maybe_extend_cycles(period, datetime(2026, 1, 10), allow_new=True)
    assert len(created) == 1
    assert period["cycles"][-1]["start"] == "2026-01-08T00:00:00"
    assert period["cycles"][-1]["end"] == "2026-01-14T23:59:59"
    assert period["cycles"][-1]["allocations"][0]["points"] == "60"


def test_maybe_extend_cycles_extends_period_end():
    period = validate_ledger({
        "members": [{"id": "member-1", "name": "甲"}],
        "periods": [{
            "id": "p", "start": "2026-01-01", "end": "2026-01-10",
            "expenses": [], "cycles": [
                {"start": "2026-01-01", "end": "2026-01-07",
                 "allocations": [{"memberId": "member-1", "points": "60"}]},
            ],
        }],
    })["periods"][0]
    cpa.maybe_extend_cycles(period, datetime(2026, 1, 20), allow_new=True)
    # now=01-20 落在 01-08..01-14 与 01-15..01-21 之间：顺延出两个周期直到覆盖当前
    assert period["end"] == "2026-01-21T23:59:59"  # 主要周期结束时间被顺延
    assert [c["start"] for c in period["cycles"][1:]] == ["2026-01-08T00:00:00", "2026-01-15T00:00:00"]


def test_maybe_extend_cycles_respects_allow_new():
    period = build_period([
        {"start": "2026-01-01", "end": "2026-01-07", "allocations": [{"memberId": "member-1", "points": "60"}]},
    ])
    created = cpa.maybe_extend_cycles(period, datetime(2026, 1, 20), allow_new=False)
    assert created == []
    assert len(period["cycles"]) == 1


# ---- rounded_sum ----

def test_rounded_sum():
    assert cpa.rounded_sum("1.5") == "1.5"
    assert cpa.rounded_sum("0.12345") == "0.1235"   # half up
    assert cpa.rounded_sum("0.12344") == "0.1234"
    assert cpa.rounded_sum("12") == "12"


# ---- apply_usage 整合 ----

def test_apply_usage_fills_actual_points():
    csv_text = make_csv([
        ("2026-01-02T03:00:00Z", "甲", "1.5"),
        ("2026-01-03T10:00:00Z", "乙", "2.25"),
    ])
    # 显式固定 now 并禁用顺延：真实时间会让自动顺延不断新建周期，目标周期漂移
    final, report = cpa.apply_usage(csv_text, SAMPLE_LEDGER, no_new_cycle=True, now=datetime(2026, 1, 20))
    cycle = final["periods"][0]["cycles"][0]
    actuals = {row["memberId"]: row["actualPoints"] for row in cycle["allocations"]}
    assert actuals == {"member-1": "1.5", "member-2": "2.25"}  # 覆盖了原 35.5
    assert report["targetCycle"]["index"] == 1
    assert report["applied"][1]["previous"] == "35.5"  # applied[0] 是甲（无原值）


def test_apply_usage_rejects_unselectable_cycle():
    ledger = {
        "members": [{"id": "m", "name": "甲"}],
        "periods": [{
            "id": "p", "start": "2026-01-01", "end": "2026-01-31",
            "expenses": [], "cycles": [{"start": "2026-01-01", "end": "2026-01-07", "allocations": []}],
        }],
    }
    import pytest
    with pytest.raises(LedgerError, match="无法统计"):
        cpa.apply_usage(make_csv([("2026-01-02T03:00:00Z", "甲", "1")]), ledger,
                        no_new_cycle=True, now=datetime(2026, 1, 20))

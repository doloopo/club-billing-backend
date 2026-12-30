"""validate_ledger 的关键行为（与 billing.js 的 Billing.readLedger 对齐）。"""

import pytest

from server.ledger import LedgerError, validate_ledger

from conftest import SAMPLE_LEDGER


def test_valid_ledger_normalizes():
    result = validate_ledger(SAMPLE_LEDGER)
    assert result["members"] == [
        {"id": "member-1", "name": "甲"},
        {"id": "member-2", "name": "乙"},
    ]
    period = result["periods"][0]
    assert period["start"] == "2026-01-01"
    assert period["expenses"] == [
        {"date": "2026-01-05", "description": "购买网球", "amount": "100.00"},
    ]
    allocation = period["cycles"][0]["allocations"][1]
    assert allocation["points"] == "40"
    assert allocation["actualPoints"] == "35.5"


def test_decimal_normalization():
    ledger = validate_ledger({
        "members": [{"id": "m", "name": "甲"}, {"id": "m2", "name": "乙"}],
        "periods": [{
            "id": "p", "start": "2026-01-01", "end": "2026-01-31",
            "expenses": [], "cycles": [{
                "start": "2026-01-01", "end": "2026-01-07",
                "allocations": [
                    {"memberId": "m", "points": "007.50"},
                    {"memberId": "m2", "points": ".5"},
                ],
            }],
        }],
    })
    allocations = ledger["periods"][0]["cycles"][0]["allocations"]
    assert allocations[0]["points"] == "7.5"
    assert allocations[1]["points"] == "0.5"


def test_decimal_rejects_negative_and_garbage():
    for bad in ("-1", "abc", "1e3", "", None, True):
        with pytest.raises(LedgerError):
            validate_ledger({
                "members": [{"id": "m", "name": "甲"}],
                "periods": [{
                    "id": "p", "start": "2026-01-01", "end": "2026-01-31",
                    "expenses": [], "cycles": [{
                        "start": "2026-01-01", "end": "2026-01-07",
                        "allocations": [{"memberId": "m", "points": bad}],
                    }],
                }],
            })


def test_percentage_must_sum_to_100():
    base = {
        "members": [{"id": "m", "name": "甲"}, {"id": "m2", "name": "乙"}],
        "periods": [{
            "id": "p", "start": "2026-01-01", "end": "2026-01-31",
            "expenses": [], "cycles": [{
                "start": "2026-01-01", "end": "2026-01-07",
                "allocationMode": "percentage",
                "totalPoints": "100",
                "allocations": [
                    {"memberId": "m", "percentage": "50"},
                    {"memberId": "m2", "percentage": "50"},
                ],
            }],
        }],
    }
    result = validate_ledger(base)
    cycle = result["periods"][0]["cycles"][0]
    assert cycle["allocationMode"] == "percentage"
    assert cycle["totalPoints"] == "100"

    bad = {
        **base,
        "periods": [{
            **base["periods"][0],
            "cycles": [{
                **base["periods"][0]["cycles"][0],
                "allocations": [
                    {"memberId": "m", "percentage": "50"},
                    {"memberId": "m2", "percentage": "49"},
                ],
            }],
        }],
    }
    with pytest.raises(LedgerError, match="100"):
        validate_ledger(bad)


def test_points_mode_total_must_match():
    base = {
        "members": [{"id": "m", "name": "甲"}],
        "periods": [{
            "id": "p", "start": "2026-01-01", "end": "2026-01-31",
            "expenses": [], "cycles": [{
                "start": "2026-01-01", "end": "2026-01-07",
                "totalPoints": "100",
                "allocations": [{"memberId": "m", "points": "60"}],
            }],
        }],
    }
    with pytest.raises(LedgerError, match="两者需要一致"):
        validate_ledger(base)


def test_cycle_must_be_inside_period():
    base = {
        "members": [{"id": "m", "name": "甲"}],
        "periods": [{
            "id": "p", "start": "2026-01-01", "end": "2026-01-31",
            "expenses": [], "cycles": [{
                "start": "2026-02-01", "end": "2026-02-07",
                "allocations": [{"memberId": "m", "points": "1"}],
            }],
        }],
    }
    with pytest.raises(LedgerError, match="主要周期内"):
        validate_ledger(base)


def test_expense_date_and_precision():
    def ledger_with_expense(expense):
        return {
            "members": [{"id": "m", "name": "甲"}],
            "periods": [{
                "id": "p", "start": "2026-01-01", "end": "2026-01-31",
                "expenses": [expense], "cycles": [],
            }],
        }

    with pytest.raises(LedgerError, match="主要周期内"):
        validate_ledger(ledger_with_expense(
            {"date": "2026-02-01", "description": "x", "amount": "1"}))

    with pytest.raises(LedgerError, match="两位小数"):
        validate_ledger(ledger_with_expense(
            {"date": "2026-01-05", "description": "x", "amount": "1.234"}))

    result = validate_ledger(ledger_with_expense(
        {"date": "2026-01-05", "description": "x", "amount": 12.5}))
    assert result["periods"][0]["expenses"][0]["amount"] == "12.50"


def test_duplicate_and_unknown_members():
    with pytest.raises(LedgerError, match="重复"):
        validate_ledger({
            "members": [{"id": "m", "name": "甲"}, {"id": "m", "name": "乙"}],
            "periods": [],
        })

    with pytest.raises(LedgerError, match="不存在"):
        validate_ledger({
            "members": [{"id": "m", "name": "甲"}],
            "periods": [{
                "id": "p", "start": "2026-01-01", "end": "2026-01-31",
                "expenses": [], "cycles": [{
                    "start": "2026-01-01", "end": "2026-01-07",
                    "allocations": [{"memberId": "ghost", "points": "1"}],
                }],
            }],
        })


def test_inactive_and_sample_flags():
    result = validate_ledger({
        "members": [{"id": "m", "name": "甲", "inactive": True}],
        "periods": [],
        "sample": True,
    })
    assert result["members"][0] == {"id": "m", "name": "甲", "inactive": True}
    assert result["sample"] is True

    result = validate_ledger({
        "members": [{"id": "m", "name": "甲", "inactive": False}],
        "periods": [],
        "sample": False,
    })
    assert "inactive" not in result["members"][0]
    assert "sample" not in result


def test_invalid_date_rejected():
    for bad in ("2026-13-01", "2026-02-30", "20260101", "0000-01-01"):
        with pytest.raises(LedgerError):
            validate_ledger({
                "members": [{"id": "m", "name": "甲"}],
                "periods": [{"id": "p", "start": bad, "end": "2026-01-31",
                             "expenses": [], "cycles": []}],
            })

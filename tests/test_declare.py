"""申报校验、插值与联合优化（DP）的单元测试。"""

import itertools
import math

import pytest

from server.declare import (
    DeclarationError,
    _dp_maximize,
    declaration_values,
    interpolate_declaration,
    optimize_declarations,
    validate_declaration,
)

GOOD = [30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80, 85, 88, 90, 92, 94, 96, 97, 98, 99, 100]


# ---- validate_declaration ----

def test_validate_requires_one_full_satisfaction():
    with pytest.raises(DeclarationError, match="100%"):
        validate_declaration([50] * 21)
    with pytest.raises(DeclarationError, match="100%"):
        validate_declaration([1] * 21)
    assert validate_declaration([1] * 20 + [100]) == [1] * 20 + [100]

def test_validate_accepts_ints_and_int_like():
    values = list(range(1, 21)) + [100]
    assert validate_declaration(values) == values
    assert validate_declaration([1.0] * 20 + [100.0]) == [1] * 20 + [100]
    assert validate_declaration(["5"] * 20 + ["100"]) == [5] * 20 + [100]


def test_validate_rejects_bad_input():
    with pytest.raises(DeclarationError, match="21"):
        validate_declaration(GOOD[:-1])
    with pytest.raises(DeclarationError, match="21"):
        validate_declaration("not-a-list")
    with pytest.raises(DeclarationError, match="1-100"):
        validate_declaration([0] + GOOD[1:])
    with pytest.raises(DeclarationError, match="1-100"):
        validate_declaration([101] + GOOD[1:])
    with pytest.raises(DeclarationError, match="1-100"):
        validate_declaration([2.5] + GOOD[1:])
    with pytest.raises(DeclarationError, match="1-100"):
        validate_declaration([True] + GOOD[1:])
    with pytest.raises(DeclarationError, match="1-100"):
        validate_declaration([-3] + GOOD[1:])


# ---- interpolate_declaration ----

def test_interpolate_hits_declared_knots():
    curve = interpolate_declaration(GOOD)
    assert len(curve) == 101
    for index, value in enumerate(GOOD):
        assert curve[index * 5] == pytest.approx(value / 100.0, abs=1e-12)


def test_interpolate_stays_in_declared_range():
    curve = interpolate_declaration(GOOD)
    assert min(curve) >= min(GOOD) / 100 - 1e-9
    assert max(curve) <= max(GOOD) / 100 + 1e-9


def test_interpolate_constant():
    curve = interpolate_declaration([100] * 21)
    assert all(value == pytest.approx(1.0) for value in curve)


# ---- _dp_maximize 对照暴力搜索 ----

def brute_force(curves, total_units):
    """枚举所有分配取最优（仅限小规模），返回 (最大 Σlog, 分配)。"""
    best = None
    ranges = [range(total_units + 1)] * len(curves)
    for allocation in itertools.product(*ranges):
        if sum(allocation) != total_units:
            continue
        score = sum(math.log(curves[i][units]) for i, units in enumerate(allocation))
        if best is None or score > best[0]:
            best = (score, list(allocation))
    return best


def test_dp_matches_brute_force_small():
    curves = [
        [v / 100 for v in [10, 20, 35, 55, 80, 95, 99]],
        [v / 100 for v in [50, 60, 65, 70, 74, 77, 80]],
        [v / 100 for v in [5, 30, 60, 75, 85, 92, 96]],
    ]
    units = 6  # 暴力枚举 C(6+2, 2) = 28 种，可控
    score, allocation = _dp_maximize(curves, units)
    brute = brute_force(curves, units)
    assert score == pytest.approx(brute[0], rel=1e-9)
    assert allocation == brute[1]


def test_dp_matches_brute_force_two_users():
    curves = [
        [v / 100 for v in [5, 10, 60, 70, 72, 73]],
        [v / 100 for v in [1, 2, 3, 50, 90, 99]],
    ]
    units = 5
    score, allocation = _dp_maximize(curves, units)
    brute = brute_force(curves, units)
    assert score == pytest.approx(brute[0], rel=1e-9)
    assert allocation == brute[1]


def test_dp_flat_curves_deterministic():
    curves = [[0.5] * 8, [0.5] * 8]
    score1, allocation1 = _dp_maximize(curves, 7)
    score2, allocation2 = _dp_maximize(curves, 7)
    assert allocation1 == allocation2  # 平局也要确定
    assert sum(allocation1) == 7


def test_dp_single_user_gets_all():
    curve = interpolate_declaration(GOOD)
    score, allocation = _dp_maximize([curve], 100)
    assert allocation == [100]
    assert score == pytest.approx(math.log(curve[100]))


# ---- optimize_declarations ----

def test_optimize_identical_curves_split_equally():
    declarations = {name: list(GOOD) for name in ("cc", "jry", "lyc", "yjy")}
    result = optimize_declarations(declarations)
    # 四条完全相同的曲线 → 均分 25/25/25/25；q=25 对应插值曲线上 GOOD[5]=0.55。
    assert result["q"] == {"cc": 25, "jry": 25, "lyc": 25, "yjy": 25}
    assert sum(result["q"].values()) == 100
    assert result["geomean"] == pytest.approx(GOOD[5] / 100)
    assert result["satisfaction"] == {"cc": 0.55, "jry": 0.55, "lyc": 0.55, "yjy": 0.55}
    assert result["minSatisfaction"] == pytest.approx(0.55)


def test_optimize_prefers_user_with_steeper_early_gain():
    # 甲在前 25% 就很满意（之后几乎不涨），乙要更多才有满意度 → 甲应该让出额度
    a = [99] * 20 + [100]
    b = [v for v in (1, 2, 3, 4, 5, 8, 12, 18, 26, 36, 48, 60, 70, 78, 84, 88, 92, 95, 97, 99, 100)]
    result = optimize_declarations({"a": a, "b": b})
    assert result["q"]["a"] < result["q"]["b"]
    # 最优解应不劣于手动尝试的几个分配
    manual_best = max(
        math.log(interpolate_declaration(a)[qa]) + math.log(interpolate_declaration(b)[100 - qa])
        for qa in range(101)
    )
    assert math.log(result["satisfaction"]["a"]) + math.log(result["satisfaction"]["b"]) \
        == pytest.approx(manual_best, rel=1e-9)


def test_optimize_requires_data():
    with pytest.raises(DeclarationError):
        optimize_declarations({})
    with pytest.raises(DeclarationError):
        optimize_declarations({"cc": GOOD[:10]})


def test_declaration_values_helper():
    records = {"cc": {"values": GOOD, "updatedAt": "x"}}
    assert declaration_values(records) == {"cc": GOOD}
    assert declaration_values({"cc": GOOD}) == {"cc": GOOD}

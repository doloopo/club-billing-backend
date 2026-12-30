"""PCHIP 插值：与 scipy 生成的权威 fixtures 比对，并检查保形性。

fixtures 由 scipy.interpolate.PchipInterpolator 离线生成
（scipy 不进运行时依赖）；billing/pchip.js 的同一组 fixtures
在 test_pchip_js.py 里交叉验证。
"""

import json
from pathlib import Path

import pytest

from server.pchip import PchipError, pchip_evaluate

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pchip_cases.json"
TOLERANCE = 1e-9


@pytest.fixture(scope="module")
def cases():
    return json.loads(FIXTURES.read_text(encoding="utf-8"))


def test_matches_scipy_fixtures(cases):
    assert len(cases) >= 10
    for case in cases:
        actual = pchip_evaluate(case["x"], case["y"], case["targets"])
        expected = case["expected"]
        assert len(actual) == len(expected)
        for a, b in zip(actual, expected):
            assert abs(a - b) <= TOLERANCE * max(1.0, abs(b)), case["name"]


def test_shape_preserving(cases):
    # PCHIP 不应过冲：插值输出落在数据 min/max 之内。
    for case in cases:
        values = pchip_evaluate(case["x"], case["y"], case["targets"])
        assert min(values) >= min(case["y"]) - TOLERANCE, case["name"]
        assert max(values) <= max(case["y"]) + TOLERANCE, case["name"]


def test_two_points_linear():
    values = pchip_evaluate([0.0, 10.0], [0.0, 1.0], [2.5, 5.0, 7.5])
    assert values == pytest.approx([0.25, 0.5, 0.75])


def test_constant_data():
    values = pchip_evaluate([0.0, 5.0, 10.0], [0.3, 0.3, 0.3], [1.0, 5.0, 9.0])
    assert values == pytest.approx([0.3, 0.3, 0.3])


def test_targets_clamped_to_domain():
    values = pchip_evaluate([0.0, 10.0], [0.2, 0.8], [-5.0, 15.0])
    assert values[0] == pytest.approx(0.2)
    assert values[1] == pytest.approx(0.8)


def test_invalid_inputs():
    with pytest.raises(PchipError):
        pchip_evaluate([0.0, 5.0, 3.0], [1, 2, 3], [4.0])  # x 非递增
    with pytest.raises(PchipError):
        pchip_evaluate([0.0, 10.0], [1, 2, 3], [4.0])  # 长度不一致
    with pytest.raises(PchipError):
        pchip_evaluate([0.0], [1], [4.0])  # 至少两个点
    with pytest.raises(PchipError):
        pchip_evaluate([0.0, 10.0], [1, float("nan")], [4.0])  # 非有限值

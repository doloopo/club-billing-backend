"""PCHIP 单调三次插值（纯 Python，与 scipy.interpolate.PchipInterpolator 逐行对齐）。

申报曲线的权威插值在后端完成；前端 billing/pchip.js 用同一算法做拖拽时的
实时预览。两边共用 tests/fixtures/pchip_cases.json 交叉验证。

算法出处：Fritsch & Carlson (1980) 的单调保形三次 Hermite 插值；端点导数用
Moler, Numerical Computing with MATLAB, Chap 3.6 的三点估计并做保形收缩，
与 scipy/interpolate/_cubic.py 的实现一致。
"""

import math
from bisect import bisect_right

__all__ = ["PchipError", "pchip_evaluate"]


class PchipError(Exception):
    """插值输入不合法。"""


def _sign(value):
    if value > 0:
        return 1.0
    if value < 0:
        return -1.0
    return 0.0


def _edge_case(h0, h1, m0, m1):
    """端点导数：单侧三点估计，随后按原数据形状收缩。"""
    d = ((2.0 * h0 + h1) * m0 - h0 * m1) / (h0 + h1)
    if _sign(d) != _sign(m0):
        return 0.0
    if _sign(m0) != _sign(m1) and abs(d) > 3.0 * abs(m0):
        return 3.0 * m0
    return d


def _find_derivatives(x, y):
    """各节点导数：符号相反或某段斜率为 0 → 0；否则加权调和平均。"""
    n = len(x)
    hk = [x[i + 1] - x[i] for i in range(n - 1)]
    mk = [(y[i + 1] - y[i]) / hk[i] for i in range(n - 1)]

    if n == 2:
        # 只有两个点：退化为线性插值。
        return [mk[0], mk[0]]

    dk = [0.0] * n
    for k in range(1, n - 1):
        m0, m1 = mk[k - 1], mk[k]
        if m0 == 0.0 or m1 == 0.0 or _sign(m0) != _sign(m1):
            dk[k] = 0.0
        else:
            w1 = 2.0 * hk[k] + hk[k - 1]
            w2 = hk[k] + 2.0 * hk[k - 1]
            dk[k] = (w1 + w2) / (w1 / m0 + w2 / m1)
    dk[0] = _edge_case(hk[0], hk[1], mk[0], mk[1])
    dk[-1] = _edge_case(hk[-1], hk[-2], mk[-1], mk[-2])
    return dk


def pchip_evaluate(x, y, targets):
    """在 x（严格递增）与 y 的 PCHIP 插值曲线上求 targets 处的值。

    不支持外推：targets 一律夹取到 [x[0], x[-1]]。
    返回与 targets 等长的实数列表。
    """
    if not isinstance(x, list) or not isinstance(y, list) or len(x) != len(y):
        raise PchipError("插值节点 x 与 y 必须是等长列表。")
    if len(x) < 2:
        raise PchipError("插值至少需要两个节点。")
    if any(not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v) for v in x + y):
        raise PchipError("插值节点必须是有限实数。")
    if any(x[i + 1] <= x[i] for i in range(len(x) - 1)):
        raise PchipError("插值节点必须严格递增。")

    d = _find_derivatives(x, y)
    # 每段的幂基系数（与 scipy CubicHermiteSpline 一致）：p(xs) = ((c0·xs + c1)·xs + c2)·xs + c3
    coefficients = []
    for k in range(len(x) - 1):
        dx = x[k + 1] - x[k]
        slope = (y[k + 1] - y[k]) / dx
        t = (d[k] + d[k + 1] - 2.0 * slope) / dx
        coefficients.append((t / dx, (slope - d[k]) / dx - t, d[k], y[k]))

    last = len(x) - 2
    low, high = x[0], x[-1]
    out = []
    for target in targets:
        if not isinstance(target, (int, float)) or isinstance(target, bool) or not math.isfinite(target):
            raise PchipError("插值目标点必须是有限实数。")
        v = min(max(target, low), high)
        k = bisect_right(x, v) - 1
        k = min(max(k, 0), last)
        xs = v - x[k]
        c0, c1, c2, c3 = coefficients[k]
        out.append(((c0 * xs + c1) * xs + c2) * xs + c3)
    return out

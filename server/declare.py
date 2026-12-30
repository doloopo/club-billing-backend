"""申报校验、PCHIP 插值与联合优化。

满意度曲线：每人申报 21 个节点——用量比例 0%,5%,…,100% 处的满意度，
取 1-100 的整数百分比（存储/传输即整数，界面上也是整数）。
PCHIP 插值到 101 个点（0%,1%,…,100%），PCHIP 保形不过冲，
插值结果始终落在 [min, max]（即 0.01-1.00）之内。

联合优化最大化满意度之积 ∏x_i(q_i)，约束 Σq_i = 100（单位：百分点）。
乘积最大化等价于 Σlog 最大化，用动态规划精确求解：

    g[i][j] = 前 i 个人分掉 j 个百分点时的最大 Σlog 满意度

复杂度 O(n·101²)，俱乐部规模下瞬间完成；不依赖曲线凹性，
平局按确定顺序打破（k 从小到大、严格更大才更新），同样输入永远得到同样分配。
"""

import math
import re

from .pchip import PchipError, pchip_evaluate

__all__ = [
    "DeclarationError",
    "KNOT_COUNT",
    "RESULT_POINTS",
    "declaration_values",
    "interpolate_declaration",
    "optimize_declarations",
    "validate_declaration",
]

KNOT_COUNT = 21  # 申报节点数：0%, 5%, ..., 100%
RESULT_POINTS = 101  # 插值/优化输出点数：0%, 1%, ..., 100%
UNIT_COUNT = RESULT_POINTS - 1  # 约束 Σq = 100 个百分点

_INT_RE = re.compile(r"^\d+$")


class DeclarationError(Exception):
    """申报数据不合法（message 面向用户，可直接展示）。"""


def validate_declaration(values) -> list:
    """校验并规范化一份申报：恰好 21 个 1-100 的整数百分比，且至少一个 100%。"""
    if not isinstance(values, list) or len(values) != KNOT_COUNT:
        raise DeclarationError(f"申报必须包含 {KNOT_COUNT} 个满意度节点。")
    result = []
    for index, raw in enumerate(values):
        value = None
        if isinstance(raw, bool):
            value = None
        elif isinstance(raw, int):
            value = raw
        elif isinstance(raw, float) and raw.is_integer():
            value = int(raw)
        elif isinstance(raw, str) and _INT_RE.fullmatch(raw.strip()):
            value = int(raw.strip())
        if value is None or not 1 <= value <= 100:
            raise DeclarationError(f"用量比例 {index * 5}% 的满意度必须是 1-100 的整数。")
        result.append(value)
    if 100 not in result:
        raise DeclarationError("至少要有一个用量比例的满意度为 100%。")
    return result


def interpolate_declaration(values) -> list:
    """申报的 21 个节点 → PCHIP 插值后的 101 个满意度（0.01-1.00 实数）。"""
    try:
        values = validate_declaration(values)
    except DeclarationError as exc:
        raise DeclarationError(f"申报数据无效：{exc}") from exc
    knots_x = [float(index * 5) for index in range(KNOT_COUNT)]
    knots_y = [value / 100.0 for value in values]
    targets = [float(point) for point in range(RESULT_POINTS)]
    try:
        curve = pchip_evaluate(knots_x, knots_y, targets)
    except PchipError as exc:  # 理论上不会触发（节点恒严格递增），兜底防崩溃
        raise DeclarationError(f"申报曲线插值失败：{exc}") from exc
    return curve


def _dp_maximize(curves: list, total_units: int):
    """离散分配 DP：返回 (最大 Σlog, 每人分得的百分点列表)。

    curves: 每人一条长度 total_units+1 的满意度曲线（值必须 > 0）。
    """
    negative_inf = float("-inf")
    dp = [negative_inf] * (total_units + 1)
    dp[0] = 0.0
    choices = []
    for curve in curves:
        logs = [math.log(value) for value in curve]
        next_dp = [negative_inf] * (total_units + 1)
        choice = [0] * (total_units + 1)
        for j in range(total_units + 1):
            best = negative_inf
            best_k = 0
            for k in range(j + 1):
                previous = dp[j - k]
                if previous == negative_inf:
                    continue
                value = previous + logs[k]
                if value > best:
                    best = value
                    best_k = k
            next_dp[j] = best
            choice[j] = best_k
        dp = next_dp
        choices.append(choice)
    # 回溯：choices[i][j] = 第 i 人在「含自己在内的前 i+1 人共分 j」时拿到的份额。
    units = [0] * len(curves)
    j = total_units
    for index in range(len(curves) - 1, -1, -1):
        units[index] = choices[index][j]
        j -= units[index]
    return dp[total_units], units


def declaration_values(declarations: dict) -> dict:
    """存储记录 {用户名: {"values": [...], "updatedAt": ...}} → {用户名: [...]}。

    兼容直接传裸列表的调用方。"""
    result = {}
    for username, entry in declarations.items():
        result[username] = entry["values"] if isinstance(entry, dict) else entry
    return result


def optimize_declarations(declarations: dict) -> dict:
    """联合优化入口。

    declarations: {用户名: [21 个 1-100 整数]}；
    返回 {
      "participants": [用户名，按字典序],
      "q": {用户名: 整数百分点（合计 100）},
      "satisfaction": {用户名: 0.01-1.00 实数},
      "geomean": 总体满意度（n 次根号下满意度之积）,
      "minSatisfaction": 最小个人满意度,
    }
    """
    if not isinstance(declarations, dict) or not declarations:
        raise DeclarationError("没有可优化的申报数据。")
    participants = sorted(declarations)
    curves = []
    for username in participants:
        try:
            curve = interpolate_declaration(declarations[username])
        except DeclarationError as exc:
            raise DeclarationError(f"{username} 的申报无法参与优化：{exc}") from exc
        if any(value <= 0 for value in curve):
            raise DeclarationError(f"{username} 的申报曲线存在非正值，无法取对数。")
        curves.append(curve)

    total_log, units = _dp_maximize(curves, UNIT_COUNT)
    q = {}
    satisfaction = {}
    for index, username in enumerate(participants):
        q[username] = units[index]
        satisfaction[username] = curves[index][units[index]]
    count = len(participants)
    return {
        "participants": participants,
        "q": q,
        "satisfaction": satisfaction,
        "geomean": math.exp(total_log / count),
        "minSatisfaction": min(satisfaction.values()),
    }

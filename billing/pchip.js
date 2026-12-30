"use strict";

/**
 * PCHIP 单调三次插值（与 server/pchip.py 逐行对齐，算法同 scipy）。
 *
 * 仅用于申报面板拖拽时的本地实时预览；权威插值在服务端完成，
 * 两边共用 tests/fixtures/pchip_cases.json 交叉验证。
 */

(() => {
  function sign(value) {
    return value > 0 ? 1 : value < 0 ? -1 : 0;
  }

  // 端点导数：单侧三点估计，随后按原数据形状收缩。
  function edgeCase(h0, h1, m0, m1) {
    const d = ((2 * h0 + h1) * m0 - h0 * m1) / (h0 + h1);
    if (sign(d) !== sign(m0)) return 0;
    if (sign(m0) !== sign(m1) && Math.abs(d) > 3 * Math.abs(m0)) return 3 * m0;
    return d;
  }

  // 各节点导数：符号相反或某段斜率为 0 → 0；否则加权调和平均。
  function findDerivatives(x, y) {
    const n = x.length;
    const hk = [];
    const mk = [];
    for (let i = 0; i < n - 1; i += 1) {
      hk[i] = x[i + 1] - x[i];
      mk[i] = (y[i + 1] - y[i]) / hk[i];
    }

    if (n === 2) {
      // 只有两个点：退化为线性插值。
      return [mk[0], mk[0]];
    }

    const dk = new Array(n).fill(0);
    for (let k = 1; k < n - 1; k += 1) {
      const m0 = mk[k - 1];
      const m1 = mk[k];
      if (m0 === 0 || m1 === 0 || sign(m0) !== sign(m1)) {
        dk[k] = 0;
      } else {
        const w1 = 2 * hk[k] + hk[k - 1];
        const w2 = hk[k] + 2 * hk[k - 1];
        dk[k] = (w1 + w2) / (w1 / m0 + w2 / m1);
      }
    }
    dk[0] = edgeCase(hk[0], hk[1], mk[0], mk[1]);
    // 对齐 Python/scipy 的 dk[-1] = edgeCase(hk[-1], hk[-2], mk[-1], mk[-2])。
    dk[n - 1] = edgeCase(hk[n - 2], hk[n - 3], mk[n - 2], mk[n - 3]);
    return dk;
  }

  /**
   * 在 x（严格递增）与 y 的 PCHIP 插值曲线上求 targets 处的值。
   * 不支持外推：targets 一律夹取到 [x[0], x[x.length - 1]]。
   */
  function evaluate(x, y, targets) {
    const n = x.length;
    const d = findDerivatives(x, y);
    // 每段的幂基系数：p(xs) = ((c0·xs + c1)·xs + c2)·xs + c3
    const coefficients = [];
    for (let k = 0; k < n - 1; k += 1) {
      const dx = x[k + 1] - x[k];
      const slope = (y[k + 1] - y[k]) / dx;
      const t = (d[k] + d[k + 1] - 2 * slope) / dx;
      coefficients.push([t / dx, (slope - d[k]) / dx - t, d[k], y[k]]);
    }

    const last = n - 2;
    const low = x[0];
    const high = x[n - 1];
    let segment = 0;
    return targets.map(raw => {
      const target = Math.min(Math.max(raw, low), high);
      // targets 按升序批量求值时避免重复二分；单点查询也正确。
      while (segment < last && x[segment + 1] <= target) segment += 1;
      while (segment > 0 && x[segment] > target) segment -= 1;
      const xs = target - x[segment];
      const c = coefficients[segment];
      return ((c[0] * xs + c[1]) * xs + c[2]) * xs + c[3];
    });
  }

  globalThis.Pchip = { evaluate };
})();

"""由公开的逐根试件数据拟合循环性能（细则-F25 PR ②，ADR-0384）：数据在 cyclic_tests.yaml，结果写在 materials.yaml，测试保证两边一致。

- 用哪些试件：断了、断在试验段内、试验段没有失稳弯曲（报告表注 g、h、c 之外的）。
- σ′f、b：lg(应力幅) 对 lg(2N)；ε′f、c：lg(塑性应变幅) 对 lg(2N)；K′、n′：lg(应力幅) 对 lg(塑性应变幅)。都是最小二乘；
  塑性应变幅小于 2e-4 的点测不准，不参加后两条。
- 自检：按总应变幅反算每根试件的寿命，以及走“弹性应力 → Neuber → 寿命”全流程，取两种里最大的倍差。
  规矩：≥ 8 个点、寿命跨 ≥ 3 个数量级、全部点在 3 倍以内才收。

用法：python -m analysis.common.cyclic_fit（打印各材料的参数与自检）
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

import numpy as np
import yaml

PATH = Path(__file__).with_name("cyclic_tests.yaml")
MIN_PLASTIC = 2e-4
MIN_POINTS, MIN_DECADES, MAX_RATIO = 8, 3.0, 3.0


@cache
def data() -> dict:
    return yaml.safe_load(PATH.read_text(encoding="utf-8"))


def fit(t: dict) -> dict:
    """一种材料：返回 {cyclic, points, decades, max_life_error_ratio, accepted}"""
    from analysis.fea import fatigue_history as FH
    d = data()
    k = float(d["ksi_to_mpa"])
    rows = [r for r in t["rows"] if not set(r[4]) & set(d["excluded_footnotes"])]
    s, n, ee, ep = (np.array([r[i] for r in rows], float) for i in range(4))
    s, ee, ep, e = s * k / 2, ee / 2, ep / 2, t["modulus_ksi"] * k
    lg, p = np.log10, ep >= MIN_PLASTIC
    b, a = np.polyfit(lg(2 * n), lg(s), 1)
    c, f = np.polyfit(lg(2 * n[p]), lg(ep[p]), 1)
    q, h = np.polyfit(lg(ep[p]), lg(s[p]), 1)
    cyc = {"fatigue_strength_coefficient_mpa": round(10 ** a, 1), "fatigue_strength_exponent": round(b, 4),
           "fatigue_ductility_coefficient": round(10 ** f, 4), "fatigue_ductility_exponent": round(c, 4),
           "cyclic_strength_coefficient_mpa": round(10 ** h, 1), "cyclic_hardening_exponent": round(q, 4)}
    cyc = {k_: float(v) for k_, v in cyc.items()}
    pr = FH.params({"elastic_modulus_mpa": e, "cyclic": cyc})
    r1 = FH.cycles_to_initiation(ee + ep, 0.0, 1.0, pr, "morrow") / n
    r2 = 1 / FH.strain_damage(FH.Path([1.0, -1.0]), np.sqrt(e * s * (ee + ep)), pr) / n
    r = np.concatenate([r1, r2])
    worst = float(max(r.max(), 1 / r.min()))
    dec = float(lg(n.max() / n.min()))
    return {"cyclic": cyc, "points": len(n), "decades": round(dec, 2), "max_life_error_ratio": round(worst, 2),
            "accepted": len(n) >= MIN_POINTS and dec >= MIN_DECADES and worst <= MAX_RATIO}


if __name__ == "__main__":
    for x in data()["smooth"]:
        print(x["name"], x["material"], fit(x))

"""有限元结果的可信度核查（ADR-0093 F1）。纯函数：只看计算出来的数，不调用求解器、不调用 LLM。

每一项给“通过 / 不通过 / 未知”（pass / fail / unknown）和一句说明；总结论取最严的一项：有不通过就不通过，否则有未知就未知。

- 反力平衡：外载合力、合力矩与支承反力相抵，相对误差 ≤ 容差（缺省 0.1 %）。不平衡说明模型或求解出了问题。
- 网格质量：有翻转单元（最小缩放雅可比 ≤ 0）不通过；形状因子 gamma < 0.1 的单元超过 0.1 % 判未知（结果可能受坏单元影响）。
  阈值是常用的经验值，写在这里、可改，不是标准规定的数。
- 网格收敛：同一位置附近逐层加密（单元尺寸之比 r 固定），用 Richardson 外推和网格收敛指数 GCI（Roache 1994、1998）
  估计最大应力的网格误差。
    观察阶 p = ln((f3 − f2) / (f2 − f1)) / ln r（f1 最粗、f3 最细）
    外推值 f_ext = f3 + (f3 − f2) / (r^p − 1)
    GCI = 1.25 · |(f3 − f2) / f3| / (r^p − 1)
  判定：各层相差不超过容差的 1/5 → 直接通过；
        差值单调变小、p 在 [0.5, 6] 内且 GCI ≤ 容差 → 通过；
        越加密差值越不变小（后一差 ≥ 前一差的 0.8 倍）且一直在长 → 不通过：“疑似应力奇异点”（尖角、点载荷一类，
        理论上应力无穷大，这个点的应力不能当设计依据）；
        加密后来回振荡时，按 Stern 等（2001）的做法取不确定度 U = (最大 − 最小) / 2，相对值 ≤ 容差 → 通过；
        差值单调变小、但观察阶偏高（p > 6，粗层还没进渐近区）或最后一次加密完全没变（求不出 p）→ 按 Roache（1998）
        观察阶不可靠时的保守做法：p 取理论阶 2（二阶单元）、安全系数取 3，GCI = 3 · |e / f3| / (r^2 − 1)，
        e 取最后一个非零差值、r 取对应两层的尺寸比；≤ 容差 → 通过（ADR-0093 补充，11-23）；
        其余（阶数偏低、误差超限）→ 未知。
"""

from __future__ import annotations

import math
from itertools import pairwise

PASS, FAIL, UNKNOWN = "pass", "fail", "unknown"
GAMMA_BAD = 0.1
GAMMA_BAD_FRACTION = 0.001
P_FORMAL = 2.0          # 二阶四面体应力的理论收敛阶
FS_UNSURE = 3.0         # 观察阶不可靠时 GCI 的安全系数（Roache 1998）
P_MAX = 6.0


def item(name: str, verdict: str, text: str, fix: str | None = None, **values) -> dict:
    """一项核查。text 说原因；判不通过 / 未知的项另给 fix（改法，ADR-0212 F9-9）——tests/test_fea_fix_text.py 静态检查每处都写了。
    text 里已经写了改法时，fix 与那一句相同（显示时不重复，见 say）"""
    out = {"name": name, "verdict": verdict, "text": text, **values}
    if fix and verdict != PASS:
        out["fix"] = fix
    return out


def say(it: dict) -> str:
    """原因 + 改法，一句话显示（改法已在原因里的不重复）。英文在显示时整句翻（en.json 有“{}。改法：{}”）"""
    text, fix = it.get("text") or "", it.get("fix") or ""
    return text if not fix or fix in text else f"{text}。改法：{fix}"


def withheld(items: list[dict]) -> str:
    """不给安全系数的原因与改法（A11）：结论、没过的项，按各项改法改好后重算"""
    v = verdict(items)
    bad = [i["name"] for i in items if i["verdict"] != PASS]
    head = "可信度核查没有通过（结论：{}），不给安全系数".format({FAIL: "不通过", UNKNOWN: "未知"}.get(v, v))
    return head + "；没过的项：{}——按各项的改法改好后重算".format("、".join(bad)) if bad else head


def balance(b: dict, tol: float = 1e-3) -> dict:
    if not b or not b.get("available"):
        return item("反力平衡", UNKNOWN, "没有读到支承反力", "检查支承是否加上、结果文件是否完整，再算一次")
    ef, em = b["force_error_ratio"], b["moment_error_ratio"]
    ok = ef <= tol and em <= tol
    return item("反力平衡", PASS if ok else FAIL,
                "外载与支承反力相抵" if ok else "外载与支承反力不平衡：模型或求解有问题，结果不能用",
                "检查载荷是否都落在零件上、支承是否齐全、各实体是否连上，改好后重算",
                force_error_ratio=ef, moment_error_ratio=em, tolerance_ratio=tol)


def mesh_quality(q: dict) -> dict:
    if not q:
        return item("网格质量", UNKNOWN, "没有网格质量数据", "重新划分网格并计算")
    if q["inverted"] > 0:
        return item("网格质量", FAIL, f"有 {q['inverted']} 个翻转单元（雅可比 ≤ 0），结果不能用",
                    "把网格尺寸调小，或修改几何（去掉细小面、尖角）后重新划分", **q)
    if q.get("element_kind") == "hex" or q.get("hex_elements"):  # 扫掠六面体（细则-F5）：长宽比 > 20 的单元
        fa = q.get("aspect_above_20", 0) / max(q.get("hex_elements") or q["elements"], 1)
        if fa > GAMMA_BAD_FRACTION:
            return item("网格质量", UNKNOWN, f"长宽比大于 20 的六面体占 {fa:.2%}，可能影响结果",
                        "把网格尺寸调小，或把扫掠方向的分层加密", **q)
        if q.get("element_kind") == "hex":
            return item("网格质量", PASS, "扫掠六面体网格：没有翻转单元，长宽比大于 20 的单元很少", **q)
    if q.get("element_kind") == "quad":                          # S8R 壳（细则-F5）：四边形用缩放雅可比
        fq = q.get("sj_below_0_1", 0) / max(q["elements"], 1)
        if fq > GAMMA_BAD_FRACTION:
            return item("网格质量", UNKNOWN, f"很扭曲的四边形（缩放雅可比 < 0.1）占 {fq:.2%}，可能影响结果",
                        "把网格尺寸调小，或改用 S6 三角形壳", **q)
        return item("网格质量", PASS, "没有翻转单元，很扭曲的四边形很少", **q)
    frac = q.get("gamma_below_0_1", 0) / max(q.get("tet_elements") or q["elements"], 1)
    if frac > GAMMA_BAD_FRACTION:
        return item("网格质量", UNKNOWN, f"形状很差的单元（gamma < {GAMMA_BAD}）占 {frac:.2%}，可能影响结果",
                    "把网格尺寸调小，或修改几何（去掉细小面、尖角）后重新划分", **q)
    if q.get("straight_sided"):
        return item("网格质量", UNKNOWN, "曲面上的二阶单元升阶后太扭曲，改用了直边二阶单元（曲面按弦近似），曲面附近的应力可能偏差较大："
                    "把网格尺寸调小（曲面上至少要有几层单元）", "把网格尺寸调小（曲面上至少要有几层单元）", **q)
    cf = q.get("coarse_face")
    if cf:                                                     # 小圆角没细分（细则-F5 决定 3）：那里的应力被低估，可能才是真正的最大处
        return item("网格质量", UNKNOWN, f"按曲率加密会让网格超限，面 {cf['face']}（{cf['kind']}，约 {cf['feature_size_mm']:.3g} mm）没有细分："
                    "那里的应力会被算小，真正的最大应力可能就在那里，所以不能据此下结论；离它远的地方的结果不受影响",
                    "要这里的应力，就在这个面附近单独加密（加密球），或把全局网格放粗、留出单元数", **q)
    if q.get("straightened"):
        return item("网格质量", PASS, f"没有翻转单元，形状很差的单元很少；{q['straightened']} 个单元升二阶后太扭曲，只把这几个单元的边改成了直边"
                    "（位置见 straightened_at），其余单元保持曲边", **q)
    return item("网格质量", PASS, "没有翻转单元，形状很差的单元很少", **q)


def richardson(f: list[float], r: float, hs: list[float] | None = None) -> dict:
    """三层（或更多层取最后三层）由粗到细的值 → 观察阶、外推值、GCI、差值比。
    给了各层实际的局部单元尺寸 hs 时，相邻两层的加密比不必相等，按 Celik 等（2008，J. Fluids Eng. 130:078001）的迭代式求观察阶：
      p = |ln|e_c / e_f| + ln((r_f^p − s) / (r_c^p − s))| / ln r_f，s = sign(e_c / e_f)
    其中 r_c、r_f 是粗—中、中—细两层的尺寸比，e_c、e_f 是对应两层的差。"""
    f1, f2, f3 = f[-3], f[-2], f[-1]
    e21, e32 = f2 - f1, f3 - f2
    out = {"values": [float(x) for x in f], "refine_ratio": r, "diff_ratio": None, "order_p": None, "extrapolated": None,
           "gci_ratio": None}
    if hs and len(hs) >= 3 and min(hs[-3:]) > 0:
        rc, rf = hs[-3] / hs[-2], hs[-2] / hs[-1]
        out["local_h_mm"] = [float(x) for x in hs]
    else:
        rc = rf = r
    if abs(e21) < 1e-12 * max(abs(f3), 1.0):
        out.update(diff_ratio=0.0, extrapolated=f3, gci_ratio=0.0)
        return out
    q = e32 / e21
    out["diff_ratio"] = q
    if q <= 0 or q >= 1 or rc <= 1 or rf <= 1:
        return out
    p = math.log(1 / q) / math.log(rf)
    for _ in range(200):
        try:
            pn = abs(math.log(abs(e21 / e32)) + math.log((rf ** p - 1) / (rc ** p - 1))) / math.log(rf)
        except (ValueError, ZeroDivisionError, OverflowError):
            return out
        if abs(pn - p) < 1e-8:
            p = pn
            break
        p = pn
    else:
        return out
    rp = rf ** p - 1
    out.update(order_p=p, extrapolated=f3 + e32 / rp, gci_ratio=1.25 * abs(e32 / f3) / rp if f3 else None)
    return out


def convergence(values: list[float], r: float, tol: float = 0.05, what: str = "最大应力", hs: list[float] | None = None) -> dict:
    if len(values) < 3:
        return item(f"网格收敛（{what}）", UNKNOWN, "层数不够（至少 3 层）", "网格收敛核查取 3 层或更多", values=values)
    rr = richardson(values, r, hs)
    q = rr["diff_ratio"]
    f1, f2, f3 = values[-3:]
    spread = (max(values[-3:]) - min(values[-3:])) / max(abs(f3), 1e-12)
    if spread <= 0.2 * tol:                                     # 各层几乎一样：不必再看收敛阶
        return item(f"网格收敛（{what}）", PASS, f"各层相差不超过 {spread:.2%}", tolerance_ratio=tol, spread_ratio=spread, **rr)
    growing = f3 > f2 > f1
    if q is not None and q >= 0.8 and growing:
        return item(f"网格收敛（{what}）", FAIL,
                    "越加密越大、不收敛：疑似应力奇异点（尖角、点载荷一类），这一点的应力不能当设计依据" if what == "最大应力"
                    else "越加密越大、不收敛",
                    "把尖角倒圆、点载荷改成分布在一块面上后再算，或只看离开它的应力" if what == "最大应力" else "再加密网格，并检查该处是否有尖角或点载荷", **rr)
    if q is not None and q < 0:                                   # 振荡收敛
        u = 0.5 * (max(values[-3:]) - min(values[-3:])) / max(abs(f3), 1e-12)
        rr["oscillation_ratio"] = u
        if u <= tol:
            return item(f"网格收敛（{what}）", PASS, f"加密后在 ±{u:.2%} 内来回（≤ {tol:.0%}）", tolerance_ratio=tol, **rr)
        return item(f"网格收敛（{what}）", UNKNOWN, f"加密后来回振荡 ±{u:.1%}，大于 {tol:.0%}：再加密网格", "再加密网格", tolerance_ratio=tol, **rr)
    p, gci = rr["order_p"], rr["gci_ratio"]
    if gci is not None and gci <= tol and (q == 0 or (p is not None and 0.5 <= p <= 6)):
        return item(f"网格收敛（{what}）", PASS, f"网格误差估计 {gci:.1%}（≤ {tol:.0%}）", tolerance_ratio=tol, **rr)
    if gci is not None and gci > tol and (p is None or p <= P_MAX):
        return item(f"网格收敛（{what}）", UNKNOWN, f"网格误差估计 {gci:.1%}，大于 {tol:.0%}：再加密网格", "再加密网格", tolerance_ratio=tol, **rr)
    if q is not None and 0 <= q < 1 and (q == 0 or (p is not None and p > P_MAX)):
        hh = rr.get("local_h_mm")
        rc, rf = (hh[-3] / hh[-2], hh[-2] / hh[-1]) if hh else (r, r)
        e, rx = (f3 - f2, rf) if q != 0 else (f2 - f1, rc)
        if rx > 1 and f3:
            g = FS_UNSURE * abs(e / f3) / (rx ** P_FORMAL - 1)
            rr["gci_conservative_ratio"] = g
            why = "最后一次加密没有变化" if q == 0 else f"观察阶 {p:.1f} 偏高"
            if g <= tol:
                return item(f"网格收敛（{what}）", PASS, f"{why}，按理论阶 2、安全系数 3 保守估计网格误差 {g:.1%}（≤ {tol:.0%}）",
                            tolerance_ratio=tol, **rr)
            return item(f"网格收敛（{what}）", UNKNOWN, f"{why}，按理论阶 2、安全系数 3 保守估计网格误差 {g:.1%}，大于 {tol:.0%}：再加密网格",
                        "再加密网格", tolerance_ratio=tol, **rr)
    return item(f"网格收敛（{what}）", UNKNOWN, "加密后的变化不规则，估计不出网格误差", "再加密一层，或换一个加密比后重做收敛核查", tolerance_ratio=tol, **rr)


SINGULAR_SLOPE = 0.3            # 细则-F26 决定 2：90° 内角的理论指数 0.4555（Williams 1952），网格还粗时由小往大靠


def growth_slopes(values: list[float], hs: list[float]) -> list[float]:
    """相邻两层的应力增长指数 ln(σ₂/σ₁) / ln(h₁/h₂)：光滑处趋于 0，尖角处趋于奇异指数。单元没变小或应力不为正时返回空"""
    if len(values) != len(hs) or min(values) <= 0 or any(b >= a for a, b in pairwise(hs)):
        return []
    return [math.log(b / a) / math.log(g / h) for a, b, g, h in zip(values, values[1:], hs, hs[1:])]


def looks_singular(values: list[float], hs: list[float]) -> bool:
    """只看各层应力：增长指数一层比一层大，最后一层 ≥ 0.3"""
    k = growth_slopes(values, hs)
    return len(k) >= 2 and all(b > a for a, b in pairwise(k)) and k[-1] >= SINGULAR_SLOPE


def verdict(items: list[dict]) -> str:
    vs = [i["verdict"] for i in items]
    if FAIL in vs:
        return FAIL
    if UNKNOWN in vs or not vs:
        return UNKNOWN
    return PASS

"""F3 夹紧平衡（ADR-0164 第 3b 节）：在重力、切削力和夹紧力作用下，零件能不能稳住，载荷还能再放大几倍。

刚体、库仑摩擦。定位点与支承点只能推不能拉；夹紧点的法向力等于给定的夹紧力。摩擦锥用内接 8 棱锥代替（偏安全，
最多少算 1 − cos(π/8) ≈ 7.6% 的摩擦）。最大载荷倍数 s*：切削力等外载乘 s 后仍有一组接触力能让零件平衡的最大 s（夹紧力不变），
用线性规划（engine/workholding/lp.py）求。重力是确定的，不放大（Load.scaled = False）。摩擦系数、夹紧力由人或企业给，各带出处；缺了判 unknown，不猜。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from engine.result import FAIL, PASS, UNKNOWN, CheckResult, Finding
from engine.workholding.contacts import Contact, _perp
from engine.workholding.linalg import Vec, add, cross, norm, scale, sub
from engine.workholding.lp import maximize

if TYPE_CHECKING:
    from engine.workholding.clamp_factors import SafetyK

CHECK = "clamping_balance"
G = 9.80665                      # 标准重力加速度 m/s²
EDGES = 8                        # 摩擦锥的内接棱锥棱数
S_CAP = 1e6                      # s* 超过它就当“与大小无关”


@dataclass(frozen=True)
class Friction:
    mu: float | None
    source: str | None = None    # 摩擦系数的出处（手册、实测……）

    def ok(self) -> bool:
        return (self.mu is not None and math.isfinite(self.mu) and 0 <= self.mu < 2
                and bool((self.source or "").strip()))


@dataclass(frozen=True)
class Support:
    """定位点、支承点：只能推（法向力 ≥ 0），切向力在摩擦锥内。max_normal_n：法向力上限（液压支撑的承载力），
    None 为不限（刚性定位件）"""

    contact: Contact
    friction: Friction
    max_normal_n: float | None = None


@dataclass(frozen=True)
class Clamp:
    """夹紧点：法向力等于 force_n（N），切向力在摩擦锥内"""

    contact: Contact
    force_n: float | None
    friction: Friction
    force_source: str | None = None


@dataclass(frozen=True)
class Load:
    name: str
    force: Vec                   # N
    point: Vec                   # mm
    scaled: bool = True          # 求 s* 时是否放大；重力是确定的，不放大


@dataclass(frozen=True)
class LoadCase:
    name: str
    loads: tuple[Load, ...]


def gravity(mass_kg: float, cog: Sequence[float], down: Sequence[float] = (0.0, 0.0, -1.0)) -> Load:
    d = scale(tuple(map(float, down)), 1.0 / norm(tuple(map(float, down))))
    return Load("重力", scale(d, mass_kg * G), tuple(map(float, cog)), scaled=False)


@dataclass
class Clamping:
    result: CheckResult
    s_star: float | None = None                     # 最小的最大载荷倍数（各工况里最小的）
    worst_case: str | None = None
    per_case: dict[str, float | None] = field(default_factory=dict)   # None：夹紧力本身就平衡不了
    required: float | None = None                   # 实际用的要求倍数
    safety: dict | None = None                      # 按手册选的安全系数档（ADR-0222），照存进记录

    @property
    def status(self) -> str:
        return self.result.status


def _edges(k: Contact, mu: float) -> list[Vec]:
    u = _perp(k.normal)
    v = cross(k.normal, u)
    return [add(k.normal, scale(add(scale(u, math.cos(t)), scale(v, math.sin(t))), mu))
            for t in (2 * math.pi * i / EDGES for i in range(EDGES))]


def _wrench(f: Vec, r: Vec, c: Vec, L: float) -> list[float]:
    return [*f, *scale(cross(sub(r, c), f), 1.0 / L)]


def _solve(supports, clamps, case: LoadCase, c: Vec, L: float, fref: float) -> float | None:
    """该工况的 s*；夹紧力本身平衡不了时 None；与大小无关时 math.inf"""
    cols: list[list[float]] = []
    clamp_cols: list[range] = []
    for s in supports:
        for e in _edges(s.contact, s.friction.mu):
            cols.append(_wrench(e, s.contact.point, c, L))
    for cl in clamps:
        start = len(cols)
        for e in _edges(cl.contact, cl.friction.mu):
            cols.append(_wrench(e, cl.contact.point, c, L))
        clamp_cols.append(range(start, len(cols)))
    w, w0 = [0.0] * 6, [0.0] * 6                    # 放大的外载、不放大的外载（重力）
    for ld in case.loads:
        wr = _wrench(scale(ld.force, 1.0 / fref), ld.point, c, L)
        if ld.scaled:
            w = [a + b for a, b in zip(w, wr, strict=True)]
        else:
            w0 = [a + b for a, b in zip(w0, wr, strict=True)]
    n = len(cols)
    capped = [(i, s.max_normal_n) for i, s in enumerate(supports) if s.max_normal_n is not None]
    m = len(capped)
    # 变量：各棱系数（按 fref 归一）、s、s 的松弛量、每个有上限的支承一个松弛量；
    # 约束：6 个平衡方程，每个夹紧点一个，s + 松弛 = S_CAP，有上限的支承法向力 + 松弛 = 上限（每条棱的法向分量都是 1）
    a_eq, b_eq = [], []
    for i in range(6):
        a_eq.append([col[i] for col in cols] + [w[i], 0.0] + [0.0] * m)
        b_eq.append(-w0[i])
    for cl, rng in zip(clamps, clamp_cols, strict=True):
        a_eq.append([1.0 if j in rng else 0.0 for j in range(n)] + [0.0, 0.0] + [0.0] * m)
        b_eq.append(cl.force_n / fref)
    a_eq.append([0.0] * n + [1.0, 1.0] + [0.0] * m)
    b_eq.append(S_CAP)
    for k, (i, cap) in enumerate(capped):
        rng = range(i * EDGES, (i + 1) * EDGES)
        a_eq.append([1.0 if j in rng else 0.0 for j in range(n)] + [0.0, 0.0] + [1.0 if q == k else 0.0 for q in range(m)])
        b_eq.append(cap / fref)
    r = maximize([0.0] * n + [1.0, 0.0] + [0.0] * m, a_eq, b_eq)
    if r.status != "optimal":
        return None
    return math.inf if r.value >= S_CAP * (1 - 1e-9) else r.value


def check_clamping(supports: Sequence[Support], clamps: Sequence[Clamp], cases: Sequence[LoadCase],
                   required_safety: float | None = None, missing: Sequence[str] = (),
                   safety: SafetyK | None = None, stop_below: float | None = None) -> Clamping:
    """F3。stop_below：碰到放大不到这么多倍的工况就停（挑摆法时不够的早点放弃，ADR-0260 S31）；这时 s* 只是上界，仍判不过，不许拿它当结论。required_safety：要求的载荷安全系数（人或企业给）；没给按 s* ≥ 1 判。
    safety：按吴拓手册表 3-1、3-2 选档的 K（ADR-0222），给了就要求 s* ≥ K；与 required_safety 都给时取大的。
    没选全档判 unknown。两样都没给时结果里加第 67 页粗略取值的提示，判法不变。
    missing：调用者已知缺的数据（如切削力的径向力比例），非空就判 unknown"""
    res = CheckResult(CHECK)
    out = Clamping(res, safety=safety.to_dict() if safety is not None else None)
    if required_safety is not None and not (math.isfinite(required_safety) and required_safety >= 1):
        raise ValueError("要求的安全系数要为不小于 1 的有限数")
    for s in supports:
        if s.max_normal_n is not None and not (math.isfinite(s.max_normal_n) and s.max_normal_n >= 0):
            raise ValueError(f"{s.contact.name} 的法向力上限要为不小于 0 的有限数")
    lack = [f"{s.contact.name} 的摩擦系数" for s in supports if not s.friction.ok()]
    lack += [f"{cl.contact.name} 的摩擦系数" for cl in clamps if not cl.friction.ok()]
    lack += [f"{cl.contact.name} 的夹紧力" for cl in clamps
             if cl.force_n is None or not math.isfinite(cl.force_n) or cl.force_n < 0 or not (cl.force_source or "").strip()]
    if safety is not None and safety.missing:
        lack.append(f"安全系数 {'、'.join(safety.missing)} 的选档")
    lack += list(missing)
    if lack:
        res.findings.append(Finding(UNKNOWN, f"数据不全，判不了：缺 {'、'.join(lack)}（要带出处）"))
        return out
    if not cases:
        res.findings.append(Finding(UNKNOWN, "没有载荷工况"))
        return out
    names = [cs.name for cs in cases]
    if len(set(names)) != len(names):
        raise ValueError("载荷工况重名：重名的会互相覆盖，请给每个工况不同的名字")
    for cs in cases:
        for ld in cs.loads:
            if not all(math.isfinite(x) for x in (*ld.force, *ld.point)):
                raise ValueError(f"工况“{cs.name}”的载荷 {ld.name} 不是有限数")
    empty = [cs.name for cs in cases if not any(ld.scaled and norm(ld.force) > 0 for ld in cs.loads)]
    if empty:
        res.findings.append(Finding(UNKNOWN, f"这些工况没有要放大的载荷（切削力等），判不了：{'、'.join(empty)}"))
        return out
    pts = [s.contact.point for s in supports] + [cl.contact.point for cl in clamps]
    if not pts:
        res.findings.append(Finding(FAIL, "没有定位点和夹紧点"))
        return out
    c = scale(tuple(sum(p[i] for p in pts) for i in range(3)), 1.0 / len(pts))
    L = max([norm(sub(p, c)) for p in pts] + [1.0])
    fref = max([cl.force_n for cl in clamps] + [norm(ld.force) for cs in cases for ld in cs.loads] + [1.0])
    for case in cases:
        v = out.per_case[case.name] = _solve(supports, clamps, case, c, L, fref)
        if stop_below is not None and (v is None or v < min(stop_below, max(required_safety or 1.0, safety.value if safety is not None else 1.0))):      # 门槛不许高过要求：停下来的一定是判不过的
            break
    bad = [n for n, v in out.per_case.items() if v is None]
    if bad:
        why = "夹紧力把零件推离定位件，或没有东西顶住它" + (
            "，或液压支撑承载不够" if any(sp.max_normal_n is not None for sp in supports) else "")
        res.findings.append(Finding(FAIL, f"夹紧力本身就平衡不了（{why}）：{'、'.join(bad)}"))
        return out
    worst = min(out.per_case, key=lambda n: out.per_case[n])
    out.s_star, out.worst_case = out.per_case[worst], worst
    need = required_safety if required_safety is not None else 1.0
    if safety is not None:
        need = max(need, safety.value)
    out.required = need
    if math.isinf(out.s_star):
        res.findings.append(Finding(PASS, "各工况的载荷放大 10⁶ 倍仍能平衡：载荷方向被定位件顶住，或比夹紧力小得多"))
    elif out.s_star >= need:
        res.findings.append(Finding(PASS, f"夹得住：最不利的工况“{worst}”载荷还能放大到 {out.s_star:.3g} 倍"
                                          f"（要求不小于 {need:g} 倍）", measured=round(out.s_star, 6)))
    else:
        res.findings.append(Finding(FAIL, f"夹不住：工况“{worst}”载荷只能承受到 {out.s_star:.3g} 倍，要求不小于 {need:g} 倍",
                                    measured=round(out.s_star, 6)))
    if math.isinf(out.s_star):
        return out
    st = res.status                                  # 附注跟主结论同状态，不改结论
    if safety is not None:
        parts = " × ".join(f"{t.factor} {t.value:g}" for t in safety.tiers)
        both = (f"；人给的 {required_safety:g} 与 K 取大的" if required_safety is not None else "")
        draft = "（规则表为草稿）" if safety.draft else ""
        res.findings.append(Finding(st, f"安全系数 K = {parts} = {safety.value:.4g}（{safety.source}）{draft}{both}"))
    elif required_safety is None:
        from engine.workholding.clamp_factors import rough_guide
        res.findings.append(Finding(st, rough_guide()))
    return out


SPAN_SCREEN = 24          # 找最差受力点组合时，先只算中心位置最不利的这么多个工况


def check_clamping_spans(supports: Sequence[Support], clamps: Sequence[Clamp], spans: Sequence[tuple | None], cases: Sequence[LoadCase],
                         required_safety: float | None = None, missing: Sequence[str] = (), safety: SafetyK | None = None,
                         stop_below: float | None = None) -> Clamping:
    """F3，夹紧合力的位置只知道在一段范围里（压板鼻端凸台，ADR-0260 S14）：spans 与 clamps 对应，给半段向量（合力在点 ± 它之间），
    None 表示位置确定。各夹紧点分别取两端的全部组合（夹紧力固定时能放大的倍数对受力点位置是凹的，最差在两端），先在中心位置最不利的
    SPAN_SCREEN 个工况里找最差组合，再对它算全部工况；返回中心、最差组合两者中 s* 小的那个"""
    base = check_clamping(supports, clamps, cases, required_safety, missing, safety, stop_below)
    idx = [k for k, s in enumerate(spans) if s is not None]
    if not idx or base.s_star is None or not base.per_case or stop_below is not None and base.s_star < stop_below:
        return base

    def moved(sg) -> list[Clamp]:
        out = list(clamps)
        for k, g in zip(idx, sg, strict=True):
            c = clamps[k].contact
            out[k] = replace(clamps[k], contact=replace(c, point=tuple(p + g * v for p, v in zip(c.point, spans[k], strict=True))))
        return out
    hard = {n for n, _ in sorted(base.per_case.items(), key=lambda kv: kv[1])[:SPAN_SCREEN]}
    few = [cs for cs in cases if cs.name in hard]
    signs = list(itertools.product((1.0, -1.0), repeat=len(idx))) if len(idx) <= 6 else [tuple([g] * len(idx)) for g in (1.0, -1.0)]
    worst = None
    for sg in signs:
        s = check_clamping(supports, moved(sg), few, required_safety, missing, safety).s_star
        v = -math.inf if s is None else s
        if worst is None or v < worst[0]:
            worst = (v, sg)
    full = check_clamping(supports, moved(worst[1]), cases, required_safety, missing, safety)
    use = full if full.s_star is None or full.s_star < base.s_star else base
    say = "、".join(f"{clamps[k].contact.name} {'前沿' if g > 0 else '后沿'}" for k, g in zip(idx, worst[1], strict=True))
    few_ = "" if len(idx) <= 6 else "（压板多于 6 块，只试了全在前沿、全在后沿两种）"
    low = "平衡不了" if full.s_star is None else f"{full.s_star:.3g} 倍"
    use.result.findings.append(Finding(use.result.status, f"受力点从严取：合力在压板鼻端凸台前沿到后沿之间，全取中心 {base.s_star:.3g} 倍，"
                                                          f"最差的组合（{say}）{low}，按小的判{few_}"))
    return use

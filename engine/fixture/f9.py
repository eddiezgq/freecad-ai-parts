"""F9 受力（弹性接触分力，ADR-0164 第 12 节十一之 1、ADR-0184）。纯函数：不联网、不调用 LLM、不读数据库（材料表由调用者传入）。

把 F3 的接触点换成弹簧（engine/workholding/elastic.py），刚度按 ADR-0184 第 3 节：
- 定位、支承点：零件一边的接触项（平面 Boussinesq、球面 Hertz）串联柱里各件本体（样本刚度；本仓库生成的支承块、垫块受竖直力时按 EA/L，
  外形按实心算，有孔时偏刚）；液压支撑要样本刚度；
- 压紧点：力控，法向力是给定的夹紧力，切向是接触项（串联样本横向刚度）加摩擦。
判法（ADR-0184 第 4、5 节）：给了刚度不确定范围、人声明了零件能当刚体、所有刚度都算得出、角点结论严格时，各点受力对限值定案
（所有角点都不超 pass、都超 fail、否则 unknown）；缺任何一样，只报标称估计值（unknown），不改 F8 的结论。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from engine.result import FAIL, PASS, UNKNOWN, WARN, CheckResult, Finding
from engine.workholding import stiffness as K
from engine.workholding.elastic import Hertz, Spring, envelope
from engine.workholding.locerr import FRACTION

CHECK = "F9 受力"
BAR_KINDS = ("support_block", "spacer")


@dataclass(frozen=True)
class Stiff:
    """元件上 F9 要用的参数（engine.fixture.assemble 从元件 JSON 整理）"""

    material_id: str | None = None
    shape: str | None = None
    diameter: float | None = None
    sphere_r: float | None = None
    k: float | None = None
    k_lat: float | None = None
    includes_contact: bool = False


NO_STIFF = Stiff()


def stiff_of(comp: Mapping) -> Stiff:
    p = comp.get("params", {})

    def v(n):
        x = p.get(n)
        return x.get("value") if isinstance(x, Mapping) else None

    def num(n):
        x = v(n)
        return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0 else None

    return Stiff(v("material_id"), v("contact_shape"), num("contact_diameter_mm"), num("contact_sphere_radius_mm"),
                 num("stiffness_n_per_mm"), num("lateral_stiffness_n_per_mm"), v("stiffness_includes_contact") is True)


@dataclass(frozen=True)
class Member:
    """柱里的一件：种类、外形（长、宽、高 mm）、F9 参数"""

    who: str
    kind: str
    size: tuple[float, float, float]
    stiff: Stiff


def _mat(materials: Mapping[str, Mapping], mid: str | None) -> tuple[float, float] | None:
    m = materials.get(mid) if mid else None
    if not m or m.get("elastic_modulus_mpa") is None or m.get("poisson_ratio") is None:
        return None
    return float(m["elastic_modulus_mpa"]), float(m["poisson_ratio"])


def support_spring(name: str, point, normal, mu: float, members: Sequence[Member], materials: Mapping,
                   part_mat: tuple[float, float] | None) -> tuple[Spring | None, list[str]]:
    """定位、支承点的弹簧；第二个返回值：算不出的项（空表示刚度齐全）。法向刚度都算不出时弹簧为 None（连估计都给不了）。
    μ = 0（无摩擦）时切向不传力，不挂切向弹簧"""
    sp, miss = _support_spring(name, point, normal, mu, members, materials, part_mat)
    if sp is not None and mu <= 0:
        from dataclasses import replace

        sp = replace(sp, k_t=None)
        miss = [x for x in miss if "横向" not in x and "切向" not in x]
    return sp, miss


def _support_spring(name, point, normal, mu, members, materials, part_mat):
    miss: list[str] = []
    top = members[-1]
    bodies: list[float | None] = []
    lats: list[float | None] = []
    vertical = abs(abs(normal[2]) - 1.0) < 1e-9
    for m in members:
        if m.stiff.k is not None:
            bodies.append(m.stiff.k)
        elif m.kind in BAR_KINDS and vertical and _mat(materials, m.stiff.material_id):
            e, _ = _mat(materials, m.stiff.material_id)
            bodies.append(K.bar(e, m.size[0] * m.size[1], m.size[2]))
        else:
            miss.append(f"{m.who} 的本体刚度（没有样本刚度，也不是受竖直力的支承块、垫块）")
            bodies.append(None)
        lats.append(m.stiff.k_lat)
    body = K.series(*[b for b in bodies if b is not None]) if all(b is not None for b in bodies) else None
    lat = K.series(*[x for x in lats if x is not None]) if lats and all(x is not None for x in lats) else None
    if lat is None:
        miss.append("横向本体刚度（样本没给）")
    if top.stiff.includes_contact and top.stiff.k is not None:
        if body is None:
            return None, miss
        return Spring(name, tuple(point), tuple(normal), mu, k_t=lat, k_n=body), miss
    if part_mat is None:
        miss.append("零件材料（夹具记录 part.material_id）")
    if top.stiff.shape == "flat" and top.stiff.diameter and part_mat:
        kc = K.flat_normal(top.stiff.diameter, *part_mat)
        ktc = K.flat_tangential(top.stiff.diameter, *part_mat)
        kn = K.series(kc, body) if body else kc
        kt = K.series(ktc, lat) if lat else ktc
        return Spring(name, tuple(point), tuple(normal), mu, k_t=kt, k_n=kn), miss
    if top.stiff.shape == "spherical" and top.stiff.sphere_r and part_mat and _mat(materials, top.stiff.material_id):
        e2, nu2 = _mat(materials, top.stiff.material_id)
        es = K.e_star(part_mat[0], part_mat[1], e2, nu2)
        gs = K.g_star(part_mat[0], part_mat[1], e2, nu2)
        r = top.stiff.sphere_r
        kt0 = 8.0 * gs * (3.0 * 1.0 * r / (4.0 * es)) ** (1.0 / 3.0)    # 切向按 1 N 的接触半径起步，偏软；只作估计
        miss.append("球面接触的切向刚度随力变，这里只作估计")
        return Spring(name, tuple(point), tuple(normal), mu, k_t=K.series(kt0, lat) if lat else kt0,
                      hertz=Hertz(es, r, body)), miss
    miss.append(f"{top.who} 的接触面（形状、尺寸、材料）")
    return None, miss


def clamp_spring(name: str, point, normal, mu: float, force: float, members: Sequence[Member],
                 part_mat) -> tuple[Spring, list[str]]:
    """力控的压紧点（气缸、液压缸；拧到力矩的螺钉拧紧后其实是锁住件，这里按力控偏保守，见 ADR-0184 局限）。
    切向：接触项（零件一边）串联柱里各件的横向本体刚度"""
    if mu <= 0:
        return Spring(name, tuple(point), tuple(normal), 0.0, clamp_force=force), []
    miss: list[str] = []
    kt = None
    top = members[-1]
    if top.stiff.shape == "flat" and top.stiff.diameter and part_mat:
        kt = K.flat_tangential(top.stiff.diameter, *part_mat)
        lats = [m.stiff.k_lat for m in members]
        if all(x is not None for x in lats):
            kt = K.series(kt, *lats)
        else:
            miss += [f"{m.who} 的横向本体刚度（样本没给）" for m in members if m.stiff.k_lat is None]
    else:
        miss.append(f"{top.who} 的压紧面（形状、尺寸）或零件材料")
    return Spring(name, tuple(point), tuple(normal), mu, k_t=kt, clamp_force=force), miss


def _spread_ok(spread) -> tuple[tuple[float, float] | None, str]:
    if not spread:
        return None, "没给刚度不确定范围（设置 stiffness_spread）"
    lo, hi, src = spread.get("low"), spread.get("high"), spread.get("source")
    if not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (lo, hi)) or not 0 < lo <= 1 <= hi:
        return None, "刚度不确定范围写得不对（要 0 < low ≤ 1 ≤ high 的数）"
    if not (isinstance(src, str) and src.strip()):
        return None, "刚度不确定范围没写出处"
    return (float(lo), float(hi)), ""


def _rigid_ok(rigid) -> str:
    if not (isinstance(rigid, Mapping) and rigid.get("value") is True):
        return "没有人声明零件可以当刚体（设置 rigid_workpiece）"
    if not (isinstance(rigid.get("source"), str) and rigid["source"].strip()):
        return "“零件可以当刚体”的声明没写理由"
    return ""


def judge(springs: Sequence[Spring | None], cases, limits: Mapping[str, Sequence[tuple[str, float]]], missing: Sequence[str],
          spread: Mapping | None, rigid: Mapping | None,
          rigid_bounds: Mapping[str, Mapping[str, tuple[float, float | None]]] | None = None,
          unknown_limits: Sequence[str] = ()) -> CheckResult:
    """limits：{接触名: [(谁, 限值 N)]}。cases：[(工况名, [(力, 点)])]。rigid_bounds：{工况名: {接触名: F8 刚体最小—最大界}}（自检用）；
    unknown_limits：限值本身查不出（工况对不上等）的说明，照实报 unknown"""
    res = CheckResult(CHECK)
    res.findings += [Finding(UNKNOWN, x) for x in unknown_limits]
    if not limits:
        return res
    if any(sp is None for sp in springs):
        res.findings.append(Finding(UNKNOWN, "有接触的法向刚度算不出，弹性分力给不了：" + "；".join(dict.fromkeys(missing))))
        return res
    why: list[str] = []
    if missing:
        why.append("刚度算不全：" + "；".join(dict.fromkeys(missing)))
    rng, bad = _spread_ok(spread)
    if bad:
        why.append(bad)
    bad = _rigid_ok(rigid)
    if bad:
        why.append(bad)
    lo, hi = rng or (1.0, 1.0)
    bounds: dict[str, list[float]] = {}
    rigorous = True
    for cname, loads in cases:
        env = envelope(springs, loads, lo, hi)
        if env.status != "ok":
            res.findings.append(Finding(UNKNOWN, f"工况“{cname}”：{'；'.join(env.notes) or env.status}"))
            rigorous = False
            continue
        rigorous = rigorous and env.rigorous
        if not env.rigorous:
            why += env.notes
        for n in limits:
            b = bounds.setdefault(n, [float("inf"), float("-inf")])
            b[0] = min(b[0], env.lo[n])
            b[1] = max(b[1], env.hi[n])
        for n, rb in ((rigid_bounds or {}).get(cname) or {}).items():   # 自检：每个工况的弹性解落在 F8 刚体界里（ADR-0184 第 4 节）
            if n not in env.lo:
                continue
            a, b = env.lo[n], env.hi[n]
            tol = 1e-6 * max(1.0, abs(b), abs(rb[1] or 0.0))
            if a < rb[0] - tol or (rb[1] is not None and b > rb[1] + tol):
                rigorous = False
                why.append(f"自检不过：工况“{cname}”{n} 的弹性受力 {a:.5g}–{b:.5g} N 超出刚体界")
    decide = not why and rigorous
    note = "" if decide else "（只作估计：" + "；".join(dict.fromkeys(why)) + "）"
    for n, lims in limits.items():
        if n not in bounds:
            continue
        a, b = bounds[n]
        for who, lim in lims:
            span = f"弹性模型下受力 {a:.5g}–{b:.5g} N"
            if decide and b <= lim + 1e-9:
                res.findings.append(Finding(PASS, f"{who}：{span}，不超过限值 {lim:.5g} N", measured=round(b, 3), limit=lim))
            elif decide and a > lim + 1e-9:
                res.findings.append(Finding(FAIL, f"{who}：{span}，都超过限值 {lim:.5g} N", measured=round(a, 3), limit=lim))
            elif decide:
                res.findings.append(Finding(UNKNOWN, f"{who}：{span}，跨过限值 {lim:.5g} N（刚度范围里分法会变）", limit=lim))
            else:
                res.findings.append(Finding(UNKNOWN, f"{who}：{span}，限值 {lim:.5g} N{note}", limit=lim))
    return res


# ---------------------------------------------------------------- 零件变形进 F7 精度预算（ADR-0164 第 12 节十一之 2）
DEFORM_CHECK = "F9 变形"


def deformation_findings(what: str, tol_mm: float, locating_mm: float | None, cutting_mm: float | None,
                         springback_mm: float | None, trust_ok: bool, *, cut_ok: bool | None = None,
                         spring_ok: bool | None = None) -> list[Finding]:
    """一个加工要求（公差 tol_mm）的误差预算：定位误差（F7）+ 切削时让刀 + 夹紧变形松开后的回弹，最坏情况相加，判法同 F7
    （≤ T/3 通过、≤ T 提醒、> T 不通过；缺数据 unknown，缺的按 0 算已超公差判不通过）。
    有限元可信度没过的变形量不用（当作缺）；cut_ok / spring_ok 分别给让刀、回弹的可信度（网格收敛逐量判），不给时都按 trust_ok"""
    if not (tol_mm > 0):
        raise ValueError(f"公差要为正：{tol_mm}")
    ok_c = trust_ok if cut_ok is None else (trust_ok and cut_ok)
    ok_s = trust_ok if spring_ok is None else (trust_ok and spring_ok)
    missing = []
    if locating_mm is None:
        missing.append("定位误差（F7）")
    if cutting_mm is None:
        missing.append("切削让刀（有限元）")
    elif not ok_c:
        missing.append("切削让刀（有限元可信度没过）")
    if springback_mm is None:
        missing.append("夹紧回弹（有限元）")
    elif not ok_s:
        missing.append("夹紧回弹（有限元可信度没过）")
    parts, detail = [], []
    if locating_mm is not None:
        parts.append(abs(locating_mm))
        detail.append(f"定位 {locating_mm:.4g}")
    if cutting_mm is not None and ok_c:
        parts.append(abs(cutting_mm))
        detail.append(f"让刀 {abs(cutting_mm):.4g}")
    if springback_mm is not None and ok_s:
        parts.append(abs(springback_mm))
        detail.append(f"回弹 {abs(springback_mm):.4g}")
    total = sum(parts)
    label = f"{what}（{' + '.join(detail)} mm）" if detail else what
    if not missing:                                                 # 判法同 F7（engine.workholding.locerr.judge），量是合计
        txt = f"{label}：误差合计 {total:.4g} mm，公差 {tol_mm:g} mm，占 {total / tol_mm:.0%}"
        if total <= tol_mm * FRACTION + 1e-12:
            return [Finding(PASS, txt + "（≤ 1/3）", measured=total, limit=tol_mm * FRACTION, unit="mm")]
        if total <= tol_mm + 1e-12:
            return [Finding(WARN, txt + "：超过 1/3，留给加工的余地不够", measured=total, limit=tol_mm * FRACTION, unit="mm")]
        return [Finding(FAIL, txt + "：超过公差本身", measured=total, limit=tol_mm * FRACTION, unit="mm")]
    lack = "；".join(missing)
    if total > tol_mm + 1e-12:
        return [Finding(FAIL, f"{label}：缺的数按 0 算，误差合计已有 {total:.4g} mm，超过公差 {tol_mm:g} mm（缺：{lack}）",
                        measured=total, limit=tol_mm, unit="mm")]
    return [Finding(UNKNOWN, f"{label}：误差合计算不出，缺：{lack}；缺的按 0 算至少 {total:.4g} mm", limit=tol_mm * FRACTION,
                    unit="mm")]

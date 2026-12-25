"""超弹性静力与逐步蠕变的计算流程和核查（细则-F14 决定 1–3，ADR-0308）。求解在 solve.solve_bodies，材料公式在 hyper。"""

from __future__ import annotations

import copy
import itertools

import numpy as np

from analysis.fea import contact_diag as CD
from analysis.fea import hyper as HY
from analysis.fea import trust

COARSE = 1.4                    # 网格核查：另用 1.4 倍粗的网格算一遍
TOL_BULK = 0.05                 # 体积模量减半，反力 / 位移变化的上限
TOL_STEP = 0.05                 # 蠕变步长减半，变形 / 应力变化的上限
CREEP_POINTS = 41               # 蠕变曲线的输出时刻数


def coarser(inner: dict, f: float) -> dict:
    out = copy.deepcopy(inner)
    m = dict(out.get("mesh") or {})
    if m.get("size_mm"):
        m["size_mm"] = m["size_mm"] * f
    else:
        out["probe_scale"] = f
    out["mesh"] = m
    out.pop("keep_dir", None)
    return out


def _force(st: dict) -> float:
    """支承反力里最大的一个（强制位移加载时，这就是压缩力）"""
    return max((float(np.linalg.norm(r["force_n"])) for r in st.get("support_reactions") or [] if r.get("force_n") is not None), default=0.0)


def _rel(a: float, b: float) -> float:
    return abs(a - b) / max(abs(b), 1e-12)


def _size_item(fine: dict, coarse: dict | None, tol: float, why: str = "") -> list[dict]:
    if coarse is None:
        return [trust.item("网格收敛", trust.UNKNOWN, why or "没有做网格核查（checks.convergence = false）", "打开网格核查后重算")]
    out = []
    for name, a, b in (("最大位移", coarse["u_max_mm"], fine["u_max_mm"]), ("支承反力", _force(coarse), _force(fine))):
        d = _rel(a, b)
        out.append(trust.item(f"网格收敛（{name}）", trust.PASS if d <= tol else trust.UNKNOWN,
                              f"和粗 {COARSE:g} 倍的网格相差 {d:.2%}（{'≤' if d <= tol else '大于'} {tol:.0%}）",
                              "" if d <= tol else "把网格尺寸调小后重算", values=[a, b], change_ratio=d))
    return out


def _complete_item(st: dict) -> dict | None:
    nl = st.get("nonlinear")
    if not nl:
        return None
    if nl["completed"]:
        return trust.item("载荷加完", trust.PASS, "全部载荷都加上了", load_fraction_reached=1.0)
    return trust.item("载荷加完", trust.FAIL, "只加到 {:.1%} 的载荷就算不下去了：单元变形太大，或材料在这个应变下失稳".format(nl["load_fraction_reached"]),
                      "把网格调细或调均匀；先用小一些的载荷算，看最大伸长比有没有超出材料的稳定范围", load_fraction_reached=nl["load_fraction_reached"])


def rubber_items(h: dict, lam: np.ndarray, row: dict) -> list[dict]:
    """一种超弹性材料：稳定性、试验数据覆盖没覆盖、许用伸长比"""
    items = []
    iso = lam / np.cbrt(lam.prod(axis=1))[:, None]                 # 去掉体积变化再判受力方式
    ok = HY.stable(h, iso[:, 0], iso[:, 1])
    if ok.all():
        items.append(trust.item("材料稳定性", trust.PASS, f"{h['name']}：算到的应变范围内材料曲线稳定（应力随应变增加）"))
    else:
        bad = iso[~ok]
        items.append(trust.item("材料稳定性", trust.UNKNOWN,
                                f"{h['name']}：伸长比到 {bad[:, 0].min():.3g} 时材料曲线已经失稳（应变增加、应力反而下降），这是拟合造成的，不是真实材料的性质",
                                "补试验数据（最好有等双轴或压缩）重新拟合，或换一种模型"))
    e = np.log(iso)
    if h.get("test_data"):
        big = e[:, 0] >= HY.STRAIN_SHARE * e[:, 0].max()
        kinds = HY.kind(e[:, 0], e[:, 1])
        cov = HY.covered(h)
        names = {0: "单轴", 1: "平面拉伸（纯剪）", 2: "双轴（或受压）"}
        n = int(big.sum())
        lack = [k for k in range(3) if not cov[k] and int((big & (kinds == k)).sum()) > 0.05 * n]
        over = [(k, float(np.exp(e[kinds == k, 0].max())), float(np.exp(cov[k]))) for k in range(3)
                if cov[k] and (kinds == k).any() and e[kinds == k, 0].max() > cov[k] * 1.001]
        if lack:
            items.append(trust.item("试验数据范围", trust.UNKNOWN,
                                    f"{h['name']}：变形大的地方有{'、'.join(names[k] for k in lack)}受力，没有这种受力方式的试验数据，结果没有依据",
                                    "补这种受力方式的试验数据再拟合"))
        elif over:
            k, got, lim = max(over, key=lambda x: x[1] / x[2])
            items.append(trust.item("试验数据范围", trust.UNKNOWN,
                                    f"{h['name']}：{names[k]}受力处的伸长比到了 {got:.3g}，试验数据只到 {lim:.3g}，超出的部分是外推",
                                    "补更大变形的试验数据，或减小变形"))
        else:
            items.append(trust.item("试验数据范围", trust.PASS, f"{h['name']}：算到的应变都在试验数据范围内"))
    elif h.get("stretch_range"):
        lo, hi = sorted(h["stretch_range"])
        inside = float(iso[:, 0].max()) <= hi * 1.001 and float(iso[:, 2].min()) >= lo * 0.999
        items.append(trust.item("材料适用范围", trust.PASS if inside else trust.UNKNOWN,
                                f"{h['name']}：主伸长比 {iso[:, 2].min():.3g}～{iso[:, 0].max():.3g}，" +
                                (f"在给定的适用范围 {lo:g}～{hi:g} 内" if inside else f"超出给定的适用范围 {lo:g}～{hi:g}"),
                                "" if inside else "换适用范围更大的参数，或减小变形"))
    else:
        items.append(trust.item("材料适用范围", trust.UNKNOWN, f"{h['name']}：没有给试验数据，也没有给参数适用的伸长比范围，没法判断是否外推",
                                "填参数适用的伸长比范围，或附上试验数据"))
    if h.get("allowable_stretch"):
        a = float(h["allowable_stretch"])
        good = row["stretch_max"] <= a
        items.append(trust.item("许用伸长比", trust.PASS if good else trust.FAIL,
                                f"{h['name']}：最大伸长比 {row['stretch_max']:.3g}，{'不超过' if good else '超过'}许用值 {a:g}",
                                "" if good else "减小变形，或换许用伸长比更大的材料"))
    return items


def _contact_items(cs: dict, ccx: str) -> list[dict]:
    from analysis.fea.study import contact_selftest

    return [x for x in (CD.ccx_item(contact_selftest(ccx), True), CD.action_reaction_item(cs.get("pairs") or []),
                        CD.penetration_item(cs.get("pairs") or [], bool(cs.get("penalty_raised"))),
                        CD.stab_item((cs.get("stabilized") or {}).get("share"), (cs.get("stabilized") or {}).get("bodies") or [])) if x]


def run_hyper(inner: dict, ccx: str, checks: dict) -> tuple[dict, dict, dict]:
    """超弹性静力：正式网格算一遍；粗网格算一遍看网格够不够；体积模量不是给定值时，粗网格上减半再算一遍看它要不要紧"""
    from analysis.fea import solve

    tol, btol = float(checks.get("tolerance_ratio", 0.05)), float(checks.get("balance_tolerance_ratio", 1e-3))
    inner = {**inner, "nlgeom": True, "strength_optional": True}
    solve.stage("静力（超弹性）")
    stats, surface, aux = solve.solve_bodies(inner["bodies"], inner, ccx)
    lam = aux.pop("stretch", {}) or {}
    aux.pop("error_parts", None)
    stats["_aux"] = aux
    items = [x for x in (trust.balance(stats["balance"], btol), trust.mesh_quality(stats["mesh_quality"]), _complete_item(stats)) if x]
    notes, coarse, why = [], None, ""
    if checks.get("convergence", True):
        lv = coarser(inner, COARSE)
        try:
            solve.stage(f"网格核查：粗 {COARSE:g} 倍的网格")
            coarse = solve.solve_bodies(lv["bodies"], lv, ccx)[0]
        except (RuntimeError, ValueError) as e:
            why = f"粗 {COARSE:g} 倍的网格没有算成（{e}），没法比较"
        if coarse is not None and not (coarse.get("nonlinear") or {}).get("completed", True):
            coarse, why = None, f"粗 {COARSE:g} 倍的网格没有把载荷加完，没法比较"
    items += _size_item(stats, coarse, tol, why)
    guess = [r for r in stats.get("rubber") or [] if r["bulk_origin"] != "given"]
    if guess:
        txt = "；".join(f"{r['id']} 取 {r['bulk_modulus_mpa']:.4g} MPa（剪切模量的 {r['bulk_modulus_mpa'] / r['shear_modulus_mpa']:.3g} 倍"
                       + ("，填的值更大，四面体网格算不准，按这个上限算" if r["bulk_origin"] == "capped" else "，没有填，按缺省取") + "）" for r in guess)
        notes.append("体积模量：" + txt)
        base = coarse
        try:
            lv = {**coarser(inner, COARSE if coarse is not None else 1.0), "bulk_scale": 0.5}
            solve.stage("体积模量减半再算一遍")
            half = solve.solve_bodies(lv["bodies"], lv, ccx)[0]
            base = base or stats
            d = max(_rel(half["u_max_mm"], base["u_max_mm"]), _rel(_force(half), _force(base)))
            good = d <= TOL_BULK and (half.get("nonlinear") or {}).get("completed", True)
            items.append(trust.item("体积模量的影响", trust.PASS if good else trust.UNKNOWN,
                                    f"体积模量减半，位移和反力最多变 {d:.2%}" + ("，取值不要紧" if good else f"，超过 {TOL_BULK:.0%}：结果取决于体积模量"),
                                    "" if good else "填材料实测的体积模量，并改用六面体网格（薄而粘牢的橡胶件尤其要）", change_ratio=d))
        except (RuntimeError, ValueError) as e:
            items.append(trust.item("体积模量的影响", trust.UNKNOWN, f"体积模量减半后没有算成（{e}）", "填材料实测的体积模量后重算"))
    if any(r["element"] == "tet" for r in stats.get("rubber") or []):
        notes.append("橡胶用的是四面体网格：反力、变形可信，内部的静水压力会振荡，不要逐点读主应力；要看内部应力请用六面体网格")
    rows = {r["id"]: r for r in stats.get("rubber") or []}
    for b in inner["bodies"]:
        if b["id"] in rows and b["id"] in lam:
            items += rubber_items(b["material"]["hyper"], lam[b["id"]], rows[b["id"]])
    if stats.get("contact"):
        items += _contact_items(stats["contact"], ccx)
        notes += stats["contact"].get("notes") or []
    notes.append("橡胶按各向同性、与温度和加载快慢无关算；没有计入应力软化（Mullins）、应力松弛、压缩永久变形")
    tr = {"verdict": trust.verdict(items), "items": items, "notes": notes, "checked_at": None,
          "levels": [{"mesh_size_mm": x["mesh_size_mm"], "local_h_mm": x["vm_max_local_h_mm"], "elements": x["elements"],
                      "vm_checked_mpa": x["vm_max_mpa"], "vm_max_mpa": x["vm_max_mpa"], "u_max_mm": x["u_max_mm"]}
                     for x in ([coarse] if coarse else []) + [stats]]}
    return stats, surface, tr


def creep_plan(st: dict, halve: bool = False, bolts: bool = False) -> dict:
    """蠕变步的时间设置：输出时刻按对数排（开头变化快）。
    有螺栓时（细则-F15 决定 5）带着接触算，一步要好几秒，误差限放宽一些：标准题里夹紧力末值偏高 1.1 %（上限取 1/50 时 2 %、中途 4.6 %）"""
    T = float(st["duration_h"])
    if bolts:
        dt = min(float(st.get("max_increment_h") or T / 100), T)
        f = 0.5 if halve else 1.0
        return {"duration_h": T, "dt_max": dt * f, "dt_first": T * 5e-5 * f, "cetol": 5e-5 * f,
                "times_h": sorted({float(f"{x:.6g}") for x in [*np.geomspace(T * 1e-3, T, 20), T]})}
    dt = float(st.get("max_increment_h") or T / 100)
    f = 0.5 if halve else 1.0
    return {"duration_h": T, "dt_max": min(dt, T) * f, "dt_first": T * 1e-5 * f, "cetol": 1e-5 * (0.25 if halve else 1.0),
            "times_h": sorted({float(f"{x:.6g}") for x in [*np.geomspace(T * 1e-4, T, CREEP_POINTS - 1), T]})}


def run_creep(inner: dict, ccx: str, st: dict, checks: dict) -> tuple[dict, dict, dict]:
    from analysis.fea import scale, solve

    tol, btol = float(checks.get("tolerance_ratio", 0.05)), float(checks.get("balance_tolerance_ratio", 1e-3))
    inner = {**inner, "nlgeom": bool(st.get("large_deformation")), "strength_optional": True}
    lin = copy.deepcopy(inner)
    lin.pop("keep_dir", None)
    solve.stage("蠕变：先算加载瞬间")
    e0 = solve.solve_bodies(lin["bodies"], lin, ccx)[0]
    bolted = bool(inner.get("bolts") or inner.get("links"))
    plan = creep_plan(st, bolts=bolted)
    n = plan["duration_h"] / plan["dt_max"] * 2                       # 至少这么多步；应力重新分布时 CalculiX 会取得更小
    try:
        scale.confirm({"seconds": round((e0.get("solve_seconds") or 0) * n * 1.5, 1), "nodes": e0["nodes"], "mb": None, "nonlinear": True},
                      "逐步蠕变", scale.LEVELS_ASK_SECONDS)
    except scale.Declined as e:
        raise solve.Cancelled(str(e)) from None
    solve.stage("蠕变：按时间计算")
    stats, surface, aux = solve.solve_bodies(inner["bodies"], {**inner, "creep": plan}, ccx)
    for k in ("stretch", "error_parts"):
        aux.pop(k, None)
    items = [trust.balance(stats["balance"], btol), trust.mesh_quality(stats["mesh_quality"])]
    notes = []
    hist = stats["creep_history"]
    if st.get("increment_check", True):
        solve.stage("蠕变：步长减半再算一遍")
        try:
            hv = {**inner, "creep": creep_plan(st, halve=True, bolts=bolted)}
            hv.pop("keep_dir", None)
            sh = solve.solve_bodies(inner["bodies"], hv, ccx)[0]
            half = sh["creep_history"]
            d = max(_rel(hist[k][-1], half[k][-1]) for k in ("u_max_mm", "vm_max_mpa", "creep_strain_max"))
            fine = {b["id"]: b["force_n"][-1] for b in sh.get("bolt_history") or []}
            for b in stats.get("bolt_history") or []:
                b["force_end_fine_n"] = fine[b["id"]]
                d = max(d, _rel(b["force_n"][-1], fine[b["id"]]))
            stats["increment_check"] = {"change_ratio": round(d, 6), "tolerance_ratio": TOL_STEP}
            items.append(trust.item("时间步长", trust.PASS if d <= TOL_STEP else trust.UNKNOWN,
                                    f"步长减半，变形、应力{'、螺栓拉力' if bolted else ''}最多变 {d:.2%}（{'≤' if d <= TOL_STEP else '大于'} {TOL_STEP:.0%}）",
                                    "" if d <= TOL_STEP else "把时间步长上限调小后重算", change_ratio=d))
        except RuntimeError as e:
            items.append(trust.item("时间步长", trust.UNKNOWN, f"步长减半没有算成（{e}）", "把时间步长上限调小后重算"))
    else:
        items.append(trust.item("时间步长", trust.UNKNOWN, "没有做步长减半核查", "打开步长核查后重算"))
    coarse, why = None, ""
    if checks.get("convergence", True):
        try:
            solve.stage(f"网格核查：粗 {COARSE:g} 倍的网格")
            lv = coarser(inner, COARSE)
            coarse = solve.solve_bodies(lv["bodies"], {**lv, "creep": plan}, ccx)[0]
        except (RuntimeError, ValueError) as e:
            why = f"粗 {COARSE:g} 倍的网格没有算成（{e}），没法比较"
    items += _size_item(stats, coarse, tol, why)
    if stats.get("contact"):
        items += _contact_items(stats["contact"], ccx)
        notes += stats["contact"].get("notes") or []
    cb = [b for b in stats.get("bolts") or [] if b.get("kind") == "connector"]
    if cb:                                                             # 到寿命时还压不压得住、强度够不够
        from analysis.fea import bolts as BT

        items += BT.items(cb)
    for b in stats.get("bolt_history") or []:
        a, z = b["force_n"][0], b["force_n"][-1]
        b["remaining_ratio"] = round(z / a, 6) if a else None
        notes.append(f"螺栓 {b['id']}：拉力从 {a:.4g} N 降到 {z:.4g} N（剩 {z / a:.0%}）" if a else f"螺栓 {b['id']} 没有拉力")
    if bolted:
        notes.append("预紧力松弛只算了材料蠕变：螺纹和垫片表面压陷、温度变化、振动松脱没有计入；时间步越粗，剩余夹紧力算得越偏大")
    per = {b["id"]: b["vm_max_mpa"] for b in stats.get("bodies") or []}
    for b in inner["bodies"]:
        c = b.get("creep")
        if not c:
            notes.append(f"实体 {b['id']} 没有给蠕变参数，按不蠕变算")
            continue
        hi = max(per.get(b["id"], max(hist["vm_max_mpa"])), max(hist["vm_max_mpa"]) if len(inner["bodies"]) == 1 else 0.0)
        over = []
        if hi > c["max_stress_mpa"] * 1.001:
            over.append(f"最大应力 {hi:.4g} MPa 超过试验的最大应力 {c['max_stress_mpa']:g} MPa")
        if plan["duration_h"] > c["max_time_h"] * 1.001:
            over.append(f"计算时间 {plan['duration_h']:g} h 超过试验的最长时间 {c['max_time_h']:g} h")
        items.append(trust.item("蠕变数据范围", trust.UNKNOWN if over else trust.PASS,
                                f"实体 {b['id']}：" + ("；".join(over) + "，这是外推" if over else "应力、时间都在试验数据范围内"),
                                "补更高应力或更长时间的蠕变试验数据" if over else ""))
        notes.append(f"实体 {b['id']} 的蠕变参数对应 {c['temperature_c']:g} ℃，出处：{c['source']}；工作温度不同就不能用")
    notes.append("只算了变形和应力随时间的变化；蠕变断裂寿命没有算")
    tr = {"verdict": trust.verdict(items), "items": items, "notes": notes, "checked_at": None,
          "levels": [{"mesh_size_mm": x["mesh_size_mm"], "local_h_mm": x["vm_max_local_h_mm"], "elements": x["elements"],
                      "vm_checked_mpa": x["vm_max_mpa"], "vm_max_mpa": x["vm_max_mpa"], "u_max_mm": x["u_max_mm"]}
                     for x in ([coarse] if coarse else []) + [stats]]}
    stats.update(duration_h=plan["duration_h"], max_increment_h=plan["dt_max"], u_initial_mm=e0["u_max_mm"], vm_initial_mpa=e0["vm_max_mpa"])
    for k in ("safety_factor", "strength_mpa", "strength_kind", "safety_body"):
        stats.pop(k, None)
    for b in stats.get("bodies") or []:
        b.pop("safety_factor", None)
    stats["safety_factor_withheld"] = "蠕变计算不给“屈服强度 / 最大应力”的安全系数：看变形随时间的曲线"
    return stats, surface, tr


def fit_creep(curves: list[dict], law: str) -> dict:
    """蠕变曲线 → A、n、m（ε = A·σⁿ·t^(m+1) / (m+1)，取对数后线性最小二乘）。时间用 h、应力用 MPa"""
    rows = [(float(c["stress_mpa"]), float(p["time_h"]), float(p["creep_strain"])) for c in curves for p in c["points"] if p["creep_strain"] > 0]
    if len({r[0] for r in rows}) < 2:
        raise ValueError("至少要两个不同应力的蠕变曲线，才能定出应力指数 n")
    if len(rows) < 4:
        raise ValueError("蠕变曲线的点太少（应变大于 0 的至少 4 个）")
    s, t, e = (np.array(x) for x in zip(*rows))
    if law == "norton":
        A = np.stack([np.ones(len(s)), np.log(s)], axis=1)
        c = np.linalg.lstsq(A, np.log(e) - np.log(t), rcond=None)[0]
        a, n, m = float(np.exp(c[0])), float(c[1]), 0.0
    else:
        A = np.stack([np.ones(len(s)), np.log(s), np.log(t)], axis=1)
        c = np.linalg.lstsq(A, np.log(e), rcond=None)[0]
        n, m = float(c[1]), float(c[2]) - 1
        a = float(np.exp(c[0])) * (m + 1)
        if not -1 < m <= 1e-6:
            raise ValueError(f"拟合出的时间指数 m = {m:.3g} 不在 −1～0：曲线不是减速蠕变，改用 Norton 或检查数据")
        m = min(m, 0.0)
    if n <= 0:
        raise ValueError(f"拟合出的应力指数 n = {n:.3g} 不大于 0：检查数据")
    err = float(np.sqrt(np.mean((a * s ** n * t ** (m + 1) / (m + 1) / e - 1) ** 2)))
    return {"law": law, "a": a, "n": n, **({"m": m} if law != "norton" else {}), "error": round(err, 6),
            "max_stress_mpa": float(s.max()), "max_time_h": float(t.max())}


def isochronous(mat: dict, iso: dict) -> tuple[dict, list | None]:
    """长期模量法：等时曲线 → (换了模量的材料, 塑性表)。多点曲线按“单调加载时和弹塑性一样”写成弹性 + 硬化"""
    pts = [(float(p["strain"]), float(p["stress_mpa"])) for p in iso["points"]]
    if any(b[0] <= a[0] or b[1] <= a[1] for a, b in itertools.pairwise(pts)):
        raise ValueError("等时应力—应变曲线：应变、应力都要递增")
    e = pts[0][1] / pts[0][0]
    if any(x[1] / x[0] > e * (1 + 1e-9) for x in pts):
        raise ValueError("等时应力—应变曲线：割线模量不能随应变增大（第一个点的割线模量当作起始模量）")
    m = {k: v for k, v in mat.items() if k not in ("yield_strength_mpa", "ultimate_strength_mpa", "temperature_table")}
    m.update(elastic_modulus_mpa=e, long_term=True)
    if len(pts) == 1:
        return m, None
    return m, [(sg, ep - sg / e if i else 0.0) for i, (ep, sg) in enumerate(pts)]


def isochronous_items(b: dict, vm: float) -> list[dict]:
    iso = b["isochronous"]
    last = float(iso["points"][-1]["stress_mpa"])
    over = []
    if float(iso["design_life_h"]) > float(iso["life_h"]) * 1.001:
        over.append(f"设计寿命 {iso['design_life_h']:g} h 超过曲线对应的 {iso['life_h']:g} h")
    if vm >= last * (1.001 if len(iso["points"]) == 1 else 0.999):      # 多点曲线：应力到了最后一点就被截平，不会再往上
        over.append(f"最大应力 {vm:.4g} MPa 到了曲线的最后一点 {last:g} MPa")
    return [trust.item("长期曲线范围", trust.UNKNOWN if over else trust.PASS,
                       f"实体 {b['id']}：" + ("；".join(over) + "，这是外推" if over else "应力、寿命都在曲线范围内"),
                       "换受力时间更长、应力更高的等时曲线" if over else "")]

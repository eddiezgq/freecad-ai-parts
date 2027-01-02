"""快速出方案（ADR-0256 T3）：零件几何 → 识别 → 装夹码 → 自动写装夹 → 拼装、校核。没有工序数据，加工面不知道。

    python -m tools.fixture_m1.auto_plan [<零件几何.json> …]     （不给就跑 examples/fixtures/parts 全部和两个机壳件）

每个零件写 examples/fixtures/auto/<零件>_auto.json（装夹码、自动写的装夹、两套库的结论、各步用时），
另写 summary.json（总表）。只用公开库真实件和测试元件，同 M1。
"""

from __future__ import annotations

import contextlib
import functools
import json
import math
import re
import sys
import time
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.fixture import autoplan as AP
from engine.fixture import clampcode as C
from engine.fixture import family as F
from engine.fixture import matrices as M
from engine.fixture import realpart as R
from engine.fixture import scheme as S
from engine.fixture import topology as T
from tools.fixture_m1 import board as BD
from tools.fixture_m1 import drilled as DR
from tools.fixture_m1 import run_job as J
from tools.fixture_m1 import small_bricks as SB

OUT = ROOT / "examples" / "fixtures" / "auto"
HOUSINGS = ["examples/fixtures/m1/wqls_l_geometry.json", "examples/fixtures/m1/wqls_u_geometry.json"]

SERIES = True                    # 压板先从系列里挑，挑不到再按需求定做（ADR-0260 S16）


@contextlib.contextmanager
def straps(kind):
    """换一种挑压板的办法：False 全部按需求定做（系列的夹不住时），一组外形编号则只许用这几种（改旧方案时先用旧方案有的）（ADR-0260 S16）"""
    global SERIES
    old, SERIES = SERIES, kind
    try:
        yield
    finally:
        SERIES = old


def corpus() -> list[str]:
    idx = json.loads((ROOT / "examples/fixtures/parts/index.json").read_text(encoding="utf-8"))
    return HOUSINGS + [p["geometry"] for p in idx["parts"]]


def settings() -> dict:
    return json.loads((OUT / "settings.json").read_text(encoding="utf-8"))


ILL = ROOT / "schema" / "rules" / "illustrative-cutting.json"


def ae_of(t: dict, width: float | None) -> tuple[float, str]:
    """示意切宽（ADR-0260 S2a 表第 3 版）：min(刀径, 载荷面宽)；面宽不知道就取刀径（偏安全）。返回 (切宽, 来历)"""
    d, a = t["params"]["d_mm"]["value"], t["params"]["ae"]
    if width is not None and not (math.isfinite(width) and width >= 1e-3):
        width = None                                      # 外轮廓退化量出的面宽不可信：按不知道处理（审查意见）
    if a["value"] == "min_d_face_width" and width is not None and width < d:
        return round(width, 3), f"切宽取载荷面宽 {width:.4g} mm（比刀径 {d:g} 窄；{a['source']}）"
    why = "面宽不知道，取刀径（偏安全）" if a["value"] == "min_d_face_width" and width is None else a["source"]
    return d, f"切宽取刀径 {d:g} mm（{why}）"


def load_table(small: bool = False) -> dict:
    """示意切削载荷表；small：小件档（ADR-0260 S9），刀具和切削用量换成 small_part 的，其余照旧"""
    t = json.loads(ILL.read_text(encoding="utf-8"))
    if small:
        t["params"] = {**t["params"], **t["small_part"]["params"]}
    return t


NO_PINS = False                  # 先用现成的（ADR-0260 S30）：不要照零件孔做销、照外形做托板的摆法


@contextlib.contextmanager
def no_pins():
    """这一段里，“压在厚实处”只试靠定位柱的摆法，不做销、不做托板"""
    global NO_PINS
    old, NO_PINS = NO_PINS, True
    try:
        yield
    finally:
        NO_PINS = old


FIRM = None                      # 送件时给的 crush.Firm：直接模板挑摆法时连压不压得坏一起看（ADR-0260 S24）；不给就只看夹得住
GIVEN: dict = {}      # 送件人给的：{"machined_face": 面序号, "cutting_force_n": 主切削力, "raw_base": 底面是毛坯}（ADR-0260 S17、S20）；不给就全按示意


@contextlib.contextmanager
def given(**kw):
    """这一段里用送件人给的加工面、切削力"""
    old = dict(GIVEN)
    GIVEN.clear()
    GIVEN.update({k: v for k, v in kw.items() if v is not None})
    try:
        yield
    finally:
        GIVEN.clear()
        GIVEN.update(old)


def _force(c):
    """主切削力换成送件人给的；径向、轴向力仍按示意比例"""
    f = GIVEN.get("cutting_force_n")
    if f is None:
        return c
    if c.cutting is not None:
        c = replace(c, cutting=replace(c.cutting, fc_n=float(f)))
    if c.cuts:
        c = replace(c, cuts=tuple(replace(x, fc_n=float(f)) for x in c.cuts))
    return replace(c, illustrative=(*c.illustrative, ("夹得住", f"主切削力 {f:g} N 是送件人给的；径向、轴向力和它的比、摩擦、拧紧力矩、安全系数仍是示意值")))


def illustrative(part: str, mode: str, load_faces: list[int], width: float | None = None, small: bool = False):
    """示意切削载荷（ADR-0260 S2a）：按规则表拼成作业文件的 conditions，交给 run_job.conditions 算 Kienzle 主切削力，
    再把刀心放到示意载荷面上（一面两销走按工步的 cuts、3-2-1 走 cutting.faces）。width：载荷面宽（切宽上限）。
    small：用小件档（ADR-0260 S9）。返回 (设置, 工况, 记录)"""
    t = load_table(small)
    p = t["params"]
    ae, ae_src = ae_of(t, width)
    mat = t["material"]["parts"].get(part, t["material"]["default"])
    num = lambda d, v=None: {"value": d["value"] if v is None else v, "tier": d["tier"], "source": d["source"]}
    cut = {"kienzle": {"value": mat["kienzle"], "tier": mat["tier"], "source": mat["source"]},
           "d_mm": num(p["d_mm"]), "teeth": num(p["teeth"]),
           "feed_per_rev_mm": {"value": round(p["fz_mm"]["value"] * p["teeth"]["value"], 9), "tier": p["fz_mm"]["tier"],
                               "source": f"每齿进给 {p['fz_mm']['value']:g} × 齿数 {p['teeth']['value']:g}（{p['fz_mm']['source']}）"},
           "ap_mm": num(p["ap_mm"]), "ae_mm": {"value": ae, "tier": p["ae"]["tier"], "source": ae_src}, "kappa_deg": num(p["kappa_deg"]),
           "radial_ratio": num(p["radial_ratio"]), "axial_ratio": num(p["axial_ratio"])}
    sf = dict(t["safety_factor"]["value"])
    sf["K2"] = {"row": sf["K2"]["row"], **mat["k2"]}
    cond = {"safety_factor": {"value": sf, "tier": t["safety_factor"]["tier"], "source": t["safety_factor"]["source"]},
            "friction_by_rule": t["friction_by_rule"],
            "tightening_torque_nm": {"value": {"*": t["tightening"]["value"]}, "tier": t["tightening"]["tier"],
                                     "source": t["tightening"]["source"]},
            "thread_friction": {"value": "family", "tier": "出处", "source": "族表 side_clamp_screw 的 set_screw_push 输入 μG（B 级上端，带出处）"}}
    if mode == "plane+2holes":
        cond["cuts"] = [{"name": "示意粗铣", "kind": "mill", "features": ["load"], **cut}]
    else:
        cond["cutting"] = cut
    st, c = J.conditions({"conditions": cond})
    c = replace(c, illustrative=(*c.illustrative, ("夹得住", ae_src)))   # 切宽来历（取面宽还是刀径）跟示意值列在一起（审查意见）
    if t["safety_factor"]["tier"] == "示意值":           # 安全系数档是假定的：和切削用量一样列在结论旁边（审查意见）
        txt = f"安全系数档 {json.dumps(sf, ensure_ascii=False)}（{t['safety_factor']['source']}）"
        c = replace(c, illustrative=(*c.illustrative, ("夹得住", txt)))
    if c.cutting is not None:
        c = replace(c, cutting=replace(c.cutting, faces=tuple(load_faces)))
    c = _force(c)
    rec = {"table": "schema/rules/illustrative-cutting.json", "operation": t["operation"]["text"], "material": mat,
           "verdict": t["verdict"], "conditions": cond}
    if small:
        rec["tier"] = f"小件档：外形最长边不超过 {t['small_part']['max_length_mm']['value']:g} mm（ADR-0260 S9）"
    return st, c, rec


MAX_CLAMPS = 6        # 自动加压紧点的上限（ADR-0260 S5 第七步）
HOPE = 2.0            # 估算加点能不能够着时，比按比例多放宽的倍数（点位重分有时比按比例好，机壳下件 2→6 点 s* 涨了 5 倍）
CLAMP_BUDGET_S = 600  # 自动加点重拼的总时间上限（秒，墙上时间）。原来 40：机器一忙，SCARA 大臂 6 块压板那档就没试，白搜 40 分钟；语料里没有零件碰到过（ADR-0260 S18）。整件另有总时限管着


def _other_fails(res) -> set:
    """F3 以外不通过的发现：加点后多出新的（例如定位板和新压紧件相碰）的一档不要"""
    return {f.message for it in res.items.values() for f in it.findings if f.status == "fail" and not f.message.startswith("F3")}


def _s_star(res) -> float | None:
    f3 = res.checks.get("F3")
    if f3 is None:
        return None
    return next((f.measured for f in f3.findings if f.measured is not None), None)


def _f3_pass(res) -> bool:
    return res.checks.get("F3") is not None and res.checks["F3"].status == "pass"


def more_clamps(res, rounds: list, rerun):
    """力不够自动加压紧点（ADR-0260 S5 第七步）：F3 不通过、反算说要放大时，依次试 4、6 点里比当前多的（成对加），
    每档重拼重算，F3 通过就停、用这一档；都不通过留 s* 最大的一档；加点后 F3 以外出现新的不通过发现的一档不用；
    按比例估算放宽 HOPE 倍还够不着的档不试；总时间超过 CLAMP_BUDGET_S 不再开新的一档。
    rounds 记 (点数, s* 或 None, 说明)。点数多了压点按面积重分、位置会变，s* 不一定变大，所以逐档试、留最好的"""
    n0 = rounds[0][0]
    a = res.force_gap
    if a is None or n0 is None or n0 >= MAX_CLAMPS:
        return res
    tries = [k for k in (4, MAX_CLAMPS) if k > n0]       # 成对加（两边对称压）；试过 ⌈n·x⌉ 取奇数点，压点偏一边反而更差
    best, best_s, best_n = res, _s_star(res), n0
    need = a * best_s if best_s else None                 # 要求的安全系数 K（反算 a = K / s*）
    base_bad = _other_fails(res)
    t0 = time.perf_counter()
    for m in tries:
        if need and best_s and best_s * m / best_n * HOPE < need:
            rounds.append((m, None, f"没试：按比例估算 {best_s * m / best_n:.3g}，放宽 {HOPE:g} 倍也不到 {need:.3g}"))
            continue
        if time.perf_counter() - t0 > CLAMP_BUDGET_S:
            rounds.append((m, None, "没试：超时间上限"))
            continue
        nxt = rerun(m)
        s_ = _s_star(nxt)
        if not _other_fails(nxt) <= base_bad:
            rounds.append((m, s_, "加点后别的项出现新的不通过（例如压紧件和定位板相碰），不用"))
            continue
        rounds.append((m, s_, ""))
        if _f3_pass(nxt):
            best, best_n = nxt, m
            break
        if s_ is not None and (best_s is None or s_ > best_s):
            best, best_s, best_n = nxt, s_, m
    best.clamp_n_used = best_n                            # 第十步按这个点数重拼
    best.notes.append("力不够自动加压紧点（ADR-0260 S5 第七步）：" + "；".join(
        f"{k} 点 s* {'—' if v is None else f'{v:.3g}'}{'（' + t + '）' if t else ''}" for k, v, t in rounds) + f"；采用 {best_n} 点")
    return best


def _strap_forces(res) -> list[float]:
    """所用自研压板压在零件上的力下限（族 clamp_strap_heel 的 strap_clamp_force）"""
    bom = getattr(res.assembly, "bom", None) or {}
    return [c.value for cid, sm in res.designed if (not bom or bom.get(cid)) and getattr(sm, "checks", None)
            for c in sm.checks if c.id == "strap_clamp_force" and c.value is not None]


def _force_levels(a: float, fs: list[float]) -> list[tuple[str, int]]:
    """第十、十一步试的夹紧力下限：先 a·Fmax（每块都不小于它，压点不挪时 s* 至少放大 a 倍）；不行再 a·Fmin
    （只把弱的几块拉上去，强的不动——Fmax 那档常常最长的后端也够不到）。相同的只试一次"""
    out: list[tuple[str, int]] = []
    for tag, f in (("Fmax", max(fs)), ("Fmin", min(fs))):
        need = math.ceil(a * f)
        if all(need != n for _, n in out):
            out.append((f"{a:.3g} × {tag} {f:.4g} N", need))
    return out


def stronger_straps(res, rerun):
    """力差一点时自研压板加长后端（ADR-0260 S5 第十步）：第七步后 F3 仍不通过、有反算倍数 a、用了自研压板的，
    按 _force_levels 依次给夹紧力下限重拼，族 R4 自己数后端第几个孔；F3 以外不出现新的不通过、s* 变大的第一档就用"""
    a, fs, s0 = res.force_gap, _strap_forces(res), _s_star(res)
    if _f3_pass(res) or a is None or not fs or s0 is None:
        return res
    tried, best = [], res
    for text, need in _force_levels(a, fs):
        nxt = rerun(float(need))
        s1 = _s_star(nxt)
        ok = s1 is not None and s1 > s0 and _other_fails(nxt) <= _other_fails(res)
        why = "" if ok else ("（别的项出现新的不通过，不用）" if s1 is not None and s1 > s0 else "（没变好，不用）")
        tried.append(f"下限 {need} N（{text}）s* {s0 + 0.0:.3g} → {'—' if s1 is None else f'{s1 + 0.0:.3g}'}{why}")
        if ok:                                           # 重跑出来的结果不带第七步的说明，搬过去
            nxt.notes[:0] = [t for t in res.notes if t not in nxt.notes]
            best = nxt
            break
    best.notes.append("力差一点，自研压板按夹紧力下限加长后端重拼（ADR-0260 S5 第十步）：" + "；".join(tried))
    return best


def _press_outside(res, margin: float) -> bool:
    """拼好的夹具里有没有从上往下压、xy 落在支承点凸包（向里缩 margin）外的压点（第十三步的前提）"""
    from engine.fixture import zone2d as Z
    a = getattr(res, "assembly", None)
    if a is None or getattr(a, "status", None) != "ok":
        return False
    sxy = [(p[0], p[1]) for _, p, d in a.contacts if d[2] > 0.9]   # 只要底面支承（3-2-1 的侧面挡块不算）
    return any(c.press is not None and c.press_dir[2] <= -0.9 and not Z.inside_supports(c.press[:2], sxy, margin)
               for c in a.columns)


def aux_under_clamps(res, rerun, margin: float = 0.0):
    """压点在支承范围外时正下方自动加辅助支承（ADR-0260 S5 第十三步）：第七、十步后 F3 仍不通过的零件（一面两销第十三步、
    3-2-1 第十四步）开 aux_under_clamps 重拼（rerun(None)），F3 还不通过再照第十步加长后端（同一个 rerun）；
    s* 变大、F3 以外不出新的不通过才用"""
    s0 = _s_star(res)
    if _f3_pass(res) or s0 is None or not _press_outside(res, margin):   # 压点都在支承范围里：不重拼、不写说明
        return res
    nxt = rerun(None)
    s1 = _s_star(nxt)
    if not _f3_pass(nxt) and s1 is not None:
        nxt = stronger_straps(nxt, rerun)
    s2 = _s_star(nxt)
    ok = s2 is not None and s2 > s0 and _other_fails(nxt) <= _other_fails(res)
    why = "" if ok else ("（别的项出现新的不通过，不用）" if s2 is not None and s2 > s0 else "（没变好，不用）")
    if ok:
        nxt.notes[:0] = [t for t in res.notes if t not in nxt.notes]
    best = nxt if ok else res
    tail = "" if s2 == s1 else f"，再加长后端 → {'—' if s2 is None else f'{s2 + 0.0:.3g}'}"
    best.notes.append(f"压点在支承范围外时正下方加辅助支承重拼（ADR-0260 S5 第十三步）：s* {s0 + 0.0:.3g} → "
                      f"{'—' if s1 is None else f'{s1 + 0.0:.3g}'}{tail}{why}")
    return best


def _thread(plate) -> str:
    port = next((p for p in plate.get("ports", []) if p["id"] == "grid_top"), None)
    return ((port or {}).get("spec", {}).get("thread") or {}).get("value") or ""


def plate_groups(plates) -> list[list]:
    """底板按孔网螺纹分组，螺纹小的在前（ADR-0260 S8）；没写螺纹的跟第一组"""
    by: dict[str, list] = {}
    for p in plates:
        by.setdefault(_thread(p), []).append(p)
    bare = by.pop("", [])
    out = [by[k] for k in sorted(by, key=lambda t: float(t[1:]))]
    if not out:
        return [bare]
    out[0] = out[0] + bare
    return out


BETTER_S = 0.05      # 换底板至少让 s* 大这么多才换（只为滤掉数值噪声：压不上时 s* 是 ±1e-8 量级）


def _rank(res) -> tuple:
    a = getattr(res, "assembly", None)
    return (a is not None and a.status == "ok", -len(_other_fails(res)), _f3_pass(res))


def bigger_plate(res, rounds, res2, rounds2, names):
    """M12 底板没过关时和 M16 底板那套比（ADR-0260 S8）：拼得出、F3 以外不通过的条数少、F3 通过依次比；都一样时 s* 要大出 BETTER_S 才换。
    M16 螺柱更长、压得更紧，但占地大，不一定更好，所以两套都算、照实比"""
    s1, s2 = _s_star(res), _s_star(res2)
    r1, r2 = _rank(res), _rank(res2)
    use = r2 > r1 or (r2 == r1 and s2 is not None and s2 > (s1 or 0.0) + BETTER_S)
    say = lambda s: "—" if s is None else f"{s + 0.0:.3g}"
    best = res2 if use else res
    best.notes.append(f"{names[0]} 底板没过关，换 {names[1]} 底板再拼一套比较（ADR-0260 S8）：s* {say(s1)} → {say(s2)}，"
                      f"别的不通过 {-r1[1]} → {-r2[1]} 条；用 {names[1] if use else names[0]} 那套")
    return best, rounds2 if use else rounds


def side_push_too(res, rerun):
    """3-2-1 上压加侧推（ADR-0260 S5 第十六步）：第十四步后 F3 仍不通过的 3-2-1 零件，照同样的上压、辅助支承重拼，
    再加侧压器把零件推向挡块；s* 变大、F3 以外不出新的不通过才用，没用上也写清楚试了什么"""
    s0 = _s_star(res)
    if _f3_pass(res) or s0 is None:
        return res
    fs = _strap_forces(res)                              # 前面加长过后端的，照同样的夹紧力下限重拼
    nxt = rerun(min(fs) - 1.0 if fs else None, any(f.message.startswith("压点") and "辅助支承" in f.message for it in res.items.values() for f in it.findings))
    s1 = _s_star(nxt)
    ok = s1 is not None and s1 > s0 + 1e-9 and _other_fails(nxt) <= _other_fails(res)
    said = next((f.message for it in nxt.items.values() for f in it.findings if f.message.startswith("上压之外再侧推")), "没拼出来")
    if ok:
        nxt.notes[:0] = [t for t in res.notes if t not in nxt.notes]
    best = nxt if ok else res
    best.notes.append(f"上压加侧推重拼（ADR-0260 S5 第十六步）：s* {s0 + 0.0:.3g} → {'—' if s1 is None else f'{s1 + 0.0:.3g}'}"
                      f"{'' if ok else '（不用）'}；{said}")
    return best


OPEN_ABOVE = 0.10     # 压板盖住零件俯视面积超过这么多才值得换拼法（设计选择；多数零件只有百分之几，不必多搜一遍）


def open_view(res, rerun, geom: dict):
    """挑压板盖住零件少的拼法（ADR-0260 S10）：夹得住已经过关、压板盖住零件超过 OPEN_ABOVE 的，照同样的点数、夹紧力下限、
    辅助支承、侧推重拼一次，在拼得出的里面挑盖住少的；仍然过关、别的各项结论没有变差、盖住的确实少了才用"""
    if not _f3_pass(res):
        return res
    c0 = SB.clamp_cover(J.to_dict(res, ""), geom)
    if c0 is None or c0 <= OPEN_ABOVE:
        return res
    said = [f.message for it in res.items.values() for f in it.findings]
    fs = _strap_forces(res)
    nxt = rerun(min(fs) - 1.0 if fs else None, any(m.startswith("压点") and "辅助支承" in m for m in said),
                any(m.startswith("上压之外再侧推") for m in said))
    c1 = SB.clamp_cover(J.to_dict(nxt, ""), geom) if _s_star(nxt) is not None else None
    order = {"pass": 0, "warn": 1, "unknown": 2, "fail": 3}
    same = all(k in nxt.items and order[nxt.items[k].status] <= order[r.status] for k, r in res.items.items())   # 哪一项都不许变差
    ok = c1 is not None and _f3_pass(nxt) and _other_fails(nxt) <= _other_fails(res) and same and c1 < c0 - SB.BETTER_COVER
    if ok:
        nxt.notes[:0] = [t for t in res.notes if t not in nxt.notes]
    best = nxt if ok else res
    s1 = _s_star(nxt)
    best.notes.append(f"换盖住零件少的拼法重拼（ADR-0260 S10）：压板盖住 {c0 * 100:.0f}% → {'—' if c1 is None else f'{c1 * 100:.0f}%'}，"
                      f"s* {_s_star(res):.3g} → {'—' if s1 is None else f'{s1 + 0.0:.3g}'}{'' if ok else '（不用）'}")
    return best


DRILL_CLAMPS = (2, 3, 4, 5, 6)     # 按零件开孔的底板逐档试的压板块数（ADR-0260 S11）


STRONG_HOPE = 1.7                   # 自研压板后端从 50 mm 加长到 150 mm，压紧力大约最多大这么多倍；够不着的档不试加力


def _f3_required(res) -> float | None:
    """F3 要求的倍数（安全系数 K），从判定文字里取"""
    f3 = res.checks.get("F3")
    got = next((m for f in (f3.findings if f3 else []) if f.measured is not None and (m := re.search(r"不小于 ([\d.]+) 倍", f.message))), None)
    return float(got[1]) if got else None


def drilled_clamps(res, rounds: list, go, base: dict):
    """按零件开孔的底板（ADR-0260 S11）：先把辅助支承、侧推都打开，再从 2 块起逐档加压板；每一档没过关、但加长后端有希望够得着的，
    当场照第十步加力重拼。第一档过关、又不要辅助支承的就用（压板最少）；过关的都要辅助支承就用其中第一档；都不过留 s* 最大的一档。标准底板是先加压板再开辅助支承，压点在支承范围外时
    头一档 s* 很小、后面几档按比例估算就不试了，不适合这里"""
    best, best_s, base_bad = res, _s_star(res), None if _s_star(res) is None else _other_fails(res)
    first = None
    for n in DRILL_CLAMPS:
        nxt = go(clamp_count=n, **base)
        s_, k = _s_star(nxt), _f3_required(nxt)
        if s_ is not None and base_bad is None:
            base_bad = _other_fails(nxt)
        worse = s_ is not None and not _other_fails(nxt) <= base_bad
        said = "拼不出来" if s_ is None else "加点后别的项出现新的不通过，不用" if worse else ""
        if s_ is not None and not worse and not _f3_pass(nxt) and k and s_ * STRONG_HOPE >= k:
            strong = stronger_straps(nxt, lambda f, n_=n: go(**{**base, "clamp_count": n_, "strap_force_n": f}))
            said = f"加长后端 → {_s_star(strong):.3g}" if strong is not nxt else "加长后端没变好"
            nxt, s_ = strong, _s_star(strong)
        rounds.append((n, s_, said))
        if s_ is None or worse:
            continue
        if best_s is None or s_ > best_s:
            best, best_s = nxt, s_
        if _f3_pass(nxt):
            if not DR.aux_count(f.message for r in nxt.items.values() for f in r.findings):
                best = nxt
                break
            first = first or nxt                         # 过关但要靠辅助支承：再看多加一块能不能不靠（ADR-0260 S12）
            rounds[-1] = (n, s_, (said + "，" if said else "") + "过关但要辅助支承")
    else:
        best = first or best
    best.notes.append("按零件开孔的底板逐档加压板（ADR-0260 S11，辅助支承、侧推都打开）：" + "；".join(
        f"{k} 块 s* {'—' if v is None else f'{v:.3g}'}{'（' + w + '）' if w else ''}" for k, v, w in rounds[1:]))
    return best


def _aux_n(res) -> int:
    return DR.aux_count(f.message for r in res.items.values() for f in r.findings)


def edge_pads(res, rounds: list, go, base: dict):
    """支承钉整个压在零件上的那套没过关、或过关但要靠辅助支承时，再拼一套支承靠边放的（ADR-0260 S14）：过关的优先，都过关的辅助支承少的优先，
    再都一样留原来的；都没过关比倍数"""
    if _f3_pass(res) and not _aux_n(res):
        return res, rounds
    kw = {**base, "pads_inside": False}
    r0 = go(pads_inside=False)
    rs2 = [(rounds[0][0], _s_star(r0), "")]
    alt = drilled_clamps(r0, rs2, go, kw)

    def rank(r):
        ok = _f3_pass(r)
        return (ok, -len(_other_fails(r)) if _s_star(r) is not None else -99, -_aux_n(r) if ok else 0, 0.0 if ok else (_s_star(r) or 0.0))
    use = rank(alt) > rank(res)
    say = lambda r: "没拼出来" if _s_star(r) is None else f"{_s_star(r):.3g} 倍、辅助支承 {_aux_n(r)} 个"
    text = (f"支承两种放法都拼了：工作面整个压在零件上 {say(res)}；靠边放、罩得更宽 {say(alt)}。用{'靠边放的，支承钉有一部分悬在零件外面，压强按真正压着的面积算' if use else '整个压在零件上的'}（ADR-0260 S14）")
    out = alt if use else res
    out.notes.append(text)
    return out, (rs2 if use else rounds)


def keep_test(old: dict, new: dict) -> None:
    """只重拼了真件库那套时，把测试件库那套搬过来；是按模板放的，记账也要搬"""
    new["runs"] = {"test": old["runs"]["test"], **{k: v for k, v in new["runs"].items() if k != "test"}}
    used = new["auto"].get("scheme_used")
    if used and "test" not in used and "test" in (old["auto"].get("scheme_used") or ()):
        new["auto"]["scheme_used"] = ["test", *used]


def one(gpath: str, cfg: dict, real_plates, real_comps, design: bool = True, more: bool = False) -> dict:
    """一个零件自动出方案，拼好后补上定位板的装板孔（ADR-0260 S16b）"""
    out = _one_series(gpath, cfg, real_plates, real_comps, design, more)
    if more and design and "real" in cfg["libraries"]:
        out = endcyl_runs(out, cfg, real_plates, real_comps)
        for k in DIRECT:
            out = direct_runs(k, out, cfg, real_plates, real_comps)
    return BD.finish(out, json.loads((ROOT / gpath).read_text(encoding="utf-8")), real_plates)


def _one_series(gpath: str, cfg: dict, real_plates, real_comps, design: bool, more: bool) -> dict:
    """一个零件自动出方案。压板先用系列的；拼上了但没过关的，再用按需求定做的压板拼一套，过关才换，写明系列外（ADR-0260 S16）"""
    out = _one_kind(gpath, cfg, real_plates, real_comps, design, more)
    if not (SERIES is True and more and design and "real" in out["runs"]):
        return out
    g = json.loads((ROOT / gpath).read_text(encoding="utf-8"))
    a = SB.summary(out["runs"]["real"], g)
    if SB.passed(a) or not a["assembled"] or not any(".css-" in k for k in out["runs"]["real"]["assembly"]["bom"]):
        return out
    with straps(False):
        alt = _one_kind(gpath, {**cfg, "libraries": {"real": cfg["libraries"]["real"]}}, real_plates, real_comps, design, more)
    b = SB.summary(alt["runs"].get("real"), g)
    say = lambda s: "拼不出来" if not s["assembled"] else f"{s['label']} {'—' if s['s'] is None else format(s['s'] + 0.0, '.3g')} 倍"
    worse = SB.passed(b) and (b["other_fails"] or 0) > (a["other_fails"] or 0)      # 夹得住了，但别的项多了不通过：不换
    use = SB.passed(b) and not worse
    text = (f"系列压板没过关（{say(a)}），改用按需求定做的压板再拼（{say(b)}）："
            f"{'过关，用定做的（系列外）' if use else '夹得住了，但别的项多了不通过，仍用系列的' if worse else '也没过关，仍用系列的'}（ADR-0260 S16）")
    if use:
        if "test" in out["runs"]:
            keep_test(out, alt)
        out = alt
    out["runs"]["real"]["notes"].append(text)
    return out


def _one_kind(gpath: str, cfg: dict, real_plates, real_comps, design: bool = True, more: bool = False) -> dict:
    """一个零件自动出方案：先用标准底板（_kits）；more 时没拼出来或没过关的，再用按零件开孔的底板拼一套并排比（ADR-0260 S11）"""
    out = _kits(gpath, cfg, real_plates, real_comps, design, more)
    if not (more and design and "real" in cfg["libraries"] and "real" in out["runs"]):
        return out
    g = json.loads((ROOT / gpath).read_text(encoding="utf-8"))
    std = SB.summary(out["runs"]["real"], g)
    if SB.passed(std):
        return out
    t0, small = time.perf_counter(), SB.is_small(g, load_table())
    only = {**cfg, "libraries": {"real": cfg["libraries"]["real"]}}
    first = DR.first_plates(g, real_plates)
    if not first:
        return out
    win = _one(gpath, only, first, real_comps, design, more, small)
    new = SB.summary(win["runs"].get("real"), g)
    run = win["runs"].get("real") or {}
    if new["assembled"]:                                 # R1：换成装得下的最小一档重拼，没有变差才换
        pl = next(p for p in first if p["id"] == run["drill"]["plate"])
        for cut in DR.smaller(run, g, pl, real_plates):
            w2 = _one(gpath, only, [cut], real_comps, design, more, small, fixed=win.get("run_kw"))
            n2 = SB.summary(w2["runs"].get("real"), g)
            same = (n2["assembled"] and SB.passed(n2) >= SB.passed(new) and n2["other_fails"] <= new["other_fails"]
                    and (SB.passed(new) or (n2["s"] or 0.0) >= (new["s"] or 0.0) - SB.BETTER_S) and DR.run_aux(w2["runs"]["real"]) <= DR.run_aux(run) and not w2["runs"]["real"]["drill"]["bad"])
            said = f"底板 {run['drill']['size_mm'][0]:g} × {run['drill']['size_mm'][1]:g} 换成小一档 {cut['model']} 重拼：" + (
                "没有变差，换" if same else "拼不出来，不换" if not n2["assembled"] else
                f"要靠 {DR.run_aux(w2['runs']['real'])} 个辅助支承，不换" if DR.run_aux(w2["runs"]["real"]) > DR.run_aux(run) else "变差，不换")
            if same:
                r2 = w2["runs"]["real"]                  # 逐档加压板的过程说明搬过来（重拼只拼一次，没有）
                r2["notes"][:0] = [m for m in run["notes"] if "ADR-0260" in m and m not in r2["notes"]]
                if run.get("clamp_rounds"):
                    r2["clamp_rounds"] = run["clamp_rounds"]
                win, new, run = w2, n2, r2
            run["notes"].append(said + "（ADR-0260 S11）")
            if same:
                break
    bad = (run.get("drill") or {}).get("bad") or []
    use_new, why = DR.better(std, new) if not bad else (False, "开孔底板孔边太近：" + "；".join(bad))
    tab, use = {DR.KITS[0]: std, DR.KITS[1]: new}, DR.KITS[use_new]
    if use_new:
        old = out["runs"]["real"]
        if "test" in out["runs"]:
            keep_test(out, win)
        win["seconds"] = {**out["seconds"], **{k: v for k, v in win["seconds"].items() if "real" in k}}
        if "kits" in old:
            run["kits"] = old["kits"]
        win["runs"] = {k: win["runs"][k] for k in ("test", "real") if k in win["runs"]}
        out = win
    out.pop("run_kw", None)
    rr = out["runs"]["real"]
    rr["plates"] = {"used": use, "why": why, "table": tab}
    need = DR.depends(rr) if use_new else ""
    if need:
        rr["drill"]["depends"] = need
    rr["notes"].append(DR.note(tab, use, why, (run.get("drill") or {}).get("size_mm"), need))
    dt = time.perf_counter() - t0
    out["seconds"]["按零件开孔的底板（real）"] = round(dt, 3)
    out["seconds"]["合计"] = round(sum(v for k, v in out["seconds"].items() if k != "合计"), 3)
    return out


def _kits(gpath: str, cfg: dict, real_plates, real_comps, design: bool, more: bool) -> dict:
    """一个零件自动出方案。小零件（ADR-0260 S9）用小件档示意载荷；more 时另用小砖拼一套，和大砖那套并排比，两种载荷的结果都记"""
    g = json.loads((ROOT / gpath).read_text(encoding="utf-8"))
    small = SB.is_small(g, load_table())
    out = _one(gpath, cfg, real_plates, real_comps, design, more, small)
    base = SB.base_plate(real_plates) if small and more and design and "real" in cfg["libraries"] else None
    if base is None or "real" not in out["runs"]:
        return out
    t0, first = time.perf_counter(), out["seconds"]["合计"]
    only = {**cfg, "libraries": {"real": cfg["libraries"]["real"]}}
    plates = {"大砖": real_plates, "小砖": SB.adapters(base)}
    got = {(k, ld): out if (k, ld) == ("大砖", "小件档") else _one(gpath, only, plates[k], real_comps, design, more, ld == "小件档")
           for k in SB.KITS for ld in SB.LOADS}
    tab = {k: {ld: SB.summary(got[k, ld]["runs"].get("real"), g) for ld in SB.LOADS} for k in SB.KITS}
    use_small, why = SB.better(tab["大砖"]["小件档"], tab["小砖"]["小件档"])
    use = SB.KITS[use_small]
    if use_small:
        win = got["小砖", "小件档"]
        if "test" in out["runs"]:
            keep_test(out, win)
        win["seconds"] = {**out["seconds"], **{k: v for k, v in win["seconds"].items() if "real" in k}}
        out = win
        SB.add_base(out["runs"]["real"], base)
    run = out["runs"]["real"]
    run["kits"] = {"used": use, "why": why, "table": tab}
    run["notes"].append(SB.note(tab, use, why))
    dt = time.perf_counter() - t0
    out["seconds"]["大砖小砖比较（real）"] = round(dt, 3)     # 另外三套（小砖、普通档）都在里面
    out["seconds"]["合计"] = round(first + dt, 3)
    return out


def _one(gpath: str, cfg: dict, real_plates, real_comps, design: bool, more: bool, small: bool, fixed: dict | None = None,
         datums=None, mode: str | None = None) -> dict:
    """fixed：照给定的压紧点数、力下限、辅助支承、侧推只拼一次（换小一档底板时用，ADR-0260 S11；改旧方案时用，S15，带 stronger 的差得不多时再加长后端）。more：力不够时自动加压紧点（ADR-0260 S5 第七步）；语料重跑（main）开，单件调用默认关、照原来 2 点。small：用小件档示意载荷"""
    t = [time.perf_counter()]
    g = json.loads((ROOT / gpath).read_text(encoding="utf-8"))
    rec = T.recognize(g)
    t.append(time.perf_counter())
    cc = C.code(g, rec)
    t.append(time.perf_counter())
    b = AP.build(g, rec, cc, datums=datums, prefer_mode=mode)
    t.append(time.perf_counter())
    name = Path(gpath).stem.replace("_geometry", "")
    out = {"part": name, "geometry": gpath, "step_sha256": g["step_sha256"], "code": {k: v for k, v in cc.items() if k != "skeleton"},
           "skeleton": cc["skeleton"], "auto": {k: v for k, v in b.items() if k not in ("setup", "feats")},
           "seconds": {"识别": round(t[1] - t[0], 3), "装夹码": round(t[2] - t[1], 3), "写装夹": round(t[3] - t[2], 3)}, "runs": {}}
    fam = M.family_for_class(cc["shape_class"])
    tpl = fam is not None and fam["id"] in S.FAMILIES      # 轴、盘套：原拼装器拼不了时按方案族模板直接放件（ADR-0260 S5）
    if not b["ok"]:
        if tpl:
            return scheme_runs(out, fam, g, rec, cfg, real_plates, real_comps, t, list(cfg["libraries"]), more, small)
        out["verdict"] = "unknown"
        out["stuck"] = "；".join(b["why"])
        return out
    out["setup"], out["feats"] = b["setup"], b["feats"]
    pp = cfg["pin_plate"]
    pin_plate = None
    if b["mode"] == "plane+2holes":
        hole = min(rec_hole_len(rec, h) for h in b["candidate"]["holes"])
        pin_plate = {"margin_mm": pp["margin_mm"]["value"], "gap_mm": pp["gap_mm"]["value"],
                     "engage_mm": round(min(pp["engage_max_mm"]["value"], pp["engage_ratio"]["value"] * hole), 3)}
    rj = R.Job(cfg["edge_margin_mm"]["value"], cfg["clamp_margin_mm"]["value"], cfg["clamp_count"]["value"], {},
               float(cfg["slide_mm"]["value"]), None, pin_plate, strap_series=SERIES)
    geom = R.Geometry.from_dict(g, name)
    st, cond, ill = (None, None, None)
    if GIVEN.get("machined_face") is not None:                  # 送件人给了加工面：载荷放在这个面上
        fs = [GIVEN["machined_face"]]
        b = {**b, "load_faces": fs, "load_width_mm": None, "feats": {**b["feats"], "load": AP._feat(g, "load", "plane", fs, "送件人给的加工面（ADR-0260 S17）")}}
    if b["load_faces"]:
        st, cond, ill = illustrative(name, b["mode"], b["load_faces"], b.get("load_width_mm"), small)
        out["illustrative_load"] = ill
    tot = 0.0
    def solve(pl, sk, cp, cd):
        def go(**kw):
            r = R.run(geom, b["setup"], b["feats"], replace(rj, **kw), pl, sk, cp, settings=st, candidates=cd, cond=cond,
                      design=design)               # 够不着就按自研族生成（ADR-0260 S5）；示意切削载荷（ADR-0260 S2a）
            r.run_kw = kw
            return r
        if fixed is not None:
            kw = {k: v for k, v in fixed.items() if k != "stronger"}
            res, k = go(**kw), None
            if fixed.get("stronger") and not _f3_pass(res) and (k := _f3_required(res)) and (_s_star(res) or 0.0) * STRONG_HOPE >= k:
                res = stronger_straps(res, lambda f: go(**{**kw, "strap_force_n": f}))      # 差得不多：加长后端（ADR-0260 S15）
            return res, []
        res = go()
        rounds = [(rj.clamp_count, _s_star(res), "")]
        if not more:
            return res, rounds
        if design and F.is_drilled(pl[0]) and not _f3_pass(res):
            base = {"aux_under_clamps": True, **({"side_push_too": True} if b["mode"] == "3-2-1" else {})}
            res = drilled_clamps(res, rounds, go, base)
            if b["mode"] == "3-2-1":                 # 支承靠边放也拼一套（ADR-0260 S14）
                res, rounds = edge_pads(res, rounds, go, base)
            return open_view(res, lambda f, aux, push: go(**{**res.run_kw, "prefer_open": True}), g), rounds
        res = more_clamps(res, rounds, lambda n: go(clamp_count=n))
        if design:
            n = getattr(res, "clamp_n_used", None) or rj.clamp_count    # 第七步采用的点数（没走第七步就是原来的）
            res = stronger_straps(res, lambda f: go(clamp_count=n, strap_force_n=f))
            # 第十三步（一面两销）、第十四步（3-2-1）：压点在支承范围外时正下方自动加辅助支承
            res = aux_under_clamps(res, lambda f: go(clamp_count=n, strap_force_n=f, aux_under_clamps=True), rj.clamp_margin_mm or 0.0)
            if b["mode"] == "3-2-1":                 # 第十六步：上压不动，再侧推
                res = side_push_too(res, lambda f, aux: go(clamp_count=n, strap_force_n=f, aux_under_clamps=aux, side_push_too=True))
            res = open_view(res, lambda f, aux, push: go(clamp_count=n, strap_force_n=f, aux_under_clamps=aux, side_push_too=push, prefer_open=True), g)
        return res, rounds

    for key, lib in cfg["libraries"].items():
        plates, stock, comps, cands = J.library(key, lib, real_plates, real_comps)
        t0 = time.perf_counter()
        groups = plate_groups(plates) if design and key == "real" else [plates]
        res, rounds = solve(groups[0], stock, comps, cands)
        if more and len(groups) > 1 and not _f3_pass(res):        # S8：小螺纹底板没过关，再试大一号螺纹的底板，更好才换
            res, rounds = bigger_plate(res, rounds, *solve(groups[1], stock, comps, cands), [_thread(g[0]) for g in groups])
        dt = time.perf_counter() - t0
        tot += dt
        out["runs"][key] = J.to_dict(res, lib["text"])
        out["runs"][key]["run_kw"] = {k: v for k, v in getattr(res, "run_kw", {}).items() if k != "near"}     # 最后用的是哪一档（ADR-0260 S15 方案记录用）
        if ss := {cid: F.strap_setting(sm) for cid, sm in res.designed if sm.setting and cid in ((out["runs"][key].get("assembly") or {}).get("bom") or {})}:
            out["runs"][key]["straps"] = ss                       # 系列压板各调到哪（ADR-0260 S16）
        used = next((p for p in plates if res.assembly is not None and res.assembly.status == "ok" and p["id"] == res.assembly.plate), None)
        if used is not None and F.is_drilled(used):      # 开孔表（ADR-0260 S11）
            DR.add_table(out["runs"][key], DR.uses_of(res.assembly), used, comps)
            if loads := DR.pad_loads(res, comps, out["runs"][key], g):        # 支承钉扛多少（ADR-0260 S12）
                out["runs"][key]["drill"]["pad_loads"] = loads
                out["runs"][key]["items"]["夹得住"]["findings"].append(["unknown", DR.load_text(loads)])
            out["run_kw"] = getattr(res, "run_kw", {})
        if len(rounds) > 1:
            out["runs"][key]["clamp_rounds"] = [{"clamps": n, "s_star": s_, "note": t_} for n, s_, t_ in rounds]
        sysm = M.system_of(res, g)                     # 三矩阵（ADR-0260 S2）：C、A_f 照拼好的夹具，A_p 照零件几何
        same = fam is not None and fam["mode"] == b["mode"]  # 用的不是本族骨架（如盘套按一面两销装）：族的豁免不用
        loc = M.locating(sysm, fam if same else None)    # 轴线 S5 接（V 形块、孔加端面的拼装还没有）：本族要豁免时现在判 unknown
        out["runs"][key]["system"] = {**sysm.to_json(), "family": fam["id"] if fam else None, "family_mode_used": same,
                                      "locating": {"status": loc.result.status, "rank": loc.rank, "count": loc.count,
                                                   "free": [m.describe() for m in loc.free],
                                                   "error_gain": loc.error_gain,
                                                   "robustness": None if loc.robustness is None else loc.robustness.status,
                                                   "text": [f.message for f in loc.result.findings]}}
        out["seconds"][f"拼装校核（{key}）"] = round(dt, 3)
    out["seconds"]["合计"] = round(t[3] - t[0] + tot, 3)
    stuck = [k for k, v in out["runs"].items() if (v.get("assembly") or {}).get("status") != "ok"]
    if tpl and stuck:
        return scheme_runs(out, fam, g, rec, cfg, real_plates, real_comps, t, stuck, more, small)
    return out


def _scheme_bad(p, loc, text: str) -> tuple[int, int]:
    """模板放件 F3 以外不通过、提醒各几条（“用了示意值”不算）：加压板后这两样不许变多（审查意见）"""
    items = S.to_run(p, loc, text)["items"]
    fs = [(s_, m) for it in items.values() for s_, m in it["findings"] if not m.startswith(("F3", "用了示意值"))]
    return (sum(1 for s_, _ in fs if s_ == "fail"), sum(1 for s_, _ in fs if s_ == "warn"))


def _scheme_s(p) -> float | None:
    """模板放件 F3 的 s*（最不利工况能放大到几倍）"""
    if p.f3 is None:
        return None
    return next((f.measured for f in p.f3.result.findings if f.measured is not None), None)


def _score(p) -> float:
    """挑摆法用的分：夹得住的倍数。给了零件实体的，会压坏的压板已经先降了力矩（ADR-0260 S24）"""
    return (p.score if p.score is not None else _scheme_s(p)) or 0.0


def scheme_load(part: str, small: bool = False) -> dict:
    """方案族模板放件用的示意切削载荷（ADR-0260 S2a 补充）：同规则表，交 scheme.hold_f3。small：小件档（ADR-0260 S9）"""
    st, _, _ = illustrative(part, "3-2-1", [], None, small)

    def cut(width):                                      # 切宽跟着载荷面宽走（表第 3 版），放好零件才知道面宽
        _, c_, _ = illustrative(part, "3-2-1", [], width, small)
        k = c_.cutting
        return (k.fc_n, k.d_mm, k.radial_ratio, k.axial_ratio), [x[1] for x in c_.illustrative]
    return {"cut": cut, "safety": st.safety_factor, "friction_by_rule": st.friction_by_rule, "face": GIVEN.get("machined_face")}


def scheme_stronger(p, loc, rerun, ld, lib_text):
    """模板放件也做第十步（ADR-0260 S5 第十一步）：第八步后 F3 仍不通过的，夹紧力放大倍数 a = K / s*（示意载荷全是切削力、
    没有重力这类不放大的项，s* 与夹紧力成正比），按 _force_levels 依次给自研压板夹紧力下限重放；放得下、s* 变大、
    F3 以外不变差的第一档就用"""
    from engine.workholding.clamp_factors import safety_factor
    s0, fs = _scheme_s(p), [f for f in p.clamp_force_n if f is not None]
    k = safety_factor(ld["safety"]).value if ld and ld.get("safety") else None
    if not s0 or s0 <= 0 or not fs or not k:
        return p, loc
    a = k / s0
    tried, best, bl = [], p, loc
    bad0 = _scheme_bad(p, loc, lib_text)
    for text, need in _force_levels(a, fs):
        p2, loc2 = rerun(float(need))
        s1 = _scheme_s(p2) if p2.ok else None
        worse = p2.ok and any(x > y for x, y in zip(_scheme_bad(p2, loc2, lib_text), bad0, strict=True))
        ok = s1 is not None and s1 > s0 and not worse
        why = "" if ok else ("（放不下，不用）" if not p2.ok else "（F3 以外多了不通过或提醒，不用）" if worse else "（没变好，不用）")
        tried.append(f"下限 {need} N（{text}）s* {s0 + 0.0:.3g} → {'—' if s1 is None else f'{s1 + 0.0:.3g}'}{why}")
        if ok:
            p2.notes[:0] = [t for t in p.notes if t not in p2.notes]
            best, bl = p2, loc2
            break
    best.notes.append("力差一点，自研压板按夹紧力下限加长后端重放（ADR-0260 S5 第十一步）：" + "；".join(tried))
    return best, bl


def scheme_runs(out: dict, fam: dict, g: dict, rec: dict, cfg: dict, real_plates, real_comps, t: list, keys: list[str],
                more: bool = False, small: bool = False) -> dict:
    """方案族模板直接放件（ADR-0260 S5）：keys 里的几套库原拼装器没拼出来（或首选定位方式拼装器不会），按模板放；
    放得下就用它的结果顶替（原来卡在哪写进 notes），放不下且原来有结果的留原结果、另记 scheme_try"""
    pp = {k: v["value"] for k, v in cfg["pin_plate"].items()}
    used = []
    for key in keys:
        lib = cfg["libraries"][key]
        plates, stock, comps, cands = J.library(key, lib, real_plates, real_comps)
        t0 = time.perf_counter()
        ld = scheme_load(out["part"], small)
        p, loc = S.run(fam["id"], g, rec, plates, stock, comps, cands, float(cfg["edge_margin_mm"]["value"]), pp, load=ld, series=SERIES)
        if more and p.ok and p.f3 is not None and p.f3.result.status == "fail":
            # 两块压板夹不住：改四块（盘套左右前后；轴在两块 V 之间加，ADR-0260 S5 第八步）；四块放得下、s* 更大才用
            p4, loc4 = S.run(fam["id"], g, rec, plates, stock, comps, cands, float(cfg["edge_margin_mm"]["value"]), pp,
                             load=ld, n_straps=4, series=SERIES)
            s2, s4 = _scheme_s(p), _scheme_s(p4)
            n4 = sum(1 for r in p4.system.rows if r.role == "clamp") if p4.ok and p4.system else 0
            note = f"两块压板 s* {s2:.3g}" if s2 is not None else "两块压板 s* 没算出"
            worse = p4.ok and any(a > b for a, b in zip(_scheme_bad(p4, loc4, lib["text"]), _scheme_bad(p, loc, lib["text"]), strict=True))
            if p4.ok and s4 is not None and (s2 is None or s4 > s2) and n4 > 2 and not worse:
                p, loc = p4, loc4
                p.notes.append(f"力不够改 {n4} 块压板（ADR-0260 S5 第八步）：{note} → {n4} 块 s* {s4:.3g}")
            else:
                why4 = ("放不下" if not p4.ok else "加不了（两块 V 相距不到两个孔距）" if n4 <= 2
                        else "F3 以外多了不通过或提醒" if worse else f" s* {s4:.3g}" if s4 is not None else " s* 没算出")
                p.notes.append(f"力不够试过加压板（ADR-0260 S5 第八步）：{note}；加压板{why4}，不用")
        if more and p.ok and p.f3 is not None and p.f3.result.status == "fail":
            n_now = sum(1 for r in p.system.rows if r.role == "clamp")       # 第八步用了几块，重放照这个块数
            rerun = functools.partial(S.run, fam["id"], g, rec, plates, stock, comps, cands, float(cfg["edge_margin_mm"]["value"]),
                                      pp, load=ld, n_straps=4 if n_now > 2 else 2, series=SERIES)
            p, loc = scheme_stronger(p, loc, lambda f, r_=rerun: r_(strap_force_n=f), ld, lib["text"])
        out["seconds"][f"模板放件（{key}）"] = round(time.perf_counter() - t0, 3)
        old = out["runs"].get(key)
        run = S.to_run(p, loc, lib["text"])
        pj = next((x for x in plates if p.ok and x["id"] == p.plate), None)
        if pj is not None and F.is_drilled(pj):
            DR.add_table(run, DR.scheme_uses(p), pj, comps)
        hold = run["items"].get("夹得住")
        if hold is not None:                              # 示意载荷的结论标签（ADR-0260 S2a 补充），同 run_job.to_dict
            lab = J.hold_label(hold, p.f3 is not None, True)
            if lab:
                hold["label"] = lab
                if lab == "示意通过" and J.label_note(hold):
                    hold["label_note"] = J.label_note(hold)
        if old is not None:
            fit = (old.get("items") or {}).get("装得上") or {}
            was = ("；".join(f"{k}：{v}" for k, v in ((old.get("assembly") or {}).get("stuck") or {}).items())
                   or next((m_ for st_, m_ in fit.get("findings", []) if st_ in ("fail", "unknown")), "拼装没拼出来"))
            if not p.ok:
                old["scheme_try"] = run["scheme"]
                continue
            run["notes"].insert(0, f"原拼装器（{out['auto'].get('mode')}）没拼出来（{was}），按方案族模板 {fam['id']} 直接放件")
        out["runs"][key] = run
        if p.ok:
            used.append(key)
    out["auto"]["scheme_family"] = fam["id"]
    if used:
        out["auto"]["scheme_used"] = used
        out["auto"]["why"] = [*out["auto"].get("why", []), f"原拼装器拼不了：按方案族模板 {fam['id']}（{fam['name']}）直接放件（ADR-0260 S5）"]
        out["auto"]["ok"], out["auto"]["mode"] = True, fam["mode"]
        out.pop("verdict", None)
        out.pop("stuck", None)
    elif not out["auto"]["ok"]:
        out["verdict"] = "unknown"
        out["stuck"] = "；".join([*out["auto"]["why"], *(f"模板放件（{k}）：{'；'.join(v['scheme']['why'])}"
                                                         for k, v in out["runs"].items() if "scheme" in v)])
    out["seconds"]["合计"] = round(sum(v for k, v in out["seconds"].items() if k != "合计"), 3)
    return out


def blank(gpath: str) -> dict:
    """还没拼过的零件：只有读出来的几何和装夹码"""
    g = json.loads((ROOT / gpath).read_text(encoding="utf-8"))
    cc = C.code(g, T.recognize(g))
    return {"part": Path(gpath).stem.replace("_geometry", ""), "geometry": gpath, "step_sha256": g["step_sha256"], "code": {k: v for k, v in cc.items() if k != "skeleton"},
            "skeleton": cc["skeleton"], "auto": {"ok": False, "why": []}, "seconds": {"合计": 0.0}, "runs": {}}


def _template_run(p, loc, text: str, comps) -> dict:
    """模板放在按零件开孔的底板上的一套 → 方案记录，带开孔表、夹得住的说法"""
    run = S.to_run(p, loc, text)
    seats = {k: c for k, c in p.designed.items() if c["params"]["element_kind"]["value"].startswith("locating_pin")}      # 自研件里只有销座要孔口定位孔
    if p.plate_comp is None or F.is_drilled(p.plate_comp):      # 平口钳直接装在机床工作台上，没有底板，没有开孔表（ADR-0260 S26）
        DR.add_table(run, DR.scheme_uses(p), p.plate_comp, {**comps, **seats})
    if lab := J.hold_label(run["items"]["夹得住"], p.f3 is not None, True):
        run["items"]["夹得住"]["label"] = lab
        if lab == "示意通过" and (note := J.label_note(run["items"]["夹得住"])):
            run["items"]["夹得住"]["label_note"] = note
    return run


def endcyl_runs(out: dict, cfg: dict, real_plates, real_comps, only: str | None = None) -> dict:
    """别的定位方式都拼不出来时，按端面加圆柱的模板放（ADR-0260 S18）：三种定法按表里的先后试，过关就停；都没过取夹得住倍数最大的。
    only：只试这一种（改旧方案时用）。已经拼出来的零件不动；几何文件是旧格式（没有各面范围）的也不动"""
    from engine.workholding.clamp_factors import safety_factor
    g = json.loads((ROOT / out["geometry"]).read_text(encoding="utf-8"))
    was = out["runs"].get("real") or {}
    x = SB.summary(was, g)
    if x["assembled"] and x["clamps"] or any(f["surface"] != "plane" and "bbox_mm" not in f for f in g["faces"]):
        return out
    small = SB.is_small(g, load_table())
    lib = cfg["libraries"]["real"]
    _, stock, comps, cands = J.library("real", lib, real_plates, real_comps)
    ld = scheme_load(out["part"], small)
    need = safety_factor(ld["safety"]).value if ld.get("safety") else None
    t0, best, why = time.perf_counter(), None, []
    pp = {k: v["value"] for k, v in cfg["pin_plate"].items()}
    first = DR.first_plates(g, real_plates)
    for e in M.endcyl_table()["entries"] if first else []:
        if only and e["id"] != only:
            continue
        for sr in (SERIES, False) if SERIES is True else (SERIES,):            # 系列压板放不下、没过关的，再用按需求定做的
            p, loc = S.run(e["id"], g, {}, first, stock, comps, cands, float(cfg["edge_margin_mm"]["value"]), pp, load=ld, series=sr, need=need, firm=FIRM)
            if not p.ok:
                why.append(f"{e['name']}：{'；'.join(p.why)}")
                continue
            s = _score(p)
            if best is None or s > best[0] + 1e-6:
                best = (s, p, loc, e)
            if need is not None and s >= need:
                break
        if best and need is not None and best[0] >= need:
            break
    out["seconds"]["端面加圆柱模板（real）"] = round(time.perf_counter() - t0, 3)
    out["seconds"]["合计"] = round(out["seconds"].get("合计", 0.0) + time.perf_counter() - t0, 3)
    if best is None:
        out["auto"]["endcyl_why"] = why = list(dict.fromkeys(why))
        if why:
            out["stuck"] = "；".join([*([out["stuck"]] if out.get("stuck") else []), *(f"端面加圆柱模板：{w}" for w in why)])
        return out
    _, p, loc, e = best
    run = _template_run(p, loc, lib["text"], comps)
    if st := "；".join(f"{k}：{v}" for k, v in ((was.get("assembly") or {}).get("stuck") or {}).items()) or out.get("stuck"):
        run["notes"].insert(0, f"原来的定位方式拼不出来（{st}），按端面加圆柱的模板 {e['id']} 放件（ADR-0260 S18）")
    out["runs"]["real"] = run
    out["auto"] |= {"ok": True, "mode": e["mode"], "scheme_family": e["id"], "scheme_used": ["real"],
                    "why": [*out["auto"].get("why", []), f"按端面加圆柱的模板 {e['id']}（{e['name']}）直接放件（ADR-0260 S18）"]}
    out.pop("verdict", None)
    out.pop("stuck", None)
    return out


RAW = "送件人说底面是毛坯：四个支承定一个平面，毛坯面放上去会晃，这个模板不用"


# 原来的方案没过关时按先后试的模板：表、名字、哪一步加的。端面加圆柱另有 endcyl_runs；要求底面先加工平的放最后
DIRECT = {"axle": (M.axle_table, "横放的轴", "S22"), "cradle": (M.cradle_table, "半圆座托轴", "S26"), "pins": (M.pins_table, "一面两销", "S21"), "bore": (M.bore_table, "一孔一面", "S22"), "flat4": (M.flat4_table, "四点等高支承", "S19"), "site": (M.site_table, "压在厚实处", "S24"), "vise": (M.vise_table, "平口钳", "S26"), "chuck": (M.chuck_table, "三爪卡盘", "S27"), "soft": (M.soft_table, "软钳口", "S27"),
          "clasp": (M.clasp_table, "两半抱紧座", "S35"), "arbor": (M.arbor_table, "端面压紧心轴", "S35"), "pocket": (M.pocket_table, "仿形座", "S36"),
          "bolt": (M.bolt_table, "借零件自己的孔锁紧", "S41")}


def direct_runs(key: str, out: dict, cfg: dict, real_plates, real_comps, always: bool = False) -> dict:
    """套一族直接模板（ADR-0260 S19、S21、S22）"""
    table, label, adr = DIRECT[key]
    return _direct(out, cfg, real_plates, real_comps, always, key, table(), label, adr)


def _direct(out: dict, cfg: dict, real_plates, real_comps, always: bool, key: str, table: dict, label: str, adr: str) -> dict:
    """原来的方案没过关、或者要靠辅助支承才过关时，按一族模板再放一套：过关才换，没过关原样留着、写明原因。
    always：不看原来的（直接套模板、改旧方案时用），没过关的也留下。几何文件是旧格式（没有各面范围、没有重心）的不动。
    表里几条按先后试（支承从少到多），前一条过关就停；前一条连放都放不下的，后面更多支承的也不试——除非是围不住重心"""
    from engine.workholding.clamp_factors import safety_factor
    if key == "site" and FIRM is None:                    # 要零件实体；只有几何摘要的（重跑语料）不套这族
        return out
    g = json.loads((ROOT / out["geometry"]).read_text(encoding="utf-8"))
    was = out["runs"].get("real") or {}
    x, aux = SB.summary(was, g), DR.run_aux(was) if was.get("items") else 0
    good = x["assembled"] and x["clamps"] and SB.passed(x) and not x["other_fails"] and not aux and not (was.get("drill") or {}).get("bad")
    ents = [e for e in table["entries"] if not (GIVEN.get("raw_base") and e.get("flat_base", key not in ("axle", "cradle", "clasp")))]      # 底面是毛坯：要求精基准的不用；轴不靠底面
    if NO_PINS and key == "site":
        ents = [e for e in ents if e["by"] not in ("pins", "nest")]
    if not ents and (always or not good):
        out["auto"][f"{key}_why"] = [RAW]
        return out
    if good and not always or not g.get("centroid_mm") or any(f["surface"] != "plane" and "bbox_mm" not in f for f in g["faces"]):
        return out
    lib = cfg["libraries"]["real"]
    _, stock, comps, cands = J.library("real", lib, real_plates, real_comps)
    ld = scheme_load(out["part"], SB.is_small(g, load_table()))
    need = safety_factor(ld["safety"]).value if ld.get("safety") else None
    stop = None if need is None else need * table["params"]["stop_margin"]["value"]        # 刚过线的接着试（ADR-0260 S20）
    t0, best, why = time.perf_counter(), None, []
    pp = {k: v["value"] for k, v in cfg["pin_plate"].items()}
    first = DR.first_plates(g, real_plates)
    if key in ("site", "axle", "cradle", "clasp", "arbor", "pocket", "bolt") and SB.is_small(g, load_table()):
        first = [*DR.small_plates(real_plates), *first]
    for e in ents if first or key in ("vise", "chuck", "soft") else ():
        placed = False
        for sr in (SERIES, False) if SERIES is True and FIRM is None else (SERIES,):      # 定做的压板没有压力上限，压不压得坏判不了：要查的就不用
            p, loc = S.run(e["id"], g, {}, first, stock, comps, cands, float(cfg["edge_margin_mm"]["value"]), pp, load=ld, series=sr, need=stop, firm=FIRM)
            if not p.ok:
                why += p.why
                continue
            placed, s = True, _score(p)
            if best is None or s > best[0] + 1e-6:
                best = (s, p, loc, e)
            if need is not None and s >= need:
                break
        if best and need is not None and best[0] >= need or key not in ("site", "chuck", "bolt") and not placed and not any("围不住" in w for w in why):      # 三个点围不住重心的，四个可能围得住
            break
    out["seconds"][f"{label}模板（real）"] = round(time.perf_counter() - t0, 3)
    out["seconds"]["合计"] = round(out["seconds"].get("合计", 0.0) + time.perf_counter() - t0, 3)
    run = _template_run(best[1], best[2], lib["text"], comps) if best else None
    y = SB.summary(run, g)
    if run is None or not always and not (SB.passed(y) and not y["other_fails"] and not (run.get("drill") or {}).get("bad")):
        out["auto"][f"{key}_why"] = [f"放得下，但夹得住只有 {best[0]:.3g} 倍"] if best else list(dict.fromkeys(why))
        return out
    e = best[3]
    if not always:
        run["notes"].insert(0, (f"原来的方案要靠 {aux} 个辅助支承才夹得住，库里没有能用的" if aux else "原来的方案没过关") + f"，改按{label}的模板 {e['id']} 放件（ADR-0260 {adr}）")
    out["runs"]["real"] = run
    out["auto"] |= {"ok": True, "mode": e["mode"], "scheme_family": e["id"], "scheme_used": ["real"],
                    "why": [*out["auto"].get("why", []), f"按{label}的模板 {e['id']}（{e['name']}）直接放件（ADR-0260 {adr}）"]}
    for k in ("verdict", "stuck"):
        out.pop(k, None)
    return out


def rec_hole_len(rec: dict, hid: str) -> float:
    return next(f["length_mm"] for f in rec["features"] if f["id"] == hid)


def main() -> None:
    paths = sys.argv[1:] or corpus()
    cfg = settings()
    rp, rc = J.real_library()
    rows = []
    for p in paths:
        r = one(p, cfg, rp, rc, more=True)
        (OUT / f"{r['part']}_auto.json").write_text(json.dumps(r, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        st = {k: {n: it["status"] for n, it in v["items"].items()} for k, v in r["runs"].items()}
        rows.append({"part": r["part"], "class": r["code"]["shape_name"], "family": r["code"]["family"],
                     "preferred": r["code"]["preferred"], "mode": r["auto"].get("mode"), "ok": r["auto"]["ok"],
                     "why": r["auto"]["why"], "items": st, "seconds": r["seconds"]})
        print(r["part"], r["code"]["family"], r["auto"].get("mode"), r["seconds"].get("合计"), st.get("test", {}).get("装得上"))
    (OUT / "summary.json").write_text(json.dumps({"format": "fixture-auto-summary/1", "parts": rows}, ensure_ascii=False, indent=1) + "\n",
                                      encoding="utf-8")


if __name__ == "__main__":
    main()

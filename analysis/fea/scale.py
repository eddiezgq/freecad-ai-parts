"""算前估计与求解器选择：试算外推（细则-F3 第二节第 3、4 条，12-12 Eddie“按建议”）。

12-12 标定（docs/wenquest-fea/细则-F3.md 第六节 4）：跨零件只按节点数估不准（同样节点数，薄板的直接法比空心轴快 5 倍；
迭代法在空心轴上快 3 倍、在薄板上慢 20–30 倍），但同一个零件里耗时、内存随节点数 n 很规律。做法：
1. 正式网格先划一次（只划网格、数节点，不算）；节点数小于 PROBE_MIN_NODES 的直接算，不估。
2. 把各处网格尺寸放大约 6^(1/3) 倍，得到节点数约为正式 1/6 的试算网格；线性静力用直接法（SPOOLES）和
   ITERATIVE CHOLESKY 各算一次、记耗时与内存峰值；非线性只用直接法试算它的线性化版本（每个载荷增量大致解一次这样的方程）。
3. 外推到正式节点数：耗时 ∝ n^a（直接法的 a 随规模变，见 time_exponent），内存 ∝ n^b（EXPONENTS）。
4. 线性静力里直接法估计超过 ITER_WORTH_S、CHOLESKY 外推比直接法快 FASTER 倍以上、内存放得下就用它，否则用直接法；
   直接法放不下而 CHOLESKY 放得下也用它。迭代法的结果还要过反力平衡（solve.solve_bodies），不过就改直接法重算。
不联网、不调用 LLM。
"""

from __future__ import annotations

import copy
import math
import os

from analysis.fea import solve

PROBE_MIN_NODES = 80000          # 标定与验收：直接法 8 万节点约 20–35 秒（问也不问、也不值得换迭代法），再小的不试算
                                 # （12-12 原取 4 万：验证手册整套按顺序算多花 6 %，都花在 4–8 万节点那几题的试算上）
PROBE_FRACTION = 6.0             # 试算网格节点数约为正式的 1/6（耗时约为正式的 3 %）
ITER = "ITERATIVE CHOLESKY"
# 标定（细则-F3 第六节 4）：直接法内存指数 1.34（耗时指数随规模变，见 time_exponent；这里的 2.0 不用）；CHOLESKY 耗时指数各零件不同（RJ-201 1.36–1.50、J2-HSG 0.75–1.29、
# 薄板 1.47），取 1.3；内存 1.0
EXPONENTS = {"SPOOLES": (2.0, 1.34), ITER: (1.3, 1.0)}
FASTER = 1.5
ITER_WORTH_S = 60.0              # 直接法估计不到 1 分钟的不换迭代法：省不了多少，迭代法反力不平衡还得重算（12-12 厚壁圆筒题）
ITER_BUDGET, ITER_BUDGET_MIN_S = 3.0, 60.0   # 迭代法算到外推的 3 倍（至少 1 分钟）还没完：停下改直接法（细则-F3 第二节第 4 条）
ASK_SECONDS = 60.0
LEVELS_ASK_SECONDS = 300.0       # 收敛核查的加密层合计估计超过 5 分钟才问（主结果已有；F3 以前这些层 300 秒超时就放弃）               # 估计超过 1 分钟才在界面里问（细则-F3 第二节第 2 条）


class Declined(RuntimeError):
    """界面里看了估计、选了不算这一部分"""


_confirm = None


def set_confirm(fn) -> None:
    """界面给的确认回调 fn(pl, what) -> bool（在计算线程里调，界面自己转回界面线程并等人回答）；None：不问（AI、脚本、批量）"""
    global _confirm
    _confirm = fn


def time_exponent(solver: str, n_probe: int, n: int) -> float:
    """耗时指数。直接法的指数随规模变（标定：1–2 万节点 1.35，5–12 万 1.85，12–29 万 2.03；小模型固定开销占比大）：
    按试算与正式节点数的几何平均 n̄ 取 1.45 + 0.55·lg(n̄/3 万)/lg(20 万/3 万)，限在 1.3–2.0；迭代法取固定值"""
    if solver != "SPOOLES":
        return EXPONENTS.get(solver, EXPONENTS[ITER])[0]
    nbar = math.sqrt(max(n_probe, 1) * max(n, 1))
    e = 1.45 + 0.55 * math.log10(nbar / 3e4) / math.log10(2e5 / 3e4)
    return min(2.0, max(1.3, e))


def extrapolate(run: dict, n_probe: int, n: int, solver: str) -> dict:
    a = time_exponent(solver, n_probe, n)
    b = EXPONENTS.get(solver, EXPONENTS["SPOOLES"])[1]
    k = n / max(n_probe, 1)
    return {"seconds": run["seconds"] * k ** a, "mb": run["peak_mb"] * k ** b if run.get("peak_mb") else None}


def _probe_case(bodies: list, setup: dict) -> tuple[list, dict]:
    """试算用的线性化版本：去掉弹塑性、大变形（非线性每个增量大致解一次这样的方程）"""
    bs = copy.deepcopy(bodies)
    for b in bs:
        b.pop("plastic", None)
    st = {k: v for k, v in setup.items() if k not in ("keep_dir", "probes", "nlgeom", "solver", "solver_note", "iter_budget_s")}
    return bs, st


def probe(bodies: list, setup: dict, ccx: str, n_target: int, linear: bool) -> dict:
    bs, st = _probe_case(bodies, setup)
    sc = PROBE_FRACTION ** (1 / 3)
    n_p = solve.solve_bodies(bs, {**st, "dry": True, "probe_scale": sc}, ccx)["nodes"]
    ratio = n_target / max(n_p, 1)
    if not 3.0 <= ratio <= 12.0:                     # 曲率加密让节点数不按尺寸的三次方变：按实际比值再调一次
        sc *= (ratio / PROBE_FRACTION) ** (1 / 3)
    solvers = ["SPOOLES", ITER] if linear else ["SPOOLES"]
    solve.stage("算前试算（估计耗时与内存）")
    res = solve.solve_bodies(bs, {**st, "probe": solvers, "probe_scale": sc}, ccx)
    return {"nodes": res["nodes"], "scale": round(sc, 3), "runs": res["runs"]}


def plan(bodies: list, setup: dict, ccx: str) -> dict:
    """{nodes, linear_static, nonlinear, probe?, estimates?, solver?, seconds?, mb?, note?}；小模型不试算（没有 seconds）"""
    solve.stage("划分网格")
    d = solve.solve_bodies(bodies, {**setup, "dry": True}, ccx)
    out = {"nodes": d["nodes"], "linear_static": d["linear_static"], "nonlinear": d["nonlinear"]}
    if d.get("fast_contact"):                        # 接触快解法（细则-F24）：不用 CalculiX，也就不用试算；一步的耗时 × 要重放的步数
        steps = 1 + len(setup.get("history") or [])
        return {**out, "seconds": round(solve.fast_seconds(d["nodes"]) * steps, 1), "mb": round(solve.fast_mb(d["nodes"])), "fast_contact": True, "nonlinear": False}
    if d["nodes"] < PROBE_MIN_NODES or not (d["linear_static"] or d["nonlinear"]):
        return out
    pr = probe(bodies, setup, ccx, d["nodes"], d["linear_static"])
    out["probe"] = pr
    choose(out, d["nodes"])
    if os.environ.get("FAP_CCX_SOLVER"):             # 环境变量指定了求解器：照它（pick_solver 里用），只留估计
        out.pop("solver", None)
    return out


def choose(pl: dict, n: int) -> dict:
    """按试算外推到 n 个节点，选求解器；结果写回 pl（seconds、mb、solver、note、estimates）"""
    pr = pl["probe"]
    est = {sv: extrapolate(r, pr["nodes"], n, sv) for sv, r in pr["runs"].items() if r["ok"]}
    pl["estimates"] = {sv: {"seconds": round(e["seconds"], 1), "mb": round(e["mb"]) if e["mb"] else None} for sv, e in est.items()}
    if not est:
        return pl
    avail = solve.available_mb()

    def fits(sv, share):
        return avail is None or est[sv]["mb"] is None or est[sv]["mb"] <= share * avail

    sv = "SPOOLES" if "SPOOLES" in est else next(iter(est))
    note = ""
    if pl["linear_static"] and ITER in est and fits(ITER, solve.MEM_SHARE):
        if "SPOOLES" not in est or not fits("SPOOLES", solve.MEM_DIRECT_SHARE):
            sv, note = ITER, "直接法放不下，用迭代法 ITERATIVE CHOLESKY（预条件共轭梯度）"
        elif est["SPOOLES"]["seconds"] >= ITER_WORTH_S and est[ITER]["seconds"] * FASTER <= est["SPOOLES"]["seconds"]:
            sv = ITER
            note = (f"算前试算外推：迭代法 ITERATIVE CHOLESKY 约 {est[ITER]['seconds']:.0f} 秒，直接法约 "
                    f"{est['SPOOLES']['seconds']:.0f} 秒，用迭代法（应力与直接法差约万分之五，标定实测）")
    pl.update(solver=sv, note=note, seconds=round(est[sv]["seconds"], 1), mb=round(est[sv]["mb"]) if est[sv]["mb"] else None)
    pl["iter_budget_s"] = max(ITER_BUDGET_MIN_S, ITER_BUDGET * est[sv]["seconds"]) if sv == ITER else None
    return pl


def solver_setup(pl: dict) -> dict:
    """计划里给求解那一步的设置：求解器、说明、迭代法的时间预算"""
    if not pl.get("solver"):
        return {}
    out = {"solver": pl["solver"], "solver_note": pl.get("note") or ""}
    if pl.get("iter_budget_s"):
        out["iter_budget_s"] = round(pl["iter_budget_s"], 1)
    return out


def describe(pl: dict, what: str, tr=lambda x: x) -> str:
    """估计的一句话（界面确认框里用 tr = 界面的翻译函数，每一段分开翻）"""
    mins = pl["seconds"] / 60
    t = tr(f"约 {pl['seconds']:.0f} 秒") if mins < 2 else tr(f"约 {mins:.0f} 分钟")
    mem = tr(f"、内存约 {pl['mb'] / 1024:.1f} GB") if pl.get("mb") else ""
    per = tr("（这是每个载荷增量的耗时；弹塑性、大变形要算几十个增量，总时间由收敛情况定）") if pl.get("nonlinear") else ""
    return tr(what) + tr(f"：{pl['nodes']} 个节点，估计") + t + mem + per


def confirm(pl: dict, what: str, threshold: float = ASK_SECONDS) -> None:
    """估计超过 threshold（缺省 ASK_SECONDS）且界面在等着问：问；人说不算就抛 Declined。没有估计、或没人在旁边（AI、批量）就不问。
    回调拿到 (pl, what)，自己用 describe(pl, what, 翻译函数) 组句"""
    if _confirm is None or not pl.get("seconds") or pl["seconds"] < threshold:
        return
    if not _confirm(pl, what):
        raise Declined(f"看了估计（{describe(pl, what)}）选了不算")

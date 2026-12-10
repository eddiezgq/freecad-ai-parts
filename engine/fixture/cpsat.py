"""约束求解选柱（ADR-0218 第 4 节，S4）：一个零件位姿下，每个功能点选哪根元件柱，写成 CP-SAT 整数规划一次求解。
纯函数：本机求解，不联网、不调 AI。OR-Tools 没装时返回 None，调用方照旧用分支限界。

- 变量：每个槽（定位点、压紧区域、侧压点、液压支撑区域）的每根候选柱一个 0/1 变量；
- 约束：每槽选够要的根数；两根柱冲突（孔重用、包络干涉、转角缸扫掠）不能同时选——冲突表由调用方的几何函数
  两两预算（非线性的几何不进求解器）；每种元件用量不超过库存；
- 目标：元件件数最少。并列最优时不再细分（压紧点间距由调用方另行处理）；
- 无解时：每个槽挂一个假设变量，求解器报出互相冲突的最小一组槽（“不可满足核心”）；只在给的候选里成立；
- 超时：返回当前最好解并写明“没证到最优”；没找到解就照实说。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

TIME_LIMIT_S = 30.0          # 求解器的“确定性时间”上限（与机器负载无关，同样的输入同样的结果）
MAX_CANDIDATES = 3000        # 候选总数超过它就不建模（冲突表两两预算太大），调用方退回分支限界


@dataclass
class Selected:
    status: str                                        # optimal | feasible | infeasible | unknown
    cols: list = field(default_factory=list)
    count: int | None = None
    core: list[str] = field(default_factory=list)      # 无解时互相冲突的槽名
    note: str = ""
    pairs: int = 0                                     # 冲突对数（规模，调用方折算进搜索预算）


def available() -> bool:
    try:
        import ortools.sat.python.cp_model  # noqa: F401
    except ImportError:
        return False
    return True


def select(slots: Sequence[tuple[str, Sequence, int]], clash: Callable, counts: Callable, stock,
           time_limit_s: float = TIME_LIMIT_S, spread: Callable | None = None) -> Selected | None:
    """slots：[(槽名, 候选柱, 要几根)]；clash(a, b)：两根柱能不能同时选；counts(c)：柱用的元件 → 件数；stock：元件 → 库存。
    spread(a, b)：两根柱的压紧点间距（只对往下压的压紧柱给数，其余 None）；给了就在件数最少的解里再求最小间距最大
    （与分支限界的第二目标相同）。OR-Tools 没装、候选太多时返回 None"""
    try:
        from ortools.sat.python import cp_model
    except ImportError:
        return None
    if sum(len(c) for _, c, _ in slots) > MAX_CANDIDATES:
        return None
    m = cp_model.CpModel()
    xs: list[list] = []
    flat = []
    for si, (_, cands, _) in enumerate(slots):
        row = []
        for ci, c in enumerate(cands):
            v = m.NewBoolVar(f"s{si}c{ci}")
            row.append(v)
            flat.append((si, c, v))
        xs.append(row)
    # 槽与槽之间（同一槽里要几根的也算）两两冲突
    pairs = 0
    for i in range(len(flat)):
        _, a, va = flat[i]
        for j in range(i + 1, len(flat)):
            _, b, vb = flat[j]
            if a is b or clash(a, b):
                m.AddBoolOr([va.Not(), vb.Not()])
                pairs += 1
    use: dict[str, list] = {}
    for _, c, v in flat:
        for comp, n in counts(c).items():
            use.setdefault(comp, []).append((n, v))
    for comp, terms in use.items():
        m.Add(sum(n * v for n, v in terms) <= int(stock.get(comp, 0)))
    lits = []
    for si, (name, _, many) in enumerate(slots):
        lit = m.NewBoolVar(f"a{si}")
        m.Add(sum(xs[si]) == many).OnlyEnforceIf(lit)
        m.AddAssumption(lit)
        lits.append((lit, name))
    pieces = sum(c.count * v for _, c, v in flat)
    m.Minimize(pieces)
    sv = cp_model.CpSolver()
    sv.parameters.max_deterministic_time = time_limit_s
    sv.parameters.num_workers = 1                      # 单线程、固定种子、确定性时间：结果可复现
    sv.parameters.random_seed = 0
    st = sv.Solve(m)
    if st in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        cols = [c for _, c, v in flat if sv.Value(v)]
        n = sum(c.count for c in cols)
        if st == cp_model.OPTIMAL:
            note = "求解器证明了件数最少（在给的候选里）"
            press = [(c, v) for _, c, v in flat if spread is not None]
            dists = [(a, b, va, vb, spread(a, b)) for i, (a, va) in enumerate(press) for b, vb in press[i + 1:]]
            dists = [t for t in dists if t[4] is not None]
            if dists:                                  # 第二轮：件数固定为最优，最小压紧点间距最大
                m.Add(pieces == n)
                big = int(max(t[4] for t in dists) * 1000) + 1
                dmin = m.NewIntVar(0, big, "dmin")
                for a, b, va, vb, dd in dists:
                    m.Add(dmin <= int(dd * 1000) + big * (2 - va - vb))
                m.Maximize(dmin)
                if sv.Solve(m) in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                    cols = [c for _, c, v in flat if sv.Value(v)]
                    note += "；同样件数下压紧点最小间距取最大"
            return Selected("optimal", cols, n, pairs=pairs, note=note)
        lb = int(sv.BestObjectiveBound())
        return Selected("feasible", cols, n, pairs=pairs,
                        note=f"在 {time_limit_s:g} s 上限处停止：拼得出 {n} 件，没证到最优（下界 {lb} 件）")
    if st == cp_model.INFEASIBLE:
        idx = {lit.Index(): (lit, name) for lit, name in lits}
        core = [idx[i] for i in sv.SufficientAssumptionsForInfeasibility() if i in idx]
        # 缩到最小：逐个去掉一个假设再解，仍无解就不要它（求解器给的不一定最小）。只判可行，不带目标，上限短一些；
        # 试探判不出（UNKNOWN）的照保留，核心就不一定最小，照实写
        m.ClearObjective()
        sv.parameters.max_deterministic_time = min(time_limit_s, 5.0)
        unsure = False
        k = 0
        while k < len(core):
            trial = core[:k] + core[k + 1:]
            m.ClearAssumptions()
            m.AddAssumptions([lit for lit, _ in trial])
            r = sv.Solve(m)
            if r == cp_model.INFEASIBLE:
                core = trial
            else:
                unsure |= r != cp_model.FEASIBLE and r != cp_model.OPTIMAL
                k += 1
        core = [name for _, name in core]
        return Selected("infeasible", core=sorted(core), pairs=pairs,
                        note="在给的候选里无解；互相冲突的功能点：" + "、".join(sorted(core))
                             + ("（有的试探在上限内判不出，这一组不一定最小）" if unsure else ""))
    return Selected("unknown", pairs=pairs, note=f"在 {time_limit_s:g} s 上限处停止，没找到解（不等于拼不出）")


def tally(cols) -> Counter:
    out = Counter()
    for c in cols:
        for p in c.parts:
            out[p.elem.comp_id] += 1
    return out

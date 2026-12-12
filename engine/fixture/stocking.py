"""配库优化（ADR-0218 第 5 节，S5）：一批零件和工序（零件族），最少要备哪些元件、各几件，能覆盖全部工序。
纯函数：工序的拼装由调用方给的函数算（同一套确定性搜索），选方案用 OR-Tools CP-SAT 整数规划，本机求解，不联网、不调 AI。

做法：
1. **每道工序多个可行方案**（候选方案集）：
   - 默认方案：库里的件都给，搜索拼出的那个；
   - 逐种去掉：默认方案里用到的每一种元件，去掉这一种再拼一次（换别的件也拼得上，就多一个方案；不做同时去掉两种）；
   - 往已备的件收：解完一次整数规划后，每道工序只用“已备的那些型号、件数不超过已备的”再拼一次（再加一档：已备或已有的取大），
     拼出新方案就加进去再解，直到不再有新方案（方案集只增不减；某一轮没解出来或更差就保留上一轮的解）。
2. **在方案之间选**：每道工序选一个方案；每种元件要备的件数 y_t 不少于任何一组“同时装着”的工序用量之和
   （不同时装的工序轮流用同一批件，取各工序用量的最大值；同批并行的要相加）。
3. **目标**（按先后）：要新买的代价最少（价格到分；有价格按价格，价格缺就按件数，并写明“判不了价格”）→ 要备的总件数最少 → 型号种数最少。
   求解器与穷举用同一个整数目标（`_key`）。
4. **基线**：各工序默认方案的用量逐型号取最大值（同时装着的相加）——贪心。按同一目标比，结果不会比基线差（基线就是一个可行解）；有已有件或价格时，代价更低的解总件数可能比基线多。
5. **最优的口径**：求解器证明了的才说“最优”，而且只在候选方案集里成立；超时报当前最好解和上下界差。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

TIME_LIMIT_S = 30.0          # 求解器的“确定性时间”上限（同样的输入同样的结果）
MAX_ROUNDS = 5               # “往已备的件收”最多几轮
MAX_ENUM = 200000            # 没装 OR-Tools 时穷举的组合数上限

Bom = dict[str, int]


@dataclass
class Op:
    """一道工序：solve(库存) → 元件清单（元件 id → 件数），拼不出返回 None。库存是“这道工序最多能用的”"""

    name: str
    solve: Callable[[Mapping[str, int]], Bom | None]
    stock: dict[str, int]


@dataclass
class Plan:
    status: str                                         # optimal | feasible | unknown | infeasible
    pick: dict[str, Bom] = field(default_factory=dict)  # 工序 → 选的方案
    need: dict[str, int] = field(default_factory=dict)  # 元件 → 要备几件
    buy: dict[str, int] = field(default_factory=dict)   # 元件 → 要新买几件（扣掉已有）
    total: int = 0
    baseline: dict[str, int] = field(default_factory=dict)
    baseline_total: int = 0
    options: dict[str, list[Bom]] = field(default_factory=dict)
    cost: float | None = None                           # 新买的代价（价格全有时）
    gap: str = ""                                       # 没证到最优时的上下界差
    notes: list[str] = field(default_factory=list)


def need_of(picks: Mapping[str, Bom], groups: Sequence[Sequence[str]]) -> dict[str, int]:
    """选定方案下每种元件要备几件：同一组（同时装着）里相加，组与组之间取最大"""
    out: dict[str, int] = {}
    for g in _groups(picks, groups):
        s: dict[str, int] = {}
        for op in g:
            for t, n in picks[op].items():
                s[t] = s.get(t, 0) + n
        for t, n in s.items():
            out[t] = max(out.get(t, 0), n)
    return dict(sorted(out.items()))


def _groups(ops, groups):
    """同时装着的组；没写进任何组的工序自成一组"""
    seen = {o for g in groups for o in g}
    return [list(g) for g in groups] + [[o] for o in ops if o not in seen]


def options(op: Op) -> list[Bom]:
    """一道工序的初始方案集：默认方案，加上逐种去掉默认方案里一种元件再拼出的方案（去重，按出现先后）"""
    first = op.solve(dict(op.stock))
    if first is None:
        return []
    out = [first]
    for t in sorted(first):
        st = dict(op.stock)
        st[t] = 0
        b = op.solve(st)
        if b is not None and b not in out:
            out.append(b)
    return out


def plan(ops: Sequence[Op], groups: Sequence[Sequence[str]] = (), held: Mapping[str, int] | None = None,
         price: Mapping[str, float] | None = None, rounds: int = MAX_ROUNDS,
         time_limit_s: float = TIME_LIMIT_S) -> Plan:
    """ops：零件族的各道工序；groups：同时装着的工序组（工序名）；held：已有的件；price：元件 → 单价（到分，缺的按件数）。
    求解器每轮的上限是 time_limit_s，最多 rounds + 1 轮"""
    names = [op.name for op in ops]
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup:
        raise ValueError(f"工序名重复：{'、'.join(dup)}")
    unknown = sorted({n for g in groups for n in g if n not in names})
    if unknown:
        raise ValueError(f"同时装着的组里有不认识的工序：{'、'.join(unknown)}")
    groups = [list(dict.fromkeys(g)) for g in groups]   # 组内同一工序只算一次
    for t, v in (price or {}).items():
        if not math.isfinite(v) or v < 0:
            raise ValueError(f"{t} 的价格不对：{v}")
    held = dict(held or {})
    notes: list[str] = []
    opts: dict[str, list[Bom]] = {}
    for op in ops:
        opts[op.name] = options(op)
    bad = [n for n, o in opts.items() if not o]
    if bad:
        return Plan("infeasible", options=opts, notes=[f"这些工序用给的库拼不出，配库无从谈起：{'、'.join(bad)}"])
    base = need_of({n: o[0] for n, o in opts.items()}, groups)
    types = sorted({t for o in opts.values() for b in o for t in b})
    if price is not None and all(t in price for t in types):
        cents = {t: round(float(price[t]) * 100) for t in types}
        priced = True
    else:
        cents = {t: 1 for t in types}
        priced = False
        miss = [t.rsplit(".", 1)[-1] for t in types if price is None or t not in price]
        notes.append(f"价格缺（{'、'.join(miss[:5])}{' 等' if len(miss) > 5 else ''}），新买的代价判不了，只按件数优化")
    res = None
    for k in range(rounds + 1):
        r = _choose(opts, groups, held, cents, time_limit_s)
        if r is None or r[0] not in ("optimal", "feasible"):
            if res is not None:                          # 这一轮没解出来：保留上一轮的解
                notes.append("“往已备的件收”后的一轮在上限内没解出来，用的是上一轮的解")
            else:
                res = r
            break
        if res is None or _key(r[2], held, cents) <= _key(res[2], held, cents):
            res = r
        need = res[2]
        grew = False
        for op in ops:                                   # 往已备的件收：只用已备（或已有）的型号、件数不超过它
            for cap in (need, {t: max(need.get(t, 0), held.get(t, 0)) for t in set(need) | set(held)}):
                st = {t: min(op.stock.get(t, 0), cap.get(t, 0)) for t in op.stock}
                b = op.solve(st)
                if b is not None and b not in opts[op.name]:
                    opts[op.name].append(b)
                    grew = True
        if not grew:
            break
        if k == rounds:
            notes.append(f"“往已备的件收”做满 {rounds} 轮后还有新方案，没再解：结果只在前面的方案集里成立")
    if res is None:
        return Plan("unknown", options=opts, baseline=base, baseline_total=sum(base.values()),
                    notes=[*notes, "没装 OR-Tools，组合太多又穷举不完：只给基线（各工序默认方案逐型号取最大）"])
    status, pick, need, gap = res
    if status not in ("optimal", "feasible"):
        return Plan(status, options=opts, baseline=base, baseline_total=sum(base.values()), gap=gap,
                    notes=[*notes, gap or "在给的方案集里没找到解"])
    buy = {t: n - held.get(t, 0) for t, n in need.items() if n > held.get(t, 0)}
    total = sum(need.values())
    cost = sum(cents[t] * n for t, n in buy.items()) / 100 if priced else None
    if status == "optimal":
        notes.append("求解器证明了最优（只在候选方案集里成立：每道工序的方案是搜索给的，不是全部可能的夹具）")
    if _key(need, held, cents) > _key(base, held, cents):  # 不该发生：基线本身就是可行解（按同一目标比）
        notes.append(f"异常：优化结果按目标比基线差（{total} 件，基线 {sum(base.values())} 件）")
    return Plan(status, pick, need, buy, total, base, sum(base.values()), opts, cost, gap, notes)


def _key(need: Mapping[str, int], held: Mapping[str, int], cents: Mapping[str, int]) -> tuple[int, int, int]:
    """目标（字典序）：新买的代价（分；价格缺时为新买件数）→ 要备的总件数 → 型号种数"""
    return (sum(cents[t] * max(0, n - held.get(t, 0)) for t, n in need.items()),
            sum(need.values()), sum(1 for n in need.values() if n > 0))


def _choose(opts: Mapping[str, list[Bom]], groups, held, cents, time_limit_s):
    """在方案集里选：(状态, 工序 → 方案, 元件 → 要备几件, 上下界差说明)；OR-Tools 没装且穷举不完时 None"""
    try:
        from ortools.sat.python import cp_model
    except ImportError:
        return _enumerate(opts, groups, held, cents)
    names = sorted(opts)
    types = sorted({t for o in opts.values() for b in o for t in b})
    m = cp_model.CpModel()
    x = {(n, i): m.NewBoolVar(f"x{a}_{i}") for a, n in enumerate(names) for i in range(len(opts[n]))}
    for n in names:
        m.AddExactlyOne(x[n, i] for i in range(len(opts[n])))
    ub = {t: sum(max(b.get(t, 0) for b in opts[n]) for n in names) for t in types}
    y = {t: m.NewIntVar(0, ub[t], f"y{k}") for k, t in enumerate(types)}
    z = {t: m.NewBoolVar(f"z{k}") for k, t in enumerate(types)}
    buy = {t: m.NewIntVar(0, ub[t], f"b{k}") for k, t in enumerate(types)}
    for g in _groups(names, groups):
        for t in types:
            m.Add(y[t] >= sum(b.get(t, 0) * x[n, i] for n in g for i, b in enumerate(opts[n])))
    for t in types:
        m.Add(y[t] <= ub[t] * z[t])
        m.Add(buy[t] >= y[t] - int(held.get(t, 0)))
    # 字典序目标：新买代价 → 总件数 → 型号种数（整数化；代价放大到分，权重保证前一项严格优先）
    c = cents
    w3 = 1
    w2 = len(types) + 1
    w1 = w2 * (sum(ub.values()) + 1)
    obj = w1 * sum(c[t] * buy[t] for t in types) + w2 * sum(y.values()) + w3 * sum(z.values())
    m.Minimize(obj)
    sv = cp_model.CpSolver()
    sv.parameters.max_deterministic_time = time_limit_s
    sv.parameters.num_workers = 1                        # 单线程、固定种子：结果可复现
    sv.parameters.random_seed = 0
    st = sv.Solve(m)
    if st not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return ("unknown", {}, {}, f"在 {time_limit_s:g} s 上限处停止，没找到解") if st != cp_model.INFEASIBLE else \
            ("infeasible", {}, {}, "")
    pick = {n: opts[n][next(i for i in range(len(opts[n])) if sv.Value(x[n, i]))] for n in names}
    need = need_of(pick, groups)
    gap = ""
    if st == cp_model.FEASIBLE:
        k0 = _key(need, held, c)
        lb = int(sv.BestObjectiveBound()) // w1          # 加权目标的下界折回“新买代价”那一项
        gap = (f"在 {time_limit_s:g} s 上限处停止，没证到最优：当前解新买代价 {k0[0]}、要备 {k0[1]} 件；"
               f"新买代价下界 {lb}（价格齐时单位是分，缺价格时是件）")
    return ("optimal" if st == cp_model.OPTIMAL else "feasible", pick, need, gap)


def _enumerate(opts, groups, held, cents):
    """没装 OR-Tools：组合不多时穷举，结果同样是候选集里的最优"""
    names = sorted(opts)
    n = 1
    for k in names:
        n *= len(opts[k])
    if n > MAX_ENUM:
        return None
    best = None
    for combo in itertools.product(*(range(len(opts[k])) for k in names)):
        pick = {k: opts[k][i] for k, i in zip(names, combo)}
        need = need_of(pick, groups)
        key = _key(need, held, cents)                   # 与求解器同一个目标
        if best is None or key < best[0]:
            best = (key, pick, need)
    return ("optimal", best[1], best[2], "")

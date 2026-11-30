"""串联臂选型的迭代顺序：从末端到根部逐个选（问渠 CAD 0.6 细则第 8 项，《多体动力学》书第 41 章线索第 70 条）。

串联臂里一个关节的模组质量只加大比它近（靠根部）的关节的载荷，耦合是“下三角”的。所以按末端 → 根部的顺序选，
每选好一个就把它的质量带给下一个，一遍就选完；再走一遍确认不变（壳体随模组变大、模组组跨几个关节时，确认这一遍会发现）。
原来的做法是每轮所有关节同时按上一轮的质量重选（Jacobi），远端质量要一轮一轮传到根部，最多要 4 轮。

热启动（从给定的质量出发）时报“选不出”之前，先从零模组质量再确认一次：书里从“全部最重”出发，0–12 kg 的 25 种负载里
15 种第一轮就报供不了，其实有解。

纯函数：载荷怎么算、怎么选都由调用方给。
"""

from __future__ import annotations

from collections.abc import Callable, Hashable, Mapping, Sequence

MAX_PASSES = 4


def sequential(order: Sequence[Hashable], requirement: Callable[[Mapping, Hashable], object],
               choose: Callable[[Hashable, object], tuple[object, float | None]], *,
               start: Mapping | None = None, max_passes: int = MAX_PASSES) -> dict:
    """order：从末端到根部的键；requirement(质量表, 键) → 需求；choose(键, 需求) → (选中的, 模组质量 kg)，选不出时 (None, None)。

    返回 {"status": "pass" | "fail" | "not_converged", "passes": [每遍 {"masses_kg": 开始时的质量, "picks": {键: 选中的}}],
          "picks", "masses_kg", "requirements", "failed": 选不出的键, "restarted": 是否从零重新确认过}
    """
    def run(masses0: Mapping) -> dict:
        masses = dict(masses0)
        passes: list[dict] = []
        prev = None
        for _ in range(max_passes):
            at_start = dict(masses)
            picks, reqs = {}, {}
            for key in order:
                req = requirement(masses, key)
                pick, mass = choose(key, req)
                reqs[key] = req
                if pick is None or mass is None:
                    passes.append({"masses_kg": at_start, "picks": {**picks, key: None}})
                    return {"status": "fail", "passes": passes, "picks": picks, "masses_kg": masses,
                            "requirements": reqs, "failed": key}
                picks[key], masses[key] = pick, float(mass)
            passes.append({"masses_kg": at_start, "picks": dict(picks)})
            if masses == at_start and picks == prev:
                return {"status": "pass", "passes": passes, "picks": picks, "masses_kg": masses,
                        "requirements": reqs, "failed": None}
            prev = picks
        return {"status": "not_converged", "passes": passes, "picks": picks, "masses_kg": masses,
                "requirements": reqs, "failed": None}

    first = run(start or {})
    if first["status"] == "fail" and any(v for v in (start or {}).values()):
        again = run({})
        again["restarted"] = True
        again["warm_start_failure"] = first["failed"]
        return again
    first["restarted"] = False
    return first


def distal_first(groups: Mapping[Hashable, Sequence[str]], chain: Sequence[str]) -> list[Hashable]:
    """模组组按组里最靠末端的关节排序，末端的在前（chain：关节从根部到末端）"""
    pos = {j: i for i, j in enumerate(chain)}
    return sorted(groups, key=lambda g: -max(pos.get(j, -1) for j in groups[g]))

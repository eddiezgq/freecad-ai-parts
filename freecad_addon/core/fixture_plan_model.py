"""“组合夹具”面板的数据与操作（ADR-0164 第 5a 节）：零件、候选、定位点表、校核表。纯 Python，不依赖 FreeCAD 与 Qt；
界面在 gui/fixture_panel.py。AI 只出候选（assist/fixture_design.py），判定全在 engine/fixture/plan.py；人在这里选、改、重新校核。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

from engine.fixture import plan as P

COLORS = {"pass": "#2e7d32", "warn": "#b28704", "unknown": "#b28704", "fail": "#c62828", "not_applicable": "#666666"}
VERDICT = {"pass": "通过", "warn": "警告", "unknown": "判不了", "fail": "不通过", "not_applicable": "不适用"}
CHECK_NAMES = {"结构": "结构（3-2-1、面、压紧方向）", "F1": "F1 定位确定", "F2": "F2 定位点在哪", "F5": "F5 拼得出来",
               "F4": "F4 可达与不碰", "F3": "F3 夹紧平衡"}


@dataclass
class PlanModel:
    part: P.PartDef | None = None
    plates: list = field(default_factory=list)
    stock: dict = field(default_factory=dict)
    comps: dict = field(default_factory=dict)
    settings: P.Settings = field(default_factory=P.Settings)
    candidates: list[P.Candidate] = field(default_factory=list)
    current: int = 0
    evaluation: P.Evaluation | None = None
    ai_log: list[str] = field(default_factory=list)

    @classmethod
    def from_case(cls, part_file: Path, stock_file: Path | None = None) -> PlanModel:
        from assist import fixture_design as D

        plates, stock, comps, settings = D.load_stock(stock_file or D.CASES / "stock.json")
        return cls(D.load_part(part_file), plates, stock, comps, settings)

    # ---------------------------------------------------------------- 候选
    @property
    def candidate(self) -> P.Candidate | None:
        return self.candidates[self.current] if 0 <= self.current < len(self.candidates) else None

    def set_candidates(self, cands: list[P.Candidate]) -> None:
        self.candidates, self.current, self.evaluation = list(cands), 0, None

    def choose(self, k: int) -> None:
        if not 0 <= k < len(self.candidates):
            raise IndexError(f"没有第 {k + 1} 个候选")
        self.current, self.evaluation = k, None

    def run_ai(self, client, model: str | None = None) -> dict:
        """AI 出候选（含改一次）；把各轮里结构上读得懂的候选都放进列表，过校核的排前面"""
        from assist import fixture_design as D

        res = D.design(self.part, client, self.plates, self.stock, self.comps, self.settings, model=model or D.DEFAULT_MODEL)
        found = []
        for rd in res["rounds"]:
            for e in rd["candidates"]:
                try:
                    found.append((not e["passed"], P.candidate_from_tool(e["candidate"])))
                except ValueError:
                    continue
        found.sort(key=lambda t: t[0])
        self.set_candidates([c for _, c in found])
        self.ai_log = [(f"第一个候选{'直接过' if res['first_candidate_passed'] else '没过'}；"
                        f"{'有候选过校核' if res['passed_after_revision'] else '改一次后仍没有候选过'}")]
        return res

    # ---------------------------------------------------------------- 人改
    def rows(self) -> list[list[str]]:
        """定位点表：点名、面、x、y、z"""
        c = self.candidate
        return [[p.name, p.face, *(f"{v:.15g}" for v in p.point)] for p in (c.points if c else [])]   # 不舍入

    def set_point(self, name: str, face: str, xyz) -> None:
        c = self.candidate
        if c is None:
            raise ValueError("还没有候选")
        try:
            xyz = tuple(float(v) for v in xyz)
        except (TypeError, ValueError):
            raise ValueError(f"点 {name} 的位置要填数字") from None
        if len(xyz) != 3 or not all(math.isfinite(v) for v in xyz):
            raise ValueError(f"点 {name} 的位置要三个有限数")
        self.candidates[self.current] = P.edit(c, {name: (face, xyz)})
        self.evaluation = None

    def set_fields(self, **changes) -> None:
        c = self.candidate
        if c is None:
            raise ValueError("还没有候选")
        self.candidates[self.current] = P.edit(c, **changes)
        self.evaluation = None

    # ---------------------------------------------------------------- 校核
    def check(self) -> P.Evaluation:
        if self.part is None or self.candidate is None:
            raise ValueError("先选零件、出候选")
        self.evaluation = P.evaluate(self.candidate, self.part, self.plates, self.stock, self.comps, self.settings)
        return self.evaluation

    def check_rows(self) -> list[tuple[str, str, str, str]]:
        """校核表：项目、结论、说明、颜色"""
        ev = self.evaluation
        if ev is None:
            return []
        out = []
        for k, r in ev.results.items():
            msg = "；".join(f.message for f in r.findings) or (r.reason or "")
            out.append((CHECK_NAMES.get(k, k), VERDICT.get(r.status, r.status), msg, COLORS.get(r.status, "#000000")))
        return out

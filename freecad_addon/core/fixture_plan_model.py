"""“组合夹具”面板的数据与操作（ADR-0164 第 5a、11 节）：零件、候选、定位点表、校核表；接企业目录后还有库存台账、
夹具记录、相似零件找旧夹具。纯 Python，不依赖 FreeCAD 与 Qt；界面在 gui/fixture_panel.py。AI 只出候选
（assist/fixture_design.py），判定全在 engine/fixture/（plan、inventory、similar）；人在这里选、改、重新校核、存、装、拆。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

from engine.fixture import inventory as I
from engine.fixture import plan as P
from engine.fixture import similar as S

COLORS = {"pass": "#2e7d32", "warn": "#b28704", "unknown": "#b28704", "fail": "#c62828", "not_applicable": "#666666"}
VERDICT = {"pass": "通过", "warn": "警告", "unknown": "判不了", "fail": "不通过", "not_applicable": "不适用"}
CHECK_NAMES = {"结构": "结构（3-2-1、面、压紧方向）", "F1": "F1 定位确定", "F2": "F2 定位点在哪", "F5": "F5 拼得出来",
               "F4": "F4 可达与不碰", "F3": "F3 夹紧平衡",
               "F8 条件": "F8 条件（拧紧力矩、允许载荷、侧向力、保持力）", "F8 自锁": "F8 自锁（斜楔、偏心、螺旋）",
               "F9 受力": "F9 受力（弹性接触分力）"}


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
    store: object | None = None                      # kb.fixture_store.FixtureStore：接了企业目录才有
    all_plates: list = field(default_factory=list)   # 元件库里的全部底板（plates 只留在库的）
    matches: list = field(default_factory=list)      # 找旧夹具的结果（similar.Match）
    reuse: S.Reuse | None = None
    file_stock: dict = field(default_factory=dict)   # 元件库文件里的件数（第一次接台账时按它入库）

    @classmethod
    def from_case(cls, part_file: Path, stock_file: Path | None = None) -> PlanModel:
        from assist import fixture_design as D

        plates, stock, comps, settings = D.load_stock(stock_file or D.CASES / "stock.json")
        return cls(D.load_part(part_file), plates, stock, comps, settings, file_stock=dict(stock))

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

    # ---------------------------------------------------------------- 企业目录：台账、记录（ADR-0164 第 11 节）
    def attach(self, root: Path, operator: str | None = None) -> None:
        """接企业目录。台账还没有时，按元件库文件的件数入库（底板每块 1 件），要写操作人"""
        from kb.fixture_store import FixtureStore

        st = FixtureStore(Path(root))
        if not self.all_plates:
            self.all_plates = list(self.plates)
        if not self.file_stock:
            self.file_stock = dict(self.stock)
        if not st.lines():
            if not (operator and operator.strip()):
                raise ValueError("企业目录里还没有台账：第一次接要写操作人，程序按元件库文件的件数入库（底板每块 1 件）")
            items = {**{k: v for k, v in self.file_stock.items() if v > 0}, **{p["id"]: 1 for p in self.all_plates}}
            st.receive(items, operator, "接台账：按元件库文件的件数入库，底板每块 1 件")
        self.store = st
        self._sync()

    def _need_store(self):
        if self.store is None:
            raise ValueError("还没接企业目录（库存台账、夹具记录放在那里）")
        return self.store

    def _sync(self) -> None:
        """拼装用的件数改用台账算出来的现有库存（在用的已扣掉）；底板只留在库的"""
        have = self._need_store().stock()
        self.stock = {k: have.get(k, 0) for k in self.comps}
        self.plates = I.usable_plates(self.all_plates, have)
        self.evaluation = None

    def save_record(self, released_by: str, revision: str = "", programs=(), features=None,
                    supersedes: str | None = None) -> str:
        """当前候选校核通过才能存；存了就冻结。supersedes 给旧记录号时存成它的新版本。返回记录号"""
        st = self._need_store()
        ev = self.evaluation
        if ev is None or self.candidate is None:
            raise ValueError("先校核，通过了才能存")
        rid = st.next_id()
        version = int(st.record(supersedes)["version"]) + 1 if supersedes else 1
        rec = I.build_record(rid, self.part, self.candidate, self.settings, ev, self.comps, self.all_plates, released_by,
                             _now(), revision=revision, features=features, programs=programs, version=version,
                             supersedes=supersedes)
        st.save(rec)
        return rid

    def mount(self, record_id: str, operator: str) -> None:
        self._need_store().mount(record_id, operator)
        self._sync()

    def dismount(self, record_id: str, operator: str, damaged=None) -> None:
        self._need_store().dismount(record_id, operator, damaged)
        self._sync()

    def records(self) -> list[tuple[str, str, str]]:
        """记录表：记录号、零件、状态（已放行 / 在用 / 已拆；被新版本取代的写明）"""
        st = self._need_store()
        lines = st.lines()
        by = st.superseded_by()
        return [(r["id"], r["part"]["name"], f"已被 {by[r['id']]} 取代" if r["id"] in by
                 else I.STATE_TEXT[I.state(lines, r["id"])]) for r in st.records()]

    def inventory_rows(self) -> list[tuple[str, int]]:
        """库存表：元件 id、在库件数（台账逐行相加；在用的已扣掉）"""
        have = self._need_store().stock()
        ids = sorted({*have, *self.comps, *(p["id"] for p in self.all_plates)})
        return [(k, have.get(k, 0)) for k in ids]

    def find_old(self, top: int = 5, features=None) -> list:
        """按形状相近排旧夹具（不用大模型）；能不能用要 use_old 重新校核"""
        if self.part is None:
            raise ValueError("先打开零件")
        st = self._need_store()
        self.matches = S.rank(self.part, st.records(), features, top=top, mounted=I.in_use(st.lines()))
        return self.matches

    def use_old(self, record_id: str) -> S.Reuse:
        """拿旧夹具给当前零件用：按新零件全套校核；拼得出就把换过来的候选放到第一个"""
        if self.part is None:
            raise ValueError("先打开零件")
        rec = self._need_store().record(record_id)
        ru = S.reuse(rec, self.part, self.plates, self.stock, self.comps, self.settings)
        self.reuse = ru
        if ru.candidate is not None:                   # 之前从旧夹具换过来的候选去掉，不重复堆
            self.candidates = [ru.candidate, *(c for c in self.candidates if not c.reason.startswith("由旧夹具换过来"))]
            self.current = 0
            self.evaluation = ru.evaluation
        return ru


def _now() -> str:
    from kb.fixture_store import now

    return now()

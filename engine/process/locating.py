"""逐道定位误差（ADR-0164 第 13.2.2 节 B1c 第 2 步，分方案见“B1c-2 分方案”）。纯函数，不联网、不调 LLM、不读模型。

每条工步“做完即应满足”的特性（`realizes`），按做出它的那一步写的基准（`datums`，本装夹的哪几条定位）由程序分类：

- unrelated   与定位无关：没有基准体系的形状公差、粗糙度、配合、单个要素的尺寸，记 0；
- text        只有文字说明：零件要求里没有可算的公差，本步不算，列进缺数据清单（B1c-4 逐条看）；
- same_setup  同一次装夹：被测要素和基准要素都在这一次装夹里做成，定位误差 0（教材规则）；
- coincident  基准重合：基准要素就是这一步按的定位（或反过来：被测要素是定位面、基准在这一步做成），ΔB = 0，只算 ΔY；
- measured    在机测量 / 找正建基准：被测要素与基准之间靠 probed / aligned 联系（做出那一侧的工步按了这条定位），误差项外推；
- chain       基准不重合：基准在另一次装夹做成、这一步又没按它定位，要经工序尺寸链，交 B1c-3，这里判不了。

ΔY 的算法：
- 平面、点支承：每个支承沿法向 ±（等高误差 / 2 + 定位面平面度 / 2 + 夹具定位面平面度 / 2）独立取；要素上一点的偏移系数是
  支承的重心坐标（多于三个支承时零件落在其中三个上，取每三点组合里最坏的）。没给支承位置就判不了，下限按系数和为 1 算；
  定位方式写“平面”（夹具平面）又没写支承点时，夹具平面的平面度也要给；
- 圆柱销、涨销（基准就是这个孔）：孔心偏移 ≤ 直径间隙上限 / 2；
- 几个定位一起作基准（平面 + 销、削边销的转角）：要用 A2 的雅可比法合成，本步判不了；
- 在机测量：轴线过两个测点圆心，要素在轴线参数 t 处，`applies_to` 指第一个测点的误差项系数 1 − k、第二个的系数 k，
  k = (t − t₁) / (t₂ − t₁)；不写 `applies_to` 的作用在整个基准上，系数 1（ADR-0191 修订 2）；找正（没有测点）各项系数 1。
  只算这条定位 `directions` 写的方向。
- 宽度带写了方向（`zone_direction`，ADR-0199）：平面支承的偏移乘以方向与支承法向夹角的余弦；在机测量只看这一个方向。

判定同 ADR-0164 第 13.2.1 节第 2 条（`locerr.judge`，极值法，ΔD ≤ T/3 通过）；概率法（各项单独造成的量平方和开方）并列，只作参考。
Ø 公差带、尺寸、宽度带都按 2 × 偏移。机床、刀具、热漂移、分度、夹紧变形、夹具对机床的误差不是定位误差，不算。

待定项（ADR-0191 修订 1）：引用到这条特性、它的要素、指到它的要素的工序尺寸，或只写了这道工序号的，都列在这一行；
靠定位算出数的行（基准重合、在机测量、基准不重合）因此判 unknown；同一次装夹的行只列出、不改判定——同一次装夹定位误差为 0，
与怎么定位、孔做多大无关；会改变“是不是同一次装夹”的待定项（如合件工序 80 是否不卸件）只可能让“基准不重合”变成“同一次装夹”，不会反过来。
零件要求里的待定项涉及这条特性的（`req_questions`，如公差带形状、基准体系没定）：哪一类都判 unknown——基准体系一变，
“同一次装夹”也可能变成“基准重合”（B1c-4c）。
"""

from __future__ import annotations

import itertools
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from engine.process.check import PLANE_METHODS, _Ctx
from engine.result import FAIL, NA, PASS, UNKNOWN, WARN, Finding, worst
from engine.workholding.linalg import cross, dot, norm, sub, unit
from engine.workholding.locerr import FRACTION, judge

UNRELATED, TEXT, SAME_SETUP, COINCIDENT, MEASURED, CHAIN = "unrelated", "text", "same_setup", "coincident", "measured", "chain"
CLASS_TEXT = {UNRELATED: "与定位无关", TEXT: "只有文字说明", SAME_SETUP: "同一次装夹", COINCIDENT: "基准重合",
              MEASURED: "在机测量 / 找正", CHAIN: "基准不重合"}
LOCATING_CLASSES = {COINCIDENT, MEASURED, CHAIN}
NO_DATUM_TYPES = {"roughness", "note", "fit"}
PIN_METHODS = {"round_pin", "expanding_pin"}
ORIENTATION_SYMBOLS = {"parallelism", "perpendicularity", "angularity"}
AXES = {"x": (1.0, 0.0, 0.0), "y": (0.0, 1.0, 0.0), "z": (0.0, 0.0, 1.0)}
EPS = 1e-9


@dataclass
class Term:
    """一个误差项对这条要求的贡献：半宽 × |系数|（偏移，单边）。"""

    name: str
    half_mm: float | None
    coef: float
    source: str
    kind: str = ""

    def to_dict(self) -> dict:
        d = {"name": self.name, "half_mm": self.half_mm, "coef": round(self.coef, 6), "source": self.source}
        if self.kind:
            d["kind"] = self.kind
        if self.half_mm is not None:
            d["offset_mm"] = round(self.half_mm * abs(self.coef), 6)
        return d


@dataclass
class Row:
    char: str
    op: int
    setup: str
    step: str
    cls: str
    reason: str
    tol_mm: float | None = None
    delta_mm: float | None = None        # 极值法 ΔD
    rss_mm: float | None = None          # 概率法，只作参考
    lower_mm: float | None = None        # 缺数据时：缺的按 0 算的下限
    terms: list[Term] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    questions: list[str] = field(default_factory=list)      # 引到这一行的待定项
    op_questions: list[str] = field(default_factory=list)   # 只写了工序号的待定项
    req_questions: list[str] = field(default_factory=list)  # 零件要求里涉及这条特性的待定项（哪一类都按它判 unknown）
    status: str = NA
    message: str = ""

    @property
    def ratio(self) -> float | None:
        if self.delta_mm is None or not self.tol_mm:
            return None
        return self.delta_mm / self.tol_mm

    def to_dict(self) -> dict:
        d = {"char": self.char, "op": self.op, "setup": self.setup, "step": self.step, "class": self.cls,
             "class_text": CLASS_TEXT[self.cls], "reason": self.reason, "status": self.status, "message": self.message}
        for k in ("tol_mm", "delta_mm", "rss_mm", "lower_mm"):
            v = getattr(self, k)
            if v is not None:
                d[k] = round(v, 6)
        if self.ratio is not None:
            d["ratio"] = round(self.ratio, 4)
        if self.terms:
            d["terms"] = [t.to_dict() for t in self.terms]
        for k in ("missing", "questions", "op_questions", "req_questions"):
            if getattr(self, k):
                d[k] = list(getattr(self, k))
        return d


@dataclass
class F7Report:
    rows: list[Row]

    @property
    def status(self) -> str:
        return worst(r.status for r in self.rows)

    def counts(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for r in self.rows:
            out.setdefault(r.cls, {}).setdefault(r.status, 0)
            out[r.cls][r.status] += 1
        return out

    def to_dict(self) -> dict:
        return {"status": self.status, "counts": self.counts(), "rows": [r.to_dict() for r in self.rows]}


# ---------------------------------------------------------------- 数据索引
class _Index:
    def __init__(self, plan: Mapping, reqs: Mapping[str, Mapping]):
        self.ctx = _Ctx(plan, reqs)
        self.chars: dict[str, dict] = {}
        self.feats: dict[str, dict] = {}
        self.datums: dict[str, dict[str, list[str]]] = {}
        self.systems: dict[str, dict[str, list[str]]] = {}
        for wid, doc in reqs.items():
            for c in doc.get("characteristics", []):
                self.chars[f"{wid}:{c['id']}"] = c
            for f in doc.get("features", []):
                self.feats[f"{wid}:{f['id']}"] = f
            self.datums[wid] = {d["label"]: [f"{wid}:{x}" for x in ([d["feature"]] if "feature" in d else d["features"])]
                                for d in doc.get("datums", [])}
            self.systems[wid] = {s["id"]: list(s["refs"]) for s in doc.get("datum_systems", [])}
        for a in plan.get("aux_features", []):
            self.feats.setdefault(f"{a['workpiece']}:{a['id']}", a)
        self.finished: dict[tuple[int, str], set] = {}
        for op in plan.get("operations", []):
            for s in op.get("setups", []):
                ks: set = set()
                for st in s["steps"]:
                    for p in st.get("produces", []):
                        if p["state"] == "finish":
                            ks |= self.ctx.keys(p["feature"])
                self.finished[(op["seq"], s["id"])] = ks
        self.questions = plan.get("open_questions", [])
        self.req_questions: dict[str, list[str]] = {}       # 特性 → 零件要求里涉及它的待定项（写成“p Q6”）
        for wid, doc in reqs.items():
            for q in doc.get("open_questions", []):
                for cid in q.get("characteristics", []):
                    self.req_questions.setdefault(f"{wid}:{cid}", []).append(f"{wid} {q['id']}")
        self.dim_feats: dict[str, list[str]] = {}
        for b in plan.get("blanks", []):
            for d in b["dims"]:
                self.dim_feats[f"{b['workpiece']}:{d['id']}"] = list(d.get("features", [])) + list(d.get("from", []))
        for op in plan.get("operations", []):
            for s in op.get("setups", []):
                for st in s["steps"]:
                    for d in st.get("process_dims", []):
                        self.dim_feats[f"{op['workpiece']}:{d['id']}"] = list(d.get("features", [])) + list(d.get("from", []))

    def keys(self, refs: Sequence[str]) -> set:
        out: set = set()
        for r in refs:
            out |= self.ctx.keys(r)
        return out

    def faces(self, ref: str) -> list[dict]:
        base, _, n = ref.partition("#")
        f = self.feats.get(base)
        if f is None:
            return []
        fs = f.get("faces", [])
        return [fs[int(n) - 1]] if n else list(fs)

    def flatness(self, ref: str) -> tuple[float, str] | None:
        """零件要求里这个面的平面度公差（按几何认同一个面，零件或合件上的都算）。"""
        ks = self.ctx.keys(ref)
        for cref, c in self.chars.items():
            if c.get("type") == "geometric" and c.get("symbol") == "flatness" and len(c.get("features", [])) == 1:
                wid = cref.split(":")[0]
                if self.ctx.keys(f"{wid}:{c['features'][0]}") == ks:
                    return float(c["tolerance_mm"]), f"零件要求 {cref} 平面度 {c['tolerance_mm']:g}"
        return None


def _tol(c: Mapping) -> float | None:
    if c.get("type") == "geometric" and "tolerance_mm" in c:
        return float(c["tolerance_mm"])
    if c.get("type") == "size" and "upper_mm" in c and "lower_mm" in c:
        return float(c["upper_mm"]) - float(c["lower_mm"])
    return None


def _src(s: Mapping | None) -> str:
    if not s:
        return ""
    return s.get("ref", "") + (f"（{s['note']}）" if s.get("note") else "")


# ---------------------------------------------------------------- 几何
def _plane_basis(n: Sequence[float]) -> tuple[tuple, tuple]:
    a = (1.0, 0.0, 0.0) if abs(n[0]) < 0.9 else (0.0, 1.0, 0.0)
    u = unit(cross(n, a))
    return u, unit(cross(n, u))


def _bary(q2, tri) -> tuple[float, float, float] | None:
    (x1, y1), (x2, y2), (x3, y3) = tri
    det = (y2 - y3) * (x1 - x3) + (x3 - x2) * (y1 - y3)
    if abs(det) < 1e-6:
        return None
    l1 = ((y2 - y3) * (q2[0] - x3) + (x3 - x2) * (q2[1] - y3)) / det
    l2 = ((y3 - y1) * (q2[0] - x3) + (x1 - x3) * (q2[1] - y3)) / det
    return l1, l2, 1 - l1 - l2


def support_coefficients(points: Sequence[Sequence[float]], n: Sequence[float], q: Sequence[float]) -> list[list[float]]:
    """零件落在其中三个支承上时，要素点 q 沿法向的偏移对各支承偏差的系数（每个三点组合一组；共线的组合跳过）。"""
    u, v = _plane_basis(n)
    p2 = [(dot(p, u), dot(p, v)) for p in points]
    q2 = (dot(q, u), dot(q, v))
    out = []
    for idx in itertools.combinations(range(len(points)), 3):
        lam = _bary(q2, [p2[i] for i in idx])
        if lam is None:
            continue
        row = [0.0] * len(points)
        for i, li in zip(idx, lam, strict=True):
            row[i] = li
        out.append(row)
    return out


def _line_param(c1, a, face: Mapping) -> float | None:
    """被加工要素在测出的轴线（c1 + t·a，a 单位向量）上对应的参数 t：圆柱取两轴线最近点，平面取交点，其他取形心投影。"""
    if face.get("surface") in ("cylinder", "cone") and face.get("axis_point") and face.get("axis_dir"):
        p, d = face["axis_point"], unit(face["axis_dir"])
        w = sub(c1, p)
        b = dot(a, d)
        den = 1 - b * b
        if den < 1e-9:      # 平行：沿轴向的位置不确定
            return None
        return (b * dot(d, w) - dot(a, w)) / den
    if face.get("surface") == "plane" and face.get("normal"):
        nn = face["normal"]
        den = dot(a, nn)
        if abs(den) < 1e-9:
            return None
        return dot(sub(face["point"], c1), nn) / den
    return dot(sub(face["center"], c1), a)


def _perp_dirs(axis: Sequence[float], datum_axes: Sequence[Sequence[float]]) -> list[tuple]:
    """轴线的位置度要看的方向：垂直于被测轴线；基准是轴线时沿基准轴线的移动不受约束，去掉。"""
    u, v = _plane_basis(unit(axis))
    dirs = [u, v]
    for da in datum_axes:
        da = unit(da)
        kept = []
        for d in dirs:
            r = sub(d, tuple(x * dot(d, da) for x in da))
            for k in kept:
                r = sub(r, tuple(x * dot(r, k) for x in k))
            if norm(r) > 1e-6:
                kept.append(unit(r))
        dirs = kept
    return dirs


# ---------------------------------------------------------------- 分类
def _ref_and_targets(ix: _Index, cref: str, c: Mapping, loc_keys: set) -> tuple[list[str], list[str]] | str:
    """基准要素与被测要素；不涉及定位时返回原因。"""
    wid = cref.split(":")[0]
    typ = c.get("type")
    feats = [f"{wid}:{f}" for f in c.get("features", [])]
    if typ in NO_DATUM_TYPES:
        if typ == "note":
            return TEXT
        return {"roughness": "粗糙度", "fit": "单个孔、轴的尺寸（配合）"}[typ] + "，与定位无关"
    if typ in ("general_tolerance", "casting_tolerance"):
        return "未注公差、铸件公差：没有指到要素，B1c-3 覆盖检查处理"
    if typ == "geometric":
        ds = c.get("datum_system")
        if not ds:
            return "形状公差（没有基准），与定位无关"
        refs: list[str] = []
        for label in ix.systems.get(wid, {}).get(ds, []):
            m = re.match(r"[A-Z]+(?:-[A-Z]+)*", label)
            for one in (m.group(0).split("-") if m else []):
                refs += ix.datums.get(wid, {}).get(one, [])
        return refs, feats
    if typ == "size":
        if len(feats) == 1 and len(ix.faces(feats[0])) >= 2:      # 一个特征几个孔：孔与孔之间的尺寸
            feats = [f"{feats[0]}#{i + 1}" for i in range(len(ix.faces(feats[0])))]
        if len(feats) < 2:
            return "单个要素的尺寸，与定位无关"
        for i, f in enumerate(feats):
            if ix.ctx.keys(f) and ix.ctx.keys(f) <= loc_keys:
                return [f], feats[:i] + feats[i + 1:]
        return [feats[0]], feats[1:]
    return f"类型 {typ} 不涉及定位"


def evaluate(plan: Mapping, reqs: Mapping[str, Mapping]) -> F7Report:
    """逐条 `realizes` 算定位误差。reqs：工件 id → 零件要求（缺的工件，引用它的行判 unknown）。"""
    ix = _Index(plan, reqs)
    rows: list[Row] = []
    for op in plan.get("operations", []):
        for s in op.get("setups", []):
            locs = {loc["id"]: loc for loc in s["locating"]}
            done = ix.finished[(op["seq"], s["id"])]
            for st in s["steps"]:
                used = [locs[d] for d in st.get("datums", []) if d in locs]
                for cref in st.get("realizes", []):
                    rows.append(_row(ix, op, s, st, used, done, cref))
    return F7Report(rows)


def _row(ix: _Index, op: Mapping, s: Mapping, st: Mapping, used: list[Mapping], done: set, cref: str) -> Row:
    row = Row(cref, op["seq"], s["id"], st["id"], UNRELATED, "")
    c = ix.chars.get(cref)
    if c is None:
        row.reason, row.status = f"没有 {cref.split(':')[0]} 的零件要求", UNKNOWN
        row.message = row.reason
        return row
    row.tol_mm = _tol(c)
    loc_keys = set()
    for loc in used:
        loc_keys |= ix.keys(loc["features"])
    split = _ref_and_targets(ix, cref, c, loc_keys)
    if split == TEXT:
        row.cls, row.status = TEXT, NA
        row.reason = row.message = "零件要求里只有文字、没有可算的公差，本步不算（写了位置要求的由 B1c-4 对照问渠时逐条看）"
        row.missing.append("只有文字说明、没有可算的公差")
        return _questions(ix, row, [])
    if isinstance(split, str):
        row.reason = split
        row.status = UNKNOWN if "B1c-3" in split else NA
        row.message = split
        return _questions(ix, row, [])
    refs, targets = split
    rk, tk = ix.keys(refs), ix.keys(targets)
    if not rk:
        row.cls, row.reason, row.status = CHAIN, "基准要素在零件要求里找不到", UNKNOWN
        row.message = row.reason
        return _questions(ix, row, refs + targets)
    if rk | tk <= done:
        row.cls, row.reason, row.delta_mm = SAME_SETUP, "被测要素和基准都在这一次装夹里做成", 0.0
        _judge(row)
        return _questions(ix, row, refs + targets)
    for loc in used:
        if loc["method"] in ("probed", "aligned"):
            pk = ix.keys(loc["features"])
            if pk & tk and rk <= done and _made_with(ix, s, refs, loc["id"]):
                _measured(ix, row, c, loc, refs, targets, here=refs)
                return _questions(ix, row, refs + targets)
            if pk & rk and tk <= done and _made_with(ix, s, targets, loc["id"]):
                _measured(ix, row, c, loc, refs, targets, here=targets)
                return _questions(ix, row, refs + targets)
    # 基准重合：基准是定位面、被测要素这次做成；或反过来（被测要素是定位面、基准这次做成），误差大小相同
    for datum, other in ((refs, targets), (targets, refs)):
        dk, ok = ix.keys(datum), ix.keys(other)
        if ok <= done and dk and dk <= loc_keys:
            _coincident(ix, row, c, [loc for loc in used if ix.keys(loc["features"]) & dk], datum, other)
            return _questions(ix, row, refs + targets)
    row.cls, row.status = CHAIN, UNKNOWN
    row.reason = "基准在另一次装夹做成、这一步没按它定位：要经工序尺寸链，B1c-3 判"
    row.message = row.reason
    return _questions(ix, row, refs + targets)


def _made_with(ix: _Index, s: Mapping, feats: Sequence[str], loc_id: str) -> bool:
    """这几个要素在本装夹里精加工的工步都按了这条定位。"""
    ks = ix.keys(feats)
    steps = [st for st in s["steps"] if any(p["state"] == "finish" and ix.ctx.keys(p["feature"]) & ks for p in st.get("produces", []))]
    return bool(steps) and all(loc_id in st.get("datums", []) for st in steps)


def _coincident(ix: _Index, row: Row, c: Mapping, locs: list[Mapping], datum: list[str], other: list[str]) -> None:
    row.cls = COINCIDENT
    if len(locs) == 1 and locs[0]["method"] in PLANE_METHODS:
        _plane(ix, row, c, locs[0], datum, other)
        return
    if len(locs) == 1 and locs[0]["method"] in PIN_METHODS:
        _pin(row, c, locs[0])
        return
    row.reason = f"基准 {'、'.join(datum)} 就是定位 {'、'.join(loc['id'] for loc in locs)}（{'、'.join(loc['method'] for loc in locs)}）"
    if len(locs) > 1:
        row.missing.append("几个定位一起作基准：要用 A2 的雅可比法合成，本步算不了")
    elif "diamond" in locs[0]["method"]:
        row.missing.append("削边销作基准：转角影响要用 A2 的雅可比法，本步算不了")
    else:
        row.missing.append(f"定位方式 {locs[0]['method']} 作基准时的 ΔY 本步没有算法")
    _judge(row)


def _judge(row: Row) -> None:
    if row.tol_mm is None:
        row.status = UNKNOWN if row.missing or row.delta_mm is None else NA
        row.message = "；".join(row.missing) if row.missing else "这条要求没有数值公差"
        return
    f: Finding = judge(row.delta_mm, row.tol_mm, row.missing, CLASS_TEXT[row.cls], row.lower_mm)
    row.status, row.message = f.status, f.message
    if f.status == UNKNOWN and row.lower_mm is not None and row.lower_mm > row.tol_mm * FRACTION + 1e-12:
        row.message += f"；下限已占公差 {row.lower_mm / row.tol_mm:.0%}，超过 1/3，不会判通过"


def _questions(ix: _Index, row: Row, feats: Sequence[str]) -> Row:
    ks = ix.keys(feats)
    for q in ix.questions:
        hit = row.char in q.get("refs", [])
        if not hit and ks:
            for r in q.get("refs", []):
                base = r.split("#")[0]
                if base in ix.feats:
                    rks = ix.ctx.keys(r)
                elif base in ix.dim_feats:
                    rks = ix.keys(ix.dim_feats[base])
                else:
                    continue
                if rks & ks:
                    hit = True
                    break
        if hit:
            row.questions.append(q["id"])
        elif row.op in q.get("operations", []):
            row.op_questions.append(q["id"])
    hold = row.questions + row.op_questions if row.cls in LOCATING_CLASSES else []
    # 零件要求本身没定（待定项涉及这条特性，如基准体系、公差带形状）：哪一类都不下结论——例如基准体系变了，
    # “同一次装夹”可能变成“基准重合”（B1c-4c 审查）
    req_q = ix.req_questions.get(row.char, [])
    row.req_questions = list(req_q)
    hold = hold + req_q
    if hold and row.status in (PASS, WARN):
        row.status = UNKNOWN
        row.message += f"；待定项 {'、'.join(hold)} 涉及这条，定了再判"
    elif hold and row.status in (UNKNOWN, FAIL):
        row.message += f"；另有待定项 {'、'.join(hold)}"
    return row


# ---------------------------------------------------------------- 各类的算法
def _plane(ix: _Index, row: Row, c: Mapping, loc: Mapping, refs: list[str], targets: list[str]) -> None:
    row.cls = COINCIDENT
    row.reason = f"基准 {'、'.join(refs)} 就是定位 {loc['id']}（{loc['method']}），ΔB = 0，ΔY 来自支承"
    face = (ix.faces(refs[0]) or [{}])[0]
    n = face.get("normal")
    el = loc.get("element", {})
    esrc = _src(el.get("source"))
    if n is None:
        row.missing.append(f"{refs[0]} 不是平面，取不到法向")
        _judge(row)
        return
    n = unit(n)
    halves: list[tuple[str, float | None, str]] = []
    fl = ix.flatness(refs[0])
    if fl is None:
        halves.append((f"定位面 {refs[0]} 的平面度", None, ""))
        row.missing.append(f"定位面 {refs[0]} 的平面度（零件要求里没有）")
    else:
        halves.append((f"定位面 {refs[0]} 平面度 / 2（各支承独立）", fl[0] / 2, fl[1]))
    if "support_height_tol_mm" in el:
        halves.append(("支承等高误差 / 2", el["support_height_tol_mm"] / 2, esrc))
    else:
        halves.append(("支承等高误差 / 2", None, ""))
        row.missing.append(f"定位 {loc['id']} 支承等高误差（support_height_tol_mm）")
    if "flatness_mm" in el:
        halves.append(("夹具定位面平面度 / 2", el["flatness_mm"] / 2, esrc))
    elif loc["method"] == "plane" and not el.get("points_mm"):
        halves.append(("夹具定位面平面度 / 2", None, ""))
        row.missing.append(f"定位 {loc['id']} 写的是平面、没写支承点：夹具定位面平面度（flatness_mm）")
    known = sum(h for _, h, _ in halves if h is not None)
    zd = c.get("zone_direction")
    k = 1.0
    if c.get("type") == "geometric" and zd and norm(zd) > EPS:
        k = abs(dot(n, unit(zd)))           # 宽度带方向（ADR-0199）：沿法向的偏移只有这个分量算数
        row.reason += f"；宽度带方向 {list(zd)} 与支承法向夹角的余弦 {k:.3f}"
        if k < 1 - 1e-6:
            # 支承高低不一时零件倾斜，离支承面高 h 的要素还在面内横移约 θ·h；本步只算沿法向的，判不了（下限按法向分量）
            row.missing.append("宽度带方向不沿支承法向：支承倾斜带来的面内偏移本步没有算法，只给沿法向分量的下限")
    sym = c.get("symbol")
    pts = [p for t in targets for p in (f.get("center") for f in ix.faces(t)) if p]
    if not pts:
        row.missing.append(f"被测要素 {'、'.join(targets)} 的位置")
        row.lower_mm = 2 * known * k if not (c.get("type") == "geometric" and sym in ORIENTATION_SYMBOLS) else None
        _terms_plane(row, halves, k)
        _judge(row)
        return
    if c.get("type") == "geometric" and sym in ORIENTATION_SYMBOLS:
        row.missing.append("方向公差要被测要素的范围（零件要求只有形心），本步算不了")
        row.lower_mm = None
        _terms_plane(row, halves, None)
        _judge(row)
        return
    if c.get("type") == "geometric" and c.get("zone") == "diameter":
        row.missing.append("Ø 公差带对平面基准：本步只算沿法向的量")
    points = el.get("points_mm")
    if not points or len(points) < 3:
        row.missing.append(f"定位 {loc['id']} 支承位置（points_mm）")
        row.lower_mm = 2 * known * k
        _terms_plane(row, halves, k)
        _judge(row)
        return
    worst_sum = 0.0
    for q in pts:
        for coefs in support_coefficients(points, n, q):
            worst_sum = max(worst_sum, sum(abs(x) for x in coefs))
    if worst_sum == 0.0:
        row.missing.append(f"定位 {loc['id']} 支承共线，定不了平面")
        _judge(row)
        return
    worst_sum *= k
    _terms_plane(row, halves, worst_sum)
    if row.missing:
        row.lower_mm = 2 * known * worst_sum
    else:
        row.delta_mm = 2 * known * worst_sum
        row.rss_mm = 2 * math.sqrt(sum((h * worst_sum) ** 2 for _, h, _ in halves))
    _judge(row)


def _terms_plane(row: Row, halves, coef: float | None) -> None:
    for name, h, src in halves:
        row.terms.append(Term(name, h, coef if coef is not None else 1.0, src))


def _pin(row: Row, c: Mapping, loc: Mapping) -> None:
    row.cls = COINCIDENT
    row.reason = f"基准就是定位 {loc['id']}（{loc['method']}）的孔，ΔY = 孔心在销上的偏移"
    el = loc.get("element", {})
    clr = el.get("diametral_clearance_mm")
    if clr is None:
        row.missing.append(f"定位 {loc['id']} 直径间隙（diametral_clearance_mm）")
        _judge(row)
        return
    r = clr["max"] / 2
    row.terms.append(Term("销孔直径间隙上限 / 2（孔心偏移半径）", r, 1.0, _src(el.get("source"))))
    row.delta_mm = 2 * r
    row.rss_mm = 2 * r
    _judge(row)


def _measured(ix: _Index, row: Row, c: Mapping, loc: Mapping, refs, targets, here: Sequence[str]) -> None:
    row.cls = MEASURED
    row.reason = (f"{'、'.join(here)} 在这一步按定位 {loc['id']}（{loc['method']}）建出的基准加工，"
                  f"误差项按测点外推到它的位置，只算 {'、'.join(loc.get('directions', []))} 方向"
                  + (f"；宽度带方向 {list(c['zone_direction'])}" if c.get("zone_direction") else ""))
    dirs = [AXES[d] for d in loc.get("directions", []) if d in AXES]
    if len(dirs) != len(loc.get("directions", [])):
        row.missing.append(f"定位 {loc['id']} 的方向有转动（{loc['directions']}），本步只算移动")
    # 这条要求要看的方向
    typ, sym = c.get("type"), c.get("symbol")
    tface = (ix.faces(targets[0]) or [{}])[0]
    zd = c.get("zone_direction") if typ == "geometric" else None
    if typ == "geometric" and sym in ("position", "coaxiality", "concentricity", "symmetry") and tface.get("axis_dir"):
        if zd and norm(zd) > EPS:
            ta = unit(tface["axis_dir"])
            pd = sub(zd, tuple(x * dot(zd, ta) for x in ta))      # 投影到垂直于被测轴线的平面（与轴线垂直由零件要求核对查）
            if norm(pd) < EPS:
                row.missing.append(f"宽度带方向 {list(zd)} 沿被测轴线，量不出位置")
                _judge(row)
                return
            need = [unit(pd)]           # 宽度带只看这一个方向（ADR-0199）
        else:
            raxes = [f["axis_dir"] for r in refs for f in ix.faces(r) if f.get("axis_dir")]
            need = _perp_dirs(tface["axis_dir"], raxes[:1])
    else:
        row.missing.append("这类要求经在机测量的度量本步没有算法（只做轴线的位置度、同轴度）")
        _judge(row)
        return
    # 需要的方向要落在测量建出的方向里；否则那部分由别的定位定，这里算不了
    for d in need:
        if math.sqrt(sum(dot(d, a) ** 2 for a in dirs)) < 1 - 1e-6:
            row.missing.append(f"方向 {tuple(round(x, 3) for x in d)} 不全由在机测量决定，还要别的定位的误差")
            break
    meas = loc.get("measurements", [])
    t_list: list[float] = []
    if meas:
        if len(meas) != 2:
            row.missing.append(f"定位 {loc['id']} 测点 {len(meas)} 组：本步只算两组测点连成的轴线")
            _judge(row)
            return
        c1 = tuple(sum(p[i] for p in meas[0]["points_mm"]) / len(meas[0]["points_mm"]) for i in range(3))
        c2 = tuple(sum(p[i] for p in meas[1]["points_mm"]) / len(meas[1]["points_mm"]) for i in range(3))
        L = norm(sub(c2, c1))
        a = unit(sub(c2, c1))
        for h in here:
            for f in ix.faces(h):
                t = _line_param(c1, a, f)
                if t is None:
                    row.missing.append(f"{h} 与测出的轴线平行，外推位置不定")
                else:
                    t_list.append(t)
        if not t_list:
            _judge(row)
            return
    worst_off, rss = 0.0, 0.0
    best_terms: list[Term] = []
    for t in t_list or [None]:
        terms = []
        for e in loc.get("error_sources", []):
            if meas and e.get("applies_to"):
                k = t / L
                coef = (1 - k) if e["applies_to"] == meas[0]["feature"] else k if e["applies_to"] == meas[1]["feature"] else None
                if coef is None:
                    row.missing.append(f"误差项“{e['name']}”指的 {e['applies_to']} 不是测点特征")
                    coef = 0.0
            else:
                coef = 1.0          # 作用在整个基准上（ADR-0191 修订 2）
            terms.append(Term(e["name"], e.get("half_width_mm"), coef, _src(e.get("source")), e.get("kind", "")))
        off = sum(x.half_mm * abs(x.coef) for x in terms if x.half_mm is not None)
        if off >= worst_off:
            worst_off, best_terms = off, terms
            rss = math.sqrt(sum((x.half_mm * x.coef) ** 2 for x in terms if x.half_mm is not None))
    row.terms = best_terms
    for x in best_terms:
        if x.half_mm is None:
            row.missing.append(f"误差项“{x.name}”没有数值")
    row.missing = list(dict.fromkeys(row.missing))
    if row.missing:
        row.lower_mm = 2 * worst_off
    else:
        row.delta_mm = 2 * worst_off
        row.rss_mm = 2 * rss
    _judge(row)


__all__ = ["CHAIN", "COINCIDENT", "MEASURED", "SAME_SETUP", "UNRELATED", "F7Report", "Row", "Term", "evaluate",
           "support_coefficients"]

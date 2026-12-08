"""工序尺寸链、余量、覆盖、基准原则（ADR-0164 第 13.2.2 节 B1c 第 3 步，分方案见“B1c-3 分方案”）。纯函数，不联网、不调 LLM、不读模型。

出处：问渠《机械制造技术》（问渠 42a09ee `textbook/mfgtech`）53.2 节极值法、53.7 节工艺尺寸跟踪图、53.9 节工艺评审中对尺寸链的检查、
56.4 节精基准的选择、56.5 节粗基准的选择、57.1 节加工余量（式 57.1.1–57.1.3）、57.2 节入体原则；P. Ji, A tree approach for
tolerance charting, IJPR 31(5): 1023–1033, 1993。

四部分：

- allowance  余量，每一次切削一行。孔、外圆按直径（式 57.1.2）：孔 2Z_min = 本道最小 − 上道最大，外圆反过来；平面按跟踪图：
             每道距离类工序尺寸是树上一条边（这一刀做出的面的第 k 次 ↔ 量起的面那时的那一次），同一个面相邻两次之间的余量
             = 两点之间路径上各边的代数和，沿这个面的外法向取正，公差逐边相加（极值法）。Z_min ≤ 0 不通过；Z_min > 0 通过，
             只表示尺寸上余量为正——所需最小余量（式 57.1.3）没有数据，不判，列进缺数据清单。名义余量与规程写的计划余量不一致的提醒。
- design     零件要求里的距离类尺寸：做出它的那一步有同一对要素的工序尺寸——工序公差带要落在图纸公差带里；没有工序尺寸、
             直接做出的——“直接保证”，定位误差看 B1c-2；没有哪一步直接做出的——按跟踪图找路径算封闭环（极值法）。
- coverage   每条要求有工步做出、有检验项查到；整件要求不要求工步做出；只有零件要求写了检验方法的提醒。
- datum      基准原则（只提醒）：基准重合、粗基准只用一次、基准统一；互为基准、自为基准、便于装夹不查。

待定项：工序数据里引到这一行的工序尺寸、要素（按几何认同一个面）、特性的，与零件要求里指到这条特性的，通过、提醒改判不了，
不通过照判并列出；只写了工序号的只列出、不改判——机壳这类待定项（Q3–Q6、Q9、Q10）都关于装夹、定位，与尺寸、余量无关
（以后有关于尺寸的工序级待定项，要写 refs 指到工序尺寸）。
"""

from __future__ import annotations

import itertools
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from engine.process.locating import CHAIN, _Index
from engine.process.locating import evaluate as f7_evaluate
from engine.result import FAIL, NA, PASS, UNKNOWN, WARN, worst
from ingest import iso286

ALLOWANCE, DESIGN, COVERAGE, DATUM = "allowance", "design", "coverage", "datum"
SECTION_TEXT = {ALLOWANCE: "余量", DESIGN: "工序尺寸链与图纸尺寸", COVERAGE: "覆盖", DATUM: "基准原则"}
RANK = {"as_cast": 0, "as_forged": 0, "stock": 0, "rough": 1, "semi_finish": 2, "finish": 3}
STATE_TEXT = {"as_cast": "铸态", "as_forged": "锻态", "stock": "坯料", "rough": "粗", "semi_finish": "半精", "finish": "精"}
EPS = 1e-6
MEASURE_METHODS = {"probed", "aligned"}
METHOD_TEXT = {"adjustable_support": "可调支承", "point_supports": "支承钉", "plane": "平面", "expanding_mandrel": "涨套",
               "round_pin": "圆柱销", "diamond_pin": "削边销", "expanding_pin": "涨销", "diamond_expanding_pin": "削边涨销",
               "v_block": "V 形块", "centers": "顶尖"}
NOT_CHECKED = (
    ("所需最小余量（问渠《机械制造技术》式 57.1.3：上道 Rz、缺陷层 Ha、空间偏差 ρ、本道装夹误差 ε）——没有这些数据，"
     "余量只查了尺寸上是否为正；孔前后两次加工的孔心偏移（ρ、ε 的一部分）也因此没算"),
    "余量最大值是否过大（53.9.2 节第 4 条后半）——没有判据数据，只列出最大值",
    "形位误差（同轴度、对称度、跳动）入链（53.9.2 节第 5 条）——B4 精度预算做",
    "程序内置的 ISO 286 表只收 IT5–IT8、3–80 mm：H11 等配合的最后一刀判不了（程序的限制，不是缺数据）",
)
SRC = {
    "dia": "问渠《机械制造技术》57.1 节式 (57.1.2)",
    "chart": "问渠《机械制造技术》53.7 节工艺尺寸跟踪图、53.2 节极值法；Ji 1993",
    "inbody": "问渠《机械制造技术》57.2.1 节入体原则",
    "coincide": "问渠《机械制造技术》56.4.1 节基准重合",
    "unify": "问渠《机械制造技术》56.4.2 节基准统一",
    "rough": "问渠《机械制造技术》56.5 节粗基准选择原则第 3 条“粗基准一般只用一次”",
    "review": "问渠《机械制造技术》53.9.2 节评审检查清单",
}


@dataclass
class Row:
    section: str
    item: str                     # 这一行查的是什么（要素、特性、工序尺寸）
    op: int | None = None
    step: str = ""
    status: str = NA
    message: str = ""
    data: dict = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    questions: list[str] = field(default_factory=list)
    source: str = ""
    keys: set = field(default_factory=set)        # 这一行自己的要素（几何键），查待定项用；不输出
    op_questions: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = {"section": self.section, "item": self.item, "status": self.status, "message": self.message}
        if self.op is not None:
            d["op"] = self.op
        if self.step:
            d["step"] = self.step
        if self.data:
            d["data"] = self.data
        for k in ("missing", "questions", "op_questions"):
            if getattr(self, k):
                d[k] = list(getattr(self, k))
        if self.source:
            d["source"] = self.source
        return d


@dataclass
class ChainReport:
    rows: list[Row]
    not_checked: list[str]

    @property
    def status(self) -> str:
        return worst(r.status for r in self.rows)

    def counts(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for r in self.rows:
            out.setdefault(r.section, {}).setdefault(r.status, 0)
            out[r.section][r.status] += 1
        return out

    def section(self, name: str) -> list[Row]:
        return [r for r in self.rows if r.section == name]


def _r(x: float) -> float:
    return round(x, 6)


# ---------------------------------------------------------------- 工序走一遍
@dataclass
class _Ev:
    """一个要素的一次尺寸：毛坯、某道工序尺寸、或零件要求的最终尺寸。"""

    op: int | None
    step: str
    state: str
    nominal: float | None
    upper: float | None
    lower: float | None
    what: str              # 出处：工序尺寸 id、毛坯、零件要求特性
    dim: str = ""          # 工序尺寸引用（wid:id），查待定项用

    @property
    def lo(self) -> float | None:
        return None if self.nominal is None or self.lower is None else self.nominal + self.lower

    @property
    def hi(self) -> float | None:
        return None if self.nominal is None or self.upper is None else self.nominal + self.upper


def _steps(plan: Mapping):
    for op in plan.get("operations", []):
        for s in op.get("setups", []):
            for st in s["steps"]:
                yield op, s, st


def _char_feature_keys(ix: _Index, cref: str, c: Mapping) -> list[set]:
    wid = cref.split(":")[0]
    return [ix.ctx.keys(f"{wid}:{f}") for f in c.get("features", [])]


# ---------------------------------------------------------------- 1a 孔、外圆的直径余量
def _final_size(c: Mapping) -> tuple[float, float, float] | str:
    """零件要求的最终直径（公称, 上偏差, 下偏差）；查不到返回原因。"""
    d = float(c["nominal_mm"])
    if c.get("type") == "fit":
        dev = iso286.deviations(c["fit"], d)
        if dev is None:
            return f"程序内置的 ISO 286 表查不到 Ø{d:g} {c['fit']}（只收 3–80 mm 常用公差带，不猜）"
        return d, dev[0] / 1000.0, dev[1] / 1000.0
    if "upper_mm" in c and "lower_mm" in c:
        return d, float(c["upper_mm"]), float(c["lower_mm"])
    return "零件要求没写偏差"


def _hole_or_shaft(ix: _Index, key, evs: Sequence[_Ev]) -> tuple[bool | None, str]:
    for cref, c in ix.chars.items():
        if c.get("type") == "fit" and c.get("size_kind", "diameter") == "diameter" \
                and any(key in ks for ks in _char_feature_keys(ix, cref, c)):
            letter = c["fit"].rstrip("0123456789")
            return letter[0].isupper(), f"零件要求 {cref} 配合代号 {c['fit']}"
    kinds = set()
    for e in evs:
        if e.upper is None or e.lower is None or RANK.get(e.state, 0) == 0:
            continue
        if abs(e.lower) < EPS and e.upper > EPS:
            kinds.add("hole")
        elif abs(e.upper) < EPS and e.lower < -EPS:
            kinds.add("shaft")
        else:
            kinds.add("other")
    if kinds == {"hole"}:
        return True, f"零件要求里没有配合代号；各道工序尺寸都是 +T/0，按入体原则认作孔（{SRC['inbody']}）"
    if kinds == {"shaft"}:
        return False, f"零件要求里没有配合代号；各道工序尺寸都是 0/−T，按入体原则认作轴（{SRC['inbody']}）"
    return None, "零件要求里没有配合代号，工序尺寸也不全是入体标注，不知道是孔还是轴"


def _diameter_events(ix: _Index, plan: Mapping) -> dict:
    """几何键 → 按先后的直径尺寸序列。"""
    evs: dict = {}
    names: dict = {}
    for b in plan.get("blanks", []):
        for d in b["dims"]:
            if d["kind"] != "diameter":
                continue
            for k in sorted(ix.ctx.keys(d["features"][0])):
                evs.setdefault(k, []).append(_Ev(None, "毛坯", d["state"], d["nominal_mm"], d.get("upper_mm"),
                                                d.get("lower_mm"), f"毛坯 {d['id']}", f"{b['workpiece']}:{d['id']}"))
                names.setdefault(k, d["features"][0])
    last: dict = {}             # 几何键 → 最后一次做出它的 (工序, 工步)
    for op, _s, st in _steps(plan):
        here: set = set()       # 这一步已有尺寸的
        final_here: set = set()  # 这一步已有最终（精加工）尺寸的
        cyl = set()
        for p in st.get("produces", []):
            if ix.ctx.surface_kinds(p["feature"]) <= {"cylinder", "cone"}:
                for k in sorted(ix.ctx.keys(p["feature"])):
                    last[k] = (op["seq"], st["id"])
                    cyl.add(k)
                    names.setdefault(k, _name(ix, p["feature"], k))
        for d in st.get("process_dims", []):
            if d["kind"] != "diameter":
                continue
            for k in sorted(ix.ctx.keys(d["features"][0])):
                evs.setdefault(k, []).append(_Ev(op["seq"], st["id"], d["state"], d["nominal_mm"], d.get("upper_mm"),
                                                d.get("lower_mm"), f"工序尺寸 {d['id']}", f"{op['workpiece']}:{d['id']}"))
                names.setdefault(k, d["features"][0])
                here.add(k)
                if d["state"] == "finish":
                    final_here.add(k)
        for cref in st.get("realizes", []):
            c = ix.chars.get(cref)
            if not c or c.get("type") not in ("fit", "size") or c.get("size_kind", "diameter") != "diameter":
                continue
            fin = _final_size(c)
            for ks in _char_feature_keys(ix, cref, c):
                for k in sorted(ks):
                    if k in final_here or (k not in evs and k not in last):
                        continue        # 这一步已写了精加工尺寸；或这个要素从没加工过
                    nom, up, lo = (fin if not isinstance(fin, str) else (float(c["nominal_mm"]), None, None))
                    seq, step = last.get(k, (op["seq"], st["id"]))      # 记在最后一次做出它的工步上
                    old = evs.get(k, [])
                    if old and old[-1].nominal is None and (old[-1].op, old[-1].step) == (seq, step):
                        old.pop()           # 那一步“做了没写尺寸”，其实就是做到最终尺寸
                    evs.setdefault(k, []).append(_Ev(seq, step, "finish", nom, up, lo,
                                                     f"零件要求 {cref}" + ("" if not isinstance(fin, str) else f"（{fin}）")))
                    names.setdefault(k, _name(ix, f"{cref.split(':')[0]}:{c['features'][0]}", k))
                    here.add(k)
                    final_here.add(k)
        for k in sorted(cyl - here):
            evs.setdefault(k, []).append(_Ev(op["seq"], st["id"], _state_of(st, ix, k), None, None, None,
                                             "这一步做了这个孔，但没写尺寸"))
            here.add(k)
    return {k: (names[k], v) for k, v in evs.items()}


def _name(ix: _Index, ref: str, key) -> str:
    """多孔特征里的一个孔写成 ref#n。"""
    if "#" in ref:
        return ref
    ks = ix.ctx.sel.get(ref.split(":")[0], {}).get(ref.split(":", 1)[1], [])
    return f"{ref}#{ks.index(key) + 1}" if len(ks) > 1 and key in ks else ref


def _state_of(st: Mapping, ix: _Index, key) -> str:
    for p in st.get("produces", []):
        if key in ix.ctx.keys(p["feature"]):
            return p["state"]
    return "finish"


def _diameter_rows(ix: _Index, plan: Mapping) -> list[Row]:
    rows = []
    for key, (name, evs) in _diameter_events(ix, plan).items():
        hole, why = _hole_or_shaft(ix, key, evs)
        if evs[0].op is not None:
            e0 = evs[0]
            row = Row(ALLOWANCE, f"{name} 直径：毛坯 → {e0.what}", e0.op, e0.step, UNKNOWN,
                      "第一刀：工序数据里没有这个孔的毛坯孔径（铸出多大，或是实体上钻出），余量判不了", source=SRC["dia"])
            row.data = {"kind": "diameter", "feature": name, "to": _evd(e0), "dims": [e0.dim] if e0.dim else []}
            row.keys = {key}
            row.missing.append(f"{name}：毛坯孔径（或说明实体上钻出）")
            rows.append(row)
        for prev, cur in itertools.pairwise(evs):
            if cur.op is None:
                continue
            row = Row(ALLOWANCE, f"{name} 直径：{prev.what} → {cur.what}", cur.op, cur.step, source=SRC["dia"])
            row.data = {"kind": "diameter", "feature": name, "from": _evd(prev), "to": _evd(cur), "hole_or_shaft": why}
            row.data["dims"] = [x for x in (prev.dim, cur.dim) if x]
            row.keys = {key}
            if RANK.get(cur.state, 0) < RANK.get(prev.state, 0):
                row.status, row.message = FAIL, f"状态倒退：{STATE_TEXT.get(prev.state)} → {STATE_TEXT.get(cur.state)}"
                rows.append(row)
                continue
            if prev.nominal is None or cur.nominal is None:      # 先查缺尺寸：缺尺寸时孔还是轴无从谈起
                row.status = UNKNOWN
                lack = list(dict.fromkeys(e.what for e in (prev, cur) if e.nominal is None))
                row.message = "缺尺寸：" + "；".join(lack)
                row.missing.append(f"{name}：{'、'.join(lack)}")
                rows.append(row)
                continue
            if hole is None:
                row.status, row.message = UNKNOWN, why
                row.missing.append(f"{name}：是孔还是轴")
                rows.append(row)
                continue
            z = (cur.nominal - prev.nominal) if hole else (prev.nominal - cur.nominal)
            row.data["z2_nominal_mm"] = _r(z)
            if None in (prev.lo, prev.hi, cur.lo, cur.hi):
                row.status = UNKNOWN
                row.message = f"名义直径余量 {z:.3f}；" + "缺公差：" + "、".join(e.what for e in (prev, cur) if e.lo is None)
                lack = [e.what for e in (prev, cur) if e.lo is None and "ISO 286" not in e.what]
                if lack:                    # ISO 286 表没收的是程序的限制，不是缺数据（列在“没查的项”）
                    row.missing.append(f"{name}：{'、'.join(lack)} 的公差")
                rows.append(row)
                continue
            zmin = (cur.lo - prev.hi) if hole else (prev.lo - cur.hi)
            zmax = (cur.hi - prev.lo) if hole else (prev.hi - cur.lo)
            row.data.update(z2_min_mm=_r(zmin), z2_max_mm=_r(zmax))
            if zmin <= EPS:
                row.status = FAIL
                row.message = f"直径余量最小 {zmin:.3f} ≤ 0：上道做到上限、本道做到下限时切不出来（{'孔' if hole else '轴'}）"
            else:
                row.status = PASS
                row.message = f"直径余量 {zmin:.3f}–{zmax:.3f}（名义 {z:.3f}），尺寸上为正"
            rows.append(row)
    return rows


def _evd(e: _Ev) -> dict:
    d = {"what": e.what, "state": e.state}
    if e.op is not None:
        d["op"], d["step"] = e.op, e.step
    if e.nominal is not None:
        d["nominal_mm"] = e.nominal
    if e.upper is not None:
        d["upper_mm"], d["lower_mm"] = e.upper, e.lower
    return d


# ---------------------------------------------------------------- 1b 平面：跟踪图
@dataclass
class _Edge:
    a: tuple            # 节点（这一刀做出的那一侧）
    b: tuple            # 节点（量起的那一侧）
    nom: float          # x(a) − x(b) 的名义值（沿轴向，带符号）
    lo: float | None    # x(a) − x(b) 的下限、上限（缺公差为 None）
    hi: float | None
    what: str
    dim: str = ""


class _Chart:
    """跟踪图：按轴向分开的若干棵树。节点 = (几何键组, 各键第几次)。"""

    def __init__(self, ix: _Index):
        self.ix = ix
        self.ver: dict = {}              # 几何键 → 第几次（0 = 毛坯）
        self.state: dict = {}            # 节点 → 状态
        self.edges: dict = {}            # 轴向 → [_Edge]
        self.where: dict = {}            # 节点 → (工序, 工步)
        self.kwhere: dict = {}           # (几何键, 第几次) → (工序, 工步)
        self.dropped: list[str] = []     # 没进图的尺寸

    def node(self, keys) -> tuple:
        ks = frozenset(keys)
        return ks, tuple(sorted((k, self.ver.get(k, 0)) for k in ks))

    def bump(self, keys, state: str, op: int, step: str) -> tuple:
        for k in keys:
            self.ver[k] = self.ver.get(k, 0) + 1
            self.kwhere[(k, self.ver[k])] = (op, step)
        n = self.node(keys)
        self.state[n] = state
        self.where[n] = (op, step)
        return n

    def face(self, key) -> dict | None:
        for f in self.ix.feats.values():
            for x in f.get("faces", []):
                if (x.get("surface"), tuple(round(c, 2) for c in x["center"])) == key:
                    return x
        return None

    def coord(self, keys, axis) -> float | None:
        """几何键组沿轴向的位置（平面取面上一点，轴线取轴上一点，要与轴向垂直）。"""
        vals = []
        for k in keys:
            x = self.face(k)
            if x is None:
                return None
            if x.get("surface") == "plane" and x.get("point"):
                vals.append(sum(p * a for p, a in zip(x["point"], axis, strict=True)))
            elif x.get("surface") in ("cylinder", "cone") and x.get("axis_point") and x.get("axis_dir"):
                if abs(sum(p * a for p, a in zip(x["axis_dir"], axis, strict=True))) > 1e-6:
                    return None
                vals.append(sum(p * a for p, a in zip(x["axis_point"], axis, strict=True)))
            else:
                return None
        if not vals or max(vals) - min(vals) > 0.01:
            return None
        return sum(vals) / len(vals)

    def plane_axis(self, keys) -> tuple | None:
        """平面键组的轴向（规范方向：第一个非零分量为正）与外法向在这个轴向上的符号。"""
        ns = []
        for k in keys:
            x = self.face(k)
            if x is None or x.get("surface") != "plane" or not x.get("normal"):
                return None
            ns.append(tuple(x["normal"]))
        n = ns[0]
        if any(abs(sum(a * b for a, b in zip(n, m, strict=True))) < 1 - 1e-6 for m in ns):
            return None
        canon = n
        for c in n:
            if abs(c) > 1e-9:
                if c < 0:
                    canon = tuple(-v for v in n)
                break
        canon = tuple(round(v, 6) + 0.0 for v in canon)
        return canon, (1 if sum(a * b for a, b in zip(n, canon, strict=True)) > 0 else -1)

    def gaps(self, axis, node) -> list[str]:
        """这一次量起的要素若是中途重新加工过、又没写它的位置尺寸，说出来。"""
        if not any(node in (e.a, e.b) for e in self.edges.get(axis, [])):
            return ["这一次没有写到这个面的工序尺寸"]
        out = []
        for e in self.edges.get(axis, []):
            if e.a != node:
                continue
            others = [x for x in self.edges.get(axis, []) if e.b in (x.a, x.b) and x is not e]
            if others:
                continue
            for k, v in e.b[1]:
                if v > 0 and (k, v) in self.kwhere:
                    op, step = self.kwhere[(k, v)]
                    out.append(f"{e.what} 量起的要素在工序 {op} 工步 {step} 重新加工过，那一次它的位置没有工序尺寸")
                    break
        return out

    def is_axis(self, key) -> bool:
        x = self.face(key)
        return x is not None and x.get("surface") in ("cylinder", "cone")

    def add(self, axis, e: _Edge) -> None:
        self.edges.setdefault(axis, []).append(e)

    def paths(self, axis, start, goal, limit: int = 2) -> list[tuple[list, list]]:
        """start 到 goal 的简单路径（最多 limit 条）：每条是经过的边与走向（+1 从 b 到 a，即加上 x(a) − x(b)）。
        跟踪图应是一棵树（问渠《机械制造技术》53.7 节）：两点之间不止一条路说明尺寸重复标注，调用方判不了。"""
        edges = self.edges.get(axis, [])
        adj: dict = {}
        for i, e in enumerate(edges):
            adj.setdefault(e.b, []).append((e.a, i, 1))
            adj.setdefault(e.a, []).append((e.b, i, -1))
        found: list = []

        def dfs(n, seen, used, signs):
            if len(found) >= limit:
                return
            if n == goal:
                found.append(([edges[i] for i in used], list(signs)))
                return
            for m, i, sg in adj.get(n, []):
                if m not in seen:
                    dfs(m, seen | {m}, used + [i], signs + [sg])

        dfs(start, {start}, [], [])
        return found


def _sum(path, signs, *, known_only: bool = False) -> tuple[float, float | None, float | None]:
    """路径各边代数和（极值法）；known_only：缺公差的边只算名义值（给下限用）。"""
    nom, lo, hi = 0.0, 0.0, 0.0
    for e, s in zip(path, signs, strict=True):
        nom += s * e.nom
        if lo is None:
            continue
        if e.lo is None:
            if known_only:
                lo += s * e.nom
                hi += s * e.nom
            else:
                lo = hi = None
            continue
        lo += s * e.lo if s > 0 else s * e.hi
        hi += s * e.hi if s > 0 else s * e.lo
    return nom, lo, hi


def _edge(chart: _Chart, axis, a, b, nom: float, up, lowr, what: str, dim: str = "") -> _Edge | None:
    """一条距离尺寸的边：方向和正负号取零件要求里两要素的位置。"""
    xa, xb = chart.coord(a[0], axis), chart.coord(b[0], axis)
    if xa is None or xb is None or abs(xa - xb) < EPS:
        return None
    s = 1.0 if xa > xb else -1.0
    if up is None or lowr is None:
        return _Edge(a, b, s * nom, None, None, what, dim)
    v1, v2 = s * (nom + lowr), s * (nom + up)
    return _Edge(a, b, s * nom, min(v1, v2), max(v1, v2), what, dim)


def _plane_rows(ix: _Index, plan: Mapping) -> tuple[list[Row], _Chart]:
    chart = _Chart(ix)
    cuts = []           # (轴向, 外法向符号, 上一次节点, 这一次节点, 工序, 工步, 名称, 工序尺寸)
    for bl in plan.get("blanks", []):              # 毛坯尺寸：两个毛坯面（第 0 次）之间的边
        for d in bl["dims"]:
            if d["kind"] != "distance" or "from" not in d:
                continue
            keys = ix.keys(d["features"])
            pa = chart.plane_axis(keys)
            if pa is None:
                continue
            e = _edge(chart, pa[0], chart.node(keys), chart.node(ix.keys(d["from"])), d["nominal_mm"], d.get("upper_mm"),
                      d.get("lower_mm"), f"毛坯尺寸 {d['id']}", f"{bl['workpiece']}:{d['id']}")
            if e is not None:
                chart.add(pa[0], e)
    for op, _s, st in _steps(plan):
        made: dict = {}
        dims = [d for d in st.get("process_dims", []) if d["kind"] == "distance"]
        for d in dims:
            keys = ix.keys(d["features"])
            pa = chart.plane_axis(keys)
            if pa is None:
                continue
            axis, sign = pa
            before = chart.node(keys)
            ref = chart.node(ix.keys(d["from"]))      # 量起的面：那时的那一次（这一步刚做出的也算）
            new = made.get(frozenset(keys)) or chart.bump(keys, d["state"], op["seq"], st["id"])
            made[frozenset(keys)] = new
            e = _edge(chart, axis, new, ref, d["nominal_mm"], d.get("upper_mm"), d.get("lower_mm"),
                      f"工序尺寸 {d['id']}", f"{op['workpiece']}:{d['id']}")
            if e is not None:
                chart.add(axis, e)
            else:
                chart.dropped.append(f"工序尺寸 {d['id']}")
            cuts.append((axis, sign, before, new, op["seq"], st["id"], "、".join(d["features"]), d))
        for p in st.get("produces", []):
            keys = ix.ctx.keys(p["feature"])
            if frozenset(keys) in made or not keys:
                continue
            if chart.plane_axis(keys) is None:
                if all(chart.is_axis(k) for k in keys):      # 孔：记下第几次，孔心位置变了
                    made[frozenset(keys)] = chart.bump(keys, p["state"], op["seq"], st["id"])
                continue
            axis, sign = chart.plane_axis(keys)
            before = chart.node(keys)
            new = chart.bump(keys, p["state"], op["seq"], st["id"])
            made[frozenset(keys)] = new
            cuts.append((axis, sign, before, new, op["seq"], st["id"], p["feature"], None))
    rows = []
    for axis, sign, before, new, seq, step, name, d in cuts:
        row = Row(ALLOWANCE, f"{name} 平面：第 {_ver(before)} 次 → 第 {_ver(new)} 次", seq, step, source=SRC["chart"])
        row.data = {"kind": "plane", "feature": name, "axis": list(axis), "state": chart.state.get(new)}
        row.keys = set(new[0])
        if d is not None:
            row.data["dims"] = [f"{plan_wp(plan, seq)}:{d['id']}"]
        planned = d.get("planned_allowance") if d else None
        if planned:
            row.data["planned_mm"] = planned["value_mm"]
        if _ver(before) == 0 and not any(before in (e.a, e.b) for e in chart.edges.get(axis, [])):
            row.status = UNKNOWN
            row.message = "第一刀：缺毛坯尺寸（毛坯到这个面的距离没有），余量判不了"
            row.missing.append(f"{name}：毛坯尺寸（第一刀余量）")
            rows.append(row)
            continue
        prs = chart.paths(axis, before, new)
        if len(prs) > 1:
            row.status = UNKNOWN
            row.message = "跟踪图里两次之间不止一条路（尺寸重复标注），不知道按哪一条做：" + "；".join(
                "→".join(e.what for e in pp) for pp, _ in prs)
            row.missing.append(f"{name}：重复标注的工序尺寸要删掉一条")
            rows.append(row)
            continue
        pr = prs[0] if prs else None
        if pr is None:
            row.status = UNKNOWN
            gaps = chart.gaps(axis, new)
            row.message = "上一次与这一次之间没有尺寸连起来，余量判不了" + (f"：{'；'.join(gaps)}" if gaps else "")
            row.missing.append(f"{name}：把工序 {chart.where.get(before, ('毛坯',))[0]} 与工序 {seq} 两次加工连起来的尺寸"
                               + (f"（{'；'.join(gaps)}）" if gaps else ""))
            rows.append(row)
            continue
        path, signs = pr
        nom, lo, hi = _sum(path, signs)          # x(新) − x(旧)
        z = -sign * nom
        row.data["path"] = [e.what for e in path]
        row.data["z_nominal_mm"] = _r(z)
        row.data["dims"] = sorted(set(row.data.get("dims", [])) | {e.dim for e in path if e.dim})
        msgs = []
        if lo is None:
            row.status = UNKNOWN
            miss = [e.what for e in path if e.lo is None]
            msgs.append(f"名义余量 {z:.3f}；缺公差：{'、'.join(miss)}")
            row.missing.append(f"{name}：{'、'.join(miss)} 的公差")
            if len(miss) < len(path):
                _, klo, khi = _sum(path, signs, known_only=True)
                kmin = -sign * khi if sign > 0 else -sign * klo
                row.data["z_min_known_mm"] = _r(kmin)
                msgs.append(f"已知各环按极值法（各环独立）最小 {kmin:.3f}（缺公差的环只要公差带包含名义值，最小余量只会更小）"
                            + ("，不会判通过" if kmin <= EPS else ""))
        else:
            zmin, zmax = (-sign * hi, -sign * lo) if sign > 0 else (-sign * lo, -sign * hi)
            row.data.update(z_min_mm=_r(zmin), z_max_mm=_r(zmax))
            if zmin <= EPS:
                row.status = FAIL
                msgs.append(f"余量最小 {zmin:.3f} ≤ 0：会切不出来")
            else:
                row.status = PASS
                msgs.append(f"余量 {zmin:.3f}–{zmax:.3f}（名义 {z:.3f}），尺寸上为正")
        if z <= EPS and row.status != FAIL:
            row.status = FAIL
            msgs.append(f"名义余量 {z:.3f} ≤ 0")
        if planned and abs(planned["value_mm"] - z) > EPS:
            msgs.append(f"规程写的计划余量 {planned['value_mm']:g}，按工序尺寸推得 {z:.3f}，对不上")
            if row.status == PASS:
                row.status = WARN
            elif row.status == UNKNOWN:
                row.data["planned_mismatch"] = True
        row.message = "；".join(msgs)
        rows.append(row)
    return rows, chart


def plan_wp(plan: Mapping, seq: int) -> str:
    for op in plan.get("operations", []):
        if op["seq"] == seq:
            return op["workpiece"]
    return ""


def _ver(node) -> int:
    return max(v for _, v in node[1]) if node[1] else 0


# ---------------------------------------------------------------- 2 图纸尺寸
def _design_pair(ix: _Index, cref: str, c: Mapping) -> tuple[set, set] | None:
    wid = cref.split(":")[0]
    feats = [f"{wid}:{f}" for f in c.get("features", [])]
    if len(feats) == 1 and len(ix.faces(feats[0])) == 2:
        return ix.ctx.keys(f"{feats[0]}#1"), ix.ctx.keys(f"{feats[0]}#2")
    if len(feats) < 2:
        return None
    return ix.ctx.keys(feats[0]), ix.keys(feats[1:])


def _same_dim(ix: _Index, st: Mapping, pair) -> Mapping | None:
    ga, gb = pair
    for d in st.get("process_dims", []):
        if d["kind"] not in ("distance", "position") or "from" not in d:
            continue
        a, b = ix.keys(d["features"]), ix.keys(d["from"])
        if (a, b) in ((ga, gb), (gb, ga)):
            return d
    return None


def _pair_axis(chart: _Chart, ga, gb):
    for g in (ga, gb):
        pa = chart.plane_axis(g)
        if pa is not None:
            return pa[0]
    return None


def _direct(ix: _Index, s: Mapping, st: Mapping, pair) -> bool:
    """这一步直接保证这对要素之间的尺寸：一个是这次装夹做出的，另一个是这一步的定位面或也是这次装夹做出的。"""
    made: set = set()
    for x in s["steps"]:
        for p in x.get("produces", []):
            made |= ix.ctx.keys(p["feature"])
        if x is st:
            break
    locs = {loc["id"]: loc for loc in s["locating"]}
    used = ix.keys([f for d in st.get("datums", []) if d in locs for f in locs[d]["features"]])
    ga, gb = pair
    return any(a and a <= made and b and (b <= used or b <= made) for a, b in ((ga, gb), (gb, ga)))


def _design_rows(ix: _Index, plan: Mapping, chart: _Chart) -> list[Row]:
    realized = {}
    for op, s, st in _steps(plan):
        for cref in st.get("realizes", []):
            realized[cref] = (op, s, st)
    rows = []
    for cref, c in ix.chars.items():
        if c.get("type") != "size" or c.get("size_kind") != "distance":
            continue
        row = Row(DESIGN, cref, source=SRC["review"])
        tol = (float(c["nominal_mm"]) + float(c["lower_mm"]), float(c["nominal_mm"]) + float(c["upper_mm"])) \
            if "upper_mm" in c and "lower_mm" in c else None
        row.data = {"nominal_mm": c["nominal_mm"]}
        if tol:
            row.data["design_mm"] = [_r(tol[0]), _r(tol[1])]
        pair = _design_pair(ix, cref, c)
        if pair is None:
            row.status, row.message = UNKNOWN, "认不出是哪两个要素之间的尺寸"
            rows.append(row)
            continue
        direct = False
        if cref in realized:
            op, s, st = realized[cref]
            row.op, row.step = op["seq"], st["id"]
            d = _same_dim(ix, st, pair)
            direct = d is not None or _direct(ix, s, st, pair)
        if direct:
            if d is not None:
                row.data["dims"] = [f"{op['workpiece']}:{d['id']}"]
                if "upper_mm" not in d or tol is None:
                    row.status, row.message = UNKNOWN, f"工序尺寸 {d['id']} 或图纸尺寸没写公差"
                    row.missing.append(f"{cref}：工序尺寸 {d['id']} 的公差")
                else:
                    lo, hi = d["nominal_mm"] + d["lower_mm"], d["nominal_mm"] + d["upper_mm"]
                    row.data["process_mm"] = [_r(lo), _r(hi)]
                    if lo >= tol[0] - EPS and hi <= tol[1] + EPS:
                        row.status = PASS
                        row.message = f"工序尺寸 {d['id']} {d['nominal_mm']:g}（{d['upper_mm']:+g}/{d['lower_mm']:+g}）落在图纸公差带里"
                    else:
                        row.status = FAIL
                        row.message = (f"工序尺寸 {d['id']} 的公差带 {lo:.3f}–{hi:.3f} 超出图纸 {tol[0]:.3f}–{tol[1]:.3f}")
            else:
                row.status = NA
                row.message = (f"在工序 {op['seq']} 工步 {st['id']} 直接做出，尺寸链只有这一环；"
                               "精度看定位误差（B1c-2）与机床，这里没有可算的组成环")
            rows.append(row)
            continue
        ga, gb = pair
        axis = _pair_axis(chart, ga, gb)
        prs = chart.paths(axis, chart.node(ga), chart.node(gb)) if axis else []
        how = "挂在这一步，但这一步没按另一个要素定位、它也不是这次装夹做出的；" if cref in realized else ""
        if len(prs) > 1:
            row.status = UNKNOWN
            row.message = how + "跟踪图里两要素之间不止一条路（尺寸重复标注）：" + "；".join(
                "→".join(e.what for e in pp) for pp, _ in prs)
            row.missing.append(f"{cref}：重复标注的工序尺寸要删掉一条")
            rows.append(row)
            continue
        if not prs:
            row.status = UNKNOWN
            row.message = how + "工序尺寸连不成尺寸链"
            row.missing.append(f"{cref}：把两要素连起来的工序尺寸")
            rows.append(row)
            continue
        path, signs = prs[0]
        nom, lo, hi = _sum(path, signs)
        row.data["path"] = [e.what for e in path]
        row.data["dims"] = sorted({e.dim for e in path if e.dim})
        if lo is None or tol is None:
            row.status = UNKNOWN
            row.message = how + f"间接得到，名义 {abs(nom):.3f}；链里有组成环没写公差"
            row.missing.append(f"{cref}：尺寸链 {'、'.join(e.what for e in path if e.lo is None)} 的公差")
        else:
            a, b = sorted((abs(lo), abs(hi))) if lo * hi > 0 else (0.0, max(abs(lo), abs(hi)))
            row.data["closing_mm"] = [_r(a), _r(b)]
            ok = a >= tol[0] - EPS and b <= tol[1] + EPS
            row.status = PASS if ok else FAIL
            row.message = how + f"间接得到（极值法）：封闭环 {a:.3f}–{b:.3f}，图纸 {tol[0]:.3f}–{tol[1]:.3f}"
        rows.append(row)
    return rows


# ---------------------------------------------------------------- 3 覆盖
def _coverage_rows(ix: _Index, plan: Mapping) -> list[Row]:
    realized, inspected = {}, {}
    for op, _s, st in _steps(plan):
        for cref in st.get("realizes", []):
            realized.setdefault(cref, f"工序 {op['seq']} 工步 {st['id']}")
    for op in plan.get("operations", []):
        for i in op.get("inspect", []):
            for cref in i.get("characteristics", []):
                inspected.setdefault(cref, []).append(f"工序 {op['seq']}（{i['method']}）")
    rows = []
    for cref, c in ix.chars.items():
        row = Row(COVERAGE, cref, source=SRC["review"])
        whole = c.get("scope") == "part"
        made = realized.get(cref)
        seen = inspected.get(cref)
        row.data = {"type": c.get("type"), "realized": made, "inspected": seen}
        if whole:
            row.data["whole_part"] = True
        msgs = []
        if made is None and not whole:
            row.status = FAIL
            msgs.append("没有工步做出（realizes）")
        elif whole and made is None:
            msgs.append("整件要求，不要求某个工步做出")
        if seen:
            msgs.append("检验：" + "、".join(seen))
        elif c.get("inspection"):
            msgs.append(f"工艺规程里没有这一项检验，只有零件要求写了检验方法（{c['inspection']['method']}）")
            if row.status != FAIL:
                row.status = WARN
        else:
            row.status = FAIL
            msgs.append("工艺规程和零件要求都没写怎么检" + ("（整件要求：要在工艺规程里写明哪道检验查它，如首件全尺寸检验、铸件验收；"
                                                             "不是加工问题）" if whole else ""))
        if row.status == NA:
            row.status = PASS
        row.message = "；".join(msgs)
        rows.append(row)
    return rows


# ---------------------------------------------------------------- 4 基准原则
def _datum_rows(ix: _Index, plan: Mapping, f7_rows) -> list[Row]:
    rows = []
    for r in f7_rows:
        if r.cls == CHAIN:
            rows.append(Row(DATUM, f"基准重合：{r.char}", r.op, r.step, WARN,
                            "基准在前面另一次装夹做成、这一步又没按它定位（B1c-2 分类“基准不重合”），靠前面工序的尺寸间接保证",
                            source=SRC["coincide"]))
    touched: set = set()
    rough_use: dict = {}
    fine_sets: dict = {}
    for op in plan.get("operations", []):
        for s in op.get("setups", []):
            locs = {loc["id"]: loc for loc in s["locating"]}
            fine: dict = {}
            where = f"工序 {op['seq']} 装夹 {s['id']}"
            for loc in s["locating"]:
                if loc["method"] in MEASURE_METHODS:      # 在机测量、找正不是定位元件，另列
                    continue
                for f in loc["features"]:
                    ks = ix.ctx.keys(f)
                    if ks <= touched:
                        fine[frozenset(ks)] = f
                    else:
                        rough_use.setdefault(frozenset(ks), (f, []))[1].append(f"{where}（{METHOD_TEXT.get(loc['method'], loc['method'])}）")
            if fine:
                fine_sets.setdefault(op["workpiece"], {}).setdefault(frozenset(fine), (sorted(fine.values()), []))[1].append(where)
            made_here: set = set()
            for st in s["steps"]:
                used = ix.keys([f for d in st.get("datums", []) if d in locs for f in locs[d]["features"]])
                for p in st.get("produces", []):
                    made_here |= ix.ctx.keys(p["feature"])
                for d in st.get("process_dims", []):
                    if "from" not in d or d["kind"] not in ("distance", "depth"):
                        continue
                    fk = ix.keys(d["from"])
                    if fk <= used or fk <= made_here:
                        continue
                    rows.append(Row(DATUM, f"基准重合：工序尺寸 {d['id']}", op["seq"], st["id"], WARN,
                                    f"从 {'、'.join(d['from'])} 量起，它既不是这一步的定位面、也不是这次装夹做出的，"
                                    "靠前面工序的尺寸间接保证", source=SRC["coincide"]))
            for st in s["steps"]:
                for p in st.get("produces", []):
                    touched |= ix.ctx.keys(p["feature"])
    if not any(r.item.startswith("基准重合") for r in rows):
        rows.append(Row(DATUM, "基准重合", status=PASS, message="工步做出的要求、距离类工序尺寸都在定位基准或同一次装夹上",
                        source=SRC["coincide"]))
    for f, uses in rough_use.values():
        if len(uses) > 1:
            rows.append(Row(DATUM, f"粗基准只用一次：{f}", status=WARN,
                            message=f"铸面 {f} 在 {len(uses)} 次装夹里作定位：{'、'.join(uses)}", source=SRC["rough"]))
    if not any(r.item.startswith("粗基准") for r in rows):
        rows.append(Row(DATUM, "粗基准只用一次", status=PASS, message="每个铸面只在一次装夹里作定位", source=SRC["rough"]))
    for wp, sets in fine_sets.items():
        desc = [f"{'、'.join(feats)}（{'、'.join(uses)}）" for feats, uses in sets.values()]
        if len(sets) > 1:
            rows.append(Row(DATUM, f"基准统一：{wp}", status=WARN,
                            message=f"已加工的定位面用了 {len(sets)} 种组合：{'；'.join(desc)}（铸面、在机测量与找正不算在内；"
                                    "多数零件必然换基准，如互为基准，供工艺员看是否必要）",
                            source=SRC["unify"]))
        else:
            rows.append(Row(DATUM, f"基准统一：{wp}", status=PASS, message=f"已加工的定位面都是 {desc[0]}",
                            source=SRC["unify"]))
    rows.append(Row(DATUM, "互为基准、自为基准、便于装夹", status=NA,
                    message="只凭工序数据判断不了，不查", source="问渠《机械制造技术》56.4 节"))
    return rows


# ---------------------------------------------------------------- 待定项
def _questions(ix: _Index, plan: Mapping, row: Row) -> None:
    """引到这一行的工序尺寸、它自己的要素、特性的待定项：通过、提醒改判不了；只写了工序号的：只列出（关于装夹、定位，
    与尺寸、余量无关）。"""
    if row.status == NA:
        return
    dims = set(row.data.get("dims", []))
    feats: set = set(row.keys)
    if row.section == DESIGN and row.item in ix.chars:
        wid = row.item.split(":")[0]
        feats |= ix.keys([f"{wid}:{f}" for f in ix.chars[row.item].get("features", [])])
    for q in plan.get("open_questions", []):
        refs = q.get("refs", [])
        hit = row.item in refs or bool(dims & set(refs))       # 工序尺寸、特性：按引用本身
        if not hit and feats:                                   # 要素：按几何认同一个面
            hit = any(r.split("#")[0] in ix.feats and ix.ctx.keys(r) & feats for r in refs)
        if hit:
            row.questions.append(q["id"])
        elif row.op is not None and row.op in q.get("operations", []):
            row.op_questions.append(q["id"])
    if row.item in ix.chars:                                    # 零件要求里的待定项（指到这条特性的）
        wid, cid = row.item.split(":", 1)
        for q in ix.req_questions.get(wid, []):
            if cid in q.get("characteristics", []):
                row.questions.append(f"零件要求 {wid} {q['id']}")
    if row.questions:
        if row.status in (PASS, WARN):
            row.status = UNKNOWN
            row.message += f"；待定项 {'、'.join(row.questions)} 涉及这一行，定了再判"
        elif row.status in (UNKNOWN, FAIL):
            row.message += f"；另有待定项 {'、'.join(row.questions)}"
    if row.op_questions:
        row.message += f"；工序 {row.op} 另有待定项 {'、'.join(row.op_questions)}（关于装夹、定位，不影响这一行）"


def evaluate(plan: Mapping, reqs: Mapping[str, Mapping]) -> ChainReport:
    """四部分逐行核对。reqs：工件 id → 零件要求。"""
    ix = _Index(plan, reqs)
    ix.req_questions = {w: list(d.get("open_questions", [])) for w, d in reqs.items()}
    rows = _diameter_rows(ix, plan)
    plane, chart = _plane_rows(ix, plan)
    rows += plane
    rows += _design_rows(ix, plan, chart)
    for r in rows:
        _questions(ix, plan, r)
    rows += _coverage_rows(ix, plan)
    rows += _datum_rows(ix, plan, f7_evaluate(plan, reqs).rows)
    not_checked = list(NOT_CHECKED)
    for w, qs in ix.req_questions.items():
        for q in qs:
            if "余量" in q.get("text", "") and not q.get("characteristics"):
                not_checked.append(f"零件要求 {w} 待定项 {q['id']}：{q['text']}（毛坯余量等级没定，铸出尺寸没有，第一刀余量都判不了）")
    for what in chart.dropped:
        not_checked.append(f"{what} 没进跟踪图：两要素沿这个方向的位置重合或算不出（正负号取模型最终位置，假定中间状态前后顺序不变）")
    return ChainReport(rows, not_checked)

"""F7 定位误差：雅可比法（ADR-0164 第 13.2.1 节第 1、4 条）。纯函数，不联网、不调 LLM、不读数据库。

一道工序恰好 6 个接触、定位矩阵满秩（F1 先判）时，接触点沿法向的偏差 e 与零件的小位移 x = (δp, δθ)（绕原点）满足

    J·x = e，J 的第 i 行 = [n_i, p_i × n_i]（n_i 指向零件内部）

每个误差源是一个独立变量：一维的在区间 [−h, h] 里（定位件高度、削边销间隙、定位面平面度、毛坯尺寸），二维的在半径 r 的
圆盘里（圆柱销在孔里的间隙：孔心可以偏向任意方向）。e 是误差源的线性组合，x = J⁻¹·e 也是。

要素的位置：工序 S 加工出来的要素在零件上偏 −x_S（刀不动、零件动）。要素对基准的偏移 = 两者的小位移之差在要素点上的值；
同一次装夹加工的要素和基准差为零。基准体系没约束的自由度：按最小二乘消去和不消去各算一次（都是上界），取小的；
另用不随自由度变的线性量算出下界，缺数据时判“不通过”只用下界。

最坏情况：一维 = Σ h·|系数| + Σ r·‖系数‖（精确）；二维偏移的模取各方向支撑函数的最大值（方向细分 N_DIR 份，
再除以 cos(Δ/2)，是严格上界，比真值最多大 1×10⁻⁷，相对）。概率法 √Σ(各源单独的量)² 只给一维量，作参考。

单位 mm；系数无量纲。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from engine.workholding.contacts import Contact
from engine.workholding.linalg import Vec, cross, dot, norm, rank, solve

INTERVAL, DISC = "interval", "disc"
LOCATION, LOCATION_DIAMETER = "location", "location_diameter"
ORIENTATION, ORIENTATION_DIAMETER = "orientation", "orientation_diameter"
KINDS = (LOCATION, LOCATION_DIAMETER, ORIENTATION, ORIENTATION_DIAMETER)
N_DIR = 3600
EPS = 1e-12

Expr = dict[str, tuple[float, ...]]          # 误差源名 → 系数（一维 1 个，二维 2 个）
Torsor = dict[str, list[list[float]]]         # 误差源名 → 6 × dim 矩阵（δp 三行、δθ 三行）


@dataclass(frozen=True)
class Source:
    """一个误差源。half_mm：区间的半宽或圆盘半径；缺数据时为 None，并在 missing 里写缺什么、去哪找。"""

    name: str
    kind: str
    half_mm: float | None
    what: str
    source: str = ""
    missing: str = ""

    def __post_init__(self):
        if self.kind not in (INTERVAL, DISC):
            raise ValueError(f"误差源 {self.name} 的类型只能是 interval 或 disc")
        if self.half_mm is None:
            if not self.missing:
                raise ValueError(f"误差源 {self.name} 缺数据时要写明缺什么")
        elif not (math.isfinite(self.half_mm) and self.half_mm >= 0):
            raise ValueError(f"误差源 {self.name} 的半宽要为不小于 0 的有限数")
        elif not self.source:
            raise ValueError(f"误差源 {self.name} 要写出处")

    @property
    def dim(self) -> int:
        return 1 if self.kind == INTERVAL else 2


# ---------------------------------------------------------------- 表达式
def e_add(*terms: tuple[float, Expr]) -> Expr:
    """Σ k·expr"""
    out: dict[str, list[float]] = {}
    for k, ex in terms:
        for s, c in ex.items():
            acc = out.setdefault(s, [0.0] * len(c))
            if len(acc) != len(c):
                raise ValueError(f"误差源 {s} 的维数前后不一致")
            for j, x in enumerate(c):
                acc[j] += k * x
    return {s: tuple(c) for s, c in out.items()}


def t_add(*terms: tuple[float, Torsor]) -> Torsor:
    out: Torsor = {}
    for k, t in terms:
        for s, m in t.items():
            acc = out.setdefault(s, [[0.0] * len(m[0]) for _ in range(6)])
            for i in range(6):
                for j in range(len(m[0])):
                    acc[i][j] += k * m[i][j]
    return out


def point(t: Torsor, q: Sequence[float], d: Sequence[float]) -> Expr:
    """小位移 t 下，点 q 沿方向 d 的位移：d·δp + (q × d)·δθ。"""
    qd = cross(tuple(q), tuple(d))
    w = (*d, *qd)
    return {s: tuple(sum(w[i] * m[i][j] for i in range(6)) for j in range(len(m[0]))) for s, m in t.items()}


def translation(a: Sequence[float]) -> tuple[float, ...]:
    """自由度：沿 a 移动（小位移旋量）。"""
    return (*a, 0.0, 0.0, 0.0)


def rotation(a: Sequence[float], through: Sequence[float]) -> tuple[float, ...]:
    """自由度：绕过 through、方向 a 的轴转动。"""
    return (*cross(tuple(through), tuple(a)), *a)


# ---------------------------------------------------------------- 一道工序
@dataclass
class Setup:
    """一道工序的定位：恰好 6 个接触，加上作用到接触上的误差源。"""

    name: str
    contacts: list[Contact]
    sources: dict[str, Source] = field(default_factory=dict)
    effects: dict[str, dict[str, tuple[float, ...]]] = field(default_factory=dict)   # 源 → 接触 → 系数

    def __post_init__(self):
        names = [k.name for k in self.contacts]
        if len(names) != 6 or len(set(names)) != 6:
            raise ValueError(f"工序 {self.name}：雅可比法只算恰好 6 个（名称不重复的）接触；过定位、欠定位先由 F1 处理")
        if rank(self.rows()) < 6:
            raise ValueError(f"工序 {self.name}：定位矩阵不满秩（F1 判欠定位），算不了定位误差")

    def rows(self) -> list[list[float]]:
        return [[*k.normal, *cross(k.point, k.normal)] for k in self.contacts]

    def add(self, src: Source, coeffs: Mapping[str, float | Sequence[float]]) -> Source:
        if src.name in self.sources:
            raise ValueError(f"误差源 {src.name} 重复")
        names = {k.name for k in self.contacts}
        eff = {}
        for c, v in coeffs.items():
            if c not in names:
                raise ValueError(f"误差源 {src.name}：工序 {self.name} 没有接触 {c}")
            v = (float(v),) if isinstance(v, (int, float)) else tuple(float(x) for x in v)
            if len(v) != src.dim:
                raise ValueError(f"误差源 {src.name} 是 {src.dim} 维的，接触 {c} 的系数给了 {len(v)} 个")
            eff[c] = v
        self.sources[src.name] = src
        self.effects[src.name] = eff
        return src

    # 常用的几种误差源
    def locator(self, contact: str, half_mm: float | None, what: str, source: str = "", missing: str = "") -> Source:
        """定位点沿法向的偏差 ±h（定位件高度公差、定位面在该点的平面度、毛坯尺寸）。"""
        return self.add(Source(f"{self.name}/{contact}", INTERVAL, half_mm, what, source, missing), {contact: 1.0})

    def round_pin(self, contacts: Sequence[str], radius_mm: float | None, what: str, source: str = "", missing: str = "",
                  name: str | None = None) -> Source:
        """圆柱销间隙：孔心相对销心在半径 r = Xmax/2 的圆盘里（contacts 是 `contacts.round_pin` 生成的两个接触）。"""
        a, b = contacts
        return self.add(Source(name or f"{self.name}/{a.rsplit('-', 1)[0]}", DISC, radius_mm, what, source, missing),
                        {a: (1.0, 0.0), b: (0.0, 1.0)})

    def cylinder_size(self, contacts: Sequence[str], half_mm: float | None, what: str, source: str = "", missing: str = "",
                      name: str = "") -> Source:
        """圆柱（外圆）直径偏差 ±Td/2：落在 V 形块上的各接触沿法向都推开 δd/2。"""
        return self.add(Source(name or f"{self.name}/直径", INTERVAL, half_mm, what, source, missing),
                        {c: 0.5 for c in contacts})

    def rigid(self, src: Source, twists: Sequence[Sequence[float]], contacts: Sequence[str] | None = None) -> Source:
        """一层整体的误差（ADR-0177 精度链）：装在这一层上的定位件随它一起移动、转动。twists 每个是单位小位移
        （`translation`、`rotation`），个数等于误差源的维数（区间 1 个、圆盘 2 个）；contacts 是装在这一层上的接触，
        不给就是全部。接触 i 的系数 = n_i ·（twist 在 p_i 处的位移）。"""
        if len(twists) != src.dim:
            raise ValueError(f"误差源 {src.name} 是 {src.dim} 维的，给了 {len(twists)} 个小位移")
        names = list(contacts) if contacts is not None else [k.name for k in self.contacts]
        by = {k.name: k for k in self.contacts}
        coeffs = {}
        for c in names:
            if c not in by:
                raise ValueError(f"误差源 {src.name}：工序 {self.name} 没有接触 {c}")
            k = by[c]
            coeffs[c] = tuple(dot(k.normal, tuple(t[i] + cross(tuple(t[3:]), k.point)[i] for i in range(3))) for t in twists)
        return self.add(src, coeffs)

    def torsor(self) -> Torsor:
        """零件的小位移 x = J⁻¹·e（按误差源分开）。"""
        idx = {k.name: i for i, k in enumerate(self.contacts)}
        out: Torsor = {}
        rows = self.rows()
        for s, eff in self.effects.items():
            dim = self.sources[s].dim
            b = [[0.0] * dim for _ in range(6)]
            for c, v in eff.items():
                b[idx[c]] = list(v)
            out[s] = solve(rows, b)
        return out

    def machined(self) -> Torsor:
        """这道工序加工出来的要素在零件上的偏移：−x。"""
        return t_add((-1.0, self.torsor()))


# ---------------------------------------------------------------- 要求的度量
@dataclass
class Measure:
    """一条要求受定位影响的量：每个“点”一到两个分量（已消去基准体系的自由度）。"""

    kind: str
    rows: list[list[Expr]]
    note: str = ""
    raw: list[list[Expr]] | None = None          # 没消去自由度的（有自由度时才有）
    basis: list[list[float]] | None = None       # 自由度在“所有点所有分量”上的作用，正交单位基


def measure(kind: str, rel: Torsor, points: Sequence[Sequence[float]], dirs: Sequence[Sequence[float]],
            free: Sequence[Sequence[float]] = (), direct: Sequence[Sequence[Expr]] | None = None, note: str = "") -> Measure:
    """把要素对基准的小位移 rel 换成一条要求的度量。

    kind：location（尺寸、宽度带位置度、对称度：偏移的变动范围）、location_diameter（Ø 位置度、同轴度：2 × 偏移模的最大值）、
    orientation（宽度带的垂直度、平行度、倾斜度：两端偏移之差）、orientation_diameter（Ø 带的方向公差）。
    points：要素上取的点（轴线取两端）；dirs：量的方向（一维 1 个，Ø 带 2 个，单位向量）；
    free：基准体系没约束的自由度（`translation`、`rotation`），按最小二乘消去；direct：直接加到各点各分量上的误差源项
    （如 V 形块上母线的 ±Td/2、尺寸链里的其他环）。"""
    if kind not in KINDS:
        raise ValueError(f"度量类型只能是 {KINDS}")
    want = 2 if kind in (LOCATION_DIAMETER, ORIENTATION_DIAMETER) else 1
    if len(dirs) != want:
        raise ValueError(f"{kind} 要 {want} 个方向")
    if kind in (ORIENTATION, ORIENTATION_DIAMETER) and len(points) != 2:
        raise ValueError("方向公差要给要素两端两个点")
    if not points:
        raise ValueError("至少一个点")
    dirs = [tuple(float(x) for x in d) for d in dirs]
    for d in dirs:
        if abs(norm(d) - 1) > 1e-9:
            raise ValueError("方向要是单位向量")
    rows = []
    feff = []        # 每个点每个分量：各自由度的作用
    for pi, q in enumerate(points):
        row, fr = [], []
        for ci, d in enumerate(dirs):
            ex = point(rel, q, d)
            if direct is not None:
                ex = e_add((1.0, ex), (1.0, direct[pi][ci]))
            row.append(ex)
            qd = cross(tuple(q), d)
            fr.append([dot(d, g[:3]) + dot(qd, g[3:]) for g in free])
        rows.append(row)
        feff.append(fr)
    if kind in (ORIENTATION, ORIENTATION_DIAMETER):
        rows = [[e_add((1.0, rows[1][c]), (-1.0, rows[0][c])) for c in range(want)]]
        feff = [[[b - a for a, b in zip(feff[0][c], feff[1][c], strict=True)] for c in range(want)]]
    if free:
        basis = _basis(rows, feff, len(free))
        if basis:
            return Measure(kind, _project(rows, basis), note, rows, basis)
    return Measure(kind, rows, note)


def _slots(rows: list[list[Expr]]) -> list[tuple[int, int]]:
    return [(p, c) for p in range(len(rows)) for c in range(len(rows[p]))]


def _basis(rows: list[list[Expr]], feff: list[list[list[float]]], nfree: int) -> list[list[float]]:
    """自由度在所有点、所有分量合起来的向量上的作用，正交化。"""
    slots = _slots(rows)
    basis: list[list[float]] = []
    for k in range(nfree):
        v = [feff[p][c][k] for p, c in slots]
        n0 = math.sqrt(sum(x * x for x in v))
        if n0 == 0:
            continue
        w = [x / n0 for x in v]
        for q in basis:
            t = sum(a * b for a, b in zip(w, q, strict=True))
            w = [a - t * b for a, b in zip(w, q, strict=True)]
        n1 = math.sqrt(sum(x * x for x in w))
        if n1 > 1e-9:
            basis.append([x / n1 for x in w])
    return basis


def _project(rows: list[list[Expr]], basis: list[list[float]]) -> list[list[Expr]]:
    """减去自由度张成的子空间上的投影（最小二乘取自由度）。"""
    slots = _slots(rows)
    names = {s: len(c) for row in rows for ex in row for s, c in ex.items()}
    out = [[{} for _ in row] for row in rows]
    for s, dim in names.items():
        for j in range(dim):
            a = [rows[p][c].get(s, (0.0,) * dim)[j] for p, c in slots]
            for q in basis:
                k = sum(x * y for x, y in zip(a, q, strict=True))
                a = [x - k * y for x, y in zip(a, q, strict=True)]
            for (p, c), x in zip(slots, a, strict=True):
                out[p][c].setdefault(s, [0.0] * dim)[j] = x
    return [[{s: tuple(v) for s, v in ex.items()} for ex in row] for row in out]


# ---------------------------------------------------------------- 求值
@dataclass
class Evaluation:
    error_mm: float | None                      # 最坏情况（判定用）；缺数据时 None
    rss_mm: float | None                        # 概率法（只一维量，参考）
    missing: list[str]                          # 缺什么（同样的缺项合并，写几处）
    contributions: list[tuple[str, float]]      # 每个误差源单独作用时的量，从大到小
    lower_mm: float | None = None               # 下界（真值不会比它小）；缺数据时缺的按 0 算


def _mult(kind: str) -> float:
    return 2.0 if kind in (LOCATION, LOCATION_DIAMETER) else 1.0


def _sup1(ex: Expr, halfs: Mapping[str, float]) -> float:
    return sum(halfs[s] * (abs(c[0]) if len(c) == 1 else math.hypot(*c)) for s, c in ex.items())


def _sup2(e1: Expr, e2: Expr, halfs: Mapping[str, float]) -> float:
    """二维偏移 (e1·u, e2·u) 的模的最大值的严格上界。"""
    names = set(e1) | set(e2)
    terms = []
    for s in names:
        h = halfs[s]
        if h == 0:
            continue
        a = e1.get(s)
        b = e2.get(s)
        dim = len(a or b)
        a = a or (0.0,) * dim
        b = b or (0.0,) * dim
        terms.append((h, a, b))
    if not terms:
        return 0.0
    best = 0.0
    for k in range(N_DIR):
        t = math.pi * k / N_DIR
        c, s_ = math.cos(t), math.sin(t)
        v = 0.0
        for h, a, b in terms:
            if len(a) == 1:
                v += h * abs(c * a[0] + s_ * b[0])
            else:
                v += h * math.hypot(c * a[0] + s_ * b[0], c * a[1] + s_ * b[1])
        best = max(best, v)
    return best / math.cos(math.pi / (2 * N_DIR))


def _error_rows(kind: str, rows: list[list[Expr]], halfs: Mapping[str, float]) -> float:
    if kind in (LOCATION, ORIENTATION):
        return _mult(kind) * max(_sup1(r[0], halfs) for r in rows)
    return _mult(kind) * max(_sup2(r[0], r[1], halfs) for r in rows)


def _error(m: Measure, halfs: Mapping[str, float]) -> float:
    """最坏情况的上界：有自由度时，最小二乘消去与不消去两者都是上界，取小的。"""
    e = _error_rows(m.kind, m.rows, halfs)
    if m.raw is not None:
        e = min(e, _error_rows(m.kind, m.raw, halfs))
    return e


N_LOW = 72


def _lower(m: Measure, halfs: Mapping[str, float]) -> float:
    """最坏情况的下界（真值不会比它小）。

    没有自由度：一维是精确值；二维取方向细分的最大值（不除 cos）。有自由度：用“不随自由度变”的线性量 φ = Σ c·v
    （c 与自由度的作用正交、各点分量块的模之和为 1）：对任何自由度取值 |φ| ≤ 各点偏移模的最大值，所以
    sup|φ| 是下界；c 取各点、各方向的单位向量去掉自由度分量后归一。"""
    rows = m.raw if m.raw is not None else m.rows
    if m.raw is None:
        if m.kind in (LOCATION, ORIENTATION):
            return _error_rows(m.kind, rows, halfs)
        return _error_rows(m.kind, rows, halfs) * math.cos(math.pi / (2 * N_DIR))
    slots = _slots(rows)
    ncomp = len(rows[0])
    dirs = [(1.0,)] if ncomp == 1 else [(math.cos(math.pi * k / N_LOW), math.sin(math.pi * k / N_LOW)) for k in range(N_LOW)]
    best = 0.0
    for p0 in range(len(rows)):
        for w in dirs:
            g = [w[c] if p == p0 else 0.0 for p, c in slots]
            for q in m.basis:
                t = sum(a * b for a, b in zip(g, q, strict=True))
                g = [a - t * b for a, b in zip(g, q, strict=True)]
            blocks: dict[int, float] = {}
            for (p, _c), x in zip(slots, g, strict=True):
                blocks[p] = blocks.get(p, 0.0) + x * x
            norm1 = sum(math.sqrt(v) for v in blocks.values())
            if norm1 < 1e-12:
                continue
            phi = e_add(*[(x / norm1, rows[p][c]) for (p, c), x in zip(slots, g, strict=True) if x != 0.0])
            best = max(best, _sup1(phi, halfs))
    return _mult(m.kind) * best


def _used(m: Measure) -> dict[str, float]:
    """度量里出现的误差源 → 最大系数（判断它对这条要求有没有影响）。"""
    out: dict[str, float] = {}
    for r in m.rows:
        for ex in r:
            for s, c in ex.items():
                out[s] = max(out.get(s, 0.0), max(abs(x) for x in c))
    return out


def evaluate(m: Measure, sources: Mapping[str, Source]) -> Evaluation:
    used = _used(m)
    unknown = [s for s in used if s not in sources]
    if unknown:
        raise ValueError(f"度量里有没登记的误差源：{unknown}")
    lack = [s for s, k in used.items() if sources[s].half_mm is None and k > EPS]
    count: dict[str, int] = {}
    for s in lack:
        count[sources[s].missing] = count.get(sources[s].missing, 0) + 1
    missing = [t + (f"（{n} 处）" if n > 1 else "") for t, n in count.items()]
    halfs = {s: (sources[s].half_mm or 0.0) for s in used}
    contrib = []
    for s in used:
        if sources[s].half_mm is None:
            continue
        one = {t: (halfs[t] if t == s else 0.0) for t in used}
        contrib.append((s, _error(m, one)))
    contrib.sort(key=lambda x: -x[1])
    if missing:
        return Evaluation(None, None, missing, contrib, _lower(m, halfs))
    rss = None
    if m.kind in (LOCATION, ORIENTATION):
        rss = max(_mult(m.kind) * math.sqrt(sum((halfs[s] * (abs(c[0]) if len(c) == 1 else math.hypot(*c))) ** 2
                                                for s, c in r[0].items())) for r in m.rows)
    return Evaluation(_error(m, halfs), rss, [], contrib, _lower(m, halfs))


# ---------------------------------------------------------------- 反算
def _bisect(f: Callable[[float], float], limit: float) -> float:
    """f 单调不减、f(0) ≤ limit：求 f(h) ≤ limit 的最大 h。"""
    hi = 1e-3
    while f(hi) <= limit:
        hi *= 2
        if hi > 1e6:
            return math.inf
    lo = 0.0
    for _ in range(200):
        mid = (lo + hi) / 2
        if f(mid) <= limit:
            lo = mid
        else:
            hi = mid
        if hi - lo <= 1e-12 * max(1.0, hi):
            break
    return lo


def max_half(m: Measure, sources: Mapping[str, Source], name: str, limit_mm: float) -> float | None:
    """其余误差源不变，误差源 name 的半宽最大能给多少才使这条要求的定位误差 ≤ limit_mm。

    其余误差源已经超过 limit 时返回 None（放多紧都不够）；name 对这条要求没影响时返回 inf。其余误差源缺数据时报错。"""
    used = _used(m)
    if name not in sources:
        raise ValueError(f"没有误差源 {name}")
    lacking = [s for s in used if s != name and sources[s].half_mm is None and used[s] > EPS]
    if lacking:
        raise ValueError(f"反算 {name} 要先有其余误差源的数：缺 {lacking}")
    if used.get(name, 0.0) <= EPS:
        return math.inf
    halfs = {s: (sources[s].half_mm or 0.0) for s in used}

    def f(h: float) -> float:
        return _error(m, {**halfs, name: h})

    if f(0.0) > limit_mm:
        return None
    return _bisect(f, limit_mm)


def allocate(m: Measure, sources: Mapping[str, Source], names: Sequence[str], limit_mm: float) -> dict[str, float] | None:
    """几个误差源一起放：按“对这条要求的影响相等”分配半宽（各源单独作用时的量相等），使定位误差 ≤ limit_mm。"""
    used = _used(m)
    halfs = {s: (sources[s].half_mm or 0.0) for s in used}
    rest = [s for s in used if s not in names and sources[s].half_mm is None and used[s] > EPS]
    if rest:
        raise ValueError(f"分配前要先有其余误差源的数：缺 {rest}")
    gain = {}
    for s in names:
        if used.get(s, 0.0) <= EPS:
            continue
        gain[s] = _error(m, {t: (1.0 if t == s else 0.0) for t in used})
    base = {**halfs, **{s: 0.0 for s in names}}
    if _error(m, base) > limit_mm:
        return None

    def f(k: float) -> float:
        return _error(m, {**base, **{s: k / g for s, g in gain.items()}})

    k = _bisect(f, limit_mm)
    return {s: (k / gain[s] if s in gain else math.inf) for s in names}


# ---------------------------------------------------------------- 方便函数
def unit_vec(*a: float) -> Vec:
    n = math.sqrt(sum(x * x for x in a))
    return tuple(x / n for x in a)

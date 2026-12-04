"""相似零件找旧夹具（ADR-0164 第 11 节）。确定性，纯函数：不联网、不调用 AI、不读写文件。

- 形状描述：外接长方体三边（从大到小）、实体体积占外接长方体的比例、长方体个数、面数、这次加工的面个数；
  有加工特征时再比型腔个数、孔个数与孔径。
- 打分：三边按对数比值的差，比例与个数按差，加权相加；分数小的排前。权只管先后，不管能不能用——
  找回来的旧夹具一律按新零件重新校核（plan.evaluate），能不能用由校核定，不设“够相似”的门槛。
- 复用：旧候选换到新零件（面按编号或“外法向相同、中心最近”对上，点按在面上的相对位置；不行再试镜像），
  点落不到新零件的面上才试镜像；先只用旧记录那套元件拼，拼不出再放开到全部库存；报原样复用、同一套元件挪位、要换元件、不能复用（有不通过的项）或判不了（缺数据）。
"""

from __future__ import annotations

import itertools
import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from engine.fixture import inventory as I
from engine.fixture import plan as P

# 排序用的权（只管先后）：三边的对数比值差最要紧，其次是形状（体积比例、长方体与面的个数）、加工特征
W_DIM = 4.0
W_FILL = 2.0
W_BOX = 0.5
W_FACE = 0.1
W_MACHINED = 0.5
W_POCKET = 0.5
W_HOLE = 0.3
W_HOLE_D = 1.0
MIRRORS = ((False, False), (True, False), (False, True), (True, True))
EPS = 1e-9

KIND_SAME = "原样复用"
KIND_MOVED = "同一套元件挪位"
KIND_CHANGED = "要换元件"
KIND_NONE = "不能复用"
KIND_UNKNOWN = "判不了"


@dataclass(frozen=True)
class Shape:
    dims: tuple[float, float, float]           # 外接长方体三边，从大到小
    fill: float                                # 实体体积 / 外接长方体体积
    boxes: int
    faces: int
    machined: int
    pockets: int | None = None                 # 没给加工特征时为 None（不比）
    holes: tuple[float, ...] | None = None     # 孔径，从小到大


def _bbox(boxes) -> tuple[tuple[float, ...], tuple[float, ...]]:
    return (tuple(min(b.lo[k] for b in boxes) for k in range(3)), tuple(max(b.hi[k] for b in boxes) for k in range(3)))


def union_volume(boxes) -> float:
    """长方体并集的体积（坐标压缩，重叠部分只算一次）"""
    xs, ys, zs = (sorted({v for b in boxes for v in (b.lo[k], b.hi[k])}) for k in range(3))
    vol = 0.0
    for (x0, x1), (y0, y1), (z0, z1) in itertools.product(itertools.pairwise(xs), itertools.pairwise(ys), itertools.pairwise(zs)):
        cx, cy, cz = (x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2
        if any(b.lo[0] < cx < b.hi[0] and b.lo[1] < cy < b.hi[1] and b.lo[2] < cz < b.hi[2] for b in boxes):
            vol += (x1 - x0) * (y1 - y0) * (z1 - z0)
    return vol


def describe(part: P.PartDef, features: Sequence[Mapping] | None = None) -> Shape:
    if not part.boxes:
        raise ValueError("零件没有长方体")
    lo, hi = _bbox(part.boxes)
    ext = tuple(hi[k] - lo[k] for k in range(3))
    if any(not math.isfinite(e) or e <= 0 for e in ext):
        raise ValueError("零件外接长方体的三边要为正的有限数")
    fill = union_volume(part.boxes) / (ext[0] * ext[1] * ext[2])
    pockets = holes = None
    if features:
        pockets = sum(1 for f in features if f.get("type") == "pocket")
        holes = tuple(sorted(float(f["d"]) for f in features if f.get("type") == "hole"))
        if any(not math.isfinite(d) or d <= 0 for d in holes):
            raise ValueError("孔径要为正的有限数")
    return Shape(tuple(sorted(ext, reverse=True)), fill, len(part.boxes), len(part.faces), len(part.machined), pockets, holes)


def _holes_gap(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    """孔径表的差：按从小到大配对，对数比值差相加；多出来的孔每个算 1"""
    n = min(len(a), len(b))
    return sum(abs(math.log(a[i] / b[i])) for i in range(n)) + abs(len(a) - len(b))


def distance(a: Shape, b: Shape) -> float:
    d = W_DIM * sum(abs(math.log(x / y)) for x, y in zip(a.dims, b.dims, strict=True))
    d += W_FILL * abs(a.fill - b.fill) + W_BOX * abs(a.boxes - b.boxes) + W_FACE * abs(a.faces - b.faces)
    d += W_MACHINED * abs(a.machined - b.machined)
    if a.pockets is not None and b.pockets is not None:
        d += W_POCKET * abs(a.pockets - b.pockets) + W_HOLE * abs(len(a.holes) - len(b.holes))
        d += W_HOLE_D * _holes_gap(a.holes, b.holes)
    return d


@dataclass(frozen=True)
class Match:
    record_id: str
    score: float
    part_name: str
    note: str = ""


def rank(part: P.PartDef, records: Sequence[Mapping], features: Sequence[Mapping] | None = None, *,
         top: int = 5, mounted: Sequence[str] = ()) -> list[Match]:
    """按形状相近排旧夹具记录（被新版本取代的不列）；在用的照样列，注明“在用”"""
    if not isinstance(top, int) or isinstance(top, bool) or top < 1:
        raise ValueError("要列的个数要是正整数")
    me = describe(part, features)
    gone = {r.get("supersedes") for r in records if r.get("supersedes")}
    out = []
    for r in records:
        if r["id"] in gone:
            continue
        old = describe(I.part_from(r["part"]), I.features_from(r["part"]) or None)
        if (me.pockets is None) != (old.pockets is None):
            old = Shape(old.dims, old.fill, old.boxes, old.faces, old.machined)
            me2 = Shape(me.dims, me.fill, me.boxes, me.faces, me.machined)
        else:
            me2 = me
        out.append(Match(r["id"], distance(me2, old), r["part"]["name"], "在用" if r["id"] in mounted else ""))
    out.sort(key=lambda m: (m.score, m.record_id))
    return out[:top]


# ---------------------------------------------------------------- 旧候选换到新零件
def _rel(v, lo, hi, k: int, mirror: tuple[bool, bool]) -> float:
    ext = hi[k] - lo[k]
    u = (v - lo[k]) / ext if ext > EPS else 0.5
    return 1 - u if k < 2 and mirror[k] else u


def _mirror_n(n, mirror: tuple[bool, bool]) -> tuple[float, float, float]:
    return tuple(-n[k] if k < 2 and mirror[k] else n[k] for k in range(3))


def _same_dir(a, b) -> bool:
    return all(abs(a[k] - b[k]) < 1e-9 for k in range(3))


def _center(f) -> tuple[float, float, float]:
    return tuple(sum(q[k] for q in f.outline) / len(f.outline) for k in range(3))


def _face_box(f):
    return tuple(min(q[k] for q in f.outline) for k in range(3)), tuple(max(q[k] for q in f.outline) for k in range(3))


def match_face(old: P.PartDef, fid: str, new: P.PartDef, mirror: tuple[bool, bool]):
    """旧零件的面 fid 在新零件上对应哪个面：编号相同且外法向（镜像后）相同；否则外法向相同、相对中心最近；没有返回 None"""
    of = {f.id: f for f in old.faces}.get(fid)
    if of is None:
        return None
    want = _mirror_n(of.normal, mirror)
    nf = {f.id: f for f in new.faces}
    if fid in nf and _same_dir(nf[fid].normal, want):
        return nf[fid]
    olo, ohi = _bbox(old.boxes)
    nlo, nhi = _bbox(new.boxes)
    oc = _center(of)
    rc = tuple(_rel(oc[k], olo, ohi, k, mirror) for k in range(3))
    best = None
    for f in new.faces:
        if not _same_dir(f.normal, want):
            continue
        c = _center(f)
        d = sum((_rel(c[k], nlo, nhi, k, (False, False)) - rc[k]) ** 2 for k in range(3))
        if best is None or d < best[0] - 1e-12:
            best = (d, f)
    return best[1] if best else None


def map_candidate(old: P.PartDef, cand: P.Candidate, new: P.PartDef, mirror: tuple[bool, bool] = (False, False)) -> P.Candidate:
    """旧候选换到新零件：面对上，点按它在旧面外接框里的相对位置放到新面上。对不上抛 ValueError"""
    fmap = {}
    for fid in (*cand.datums, cand.clamp_face):
        g = match_face(old, fid, new, mirror)
        if g is None:
            raise ValueError(f"旧零件的面 {fid} 在新零件上找不到外法向相同的面")
        fmap[fid] = g
    if len({fmap[d].id for d in cand.datums}) != 3:
        raise ValueError("三个基准面在新零件上对到了同一个面")
    ofaces = {f.id: f for f in old.faces}
    pts = []
    for p in cand.points:
        of, nf = ofaces[p.face], fmap[p.face]
        lo, hi = _face_box(of)
        nlo, nhi = _face_box(nf)
        q = []
        for k in range(3):
            if hi[k] - lo[k] > EPS and nhi[k] - nlo[k] > EPS:
                u = _rel(p.point[k], lo, hi, k, mirror)
                q.append(nlo[k] + u * (nhi[k] - nlo[k]))
            else:
                q.append(nf.origin[k])
        pts.append(P.CandPoint(p.name, nf.id, tuple(float(f"{v:.12g}") for v in q)))
    return P.Candidate(cand.name or "旧夹具", tuple(fmap[d].id for d in cand.datums), pts, fmap[cand.clamp_face].id,
                       cand.clamp_count, f"由旧夹具换过来（镜像 x={mirror[0]}、y={mirror[1]}）")


# ---------------------------------------------------------------- 复用
def _fits(ev: P.Evaluation) -> bool:
    """换过去的候选在新零件上站得住（结构、F1、F2 都没判不通过）"""
    return all(k in ev.results and ev.results[k].status != "fail" for k in ("结构", "F1", "F2"))


@dataclass
class Reuse:
    record_id: str
    kind: str
    candidate: P.Candidate | None = None
    evaluation: P.Evaluation | None = None
    mirror: tuple[bool, bool] = (False, False)
    changed: list[str] = field(default_factory=list)       # 与旧夹具比变了的柱子
    notes: list[str] = field(default_factory=list)
    plates: list = field(default_factory=list)             # 拼出来时用的底板、件数（接问渠CAM 时照用）
    stock: dict = field(default_factory=dict)

    @property
    def verdict(self) -> str:
        """重新校核的结论：pass、fail，或 unknown（没有不通过的项但缺数据；也包括没能换到新零件上）"""
        if self.evaluation is None:
            return "fail" if self.kind == KIND_NONE else "unknown"
        return P.verdict(self.evaluation)

    @property
    def usable(self) -> bool:
        return self.evaluation is not None and self.evaluation.passed


def _col_keys(cols) -> Counter:
    return Counter((c["target"], tuple(c["cell"]), int(c["rot"]), tuple(c["parts"])) for c in cols)


def _diff(old: Mapping, new: Mapping) -> list[str]:
    a, b = _col_keys(old["columns"]), _col_keys(new["columns"])
    out = []
    for t, cell, rot, parts in sorted((a - b).elements()):
        out.append(f"旧：{t} 在 ({cell[0]}, {cell[1]}) 孔、转 {rot}°、{' / '.join(parts)}")
    for t, cell, rot, parts in sorted((b - a).elements()):
        out.append(f"新：{t} 在 ({cell[0]}, {cell[1]}) 孔、转 {rot}°、{' / '.join(parts)}")
    if old["plate"] != new["plate"]:
        out.insert(0, f"底板：旧 {old['plate']}，新 {new['plate']}")
    return out


def reuse(rec: Mapping, new: P.PartDef, plates: Sequence[Mapping], stock: Mapping[str, int], comps: Mapping[str, Mapping],
          settings: P.Settings) -> Reuse:
    """拿旧夹具记录给新零件用：先只用旧那套元件（与现有库存取小）拼，再放开到全部库存；都按新零件全套校核。
    plates、stock 是现在能用的（在用的已扣掉）"""
    I.check_record(rec)
    old = I.part_from(rec["part"])
    oc = I.candidate_from(rec["candidate"])
    notes = []
    gone = [k for k in rec["bom"] if k not in comps and k not in {p["id"] for p in plates}]
    if gone:
        notes.append("旧夹具的这些元件现在库里没有或不在库：" + "、".join(gone))
    else:
        try:
            if I.components_sha(rec["bom"], comps, plates) != rec["components_sha256"]:
                notes.append("元件库改过：旧夹具所用元件的参数与存记录时不一样（照样按现在的参数重新校核，请人看一眼）")
        except I.InventoryError:
            pass
    tries = []
    for m in MIRRORS:
        try:
            tries.append((m, map_candidate(old, oc, new, m)))
        except ValueError as exc:
            notes.append(f"镜像 x={m[0]}、y={m[1]}：{exc}")
    if not tries:
        return Reuse(rec["id"], KIND_NONE, notes=notes)
    own = {k: min(v, stock.get(k, 0)) for k, v in rec["bom"].items() if k in comps}
    own_plates = [p for p in plates if p["id"] == rec["assembly"]["plate"]]
    last = None
    for phase, (pl, st) in enumerate(((own_plates, own), (list(plates), dict(stock)))):
        if not pl:
            continue
        for m, cand in tries:
            ev = P.evaluate(cand, new, pl, st, comps, settings)
            last = (m, cand, ev, pl, st)
            if not ev.passed:
                if _fits(ev):                   # 点换得过去、是拼不出（或别的项不过）：镜像只改点位，不再试
                    break
                continue
            got = I.assembly_dict(ev.assembly)
            changed = _diff(rec["assembly"], got)
            if phase == 0:
                kind = KIND_MOVED if changed else KIND_SAME
            else:
                extra = Counter(ev.assembly.bom) - Counter(rec["bom"])
                kind = KIND_CHANGED if extra else KIND_MOVED
            return Reuse(rec["id"], kind, cand, ev, m, changed, notes, list(pl), dict(st))
        if phase == 0:
            notes.append("只用旧夹具那套元件拼不出，放开到全部库存")
    if last is None:
        return Reuse(rec["id"], KIND_NONE, notes=[*notes, "没有在库的底板"])
    m, cand, ev, pl, st = last                         # 报最后一轮（全部库存）为什么不行
    kind = KIND_NONE if P.verdict(ev) == "fail" else KIND_UNKNOWN
    return Reuse(rec["id"], kind, cand, ev, m, [], [*notes, *ev.feedback[:5]], list(pl), dict(st))

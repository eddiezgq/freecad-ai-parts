"""三族三矩阵（ADR-0260 第一、二节，S2）：零件面邻接矩阵 A_p、接触矩阵 C、夹具连接矩阵 A_f，以及在它们上面的定位判断。

纯函数：只读本仓库的规则表（schema/rules/contact-wrench.json、scheme-families.json），不联网、不调 AI。
- A_p 由零件几何（extract_part_occ.py 带 --edges 生成）算：对角是面的属性，非零元是相交边的类型和二面角；稀疏存。
- C 由拼好的夹具（realpart / realpins 的 Result，底板坐标）算：每一行是一个点接触（零件面 × 夹具端口），带接触类型
  （照接触签名表）、作用（支承、定位、压紧、辅助支承）、是否进定位秩、单向还是双向。
- A_f 也由拼好的夹具算：底板、元件柱里每件、定位板、销之间的连接（孔位螺栓、叠放、压装）。
- 定位：把 C 里进定位秩的接触交给 F1（engine/workholding/locating.check_locating），方案族豁免的自由度（只有轴、盘套族的
  “绕轴线转动”）作为允许不约束的运动传进去——没限住的运动都落在豁免的运动里（秩至少 6 − 豁免数），才算定位完全。
- 支承柱的元件种类没登记、接触类型对不上时，这一行只记不进定位秩（不拿猜的接触去判定位），写进 notes。
- 夹得住仍由 F3（engine/workholding/clamping）判，这里不重算；C 只把它用到的接触按同一张表记下来。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

from engine.result import UNKNOWN, CheckResult, Finding
from engine.workholding.contacts import Contact
from engine.workholding.locating import Locating, Motion, check_locating

RULES = Path(__file__).resolve().parents[2] / "schema" / "rules"


@cache
def contact_table() -> dict:
    return json.loads((RULES / "contact-wrench.json").read_text(encoding="utf-8"))


@cache
def scheme_table() -> dict:
    return json.loads((RULES / "scheme-families.json").read_text(encoding="utf-8"))


@cache
def endcyl_table() -> dict:
    """端面加圆柱的模板（ADR-0260 S18）：不挂在零件大类上，别的都拼不出来时才用"""
    return json.loads((RULES / "scheme-endcyl.json").read_text(encoding="utf-8"))


@cache
def flat4_table() -> dict:
    """大平面四点等高支承（ADR-0260 S19）：原来的方案没过关、或者要靠辅助支承才过关时才用"""
    return json.loads((RULES / "scheme-flat4.json").read_text(encoding="utf-8"))


@cache
def pins_table() -> dict:
    """一面两销、压板压低台阶正对支承（ADR-0260 S21）"""
    return json.loads((RULES / "scheme-pins.json").read_text(encoding="utf-8"))


@cache
def axle_table() -> dict:
    """横放的轴，两块 V 形块可托不同直径（ADR-0260 S22）"""
    return json.loads((RULES / "scheme-axle.json").read_text(encoding="utf-8"))


@cache
def cradle_table() -> dict:
    """横放的轴，半圆座托、压瓦压：V 形块会压出印子时用（ADR-0260 S26）"""
    return json.loads((RULES / "scheme-cradle.json").read_text(encoding="utf-8"))


@cache
def vise_table() -> dict:
    """平口钳夹一对平行侧面（ADR-0260 S26）"""
    return json.loads((RULES / "scheme-vise.json").read_text(encoding="utf-8"))


@cache
def chuck_table() -> dict:
    """三爪卡盘软爪抱外圆、撑内孔（ADR-0260 S27）"""
    return json.loads((RULES / "scheme-chuck.json").read_text(encoding="utf-8"))


@cache
def soft_table() -> dict:
    """平口钳装软钳口（ADR-0260 S27）"""
    return json.loads((RULES / "scheme-soft.json").read_text(encoding="utf-8"))


@cache
def clasp_table() -> dict:
    """横放的轴，两副两半抱紧座（ADR-0260 S35）"""
    return json.loads((RULES / "scheme-clasp.json").read_text(encoding="utf-8"))


@cache
def pocket_table() -> dict:
    """仿形座的模板表（ADR-0260 S36）"""
    return json.loads((RULES / "scheme-pocket.json").read_text(encoding="utf-8"))


@cache
def arbor_table() -> dict:
    """齿轮、环、盘，心轴加端面垫圈压紧（ADR-0260 S35）"""
    return json.loads((RULES / "scheme-arbor.json").read_text(encoding="utf-8"))


@cache
def bolt_table() -> dict:
    """螺钉穿过零件自己的孔锁紧的规则表（ADR-0260 S41）"""
    return json.loads((RULES / "scheme-bolt.json").read_text(encoding="utf-8"))


@cache
def bore_table() -> dict:
    """一孔一面：齿轮、盘（ADR-0260 S22）"""
    return json.loads((RULES / "scheme-bore.json").read_text(encoding="utf-8"))


@cache
def site_table() -> dict:
    """压点选在厚实处，支承和压板分开选（ADR-0260 S24）"""
    return json.loads((RULES / "scheme-site.json").read_text(encoding="utf-8"))


TEMPLATES = ("endcyl", "axle", "cradle", "pins", "bore", "flat4", "site", "vise", "chuck", "soft", "clasp", "arbor", "pocket", "bolt")      # 直接模板的族号前缀，按先后


def is_template(fid: str | None) -> bool:
    """这个方案族号是不是直接模板的（endcyl-VS、axle-VV…）"""
    return (fid or "").split("-")[0] in TEMPLATES


def contact_types() -> dict[str, dict]:
    return {e["id"]: e for e in contact_table()["entries"]}


def contact_of(kind: str | None) -> str | None:
    """元件种类 → 接触类型（接触签名表的 kind_contact）；辅助支承、垫块、没登记的种类返回 None"""
    return {m["kind"]: m["contact"] for m in contact_table()["kind_contact"]}.get(kind or "")


def template_entries() -> list[dict]:
    """按零件形状直接放件的方案族模板（ADR-0260 S18–S24），各表合起来"""
    return [e for t in (endcyl_table, axle_table, cradle_table, pins_table, bore_table, flat4_table, site_table, vise_table, chuck_table, soft_table, clasp_table, arbor_table, pocket_table, bolt_table) for e in t()["entries"]]


def scheme_family(fid: str) -> dict:
    for e in scheme_table()["entries"] + template_entries():
        if e["id"] == fid:
            return e
    raise KeyError(f"方案族表里没有 {fid}")


def family_for_class(shape_class: str) -> dict | None:
    """零件大类 → 方案族（七类各一族）"""
    return next((e for e in scheme_table()["entries"] if shape_class in e["classes"]), None)


# ---------------------------------------------------------------- A_p
@dataclass(frozen=True)
class PartMatrix:
    """零件面邻接矩阵（稀疏）：faces[i] 是面 i 的属性；adj[(i, j)]（i < j）是相交边的类型和二面角"""

    faces: tuple[dict, ...]
    adj: Mapping[tuple[int, int], dict]

    @property
    def n(self) -> int:
        return len(self.faces)

    def neighbors(self, i: int) -> list[int]:
        return sorted({b if a == i else a for a, b in self.adj if i in (a, b)})

    def degree(self, i: int) -> int:
        return len(self.neighbors(i))


def part_matrix(geom: Mapping) -> PartMatrix:
    """零件几何（faces、edges）→ A_p。没有 edges（老格式、没加 --edges）时报错：没有相邻关系就没有这个矩阵"""
    if "edges" not in geom:
        raise ValueError("零件几何没有面邻接（edges）：用 extract_part_occ.py --edges 重新生成")
    faces = tuple({"surface": f["surface"], "area_mm2": f["area_mm2"], "normal": f.get("normal"),
                   "radius_mm": f.get("radius_mm")} for f in geom["faces"])
    adj: dict[tuple[int, int], dict] = {}
    for e in geom["edges"]:
        a, b = e["faces"]
        if a == b:
            continue                                   # 缝合边（同一面自己接自己）不算相邻
        key = (min(a, b), max(a, b))
        old = adj.get(key)
        if old is None:
            adj[key] = {"kind": e["kind"], "dihedral_deg": e.get("dihedral_deg"), "length_mm": e.get("length_mm", 0.0)}
        else:                                          # 两面之间多条边：长度相加，类型不一致记 mixed
            old["length_mm"] = (old["length_mm"] or 0.0) + (e.get("length_mm") or 0.0)
            if old["kind"] != e["kind"]:
                old["kind"] = "mixed"
    return PartMatrix(faces, adj)


# ---------------------------------------------------------------- C、A_f
@dataclass(frozen=True)
class Row:
    """接触矩阵的一行：一个点接触（底板坐标）"""

    name: str
    role: str                 # support | locate | clamp | aux
    contact: str | None       # 接触签名表的类型；None = 不在表里（只记不判）
    point: tuple[float, float, float]
    normal: tuple[float, float, float]
    element: str | None = None
    kind: str | None = None
    in_rank: bool = True
    unilateral: bool = True
    slick: bool = False       # 有间隙的窝壁：只顶不摩擦，算夹得住时不许靠它卡死（ADR-0260 S36）
    pushed: bool = False      # 扇形爪：又定位又推，力和压紧点一样大，不许当成要多大有多大的反力（ADR-0260 S38）
    cap_n: float | None = None        # 定位的销最多顶多大的力（孔壁压强、销的弯曲定的，ADR-0260 S41）；None 不限


@dataclass(frozen=True)
class Link:
    """夹具连接矩阵的一条边：a、b 是元件节点名，how 是连接方式"""

    a: str
    b: str
    how: str                  # bolt（底板孔位螺栓）| stack（叠放）| press_fit（压装）| on_plate（装在定位板上）
    where: str = ""


@dataclass
class System:
    """工件 + 夹具：A_p、C、A_f（分块矩阵 [[A_p, C], [Cᵀ, A_f]] 的三块）"""

    part: PartMatrix | None
    rows: list[Row] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)
    nodes: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def rank_contacts(self) -> list[Contact]:
        return [Contact.make(r.name, r.point, r.normal) for r in self.rows if r.in_rank]

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for r in self.rows:
            out[r.role] = out.get(r.role, 0) + 1
        return out

    def to_json(self) -> dict:
        return {"rows": [{"name": r.name, "role": r.role, "contact": r.contact, "point": list(r.point),
                          "normal": list(r.normal), "element": r.element, "kind": r.kind, "in_rank": r.in_rank,
                          "unilateral": r.unilateral} for r in self.rows],
                "links": [{"a": k.a, "b": k.b, "how": k.how, "where": k.where} for k in self.links],
                "nodes": list(self.nodes), "notes": list(self.notes),
                "part": None if self.part is None else {"faces": self.part.n, "edges": len(self.part.adj)}}


def _pin_base(name: str) -> str:
    """销接触名 → 销名：L2-1、L2-2 是同一个销（圆柱销）的两个方向，L3 是菱形销"""
    head, _, tail = name.partition(" ")[0].rpartition("-")
    return head if head and tail.isdigit() else name.partition(" ")[0]


def _support_kind(a, name: str):
    """定位柱：按名字（L1.1 …）或接触点找到元件柱，取最上面那件"""
    for c in a.columns:
        if c.target == name or c.target.startswith(name + " "):
            return c.parts[-1].elem.comp_id, c.parts[-1].elem.kind
    return None, None


def system_of(result, geom: Mapping | None = None) -> System:
    """拼好的夹具（realpart / realpins 的 Result）→ System。Result 没拼出来（assembly 不是 ok）时只给 A_p。"""
    s = System(part_matrix(geom) if geom is not None and "edges" in geom else None)
    a = getattr(result, "assembly", None)
    if a is None or a.status != "ok":
        s.notes.append("夹具没拼出来，C、A_f 是空的")
        return s
    types = contact_types()
    plate = a.plate or "底板"
    s.nodes.append(plate)
    # A_f：元件柱
    for col in a.columns:
        prev = plate
        for k, p in enumerate(col.parts):
            node = f"{p.elem.comp_id}@{tuple(col.cell)}#{k}"
            s.nodes.append(node)
            s.links.append(Link(prev, node, "bolt" if k == 0 else "stack", f"底板第 {tuple(col.cell)} 孔" if k == 0 else ""))
            prev = node
    # A_f：不是元件柱的自研件（定位板、销）
    shown = [nm for nm, _ in getattr(result, "shown", [])]
    board = next((nm for nm in shown if nm == "定位板"), None)       # realpins 给一面两销定位板起的名字
    if board:
        s.nodes.append(board)
        s.links.append(Link(plate, board, "bolt", "底板孔位"))
    fea = getattr(result, "fea_pins", {}) or {}
    pins = fea.get("pins", [])
    pin_names: list[str] = []
    for nm, *_ in pins:
        base = _pin_base(nm)
        if base not in pin_names:
            pin_names.append(base)
    for pn in pin_names:
        s.nodes.append(pn)
        s.links.append(Link(board or plate, pn, "press_fit" if board else "on_plate"))
    # C：支承（定位柱的接触点）
    for nm, q, d in a.contacts:
        el, kind = _support_kind(a, nm)
        known = True
        if el is None and board:
            el, ct = board, "point"                     # 一面两销：支承垫做在定位板上，是点接触，不是单独的元件柱
        else:
            ct = contact_of(kind)
            if ct is None:
                known = False
                s.notes.append(f"支承 {nm} 的元件种类 {kind or '没找到'} 不在接触签名表里：只记、不进定位秩")
        s.rows.append(Row(nm, "support", ct, tuple(q), tuple(d), el, kind, known,
                          types[ct]["unilateral"] if ct else True))
    # C：销（每个方向一行；同一销两个方向 → 短圆柱销，一个 → 菱形销）
    per_pin: dict[str, int] = {}
    for nm, *_ in pins:
        b = _pin_base(nm)
        per_pin[b] = per_pin.get(b, 0) + 1
    for nm, q, d, *_ in pins:
        b = _pin_base(nm)
        ct = "short_pin" if per_pin[b] >= 2 else "diamond_pin"
        kind = "locating_pin_round" if ct == "short_pin" else "locating_pin_diamond"
        s.rows.append(Row(nm, "locate", ct, tuple(q), tuple(d), b, kind, True, False))
    # C：压紧（元件柱的压紧点）
    for col in a.columns:
        if col.press is None:
            continue
        top = col.parts[-1]
        s.rows.append(Row(f"{col.target}@{tuple(col.cell)}", "clamp", contact_of(top.elem.kind) or "clamp_point",
                          tuple(col.press), tuple(col.press_dir), top.elem.comp_id, top.elem.kind, False, True))
    # C：拉紧、侧推、辅助支承
    for nm, _i, p, d, *_ in fea.get("pulls", []):
        s.rows.append(Row(nm, "clamp", "clamp_point", tuple(p), tuple(d), None, "hydraulic_block_cylinder", False, True))
    for nm, p, d, *_ in fea.get("pushes", []):
        s.rows.append(Row(nm, "clamp", "clamp_point", tuple(p), tuple(d), None, "side_clamp", False, True))
    for nm, p, d in fea.get("aux", []):
        s.rows.append(Row(nm, "aux", None, tuple(p), tuple(d), None, "hydraulic_work_support", False, True))
    return s


# ---------------------------------------------------------------- 定位判断
def exempt_motions(family: Mapping, axis_point: Sequence[float] | None, axis_dir: Sequence[float] | None) -> list[Motion]:
    """方案族豁免的自由度 → 允许不约束的运动（底板坐标）。“绕轴线转动”（轴线没给时不豁免，报出来）、“沿钳口方向移动”“横躺的圆杆绕自己轴线转动”（钳口总是沿 x 放）"""
    out = []
    for ex in family.get("exempt_dof", []):
        if ex["dof"] == "rot_about_axis" and axis_point is not None and axis_dir is not None:
            out.append(Motion.rotation(axis_dir, axis_point))
        elif ex["dof"] == "slide_along_jaw":
            out.append(Motion.translation((1.0, 0.0, 0.0)))
        elif ex["dof"] == "rot_along_jaw" and axis_point is not None and axis_dir is not None and abs(axis_dir[0]) > 1 - 1e-6:      # 只有横躺的圆杆，轴线才沿 x
            out.append(Motion.rotation((1.0, 0.0, 0.0), axis_point))
    return out


def locating(s: System, family: Mapping | None = None, axis_point: Sequence[float] | None = None,
             axis_dir: Sequence[float] | None = None, needs_angle: bool = False) -> Locating:
    """定位完全（ADR-0260 第三节第 3 条）：C 里进定位秩的接触交给 F1。needs_angle：工序要求角向位置（铣键槽、钻偏心孔），
    这时方案族的豁免不用"""
    rows = s.rank_contacts()
    if not rows:
        return Locating(CheckResult("定位完全", [Finding(UNKNOWN, "接触矩阵里没有进定位秩的接触（夹具没拼出来）")]), 0, 0)
    allowed: list[Motion] = []
    if family is not None and family.get("exempt_dof") and not needs_angle:
        allowed = exempt_motions(family, axis_point, axis_dir)
        if not allowed:
            return Locating(CheckResult("定位完全", [Finding(UNKNOWN, f"方案族 {family['id']} 豁免绕轴线转动，但没给轴线：判不了")]),
                            0, len(rows))
    return check_locating(rows, allowed_free=allowed)

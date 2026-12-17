"""装夹方案的校核（ADR-0164 第 5、5a 节）：AI 或人给的候选（基准面、定位点、压紧面）→ 结构核对、F2、F1、拼装搜索（F5），
给了数据时再加 F3。纯函数：不联网、不调用 AI、不读数据库。AI 的输出只是候选，判定全在这里。

零件用长方体组合描述（干涉用），平面清单单独给（每个面：编号、平面上一点、外法向、轮廓，零件坐标）；单个长方体的零件
用 box_faces 自动出六个面。候选的第一基准面可以是任意朝向的面：程序先把零件转到“第一基准面朝下、第二基准面朝 −y”，
再交给第 4 步的拼装搜索（它只会底面支承、侧面挡块、从上往下压）。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from engine.fixture import assemble as A
from engine.result import FAIL, PASS, CheckResult, Finding
from engine.workholding.contacts import Contact
from engine.workholding.faces import Face, check_placement
from engine.workholding.locating import check_locating

DATUM_POINTS = (3, 2, 1)          # 3-2-1：第一、第二、第三基准面上的点数
MAX_CLAMPS = 4                    # 一个候选最多几个压紧点（拼装搜索的组合数随它急增）
ON_FACE = 1e-3


# ---------------------------------------------------------------- 零件与候选
@dataclass
class PartDef:
    name: str
    boxes: list[A.Box]
    faces: list[Face]
    machined: tuple[str, ...] = ()      # 这次装夹要加工的面
    mass_kg: float | None = None
    material_id: str | None = None      # 材料库编号（F9 用，ADR-0184）


def box_faces(L: float, W: float, H: float) -> list[Face]:
    """占 [0, L] × [0, W] × [0, H] 的长方体的六个面（编号：bottom、top、front −y、back +y、left −x、right +x）"""
    return [
        Face.make("bottom", (0, 0, 0), (0, 0, -1), [(0, 0, 0), (L, 0, 0), (L, W, 0), (0, W, 0)]),
        Face.make("top", (0, 0, H), (0, 0, 1), [(0, 0, H), (L, 0, H), (L, W, H), (0, W, H)]),
        Face.make("front", (0, 0, 0), (0, -1, 0), [(0, 0, 0), (L, 0, 0), (L, 0, H), (0, 0, H)]),
        Face.make("back", (0, W, 0), (0, 1, 0), [(0, W, 0), (L, W, 0), (L, W, H), (0, W, H)]),
        Face.make("left", (0, 0, 0), (-1, 0, 0), [(0, 0, 0), (0, W, 0), (0, W, H), (0, 0, H)]),
        Face.make("right", (L, 0, 0), (1, 0, 0), [(L, 0, 0), (L, W, 0), (L, W, H), (L, 0, H)]),
    ]


@dataclass(frozen=True)
class CandPoint:
    name: str
    face: str
    point: tuple[float, float, float]


@dataclass
class Candidate:
    name: str
    datums: tuple[str, str, str]                     # 第一、第二、第三基准面
    points: list[CandPoint]
    clamp_face: str
    clamp_count: int
    reason: str = ""


@dataclass
class Settings:
    """人或企业给的数（程序不猜）"""

    slide_mm: float = 0.0                            # 定位点可在面内挪动的范围
    edge_margin_mm: float | None = None              # 定位点离面边的余量（F2）；没给 F2 判 unknown
    clamp_margin_mm: float | None = None             # 压紧点离压紧面边的余量；没给就拼不了（判 unknown）
    friction: object | None = None                   # engine.workholding.clamping.Friction；给了且有工况才跑 F3
    cases: tuple = ()
    required_safety: float | None = None
    safety_factor: Mapping | None = None             # 安全系数按吴拓手册表 3-1、3-2 选档 {K0…K6: 档}（ADR-0222），F3 要求 s* ≥ K
    friction_by_rule: bool = False                   # 摩擦系数按吴拓手册第 78 页的表选（ADR-0222），与 friction 二选一
    pressure_mpa: Mapping[str, float] = field(default_factory=dict)   # 系统压力：{"hydraulic": …, "pneumatic": …}
    clamp_actuation: str | None = None               # 只用这种压紧件：manual、pneumatic、hydraulic；None 不限
    work_supports: int = 0                           # 第一基准面上加几个液压支撑（定位后锁住，只加刚性）
    keepout: tuple = ()                              # 刀具扫掠区（转向后的零件坐标，cam_link.keepout），元件不许进
    clearance_mm: float | None = None                # 接问渠CAM：快移、安全高度在夹具最高点之上的余量（人给）
    keepout_notes: tuple = ()                        # 算扫掠区时查不了的（如刀柄外形没写）：F4 照实报 unknown
    tightening_torque_nm: Mapping[str, float] = field(default_factory=dict)   # 人这次拧多大力矩 {元件种类或 *: N·m}（ADR-0181）
    self_lock_friction: Mapping[str, Mapping] = field(default_factory=dict)  # 自锁校核的摩擦系数与出处（ADR-0181，F8 自锁用）
    stiffness_spread: Mapping | None = None          # 接触刚度不确定范围 {low, high, source}（ADR-0184）
    rigid_workpiece: Mapping | None = None           # 人声明零件可以当刚体 {value, source}（ADR-0184）
    materials: Mapping[str, Mapping] = field(default_factory=dict)  # 材料表（调用者从材料库读来传入，不存进夹具记录）


@dataclass
class Evaluation:
    results: dict[str, CheckResult] = field(default_factory=dict)
    assembly: A.Assembly | None = None
    passed: bool = False
    feedback: list[str] = field(default_factory=list)

    def table(self) -> dict[str, str]:
        return {k: r.status for k, r in self.results.items()}


# ---------------------------------------------------------------- 转向
def _rotations() -> list[tuple[tuple[int, ...], ...]]:
    """24 个轴向旋转矩阵（行列式 +1 的带符号置换矩阵）"""
    out = []
    for perm in itertools.permutations(range(3)):
        for signs in itertools.product((1, -1), repeat=3):
            m = tuple(tuple(signs[r] if c == perm[r] else 0 for c in range(3)) for r in range(3))
            det = (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1]) - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
                   + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))
            if det == 1:
                out.append(m)
    return out


ROTS = _rotations()


def _apply(m, v) -> tuple[float, float, float]:
    return tuple(float(sum(m[r][c] * v[c] for c in range(3))) + 0.0 for r in range(3))


def _orientation(n1, n2):
    """把第一基准面外法向转到 −z、第二基准面外法向转到 −y 的旋转；做不到（两面不垂直于坐标轴或互相平行）时 None"""
    def near(u, v):                      # 模型读出的法向带 1e-16 量级的舍入尾数（OpenCascade）：按 1e-9 认相等（ADR-0260 S5）
        return all(abs(x - y) <= 1e-9 for x, y in zip(u, v, strict=True))
    for m in ROTS:
        if near(_apply(m, n1), (0.0, 0.0, -1.0)) and near(_apply(m, n2), (0.0, -1.0, 0.0)):
            return m
    return None


def _transform(part: PartDef, cand: Candidate, m):
    """零件、面、候选点一起转，并平移到零件包络的最低角在原点"""
    corners = [_apply(m, (x, y, z)) for b in part.boxes for x in (b.lo[0], b.hi[0]) for y in (b.lo[1], b.hi[1])
               for z in (b.lo[2], b.hi[2])]
    off = tuple(-min(c[k] for c in corners) for k in range(3))

    def P(v):
        r = _apply(m, v)
        return tuple(round(r[k] + off[k], 9) + 0.0 for k in range(3))

    boxes = []
    for b in part.boxes:
        a, c = P(b.lo), P(b.hi)
        boxes.append(A.Box(tuple(min(a[k], c[k]) for k in range(3)), tuple(max(a[k], c[k]) for k in range(3))))
    faces = [Face(f.id, P(f.origin), _apply(m, f.normal), tuple(P(q) for q in f.outline),
                  tuple(tuple(P(q) for q in h) for h in f.holes), f.machined or f.id in part.machined) for f in part.faces]
    pts = [replace(p, point=P(p.point)) for p in cand.points]
    return boxes, faces, pts


# ---------------------------------------------------------------- 校核
def evaluate(cand: Candidate, part: PartDef, plates: Sequence[Mapping], stock: Mapping[str, int],
             comps: Mapping[str, Mapping], settings: Settings) -> Evaluation:
    ev = Evaluation()
    st = CheckResult("结构")
    ev.results["结构"] = st
    faces = {f.id: f for f in part.faces}
    wrong = _malformed(cand)
    if wrong:
        st.findings.append(Finding(FAIL, wrong))
        return _done(ev)
    if len(cand.datums) != 3:
        st.findings.append(Finding(FAIL, "要给三个基准面（第一、第二、第三）"))
        return _done(ev)
    bad = [f for f in (*cand.datums, cand.clamp_face) if f not in faces]
    if bad:
        st.findings.append(Finding(FAIL, f"没有这些面：{'、'.join(bad)}"))
    elif len(set(cand.datums)) != 3:
        st.findings.append(Finding(FAIL, "三个基准面要各不相同"))
    for d, need in zip(cand.datums, DATUM_POINTS, strict=True):
        got = [p.name for p in cand.points if p.face == d]
        if len(got) != need:
            st.findings.append(Finding(FAIL, f"基准面 {d} 上要 {need} 个点，给了 {len(got)} 个"))
    extra = [p.name for p in cand.points if p.face not in cand.datums]
    if extra:
        st.findings.append(Finding(FAIL, f"这些点不在三个基准面上：{'、'.join(extra)}"))
    if len({p.name for p in cand.points}) != len(cand.points):
        st.findings.append(Finding(FAIL, "定位点名称有重复"))
    if not 1 <= cand.clamp_count <= MAX_CLAMPS:
        st.findings.append(Finding(FAIL, f"压紧点要 1–{MAX_CLAMPS} 个"))
    if st.status == FAIL:
        return _done(ev)
    m = _orientation(faces[cand.datums[0]].normal, faces[cand.datums[1]].normal)
    if m is None:
        st.findings.append(Finding(FAIL, "第一、第二基准面要互相垂直，且都垂直于坐标轴（第 4 步只会底面支承、侧面挡块）"))
        return _done(ev)
    boxes, tfaces, pts = _transform(part, cand, m)
    by = {f.id: f for f in tfaces}
    n3 = by[cand.datums[2]].normal
    if abs(n3[2]) > 1e-9 or abs(n3[1]) > 1e-9:
        st.findings.append(Finding(FAIL, "第三基准面要与第一、第二基准面都垂直"))
    top = by[cand.clamp_face]
    if top.normal != (0.0, 0.0, 1.0):
        st.findings.append(Finding(FAIL, f"压紧面 {cand.clamp_face} 要与第一基准面相对（朝上）：第 4 步只会从上往下压"))
    if by[cand.clamp_face].machined:
        st.findings.append(Finding(FAIL, f"压紧面 {cand.clamp_face} 是这次要加工的面"))
    if st.status == FAIL:
        return _done(ev)
    st.findings.append(Finding(PASS, "三个基准面互相垂直，点数 3-2-1，压紧面朝上"))
    contacts = [Contact.make(p.name, p.point, tuple(-x for x in by[p.face].normal), p.face) for p in pts]
    ev.results["F2"] = check_placement(contacts, tfaces, settings.edge_margin_mm)
    ev.results["F1"] = check_locating(contacts).result
    if settings.clamp_margin_mm is None:
        f5 = CheckResult("F5 拼得出来")
        f5.findings.append(Finding("unknown", "压紧点离压紧面边的余量没给，拼不了"))
        ev.results["F5"] = f5
        return _done(ev)
    poly = tuple((q[0], q[1]) for q in top.outline)
    zone = A.ClampZone("压紧", poly, top.origin[2], cand.clamp_count, settings.clamp_margin_mm)
    lps = [A.LocPoint(c.name, c.point, c.normal, settings.slide_mm) for c in contacts]
    work = []
    if settings.work_supports:
        if not isinstance(settings.work_supports, int) or isinstance(settings.work_supports, bool) or settings.work_supports < 0:
            raise ValueError("液压支撑个数要是不小于 0 的整数")
        bot = by[cand.datums[0]]
        work = [A.WorkZone("液压支撑", tuple((q[0], q[1]) for q in bot.outline), bot.origin[2], settings.work_supports,
                           settings.clamp_margin_mm)]
    prob = A.Problem(A.Part(part.name, boxes), lps, [zone], dict(stock), dict(comps), work, settings.clamp_actuation,
                     dict(settings.pressure_mpa), list(settings.keepout))
    ev.assembly = A.search(plates, prob)
    rest = A.checks(ev.assembly, settings.friction, settings.cases, settings.required_safety, settings.pressure_mpa,
                    settings.tightening_torque_nm, settings.self_lock_friction, settings.materials, part.material_id,
                    settings.stiffness_spread, settings.rigid_workpiece,
                    safety=settings.safety_factor, friction_by_rule=settings.friction_by_rule)
    ev.results["F5"] = rest["F5"]
    if "F4" in rest:
        ev.results["F4"] = rest["F4"]
        if settings.keepout:                          # 接了问渠CAM 的刀路：刀具扫掠区按禁区查过（拼装时就不许元件进）
            f4 = ev.results["F4"]
            f4.findings = [f for f in f4.findings if "刀具扫掠区没查" not in f.message]
            f4.findings.append(Finding(PASS, f"刀具、刀杆、刀柄沿切削走刀扫过的区域（{len(settings.keepout)} 个长方体）"
                                             "不碰夹具元件（拼装时就排除了）"))
            f4.findings += [Finding("unknown", n) for n in settings.keepout_notes]
    for k in ("F3", "气液压", "F8 条件", "F8 自锁", "F9 受力"):
        if k in rest:
            ev.results[k] = rest[k]
    if ev.assembly.status == "ok":
        ev.results["F1"] = rest["F1"]                # 拼好后用实际接触点（可能在挪动范围内挪过）再判一次
    return _done(ev)


def _malformed(cand: Candidate) -> str:
    """候选的字段类型、数值不对时返回原因（人在面板里改、或 AI 没按格式给时）；没问题返回空串"""
    if not isinstance(cand.datums, (tuple, list)) or not all(isinstance(d, str) for d in cand.datums):
        return "基准面要写成三个面编号"
    if not isinstance(cand.clamp_face, str):
        return "压紧面要写面编号"
    if not isinstance(cand.clamp_count, int) or isinstance(cand.clamp_count, bool):
        return "压紧点数要是整数"
    for p in cand.points:
        if not isinstance(p.face, str) or not isinstance(p.name, str):
            return "定位点的名称和所在面要写成文字"
        if len(p.point) != 3 or not all(isinstance(x, (int, float)) and math.isfinite(x) for x in p.point):
            return f"定位点 {p.name} 的位置要三个有限数"
    return ""


def _done(ev: Evaluation) -> Evaluation:
    """结构、F1、F2、F5 都是 pass、且别的项（F3、气液压）没有 fail 才算过校核；有 unknown（缺数据）的不算过，照实写进反馈"""
    ev.passed = (all(k in ev.results and ev.results[k].status == PASS for k in ("结构", "F1", "F2", "F5"))
                 and not any(r.status == FAIL for r in ev.results.values()))
    for k, r in ev.results.items():
        for f in r.findings:
            if f.status in (FAIL, "unknown"):
                ev.feedback.append(f"{k}：{f.message}")
    return ev


def verdict(ev: Evaluation) -> str:
    """一句话结论：过校核 / 有不通过的项 / 没有不通过的项但有判不了的（缺数据）"""
    if ev.passed:
        return "pass"
    if any(r.status == FAIL for r in ev.results.values()):
        return "fail"
    return "unknown"


def edit(cand: Candidate, moves: Mapping[str, tuple] | None = None, **changes) -> Candidate:
    """人改候选：moves 是 {点名: (面, 位置)}；其余字段（datums、clamp_face、clamp_count）直接给"""
    pts = list(cand.points)
    for name, (face, point) in (moves or {}).items():
        pts = [CandPoint(name, face, tuple(map(float, point))) if p.name == name else p for p in pts]
        if all(p.name != name for p in pts):
            pts.append(CandPoint(name, face, tuple(map(float, point))))
    return replace(cand, points=pts, **changes)


def candidate_from_tool(d: Mapping) -> Candidate:
    """AI 工具输入里的一个候选 → Candidate；缺字段时抛 ValueError（由调用者当结构不合格记下）"""
    try:
        pts = [CandPoint(str(p["name"]), str(p["face"]), tuple(float(x) for x in p["point"])) for p in d["points"]]
        if any(len(p.point) != 3 or not all(math.isfinite(x) for x in p.point) for p in pts):
            raise ValueError("点的位置要三个有限数")
        return Candidate(str(d.get("name", "")), tuple(str(x) for x in d["datums"]), pts, str(d["clamp_face"]),
                         int(d["clamp_count"]), str(d.get("reason", "")))
    except (KeyError, TypeError) as exc:
        raise ValueError(f"候选缺字段或格式不对：{exc}") from None

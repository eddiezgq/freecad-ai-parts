"""M1（ADR-0164 第 14 节）：真实零件、一道工序的装夹 → 组合夹具拼装 → 工艺可行性五项。纯函数：不联网、不调 AI、不读文件。

输入：
- 零件几何（`tools/fixture_m1/extract_part.py` 从 STEP 读出：面摘要、平面轮廓与内孔、“只多不少”的外包长方体组、包围盒）；
- 这道工序的装夹（`process-plan/1` 里的一个装夹：定位方式与定位特征、夹紧部位、各工步做出的特征）与特征定义
  （零件要求、工序数据里的辅助特征，按几何条件找面）；
- 作业设置（人给的数：定位点离面边的余量、压紧点数、刀具半径……都带出处）；底板、元件、库存。

做法：
1. 定位特征 → 模型上的平面；按 3-2-1 在面上取点（三点面积最大、两点相距最远、一点离边最远，离边不小于余量）；
2. 零件转到“第一基准面朝下、第二基准面朝 −y”（与第 5 步相同），外包长方体在基准平面处截平（基准面是零件在该方向的最外面时）；
3. 夹紧部位的面转完要朝上、不是这次要加工的面，才交给拼装搜索当压紧区域；做出的面上方（含刀具半径）设为禁区，元件不许进；
4. 拼装搜索（第 4a 节）、F1/F2/F4/F5 与给了数据时的 F3、F8、F9；
5. 汇成可行性五项：装得上、夹得住、刀够得着不碰、变形可接受、库里的件够不够拼。缺数据判 unknown，不猜。

一面两销（销对零件工艺孔）在 M1b 做；这里遇到判 unknown 并写明。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from engine.fixture import assemble as A
from engine.fixture import chain
from engine.fixture import decide as DC
from engine.fixture import dfmf as DF
from engine.fixture import family as FM
from engine.fixture import gap as G
from engine.fixture import plan as P
from engine.fixture import zone2d as Z
from engine.partreq.faces import ModelFace, find
from engine.result import FAIL, NA, PASS, UNKNOWN, WARN, CheckResult, Finding, worst
from engine.workholding.faces import Face, _axes, _edge_distance, _inside, check_placement
from engine.workholding.linalg import add, dot, scale

PLANE_LOCATING = {"point_supports", "plane"}
PIN_LOCATING = {"round_pin", "diamond_pin", "expanding_pin", "diamond_expanding_pin"}
DOF_POINTS = {3: 3, 2: 2, 1: 1}
GRID_DIVISIONS = 60          # 取点时面内网格：沿长边分这么多格（只影响取点的细度，不影响判定）
KEEP_UP_MM = 1000.0          # 加工面上方禁区的高度：刀具从上面来，面上方整段都不许有元件（几何约定，不是工程数值）
EPS = 1e-6

ITEMS = ("面向成组夹具的设计", "装得上", "夹得住", "刀够得着不碰", "变形可接受", "库里的件够不够拼")


# ---------------------------------------------------------------- 输入
@dataclass
class Geometry:
    name: str
    faces: list[dict]                       # 面摘要（含平面的 outline、holes），下标 = 面序号
    boxes: list[A.Box]
    bbox: tuple[tuple[float, float, float], tuple[float, float, float]]
    step_sha256: str = ""
    cover_mm: float = 0.0                   # 外包长方体最多比真实表面多出多少（单元边长 + 外扩）
    edges: list[dict] = field(default_factory=list)   # 边摘要（两侧面号、中点、长）：曲面的范围从它取（open_above）

    @staticmethod
    def from_dict(d: Mapping, name: str = "") -> Geometry:
        boxes = [A.Box(tuple(map(float, b[0])), tuple(map(float, b[1]))) for b in d["cover"]["boxes"]]
        bb = d["bbox_mm"]
        cv = d["cover"]
        extra = float(cv["cell_mm"]) + float(cv["pad_mm"]) if "cell_mm" in cv and "pad_mm" in cv else 0.0
        return Geometry(name or d.get("step", ""), list(d["faces"]), boxes, (tuple(map(float, bb[0])), tuple(map(float, bb[1]))),
                        d.get("step_sha256", ""), extra, list(d.get("edges", [])))

    def model_faces(self) -> list[ModelFace]:
        return [ModelFace.from_dict(f) for f in self.faces]


@dataclass
class Job:
    """人给的数（都要写出处，读进来时由调用者核对）"""

    edge_margin_mm: float | None = None             # 定位点离面边的余量（取点、F2 用）
    clamp_margin_mm: float | None = None            # 压紧点离压紧面边的余量
    clamp_count: int | None = None                  # 一共几个压紧点（按压紧面的面积分）
    tool_radius_mm: dict[str, float] = field(default_factory=dict)   # 做出的特征 → 刀具半径（加工面上方禁区外扩）
    slide_mm: float = 0.0
    spindle: str | None = None                      # 主轴 vertical / horizontal（ADR-0218 S9；None 按立式，与以前相同）
    pin_plate: Mapping | None = None                # 一面两销定位板的设计数（ADR-0218 S9）：margin_mm、gap_mm、engage_mm
    aux_push: tuple | None = None                   # 辅助支承各点推零件的方向（零件坐标，按工序数据的点序；ADR-0218 S9）
    side_push: tuple | None = None                  # 侧推：((点, 方向), …)，零件坐标；一面两销时把零件推向两销（ADR-0218 S15）
    strap_series: bool | frozenset = False          # 压板先从系列里挑（ADR-0260 S16）；给一组外形编号时只许用这几种；False 时按需求定做，定版作业不变
    strap_force_n: float | None = None              # 自研压板压在零件上的力下限（R4 按它数后端孔；ADR-0260 S5 第十步；None 不比）
    aux_under_clamps: bool = False                  # 压点在支承范围外时正下方自动加辅助支承（ADR-0260 S5 第十三、十四步）
    pads_inside: bool = True                        # 按零件开孔的底板：支承钉工作面整个压在零件上（ADR-0260 S13）；False 照 S12 靠边放
    near: tuple | None = None                       # 从相似零件的旧方案搬来的压紧点：((面序号, (x, y, z), 半径), …)，零件坐标；给了就在这些面上、这些位置附近压（ADR-0260 S15）
    prefer_open: bool = False                       # 拼得出的里面挑压板盖住零件少的（ADR-0260 S10）
    side_push_too: bool = False                     # 3-2-1 上压拼好后，再从第二、第三基准对面用目录侧压器推向挡块（ADR-0260 S5 第十六步）


@dataclass(frozen=True)
class Cutting:
    """这道工序的铣削载荷（ADR-0218 S7）：主切削力合力上限、刀径、径向力比、轴向力比；text 写算法和出处"""
    fc_n: float
    d_mm: float
    radial_ratio: float
    axial_ratio: float
    text: str
    faces: tuple[int, ...] | None = None    # 刀心放在哪些面上（ADR-0260 S2a 示意载荷：零件最高的朝上平面，不当加工面）；None 按这次加工的面


@dataclass(frozen=True)
class Cut:
    """一个工步的切削载荷（ADR-0218 S9，按工步类型）：
    mill 面铣——fc_n 主切削力合力上限（同 Cutting），刀轴沿面外法向；
    bore 双刃（或多刃）镗——fc_n 每刃主切削力，刃数 edges，径向力两刃抵消、主切削力成力偶，进给力 = axial_ratio × fc_n × edges；
    axial 钻孔等只给轴向力——fc_n 轴向力，direction 零件坐标里的方向。features 是这个工步同时加工的特征"""
    kind: str
    features: tuple[str, ...]
    fc_n: float
    text: str
    d_mm: float | None = None
    radial_ratio: float | None = None
    axial_ratio: float | None = None
    edges: int = 1
    direction: tuple[float, float, float] | None = None
    name: str = ""
    spindle: str | None = None                       # 面铣主轴转向 "M03"/"M04"（ADR-0218 S12）
    feed: tuple[float, float, float] | str | None = None   # 面铣走刀方向（零件坐标）或 "auto"（系统按 s* 选）
    axial_sign: int | None = None                    # 面铣轴向力符号（+1 拉向主轴、−1 推离；由刀的几何定），不给正反都算


@dataclass(frozen=True)
class Conditions:
    """工况数据（ADR-0218 S7）：判不了的项用有出处的数、理论计算或示意值补上，结论照算；
    illustrative 列出用了示意值的项和说明 ((可行性项, 说明), …)，结论旁边照写，补上真实数据重跑就成正式结论"""
    cutting: Cutting | None = None
    side_torque_nm: float | None = None              # 自研侧压器顶丝的拧紧力矩（族表 set_screw_push 的输入）
    tip_mu: tuple[float, str] | None = None          # 顶丝端头摩擦系数与出处
    illustrative: tuple[tuple, ...] = ()            # (项, 说明) 或 (项, 说明, "screw")：只在用了顶丝式侧压件时列
    cuts: tuple[Cut, ...] = ()                       # 按工步类型的切削载荷（ADR-0218 S9；一面两销那条路用）
    pull_force: tuple[float, str] | None = None      # 拉紧件每点的夹紧力与出处（ADR-0218 S9）
    side_push_force: tuple[float, str] | None = None  # 侧推缸每个的推力与出处（ADR-0218 S15）


@dataclass
class Result:
    setup: str
    datums: list[tuple[str, int]] = field(default_factory=list)     # (定位特征, 面序号)
    points: list[tuple[str, tuple]] = field(default_factory=list)   # (点名, 零件坐标)
    clamp_faces: list[int] = field(default_factory=list)
    machined: list[int] = field(default_factory=list)
    rotation: tuple | None = None
    assembly: A.Assembly | None = None
    designed: list = field(default_factory=list)       # 按自研族生成、这次用上的件 [(元件, StrapMade)]（ADR-0260 S5，design=True 时）
    press_needs: list = field(default_factory=list)    # 压板缺口（ADR-0256 T3）：每个压紧区要多高、伸多远
    press_catalog: dict = field(default_factory=dict)  # 目录里够得着的压板 → 能压的压紧区
    checks: dict[str, CheckResult] = field(default_factory=dict)
    items: dict[str, CheckResult] = field(default_factory=dict)      # 可行性五项
    notes: list[str] = field(default_factory=list)
    part_boxes: list[A.Box] = field(default_factory=list)            # 转完的外包长方体（装得上、显示用）
    keepout: list[A.Box] = field(default_factory=list)               # 加工面上方的禁区（转完的零件坐标）
    clamp_zones: int = 0                                             # 交给拼装搜索的压紧区域个数
    gap: G.Verdict | None = None                                     # 缺口反推（ADR-0218 S1）
    adopted: DC.Option | None = None                                 # 采用的补件决策（ADR-0218 S6）：最终夹具按它
    located_only: A.Assembly | None = None                           # 采用前原库只拼了定位的那套（照实留着）
    bom_lines: list[dict] = field(default_factory=list)              # 最终夹具的元件清单，按来源分（ADR-0218 S6）
    illustrative: list[tuple[str, str]] = field(default_factory=list)  # 用了示意值的项（ADR-0218 S7）
    cases: tuple = ()                                                # F3 用的载荷工况（底板坐标；ADR-0218 S8 变形取最不利那一个）
    fill: bool = False                                               # 给了工况数据（ADR-0218 S7）：能下结论的都下
    force_gap: float | None = None                                   # 夹不住时夹紧力要放大到几倍（ADR-0260 S5 第七步自动加点用）
    clamp_n_used: int | None = None                                  # 第七步自动加点后采用的点数（第十步按它重拼；没加点 None）
    hints: list[str] = field(default_factory=list)                   # 夹不住时反算要多大夹紧力（ADR-0218 S7，供人迭代）
    deform_why: str = ""                                             # 变形可接受判不了的具体原因（ADR-0218 S9）
    shown: list[tuple[str, A.Box]] = field(default_factory=list)     # 不是元件柱的自研件包络（底板坐标，显示用；ADR-0218 S9 定位板、销）
    # 一面两销的有限元输入（ADR-0218 S11，底板坐标）：pins [(名, 点, 法向, 销孔面号)]、pulls [(名, 螺孔面号, 孔口点, 力方向, 力, 出处)]、
    # aux [(名, 点, 法向)]（辅助支承，不进有限元，只为写明）
    fea_pins: dict = field(default_factory=dict)
    # 系统选的面铣走刀方向（ADR-0218 S12）：[(工步名, 零件坐标方向, 这个方向的最小 s*, 8 个方向里最差的最小 s*)]
    feed_choice: list = field(default_factory=list)

    def summary(self) -> dict[str, str]:
        return {k: r.status for k, r in self.items.items()}


# ---------------------------------------------------------------- 面
def to_face(d: Mapping, machined: bool = False) -> Face:
    return Face.make(f"F{d['index']}", d["point"], d["normal"], d["outline"], d.get("holes", ()), machined)


def feature_faces(fdef: Mapping, mfaces: Sequence[ModelFace]) -> tuple[list[int], list[str]]:
    """特征定义（零件要求或工序数据里的辅助特征）→ 模型面序号；每个选择条件要正好对上一个面"""
    got, why = [], []
    for i, sel in enumerate(fdef.get("faces", [])):
        m = find(sel, mfaces)
        if len(m) == 1:
            got.append(m[0].index)
        else:
            why.append(f"特征 {fdef['id']} 第 {i + 1} 个面在模型上{'找不到' if not m else f'对上 {len(m)} 个'}")
    return got, why


def _hull(pts):
    pts = sorted(set(pts))
    if len(pts) < 3:
        return pts

    def cross2(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    lo, up = [], []
    for p in pts:
        while len(lo) >= 2 and cross2(lo[-2], lo[-1], p) <= 0:
            lo.pop()
        lo.append(p)
    for p in reversed(pts):
        while len(up) >= 2 and cross2(up[-2], up[-1], p) <= 0:
            up.pop()
        up.append(p)
    return lo[:-1] + up[:-1]


def candidate_points(face: Face, margin: float) -> list[tuple[float, float]]:
    """面内离外轮廓、内孔都不小于 margin 的网格点（面内二维坐标）"""
    u, v = _axes(face.normal)
    flat = lambda p: (dot(tuple(p[k] - face.origin[k] for k in range(3)), u),
                      dot(tuple(p[k] - face.origin[k] for k in range(3)), v))
    outer = [flat(p) for p in face.outline]
    holes = [[flat(p) for p in h] for h in face.holes]
    xs, ys = [p[0] for p in outer], [p[1] for p in outer]
    step = max(max(xs) - min(xs), max(ys) - min(ys)) / GRID_DIVISIONS
    out = []
    nx, ny = int((max(xs) - min(xs)) / step) + 1, int((max(ys) - min(ys)) / step) + 1
    for i in range(nx + 1):
        for j in range(ny + 1):
            q = (min(xs) + i * step, min(ys) + j * step)
            if not _inside(q, outer) or _edge_distance(q, outer) < margin:
                continue
            if any(_inside(q, h) or _edge_distance(q, h) < margin for h in holes):
                continue
            out.append(q)
    return out


def to_3d(face: Face, q) -> tuple[float, float, float]:
    u, v = _axes(face.normal)
    return tuple(round(x, 6) + 0.0 for x in add(add(face.origin, scale(u, q[0])), scale(v, q[1])))


def _pad_radii(plates, comps, stock) -> list[float]:
    """库里能拧进这些底板的支承钉有哪几种工作面半径（ADR-0260 S13）"""
    ths = {FM._plate_thread(p)[1] for p in plates}
    ds = [FM._num_param(c, "contact_diameter_mm") for cid, c in comps.items()
          if stock.get(cid, 0) > 0 and (c["params"].get("element_kind") or {}).get("value") == "rest_pad"
          and any((p.get("spec", {}).get("thread") or {}).get("value") in ths for p in c.get("ports", []) if p.get("id") == "mount")]
    return sorted({d / 2.0 for d in ds if d})


def _press_faces(geom: Geometry, idx, n1) -> list[Face]:
    """夹紧部位里和第一基准面相对（法向相反）的平面：压板从上往下压的面，取支承点时要盖住它（ADR-0260 S5 第七步）"""
    out = []
    for i in idx:
        d = geom.faces[i]
        if d.get("surface") == "plane" and "outline" in d and dot(tuple(d["normal"]), tuple(n1)) < -1 + 1e-4:
            out.append(to_face(d))
    return out


COVER_TRIES = 2000     # 找盖得住压紧面的支承三角形时最多查面积最大的这么多个（凸包点多时 O(h³)，审查意见）


def flat_cover(face: Face, polys) -> list[list[tuple[float, float]]]:
    """压紧面的外轮廓投到面 face 的面内二维坐标（同 candidate_points），给取支承点时查盖不盖得住（ADR-0260 S5 第七步）"""
    u, v = _axes(face.normal)
    return [[(dot(tuple(p[k] - face.origin[k] for k in range(3)), u), dot(tuple(p[k] - face.origin[k] for k in range(3)), v))
             for p in poly] for poly in polys]


def pick3_coplanar(faces: Sequence[Face], margin: float, cover=None, cover_margin: float = 0.0
                   ) -> list[tuple[float, float, float]] | None:
    """主基准是几块共面的面（例如两条底脚）时，三个支承点在所有这些面上一起取（ADR-0260 S5 第九步）：
    各面上离边 ≥ margin 的候选点放到第一块面的面内坐标里，同 pick 的 3 点规则（盖得住压紧面的先、面积最大）。
    cover 也按第一块面的面内坐标（flat_cover(faces[0], …)）。放不下返回 None"""
    base = faces[0]
    u, v = _axes(base.normal)
    flat = {}
    for f in faces:
        for q2 in candidate_points(f, margin):
            q = to_3d(f, q2)
            r = tuple(q[k] - base.origin[k] for k in range(3))
            flat.setdefault((round(dot(r, u), 9), round(dot(r, v), 9)), q)
    h = _hull(list(flat))
    if len(h) < 3:
        return None

    def area(t):
        (x1, y1), (x2, y2), (x3, y3) = t
        return abs((x2 - x1) * (y3 - y1) - (x3 - x1) * (y2 - y1)) / 2
    t = max(itertools.combinations(h, 3), key=area)
    if area(t) <= EPS:
        return None
    if cover:
        for c in sorted(itertools.combinations(h, 3), key=area, reverse=True)[:COVER_TRIES]:
            if area(c) <= EPS:
                break
            if Z.covers(c, cover, cover_margin):
                t = c
                break
    return [flat[q] for q in t]


def pick(face: Face, n: int, margin: float, along=None, cover=None, cover_margin: float = 0.0
         ) -> list[tuple[float, float, float]] | None:
    """3 点：围成的三角形面积最大；给了 cover（压紧面投到本面的二维多边形）时，先在“向里缩 cover_margin 后盖得住某块压紧面”
    的三角形里取面积最大的，没有这样的再不管 cover（ADR-0260 S5 第七步）；2 点：沿 along（第二基准面上取第一基准面的面内方向）
    拉得最开、两点高低差最小；1 点：离边最远。面上放不下返回 None"""
    cand = candidate_points(face, margin)
    if len(cand) < n:
        return None
    if n == 1:
        u, v = _axes(face.normal)
        outer = [(dot(tuple(p[k] - face.origin[k] for k in range(3)), u), dot(tuple(p[k] - face.origin[k] for k in range(3)), v))
                 for p in face.outline]
        holes = [[(dot(tuple(p[k] - face.origin[k] for k in range(3)), u), dot(tuple(p[k] - face.origin[k] for k in range(3)), v))
                  for p in h] for h in face.holes]
        best = max(cand, key=lambda q: (min([_edge_distance(q, outer)] + [_edge_distance(q, h) for h in holes]), -q[0], -q[1]))
        return [to_3d(face, best)]
    h = _hull(cand)
    if n == 2:
        if along is None:
            a, b = max(itertools.combinations(h, 2), key=lambda ab: math.dist(*ab))
            return [to_3d(face, a), to_3d(face, b)]
        u, v = _axes(face.normal)
        d = (dot(along, u), dot(along, v))
        dn = math.hypot(*d)
        d = (d[0] / dn, d[1] / dn)
        w = (-d[1], d[0])
        proj = lambda q, e: q[0] * e[0] + q[1] * e[1]
        span = max(proj(q, d) for q in cand) - min(proj(q, d) for q in cand)
        # 拉开距离在最大值的 98% 以内的点对里取两点高低差（垂直于 along）最小的
        best = None
        lo_s = min(cand, key=lambda q: proj(q, d))
        lo_p, hi_p = min(proj(q, d) for q in cand), max(proj(q, d) for q in cand)
        left = [q for q in cand if proj(q, d) <= lo_p + 0.02 * span]
        right = [q for q in cand if proj(q, d) >= hi_p - 0.02 * span]
        pairs = [(a, b) for a in left for b in right if proj(b, d) - proj(a, d) >= 0.98 * span]
        for a, b in pairs or [(lo_s, max(cand, key=lambda q: proj(q, d)))]:
            k = (abs(proj(a, w) - proj(b, w)), -(proj(b, d) - proj(a, d)))
            if best is None or k < best[0]:
                best = (k, a, b)
        return [to_3d(face, best[1]), to_3d(face, best[2])]

    def area(t):
        (x1, y1), (x2, y2), (x3, y3) = t
        return abs((x2 - x1) * (y3 - y1) - (x3 - x1) * (y2 - y1)) / 2
    t = max(itertools.combinations(h, 3), key=area)
    if area(t) <= EPS:
        return None
    if cover:
        for c in sorted(itertools.combinations(h, 3), key=area, reverse=True)[:COVER_TRIES]:
            if area(c) <= EPS:
                break
            if Z.covers(c, cover, cover_margin):
                t = c
                break
    return [to_3d(face, q) for q in t]


# ---------------------------------------------------------------- 主流程
def face_extent(geom: Geometry, i: int, by_face: Mapping[int, list] | None = None):
    """面 i 在模型坐标里的外包 (lo, hi)，只多不少：平面取外轮廓的点；圆柱面取轴线上它那几条边投影的范围、四周加半径
    （圆柱面在离轴线 r 的地方，沿轴线不出它的边）；别的曲面取各条边的范围（中点 ± 半长）再四周加外包多出的量 cover_mm
    （曲面鼓出边线的量这一版没算，按外包的精度取，写在 ADR-0260 S5）。取不到返回 None"""
    f = geom.faces[i]
    if f.get("surface") == "plane" and f.get("outline"):
        pts = [tuple(map(float, p)) for p in f["outline"]]
        return tuple(min(p[k] for p in pts) for k in range(3)), tuple(max(p[k] for p in pts) for k in range(3))
    es = (by_face or {}).get(i) if by_face is not None else [e for e in geom.edges if i in e.get("faces", ())]
    if not es:
        return None
    if f.get("surface") == "cylinder" and f.get("axis_dir") and f.get("radius_mm") is not None:
        a = tuple(map(float, f["axis_dir"]))
        n = math.sqrt(sum(x * x for x in a))
        a = tuple(x / n for x in a)
        p0 = tuple(map(float, f["axis_point"]))
        ts = []
        for e in es:
            t = sum((float(e["mid"][k]) - p0[k]) * a[k] for k in range(3))
            ts += [t - float(e["length_mm"]) / 2, t + float(e["length_mm"]) / 2]
        r = float(f["radius_mm"])
        ends = [tuple(p0[k] + t * a[k] for k in range(3)) for t in (min(ts), max(ts))]
        grow = [r * math.sqrt(max(0.0, 1 - a[k] ** 2)) for k in range(3)]
        return (tuple(min(e[k] for e in ends) - grow[k] for k in range(3)), tuple(max(e[k] for e in ends) + grow[k] for k in range(3)))
    lo = [min(float(e["mid"][k]) - float(e["length_mm"]) / 2 for e in es) - geom.cover_mm for k in range(3)]
    hi = [max(float(e["mid"][k]) + float(e["length_mm"]) / 2 for e in es) + geom.cover_mm for k in range(3)]
    return tuple(lo), tuple(hi)


OPEN_TOL_MM = 1e-3          # 面上的点比压紧面高出不到它不算“在上面”（同一平面的舍入）


def top_points(faces, n: int = 60) -> tuple[tuple[float, float], ...]:
    """零件俯视形状的取样点（转完的零件坐标）：不竖直的平面外轮廓扣内孔，最长边取 n 格（ADR-0260 S10 挑盖住少的拼法用）"""
    fs = [f for f in faces if abs(f.normal[2]) > 0.1 and len(f.outline) >= 3]
    pts = [q for f in fs for q in f.outline]
    if not pts:
        return ()
    x0, y0 = min(q[0] for q in pts), min(q[1] for q in pts)
    w, h = max(q[0] for q in pts) - x0, max(q[1] for q in pts) - y0
    s = max(w, h) / n
    rings = [([(q[0], q[1]) for q in f.outline], [[(q[0], q[1]) for q in r] for r in f.holes]) for f in fs]
    out = []
    for i in range(int(w / s) + 1):
        for j in range(int(h / s) + 1):
            p = (x0 + (i + 0.5) * s, y0 + (j + 0.5) * s)
            if any(A._inside_poly(p, o) and not any(A._inside_poly(p, r) for r in hs) for o, hs in rings):
                out.append(p)
    return tuple(out)


def open_above(geom: Geometry, T: Callable, boxes: Sequence[A.Box], zf: float,
               notes: list | None = None) -> tuple[list[A.Box], str | None]:
    """压紧面（转好后朝上、高 zf）不是零件最高的面时，按零件真实形状把压紧面高度以上没有零件的地方让出来（ADR-0260 S5）：
    外包长方体（只多不少）跨过 zf 的，在“没有一块面有点高过 zf”的那些竖直柱里截到 zf——零件在某个竖直柱里高过 zf，
    那里一定有一块面高过 zf；面的范围按 face_extent 只多不少取，所以截掉的地方一定没有零件。
    boxes 已是转好的坐标（T）。返回 (截过的外包, 取不到范围的面的说明或 None)。
    notes：给了就把“范围是近似取的”（平面、圆柱面以外的曲面按边线估、凹坑按凹在下面算）又落在被截的外包上方的面记进去，
    这些面鼓出边线的量没算，截掉的地方不保证一定没有零件（审查意见，ADR-0260 S5）"""
    by: dict[int, list] = {}
    for e in geom.edges:
        for j in e.get("faces", ()):
            by.setdefault(j, []).append(e)
    rises, lost, approx = [], [], []
    o = T((0.0, 0.0, 0.0))

    def up_plane_below(j: int) -> bool:                 # 面 j 是转好后朝上、不高过 zf 的平面
        f = geom.faces[j]
        if f.get("surface") != "plane" or not f.get("normal"):
            return False
        nz = T(tuple(f["normal"]))[2] - o[2]
        return nz > 1 - 1e-6 and T(tuple(f.get("point") or f["center"]))[2] <= zf + OPEN_TOL_MM
    for i in range(len(geom.faces)):
        f = geom.faces[i]
        es = by.get(i, [])
        if f.get("surface") not in ("plane", "cylinder") and es and T(tuple(f["center"]))[2] < zf - OPEN_TOL_MM and all(
                e.get("kind") == "convex" and any(j != i and up_plane_below(j) for j in e.get("faces", ())) for e in es):
            # 别的曲面（如球面凹坑）范围取不准：它的边全是和“朝上、不高过 zf 的平面”之间的凸边（在边上往下离开平面），面心又低于 zf，
            # 按凹在平面下面算、不算高过 zf（近似：一块曲面先往下再翻上来高过平面的这一版不认，ADR-0260 S5）
            ext = face_extent(geom, i, by)
            if ext is not None:
                approx.append((f"F{i}", ext))
            continue
        ext = face_extent(geom, i, by)
        if ext is None:
            lost.append(f"F{i}")
            continue
        cs = [T((x, y, z)) for x in (ext[0][0], ext[1][0]) for y in (ext[0][1], ext[1][1]) for z in (ext[0][2], ext[1][2])]
        if max(c[2] for c in cs) > zf + OPEN_TOL_MM:
            rises.append(((min(c[0] for c in cs), min(c[1] for c in cs)), (max(c[0] for c in cs), max(c[1] for c in cs))))
        elif f.get("surface") not in ("plane", "cylinder"):
            approx.append((f"F{i}", ext))
    if lost:
        return list(boxes), f"面 {'、'.join(lost[:5])}{'等' if len(lost) > 5 else ''} 的范围取不到（没有边摘要），没按真实形状截"
    if notes is not None:
        hit = []
        for name, ext in approx:
            cs = [T((x, y, z)) for x in (ext[0][0], ext[1][0]) for y in (ext[0][1], ext[1][1]) for z in (ext[0][2], ext[1][2])]
            lo_, hi_ = (min(c[0] for c in cs), min(c[1] for c in cs)), (max(c[0] for c in cs), max(c[1] for c in cs))
            if any(b.lo[2] < zf - OPEN_TOL_MM and b.hi[2] > zf + OPEN_TOL_MM and lo_[0] < b.hi[0] and b.lo[0] < hi_[0]
                   and lo_[1] < b.hi[1] and b.lo[1] < hi_[1] for b in boxes):
                hit.append(name)
        if hit:
            notes.append(f"面 {'、'.join(hit[:5])}{'等' if len(hit) > 5 else ''} 是平面、圆柱面以外的曲面，范围按边线近似取（鼓出边线的量没算），"
                         "它上方截掉的外包不保证一定没有零件，压板在那里不碰是近似结论")
    out: list[A.Box] = []
    for b in boxes:
        if not (b.lo[2] < zf - OPEN_TOL_MM and b.hi[2] > zf + OPEN_TOL_MM):
            out.append(b)
            continue
        rs = [r for r in rises if r[0][0] < b.hi[0] and b.lo[0] < r[1][0] and r[0][1] < b.hi[1] and b.lo[1] < r[1][1]]
        xs = sorted({b.lo[0], b.hi[0], *(min(max(v, b.lo[0]), b.hi[0]) for r in rs for v in (r[0][0], r[1][0]))})
        ys = sorted({b.lo[1], b.hi[1], *(min(max(v, b.lo[1]), b.hi[1]) for r in rs for v in (r[0][1], r[1][1]))})
        for y0, y1 in itertools.pairwise(ys):
            if y1 - y0 < EPS:
                continue
            run = None                                  # (x0, x1, 高)
            for x0, x1 in itertools.pairwise(xs):
                if x1 - x0 < EPS:
                    continue
                m = ((x0 + x1) / 2, (y0 + y1) / 2)
                top = b.hi[2] if any(r[0][0] < m[0] < r[1][0] and r[0][1] < m[1] < r[1][1] for r in rs) else zf
                if run is not None and abs(run[2] - top) < EPS:
                    run = (run[0], x1, top)
                else:
                    if run is not None:
                        out.append(A.Box((run[0], y0, b.lo[2]), (run[1], y1, run[2])))
                    run = (x0, x1, top)
            if run is not None:
                out.append(A.Box((run[0], y0, b.lo[2]), (run[1], y1, run[2])))
    return _merge_rows(out), None


def _merge_rows(boxes: list[A.Box]) -> list[A.Box]:
    """x 范围、z 范围都相同、y 方向首尾相接的长方体合成一块（截过的外包块数少些，拼装查碰撞快些）"""
    groups: dict = {}
    for b in boxes:
        groups.setdefault((b.lo[0], b.hi[0], b.lo[2], b.hi[2]), []).append(b)
    out = []
    for (x0, x1, z0, z1), bs in groups.items():
        bs.sort(key=lambda b: b.lo[1])
        cur = None
        for b in bs:
            if cur is not None and abs(b.lo[1] - cur[1]) < EPS:
                cur = (cur[0], max(cur[1], b.hi[1]))
            else:
                if cur is not None:
                    out.append(A.Box((x0, cur[0], z0), (x1, cur[1], z1)))
                cur = (b.lo[1], b.hi[1])
        out.append(A.Box((x0, cur[0], z0), (x1, cur[1], z1)))
    return out


def _poly_area_xy(poly) -> float:
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(poly, [*poly[1:], poly[0]], strict=True))) / 2


def _snap(n) -> tuple[float, float, float]:
    """法向的舍入尾数（模型法向带 1e-16 量级的尾数，如 FTC-06 的 (−0, 8.3e-17, 1)）抹掉：离 0、±1 不到 1e-9 的分量取整，
    拼装搜索按 (0, 0, 1) 精确比较认底面支承（同 plan.py 的 1e-9，ADR-0260 S5）"""
    return tuple(float(round(x)) + 0.0 if abs(x - round(x)) < 1e-9 else x for x in n)


def _clip(boxes: Sequence[A.Box], axis: int, at: float, upper: bool) -> list[A.Box]:
    """基准面是零件在该方向的最外面时，外包长方体在它所在平面截平：零件没有东西在它外面，定位元件正好贴着它。
    upper：基准面朝正方向（在最大处）"""
    out = []
    for b in boxes:
        lo, hi = list(b.lo), list(b.hi)
        if upper:
            hi[axis] = min(hi[axis], at)
        else:
            lo[axis] = max(lo[axis], at)
        if lo[axis] < hi[axis] - EPS:
            out.append(A.Box(tuple(lo), tuple(hi)))
    return out


def run(geom: Geometry, setup: Mapping, feats: Mapping[str, Mapping], job: Job, plates: Sequence[Mapping],
        stock: Mapping[str, int], comps: Mapping[str, Mapping], settings: P.Settings | None = None,
        candidates: Mapping[str, Mapping] | None = None, solver: str = "bnb", adopt: bool = True,
        cond: Conditions | None = None, design: bool = False) -> Result:
    """一道工序的一次装夹：取点、转向、拼装、校核、可行性五项。settings 给了 F3、F8、F9 要的数（摩擦、载荷、材料）时一并算。
    candidates：库存以外可以补进来的元件（例如公开库全部元件）；夹紧拼不出时缺口反推（ADR-0218 S1）拿它们验证需求。
    cond：工况数据（切削力、侧压器拧紧力矩等，ADR-0218 S7），给了就按最终夹具的位姿算 F3 的载荷工况。
    adopt：补件决策选出能拼上的那套时，采用它当最终夹具（ADR-0218 S6，默认）；False 时只报决策、最终夹具仍是原库那套"""
    settings = settings or P.Settings()
    cond = cond or Conditions()
    res_fill = cond != Conditions()
    comps, candidates = _screw_forces(comps, cond), _screw_forces(candidates or {}, cond)
    res = Result(setup.get("id", ""))
    res.fill = res_fill
    st = CheckResult("结构")
    res.checks["结构"] = st
    mfaces = geom.model_faces()

    def faces_of(ref: str) -> list[int]:
        full = ref.split("#")[0]
        fid = full if full in feats else ref.split(":", 1)[-1].split("#")[0]     # 带件号的键（u:joint、p:b40）优先
        if fid not in feats:
            st.findings.append(Finding(UNKNOWN, f"特征 {ref} 没有定义"))
            return []
        got, why = feature_faces(feats[fid], mfaces)
        st.findings += [Finding(UNKNOWN, w) for w in why]
        if "#" in ref:
            k = int(ref.split("#")[1]) - 1
            return [got[k]] if 0 <= k < len(got) else []
        return got

    # 1. 定位
    locs = setup.get("locating", [])
    pins = [x for x in locs if x["method"] in PIN_LOCATING]
    planes = [x for x in locs if x["method"] in PLANE_LOCATING]
    others = [x for x in locs if x not in pins and x not in planes]
    if pins and not others:                             # 一面两销（ADR-0218 S9）
        from engine.fixture import realpins
        return realpins.run(geom, setup, feats, job, plates, stock, comps, settings, cond, res, faces_of, solver, candidates,
                            design=design)
    if pins:
        st.findings.append(Finding(UNKNOWN, f"一面两销（{'、'.join(x['id'] for x in pins)}）和别的定位方式混用，这一版不拼"))
    if others:
        st.findings.append(Finding(UNKNOWN, f"定位方式 {'、'.join(x['method'] for x in others)} 这一版不拼（M1 只做平面、支承点）"))
    if pins or others or len(planes) != 3 or sorted(x.get("dof", 0) for x in planes) != [1, 2, 3]:
        if not pins and not others:
            st.findings.append(Finding(UNKNOWN, "M1 只拼 3-2-1：三个平面定位，自由度 3、2、1"))
        return _report(res, settings)
    planes.sort(key=lambda x: -x["dof"])
    datum_faces: list[Face] = []
    for x in planes:
        idx = [i for ref in x["features"] for i in faces_of(ref)]
        if len(idx) != 1 or geom.faces[idx[0]]["surface"] != "plane" or "outline" not in geom.faces[idx[0]]:
            st.findings.append(Finding(UNKNOWN, f"定位 {x['id']}（{'、'.join(x['features'])}）要正好是一个平面，模型上是 {len(idx)} 个面"))
            continue
        res.datums.append((x["id"], idx[0]))
        datum_faces.append(to_face(geom.faces[idx[0]]))
    if len(datum_faces) != 3:
        return _report(res, settings)

    # 2. 做出的面、夹紧部位
    made: dict[int, str] = {}
    for stp in setup.get("steps", []):
        for p in stp.get("produces", []):
            for i in faces_of(p["feature"]):
                made[i] = p["feature"]
    res.machined = sorted(made)
    clamp_idx: list[int] = []
    for c in setup.get("clamping", []):
        for ref in c.get("at", []):
            clamp_idx += faces_of(ref)
    res.clamp_faces = clamp_idx

    # 3. 取点
    margin = job.edge_margin_mm
    if margin is None:
        st.findings.append(Finding(UNKNOWN, "定位点离面边的余量没给，取不了点"))
        return _report(res, settings)
    cpoints: list[P.CandPoint] = []
    # 面向成组夹具的设计（ADR-0210）：底板孔距一致时按孔距模数取点、侧面点取在库里元件顶得到的高度上；
    # 面本身满足不了时判不通过、给修改建议，不去搜
    dfm = CheckResult("面向成组夹具的设计")
    res.checks["面向成组夹具的设计"] = dfm
    pitch = DF.pitch_of(plates)
    rs = DF.reaches(plates, comps, stock) if pitch is not None else []
    if pitch is None:
        dfm.findings.append(Finding(UNKNOWN, "底板孔距不一致或没有底板：不按孔距模数取点（ADR-0210）"))
    elif not rs:
        dfm.findings.append(Finding(UNKNOWN, "库里没有能装在底板上的支承或侧面元件：查不了（缺什么见“库里的件够不够拼”）"))
        pitch = None
    else:
        n1 = datum_faces[0].normal
        kv = max(range(3), key=lambda k: abs(n1[k]))
        ka, kb = [k for k in range(3) if k != kv]
        cov = [[(q[ka], q[kb]) for q in f.outline] for f in _press_faces(geom, clamp_idx, n1)]
        pl_ = DF.plan(datum_faces, margin, pitch, rs, cov, job.clamp_margin_mm or 0.0,
                      under=all(FM.is_drilled(p) for p in plates), pad_rs=_pad_radii(plates, comps, stock) if job.pads_inside else ())   # 孔能自由开：支承放到压板下面、整个工作面压住（ADR-0260 S12、S13）
        dfm.findings += [Finding(stt, msg) for stt, msg in pl_.findings]
        if pl_.points is None or pl_.reach is None:
            return _report(res, settings)
        for (lid, _), f, pts in zip(res.datums, datum_faces, pl_.points, strict=True):
            cpoints += [P.CandPoint(f"{lid}.{k + 1}", f.id, p) for k, p in enumerate(pts)]
    for (lid, _), f, x in zip(res.datums, datum_faces, planes, strict=True):
        if pitch is not None:
            break
        along = None
        if x["dof"] == 2:                               # 第二基准面：两点沿第一基准面的面内方向拉开
            n1 = datum_faces[0].normal
            along = (n1[1] * f.normal[2] - n1[2] * f.normal[1], n1[2] * f.normal[0] - n1[0] * f.normal[2],
                     n1[0] * f.normal[1] - n1[1] * f.normal[0])
        cov = flat_cover(f, [g.outline for g in _press_faces(geom, clamp_idx, f.normal)]) if x["dof"] == 3 else None
        pts = pick(f, DOF_POINTS[x["dof"]], margin, along, cov, job.clamp_margin_mm or 0.0)
        if pts is None:
            st.findings.append(Finding(FAIL, f"定位 {lid}：面 {f.id} 上放不下 {DOF_POINTS[x['dof']]} 个离边 ≥ {margin:g} mm 的点"))
            continue
        for k, p in enumerate(pts):
            cpoints.append(P.CandPoint(f"{lid}.{k + 1}", f.id, p))
    if st.status == FAIL:
        return _report(res, settings)
    res.points = [(p.name, p.point) for p in cpoints]

    # 4. 转向
    m = P._orientation(datum_faces[0].normal, datum_faces[1].normal)
    if m is None:
        st.findings.append(Finding(FAIL, "第一、第二基准面要互相垂直，且都垂直于坐标轴（拼装搜索只会底面支承、侧面挡块）"))
        return _report(res, settings)
    res.rotation = m
    pf = [to_face(f, i in made) for i, f in enumerate(geom.faces) if f["surface"] == "plane" and "outline" in f]
    lo, hi = geom.bbox
    corners = [(x, y, z) for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]
    part = P.PartDef(geom.name, [A.Box(lo, hi)], pf)
    cand = P.Candidate("工序装夹", tuple(f.id for f in datum_faces), cpoints, datum_faces[0].id, 1)
    _, tfaces, tpts = P._transform(part, cand, m)
    off = tuple(-min(P._apply(m, c)[k] for c in corners) for k in range(3))

    def T(v):
        r = P._apply(m, v)
        return tuple(round(r[k] + off[k], 9) + 0.0 for k in range(3))
    boxes = []
    for b in geom.boxes:
        a, c = T(b.lo), T(b.hi)
        boxes.append(A.Box(tuple(min(a[k], c[k]) for k in range(3)), tuple(max(a[k], c[k]) for k in range(3))))
    by = {f.id: f for f in tfaces}
    tdatum = [by[f.id] for f in datum_faces]
    if abs(tdatum[2].normal[1]) > EPS or abs(tdatum[2].normal[2]) > EPS:
        st.findings.append(Finding(FAIL, "第三基准面要与第一、第二基准面都垂直"))
        return _report(res, settings)
    tc = [T(c) for c in corners]
    ext = (tuple(min(c[k] for c in tc) for k in range(3)), tuple(max(c[k] for c in tc) for k in range(3)))
    for f in tdatum:
        ax = max(range(3), key=lambda k: abs(f.normal[k]))
        upper = f.normal[ax] > 0
        at = ext[1][ax] if upper else ext[0][ax]
        if abs(f.origin[ax] - at) > 1e-3:
            res.notes.append(f"基准面 {f.id} 不是零件在该方向的最外面（差 {abs(f.origin[ax] - at):.3f} mm），外包长方体没在它那里截平")
        else:
            boxes = _clip(boxes, ax, at, upper)
    st.findings.append(Finding(PASS, f"定位面对上模型：{'、'.join(f'{lid} = {fid}' for lid, fid in ((x[0], f'F{x[1]}') for x in res.datums))}；"
                                     f"按 3-2-1 取点 {len(cpoints)} 个（离边 ≥ {margin:g} mm）"))

    # 5. 压紧区域、加工禁区
    zones: list[A.ClampZone] = []
    clamp_ok: list[Face] = []
    side: list[A.LocPoint] = []
    side_alt: list[A.LocPoint] = []                     # 侧压候选：顶面压拼不出时退到它（ADR-0215 第 4 节）
    auto_top = False
    for i in clamp_idx:
        f = by.get(f"F{i}")
        if f is None:
            st.findings.append(Finding(UNKNOWN, f"夹紧部位 F{i} 不是平面，拼装搜索只会从上往下压平面"))
        elif f.machined:
            st.findings.append(Finding(FAIL, f"夹紧部位 F{i} 是这次要加工的面"))
        elif abs(f.normal[2] - 1.0) > EPS:
            st.findings.append(Finding(FAIL, f"夹紧部位 F{i} 转完朝 {_dir(f.normal)}，不朝上：压板从上往下压不到它，"
                                             "压了也是把零件推离定位面"))
        else:
            clamp_ok.append(f)
    if not clamp_idx:
        st.findings.append(Finding(UNKNOWN, "工序数据没写夹紧部位（at）"))
    if not clamp_ok:
        # 写的夹紧部位用不了：找有没有别的朝上、不加工、上方没有零件挡着的面，只报出来，不替人改工艺
        alt = []
        for f in tfaces:
            if abs(f.normal[2] - 1.0) > EPS or f.machined or f.id in {g.id for g in tdatum}:
                continue
            xs, ys = [q[0] for q in f.outline], [q[1] for q in f.outline]
            z = f.origin[2]
            if any(b.lo[2] >= z + 1.0 and b.lo[0] < max(xs) and b.hi[0] > min(xs) and b.lo[1] < max(ys) and b.hi[1] > min(ys)
                   for b in boxes):
                continue
            if job.clamp_margin_mm is not None and not candidate_points(f, job.clamp_margin_mm):
                continue                                 # 放不下一个离边不小于余量的压紧点
            alt.append((round(_poly_area(f)), f.id))
        alt.sort(reverse=True)
        # 夹紧点按规则推出（ADR-0215 第 4 节）：先压主基准的对面（朝上的面，往下压向支承）；库里没有往下压的件，
        # 或没有能压的朝上面，再推向侧面挡块的对面（侧压）。写的部位用不了而改了的，作为对工艺的修改建议写进报告
        held = {c["id"]: c for c in comps.values() if stock.get(c["id"], 0) > 0 and chain.row(c) is not None}
        top_ok = any(chain.group(c) == "clamp" for c in held.values())
        side_ok = any(chain.group(c) == "adjstop" and chain.can(c, "clamp") for c in held.values())
        written = "问渠写的夹紧部位用不了" if clamp_idx else "工序数据没写夹紧部位"
        side_why = ""
        if job.clamp_margin_mm is not None:             # 库里没有侧压件也算出侧压点：缺口反推要用（ADR-0218 S1）
            hs = None
            if pitch is not None and pl_.reach is not None:   # 侧压点的高度也取在元件够得着的高度上（ADR-0210 的同一种算法）
                hs = [(a - pl_.reach.z0, b - pl_.reach.z0) for a, b in pl_.reach.side]
            side_alt, side_why = _side_clamps(tdatum, tpts, tfaces, ext, job.clamp_margin_mm, pitch, hs, geom.cover_mm)
        if alt and top_ok:
            clamp_ok = [by[i] for _, i in alt]
            auto_top = True
            st.findings.append(Finding(WARN, f"{written}，按规则改压朝上、不加工、上方没有零件挡着的面（对工艺的修改建议）："
                                             + "、".join(f"{i}（{a} mm²）" for a, i in alt[:6])))
        elif side_ok and job.clamp_margin_mm is not None:
            side, why = side_alt, side_why
            if side:
                st.findings.append(Finding(WARN, f"{written}{'，朝上的面也没有能压的' if not alt else '，库里没有往下压的压紧件'}："
                                                 "按规则改侧压——从定位面对面用可调挡块的顶丝把零件推向挡块（对工艺的修改建议）；"
                                                 + "；".join(f"{p.name} 推向 {_dir(p.normal)}" for p in side)))
            else:
                st.findings.append(Finding(FAIL, f"侧压点找不到：{why}"))
        elif alt:
            st.findings.append(Finding(WARN, "朝上、不加工、上方没有零件挡着、放得下压紧点的面（库里没有往下压的压紧件，"
                                             "也没有能侧压的件）：" + "、".join(f"{i}（{a} mm²）" for a, i in alt[:6])))
        else:
            st.findings.append(Finding(FAIL, "转完以后没有朝上、不加工、上方又没有零件挡着的平面，库里也没有能侧压的件："
                                             "夹紧点找不到（要补侧压件，或改定位让压紧面朝上）"))
    keep: list[A.Box] = []
    for i, ref in sorted(made.items()):
        f = by.get(f"F{i}")
        r = job.tool_radius_mm.get(ref)
        fd = geom.faces[i]
        if f is not None:
            pts = [q for q in f.outline]
            up = f.normal
        elif fd.get("axis_dir"):
            a = P._apply(m, fd["axis_dir"])
            up = a if a[2] >= 0 else tuple(-x for x in a)
            c = T(fd["center"])
            rr = float(fd.get("radius_mm") or 0.0)
            pts = [(c[0] - rr, c[1] - rr, c[2]), (c[0] + rr, c[1] + rr, c[2])]
        else:
            continue
        if abs(up[2] - 1.0) > EPS:
            res.notes.append(f"做出的面 F{i}（{ref}）转完朝 {_dir(up)}：立式加工中心主轴竖直，够不着")
            continue
        if r is None:
            res.notes.append(f"做出的面 F{i}（{ref}）的刀具半径没给：上方禁区没往外扩")
            r = 0.0
        x0, x1 = min(q[0] for q in pts) - r, max(q[0] for q in pts) + r
        y0, y1 = min(q[1] for q in pts) - r, max(q[1] for q in pts) + r
        z0 = max(q[2] for q in pts)
        keep.append(A.Box((x0, y0, z0), (x1, y1, z0 + KEEP_UP_MM)))
    if clamp_ok:
        if job.clamp_count is None or job.clamp_margin_mm is None:
            st.findings.append(Finding(UNKNOWN, "压紧点数或压紧点离边余量没给，拼不了压紧"))
        else:
            counts, near = near_split(job, clamp_ok, T)
            for f, n in zip(clamp_ok, counts, strict=True):
                if n:
                    zones.append(A.ClampZone(f"压紧 {f.id}", tuple((q[0], q[1]) for q in f.outline), f.origin[2], n,
                                             job.clamp_margin_mm, near=near.get(f.id, ()),
                                             holes=tuple(tuple((q[0], q[1]) for q in h) for h in f.holes)))
    kinds = {_kind(c) for c in comps.values() if stock.get(c["id"], 0) > 0}
    need = [("底面支承（支承块、垫块、可调支承、支承钉）", {*A.RIGID, "adjustable_support", *A.PAD}), ("侧面挡块（挡块、定位板）", set(A.SIDE))]
    if zones:
        need.append(("压紧件（压板、快速夹钳、液压 / 气动压紧）", set(A.CLAMPS)))
    lack = [t for t, ks in need if not kinds & ks]
    if lack:
        st.findings.append(Finding(FAIL, f"元件库里没有{'、'.join(lack)}：拼不出（M3 扩充元件库）"))
        res.part_boxes, res.keepout, res.clamp_zones = boxes, keep, len(zones) + len(side)
        return _report(res, settings)
    # 点在面内挪动的范围：不超过人给的，也不让点挪出“离边不小于余量”的区域（搜索按 x、y 各不超过 slide 挪，斜着最多 √2 倍）
    lps = []
    for p in tpts:
        room = max(0.0, (_room(by[p.face], p.point) - margin) / math.sqrt(2))
        lps.append(A.LocPoint(p.name, p.point, _snap(tuple(-x for x in by[p.face].normal)), min(job.slide_mm, room)))
    side = [A.LocPoint(p.name, p.point, p.normal, min(job.slide_mm, p.slide_mm)) for p in side]
    if design and zones:
        # 压紧面高度以上按零件真实形状让出来（ADR-0260 S5）：外包长方体比真实表面高出一层，不截的话压板伸进去一定碰它
        for z in zones:
            approx: list[str] = []
            cut, why_cut = open_above(geom, T, boxes, z.z, approx)
            if why_cut is None:
                boxes = cut
                st.findings += [Finding(WARN, f"{z.name}：{t}") for t in approx]
            else:
                res.notes.append(f"{z.name}：{why_cut}")
        hi_z = max(b.hi[2] for b in boxes)
        low = [z.name for z in zones if z.z < hi_z - geom.cover_mm - 1e-3]
        if low:
            st.findings.append(Finding(WARN, f"{'、'.join(low)} 不是零件最高的面：按零件真实形状（平面外轮廓、圆柱面轴线范围）把压紧面高度以上"
                                             "没有零件的地方让出来，压板能不能从侧面伸进去由拼装搜索查碰撞"))
    prob = A.Problem(A.Part(geom.name, boxes, geom.cover_mm), lps, zones, dict(stock), dict(comps), keepout=keep, align_holes=pitch is not None,
                     side_clamps=side, solver=solver, strap_tip=design)
    res.assembly = A.search(plates, replace(prob, top_points=top_points(tfaces)) if job.prefer_open and zones else prob)
    if design and zones and res.assembly.status != "ok" and set(res.assembly.stuck) <= {z.name for z in zones}:
        # 3-2-1 也接上自研压板（ADR-0260 S5，同一面两销 realpins.strap_design）：先只拼定位，按它的位姿算压紧缺口，生成压板再拼。
        # 压紧点按面积分到几块面上拼不上时，再试全部压在面积最大的那块面上（点数不变；3-2-1 的挡块常常正好在某块小压紧面下面）
        from engine.fixture import realpins as RPN
        loc = A.search(plates, replace(prob, zones=[]))
        if loc.status == "ok":
            pinfo = A.plate_info(next(p for p in plates if p["id"] == loc.plate))
            one_plate = list(plates)                                    # 压紧按只拼定位定下的零件高度拼（同 realpins）
            fixed = replace(prob, heights=(loc.pose[3],))
            big = max(zones, key=lambda z: _poly_area_xy(z.polygon))
            tries = [zones] + ([[replace(big, count=sum(z.count for z in zones))]] if len(zones) > 1 and not job.near else [])
            if FM.is_drilled(next(p for p in plates if p["id"] == loc.plate)):   # 压紧点先限在底面支承围成的范围里，分到各面、全压一个面都拼不出再放开（ADR-0260 S13：先保稳，再求分散）
                sup = tuple((p.point[0], p.point[1]) for p in lps if p.normal[2] > 0.9)
                if len(sup) == 3:
                    tries = [[replace(z, within=sup) for z in zs] for zs in tries] + tries
            last: dict = {}
            for k, zs in enumerate(tries):
                sub_res, sub_st = replace(res, designed=[]), CheckResult(st.check)
                needs = G.press_needs(loc, pinfo, zs, prob.part)
                for nd in needs:
                    sub_st.findings.append(Finding(UNKNOWN, f"{nd.zone}：压紧点离底板面 {nd.height_mm:.4g} mm，压板螺栓离压紧点至少 "
                                                            + (f"{nd.reach_mm:.4g} mm" if nd.reach_mm is not None else "——底板上零件外面没有空孔")))
                pz = replace(fixed, zones=zs)
                p2 = RPN.strap_design(one_plate, pz, loc, needs, zs, stock, comps, candidates, sub_res, sub_st, job.strap_force_n, job.strap_series)
                if p2 is not None and job.prefer_open:
                    p2 = replace(p2, top_points=top_points(tfaces))
                a2 = A.search(one_plate, p2) if p2 is not None else None
                if a2 is not None and a2.status == "ok":
                    if tries[0][0].within and not zs[0].within:
                        sub_st.findings.append(Finding(WARN, "压紧点限在底面支承围成的范围里拼不上，放开了这个限制（ADR-0260 S13）"))
                    if len(zs) < len(zones):
                        sub_st.findings.append(Finding(WARN, f"压紧点按面积分到 {'、'.join(z.name for z in zones)}"
                                                             + ("（同时限在底面支承围成的范围里）" if zs[0].within else "") + "拼不上（"
                                                             + "；".join(f"{n}：{v}" for n, v in last.items())[:300]
                                                             + f"），改成 {sum(z.count for z in zones)} 个点全压在面积最大的 {big.name} 上"))
                    st.findings.extend(sub_st.findings)
                    res.designed.extend(sub_res.designed)
                    prob, res.assembly, zones = p2, a2, zs
                    comps = p2.comps
                    break
                last = a2.stuck if a2 is not None else {"自研压板": "生成不了"}
                if k == len(tries) - 1:
                    st.findings.extend(sub_st.findings)
        else:
            st.findings.append(Finding(UNKNOWN, "只拼定位也拼不上，自研压板没生成：" + "；".join(f"{k}：{v}" for k, v in loc.stuck.items())))
    auto = auto_top or bool(side)               # 夹紧点是按规则推出的（人写的部位能用时不走这里）
    if res.assembly.status != "ok" and auto and (zones or side):
        # 按规则推出的夹紧点拼不出：顶面压 → 侧压 → 先不夹（只拼定位，夹得住判不通过），每一步都写明（ADR-0215 第 4 节）
        def why(a):
            return "；".join(f"{k}：{v}" for k, v in a.stuck.items())
        tried = [("压朝上的面" if zones else "侧压", why(res.assembly))]
        if zones and side_alt:
            side = [A.LocPoint(p.name, p.point, p.normal, min(job.slide_mm, p.slide_mm)) for p in side_alt]
            zones = []
            res.assembly = A.search(plates, replace(prob, zones=[], side_clamps=side))
            if res.assembly.status == "ok":
                st.findings.append(Finding(WARN, f"压朝上的面拼不出（{tried[0][1]}），按规则改侧压——从定位面对面用可调挡块的顶丝"
                                                 "把零件推向挡块（对工艺的修改建议）；"
                                                 + "；".join(f"{p.name} 推向 {_dir(p.normal)}" for p in side)))
            else:
                tried.append(("侧压", why(res.assembly)))
        if res.assembly.status != "ok":
            zones, side = [], []
            res.assembly = A.search(plates, replace(prob, zones=[], side_clamps=[]))
            st.findings.append(Finding(FAIL, "按规则找的夹紧点都拼不出，夹具只拼了定位、没有夹紧："
                                             + "；".join(f"{k}——{v}" for k, v in tried)))
    made_now: set[str] = set()
    carries: dict[str, str] = {}
    if res.assembly.status == "ok" and side_alt and not any(c.press is not None for c in res.assembly.columns):
        # 缺口反推（ADR-0218 S1）：夹紧没拼上——推出缺什么侧压件，拿候选元件验证
        force_why = ("判不了：作业没给切削力工况和摩擦系数" if not (settings.cases and settings.friction is not None)
                     else "按 F3 用给的工况算（第一版没反推，判不了）")
        pts = _on_rows(side_alt, tfaces, res.assembly, plates, job.clamp_margin_mm, geom.cover_mm)
        pts = [A.LocPoint(p.name, p.point, p.normal, min(job.slide_mm, p.slide_mm)) for p in pts]
        base = replace(prob, zones=[], side_clamps=[])
        res.gap = G.diagnose(plates, base, res.assembly, pts, candidates or {}, force_why)
        if res.gap.needs:
            # 自研也试一条（ADR-0218 S2），再和现有件、目录件一起比（S3）。各点要的顶丝孔高度相同才合成一种件
            made = None
            hs = {round(n.height_mm, 3) for n in res.gap.needs}
            plate = next(p for p in plates if p["id"] == res.assembly.plate)
            if len(hs) != 1:
                res.gap.design_why = f"各侧压点要的顶丝孔高度不同（{'、'.join(f'{h:g}' for h in sorted(hs))} mm），第一版只生成一种件"
            else:
                rooms = [n.room_mm for n in res.gap.needs if n.room_mm is not None]
                made = FM.side_clamp(hs.pop(), min(rooms) if rooms else None, plate, cond.side_torque_nm, cond.tip_mu)
                res.gap.design_why = made.why
                if made.comp is not None:
                    v2 = G.diagnose(plates, base, res.assembly, pts, {made.comp["id"]: made.comp}, force_why)
                    mine = next((t for t in v2.tries if t[0] == made.comp["id"]), None)    # 只看自研这一件（库里已有的另算）
                    if mine is not None and mine[1].status == "ok":
                        res.gap.design, res.gap.design_assembly = made.comp, mine[1]
                        res.gap.design_why += "；" + mine[2]
                    else:
                        res.gap.design_why += "；生成了也拼不上：" + (mine[2] if mine else "没试成")
            opts = [DC.option(cid, a_, prob.stock, False, t) for cid, a_, t in res.gap.tries]
            if made is not None and made.comp is not None:
                opts.append(DC.option(made.comp["id"], res.gap.design_assembly, prob.stock, True, res.gap.design_why))
            # 目录件加转接板（ADR-0222 C3）：库存、候选里装法对不上孔网的目录侧压器，按每个侧压点各生成一块转接板
            def reselect(located, hs_plate):
                # ADR-0222 C4：按这件目录件加转接板够得着的高度（离底板）减零件底面高度，换到零件坐标重选侧压点
                z0 = located.pose[3]
                got, gwhy = _side_clamps(tdatum, tpts, tfaces, ext, job.clamp_margin_mm, pitch,
                                         [(a - z0, b - z0) for a, b in hs_plate], geom.cover_mm)
                got = _on_rows(got, tfaces, located, plates, job.clamp_margin_mm, geom.cover_mm)
                return [A.LocPoint(p.name, p.point, p.normal, min(job.slide_mm, p.slide_mm)) for p in got], gwhy
            for cid, cat in G.catalog_side_clamps(prob, candidates or {}).items():
                a_, t, mp = G.on_plates(plates, base, pts, cat, force_why, reselect if pitch is not None else None)
                res.gap.plated.append((cid, a_, t, mp))
                opts.append(DC.plated(cid, a_, prob.stock, mp, t))
            res.gap.decision = DC.decide(opts)
            ch = res.gap.decision.choice
            if adopt and ch is not None and ch.assembly is not None and ch.assembly.status == "ok":
                # 采用补件决策（ADR-0218 S6）：选中的那套就是最终夹具，后面的校核、可行性六项都按它算；原库只拼了定位的那套留着
                made_ids: set[str] = set()
                if ch.route == "自研":
                    made_ids.add(ch.comp_id)
                if ch.route == "目录件加转接板":
                    made_ids |= {c["id"] for cid, _, _, mp in res.gap.plated if cid == ch.comp_id for c in mp}
                    carries = dict.fromkeys(made_ids, ch.comp_id)
                res.located_only, res.assembly, res.adopted = res.assembly, ch.assembly, ch
                made_now = made_ids
                side = [c for c in ch.assembly.columns if c.press is not None]     # 只用件数（clamp_zones），不靠点名对上
                st.findings = [Finding(WARN, f.message + "（这是原库的结果；已采用补件决策补件后夹上，见“库里的件够不够拼”）")
                               if f.status == FAIL and "按规则找的夹紧点都拼不出" in f.message else f for f in st.findings]
    if res.assembly.status == "ok" and any(c.press is not None for c in res.assembly.columns):
        # 写的部位用不了这件事已经按规则改了、并且拼上了夹紧：不再挡结论，照实留着
        fixed = "（已采用补件决策，见“库里的件够不够拼”）" if res.adopted is not None else "（已按规则改，见下）"
        st.findings = [Finding(WARN, f.message + fixed) if f.status == FAIL and "夹紧部位" in f.message
                       else f for f in st.findings]
    if job.side_push_too and zones and res.assembly.status == "ok" and pitch is not None:
        def push_points(k, located, hs_plate, width):    # 第 k 个侧面基准的对面，在离底板 hs_plate 这些高度上取侧压点
            return _push_rows(tdatum[k], [p.point for p in tpts if p.face == tdatum[k].id], tfaces, located,
                              A.plate_info(plate_c), hs_plate, job.clamp_margin_mm or 0.0, geom.cover_mm, width)
        plate_c = next(p for p in plates if p["id"] == res.assembly.plate)
        a_push, made_push, carry_push, said = G.push_too(plate_c, prob, res.assembly, candidates or {}, range(1, len(tdatum)), push_points,
                                                         lambda k: _dir(tuple(-x for x in tdatum[k].normal)))
        st.findings.append(Finding(WARN, said))
        if a_push is not None:
            res.assembly = a_push
            made_now |= set(made_push)
            carries.update(carry_push)
    if cond.cutting is not None and res.assembly.status == "ok" and any(c.press is not None for c in res.assembly.columns):
        settings = replace(settings, cases=tuple(_milling_cases(
            cond.cutting, res.assembly, res.machined if cond.cutting.faces is None else cond.cutting.faces, by)))
        res.cases = settings.cases
    extra_sup: list = []
    if job.aux_under_clamps and res.assembly.status == "ok":
        # 压点在支承范围外时正下方自动加辅助支承（ADR-0260 S5 第十四步：第十三步搬到 3-2-1 这条路）
        from engine.fixture import realpins as RP
        rot_, *t_ = res.assembly.pose
        forces = {cid: c.value for cid, sm in res.designed for c in sm.checks if c.id == "strap_clamp_force" and c.value is not None}
        extra_sup, notes_aux = RP.aux_under_clamps(res.assembly, by, {tdatum[0].id}, boxes, job.clamp_margin_mm or 0.0,
                                                   lambda q: A._pose_point(q, rot_, tuple(t_)), forces)
        st.findings += notes_aux
    rest = A.checks(res.assembly, settings.friction, settings.cases, settings.required_safety, settings.pressure_mpa,
                    settings.tightening_torque_nm, settings.self_lock_friction, settings.materials, None,
                    settings.stiffness_spread, settings.rigid_workpiece,
                    safety=settings.safety_factor, friction_by_rule=settings.friction_by_rule, extra_supports=extra_sup)
    res.checks.update(rest)
    presses = [c for c in res.assembly.columns if c.press is not None] if res.assembly.status == "ok" else []
    used = any(c.parts[-1].elem.kind == "stop" for c in presses)              # 用了顶丝式侧压件
    screw = bool(presses) and all(c.parts[-1].elem.kind == "stop" for c in presses)   # 全是顶丝式：力矩放大才等于夹紧力放大
    capped = res.assembly.status == "ok" and any(p.elem.kind in A.WORK for c in res.assembly.columns for p in c.parts)
    res.hints += _force_hint(rest.get("F3"), settings, cond, screw, capped)
    res.force_gap = force_gap(rest.get("F3"), settings, capped)
    if settings.cases:                                   # 示意值只在真算了 F3 时列
        res.illustrative = [(k, w) for k, w, *t in cond.illustrative if not t or (t[0] == "screw" and used)]
    from engine.workholding.contacts import Contact
    face_of = {p.name: p.face for p in tpts}
    if res.assembly.status == "ok":                      # 拼好后按实际接触点（搜索可能在挪动范围内挪过）查落点
        rot, tx, ty, tz = res.assembly.pose
        pts = []
        for n, q, d in res.assembly.contacts:
            x, y = A._rot(q[0] - tx, q[1] - ty, -rot)
            dx, dy = A._rot(d[0], d[1], -rot)
            pts.append(Contact.make(n, (x, y, q[2] - tz), (dx, dy, d[2]), face_of.get(n)))
    else:
        pts = [Contact.make(p.name, p.point, tuple(-x for x in by[p.face].normal), p.face) for p in tpts]
    res.checks["F2"] = check_placement(pts, tfaces, margin)
    res.part_boxes, res.keepout, res.clamp_zones = boxes, keep, len(zones) + len(side)
    if res.assembly.status == "ok":
        bom = dict(res.assembly.bom)
        for cid, sm in res.designed:                    # 自研压板后端的支承钉、等高支承：清单里单列（同 realpins）
            if cid in bom:
                for pid, n in sm.extra_parts().items():
                    bom[pid] = bom.get(pid, 0) + n * bom[cid]
        made_now = set(made_now) | {cid for cid, _ in res.designed} | {sm.riser["id"] for _, sm in res.designed if sm.riser}
        res.bom_lines = bom_lines(bom, prob.stock, made_now, {p["id"] for p in plates}, carries)
        if extra_sup:                                   # 自动加的辅助支承也列进清单（ADR-0260 S11 审查）：没有它们，夹得住的结论不成立
            pool = {**dict(candidates or {}), **dict(comps)}
            tops = [f for cid, sm in res.designed if cid in res.assembly.bom and (dp := sm.heel_dia(pool))
                    and (f := FM.strap_force_max(sm.comp, dp)) is not None]
            low = min(q[2] for _, q, *_ in extra_sup)
            res.bom_lines.append({"id": "辅助支承（要可调、能锁紧，型号没有）", "count": len(extra_sup), "source": SOURCES[2],
                                  "note": f"顶在压板正下方，零件底面离底板只有 {low:.4g} mm" + (f"；额定承载要不小于压板可能的最大压力 {max(tops):.0f} N" if tops else "")
                                          + "；没有它们，夹得住的结论不成立"})
    return _report(res, settings)


def _screw_forces(comps: Mapping[str, Mapping], cond: Conditions) -> dict[str, Mapping]:
    """顶丝式侧推件（可调挡块的顶丝）没有标定夹紧力时，按族表 set_screw_push 的公式算（ADR-0218 S7 理论计算）：
    拧紧力矩、端头摩擦系数取工况数据，螺纹摩擦 μG 取族表；算出的数记为“计算值”，写明公式。没给工况的照旧不算"""
    if cond.side_torque_nm is None or cond.tip_mu is None:
        return dict(comps)
    out = {}
    for k, c in comps.items():
        p = c.get("params", {})
        th = p.get("stop_screw_thread", {}).get("value") if isinstance(p.get("stop_screw_thread"), Mapping) else None
        d = FM.thread_d(th) if th else None
        if _kind(c) != "stop" or "clamping_force_n" in p or d not in FM.ISO261_COARSE:
            out[k] = c
            continue
        f, text = FM.set_screw_push(cond.side_torque_nm, d, FM.ISO261_COARSE[d], FM.mu_thread(), cond.tip_mu[0])
        q = dict(c)
        q["params"] = {**p, "clamping_force_n": FM._computed(round(f, 1), text + f"；拧紧力矩 {cond.side_torque_nm:g} N·m、"
                                                            f"端头摩擦系数 {cond.tip_mu[0]:g}（{cond.tip_mu[1]}）——工况数据，ADR-0218 S7")}
        out[k] = q
    return out


def force_gap(f3, settings: P.Settings, capped: bool = False) -> float | None:
    """夹不住时夹紧力要放大到几倍（ADR-0218 S7）：载荷全都参与放大（没有重力这种不放大的项）时，F3 的平衡条件对
    “夹紧力 × α、载荷 × s”是齐次的，s* 与夹紧力成正比——夹紧力放大到 K / s* 倍正好满足。算不了返回 None"""
    if f3 is None or f3.status != FAIL or any(not ld.scaled for c in settings.cases for ld in c.loads) or capped:
        return None                                 # 有不放大的载荷、或支承有承载上限（液压支撑）时不齐次，不反算
    got = next((f.measured for f in f3.findings if f.status == FAIL and f.measured), None)
    need = settings.required_safety
    if settings.safety_factor is not None:                 # 与 F3 同口径：两样都给时取大的
        from engine.workholding.clamp_factors import safety_factor
        k = safety_factor(settings.safety_factor).value
        need = k if need is None or (k is not None and k > need) else need
    if not got or not need or got <= 0:
        return None
    return need / got


def _force_hint(f3, settings: P.Settings, cond: Conditions, screw: bool, capped: bool = False) -> list[str]:
    """夹不住时反算（ADR-0218 S7）给人迭代用：加大拧紧力矩、换大一号或加夹紧点"""
    a = force_gap(f3, settings, capped)
    if a is None:
        return []
    out = f"反算：夹紧力要放大到 {a:.3g} 倍才满足（s* 与夹紧力成正比，载荷里没有重力这类不放大的项时严格成立）"
    if cond.side_torque_nm is not None and screw:
        out += (f"；顶丝式侧压件（自研侧压器、可调挡块的顶丝）推力与拧紧力矩成正比，力矩要从 {cond.side_torque_nm:g} 提到约 {cond.side_torque_nm * a:.3g} N·m"
                "（还要核顶丝和螺纹能不能承受）")
    out += "；或加夹紧点、换夹紧力大的件、改压紧方式——人定方案后重跑"
    return [out]


def _milling_cases(c: Cutting, a: A.Assembly, made: Sequence[int], by: Mapping[str, Face]) -> list:
    """铣削载荷工况（ADR-0218 S7）：刀心放在这次加工的每个朝上平面的四角和形心（转完、按拼装位姿放到底板坐标），
    每个位置按 cutting.milling_cases 取 24 个方向 × 切向两向 × 轴向两向；平面外的特征（孔）不加"""
    from engine.workholding.cutting import milling_cases
    rot, tx, ty, tz = a.pose
    out = []
    for i in sorted(made):
        f = by.get(f"F{i}")
        if f is None or abs(f.normal[2] - 1.0) > EPS:
            continue
        xs, ys = [q[0] for q in f.outline], [q[1] for q in f.outline]
        z = max(q[2] for q in f.outline)
        spots = [(min(xs), min(ys)), (max(xs), min(ys)), (min(xs), max(ys)), (max(xs), max(ys)),
                 (sum(xs) / len(xs), sum(ys) / len(ys))]
        for k, (x, y) in enumerate(spots):
            pc = A._pose_point((x, y, z), rot, (tx, ty, tz))
            cases, _ = milling_cases(c.fc_n, pc, (0.0, 0.0, 1.0), c.d_mm, c.radial_ratio, c.axial_ratio, name=f"铣 F{i} 位置 {k + 1}")
            out += cases
    return out


def _side_clamps(tdatum: Sequence[Face], tpts, tfaces: Sequence[Face], ext, margin: float, pitch: float | None = None,
                 heights: Sequence[tuple[float, float]] | None = None, cover: float = 0.0):
    """侧压点（ADR-0215 第 4 节）：第二、第三基准面（侧面）的每个定位点，在零件另一侧最外面、朝向相反、不加工的平面上
    取一个对着它的点，推力方向指向定位面。面不一定是最外面，越靠外的越先用（元件放不放得下、碰不碰零件由拼装搜索查）。
    - 给了孔距和元件够得着的高度（离零件底面，面向成组夹具的设计算出的，ADR-0210）时：点只取在这些高度上、水平位置取在
      与定位点同一张孔距网格上（顶丝只能沿孔排中心线顶），离镜像点最近的；
    - 没给时：先同一高度沿水平方向 1 mm 一步找，找不到退到面内网格点。
    两个定位点对到同一个点时只留一个。正对定位点时夹紧力不产生绕定位点的力矩；不正对、翻不翻、滑不滑由 F3 按实际作用点
    校核。返回 (侧压点, 找不到时的原因)"""
    out, why = [], []
    for f in tdatum[1:]:
        d = f.normal
        ax = max(range(3), key=lambda k: abs(d[k]))
        opp = ext[0][ax] if d[ax] > 0 else ext[1][ax]
        faces = [g for g in tfaces if not g.machined and all(abs(g.normal[k] + d[k]) <= EPS for k in range(3))]
        cand = [to_3d(g, q) for g in faces for q in candidate_points(g, margin)]
        if not cand:
            why.append(f"{f.id} 的对面（{_dir(tuple(-x for x in d))} 侧最外面）没有不加工、放得下离边 ≥ {margin:g} mm 的点的平面")
            continue
        h = 1 - ax if ax < 2 else 0                      # 侧面上的水平方向（推力沿 x 时取 y，沿 y 时取 x）
        for p in (p for p in tpts if p.face == f.id):
            m = list(p.point)
            m[ax] = opp
            # 先在同一高度上沿水平方向找（定位点高度是元件够得着的高度，ADR-0210），1 mm 一步；找不到再退到面内网格点
            level = []
            for g in faces:
                xs = [q[h] for q in g.outline]
                for k in range(math.floor(min(xs)), math.ceil(max(xs)) + 1):
                    q = list(m)
                    q[h] = float(k)
                    if _inside_face(g, q) and _room(g, q) >= margin - 1e-9:
                        level.append(tuple(q))
            if pitch is not None and heights is not None:
                zs = []
                for a, b in heights:
                    zs += [a] if b - a < 1e-6 else [a + (b - a) * i / 20 for i in range(21)]
                grid = []
                for g in faces:
                    xs = [q[h] for q in g.outline]
                    k0, k1 = math.ceil((min(xs) - p.point[h]) / pitch), math.floor((max(xs) - p.point[h]) / pitch)
                    for k in range(k0, k1 + 1):
                        for z in zs:
                            q = list(m)
                            q[ax], q[h], q[2] = g.origin[ax], p.point[h] + k * pitch, z
                            if _inside_face(g, q) and _room(g, q) >= margin - 1e-9 and _tip_clear(q, d, tfaces, cover):
                                grid.append(tuple(round(v, 6) + 0.0 for v in q))
                if not grid:
                    why.append(f"{f.id} 的对面没有落在孔距 {pitch:g} 网格上、元件够得着的高度上、离边 ≥ {margin:g} mm 的点")
                    break
                # 越靠外的面越先用（外面挡着的少；元件放不放得下、碰不碰零件由拼装搜索查），同一层离镜像点最近的
                c = min(grid, key=lambda q: (round(abs(q[ax] - opp), 3), math.dist(q, m)))
                if any(math.dist(c, o.point) < 1e-6 for o in out):
                    continue
                # 侧压点可在面内挪（不出离边余量）：定位点若是刚性挡块的侧面、不在孔排线上，侧压点挪到孔排线上
                g0 = next(g for g in faces if _inside_face(g, c))
                room = max(0.0, (_room(g0, c) - margin) / math.sqrt(2))
                out.append(A.LocPoint(f"C{p.name[1:]}" if p.name.startswith("L") else f"C-{p.name}", c,
                                      tuple(float(x) for x in d), room))
                continue
            c = min(level or cand, key=lambda q: (round(abs(q[2] - m[2]), 3), math.dist(q, m)))
            room = max(0.0, (min(_room(g, c) for g in faces if _inside_face(g, c)) - margin) / math.sqrt(2)) \
                if any(_inside_face(g, c) for g in faces) else 0.0
            out.append(A.LocPoint(f"C{p.name[1:]}" if p.name.startswith("L") else f"C-{p.name}", c,
                                  tuple(float(x) for x in d), room))
    return (out, "") if not why else ([], "；".join(why))


def _push_rows(f: Face, locs: Sequence[tuple], tfaces: Sequence[Face], a: A.Assembly, pl, heights: Sequence[tuple[float, float]],
               margin: float, cover: float, width: float = 0.0) -> tuple[list[A.LocPoint], str]:
    """上压之外再侧推的候选点（ADR-0260 S5 第十六步）：侧面基准 f 的对面、不加工的平面上，高度在 heights（离底板顶面）里、
    落在底板孔排线上、离边不小于余量的点；越靠外的面越先、同一面上离各定位点中心越近越先。每个方向只推一件，由调用处逐点试；
    推力偏离定位点产生的力矩由 F3 按实际作用点算。
    width 是推压面宽：点左右各半个推压面宽都要落在这块面上（钳口中间可能有让位缺口，04515 就是，窄面、窄筋只顶在缺口里压不住）"""
    d = f.normal
    ax = max(range(3), key=lambda k: abs(d[k]))
    if ax == 2 or not locs:
        return [], "侧面基准不是竖直面" if ax == 2 else "这个基准上没有定位点"
    h = 1 - ax
    rot, tx, ty, tz = a.pose
    e = [0.0, 0.0, 0.0]
    e[h] = 1.0
    wd = A._pose_dir(tuple(e), rot)
    wax = 0 if abs(wd[0]) > 0.5 else 1
    o0, pitch, count = (pl.x0, pl.px, pl.nx) if wax == 0 else (pl.y0, pl.py, pl.ny)
    base = A._pose_point((0.0, 0.0, 0.0), rot, (tx, ty, tz))[wax]
    mid = sum(p[h] for p in locs) / len(locs)
    zs = sorted({round(lo + (hi - lo) * i / 8 - tz, 6) for lo, hi in heights for i in range(9)})
    faces = [g for g in tfaces if not g.machined and all(abs(g.normal[k] + d[k]) <= EPS for k in range(3))]
    if not faces:
        return [], "对面没有不加工的平面"
    far = max(-g.origin[ax] * d[ax] for g in faces)
    out = []
    for g in faces:
        for k in range(count):
            q = [0.0, 0.0, 0.0]
            q[ax], q[h] = g.origin[ax], (o0 + k * pitch - base) * wd[wax]
            ok = []
            for z in zs:                                 # 同一排孔只取一个高度：能用的高度里正中的
                q[2] = z
                ends = [[*q], [*q]]
                ends[0][h] -= width / 2
                ends[1][h] += width / 2
                if (_inside_face(g, q) and _room(g, q) >= margin - 1e-9 and _tip_clear(q, d, tfaces, cover)
                        and all(_inside_face(g, e_) for e_ in ends)):
                    ok.append(z)
            if ok:
                q[2] = ok[len(ok) // 2]
                out.append((round(far + g.origin[ax] * d[ax], 3), abs(q[h] - mid), tuple(round(v, 6) + 0.0 for v in q)))
    if not out:
        return [], ("对面离底板 " + "、".join(f"{lo:g}–{hi:g}" for lo, hi in heights) + f" mm 高、落在孔排线上、离边 ≥ {margin:g} mm、放得下整个推压面（宽 {width:g} mm）的点一个也没有")
    return [A.LocPoint(f"P-{f.id}", q, tuple(float(x) for x in d), 0.0) for _, _, q in sorted(out)], ""


def _on_rows(side: Sequence[A.LocPoint], tfaces: Sequence[Face], a: A.Assembly, plates: Sequence[Mapping],
             margin: float, cover: float = 0.0) -> list[A.LocPoint]:
    """定位拼好后，把侧压点沿面内水平方向挪到底板的孔排线上（顶丝只能沿孔排中心线顶）：在离边余量以内、离原点最近的一条。
    定位用的若是刚性挡块（接触点不一定在孔排线上），侧压点照定位点镜像过去也就不在孔排线上，要按拼好的位姿再对一次。
    挪不到的照原样留着（搜索会报卡住）"""
    pc = next((p for p in plates if p["id"] == a.plate), None)
    if pc is None or a.pose is None:
        return list(side)
    pl = A.plate_info(pc)
    rot, tx, ty, tz = a.pose
    out = []
    for p in side:
        d = p.normal
        ax = max(range(3), key=lambda k: abs(d[k]))
        h = 1 - ax if ax < 2 else 0
        e = [0.0, 0.0, 0.0]
        e[h] = 1.0
        wd = A._pose_dir(tuple(e), rot)                  # 面内水平方向在底板坐标里朝哪
        wax = 0 if abs(wd[0]) > 0.5 else 1
        sgn = wd[wax]
        w = A._pose_point(p.point, rot, (tx, ty, tz))[wax]
        o0, pitch = (pl.x0, pl.px) if wax == 0 else (pl.y0, pl.py)
        faces = [g for g in tfaces if not g.machined and all(abs(g.normal[k] + d[k]) <= EPS for k in range(3))]
        best = None
        k0 = round((w - o0) / pitch)
        count = pl.nx if wax == 0 else pl.ny
        for k in sorted((k for k in range(k0 - 6, k0 + 7) if 0 <= k < count), key=lambda k: abs(o0 + k * pitch - w)):
            q = list(p.point)
            q[h] += (o0 + k * pitch - w) * sgn
            g0 = next((g for g in faces if _inside_face(g, q) and _room(g, q) >= margin - 1e-9), None)
            if g0 is not None and _tip_clear(q, d, tfaces, cover):
                best = (tuple(round(v, 6) + 0.0 for v in q), max(0.0, (_room(g0, q) - margin) / math.sqrt(2)))
                break
        out.append(A.LocPoint(p.name, best[0], p.normal, best[1]) if best is not None else p)
    return out


def _tip_clear(q, d, tfaces: Sequence[Face], band: float) -> bool:
    """侧压接触点外侧（推力反方向）band 以内、接触点周围 band 见方里，没有别的朝外的面（凸台、台阶）。
    外包长方体分不清这么小的凸起（ADR-0215 G3 的端头豁免），这里用真实的面查"""
    ax = max(range(3), key=lambda k: abs(d[k]))
    for g in tfaces:
        if not all(abs(g.normal[k] + d[k]) <= EPS for k in range(3)):
            continue
        out = (q[ax] - g.origin[ax]) * (1 if d[ax] > 0 else -1)          # 这个面在接触点外侧多远
        if not 1e-3 < out <= band + 1e-3:
            continue
        lo = [min(p_[k] for p_ in g.outline) for k in range(3)]
        hi = [max(p_[k] for p_ in g.outline) for k in range(3)]
        if all(lo[k] < q[k] + band and hi[k] > q[k] - band for k in range(3) if k != ax):
            return False
    return True


def _inside_face(g: Face, q) -> bool:
    u, v = _axes(g.normal)
    flat = lambda p: (dot(tuple(p[k] - g.origin[k] for k in range(3)), u), dot(tuple(p[k] - g.origin[k] for k in range(3)), v))
    return abs(dot(tuple(q[k] - g.origin[k] for k in range(3)), g.normal)) <= 1e-3 and _inside(flat(q), [flat(p) for p in g.outline])


def _room(face: Face, p) -> float:
    """点到面的外轮廓、内孔的最近距离"""
    u, v = _axes(face.normal)

    def flat(q):
        d = tuple(q[k] - face.origin[k] for k in range(3))
        return dot(d, u), dot(d, v)
    q = flat(p)
    return min([_edge_distance(q, [flat(x) for x in face.outline])] + [_edge_distance(q, [flat(x) for x in h]) for h in face.holes])


def _kind(comp: Mapping) -> str | None:
    pv = comp.get("params", {}).get("element_kind")
    return pv.get("value") if isinstance(pv, Mapping) else None


def _dir(n) -> str:
    names = {(0, 0, 1): "上", (0, 0, -1): "下", (1, 0, 0): "+x", (-1, 0, 0): "−x", (0, 1, 0): "+y", (0, -1, 0): "−y"}
    return names.get(tuple(round(x) for x in n), str(tuple(round(x, 3) for x in n)))


def _poly_area(f: Face) -> float:
    q = [(p[0], p[1]) for p in f.outline]
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(q, q[1:] + q[:1], strict=True))) / 2


def near_split(job: Job, faces: Sequence[Face], T) -> tuple[list[int], dict[str, tuple]]:
    """各压紧面压几点、压在哪附近（ADR-0260 S15）。没给旧位置：按面积分；给了：照旧方案每个面几点。T：零件坐标 → 转好的坐标"""
    if not job.near:
        return _split(job.clamp_count, [_poly_area(f) for f in faces]), {}
    got: dict[str, list] = {}
    for i, p, r in job.near:
        q = T(p)
        got.setdefault(f"F{i}", []).append((q[0], q[1], float(r)))
    return [len(got.get(f.id, ())) for f in faces], {k: tuple(v) for k, v in got.items()}


def _split(n: int, areas: Sequence[float]) -> list[int]:
    """n 个压紧点按面积分到各面（最大余数法），每面至少一个、只要 n 够"""
    if not areas:
        return []
    tot = sum(areas)
    raw = [n * a / tot for a in areas]
    out = [max(1, int(x)) if n >= len(areas) else int(x) for x in raw]
    floor = 1 if n >= len(areas) else 0
    while sum(out) > n:
        k = max((i for i in range(len(out)) if out[i] > floor), key=lambda i: out[i] - raw[i])
        out[k] -= 1
    while sum(out) < n:
        k = max(range(len(out)), key=lambda i: raw[i] - out[i])
        out[k] += 1
    return out


def _lift_blocked(res: Result) -> list[str]:
    """零件竖直往上取得出来：除压紧件外，没有元件在零件某部分的正上方"""
    a = res.assembly
    if a is None or a.status != "ok" or a.pose is None:
        return []
    rot, tx, ty, tz = a.pose
    pb = [A.Box(A._pose_point(b.lo, rot, (tx, ty, tz)), A._pose_point(b.hi, rot, (tx, ty, tz))) for b in res.part_boxes]
    pb = [A.Box(tuple(min(b.lo[k], b.hi[k]) for k in range(3)), tuple(max(b.lo[k], b.hi[k]) for k in range(3))) for b in pb]
    out = []
    for c in a.columns:
        for pl in c.parts:
            if pl.elem.kind in A.CLAMPS:
                continue
            for eb in pl.solid():
                for b in pb:
                    if (eb.lo[2] >= b.hi[2] - EPS and eb.lo[0] < b.hi[0] and eb.hi[0] > b.lo[0]
                            and eb.lo[1] < b.hi[1] and eb.hi[1] > b.lo[1]):
                        out.append(f"{pl.elem.kind}（{c.target}）在零件上方，挡住竖直取件")
                        break
    return list(dict.fromkeys(out))


def _report(res: Result, settings: P.Settings) -> Result:
    c = res.checks
    st = c["结构"]

    def item(name: str, parts: Sequence[str], extra: Sequence[Finding] = ()) -> CheckResult:
        r = CheckResult(name)
        for k in parts:
            if k in c:
                for f in c[k].findings:
                    r.findings.append(Finding(f.status, f"{k}：{f.message}"))
                if not c[k].findings and c[k].reason:
                    r.findings.append(Finding(NA, f"{k}：{c[k].reason}"))
        r.findings += list(extra)
        if not r.findings:
            r.findings.append(Finding(UNKNOWN, "没有算（前面的步骤没走到）"))
        return r

    built = res.assembly is not None and res.assembly.status == "ok"
    lift = [Finding(FAIL, x) for x in _lift_blocked(res)] if built else []
    if built and not lift:
        lift.append(Finding(PASS, "零件竖直往上取得出来（压紧件松开后，没有别的元件在零件正上方）"))
    if not built:
        lift.append(Finding(UNKNOWN, "夹具没拼出来，装不装得上判不了"))
    struct = [f for f in st.findings if not _about_clamp(f.message) and "元件库里没有" not in f.message]
    dfm = CheckResult("面向成组夹具的设计")
    dfm.findings = list(c["面向成组夹具的设计"].findings) if "面向成组夹具的设计" in c else [
        Finding(UNKNOWN, "没有查（前面的步骤没走到）")]
    res.items["面向成组夹具的设计"] = dfm
    res.items["装得上"] = item("装得上", ["F1", "F2"], [*struct, *lift])
    hold = []
    clamp_fail = [f for f in st.findings if _about_clamp(f.message)]
    hold += clamp_fail
    if built and not any(col.press for col in res.assembly.columns) and not res.clamp_zones:
        if any(f.status == FAIL for f in clamp_fail):
            hold.append(Finding(FAIL, "拼出来的夹具没有压紧件：零件只靠重力放在支承上，夹不住"))
        else:
            hold.append(Finding(UNKNOWN, "压紧没拼（缺夹紧部位或压紧点数、余量），夹不夹得住判不了"))
    if "F3" not in c:
        hold.append(Finding(UNKNOWN, "F3 夹紧平衡没算：缺摩擦系数或切削力工况（径向力、轴向力与主切削力之比没有出处）"))
    res.items["夹得住"] = item("夹得住", ["F3", "F8 条件", "F8 自锁", "气液压"], hold)
    reach = [Finding(FAIL, n) for n in res.notes if "够不着" in n]
    reach += [Finding(UNKNOWN, n) for n in res.notes if "刀具半径没给" in n]
    reach += [Finding(WARN, n) for n in res.notes if "直角铣头" in n]          # 卧式加工中心朝上下的面、孔（ADR-0218 S9）
    if built and res.keepout:
        reach.append(Finding(PASS, f"这次要加工的面上方（外扩刀具半径）{len(res.keepout)} 个禁区里没有元件（拼装时就排除了）"))
    r4 = item("刀够得着不碰", ["F4"], reach)
    r4.findings = [f for f in r4.findings if not (f.status == UNKNOWN and "刀具扫掠区没查" in f.message and res.keepout)]
    if res.fill and built and res.keepout and not any(f.status in (FAIL, UNKNOWN) for f in reach):
        # 禁区（加工面外扩刀具半径、往上整段）比刀路扫掠更大，元件都在禁区外就是刀够得着、不碰（ADR-0218 S7：结论照给）
        r4.findings.append(Finding(WARN, "按“加工面上方整段不许有元件”查（比刀路扫掠保守）；进退刀路径和整机碰撞"
                                         "还要接问渠CAM 复查（F6），现场试切再确认"))
    else:
        r4.findings.append(Finding(UNKNOWN, "按“加工面上方整段不许有元件”查；刀具沿刀路扫过的区域和整机碰撞要接问渠CAM（F6）"))
    res.items["刀够得着不碰"] = r4
    res.items["变形可接受"] = item("变形可接受", ["F9 受力"], [] if "F9 受力" in c else
                                 [Finding(UNKNOWN, res.deform_why or "F9 没算：缺材料、接触刚度或切削力")])
    lib = [f for f in st.findings if "元件库里没有" in f.message]
    if res.gap is not None:                             # 缺口反推（ADR-0218 S1）：缺什么、补哪种拼得上
        for nd in res.gap.needs:
            lib.append(Finding(WARN, "缺口反推：" + nd.text()))
        if res.gap.ok_with is not None:
            lib.append(Finding(WARN, "缺口反推验证：" + res.gap.supplied[0][1] + "（补件建议）"))
        elif res.gap.supplied:
            lib += [Finding(WARN, "缺口反推验证：" + t) for _, t in res.gap.supplied[:3]]
        elif not res.gap.design_why:
            lib.append(Finding(UNKNOWN, "缺口反推：库里和候选里都没有能侧压的元件，需求没验证（要按需求设计，ADR-0218 S2）"))
        dc = res.gap.decision
        if dc is not None:                              # 补件决策（ADR-0218 S3）
            lib.append(Finding(WARN if dc.choice is not None else UNKNOWN,
                               "补件决策：" + (f"选{dc.choice.route}——" if dc.choice is not None else "") + dc.reason))
        for cid, a_, t, _ in res.gap.plated:            # 目录件加转接板（ADR-0222 C3）：每件目录侧压器一句
            # 已采用别的路（S6）时，这条没走通的备选只作说明，不让这一项判不了
            lib.append(Finding(WARN if a_ is not None or res.adopted is not None else UNKNOWN, "目录件加转接板：" + t))
        if res.gap.design_why and (dc is None or dc.choice is None or dc.choice.route == "自研"):   # 自研（ADR-0218 S2）：选了自研或都不行时才单列
            d = res.gap.design
            tail = ""
            if d is not None:
                tail = "（自研设计件，未经实物验证" + ("" if "clamping_force_n" in d["params"] else
                                                   "；夹紧力没算，F3 判不了，拼得上不等于夹得住") + "）"
            lib.append(Finding(WARN if d is not None else UNKNOWN, "自研设计：" + res.gap.design_why + tail))
    if res.adopted is not None and built:                 # 采用补件决策（ADR-0218 S6）
        tally = {k: sum(r["count"] for r in res.bom_lines if r["source"] == k) for k in SOURCES}
        split = "（转接板和装在上面的目录件拼装时算一件，清单里分开算）" if any("note" in r for r in res.bom_lines) else ""
        lib.append(Finding(WARN, f"采用补件决策（{res.adopted.route}）：最终夹具拼装 {sum(res.assembly.bom.values())} 件；清单"
                                 + "，".join(f"{k} {n} 件" for k, n in tally.items() if n) + split
                                 + "；可行性各项按这套重算（原库只拼了定位、没有夹紧，那套照实留在记录里）"))
    if built and not res.clamp_zones:
        lib.append(Finding(UNKNOWN, "压紧没拼（夹紧部位用不了或没给），库里的压紧件够不够判不了"))
    res.items["库里的件够不够拼"] = item("库里的件够不够拼", ["F5"], lib)
    if res.adopted is not None:                         # F5 的“拼得出来 N 件”含补的件，单独摘读时别当成库里现成就够
        res.items["库里的件够不够拼"].findings = [
            Finding(f.status, f.message + "（含要买、要做的件，见采用补件决策）") if f.status == PASS and "拼得出来" in f.message else f
            for f in res.items["库里的件够不够拼"].findings]
    if res.hints and "夹得住" in res.items:
        res.items["夹得住"].findings += [Finding(WARN, h) for h in res.hints]
    for k, why in res.illustrative:                    # 用了示意值（ADR-0218 S7）：结论照给，旁边写明
        if k in res.items:
            res.items[k].findings.append(Finding(WARN, f"用了示意值：{why}（补上真实数据重跑，就是正式结论）"))
    for k in ITEMS:
        res.items[k].findings = list({(f.status, f.message): f for f in res.items[k].findings}.values())
    return res


SOURCES = ("库存现有", "补同型号", "要买（目录件）", "要做（自研设计件）", "底板（库存没登记件数）")


def bom_lines(bom: Mapping[str, int], stock: Mapping[str, int], made: set[str], plate_ids: set[str],
              carries: Mapping[str, str] | None = None) -> list[dict]:
    """最终夹具的元件清单按来源分（ADR-0218 S6）：每种元件一行或两行（库存不够时拆成现有和补同型号）。
    来源：生成的自研件（自研族、转接板）→ 要做；库存里有 → 现有（不够的部分补同型号）；底板不在库存里 → 照实写没登记；
    其余 → 要买的目录件。carries：转接板合成件 → 它上面装的目录件（ADR-0222 C3：拼装时板和目录件算一件，
    清单里拆开——板要做，目录件按库存再分现有、补、买）。按来源、再按 id 排"""
    carries = carries or {}
    need: dict[str, int] = {}
    note: dict[str, str] = {}
    for cid, n in bom.items():
        need[cid] = need.get(cid, 0) + n
        if cid in carries:
            cat = carries[cid]
            need[cat] = need.get(cat, 0) + n
            note[cid] = f"转接板，上面装目录件 {DC.short(cat)}（拼装时算一件，清单里拆开）"
            note[cat] = "装在转接板上"
    out = []
    for cid, n in need.items():
        have = stock.get(cid, 0)
        def row(k, m, cid=cid):
            return {"id": cid, "count": m, "source": SOURCES[k], **({"note": note[cid]} if cid in note else {})}
        if cid in made:
            out.append(row(3, n))
        elif have > 0:
            out.append(row(0, min(n, have)))
            if n > have:
                out.append(row(1, n - have))
        elif cid in plate_ids:
            out.append(row(4, n))
        else:
            out.append(row(2, n))
    return sorted(out, key=lambda r: (SOURCES.index(r["source"]), r["id"]))


def _about_clamp(m: str) -> bool:
    return any(w in m for w in ("夹紧部位", "压紧", "压板", "改压", "拉紧"))


def verdict(res: Result) -> str:
    return worst([r.status for r in res.items.values()]) if res.items else UNKNOWN


__all__ = ["ITEMS", "SOURCES", "WARN", "Conditions", "Cut", "Cutting", "Geometry", "Job", "Result", "bom_lines", "candidate_points", "feature_faces", "pick", "run", "verdict"]

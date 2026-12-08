"""车铣复合的插补换算（ADR-0104 C2、ADR-0106 C2b 第 1 步）：程序坐标 ↔ 工件坐标（随 C 轴转的工件坐标，x y z，mm）。

- 极坐标插补 G12.1（端面铣）：程序在虚拟平面 X–C 里写，X 是直径（与车削一样），C 是毫米（虚拟轴）。
  工件坐标：(X/2, C, Z)。机床：半径 r = √((X/2)² + C²)，C 轴角度由整机仿真按机床模型逆解（转向按机床文件）。
- 圆柱插补 G7.1 C r（圆柱面铣）：程序写 Z 和 C（度），X 是刀尖所在直径（下刀深度）；工件坐标：(x/2·cos C, x/2·sin C, Z)。
  展开图上的弧长 = r·C（弧度），r 是 G7.1 给的圆柱半径（进给按展开图算）。
直线插补在圆柱面上是螺旋线：`cyl_segment` 按角度不超过 2° 拆成小段。
"""

from __future__ import annotations

import itertools
import math

MAX_STEP_DEG = 2.0


def polar_to_work(x_dia: float, c_mm: float, z: float) -> tuple[float, float, float]:
    return (x_dia / 2.0, c_mm, z)


def work_to_polar(x: float, y: float, z: float) -> tuple[float, float, float]:
    return (2.0 * x, y, z)


def polar_machine(x_dia: float, c_mm: float) -> tuple[float, float]:
    """虚拟平面上的点 → 机床直径、点所在的极角（度，工件坐标里）"""
    u = x_dia / 2.0
    return 2.0 * math.hypot(u, c_mm), math.degrees(math.atan2(c_mm, u))


def cyl_to_work(x_dia: float, c_deg: float, z: float) -> tuple[float, float, float]:
    r = x_dia / 2.0
    a = math.radians(c_deg)
    return (r * math.cos(a), r * math.sin(a), z)


def work_to_cyl(x: float, y: float, z: float) -> tuple[float, float, float]:
    return (2.0 * math.hypot(x, y), math.degrees(math.atan2(y, x)), z)


def index_to_work(p, theta_deg: float) -> tuple[float, float, float]:
    """C 轴分度 θ 后的 Y 轴铣（G19，ADR-0106 C2b）：程序 (X 直径, Y, Z) → 工件坐标 Rz(θ)·(X/2, Y, Z)（θ 同圆柱插补的 C：刀在工件上的角度）"""
    a = math.radians(theta_deg)
    u, v = p[0] / 2.0, p[1]
    return (u * math.cos(a) - v * math.sin(a), u * math.sin(a) + v * math.cos(a), p[2])


def index_axis(theta_deg: float, b_deg: float = 0.0) -> tuple[float, float, float]:
    """分度铣的刀轴（从刀尖指向刀座）：Rz(θ)·(cos b, 0, sin b)。b = 0 径向动力刀；B 轴车铣中心的铣刀在 B 轴主轴上，
    b 是 B 角（0 径向、90 轴向，同机床 B 的约定，ADR-0196）"""
    a, b = math.radians(theta_deg), math.radians(b_deg)
    return (math.cos(b) * math.cos(a), math.cos(b) * math.sin(a), math.sin(b))


def work_to_index(p, theta_deg: float) -> tuple[float, float, float]:
    """index_to_work 的反变换：工件坐标 → 分度铣程序坐标 (X 直径, Y, Z)"""
    a = math.radians(theta_deg)
    x, y = float(p[0]), float(p[1])
    u, v = x * math.cos(a) + y * math.sin(a), -x * math.sin(a) + y * math.cos(a)
    return (2.0 * u, v, float(p[2]))


def inclined_hole_op(feature: dict, tool: dict, rpm: float, f: float, safe: float = 3.0, clear: float = 30.0,
                     title: str | None = None) -> dict:
    """B 轴车铣中心的斜孔（ADR-0196，书 24 章⑦）：feature = {"at": 孔口中心（工件坐标）, "b_deg", "c_deg", "depth", "peck"（可选）}。
    刀轴 w = Rz(c)·(cos b, 0, sin b)（从刀尖指向刀座）；先快移到沿刀轴离孔口 safe + clear 的点（从换刀点斜着过来不穿过工件），
    再沿刀轴快移到孔口外 safe 处，沿 −w 进给到孔底，给了 peck 就分几次进、每次退回孔口外排屑；最后沿刀轴退回 safe + clear。
    → 车铣工序：interp = {"index": c, "b": b}，动作是分度铣的程序坐标（X 直径、Y、Z，刀尖；B 定位后由沿刀轴的刀长补偿换到机床，ADR-0120）"""
    b, c = float(feature["b_deg"]), float(feature["c_deg"])
    depth = float(feature["depth"])
    if not depth > 0:
        raise ValueError("斜孔深度要大于 0")
    w = index_axis(c, b)
    at = [float(v) for v in feature["at"]]
    pt = lambda s: work_to_index([at[i] + s * w[i] for i in range(3)], c)     # 沿刀轴离孔口 s（正 = 孔外）
    peck = float(feature.get("peck") or depth)
    mv = []

    def go(t, s, ff=None):
        x, y, z = pt(s)
        mv.append({"t": t, "x": x, "y": y, "z": z, **({"f": ff} if ff else {})})
    go("rapid", safe + clear)
    go("rapid", safe)
    d = 0.0
    while d < depth - 1e-9:
        d = min(depth, d + peck)
        go("feed", -d, f)
        go("rapid", safe)
    go("rapid", safe + clear)
    return {"tool": tool, "spindle": {"rpm": float(rpm)}, "safe": safe, "title": title or f"斜孔 B{b:g} C{c:g} 深 {depth:g}",
            "interp": {"index": c, "b": b}, "moves": mv}


def arc_length(c_deg: float, r: float) -> float:
    """圆柱插补展开图上的长度（mm）"""
    return math.radians(c_deg) * r


def cyl_segment(a: tuple[float, float, float], b: tuple[float, float, float]) -> list[tuple[float, float, float]]:
    """圆柱插补的一段直线（程序坐标 直径、C 度、Z）→ 工件坐标里的小段终点（含 b），角度每段不超过 2°"""
    n = max(1, math.ceil(abs(b[1] - a[1]) / MAX_STEP_DEG))
    out = []
    for k in range(1, n + 1):
        t = k / n
        out.append(cyl_to_work(a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t))
    return out


# ---------------------------------------------------------------- 第 3 步：车完的形状上切铣削段（ADR-0106 C2b）
def revolved_triangles(profile, n: int = 256):
    """车削外形 [(z, r), …]（z 从右往左，首尾 r 可为 0 或不为 0）→ 绕 Z 轴回转的封闭三角网格 (m, 3, 3)，两端补端面"""
    import numpy as np

    prof = [(float(z), float(r)) for z, r in profile]
    ang = np.linspace(0.0, 2 * math.pi, n + 1)
    cs, sn = np.cos(ang), np.sin(ang)
    tris = []
    for (z0, r0), (z1, r1) in itertools.pairwise(prof):
        for k in range(n):
            p00 = (r0 * cs[k], r0 * sn[k], z0)
            p01 = (r0 * cs[k + 1], r0 * sn[k + 1], z0)
            p10 = (r1 * cs[k], r1 * sn[k], z1)
            p11 = (r1 * cs[k + 1], r1 * sn[k + 1], z1)
            if r0 > 0:
                tris.append((p00, p01, p11))
            if r1 > 0:
                tris.append((p00, p11, p10))
    for z, r in (prof[0], prof[-1]):                  # 端面
        if r <= 0:
            continue
        for k in range(n):
            tris.append(((0.0, 0.0, z), (r * cs[k], r * sn[k], z), (r * cs[k + 1], r * sn[k + 1], z)))
    return np.asarray(tris, float)


def grid_profile(z, r, z_right: float, z_left: float) -> list[tuple[float, float]]:
    """车削仿真的半径网格（z 从左到右的格心、每格半径）→ 外形折线 [(z, r), …]（从右往左，半径变了才记点）"""
    dz = float(z[1] - z[0]) if len(z) > 1 else 0.0
    prof = [(float(z_right), float(r[-1]))]
    for i in range(len(z) - 2, -1, -1):
        if abs(r[i] - prof[-1][1]) > 1e-6:
            prof.append((float(z[i + 1] - dz / 2), prof[-1][1]))
            prof.append((float(z[i + 1] - dz / 2), float(r[i])))
    prof.append((float(z_left), float(r[0])))
    return prof


def turned_dexel(profile, tools: dict, h: float = 0.25):
    """车完的外形 → 三向 dexel（网格比外形大一圈刀径，刀在外面也有射线可减）"""
    from analysis.cam import dexel as DX

    rmax = max(r for _z, r in profile)
    zs = [z for z, _r in profile]
    pad = max([float(s["d"]) for s in tools.values()] + [1.0]) + 2 * h
    tri = revolved_triangles(profile)
    return DX.Dexel.from_triangles(tri, h, lo=[-rmax - pad, -rmax - pad, min(zs) - pad], hi=[rmax + pad, rmax + pad, max(zs) + pad])


def mill_on_turned(parsed, profile, tools: dict, h: float = 0.25):
    """车铣程序的铣削段在车完的外形上切（三向 dexel，按每小段的刀轴）。tools：{刀号: dexel.Tool.from_spec 的 spec}。
    → {"removed_mm3", "dexel", "issues"}：快移切到材料报错"""
    from analysis.cam import dexel as DX

    st = turned_dexel(profile, tools, h)
    built = {t: DX.Tool.from_spec(s) for t, s in tools.items()}
    v0 = st.volume()
    issues = []
    for mv in parsed["moves"]:
        if not mv.get("mill"):
            continue
        tl = built.get(mv["tool"])
        if tl is None:
            continue
        cut = 0.0
        for p0, p1, w in mv["pieces"]:
            cut += st.cut(tl, p0, p1, w=w)["volume"]
        if mv["t"] == "rapid" and cut > h ** 3:
            issues.append({"line": mv["line"], "level": "error", "text": f"快移撞到工件：切掉 {cut:.1f} mm³（快移不能切削）"})
    return {"removed_mm3": v0 - st.volume(), "dexel": st, "issues": issues}


# ---------------------------------------------------------------- 车铣作业的动力刀工序（ADR-0106 C2b 界面）
def to_polar_moves(moves: list[dict], z0: float = 0.0) -> list[dict]:
    """端面坐标里的铣削刀路（x, y, z，z 从端面量）→ 极坐标插补程序（x 直径、c = y 毫米、z = z0 + z）"""
    out = []
    for m in moves:
        if m.get("t") == "comment":
            out.append(dict(m))
            continue
        q = {"t": m["t"], "x": 2.0 * float(m["x"]), "c": float(m["y"]), "z": z0 + float(m["z"])}
        if "f" in m:
            q["f"] = m["f"]
        out.append(q)
    return out


def face_moves(feature: dict, tool_d: float, step_down: float, f: float, f_plunge: float, stepover: float = 0.5,
               safe: float = 5.0) -> list[dict]:
    """端面上的槽 / 型腔 → 极坐标插补刀路。feature：{"type": "slot", "a", "b", "width", "depth", "z0"} 或
    {"type": "pocket", "rect", "corner_r", "depth", "z0"}（端面坐标 mm；z0 = 槽口所在端面的 Z，深度往 −Z 量）"""
    from analysis.cam import paths as P

    if feature["type"] == "slot":
        mv = P.mill_slot(feature["a"], feature["b"], feature["width"], feature["depth"], tool_d, step_down, f, f_plunge, safe=safe)
    elif feature["type"] == "pocket":
        mv = P.mill_pocket(feature["rect"], feature.get("corner_r", 0.0), feature["depth"], tool_d, stepover, step_down, f, f_plunge,
                           safe=safe)
    else:
        raise ValueError(f"端面动力刀工序只做槽和型腔：{feature['type']!r}")
    return to_polar_moves(mv, float(feature.get("z0", 0.0)))


def keyway_moves(angle_deg: float, r_outer: float, depth: float, za: float, zb: float, tool_d: float, step_down: float,
                 f: float, f_plunge: float, safe: float = 2.0) -> list[dict]:
    """圆柱面上沿 Z 的键槽（槽宽 = 刀径，两端圆心 za、zb）→ 圆柱插补刀路（x 直径、c 度、z）。
    每层在 za 处下到这一层，走到 zb、再回 za；最后退到外圆以外 safe。"""
    if depth <= 0 or tool_d <= 0:
        raise ValueError("键槽深度、刀径要大于 0")
    layers = max(1, math.ceil(depth / step_down - 1e-9))
    x_out = 2.0 * (r_outer + safe)
    mv = [{"t": "comment", "text": f"圆柱面键槽：宽 {tool_d:g} 深 {depth:g}，分 {layers} 层"},
          {"t": "rapid", "x": x_out, "c": angle_deg, "z": za}]
    for k in range(layers):
        x = 2.0 * (r_outer - depth * (k + 1) / layers)
        mv += [{"t": "feed", "x": x, "c": angle_deg, "z": za, "f": f_plunge},
               {"t": "feed", "x": x, "c": angle_deg, "z": zb, "f": f},
               {"t": "feed", "x": x, "c": angle_deg, "z": za, "f": f}]
    mv.append({"t": "rapid", "x": x_out, "c": angle_deg, "z": za})
    return mv


def groove_path_moves(path, r_outer: float, depth: float, step_down: float, f: float, f_plunge: float,
                      safe: float = 2.0, title: str = "圆柱面槽") -> list[dict]:
    """圆柱面上沿展开图折线 path [(c 度, z), …] 的槽（槽宽 = 刀径，圆柱插补，ADR-0188 / 书 23 章⑤）→ 程序动作（x 直径、c、z）。
    分层往返走：奇数层从头到尾，偶数层从尾到头；最后退到外圆以外 safe"""
    pts = [(float(c), float(z)) for c, z in path]
    if len(pts) < 2 or depth <= 0 or step_down <= 0:
        raise ValueError("槽路径至少两个点，深度、每层切深要大于 0")
    layers = max(1, math.ceil(depth / step_down - 1e-9))
    x_out = 2.0 * (r_outer + safe)
    mv = [{"t": "comment", "text": f"{title}：深 {depth:g}，分 {layers} 层，{len(pts)} 个点"},
          {"t": "rapid", "x": x_out, "c": pts[0][0], "z": pts[0][1]}]
    for k in range(layers):
        x = 2.0 * (r_outer - depth * (k + 1) / layers)
        seq = pts if k % 2 == 0 else pts[::-1]
        mv.append({"t": "feed", "x": x, "c": seq[0][0], "z": seq[0][1], "f": f_plunge})
        mv += [{"t": "feed", "x": x, "c": c, "z": z, "f": f} for c, z in seq[1:]]
    end = (pts if layers % 2 == 1 else pts[::-1])[-1]
    mv.append({"t": "rapid", "x": x_out, "c": end[0], "z": end[1]})
    return mv


def helix_groove_moves(r_outer: float, depth: float, z0: float, z1: float, lead: float, c0: float, step_down: float,
                       f: float, f_plunge: float, safe: float = 2.0) -> list[dict]:
    """螺旋槽（书 23 章⑤，ADR-0188）：从 (c0, z0) 到 z1，导程 lead（mm/转，正负表示旋向：C 随 Z 往负走时增加为正）。
    展开图上是直线：c = c0 + 360·(z0 − z)/lead。圆柱插补里一段直线就是螺旋线（G7.1 下 C、Z 联动），不用再拆"""
    if lead == 0 or z0 == z1:
        raise ValueError("导程不能为 0，起止 Z 不能相同")
    c1 = c0 + 360.0 * (z0 - z1) / lead
    return groove_path_moves([(c0, z0), (c1, z1)], r_outer, depth, step_down, f, f_plunge, safe,
                             title=f"螺旋槽：导程 {lead:g}、{abs(c1 - c0) / 360:.3g} 圈")


def classify_face(area: float, xmin: float, ymin: float, xmax: float, ymax: float, tol: float = 0.01) -> dict | None:
    """端面上一个平底面（槽底 / 型腔底）的外形：按包围盒和面积认长圆槽或圆角矩形；都对不上返回 None。
    长圆：短边 w，面积 (L − w)·w + π·w²/4；圆角矩形：面积 W·H − (4 − π)·r²，r 由面积反算（0 ≤ r ≤ 短边一半）。"""
    W, H = xmax - xmin, ymax - ymin
    w, L = min(W, H), max(W, H)
    if w <= 0:
        return None
    st = (L - w) * w + math.pi * w * w / 4
    if abs(area - st) <= tol * area:
        cx, cy = (xmin + xmax) / 2, (ymin + ymax) / 2
        h = (L - w) / 2
        a, b = ((cx - h, cy), (cx + h, cy)) if W >= H else ((cx, cy - h), (cx, cy + h))
        return {"type": "slot", "a": [a[0], a[1]], "b": [b[0], b[1]], "width": w}
    r2 = (W * H - area) / (4 - math.pi)
    if r2 >= -tol * area and r2 <= (w / 2) ** 2 * (1 + tol):
        r = math.sqrt(max(r2, 0.0))
        return {"type": "pocket", "rect": [xmin, ymin, xmax, ymax], "corner_r": min(r, w / 2)}
    return None


def flat_moves(feature: dict, tool_d: float, step_down: float, f: float, f_plunge: float, stepover: float = 0.5,
               safe: float = 2.0) -> list[dict]:
    """圆柱面上的平底槽（C 轴分度 + Y 轴铣，ADR-0106 C2b）→ 程序动作（x 直径、y、z）。feature：{"type": "flat", "angle", "r_outer",
    "depth", "shape": {"type": "slot", "a", "b", "width"} 或 {"type": "pocket", "rect", "corner_r"}}；形状在槽底平面坐标里给
    （u = 切向 = 分度后的机床 Y，v = Z）。铣槽、型腔刀路的深度坐标 z（0 在外圆最高处，向下为负）换成 X = 2·(r_外 + z)。"""
    from analysis.cam import paths as P

    sh, depth, r = feature["shape"], float(feature["depth"]), float(feature["r_outer"])
    if sh["type"] == "slot":
        mv = P.mill_slot(sh["a"], sh["b"], sh["width"], depth, tool_d, step_down, f, f_plunge, safe=safe)
    elif sh["type"] == "pocket":
        mv = P.mill_pocket(sh["rect"], sh.get("corner_r", 0.0), depth, tool_d, stepover, step_down, f, f_plunge, safe=safe)
    else:
        raise ValueError(f"圆柱面平底槽只做长圆和圆角矩形：{sh['type']!r}")
    out = []
    for m in mv:
        if m.get("t") == "comment":
            out.append(dict(m))
            continue
        q = {"t": m["t"], "x": 2.0 * (r + float(m["z"])), "y": float(m["x"]), "z": float(m["y"])}
        if "f" in m:
            q["f"] = m["f"]
        out.append(q)
    return out


def b_kappa_sign(model: dict) -> float:
    """B 轴车削：机床 B 往正转时车刀主偏角是变大（+1）还是变小（−1）（M49 P1 包 K3，书 24 章①）。
    主偏角变大 ⇔ 从刀尖指向主轴的刀轴往 +Z 转（外圆刀装在 +X 或 −X 一侧都是这样）；按机床运动链正解在 B = 0、1° 比一比，
    不再假定 B 绕 −Y"""
    from analysis.cam import kinematics as K

    def back_z(b):
        q = {a["id"]: 0.0 for a in model["axes"]}
        q["B"] = float(b)
        t0, _ = K.forward(model, q, 100.0)
        t1, _ = K.forward(model, q, 101.0)
        return -(float(t1[2]) - float(t0[2]))           # 刀尖 → 主轴方向的 Z 分量
    return 1.0 if back_z(1.0) > back_z(0.0) else -1.0


def b_turn_offset(model: dict, b_deg: float, tool_length: float) -> tuple[float, float]:
    """B 轴车削（ADR-0106 C4a）：X、Z 轴在 0（其他轴也在 0、B 在 b_deg）时刀尖在哪 → (直径方向的 X 偏移, Z 偏移)。
    程序 X = 刀尖直径 − 偏移 X，Z = 刀尖 Z − 偏移 Z（直线轴只是平移）；回读反过来加上"""
    from analysis.cam import kinematics as K

    q = {a["id"]: 0.0 for a in model["axes"]}
    q["B"] = float(b_deg)
    tip, _ax = K.forward(model, q, float(tool_length))
    return 2.0 * float(tip[0]), float(tip[2])



def inclined_face_op(feature: dict, tool: dict, rpm: float, f: float, ap: float, stepover: float = 0.5, safe: float = 3.0,
                     clear: float = 30.0, title: str | None = None) -> dict:
    """B 轴车铣中心的斜面（ADR-0196）：feature = {"origin": 面上一点（工件坐标）, "b_deg", "c_deg", "rect": [u0, v0, u1, v1], "depth"}。
    面的法向 = 刀轴 w = Rz(c)·(cos b, 0, sin b)；面内坐标 u 沿 Rz(c)·(−sin b, 0, cos b)、v 沿 Rz(c)·(0, 1, 0)。
    从面往下 depth 分层（每层不超过 ap），每层在矩形里往复面铣（行距 stepover × 刀径，刀心走出矩形一个半径，四边都铣到）。
    → 车铣工序：interp = {"index": c, "b": b}，动作是分度铣的程序坐标（刀尖）"""
    b, c = math.radians(float(feature["b_deg"])), math.radians(float(feature["c_deg"]))
    w = index_axis(float(feature["c_deg"]), float(feature["b_deg"]))
    ex = (-math.sin(b) * math.cos(c), -math.sin(b) * math.sin(c), math.cos(b))
    ey = (-math.sin(c), math.cos(c), 0.0)
    o = [float(v) for v in feature["origin"]]
    u0, v0, u1, v1 = (float(x) for x in feature["rect"])
    depth = float(feature["depth"])
    d = float(tool["d"])
    if not (depth > 0 and ap > 0 and u1 > u0 and v1 > v0):
        raise ValueError("斜面的矩形、深度、每层切深要大于 0")
    th = float(feature["c_deg"])
    P = lambda u, v, h: work_to_index([o[i] + u * ex[i] + v * ey[i] + h * w[i] for i in range(3)], th)
    mv = []

    def go(t, u, v, h, ff=None):
        x, y, z = P(u, v, h)
        mv.append({"t": t, "x": x, "y": y, "z": z, **({"f": ff} if ff else {})})
    r = d / 2.0
    ua, ub = u0 - r, u1 + r
    step = max(stepover * d, 1e-3)
    vs = [v0 + k * step for k in range(math.floor((v1 - v0) / step) + 1)]
    if vs[-1] < v1 - 1e-9:
        vs.append(v1)
    n = max(1, math.ceil(depth / ap - 1e-9))
    go("rapid", ua, vs[0], safe + clear)
    for k in range(1, n + 1):
        h = -depth * k / n
        go("rapid", ua, vs[0], safe)
        go("feed", ua, vs[0], h, f / 2)
        for j, v in enumerate(vs):
            a_, b_ = (ua, ub) if j % 2 == 0 else (ub, ua)
            if j:
                go("feed", a_, v, h, f)
            go("feed", b_, v, h, f)
        go("rapid", ub if len(vs) % 2 else ua, vs[-1], safe)
    go("rapid", ub if len(vs) % 2 else ua, vs[-1], safe + clear)
    return {"tool": tool, "spindle": {"rpm": float(rpm)}, "safe": safe,
            "title": title or f"斜面 B{float(feature['b_deg']):g} C{float(feature['c_deg']):g} 深 {depth:g}",
            "interp": {"index": float(feature["c_deg"]), "b": float(feature["b_deg"])}, "moves": mv}

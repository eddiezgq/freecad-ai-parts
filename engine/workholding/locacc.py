"""元件库的位置精度 → F7 误差源（ADR-0177 第 3 条，PR ②）。纯函数，不联网、不调 LLM、不读数据库。

元件参数、端口 spec 里有名字的位置精度换成 `locjac.Source`（区间或圆盘），装到一道工序上：
- 重复定位精度（零点端口或元件本身）：面内一个圆盘，半径按写法 `repeatability_basis` 换算——radial = 值，per_axis = √2·值，
  full_range = 值/2，没写照最不利的 per_axis；另有 z 向区间、绕 z 的角度区间。整层一起动（`Setup.rigid`）。
- 孔距、槽距公差（孔系、T 形槽端口）：指任意两孔之间不超过 ± 值（半值）；每个孔 x、y 各一个区间，只动装在这个孔里的定位件
  （两孔之间最多到 2 倍，偏保守）。厂商只给相邻孔距公差时不填数，这里就是缺数据。
- 缺数：误差源照样建，半宽为 None，写明缺什么；对某条要求有影响时 F7 判 unknown（不判通过）。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence

from engine.values import nominal, text
from engine.workholding import locjac as J

BASIS_FACTOR = {"radial": 1.0, "per_axis": math.sqrt(2.0), "full_range": 0.5}
WORST_BASIS = "per_axis"


def _num(spec: Mapping, name: str) -> float | None:
    pv = spec.get(name)
    return nominal(pv) if isinstance(pv, Mapping) else None


def _txt(spec: Mapping, name: str) -> str | None:
    pv = spec.get(name)
    return text(pv) if isinstance(pv, Mapping) and isinstance(pv.get("value"), str) else None


def _src(spec: Mapping, name: str) -> str:
    pv = spec.get(name) or {}
    s = pv.get("source") or {}
    ref = s.get("doc") or s.get("url") or s.get("document") or s.get("formula") or ""
    page = f" 第 {s['page']} 页" if s.get("page") else ""
    cond = f"（{pv['condition']}）" if pv.get("condition") else ""
    return f"{ref}{page}{cond}".strip()


def repeatability_radius(spec: Mapping) -> tuple[float | None, str]:
    """重复定位精度 → 面内圆盘半径（mm）和说明。没写写法时按最不利的 per_axis。"""
    v = _num(spec, "repeatability_mm")
    if v is None:
        return None, "重复定位精度缺数据"
    basis = _txt(spec, "repeatability_basis")
    if basis not in BASIS_FACTOR:
        return v * BASIS_FACTOR[WORST_BASIS], f"写法没给，按最不利的每轴 ±（半径 = √2 × {v:g}）"
    return v * BASIS_FACTOR[basis], {"radial": f"径向（半径 = {v:g}）", "per_axis": f"每轴 ±（半径 = √2 × {v:g}）",
                                     "full_range": f"全范围（半径 = {v:g}/2）"}[basis]


def _mk(setup: J.Setup, name: str, kind: str, half: float | None, what: str, src: str, missing: str) -> J.Source:
    """出处为空的数当缺数据（不拿参数名顶替出处）。"""
    if half is not None and not src:
        half, missing = None, f"{missing or what}：没有出处"
    return J.Source(f"{setup.name}/{name}", kind, half, what, src, "" if half is not None else missing)


def add_layer_repeatability(setup: J.Setup, layer: str, spec: Mapping, center: Sequence[float],
                            axis: Sequence[float] = (0.0, 0.0, 1.0), contacts: Sequence[str] | None = None,
                            what: str = "重复定位精度") -> list[J.Source]:
    """一层（零点托盘、虎钳等）对下一层的重复定位，整层一起动：面内圆盘、法向区间、绕法向的角度区间、绕面内两轴的倾斜区间，
    多卡盘时再加卡盘间位置度（面内圆盘，半径为 Ø 值的一半）。

    axis：这层安装面的法向（单位向量）。center：转动中心，取厂商测重复定位精度时的参考点（一般是基准拉钉或托盘中心）。
    倾斜：几个拉钉（卡盘）的法向重复精度各 ±z、最大间距 s 时，倾角最大 2z/s（由已有数据按公式算，出处写公式）；
    只有一个时倾斜没有数据，判缺。spec 是零点端口的 spec（或元件 params），位置从 positions_mm 读。"""
    a = J.unit_vec(*axis)
    u = J.unit_vec(*((1.0, 0.0, 0.0) if abs(a[0]) < 0.9 else (0.0, 1.0, 0.0)))
    u = J.unit_vec(*(u[i] - sum(u[k] * a[k] for k in range(3)) * a[i] for i in range(3)))
    v = (a[1] * u[2] - a[2] * u[1], a[2] * u[0] - a[0] * u[2], a[0] * u[1] - a[1] * u[0])
    out = []
    r, note = repeatability_radius(spec)
    out.append(setup.rigid(_mk(setup, f"{layer}/面内", J.DISC, r, f"{layer}{what}，面内：{note}", _src(spec, "repeatability_mm"),
                               f"{layer} 的重复定位精度（repeatability_mm）"), [J.translation(u), J.translation(v)], contacts))
    z = _num(spec, "repeatability_z_mm")
    out.append(setup.rigid(_mk(setup, f"{layer}/法向", J.INTERVAL, z, f"{layer}{what}，法向", _src(spec, "repeatability_z_mm"),
                               f"{layer} 的法向重复定位精度（repeatability_z_mm）"), [J.translation(a)], contacts))
    ang = _num(spec, "repeatability_angle_arcmin")
    rad = None if ang is None else math.radians(ang / 60.0)
    out.append(setup.rigid(_mk(setup, f"{layer}/转角", J.INTERVAL, rad, f"{layer}{what}，绕法向（弧度）",
                               _src(spec, "repeatability_angle_arcmin"), f"{layer} 的角度重复定位精度（repeatability_angle_arcmin）"),
                           [J.rotation(a, center)], contacts))
    pos = spec.get("positions_mm") or []
    span = max((math.dist(p, q) for p in pos for q in pos), default=0.0)
    for k, axis_t in (("倾斜1", u), ("倾斜2", v)):
        if z is not None and span > 0:
            tilt, src, miss = 2 * z / span, f"按公式 2·z/s：z = {z:g}（{_src(spec, 'repeatability_z_mm')}），s = {span:g}（拉钉最大间距）", ""
        else:
            tilt, src, miss = None, "", (f"{layer} 只有一个卡盘（拉钉），倾斜重复精度没有数据" if z is not None
                                         else f"{layer} 的法向重复定位精度（repeatability_z_mm），算倾斜要用")
        out.append(setup.rigid(_mk(setup, f"{layer}/{k}", J.INTERVAL, tilt, f"{layer}{what}，绕面内轴倾斜（弧度）", src, miss),
                               [J.rotation(axis_t, center)], contacts))
    if len(pos) > 1:
        pt = _num(spec, "position_tolerance_mm")
        out.append(setup.rigid(_mk(setup, f"{layer}/卡盘位置度", J.DISC, None if pt is None else pt / 2,
                                   f"{layer} 多个卡盘之间的位置度（半径 = Ø/2）", _src(spec, "position_tolerance_mm"),
                                   f"{layer} 多个卡盘之间的位置度（position_tolerance_mm）"),
                               [J.translation(u), J.translation(v)], contacts))
    return out


def add_hole_pitch(setup: J.Setup, name: str, spec: Mapping, contacts: Sequence[str],
                   dirs: Sequence[Sequence[float]] = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0))) -> list[J.Source]:
    """孔网（或槽）里一个孔的位置偏差：沿 dirs 各一个区间 ± pitch_tolerance_mm，只动装在这个孔里的接触 contacts。"""
    t = _num(spec, "pitch_tolerance_mm")
    out = []
    for d in dirs:
        lab = _dir_label(d)
        out.append(setup.rigid(_mk(setup, f"{name}/孔距{lab}", J.INTERVAL, t, f"{name} 的孔距公差（{lab} 向）",
                                   _src(spec, "pitch_tolerance_mm"), f"{name} 所在孔网的孔距公差（pitch_tolerance_mm）"),
                               [J.translation(d)], contacts))
    return out


def add_mount_position(setup: J.Setup, name: str, mount_spec: Mapping, contacts: Sequence[str],
                       dirs: Sequence[Sequence[float]] = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0))) -> list[J.Source]:
    """外螺纹拧进孔网螺纹孔的元件（mount_kind = thread，ADR-0205 第 3 条）：面内没有定位孔，位置只靠螺纹间隙。
    间隙要按螺纹公差带（ISO 965）算，元件格式里还没有螺纹公差带，厂商目录也没给：误差源照建、半宽为 None，
    写明缺什么（F7 对受影响的要求判 unknown，不判通过）。一个螺钉压住的可调挡块（mount_kind = screw，ADR-0207）
    位置由装调找正决定，同样照建、半宽为 None。别的装法不在这里算，返回空表。"""
    mk = _txt(mount_spec, "mount_kind")
    if mk == "screw":
        # 可调挡块（ADR-0207 第 6 条）：一个螺钉压住本体、接触点是顶丝端头，位置在装调时找正后锁紧，
        # 误差取决于找正，不是目录数据：照建误差源、半宽为 None，写明原因
        return [setup.rigid(_mk(setup, f"{name}/找正{_dir_label(d)}", J.INTERVAL, None,
                                f"{name} 用一个螺钉压在孔网上、顶丝可调，接触位置由装调找正决定（{_dir_label(d)} 向）", "",
                                f"{name} 的接触位置：由装调找正决定，不是目录数据"),
                            [J.translation(d)], contacts) for d in dirs]
    if mk != "thread":
        return []
    thread = _txt(mount_spec, "thread") or "螺纹"
    return [setup.rigid(_mk(setup, f"{name}/螺纹间隙{_dir_label(d)}", J.INTERVAL, None,
                            f"{name} 外螺纹 {thread} 拧进孔网，面内只靠螺纹间隙（{_dir_label(d)} 向）", "",
                            f"{name} 的螺纹配合间隙：没有螺纹公差带（ISO 965），面内位置判不了"),
                        [J.translation(d)], contacts) for d in dirs]


def element_height(setup: J.Setup, name: str, params: Mapping, axis: Sequence[float], contacts: Sequence[str]) -> J.Source:
    """元件高度公差 → 沿安装面法向 axis 的区间（半宽取上下偏差绝对值中大的）；没给公差判缺。"""
    pv = params.get("height_mm") if isinstance(params.get("height_mm"), Mapping) else {}
    up, lo = pv.get("tol_upper"), pv.get("tol_lower")
    half = None if up is None or lo is None else max(abs(float(up)), abs(float(lo)))
    return setup.rigid(_mk(setup, f"{name}/高度", J.INTERVAL, half, f"{name} 的高度公差", _src(params, "height_mm"),
                           f"{name} 的高度公差（height_mm 的上下偏差）"), [J.translation(J.unit_vec(*axis))], contacts)


def _dir_label(d: Sequence[float]) -> str:
    """方向的名字：坐标轴方向写 x、y、z（带负号），斜的写成向量。"""
    for i, n in enumerate("xyz"):
        if abs(abs(d[i]) - 1.0) < 1e-9:
            return ("-" if d[i] < 0 else "") + n
    return "(" + ", ".join(f"{c:g}" for c in d) + ")"

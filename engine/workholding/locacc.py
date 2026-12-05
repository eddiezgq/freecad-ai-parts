"""元件库的位置精度 → F7 误差源（ADR-0177 第 3 条，PR ②）。纯函数，不联网、不调 LLM、不读数据库。

元件参数、端口 spec 里有名字的位置精度换成 `locjac.Source`（区间或圆盘），装到一道工序上：
- 重复定位精度（零点端口或元件本身）：面内一个圆盘，半径按写法 `repeatability_basis` 换算——radial = 值，per_axis = √2·值，
  full_range = 值/2，没写照最不利的 per_axis；另有 z 向区间、绕 z 的角度区间。整层一起动（`Setup.rigid`）。
- 孔距、槽距公差（孔系、T 形槽端口）：每个孔 x、y 各一个区间 ± 值（半值），只动装在这个孔里的定位件。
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
    ref = s.get("url") or s.get("document") or s.get("formula") or ""
    page = f" 第 {s['page']} 页" if s.get("page") else ""
    cond = f"（{pv['condition']}）" if pv.get("condition") else ""
    return f"{ref}{page}{cond}".strip() or name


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


def add_layer_repeatability(setup: J.Setup, layer: str, spec: Mapping, center: Sequence[float],
                            axis: Sequence[float] = (0.0, 0.0, 1.0), contacts: Sequence[str] | None = None,
                            what: str = "重复定位精度") -> list[J.Source]:
    """一层（零点托盘、虎钳等）对下一层的重复定位：面内圆盘 + 法向区间 + 绕法向的角度区间，整层一起动。
    axis 是这层安装面的法向（单位向量），center 是对接中心；面内两个方向由 axis 取正交。"""
    a = J.unit_vec(*axis)
    u = J.unit_vec(*((1.0, 0.0, 0.0) if abs(a[0]) < 0.9 else (0.0, 1.0, 0.0)))
    u = J.unit_vec(*(u[i] - sum(u[k] * a[k] for k in range(3)) * a[i] for i in range(3)))
    v = (a[1] * u[2] - a[2] * u[1], a[2] * u[0] - a[0] * u[2], a[0] * u[1] - a[1] * u[0])
    out = []
    r, note = repeatability_radius(spec)
    src = _src(spec, "repeatability_mm")
    out.append(setup.rigid(J.Source(f"{setup.name}/{layer}/面内", J.DISC, r, f"{layer}{what}，面内：{note}", src,
                                    "" if r is not None else f"{layer} 的重复定位精度（repeatability_mm）"),
                           [J.translation(u), J.translation(v)], contacts))
    z = _num(spec, "repeatability_z_mm")
    out.append(setup.rigid(J.Source(f"{setup.name}/{layer}/法向", J.INTERVAL, z, f"{layer}{what}，法向", _src(spec, "repeatability_z_mm"),
                                    "" if z is not None else f"{layer} 的法向重复定位精度（repeatability_z_mm）"),
                           [J.translation(a)], contacts))
    ang = _num(spec, "repeatability_angle_arcmin")
    rad = None if ang is None else math.radians(ang / 60.0)
    out.append(setup.rigid(J.Source(f"{setup.name}/{layer}/转角", J.INTERVAL, rad, f"{layer}{what}，绕法向（弧度）",
                                    _src(spec, "repeatability_angle_arcmin"),
                                    "" if rad is not None else f"{layer} 的角度重复定位精度（repeatability_angle_arcmin）"),
                           [J.rotation(a, center)], contacts))
    return out


def add_hole_pitch(setup: J.Setup, name: str, spec: Mapping, contacts: Sequence[str],
                   dirs: Sequence[Sequence[float]] = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0))) -> list[J.Source]:
    """孔网（或槽）里一个孔的位置偏差：沿 dirs 各一个区间 ± pitch_tolerance_mm，只动装在这个孔里的接触 contacts。"""
    t = _num(spec, "pitch_tolerance_mm")
    out = []
    for i, d in enumerate(dirs):
        out.append(setup.rigid(J.Source(f"{setup.name}/{name}/孔距{'xyz'[i]}", J.INTERVAL, t, f"{name} 的孔距公差（{'xyz'[i]} 向）",
                                        _src(spec, "pitch_tolerance_mm"),
                                        "" if t is not None else f"{name} 所在孔网的孔距公差（pitch_tolerance_mm）"),
                               [J.translation(d)], contacts))
    return out

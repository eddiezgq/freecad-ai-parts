"""压板会不会把零件压坏（ADR-0260 S23，规则表 fixture-crush）。纯函数：不联网、不起求解器。

夹得住看压板力的下限（摩擦大时），压不坏看上限（摩擦小时）；两头之间有合适的拧紧力矩才算过关。这里做四件事：
压板力的上限、几何上能不能直接过、有限元算例怎么搭、从应力得出力矩的上下限。求解在 analysis/fea/fixture_crush.py。
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Mapping, Sequence
from functools import cache
from pathlib import Path

from engine.fixture import family as F

RULES = Path(__file__).resolve().parents[2] / "schema" / "rules" / "fixture-crush.json"
TOUCH_MM = 0.2              # 压点离面的高低差多少以内算碰到
UP = 0.2                    # 接触点的反力方向和压紧方向相反的程度至少多少才承力；侧面的定位点只夹紧时不受力，不放进算例


@cache
def table() -> dict:
    return json.loads(RULES.read_text(encoding="utf-8"))


def _p(name: str) -> float:
    return float(table()["params"][name]["value"])


def press_max(setting: Mapping) -> float:
    """系列压板按记下的调法（run.straps），额定力矩、摩擦取下端时压在零件上的力：同 family.strap_force_max"""
    d = int(re.search(r"css-m(\d+)", setting["body"])[1])
    fm, _ = F.screw_preload(float(setting["torque"]), d, F.ISO261_COARSE[d], F._strap_value("strap_bolt_tension", "μmin"), (d + 2.0) / 2.0)
    b = float(setting["b"]) + F.heel_dk(int(setting["heel"])) / 2.0
    return fm * b / (float(setting["a"]) - F.LAND_MM[d] / 2.0 + b)


def forces(contacts: Sequence[Mapping], straps: Mapping) -> tuple[list[float], str | None]:
    """每个压紧点的力上限；有一个没数据就给原因"""
    out = []
    for c in contacts:
        if c["role"] == "clamp":
            s = straps.get(c.get("element"))
            if s is None:
                return [], f"{c['name']} 不是系列压板，压力上限没有数据"
            out.append(press_max(s))
    return out, None if out else "一块压板都没有"


def _dot(a, b) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def bearing(contacts: Sequence[Mapping]) -> list[Mapping]:
    """承压板力的接触点"""
    cl = [c["normal"] for c in contacts if c["role"] == "clamp"]
    return [c for c in contacts if c["role"] != "clamp" and any(-_dot(c["normal"], n) >= UP for n in cl)]


def spread(c: Mapping, s: Mapping, r: float) -> list[list[float]]:
    """压点 c 到支承 s 半路的断面上，半径 r 的一圈 8 个点"""
    n, mid = c["normal"], [(a + b) / 2 for a, b in zip(c["point_mm"], s["point_mm"], strict=True)]
    k = min(range(3), key=lambda q: abs(n[q]))
    e = [float(q == k) for q in range(3)]
    u = [n[1] * e[2] - n[2] * e[1], n[2] * e[0] - n[0] * e[2], n[0] * e[1] - n[1] * e[0]]
    m = math.hypot(*u)
    u = [q / m for q in u]
    w = [n[1] * u[2] - n[2] * u[1], n[2] * u[0] - n[0] * u[2], n[0] * u[1] - n[1] * u[0]]
    return [[mid[q] + r * (math.cos(t) * u[q] + math.sin(t) * w[q]) for q in range(3)] for t in (math.pi * i / 4 for i in range(8))]


def straight(contacts: Sequence[Mapping], press: Sequence[float], allow: float, solid: Callable[[Sequence[float], Sequence[float]], bool], inside: Callable[[Sequence[float]], bool]) -> bool:
    """每块压板下面都有支承正对着、中间一路实体，而且半路的断面摊得开压力（半径 √(力 ÷ π ÷ 许用) 的一圈也是实体；细杆、薄筋不算）。
    solid(a, b)：从 a 到 b 的线段全在零件里；inside(p)：点在零件里"""
    sup = [c for c in contacts if c["role"] == "support"]

    def ok(c, f) -> bool:
        r = math.sqrt(f / math.pi / allow)
        for s in sup:
            v = [a - b for a, b in zip(s["point_mm"], c["point_mm"], strict=True)]
            t = _dot(v, c["normal"])
            if _dot(s["normal"], c["normal"]) < -0.999 and t > 0 and math.dist(v, [t * n for n in c["normal"]]) <= _p("offset_max_mm") and solid(c["point_mm"], s["point_mm"]) and all(inside(q) for q in spread(c, s, r)):
                return True
        return False
    cl = [c for c in contacts if c["role"] == "clamp"]
    return bool(cl) and all(ok(c, f) for c, f in zip(cl, press, strict=True))


def face_near(geom: Mapping, p: Sequence[float], n: Sequence[float]) -> int | None:
    """点 p 落在零件的哪个面上（平面、外圆），n 是接触反力的方向（指向零件里面）"""
    best = None
    for i, f in enumerate(geom["faces"]):
        if f["surface"] == "plane":
            if _dot(f["normal"], n) > -0.999:
                continue
            q = f["outline"]
            d = abs(_dot([a - b for a, b in zip(p, q[0], strict=True)], f["normal"]))
            lo, hi = ([g(r[k] for r in q) for k in range(3)] for g in (min, max))
        elif f["surface"] == "cylinder" and not f.get("inner"):
            w = [a - b for a, b in zip(p, f["axis_point"], strict=True)]
            t = _dot(w, f["axis_dir"])
            r = [a - t * b for a, b in zip(w, f["axis_dir"], strict=True)]
            d = abs(math.hypot(*r) - f["radius_mm"])
            lo, hi = f.get("bbox_mm") or (None, None)
        else:
            continue
        if d > TOUCH_MM:                                    # 压点悬在面上方：没压到
            continue
        if lo is not None:
            d += max(0.0, *(a - b - 0.5 for a, b in zip(lo, p, strict=True)), *(b - a - 0.5 for a, b in zip(hi, p, strict=True)))
        if best is None or d < best[0]:
            best = (d, i)
    return best[1] if best is not None and best[0] <= _p("face_gap_mm") else None


def mesh_mm(dims: Sequence[float]) -> float:
    """粗网格的单元多大"""
    return round(min(max(math.hypot(*dims) / _p("mesh_div"), _p("mesh_min_mm")), _p("mesh_max_mm")), 2)


def study(rid: str, contacts: Sequence[Mapping], press: Sequence[float], geom: Mapping, step: str, material: str, size: float) -> tuple[dict | None, str | None]:
    """只夹紧的有限元算例（fea-study/1），或者搭不成的原因"""
    r, k = _p("contact_radius_mm"), _p("stiffness_n_per_mm")
    todo = [*((c, None) for c in bearing(contacts)), *((c, f) for c, f in zip([c for c in contacts if c["role"] == "clamp"], press, strict=True))]
    if len(todo) == len(press):
        return None, "没有承压板力的支承点"
    sup, load = [], []
    for i, (c, f) in enumerate(todo):
        n = c["normal"]
        j = c["face"] if c.get("face") is not None else face_near(geom, c["point_mm"], n)
        if j is None:
            return None, f"{c['name']} 那一点没碰到零件的平面或外圆（下面是空的，或者是别的曲面），算不了"
        b = {"body": "part", "name": f"p{i}", "faces": [geom["faces"][j]["index"] + 1], "point_mm": [float(q) for q in c["point_mm"]], "radius_mm": r}
        if f is None:
            m = math.hypot(*n)
            sup.append({**b, "type": "point_spring", "direction": [q / m for q in n], "normal_stiffness_n_per_mm": k, "tangential_stiffness_n_per_mm": k * _p("tangent_ratio")})
        else:
            load.append({**b, "type": "patch_force", "vector_n": [f * q for q in n]})
    return {"format": "fea-study/1", "name": rid, "bodies": [{"id": "part", "step_path": step, "material": material}], "supports": sup, "loads": load,
            "steps": [{"id": "clamp", "type": "static"}], "mesh": {"size_mm": size}, "time_limit_s": int(_p("time_limit_s"))}, None


def window(stress: float, allow: float, s_star: float, required: float) -> tuple[float, float]:
    """拧紧力矩占额定的几成：(下限, 上限)。应力、夹得住的倍数都和压板力成正比"""
    return round(math.ceil(required / s_star * 1e4) / 1e4, 4), round(math.floor(min(1.0, allow / stress) * 1e4) / 1e4, 4)


__all__ = ["bearing", "face_near", "forces", "mesh_mm", "press_max", "spread", "straight", "study", "table", "window"]

"""按尺寸生成结构件：连杆、U 型支架、法兰盘（ADR-0142 第 2 步）。

纯函数：只用给定的尺寸、孔组和（按执行器生成时）给定的组件，不联网、不读数据库、不调用 LLM。
生成件的每个参数都是 method: computed，source.formula 写明来历；同一输入结果相同。
尺寸不合格或对面端口缺数据时抛出 StructuralError 说明原因，不猜尺寸。

坐标（端口轴向指向本件实体，从配合面指进板里；与执行器端口面贴面时轴向相同，ADR-0142 第 6、7 节）：
- 连杆：原点在两孔组连线中点的底面，x 沿连杆；end_a 在 (−L/2, 0, 0)，end_b 在 (L/2, 0, 0)，轴向 +z；
  end_b 在对面时在 (L/2, 0, t)，轴向 −z。孔组角度从 +x 量起
- U 型支架：原点在底板底面中心，z 朝上；侧板内面在 x = ±内距/2；side_a 在 (内距/2, 0, h) 轴向 +x，
  side_b 在 (−内距/2, 0, h) 轴向 −x，base 在 (0, 0, 0) 轴向 +z。侧板孔组角度从 +z 量起；底面 pitch_x 沿 x
- 法兰盘：原点在 face_a 面中心；face_a 轴向 +z，face_b 在 (0, 0, t) 轴向 −z。孔组角度从 +x 量起
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, replace

from engine import rules
from engine.adapters import EDGE_MM, HOLE_GAP_MM, _thread_d, _thread_for_hole
from engine.values import nominal, text

VENDOR = "freecad-ai-parts (generated)"
NOTE = "按尺寸生成的设计件（ADR-0142 第 2 步），须加工；加工前按图纸复核尺寸与孔位"
DENSITY_KG_M3 = {"aluminum_alloy": 2700.0, "steel": 7850.0}   # 与转接件（ADR-0041）相同
MATERIAL_TEXT = {"aluminum_alloy": "铝合金", "steel": "钢"}
KINDS = ("link", "u_bracket", "flange_plate")
KIND_TEXT = {"link": "连杆", "u_bracket": "U 型支架", "flange_plate": "法兰盘"}
MARGIN_MM = 1.0   # 切孔体两头多出的长度，避免共面布尔残片；不计入体积


class StructuralError(ValueError):
    """生成不了结构件；消息说明原因。"""


# ---------------------------------------------------------------- 孔组

@dataclass(frozen=True)
class Holes:
    """一组孔。circle：分度圆上均布；rect：矩形四角（pitch_x × pitch_y）。

    kind 为 through（通孔，给 diameter_mm）或 threaded（螺纹孔，给 thread）。"""

    pattern: str
    count: int
    kind: str
    diameter_mm: float | None = None
    thread: str | None = None
    pcd_mm: float | None = None
    offset_deg: float = 0.0
    pitch_x_mm: float | None = None
    pitch_y_mm: float | None = None
    source: str = "人给的孔组"
    center_d: float | None = None          # 中心通孔直径（让开对面凸台，ADR-0142 第 7 节）；None 不开
    center_source: str = ""

    @property
    def hole_d(self) -> float:
        """开孔直径：通孔为孔径，螺纹孔按公称直径"""
        return float(self.diameter_mm) if self.kind == "through" else _thread_d(self.thread or "")

    def centers(self) -> list[tuple[float, float]]:
        """孔心在孔组平面里的坐标 (u, v)；circle 的角度从 u 轴量起"""
        if self.pattern == "circle":
            r = self.pcd_mm / 2
            return [(r * math.cos(math.radians(self.offset_deg + 360 * i / self.count)),
                     r * math.sin(math.radians(self.offset_deg + 360 * i / self.count))) for i in range(self.count)]
        hx, hy = self.pitch_x_mm / 2, self.pitch_y_mm / 2
        return [(-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy)]

    def circles(self) -> list[tuple[float, float, float]]:
        """孔组平面里要开的每个圆 (u, v, 直径)，含中心孔"""
        out = [(u, v, self.hole_d) for u, v in self.centers()]
        return out + ([(0.0, 0.0, float(self.center_d))] if self.center_d else [])


def _check_holes(h: Holes, what: str) -> None:
    if h.kind not in ("through", "threaded"):
        raise StructuralError(f"{what}：孔的形式只能是通孔或螺纹孔")
    if h.kind == "through" and not (h.diameter_mm and h.diameter_mm > 0):
        raise StructuralError(f"{what}：通孔要给孔径")
    if h.kind == "threaded" and (not h.thread or h.thread.split("x")[0] not in rules.iso273_medium()):
        raise StructuralError(f"{what}：螺纹 {h.thread} 不在 ISO 273 表中")
    if h.pattern == "circle":
        if not (h.pcd_mm and h.pcd_mm > 0) or h.count < 1:
            raise StructuralError(f"{what}：分度圆、孔数要为正")
        if h.count > 1 and h.pcd_mm * math.sin(math.pi / h.count) < h.hole_d + HOLE_GAP_MM:
            raise StructuralError(f"{what}：分度圆 {h.pcd_mm:g} mm 上放不下 {h.count} 个 Ø{h.hole_d:g} 的孔")
    elif h.pattern == "rect":
        if h.count != 4 or not (h.pitch_x_mm and h.pitch_x_mm > 0 and h.pitch_y_mm and h.pitch_y_mm > 0):
            raise StructuralError(f"{what}：矩形孔位要 4 个孔、两向孔距为正")
    else:
        raise StructuralError(f"{what}：孔位形式只能是分度圆或矩形")
    if h.center_d is not None:
        if not h.center_d > 0:
            raise StructuralError(f"{what}：中心孔径要为正")
        near = min(math.hypot(u, v) for u, v in h.centers()) - h.hole_d / 2 - h.center_d / 2
        if near < HOLE_GAP_MM - 1e-9:
            raise StructuralError(f"{what}：中心孔 Ø{h.center_d:g} 离螺栓孔不到 {HOLE_GAP_MM:g} mm，开不下")


def circle(pcd_mm: float, count: int, *, diameter_mm: float | None = None, thread: str | None = None,
           offset_deg: float = 0.0) -> Holes:
    """分度圆孔组：给 diameter_mm 是通孔，给 thread 是螺纹孔"""
    kind = "threaded" if thread else "through"
    return Holes("circle", int(count), kind, diameter_mm, thread, float(pcd_mm), float(offset_deg))


def rect(pitch_x_mm: float, pitch_y_mm: float, *, diameter_mm: float | None = None,
         thread: str | None = None) -> Holes:
    kind = "threaded" if thread else "through"
    return Holes("rect", 4, kind, diameter_mm, thread, pitch_x_mm=float(pitch_x_mm), pitch_y_mm=float(pitch_y_mm))


def protrusion(owner: Mapping, port: Mapping) -> tuple[float, str] | None:
    """owner 的包络里与 port 同轴、伸出法兰面的圆柱：(最大直径, 哪一段)；没有时 None。
    只认轴向 ±z、原点在 z 轴上的端口（包络沿 z 轴，ADR-0032），别的方向不判。"""
    f = port.get("frame") or {}
    o, a = f.get("origin_mm"), f.get("axis")
    if not o or not a or abs(o[0]) > 1e-6 or abs(o[1]) > 1e-6 or abs(a[0]) > 1e-9 or abs(a[1]) > 1e-9:
        return None
    sign, z0 = (1.0 if a[2] > 0 else -1.0), float(o[2])
    best = None
    for part in (owner.get("envelope") or {}).get("parts", []):
        if part.get("shape") != "cylinder":
            continue
        d, length, z = nominal(part.get("diameter_mm")), nominal(part.get("length_mm")), part.get("z_start_mm")
        if d is None or length is None or not isinstance(z, (int, float)):
            continue
        beyond = (z + length - z0) if sign > 0 else (z0 - z)
        if beyond > 1e-6 and (best is None or d > best[0]):
            best = (float(d), str(part.get("label") or "圆柱"))
    return best


def mating(port: Mapping, label: str = "对面端口", owner: Mapping | None = None) -> Holes:
    """与对面端口（法兰或安装面）对接的孔组：对面螺纹孔 → 本件开 ISO 273 中等系列间隙孔；
    对面通孔 → 本件攻能穿过的最大螺纹（与转接板同一规则，ADR-0041）。缺数据时报错，不猜。
    给了对面零件 owner 时，它的包络在法兰面外有同轴凸出的圆柱，本件开中心孔让开（直径 + 1 mm，ADR-0142 第 7 节）。"""
    h = _mating(port, label)
    boss = protrusion(owner, port) if owner is not None and port.get("type") == "mechanical.flange" else None
    if boss is None:
        return h
    d, what = boss
    return replace(h, center_d=d + 1.0,
                   center_source=f"= {label}外凸出的 {what} Ø{d:g} + 1 mm 间隙（ADR-0142 第 7 节）")


def _mating(port: Mapping, label: str) -> Holes:
    spec = port.get("spec", {})
    if port.get("configurable"):
        raise StructuralError(f"{label}是按配套件定制的接口，孔组没有定，不能照抄")
    ptype = port.get("type")
    n = nominal(spec.get("hole_count"))
    if ptype == "mechanical.flange":
        pcd, kind = nominal(spec.get("pcd_mm")), text(spec.get("hole_kind"))
        if kind is None and spec.get("thread"):
            kind = "threaded"
        if pcd is None or n is None or kind is None:
            raise StructuralError(f"{label}缺少分度圆、孔数或孔的形式")
        base = {"pattern": "circle", "pcd_mm": float(pcd), "offset_deg": nominal(spec.get("hole_angle_offset_deg")) or 0.0}
    elif ptype == "mechanical.mount_face":
        pat = text(spec.get("pattern"))
        px, py = nominal(spec.get("pitch_x_mm")), nominal(spec.get("pitch_y_mm"))
        if pat != "rect" or n != 4 or px is None or py is None:
            raise StructuralError(f"{label}不是 4 孔矩形孔位，或缺孔距")
        kind = "threaded" if spec.get("thread") else ("through" if spec.get("hole_diameter_mm") else None)
        if kind is None:
            raise StructuralError(f"{label}缺少孔径或螺纹")
        base = {"pattern": "rect", "pitch_x_mm": float(px), "pitch_y_mm": float(py)}
    else:
        raise StructuralError(f"{label}（{ptype}）不是法兰或安装面，不能照它开孔")
    if kind == "threaded":
        thread = text(spec.get("thread"))
        need = rules.iso273_medium().get((thread or "").split("x")[0])
        if need is None:
            raise StructuralError(f"{label}螺纹 {thread} 不在 ISO 273 表中")
        return Holes(count=int(n), kind="through", diameter_mm=need,
                     source=f"{label}为 {thread} 螺纹孔，开 ISO 273 中等系列间隙孔 Ø{need:g}", **base)
    hole = nominal(spec.get("hole_diameter_mm"))
    if hole is None:
        raise StructuralError(f"{label}是通孔但缺少孔径")
    thread = _thread_for_hole(hole)
    if thread is None:
        raise StructuralError(f"{label}通孔 Ø{hole:g} 太小，ISO 273 表中没有合适的螺纹")
    return Holes(count=int(n), kind="threaded", thread=thread,
                 source=f"{label}为 Ø{hole:g} 通孔，攻 ISO 273 中等系列间隙孔 ≤ Ø{hole:g} 的最大螺纹 {thread}", **base)


# ---------------------------------------------------------------- 输出格式

def _pv(value, formula: str) -> dict:
    return {"value": value, "source": {"formula": formula}, "method": "computed", "confidence": 1.0,
            "reviewed": False}


def _r(x: float) -> float:
    return round(float(x), 6)


def _fmt(x: float) -> str:
    return f"{x:g}"


def _hole_spec(h: Holes) -> dict:
    spec: dict = {"hole_count": _pv(h.count, h.source)}
    if h.pattern == "circle":
        spec["pcd_mm"] = _pv(h.pcd_mm, h.source)
        spec["hole_angle_offset_deg"] = _pv(h.offset_deg, h.source)
    else:
        spec["pattern"] = _pv("rect", h.source)
        spec["pitch_x_mm"] = _pv(h.pitch_x_mm, h.source)
        spec["pitch_y_mm"] = _pv(h.pitch_y_mm, h.source)
    if h.pattern == "circle":
        spec["hole_kind"] = _pv(h.kind, h.source)
    if h.kind == "through":
        spec["hole_diameter_mm"] = _pv(h.diameter_mm, h.source)
    else:
        spec["thread"] = _pv(h.thread, h.source)
    if h.center_d and h.pattern == "circle":                    # 只有法兰端口有这个字段
        spec["center_hole_diameter_mm"] = _pv(_r(h.center_d), h.center_source or "人给的中心孔径")
    return spec


def _port(pid: str, holes: Holes, origin, axis, motion: str) -> dict:
    ptype = "mechanical.flange" if holes.pattern == "circle" else "mechanical.mount_face"
    return {"id": pid, "type": ptype, "dir": "bidir", "motion": motion,
            "frame": {"origin_mm": [_r(c) for c in origin], "axis": [float(c) for c in axis]},
            "spec": _hole_spec(holes)}


def holes_of(port: Mapping) -> Holes:
    """从生成件自己的端口读回孔组（造实体、算体积用）"""
    s = port["spec"]
    v = {k: (p.get("value") if isinstance(p, Mapping) else p) for k, p in s.items()}
    thread = v.get("thread")
    kind = v.get("hole_kind") or ("threaded" if thread else "through")
    if port["type"] == "mechanical.flange":
        return Holes("circle", int(v["hole_count"]), kind, v.get("hole_diameter_mm"), thread, float(v["pcd_mm"]),
                     float(v.get("hole_angle_offset_deg") or 0.0), center_d=v.get("center_hole_diameter_mm"))
    return Holes("rect", 4, kind, v.get("hole_diameter_mm"), thread, pitch_x_mm=float(v["pitch_x_mm"]),
                 pitch_y_mm=float(v["pitch_y_mm"]))


def _positive(**dims: float) -> None:
    names = {"length_mm": "孔心距", "width_mm": "宽", "thickness_mm": "厚", "inner_width_mm": "内距",
             "height_mm": "孔心高", "diameter_mm": "直径"}
    bad = [names[k] for k, v in dims.items() if not (isinstance(v, (int, float)) and v > 0)]
    if bad:
        raise StructuralError(f"尺寸要为正：{'、'.join(bad)}")


def _material(material: str) -> None:
    if material not in DENSITY_KG_M3:
        raise StructuralError(f"材料只能是 {'、'.join(MATERIAL_TEXT.values())}")


def _model(prefix: str, dims: list[float], ports: list[dict], material: str) -> str:
    digest = hashlib.sha1(json.dumps([p["spec"] for p in ports] + [p["frame"] for p in ports] + [material],
                                     sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:6]
    return f"{prefix}-{'x'.join(_fmt(d) for d in dims)}-{digest}"


def _component(kind: str, model: str, params: dict, ports: list[dict], envelope: list[dict], material: str) -> dict:
    comp = {
        "id": f"structural.fap-generated.{model.lower()}",
        "category": "structural", "vendor": VENDOR, "model": model, "status": "active", "license": "open",
        "params": {"structural_kind": _pv(kind, f"人选的种类：{KIND_TEXT[kind]}"),
                   "material": _pv(material, f"人选的材料：{MATERIAL_TEXT[material]}"), **params},
        "ports": ports,
        "envelope": {"parts": envelope},
        "note": NOTE,
    }
    vol = volume_mm3(comp)
    comp["params"]["mass_kg"] = _pv(round(DENSITY_KG_M3[material] * vol * 1e-9, 5),
                                    f"{MATERIAL_TEXT[material]} {DENSITY_KG_M3[material]:g} kg/m³ × 体积 {vol:.0f} mm³"
                                    "（板减孔，螺纹孔按公称直径）")
    return comp


# ---------------------------------------------------------------- 板上孔的检查

def _inside_rect(h: Holes, center: tuple[float, float], lo: tuple[float, float], hi: tuple[float, float],
                 what: str) -> None:
    for u, v, d in h.circles():
        r = d / 2 + EDGE_MM
        x, y = center[0] + u, center[1] + v
        if x - r < lo[0] - 1e-9 or x + r > hi[0] + 1e-9 or y - r < lo[1] - 1e-9 or y + r > hi[1] + 1e-9:
            raise StructuralError(f"{what} 的孔离板边不到 {EDGE_MM:g} mm：板太窄或孔组太大")


def _apart(a: Holes, ca, b: Holes, cb, what: str, shared_center: bool = False) -> None:
    """两组孔不相交；shared_center：两组的中心孔是同一个通孔（法兰盘），不互比"""
    for i, (u, v, da) in enumerate(a.circles()):
        for j, (s, t, db) in enumerate(b.circles()):
            if shared_center and i == len(a.circles()) - 1 and j == len(b.circles()) - 1 and a.center_d and b.center_d:
                continue
            if math.dist((ca[0] + u, ca[1] + v), (cb[0] + s, cb[1] + t)) < (da + db) / 2 + HOLE_GAP_MM - 1e-9:
                raise StructuralError(f"{what}两组孔相距太近（净距要 ≥ {HOLE_GAP_MM:g} mm）")


# ---------------------------------------------------------------- 三种件

def link(length_mm: float, width_mm: float, thickness_mm: float, end_a: Holes, end_b: Holes, *,
         end_b_opposite: bool = False, material: str = "aluminum_alloy",
         motion: tuple[str, str] = ("rotating", "stationary")) -> dict:
    """连杆：长条板，两端孔组中心距 length_mm；两端各伸出半个板宽"""
    _positive(length_mm=length_mm, width_mm=width_mm, thickness_mm=thickness_mm)
    _material(material)
    for h, w in ((end_a, "end_a"), (end_b, "end_b")):
        _check_holes(h, f"连杆 {w}")
    L, w, t = float(length_mm), float(width_mm), float(thickness_mm)
    lo, hi = (-L / 2 - w / 2, -w / 2), (L / 2 + w / 2, w / 2)
    _inside_rect(end_a, (-L / 2, 0), lo, hi, "连杆 end_a")
    _inside_rect(end_b, (L / 2, 0), lo, hi, "连杆 end_b")
    _apart(end_a, (-L / 2, 0), end_b, (L / 2, 0), "连杆")
    ports = [_port("end_a", end_a, (-L / 2, 0, 0), (0, 0, 1), motion[0]),
             _port("end_b", end_b, (L / 2, 0, t if end_b_opposite else 0), (0, 0, -1 if end_b_opposite else 1),
                   motion[1])]
    params = {"length_mm": _pv(L, "人给的两端孔组中心距"), "width_mm": _pv(w, "人给的板宽"),
              "thickness_mm": _pv(t, "人给的板厚")}
    env = [{"shape": "box", "z_start_mm": 0, "length_mm": _pv(t, "= 板厚"),
            "width_mm": _pv(_r(L + w), "= 孔心距 + 板宽（两端各伸出半个板宽）"), "height_mm": _pv(w, "= 板宽"),
            "label": "plate"}]
    return _component("link", _model("LK", [L, w, t], ports, material), params, ports, env, material)


def u_bracket(inner_width_mm: float, height_mm: float, width_mm: float, thickness_mm: float,
              side_a: Holes, side_b: Holes, base: Holes, *, material: str = "aluminum_alloy",
              motion: tuple[str, str, str] = ("rotating", "rotating", "stationary"),
              source: str = "人给的") -> dict:
    """U 型支架：底板 + 两侧板；侧板高到孔心以上半个板宽"""
    _positive(inner_width_mm=inner_width_mm, height_mm=height_mm, width_mm=width_mm, thickness_mm=thickness_mm)
    _material(material)
    for h, n in ((side_a, "side_a"), (side_b, "side_b"), (base, "base")):
        _check_holes(h, f"U 型支架 {n}")
    s, h, w, t = float(inner_width_mm), float(height_mm), float(width_mm), float(thickness_mm)
    top = h + w / 2
    # 侧板平面坐标 (y, z)：孔组角度从 +z 量起，所以 (u, v) = (z, y)
    for holes, n in ((side_a, "side_a"), (side_b, "side_b")):
        _inside_rect(holes, (h, 0), (t, -w / 2), (top, w / 2), f"U 型支架 {n}（侧板，孔不能碰底板）")
    _inside_rect(base, (0, 0), (-s / 2, -w / 2), (s / 2, w / 2), "U 型支架 base（底板两侧板之间）")
    ports = [_port("side_a", side_a, (s / 2, 0, h), (1, 0, 0), motion[0]),
             _port("side_b", side_b, (-s / 2, 0, h), (-1, 0, 0), motion[1]),
             _port("base", base, (0, 0, 0), (0, 0, 1), motion[2])]
    params = {"inner_width_mm": _pv(s, f"{source}两侧板内距"), "height_mm": _pv(h, "人给的底面到侧板孔心高"),
              "width_mm": _pv(w, "人给的板宽"), "thickness_mm": _pv(t, "人给的板厚")}
    env = [{"shape": "box", "z_start_mm": 0, "length_mm": _pv(_r(top), "= 孔心高 + 半个板宽"),
            "width_mm": _pv(_r(s + 2 * t), "= 内距 + 2 × 板厚"), "height_mm": _pv(w, "= 板宽"), "label": "bracket"}]
    return _component("u_bracket", _model("UB", [s, h, w, t], ports, material), params, ports, env, material)


def coaxial_flanges(actuator: Mapping) -> tuple[dict, dict, float]:
    """执行器上同轴、反向的两个法兰（输出与惰轮）及两法兰面距离；没有时报错"""
    fl = [p for p in actuator.get("ports", []) if p.get("type") == "mechanical.flange" and "frame" in p]
    for i, a in enumerate(fl):
        for b in fl[i + 1:]:
            oa, ob = a["frame"]["origin_mm"], b["frame"]["origin_mm"]
            xa, xb = a["frame"]["axis"], b["frame"]["axis"]
            d = [ob[k] - oa[k] for k in range(3)]
            dist = math.sqrt(sum(c * c for c in d))
            if dist <= 0 or sum(xa[k] * xb[k] for k in range(3)) > -0.999999:
                continue
            if abs(abs(sum(d[k] * xa[k] for k in range(3))) - dist) > 1e-6:      # 两法兰心不在同一轴线上
                continue
            out_first = a.get("dir") == "out" or b.get("dir") != "out"
            return (a, b, dist) if out_first else (b, a, dist)
    raise StructuralError(f"{actuator.get('model', actuator.get('id'))} 没有同轴、反向的两个法兰（输出与惰轮），"
                          "不能按它生成 U 型支架；请给内距和两侧孔组")


def u_bracket_for(actuator: Mapping, height_mm: float, width_mm: float, thickness_mm: float, base: Holes, *,
                  material: str = "aluminum_alloy") -> dict:
    """按执行器生成 U 型支架：内距 = 输出与惰轮法兰面距离，两侧孔组照抄这两个法兰"""
    a, b, dist = coaxial_flanges(actuator)
    name = actuator.get("model", actuator.get("id"))
    return u_bracket(dist, height_mm, width_mm, thickness_mm, mating(a, f"{name} {a['id']}", actuator),
                     mating(b, f"{name} {b['id']}", actuator), base, material=material,
                     source=f"= {name} {a['id']} 与 {b['id']} 的法兰面距离；")


def flange_plate(diameter_mm: float, thickness_mm: float, face_a: Holes, face_b: Holes, *,
                 material: str = "aluminum_alloy", motion: tuple[str, str] = ("rotating", "rotating")) -> dict:
    """法兰盘：圆盘，两面各一组孔（都是穿透的）"""
    _positive(diameter_mm=diameter_mm, thickness_mm=thickness_mm)
    _material(material)
    D, t = float(diameter_mm), float(thickness_mm)
    # 两面的中心孔是同一个通孔：取大的那个，两面都按它核对（ADR-0142 第 7 节）
    shared = max((h for h in (face_a, face_b) if h.center_d), key=lambda h: h.center_d, default=None)
    if shared is not None:
        face_a, face_b = (replace(h, center_d=shared.center_d, center_source=shared.center_source)
                          for h in (face_a, face_b))
    for h, n in ((face_a, "face_a"), (face_b, "face_b")):
        _check_holes(h, f"法兰盘 {n}")
        if any(math.hypot(u, v) + d / 2 + EDGE_MM > D / 2 + 1e-9 for u, v, d in h.circles()):
            raise StructuralError(f"法兰盘 {n} 的孔离外圆不到 {EDGE_MM:g} mm：直径太小或孔组太大")
    _apart(face_a, (0, 0), face_b, (0, 0), "法兰盘", shared_center=True)
    ports = [_port("face_a", face_a, (0, 0, 0), (0, 0, 1), motion[0]),
             _port("face_b", face_b, (0, 0, t), (0, 0, -1), motion[1])]
    params = {"diameter_mm": _pv(D, "人给的外径"), "thickness_mm": _pv(t, "人给的板厚")}
    env = [{"shape": "cylinder", "z_start_mm": 0, "length_mm": _pv(t, "= 板厚"), "diameter_mm": _pv(D, "= 外径"),
            "label": "plate"}]
    return _component("flange_plate", _model("FP", [D, t], ports, material), params, ports, env, material)


# ---------------------------------------------------------------- 实体描述

def _p(comp: Mapping, name: str) -> float:
    return float(comp["params"][name]["value"])


def _hole_cuts(port: Mapping, thickness: float, center: bool = True) -> list[dict]:
    """端口孔组的切除圆柱：从端口面外 MARGIN 起，沿轴向（指向本件实体）穿过板厚（length 记板厚，外加 2 × MARGIN 只在造实体时用）"""
    h = holes_of(port)
    o, a = port["frame"]["origin_mm"], port["frame"]["axis"]
    # 孔组平面里的 (u, v) 方向：轴向 ±z 时 u = +x、v = +y；轴向 ±x 时 u = +z、v = +y
    if abs(a[2]) > 0.5:
        U, V = (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)
    else:
        U, V = (0.0, 0.0, 1.0), (0.0, 1.0, 0.0)
    cuts = []
    for u, v, d in (h.circles() if center else [(u, v, h.hole_d) for u, v in h.centers()]):
        c = [o[k] + u * U[k] + v * V[k] for k in range(3)]
        cuts.append({"shape": "cylinder", "radius_mm": d / 2, "length_mm": thickness,
                     "base_mm": [_r(c[k] - a[k] * MARGIN_MM) for k in range(3)], "dir": [float(x) for x in a],
                     "port": port["id"]})
    return cuts


def solid(comp: Mapping) -> dict:
    """造实体用的描述：{"add": [长方体…或圆柱], "cut": [孔圆柱…]}；长方体给最小角与三向尺寸。
    只依赖组件自己的参数与端口，存进文档后照样能重造。"""
    kind = comp["params"]["structural_kind"]["value"]
    ports = {p["id"]: p for p in comp["ports"]}
    t = _p(comp, "thickness_mm")
    if kind == "link":
        L, w = _p(comp, "length_mm"), _p(comp, "width_mm")
        add = [{"shape": "box", "min_mm": [_r(-L / 2 - w / 2), _r(-w / 2), 0.0], "size_mm": [_r(L + w), w, t]}]
        cut = _hole_cuts(ports["end_a"], t) + _hole_cuts(ports["end_b"], t)
    elif kind == "u_bracket":
        s, h, w = _p(comp, "inner_width_mm"), _p(comp, "height_mm"), _p(comp, "width_mm")
        top = h + w / 2
        add = [{"shape": "box", "min_mm": [_r(-s / 2 - t), _r(-w / 2), 0.0], "size_mm": [_r(s + 2 * t), w, t]},
               {"shape": "box", "min_mm": [_r(s / 2), _r(-w / 2), t], "size_mm": [t, w, _r(top - t)]},
               {"shape": "box", "min_mm": [_r(-s / 2 - t), _r(-w / 2), t], "size_mm": [t, w, _r(top - t)]}]
        cut = _hole_cuts(ports["side_a"], t) + _hole_cuts(ports["side_b"], t) + _hole_cuts(ports["base"], t)
    elif kind == "flange_plate":
        D = _p(comp, "diameter_mm")
        add = [{"shape": "cylinder", "radius_mm": D / 2, "length_mm": t, "base_mm": [0.0, 0.0, 0.0],
                "dir": [0.0, 0.0, 1.0]}]
        cut = _hole_cuts(ports["face_a"], t, center=False) + _hole_cuts(ports["face_b"], t, center=False)
        cd = [float(p["spec"]["center_hole_diameter_mm"]["value"]) for p in comp["ports"]
              if "center_hole_diameter_mm" in p.get("spec", {})]
        if cd:                                           # 两面共用的中心通孔，只切一次
            cut.append({"shape": "cylinder", "radius_mm": max(cd) / 2, "length_mm": t,
                        "base_mm": [0.0, 0.0, -MARGIN_MM], "dir": [0.0, 0.0, 1.0], "port": "center"})
    else:
        raise StructuralError(f"不认识的结构件种类 {kind}")
    return {"add": add, "cut": cut}


def volume_mm3(comp: Mapping) -> float:
    """体积：各块相加（互不重叠），减去孔（每个孔正好穿过一块板厚，互不相交——生成时已核对）"""
    d = solid(comp)
    v = 0.0
    for a in d["add"]:
        v += math.prod(a["size_mm"]) if a["shape"] == "box" else math.pi * a["radius_mm"] ** 2 * a["length_mm"]
    for c in d["cut"]:
        v -= math.pi * c["radius_mm"] ** 2 * c["length_mm"]
    return v

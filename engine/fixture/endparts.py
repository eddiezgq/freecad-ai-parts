"""端面加圆柱的模板用的三族自研元件（ADR-0260 S18，规则表 fixture-families）：竖放 V 形块、带凸台的定位盘、定高支承柱。
都装在按零件开孔的底板上。元件原点在底面中心。确定性，纯函数。"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from engine.fixture import elements as E
from engine.fixture import family as F
from engine.fixture.family import Made, _ceil5, _design, _given, _r1
from engine.rules import _table

UPRIGHT, DISC, POST, SIDE, FOOT = "v_block_upright", "locating_disc_step", "rest_post", "side_post", "press_foot"
POST_H_MIN_MM, POST_H_MAX_D = 10.0, 4.0         # rest_post R1
NEST, NEST_T_MM, NEST_PIN_MM, NEST_EDGE_MM = "nest_plate", 12.0, 8.0, 16.0        # nest_plate R1、R2
SIDE_H_MAX_D, SIDE_OVER_MM = 4.0, 5.0           # side_post R1：最高几倍外径、柱顶高出接触点多少
FOOT_L_MAX_D = 5.0                              # press_foot R1
SPIGOT_OVER_MM = 50.0                           # pin_seat_round R1
SPIGOT_MAX_MM, SPIGOT_FRAC = 8.0, 0.67          # locating_disc_step R1


KIT: dict | None = None         # 只准用常备件时的系列高度（规则表 fixture-kit，ADR-0260 S29）：{"side", "rest", "raise", "over"}；None 是按需要的高度做


@contextlib.contextmanager
def kit_only():
    """这一段里侧定位柱、定高支承柱只许用系列高度，没有合适的就放不下"""
    global KIT
    p = _table("fixture-kit")["params"]
    was, KIT = KIT, {"side": p["side_post_heights_mm"]["value"], "rest": p["rest_post_heights_mm"]["value"], "raise": p["raise_heights_mm"]["value"], "over": p["post_over_min_mm"]["value"]}
    try:
        yield
    finally:
        KIT = was


GRID: float | None = None        # 孔位尽量落在多大的格上（ADR-0260 S31）；None 是不管
STRICT = False                   # 真：孔必须全落在格上，差一个都不要（标准孔系底板，ADR-0260 S33）
ONLY: tuple = ()                 # 支承、压点只许落在这几个盒子里（零件坐标，加上去的工艺耳），每只都要压住，同上；空的是不限
SYSTEM: float | None = None      # 只用这种螺纹孔的底板（12、16），同上；None 是从小到大都试


@contextlib.contextmanager
def on_grid():
    """这一段里，支承、压点、侧定位柱、压板螺柱的孔尽量落在同一张格上"""
    global GRID
    was, GRID = GRID, float(_table("fixture-kit")["params"]["hole_grid_mm"]["value"])
    try:
        yield
    finally:
        GRID = was


@contextlib.contextmanager
def grid_plate(pitch: float, thread_d: float, only: Sequence = ()):
    """这一段里只用标准孔系底板：孔距 pitch 的方格，螺纹孔 M thread_d，孔必须全落在格上；支承、压点只许落在 only 这几个盒子里（ADR-0260 S33）"""
    global GRID, STRICT, SYSTEM, ONLY
    was, (GRID, STRICT, SYSTEM, ONLY) = (GRID, STRICT, SYSTEM, ONLY), (float(pitch), True, float(thread_d), tuple(only))
    try:
        yield
    finally:
        GRID, STRICT, SYSTEM, ONLY = was


QUICK: float | None = None       # 挑摆法时，碰到一个工况连要求的这么多分之几都不到，就早点放弃（ADR-0260 S31）；None 是都算到底


@contextlib.contextmanager
def quick(share: float = 0.5):
    """这一段里挑摆法，碰到一个工况的倍数不到要求的 share 就换下一种，不算到底。过关的那种照样算全。
    share 不取 1：差一点的摆法后面加大夹紧力还能过关（ADR-0260 S5 第十一步），放弃早了会丢掉"""
    global QUICK
    was, QUICK = QUICK, float(share)
    try:
        yield
    finally:
        QUICK = was


def off_grid(p: Sequence[float], phase: Sequence[float]) -> bool:
    """这个孔不在格点上。phase：格子的一个点"""
    return any(abs((p[k] - phase[k]) / GRID - round((p[k] - phase[k]) / GRID)) * GRID > 1e-3 for k in (0, 1))


def raised(h: float) -> float:
    """支承至少要这么高时取多高：平时进到 5 的倍数；只用常备件时取系列里够高的最矮一档，没有就照原样（后面做不出来）"""
    return _ceil5(h) if KIT is None else next((float(q) for q in KIT["rest"] if q >= h - 1e-9), _ceil5(h))


def raises(own: Sequence[float]) -> tuple[float, ...]:
    """零件要垫高时用哪几档"""
    return tuple(own) if KIT is None else tuple(KIT["raise"])


def series_post(contact_mm: float, top_mm: float | None) -> float | None:
    """系列里合用的侧定位柱多高：先要高出接触点 5 mm（side_post R1）；被零件上沿卡住时用不超过上沿的最高一档，至少高出 over"""
    hs = [float(h) for h in KIT["side"] if top_mm is None or h <= max(contact_mm + KIT["over"], top_mm) + 1e-9]
    good = [h for h in hs if h >= contact_mm + SIDE_OVER_MM - 1e-9]
    if good:
        return min(good)
    return max((h for h in hs if h >= contact_mm + KIT["over"] - 1e-9), default=None) if top_mm is not None else None


def touch(zs: Sequence[float], top_mm: float | None, want: float) -> float:
    """zs：侧面上碰得到的几个高度。柱碰在多高：平时就是 want；只用常备件、want 处没有合用的柱时，挪到最近的、有合用柱的那个高度"""
    if KIT is None or series_post(want, top_mm) is not None:
        return want
    return min((z for z in zs if series_post(z, top_mm) is not None), key=lambda z: (abs(z - want), z), default=want)


def _comp(fid: str, model: str, kind: str, layer: str, params: dict, port: dict | None, size, text: str, adr: str = "S18") -> Made:
    key = json.dumps({"port": port["spec"]["positions_mm"] if port else None, "text": text, **{k: v["value"] for k, v in sorted(params.items())}}, sort_keys=True, ensure_ascii=False)
    model = f"{model}-{hashlib.sha256(key.encode('utf-8')).hexdigest()[:8]}"
    p = {"element_kind": _given(kind, f"{fid}：种类 {kind}（种类功能表基本行）"), "layer": _given(layer, "按种类定（ADR-0177 第 2 条）"), **params}
    comp = {"id": f"fixture_element.fap-design.{model.lower()}", "category": "fixture_element", "vendor": F.VENDOR, "model": model, "status": "design",
            "license": "open", "params": p, "ports": [port] if port else [], "envelope": E._envelope(*size),
            "note": f"问渠自研设计件（ADR-0260 {adr}，族 {fid}），未经实物验证：{text}"}
    return Made(comp, f"按族 {fid} 生成 {model}：{text}")


def _mount(fid: str, rid: str, th: str, kind: str, how: str, pos: Sequence) -> dict:
    x0, y0 = pos[0]
    return {"id": "mount", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary",
            "frame": {"origin_mm": [_r1(x0), _r1(y0), 0.0], "axis": [0.0, 0.0, -1.0]},
            "spec": {"role": _given("mount", "底面压在底板顶面上"), "mount_kind": _given(kind, f"{fid} {rid}：{how}"),
                     "thread": _given(th, f"{fid}：照底板孔的螺纹"), "positions_mm": [[_r1(x - x0), _r1(y - y0)] for x, y in pos]}}


@dataclass(frozen=True)
class Upright:
    h: float                                    # V 口半宽 = 槽深
    e: float                                    # 槽底后面的实体
    W: float
    L: float
    H: float
    d: int
    ys: float                                   # 两颗螺钉离中线

    def apex(self) -> float:
        """理论尖点的元件 x（元件 +x 指向零件）"""
        return self.L / 2 - self.h

    def solids(self, n: int = 6) -> list[tuple[tuple, tuple]]:
        """实体的外包：后面一整块，V 口两侧各切 n 片（按每片里最宽处算，只会偏大）"""
        out = [((-self.L / 2, -self.W / 2, 0.0), (self.apex(), self.W / 2, self.H))]
        for k in range(n):
            a, b = self.h * k / n, self.h * (k + 1) / n
            for s in (1, -1):
                y0, y1 = sorted((s * a, s * self.W / 2))
                out.append(((self.apex() + a, y0, 0.0), (self.apex() + b, y1, self.H)))
        return out


def v_upright(d_mm: float, z_face: float, span: float, plate: Mapping) -> tuple[Made, Upright | None]:
    """竖放 V 形块：外圆直径 d_mm，零件端面离底板 z_face，接触段长 span（端面以上 5 mm 起）"""
    fid = UPRIGHT
    _pl, th, d = F._plate_thread(plate)
    if d is None or d not in F.SHCS_HEAD_MM:
        return Made(None, f"底板螺纹 {th} 没有螺钉头尺寸，竖放 V 形块生成不了"), None
    if not F.is_drilled(plate):
        return Made(None, "竖放 V 形块只装按零件开孔的底板"), None
    if not (d_mm > 0 and z_face >= 0 and span > 0):
        return Made(None, f"外圆 Ø{d_mm:g}、端面高 {z_face:g}、接触段 {span:g} 不合理，竖放 V 形块生成不了"), None
    dcb = F.SHCS_HEAD_MM[d][0] + 2.0
    h = _ceil5(d_mm / (2 * math.sqrt(2)) + 5.0)                                  # R2
    W, e = max(2 * h + 10.0, _ceil5(dcb + 5.0 + 4.0 * d)), _ceil5(dcb + 10.0)    # R2、R3
    H = _ceil5(z_face + 5.0 + span)                                              # R4
    ls = F.screw_length(d, d + F.ENGAGE_BASE * d)
    ys = W / 2 - 2.0 * d
    if ls is None or ys < dcb / 2 + 2.5:
        return Made(None, f"外圆 Ø{d_mm:g} 太小，两颗 M{d} 螺钉排不开（R3），竖放 V 形块生成不了"), None
    u = Upright(h, e, W, h + e, H, d, ys)
    xs = -u.L / 2 + e / 2
    text = (f"钢块长 {u.L:g} × 宽 {W:g} × 高 {H:g} mm，竖直 90° V 槽，V 口宽 {2 * h:g}、深 {h:g}；接触外圆 Ø{d_mm:g}，外圆轴线离 V 槽底 {d_mm / math.sqrt(2):.2f}；"
            f"槽底后面留 {e:g}，两颗 M{d}×{ls:g} 内六角螺钉（ISO 4762 8.8 级）相距 {2 * ys:g}，沉孔径 {dcb:g} 从顶面开到离底面 {d}，通孔 {d + 1:g}；V 面接触应力、螺钉受力没有核")
    ps = {"material": _design("steel", fid, "R5"), "thread": _given(th, f"{fid}：照底板孔的螺纹"), "v_angle_deg": _design(90.0, fid, "R1"),
          "v_width_mm": _design(2 * h, fid, "R2"), "width_mm": _design(W, fid, "R2"), "length_mm": _design(u.L, fid, "R3"), "height_mm": _design(H, fid, "R4")}
    return _comp(fid, f"VU-M{d}-D{d_mm:g}-{u.L:g}x{W:g}x{H:g}", "v_block", "contact", ps,
                 _mount(fid, "R3", th, "screw", "两颗内六角螺钉从顶面沉孔拧进底板", [(xs, -ys), (xs, ys)]), (u.L, W, H), text), u


@dataclass(frozen=True)
class StepDisc:
    od: float
    h1: float                                   # 凸台顶面离底板
    spigot: float                               # 止口高出凸台
    dia: float
    screws: tuple[tuple[float, float], ...]


def step_disc(bore_mm: float, bore_len: float, face_od: float, pads: Sequence[float], ring_mm: tuple[float, float], plate: Mapping) -> tuple[Made, StepDisc | None]:
    """带凸台的定位盘：孔径、孔壁长、端面外径；pads：三个凸台的角度；ring_mm：凸台中心圆半径、环带宽"""
    fid = DISC
    _pl, th, d = F._plate_thread(plate)
    if d is None or d not in F.SHCS_HEAD_MM:
        return Made(None, f"底板螺纹 {th} 没有螺钉头尺寸，定位盘生成不了"), None
    if not F.is_drilled(plate):
        return Made(None, "定位盘只装按零件开孔的底板"), None
    dk, kh = F.SHCS_HEAD_MM[d]
    dcb, h1 = dk + 2.0, _ceil5(kh + 0.5 + 0.5 * d)                               # R1
    sp = min(SPIGOT_MAX_MM, SPIGOT_FRAC * bore_len)
    rs = bore_mm / 2 - dcb / 2 - 5.0                                             # R2
    if rs < dcb:
        return Made(None, f"孔 Ø{bore_mm:g} 太小，三颗 M{d} 螺钉放不进止口（R2），改用定心销"), None
    od = _ceil5(face_od + 4.0)
    t = h1 + sp - (kh + 0.5)                                                     # 螺钉头下的厚度
    ls = F.screw_length(d, t + F.ENGAGE_BASE * d)
    if ls is None:
        return Made(None, f"M{d} 螺钉没有合用的长度，定位盘生成不了"), None
    mid = (pads[0] + pads[1]) / 2
    scr = tuple((rs * math.cos(math.radians(mid + q)), rs * math.sin(math.radians(mid + q))) for q in (0.0, 120.0, 240.0))
    text = (f"钢盘外径 {od:g}；止口 Ø{bore_mm:g}（配合出图时定），高出凸台 {sp:.3g}；三个凸台顶面离底面 {h1:g}，中心在半径 {ring_mm[0]:g} 上、宽 {ring_mm[1]:g}，"
            f"角度 {'、'.join(f'{q:g}°' for q in pads)}，其余一圈低 2 mm；三颗 M{d}×{ls:g} 内六角螺钉（ISO 4762 8.8 级）在半径 {rs:g} 上 120° 均分，头沉进盘面；盘的位置装配时找正；螺钉受力没有核")
    ps = {"material": _design("steel", fid, "R3"), "thread": _given(th, f"{fid}：照底板孔的螺纹"), "length_mm": _design(od, fid, "R2"),
          "width_mm": _design(od, fid, "R2"), "height_mm": _design(round(h1 + sp, 3), fid, "R1")}
    return _comp(fid, f"LD-M{d}-D{bore_mm:g}-OD{od:g}x{h1 + sp:.4g}", "locating_disc", "contact", ps,
                 _mount(fid, "R2", th, "screw", "三颗内六角螺钉从止口里的沉孔拧进底板", scr), (od, od, h1 + sp), text), StepDisc(od, h1, sp, bore_mm, scr)


def rest_post(height_mm: float, plate: Mapping, slim: bool = False) -> Made:
    """定高支承柱。slim：几根挨得近、留不出扳手的地方时用小一档的外径"""
    fid = POST
    _pl, th, d = F._plate_thread(plate)
    if d is None:
        return Made(None, f"底板螺纹 {th} 认不出，支承柱生成不了")
    D, H = _ceil5(2.0 * d) - (5.0 if slim else 0.0), round(float(height_mm), 3)
    if D < 1.75 * d:
        return Made(None, f"支承柱外径小到 {D:g}，不到 1.75d（R1）")
    if KIT is not None and H not in KIT["rest"]:
        return Made(None, f"常备的支承柱没有高 {H:g} mm 的一档")
    if not (POST_H_MIN_MM - 1e-9 <= H <= POST_H_MAX_D * D + 1e-9):
        return Made(None, f"支承柱高 {H:g} 要在 {POST_H_MIN_MM:g}–{POST_H_MAX_D * D:g} 之间（R1）")
    text = f"圆柱 Ø{D:g} × 高 {H:g} mm，顶面磨平淬硬，下端 M{d} 外螺纹旋合不小于 {d}，侧面两个扁；压力、失稳没有核"
    ps = {"material": _design("steel", fid, "R2"), "thread": _given(th, f"{fid}：照底板孔的螺纹"), "height_mm": _design(H, fid, "R1"),
          "contact_shape": _design("flat", fid, "R1"), "contact_diameter_mm": _design(D, fid, "R1"), "length_mm": _design(D, fid, "R1"), "width_mm": _design(D, fid, "R1")}
    return _comp(fid, f"RP-M{d}-D{D:g}x{H:g}", "rest_pad", "contact", ps, _mount(fid, "R1", th, "thread", "下端外螺纹拧进底板", [(0.0, 0.0)]), (D, D, H), text)


def side_post(contact_mm: float, plate: Mapping, top_mm: float | None = None) -> tuple[Made, float, float]:
    """侧定位柱：零件侧面靠在柱的外圆上，接触点离底板 contact_mm，侧面上沿离底板 top_mm（柱不高出它，给压板让路）。返回 (元件, 外径, 高)"""
    fid = SIDE
    pl, th, d = F._plate_thread(plate)
    bore = F.A.nominal(pl.port["spec"].get("locating_bore_diameter_mm"))
    if d is None or not bore or not F.is_drilled(plate):
        return Made(None, "侧定位柱只装按零件开孔、孔口有定位孔的底板"), 0.0, 0.0
    D, H = _ceil5(2.0 * d), _ceil5(contact_mm + SIDE_OVER_MM)                                    # R1
    if top_mm is not None and H > top_mm:
        H = round(max(contact_mm + 1.0, top_mm), 2)
    if KIT is not None:
        fit = series_post(contact_mm, top_mm)
        if fit is None:
            return Made(None, f"常备的侧定位柱没有合适的高度：要高过 {contact_mm:g}" + (f"、不超过 {top_mm:g}" if top_mm is not None else "") + " mm"), 0.0, 0.0
        H = fit
    if not POST_H_MIN_MM <= H <= SIDE_H_MAX_D * D + 1e-9:
        return Made(None, f"侧定位柱高 {H:g} 要在 {POST_H_MIN_MM:g}–{SIDE_H_MAX_D * D:g} 之间（R1）"), 0.0, 0.0
    text = f"圆柱 Ø{D:g} × 高 {H:g} mm，外圆磨光淬硬，下端定位段 Ø{bore:g} 插底板孔口的定位孔，再往下 M{d} 螺纹拧紧，顶面开内六角；零件侧面靠在外圆上；受推力时的弯曲没有核"
    ps = {"material": _design("steel", fid, "R2"), "thread": _given(th, f"{fid}：照底板孔的螺纹"), "height_mm": _design(H, fid, "R1"),
          "length_mm": _design(D, fid, "R1"), "width_mm": _design(D, fid, "R1")}
    port = _mount(fid, "R1", th, "locating_screw", "定位段插孔口定位孔，下端螺纹拧紧", [(0.0, 0.0)])
    port["spec"]["locating_bore_diameter_mm"] = _design(float(bore), fid, "R1")
    return _comp(fid, f"SP-M{d}-D{D:g}x{H:g}", "stop", "contact", ps, port, (D, D, H), text, "S24"), D, H


def nest_plate(size, pins: Sequence[tuple[float, float]], pin_top: float, plate: Mapping) -> tuple[Made, list[tuple[float, float]]]:
    """托板带三销：窄薄的小件整面放在托板上，外形靠三个压入的圆柱销。size：板长宽；pins：销心（板中心起算）；pin_top：销顶离底板。返回 (元件, 螺钉位置)"""
    fid = NEST
    _pl, th, d = F._plate_thread(plate)
    if d is None or d not in F.SHCS_HEAD_MM or not F.is_drilled(plate):
        return Made(None, "托板只装按零件开孔的底板"), []
    dk, kh = F.SHCS_HEAD_MM[d]
    ls = F.screw_length(d, NEST_T_MM - kh - 0.5 + F.ENGAGE_BASE * d)
    e = _ceil5(dk / 2 + 1.0 + 2.0)                                                               # R1
    L, W = size
    scr = [(sx * (L / 2 - e), sy * (W / 2 - e)) for sx in (-1, 1) for sy in (-1, 1)]
    if NEST_T_MM - kh - 0.5 < 3.0 or ls is None or min(L, W) < 2 * e + 2 * d:
        return Made(None, f"M{d} 螺钉头沉不进 {NEST_T_MM:g} mm 厚的托板（R1），或者板太窄"), []
    if any(math.dist(p, q) < (NEST_PIN_MM + dk + 1.0) / 2 + 2.0 for p in pins for q in scr):
        return Made(None, "托板的销和装板螺钉挤在一起"), []
    text = (f"钢板长 {L:g} × 宽 {W:g} × 厚 {NEST_T_MM:g} mm，顶面磨平托住整个零件底面；三个 Ø{NEST_PIN_MM:g} 圆柱销压入，中心在 {'、'.join(f'({x:.2f}, {y:.2f})' for x, y in pins)}（板中心起算），"
            f"高出顶面 {pin_top - NEST_T_MM:g}；四角四颗 M{d}×{ls:g} 内六角螺钉，头沉进板里；销的弯曲没有核")
    ps = {"material": _design("steel", fid, "R3"), "thread": _given(th, f"{fid}：照底板孔的螺纹"), "length_mm": _design(L, fid, "R1"), "width_mm": _design(W, fid, "R1"), "height_mm": _design(pin_top, fid, "R2")}
    return _comp(fid, f"NP-M{d}-{L:g}x{W:g}x{NEST_T_MM:g}", "locating_plate", "contact", ps, _mount(fid, "R1", th, "screw", "四颗内六角螺钉从顶面沉孔拧进底板", scr), (L, W, pin_top), text, "S24"), scr


def form_seat(size, height: float, shape: str, screws: Sequence[tuple[float, float]], plate: Mapping) -> Made:
    """仿形座：size 座的长宽，height 座顶离底板，shape 形状的指纹（窝照零件铣，编号跟着形状走），screws 装底板的螺钉（座的外包中心起算）"""
    fid = "form_seat"
    _pl, th, d = F._plate_thread(plate)
    if d is None or d not in F.SHCS_HEAD_MM or not F.is_drilled(plate):
        return Made(None, "仿形座只装按零件开孔的底板")
    L, W = (round(x, 2) for x in size)
    text = (f"钢座外包长 {L:g} × 宽 {W:g} × 高 {height:g} mm，窝照零件的下表面铣（形状 {shape}），零件垂直落进去；{len(screws)} 颗 M{d} 内六角螺钉，头沉进座里；"
            "窝和零件四周的间隙出图时定；壁厚按悬臂核过")
    ps = {"material": _design("steel", fid, "R3"), "thread": _given(th, f"{fid}：照底板孔的螺纹"), "length_mm": _design(L, fid, "R1"), "width_mm": _design(W, fid, "R1"), "height_mm": _design(height, fid, "R2")}
    return _comp(fid, f"FS-M{d}-{L:g}x{W:g}x{height:g}", "locating_plate", "contact", ps, _mount(fid, "R1", th, "screw", "内六角螺钉从座里的沉孔拧进底板", screws), (L, W, height), text, "S36")


def press_foot(length_mm: float, plate: Mapping) -> tuple[Made, float]:
    """加长压脚：拧在压板鼻端下面，从围墙上面伸到槽底、台阶上去压。返回 (元件, 外径)"""
    fid = FOOT
    _pl, th, d = F._plate_thread(plate)
    if d is None:
        return Made(None, f"底板螺纹 {th} 认不出，加长压脚生成不了"), 0.0
    D, L = _ceil5(1.5 * d), round(float(length_mm), 3)                                           # R1
    if not 10.0 <= L <= FOOT_L_MAX_D * D + 1e-9:
        return Made(None, f"加长压脚长 {L:g} 要在 10–{FOOT_L_MAX_D * D:g} 之间（R1）"), 0.0
    text = f"圆柱 Ø{D:g} × 长 {L:g} mm，下端平、倒角，上端螺钉固定在压板鼻端（压板鼻端配钻一个孔）；只受压，偏心和侧向力没有核"
    ps = {"material": _design("steel", fid, "R2"), "height_mm": _design(L, fid, "R1"), "length_mm": _design(D, fid, "R1"), "width_mm": _design(D, fid, "R1")}
    port = {"id": "mount", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary", "frame": {"origin_mm": [0.0, 0.0, L], "axis": [0.0, 0.0, 1.0]},
            "spec": {"role": _given("mount", "顶面贴压板鼻端"), "mount_kind": _given("screw", f"{fid} R1：一颗螺钉从压板上面拧进来"), "thread": _given(th, f"{fid}：照压板的螺纹"), "positions_mm": [[0.0, 0.0]]}}
    return _comp(fid, f"PF-M{d}-D{D:g}x{L:g}", "spacer", "contact", ps, port, (D, D, L), text, "S24"), D


@dataclass(frozen=True)
class HalfSeat:
    L: float
    W: float
    H: float
    tf: float                                   # 凸缘厚
    ridge_half: float
    half: float                                 # 两颗螺钉离轴线


HALF, SADDLE = "half_seat", "press_saddle"
SEAT_UNDER_MM, SADDLE_COS = 0.5, 0.5            # half_seat R2：座顶比轴线低多少；press_saddle R1：包 60°


def seat_flange(d: int) -> float:
    """half_seat R4：两侧凸缘多厚（同 v_block_side_flange R3）"""
    return _ceil5(max(F.SHCS_HEAD_MM[d][1] + 0.5 + 0.5 * d, 10.0))


def seat_dims(d_mm: float, plate: Mapping, length_d: float) -> tuple[float, float, float, float, float] | str:
    """half_seat R3、R4：(长, 总宽, 凸缘厚, 中间半宽, 螺钉离轴线)，凸缘同 v_block_side_flange R3"""
    d = F._plate_thread(plate)[2]
    if d is None or d not in F.SHCS_HEAD_MM or not F.is_drilled(plate):
        return "半圆座只装按零件开孔的底板"
    dcb = F.SHCS_HEAD_MM[d][0] + 2.0
    half = math.ceil(d_mm + d + dcb - 1e-9) / 2.0
    return _ceil5(length_d * d), _ceil5(2 * half + dcb + 10.0), seat_flange(d), (d_mm + d) / 2.0, half


def seat_axis_min(d_mm: float, plate: Mapping, floor_mm: float) -> float:
    """half_seat R2：轴线离底板最低多高"""
    got = seat_dims(d_mm, plate, 4.0)
    return (0.0 if isinstance(got, str) else max(got[2], floor_mm)) + d_mm / 2.0


def half_seat(d_mm: float, z_axis: float, gap_mm: float, plate: Mapping, length_d: float = 4.0) -> tuple[Made, HalfSeat | None]:
    """半圆座：托直径 d_mm 的外圆，轴线离底板 z_axis"""
    fid, got = HALF, seat_dims(d_mm, plate, length_d)
    if isinstance(got, str):
        return Made(None, got), None
    (L, W, tf, rh, half), th = got, F._plate_thread(plate)[1]
    d, H = F._plate_thread(plate)[2], round(z_axis - SEAT_UNDER_MM, 3)
    if z_axis - d_mm / 2.0 < tf - 1e-9:
        return Made(None, f"轴线高 {z_axis:g}，托 Ø{d_mm:g} 的半圆座槽底不到凸缘厚 {tf:g}（R2），生成不了"), None
    if H > 2.5 * L:
        return Made(None, f"托 Ø{d_mm:g} 的半圆座高 {H:.4g}、长只有 {L:g}，又高又窄立不稳，生成不了"), None
    text = (f"半圆槽 Ø{d_mm + gap_mm:.4g}（按轴的实际尺寸加 {gap_mm:g} mm 配镗，两块座装在底板上一次镗准同轴），轴线离底面 {z_axis:.4g} mm，中间宽 {2 * rh:g}；"
            f"两侧凸缘厚 {tf:g}，两颗 M{d} 内六角螺钉横跨轴线、相距 {2 * half:g}；承载没有出处，不算")
    ps = {"material": _design("steel", fid, "R5"), "thread": _given(th, f"{fid}：照底板孔的螺纹"),
          "height_mm": _design(H, fid, "R2"), "length_mm": _design(L, fid, "R3"), "width_mm": _design(W, fid, "R4")}
    return _comp(fid, f"HS-M{d}-D{d_mm:g}-{L:g}x{W:g}x{H:g}", "v_block", "contact", ps,
                 _mount(fid, "R4", th, "screw", "两颗内六角螺钉从两侧凸缘的沉孔拧进底板", [(0.0, -half), (0.0, half)]), (L, W, H), text, "S26"), HalfSeat(L, W, H, tf, rh, half)


def press_saddle(d_mm: float, length_mm: float, over_mm: float, gap_mm: float, plate: Mapping) -> tuple[Made, float]:
    """压瓦：返回 (元件, 宽)"""
    fid = SADDLE
    _pl, th, d = F._plate_thread(plate)
    if d is None:
        return Made(None, f"底板螺纹 {th} 认不出，压瓦生成不了"), 0.0
    W, H, L = _ceil5(d_mm + 10.0), round(over_mm + d_mm / 2.0 * (1 - SADDLE_COS), 3), round(length_mm, 3)
    text = f"长 {L:g} × 宽 {W:g} × 高 {H:g} mm，下面半圆弧 Ø{d_mm + gap_mm:.4g}（按轴的实际尺寸加 {gap_mm:g} mm 配镗）包住轴顶两边各 60°，平顶比轴顶高 {over_mm:g}；小螺钉松挂在压板鼻端下面"
    ps = {"material": _design("steel", fid, "R3"), "height_mm": _design(H, fid, "R1"), "length_mm": _design(L, fid, "R2"), "width_mm": _design(W, fid, "R1")}
    port = {"id": "mount", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary", "frame": {"origin_mm": [0.0, 0.0, H], "axis": [0.0, 0.0, 1.0]},
            "spec": {"role": _given("mount", "顶面贴压板鼻端"), "mount_kind": _given("screw", f"{fid} R3：一颗小螺钉松挂"), "thread": _given(th, f"{fid}：照压板的螺纹"), "positions_mm": [[0.0, 0.0]]}}
    return _comp(fid, f"SD-M{d}-D{d_mm:g}-{L:g}x{W:g}x{H:g}", "spacer", "contact", ps, port, (L, W, H), text, "S26"), W


def parallel_pair(h_mm: float, length_mm: float, width_mm: float) -> Made:
    """平行垫铁一条（两条一对，一起磨）"""
    fid = "parallel_pair"
    ps = {"material": _design("steel", fid, "R3"), "height_mm": _design(h_mm, fid, "R1"), "length_mm": _design(length_mm, fid, "R2"), "width_mm": _design(width_mm, fid, "R2")}
    c = _comp(fid, f"PP-{length_mm:g}x{width_mm:g}x{h_mm:g}", "spacer", "contact", ps, None, (length_mm, width_mm, h_mm), f"长 {length_mm:g} × 厚 {width_mm:g} × 高 {h_mm:g} mm，淬硬，两条一起磨到同一高度", "S26")
    return c


def _soft_jaw(fid: str, model: str, size, text: str) -> Made:
    L, W, H = (round(x, 3) for x in size)
    ps = {"material": _design("steel", fid, "R4"), "height_mm": _design(H, fid, "R1"), "length_mm": _design(L, fid, "R2"), "width_mm": _design(W, fid, "R3")}
    return _comp(fid, model, "multi_clamp_block", "contact", ps, None, (L, W, H), text, "S27")


def soft_jaw_chuck(d_mm: float, inner: bool, h_mm: float, length_mm: float, width_mm: float, step_mm: float, ledge_mm: float, tip_mm: float | None = None, pie: bool = False) -> Made:
    """三爪卡盘的软爪一个（三个一副，一起加工）。step_mm：台阶离卡盘面多高；tip_mm：头比整宽窄的是尖头爪；pie：扇形爪"""
    thin = tip_mm is not None and tip_mm < width_mm
    more = ("-P" if pie else "") + (f"-T{tip_mm:g}" if thin else "") + (f"-L{ledge_mm:g}" if ledge_mm != 5 else "")          # 原来的爪编号不变
    return _soft_jaw("soft_jaw_chuck", f"SJC-{'I' if inner else 'O'}{d_mm:.5g}-{length_mm:g}x{width_mm:g}x{h_mm:.4g}{more}", (length_mm, width_mm, h_mm),
                     (f"尖头爪，头宽 {tip_mm:g} mm，两侧按 120° 削尖；" if thin else "扇形爪，三块几乎包满一圈；" if pie else "") + f"爪面{'车成外圆' if inner else '镗成内圆'} Ø{d_mm:.5g}，台阶离卡盘面 {step_mm:g} mm、宽 {ledge_mm:g} mm 托端面；三个装在卡盘上一次加工")


def collet_kit(d_mm: float, deep_mm: float, rest_r: float) -> Made:
    """弹簧夹头和里面的挡块（ADR-0260 S39）：夹头是目录件，按直径挑；挡块按插进去的深度做"""
    return _soft_jaw("collet_kit", f"CLH-O{d_mm:.5g}-D{deep_mm:.4g}", (2 * rest_r, 2 * rest_r, 10.0),
                     f"光面夹头选 Ø{round(2 * d_mm) / 2:g} 一档（每 0.5 mm 一档，零件 Ø{d_mm:.5g}）；挡块自制：顶面离夹头端面 {deep_mm:.4g} mm，外径比零件小 1 mm")


def mandrel_kit(d_mm: float, thick_mm: float, out_mm: float) -> Made:
    """胀套和挡环（ADR-0260 S39）：胀套是目录件，按孔径挑；挡环按零件做"""
    return _soft_jaw("mandrel_kit", f"MDK-I{d_mm:.5g}-{out_mm:g}x{thick_mm:.4g}", (out_mm, out_mm, thick_mm),
                     f"胀套按孔 Ø{d_mm:.5g} 选；挡环自制：外径 {out_mm:g}、厚 {thick_mm:.4g} mm，上面磨平，螺钉拧在心轴的挡环安装面上")


def soft_jaw_vise(size, text: str) -> Made:
    """平口钳的软钳口一块（两块一副）"""
    return _soft_jaw("soft_jaw_vise", f"SJV-{size[0]:g}x{size[1]:g}x{size[2]:.4g}", size, text)


def rest_choices(pool: Mapping, plate: Mapping) -> list[tuple[float, float, str]]:
    """能拧进这块底板的目录平面支承钉 [(高, 工作面直径, id)]，矮的在前"""
    th = F._plate_thread(plate)[1]
    return sorted(F.heel_pads(pool, th))


def pin_seat(kind: str, pin_mm: float, into_mm: float, base_mm: float, plate: Mapping) -> tuple[Made, float]:
    """销座：kind round | diamond；销径、伸进零件孔多深、零件底面离底板多高。返回 (元件, 座外径)"""
    fid, cn = f"pin_seat_{kind}", {"round": "圆柱", "diamond": "菱形"}[kind]
    pl, th, d = F._plate_thread(plate)
    bore = F.A.nominal(pl.port["spec"].get("locating_bore_diameter_mm"))
    if d is None or not bore:
        return Made(None, "底板孔口没有定位孔，销座生成不了"), 0.0
    if not F.is_drilled(plate):
        return Made(None, "销座只装按零件开孔的底板"), 0.0
    one = pin_mm > SPIGOT_OVER_MM                                                                # R1：大孔的销和座做成一件，座比销细，给支承让地方
    D, H = float(math.floor(pin_mm - 2.0)) if one else _ceil5(max(2.0 * d, pin_mm + 10.0)), round(base_mm - 1.0, 3)      # R1
    if H < POST_H_MIN_MM - 1.0 - 1e-9:
        return Made(None, f"零件底面离底板只有 {base_mm:g} mm，销座放不下"), 0.0
    text = (f"定心轴头：座 Ø{D:g} × 高 {H:g} mm，上面 Ø{pin_mm:g} 的圆柱（配合出图时定）和座车成一件，伸进零件孔 {into_mm:.3g} mm；下端定位段 Ø{bore:g} 插底板孔口的定位孔，"
            f"再往下 M{d} 螺纹拧紧，侧面两个扁；轴头的剪切、弯曲没有核" if one else f"座 Ø{D:g} × 高 {H:g} mm，下端定位段 Ø{bore:g} 插底板孔口的定位孔，再往下 M{d} 螺纹拧紧，侧面两个扁；{cn}销 Ø{pin_mm:g}（配合出图时定）单独做，"
            f"插在座顶面的孔里，伸进零件孔 {into_mm:.3g} mm，侧面顶丝锁住" + ("，锁紧前先让削边对着两孔连线" if kind == "diamond" else "") + "；销的剪切、弯曲没有核")
    ps = {"material": _design("steel", fid, "R2"), "thread": _given(th, f"{fid}：照底板孔的螺纹"), "pin_diameter_mm": _given(round(pin_mm, 4), f"{fid}：照零件的孔"),
          "height_mm": _given(round(H + 1.0 + into_mm, 3), f"{fid}：照零件底面的高度和伸进量"),
          "length_mm": _design(D, fid, "R1"), "width_mm": _design(D, fid, "R1")}
    port = _mount(fid, "R1", th, "locating_screw", "定位段插孔口定位孔，下端螺纹拧紧", [(0.0, 0.0)])
    port["spec"]["locating_bore_diameter_mm"] = _design(float(bore), fid, "R1")
    return _comp(fid, f"PS-M{d}-{'C' if kind == 'round' else 'R'}{pin_mm:.4g}-OD{D:g}x{H:g}", f"locating_pin_{kind}", "contact", ps,
                 port, (D, D, H + 1.0 + into_mm), text, "S21"), D


@dataclass(frozen=True)
class Clasp:
    L: float
    W: float
    H: float                                    # 下半座的高
    tf: float
    ridge_half: float                           # 中间（带两根螺柱）的半宽
    half: float                                 # 装底板的两颗螺钉离轴线
    stud: float                                 # 螺柱离轴线
    cap: float                                  # 上盖在轴顶以上多厚
    d: int                                      # 螺柱的螺纹


def clasp_dims(d_mm: float, plate: Mapping, length_mm: float, allow_mpa: float, d: int) -> Clasp | str:
    """clasp R1–R3：两半抱紧座的尺寸，不含高。d：螺柱的螺纹，和底板的无关"""
    dp = F._plate_thread(plate)[2]
    if dp is None or dp not in F.SHCS_HEAD_MM or not F.is_drilled(plate):
        return "两半抱紧座只装按零件开孔的底板"
    stud = _ceil5(d_mm + d + 2 * max(3.0, 0.25 * d)) / 2.0                                       # R1：螺柱孔和圆槽之间留的壁
    rh, dcb = stud + d, F.SHCS_HEAD_MM[dp][0] + 2.0
    half = math.ceil(2 * rh + dcb) / 2.0                                                          # R1
    top = F.screw_preload(F.strap_torque(d, d + 2.0)[0], d, F.ISO261_COARSE[d], F._strap_value("strap_bolt_tension", "μmin"), (d + 2.0) / 2.0)[0]
    t = math.sqrt(6 * top * max(stud - d_mm / 4, 0.0) / (length_mm * allow_mpa))                  # R2：两头螺柱拉、中间圆弧顶着的梁
    return Clasp(length_mm, _ceil5(2 * half + dcb + 10.0), 0.0, seat_flange(dp), rh, half, stud, _ceil5(max(t, d)), d)


def clasp(d_mm: float, z_axis: float, gap_mm: float, split_mm: float, plate: Mapping, u: Clasp) -> tuple[Made, Made]:
    """两半抱紧座：(下半座, 上盖)，抱住直径 d_mm 的外圆，轴线离底板 z_axis"""
    fid, th, dp, d = "clasp", F._plate_thread(plate)[1], F._plate_thread(plate)[2], u.d
    H, hc = round(z_axis - split_mm, 3), round(d_mm / 2 - split_mm + u.cap, 3)
    if z_axis - d_mm / 2.0 < u.tf - 1e-9:
        bad = Made(None, f"轴线高 {z_axis:g}，抱 Ø{d_mm:g} 的下半座槽底不到凸缘厚 {u.tf:g}（R2），生成不了")
        return bad, bad
    if H > 2.5 * u.L:
        bad = Made(None, f"抱 Ø{d_mm:g} 的下半座高 {H:.4g}、长只有 {u.L:g}，又高又窄立不稳，生成不了")
        return bad, bad
    bore = f"圆槽 Ø{d_mm + gap_mm:.4g}（按轴的实际尺寸加 {gap_mm:g} mm，两半中间垫 {2 * split_mm:g} mm、拧在一起，两副装在底板上一次镗准同轴）"
    low = (f"下半座：{bore}，轴线离底面 {z_axis:.4g} mm，中间宽 {2 * u.ridge_half:g}，两根 M{d} 螺柱拧在两边、离轴线 {u.stud:g}；"
           f"两侧凸缘厚 {u.tf:g}，两颗 M{dp} 内六角螺钉相距 {2 * u.half:g} 装在底板上；承载没有核")
    cap = f"上盖：{bore}，长 {u.L:g} × 宽 {2 * u.ridge_half:g}，轴顶以上厚 {u.cap:g}，两个 Ø{d + 2} 孔套在螺柱上，螺母拉紧；盖的弯曲按两头拉、中间顶的梁核过"
    size = lambda h, w: {"material": _design("steel", fid, "R3"), "thread": _given(th, f"{fid}：照底板孔的螺纹"), "height_mm": _design(h, fid, "R2"), "length_mm": _design(u.L, fid, "R3"), "width_mm": _design(w, fid, "R1")}
    port = {"id": "mount", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary", "frame": {"origin_mm": [0.0, 0.0, 0.0], "axis": [0.0, 0.0, -1.0]},
            "spec": {"role": _given("mount", "套在下半座的螺柱上"), "mount_kind": _given("screw", f"{fid} R1：两根螺柱、螺母"), "thread": _given(f"M{d}", f"{fid} R1：照螺柱"), "positions_mm": [[0.0, -u.stud], [0.0, u.stud]]}}
    return (_comp(fid, f"CB-M{dp}-S{d}-D{d_mm:g}-{u.L:g}x{u.W:g}x{H:g}", "v_block", "contact", size(H, u.W),
                  _mount(fid, "R2", th, "screw", "两颗内六角螺钉从两侧凸缘的沉孔拧进底板", [(0.0, -u.half), (0.0, u.half)]), (u.L, u.W, H), low, "S35"),
            _comp(fid, f"CC-M{d}-D{d_mm:g}-{u.L:g}x{2 * u.ridge_half:g}x{hc:g}", "clamp_strap", "clamp", size(hc, 2 * u.ridge_half), port, (u.L, 2 * u.ridge_half, hc), cap, "S35"))


def stud_holes(n: int, at: float) -> list[tuple[float, float]]:
    """心轴里 n 根螺柱的位置：1 根在中间，3 根均布，都让开前后两颗装底板的螺钉"""
    return [(0.0, 0.0)] if n == 1 else [(round(at * math.cos(2 * math.pi * k / n), 4), round(at * math.sin(2 * math.pi * k / n), 4)) for k in range(n)]


def _studs(n: int, at: float, d: int, hole: str) -> str:
    return f"中间 {hole}" if n == 1 else f"离中心 {at:g} 均布 {n} 个 {hole}"


def arbor(d_mm: float, into_mm: float, base_mm: float, flange_r: float, bolt_r: float, plate: Mapping, n: int = 1, at: float = 0.0, foot_r: float | None = None) -> Made:
    """带法兰的心轴：孔径 d_mm，伸进孔 into_mm，法兰面离底板 base_mm、半径 flange_r；bolt_r：装底板的两颗螺钉离中心多远；foot_r：法兰放不下螺钉时底脚的半径"""
    fid, th, d = "arbor", F._plate_thread(plate)[1], F._plate_thread(plate)[2]
    D, W = round(2 * flange_r, 3), round(2 * max(flange_r, foot_r or 0.0), 3)
    text = (f"法兰 Ø{D:g} × 厚 {base_mm:g} mm，上面 Ø{d_mm:g} 的心轴（配合出图时定）伸进零件孔 {into_mm:.4g} mm，车成一件；{_studs(n, at, d, f'Ø{d + 1} 通孔')}穿 M{d} 螺柱，螺柱拧进底板"
            + (f"；下面一圈底脚 Ø{2 * foot_r:g} × 厚 {seat_flange(d):g}" if foot_r else "") + f"；两颗 M{d} 内六角螺钉离中心 {bolt_r:g}，从沉孔拧进底板" + "；心轴的剪切没有核")
    ps = {"material": _design("steel", fid, "R2"), "thread": _given(th, f"{fid}：照底板孔的螺纹"), "pin_diameter_mm": _given(round(d_mm, 4), f"{fid}：照零件的孔"),
          "height_mm": _given(round(base_mm + into_mm, 3), f"{fid}：照零件底面的高度和伸进量"), "length_mm": _design(W, fid, "R1"), "width_mm": _design(W, fid, "R1")}
    return _comp(fid, f"AB-{n}M{d}-D{d_mm:.4g}-OD{D:g}x{base_mm:g}" + (f"-F{2 * foot_r:g}" if foot_r else ""), "locating_pin_round", "contact", ps, _mount(fid, "R2", th, "screw", "螺柱、螺钉拧进底板", [*stud_holes(n, at), (0.0, -bolt_r), (0.0, bolt_r)]),
                 (W, W, base_mm + into_mm), text, "S35")


def end_washer(outer_r: float, bore_mm: float, thick_mm: float, plate: Mapping, n: int = 1, at: float = 0.0) -> Made:
    """端面垫圈：套在螺柱上压住孔口一圈"""
    fid, th, d = "end_washer", F._plate_thread(plate)[1], F._plate_thread(plate)[2]
    D = round(2 * outer_r, 3)
    text = f"垫圈 Ø{D:g} × 厚 {thick_mm:g} mm，{_studs(n, at, d, f'Ø{d + 1} 孔')}，下面靠外一圈磨平压在端面上，盖住 Ø{bore_mm:g} 的孔；弯曲按悬臂的环核过"
    ps = {"material": _design("steel", fid, "R2"), "thread": _given(th, f"{fid}：照螺柱"), "height_mm": _design(thick_mm, fid, "R1"), "length_mm": _design(D, fid, "R1"), "width_mm": _design(D, fid, "R1")}
    port = {"id": "mount", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary", "frame": {"origin_mm": [0.0, 0.0, thick_mm], "axis": [0.0, 0.0, 1.0]},
            "spec": {"role": _given("mount", "上面压螺母"), "mount_kind": _given("screw", f"{fid} R1：套在螺柱上"), "thread": _given(th, f"{fid}：照螺柱"), "positions_mm": [list(q) for q in stud_holes(n, at)]}}
    return _comp(fid, f"EW-{n}M{d}-D{D:g}x{thick_mm:g}", "clamp_strap", "clamp", ps, port, (D, D, thick_mm), text, "S35")


def bolt_seat(r: float, t: float, top: float, at: Sequence[tuple[float, float]], d: int, pillar_d: float, pins: Sequence[tuple[float, float, float, float]], screws: Sequence[tuple[float, float]], plate: Mapping, up: bool = False, rim: bool = False, pitch: float = 0.0, wall: bool = False, sink: float = 0.0, posts: tuple | None = None) -> Made:
    """锁紧座（ADR-0260 S41）：圆底半径 r 厚 t，凸台顶离底板 top，at 各凸台的位置、中间攻 M d，pins 定位的销或凸台 [(x, y, 直径, 顶高)]，screws 装底板的螺钉；up：螺钉从背面穿上来；rim：pins 是止口；wall：凸台连成一圈墙；sink：沉孔的底（螺钉头下面）离底面多高；posts：扶正架的立柱 (各位置, 螺柱粗细)"""
    fid, th, db = "bolt_seat", F._plate_thread(plate)[1], F._plate_thread(plate)[2]
    D, xy = round(2 * r, 1), lambda q: "、".join(f"({x:.4g}, {y:.4g})" for x, y in q)
    fix = (f"两根定位销 Ø{pins[0][2]:.4g}（圆）、Ø{pins[1][2]:.4g}（菱）压进圆底，在 {xy([p[:2] for p in pins])}，顶高 {pins[0][3]:.4g}、{pins[1][3]:.4g} mm" if len(pins) == 2
           else f"一圈止口，内径 Ø{pins[0][2]:.4g}、壁厚 4，圆心在 {xy([pins[0][:2]])}，顶高 {pins[0][3]:.4g} mm" if rim else f"中间的定心凸台 Ø{pins[0][2]:.4g}，在 {xy([pins[0][:2]])}，顶高 {pins[0][3]:.4g} mm")
    stand = f"上面另攻 {len(posts[0])} 个 M{posts[1]}（装扶正架的立柱），在 {xy(posts[0])}；" if posts else ""
    hole = f"钻 M{d} 的过孔，从背面锪沉孔、深 {sink:.4g} mm（螺钉头沉进去，螺纹吃进零件多长由它定）" if up else f"攻 M{d}"
    text = (f"圆底 Ø{D:g} × 厚 {t:g} mm，上面 {f'一圈厚 {pillar_d:g} 的墙，托 {len(at)} 个孔口' if wall else f'{len(at)} 个凸台 Ø{pillar_d:g}'}，顶面离底板 {top:.4g} mm，一起磨平，中间各{hole}，在 {xy(at)}；{fix}，配合出图定；"
            f"{len(screws)} 颗 M{db} 内六角螺钉从沉孔拧进底板，在 {xy(screws)}；{stand}凸台按滑动极限的横向力核过弯曲")
    ps = {"material": _design("steel", fid, "R2"), "thread": _given(th, f"{fid}：照底板孔的螺纹"), "height_mm": _given(round(max(top, *(p[3] for p in pins)), 3), f"{fid}：照零件孔口的高度"),
          "length_mm": _design(D, fid, "R1"), "width_mm": _design(D, fid, "R1")}
    return _comp(fid, f"BS-M{db}-D{D:g}x{t:g}-{len(at)}M{d}-P{pillar_d:g}x{top:.4g}", "locating_plate", "contact", ps, _mount(fid, "R1", th, "screw", "内六角螺钉从圆底的沉孔拧进底板", screws), (D, D, max(top, *(p[3] for p in pins))), text, "S41")


def hole_screw(f: Mapping, washer: bool, grip_mm: float, plate: Mapping, fine: float | None = None, up: bool = False) -> Made:
    """锁紧螺钉和平垫圈（标准件，ADR-0260 S41）。f：规则表 scheme-bolt 的一行；grip_mm：夹住的零件多厚；fine：细牙的螺距；up：从背面拧进零件，grip_mm 是螺钉的长度"""
    fid, d = "hole_screw", f["d_mm"]
    w, h = (f["washer_d_mm"], f["washer_h_mm"]) if washer else (f["head_d_mm"], 0.0)
    need, th = grip_mm if up else grip_mm + h + d, f"M{d}" + (f"×{fine:g}" if fine else "")
    text = f"内六角圆柱头螺钉 {th}（ISO 4762，8.8 级），长{'' if up else '不小于'} {need:.4g} mm" + (f"；平垫圈 Ø{w:g} × {h:g}（ISO 7089，200 HV）" if washer else "；不加垫圈")
    ps = {"material": _design("steel", fid, "R2"), "thread": _given(f"M{d}", f"{fid}：{'照零件的螺纹孔' if up else '穿得过零件孔的最大一号'}"), "height_mm": _design(round(f["head_h_mm"] + h, 3), fid, "R1"), "length_mm": _design(w, fid, "R1"), "width_mm": _design(w, fid, "R1")}
    port = {"id": "mount", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary", "frame": {"origin_mm": [0.0, 0.0, 0.0], "axis": [0.0, 0.0, -1.0]},
            "spec": {"role": _given("mount", "拧进锁紧座的凸台"), "mount_kind": _given("screw", f"{fid} R1：螺钉自己"), "thread": _given(f"M{d}", f"{fid}：同上"), "positions_mm": [[0.0, 0.0]]}}
    return _comp(fid, f"LS{'W' if washer else 'U' if up else ''}-M{d}{f'P{fine:g}' if fine else ''}x{need:.4g}", "clamping_screw", "clamp", ps, port, (w, w, f["head_h_mm"] + h), text, "S41")


def steady_frame(D: int, tall: float, at: Sequence[tuple[float, float]], R: float, bore: float, H: float, post: Mapping, pinch: int, slit: float, side: float, plate: Mapping) -> Made:
    """扶正架（ADR-0260 S42）：立柱 Ø D 高 tall，扶正板外径 2R、孔 bore、厚 H；pinch：把两半拉拢的螺钉；slit：剖缝的方向（度，在两根立柱正中间）；side：那两颗螺钉离圆心多远。post：规则表 scheme-bolt 的 posts 一行"""
    fid, th, n = "steady_frame", F._plate_thread(plate)[1], len(at)
    split = f"过孔心沿 {slit:g}° 方向剖成两半，留 3 mm 的缝；离孔心 {side:.4g} mm 处两边各一颗 M{pinch} 内六角螺钉横穿剖缝拉拢（从板边打沉孔）"
    text = (f"{n} 根立柱 Ø{D} × {tall:.4g} mm，两头磨平，铣两处扳手扁，柱底攻 M{post['foot_d_mm']}、用双头螺柱拧进锁紧座，在 {'、'.join(f'({x:.4g}, {y:.4g})' for x, y in at)}；"
            f"扶正板 Ø{2 * R:.4g} × {H:.3g} mm，中间孔 Ø{bore:.4g}，{split}，{n} 颗 M{post['top_d_mm']} 内六角螺钉拧进柱顶，沉孔把头沉到板面以下，过孔比螺钉大 1 mm，让板跟着零件找正")
    ps = {"material": _design("steel", fid, "R2"), "height_mm": _given(round(tall + H, 3), f"{fid}：照零件外圆的高度"), "length_mm": _design(round(2 * R, 1), fid, "R1"), "width_mm": _design(round(2 * R, 1), fid, "R1")}
    return _comp(fid, f"SF-{n}D{D}x{tall:.4g}-R{R:.4g}-B{bore:.4g}x{H:.3g}-C{pinch}A{slit:g}", "locating_pin_round", "contact", ps,
                 _mount(fid, "R1", th, "screw", "立柱拧在锁紧座上，锁紧座装在底板上", at), (2 * R, 2 * R, tall + H), text, "S42")


__all__ = ["Clasp", "StepDisc", "Upright", "arbor", "bolt_seat", "clasp", "clasp_dims", "end_washer", "form_seat", "hole_screw", "nest_plate", "parallel_pair", "pin_seat", "press_foot", "rest_choices", "rest_post", "side_post", "steady_frame", "step_disc", "v_upright"]

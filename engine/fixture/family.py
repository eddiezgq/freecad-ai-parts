"""自研元件族（ADR-0218 第 3 节，S2b）：按缺口反推的需求，在族里生成一件自研设计元件，并按族表的公式算能力。
纯函数：只读本仓库的族表 schema/rules/fixture-families.json，不联网、不调 AI。

数分三类（ADR-0218 第 3 节）：
- 照底板、照需求的：螺纹、顶丝孔高度；
- 设计值（method = design，来源是族表、写规则号和理由）：本体尺寸、顶丝长、材料；
- 计算值（method = computed，写公式和全部输入）：夹紧力——只在使用时给了拧紧力矩和端头摩擦系数时才算，没给就不写（判不了）。
生成的元件 status = design，厂家写“问渠自研设计”，id 按参数指纹去重（同样的需求生成同一件）。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache

from engine.fixture import assemble as A
from engine.fixture import elements as E
from engine.rules import _table

VENDOR = "问渠自研设计（freecad-ai-parts）"
DOC = "src-fap-fixture-families"
ISO261_COARSE = {6: 1.0, 8: 1.25, 10: 1.5, 12: 1.75, 16: 2.0, 20: 2.5}      # 族表 sources: iso261-coarse-pitch


@cache
def table() -> dict:
    return _table("fixture-families")


def family(fid: str) -> Mapping:
    return next(f for f in table()["families"] if f["id"] == fid)


def _rule(fid: str, rid: str) -> Mapping:
    return next(r for r in family(fid)["rules"] if r["id"] == rid)


def _design(value, fid: str, rid: str) -> dict:
    r = _rule(fid, rid)
    return {"value": value, "method": "design", "confidence": 1.0, "reviewed": False,
            "source": {"doc": DOC, "note": f"{fid} {rid}：{r['text']}（{r['reason']}）"}}


def _given(value, why: str) -> dict:
    return {"value": value, "method": "design", "confidence": 1.0, "reviewed": False,
            "source": {"doc": DOC, "note": why}}


def _computed(value, formula: str) -> dict:
    return {"value": value, "method": "computed", "confidence": 1.0, "reviewed": False, "source": {"formula": formula}}


def thread_d(thread: str) -> int | None:
    m = re.match(r"^M(\d+)$", str(thread).strip())
    return int(m.group(1)) if m else None


def mu_thread() -> float:
    """族表 set_screw_push 的螺纹摩擦系数 μG（B 级上端，带出处）"""
    cap = next(c for c in family("side_clamp_screw")["capacities"] if c["id"] == "set_screw_push")
    return float(next(i["value"] for i in cap["inputs"] if i["symbol"] == "μG"))


def set_screw_push(torque_nm: float, d: float, pitch: float, mu_g: float, mu_t: float) -> tuple[float, str]:
    """侧压器顶丝推力（族表 side_clamp_screw 的 set_screw_push）：F[N] = 1000·T / (0.16·P + 0.58·d2·μG + rT·μT)，
    d2 = d − 0.649519·P（ISO 68-1），rT = d/3。返回 (F, 带全部输入的公式说明)"""
    if not all(math.isfinite(v) and v > 0 for v in (torque_nm, d, pitch)) or not all(
            math.isfinite(v) and 0 <= v < 2 for v in (mu_g, mu_t)):
        raise ValueError("拧紧力矩、公称直径、螺距要为正，摩擦系数要在 [0, 2) 里")
    d2 = d - 0.649519 * pitch
    rt = d / 3.0
    den = 0.16 * pitch + 0.58 * d2 * mu_g + rt * mu_t
    f = 1000.0 * torque_nm / den
    text = (f"F = 1000·T/(0.16·P + 0.58·d2·μG + rT·μT) = 1000×{torque_nm:g}/(0.16×{pitch:g} + 0.58×{d2:.4f}×{mu_g:g} + "
            f"{rt:.4f}×{mu_t:g}) = {f:.1f} N（VDI 2230 拧紧力矩关系，顶丝端头代替螺栓头支承面；d2 = d − 0.649519·P，ISO 68-1；"
            f"rT = d/3；族表 side_clamp_screw；计算值、未经实物试验）")
    return f, text


@dataclass(frozen=True)
class Made:
    comp: dict | None
    why: str                                   # 生成了就是说明，没生成就是原因


def side_clamp(height_mm: float, room_mm: float | None, plate: Mapping, torque_nm: float | None = None,
               tip_mu: tuple[float, str] | None = None) -> Made:
    """按需求生成一件侧压器（顶丝式）。height_mm：顶丝孔中心离本体底面（直接装在底板上时 = 接触点离底板顶面）；
    room_mm：接触点到底板边；plate：底板（取孔系螺纹）。torque_nm、tip_mu（端头摩擦系数, 出处）都给了才算夹紧力"""
    fid = "side_clamp_screw"
    pl = A.plate_info(plate)
    spec = pl.port["spec"]
    th = spec.get("thread", {}).get("value") if isinstance(spec.get("thread"), Mapping) else None
    d = thread_d(th) if th else None
    if d is None or d not in ISO261_COARSE:
        return Made(None, f"底板孔系螺纹 {th} 不在粗牙螺距表里，生成不了")
    h = float(height_mm)
    if h < d:                                          # R2
        return Made(None, f"顶丝孔高 {h:g} mm 小于螺纹公称直径 {d} mm（R2：孔下壁不够），生成不了")
    F = 3.0 * d                                        # R1
    H = h + d                                          # R2
    reach_max = 3.0 * d if room_mm is None else min(room_mm, 3.0 * d)      # R3
    K = 5.0 * math.floor((F + reach_max) / 5.0 + 1e-9)                     # 向下圆整：实际伸出不超过上限
    nut = A.ISO4032.get(d, (None,))[0]
    if nut is None or K - d < nut:
        return Made(None, f"顶丝长 {K:g} mm 减公称直径 {d} 小于螺母高（R3：伸出量区间为空，接触点外侧只有 {room_mm} mm），生成不了")
    params = {
        "element_kind": _given("stop", f"{fid}：种类挡块，按可调挡块那一行认（种类功能表 when_param = stop_screw_thread）"),
        "layer": _given("contact", "按种类定（ADR-0177 第 2 条）：挡块直接碰零件，接触层"),
        "material": _design("steel", fid, "R4"),
        "stop_screw_thread": _given(th, f"{fid}：照底板孔系螺纹（{plate['id'].rsplit('.', 1)[-1]}）"),
        "stop_screw_heights_mm": _given([h], f"{fid}：照缺口反推的需求（接触点离底板 {h:g} mm）"),
        "body_across_flats_mm": _design(F, fid, "R1"),
        "length_mm": _design(F, fid, "R1"),
        "width_mm": _design(F, fid, "R1"),
        "height_mm": _design(H, fid, "R2"),
        "stop_screw_length_mm": _design(K, fid, "R3"),
    }
    note = ["顶丝用平端（ISO 4026），端头直径不大于 d——夹紧力公式的适用条件"]
    key = json.dumps({k: v["value"] for k, v in sorted(params.items())}, sort_keys=True, ensure_ascii=False)
    if torque_nm is not None and tip_mu is not None:
        f, text = set_screw_push(torque_nm, d, ISO261_COARSE[d], mu_thread(), tip_mu[0])
        params["clamping_force_n"] = _computed(round(f, 1), text + f"；端头摩擦系数 {tip_mu[0]:g} 出处：{tip_mu[1]}")
        note.append(f"夹紧力 {f:.0f} N（拧紧力矩 {torque_nm:g} N·m）")
    else:
        lack = [t for t, v in (("拧紧力矩", torque_nm), ("端头摩擦系数", tip_mu)) if v is None]
        note.append(f"夹紧力没算：缺{'、'.join(lack)}（族表 set_screw_push 的输入，使用时人给），F3 判不了")
    fp = hashlib.sha256(key.encode("utf-8")).hexdigest()[:10]
    model = f"SC-M{d}-H{h:g}-K{K:g}-{fp}"
    mount = {"id": "mount", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary",
             "frame": {"origin_mm": [0.0, 0.0, 0.0], "axis": [0.0, 0.0, -1.0]},
             "spec": {"role": _given("mount", "本体底面，压在孔系底板顶面上"),
                      "mount_kind": _given("screw", f"{fid}：一颗内六角螺钉穿过本体中心孔拧进孔网（ADR-0207 的装法）"),
                      "thread": _given(th, f"{fid}：照底板孔系螺纹"),
                      "positions_mm": [[0.0, 0.0]]}}
    comp = {"id": f"fixture_element.fap-design.{model.lower()}", "category": "fixture_element", "vendor": VENDOR,
            "model": model, "status": "design", "license": "open", "params": params, "ports": [mount],
            "envelope": E._envelope(F, F, H),          # 与当场生成的元件同一种外形写法（elements.py）
            "note": (f"问渠自研设计件（ADR-0218 S2，族 {fid}），未经实物验证：方块本体 {F:g}×{F:g}×{H:g} mm，顶丝 {th} 长 {K:g} mm，"
                     f"顶丝孔中心离底面 {h:g} mm；螺纹要上油（摩擦系数 B 级的条件）；" + "；".join(note))}
    return Made(comp, f"按族 {fid} 生成 {model}：本体 {F:g}×{F:g}×{H:g}，顶丝 {th}×{K:g}，孔高 {h:g}；" + "；".join(note))


# ---- 转接板 + 目录侧压器（族 connection_plate_side_clamp，ADR-0222 C2b 代码 B）----
# 数值都照族表 sources 的标题手工录入（出处见各行注释），代码与标题的一致由测试逐个核对
PLATE_FAMILY = "connection_plate_side_clamp"
FM_TABLE_N = {8: 18600.0, 10: 29600.0, 12: 43000.0, 14: 59100.0, 16: 80900.0}     # wuerth-dino-6 表 5：8.8 级、μG 0.12
TORQUE_TABLE_NM = {8: 24.6, 10: 48.0, 12: 84.0, 14: 133.0, 16: 206.0}             # wuerth-dino-6 表 5
PROOF_LOAD_N = {8: 21200.0, 10: 33700.0, 12: 48900.0, 14: 66700.0, 16: 91000.0}    # bossard-f004：8.8 级保证载荷
SHCS_HEAD_MM = {8: (13.0, 8.0), 10: (16.0, 10.0), 12: (18.0, 12.0), 14: (21.0, 14.0), 16: (24.0, 16.0)}  # misumi-iso4762：(头径, 头高)
ENGAGE_M = {"S235": 1.0, "S355": 0.9, "GJL250": 1.0}                                # bossard-f039：8.8 级粗牙最小旋合长度 × d
# 底板牌号按前缀认：S355J2 等抗拉可能不到表里 S355 一行要的 Rm > 500，取 0.9d 偏宽松——只用于判“不行”（门槛更低、不会误判），
# 不会因此判“可以”（旋合在出处表人工核对前不判可以）
REH_THICK_MPA = 345.0                                                                # arvedi-en10025-2：S355J2 t > 16 mm
T_MAX_MM = 25.0                                                                      # R4 上限


def _cap(cid: str) -> Mapping:
    return next(c for c in family(PLATE_FAMILY)["capacities"] if c["id"] == cid)


def _cap_value(cid: str, symbol: str) -> float:
    return float(next(i["value"] for i in _cap(cid)["inputs"] if i["symbol"] == symbol))


def _ceil5(v: float) -> float:
    return 5.0 * math.ceil(v / 5.0 - 1e-9)


@dataclass(frozen=True)
class Check:
    id: str                                     # 族表 capacities 的 id
    status: str                                 # engine.result 的 PASS / FAIL / UNKNOWN（可以 / 不行 / 判不了）
    text: str                                   # 带全部输入的算式和结论


def _grade(name: str | None) -> str | None:
    s = re.sub(r"[\s\-]", "", str(name or "")).upper().replace("ENGJL", "GJL")
    return next((k for k in ENGAGE_M if s.startswith(k)), None)


def plate_checks(*, d: int, force_n: float, h_mm: float, a_mm: float, c_mm: float, t_mm: float,
                 base_material: str | None, base_grade: tuple[str, str] | None = None,
                 tapped_depth_mm: tuple[float, str] | None = None, sg: tuple[float, str] | None = None,
                 fz_n: tuple[float, str] | None = None, e_mm: float = 0.0, sy_mm: float | None = None) -> list[Check]:
    """族 connection_plate_side_clamp 的四项校核（公式照族表 capacities 原文）。d：装板螺钉公称直径（底板孔系螺纹）；
    force_n：目录件标定夹紧力；h_mm：推压面高度上端离底板安装面；a_mm：前排螺钉到板后边；c_mm：前排螺钉到目录件侧面；
    t_mm：板厚；base_material：底板 material；base_grade、tapped_depth_mm、sg、fz_n：使用时人给的（值, 出处），没给的判不了。
    e_mm、sy_mm：目录件中心偏离两列螺钉中线的横向距离、两列孔距（ADR-0222 C3，R7）。e = 0 时两颗前排螺钉各分一半；
    e ≠ 0 时按杠杆分：近的一颗 (sy/2 + |e|)/sy、远的一颗 (sy/2 − |e|)/sy，c 近 = c − |e|、c 远 = c + |e|"""
    from engine.result import FAIL, PASS, UNKNOWN
    if d not in FM_TABLE_N:
        raise ValueError(f"M{d} 不在出处表（M8–M16）里")
    if not all(math.isfinite(v) and v > 0 for v in (force_n, h_mm, a_mm, c_mm, t_mm)):
        raise ValueError("夹紧力、高度、距离、板厚要为正")
    out = []
    fm = FM_TABLE_N[d]
    alpha, mu = _cap_value("plate_slip", "αA"), _cap_value("plate_slip", "μT")
    fm_min = fm / alpha
    e = abs(float(e_mm))
    if e > 1e-9 and (sy_mm is None or not (math.isfinite(sy_mm) and 2 * e < sy_mm and e < c_mm)):
        raise ValueError("横向偏移要小于两列孔距的一半、也小于 c（目录件不压沉孔）")
    if e <= 1e-9:
        fa = fa_far = force_n * h_mm / (2.0 * a_mm)
        fa_t = f"FA = F·h/(2·a) = {force_n:g}×{h_mm:g}/(2×{a_mm:g}) = {fa:.1f} N"
    else:
        fa = force_n * h_mm / a_mm * (sy_mm / 2 + e) / sy_mm
        fa_far = force_n * h_mm / a_mm * (sy_mm / 2 - e) / sy_mm
        fa_t = (f"前排两颗按杠杆分（目录件偏离两列中线 e = {e:g}，两列孔距 sy = {sy_mm:g}）：FA 近 = F·h/a·(sy/2 + e)/sy = "
                f"{force_n:g}×{h_mm:g}/{a_mm:g}×{sy_mm / 2 + e:g}/{sy_mm:g} = {fa:.1f} N，FA 远 = {fa_far:.1f} N")

    # 防滑
    base = f"FM,min = FM,表/αA = {fm:g}/{alpha:g} = {fm_min:.1f} N；μT = {mu:g}；{fa_t}"
    if base_material != "steel":
        out.append(Check("plate_slip", UNKNOWN, f"防滑判不了：底板材料 {base_material or '没写'} 不是钢，μT 的出处只有钢–钢"))
    else:
        bare = mu * (max(fm_min - fa, 0.0) + max(fm_min - fa_far, 0.0) + 2 * fm_min)
        front = (f"2×{max(fm_min - fa, 0.0):.1f}" if e <= 1e-9 else
                 f"{max(fm_min - fa, 0.0):.1f} + {max(fm_min - fa_far, 0.0):.1f}")
        if force_n > bare:
            out.append(Check("plate_slip", FAIL, f"防滑不行：μT·Σmax(FM,min − FA, 0) = {mu:g}×({front} + "
                                                  f"2×{fm_min:.1f}) = {bare:.1f} N < F = {force_n:g} N（不计嵌入、不除 SG 已不够）；{base}"))
        elif sg is None or fz_n is None or sg[0] < 1 or fz_n[0] < 0:
            why = "SG、FZ 没给" if sg is None or fz_n is None else "SG < 1 或 FZ < 0"
            out.append(Check("plate_slip", UNKNOWN, f"防滑判不了（{why}，VDI 2230 原文才有推荐值）：不计嵌入、不除 SG 时 "
                                                     f"{bare:.1f} N ≥ F = {force_n:g} N；{base}"))
        else:
            s, z = sg[0], fz_n[0]
            lim = mu * (max(fm_min - z - fa, 0.0) + max(fm_min - z - fa_far, 0.0) + 2 * max(fm_min - z, 0.0)) / s
            st, word = (PASS, "可以") if force_n <= lim else (UNKNOWN, "判不了")
            fz = (f"2×{max(fm_min - z - fa, 0.0):.1f}" if e <= 1e-9 else
                  f"{max(fm_min - z - fa, 0.0):.1f} + {max(fm_min - z - fa_far, 0.0):.1f}")
            out.append(Check("plate_slip", st, f"防滑{word}：μT·Σmax(FM,min − FZ − FA, 0)/SG = {mu:g}×({fz} + "
                                               f"2×{max(fm_min - z, 0.0):.1f})/{s:g} = {lim:.1f} N，F = {force_n:g} N；"
                                               f"SG 出处：{sg[1]}；FZ = {z:g} N 出处：{fz_n[1]}；{base}"))

    # 螺钉拉伸（前排）
    fp = PROOF_LOAD_N[d]
    tot = fm + fa
    if tot > fp:
        out.append(Check("bolt_tension", FAIL, f"螺钉拉伸不行：FM,表 + FA = {fm:g} + {fa:.1f} = {tot:.1f} N > 保证载荷 Fp = {fp:g} N（M{d} 8.8 级）；{fa_t}"))
    else:
        out.append(Check("bolt_tension", UNKNOWN, f"螺钉拉伸判不了：FM,表 + FA = {tot:.1f} N ≤ Fp = {fp:g} N，但拧紧扭转留在螺钉里的应力"
                                                   f"没有原文出处可算；{fa_t}"))

    # 螺钉旋合（拧进底板）
    g = _grade(base_grade[0]) if base_grade else None
    if g is None or tapped_depth_mm is None:
        lack = "底板牌号不在出处表里或没给" if g is None else "底板螺纹孔深没给"
        out.append(Check("base_thread_engagement", UNKNOWN, f"旋合判不了：{lack}"))
    else:
        m, l = ENGAGE_M[g], tapped_depth_mm[0]
        need = m * d
        if l < need:
            out.append(Check("base_thread_engagement", FAIL, f"旋合不行：底板螺纹孔可用深度 l = {l:g} mm < m·d = {m:g}×{d} = {need:g} mm"
                                                             f"（{g}；孔深出处：{tapped_depth_mm[1]}；牌号出处：{base_grade[1]}）"))
        else:
            out.append(Check("base_thread_engagement", UNKNOWN, f"旋合判不了：l = {l:g} mm ≥ m·d = {need:g} mm，但出处表还没按原 PDF 人工核对"))

    # 板弯曲
    dk = SHCS_HEAD_MM[d][0]
    dcb = dk + 2.0
    b = 4.0 * d
    reh = _cap_value("plate_bending", "ReH") if t_mm <= 16 else REH_THICK_MPA
    fb, cb = max(((fa, c_mm - e), (fa_far, c_mm + e)), key=lambda q: q[0] * q[1])
    sigma = 6.0 * fb * cb / ((b - dcb) * t_mm ** 2)
    calc = (f"σ = 6·FA·c/((4d − Dcb)·t²) = 6×{fb:.1f}×{cb:g}/(({b:g} − {dcb:g})×{t_mm:g}²) = {sigma:.1f} MPa"
            + ("" if e <= 1e-9 else "（前排两颗里 FA·c 大的那颗）")
            + f"，ReH = {reh:g} MPa（S355J2，t {'≤' if t_mm <= 16 else '>'} 16）")
    if sigma > reh:
        out.append(Check("plate_bending", FAIL, f"板弯曲不行：{calc}"))
    else:
        out.append(Check("plate_bending", UNKNOWN, f"板弯曲判不了：{calc}；螺钉头下薄层的承压、冲切没有出处可校"))
    return out


@dataclass(frozen=True)
class PlateMade:
    comp: dict | None
    why: str
    checks: tuple[Check, ...] = ()
    thickness_mm: float | None = None


def _num_param(comp: Mapping, k: str):
    p = comp.get("params", {}).get(k)
    return p.get("value") if isinstance(p, Mapping) else None


def _copied(comp: Mapping, k: str) -> dict:
    """R1：照目录件原样，出处照抄，加一句“装在转接板上”"""
    p = json.loads(json.dumps(comp["params"][k], ensure_ascii=False))
    src = p["source"]
    add = f"目录件 {comp['id']} 装在转接板上（{PLATE_FAMILY} R1）"
    src["note"] = f"{src['note']}；{add}" if src.get("note") else add
    return p


def side_clamp_on_plate(catalog: Mapping, plate: Mapping, *, base_grade: tuple[str, str] | None = None,
                        tapped_depth_mm: tuple[float, str] | None = None, sg: tuple[float, str] | None = None,
                        fz_n: tuple[float, str] | None = None, overhang_mm: float = 0.0, lateral_mm: float = 0.0,
                        need_height_mm: float | None = None, columns_mm: float | None = None) -> PlateMade:
    """按族 connection_plate_side_clamp 给一件目录侧压器（元件 +x 为推的方向）生成转接板，合成一件侧压器（status design）。
    板厚从下限起按 5 mm 递增，取四项校核都不判“不行”的最小值；超过 25 mm 或都不行时不出件，写明原因。
    没有 VDI 2230 原文前，校核最好是“判不了”（见族表 note）。
    overhang_mm（δ）、lateral_mm（e）、need_height_mm：按侧压点生成时用（R7、R4），一般由 side_clamp_for_point 算好传进来"""
    from engine.result import FAIL
    fid = PLATE_FAMILY
    pl = A.plate_info(plate)
    th = pl.port["spec"].get("thread", {}).get("value") if isinstance(pl.port["spec"].get("thread"), Mapping) else None
    d = thread_d(th) if th else None
    if d is None or d not in FM_TABLE_N:
        return PlateMade(None, f"底板孔系螺纹 {th} 不在出处表（M8–M16）里，生成不了")
    if abs(pl.px - pl.py) > 1e-9:
        return PlateMade(None, f"底板孔距 x {pl.px:g}、y {pl.py:g} 不等，本族这一版不生成（转过 90° 孔位对不上）")
    pitch = pl.px
    need = ("length_mm", "width_mm", "height_mm", "clamping_force_n", "push_face_height_range_mm", "push_face_width_mm",
            "push_reach_range_mm", "push_open_reach_mm")
    lack = [k for k in need if _num_param(catalog, k) is None]
    if lack:
        return PlateMade(None, f"目录件 {catalog.get('id')} 缺 {'、'.join(lack)}，生成不了")
    mount = next((p for p in catalog.get("ports", []) if p.get("id") == "mount"), None)
    mth = mount["spec"].get("thread", {}).get("value") if mount and isinstance(mount["spec"].get("thread"), Mapping) else None
    dc = thread_d(mth) if mth else None
    if dc is None:
        return PlateMade(None, f"目录件 {catalog.get('id')} 装法螺纹没写（{mth}），板里的旋合长度定不了（R4），生成不了")
    try:
        Lc, Wc, Hc, F = (float(_num_param(catalog, k)) for k in ("length_mm", "width_mm", "height_mm", "clamping_force_n"))
        hlo, hhi = (float(v) for v in _num_param(catalog, "push_face_height_range_mm"))
    except (TypeError, ValueError):
        return PlateMade(None, f"目录件 {catalog.get('id')} 的外形、夹紧力或推压面高度范围不是数，生成不了")
    if not (all(math.isfinite(v) and v > 0 for v in (Lc, Wc, Hc, F, hhi)) and math.isfinite(hlo) and 0 <= hlo <= hhi):
        return PlateMade(None, f"目录件 {catalog.get('id')} 的外形、夹紧力要为正、推压面高度范围要 0 ≤ 下 ≤ 上，生成不了")
    if any(not isinstance(catalog["params"][k].get("source"), Mapping) for k in ("push_face_width_mm", "push_reach_range_mm",
                                                                                  "push_open_reach_mm", "clamping_force_n")):
        return PlateMade(None, f"目录件 {catalog.get('id')} 的推压参数没写出处，照抄不了（R1），生成不了")
    dk, k = SHCS_HEAD_MM[d]
    cb_depth, dcb = k + 0.5, dk + 2.0                                            # R2
    if not (math.isfinite(lateral_mm) and abs(lateral_mm) <= pitch / 2.0 + 1e-9):
        return PlateMade(None, f"目录件横向偏移 {lateral_mm:g} mm 要在 ±孔距/2（±{pitch / 2:g}）以内（R7），生成不了")
    ey = float(lateral_mm)
    sy = pitch * math.ceil((Wc + dcb + 2.0 * abs(ey)) / pitch - 1e-9)           # R2、R7：两列在目录件两侧，目录件不压沉孔
    if columns_mm is not None:                                                   # R7：按点生成时 sy 由 k 定（e 是按这个 k 的奇偶算的）
        k = columns_mm / pitch
        if not (abs(k - round(k)) < 1e-9 and columns_mm >= sy - 1e-9):
            return PlateMade(None, f"两列孔距 {columns_mm:g} 要是孔距 {pitch:g} 的整数倍、且不小于 {sy:g}（R7），生成不了")
        sy = float(columns_mm)
    sx = pitch * max(1, math.ceil(dcb / pitch - 1e-9))                           # R2：两排孔距取节距的最小整数倍（两排沉孔不相交）
    if not (math.isfinite(overhang_mm) and 0.0 <= overhang_mm < pitch):
        return PlateMade(None, f"前排到板前沿的加长量 {overhang_mm:g} mm 要在 0 到孔距 {pitch:g} 之间（R3），生成不了")
    ef = 2.0 * d + overhang_mm                                                   # R3、R7：前排到板前沿 = 2d + δ
    Lp = _ceil5(max(Lc, sx + 2.0 * d + ef))                                      # R3
    Wp = _ceil5(max(Wc, sy + 2.0 * abs(ey) + 4.0 * d))                           # R7：板以目录件为中线对称
    a = Lp - ef                                                                  # 前排到板后边（翻转力臂）
    c = sy / 2.0 - Wc / 2.0
    t_low, t0 = _t_low(d, dc)                                                    # R4
    if t0 > T_MAX_MM:
        return PlateMade(None, f"板厚下限 {t_low:g} mm（旋合 1.0×{dc}、沉孔深 {cb_depth:g} + 0.5×{d}、10 中取大）向上圆整为 {t0:g} mm，"
                               f"超过 {T_MAX_MM:g} mm（R4），不出件")
    kw = {"base_material": _num_param(plate, "material"), "base_grade": base_grade, "tapped_depth_mm": tapped_depth_mm,
          "sg": sg, "fz_n": fz_n}
    t = t0
    if need_height_mm is not None:                                               # R4：按侧压点加厚到推压面盖住接触点
        z = float(need_height_mm)
        if z < t0 + hlo - 1e-9:
            return PlateMade(None, f"侧压点离底板 {z:g} mm，最薄一档板（{t0:g} mm）上推压面最低 {t0 + hlo:g} mm，低 {t0 + hlo - z:.4g} mm（R4），不出件")
        t = max(t0, _ceil5(z - hhi))
    first = None
    while t <= T_MAX_MM + 1e-9:
        if need_height_mm is not None and t + hlo > float(need_height_mm) + 1e-9:
            t1 = first[0] if first else t
            return PlateMade(None, f"侧压点离底板 {need_height_mm:g} mm：板厚 {t1:g}–{t:g} mm 的推压面高度范围盖不住它"
                                   f"（推压面 {hlo:g}–{hhi:g} mm 加板厚，或强度不行要更厚，R4），不出件", tuple(first[1]) if first else ())
        cks = plate_checks(d=d, force_n=F, h_mm=t + hhi, a_mm=a, c_mm=c, t_mm=t, e_mm=ey, sy_mm=sy, **kw)
        first = first or (t, cks)
        if not any(x.status == FAIL for x in cks):
            break
        t += 5.0
    else:
        if first is None:
            return PlateMade(None, f"侧压点离底板 {need_height_mm:g} mm，要板厚超过 {T_MAX_MM:g} mm 才够得着（R4），不出件")
        t1, cks1 = first
        bad = "；".join(x.text for x in cks1 if x.status == FAIL)
        return PlateMade(None, f"板厚 {t1:g}–{T_MAX_MM:g} mm 都有校核判不行，不出件；t = {t1:g} mm 时：{bad}", tuple(cks1), None)
    xf = Lp / 2.0 - ef
    holes = [[_r1(x), _r1(y)] for x in (xf - sx, xf) for y in (-ey - sy / 2.0, -ey + sy / 2.0)]
    params = {
        "element_kind": _given("side_clamp", f"{fid}：合成件按侧压器认（种类功能表 side_clamp 基本行）"),
        "layer": _given("holding", "按种类定（ADR-0177 第 2 条）：侧压器夹紧层"),
        "material": _design("steel", fid, "R6"),
        "strength_class": _design("8.8", fid, "R6"),
        "thread": _given(th, f"{fid}：照底板孔系螺纹（{plate['id'].rsplit('.', 1)[-1]}），装板的四颗螺钉"),
        "length_mm": _design(Lp, fid, "R3"),
        "width_mm": _design(Wp, fid, "R7"),
        "adapter_thickness_mm": _design(t, fid, "R4"),
        "adapter_holes_mm": _design(holes, fid, "R2"),
        "adapter_top_size_mm": _design([Lc, Wc], fid, "R3"),
        "height_mm": _design(t + Hc, fid, "R5"),
        "push_face_height_range_mm": _design([t + hlo, t + hhi], fid, "R5"),
        **{k: _copied(catalog, k) for k in ("push_face_width_mm", "push_reach_range_mm", "push_open_reach_mm",
                                             "clamping_force_n")},
    }
    key = json.dumps({"catalog": catalog["id"], **{k: v["value"] for k, v in sorted(params.items())},
                      "checks": [[x.id, x.status, x.text] for x in cks]},   # 人给的校核输入不同、说明不同，就是另一件
                     sort_keys=True, ensure_ascii=False)
    fp = hashlib.sha256(key.encode("utf-8")).hexdigest()[:10]
    model = f"SCP-M{d}-{Lp:g}x{Wp:g}x{t:g}-{fp}"
    x0, y0 = xf - sx, -ey - sy / 2.0
    port = {"id": "mount", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary",
            "frame": {"origin_mm": [_r1(x0), _r1(y0), 0.0], "axis": [0.0, 0.0, -1.0]},
            "spec": {"role": _given("mount", "转接板底面，压在孔系底板顶面上"),
                     "mount_kind": _given("screw", f"{fid} R2：四颗内六角螺钉穿过转接板沉孔拧进孔网"),
                     "thread": _given(th, f"{fid}：照底板孔系螺纹"),
                     "positions_mm": [[0.0, 0.0], [_r1(sx), 0.0], [0.0, _r1(sy)], [_r1(sx), _r1(sy)]]}}
    torque = TORQUE_TABLE_NM[d]
    ck_text = "；".join(x.text for x in cks)
    steps = (f"转接板 S355J2，{Lp:g}×{Wp:g}×{t:g} mm；目录件 {catalog['id']} 推压侧外形面齐板前沿、在板的横向中线上，"
             f"前排螺钉离板前沿 {ef:g} mm（2d + δ，δ = {overhang_mm:g}），两列螺钉中线偏离目录件 {ey:g} mm（R7），"
             f"装法螺钉 M{dc} 拧进板上的螺纹孔（T 形槽式的 T 形螺栓换成同螺纹、同等级的螺钉），螺钉锁定、位置按说明；"
             f"板用四颗 M{d} 8.8 级内六角螺钉装在孔网上（沉孔深 {cb_depth:g}、沉孔径 {dcb:g}、通孔 {d + 1:g} mm），"
             f"按 {torque:g} N·m 上紧（μG = 0.12 的工况，wuerth-dino-6 表 5）；切削力朝侧压器的分量没计，使用时在 SG 里考虑")
    comp = {"id": f"fixture_element.fap-design.{model.lower()}", "category": "fixture_element", "vendor": VENDOR,
            "model": model, "status": "design", "license": "open", "params": params, "ports": [port],
            "envelope": E._envelope(Lp, Wp, t + Hc),       # 按板外形 × 合成高的方块，比实际大（偏安全）
            "note": (f"问渠自研设计件（ADR-0222 C2b，族 {fid}），未经实物验证：{steps}。强度校核（{fid} capacities）：{ck_text}")}
    return PlateMade(comp, f"按族 {fid} 生成 {model}：板 {Lp:g}×{Wp:g}×{t:g}，四颗 M{d}，前排到板后边 {a:g}、到目录件侧面 {c:g}；{ck_text}",
                     tuple(cks), t)


def _t_low(d: int, dc: float) -> tuple[float, float]:
    """R4 板厚下限（旋合 1.0×装法螺纹、沉孔深 + 0.5×底板螺纹、10 中取大）和圆整到 5 mm 一档后的值"""
    k = SHCS_HEAD_MM[d][1]
    t_low = max(1.0 * dc, k + 0.5 + 0.5 * d, 10.0)
    return t_low, _ceil5(t_low)


def adapter_push_heights(catalog: Mapping, plate: Mapping) -> tuple[list[tuple[float, float]], str]:
    """目录件装在这块底板的转接板上，推压面够得着的高度（离底板顶面，ADR-0222 C4）：板厚从 R4 下限起 5 mm 一档到
    T_MAX_MM，每档 [t + 推压面下端, t + 推压面上端]，重叠的合起来。强度要更厚的那档照样列（生成时再报）。
    缺数据返回 ([], 原因)"""
    try:
        pl = A.plate_info(plate)
    except (KeyError, TypeError):
        return [], f"底板 {plate.get('id')} 孔系没写全"
    th = pl.port["spec"].get("thread", {}).get("value") if isinstance(pl.port["spec"].get("thread"), Mapping) else None
    d = thread_d(th) if th else None
    if d is None or d not in SHCS_HEAD_MM:
        return [], f"底板孔系螺纹 {th} 不在出处表里"
    mount = next((p for p in catalog.get("ports", []) if p.get("id") == "mount"), None)
    mth = mount["spec"].get("thread", {}).get("value") if mount and isinstance(mount["spec"].get("thread"), Mapping) else None
    dc = thread_d(mth) if mth else None
    hr = _num_param(catalog, "push_face_height_range_mm")
    if dc is None or not isinstance(hr, list) or len(hr) != 2:
        return [], f"目录件 {catalog.get('id')} 缺装法螺纹或推压面高度范围"
    try:
        hlo, hhi = float(hr[0]), float(hr[1])
    except (TypeError, ValueError):
        return [], f"目录件 {catalog.get('id')} 的推压面高度范围不是数"
    if not (math.isfinite(hlo) and math.isfinite(hhi) and 0 <= hlo <= hhi):
        return [], f"目录件 {catalog.get('id')} 的推压面高度范围要 0 ≤ 下 ≤ 上"
    _, t = _t_low(d, dc)
    out: list[tuple[float, float]] = []
    while t <= T_MAX_MM + 1e-9:
        a, b = t + hlo, t + hhi
        if out and a <= out[-1][1] + 1e-9:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
        t += 5.0
    return out, ("" if out else f"板厚下限超过 {T_MAX_MM:g} mm（R4）")


def side_clamp_for_point(catalog: Mapping, plate: Mapping, contact: tuple[float, float, float], push: tuple[float, float, float],
                         **kw) -> PlateMade:
    """按一个侧压点生成转接板（族 R7、R4）：contact 为接触点（底板坐标，z 从底板顶面量起），push 为推的方向（±x、±y）。
    前后：推压面目标位置 = 接触点退后 (max(行程下限, 松开位置), 行程上限) 的中点，δ 取让前排落在孔网线上的唯一值；横向：两列孔距 k·节距，k 从 1 起逐个试，
    取第一个放得下“目录件宽 + 沉孔径 + 2|e_k|”的 k；板厚加厚到推压面盖住接触点。kw 照传给 side_clamp_on_plate"""
    pl = A.plate_info(plate)
    pitch = pl.px
    if abs(pl.px - pl.py) > 1e-9:
        return PlateMade(None, f"底板孔距 x {pl.px:g}、y {pl.py:g} 不等，本族这一版不生成（转过 90° 孔位对不上）")
    th = pl.port["spec"].get("thread", {}).get("value") if isinstance(pl.port["spec"].get("thread"), Mapping) else None
    d = thread_d(th) if th else None
    rr, wc, op = (_num_param(catalog, k) for k in ("push_reach_range_mm", "width_mm", "push_open_reach_mm"))
    if (d is None or d not in SHCS_HEAD_MM or not isinstance(rr, list) or len(rr) != 2 or wc is None
            or not isinstance(op, (int, float)) or op >= rr[1]):
        return side_clamp_on_plate(catalog, plate, **kw)            # 缺数据：交给它报原因
    axis = 0 if abs(push[0]) > 0.5 else 1
    other = 1 - axis
    sgn = 1.0 if push[axis] > 0 else -1.0
    g0, o0 = (pl.x0, pl.y0) if axis == 0 else (pl.y0, pl.x0)
    lo = max(float(rr[0]), float(op))                                            # 取的推压距离要大于松开位置（ADR-0222 C3）
    face = contact[axis] - sgn * (lo + float(rr[1])) / 2.0                       # 推压面目标位置：接触点退后可用行程的中点
    delta = (sgn * (face - g0) - 2.0 * d) % pitch
    if delta > pitch - 1e-6:
        delta = 0.0
    dcb = SHCS_HEAD_MM[d][0] + 2.0
    ydir = (-push[1], push[0])                                                    # 元件 +y：推的方向转 +90°
    for k in range(1, 100):
        sy = k * pitch
        ew = math.fmod(contact[other] - sy / 2.0 - o0, pitch)                     # 世界横向：目录件中心 − 两列中线
        ew = ew - pitch if ew > pitch / 2.0 + 1e-9 else ew + pitch if ew <= -pitch / 2.0 + 1e-9 else ew
        if sy >= float(wc) + dcb + 2.0 * abs(ew) - 1e-9:
            break
    ey = ew * ydir[other]
    return side_clamp_on_plate(catalog, plate, overhang_mm=_r1(delta), lateral_mm=_r1(ey), need_height_mm=float(contact[2]),
                               columns_mm=sy, **kw)


def _r1(v: float) -> float:
    return round(float(v), 6)

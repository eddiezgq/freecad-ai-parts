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
from dataclasses import dataclass, replace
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
PROOF_STUD_N = {6: 11600.0, **PROOF_LOAD_N}                                           # optimas-iso898：M6 只给抱紧座的螺柱用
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
    value: float | None = None                  # 算出的数（如压在零件上的力下限 N），给后面的校核用（ADR-0260 S2a 补充）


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
                                             "clamping_force_n", *(("max_tightening_torque_nm",) if "max_tightening_torque_nm" in catalog["params"] else ()))},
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


# ---- 压板，后端搁支承钉（族 clamp_strap_heel，ADR-0260 S4 第 4 项）----
STRAP_FAMILY = "clamp_strap_heel"
STRAP_K_MAX = 3                                  # R4：后端最多数到第 3 个孔
STRAP_T_MIN_MM, STRAP_T_MAX_MM = 10.0, 40.0      # R6


def _strap_cap(cid: str) -> Mapping:
    return next(c for c in family(STRAP_FAMILY)["capacities"] if c["id"] == cid)


def _strap_value(cid: str, symbol: str) -> float:
    return float(next(i["value"] for i in _strap_cap(cid)["inputs"] if i["symbol"] == symbol))


def screw_preload(torque_nm: float, d: float, pitch: float, mu: float, r_bearing_mm: float) -> tuple[float, str]:
    """VDI 2230 拧紧力矩关系（vdi2230-torque）：FM[N] = 1000·T/(0.16·P + 0.58·d2·μG + rK·μK)，μG = μK = mu，
    rK = DKm/2（头下摩擦半径），d2 = d − 0.649519·P（ISO 68-1）。返回 (FM, 带全部输入的算式)"""
    if not all(math.isfinite(v) and v > 0 for v in (torque_nm, d, pitch, r_bearing_mm)) or not (math.isfinite(mu) and 0 <= mu < 2):
        raise ValueError("拧紧力矩、公称直径、螺距、头下摩擦半径要为正，摩擦系数要在 [0, 2) 里")
    d2 = d - 0.649519 * pitch
    den = 0.16 * pitch + 0.58 * d2 * mu + r_bearing_mm * mu
    f = 1000.0 * torque_nm / den
    return f, (f"FM = 1000·T/(0.16·P + 0.58·d2·μ + rK·μ) = 1000×{torque_nm:g}/(0.16×{pitch:g} + 0.58×{d2:.4f}×{mu:g} + "
               f"{r_bearing_mm:g}×{mu:g}) = {f:.1f} N")


def strap_torque(d: int, slot_mm: float) -> tuple[float, str]:
    """R5：T = Fp·(0.16·P + 0.58·d2·μmin + B1/2·μmin)/1000 向下取整到 1 N·m（最大预紧力不超过 8.8 级保证载荷）"""
    p, mu = ISO261_COARSE[d], _strap_value("strap_bolt_tension", "μmin")
    d2 = d - 0.649519 * p
    den = 0.16 * p + 0.58 * d2 * mu + slot_mm / 2.0 * mu
    exact = PROOF_STUD_N[d] * den / 1000.0
    t = float(math.floor(exact + 1e-9))
    return t, (f"T = Fp·(0.16·P + 0.58·d2·μmin + B1/2·μmin)/1000 = {PROOF_STUD_N[d]:g}×(0.16×{p:g} + 0.58×{d2:.4f}×{mu:g} + "
               f"{slot_mm / 2:g}×{mu:g})/1000 = {exact:.2f} → {t:g} N·m（向下取整，{STRAP_FAMILY} R5）")


def strap_force_min(*, d: int, torque_nm: float, a_mm: float, b_mm: float, pad_mm: float) -> tuple[float, str]:
    """族表 strap_clamp_force：Fz,min = FM,min·(b − Dp/2)/(a + b − Dp/2)，FM,min 按 μG = μK = 0.16、头下摩擦半径 = 头径/2"""
    mu_hi = _strap_value("strap_clamp_force", "μG")
    dk = SHCS_HEAD_MM[d][0]
    fm_min, fm_text = screw_preload(torque_nm, d, ISO261_COARSE[d], mu_hi, dk / 2.0)
    bl = b_mm - pad_mm / 2.0
    f_min = fm_min * bl / (a_mm + bl)
    return f_min, (f"Fz,min = FM,min·(b − Dp/2)/(a + b − Dp/2) = {fm_min:.1f}×{bl:g}/({a_mm:g} + {bl:g}) = {f_min:.1f} N；"
                   f"FM,min：{fm_text}（μG = μK = {mu_hi:g}，B 级上端；头下摩擦半径取头径一半 {dk / 2:g}）")


def _heel_arm(comp: Mapping) -> float:
    """压紧螺栓到后端受力处 b：定做的是支承钉那个孔；系列压板的调高螺钉不在孔位上，b = c − a（clamp_strap_series R1）"""
    p = comp["params"]
    if ".css-" in comp["id"]:
        d = thread_d(p["thread"]["value"])
        s = next(q for q in STRAP_SERIES[d] if series_length(d, q) == float(p["length_mm"]["value"]) and q.width == float(p["width_mm"]["value"]))
        return s.c - float(p["clamp_reach_mm"]["value"])
    return abs(next(q for q in comp["ports"] if q["id"] == "mount")["spec"]["positions_mm"][1][0])


def strap_force_max(comp: Mapping, pad_mm: float) -> float | None:
    """自研压板压在零件上的力上限：FM,max（同 strap_bolt_tension：B 级下端）·(b + Dp/2)/(a + b + Dp/2)。选它正下方的辅助支承要按这个数，
    不能按夹紧力下限（ADR-0260 S11 审查）"""
    p, th = comp["params"], comp["params"]["thread"]["value"]
    d, a, t = thread_d(th), float(p["clamp_reach_mm"]["value"]), float(p["max_tightening_torque_nm"]["value"])
    if "nose_land_length_mm" in p:                                               # 合力在凸台后沿时离螺钉最近、力最大（ADR-0260 S14）
        a -= float(p["nose_land_length_mm"]["value"]) / 2.0
    bh = _heel_arm(comp) + pad_mm / 2.0
    fm_max, _ = screw_preload(t, d, ISO261_COARSE[d], _strap_value("strap_bolt_tension", "μmin"), (d + 2.0) / 2.0)
    return fm_max * bh / (a + bh)


NOSE_W_MM = {8: 12.0, 10: 15.0, 12: 20.0, 14: 20.0, 16: 25.0}        # norelem-04090：鼻端宽 B3（clamp_strap_heel R8）
LAND_MM = {8: 5.0, 10: 8.0, 12: 10.0, 14: 10.0, 16: 12.0}             # R9：鼻端底面凸台沿压臂的长
LAND_W_MM = {8: 8.0, 10: 15.0, 12: 20.0, 14: 20.0, 16: 25.0}          # R9：凸台宽，同鼻端宽；M8 收到 8（小件的臂常只有十来毫米宽）
LAND_H_MM = 1.0                                                       # R9：凸台高，板体底面比压紧点高这么多
NOSE_MIN_MM = 5.0                                                     # R8：窄条短于它不收


def strap_nose(*, d: int, torque_nm: float, a_mm: float, b_mm: float, pad_mm: float, slot_mm: float, slot_len_mm: float,
               t_mm: float, width_mm: float, land_mm: float = 0.0) -> tuple[tuple[float, float] | None, str]:
    """clamp_strap_heel R8：鼻端窄条 ((宽 w, 长 c), 说明)；不收返回 (None, 原因)。c 取槽孔前端留 d 的料、根部不先屈服两者中小的"""
    w = NOSE_W_MM.get(d)
    if w is None or w >= width_mm - 1e-9:
        return None, f"M{d} 没有鼻端宽，或鼻端不比板窄：不收"
    room = a_mm + land_mm / 2.0 - (slot_len_mm + slot_mm / 2.0 + d)
    fm, _ = screw_preload(torque_nm, d, ISO261_COARSE[d], _strap_value("strap_bolt_tension", "μmin"), slot_mm / 2.0)
    bh = b_mm + pad_mm / 2.0
    fn = fm * bh / (a_mm + bh)
    reh = _strap_value("strap_bending", "ReH" if t_mm <= 16 else "ReH,16–40")
    c = float(math.floor(min(room, reh * w * t_mm ** 2 / (6.0 * fn)) + 1e-9))
    if c < NOSE_MIN_MM - 1e-9:
        return None, f"鼻端最多能收 {max(c, 0.0):g} mm，不到 {NOSE_MIN_MM:g} mm：不收，照直鼻做（R8）"
    sigma = 6.0 * fn * c / (w * t_mm ** 2)
    return (w, c), (f"鼻端收成宽 {w:g}、长 {c:g} mm 的窄条，中线偏板宽中线最多 {(width_mm - w) / 2:g} mm、偏多少按这块压板的压紧点定（见拼装步骤）；"
                    f"根部弯曲 σ = 6·Fn·c/(w·t²) = 6×{fn:.0f}×{c:g}/({w:g}×{t_mm:g}²) = {sigma:.1f} MPa ≤ ReH = {reh:g} MPa，只能说不先屈服；"
                    "根部圆角应力集中、偏置扭转没校核（R8）")


def strap_checks(*, d: int, torque_nm: float, a_mm: float, b_mm: float, pad_mm: float, width_mm: float, slot_mm: float,
                 t_mm: float, need_force_n: float | None = None) -> list[Check]:
    """族 clamp_strap_heel 的三项（公式照族表 capacities 原文）。d：螺钉公称直径；a：螺钉到鼻端端面；b：螺钉到支承钉轴线；
    pad_mm：支承钉工作面直径 Dp；width_mm、slot_mm：板宽 B、槽宽 B1；t_mm：板厚；need_force_n：需求的夹紧力下限（没给就不判够不够）"""
    from engine.result import FAIL, PASS, UNKNOWN
    if d not in PROOF_LOAD_N or d not in ISO261_COARSE or d not in SHCS_HEAD_MM:
        raise ValueError(f"M{d} 不在出处表（M8–M16）里")
    if not all(math.isfinite(v) and v > 0 for v in (torque_nm, a_mm, b_mm, pad_mm, width_mm, slot_mm, t_mm)):
        raise ValueError("力矩、尺寸要为正")
    if not (b_mm - pad_mm / 2 > 0 and width_mm > slot_mm):
        raise ValueError("支承钉工作面要在螺钉后面（b > Dp/2），板宽要大于槽宽")
    p = ISO261_COARSE[d]
    out = []
    # 压在零件上的力（下限）
    f_min, text = strap_force_min(d=d, torque_nm=torque_nm, a_mm=a_mm, b_mm=b_mm, pad_mm=pad_mm)
    if need_force_n is None:
        out.append(Check("strap_clamp_force", UNKNOWN, f"压在零件上的力下限 {f_min:.0f} N（按 T = {torque_nm:g} N·m）；需求没给夹紧力下限，够不够判不了；{text}",
                         f_min))
    elif f_min >= need_force_n:
        out.append(Check("strap_clamp_force", PASS, f"压在零件上的力可以：下限 {f_min:.1f} N ≥ 需求 {need_force_n:g} N；{text}", f_min))
    else:
        out.append(Check("strap_clamp_force", UNKNOWN, f"压在零件上的力判不了：下限 {f_min:.1f} N < 需求 {need_force_n:g} N（真实的力可能更大，"
                                                      f"但没有更紧的出处）；{text}", f_min))
    # 螺钉拉伸
    mu_lo = _strap_value("strap_bolt_tension", "μmin")
    fm_max, fx_text = screw_preload(torque_nm, d, p, mu_lo, slot_mm / 2.0)
    fp = PROOF_LOAD_N[d]
    tail = f"FM,max：{fx_text}（μ = {mu_lo:g}，B 级下端；头下摩擦半径取槽宽一半 {slot_mm / 2:g}）"
    if fm_max > fp:
        out.append(Check("strap_bolt_tension", FAIL, f"螺钉拉伸不行：FM,max = {fm_max:.1f} N > 保证载荷 Fp = {fp:g} N（M{d} 8.8 级）；{tail}"))
    else:
        out.append(Check("strap_bolt_tension", UNKNOWN, f"螺钉拉伸判不了：FM,max = {fm_max:.1f} N ≤ Fp = {fp:g} N，但拧紧扭转留在螺钉里的应力"
                                                        f"没有原文出处可算；{tail}"))
    # 压板弯曲
    bh = b_mm + pad_mm / 2.0
    m = fm_max * a_mm * bh / (a_mm + bh)
    sigma = 6.0 * m / ((width_mm - slot_mm) * t_mm ** 2)
    reh = _strap_value("strap_bending", "ReH" if t_mm <= 16 else "ReH,16–40")      # 族表输入（arvedi-en10025-2）
    calc = (f"M = FM,max·a·(b + Dp/2)/(a + b + Dp/2) = {fm_max:.1f}×{a_mm:g}×{bh:g}/({a_mm:g} + {bh:g}) = {m:.0f} N·mm；"
            f"σ = 6·M/((B − B1)·t²) = 6×{m:.0f}/(({width_mm:g} − {slot_mm:g})×{t_mm:g}²) = {sigma:.1f} MPa，ReH = {reh:g} MPa"
            f"（S355J2，t {'≤' if t_mm <= 16 else '>'} 16）")
    if sigma > reh:
        out.append(Check("strap_bending", FAIL, f"压板弯曲不行：{calc}"))
    else:
        out.append(Check("strap_bending", UNKNOWN, f"压板弯曲判不了（没有安全系数、许用应力的原文，只知道不先屈服）：{calc}"))
    return out


# 紧固件（族表 sources 的标题手工录入，代码与标题的一致由测试核对）
# engineersedge-iso4762：内六角圆柱头螺钉长度系列。所用二手表 M12 上限 120（ISO 4762 原文 M12 可能有更长规格，没核对原文，
# 按表上限偏保守）
ISO4762_LENGTHS = {
    8: (12, 16, *range(20, 71, 5), 80), 10: (16, *range(20, 71, 5), 80, 90, 100),
    12: (*range(20, 71, 5), *range(80, 121, 10)), 16: (*range(25, 71, 5), *range(80, 161, 10))}
DIN6379_STUDS = {                                                     # norelem-07030：双头螺柱 (L, B1, B2)
    8: ((40, 11, 20), (63, 11, 40), (80, 11, 50), (100, 11, 63), (125, 11, 75), (160, 11, 100)),
    10: ((50, 13, 25), (80, 13, 50), (100, 13, 75), (125, 13, 75), (160, 13, 100), (200, 13, 125)),
    12: ((50, 15, 25), (63, 15, 32), (80, 15, 50), (100, 15, 63), (125, 15, 75), (160, 15, 100), (200, 15, 125)),
    16: ((63, 19, 32), (80, 19, 50), (100, 19, 63), (125, 19, 75), (160, 19, 100), (200, 19, 125), (250, 19, 160),
         (315, 19, 180), (350, 19, 200), (500, 20, 315))}
DIN6379_CLASS = {8: "10.9", 10: "10.9", 12: "10.9", 16: "8.8"}       # norelem-07030：M6–M12 10.9，M14–M36 8.8
ISO4032_NUT = {8: (13.0, 6.8), 10: (16.0, 8.4), 12: (18.0, 10.8), 14: (21.0, 12.8), 16: (24.0, 14.8)}   # wermac-iso4032：(s, m) 最大
ENGAGE_BASE = 1.0                                                     # bossard-f039：8.8 级粗牙拧进 S235 一行 1.0d
STEP_NO_RISER_MM = 10.0                                               # clamp_strap_heel R3：台阶不超过它不加等高支承


def screw_length(d: int, need_mm: float) -> float | None:
    """ISO 4762 长度系列里不小于 need 的最短一档；没有 None"""
    return next((float(x) for x in ISO4762_LENGTHS.get(d, ()) if x >= need_mm - 1e-9), None)


@dataclass(frozen=True)
class Fastener:
    kind: str                                   # screw 内六角圆柱头螺钉；stud 双头螺柱 + 螺母
    length_mm: float
    engage_mm: float                            # 拧进底板的长度
    strength_class: str
    text: str


def strap_fastener(d: int, grip_mm: float) -> tuple[Fastener | None, str]:
    """clamp_strap_heel R5 的紧固件长度：g = z + t；螺钉 ISO 4762 不小于 g + 1.0d 的最短一档；没有就用 DIN 6379 螺柱 + ISO 4032 螺母，
    L − B1 ≥ g + m 且 L − B1 − B2 < g 的最短一档"""
    need = grip_mm + ENGAGE_BASE * d
    ls = screw_length(d, need)
    if ls is not None:
        return Fastener("screw", ls, ls - grip_mm, "8.8",
                        f"M{d}×{ls:g} 内六角圆柱头螺钉（ISO 4762，8.8 级）：夹持长度 g = z + t = {grip_mm:.4g}，"
                        f"长取系列里不小于 g + 1.0d = {need:.4g} 的最短一档，拧进底板 {ls - grip_mm:.4g} mm（R5）"), ""
    nut = ISO4032_NUT.get(d)
    if nut is None or d not in DIN6379_STUDS:
        return None, (f"夹持长度 {grip_mm:.4g} mm 要 M{d} 螺钉长不小于 {need:.4g}，超过所用 ISO 4762 二手表的上限（原文未核对，偏保守），"
                      f"螺柱、螺母表里也没有 M{d}（R5）")
    m = nut[1]
    for L, b1, b2 in DIN6379_STUDS[d]:
        if L - b1 >= grip_mm + m - 1e-9 and L - b1 - b2 < grip_mm - 1e-9:
            return Fastener("stud", float(L), float(b1), DIN6379_CLASS[d],
                            f"M{d}×{L:g} 双头螺柱（DIN 6379，诺瑞勒 07030，目录 {DIN6379_CLASS[d]} 级）+ ISO 4032 六角螺母（对边 {nut[0]:g}、高 {m:g}，不低于 8 级，不加垫圈）："
                            f"短螺纹端 B1 = {b1:g} 拧进底板；L − B1 = {L - b1:g} ≥ g + m = {grip_mm:.4g} + {m:g}，"
                            f"螺纹从 L − B1 − B2 = {L - b1 - b2:g} 起、低于压板顶面 {grip_mm:.4g}；力矩与拉伸按 8.8 级保证载荷算（螺柱 {DIN6379_CLASS[d]} 偏保守）（R5）"), ""
    longest = max(L - b1 for L, b1, _ in DIN6379_STUDS[d])
    return None, (f"夹持长度 g = z + t = {grip_mm:.4g} mm：ISO 4762 螺钉按所用二手表最长 {max(ISO4762_LENGTHS.get(d, (0,))):g}，"
                  f"DIN 6379 螺柱伸出底板最长 {longest:g} < g + 螺母高 {grip_mm + m:.4g}（R5），生成不了")


# ---- 等高支承（族 riser_block_grid，ADR-0260 S5）----
RISER_FAMILY = "riser_block_grid"
RISER_H_MAX_MM = 200.0


def riser_min_height(d: int) -> float:
    """riser_block_grid R2：max(tb + 头高 + 0.5, 2d, 20) 向上圆整到 5，tb = d（顶面螺纹孔深 2d 要放得下；
    中间孔与两头沉孔相距一个孔距，不干涉，不另加条件）"""
    return _ceil5(max(d + SHCS_HEAD_MM[d][1] + 0.5, 2.0 * d, 20.0))


def riser_block(height_mm: float, plate: Mapping) -> Made:
    """按要垫的高度生成一块等高支承（族 riser_block_grid）。元件 x 方向三个孔位：两头装块螺钉，中间顶面一个螺纹孔（不做定位孔；
    元件格式要求 grid_top 写定位孔直径，照底板写只为合格式）。安装孔原点在第一颗螺钉，第二颗在 +2·孔距"""
    fid = RISER_FAMILY
    pl, th, d = _plate_thread(plate)
    if d is None or d not in SHCS_HEAD_MM or d not in ISO4762_LENGTHS:
        return Made(None, f"底板孔系螺纹 {th} 不在螺钉头、长度表里，生成不了")
    if abs(pl.px - pl.py) > 1e-9:
        return Made(None, f"底板孔距 x {pl.px:g}、y {pl.py:g} 不等，本族这一版不生成")
    pitch = pl.px
    H = float(height_mm)
    hmin = riser_min_height(d)
    if not (math.isfinite(H) and hmin - 1e-9 <= H <= RISER_H_MAX_MM + 1e-9 and abs(H / 5.0 - round(H / 5.0)) < 1e-9):
        return Made(None, f"等高支承高 {height_mm} mm 要是 5 的倍数、在 {hmin:g}–{RISER_H_MAX_MM:g} 之间（R2），生成不了")
    dk = SHCS_HEAD_MM[d][0]
    tb = float(d)
    ls = screw_length(d, tb + ENGAGE_BASE * d)                                    # R1
    if ls is None:
        return Made(None, f"M{d} 螺钉长度系列里没有不小于 {tb + d:g} 的（R1），生成不了")
    L = _ceil5(2.0 * pitch + 4.0 * d)                                            # R1
    W = _ceil5(4.0 * d)                                                          # R1
    tap = 2.0 * d                                                                # R2：顶面攻 2d
    params = {
        "element_kind": _given("support_block", f"{fid}：种类支承块（种类功能表 support_block 基本行），顶面一个孔位可再装件"),
        "layer": _given("base", "按种类定（ADR-0177 第 2 条）：支承块，基础层"),
        "material": _design("steel", fid, "R3"),
        "thread": _given(th, f"{fid}：照底板孔系螺纹（{plate['id'].rsplit('.', 1)[-1]}），装块螺钉和顶面螺纹孔"),
        "length_mm": _design(L, fid, "R1"),
        "width_mm": _design(W, fid, "R1"),
        "height_mm": _design(H, fid, "R2"),
    }
    key = json.dumps({k: v["value"] for k, v in sorted(params.items())}, sort_keys=True, ensure_ascii=False)
    fp = hashlib.sha256(key.encode("utf-8")).hexdigest()[:10]
    model = f"RB-M{d}-{L:g}x{W:g}x{H:g}-{fp}"
    mount = {"id": "mount", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary",
             "frame": {"origin_mm": [_r1(-pitch), 0.0, 0.0], "axis": [0.0, 0.0, -1.0]},
             "spec": {"role": _given("mount", "块底面，压在孔系底板顶面上"),
                      "mount_kind": _given("screw", f"{fid} R1：两颗内六角螺钉从顶面深沉孔拧进孔网"),
                      "thread": _given(th, f"{fid}：照底板孔系螺纹"),
                      "positions_mm": [[0.0, 0.0], [_r1(2.0 * pitch), 0.0]]}}
    gspec = pl.port["spec"]
    if not all(isinstance(gspec.get(k), Mapping) for k in ("locating_bore_diameter_mm", "thread")):
        return Made(None, "底板孔网端口没写定位孔直径或螺纹，顶面孔照不了底板（R2），生成不了")
    copied = {k: json.loads(json.dumps(gspec[k], ensure_ascii=False)) for k in ("locating_bore_diameter_mm", "thread")}
    for k, v in copied.items():                                                   # 照底板孔网，出处照抄并写明
        src = v.setdefault("source", {})
        if isinstance(src, dict):
            add = (f"{fid} R2：元件格式要求孔网写定位孔直径，照底板 {plate['id'].rsplit('.', 1)[-1]} 写只为合格式；"
                   "这个孔只有螺纹、没有定位孔，不能插定位销" if k == "locating_bore_diameter_mm" else
                   f"{fid} R2：顶面螺纹孔照底板 {plate['id'].rsplit('.', 1)[-1]} 的螺纹")
            src["note"] = f"{src['note']}；{add}" if src.get("note") else add
    copied["locating_bore_diameter_mm"]["condition"] = "只为合元件格式：孔里没有定位孔，只能装靠螺纹拧进去的件"
    top = {"id": "grid_top", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary",
           "frame": {"origin_mm": [0.0, 0.0, _r1(H)], "axis": [0.0, 0.0, 1.0]},
           "spec": {"role": _given("grid", f"{fid} R2：顶面中间一个螺纹孔，正对底板的孔"),
                    "pitch_x_mm": _given(pitch, f"{fid}：照底板孔距"), "pitch_y_mm": _given(pitch, f"{fid}：照底板孔距"),
                    "count_x": _given(1, f"{fid} R2：一个孔"), "count_y": _given(1, f"{fid} R2：一个孔"), **copied}}
    text = (f"钢块 S355J2，长 {L:g} × 宽 {W:g} × 高 {H:g} mm；两颗 M{d} 内六角螺钉沿长度相距 {2 * pitch:g}，"
            f"沉孔径 {dk + 2:g} 从顶面开到离底面 {tb:g}，通孔 {d + 1:g}，螺钉 M{d}×{ls:g}（ISO 4762 8.8 级，拧进底板 {ls - tb:g} mm）；"
            f"顶面中间一个 M{d} 螺纹孔（不做定位孔，只装靠螺纹拧进去的件，如 02040 支承钉，不能插定位销），攻深 {tap:g}、再下接 {d + 1:g} 通孔"
            f"{'（螺纹通到底）' if H <= tap + 1e-9 else ''}；"
            "受压承载、装块螺钉拉力没有出处，不算")
    comp = {"id": f"fixture_element.fap-design.{model.lower()}", "category": "fixture_element", "vendor": VENDOR,
            "model": model, "status": "design", "license": "open", "params": params, "ports": [mount, top],
            "envelope": E._envelope(L, W, H),
            "note": f"问渠自研设计件（ADR-0260 S5，族 {fid}），未经实物验证：{text}"}
    return Made(comp, f"按族 {fid} 生成 {model}：{text}")


# ---- 窄等高支承（族 riser_block_rear，ADR-0260 S11）：只配按零件开孔的底板 ----
REAR_FAMILY = "riser_block_rear"
REAR_WALL_MM = 3.0                              # R1：螺纹孔、沉孔之间的最小壁厚


def rear_steps(d: int, pitch: float) -> tuple[float, float]:
    """riser_block_rear R1：支承钉孔到第一颗装块螺钉、第一颗到第二颗的距离，取孔位格的最小整数倍"""
    dcb = SHCS_HEAD_MM[d][0] + 2.0
    s1 = max((d + 1.0) / 2.0 + dcb / 2.0 + REAR_WALL_MM, 2.0 * d)
    s2 = max(dcb + REAR_WALL_MM, 2.0 * d)
    return pitch * math.ceil(s1 / pitch - 1e-9), pitch * math.ceil(s2 / pitch - 1e-9)


def riser_block_rear(height_mm: float, plate: Mapping) -> Made:
    """窄等高支承：顶面螺纹孔靠一头，两颗装块螺钉一前一后排在它后面（元件 +x 指向支承钉那头），宽只有 4d。高、孔深同 riser_block_grid"""
    base = riser_block(height_mm, plate)                                         # 高、螺纹、出处的判断都一样
    if base.comp is None:
        return base
    fid = REAR_FAMILY
    pl, _th, d = _plate_thread(plate)
    c = json.loads(json.dumps(base.comp, ensure_ascii=False))
    s1, s2 = rear_steps(d, pl.px)
    H, W = float(height_mm), _ceil5(3.0 * d + 2.0)                               # R1：和压板同宽（clamp_strap_heel R2）
    L = _ceil5(4.0 * d + s1 + s2)
    xt = L / 2.0 - 2.0 * d                                                       # 顶面螺纹孔离前端 2d
    p = c["params"]
    p["length_mm"], p["width_mm"], p["height_mm"] = _design(L, fid, "R1"), _design(W, fid, "R1"), _design(H, fid, "R2")
    p["material"] = _design("steel", fid, "R2")
    p["element_kind"] = _given("support_block", f"{fid}：种类支承块，顶面一个孔位可再装件")
    key = json.dumps({"family": fid, **{k: v["value"] for k, v in sorted(p.items())}}, sort_keys=True, ensure_ascii=False)
    fp = hashlib.sha256(key.encode("utf-8")).hexdigest()[:10]
    model = f"RR-M{d}-{L:g}x{W:g}x{H:g}-{fp}"
    mount, top = c["ports"]
    mount["frame"]["origin_mm"] = [_r1(xt - s1 - s2), 0.0, 0.0]
    mount["spec"]["positions_mm"] = [[0.0, 0.0], [_r1(s2), 0.0]]
    mount["spec"]["mount_kind"] = _given("screw", f"{fid} R1：两颗内六角螺钉从顶面深沉孔拧进底板")
    top["frame"]["origin_mm"] = [_r1(xt), 0.0, _r1(H)]
    dk, tb = SHCS_HEAD_MM[d][0], float(d)
    ls = screw_length(d, tb + ENGAGE_BASE * d)
    text = (f"钢块 S355J2，长 {L:g} × 宽 {W:g} × 高 {H:g} mm；顶面 M{d} 螺纹孔离前端 {2 * d:g}，攻深 {2 * d:g}、再下接 {d + 1:g} 通孔（不做定位孔）；"
            f"两颗 M{d}×{ls:g} 内六角螺钉（ISO 4762 8.8 级）排在它后面 {s1:g}、{s1 + s2:g} mm 处，沉孔径 {dk + 2:g} 从顶面开到离底面 {tb:g}，通孔 {d + 1:g}；"
            "受压承载、装块螺钉拉力没有出处，不算")
    c |= {"id": f"fixture_element.fap-design.{model.lower()}", "model": model, "envelope": E._envelope(L, W, H),
          "note": f"问渠自研设计件（ADR-0260 S11，族 {fid}），未经实物验证：{text}"}
    return Made(c, f"按族 {fid} 生成 {model}：{text}")


# ---- 按零件开孔的底板（族 drilled_base_plate，ADR-0260 S11）----
DRILL_FAMILY = "drilled_base_plate"
DRILL_ID = A.DRILL_PREFIX
DRILL_HEEL_MM = 50.0                            # 压板后端支承离螺钉的档距


DRILL_PITCH_MM = 25.0                           # R1
DRILL_LENGTHS = tuple(range(300, 1201, 100))    # R1
DRILL_WIDTHS = tuple(range(200, 601, 100))      # R1
DRILL_T_MM = 50.0                               # R2


def is_drilled(plate: Mapping) -> bool:
    return str(plate.get("id", "")).startswith(DRILL_ID)


def drill_size(lx: float, wy: float) -> tuple[int, int] | None:
    """R1：装得下 lx × wy 的最小一档（长边放长向）；系列里没有返回 None"""
    a, b = max(lx, wy), min(lx, wy)
    ok = [(L, W) for L in DRILL_LENGTHS for W in DRILL_WIDTHS if L >= W and L >= a - 1e-6 and W >= b - 1e-6]
    return min(ok, key=lambda s: (s[0] * s[1], s[0]), default=None)


def drilled_plate(length: int, width: int, ref: Mapping) -> Made:
    """按零件开孔的底板（族 drilled_base_plate）的毛坯加候选孔位格；ref：同螺纹的目录孔系底板，螺纹、定位孔直径照它。
    真正要加工的孔由 drilled_holes 按拼好的夹具给"""
    fid = DRILL_FAMILY
    pl, th, d = _plate_thread(ref)
    if d is None:
        return Made(None, f"参照底板孔系螺纹 {th} 认不出，生成不了")
    if length not in DRILL_LENGTHS or width not in DRILL_WIDTHS or length < width:
        return Made(None, f"{length} × {width} 不在外形系列里（R1），生成不了")
    p = DRILL_PITCH_MM
    edge = p * math.ceil(2.0 * d / p - 1e-9)                                     # R2：孔中心到板边不小于 2d
    nx, ny = int((length - 2 * edge) // p) + 1, int((width - 2 * edge) // p) + 1
    top = json.loads(json.dumps(pl.port, ensure_ascii=False))
    top["frame"]["origin_mm"] = [_r1(-(nx - 1) * p / 2), _r1(-(ny - 1) * p / 2), DRILL_T_MM]
    spec = top["spec"]
    spec["pitch_x_mm"], spec["pitch_y_mm"] = _design(p, fid, "R1"), _design(p, fid, "R1")
    spec["count_x"], spec["count_y"] = _design(nx, fid, "R1"), _design(ny, fid, "R1")
    model = f"DBP-M{d}-{length}x{width}x{DRILL_T_MM:g}"
    text = f"钢板 S355J2，长 {length} × 宽 {width} × 厚 {DRILL_T_MM:g} mm，只加工用得着的 {th} 孔（位置见开孔表）；板的变形、装到机床上的方式没有校核"
    comp = {"id": f"fixture_element.fap-design.{model.lower()}", "category": "fixture_element", "vendor": VENDOR,
            "model": model, "status": "design", "license": "open",
            "params": {"element_kind": _given("base_plate", f"{fid}：种类底板"), "layer": _given("base", "按种类定（ADR-0177 第 2 条）：底板，基础层"),
                       "material": _design("steel", fid, "R2"), "length_mm": _design(float(length), fid, "R1"),
                       "width_mm": _design(float(width), fid, "R1"), "height_mm": _design(DRILL_T_MM, fid, "R2")},
            "ports": [top], "envelope": E._envelope(float(length), float(width), DRILL_T_MM),
            "note": f"问渠自研设计件（ADR-0260 S11，族 {fid}），未经实物验证：{text}"}
    return Made(comp, f"按族 {fid} 生成 {model}：{text}")


@dataclass(frozen=True)
class DrillHole:
    no: str
    x_mm: float                                 # 从板左下角量起
    y_mm: float
    thread: str
    depth_mm: float                             # 螺纹有效深度
    bore_mm: float | None                       # 孔口同轴定位孔直径，不要定位孔 None
    cell: tuple
    used_by: str


def drilled_holes(plate: Mapping, uses) -> tuple[list[DrillHole], list[str]]:
    """开孔表：uses = [(孔位格号, 要不要定位孔, 装什么)]；返回 (孔, 不合 R2 的说明)。按 y、x 排号"""
    pl, th, d = _plate_thread(plate)
    bore = A.nominal(pl.port["spec"].get("locating_bore_diameter_mm"))
    got: dict[tuple, list] = {}
    for cell, need_bore, who in uses:
        h = got.setdefault((round(cell[0], 4), round(cell[1], 4)), [False, []])
        h[0] = h[0] or need_bore
        if who not in h[1]:
            h[1].append(who)
    out = []
    for k, (cell, (nb, who)) in enumerate(sorted(got.items(), key=lambda kv: (kv[0][1], kv[0][0])), 1):
        x, y = pl.hole(*cell)
        out.append(DrillHole(f"H{k}", _r1(x + pl.L / 2), _r1(y + pl.W / 2), th, 2.0 * d, bore if nb else None, cell, "、".join(who)))
    bad = []
    for i, a in enumerate(out):
        if min(a.x_mm, a.y_mm, pl.L - a.x_mm, pl.W - a.y_mm) < 2.0 * d - 1e-6:
            bad.append(f"{a.no} 中心离板边不到 2d = {2 * d} mm")
        for b in out[i + 1:]:
            gap = math.hypot(a.x_mm - b.x_mm, a.y_mm - b.y_mm) - d
            if gap < d - 1e-6:
                bad.append(f"{a.no} 和 {b.no} 孔边相距 {gap:.3g} mm，不到 1.0d = {d} mm")
    return out, bad


# ---- 小孔距过渡板（族 small_pitch_adapter_plate，ADR-0260 S9）----
ADAPTER_FAMILY = "small_pitch_adapter_plate"
ADAPTER_BASE = ("M12", 50.0)                    # R1：只给这种底板
ADAPTER_THREAD_D = 8                            # R1
ADAPTER_COUNTS = ((6, 4), (8, 6))               # R1：两档，顶面孔数（x、y）


def adapter_plate(base: Mapping, size: int) -> Made:
    """小孔距过渡板（族 small_pitch_adapter_plate）：铺在 M12、孔距 50 的底板上，顶面 M8、孔距 25。base：底板；size：第几档（0、1）。
    元件原点在板底面中心；grid_top 是顶面小孔网，mount 是四颗装板螺钉（正对底板孔网）"""
    fid = ADAPTER_FAMILY
    pl, th, d = _plate_thread(base)
    if th != ADAPTER_BASE[0] or abs(pl.px - ADAPTER_BASE[1]) > 1e-9 or abs(pl.py - ADAPTER_BASE[1]) > 1e-9:
        return Made(None, f"底板孔网 {th}、孔距 {pl.px:g} × {pl.py:g}：过渡板只给 {ADAPTER_BASE[0]}、孔距 {ADAPTER_BASE[1]:g} 的底板（R1），生成不了")
    bore0 = pl.port["spec"].get("locating_bore_diameter_mm")
    if not isinstance(bore0, Mapping) or abs(float(bore0.get("nominal", bore0.get("value", 0))) - d) > 1e-9:
        return Made(None, f"底板孔口定位孔直径不是 {d} mm（或没写），过渡板的 Ø{d} 圆柱销插不了（R2），生成不了")
    if not 0 <= size < len(ADAPTER_COUNTS):
        return Made(None, f"过渡板只有 {len(ADAPTER_COUNTS)} 档（R1），没有第 {size} 档")
    nx, ny = ADAPTER_COUNTS[size]
    p, dt = pl.px / 2.0, ADAPTER_THREAD_D
    L, W = nx * p, ny * p                                                         # R1
    if L > pl.L + 1e-9 or W > pl.W + 1e-9:
        return Made(None, f"过渡板 {L:g} × {W:g} 比底板 {pl.L:g} × {pl.W:g} 大，生成不了")
    dk, hk = SHCS_HEAD_MM[d]
    tb = float(d)
    T = _ceil5(max(tb + hk + 0.5, 2.0 * dt))                                      # R3
    ls = screw_length(d, tb + ENGAGE_BASE * d)                                    # R2
    if ls is None:
        return Made(None, f"M{d} 螺钉长度系列里没有不小于 {tb + d:g} 的（R2），生成不了")
    sx, sy = (nx - 2) * p, (ny - 2) * p                                           # R2：四颗装板螺钉相距
    pins = ((0.0, -sy / 2), (0.0, sy / 2)) if size == 0 else ((-sx / 2, 0.0), (sx / 2, 0.0))
    small = f"M{dt}"
    params = {
        "element_kind": _given("connection_plate", f"{fid}：种类转接板（种类功能表 connection_plate 基本行），顶面当小孔距底板用"),
        "layer": _design("base", fid, "R2"),
        "material": _design("steel", fid, "R4"),
        "thread": _given(th, f"{fid}：照底板孔系螺纹（{base['id'].rsplit('.', 1)[-1]}），装板螺钉"),
        "length_mm": _design(L, fid, "R1"),
        "width_mm": _design(W, fid, "R1"),
        "height_mm": _design(T, fid, "R3"),
    }
    key = json.dumps({**{k: v["value"] for k, v in sorted(params.items())}, "top": [small, p, nx, ny]}, sort_keys=True, ensure_ascii=False)
    fp = hashlib.sha256(key.encode("utf-8")).hexdigest()[:10]
    model = f"AP-M{d}-{small}-{L:g}x{W:g}x{T:g}-{fp}"
    mount = {"id": "mount", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary",
             "frame": {"origin_mm": [_r1(-sx / 2), _r1(-sy / 2), 0.0], "axis": [0.0, 0.0, -1.0]},
             "spec": {"role": _given("mount", "板底面，压在大孔距底板顶面上"),
                      "mount_kind": _given("screw", f"{fid} R2：四颗内六角螺钉从顶面沉孔拧进底板孔网，另插两个圆柱销定位"),
                      "thread": _given(th, f"{fid}：照底板孔系螺纹"),
                      "positions_mm": [[0.0, 0.0], [_r1(sx), 0.0], [0.0, _r1(sy)], [_r1(sx), _r1(sy)]]}}
    bore = _design(float(dt), fid, "R3")
    bore["condition"] = "只为合元件格式：孔里没有定位孔，只能装靠螺纹拧进去的件"
    top = {"id": "grid_top", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary",
           "frame": {"origin_mm": [_r1(-(nx - 1) * p / 2), _r1(-(ny - 1) * p / 2), _r1(T)], "axis": [0.0, 0.0, 1.0]},
           "spec": {"role": _given("grid", f"{fid} R1：顶面小孔距孔网"),
                    "pitch_x_mm": _design(p, fid, "R1"), "pitch_y_mm": _design(p, fid, "R1"),
                    "count_x": _design(nx, fid, "R1"), "count_y": _design(ny, fid, "R1"),
                    "thread": _design(small, fid, "R1"), "locating_bore_diameter_mm": bore}}
    text = (f"钢板 S355J2，长 {L:g} × 宽 {W:g} × 厚 {T:g} mm；顶面 {nx} × {ny} 个 {small} 螺纹孔，孔距 {p:g}，攻深 {2 * dt:g}、下接 {dt + 1:g} 通孔"
            f"（不做定位孔，不能插定位销）；四颗 M{d}×{ls:g} 内六角螺钉（ISO 4762 8.8 级）装在底板上，相距 {sx:g} × {sy:g}，沉孔径 {dk + 2:g} 开到离底面 {tb:g}、"
            f"通孔 {d + 1:g}，螺钉在四个 {small} 孔正中间；两个 Ø{d} 圆柱销在 {'、'.join(f'({x:g}, {y:g})' for x, y in pins)}（板中心起算）；"
            "装板螺钉受力、板变形没有校核")
    comp = {"id": f"fixture_element.fap-design.{model.lower()}", "category": "fixture_element", "vendor": VENDOR,
            "model": model, "status": "design", "license": "open", "params": params, "ports": [mount, top],
            "envelope": E._envelope(L, W, T),
            "note": f"问渠自研设计件（ADR-0260 S9，族 {fid}），未经实物验证：{text}"}
    return Made(comp, f"按族 {fid} 生成 {model}：{text}")


@dataclass(frozen=True)
class StrapMade:
    comp: dict | None
    why: str
    checks: tuple[Check, ...] = ()
    pad: str | None = None                      # 后端用的支承钉（库里件 id）
    foot: tuple | None = None                   # 阶梯脚（元件坐标长方体 (lo, hi)，strap_foot_box），包络格式放不下偏心的块
    riser: dict | None = None                   # 后端的等高支承（族 riser_block_grid 生成的元件），没有 None
    riser_box: tuple | None = None              # 等高支承在压板元件坐标里的长方体 (lo, hi)
    fastener: Fastener | None = None            # 压紧螺钉或螺柱（R5）
    tops: tuple = ()                            # 压板顶面以上露出的螺柱、调高螺钉（元件坐标长方体），系列压板才有（ADR-0260 S16）
    heel_d: float | None = None                 # 后端受力面直径：系列压板是调高螺钉脚端；None 时取支承钉工作面直径
    setting: dict | None = None                 # 系列压板调到哪：{body, a, z, p, landing, hr, stud, landings, studs}（ADR-0260 S16）

    def heel_dia(self, pool: Mapping) -> float | None:
        """后端受力面直径（算压板的力要用）；支承钉不在 pool 里返回 None"""
        return self.heel_d if self.heel_d is not None else _num_param(pool[self.pad], "contact_diameter_mm") if self.pad in pool else None

    def extra_parts(self) -> dict[str, int]:
        """每件压板要另领、另做的件：{id: 件数}（支承钉 1；有等高支承再加 1）。清单合并时乘压板件数"""
        out = {self.pad: 1} if self.pad else {}
        if self.riser is not None:
            out[self.riser["id"]] = out.get(self.riser["id"], 0) + 1
        return out


def _plate_thread(plate: Mapping) -> tuple[A.Plate, str | None, int | None]:
    pl = A.plate_info(plate)
    th = pl.port["spec"].get("thread", {}).get("value") if isinstance(pl.port["spec"].get("thread"), Mapping) else None
    return pl, th, (thread_d(th) if th else None)


def heel_pads(pads, thread: str) -> list[tuple[float, float, str]]:
    """R3：库里能拧进孔网的平面支承钉 → [(高 Hs, 工作面直径 Dp, id)]，按高从高到低、同高按 id"""
    out = []
    for c in (pads.values() if isinstance(pads, Mapping) else pads):
        p = c.get("params", {})
        if _num_param(c, "element_kind") != "rest_pad" or _num_param(c, "contact_shape") != "flat":
            continue
        mount = next((q for q in c.get("ports", []) if q.get("id") == "mount"), None)
        mth = mount["spec"].get("thread", {}).get("value") if mount and isinstance(mount["spec"].get("thread"), Mapping) else None
        if mount is None or (mount["spec"].get("mount_kind") or {}).get("value") != "thread":
            continue                                     # 只收自己拧进孔的（与孔同轴）；螺钉穿过去、安装孔偏心的（02390）后端对不正
        h, dp = A._num(c, "height_mm") if "height_mm" in p else None, _num_param(c, "contact_diameter_mm")
        if mth != thread or not isinstance(h, (int, float)) or not isinstance(dp, (int, float)) or not (h > 0 and dp > 0):
            continue
        out.append((float(h), float(dp), c["id"]))
    return sorted(out, key=lambda r: (-r[0], r[2]))


def heel_support(z: float, pads: list, d: int) -> tuple[tuple | None, str]:
    """R3 后端支承：返回 ((Hs, Dp, 支承钉 id, 等高支承高 hr 或 0), "") 或 (None, 原因)。pads 为 heel_pads 的结果"""
    cands = [r for r in pads if r[0] <= z + 1e-9]
    if not cands:
        return None, f"库里没有高不超过压紧点高度 {z:.4g} mm、平面工作面且给了工作面直径的支承钉（R3）"
    hs, dp, pad = cands[0]
    if z - hs <= STEP_NO_RISER_MM + 1e-9:
        return (hs, dp, pad, 0.0), ""
    hmin = riser_min_height(d)
    for hs2, dp2, pad2 in cands:                                                  # 支承钉从高到低
        hr = 5.0 * math.floor((z - hs2) / 5.0 + 1e-9)
        if hmin - 1e-9 <= hr <= RISER_H_MAX_MM + 1e-9:
            return (hs2, dp2, pad2, hr), ""
    if z - hs <= STRAP_T_MAX_MM + 1e-9:                                           # 退回：不加等高支承，台阶不大于板厚
        return (hs, dp, pad, 0.0), ""
    return None, (f"库里最高的支承钉 {pad.rsplit('.', 1)[-1]} 高 {hs:g} mm，加等高支承（{hmin:g}–{RISER_H_MAX_MM:g} mm）也垫不到 "
                  f"{z:.4g} mm 下 5 mm 以内，台阶 {z - hs:.4g} mm 超过板厚上限 {STRAP_T_MAX_MM:g}（R3、R6）")


def clamp_strap(height_mm: float, reach_mm: float | None, plate: Mapping, pads, force_need_n: float | None = None,
                k_min: int = 1) -> StrapMade:
    """按需求生成一件压板（族 clamp_strap_heel）。height_mm：压紧点离底板顶面；reach_mm：螺钉离压紧点至少多远（缺口反推的
    reach，None = 底板上没有空孔）；plate：底板（取孔系螺纹、孔距）；pads：库里的元件（挑后端支承钉，R3）；
    force_need_n：需求的夹紧力下限（没有就不比）。k_min：后端支承从第几个孔数起（R4 允许 1 到 STRAP_K_MAX；默认 1，
    拼装时两件压板的后端等高支承挨得太近，可以让一件往后数，ADR-0260 S5）。元件 +x 指向鼻端；安装孔第一个是压紧螺钉、第二个是支承钉（或其下等高支承的中间孔），
    有等高支承时再加它的两颗装块螺钉的孔（垂直于压板方向各一个孔距）。等高支承、支承钉另列（StrapMade.extra_parts）"""
    from engine.result import FAIL, PASS
    fid = STRAP_FAMILY
    pl, th, d = _plate_thread(plate)
    if d is None or d not in PROOF_LOAD_N or d not in ISO261_COARSE:
        return StrapMade(None, f"底板孔系螺纹 {th} 不在出处表（M8–M16）里，生成不了")
    if abs(pl.px - pl.py) > 1e-9:
        return StrapMade(None, f"底板孔距 x {pl.px:g}、y {pl.py:g} 不等，本族这一版不生成（转过 90° 支承钉孔对不上）")
    pitch = pl.px
    if reach_mm is None:
        return StrapMade(None, "需求没给螺钉到压紧点的距离（底板上零件外面没有空孔，R1），生成不了")
    z = round(float(height_mm), 6)                                               # 不粗圆整：搜索按 1e-9 比高度
    if not (math.isfinite(z) and z > 0 and math.isfinite(reach_mm) and reach_mm > 0):
        return StrapMade(None, f"压紧点高度 {height_mm}、螺钉到压紧点距离 {reach_mm} 要为正，生成不了")
    slot = d + 2.0                                                               # R2
    e2 = float(d)                                                                # R2
    land, land_w = LAND_MM[d], LAND_W_MM[d]                                      # R9：凸台长、宽
    zb = round(z + LAND_H_MM, 6)                                                 # R9：板体底面高
    width = _ceil5(slot + 2.0 * d)                                               # R2
    a = _ceil5(max(float(reach_mm), e2 + slot / 2.0 + d))                        # R1
    heel, hwhy = heel_support(zb, heel_pads(pads, th), d)                         # R3
    if heel is None:
        return StrapMade(None, hwhy + "，生成不了")
    hs, dp, pad, hr = heel
    riser = None
    if hr > 0:
        rm = (riser_block_rear if is_drilled(plate) else riser_block)(hr, plate)     # 按零件开孔的底板配窄的（ADR-0260 S11）
        if rm.comp is None:
            return StrapMade(None, f"后端要 {hr:g} mm 的等高支承，生成不了：{rm.why}")
        riser = rm.comp
    step = round(zb - hr - hs, 6)
    torque, t_text = strap_torque(d, slot)                                       # R5
    why_k = []
    k0, k_step = 1, 1                                                            # R4
    if is_drilled(plate):                                                        # 孔位格细：后端从 50 mm 起、每 50 mm 一档，和标准孔距同样的三档
        k_step = max(1, math.ceil(DRILL_HEEL_MM / pitch - 1e-9))
        k0 = k_step
    for k in range(k0 + (max(1, int(k_min)) - 1) * k_step, STRAP_K_MAX * k_step + 1, k_step):
        b = k * pitch
        if b - dp / 2.0 - e2 < slot / 2.0 - 1e-9:
            why_k.append(f"k = {k}：脚的前端离螺钉 {b - dp / 2 - e2:g} mm < B1/2 = {slot / 2:g}")
            continue
        length = _ceil5(a + land / 2.0 + b + dp / 2.0)
        t = max(STRAP_T_MIN_MM, _ceil5(step))                                    # R6、R3：t ≥ 台阶高
        while t <= STRAP_T_MAX_MM + 1e-9:
            cks = strap_checks(d=d, torque_nm=torque, a_mm=a + land / 2.0, b_mm=b,      # 力、弯曲按鼻端端面（凸台前沿）算：力最小、弯矩最大
                               pad_mm=dp, width_mm=width, slot_mm=slot, t_mm=t,
                               need_force_n=force_need_n)
            if not any(c.status == FAIL for c in cks):
                break
            t += 5.0
        else:
            why_k.append(f"k = {k}：板厚到 {STRAP_T_MAX_MM:g} mm 弯曲仍不行（R6）")
            continue
        if force_need_n is not None and cks[0].status != PASS:
            why_k.append(f"k = {k}：{cks[0].text.split('；')[0]}")
            continue
        break
    else:
        return StrapMade(None, f"后端数到第 {STRAP_K_MAX} 个孔都不行（R4），生成不了：" + "；".join(why_k))
    if step > t + 1e-9:                                                          # R3（t 已取不小于台阶高，这里只是保险）
        return StrapMade(None, f"台阶高 {step:g} mm 大于板厚 {t:g} mm（R3），生成不了")
    fas, fwhy = strap_fastener(d, zb + t)                                         # R5：紧固件长度
    if fas is None:
        return StrapMade(None, fwhy)
    nose, nose_text = strap_nose(d=d, torque_nm=torque, a_mm=a, b_mm=b, pad_mm=dp, slot_mm=slot, slot_len_mm=e2, t_mm=t, width_mm=width, land_mm=land)   # R8
    fm_, _ = screw_preload(torque, d, ISO261_COARSE[d], _strap_value("strap_bolt_tension", "μmin"), slot / 2.0)
    fn_max = fm_ * (b + dp / 2.0) / (a - land / 2.0 + b + dp / 2.0)              # 同 strap_force_max：合力在凸台后沿时最大
    p_land = fn_max / (land * land_w)                                            # R9：凸台平均压强，只写出来，零件能不能受要看零件材料
    foot = length - (a + land / 2.0) - (b - dp / 2.0 - e2)                                      # 脚底长：后端端面到脚的前端
    xb = length / 2.0 - (a + land / 2.0)                                                        # 螺钉轴线离元件中心（+x 指向鼻端）
    heel_top = hr + hs                                                           # 支承钉顶面（脚底）离底板
    fmin, ftext = strap_force_min(d=d, torque_nm=torque, a_mm=a + land / 2.0, b_mm=b, pad_mm=dp)
    bolt = "内六角圆柱头螺钉头" if fas.kind == "screw" else "螺母"
    params = {
        "element_kind": _given("clamp_strap", f"{fid}：种类压板（种类功能表 clamp_strap 基本行）"),
        "layer": _given("holding", "按种类定（ADR-0177 第 2 条）：压紧件，夹持层"),
        "material": _design("steel", fid, "R7"),
        "thread": _given(th, f"{fid}：照底板孔系螺纹（{plate['id'].rsplit('.', 1)[-1]}），压紧螺钉和支承钉"),
        "clamp_height_range_mm": _design([z, z], fid, "R3"),
        "clamp_reach_mm": _design(a, fid, "R1"),
        "width_mm": _design(width, fid, "R2"),
        "length_mm": _design(length, fid, "R4"),
        "height_mm": _design(t, fid, "R6"),
        "strength_class": _design(fas.strength_class, fid, "R5"),
        "max_tightening_torque_nm": _design(torque, fid, "R5"),
    }
    if nose is not None:
        params["nose_width_mm"], params["nose_length_mm"] = _design(nose[0], fid, "R8"), _design(nose[1], fid, "R8")
    params["nose_land_length_mm"], params["nose_land_width_mm"] = _design(land, fid, "R9"), _design(land_w, fid, "R9")
    params["strength_class"]["source"]["note"] += (f"；{fas.text}"
                                                   + (f"；螺母不低于 8 级；力矩与拉伸按 8.8 级保证载荷算（螺柱 {fas.strength_class} 偏保守）" if fas.kind == "stud" else ""))
    params["max_tightening_torque_nm"]["source"]["note"] += f"；{t_text}"
    params["max_tightening_torque_nm"]["condition"] = (f"M{d} {'8.8 级内六角圆柱头螺钉' if fas.kind == 'screw' else '双头螺柱 + 六角螺母（按 8.8 级的保证载荷算）'}，"
                                                       f"螺纹和{bolt}下上油（摩擦 B 级），不加垫圈；超过它最大预紧力可能超过保证载荷")
    params["clamping_force_n"] = dict(_computed(round(fmin, 1), ftext + f"（{fid} strap_clamp_force；计算值、未经实物试验）"),
                                      condition=f"按 {torque:g} N·m 上紧时的下限；螺纹和{bolt}下上油（B 级），{bolt}直接压在压板上",
                                      when={"tightening_torque_nm": torque})
    # 指纹只用支承钉和参数值：等高支承、紧固件都由压紧点高、支承钉、板厚定死（加等高支承前生成的件 id 不变）
    key = json.dumps({"pad": pad, **{k: v["value"] for k, v in sorted(params.items())}}, sort_keys=True, ensure_ascii=False)
    fp = hashlib.sha256(key.encode("utf-8")).hexdigest()[:10]
    model = f"CSH-M{d}-{length:g}x{width:g}x{t:g}-A{a:g}-Z{z:.4g}-{fp}"
    holes = [[0.0, 0.0], [_r1(-b), 0.0]]
    if riser is not None:
        if is_drilled(plate):                                                    # 窄等高支承：两颗装块螺钉顺着压板排在后面
            r1, r2 = rear_steps(d, pitch)
            holes += [[_r1(-b - r1), 0.0], [_r1(-b - r1 - r2), 0.0]]
        else:
            holes += [[_r1(-b), _r1(-pitch)], [_r1(-b), _r1(pitch)]]           # 等高支承转 90°：装块螺钉在支承钉两侧
    port = {"id": "mount", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary",
            "frame": {"origin_mm": [_r1(xb), 0.0, 0.0], "axis": [0.0, 0.0, -1.0]},
            "spec": {"role": _given("mount", "压紧螺钉处：螺钉（螺柱）穿过槽拧进孔网；第二个位置是后端支承钉（或其下等高支承中间）的孔"
                                    + ("，第三、四个是等高支承的装块螺钉孔" if riser is not None else "")),
                     "mount_kind": _given("screw", f"{fid} R5：一颗{'内六角螺钉' if fas.kind == 'screw' else '双头螺柱'}穿过压板的槽拧进孔网；"
                                          f"后面第 {k} 个孔上是{'等高支承 + ' if riser is not None else ''}支承钉（R3、R4）"),
                     "thread": _given(th, f"{fid}：照底板孔系螺纹"),
                     "positions_mm": holes}}
    rbox = None
    if riser is not None:
        rl, rw = float(riser["params"]["length_mm"]["value"]), float(riser["params"]["width_mm"]["value"])
        cx = xb - b
        rbox = (((_r1(cx + 2.0 * d - rl), _r1(-rw / 2.0), 0.0), (_r1(cx + 2.0 * d), _r1(rw / 2.0), _r1(hr))) if is_drilled(plate) else
                ((_r1(cx - rw / 2.0), _r1(-rl / 2.0), 0.0), (_r1(cx + rw / 2.0), _r1(rl / 2.0), _r1(hr))))
    ck_text = "；".join(c.text for c in cks)
    heel_txt = (f"后端搁库里支承钉 {pad.rsplit('.', 1)[-1]}（高 {hs:g}、工作面直径 {dp:g}，另领一件），"
                + (f"支承钉拧在等高支承 {riser['model']}（高 {hr:g}，另做一件，族 {REAR_FAMILY if is_drilled(plate) else RISER_FAMILY}）顶面{'靠前' if is_drilled(plate) else '中间'}的螺纹孔里，等高支承装在"
                   if riser is not None else "拧在")
                + f"螺钉所在孔同一排往后第 {k} 个孔（离螺钉 {b:g} mm）"
                + ("" if riser is None else "，两颗装块螺钉顺着压板排在后面" if is_drilled(plate) else "，两颗装块螺钉在两侧各一个孔距"))
    steps = (f"压板 S355J2，长 {length:g} × 宽 {width:g} × 厚 {t:g} mm；槽宽 {slot:g}、两半圆圆心距 {e2:g}（夹紧时螺钉在槽靠后端一头，"
             f"松开后可往后退 {e2:g} mm），螺钉轴线到压紧点 {a:g} mm，压紧点是鼻端底面凸台的中心、离底板 {z:.4g} mm；凸台前沿与鼻端端面齐平，长 {land:g} × 宽 {land_w:g}、高 {LAND_H_MM:g} mm，"
             f"其余底面不碰零件；凸台平均压强最大 {fn_max:.0f} N ÷ ({land:g}×{land_w:g}) = {p_land:.0f} MPa（压在平面上、整个凸台贴平时；压圆柱面是线接触，不能用这个数；零件受不受得住按零件材料另查）；{nose_text}；"
             f"{heel_txt}；后端底面阶梯脚高 {step:.4g} mm、脚底长 {foot:g} mm（从后端端面起），压板水平；"
             f"压紧用 {fas.text}，不加垫圈，螺纹和{bolt}下上油，按 {torque:g} N·m 上紧")
    comp = {"id": f"fixture_element.fap-design.{model.lower()}", "category": "fixture_element", "vendor": VENDOR,
            "model": model, "status": "design", "license": "open", "params": params, "ports": [port],
            "envelope": strap_envelope(length, width, t, zb),
            "note": (f"问渠自研设计件（ADR-0260 S4、S5，族 {fid}），未经实物验证：{steps}。包络只写板体（离底板 {zb:.4g} 到 {zb + t:.4g} mm）；"
                     f"阶梯脚（元件坐标 x {-length / 2:g} 到 {-length / 2 + foot:.4g}、z {heel_top:g} 到 {zb:.4g}）"
                     + (f"和等高支承（x {rbox[0][0]:g} 到 {rbox[1][0]:g}、y {rbox[0][1]:g} 到 {rbox[1][1]:g}、z 0 到 {hr:g}）" if rbox else "")
                     + "偏在后端，包络格式不能偏心，生成结果 StrapMade.foot、riser_box 另给。拼装器只按螺钉处立柱 + 螺钉到压紧点的压臂查干涉，"
                     f"后端没进干涉检查（支承钉{'、等高支承' if riser is not None else ''}占的孔记在安装孔里）。能力（{fid} capacities）：{ck_text}")}
    return StrapMade(comp, f"按族 {fid} 生成 {model}：压板 {length:g}×{width:g}×{t:g}，a {a:g}、b {b:g}（第 {k} 孔），后端"
                           + (f"等高支承 {hr:g} + " if riser is not None else "")
                           + f"支承钉 {pad.rsplit('.', 1)[-1]} + 台阶 {step:.4g}，{fas.kind} M{d}×{fas.length_mm:g}，T {torque:g} N·m；{ck_text}",
                     tuple(cks), pad, strap_foot_box(length, width, zb, heel_top, foot), riser, rbox, fas)


# ---- 系列压板（族 clamp_strap_series）、平顶垫块（族 heel_block_flat），ADR-0260 S16 ----
SERIES_FAMILY, FLAT_FAMILY = "clamp_strap_series", "heel_block_flat"


@dataclass(frozen=True)
class StrapSize:
    """R1 的一种外形。c：压紧点到调高螺钉轴线；a0–a1：压紧螺栓到压紧点可调范围；heel：调高螺钉直径"""
    name: str
    c: float
    a0: float
    a1: float
    width: float
    t: float
    heel: int


STRAP_SERIES = {8: (StrapSize("M8 短", 65, 35, 45, 30, 20, 10), StrapSize("M8 长", 90, 45, 65, 30, 25, 10)),   # R1
                12: (StrapSize("M12 短", 105, 35, 55, 40, 35, 16), StrapSize("M12 中", 150, 50, 100, 40, 40, 16),
                     StrapSize("M12 长", 215, 60, 150, 50, 40, 16)),
                16: (StrapSize("M16", 140, 45, 90, 60, 40, 20),)}
HEEL_P_MAX_MM = {10: 45.0, 16: 45.0, 20: 60.0}                                                    # R3：调高螺钉最多伸出
HEEL_P_MIN_MM = {"plate": 5.0, "pad": 2.0, "block": 10.0}                                         # R3：直接顶底板 / 支承钉 / 垫块
FOOT_CLEAR_MM = 2.0                                                                               # R3：脚边离孔边、垫块边
FLAT_HEIGHTS = (25.0, 50.0, 75.0, 100.0, 125.0)                                                   # heel_block_flat R2
STUD_SPARE_MM = 20.0                                                                              # R4：螺柱最好还能往上多调
RP02_88_MPA = 640.0                                                                               # bossard-f004：8.8 级 Rp0.2


def heel_dk(heel: int) -> float:
    """R3：脚端计算直径 dk = d − 1.25·P（偏小的设计取值）"""
    return heel - 1.25 * ISO261_COARSE[heel]


def series_length(d: int, s: StrapSize) -> float:
    return _ceil5(LAND_MM[d] / 2.0 + s.c + 1.25 * s.heel)


def series_body(d: int, s: StrapSize) -> str:
    return f"css-m{d}-{series_length(d, s):g}x{s.width:g}x{s.t:g}"


def flat_heights(d: int) -> tuple[float, ...]:
    """heel_block_flat R2：这种螺纹能用的几档；125 只有 M16 用得上"""
    return tuple(h for h in FLAT_HEIGHTS if h >= riser_min_height(d) - 1e-9 and (h < 125.0 or d >= 16))


def flat_block(height_mm: float, plate: Mapping) -> Made:
    """平顶垫块（族 heel_block_flat）：外形、装块螺钉同等高支承（按零件开孔的底板用窄的），没有顶面螺纹孔"""
    fid = FLAT_FAMILY
    d = _plate_thread(plate)[2]
    if d is None or d not in SHCS_HEAD_MM or height_mm not in flat_heights(d):
        return Made(None, f"平顶垫块没有高 {height_mm:g} mm 这一档（{fid} R2）")
    rear = is_drilled(plate)
    base = (riser_block_rear if rear else riser_block)(height_mm, plate)
    if base.comp is None:
        return base
    c = json.loads(json.dumps(base.comp, ensure_ascii=False))
    p = c["params"]
    for k, ru in (("length_mm", "R1"), ("width_mm", "R1"), ("height_mm", "R2"), ("material", "R2")):
        p[k] = _design(p[k]["value"], fid, ru)
    p["element_kind"] = _given("support_block", f"{fid}：种类支承块，顶面平、没有孔位")
    L, W, H = (float(p[k]["value"]) for k in ("length_mm", "width_mm", "height_mm"))
    c["ports"] = [q for q in c["ports"] if q["id"] == "mount"]
    model = f"HB-M{d}-{L:g}x{W:g}x{H:g}{'-R' if rear else ''}"
    text = (f"钢块 S355J2，长 {L:g} × 宽 {W:g} × 高 {H:g} mm，顶面磨平、没有螺纹孔；两颗装块螺钉的沉孔、通孔、螺钉长度同{'窄' if rear else ''}等高支承，"
            f"{'排在后半截' if rear else '在两头'}；受压承载、装块螺钉拉力没有出处，不算")
    c |= {"id": f"fixture_element.fap-design.{model.lower()}", "model": model,
          "note": f"问渠自研设计件（ADR-0260 S16，族 {fid}），未经实物验证：{text}"}
    return Made(c, f"按族 {fid} 生成 {model}：{text}")


def series_studs(d: int, grip_mm: float) -> list[tuple[float, float]]:
    """R4：合用的 DIN 6379 螺柱 [(L, B1)]，短的在前"""
    m = ISO4032_NUT[d][1]
    return [(float(L), float(b1)) for L, b1, b2 in DIN6379_STUDS.get(d, ()) if L - b1 >= grip_mm + m - 1e-9 and L - b1 - b2 < grip_mm - 1e-9]


def heel_landings(zb: float, b: float, plate: Mapping, heel: int, pads: list) -> list[tuple[str, float, int, str | None]]:
    """R3：调高螺钉的脚能落在哪，按试的先后 [(落法 plate / pad / block, 支承顶面高, 往后第几个孔位, 支承钉 id)]。
    plate 落法的孔位是 0。按零件开孔的底板只躲自己用的孔（压紧螺栓的孔离得远，不用查）"""
    pl, _th, d = _plate_thread(plate)
    dk, pmax, pitch, drilled = heel_dk(heel), HEEL_P_MAX_MM[heel], pl.px, is_drilled(plate)
    out: list = []
    near = max(1, round(b / pitch))
    off = abs(b - near * pitch)
    if zb <= pmax + 1e-9:
        bore = max(float(d), A.nominal(pl.port["spec"].get("locating_bore_diameter_mm")) or 0.0)
        gap = min(abs(b - k * pitch) for k in range(near + 2)) - dk / 2.0 - bore / 2.0
        if zb >= HEEL_P_MIN_MM["plate"] - 1e-9 and (drilled or gap >= FOOT_CLEAR_MM - 1e-9):
            out.append(("plate", 0.0, 0, None))
        pad = next((q for q in pads if q[0] <= zb - HEEL_P_MIN_MM["pad"] + 1e-9 and off <= q[1] / 2.0 - dk / 2.0 + 1e-9), None)
        if pad is not None:
            out.append(("pad", pad[0], near, pad[2]))
    if drilled:                                                                    # 窄块：离前端 2d 的参照点落在孔位上，脚可以往前偏到离前端 2 mm、往后偏到离沉孔 2 mm
        s1, _ = rear_steps(d, pitch)
        fwd, back = 2.0 * d - dk / 2.0 - FOOT_CLEAR_MM, s1 - (SHCS_HEAD_MM[d][0] + 2.0) / 2.0 - dk / 2.0 - FOOT_CLEAR_MM
        k = next((k for k in sorted(range(1, near + 3), key=lambda k: abs(k * pitch - b)) if -back - 1e-9 <= k * pitch - b <= fwd + 1e-9), None)
    else:
        half = _ceil5(4.0 * d) / 2.0
        k = near if off <= half - dk / 2.0 - FOOT_CLEAR_MM + 1e-9 else None
    if k is not None:
        out += [("block", h, k, None) for h in sorted(flat_heights(d), reverse=True) if HEEL_P_MIN_MM["block"] - 1e-9 <= zb - h <= pmax + 1e-9]
    return out


def series_checks(d: int, s: StrapSize, a: float, need_force_n: float | None = None, steel_foot: bool = True) -> list[Check]:
    """族 clamp_strap_series：压板三项照 clamp_strap_heel（Dp 换成 dk），加调高螺钉受压、脚端压强"""
    from engine.result import FAIL, UNKNOWN
    slot, dk, ae = d + 2.0, heel_dk(s.heel), a + LAND_MM[d] / 2.0
    torque, _ = strap_torque(d, slot)
    out = strap_checks(d=d, torque_nm=torque, a_mm=ae, b_mm=s.c - a, pad_mm=dk, width_mm=s.width, slot_mm=slot, t_mm=s.t, need_force_n=need_force_n)
    fm, _ = screw_preload(torque, d, ISO261_COARSE[d], _strap_value("strap_bolt_tension", "μmin"), slot / 2.0)
    fh = fm * ae / (ae + s.c - a - dk / 2.0)
    area = math.pi * dk * dk / 4.0
    q = fh / area
    calc = f"Fh = FM,max·a'/(a' + b − dk/2) = {fm:.0f}×{ae:g}/({ae:g} + {s.c - a:g} − {dk / 2:g}) = {fh:.0f} N，面积 π·{dk:g}²/4 = {area:.1f} mm²，{q:.0f} MPa"
    out.append(Check("heel_screw_compression", FAIL if q > RP02_88_MPA else UNKNOWN,
                     f"调高螺钉受压{'不行' if q > RP02_88_MPA else '判不了（没有安全系数的原文，失稳没算）'}：{calc}，Rp0.2 = {RP02_88_MPA:g} MPa"))
    reh = _strap_value("strap_bending", "ReH,16–40")
    bad = steel_foot and q > reh
    out.append(Check("heel_foot_pressure", FAIL if bad else UNKNOWN,
                     f"脚端压强{'不行' if bad else '判不了'}：{q:.0f} MPa，" + (f"顶在钢上，ReH = {reh:g} MPa" if steel_foot else "顶在铸铁底板或目录支承钉上，许用压强没有出处")))
    return out


def clamp_strap_series(height_mm: float, reach_mm: float | None, plate: Mapping, pads, force_need_n: float | None = None, k_min: int = 1,
                       bodies: frozenset | None = None) -> StrapMade:
    """从系列里挑一件压板并调好（族 clamp_strap_series，ADR-0260 S16）。参数、元件约定同 clamp_strap；k_min：从第几种外形试起。bodies：只许用这几种外形（css-m12-130x40x35 这样的编号，改旧方案时先用旧方案有的）。
    挑不到返回 comp None，由 strap_for 改用按需求定做的"""
    from engine.result import FAIL, PASS
    fid = SERIES_FAMILY
    pl, th, d = _plate_thread(plate)
    if d not in STRAP_SERIES:
        return StrapMade(None, f"底板孔系螺纹 {th} 没有系列压板（{fid} R1）")
    if abs(pl.px - pl.py) > 1e-9:
        return StrapMade(None, f"底板孔距 x {pl.px:g}、y {pl.py:g} 不等，不生成")
    if reach_mm is None:
        return StrapMade(None, "需求没给螺钉到压紧点的距离（底板上零件外面没有空孔），生成不了")
    z = round(float(height_mm), 6)
    if not (math.isfinite(z) and z > 0 and math.isfinite(reach_mm) and reach_mm > 0):
        return StrapMade(None, f"压紧点高度 {height_mm}、螺钉到压紧点距离 {reach_mm} 要为正，生成不了")
    zb, land, slot = round(z + LAND_H_MM, 6), LAND_MM[d], d + 2.0
    plist, why = heel_pads(pads, th), []
    torque, t_text = strap_torque(d, slot)
    for s in [q for q in STRAP_SERIES[d] if bodies is None or series_body(d, q) in bodies][max(1, int(k_min)) - 1:]:
        studs = series_studs(d, zb + s.t)
        if not studs:
            why.append(f"{s.name}：没有合用的螺柱（夹持长度 {zb + s.t:.4g} mm，R4）")
            continue
        a = max(s.a0, _ceil5(float(reach_mm)))
        if a > s.a1 + 1e-9:
            why.append(f"{s.name}：伸出量最多 {s.a1:g} mm，不够 {reach_mm:.4g}")
            continue
        while a <= s.a1 + 1e-9:
            lands = heel_landings(zb, s.c - a, plate, s.heel, plist)
            if lands:
                steel = lands[0][0] == "block" or (lands[0][0] == "plate" and is_drilled(plate))
                cks = series_checks(d, s, a, force_need_n, steel)
                if not any(c.status == FAIL for c in cks) and (force_need_n is None or cks[0].status == PASS):
                    break
                last = "夹紧力下限不够" if not any(c.status == FAIL for c in cks) else "强度不行"
            else:
                last = "调高螺钉的脚没有地方落"
            a += 5.0
        else:
            why.append(f"{s.name}：伸出量试到 {s.a1:g} mm，{last}")
            continue
        break
    else:
        return StrapMade(None, "系列压板都不合用：" + "；".join(why))
    landing, hs, k, pad = lands[0]
    b, p_out, dk = s.c - a, round(zb - hs, 6), heel_dk(s.heel)
    riser = None
    if landing == "block":
        rm = flat_block(hs, plate)
        if rm.comp is None:
            return StrapMade(None, rm.why)
        riser = rm.comp
    spare = [q for q in studs if q[0] - q[1] >= zb + s.t + STUD_SPARE_MM + ISO4032_NUT[d][1] - 1e-9]
    stud, b1 = (spare or studs)[0]
    nut_w, nut_h = ISO4032_NUT[d]
    fas = Fastener("stud", stud, b1, DIN6379_CLASS[d],
                   f"M{d}×{stud:g} 双头螺柱（DIN 6379，诺瑞勒 07030）+ ISO 4032 六角螺母（对边 {nut_w:g}、高 {nut_h:g}，不低于 8 级，不加垫圈），"
                   f"夹持长度 {zb + s.t:.4g} mm；力矩与拉伸按 8.8 级保证载荷算（{fid} R4）")
    nose, nose_text = strap_nose(d=d, torque_nm=torque, a_mm=s.a0, b_mm=s.c - s.a0, pad_mm=dk, slot_mm=slot, slot_len_mm=float(d), t_mm=s.t,
                                 width_mm=s.width, land_mm=land)                                  # R6：按 a 最小值定，一种外形一种鼻端
    length = series_length(d, s)
    xb = length / 2.0 - (a + land / 2.0)
    xh = xb - b                                                                                   # 调高螺钉轴线
    fmin, ftext = strap_force_min(d=d, torque_nm=torque, a_mm=a + land / 2.0, b_mm=b, pad_mm=dk)
    params = {
        "element_kind": _given("clamp_strap", f"{fid}：种类压板（种类功能表 clamp_strap 基本行）"),
        "layer": _given("holding", "按种类定（ADR-0177 第 2 条）：压紧件，夹持层"),
        "material": _design("steel", fid, "R5"),
        "thread": _given(th, f"{fid}：照底板孔系螺纹（{plate['id'].rsplit('.', 1)[-1]}）"),
        "clamp_height_range_mm": _design([z, z], fid, "R3"), "clamp_reach_mm": _design(float(a), fid, "R2"),
        "width_mm": _design(float(s.width), fid, "R1"), "length_mm": _design(length, fid, "R1"), "height_mm": _design(float(s.t), fid, "R1"),
        "strength_class": _design(fas.strength_class, fid, "R4"), "max_tightening_torque_nm": _design(torque, fid, "R4")}
    if nose is not None:
        params["nose_width_mm"], params["nose_length_mm"] = _design(nose[0], fid, "R6"), _design(nose[1], fid, "R6")
    params["nose_land_length_mm"], params["nose_land_width_mm"] = _design(land, fid, "R6"), _design(LAND_W_MM[d], fid, "R6")
    params["clamp_height_range_mm"]["source"]["note"] += f"；这是调好以后的高度，松开调高螺钉可以改（伸出上限 {HEEL_P_MAX_MM[s.heel]:g} mm）"
    params["strength_class"]["source"]["note"] += f"；{fas.text}"
    params["max_tightening_torque_nm"]["source"]["note"] += f"；{t_text}"
    params["max_tightening_torque_nm"]["condition"] = f"M{d} 双头螺柱 + 六角螺母（按 8.8 级的保证载荷算），螺纹和螺母下上油（摩擦 B 级），不加垫圈；超过它最大预紧力可能超过保证载荷"
    params["clamping_force_n"] = dict(_computed(round(fmin, 1), ftext + f"（{fid}，公式同 strap_clamp_force；计算值、未经实物试验）"),
                                      condition=f"按 {torque:g} N·m 上紧时的下限；螺纹和螺母下上油（B 级），螺母直接压在压板上", when={"tightening_torque_nm": torque})
    body = f"M{d}-{length:g}x{s.width:g}x{s.t:g}"
    # 同一外形调到不同的伸出量、高度、落法各算一个状态：编号前半截是外形，后半截是状态，数规格、换型按外形认
    key = json.dumps({"landing": [landing, hs, k, pad], "stud": stud, **{q: v["value"] for q, v in sorted(params.items())}}, sort_keys=True, ensure_ascii=False)
    model = f"CSS-{body}-A{a:g}-Z{z:.4g}-{hashlib.sha256(key.encode('utf-8')).hexdigest()[:10]}"
    holes = [[0.0, 0.0]]
    if landing != "plate":
        holes.append([_r1(-k * pl.px), 0.0])
    rbox = None
    if riser is not None:
        rl, rw, kx = float(riser["params"]["length_mm"]["value"]), float(riser["params"]["width_mm"]["value"]), k * pl.px
        if is_drilled(plate):
            r1, r2 = rear_steps(d, pl.px)
            holes += [[_r1(-kx - r1), 0.0], [_r1(-kx - r1 - r2), 0.0]]
            rbox = (_r1(xb - kx + 2.0 * d - rl), _r1(-rw / 2.0), 0.0), (_r1(xb - kx + 2.0 * d), _r1(rw / 2.0), _r1(hs))
        else:
            holes += [[_r1(-kx), _r1(-pl.px)], [_r1(-kx), _r1(pl.px)]]
            rbox = (_r1(xb - kx - rw / 2.0), _r1(-rl / 2.0), 0.0), (_r1(xb - kx + rw / 2.0), _r1(rl / 2.0), _r1(hs))
    where = {"plate": "直接顶在底板顶面", "pad": f"顶在支承钉 {str(pad).rsplit('.', 1)[-1]}（高 {hs:g}，拧在螺栓后面第 {k} 个孔）上",
             "block": f"顶在平顶垫块 {riser['model'] if riser else ''}（高 {hs:g}）上"}[landing]
    port = {"id": "mount", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary",
            "frame": {"origin_mm": [_r1(xb), 0.0, 0.0], "axis": [0.0, 0.0, -1.0]},
            "spec": {"role": _given("mount", "压紧螺柱处：螺柱穿过长槽拧进孔网" + {"plate": "", "pad": "；第二个位置是后端支承钉的孔",
                                                                    "block": "；第二个位置在平顶垫块底下、不装东西，第三、四个是垫块的装块螺钉孔"}[landing]),
                     "mount_kind": _given("screw", f"{fid} R4：一颗双头螺柱穿过压板的长槽拧进孔网"), "thread": _given(th, f"{fid}：照底板孔系螺纹"), "positions_mm": holes}}
    up = zb + s.t
    tops = (((_r1(xb - nut_w / 2), _r1(-nut_w / 2), _r1(up)), (_r1(xb + nut_w / 2), _r1(nut_w / 2), _r1(max(up + nut_h, stud - b1)))),
            ((_r1(xh - 0.75 * s.heel), _r1(-0.75 * s.heel), _r1(up)), (_r1(xh + 0.75 * s.heel), _r1(0.75 * s.heel), _r1(up + HEEL_P_MAX_MM[s.heel] - p_out + s.heel))))
    foot = (_r1(xh - s.heel / 2), _r1(-s.heel / 2), _r1(hs)), (_r1(xh + s.heel / 2), _r1(s.heel / 2), _r1(zb))
    ck = "；".join(c.text for c in cks)
    text = (f"系列压板 {s.name}，S355J2，长 {length:g} × 宽 {s.width:g} × 厚 {s.t:g} mm，槽宽 {slot:g}；调到螺柱轴线离压紧点 {a:g} mm（可调 {s.a0:g}–{s.a1:g}）、压紧点离底板 {z:.4g} mm；"
            f"M{s.heel} 调高螺钉（8.8 级，长不小于 {s.t + HEEL_P_MAX_MM[s.heel] + s.heel:g}）伸出 {p_out:.4g} mm，{where}，压板调水平后锁紧；{nose_text}；"
            f"压紧用 {fas.text}，按 {torque:g} N·m 上紧")
    comp = {"id": f"fixture_element.fap-design.{model.lower()}", "category": "fixture_element", "vendor": VENDOR, "model": model, "status": "design",
            "license": "open", "params": params, "ports": [port], "envelope": strap_envelope(length, float(s.width), float(s.t), zb),
            "note": f"问渠自研设计件（ADR-0260 S16，族 {fid}），未经实物验证：{text}。包络只写板体，调高螺钉、垫块、露出的螺柱另给。能力：{ck}"}
    setting = {"body": series_body(d, s), "heel": s.heel, "b": b, "a": float(a), "z": z, "p": p_out, "landing": landing, "hr": hs, "stud": stud,
               "landings": [[q[0], q[1]] for q in lands], "studs": [q[0] for q in studs], "torque": torque}
    return StrapMade(comp, f"系列压板 {s.name}：a {a:g}、b {b:g}，{where}，调高螺钉伸出 {p_out:.4g}，螺柱 M{d}×{stud:g}，T {torque:g} N·m；{ck}",
                     tuple(cks), pad, foot, riser, rbox, fas, tops, dk, setting)


def strap_body(cid: str) -> str:
    """系列压板的编号去掉调定状态，只留外形（…css-m12-130x40x35）；别的件原样返回"""
    i = cid.find("-a") if ".css-" in cid else -1
    return cid[:i] if i > 0 else cid


def strap_setting(sm: StrapMade) -> dict | None:
    """记进方案结果的调定状态（不是系列压板返回 None）"""
    return None if sm.setting is None else {**sm.setting, "keep": round(heel_dk(sm.setting["heel"]) / 2.0 + FOOT_CLEAR_MM, 3), "block": sm.riser["id"] if sm.riser else None}


def common_setting(settings) -> dict:
    """同一种外形的几块压板（一族零件换型用）能不能共用一档垫块、一种螺柱（R3、R4）：都取最低、最短的。
    有共同落法就用（先保住现在用的）。返回 {landing, hr, stud}，没有共同的写 None"""
    ss = list(settings)
    out = {"landing": None, "hr": None, "stud": None}
    ok = set.intersection(*({(k, h) for k, h in s["landings"]} for s in ss))
    now = {s["landing"] for s in ss}                                              # 先保住现在都用的落法；不一样时有共同的也行
    if best := min(ok, key=lambda q: (q[0] not in now or len(now) > 1, ("plate", "pad", "block").index(q[0]), q[1]), default=None):
        out["landing"], out["hr"] = best
    out["stud"] = min(set.intersection(*(set(s["studs"]) for s in ss)), default=None)
    return out


def strap_for(height_mm: float, reach_mm: float | None, plate: Mapping, pads, force_need_n: float | None = None, k_min: int = 1,
              series: bool | str | frozenset = False) -> StrapMade:
    """压板：series 时先从系列里挑，挑不到再按需求定做（写明系列外）；series = "only" 或一组外形编号（只许用这几种）时挑不到就算没有"""
    if not series:
        return clamp_strap(height_mm, reach_mm, plate, pads, force_need_n, k_min)
    some = series if isinstance(series, frozenset) else None
    sm = clamp_strap_series(height_mm, reach_mm, plate, pads, force_need_n, k_min, some)
    if sm.comp is not None or k_min > 1 or series == "only" or some is not None:                                          # 换一种外形再试时不重复定做
        return sm
    old = clamp_strap(height_mm, reach_mm, plate, pads, force_need_n, k_min)
    return replace(old, why=f"系列外：{sm.why}；{old.why}")


def strap_envelope(length: float, width: float, t: float, z: float) -> dict:
    """压板板体的包络：底面在压紧点高 z（离底板顶面），向上 t（R3：板水平，板体底面就是压紧面）。
    写法同 elements._envelope（length_mm 是 z 向厚，width_mm、height_mm 是长、宽），只是 z 起点按真实高度"""
    return {"parts": [{"shape": "box", "z_start_mm": _r1(z), "length_mm": E._pv(_r1(t), "= 板厚（clamp_strap_heel R6）"),
                       "width_mm": E._pv(_r1(length), "= 长（R4）"), "height_mm": E._pv(_r1(width), "= 宽（R2）"),
                       "label": "body"}]}


def strap_foot_box(length: float, width: float, z: float, hs: float, foot: float):
    """压板后端向下突出的阶梯脚（R3）：元件坐标（原点在元件中心，z 从底板顶面量起）的长方体 (lo, hi)，
    x 从后端端面 −L/2 起长 foot，z 从支承钉顶面 hs（有等高支承时 = 等高支承高 + 支承钉高）到板体底面 z；台阶高为 0 时 None"""
    if z - hs <= 1e-9:
        return None
    return (_r1(-length / 2.0), _r1(-width / 2.0), _r1(hs)), (_r1(-length / 2.0 + foot), _r1(width / 2.0), _r1(z))


def clamp_strap_for_need(need, plate: Mapping, pads, force_need_n: float | None = None) -> StrapMade:
    """按缺口反推的一个压紧区需求（有 height_mm、reach_mm 两个属性，如 gap.PressNeed）生成压板"""
    return clamp_strap(need.height_mm, need.reach_mm, plate, pads, force_need_n)


# ---- V 形块，孔系装（族 v_block_grid，ADR-0260 S4 第 4 项）----
VBLOCK_FAMILY = "v_block_grid"


def v_block(d_min_mm: float, d_max_mm: float, plate: Mapping) -> Made:
    """按要托的外圆直径范围 [d_min, d_max] 生成一件 90° V 形块（族 v_block_grid）。V 沿元件 x，两颗螺钉沿 x 相距一个孔距"""
    fid = VBLOCK_FAMILY
    pl, th, d = _plate_thread(plate)
    if d is None or d not in SHCS_HEAD_MM:
        return Made(None, f"底板孔系螺纹 {th} 不在螺钉头尺寸表（M8–M16）里，生成不了")
    pitch = pl.px
    lo, hi = float(d_min_mm), float(d_max_mm)
    if not (math.isfinite(lo) and math.isfinite(hi) and 0 < lo <= hi):
        return Made(None, f"直径范围 {d_min_mm}–{d_max_mm} 要 0 < 最小 ≤ 最大，生成不了")
    dk, kh = SHCS_HEAD_MM[d]
    cb_depth, dcb = kh + 0.5, dk + 2.0                                          # R3
    v = _ceil5(hi)                                                               # R2
    need_lo = max(v / 2.0, math.sqrt(2.0) * dcb)
    if lo < need_lo - 1e-9:
        why = (f"最小直径 {lo:g} < V 口宽一半 {v / 2:g}（接触点会落进让空槽，R2）" if lo < v / 2.0 - 1e-9 else
               f"最小直径 {lo:g} < √2 × 沉孔径 {dcb:g} = {math.sqrt(2) * dcb:.2f}（接触线被螺钉沉孔切断，R2）")
        return Made(None, f"V 口宽 {v:g} mm（Dmax {hi:g} 向上圆整）：{why}，生成不了；直径范围要分几块，或另想装法")
    groove = 0.2 * v                                                             # R2
    tg = _ceil5(max(cb_depth + 0.5 * d, 10.0))                                   # R3
    H = tg + v / 2.0                                                             # R3
    L = _ceil5(pitch + 4.0 * d)                                                  # R4
    W = _ceil5(v + 2.0 * d)                                                      # R4
    z_lo, z_hi = tg + lo / math.sqrt(2.0), tg + hi / math.sqrt(2.0)
    params = {
        "element_kind": _given("v_block", f"{fid}：种类 V 形块（种类功能表 v_block 基本行）"),
        "layer": _given("contact", "按种类定（ADR-0177 第 2 条）：V 形块直接碰零件，接触层"),
        "material": _design("steel", fid, "R5"),
        "thread": _given(th, f"{fid}：照底板孔系螺纹（{plate['id'].rsplit('.', 1)[-1]}），两颗装块螺钉"),
        "v_angle_deg": _design(90.0, fid, "R1"),
        "v_width_mm": _design(v, fid, "R2"),
        "height_mm": _design(H, fid, "R3"),
        "length_mm": _design(L, fid, "R4"),
        "width_mm": _design(W, fid, "R4"),
    }
    key = json.dumps({"d_range": [lo, hi], **{k: v_["value"] for k, v_ in sorted(params.items())}}, sort_keys=True,
                     ensure_ascii=False)
    fp = hashlib.sha256(key.encode("utf-8")).hexdigest()[:10]
    model = f"VB-M{d}-V{v:g}-{L:g}x{W:g}x{H:g}-{fp}"
    port = {"id": "mount", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary",
            "frame": {"origin_mm": [_r1(-pitch / 2.0), 0.0, 0.0], "axis": [0.0, 0.0, -1.0]},
            "spec": {"role": _given("mount", "V 块底面，压在孔系底板顶面上"),
                     "mount_kind": _given("screw", f"{fid} R3：两颗内六角螺钉从 V 底沉孔拧进孔网"),
                     "thread": _given(th, f"{fid}：照底板孔系螺纹"),
                     "positions_mm": [[0.0, 0.0], [_r1(pitch), 0.0]]}}
    text = (f"90° V 沿长度方向，V 口宽 {v:g}、让空槽宽 {groove:g}（槽底在理论尖点、离底面 {tg:g} mm）；"
            f"两颗 M{d} 内六角螺钉沿长度方向相距 {pitch:g}，沉孔深 {cb_depth:g}、沉孔径 {dcb:g}、通孔 {d + 1:g} mm；"
            f"适用外圆直径 {lo:g}–{hi:g} mm（元件格式里没有这个参数，写在这里），外圆轴线离 V 块底面 "
            + (f"{z_lo:.2f}" if abs(hi - lo) < 1e-9 else f"{z_lo:.2f}–{z_hi:.2f}")
            + " mm（tg + D/√2），接触线离底面 " + (f"{tg + lo / (2 * math.sqrt(2)):.2f}" if abs(hi - lo) < 1e-9 else
                                              f"{tg + lo / (2 * math.sqrt(2)):.2f}–{tg + hi / (2 * math.sqrt(2)):.2f}")
            + " mm；承载没有出处，不算")
    comp = {"id": f"fixture_element.fap-design.{model.lower()}", "category": "fixture_element", "vendor": VENDOR,
            "model": model, "status": "design", "license": "open", "params": params, "ports": [port],
            "envelope": E._envelope(L, W, H),          # 外包方块，V 槽不扣（偏安全）
            "note": f"问渠自研设计件（ADR-0260 S4，族 {fid}），未经实物验证：长 {L:g} × 宽 {W:g} × 高 {H:g} mm，{text}"}
    return Made(comp, f"按族 {fid} 生成 {model}：{L:g}×{W:g}×{H:g}，{text}")


# ---- V 形块，两侧凸缘装（族 v_block_side_flange，ADR-0260 S5）----
VFLANGE_FAMILY = "v_block_side_flange"


@dataclass(frozen=True)
class VFlange:
    """v_block_side_flange 生成的尺寸（元件坐标：原点在底面中心，V 沿 x，螺钉横跨在 y = ±k·p/2）"""

    v: float                                    # V 口宽（R2）
    k: int                                      # 两颗螺钉相距几个孔距（R3）
    tf: float                                   # 凸缘厚（R3）
    tg: float                                   # 槽底离底面（R4）
    H: float                                    # 块高（R4）
    L: float                                    # 长（R5）
    W: float                                    # 宽（R3）
    ridge_half: float                           # V 脊半宽 v/2 + d/2（R3）
    half: float = 0.0                           # 螺钉离 V 中线多远（R3）

    def axis_height(self, d: float) -> float:
        """直径 d 的外圆轴线离 V 块底面（R4：tg + D/√2）"""
        return self.tg + d / math.sqrt(2.0)


def v_flange_k_min(v: float, d: int, pitch: float) -> int:
    """R3：满足 k·p/2 − Dcb/2 ≥ v/2 + d/2 的最小整数 k（k ≥ 1）"""
    dcb = SHCS_HEAD_MM[d][0] + 2.0
    return max(1, math.ceil(((v + d) / 2.0 + dcb / 2.0) * 2.0 / pitch - 1e-9))


def v_block_side_flange(d_min_mm: float, d_max_mm: float, plate: Mapping, span_pitches: int | None = None,
                        axis_min_mm: float | None = None, level: bool = False, length_d: float = 4.0) -> tuple[Made, VFlange | None]:
    """按要托的外圆直径范围 [d_min, d_max] 生成一件两侧凸缘装的 90° V 形块（族 v_block_side_flange）。
    span_pitches：两颗螺钉相距几个孔距（R3，不给取最小值；给的小于最小值不生成）；axis_min_mm：外圆轴线离 V 块底面的最低高度（R4 的 Ha）。
    level：两块 V 托直径不同的两段，轴线要等高：tg 按 Ha − D/√2 精确取，不圆整（R4）；只装按零件开孔的底板，凸缘收窄（R3 后半句），k 不用。
    V 沿元件 x，两颗螺钉在 (0, ±k·p/2)。返回 (Made, 尺寸)"""
    fid = VFLANGE_FAMILY
    pl, th, d = _plate_thread(plate)
    if d is None or d not in SHCS_HEAD_MM:
        return Made(None, f"底板孔系螺纹 {th} 不在螺钉头尺寸表（M8–M16）里，生成不了"), None
    if abs(pl.px - pl.py) > 1e-9:
        return Made(None, f"底板孔距 x {pl.px:g}、y {pl.py:g} 不等，本族这一版不生成"), None
    pitch = pl.px
    lo, hi = float(d_min_mm), float(d_max_mm)
    if not (math.isfinite(lo) and math.isfinite(hi) and 0 < lo <= hi):
        return Made(None, f"直径范围 {d_min_mm}–{d_max_mm} 要 0 < 最小 ≤ 最大，生成不了"), None
    dk, kh = SHCS_HEAD_MM[d]
    cb_depth, dcb = kh + 0.5, dk + 2.0                                           # R3
    v = _ceil5(hi)                                                               # R2
    if lo < v / 2.0 - 1e-9:
        return Made(None, f"V 口宽 {v:g} mm（Dmax {hi:g} 向上圆整）：最小直径 {lo:g} < V 口宽一半 {v / 2:g}"
                          "（接触点会落进让空槽，R2），生成不了；直径范围要分几块"), None
    kmin = v_flange_k_min(v, d, pitch)                                           # R3
    k = kmin if span_pitches is None else int(span_pitches)
    if k < kmin:
        return Made(None, f"两颗螺钉相距 {k} 个孔距：{k}×{pitch:g}/2 − {dcb:g}/2 < V 脊半宽 {(v + d) / 2:g}，沉孔会切进 V 脊"
                          f"（R3，至少 {kmin} 个孔距），生成不了"), None
    groove = 0.2 * v                                                             # R2
    tf = _ceil5(max(cb_depth + 0.5 * d, 10.0))                                   # R3
    ha = None if axis_min_mm is None else float(axis_min_mm)
    if ha is not None and not math.isfinite(ha):
        return Made(None, f"轴线高度下限 {axis_min_mm} 不是有限数，生成不了"), None
    if level:
        if not is_drilled(plate):
            return Made(None, "轴线等高的 V 形块只装按零件开孔的底板（R3），生成不了"), None
        if ha is None or abs(hi - lo) > 1e-9 or ha - lo / math.sqrt(2.0) < tf - 1e-9:
            return Made(None, f"轴线等高的 V 形块：要给一个直径、轴线高度，槽底不低于凸缘厚 {tf:g}（R4），生成不了"), None
        tg = round(ha - lo / math.sqrt(2.0), 3)
    else:
        tg = _ceil5(max(tf, (ha - lo / math.sqrt(2.0)) if ha is not None else tf))   # R4
    H = tg + v / 2.0                                                             # R4
    L = _ceil5(float(length_d) * d)                                              # R5：4d；轴模板里短台肩用 2.5d、压两块压板的用 8d
    if level and H > 2.5 * L:
        return Made(None, f"轴线要抬到 {ha:g} mm，托 Ø{hi:g} 的 V 形块高 {H:.4g}、长只有 {L:g}，又高又窄立不稳（R4：高不超过长的 2.5 倍），生成不了"), None
    half = math.ceil(v + d + dcb - 1e-9) / 2.0 if level else k * pitch / 2.0     # R3
    W = _ceil5(2 * half + dcb + 10.0 if level else k * pitch + 4.0 * d)          # R3
    dims = VFlange(v, k, tf, tg, H, L, W, (v + d) / 2.0, half)
    params = {
        "element_kind": _given("v_block", f"{fid}：种类 V 形块（种类功能表 v_block 基本行）"),
        "layer": _given("contact", "按种类定（ADR-0177 第 2 条）：V 形块直接碰零件，接触层"),
        "material": _design("steel", fid, "R6"),
        "thread": _given(th, f"{fid}：照底板孔系螺纹（{plate['id'].rsplit('.', 1)[-1]}），两颗装块螺钉"),
        "v_angle_deg": _design(90.0, fid, "R1"),
        "v_width_mm": _design(v, fid, "R2"),
        "height_mm": _design(H, fid, "R4"),
        "length_mm": _design(L, fid, "R5"),
        "width_mm": _design(W, fid, "R3"),
    }
    key = json.dumps({"d_range": [lo, hi], "k": k, **{n: pv["value"] for n, pv in sorted(params.items())}}, sort_keys=True,
                     ensure_ascii=False)
    fp = hashlib.sha256(key.encode("utf-8")).hexdigest()[:10]
    model = f"VBF-M{d}-V{v:g}-{L:g}x{W:g}x{H:g}-{fp}"
    port = {"id": "mount", "type": "mechanical.grid_hole", "dir": "bidir", "motion": "stationary",
            "frame": {"origin_mm": [0.0, _r1(-half), 0.0], "axis": [0.0, 0.0, -1.0]},
            "spec": {"role": _given("mount", "V 块底面，压在孔系底板顶面上"),
                     "mount_kind": _given("screw", f"{fid} R3：两颗内六角螺钉从两侧凸缘的沉孔拧进孔网"),
                     "thread": _given(th, f"{fid}：照底板孔系螺纹"),
                     "positions_mm": [[0.0, 0.0], [0.0, _r1(2 * half)]]}}
    za = (f"{dims.axis_height(lo):.2f}" if abs(hi - lo) < 1e-9 else f"{dims.axis_height(lo):.2f}–{dims.axis_height(hi):.2f}")
    zc = (f"{tg + lo / (2 * math.sqrt(2)):.2f}" if abs(hi - lo) < 1e-9 else
          f"{tg + lo / (2 * math.sqrt(2)):.2f}–{tg + hi / (2 * math.sqrt(2)):.2f}")
    text = (f"90° V 脊沿长度方向贯通，V 口宽 {v:g}、让空槽宽 {groove:g}（槽底在理论尖点、离底面 {tg:g} mm"
            + (f"，按轴线高度 {ha:g} 配，两块 V 的轴线等高，出图时配磨" if level else f"，按轴线高度下限 {ha:g} 抬高" if ha is not None and tg > tf + 1e-9 else "") + "）；"
            f"V 脊宽 {v + d:g}（两侧壁各 {d / 2:g}）；两侧凸缘厚 {tf:g}，两颗 M{d} 内六角螺钉横跨 V 轴线、相距 " + (f"{2 * half:g}" if level else f"{k}×{pitch:g} = {k * pitch:g}") + "，"
            f"沉孔深 {cb_depth:g}、沉孔径 {dcb:g}、通孔 {d + 1:g} mm（从凸缘顶面开）；"
            f"适用外圆直径 {lo:g}" + ("" if abs(hi - lo) < 1e-9 else f"–{hi:g}") + " mm（元件格式里没有这个参数，写在这里），"
            f"外圆轴线离 V 块底面 {za} mm（tg + D/√2），"
            f"接触线离底面 {zc} mm；承载没有出处，不算")
    comp = {"id": f"fixture_element.fap-design.{model.lower()}", "category": "fixture_element", "vendor": VENDOR,
            "model": model, "status": "design", "license": "open", "params": params, "ports": [port],
            "envelope": E._envelope(L, W, H),          # 外包方块，V 槽、凸缘台阶不扣（偏安全）
            "note": f"问渠自研设计件（ADR-0260 S5，族 {fid}），未经实物验证：长 {L:g} × 宽 {W:g} × 高 {H:g} mm，{text}"}
    return Made(comp, f"按族 {fid} 生成 {model}：{L:g}×{W:g}×{H:g}，{text}"), dims

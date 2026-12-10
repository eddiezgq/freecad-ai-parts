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

"""裂纹表（细则-F16，ADR-0322）：面板一行 ↔ 算例的 cracks[] 与 bodies[].fracture。不依赖界面，能单测。

位置在三维视图里点（表面裂纹点面、角裂纹点棱边），尺寸、依据、断裂性能写成“名字=值；…”。尺寸依据、断裂韧度的出处没有缺省值。"""

from __future__ import annotations

import copy

from freecad_addon.fc import fem_setup as S

SHAPES = {"surface": "表面裂纹（半椭圆）", "corner": "棱边角裂纹（四分之一椭圆）", "embedded": "内部裂纹（椭圆）"}
PARAMS = {
    "crack": (("depth_mm", "深 a mm", "float"), ("half_length_mm", "半长 c mm", "float"), ("size_basis", "尺寸依据", "str"),
              ("normal", "裂纹面法向", "vec3"), ("depth_direction", "深度方向", "vec3")),
    "fracture": (("toughness_mpa_sqrt_m", "断裂韧度 MPa·√m", "float"), ("toughness_basis", "韧度出处", "str"), ("yield_mpa", "屈服强度 MPa", "float"),
                 ("ultimate_mpa", "抗拉强度 MPa", "float"), ("library", "扩展数据库", "str"), ("c", "C", "float"), ("n", "n", "float"),
                 ("walker_m", "m", "float"), ("threshold_mpa_sqrt_m", "门槛值 MPa·√m", "float"), ("source", "扩展数据出处", "str")),
}
NAMES = {"crack": "裂纹", "fracture": "断裂性能"}
_LAW = ("library", "c", "n", "walker_m", "threshold_mpa_sqrt_m", "source")


def crack_of(text: str, shape: str) -> dict:
    v = S.parse_params("crack", text, PARAMS, NAMES)
    miss = [label for k, label, _t in PARAMS["crack"] if k in ("depth_mm", "half_length_mm", "size_basis") and not v.get(k)]
    if miss:
        raise S.SetupError(f"裂纹还要填：{'、'.join(miss)}（探伤测得，或探伤能发现的最小尺寸；没有缺省值）")
    if shape == "corner" and "depth_direction" not in v:
        raise S.SetupError("棱边角裂纹要写深度方向（沿哪个方向量深度），如 深度方向=0,1,0")
    return {"shape": shape, **v}


def fracture_of(text: str) -> dict:
    v = S.parse_params("fracture", text, PARAMS, NAMES)
    law = {k: v.pop(k) for k in _LAW if k in v}
    if v.get("toughness_mpa_sqrt_m") and not v.get("toughness_basis"):
        raise S.SetupError("填了断裂韧度，就要写韧度出处（试验报告、数据表；同一牌号能差一倍，程序不替人猜）")
    if law.get("library"):
        from analysis.common import crack_growth as CG
        from analysis.common.materials import MissingData

        if set(law) - {"library"}:
            raise S.SetupError("选了扩展数据库，就不要再写 C、n、m、门槛值")
        try:
            CG.get(law["library"])
        except MissingData as e:
            raise S.SetupError(str(e)) from None
    elif law:
        miss = [n for k, n in (("c", "C"), ("n", "n"), ("source", "扩展数据出处")) if not law.get(k)]
        if miss:
            raise S.SetupError(f"扩展数据选库里的一条，或自己写常数；还缺：{'、'.join(miss)}")
    return {**v, **({"growth": law} if law else {})}


def crack_text(c: dict) -> str:
    return S.format_params(c, PARAMS, "crack")


def fracture_text(f: dict | None) -> str:
    f = dict(f or {})
    return S.format_params({**f, **(f.pop("growth", None) or {})}, PARAMS, "fracture")


def now(analysis, rest: dict) -> list[dict]:
    """算例里的裂纹 → 面板行"""
    names = {bid: name for name, (bid, _fm) in S._face_maps(analysis).items()} if rest.get("cracks") else {}
    frac = {b["id"]: b.get("fracture") for b in rest.get("bodies") or []}
    return [{"id": c["id"], "part": names.get(c["body"]), "point_mm": list(c["center_mm"]), "shape": c["shape"], "crack": copy.deepcopy(c),
             "fracture": copy.deepcopy(frac.get(c["body"]))} for c in rest.get("cracks") or []]


def check(rows: list[dict], steps: list[dict]) -> None:
    ids = [r.get("id") for r in rows]
    if len(set(ids)) != len(ids) or not all(ids):
        raise S.SetupError("裂纹的编号要唯一、不能空")
    for r in rows:
        if not r.get("part") or len(r.get("point_mm") or []) != 3:
            raise S.SetupError(f"裂纹 {r['id']} 还没选位置：在三维视图里点表面（角裂纹点棱边），再点“取选中的点 → 裂纹”")
    for s in steps:
        if s.get("type") in ("fracture", "crack_growth") and s.get("crack") not in ids:
            raise S.SetupError(f"分析步 {s['id']} 要写用哪条裂纹（裂纹表里的编号）")


def to_study(analysis, rows: list[dict], bodies: list[dict]) -> list[dict]:
    """面板行 → cracks[]；断裂性能写进各实体（同一个零件上几条裂纹的断裂性能要写得一样，或只写一条）"""
    ids = {}
    B, _F = S._mods()
    for p in S._parts(analysis):
        b = B._jget(p, "FapBody")
        if b:
            ids[p.Name] = b["id"]
    by = {b["id"]: b for b in bodies}
    for b in bodies:
        b.pop("fracture", None)
    out = []
    for r in rows:
        bid = ids.get(r["part"])
        if bid not in by:
            raise S.SetupError(f"零件 {r['part']} 不在这个分析里（先在“零件”表选材料、点应用）")
        if r.get("fracture"):
            if by[bid].get("fracture") not in (None, r["fracture"]):
                raise S.SetupError(f"零件 {r['part']} 上几条裂纹的断裂性能写得不一样：同一个零件只有一种材料")
            by[bid]["fracture"] = copy.deepcopy(r["fracture"])
        c = {k: v for k, v in r["crack"].items() if k not in ("id", "body", "center_mm")}
        out.append({"id": r["id"], "body": bid, "center_mm": [float(x) for x in r["point_mm"]], **c})
    return out

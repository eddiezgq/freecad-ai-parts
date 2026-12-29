"""远端点与弹性支承表（细则-F19，ADR-0348）：面板一行 ↔ 算例里的 remote_displacement / remote_load / mass / elastic_support。
FEM 工作台没有这几种对象，条目记在分析里的 FapItem 上。不依赖界面，能单测。"""

from __future__ import annotations

import copy
import json

from freecad_addon.fc import fem_setup as S

KINDS = {"remote_displacement": "远端约束（在面外一点给定位移、转角）", "remote_load": "远端载荷（力作用在面外一点）",
         "mass": "附加质量（没有画出来的电机、减速器）", "elastic_support": "弹性支承（地基、垫片）"}
SUPPORTS = ("remote_displacement", "elastic_support")
BEHAVIOR = {"rigid": "刚性", "deformable": "柔性"}
_B = ("behavior", "连接方式", "behavior")
PARAMS = {
    "remote_displacement": (("point_mm", "远端点 mm", "vec3"), _B, ("ux_mm", "x 位移 mm", "float"), ("uy_mm", "y 位移 mm", "float"),
                            ("uz_mm", "z 位移 mm", "float"), ("rx_deg", "绕 x 转角 °", "float"), ("ry_deg", "绕 y 转角 °", "float"),
                            ("rz_deg", "绕 z 转角 °", "float")),
    "remote_load": (("point_mm", "远端点 mm", "vec3"), _B, ("force_n", "力 N", "vec3"), ("vector_nm", "力矩 N·m", "vec3"), ("case", "工况", "str")),
    "mass": (("mass_kg", "质量 kg", "float"), ("point_mm", "质心 mm", "vec3"), ("ixx", "绕 x 惯量 kg·m²", "float"), ("iyy", "绕 y 惯量 kg·m²", "float"),
             ("izz", "绕 z 惯量 kg·m²", "float"), _B, ("label", "名称", "str")),
    "elastic_support": (("stiffness_n_per_mm3", "单位面积刚度 N/mm³", "float"),),
}
_NEED = {"remote_displacement": ("point_mm", "behavior"), "remote_load": ("point_mm",), "mass": ("mass_kg",), "elastic_support": ("stiffness_n_per_mm3",)}


def params_of(kind: str, text: str) -> dict:
    v = S.parse_params(kind, text, PARAMS, KINDS)
    miss = [label for k, label, _t in PARAMS[kind] if k in _NEED[kind] and v.get(k) is None]
    if miss:
        raise S.SetupError(f"远端点表“{KINDS[kind]}”还要填：{'、'.join(miss)}")
    if kind == "remote_displacement" and not any(k in v for k, *_ in PARAMS[kind][2:]):
        raise S.SetupError("远端约束至少要写一个方向的位移或转角（不动就写 0，不写就是放开）")
    if kind == "remote_load" and not ("force_n" in v or "vector_nm" in v):
        raise S.SetupError("远端载荷要写力或力矩")
    if kind == "mass":
        given = [k for k in ("ixx", "iyy", "izz") if k in v]
        if given and len(given) < 3:
            raise S.SetupError("附加质量的转动惯量要三个方向一起写")
        if (given or "behavior" in v) and "point_mm" not in v:
            raise S.SetupError("附加质量写了转动惯量或连接方式，就要写质心位置")
    return v


def params_text(kind: str, p: dict | None) -> str:
    return S.format_params(p or {}, PARAMS, kind)


def to_item(kind: str, p: dict) -> dict:
    p = copy.deepcopy(p)
    if kind == "mass" and "ixx" in p:
        p["inertia_kg_m2"] = {k: p.pop(k) for k in ("ixx", "iyy", "izz")}
    return {"type": kind, **p}


def from_item(it: dict) -> dict:
    p = {k: copy.deepcopy(v) for k, v in it.items() if k not in ("type", "body", "faces")}
    p.update(p.pop("inertia_kg_m2", None) or {})
    return p


def objects(analysis) -> list:
    out = []
    for o in analysis.Group:
        if "FapItem" in o.PropertiesList and getattr(o, "FapKey", "").split("/")[0] in ("supports", "loads"):
            it = json.loads(o.FapItem)
            if it.get("type") in KINDS and it.get("faces"):
                out.append((o, it))
    return out


def now(analysis) -> list[dict]:
    objs = objects(analysis)
    if not objs:
        return []
    by = {bid: (name, fm) for name, (bid, fm) in S._face_maps(analysis).items()}
    rows = []
    for o, it in objs:
        name, fm = by[it["body"]]
        rows.append({"name": o.Name, "kind": it["type"], "side": {"part": name, "faces": [f"Face{fm[int(f)]}" for f in it["faces"]]}, "params": from_item(it)})
    return rows


def norm(rows: list[dict]) -> list:
    return [{k: r.get(k) for k in ("name", "kind", "side", "params")} for r in rows or []]


def check(rows: list[dict]) -> None:
    for j, r in enumerate(rows, 1):
        if r.get("kind") not in KINDS:
            raise S.SetupError(f"远端点表第 {j} 行的类型 {r.get('kind')} 不认")
        if not (r.get("side") or {}).get("faces"):
            raise S.SetupError(f"远端点表第 {j} 行还没选面：在三维视图里选面，再点“取选中的面 → 远端点表”")


def write(analysis, rows: list[dict], made: list[str]) -> list:
    """面板行 → 分析里的对象。返回被删掉的旧对象"""
    B, _F = S._mods()
    doc = analysis.Document
    maps = S._face_maps(analysis)
    old = {o.Name: o for o, _it in objects(analysis)}
    keep = {r.get("name") for r in rows if r.get("name")}
    dropped = []
    for name, o in old.items():
        if name not in keep:
            analysis.removeObject(o)
            dropped.append(o)
    top = {k: max([int(o.FapKey.split("/")[1]) for o in analysis.Group if getattr(o, "FapKey", "").startswith(k + "/")] + [-1]) + 1
           for k in ("supports", "loads")}
    for j, r in enumerate(rows):
        sd = r["side"]
        if sd["part"] not in maps:
            raise S.SetupError(f"零件 {sd['part']} 不在这个分析里（先在“零件”表选材料、点应用）")
        bid, fm = maps[sd["part"]]
        rev = {v: k for k, v in fm.items()}
        try:
            faces = [rev[int(f.removeprefix("Face"))] for f in sd["faces"]]
        except (KeyError, ValueError):
            raise S.SetupError(f"远端点表引用了 {sd['part']} 上没有的面：{'、'.join(sd['faces'])}") from None
        kind = r["kind"]
        side = "supports" if kind in SUPPORTS else "loads"
        o = old.get(r.get("name"))
        if o is not None and o.FapKey.split("/")[0] != side:       # 把约束改成了载荷（或反过来）：换一个对象
            analysis.removeObject(o)
            dropped.append(o)
            o = None
        if o is None:
            o = B._fap_object(doc, analysis, f"Fap_{side}_remote{j}")
            made.append(o.Name)
            B._prop(o, "FapKey", f"{side}/{top[side]}")
            top[side] += 1
        o.Label = B.T(f"{B._ZH[kind]}（零件库）")
        o.References = [(doc.getObject(sd["part"]), tuple(sd["faces"]))]
        B._prop(o, "FapItem", json.dumps({**to_item(kind, r["params"]), "body": bid, "faces": faces}, ensure_ascii=False))
    return dropped

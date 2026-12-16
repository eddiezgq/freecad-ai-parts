"""快速出方案（ADR-0256 T3）：按装夹码选的首选定位方式，自动写出这次装夹的定位、夹紧（同人写在工序数据里的 setup），
特征定义从 T1 的识别结果来。纯函数：不联网、不调 AI、不读文件。拼装、校核照旧交给 realpart.run。

现有拼装器会拼的两种：一面两销（realpins）、3-2-1（point_supports）。V 形块、孔加端面、短圆柱加端面选得出、拼不了，照实写。
"""

from __future__ import annotations

from collections.abc import Mapping

from engine.fixture import topology as T
from engine.partreq.faces import ModelFace, selector_from_face

ASSEMBLABLE = ("plane+2holes", "3-2-1")


def _sel(geom: Mapping, i: int) -> dict:
    return selector_from_face(ModelFace.from_dict(geom["faces"][i]))


def _feat(geom: Mapping, fid: str, kind: str, faces: list[int], name: str) -> dict:
    return {"id": fid, "kind": kind, "name": name, "faces": [_sel(geom, i) for i in faces],
            "source": {"kind": "auto", "ref": "ADR-0256 T1 面邻接图识别"}}


def _bore_face(geom: Mapping, hole: Mapping, datum_faces=(), nb=None) -> int:
    """孔里装销的那一段：开在主基准面上的那段圆柱（与主基准面相邻；销从主基准那边插进来）；
    没有相邻的就取直径最小的圆柱里面积最大的一块（倒角、台阶面不算）"""
    cyl = [i for i in hole["faces"] if geom["faces"][i]["surface"] == "cylinder"]
    if nb is not None and datum_faces:
        on = [i for i in cyl if any(j in datum_faces for j, _ in nb[i])]
        if on:
            return max(on, key=lambda i: geom["faces"][i]["area_mm2"])
    r = min(hole["diameters_mm"]) / 2
    cyl = [i for i in cyl if abs(geom["faces"][i]["radius_mm"] - r) < 1e-3]
    return max(cyl, key=lambda i: geom["faces"][i]["area_mm2"])


def _segment(geom: Mapping, hole: Mapping, i: int) -> list[int]:
    """与面 i 同一段的圆柱面（同半径；很多 CAD 把一段孔导成两个半圆柱）"""
    r = geom["faces"][i]["radius_mm"]
    return sorted(j for j in hole["faces"] if geom["faces"][j]["surface"] == "cylinder" and abs(geom["faces"][j]["radius_mm"] - r) < 1e-6)


def _outermost(geom: Mapping, plane: Mapping) -> bool:
    """平面组在零件最外侧：沿它的外法向，零件没有比它更远的部分（按只多不少的外包长方体查，容差是外包多出的量）"""
    n = plane["normal"]
    far = max(sum(c[k] * n[k] for k in range(3)) for b in geom["cover"]["boxes"]
              for c in ((x, y, z) for x in (b[0][0], b[1][0]) for y in (b[0][1], b[1][1]) for z in (b[0][2], b[1][2])))
    pad = float(geom["cover"].get("cell_mm", 0)) + float(geom["cover"].get("pad_mm", 0))
    return plane["offset_mm"] >= far - pad - 0.5


def _axis_aligned(n) -> bool:
    return max(abs(x) for x in n) >= 1 - 1e-6


def _opposite(feats: Mapping[str, Mapping], plane: Mapping, geom: Mapping | None = None) -> Mapping | None:
    """与平面组法向相反的平面组（压紧面）：先取零件最外侧的（零件放好后是最高的面，压板从上面伸进来不碰零件，
    ADR-0260 S5），同一档里面积最大；没有在最外侧的再取面积最大的"""
    n = plane["normal"]
    opp = [f for f in feats.values() if f["kind"] == "plane" and sum(a * b for a, b in zip(f["normal"], n)) <= -1 + 1e-6]
    if not opp:
        return None
    top = [f for f in opp if geom is not None and _outermost(geom, f)]
    return max(top or opp, key=lambda f: f["area_mm2"])


def build(geom: Mapping, rec: Mapping, code: Mapping, precise_faces: set[int] | None = None) -> dict:
    """返回 {ok, mode, setup?, feats?, why[]}。precise_faces：零件要求里标了精度（如 H7）的面——一面两销先选这样的孔"""
    feats = {f["id"]: f for f in rec["features"]}
    why: list[str] = []
    pref = code.get("preferred")
    order = [m for m in code.get("modes", []) if m in ASSEMBLABLE]
    mode = pref if pref in ASSEMBLABLE else (order[0] if order else None)
    if pref not in ASSEMBLABLE:
        why.append(f"首选定位方式“{pref or '无'}”现有拼装器还不会拼" + (f"，改用{mode}" if mode else "，也没有一面两销、3-2-1 可用"))
    if mode is None:
        return {"ok": False, "mode": pref, "why": why}
    cands = [c for c in rec["clamp_candidates"] if c["kind"] == mode]
    out_feats: dict[str, dict] = {}
    nb = T.neighbors(geom)
    if mode == "plane+2holes":
        # 先选主基准在零件最外侧的（零件放在支承上、下面不悬空），同一档里有精度要求的孔先、再按孔距
        out_ = [c for c in cands if _outermost(geom, feats[c["plane"]])]
        if out_ and out_[0] is not cands[0]:
            why.append(f"主基准选零件最外侧的平面组 {out_[0]['plane']}（孔距最大的那组 {cands[0]['plane']} 不在最外侧）")
        cands = out_ + [c for c in cands if c not in out_]
        if precise_faces:
            hit = [c for c in cands if all(set(feats[h]["faces"]) & precise_faces for h in c["holes"])]
            if hit:
                why.append(f"两孔按零件要求里标了精度的孔选（{'、'.join(hit[0]['holes'])}），不按孔距")
                cands = hit + [c for c in cands if c not in hit]
        c = cands[0]
        p = feats[c["plane"]]
        out_feats["datum"] = _feat(geom, "datum", "plane", p["faces"], f"主基准（平面组 {c['plane']}）")
        for k, h in enumerate(c["holes"]):
            out_feats[f"pin{k + 1}"] = _feat(geom, f"pin{k + 1}", "hole", _segment(geom, feats[h], _bore_face(geom, feats[h], set(p["faces"]), nb)),
                                             f"销孔 {h} Ø{min(feats[h]['diameters_mm']):g}")
        loc = [{"id": "L1", "method": "plane", "features": ["datum"], "dof": 3},
               {"id": "L2", "method": "round_pin", "features": ["pin1"], "dof": 2},
               {"id": "L3", "method": "diamond_pin", "features": ["pin2"], "dof": 1}]
        opp = _opposite(feats, p, geom)
        clamp = [{"method": "压在主基准的对面（方案骨架）", "at": ["press"]}] if opp else []
        if opp:
            out_feats["press"] = _feat(geom, "press", "plane", opp["faces"], f"压紧面（平面组 {opp['id']}）")
    else:
        # 现有拼装器的 3-2-1 只会“底面支承、侧面挡块”：三个面都要对齐坐标轴、在零件最外侧
        good = [c for c in cands if all(_axis_aligned(feats[p]["normal"]) and _outermost(geom, feats[p]) for p in c["planes"])]
        if not good:
            why.append("3-2-1 候选里没有三个面都对齐坐标轴、都在零件最外侧的，按面积最大的那组试")
        c = (good or cands)[0]
        loc = []
        for k, (pid, dof) in enumerate(zip(c["planes"], (3, 2, 1))):
            fs = feats[pid]["faces"]
            if k > 0:                                    # 第二、三基准取平面组里最大的一块面（拼装器要正好一个平面）
                fs = [max(fs, key=lambda i: geom["faces"][i]["area_mm2"])]
            out_feats[f"d{k + 1}"] = _feat(geom, f"d{k + 1}", "plane", fs, f"第 {k + 1} 基准（平面组 {pid}）")
            loc.append({"id": f"L{k + 1}", "method": "point_supports", "features": [f"d{k + 1}"], "dof": dof})
        opp = _opposite(feats, feats[c["planes"][0]], geom)
        clamp = [{"method": "压在第一基准的对面（方案骨架）", "at": ["press"]}] if opp else []
        if opp:
            out_feats["press"] = _feat(geom, "press", "plane", opp["faces"], f"压紧面（平面组 {opp['id']}）")
    if not clamp:
        why.append("第一基准没有正对的平行平面，压紧面没自动定，夹紧交人定")
    setup = {"id": "AUTO", "locating": loc, "clamping": clamp, "steps": [],
             "note": "ADR-0256 T3 按装夹码自动写的装夹；加工面没给（没有工序数据），没有按刀具让开元件"}
    return {"ok": True, "mode": mode, "candidate": c, "setup": setup, "feats": out_feats, "why": why}

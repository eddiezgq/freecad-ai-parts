"""快速出方案（ADR-0256 T3）：按装夹码选的首选定位方式，自动写出这次装夹的定位、夹紧（同人写在工序数据里的 setup），
特征定义从 T1 的识别结果来。纯函数：不联网、不调 AI、不读文件。拼装、校核照旧交给 realpart.run。

现有拼装器会拼的两种：一面两销（realpins）、3-2-1（point_supports）。V 形块、孔加端面、短圆柱加端面选得出、拼不了，照实写。
"""

from __future__ import annotations

import math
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
    r = min(hole["diameters_mm"]) / 2
    seg = dict(zip(hole["diameters_mm"], hole.get("lengths_mm", [])))
    if nb is not None and datum_faces:
        on = [i for i in cyl if any(j in datum_faces for j, _ in nb[i])]
        # 孔口那段比最细那段粗、又比它短（沉台、倒角圆柱）：销靠的是里面最细那段（ADR-0260 S5 第六步）
        on = [i for i in on if abs(geom["faces"][i]["radius_mm"] - r) < 1e-3
              or seg.get(round(2 * geom["faces"][i]["radius_mm"], 4), 0.0) >= seg.get(2 * r, 0.0)]
        if on:
            return max(on, key=lambda i: geom["faces"][i]["area_mm2"])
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


def _pull_holes(geom: Mapping, feats: Mapping[str, Mapping], plane: Mapping, cand: Mapping, nb) -> list[str]:
    """拉紧孔（ADR-0260 S5 第六步）：主基准面上开口、轴线沿主基准法向、不通、直径和两个销孔相同（同一组安装孔）的孔，
    两个销孔除外。按孔号排"""
    pf = set(plane["faces"])
    n = plane["normal"]
    dia = {min(feats[h]["diameters_mm"]) for h in cand["holes"]}
    if len(dia) != 1:
        return []
    out = []
    for f in feats.values():
        if f["kind"] != "hole" or f["id"] in cand["holes"] or f.get("through") is not False:
            continue
        if abs(abs(sum(a * b for a, b in zip(f["axis_dir"], n))) - 1) > 1e-6 or abs(min(f["diameters_mm"]) - next(iter(dia))) > 1e-6:
            continue
        if any(j in pf for i in f["faces"] for j, _ in nb[i]):
            out.append(f["id"])
    return sorted(out, key=lambda h: (len(h), h))


def _width(geom: Mapping, plane: Mapping) -> float | None:
    """载荷面宽（ADR-0260 S2a 表第 3 版，切宽上限）：平面组各面外轮廓投到面内，外接矩形的短边；没有外轮廓返回 None"""
    n = plane["normal"]
    k = max(range(3), key=lambda i: abs(n[i]))
    u = [0.0, 0.0, 0.0]
    u[(k + 1) % 3] = 1.0
    a = (n[1] * u[2] - n[2] * u[1], n[2] * u[0] - n[0] * u[2], n[0] * u[1] - n[1] * u[0])
    na = math.sqrt(sum(x * x for x in a))
    a = tuple(x / na for x in a)
    b = (n[1] * a[2] - n[2] * a[1], n[2] * a[0] - n[0] * a[2], n[0] * a[1] - n[1] * a[0])
    if any("outline" not in geom["faces"][i] for i in plane["faces"]):
        return None                                       # 有面没有外轮廓：面宽会偏小（不安全），按不知道处理
    pts = [q for i in plane["faces"] for q in geom["faces"][i]["outline"]]
    if not pts:
        return None
    pa = [sum(q[j] * a[j] for j in range(3)) for q in pts]
    pb = [sum(q[j] * b[j] for j in range(3)) for q in pts]
    return round(min(max(pa) - min(pa), max(pb) - min(pb)), 6)


def _top_load(feats: Mapping[str, Mapping], plane: Mapping, geom: Mapping) -> Mapping | None:
    """示意载荷放在哪块面上（ADR-0260 S2a）：与第一基准法向相反的平面组里，零件放好后最高的那组（在零件最外侧的先），
    同高取面积大的。没有就 None"""
    n = plane["normal"]
    opp = [f for f in feats.values() if f["kind"] == "plane" and sum(a * b for a, b in zip(f["normal"], n)) <= -1 + 1e-6]
    if not opp:
        return None
    top = [f for f in opp if _outermost(geom, f)]
    return max(top or opp, key=lambda f: (round(f["offset_mm"], 6), f["area_mm2"]))


def _prefer(cands: list, feats: Mapping[str, Mapping], mode: str, datums, why: list[str]) -> list:
    """相似零件的旧方案用的基准（ADR-0260 S15）排到最前：各基准面都落在候选的平面组、孔上才算同一组；两孔的先后照旧方案。没有就照原来的次序"""
    want = [i for _, i in datums]
    has = lambda fid, i: i in feats[fid]["faces"]
    for c in cands:
        if mode == "plane+2holes" and len(want) == 3 and has(c["plane"], want[0]):
            for hs in (list(c["holes"]), list(c["holes"])[::-1]):
                if has(hs[0], want[1]) and has(hs[1], want[2]):
                    why.append(f"基准照相似零件的旧方案：{c['plane']}、{'、'.join(hs)}（ADR-0260 S15）")
                    return [{**c, "holes": hs}, *cands]
        if mode == "3-2-1" and len(want) == 3 and all(has(p, i) for p, i in zip(c["planes"], want, strict=True)):
            why.append(f"基准照相似零件的旧方案：{'、'.join(c['planes'])}（ADR-0260 S15）")
            return [c, *cands]
    why.append("旧方案的基准在这个零件上不成一组候选，照自动选的（ADR-0260 S15）")
    return cands


def build(geom: Mapping, rec: Mapping, code: Mapping, precise_faces: set[int] | None = None, datums=None, prefer_mode: str | None = None) -> dict:
    """返回 {ok, mode, setup?, feats?, why[]}。datums：相似零件旧方案的基准 [(L1, 面序号), …]，有这样一组候选就先用它；prefer_mode：旧方案的定位方式，新零件能用就用它（ADR-0260 S15）。precise_faces：零件要求里标了精度（如 H7）的面——一面两销先选这样的孔"""
    feats = {f["id"]: f for f in rec["features"]}
    why: list[str] = []
    pref = prefer_mode if prefer_mode in code.get("modes", []) else code.get("preferred")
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
        c = (_prefer(cands, feats, mode, datums, why) if datums else cands)[0]
        p = feats[c["plane"]]
        out_feats["datum"] = _feat(geom, "datum", "plane", p["faces"], f"主基准（平面组 {c['plane']}）")
        for k, h in enumerate(c["holes"]):
            out_feats[f"pin{k + 1}"] = _feat(geom, f"pin{k + 1}", "hole", _segment(geom, feats[h], _bore_face(geom, feats[h], set(p["faces"]), nb)),
                                             f"销孔 {h} Ø{min(feats[h]['diameters_mm']):g}")
        loc = [{"id": "L1", "method": "plane", "features": ["datum"], "dof": 3},
               {"id": "L2", "method": "round_pin", "features": ["pin1"], "dof": 2},
               {"id": "L3", "method": "diamond_pin", "features": ["pin2"], "dof": 1}]
        opp = _opposite(feats, p, geom)
        pulls = _pull_holes(geom, feats, p, c, nb)
        if pulls and (opp is None or not _outermost(geom, opp)):
            # 压紧面不在最外侧（压板要伸进零件里）：改拉紧，用和销孔同组的安装孔从下面拉（ADR-0260 S5 第六步）
            at = []
            for k, h in enumerate(pulls):
                fid = f"pull{k + 1}"
                out_feats[fid] = _feat(geom, fid, "hole", _segment(geom, feats[h], _bore_face(geom, feats[h], set(p["faces"]), nb)),
                                       f"拉紧孔 {h} Ø{min(feats[h]['diameters_mm']):g}")
                at.append(fid)
            clamp = [{"method": "拉紧主基准面上和销孔同组的安装孔（方案骨架；STEP 不带螺纹，按螺孔用，要按图纸核）", "at": at,
                      "thread_unverified": True}]
            why.append(f"压紧面{'没有' if opp is None else '不在零件最外侧（压板要伸进零件里）'}，改拉紧 {'、'.join(pulls)}"
                       "（和销孔同组的盲孔；STEP 不带螺纹，是不是螺孔、什么规格要按图纸核；这组孔若都是螺孔，"
                       "销不能插螺孔，销孔要另找工艺孔）")
        else:
            clamp = [{"method": "压在主基准的对面（方案骨架）", "at": ["press"]}] if opp else []
            if opp:
                out_feats["press"] = _feat(geom, "press", "plane", opp["faces"], f"压紧面（平面组 {opp['id']}）")
    else:
        # 现有拼装器的 3-2-1 只会“底面支承、侧面挡块”：三个面都要对齐坐标轴、在零件最外侧
        good = [c for c in cands if all(_axis_aligned(feats[p]["normal"]) and _outermost(geom, feats[p]) for p in c["planes"])]
        if not good:
            why.append("3-2-1 候选里没有三个面都对齐坐标轴、都在零件最外侧的，按面积最大的那组试")
        c = (_prefer(good or cands, feats, mode, datums, why) if datums else good or cands)[0]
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
    first = feats[c["plane"]] if mode == "plane+2holes" else feats[c["planes"][0]]
    load = _top_load(feats, first, geom)
    if load is not None:
        out_feats["load"] = _feat(geom, "load", "plane", load["faces"], f"示意载荷面（平面组 {load['id']}，ADR-0260 S2a）")
    if not clamp:
        why.append("第一基准没有正对的平行平面，压紧面没自动定，夹紧交人定")
    setup = {"id": "AUTO", "locating": loc, "clamping": clamp, "steps": [],
             "note": "ADR-0256 T3 按装夹码自动写的装夹；加工面没给（没有工序数据），没有按刀具让开元件"}
    return {"ok": True, "mode": mode, "candidate": c, "setup": setup, "feats": out_feats, "why": why,
            "load_faces": sorted(load["faces"]) if load is not None else [],
            "load_width_mm": _width(geom, load) if load is not None else None}

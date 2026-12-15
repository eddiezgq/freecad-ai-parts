"""零件拓扑：面邻接图上认特征和装夹候选（ADR-0256 T1）。纯函数：只读零件几何（fixture-part-geometry/1 的 faces、edges），
不联网、不调 AI、不读文件。

面邻接图由 `tools/fixture_m1/extract_part_occ.py` 生成：每个面带类型、法向或轴线、半径、面积、面心；每条公共棱带两个面、
凹凸（convex / concave / smooth）、二面角、棱长。这里只用固定规则，每条规则认一种图案，认不出的面照实列为“未归类”：

- **圆角**：圆柱、圆环面与别的面相切光滑相接（不是同轴同半径的另一块圆柱）——铸造圆角、倒圆、腰形槽的圆头；
  整圈的孔壁（有一条整圆棱）接底角圆环不算（带底角圆角的盲孔）；
- **孔**：朝里的圆柱（外法向指向轴线）按“相邻且同轴”合成一组，连上同轴的圆锥（倒角、沉头、钻尖）、
  两段直径之间的环形平面（台阶）和封底的平面（盲孔底）；直径、各段长度（圆柱面积 ÷ 周长）、通孔还是盲孔；
- **外圆**：朝外的圆柱按同轴合组（凸台、轴颈），长度同上；
- **平面组**：同一外法向、同一平面上的几块平面合成一个（被孔、槽打断的接合面）；
- **孔组**：同直径、轴线平行、开在同一个平面组上的两个以上孔；
- **同轴孔系**：同直径、同一根轴线上分开的两个以上孔（箱体两壁上的铰链孔、轴承孔），也记作孔组（coaxial）。

装夹候选只认几何条件，能不能用由后面的拼装、校核判：
- 大平面：平面组按面积排；
- 3-2-1：两两垂直的三个平面组；
- 一面两销：平面组加两个开在它上面、轴线垂直于它的孔（孔距越大越好）；
- 孔加端面（ADR-0256 T2）：孔加与它相邻、法向沿孔轴的平面组（盘套套心轴、端面贴支承）；
- V 形块：长外圆（长 ≥ 1.5 倍直径）；短圆柱加端面：短外圆加一个法向沿轴线、与它相邻的平面组。
"""

from __future__ import annotations

import itertools
import math
from collections import defaultdict
from collections.abc import Mapping, Sequence

ANG_TOL = 1e-6           # 方向相同：单位向量点积 ≥ 1 − ANG_TOL（约 0.08°；模型是同一个 CAD 生成的，方向本来就准）
POS_TOL_MM = 1e-3        # 共面、同轴的距离容差
PERP_TOL = 1e-6          # 垂直：|点积| ≤ PERP_TOL
V_BLOCK_LD = 1.5         # V 形块定位要长外圆：长径比 ≥ 1.5（短于它只能作短圆柱定位，限两个移动自由度）
PLANE_MIN_FRAC = 0.02    # 装夹候选的平面组面积至少是最大平面组的 2%（更小的面放不下支承）
TOP_N = 10               # 每类候选最多列几个


def _dot(a, b) -> float:
    return sum(x * y for x, y in zip(a, b))


def _sub(a, b):
    return [x - y for x, y in zip(a, b)]


def _norm(a) -> float:
    return math.sqrt(_dot(a, a))


def _parallel(a, b) -> bool:
    return abs(_dot(a, b)) >= 1.0 - ANG_TOL


def _same_dir(a, b) -> bool:
    return _dot(a, b) >= 1.0 - ANG_TOL


def _line_dist(p, d, q) -> float:
    """点 q 到直线 (p, d) 的距离（d 单位向量）"""
    r = _sub(q, p)
    t = _dot(r, d)
    return _norm([r[i] - t * d[i] for i in range(3)])


def _coaxial(a: Mapping, b: Mapping) -> bool:
    return (_parallel(a["axis_dir"], b["axis_dir"]) and _line_dist(a["axis_point"], a["axis_dir"], b["axis_point"]) <= POS_TOL_MM)


class _UF:
    def __init__(self, items):
        self.p = {i: i for i in items}

    def find(self, i):
        while self.p[i] != i:
            self.p[i] = self.p[self.p[i]]
            i = self.p[i]
        return i

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)

    def groups(self):
        g = defaultdict(list)
        for i in self.p:
            g[self.find(i)].append(i)
        return sorted(sorted(v) for v in g.values())


def neighbors(geom: Mapping) -> dict[int, list[tuple[int, str]]]:
    """面 → [(相邻面, 棱的凹凸)]（一对面有几条棱就列几次）"""
    nb: dict[int, list[tuple[int, str]]] = defaultdict(list)
    for e in geom.get("edges", []):
        a, b = e["faces"]
        nb[a].append((b, e["kind"]))
        nb[b].append((a, e["kind"]))
    return nb


def _is_round(f: Mapping) -> bool:
    return f["surface"] in ("cylinder", "cone") or f.get("surface_type") in ("Toroid", "Sphere")


def recognize(geom: Mapping) -> dict:
    """返回 {features, clamp_candidates, unclassified, counts}；没有 edges（旧几何文件）抛 ValueError"""
    if "edges" not in geom:
        raise ValueError("零件几何没有面邻接图（edges）：用 extract_part_occ.py --edges 补")
    faces = geom["faces"]
    nb = neighbors(geom)
    used: set[int] = set()
    feats: list[dict] = []

    # 圆角：与别的面相切光滑相接，且那个面不是同轴同半径的圆柱（同一圆柱被接缝切开的两半也是光滑相接）
    def same_cyl(i, j):
        a, b = faces[i], faces[j]
        return (a["surface"] == b["surface"] == "cylinder" and _coaxial(a, b)
                and abs(a["radius_mm"] - b["radius_mm"]) <= POS_TOL_MM)

    full = set()                                 # 整圈的圆柱：有一条棱正好是整圆（周长 2πr）——孔壁、外圆，不是圆角
    for e in geom.get("edges", []):
        for i in e["faces"]:
            f = faces[i]
            if f["surface"] == "cylinder" and abs(e["length_mm"] - 2 * math.pi * f["radius_mm"]) <= 1e-3 * f["radius_mm"]:
                full.add(i)

    def tangent(i, j):                           # 整圈的孔壁接底角圆环（带底角圆角的盲孔）不算圆角
        return not same_cyl(i, j) and not (i in full and faces[j].get("surface_type") == "Toroid")

    fillets = sorted(i for i, f in enumerate(faces)
                     if (f["surface"] == "cylinder" and any(k == "smooth" and tangent(i, j) for j, k in nb[i]))
                     or (f.get("surface_type") == "Toroid" and any(k == "smooth" for _j, k in nb[i])))
    if fillets:
        feats.append({"id": "fillets", "kind": "fillet", "faces": fillets, "count": len(fillets)})
        used |= set(fillets)

    # 孔、外圆：朝里 / 朝外的圆柱按“相邻且同轴同半径或同轴”合组
    for inner, kind in ((True, "hole"), (False, "boss")):
        cyl = [i for i, f in enumerate(faces) if f["surface"] == "cylinder" and f.get("inner") is inner and i not in used]
        uf = _UF(cyl)
        cs = set(cyl)
        for i in cyl:
            for j, _k in nb[i]:
                if j in cs and _coaxial(faces[i], faces[j]):
                    uf.union(i, j)
        # 同轴的两段圆柱中间隔着台阶面（环形平面）或倒角：经一个中间面相连的也合组
        for i in cyl:
            for j, _k in nb[i]:
                f = faces[j]
                mid = (f["surface"] == "plane" and _parallel(f["normal"], faces[i]["axis_dir"])) or \
                      (f["surface"] == "cone" and _coaxial(f, faces[i]))
                if not mid:
                    continue
                for k2, _ in nb[j]:
                    if k2 in cs and k2 != i and _coaxial(faces[i], faces[k2]):
                        uf.union(i, k2)
        for n, grp in enumerate(uf.groups()):
            ax = faces[grp[0]]
            seg = defaultdict(float)
            for i in grp:
                r = faces[i]["radius_mm"]
                seg[round(r, 4)] += faces[i]["area_mm2"] / (2 * math.pi * r)
            # 第一遍：同轴的圆锥（倒角、沉头、钻尖）、两段之间的台阶面——与邻面的先后无关
            gs = set(grp)
            extra = []
            for i in grp:
                for j, _k in nb[i]:
                    if j in gs or j in used or j in extra:
                        continue
                    f = faces[j]
                    if f["surface"] == "cone" and _coaxial(f, ax):
                        extra.append(j)
                    elif inner and f["surface"] == "plane" and _parallel(f["normal"], ax["axis_dir"]) and _ring_between(j, grp, faces, nb):
                        extra.append(j)                               # 两段之间的台阶面
            # 第二遍：孔底（盲孔）——只认朝里的孔
            body = gs | set(extra)
            rmax = max(faces[i]["radius_mm"] for i in grp)
            bottom = set()
            if inner:
                for j in extra:                                       # 钻尖：同轴圆锥只和孔自己相邻（尖端封死）
                    if faces[j]["surface"] == "cone" and {x for x, _ in nb[j]} <= body:
                        bottom.add(j)
                near = [(j, k) for i in grp for j, k in nb[i]]
                near += [(j2, "concave") for i in grp for j, k in nb[i] if k == "smooth"      # 隔着底角圆环的孔底
                         and faces[j].get("surface_type") == "Toroid" for j2, _k2 in nb[j]]
                for j, k in near:
                    if j in body or j in bottom or j in used:
                        continue
                    f = faces[j]
                    if f["surface"] == "plane" and k == "concave" and _parallel(f["normal"], ax["axis_dir"]) \
                            and f["area_mm2"] <= math.pi * rmax * rmax * (1 + 1e-6):
                        bottom.add(j)                                 # 平底：法向沿轴、凹棱（或隔着底角圆环）、不比孔大
                    elif f.get("surface_type") == "Sphere" and k == "smooth":
                        bottom.add(j)                                 # 球底
            faces_all = sorted(body | bottom)
            d = {"id": f"{kind}{n + 1}", "kind": kind, "faces": faces_all,
                 "axis_point": ax["axis_point"], "axis_dir": ax["axis_dir"],
                 "diameters_mm": [round(2 * r, 4) for r in sorted(seg)],
                 "lengths_mm": [round(seg[r], 4) for r in sorted(seg)],
                 "length_mm": round(sum(seg.values()), 4)}
            if inner:
                d["through"] = not bottom
                if bottom:
                    d["bottom_faces"] = sorted(bottom)
            feats.append(d)
            used |= set(d["faces"])

    # 平面组：同一外法向、同一平面（孔的台阶面、盲孔底已归孔，不再进平面组）
    planes = [i for i, f in enumerate(faces) if f["surface"] == "plane" and i not in used]
    uf = _UF(planes)
    for a, b in itertools.combinations(planes, 2):
        fa, fb = faces[a], faces[b]
        if _same_dir(fa["normal"], fb["normal"]) and abs(_dot(_sub(fb["point"], fa["point"]), fa["normal"])) <= POS_TOL_MM:
            uf.union(a, b)
    for n, grp in enumerate(uf.groups()):
        f0 = faces[grp[0]]
        feats.append({"id": f"plane{n + 1}", "kind": "plane", "faces": grp, "normal": f0["normal"],
                      "offset_mm": round(_dot(f0["point"], f0["normal"]), 6),
                      "area_mm2": round(sum(faces[i]["area_mm2"] for i in grp), 4)})
        used |= set(grp)

    # 孔组：同直径、轴线平行、开在同一个平面组上
    holes = [f for f in feats if f["kind"] == "hole"]
    pgroups = [f for f in feats if f["kind"] == "plane"]
    opens = {h["id"]: _opens_on(h, pgroups, nb) for h in feats if h["kind"] in ("hole", "boss")}
    bucket = defaultdict(list)
    for h in holes:
        for p in opens[h["id"]]:
            bucket[(tuple(h["diameters_mm"]), p)].append(h)
    seen = set()
    n = 0
    for (dia, p), hs in sorted(bucket.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        key = tuple(sorted(h["id"] for h in hs))
        if len(hs) < 2 or key in seen:
            continue
        seen.add(key)
        n += 1
        feats.append({"id": f"pattern{n}", "kind": "pattern", "holes": list(key), "on_plane": p,
                      "diameters_mm": list(dia), "count": len(hs),
                      "faces": sorted(i for h in hs for i in h["faces"])})

    # 同轴孔系：同直径、同一根轴线上、分开的两个以上孔（箱体两壁上的铰链孔、轴承孔）
    uf = _UF([h["id"] for h in holes])
    hd = {h["id"]: h for h in holes}
    for a, b in itertools.combinations(holes, 2):
        if a["diameters_mm"] == b["diameters_mm"] and _parallel(a["axis_dir"], b["axis_dir"]) and \
                _line_dist(a["axis_point"], a["axis_dir"], b["axis_point"]) <= POS_TOL_MM:
            uf.union(a["id"], b["id"])
    m = 0
    for grp in uf.groups():
        if len(grp) < 2:
            continue
        m += 1
        feats.append({"id": f"coaxial{m}", "kind": "pattern", "coaxial": True, "holes": sorted(grp),
                      "diameters_mm": hd[grp[0]]["diameters_mm"], "count": len(grp),
                      "faces": sorted(i for h in grp for i in hd[h]["faces"])})

    # 一个通孔开在两个平面组上会进两个桶：孔组是另一个同直径孔组的子集的去掉，留大的
    pats = [f for f in feats if f["kind"] == "pattern" and not f.get("coaxial")]
    drop = {p["id"] for p in pats for q in pats
            if p is not q and p["diameters_mm"] == q["diameters_mm"] and set(p["holes"]) < set(q["holes"])}
    feats = [f for f in feats if f["id"] not in drop]

    unclassified = sorted(set(range(len(faces))) - used)
    cands = clamp_candidates(feats, opens)
    counts = defaultdict(int)
    for f in feats:
        counts[f["kind"]] += f.get("count", 1) if f["kind"] == "fillet" else 1
    return {"features": feats, "clamp_candidates": cands, "unclassified": unclassified,
            "counts": dict(sorted(counts.items())) | {"faces": len(faces), "unclassified": len(unclassified)}}


def _ring_between(j: int, grp: Sequence[int], faces, nb) -> bool:
    """平面 j 是不是同一组里两段不同直径圆柱之间的台阶面：它同时挨着组里两个不同半径的圆柱，
    而且除了组里的圆柱和同轴的圆锥（倒角）不挨别的面——挨着别的孔、外圆的是零件的端面，不是台阶"""
    ax = faces[grp[0]]
    rs = {round(faces[x]["radius_mm"], 4) for x, _ in nb[j] if x in grp}
    others = {x for x, _ in nb[j] if x not in grp and not (faces[x]["surface"] == "cone" and _coaxial(faces[x], ax))}
    return len(rs) >= 2 and not others


def _opens_on(h: Mapping, pgroups: Sequence[Mapping], nb) -> list[str]:
    """孔开在哪些平面组上（外圆：端面、台肩是哪些平面组）：它的某个面与平面组的某个面相邻，且平面法向沿轴线"""
    hf = set(h["faces"])
    out = []
    for p in pgroups:
        if not _parallel(p["normal"], h["axis_dir"]):
            continue
        if any(j in hf for i in p["faces"] for j, _ in nb[i]):
            out.append(p["id"])
    return out


def clamp_candidates(feats: Sequence[Mapping], opens: Mapping[str, list[str]] | None = None) -> list[dict]:
    """装夹候选（只看几何条件）：大平面、3-2-1、一面两销、孔加端面、V 形块、短圆柱加端面。每类按“越大越好”排，最多 TOP_N 个。
    只看几何：不分朝外的面还是型腔底面，不分螺孔底孔还是精孔（要读公差，ADR-0256 T2、T4）；门槛是工程判断、可调"""
    opens = opens or {}
    pl = sorted((f for f in feats if f["kind"] == "plane"), key=lambda f: -f["area_mm2"])
    out: list[dict] = []
    if pl:
        amin = PLANE_MIN_FRAC * pl[0]["area_mm2"]
        big = [p for p in pl if p["area_mm2"] >= amin]
        out += [{"kind": "plane", "plane": p["id"], "area_mm2": p["area_mm2"], "normal": p["normal"]} for p in big[:TOP_N]]
        tri = []
        for a, b, c in itertools.combinations(big, 3):
            if all(abs(_dot(x["normal"], y["normal"])) <= PERP_TOL for x, y in ((a, b), (a, c), (b, c))):
                s = sorted((a, b, c), key=lambda p: -p["area_mm2"])
                tri.append({"kind": "3-2-1", "planes": [p["id"] for p in s], "areas_mm2": [p["area_mm2"] for p in s]})
        tri.sort(key=lambda t: (-t["areas_mm2"][0], -t["areas_mm2"][1], -t["areas_mm2"][2]))
        out += tri[:TOP_N]
        holes = {f["id"]: f for f in feats if f["kind"] == "hole"}
        pins = []
        for p in big:
            on = [holes[h] for h, ps in opens.items() if p["id"] in ps and h in holes]
            for h1, h2 in itertools.combinations(on, 2):
                dist = _line_dist(h1["axis_point"], h1["axis_dir"], h2["axis_point"])
                pins.append({"kind": "plane+2holes", "plane": p["id"], "holes": sorted([h1["id"], h2["id"]]),
                             "diameters_mm": [min(h1["diameters_mm"]), min(h2["diameters_mm"])],
                             "hole_distance_mm": round(dist, 4), "area_mm2": p["area_mm2"]})
        pins.sort(key=lambda c: (-c["hole_distance_mm"], -c["area_mm2"]))
        out += pins[:TOP_N]
    # 孔加端面（ADR-0256 T2）：孔（套心轴、定位销）加与它相邻、法向沿孔轴的平面组（端面贴支承）；通孔先，再按孔径从大到小
    hf = []
    planes = {p["id"]: p for p in pl}
    for h in (f for f in feats if f["kind"] == "hole"):
        ends = [planes[p] for p in opens.get(h["id"], []) if p in planes]
        if ends:
            e = max(ends, key=lambda p: p["area_mm2"])
            hf.append({"kind": "hole+face", "hole": h["id"], "diameter_mm": min(h["diameters_mm"]), "length_mm": h["length_mm"],
                       "through": h.get("through"), "plane": e["id"], "area_mm2": e["area_mm2"]})
    hf.sort(key=lambda c: (not c["through"], -c["diameter_mm"], -c["area_mm2"]))   # 通孔先（心轴穿得过；盲的环形槽不算孔）
    out += hf[:TOP_N]
    bosses = [f for f in feats if f["kind"] == "boss"]
    for b in sorted(bosses, key=lambda f: -f["length_mm"]):
        d = max(b["diameters_mm"])
        if b["length_mm"] >= V_BLOCK_LD * d:
            out.append({"kind": "v-block", "boss": b["id"], "diameter_mm": d, "length_mm": b["length_mm"]})
        else:
            ends = opens.get(b["id"], [])                     # 与外圆相邻、法向沿轴线的平面组（端面、台肩）
            if ends:
                out.append({"kind": "short-cylinder+face", "boss": b["id"], "diameter_mm": d, "length_mm": b["length_mm"],
                            "end_planes": ends[:2]})
    return out

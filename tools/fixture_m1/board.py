"""给拼好的方案补上定位板的装板孔（ADR-0260 S16b，规则见族 locating_plate_mount）。

只在方案记录上补：螺钉、销的位置和规格写进 run["board_mount"]，按零件开孔的底板再写进开孔表；不改拼装结果，也不改任何结论。
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping

from engine.fixture import assemble as A
from engine.fixture import boardmount as BM
from engine.fixture import family as F
from tools.fixture_m1 import drilled as DR
from tools.fixture_m1 import small_bricks as SB

STEP_MM = 5.0                      # 底板上许打孔的候选格距
ON_PLATE = "底板的现成孔"
WHO = ("定位板：装板螺钉", "定位板：定位销")


def _mid(b) -> tuple[float, float]:
    return (b[0][0] + b[1][0]) / 2, (b[0][1] + b[1][1]) / 2


def shape(run: Mapping) -> dict | None:
    """定位板的外形、厚、板上的销和支承垫（底板中心为原点）；没有定位板返回 None"""
    if sch := run.get("scheme"):
        body = [b for p in sch["pieces"] if p["role"] == "board" for b in p["boxes"]]
        pins = [b for p in sch["pieces"] if p["role"] == "pin" for b in p["boxes"]]
        ids = {p["id"] for p in sch["pieces"] if p["role"] == "board"}
    else:
        shown = run["assembly"].get("shown") or []
        body, pins = ([(lo, hi) for n, lo, hi in shown if n == k] for k in ("定位板", "定位销"))
        ids = {"定位板"}
    if not body:
        return None
    rects = [(tuple(lo[:2]), tuple(hi[:2])) for lo, hi in body]
    size = [max(r[1][k] for r in rects) - min(r[0][k] for r in rects) for k in (0, 1)]
    return {"rects": rects, "size": size, "thick": max(hi[2] for _, hi in body),
            "pins": [(_mid(b), (b[1][0] - b[0][0]) / 2) for b in pins],
            "pads": [tuple(r["point"][:2]) for r in run["system"]["rows"] if r["role"] == "support" and r["element"] in ids]}


def _adapter_holes(plate: Mapping) -> list[tuple[tuple[float, float], float]]:
    """过渡板自己装在底板上的四颗沉头螺钉和两个销：(中心, 半径)（族 small_pitch_adapter_plate R2）"""
    m = plate["ports"][0]
    o, ps, d = m["frame"]["origin_mm"], m["spec"]["positions_mm"], int(m["spec"]["thread"]["value"][1:])
    sx, sy = max(p[0] for p in ps), max(p[1] for p in ps)
    small = plate["ports"][1]["spec"]["count_x"]["value"] == F.ADAPTER_COUNTS[0][0]
    pins = ((0.0, -sy / 2), (0.0, sy / 2)) if small else ((-sx / 2, 0.0), (sx / 2, 0.0))
    return [((o[0] + p[0], o[1] + p[1]), (F.SHCS_HEAD_MM[d][0] + 2.0) / 2) for p in ps] + [(p, d / 2) for p in pins]


def _grid(rects, pl) -> list[tuple[float, float]]:
    """定位板底下的候选位置：从底板左下角量起 STEP_MM 的整数倍"""
    def axis(k, half):
        lo, hi = min(r[0][k] for r in rects), max(r[1][k] for r in rects)
        a, b = int((lo + half) // STEP_MM) + 1, int((hi + half) // STEP_MM)
        return [round(i * STEP_MM - half, 4) for i in range(a, b + 1)]
    return [(x, y) for x in axis(0, pl.L / 2) for y in axis(1, pl.W / 2)]


HEEL_R_MM = {"pad": 20.0, "plate": 12.0}      # 加宽时躲开系列压板后端：以调高螺钉为心，罩住支承钉、螺钉脚；垫块在记录里有实体，照实体躲


def _busy(run: Mapping, thick: float):
    """定位板那么高的一层里还有什么：(长方形们, 圆们)；有压板的后端在哪记录里没有时返回 None"""
    from tools.fixture_m1 import group_plate as GP
    rects, discs = [], []
    whole = "scheme" in run                                    # 模板放件的记录里后端是单独的件；拼装器的记录里只有螺柱和压臂
    for cid, _, what, rot, boxes in GP.elements(run):
        if what in ("定位板", "定心销"):
            continue
        s = (run.get("straps") or {}).get(cid.split("+")[-1])
        if whole or not any(p in cid for p in A.DESIGN_PREFIXES):
            rects += [(b[0][:2], b[1][:2]) for b in boxes if b[0][2] < thick]
            continue
        if s is None or s["z"] <= thick:
            return None
        stud = GP._bolt(boxes)                                 # 记录里螺柱处是一整块方柱；压板底面在压紧点那么高，这一层里只有螺柱
        low = [b for b in boxes if b is not stud and b[0][2] < thick]
        if s["landing"] == "block" and not low:                # 该有垫块的实体却没有：不敢加宽
            return None
        rects += [(b[0][:2], b[1][:2]) for b in low]
        x, y = _mid(stud)
        r = float(re.search(r"\.css-m(\d+)-", cid)[1]) / 2
        rects.append(((x - r, y - r), (x + r, y + r)))
        u = math.radians(rot)
        if s["landing"] in HEEL_R_MM:
            discs.append(((x - s["b"] * math.cos(u), y - s["b"] * math.sin(u)), HEEL_R_MM[s["landing"]]))
    return rects, discs


def _wider(run: dict, bd: dict, rects, by) -> None:
    """加宽后的外形写回记录，编号、名字里的长宽跟着改"""
    lo, hi = ([f(p[k] for r in rects for p in r) for k in (0, 1)] for f in (min, max))
    L0, W0, L, W = *bd["size"], hi[0] - lo[0], hi[1] - lo[1]
    boxes = [[[*r[0], 0.0], [*r[1], bd["thick"]]] for r in rects]
    text = json.dumps(run, ensure_ascii=False)
    for head in ("MADE-DISC-PLATE-", "盘套定位支承板 ", "一面两销定位支承板 ", "一面两销定位板 "):
        for x in "x×":
            text = text.replace(f"{head}{L0:.0f}{x}{W0:.0f}{x}", f"{head}{L:.0f}{x}{W:.0f}{x}")
    for k in [k for k in run["assembly"]["bom"] if k.startswith("MADE-PIN-PLATE-")]:      # 这个编号是算出来的，不带长宽：外形变了要换编号
        text = text.replace(k, f"{k}-{L:.0f}x{W:.0f}")
    run.clear()
    run.update(json.loads(text))
    if sch := run.get("scheme"):
        p = next(p for p in sch["pieces"] if p["role"] == "board")
        p["boxes"], p["origin"] = boxes, [(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, 0.0]
    else:
        a = run["assembly"]
        a["shown"] = [["定位板", *b] for b in boxes] + [s for s in a["shown"] if s[0] != "定位板"]
    run["board_grown"] = {"size_was_mm": [round(L0, 1), round(W0, 1)], "size_mm": [round(L, 1), round(W, 1)], "by_mm": list(by)}


def mount(run: dict, plate: Mapping, low: float, feet=()) -> None:
    """给这个方案补装板孔；已经补过的不再补。low：零件最低点离底板多高；feet：系列压板直接顶在板面上的脚 (x, y, 离别的零件的孔中心至少多远)。
    定位板太小放不下时往外加宽（R4）"""
    if (run.get("assembly") or {}).get("status") != "ok" or (bd := shape(run)) is None or "board_mount" in run:
        return
    m, where = _pick(run, plate, bd, bd["rects"], feet)
    if m.missing and low >= bd["thick"] and (busy := _busy(run, bd["thick"])) is not None:
        w = BM.WALL_MM - 1e-6
        free = lambda r: (all(b[1][0] + w <= r[0][0] or b[0][0] - w >= r[1][0] or b[1][1] + w <= r[0][1] or b[0][1] - w >= r[1][1] for b in busy[0])
                          and all(BM._gap(c, r) >= q for c, q in busy[1]))
        pl = F._plate_thread(plate)[0]
        for rects, by in BM.grown(bd["rects"], free, (pl.L / 2, pl.W / 2)):
            m2, _ = _pick(run, plate, bd, rects, feet)
            if not m2.missing:
                m = m2
                _wider(run, bd, rects, by)
                break
    _write(run, plate, bd["thick"], m, where)


def _pick(run: Mapping, plate: Mapping, bd: Mapping, rects, feet) -> tuple[BM.Mount, str]:
    pl, _, d = F._plate_thread(plate)
    drill, near = run.get("drill"), lambda p, q: (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2
    bore = A.nominal(pl.port["spec"].get("locating_bore_diameter_mm"))
    own = [pl.hole(i, j) for i in range(pl.nx) for j in range(pl.ny)] if not drill else []
    kw = {"pins": bd["pins"], "pads": bd["pads"]}
    if drill:
        used = [(h["x_mm"] - pl.L / 2, h["y_mm"] - pl.W / 2) for h in drill["holes"]]
        at = [p for p in _grid(rects, pl) if all(near(p, q) >= (2 * d) ** 2 - 1e-6 for q in used) and all(near(p, q) >= q[2] ** 2 for q in feet)
              and abs(p[0]) <= pl.L / 2 - 2 * d + 1e-6 and abs(p[1]) <= pl.W / 2 - 2 * d + 1e-6]
        return BM.choose(rects, bd["thick"], d, bore, at, at, least=2.0 * d, **kw), "新打，写在开孔表里"
    if ".ap-" in plate["id"]:
        busy = [*((q, d / 2) for q in own), *_adapter_holes(plate)]
        at = [p for p in _grid(rects, pl) if all(near(p, q) >= (d / 2 + r + BM.WALL_MM) ** 2 - 1e-6 for q, r in busy)]
        return BM.choose(rects, bd["thick"], d, float(d), own, at, **kw), "螺钉用过渡板的现成孔；两个销孔在过渡板上另打，和定位板配做"
    return BM.choose(rects, bd["thick"], d, bore, own, own, screws_min=BM.SCREWS_MIN, longest=True, **kw), ON_PLATE


def _write(run: dict, plate: Mapping, thick: float, m: BM.Mount, where: str) -> None:
    pl, th, d = F._plate_thread(plate)
    drill, bore = run.get("drill"), A.nominal(pl.port["spec"].get("locating_bore_diameter_mm"))
    from_corner = lambda p: [round(p[0] + pl.L / 2, 2), round(p[1] + pl.W / 2, 2)]
    out = {"family": BM.FAMILY, "where": where, "frame": f"从{_name(plate)}左下角量起，mm", "screws": [from_corner(p) for p in m.screws], "dowels": [from_corner(p) for p in m.dowels]}
    if m.screws:
        out["screw"] = f"ISO10642-M{d}x{m.length:g}-8.8"
    if m.dowels:
        out["dowel"] = f"PIN-D{m.dowel_d:g}"
    if m.screws and where == ON_PLATE:
        out["check"] = "底板孔口的定位孔多深、螺纹攻多深没有数据，螺钉拧进多少够不够判不了，照样本核对"
    if m.missing:
        out["missing"] = m.missing
    if g := run.pop("board_grown", None):
        out["grown"] = g
    run["board_mount"] = out
    if drill:
        n = len(drill["holes"])
        for who, ps, b in ((WHO[0], out["screws"], None), (WHO[1], out["dowels"], bore)):
            for x, y in ps:
                n += 1
                drill["holes"].append({"no": f"H{n}", "x_mm": x, "y_mm": y, "thread": th, "depth_mm": 2.0 * d, "bore_mm": b, "use": who})
        lack = [*([f"定位板的装板孔（{m.missing}）"] if m.missing else []), *([DR.AUX_LACK] if DR.AUX_LACK in drill.pop("missing", "") else [])]
        if lack:
            drill["missing"] = "、".join(lack) + "还没定，不在表里"
    _say(run, out, thick, _name(plate))


def _name(plate: Mapping) -> str:
    return "过渡板" if ".ap-" in plate["id"] else "底板"


def _say(run: dict, m: dict, thick: float, on: str) -> None:
    """清单加螺钉、销，步骤加一句"""
    for key, ps in (("screw", m["screws"]), ("dowel", m["dowels"])):
        if ps:
            run["bom_lines"].append({"id": m[key], "count": len(ps), "source": "标准件，另购（装定位板）"})
    xy = lambda ps: "、".join(f"({x:g}, {y:g})" for x, y in ps)
    text = [*(["先插销，再照底板的孔配作沉孔"] if m["screws"] and m["dowels"] else []), *([f"{len(m['screws'])} 颗沉头螺钉 {m['screw']} 压在{on}上，位置 {xy(m['screws'])}，头和板面平"] if m["screws"] else []),
            *([f"两个圆柱销 Ø{m['dowel'][5:]} 定准位置，在 {xy(m['dowels'])}；用带内螺纹的销，销顶不高出板面；板上打方向标记，免得转 180° 装反"] if m["dowels"] else []), *([f"定位板从 {g['size_was_mm'][0]:g} × {g['size_was_mm'][1]:g} 加宽到 {g['size_mm'][0]:g} × {g['size_mm'][1]:g}，好放螺钉和销"] if (g := m.get("grown")) else []),
            *([m["check"]] if m.get("check") else []), *([f"还缺：{m['missing']}"] if m.get("missing") else [])]
    steps = run["assembly"]["steps"]
    clean = lambda t: re.sub(r"（底板孔 \[\[.*?\]\]）|\d+ 颗螺钉装在底板孔 \[\(.*?\)\]；", "", t)      # 原来那句列的是板下盖住的所有孔位，不是真拧螺钉的
    steps[:] = map(clean, steps)
    for p in (run.get("scheme") or {}).get("pieces", []):
        if p["role"] == "board" and p.get("note"):
            p["note"] = clean(p["note"])
    at = next((i for i, t in enumerate(steps) if "定位支承板" in t or "定位板" in t), 0)
    steps.insert(at + 1, "定位板用 " + "；".join(text) + f"（从{on}左下角量起，板厚 {thick:g} mm；ADR-0260 S16b）。")


def plate_of(run: Mapping, real_plates) -> Mapping:
    """这个方案用的那块底板：标准底板、过渡板，或者按零件开孔的底板"""
    if drill := run.get("drill"):
        d = int(drill["holes"][0]["thread"][1:])
        ref = next(r for r in DR.refs(real_plates) if F._plate_thread(r)[2] == d)
        return F.drilled_plate(*drill["size_mm"][:2], ref).comp
    return next(p for p in [*real_plates, *SB.adapters(SB.base_plate(real_plates))] if p["id"] == run["assembly"]["plate"])


def finish(out: dict, geom: Mapping, real_plates) -> dict:
    """自动出方案、改旧方案的最后一步：真件库那套补上装板孔"""
    from tools.fixture_m1 import group_plate as GP
    run = (out.get("runs") or {}).get("real")
    if run is None or (run.get("assembly") or {}).get("status") != "ok" or shape(run) is None or (go := SB.placed(run, geom)) is None:
        return out
    lo, hi = geom["bbox_mm"]
    low = min(go((x, y, z))[2] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2]))
    mount(run, plate_of(run, real_plates), low, GP.feet(run))
    return out

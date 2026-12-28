"""按零件开孔的底板（ADR-0260 S11）：标准底板拼不出来或没过关时，用自研底板（族 drilled_base_plate）另拼一套，和标准底板那套并排比；
给开孔表。由 auto_plan 调用，不判新的东西：夹得住等结论都是原来的校核算的。"""
from __future__ import annotations

import itertools
import json
import math
import re
from collections.abc import Mapping

from engine.fixture import assemble as A
from engine.fixture import family as F
from tools.fixture_m1 import small_bricks as SB

KITS = ("标准底板", "按零件开孔")
BOARD_LACK, AUX_LACK = "定位板装到底板上的螺钉孔", "辅助支承的安装孔（型号还没选）"      # 开孔表里可能缺的
SMALLER_TRIES = 3        # 换小底板最多试几档
ROOM_MM = 400.0          # drilled_base_plate R1：先拼的一档，零件外包两向各加多少


def refs(real_plates) -> list[Mapping]:
    """每种螺纹取一块目录孔系底板做参照（螺纹、定位孔直径照它），螺纹小的在前"""
    by: dict[int, Mapping] = {}
    for p in sorted(real_plates, key=lambda p: p["id"]):
        d = F._plate_thread(p)[2]
        if d is not None and d in F.SHCS_HEAD_MM:
            by.setdefault(d, p)
    return [by[d] for d in sorted(by) if d >= 12]


def small_plates(real_plates) -> list[dict]:
    """小件另给一块 M8 孔的底板（ADR-0260 S24）：目录孔系底板没有 M8 的，照 M12 那块把螺纹、定位孔直径换成 8；压板有 M8 的一档"""
    r = next((p for p in refs(real_plates) if F._plate_thread(p)[2] == 12), None)
    if r is None:
        return []
    r = json.loads(json.dumps(r, ensure_ascii=False).replace("M12", "M8"))
    for q in r["ports"]:
        if isinstance((q.get("spec") or {}).get("locating_bore_diameter_mm"), dict):
            q["spec"]["locating_bore_diameter_mm"] = F._design(8.0, F.DRILL_FAMILY, "R2")
    c = F.drilled_plate(F.DRILL_LENGTHS[0], F.DRILL_LENGTHS[0], r).comp
    return [] if c is None else [c]


def ref_of(d: int, real_plates) -> Mapping:
    """螺纹 M{d} 的开孔底板照哪块做"""
    return next(r for r in [*refs(real_plates), *small_plates(real_plates)] if F._plate_thread(r)[2] == d)


def first_plates(geom: Mapping, real_plates) -> list[dict]:
    """先拼的一档：零件最大的两个外包尺寸各加 ROOM_MM，不超过系列上限；每种螺纹一块"""
    size = sorted((geom.get("obb") or {}).get("size_mm") or [b - a for a, b in zip(*geom["bbox_mm"], strict=True)])[::-1]
    lx = min(size[0] + ROOM_MM, F.DRILL_LENGTHS[-1])
    s = F.drill_size(lx, min(size[1] + ROOM_MM, F.DRILL_WIDTHS[-1], lx))
    return [c for c in (F.drilled_plate(*s, r).comp for r in refs(real_plates)) if c is not None] if s else []


def _boxes(run: Mapping) -> list:
    sch = run.get("scheme")
    if sch:
        return [b for p in sch["pieces"] for b in p["boxes"]] + sch["part_boxes"]
    a = run["assembly"]
    return [b for c in a["columns"] for p in c["parts"] for b in p["solids"]] + [[lo, hi] for _, lo, hi in a.get("shown") or []]


def smaller(run: Mapping, geom: Mapping, plate: Mapping, real_plates) -> list[dict]:
    """R1：装得下零件、元件包络和孔（中心离边 2d）、又比现在小的几档，从小到大，最多 SMALLER_TRIES 档"""
    pl, _, d = F._plate_thread(plate)
    go = SB.placed(run, geom)
    if go is None:
        return []
    lo, hi = geom["bbox_mm"]
    pts = [go((x, y, z))[:2] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]
    pts += [q[:2] for b in _boxes(run) for q in b]
    for h in run["drill"]["holes"]:
        x, y = h["x_mm"] - pl.L / 2, h["y_mm"] - pl.W / 2
        pts += [(x - 2 * d, y - 2 * d), (x + 2 * d, y + 2 * d)]
    a, b = sorted((max(p[k] for p in pts) - min(p[k] for p in pts) for k in (0, 1)), reverse=True)
    ok = sorted(((L, W) for L in F.DRILL_LENGTHS for W in F.DRILL_WIDTHS
                 if L >= W and L >= a - 1e-6 and W >= b - 1e-6 and L * W < pl.L * pl.W - 1e-6), key=lambda s: (s[0] * s[1], s[0]))
    ref = ref_of(d, real_plates)
    return [F.drilled_plate(*s, ref).comp for s in ok[:SMALLER_TRIES]]


def _bore(comp: Mapping | None) -> bool:
    """装在底板上的件要不要孔口定位孔：靠螺纹拧进、螺钉压住的不要；查不到的（自研件都用螺钉）不要"""
    port = next((p for p in (comp or {}).get("ports", []) if p.get("id") == "mount"), None)
    kind = ((port or {}).get("spec", {}).get("mount_kind") or {}).get("value")
    return port is not None and kind not in ("thread", "screw")


def add_table(run: dict, uses: list, plate: Mapping, comps: Mapping) -> None:
    """开孔表写进 run["drill"]，步骤里的孔号换成表里的号。uses = [(孔位格号们, 主孔, 底下那件 id, 装什么)]"""
    rows = [(c, _bore(comps.get(cid)), who) for holes, _, cid, who in uses for c in holes]
    holes, bad = F.drilled_holes(plate, rows)
    no = {h.cell: h.no for h in holes}
    pl = A.plate_info(plate)
    run["drill"] = {"plate": plate["id"], "size_mm": [pl.L, pl.W, pl.H], "bad": bad,
                    "holes": [{"no": h.no, "x_mm": h.x_mm, "y_mm": h.y_mm, "thread": h.thread, "depth_mm": h.depth_mm,
                               "bore_mm": h.bore_mm, "use": h.used_by} for h in holes]}
    steps = run["assembly"].get("steps") or []

    def named(m):
        return f"在底板 {no.get((round(float(m[1]), 4), round(float(m[2]), 4)), m[0])} 孔"
    main = {no.get((round(float(c[0]), 4), round(float(c[1]), 4))): [no[round(h[0], 4), round(h[1], 4)] for h in hs]
            for (_, c, *_), (hs, _, _, who) in itertools.pairwise(uses) if c is not None and who.endswith("后端支承块螺钉")}
    named_steps = [re.sub(r"在底板第 \(([\d.]+), ([\d.]+)\) 孔", named, t) for t in steps]
    run["assembly"]["steps"] = [t + (f"先用 {'、'.join(main[m[1]])} 两个孔把后端{'垫块装好，调高螺钉顶在块顶' if any(c.strip().startswith(A.DESIGN_PREFIXES[1]) for c in (run['assembly'].get('bom') or {})) else '支承块装好，支承钉拧在块顶'}。" if (m := re.search(r"在底板 (H\d+) 孔", t)) and m[1] in main else "")
                                for t in named_steps]
    for b in run.get("bom_lines") or []:
        if b["id"] == plate["id"]:
            b["source"], b["note"] = "要做（自研设计件）", "按零件开孔的专用底板，换零件要重新做"
    lack = []
    shown = [n for n, *_ in run["assembly"].get("shown") or [] if "定位板" in n]
    if shown:
        lack.append(BOARD_LACK)                               # 由 board.finish 补（ADR-0260 S16b）
    if any(r.get("role") == "aux" for r in (run.get("system") or {}).get("rows", [])) or run_aux(run):
        lack.append(AUX_LACK)
    if lack:
        run["drill"]["missing"] = "、".join(lack) + "还没定，不在表里"


def uses_of(assembly) -> list:
    """每根元件柱要板上哪些孔。压板后端有等高支承时（占四个孔位），支承钉拧在支承块顶上，它正下方板上不用打孔"""
    out = []
    for c in assembly.columns:
        cid, kind = c.parts[0].elem.comp_id, c.parts[0].elem.kind
        if cid.startswith(A.DESIGN_PREFIXES):
            _, *rest = sorted(c.holes, key=lambda h: math.dist(h, c.cell))
            out.append(([c.cell], c.cell, cid, f"{c.target}：压板螺柱"))
            if rest:                                      # 系列压板的调高螺钉直接顶底板时后端没有孔
                out.append((rest[1:], None, cid, f"{c.target}：后端支承块螺钉") if len(rest) == 3 else (rest, None, cid, f"{c.target}：后端支承钉"))
        else:
            what = {"rest_pad": "支承钉", "stop": "挡块", "side_clamp": "侧压器"}.get(kind, A.KIND_TEXT.get(kind, kind))
            out.append((sorted(c.holes), c.cell, cid, f"{c.target}：{what}"))
    return out


def scheme_uses(p) -> list:
    """模板放件同样：同一块压板有等高支承的，支承钉正下方不打孔"""
    on = {x.group for x in p.pieces if x.role == "riser"}
    return [(list(x.holes), None, x.comp_id, x.name) for x in p.pieces if x.holes and not (x.role == "heel" and x.group in on)]


def aux_count(findings) -> int:
    """结论要靠几个自动加的辅助支承（ADR-0260 S12）。findings：判定文字"""
    return sum(1 for m in findings if m.startswith("压点") and "自动加辅助支承" in m)


def run_aux(run: Mapping) -> int:
    return aux_count(m for it in (run.get("items") or {}).values() for _, m in it["findings"])


def contact_share(center, d: float, run: Mapping, geom: Mapping, n: int = 200) -> float | None:
    """支承钉圆工作面有多少压在零件第一基准面上（扣掉悬出边外的和压在孔上的）。基准面没有轮廓返回 None"""
    go = SB.placed(run, geom)
    fid = next((f for x, f in run.get("datums") or [] if x == "L1"), None)
    face = next((f for f in geom["faces"] if f"F{f['index']}" == fid), None)
    if go is None or face is None or not face.get("outline"):
        return None
    rings = [[go(p)[:2] for p in r] for r in (face["outline"], *(face.get("holes") or []))]
    tot = hit = 0
    for i in range(n):
        for j in range(n):
            u, v = (i + 0.5) / n * 2 - 1, (j + 0.5) / n * 2 - 1
            if u * u + v * v > 1:
                continue
            tot += 1
            x, y = center[0] + u * d / 2, center[1] + v * d / 2
            hit += sum(1 for r in rings for a, b in zip(r, [*r[1:], r[0]], strict=True)
                       if (a[1] > y) != (b[1] > y) and x < a[0] + (y - a[1]) * (b[0] - a[0]) / (b[1] - a[1])) % 2
    return hit / tot


def pad_loads(res, comps: Mapping, run: Mapping | None = None, geom: Mapping | None = None) -> list[dict]:
    """底面三个定位支承在压板最大压力下各扛多少（零件当刚体，只算压板往下压的静力平衡；切削力、侧压没算）。
    有辅助支承、不是三个支承、力算不出的返回空表。平均压强按工作面真正压在零件上的那部分算
    （contact：占全工作面的比例；给了 run、geom 才算得出，不给按全面积）（ADR-0260 S12）"""
    a = res.assembly
    made = {cid: sm for cid, sm in res.designed}
    if aux_count(f.message for r in res.items.values() for f in r.findings):
        return []
    pads = [(c.target, c.contact, c.parts[-1].elem.comp_id) for c in a.columns if c.contact is not None and c.press is None and c.target.startswith("L1.")]
    top = [c for c in a.columns if c.press is not None and c.press_dir[2] < -0.5]
    if len(pads) != 3 or not top:
        return []
    fs = []
    for c in top:
        sm = made.get(c.parts[-1].elem.comp_id)
        dp = sm.heel_dia(comps) if sm is not None else None
        if dp is None:
            return []
        fs.append((F.strap_force_max(sm.comp, dp), c.press))
    (x1, y1), (x2, y2), (x3, y3) = (p[1][:2] for p in pads)
    det = (x2 - x1) * (y3 - y1) - (x3 - x1) * (y2 - y1)
    if abs(det) < 1e-6:
        return []
    share = [0.0, 0.0, 0.0]
    for f, (x, y, _) in fs:
        b = ((x - x1) * (y3 - y1) - (x3 - x1) * (y - y1)) / det
        c_ = ((x2 - x1) * (y - y1) - (x - x1) * (y2 - y1)) / det
        for k, w in enumerate((1 - b - c_, b, c_)):
            share[k] += f * w
    out = []
    for (n, at, cid), r in zip(pads, share, strict=True):
        d = F._num_param(comps[cid], "contact_diameter_mm") if cid in comps else None
        k = contact_share(at, d, run, geom) if d and run is not None and geom is not None else 1.0
        out.append({"name": n, "id": cid, "force_n": round(r), "contact": None if k is None else round(k, 2),
                    "mpa": None if not d or not k else round(r / (math.pi / 4 * d * d * k))})
    return out


def load_text(loads: list[dict]) -> str:
    w = max(loads, key=lambda r: r["force_n"])
    return (f"底面支承钉缺允许载荷：压板按可能的最大压力压下来，{w['name']} 最重约 {w['force_n'] / 1000:.0f} kN"
            + ("" if not (ms := [r for r in loads if r["mpa"]]) else
               f"；{(p := max(ms, key=lambda r: r['mpa']))['name']} 压强最高，平均约 {p['mpa']} MPa（工作面只有 {p['contact'] * 100:.0f}% 压在零件上）")
            + "，目录没给允许载荷，扛不扛得住判不了")


def depends(run: Mapping) -> str:
    """夹得住的结论靠哪些没落实的件（辅助支承、侧压器）；没有返回空串"""
    aux = next((b for b in run.get("bom_lines") or [] if b["id"].startswith("辅助支承")), None)
    side = any((c.get("press_dir") or [0, 0, -1])[2] > -0.5 for c in run["assembly"]["columns"] if c["press"] is not None)
    return "".join([f"这个结论要靠 {aux['count']} 个辅助支承顶在压板正下方：{aux['note']}" if aux else "",
                    "；还算进了侧压器的推力（目录值，拧紧力矩没写）" if side and aux else "这个结论算进了侧压器的推力（目录值，拧紧力矩没写）" if side else ""])


def better(std: Mapping, new: Mapping) -> tuple[bool, str]:
    """同 small_bricks.better，但都过关时留标准底板（能反复用、不用加工）"""
    if SB.passed(std) and SB.passed(new):
        return False, "两套都过关，留标准底板"
    use, why = SB.better(std, new)
    return use, why


def note(tab: Mapping, use: str, why: str, size=None, need: str = "") -> str:
    def say(x):
        if not x["assembled"]:
            return "没拼出来"
        return f"{x['label'] or '夹得住判不了'}" + ("" if x["s"] is None else f" {x['s']:.3g} 倍") + f"、压板 {x['clamps']} 块"
    return (f"标准底板没过关，再用按零件开孔的底板{'' if size is None else f'（{size[0]:g} × {size[1]:g} × {size[2]:g}）'}拼一套比较（ADR-0260 S11）："
            + "；".join(f"{k}{say(tab[k])}" for k in KITS) + f"。{why.replace('两套都没拼出来', '两套都没拼出来，照旧')}，用{use}"
            + ("；开孔底板是专用件，换零件要重新做" if use == KITS[1] else "") + (f"。{need}" if use == KITS[1] and need else ""))

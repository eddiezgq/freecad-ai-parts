"""小零件用小规格砖（ADR-0260 S9）：外形最长边不超过 small_part.max_length_mm 的零件，用小孔距过渡板（M8、孔距 25）和 M8 元件另拼一套，
和大砖那套并排比；另量“压板盖住零件多少”。由 auto_plan 调用，不判新的东西：夹得住等结论都是原来的校核算的。
"""
from __future__ import annotations

import math
import re
from collections.abc import Mapping

from engine.fixture import assemble as A
from engine.fixture import family as F

BETTER_S = 0.05        # 两套都没过关时 s* 至少大这么多才换（同 S8）
BETTER_COVER = 0.01    # 两套都过关时，盖住的比例至少少这么多才换（只为滤掉取样误差）
KITS = ("大砖", "小砖")
LOADS = ("小件档", "普通档")


def is_small(geom: Mapping, table: Mapping) -> bool:
    """最小外包长方体的最长边不超过小件档的上限（没有外包长方体按坐标轴外包，偏大）"""
    size = (geom.get("obb") or {}).get("size_mm") or [b - a for a, b in zip(*geom["bbox_mm"], strict=True)]
    return max(size) <= table["small_part"]["max_length_mm"]["value"] + 1e-9


def base_plate(plates) -> Mapping | None:
    """垫在过渡板下面的底板：能生成过渡板的底板里面积最小的一块"""
    ok = [p for p in plates if F.adapter_plate(p, 0).comp is not None]
    return min(ok, key=lambda p: (A.plate_info(p).L * A.plate_info(p).W, p["id"]), default=None)


def adapters(base: Mapping) -> list[dict]:
    return [c for c in (F.adapter_plate(base, k).comp for k in range(len(F.ADAPTER_COUNTS))) if c is not None]


# ---------------------------------------------------------------- 压板盖住零件多少
def placed(run: Mapping, geom: Mapping):
    """零件坐标 → 底板坐标的函数；没拼出来返回 None"""
    sch = run.get("scheme")
    dot = lambda m, v: [sum(m[i][k] * v[k] for k in range(3)) for i in range(3)]
    if sch:
        if not sch.get("ok"):
            return None
        m, off = sch["rotation"], sch["offset"]
        return lambda v: [a + b for a, b in zip(dot(m, v), off, strict=True)]
    pose = (run.get("assembly") or {}).get("pose")
    if not run.get("rotation") or not pose:
        return None
    m, (lo, hi), (rot, tx, ty, tz) = run["rotation"], geom["bbox_mm"], pose
    cs = [dot(m, (x, y, z)) for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]
    mn = [min(c[k] for c in cs) for k in range(3)]
    c_, s_ = math.cos(math.radians(rot)), math.sin(math.radians(rot))

    def go(v):
        r = [a - b for a, b in zip(dot(m, v), mn, strict=True)]
        return [r[0] * c_ - r[1] * s_ + tx, r[0] * s_ + r[1] * c_ + ty, r[2] + tz]
    return go


def _clamp_rects(run: Mapping) -> list[tuple]:
    sch = run.get("scheme")
    if sch:
        boxes = [b for p in sch["pieces"] if p["role"] == "clamp" for b in p["boxes"]]
    else:
        boxes = [b for c in run["assembly"]["columns"] if c["press"] is not None for p in c["parts"] for b in p["solids"]]
    return [(b[0][0], b[0][1], b[1][0], b[1][1]) for b in boxes]


def clamp_cover(run: Mapping, geom: Mapping, n: int = 400) -> float | None:
    """压板（按包络）从上往下看盖住零件俯视面积的比例。零件俯视形状取不竖直的平面的外轮廓（扣内孔）投影取并，按细网格数格子
    （最长边 n 格）；轴类横放没有这样的平面当俯视轮廓，返回 None"""
    go = placed(run, geom)
    if go is None or (run.get("scheme") or {}).get("family") == "shaft-V":
        return None
    faces = []
    for f in geom["faces"]:
        if f.get("surface") != "plane" or not f.get("outline"):
            continue
        a, b = go((0, 0, 0)), go(f["normal"])
        if abs(b[2] - a[2]) > 0.1:                        # 不竖直的平面
            faces.append([[go(p)[:2] for p in ring] for ring in (f["outline"], *(f.get("holes") or []))])
    if not faces:
        return None
    pts = [p for rings in faces for p in rings[0]]
    x0, y0 = min(p[0] for p in pts), min(p[1] for p in pts)
    w, h = max(p[0] for p in pts) - x0, max(p[1] for p in pts) - y0
    s = max(w, h) / n
    if s <= 0:
        return None
    nx, ny = max(1, math.ceil(w / s)), max(1, math.ceil(h / s))
    rects = _clamp_rects(run)
    total = hit = 0
    for j in range(ny):
        y = y0 + (j + 0.5) * s
        row = bytearray(nx)
        for rings in faces:                                # 奇偶规则：外轮廓、内孔的交点一起排，隔一段填一段
            xs = sorted(a[0] + (y - a[1]) * (b[0] - a[0]) / (b[1] - a[1])
                        for r in rings for a, b in zip(r, [*r[1:], r[0]], strict=True) if (a[1] > y) != (b[1] > y))
            for p, q in zip(xs[::2], xs[1::2], strict=False):
                i0, i1 = max(0, math.ceil((p - x0) / s - 0.5)), min(nx, math.ceil((q - x0) / s - 0.5))
                if i1 > i0:
                    row[i0:i1] = b"\x01" * (i1 - i0)
        total += sum(row)
        cov = bytearray(nx)
        for a0, b0, a1, b1 in rects:
            if b0 <= y <= b1:
                i0, i1 = max(0, math.ceil((a0 - x0) / s - 0.5)), min(nx, math.ceil((a1 - x0) / s - 0.5))
                if i1 > i0:
                    cov[i0:i1] = b"\x01" * (i1 - i0)
        hit += sum(1 for p, q in zip(row, cov, strict=True) if p and q)
    return None if total == 0 else round(hit / total, 4)


# ---------------------------------------------------------------- 比较
def _assembled(run: Mapping) -> bool:
    return (run.get("assembly") or {}).get("status") == "ok" or bool((run.get("scheme") or {}).get("ok"))


def summary(run: Mapping | None, geom: Mapping) -> dict:
    """一套方案的几个比较数：拼没拼出、F3 以外不通过几条、夹得住的结论和 s*、压板盖住多少、压板几块"""
    if not run or not _assembled(run):
        return {"assembled": False, "other_fails": None, "label": None, "s": None, "cover": None, "clamps": 0}
    items = run.get("items") or {}
    fs = [(s, m) for it in items.values() for s, m in it.get("findings", [])]
    hold = items.get("夹得住") or {}
    msg = next((m for _, m in hold.get("findings", []) if m.startswith("F3：夹")), "")
    got = re.search(r"(-?[\d.]+(?:e-?\d+)?) 倍", msg)
    sch = run.get("scheme")
    clamps = sum(1 for p in sch["pieces"] if p["role"] == "clamp") if sch else sum(1 for c in run["assembly"]["columns"] if c["press"] is not None and (c.get("press_dir") or [0, 0, -1])[2] < -0.5)   # 侧压器不算压板
    return {"assembled": True, "other_fails": sum(1 for s, m in fs if s == "fail" and not m.startswith("F3")),
            "label": hold.get("label") or ("不通过" if hold.get("status") == "fail" else None), "s": float(got[1]) if got else None, "cover": clamp_cover(run, geom) if clamps else None, "clamps": clamps}


def passed(x: Mapping) -> bool:
    return x["label"] in ("示意通过", "通过")


def better(big: Mapping, small: Mapping) -> tuple[bool, str]:
    """小砖那套是不是更好（同 S8：拼得出、F3 以外不通过的少、夹得住通过依次比；都一样时，都过关的比压板盖住零件多少、少的好，
    都没过关的比 s*）。返回 (用小砖, 理由)"""
    rank = lambda x: (x["assembled"], -(x["other_fails"] or 0), passed(x))
    a, b = rank(big), rank(small)
    if a != b:
        k = next(i for i in range(3) if a[i] != b[i])
        return b > a, ("能不能拼出来", "夹得住以外不通过的条数", "夹得住过没过关")[k] + "不同"
    if not big["assembled"]:
        return False, "两套都没拼出来"
    if passed(big):
        if big["cover"] is None or small["cover"] is None:
            return False, "两套都过关，压板盖住多少量不出，留大砖"
        return small["cover"] < big["cover"] - BETTER_COVER, "两套都过关，比压板盖住零件多少"
    return (small["s"] or 0.0) > (big["s"] or 0.0) + BETTER_S, "两套都没过关，比能放大几倍"


def add_base(run: dict, base: Mapping) -> None:
    """小砖那套的清单、步骤里补上过渡板下面的大底板（拼装时过渡板就是底板，只把它当起点）"""
    top = run["scheme"]["plate"] if run.get("scheme") else run["assembly"]["plate"]
    run["base_plate"] = base["id"]
    for b in run.get("bom_lines") or []:
        if b["id"] == top:
            b["source"] = "要做（自研设计件）"
    run.setdefault("bom_lines", []).append({"id": base["id"], "count": 1, "source": "底板（库存没登记件数）"})
    run["bom_lines"] += [{"id": "ISO4762-M12x25-8.8", "count": 4, "source": "标准件，另购（装过渡板的螺钉）"},
                         {"id": "PIN-D12", "count": 2, "source": "标准件，另购（过渡板定位的圆柱销，长度出图时按底板孔深定）"}]
    steps = (run.get("assembly") or {}).get("steps")
    if steps:
        steps[0] = (f"底板 {base['id']} 放平；小孔距过渡板 {top} 用四颗 M12×25 内六角螺钉和两个 Ø12 圆柱销装在底板中间的孔上，"
                    "下面各步的孔号都是过渡板顶面小孔网的")


def note(tab: Mapping, use: str, why: str) -> str:
    def say(x):
        if not x["assembled"]:
            return "没拼出来"
        s = "" if x["s"] is None else f" {x['s']:.3g} 倍"
        return f"{x['label'] or '夹得住判不了'}{s}" + ("" if x["cover"] is None else f"、压板盖住零件 {x['cover'] * 100:.0f}%")
    return ("小零件大砖、小砖各拼一套比较（ADR-0260 S9；盖住多少按平面投影和压板包络估）：" + "；".join(f"{k}（{ld}）{say(tab[k][ld])}" for ld in LOADS for k in KITS)
            + f"。按小件档挑，{why}，用{use}")

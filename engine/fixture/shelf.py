"""架子（ADR-0260 S30）：架上有哪些常备件、几块底板各打了哪些孔；一套夹具从架上拿什么、板上添哪几个孔、要新做什么。

纯函数：不联网、不调 AI、不读写文件；架子是普通的字典，用过以后返回一个新的。
- **新做几样**：专用件一种一样（标准直径的销做了留在架上，按常备件数，ADR-0260 S31）；软钳口、软爪一副一样；架上没有、或者不够用的常备件一种一样；起一块新底板一样。添孔不算样，另数；
- **底板**：先在同螺纹的现有板上找添孔最少的位置（kit._best，规则同成组底板），都放不下才起新板。
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence

from engine.fixture import groupplate as GP
from engine.fixture import kit as K

FORMAT = "fixture-shelf/1"


def _shared(p: Mapping) -> GP.Shared:
    return GP.Shared((float(p["size_mm"][0]), float(p["size_mm"][1])), float(p["thread"][1:]), {},
                     [[h[0], h[1], h[2], dict(h[3])] for h in p["holes"]], [tuple(q) for q in p["feet"]])


def fixture(pid: str, q: Mapping) -> GP.Fixture:
    """并底板用的一套（tools/fixture_m1/kit.fixture 写的那种）"""
    return GP.Fixture(pid, tuple(GP.Hole(*h) for h in q["holes"]), tuple(q["box"]), tuple(tuple(v) for v in q["feet"]))


def fit_plate(pid: str, q: Mapping, plates: Sequence[Mapping], sizes: Sequence[Sequence[float]]) -> dict | None:
    """这套夹具放在哪块板上：{plate, new, spot, add, same, bore?}；新板最大一档也放不下返回 None"""
    f, same_th = fixture(pid, q), [p for p in plates if p["thread"] == q["thread"]]
    best = None
    for turns in ((0,), (180,)):
        for p in same_th:
            b = K._best(f, _shared(p), 5.0, turns)
            if b is not None and (best is None or b[:2] < best[0]):
                best = (b[:2], p["id"], b[2])
        if best is not None:
            break
    if best is not None:
        old = next(p for p in same_th if p["id"] == best[1])
        return _put(f, old, best[2]) | {"plate": best[1], "new": False}
    n = 1 + sum(p["thread"] == q["thread"] for p in plates)
    for L, W in sizes:
        blank = {"id": f"{q['thread']}-{n}", "thread": q["thread"], "size_mm": [float(L), float(W)], "holes": [], "feet": []}
        b = K._best(f, _shared(blank), 5.0, (0,))
        if b is not None:
            return _put(f, blank, b[2]) | {"plate": blank["id"], "new": True, "size_mm": blank["size_mm"]}
    return None


def _put(f: GP.Fixture, p: Mapping, s: GP.Spot) -> dict:
    sh = _shared(p)
    n, was = len(sh.holes), [h[2] for h in sh.holes]
    GP._add(sh, f, s)
    bad = GP.problems(sh, [f])
    if bad:                                                        # 找位置时已经按同样的规则查过，走到这里是程序错了
        raise ValueError(f"{f.id} 放到 {p['id']} 上没查过：{bad[:3]}")
    bore = [[h[0], h[1], h[2], h[3][f.id]] for h, b in zip(sh.holes, was, strict=False) if b is None and h[2] is not None]      # 现成的孔没有孔口定位孔，这套要：得加工，算一个孔
    return {"spot": [s.turn, s.dx, s.dy], "add": [[h[0], h[1], h[2], h[3][f.id]] for h in sh.holes[n:]], "same": len(f.holes) - (len(sh.holes) - n), **({"bore": bore} if bore else {})}


def need(pid: str, bom: Mapping[str, int], q: Mapping | None, shelf: Mapping, pin_od_max: float, sizes: Mapping[str, Sequence[Sequence[float]]],
         pins: Sequence[float] = ()) -> dict:
    """pins：哪些直径算标准销。一套夹具：{take: {架上拿的: 件数}, make: [{what, count, why}], plate?, n: 新做几样, holes: 板上打几个孔（新添的，加上现有孔加孔口定位孔的）}"""
    got = wants(bom, pin_od_max, pins)
    take, make = {}, []
    for b, n in got[K.STOCK].items():
        have = shelf["kit"].get(b, 0)
        if have:
            take[b] = min(n, have)
        if n > have:
            make.append({"what": b, "count": n - have, "why": "架上不够" if have else "架上没有"})
    make += [{"what": b, "count": n, "why": "照零件加工的钳口、爪"} for b, n in _jaws(got[K.BLANK]).items()]
    make += [{"what": b, "count": n, "why": "专用件"} for b, n in got[K.PART].items()]
    out: dict = {"take": take, "make": make, "holes": 0}
    if q is not None:
        p = fit_plate(pid, q, shelf["plates"], sizes[q["thread"]])
        if p is None:                                              # 占地比共用底板的最大一档还大：照它自己的外形做一块
            make.append({"what": f"dbp-{q['thread'].lower()}-{q['size_mm'][0]:g}x{q['size_mm'][1]:g}", "count": 1, "why": "专用底板：共用底板放不下"})
            out["holes"] = len(q["holes"])
        else:
            out |= {"plate": p, "holes": len(p["add"]) + len(p.get("bore", []))}
            if p["new"]:
                make.append({"what": f"底板 {p['plate']}", "count": 1, "why": "现有底板放不下，起一块新的"})
    out["n"] = len(make)
    return out


def wants(bom: Mapping[str, int], pin_od_max: float, pins: Sequence[float] = ()) -> dict[str, dict[str, int]]:
    """元件清单 → {类: {实物: 件数}}，标准直径的销归到常备件"""
    got, std = K.split(bom, pin_od_max), {f"pin-{s}{d:g}" for s in "cr" for d in pins}
    pin = {b: n for b, n in got[K.PART].items() if b in std}
    return got | {K.STOCK: dict(sorted((got[K.STOCK] | pin).items())), K.PART: {b: n for b, n in got[K.PART].items() if b not in pin}}


def _jaws(blank: Mapping[str, int]) -> dict[str, int]:
    """软钳口两块一副、软爪三个一副：左右两块尺寸不同也是一副。底板另算"""
    out: dict[str, int] = {}
    for b, n in blank.items():
        if not b.startswith("dbp-"):
            k = {"sjv": "软钳口（一副）", "sjc": "软爪（一副）"}[b.split("-")[0]]
            out[k] = out.get(k, 0) + n
    return out


def key(x: Mapping, s_star: float) -> tuple:
    """挑哪一套：新做的样数少的先，其次添孔少，再其次夹得住倍数大"""
    return (x["n"], x["holes"], -s_star)


def use(shelf: Mapping, pid: str, x: Mapping, q: Mapping | None) -> dict:
    """做完上架：板上的孔、新底板、新做的常备件留在架上。专用件、照零件加工的钳口不算架上的东西"""
    out = copy.deepcopy(dict(shelf))
    for m in x["make"]:
        if m["why"] in ("架上没有", "架上不够"):
            out["kit"][m["what"]] = out["kit"].get(m["what"], 0) + m["count"]
    out["kit"] = dict(sorted(out["kit"].items()))
    if p := x.get("plate"):
        if p["new"]:
            out["plates"].append({"id": p["plate"], "thread": q["thread"], "size_mm": p["size_mm"], "parts": [], "holes": [], "feet": []})
        old = next(b for b in out["plates"] if b["id"] == p["plate"])
        sh = _shared(old)
        GP._add(sh, fixture(pid, q), GP.Spot(pid, *p["spot"]))
        old |= {"parts": [*old["parts"], pid], "holes": [[h[0], h[1], h[2], h[3]] for h in sh.holes], "feet": [[round(v, 3) for v in t] for t in sh.feet]}
    return out


__all__ = ["FORMAT", "fit_plate", "fixture", "key", "need", "use", "wants"]

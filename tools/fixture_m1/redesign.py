"""照组合夹具改零件（ADR-0260 S32）：在副本上加工艺耳、工艺方头，或把孔改到标准直径，再用同一套程序重新夹一遍。原来的零件和成绩不动。

    python -m tools.fixture_m1.redesign lugs 零件=STEP…     # 没过的零件：加工艺耳（轴加工艺方头）
    python -m tools.fixture_m1.redesign holes 零件=STEP…    # 要专门做销的零件：定位孔改标准直径
    python -m tools.fixture_m1.redesign                     # 汇总，写 examples/fixtures/design/summary.json

改过的 STEP 不进仓库（来源许可没有核到可以再分发），放在 data/raw/design/；几何摘要和结果在 examples/fixtures/design/。
"""

from __future__ import annotations

import contextlib
import json
import math
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from engine.fixture import design as D
from engine.fixture import endparts as EP
from engine.fixture import shelf as SH
from tools.fixture_m1 import intake as I
from tools.fixture_m1 import kit as TK

ROOT = Path(__file__).resolve().parents[2]
HOME = ROOT / "examples/fixtures/design"
STEPS = ROOT / "data/raw/design"
RULES = ROOT / "schema/rules/design-for-fixture.json"
TRY = 2                       # 每种螺纹最多试几个朝向


def rules() -> dict:
    return D.params(json.loads(RULES.read_text(encoding="utf-8")))


class Part:
    """零件实体和量它要用的几样东西"""

    def __init__(self, step: str):
        from OCP.Bnd import Bnd_Box
        from OCP.BRepBndLib import BRepBndLib
        from OCP.BRepGProp import BRepGProp
        from OCP.GProp import GProp_GProps
        from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector

        from tools.fixture_m1 import extract_part_occ as X
        self.shape, g, b = X.load_step(step), GProp_GProps(), Bnd_Box()
        BRepGProp.VolumeProperties_s(self.shape, g)
        c = g.CentreOfMass()
        self.volume, self.cog = float(g.Mass()), (c.X(), c.Y(), c.Z())
        b.SetGap(0.0)
        BRepBndLib.AddOptimal_s(self.shape, b, False, False)
        v = b.Get()
        self.lo, self.hi = v[:3], v[3:]
        self.ray = IntCurvesFace_ShapeIntersector()
        self.ray.Load(self.shape, 1e-4)

    def hits(self, p: Sequence[float], d: Sequence[float], length: float) -> list[float]:
        """从 p 沿 d 走，碰到零件表面的几处离 p 多远"""
        from OCP.gp import gp_Dir, gp_Lin, gp_Pnt
        self.ray.Perform(gp_Lin(gp_Pnt(*p), gp_Dir(*d)), 0.0, length)
        return sorted(self.ray.WParameter(k) for k in range(1, self.ray.NbPnt() + 1))


def _point(up: int, a: int, za: float, xa: float, xo: float) -> tuple[float, float, float]:
    """a 方向 xa、另一个水平方向 xo、竖直 za"""
    p = [0.0, 0.0, 0.0]
    p[up], p[a], p[3 - up - a] = za, xa, xo
    return tuple(p)


def lugs_at(q: Part, th: str, p: dict) -> list[dict]:
    """每个朝向三只耳怎么放，好的先：[{up, sign, height_mm, boxes, score}]。
    两个相邻侧面的外侧靠定位柱，柱的孔定下孔位格；所有耳上的支承点都落在这张格上"""
    z, out, g = p["lug_mm"][th], [], p["step_mm"]
    w, t = z["width"], z["thick"]
    post = EP._ceil5(2.0 * float(th[1:])) / 2                         # 侧定位柱半径（side_post R1）
    for up in range(3):
        a0, a1 = (k for k in range(3) if k != up)
        for sg in (1, -1):
            base = (q.lo if sg > 0 else q.hi)[up] - sg * p["gap_mm"]
            for n in p["heights"]:
                h, best = n * t + p["gap_mm"], None
                if n > 1 and h > 0.6 * (q.hi[up] - q.lo[up]) + t:
                    break
                known: dict = {}
                for s0 in (1, -1):
                    for s1 in (1, -1):
                        side = {a0: s0, a1: s1}                       # 哪两面靠定位柱
                        face = {a: (q.hi if s > 0 else q.lo)[a] + s * z["out"] for a, s in side.items()}
                        phase = {a: face[a] + s * post for a, s in side.items()}
                        cands = []
                        for a in (a0, a1):
                            o = a0 + a1 - a
                            spots = [phase[o] + k * g for k in range(-80, 81) if q.lo[o] - w / 2 <= phase[o] + k * g <= q.hi[o] + w / 2]
                            for sd in (1, -1):
                                start = face[a] if sd == side[a] else _out(q, a, sd, z, phase[a], g)
                                for at in spots:
                                    key = (a, sd, round(start, 4), round(at, 4))
                                    if key not in known:
                                        known[key] = _reach(q, up, a, sd, start, at, base, sg, h, w, t, abs(start - (q.hi if sd > 0 else q.lo)[a]) + p["reach_max_mm"], z["wall"], p["embed_mm"], p["fill_max_mm"])
                                    if known[key] is None:
                                        continue
                                    x = sorted((start, start - sd * (known[key] + p["embed_mm"])))
                                    zz = sorted((base, base + sg * h))
                                    c = _point(up, a, 0.0, start - sd * z["seat"], at)
                                    cands.append(D.Lug(tuple(v for k, v in enumerate(c) if k != up), _point(up, a, zz[0], x[0], at - w / 2), _point(up, a, zz[1], x[1], at + w / 2)))
                        got = D.stance(cands, [v for k, v in enumerate(q.cog) if k != up], w, q.volume, p["cog_margin_mm"])
                        if got and (best is None or got[0] > best[0]):
                            best = got
                if best:
                    out.append({"up": up, "sign": sg, "height_mm": h, "score": round(best[0], 3), "boxes": [[list(b.lo), list(b.hi)] for b in best[1]]})
                    break
    return sorted(out, key=lambda r: -r["score"])


def _out(q: Part, a: int, sd: int, z: dict, phase: float, g: float) -> float:
    """不靠定位柱的那一面，耳的外侧面在哪：支承点落在格上，伸出不少于 out"""
    want = (q.hi if sd > 0 else q.lo)[a] + sd * (z["out"] - z["seat"])
    k = math.ceil(sd * (want - phase) / g - 1e-9)
    return phase + sd * k * g + sd * z["seat"]


def _reach(q: Part, up: int, a: int, sd: int, start: float, at: float, base: float, sg: int, h: float, w: float, t: float, far: float, wall: float, embed: float, fill: float) -> float | None:
    """耳从外面往里伸多远才整个断面都接上零件；有一处接不上、接的地方太薄、穿过料又伸进孔或内腔里，都不行"""
    deep, d = 0.0, _point(up, a, 0.0, -float(sd), 0.0)
    for u in (-0.45, 0.0, 0.45):
        for v in (h - 0.9 * t, h - 0.1 * t):
            hit = q.hits(_point(up, a, base + sg * v, start, at + u * w), d, far + wall)
            if not hit or hit[0] > far or (len(hit) > 1 and hit[1] - hit[0] < wall):      # 只碰到一处：料比 wall 厚，光线还没穿出去
                return None
            deep = max(deep, hit[0])
    for u in (-0.45, -0.225, 0.0, 0.225, 0.45):
        for v in (0.15 * h, 0.5 * h, 0.85 * h):
            if D.filled(q.hits(_point(up, a, base + sg * v, start, at + u * w), d, deep + embed), deep + embed) > fill:
                return None
    return deep


def heads_at(q: Part, th: str, p: dict) -> list[dict]:
    """轴两头各接一个方头：一头宽、一头窄，底面同高。轴线取最长的方向"""
    z = p["head_mm"][th]
    ax = max(range(3), key=lambda k: q.hi[k] - q.lo[k])
    up = next(k for k in range(3) if k != ax)
    o, mid = 3 - ax - up, [(a + b) / 2 for a, b in zip(q.lo, q.hi, strict=True)]
    base, top, out = q.lo[up] - p["gap_mm"], mid[up] + z["over"], []
    for first in (1, -1):                                              # 宽头放哪一头
        boxes = []
        for sd in (1, -1):
            w = z["wide"] if sd == first else z["width"]
            end = (q.hi if sd > 0 else q.lo)[ax]
            x = sorted((end + sd * z["length"], end - sd * p["embed_mm"]))      # 端面有中心孔、是空心的也接得上：连不成一体的后面会查出来
            boxes.append([list(_point(up, ax, base, x[0], mid[o] - w / 2)), list(_point(up, ax, top, x[1], mid[o] + w / 2))])
        out.append({"up": up, "sign": 1, "height_mm": top - base, "score": 0.0, "boxes": boxes})
    return out


def fused(q: Part, boxes: Sequence) -> object | None:
    """加上去还是一个完好的实体才算"""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_SOLID

    from tools.fixture_m1 import extract_part_occ as X
    s = q.shape
    for lo, hi in boxes:
        s = BRepAlgoAPI_Fuse(s, BRepPrimAPI_MakeBox(gp_Pnt(*lo), gp_Pnt(*hi)).Shape()).Shape()
    s = X.whole(s)
    return s if len(X._items(s, TopAbs_SOLID)) == 1 and BRepCheck_Analyzer(s).IsValid() else None


def resized(q: Part, was: float, to: float) -> tuple[object | None, int]:
    """直径 was 的整圈圆孔都改成 to：先填实，再重新打。返回 (实体, 几个孔)"""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
    from OCP.TopoDS import TopoDS

    from tools.fixture_m1 import extract_part_occ as X
    s, n = q.shape, 0
    for i, x in enumerate(X._items(q.shape, TopAbs_FACE)):
        f = X.face_summary(i, TopoDS.Face_s(x))
        if f["surface"] != "cylinder" or not f.get("inner") or abs(2 * f["radius_mm"] - was) > 0.02:
            continue
        a, c = f["axis_dir"], f["axis_point"]
        ends = [sum((v[k] - c[k]) * a[k] for k in range(3)) for v in _corners(_face_box(x))]
        k = max(range(3), key=lambda j: abs(a[j]))
        if abs(abs(a[k]) - 1) > 1e-6:                                 # 斜孔不改
            continue
        lo, hi = min(ends), max(ends)
        ax = gp_Ax2(gp_Pnt(*(c[j] + lo * a[j] for j in range(3))), gp_Dir(*a))
        if to < was:
            s = BRepAlgoAPI_Fuse(s, BRepPrimAPI_MakeCylinder(ax, was / 2 + 0.01, hi - lo).Shape()).Shape()
        s = BRepAlgoAPI_Cut(s, BRepPrimAPI_MakeCylinder(ax, to / 2, hi - lo).Shape()).Shape()
        n += 1
    s = X.whole(s) if n else s
    return (s if n and len(X._items(s, TopAbs_SOLID)) == 1 and BRepCheck_Analyzer(s).IsValid() else None), n


def _face_box(face) -> tuple:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    b = Bnd_Box()
    b.SetGap(0.0)
    BRepBndLib.AddOptimal_s(face, b, False, False)
    return b.Get()


def _corners(b) -> list[tuple[float, float, float]]:
    lo, hi = b[:3], b[3:]
    return [(x, y, z) for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]


def saved(shape, name: str) -> tuple[str, Path, dict]:
    """写成 STEP 再读回来量：(STEP, 几何摘要的路径, 几何摘要)"""
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Message import Message, Message_PrinterOStream
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    from tools.fixture_m1 import extract_part_occ as X
    Message.DefaultMessenger_s().RemovePrinters(Message_PrinterOStream.get_type_descriptor_s())
    STEPS.mkdir(parents=True, exist_ok=True)
    step, w = STEPS / f"{name}.step", STEPControl_Writer()
    w.Transfer(shape, STEPControl_AsIs)
    if w.Write(str(step)) != IFSelect_RetDone:
        raise ValueError(f"{name} 写不出 STEP")
    g = X.extract(str(step), "照组合夹具改过的副本（ADR-0260 S32）")
    gp = HOME / "geometry" / f"{name}.json"
    I._write(gp, g)
    return str(step), gp, g


def on_grid(m: dict) -> int:
    """整套里最多几个孔落在同一张 25 mm 格上"""
    h = [q[:2] for q in m["plate"]["holes"]]
    with EP.on_grid():
        return max(sum(not EP.off_grid(b, a) for b in h) for a in h)


def on_added(run: dict, boxes: Sequence) -> dict:
    """支承、侧定位柱、压板各有几处落在加的料上，其余的还是碰着零件自己：{support: [落在加料上的, 共几处], locate: …, clamp: …}"""
    m, t = run["scheme"]["rotation"], run["scheme"]["offset"]
    out: dict = {}
    for r in run["system"]["rows"]:
        k, d = out.setdefault(r["role"], [0, 0]), [r["point"][i] - t[i] for i in range(3)]
        x = [sum(m[i][j] * d[i] for i in range(3)) for j in range(3)]
        k[0] += any(all(lo[j] - 0.5 <= x[j] <= hi[j] + 0.5 for j in range(3)) for lo, hi in boxes)
        k[1] += 1
    return out


def clamp(name: str, step: str, gp: Path, g: dict, families: Sequence[str], pins: bool = True, note=None) -> dict:
    """同一套程序、同样的载荷和许用值再夹一遍：先试孔全落格点的，不行再试平时的"""
    rel = str(gp.relative_to(ROOT))
    last: dict = {}
    with I.solid(step, None), EP.kit_only(), EP.quick():
        for f in families:
            for grid in (True, False) if f == "site" else (False,):
                with EP.on_grid() if grid else contextlib.nullcontext(), contextlib.nullcontext() if pins else I.AU.no_pins():
                    m = TK.row(rel, step, f, g, note)
                if m["outcome"] == "passed":
                    return m | ({"on_grid": on_grid(m)} if m.get("plate") else {})
                last = last or m
    return last


def count(pid: str, m: dict) -> dict:
    """从现在的架子上拿什么、要新做什么"""
    p, shelf = TK.params(), I.shelf_now(I.SHELF_NOW)
    return SH.need(pid, m["bom"], m.get("plate"), shelf, p["pin_od_max_mm"], p["shared_plates_mm"], p["pin_std_mm"])


def lugs(pid: str, step: str, shaft: bool) -> dict:
    """没过的零件加工艺耳（轴加方头）。小号的先，加料少"""
    p, t0, q, tried = rules(), time.perf_counter(), Part(step), []
    for th in ("M8", "M12"):
        for k, r in enumerate((heads_at if shaft else lugs_at)(q, th, p)[:TRY]):
            s = fused(q, r["boxes"])
            row = {"thread": th, **r}
            if s is None:
                tried.append(row | {"outcome": "加不上"})
                continue
            name = f"{pid}-{'head' if shaft else 'lug'}-{th.lower()}-{k + 1}"
            st, gp, g = saved(s, name)
            m = clamp(name, st, gp, g, ("site",), pins=False, note=lambda run, b=r["boxes"]: {"on_added": on_added(run, b)})
            row |= {"name": name, "added": round(D.share(q.volume, g["volume_mm3"]), 4), **{a: m[a] for a in ("outcome", "s_star", "torque", "why", "seconds") if a in m}}
            if m["outcome"] != "passed":
                gp.unlink()
            tried.append(row)
            if m["outcome"] == "passed":
                return {"format": "fixture-design/1", "id": pid, "change": "heads" if shaft else "lugs", "places": 2 if shaft else 1, "verdict": "passed", "chosen": row, "method": m, "need": count(pid, m), "tried": tried[:-1], "seconds": round(time.perf_counter() - t0, 1)}
    return {"format": "fixture-design/1", "id": pid, "change": "heads" if shaft else "lugs", "verdict": "failed", "tried": tried, "seconds": round(time.perf_counter() - t0, 1)}


def holes(pid: str, step: str) -> dict:
    """定位孔改标准直径：原来那套要专门做的销是多粗，就改多粗的孔。要设计的人定"""
    from tools.fixture_m1 import grow as G
    t0, std = time.perf_counter(), TK.params()["pin_std_mm"]
    old = next(r for r in json.loads((TK.HOME / "grow.json").read_text(encoding="utf-8"))["buy"]["rows"] if r["id"] == pid)
    ds = sorted({float(m["what"].split("-")[1][1:]) for m in old["make"] if m["what"].startswith("pin-") and m["why"] == "专用件"})
    was = min((count(pid, m) for m in G.ways(pid) if m["family"] == old["family"]), key=lambda x: (x["n"], x["holes"]))
    q, plan = Part(step), []
    for d in ds:
        to = D.near_standard(d, std)
        s, n = resized(q, d, to)
        plan.append({"from_mm": d, "to_mm": to, "holes": n})
        if s is None:
            return {"format": "fixture-design/1", "id": pid, "change": "holes", "verdict": "failed", "plan": plan, "was": was, "why": "这个直径的孔没有一个能按整圈直孔改", "seconds": round(time.perf_counter() - t0, 1)}
        q.shape = s
    name = f"{pid}-hole"
    st, gp, g = saved(q.shape, name)
    m = clamp(name, st, gp, g, (old["family"],))
    out = {"format": "fixture-design/1", "id": pid, "change": "holes", "places": len(plan), "verdict": "passed" if m["outcome"] == "passed" else "failed", "plan": plan, "method": m, "was": was, "seconds": round(time.perf_counter() - t0, 1)}
    return out | ({"need": count(pid, m)} if m["outcome"] == "passed" else {})


def advice(r: dict) -> str:
    """给设计的一句话：改哪、改多大、换来什么"""
    if r["verdict"] != "passed":
        return "孔改不成标准直径，照原来的专用销夹" if r["change"] == "holes" else "找不到加得上又夹得住的地方"
    n, got = r["need"], f"夹得住 {r['method']['s_star']:g} 倍（要 3.93）"
    get = "元件都现成" if not n["n"] else f"元件新做 {n['n']} 样"
    if r["change"] == "holes":
        return "；".join(f"直径 {x['from_mm']:g} 的 {x['holes']} 个孔改成 {x['to_mm']:g} mm" for x in r["plan"]) + f"；{got}，定位销用标准直径"
    c = r["chosen"]
    size = [sorted((hi[k] - lo[k] for k in range(3) if k != c["up"]), reverse=True) for lo, hi in c["boxes"]]
    what = "两头各加一个工艺方头" if r["change"] == "heads" else "同一底面上加三只工艺耳"
    return f"{what}（长×宽 {'、'.join(f'{a:.0f}×{b:.0f}' for a, b in size)} mm），料多 {c['added']:.0%}；从夹不住变成{got}，{get}，底板打 {n['holes']} 个孔" + ("；加的料比零件自己还多，不建议" if c["added"] > 1 else "")


def summary() -> dict:
    rs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((HOME / "parts").glob("*.json"))]
    a, b = [r for r in rs if r["change"] != "holes"], [r for r in rs if r["change"] == "holes"]
    ok = [r for r in a if r["verdict"] == "passed"]
    lim = rules()["volume_share_max"]
    pins = lambda x: sum(m["what"].startswith("pin-") and m["why"] == "专用件" for m in x["make"])
    good = [r for r in b if r["verdict"] == "passed"]
    return {"format": "fixture-design-summary/1", "failed_before": len(a), "passed_now": len(ok), "within_volume": sum(r["chosen"]["added"] <= lim for r in ok),
            "heavier_than_part": sum(r["chosen"]["added"] > 1 for r in ok), "all_on_lugs": sum(all(n == k for n, k in r["method"]["on_added"].values()) for r in ok if "on_added" in r["method"]),
            "nothing_new": sum(r["need"]["n"] == 0 for r in ok), "all_on_grid": sum(r["method"].get("on_grid") == len(r["method"]["plate"]["holes"]) for r in ok if r["method"].get("plate")),
            "s_star_min": min((r["method"]["s_star"] for r in ok), default=None),
            "holes": {"parts": len(b), "passed": len(good), "special_pins_before": sum(pins(r["was"]) for r in b if "was" in r), "special_pins_after": sum(pins(r["need"]) if r in good else pins(r["was"]) for r in b if "was" in r)},
            "rows": [{"id": r["id"], "change": r["change"], "verdict": r["verdict"], **({"s_star": r["method"]["s_star"]} if r["verdict"] == "passed" else {}), **({"added": r["chosen"]["added"], "thread": r["chosen"]["thread"]} if "chosen" in r else {}),
                      **({"new": r["need"]["n"], "holes": r["need"]["holes"]} if "need" in r else {}), "advice": advice(r), "seconds": r["seconds"]} for r in rs]}


def main() -> int:
    if sys.argv[1:2] and sys.argv[1] in ("lugs", "heads", "holes"):
        for a in sys.argv[2:]:
            pid, _, step = a.partition("=")
            out = HOME / "parts" / f"{pid}-{sys.argv[1]}.json"
            if out.exists():
                continue
            try:
                r = holes(pid, step) if sys.argv[1] == "holes" else lugs(pid, step, sys.argv[1] == "heads")
            except Exception as e:                                     # noqa: BLE001  一件出错不停下别的，照实记
                r = {"format": "fixture-design/1", "id": pid, "change": sys.argv[1], "verdict": "failed", "tried": [], "error": f"{type(e).__name__}：{e}", "seconds": 0.0}
            I._write(out, r)
            print(pid, sys.argv[1], r["verdict"], r.get("chosen", {}).get("thread"), "加料", r.get("chosen", {}).get("added"), "s*", r.get("method", {}).get("s_star"), "新做", r.get("need", {}).get("n"), "打孔", r.get("need", {}).get("holes"),
                  "格上", r.get("method", {}).get("on_grid"), r.get("plan"), r.get("error") or [(t["thread"], t["outcome"], (t.get("why") or [""])[0][:60]) for t in r.get("tried", [])], round(r["seconds"]), flush=True)
        return 0
    d = summary()
    I._write(HOME / "summary.json", d)
    print({k: v for k, v in d.items() if k != "rows"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

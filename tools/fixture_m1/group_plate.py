"""成组底板和换型表（ADR-0260 S15c）：同族几个零件的夹具并到一块按零件开孔的底板上。

    python -m tools.fixture_m1.group_plate <改旧方案结果目录>      （reuse_plan --out 的目录）

写 examples/fixtures/families/<母件>.json：共用底板的外形、开孔表（每个孔哪几个零件用）、每套夹具放在哪、逐个换型表。
成员本来就共用同一块标准底板的族，不用另做底板，只出换型表。
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.fixture import family as F
from engine.fixture import groupplate as GP
from tools.fixture_m1 import drilled as DR
from tools.fixture_m1 import reuse_plan as RP
from tools.fixture_m1 import run_job as J
from tools.fixture_m1 import small_bricks as SB

OUT = ROOT / "examples/fixtures/families"
SIZES = [(a, b) for a in F.DRILL_LENGTHS for b in F.DRILL_WIDTHS if a >= b]


def members(results: Path) -> dict[str, list[tuple[str, dict, dict]]]:
    """母件 → [(零件, 几何, 方案)]：母件自己在前，后面是改成了的变型件"""
    rep = json.loads((ROOT / "examples/fixtures/variants/reuse.json").read_text(encoding="utf-8"))
    out: dict[str, list] = {}
    for v in rep["variants"]:
        if not v["made"]:
            continue
        m = v["from"]
        if m not in out:
            a = RP._load(f"{RP.AUTO}/{m}_auto.json")
            out[m] = [(m, RP._load(a["geometry"]), a["runs"]["real"])]
        if v["reuse"]["ok"]:
            r = json.loads((results / f"{v['id']}.json").read_text(encoding="utf-8"))
            out[m].append((v["id"], RP._load(r["geometry"]), r["auto"]["runs"]["real"]))
    return out


def footprint(run: dict, geom: dict) -> tuple[float, float, float, float]:
    """元件、零件在板面上的范围（板中心为原点）"""
    go = SB.placed(run, geom)
    lo, hi = geom["bbox_mm"]
    pts = [go((x, y, z))[:2] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]
    pts += [q[:2] for b in DR._boxes(run) for q in b]
    return (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))


def _short(cid: str) -> str:
    return "+".join(x.split(".", 2)[-1] if x.startswith("fixture_element.") else x for x in cid.split("+"))


def elements(run: dict) -> list[tuple[str, str, str, int, list]]:
    """夹具上的每一件：(编号, 族, 干什么用, 朝向, 外形方块)，坐标以原底板中心为原点"""
    if sch := run.get("scheme"):
        return [(p["id"], RP._fam(p["id"]), p["name"], p["rot"], p["boxes"]) for p in sch["pieces"]]
    a = run["assembly"]
    out = [("+".join(q["id"] for q in c["parts"]), RP._fam(c["parts"][-1]["id"]), c["target"], c["rot"], [b for q in c["parts"] for b in q["solids"]])
           for c in a["columns"]]
    board = [[lo, hi] for name, lo, hi in a.get("shown") or [] if name == "定位板"]
    return out + [(k, RP._fam(k), "定位板", 0, board) for k in a["bom"] if k.startswith("MADE-PIN-PLATE")]


def _base(boxes) -> list:
    """落在底板顶面上的那几块"""
    return [b for b in boxes if b[0][2] <= 0.01]


def feet(run: dict) -> list[tuple[float, float, float]]:
    """系列压板直接顶在板面上的调高螺钉脚：(x, y, 离别的零件的孔中心至少多远)（ADR-0260 S16）"""
    out = []
    ss = run.get("straps") or {}
    for cid, _, _, rot, boxes in elements(run):
        s = ss.get(cid.split("+")[-1])
        if s and s.get("landing") == "plate":
            x, y = _center(_bolt(boxes))
            u = math.radians(rot)                           # 元件 +x 指向鼻端，脚在螺柱后面 b 处
            out.append((x - s["b"] * math.cos(u), y - s["b"] * math.sin(u), s["keep"] + float(cid.split(".css-m")[1].split("-")[0]) / 2))
    return out


def _center(b) -> tuple[float, float]:
    return (b[0][0] + b[1][0]) / 2, (b[0][1] + b[1][1]) / 2


def _bolt(boxes):
    """装它的那块：压板是螺柱（第一块落在底板上的），别的是底座"""
    return (_base(boxes) or boxes)[0]


def items(run: dict, spot: GP.Spot | None, size, holes=(), apart=frozenset()) -> list[GP.Item]:
    """位置：装它的那块（压板是螺柱，别的是底座）的中心，**从底板左下角量起**，和开孔表同一个坐标。holes：这块板的开孔表，写出每件用哪几个孔。
    apart：没有共同垫块可用的压板外形——垫法不同就得换垫块，编号后面带上垫法，算换规格、不算原地调（ADR-0260 S16）"""
    out = []
    for cid, fam, what, rot, boxes in elements(run):
        x, y = _center(_bolt(boxes))
        if spot:
            x, y = spot.at(x, y)
            ends = [spot.at(*q[:2]) for b in boxes for q in b]
        use = [h["no"] for h in holes for w in [h["use"].get(spot.id)] if w and any(u == what or u.startswith(what + "：") for u in w.split("、"))
               and all(min(e[k] for e in ends) - 1 <= h[c] - size[k] / 2 <= max(e[k] for e in ends) + 1 for k, c in enumerate(("x_mm", "y_mm")))]
        s = (run.get("straps") or {}).get(cid.split("+")[-1])
        out.append(GP.Item(F.strap_body(cid) + (f"@{s['landing']}-{s['hr']:g}" if s and s.get("body") in apart else ""), fam, what, (round(x + size[0] / 2, 2), round(y + size[1] / 2, 2)), (rot + (spot.turn if spot else 0)) % 360, tuple(use), (s["a"], s["z"]) if s else None))
    return out


def table(a: list[GP.Item], b: list[GP.Item]) -> dict:
    """换型表写成编号和坐标（毫米，从底板左下角量起，和开孔表同一个坐标）"""
    got = GP.changeover(a, b)
    pair = lambda x, y: {"what": y.what, "id": _short(y.id), "at_from": x.at, "at_to": y.at, **({"holes_from": x.holes} if x.holes else {}), **({"holes_to": y.holes} if y.holes else {})}
    tune = lambda x, y: {"set_from": x.setting, "set_to": y.setting} if y.setting and x.setting != y.setting else {}
    return {"stay": [{"id": _short(x.id), "what": y.what} for x, y in got["stay"]],
            "adjust": [pair(x, y) | tune(x, y) for x, y in got["adjust"]],
            "move": [pair(x, y) | tune(x, y) | {"turn": (y.rot - x.rot) % 360} for x, y in got["move"]],
            "swap": [pair(x, y) | {"id_from": _short(x.id)} for x, y in got["swap"]],
            "off": [{"id": _short(x.id), "what": x.what, "at": x.at, **({"holes": x.holes} if x.holes else {})} for x in got["off"]],
            "on": [{"id": _short(y.id), "what": y.what, "at": y.at, **({"holes": y.holes} if y.holes else {})} for y in got["on"]]}


def family(mother: str, ms: list, sizes: dict) -> dict:
    out = {"format": "fixture-group-plate/1", "mother": mother, "members": [m for m, *_ in ms], 
           "frame": "坐标都从底板左下角量起，mm；元件位置是装它的螺柱或底座的中心", "plates": [], "changeover": []}
    drilled = [(m, g, r) for m, g, r in ms if r.get("drill")]
    std: dict[str, list[str]] = {}
    for m, _, r in ms:
        if not r.get("drill"):
            std.setdefault(r["assembly"]["plate"], []).append(m)
    spots: dict[str, tuple[int, GP.Spot | None, tuple]] = {}
    for pid, who in sorted(std.items()):
        for m in who:
            spots[m] = (len(out["plates"]), None, sizes[pid])
        out["plates"].append({"kind": "standard", "id": pid, "members": who})
    by_thread: dict[str, list] = {}
    for m, g, r in drilled:
        th = r["drill"]["holes"][0]["thread"]
        if any((h["thread"], h["depth_mm"]) != (th, 2 * float(th[1:])) for h in r["drill"]["holes"]):
            raise SystemExit(f"{m}：孔的螺纹、深度不一样，不会并")
        by_thread.setdefault(th, []).append((m, g, r))
    for th, xs in sorted(by_thread.items()):
        d = float(th[1:])
        fx = [GP.as_fixture(m, r["drill"], footprint(r, g), feet(r)) for m, g, r in xs]
        shared, lost = GP.plates(fx, SIZES, d)
        if lost:
            raise SystemExit(f"{mother}：{lost} 在系列里最大的底板上也放不下")
        for sh in shared:
            if bad := GP.problems(sh, fx):
                raise SystemExit(f"{mother}：并出来的底板不合格：{bad}")
            L, W = sh.size
            hs = sorted(sh.holes, key=lambda h: (h[1], h[0]))
            nos = {id(h): f"H{k}" for k, h in enumerate(hs, 1)}
            for m in sh.spots:
                spots[m] = (len(out["plates"]), sh.spots[m], sh.size)
            miss = sorted({x for m, _, r in xs if m in sh.spots for x in [r["drill"].get("missing")] if x})
            out["plates"].append({
                "kind": "group", "size_mm": [L, W, F.DRILL_T_MM], "thread": th, "members": list(sh.spots),
                "spots": {m: {"turn": s.turn, "dx": s.dx, "dy": s.dy} for m, s in sh.spots.items()},
                "holes": [{"no": f"H{k}", "x_mm": round(h[0] + L / 2, 2), "y_mm": round(h[1] + W / 2, 2), "thread": th, "depth_mm": 2 * d,
                           "bore_mm": h[2], "use": h[3]} for k, h in enumerate(hs, 1)],
                "holes_apart": {m: len(r["drill"]["holes"]) for m, _, r in xs if m in sh.spots},
                "shared_by_all": sum(len(h[3]) == len(sh.spots) for h in hs), "shared": sum(len(h[3]) > 1 for h in hs),
                "complete": not miss, "missing": miss, 
                "source": {f.id: {"box": [round(v, 3) for v in f.box], "holes": [[h.x, h.y, h.bore, h.use] for h in f.holes], **({"feet": [[round(v, 3) for v in q] for q in f.feet]} if f.feet else {})} for f in fx if f.id in sh.spots},
                "covers": {m: covers(r, sh.spots[m], sh, nos) for m, _, r in xs if m in sh.spots}})
    for q, p in enumerate(out["plates"]):                    # 同一块底板上，同一种外形的压板共用一档垫块、一种螺柱（ADR-0260 S16）
        by: dict[str, dict[str, dict]] = {}
        for m, _, r in ms:
            if spots[m][0] == q:
                for s in (q_ for q_ in (r.get("straps") or {}).values() if "body" in q_):      # 照零件做的盖、垫圈不共用
                    by.setdefault(s["body"], {})[f"{m}:{s['a']}:{s['z']}"] = s
        if by:
            p["straps"] = [{"body": b, "settings": len(v), "a": sorted({s["a"] for s in v.values()}), "z": sorted({s["z"] for s in v.values()}),
                            **F.common_setting(v.values())} for b, v in sorted(by.items())]
    for k, (a, _, ra) in enumerate(ms):
        for b, _, rb in ms[k + 1:]:
            row = {"from": a, "to": b, "same_plate": spots[a][0] == spots[b][0]}
            if row["same_plate"]:
                no = frozenset(s["body"] for s in out["plates"][spots[a][0]].get("straps", ()) if s["hr"] is None)
                row |= table(items(ra, *spots[a][1:], out["plates"][spots[a][0]].get("holes", ()), no), items(rb, *spots[b][1:], out["plates"][spots[b][0]].get("holes", ()), no))
            out["changeover"].append(row)
    return out


def covers(run: dict, spot: GP.Spot, sh: GP.Shared, nos: dict) -> list[dict]:
    """这套夹具哪些件的底面压着别的零件的空孔：孔号，和底面被孔占掉的面积比例（孔按螺纹外径全算，偏多）。
    平移不改元件和底板顶面的关系，但底下多了空孔是原来没有的，所以逐件列出"""
    out = []
    for cid, _, what, _, boxes in elements(run):
        hit, area = [], 0.0
        for b in _base(boxes):
            (x0, y0), (x1, y1) = spot.at(*b[0][:2]), spot.at(*b[1][:2])
            x0, x1, y0, y1 = min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)
            area += (x1 - x0) * (y1 - y0)
            hit += [nos[id(h)] for h in sh.holes if spot.id not in h[3] and nos[id(h)] not in hit
                    and math.hypot(max(x0 - h[0], 0, h[0] - x1), max(y0 - h[1], 0, h[1] - y1)) < sh.d / 2]
        if hit:
            out.append({"what": what, "id": _short(cid), "holes": hit, "area_share": round(len(hit) * math.pi * sh.d ** 2 / 4 / area, 3)})
    return out


def main(results: str) -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    lib, sizes = J.real_library()[0], {}
    for p in [*lib, *SB.adapters(SB.base_plate(lib))]:
        pl = F._plate_thread(p)[0]
        sizes[p["id"]] = (pl.L, pl.W)
    for mother, ms in members(Path(results)).items():
        if len(ms) < 2:                              # 没有改成的变型件：不成族
            continue
        r = family(mother, ms, sizes)
        (OUT / f"{mother}.json").write_text(json.dumps(r, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        for p in r["plates"]:
            if p["kind"] == "group":
                print(mother, p["size_mm"], p["members"], "孔", len(p["holes"]), "各自", p["holes_apart"], "公用", p["shared"], "全用", p["shared_by_all"], {m: (len(c), max((e["area_share"] for e in c), default=0)) for m, c in p["covers"].items()}, p["missing"])
            else:
                print(mother, _short(p["id"]), p["members"])
        for c in r["changeover"]:
            print("   ", c["from"], "→", c["to"], {k: len(c[k]) for k in ("stay", "adjust", "move", "swap", "off", "on")} if c["same_plate"] else "要换底板")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))

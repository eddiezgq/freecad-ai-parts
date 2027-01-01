"""程序自己选路（ADR-0260 S34）：现成夹具 → 标准底板 → 底板打孔 → 改零件 → 专用件，头一条走得通的就是推荐。

    python -m tools.fixture_m1.route std <零件编号>=<零件.step> …     # 不改零件，在标准孔系底板上重试，写 examples/fixtures/route/std/<编号>.json，已有的跳过
    python -m tools.fixture_m1.route lug <零件编号>=<零件.step> …     # 前三条都不通的零件加工艺耳，写 examples/fixtures/route/lug/
    python -m tools.fixture_m1.route wrap <零件编号>=<零件.step> …    # 前面都不通的零件，用两半抱紧座、端面压紧心轴再试（S35），写 examples/fixtures/route/wrap/
    python -m tools.fixture_m1.route one <零件编号>=<零件.step> …     # 一个新零件从头选路：先试像的案例走的路，走通了再把更便宜的几条试完
    python -m tools.fixture_m1.route                                  # 给每件选路，写 examples/fixtures/route/{route.json,README.md}

第 1、3、5 条用的是以前算过的结果（案例库、常备件重套），第 4 条用 S33 的结果，都不重算。
"""

from __future__ import annotations

import contextlib
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.fixture import casebase as CB
from engine.fixture import endparts as EP
from engine.fixture import kit as K
from engine.fixture import route as RT
from engine.fixture import shelf as SH
from tools.fixture_m1 import grow as G
from tools.fixture_m1 import intake as I
from tools.fixture_m1 import kit as TK
from tools.fixture_m1 import methods as ME
from tools.fixture_m1 import redesign as RD

HOME = ROOT / "examples/fixtures/route"
OFF_SERIES = ("系列以外高度的柱、支承", 1, "专用件")
TOP = "顶面上有压板，铣顶面要避开"
HOLES = "定位孔改标准直径"
WRAP = ("clasp", "arbor", "pocket", "bolt")                                # S35、S36、S41 的四族：只给前面都不通的零件用
PLATE = "标准孔系底板 {}（孔距 50）"


def std(pid: str, step: str, gp: str | None = None) -> dict:
    """不改零件，放到标准孔系底板上夹：孔全在格上、夹得住、压不坏才算。压板挡不挡顶面只记下来：板上打孔的做法一样会挡，不能只拿来否这一条"""
    p, t0, q, tried = RD.rules(), time.perf_counter(), RD.Part(step), []
    gp = gp or json.loads((ME.HOME / f"{pid}.json").read_text(encoding="utf-8"))["geometry"]
    g, out = json.loads((ROOT / gp).read_text(encoding="utf-8")), {"format": "fixture-route-std/1", "id": pid, "verdict": "failed"}
    for th in p["plate_lug_mm"]:
        if th == "M12" and max(b - a for a, b in zip(q.lo, q.hi, strict=True)) > p["m12_max_mm"]:
            continue
        for bare in (True, False):                                        # 先只靠侧面的柱，不成再许插销；要专做的销不算
            keep: dict = {}
            with I.solid(step, None), EP.kit_only(), EP.quick(), I.AU.no_pins() if bare else contextlib.nullcontext(), EP.grid_plate(p["plate_pitch_mm"], float(th[1:])):
                m = TK.row(gp, step, "site", g, lambda run, keep=keep: keep.update(run=run) or {})
            row = {"thread": th, "pins": not bare} | m
            if m["outcome"] == "passed":
                row["off_grid"], row["access"] = RD._off(m, p["plate_pitch_mm"]), RD.reach_check(q, {"boxes": []}, keep["run"], p, g)
                make = option(pid, m, TK.params(), "plate").make
                if not row["off_grid"] and not make:
                    return out | {"verdict": "passed", "method": row, "tried": tried, "seconds": round(time.perf_counter() - t0, 1)}
                row |= {"outcome": "failed", "why": ["孔不在格上" if row["off_grid"] else "要专做：" + "、".join(w for w, _, _ in make)]}
            tried.append(row)
    return out | {"tried": tried, "seconds": round(time.perf_counter() - t0, 1)}


def lug(pid: str, step: str) -> dict:
    """前三条都不通的零件：加工艺耳，放到标准底板上（S33 的做法，一样的尺子）"""
    RD.HOME = HOME
    return RD.plated(pid, step, False)


def wrap(pid: str, step: str, was: dict | None = None) -> dict:
    """五条路都不通的零件：用照零件定做的抱紧座、心轴、仿形座再试（ADR-0260 S35、S36）。was：以前试过的几族不重试；已经有一族过了就不再试"""
    old = (was or {}).get("methods", [])
    gp = json.loads((ME.HOME / f"{pid}.json").read_text(encoding="utf-8"))["geometry"]
    g = json.loads((ROOT / gp).read_text(encoding="utf-8"))
    with I.solid(step, None), EP.kit_only():
        return {"format": "fixture-route-wrap/1", "id": pid, "methods": [*old, *(TK.row(gp, step, f, g) for f in WRAP if f not in {m["family"] for m in old})]}


def _load(p: Path) -> dict | None:
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def option(pid: str, m: dict, p: dict, route: str | None = None, notes: tuple[str, ...] = (), label: str = "") -> RT.Option:
    """一套过关的做法 → 选路要的几项：常备件、要专做的、打几个孔。架子当空的算，只看是不是照这个零件专做的"""
    x = SH.need(pid, m["bom"], m.get("plate"), {"kit": {}, "plates": []}, p["pin_od_max_mm"], p["shared_plates_mm"], p["pin_std_mm"])
    kit = {k["what"]: k["count"] for k in x["make"] if k["why"] in RT.SHELF and not k["what"].startswith("底板 ")} | (m.get("studs") or {})
    make = tuple((k["what"], k["count"], k["why"]) for k in x["make"] if k["why"] not in RT.SHELF)
    if label == HOLES:                                                    # 改了零件的孔，板还是要打孔
        return RT.Option(route if not make else "special", label, m["s_star"], kit, make, x["holes"], notes)
    if route in ("plate", "part"):
        kit[PLATE.format(m["plate"]["thread"])] = 1
        return RT.Option(route if not make else "special", label or m["family"], m["s_star"], kit, make, 0, notes)
    return RT.Option(RT.kind(m["family"], make), m["family"], m["s_star"], kit, make, x["holes"], notes)


def _far(tried: list[dict]) -> str:
    """几次都没成，说走得最远的那一次：夹得住倍数最大的；都没走到那一步，说最后一次"""
    m = max(tried, key=lambda t: t.get("s_star") or 0.0)
    m = m if m.get("s_star") else tried[-1]
    return f"{m['thread']} 底板，孔全落到格上以后：{_say(m)}"


def _say(m: dict | None) -> str:
    return (m.get("why") or [{"timeout": "到时间没算完", "crushed": "会压坏", "error": "程序出错"}.get(m["outcome"], m["outcome"])])[0] if m else "没有算过"


def options(pid: str, card: dict, p: dict) -> tuple[list[RT.Option], dict[str, str]]:
    """一个零件走得通的做法，和每条路没成的原话"""
    ms = {m["family"]: m for m in card["methods"]}
    out, why = [], {}
    for f in ("vise", "chuck"):
        if ms.get(f, {}).get("outcome") == "passed" and not any(x["family"] == f for x in G.ways(pid)):
            out.append(RT.Option("ready", f, ms[f]["s_star"], notes=("没有记下实物清单",)))
    why["ready"] = "；".join(f"{I.TEMPLATES[f]}：{_say(ms.get(f))}" for f in ("vise", "chuck") if ms.get(f, {}).get("outcome") != "passed")
    s = _load(HOME / "std" / f"{pid}.json")
    if s and s["verdict"] == "passed":
        m = s["method"]
        out.append(option(pid, m, p, "plate", () if m["access"]["status"] == "pass" else (TOP,)))
    elif s:
        why["plate"] = _far(s["tried"])
    got = [option(pid, m, p) for m in G.ways(pid)]
    out += got
    special = min((o for o in got if o.route == "special"), key=lambda o: len(o.make), default=None)
    why["adapt"] = ("现成的件夹不住，至少要专做：" + "、".join(w for w, _, _ in special.make)) if special else "十族夹法都没有成的"
    lost = [m for m in card["methods"] if m["outcome"] == "passed" and m["family"] not in ("vise", "chuck")]
    if not got and lost:                                                 # 柱高不受系列限制时成过
        out.append(RT.Option("special", lost[0]["family"], lost[0]["s_star"], make=(OFF_SERIES,)))
        was = next((m for q in (TK.HOME / "parts", G.HOME / "plain") for m in (_load(q / f"{pid}.json") or {"methods": []})["methods"] if m["family"] == lost[0]["family"]), None)
        why["adapt"] = "柱、支承只用系列高度：" + _say(was)
    h = _load(RD.HOME / "parts" / f"{pid}-holes.json")
    if h and h["verdict"] == "passed":
        out.append(option(pid, h["method"], p, "part", tuple(f"直径 {x['from_mm']:g} 的 {x['holes']} 个孔改成 {x['to_mm']:g} mm" for x in h["plan"]), HOLES))
    t = _load(HOME / "lug" / f"{pid}.json") or _load(RD.HOME / "parts" / f"{pid}-plate.json")
    if t and t["verdict"] == "passed" and t["chosen"]["added"] <= 1:
        out.append(_lug_option(pid, t, p))
    elif t:
        why["part"] = "加工艺耳：" + _lug_why(t)
    elif h := _load(RD.HOME / "parts" / f"{pid}-heads.json"):
        why["part"] = "小轴：两头的方头比轴自己还重" if h["verdict"] == "passed" else "两头加方头也夹不住"
    why["special"] = "专用件的做法也没有成的"
    if not out and (w := _load(HOME / "wrap" / f"{pid}.json")):
        out += [option(pid, m, p) for m in w["methods"] if m["outcome"] == "passed"]
        why["special"] += "；" + "；".join(f"{I.TEMPLATES[m['family']]}：{_say(m)}" for m in w["methods"])
    return out, why


def cards() -> dict[str, dict]:
    return {f.stem: json.loads(f.read_text(encoding="utf-8")) for f in sorted(ME.HOME.glob("*.json"))}


def one(pid: str, step: str, say=print) -> dict:
    """一个新零件从头选路。先试像的案例走的路；有一条走通了，再把比它便宜的几条试完，推荐还是按便宜的在前"""
    p, t0, known = TK.params(), time.perf_counter(), _load(HOME / "route.json")
    got = I.timed(600, I._read, step, f"选路 {pid}")
    g = got["value"]["geometry"]
    gp = HOME / "new" / f"{pid}-geometry.json"
    I._write(gp, g, None)
    gp, routes = I._rel(gp), {r["id"]: r["route"] for r in (known or {"rows": []})["rows"] if r["route"]}
    fs = [c for c in json.loads((ME.HOME.parent / "cards.json").read_text(encoding="utf-8"))["cards"] if c["id"] in routes and c["id"] != pid]
    near = CB.nearest(CB.features(g), fs, CB.K)
    order = RT.guess([(n.id, n.distance) for n in near], {c["id"]: routes[c["id"]] for c in fs}, list(RT.ROUTES))
    say(f"最像的案例：{'、'.join(n.id for n in near[:3])}；先试“{RT.ROUTES[order[0]]}”")
    os_, why, done = [], {}, set()

    def family(f: str) -> dict:
        with I.solid(step, None), EP.kit_only(), EP.quick():
            return TK.row(gp, step, f, g)

    def ready() -> None:
        ms = [family(f) for f in ("vise", "chuck")]
        os_.extend(option(pid, m, p) for m in ms if m["outcome"] == "passed")
        why["ready"] = "；".join(f"{I.TEMPLATES[m['family']]}：{_say(m)}" for m in ms if m["outcome"] != "passed")

    def plate() -> None:
        s = std(pid, step, gp)
        if s["verdict"] == "passed":
            os_.append(option(pid, s["method"], p, "plate", () if s["method"]["access"]["status"] == "pass" else (TOP,)))
        else:
            why["plate"] = _far(s["tried"])

    def adapt() -> None:                                                   # 一次把改一改、专用件两条都试了
        for v in CB.vote(near, fs, [f for f in I.TEMPLATES if f not in ("vise", "chuck")]):
            m = family(v.family)
            if m["outcome"] == "passed":
                os_.append(option(pid, m, p))
                if os_[-1].route == "adapt":
                    break
            if v.family == "site" and m["outcome"] == "passed" and G._pinned(m):      # 靠销成的，再试一次不做销的
                with I.AU.no_pins():
                    m = family("site")
                if m["outcome"] == "passed":
                    os_.append(option(pid, m, p))
                    if os_[-1].route == "adapt":
                        break
        if not any(o.route in ("adapt", "special") for o in os_):           # 柱高不受系列限制再试
            for v in CB.vote(near, fs, [f for f in I.TEMPLATES if f not in ("vise", "chuck")]):
                m = ME.one(gp, step, v.family)[0]
                if m["outcome"] == "passed":
                    os_.append(RT.Option("special", v.family, m["s_star"], make=(OFF_SERIES,)))
                    break
        sp = [o for o in os_ if o.route == "special"]
        why["adapt"] = "现成的件夹不住，至少要专做：" + "、".join(w for w, _, _ in min(sp, key=lambda o: len(o.make)).make) if sp else "十族夹法都没有成的"
        why["special"] = "和“改一改”一起试过，照零件专做的也没有成的"

    def lugs() -> None:
        t = lug(pid, step)
        if t["verdict"] == "passed" and t["chosen"]["added"] <= 1:
            os_.append(_lug_option(pid, t, p))
        else:
            why["part"] = "加工艺耳：" + _lug_why(t)
    run = {"ready": ready, "plate": plate, "adapt": adapt, "part": lugs, "special": adapt}
    for r in [*order, *RT.ROUTES]:
        b = RT.pick(os_)
        if b and list(RT.ROUTES).index(r) >= list(RT.ROUTES).index(b.route) or run[r] in done:
            continue
        done.add(run[r])
        run[r]()
        say(f"  {RT.ROUTES[r]}：" + ("走得通" if any(o.route == r for o in os_) else why.get(r, "没成")))
    b = RT.pick(os_)
    return {"format": "fixture-route-one/1", "id": pid, "near": [n.id for n in near], "guess": order[0], **_told(b, os_), "skipped": RT.explain(b, why), "seconds": round(time.perf_counter() - t0, 1)}


def _told(b: RT.Option | None, os_: list[RT.Option]) -> dict:
    if b is None:
        return {"route": None}
    return {"route": b.route, "family": b.family, "s_star": b.s_star, "holes": b.holes, "make": [list(m) for m in b.make], "kit": dict(b.kit), "notes": list(b.notes),
            "also": sorted({o.route for o in os_} - {b.route}, key=list(RT.ROUTES).index)}


def _lug_option(pid: str, t: dict, p: dict) -> RT.Option:
    return option(pid, t["method"], p, "part", (f"料多 {t['chosen']['added']:.0%}", f"{len(t['chosen']['boxes'])} 只工艺耳，厚 {t['chosen']['thick_mm']:g} mm"), "工艺耳")


def _lug_why(t: dict) -> str:
    return f"做得成，可是加的料是零件自己的 {t['chosen']['added']:.1f} 倍" if t["verdict"] == "passed" else RD.why_not(t)


def least(rows: list[dict], ways: dict[str, list[list[str]]]) -> dict:
    """按推荐的路，最少备多少种常备件（不含螺柱）"""
    n = len({t for w in ways.values() for s in w for t in s})
    got = K.cover(ways, n)
    curve = [{"n": k, "parts": len(K.cover(ways, k)["parts"])} for k in (5, 10, 15, 20, 25, 30) if k < len(got["kit"])]
    return {"parts": len(ways), "n": len(got["kit"]), "optimal": got["optimal"], "kit": got["kit"], "curve": curve}


def guesses(route: dict[str, str], k: int = CB.K) -> dict:
    """去掉自己、只看别的案例，头一次就猜对几件；对照是总猜最多的那条路（也不看自己）"""
    fs = {c["id"]: c["features"] for c in json.loads((ME.HOME.parent / "cards.json").read_text(encoding="utf-8"))["cards"]}
    ids, rows = [i for i in route if i in fs], []
    from collections import Counter
    for i in ids:
        rest = {j: r for j, r in route.items() if j != i and j in fs}
        c = Counter(rest.values())
        order = sorted(c, key=lambda r: (-c[r], r))
        near = sorted((CB.distance(fs[i], fs[j]), j) for j in rest)[:k]
        g = RT.guess([(j, d) for d, j in near], rest, list(RT.ROUTES))
        rows.append({"id": i, "route": route[i], "guess": g[0], "tries": g.index(route[i]) + 1 if route[i] in g else None, "common": order[0]})
    return {"parts": len(rows), "first": sum(r["guess"] == r["route"] for r in rows), "common_first": sum(r["common"] == r["route"] for r in rows), "rows": rows}


def build() -> dict:
    p, rows, ways, specials = TK.params(), [], {}, set()
    for i, c in cards().items():
        os_, why = options(i, c, p)
        b = RT.pick(os_)
        r = {"id": i} | _told(b, os_)
        if b:
            same = [o for o in os_ if o.route == b.route and len(o.make) == len(b.make)]
            if b.route != "special":
                ways[i] = [[t for t in o.kit if not t.startswith("stud-")] for o in same if o.kit] or [[]]
            specials |= {m[0] for m in b.make} if b.route == "special" else set()
        rows.append(r | {"skipped": RT.explain(b, why)})
    n = {k: sum(r["route"] == k for r in rows) for k in RT.ROUTES} | {"none": sum(r["route"] is None for r in rows)}
    return {"format": "fixture-route/1", "parts": len(rows), "routes": n, "nothing_made": sum(bool(r["route"]) and not r["make"] and not r["holes"] for r in rows), "guess": guesses({r["id"]: r["route"] for r in rows if r["route"]}),
            "least": least(rows, ways), "special_kinds": len(specials), "rows": rows}


def markdown(d: dict) -> str:
    n, out = d["routes"], ["# 每个零件走哪条路", "", f"{d['parts']} 个零件，由 `python -m tools.fixture_m1.route` 生成。便宜的路在前，头一条走得通的就是推荐（ADR-0260 S34）。载荷是示意值。", "", "| 路 | 件数 |", "|---|---|"]
    out += [f"| {v} | {n[k]} |" for k, v in RT.ROUTES.items()] + [f"| 都不行 | {n['none']} |", ""]
    e = d["least"]
    out += [f"除去专用件，其余 {e['parts']} 件最少备 {e['n']} 种常备件（螺柱另算）。只备最值的 10 种，能夹 {next(c['parts'] for c in e['curve'] if c['n'] == 10)} 件。", ""]
    for k, v in [*RT.ROUTES.items(), (None, "都不行")]:
        out += [f"## {v}", "", "| 零件 | 做法 | 夹得住几倍 | 要做什么 | 前面的路为什么不行 |", "|---|---|---|---|---|"]
        for r in (r for r in d["rows"] if r["route"] == k):
            do = "、".join([w for w, *_ in r.get("make", [])] + ([f"板上打 {r['holes']} 个孔"] if r.get("holes") else []) + r.get("notes", [])) or "不用"
            out.append(f"| {r['id']} | {I.TEMPLATES.get(r['family'], r['family']) if k else '—'} | {r['s_star'] if k else '—'} | {do if k else '—'} | " + "；".join(f"{RT.ROUTES[x['route']]}（{x['why']}）" for x in r["skipped"]).replace("|", "/") + " |")
        out.append("")
    return "\n".join(out)


def main() -> int:
    if sys.argv[1:2] == ["lug"]:
        for a in sys.argv[2:]:
            pid, _, step = a.partition("=")
            f = HOME / "lug" / f"{pid}.json"
            if not f.exists():
                I._write(f, r := lug(pid, step))
                print(pid, r["verdict"], r.get("chosen", {}).get("added"), RD.why_not(r) if r["verdict"] != "passed" else r["method"]["s_star"], r["seconds"], flush=True)
        return 0
    if sys.argv[1:2] == ["wrap"]:
        for a in sys.argv[2:]:
            pid, _, step = a.partition("=")
            f = HOME / "wrap" / f"{pid}.json"
            was = _load(f)
            if was is None or len(was["methods"]) < len(WRAP) and not any(m["outcome"] == "passed" for m in was["methods"]):
                I._write(f, r := wrap(pid, step, was))
                print(pid, [(m["family"], m["outcome"], m.get("s_star"), m.get("torque"), (m.get("why") or [""])[0][:60], m["seconds"]) for m in r["methods"]], flush=True)
        return 0
    if sys.argv[1:2] == ["std"]:
        for a in sys.argv[2:]:
            pid, _, step = a.partition("=")
            f = HOME / "std" / f"{pid}.json"
            if f.exists():
                continue
            r = std(pid, step)
            I._write(f, r)
            m = r.get("method") or r["tried"][-1]
            print(pid, r["verdict"], m["thread"], m["outcome"], m.get("s_star"), (m.get("why") or [""])[0][:60], r["seconds"], flush=True)
        return 0
    if sys.argv[1:2] == ["one"]:
        for a in sys.argv[2:]:
            pid, _, step = a.partition("=")
            I._write(HOME / "new" / f"{pid}.json", r := one(pid, step))
            print(f"{pid}：{RT.ROUTES.get(r['route'], '没有路')}，{r['seconds']:g} 秒")
        return 0
    d = build()
    I._write(HOME / "route.json", d)
    (HOME / "README.md").write_text(markdown(d), encoding="utf-8")
    print({k: v for k, v in d.items() if k not in ("rows", "guess", "least")}, {k: v for k, v in d["guess"].items() if k != "rows"}, {k: v for k, v in d["least"].items() if k != "kit"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

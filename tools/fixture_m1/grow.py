"""库自己长（ADR-0260 S31）：过关的零件按先后重放，比两种做法——S30 的做法、每批做完按补货单补一次。

    python -m tools.fixture_m1.grow plain 零件=STEP…       # S30 的做法补齐，写 examples/fixtures/kit/grow/plain/
    python -m tools.fixture_m1.grow                        # 重放两种做法，写 kit/grow.json；按现在的架子列补货单，写 kit/restock.json
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from engine.fixture import endparts as EP
from engine.fixture import restock as RS
from engine.fixture import shelf as SH
from tools.fixture_m1 import intake as I
from tools.fixture_m1 import kit as TK
from tools.fixture_m1 import methods as ME

ROOT = Path(__file__).resolve().parents[2]
HOME = TK.HOME / "grow"
BATCHES = ("blind-s25", "blind-s26", "blind-s27", "blind-s28", "blind-s30")


def _pinned(m: dict) -> bool:
    """靠照零件孔做的销、照外形做的托板定位"""
    return any(b.split("fap-design.")[-1].startswith(("ps-", "np-")) for b in m.get("bom", {}))


def plain(pid: str, step: str) -> dict:
    """S30 的做法补齐：第五批没有按系列高度重套过的补上；“压在厚实处”靠销成了的，再试一次不做销的"""
    d = json.loads((ME.HOME / f"{pid}.json").read_text(encoding="utf-8"))
    g, p = json.loads((ROOT / d["geometry"]).read_text(encoding="utf-8")), TK.HOME / "parts" / f"{pid}.json"
    was = json.loads(p.read_text(encoding="utf-8"))["methods"] if p.exists() else []
    with EP.quick():
        new = [] if p.exists() else TK.rerun(pid, step)["methods"]
    site = next((m for m in [*was, *new] if m["family"] == "site" and m["outcome"] == "passed"), None)
    if site and _pinned(site):
        with I.solid(step, None), EP.kit_only(), EP.quick(), I.AU.no_pins():
            new.append({**TK.row(d["geometry"], step, "site", g), "no_pins": True})
    return {"format": "fixture-kit-grow-part/1", "id": pid, "geometry": d["geometry"], "methods": new}


def order() -> list[tuple[str, list[str]]]:
    """[(批, 零件)]：语料零件先，再按五批盲测的次序；没过关的不算"""
    ok = {p.stem for p in (TK.HOME / "parts").glob("*.json")} | {p.stem for p in (HOME / "plain").glob("*.json")}
    lists = [(b, [p["id"] for p in json.loads((ROOT / f"examples/fixtures/{b}/list.json").read_text(encoding="utf-8"))["parts"]]) for b in BATCHES]
    later = {i for _b, ids in lists for i in ids}
    got = [("start", sorted(ok - later)), *((b, [i for i in ids if i in ok]) for b, ids in lists)]
    return [(b, [i for i in ids if ways(i)]) for b, ids in got]


def ways(pid: str) -> list[dict]:
    """S30 的做法有哪几套过关"""
    out = []
    for p in (TK.HOME / "parts" / f"{pid}.json", HOME / "plain" / f"{pid}.json"):
        out += json.loads(p.read_text(encoding="utf-8"))["methods"] if p.exists() else []
    return [m for m in out if m["outcome"] == "passed"]


def series(p: dict) -> dict:
    return {"sp": p["side_post_heights_mm"], "rp": p["rest_post_heights_mm"], "hb": list(TK.F.FLAT_HEIGHTS), "pin": p["pin_std_mm"]}


def makes(kind: str) -> bool:
    """这种高度做不做得出来：柱不超过外径的几倍，垫块按螺纹有哪几档（同各自的族规则）"""
    if m := re.match(r"^(sp|rp)-m\d+-d([\d.]+)x([\d.]+)$", kind):
        return float(m[3]) <= {"sp": EP.SIDE_H_MAX_D, "rp": EP.POST_H_MAX_D}[m[1]] * float(m[2]) + 1e-9
    if m := re.match(r"^hb-m(\d+)-[\d.]+x[\d.]+x([\d.]+)(-r)?$", kind):
        return float(m[2]) in TK.F.flat_heights(int(m[1]))
    return True


def replay(buy: bool) -> dict:
    """从空架子起，一件一件来：每件挑新做最少的那套，做完上架。buy：每批做完按补货单补一次，只看已经做过的"""
    p = TK.params()
    need = lambda i, m, shelf: SH.need(i, m["bom"], m.get("plate"), shelf, p["pin_od_max_mm"], p["shared_plates_mm"], p["pin_std_mm"])
    shelf: dict = {"format": SH.FORMAT, "kit": {}, "plates": []}
    used, rows, bought = [], [], []
    parts = order()
    for b, ids in parts:
        for i in ids:
            opts = [(need(i, m, shelf), m) for m in ways(i)]
            x, m = min(opts, key=lambda o: SH.key(o[0], o[1]["s_star"]))
            shelf = SH.use(shelf, i, x, m.get("plate"))
            used.append(SH.wants(m["bom"], p["pin_od_max_mm"], p["pin_std_mm"])[TK.K.STOCK])
            rows.append({"batch": b, "id": i, "family": m["family"], "n": x["n"], "holes": x["holes"], "plate": x.get("plate", {}).get("plate"), "new_plate": bool(x.get("plate", {}).get("new")), "make": x["make"]})
        if buy:
            todo = RS.order(used, shelf, series(p), p["restock_ahead"], p["restock_near"], p["restock_min_use"], makes)
            bought += [{"after": b, "had": shelf["kit"].get(r["what"], 0), **r} for r in todo]
            shelf = RS.stocked(shelf, todo)
    for r in bought:                                               # 补进来的，后面哪几件用上了：要的件数比补货前架上有的多才算
        after = {i for _b, ids in parts[next(k for k, q in enumerate(parts) if q[0] == r["after"]) + 1:] for i in ids}
        r["used_by"] = [q["id"] for q, u in zip(rows, used, strict=True) if q["id"] in after and u.get(r["what"], 0) > r["had"]]
    five = [r for r in rows if r["batch"] != "start"]
    return {"rows": rows, "bought": bought, "shelf": shelf, "sum": {"parts": len(five), "new": sum(r["n"] for r in five), "holes": sum(r["holes"] for r in five), "new_plates": sum(r["new_plate"] for r in five),
            "nothing_new": sum(r["n"] == 0 for r in five), "no_plate": sum(r["plate"] is None for r in five), "bought": len(bought), "bought_used": sum(bool(r["used_by"]) for r in bought),
            "by_batch": {b: [sum(r["n"] for r in rows if r["batch"] == b), sum(r["holes"] for r in rows if r["batch"] == b)] for b, _ in parts}}}


def now() -> dict:
    """现在的补货单：架子用 shelf-now.json，用过的件取 64 件盲测零件和语料零件各自挑中的那套"""
    p, shelf = TK.params(), I.shelf_now(I.SHELF_NOW)
    used = [SH.wants(m["bom"], p["pin_od_max_mm"], p["pin_std_mm"])[TK.K.STOCK] for m in (min(ways(i), key=lambda m: SH.key(SH.need(i, m["bom"], None, shelf, p["pin_od_max_mm"], {}, p["pin_std_mm"]), m["s_star"])) for _b, ids in order() for i in ids)]
    return {"format": "fixture-restock/1", "parts": len(used), "ahead": p["restock_ahead"], "items": RS.order(used, shelf, series(p), p["restock_ahead"], p["restock_near"], p["restock_min_use"], makes)}


def main() -> int:
    say = lambda *a: print(*a, flush=True)
    if sys.argv[1:2] == ["plain"]:
        for a in sys.argv[2:]:
            pid, _, step = a.partition("=")
            out = HOME / "plain" / f"{pid}.json"
            if not out.exists():
                r = plain(pid, step)
                if r["methods"]:
                    I._write(out, r)
                say(pid, [(m["family"], m["outcome"], m.get("s_star"), round(m["seconds"])) for m in r["methods"]])
        return 0
    d = {"format": "fixture-kit-grow/1", "s30": replay(False), "buy": replay(True)}
    I._write(TK.HOME / "grow.json", d)
    I._write(TK.HOME / "restock.json", now())
    for k in ("s30", "buy"):
        say(k, d[k]["sum"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""快速出方案（ADR-0256 T3）：零件几何 → 识别 → 装夹码 → 自动写装夹 → 拼装、校核。没有工序数据，加工面不知道。

    python -m tools.fixture_m1.auto_plan [<零件几何.json> …]     （不给就跑 examples/fixtures/parts 全部和两个机壳件）

每个零件写 examples/fixtures/auto/<零件>_auto.json（装夹码、自动写的装夹、两套库的结论、各步用时），
另写 summary.json（总表）。只用公开库真实件和测试元件，同 M1。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.fixture import autoplan as AP
from engine.fixture import clampcode as C
from engine.fixture import matrices as M
from engine.fixture import realpart as R
from engine.fixture import topology as T
from tools.fixture_m1 import run_job as J

OUT = ROOT / "examples" / "fixtures" / "auto"
HOUSINGS = ["examples/fixtures/m1/wqls_l_geometry.json", "examples/fixtures/m1/wqls_u_geometry.json"]


def corpus() -> list[str]:
    idx = json.loads((ROOT / "examples/fixtures/parts/index.json").read_text(encoding="utf-8"))
    return HOUSINGS + [p["geometry"] for p in idx["parts"]]


def settings() -> dict:
    return json.loads((OUT / "settings.json").read_text(encoding="utf-8"))


def one(gpath: str, cfg: dict, real_plates, real_comps, design: bool = True) -> dict:
    t = [time.perf_counter()]
    g = json.loads((ROOT / gpath).read_text(encoding="utf-8"))
    rec = T.recognize(g)
    t.append(time.perf_counter())
    cc = C.code(g, rec)
    t.append(time.perf_counter())
    b = AP.build(g, rec, cc)
    t.append(time.perf_counter())
    name = Path(gpath).stem.replace("_geometry", "")
    out = {"part": name, "geometry": gpath, "step_sha256": g["step_sha256"], "code": {k: v for k, v in cc.items() if k != "skeleton"},
           "skeleton": cc["skeleton"], "auto": {k: v for k, v in b.items() if k not in ("setup", "feats")},
           "seconds": {"识别": round(t[1] - t[0], 3), "装夹码": round(t[2] - t[1], 3), "写装夹": round(t[3] - t[2], 3)}, "runs": {}}
    if not b["ok"]:
        out["verdict"] = "unknown"
        out["stuck"] = "；".join(b["why"])
        return out
    out["setup"], out["feats"] = b["setup"], b["feats"]
    pp = cfg["pin_plate"]
    pin_plate = None
    if b["mode"] == "plane+2holes":
        hole = min(rec_hole_len(rec, h) for h in b["candidate"]["holes"])
        pin_plate = {"margin_mm": pp["margin_mm"]["value"], "gap_mm": pp["gap_mm"]["value"],
                     "engage_mm": round(min(pp["engage_max_mm"]["value"], pp["engage_ratio"]["value"] * hole), 3)}
    rj = R.Job(cfg["edge_margin_mm"]["value"], cfg["clamp_margin_mm"]["value"], cfg["clamp_count"]["value"], {},
               float(cfg["slide_mm"]["value"]), None, pin_plate)
    geom = R.Geometry.from_dict(g, name)
    tot = 0.0
    for key, lib in cfg["libraries"].items():
        plates, stock, comps, cands = J.library(key, lib, real_plates, real_comps)
        t0 = time.perf_counter()
        res = R.run(geom, b["setup"], b["feats"], rj, plates, stock, comps, candidates=cands, design=design)  # 够不着就按自研族生成（ADR-0260 S5）
        dt = time.perf_counter() - t0
        tot += dt
        out["runs"][key] = J.to_dict(res, lib["text"])
        sysm = M.system_of(res, g)                     # 三矩阵（ADR-0260 S2）：C、A_f 照拼好的夹具，A_p 照零件几何
        fam = M.family_for_class(cc["shape_class"])
        same = fam is not None and fam["mode"] == b["mode"]  # 用的不是本族骨架（如盘套按一面两销装）：族的豁免不用
        loc = M.locating(sysm, fam if same else None)    # 轴线 S5 接（V 形块、孔加端面的拼装还没有）：本族要豁免时现在判 unknown
        out["runs"][key]["system"] = {**sysm.to_json(), "family": fam["id"] if fam else None, "family_mode_used": same,
                                      "locating": {"status": loc.result.status, "rank": loc.rank, "count": loc.count,
                                                   "free": [m.describe() for m in loc.free],
                                                   "error_gain": loc.error_gain,
                                                   "robustness": None if loc.robustness is None else loc.robustness.status,
                                                   "text": [f.message for f in loc.result.findings]}}
        out["seconds"][f"拼装校核（{key}）"] = round(dt, 3)
    out["seconds"]["合计"] = round(t[3] - t[0] + tot, 3)
    return out


def rec_hole_len(rec: dict, hid: str) -> float:
    return next(f["length_mm"] for f in rec["features"] if f["id"] == hid)


def main() -> None:
    paths = sys.argv[1:] or corpus()
    cfg = settings()
    rp, rc = J.real_library()
    rows = []
    for p in paths:
        r = one(p, cfg, rp, rc)
        (OUT / f"{r['part']}_auto.json").write_text(json.dumps(r, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        st = {k: {n: it["status"] for n, it in v["items"].items()} for k, v in r["runs"].items()}
        rows.append({"part": r["part"], "class": r["code"]["shape_name"], "family": r["code"]["family"],
                     "preferred": r["code"]["preferred"], "mode": r["auto"].get("mode"), "ok": r["auto"]["ok"],
                     "why": r["auto"]["why"], "items": st, "seconds": r["seconds"]})
        print(r["part"], r["code"]["family"], r["auto"].get("mode"), r["seconds"].get("合计"), st.get("test", {}).get("装得上"))
    (OUT / "summary.json").write_text(json.dumps({"format": "fixture-auto-summary/1", "parts": rows}, ensure_ascii=False, indent=1) + "\n",
                                      encoding="utf-8")


if __name__ == "__main__":
    main()

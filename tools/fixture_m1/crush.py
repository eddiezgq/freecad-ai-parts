"""查一套方案会不会把零件压坏（ADR-0260 S23），结果写进 runs.real.crush 和方案记录。

    python -m tools.fixture_m1.crush <STEP 目录> [方案编号 …] [--redo]

不给编号就查方案库里所有夹得住的。STEP 按指纹对，不按文件名。--redo：会压坏、没有结论的，换别的路再试（直接模板、旧方案），过了才换。
"""

from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.fixture import crush as CR

FACES_MAX = 1500             # 面比这多的不按壁厚加密网格
WORD = {"pass": "不会压坏", "fail": "会压坏", "unknown": "没有结论"}


def _solid(step: str):
    """(solid(a, b)：线段全在零件里, chords(p, d)：过 p 沿 d 的直线落在零件里的各段)"""
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Dir, gp_Lin, gp_Pnt
    from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
    from OCP.TopAbs import TopAbs_IN

    from tools.fixture_m1 import extract_part_occ as X
    cut = IntCurvesFace_ShapeIntersector()
    shape = X.load_step(step)
    cut.Load(shape, 1e-4)
    at = BRepClass3d_SolidClassifier(shape)

    def inside(p) -> bool:
        at.Perform(gp_Pnt(*p), 1e-4)
        return at.State() == TopAbs_IN

    def solid(a, b) -> bool:
        d = [q - p for p, q in zip(a, b, strict=True)]
        n = sum(q * q for q in d) ** 0.5
        cut.Perform(gp_Lin(gp_Pnt(*a), gp_Dir(*d)), 0.05, n - 0.05)      # 两头各让 0.05：点就在面上
        return cut.NbPnt() == 0 and inside([(p + q) / 2 for p, q in zip(a, b, strict=True)])      # 没碰到面，中点又在零件里：一路都在里面

    def chords(p, d) -> list[tuple[float, float]]:
        cut.Perform(gp_Lin(gp_Pnt(*p), gp_Dir(*d)), -1e5, 1e5)
        t: list[float] = []
        for x in sorted(cut.WParameter(i + 1) for i in range(cut.NbPnt())):
            if not t or x - t[-1] > 1e-5:                       # 正好穿过两个面的交线：同一个点报两次
                t.append(x)
        if len(t) % 2 == 0:                                     # 从外面进来，一进一出
            return list(zip(t[::2], t[1::2], strict=True))
        reach, st = (float(CR.table()["params"][k]["value"]) for k in ("column_reach_mm", "column_step_mm"))      # 正好从棱上穿过，漏报了一个点：这条线改成一小段一小段判
        n = round(2 * reach / st)
        at_ = [-reach + (i + 0.5) * st for i in range(n)]
        return [(x - st / 2, x + st / 2) for x in at_ if inside([q + x * k for q, k in zip(p, d, strict=True)])]
    return solid, chords


def firm(step: str, material: str | None = None) -> CR.Firm | None:
    """模板挑摆法时用的短柱应力（ADR-0260 S24）；材料没有屈服强度的判不了，返回 None"""
    from analysis.common import materials
    y = materials.get(material or CR.table()["default_material"]["id"]).get("yield_strength_mpa")
    return CR.Firm(*_solid(step), y / float(CR.table()["params"]["yield_safety"]["value"])) if y else None


def check(sr: dict, run: dict, geom: dict, step: str, material: str | None = None, ccx: str | None = None) -> dict:
    """sr：方案记录（接触点已换到零件坐标）；run：它的 runs.real。返回 fixture-crush 的结果"""
    from analysis.common import materials
    t0, tab = time.perf_counter(), CR.table()
    p = {k: float(v["value"]) for k, v in tab["params"].items()}
    cs, hold = sr["scheme"]["contacts"], sr["result"]["hold"]

    def out(status: str, by: str, **kw) -> dict:
        return {"status": status, "by": by, **kw, "seconds": round(time.perf_counter() - t0, 1)}
    mid = material or tab["default_material"]["id"]
    m = materials.get(mid)
    base = {"material": mid, "assumed": material is None}
    if not m.get("yield_strength_mpa"):
        return out("unknown", "fem", **base, why=f"材料 {mid} 没有屈服强度（铸铁一类没有屈服点），这个办法判不了")
    base |= {"yield_mpa": float(m["yield_strength_mpa"]), "allow_mpa": round(m["yield_strength_mpa"] / p["yield_safety"], 1)}
    press, why = CR.forces(cs, run.get("straps") or {})
    if why is None:
        top = CR.straight(cs, press, *_solid(step))
        if top is not None and (w := CR.window(top, base["allow_mpa"], hold["s_star"], hold["required"]))[0] <= w[1]:
            return out("pass", "geometry", **base, stress_mpa=round(top, 1), torque_low=w[0], torque_high=w[1], yield_need_mpa=round(top * w[0] * p["yield_safety"], 1))
        h = CR.mesh_mm([b - a for a, b in zip(*geom["bbox_mm"], strict=True)])
        make = lambda size: CR.study(sr["id"], cs, press, geom, step, mid, size)
        why = make(h)[1]
    if why:
        return out("unknown", "fem", **base, why=why)
    ccx = ccx or shutil.which("ccx") or shutil.which("CalculiX")
    if not ccx:
        return out("unknown", "fem", **base, why="这台机器没有 CalculiX，有限元没算")
    from analysis.fea import fixture_crush as FE
    win = lambda s: CR.window(s, base["allow_mpa"], hold["s_star"], hold["required"])
    r = FE.run(lambda size: make(size)[0], [h / p["mesh_ratio"] ** k for k in range(3)], ccx, exclude_mm=p["exclude_mm"], agree=p["mesh_agree"], enough=lambda s: win(s)[1] * p["fail_fast"] < win(s)[0],
               walls=len(geom["faces"]) <= FACES_MAX)
    if "why" in r:
        return out("unknown", "fem", **base, **({"meshes": r["meshes"]} if r["meshes"] else {}), why=r["why"])
    lo, hi = win(r["stress_mpa"])
    return out("pass" if lo <= hi else "fail", "fem", **base, stress_mpa=r["stress_mpa"], meshes=r["meshes"], where_mm=r["where_mm"], torque_low=lo, torque_high=hi,
               yield_need_mpa=round(r["stress_mpa"] * lo * p["yield_safety"], 1))


def say(c: dict) -> str:
    """一句人话"""
    if c["status"] == "unknown":
        return f"压不压得坏没有结论：{c['why']}"
    if "stress_mpa" not in c:
        return "压板都正对支承，下面一路实心，不会压坏"
    m = f"{c['material']}{'（没给材料，按它假定）' if c['assumed'] else ''}"
    top = f"额定力矩、压力取上限时，零件最大应力 {c['stress_mpa']:.0f} MPa，许用 {c['allow_mpa']:.0f} MPa（{m}）"
    if c["status"] == "fail":
        return f"会压坏：{top}；要不压坏，力矩最多拧到额定的 {c['torque_high']:.0%}，可是至少要 {c['torque_low']:.0%} 才夹得住。材料屈服强度要到 {c['yield_need_mpa']:.0f} MPa 这套才能用"
    return f"{'压板都正对支承、下面一路实心，' if c['by'] == 'geometry' else ''}不会压坏：{top}；力矩拧到额定的 {c['torque_low']:.0%}–{c['torque_high']:.0%}"


def steps(d: Path) -> dict[str, str]:
    """目录里的 STEP：指纹 → 路径"""
    from tools.fixture_m1.extract_part_occ import sha256_file
    return {sha256_file(str(p)): str(p) for p in sorted(d.rglob("*")) if p.suffix.lower() in (".step", ".stp")}


def judge(rec: dict, c: dict) -> dict:
    """已有的送件记录补上压不压得坏的结果，结论跟着改：过关的会压坏改成“会压坏”，没有结论改成“还没有结论”"""
    out = {k: v for k, v in rec.items() if k != "crush"} | {"crush": c}
    if rec["verdict"] != "passed" or c["status"] == "pass":
        return out
    out.pop("scheme", None)
    gap = {"kind": "part_crushed", "text": f"夹具拼出来了、夹得住，但{say(c)}"}
    return out | ({"verdict": "crushed", "gaps": [gap]} if c["status"] == "fail" else {"verdict": "timeout", "gaps": [gap, {"kind": "time_limit", "text": "压不压得坏没有结论：不等于做不成"}]})


def trusted(sr: dict, rec: dict) -> None:
    """方案的档次跟着送件结论：过关的是“示意通过，没经人确认”，没过关的不写。人确认过、现场用过的不动"""
    if (sr.get("trust") or {}).get("level", "illustrative") != "illustrative":
        return
    sr.pop("trust", None)
    if rec["verdict"] == "passed":
        sr["trust"] = {"level": "illustrative"}


def _dump(p: Path, d) -> None:
    p.write_text(json.dumps(d, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def main() -> int:
    from tools.fixture_m1 import intake as I
    from tools.fixture_m1 import reuse_plan as RP
    args = [a for a in sys.argv[1:] if a != "--redo"]
    redo, by = "--redo" in sys.argv, steps(Path(args[0]))
    recs = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(RP.STORE.glob("*.json"))}
    for rid in args[1:] or recs:
        sr = recs[rid]
        if (sr["result"].get("hold") or {}).get("status") != "pass" and rid not in args[1:]:
            continue
        sha, rp = sr["source"]["step_sha256"], ROOT / sr["source"]["result"]
        if sha not in by:
            print(f"{rid}：没有它的 STEP，没查")
            continue
        auto, g = (json.loads(q.read_text(encoding="utf-8")) for q in (rp, ROOT / sr["source"]["geometry"]))
        sent = rp.with_name("intake.json")                      # 送件来的：材料按送件时给的，结论也要跟着改
        note = json.loads(sent.read_text(encoding="utf-8")) if sent.exists() else None
        mat = note["part"].get("material") if note else None
        c = (auto["runs"].get("real") or {}).get("crush")
        if not redo or c is None and sr["result"].get("hold", {}).get("status") == "pass":
            c = I.crusher(by[sha], mat, sr)(auto, g, float("inf"))
            auto["runs"]["real"]["crush"] = c
            _dump(rp, auto)
            sr["result"]["crush"] = c
            if note:
                note = judge(note, c)
                _dump(sent, note)
                trusted(sr, note)
            _dump(RP.STORE / f"{rid}.json", sr)
            print(f"{rid}：{say(c)}，{c['seconds']:.0f} 秒", flush=True)
        if redo and (c is None or c["status"] != "pass"):
            t0, tab = time.perf_counter(), I.rules()
            others = [x for x in recs.values() if x["source"].get("step_sha256") != sha]
            left = lambda t0=t0, tab=tab: tab["limits_s"]["total"]["value"] - (time.perf_counter() - t0)
            r = I.solve(sr["source"]["geometry"], g, others, tab, {}, left, crush=I.crusher(by[sha], mat), scratch=False)
            print(f"{rid} 换路：{r['verdict']}", flush=True)
            if r["verdict"] == "passed":
                new = r["auto"] | {"part": auto["part"]}
                _dump(rp, new)
                recs[rid] = RP.record_of(new, rid, sr["source"]["result"])
                if note:
                    note = {k: v for k, v in note.items() if k not in ("gaps", "scratch")} | {k: r[k] for k in ("sources", "templates", "route", "verdict") if r.get(k) is not None}
                    note = judge(note | {"scheme": rid, "illustrative": True, "result": sr["source"]["result"]}, new["runs"]["real"]["crush"])
                    _dump(sent, note)
                    trusted(recs[rid], note)
                _dump(RP.STORE / f"{rid}.json", recs[rid])
                print("   ", say(new["runs"]["real"]["crush"]), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

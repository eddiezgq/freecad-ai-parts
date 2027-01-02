"""查一套方案会不会把零件压坏（ADR-0260 S23），结果写进 runs.real.crush 和方案记录。

    python -m tools.fixture_m1.crush <STEP 目录> [方案编号 …] [--redo]

不给编号就查方案库里所有夹得住的。STEP 按指纹对，不按文件名。--redo：会压坏、没有结论的，换别的路再试（直接模板、旧方案），过了才换。
"""

from __future__ import annotations

import functools
import itertools
import json
import math
import shutil
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from engine.fixture import crush as CR

FACES_MAX = 1500             # 面比这多的不按壁厚加密网格
WORD = {"pass": "不会压坏", "fail": "会压坏", "unknown": "没有结论"}


def _solid(step: str):
    """(solid(a, b)：线段全在零件里, chords(p, d)：过 p 沿 d 的直线落在零件里的各段)"""
    from tools.fixture_m1 import extract_part_occ as X
    from tools.fixture_m1.rays import Rays
    shape = X.load_step(step)
    at = Rays(shape)
    inside = at.inside

    def solid(a, b) -> bool:
        d = [q - p for p, q in zip(a, b, strict=True)]
        n = sum(q * q for q in d) ** 0.5
        # 两头各让 0.05：点就在面上
        return not at.line(a, [q / n for q in d], 0.05, n - 0.05) and inside([(p + q) / 2 for p, q in zip(a, b, strict=True)])      # 没碰到面，中点又在零件里：一路都在里面

    def chords(p, d) -> list[tuple[float, float]]:
        n, t = math.hypot(*d), []
        for x in at.line(p, [q / n for q in d], -1e5, 1e5):
            if not t or x - t[-1] > 1e-5:                       # 正好穿过两个面的交线：同一个点报两次
                t.append(x)
        if len(t) % 2 == 0:                                     # 从外面进来，一进一出
            return list(zip(t[::2], t[1::2], strict=True))
        reach, st = (float(CR.table()["params"][k]["value"]) for k in ("column_reach_mm", "column_step_mm"))      # 正好从棱上穿过，漏报了一个点：这条线改成一小段一小段判
        n = round(2 * reach / st)
        at_ = [-reach + (i + 0.5) * st for i in range(n)]
        return [(x - st / 2, x + st / 2) for x in at_ if inside([q + x * k for q, k in zip(p, d, strict=True)])]
    return solid, chords


def collide(run: dict, step: str, shape=None, first: bool = False) -> list[str]:
    """放好的一套，逐件和零件的真实实体求交（ADR-0260 S24）：找摆法时为了快用的是间隔的线，这里精确复核。
    重叠超过 1 mm³ 的报出来；圆柱件（支承、定位柱、压脚、销）按圆柱算，别的按各自的盒子算。
    first：只要知道碰不碰，碰到一件就停（挑摆法时用，ADR-0260 S42）"""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
    from OCP.BRepGProp import BRepGProp
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.GProp import GProp_GProps
    from OCP.TopTools import TopTools_ListOfShape

    from tools.fixture_m1 import extract_part_occ as X
    shape, sch = shape or X.load_step(step), run["scheme"]
    m, off = sch["rotation"], sch["offset"]
    back = lambda p: [sum(m[r][k] * (p[r] - off[r]) for r in range(3)) for k in range(3)]
    out, near = [], _near(shape)

    def overlap(bodies) -> float | None:
        """这几个体和零件重叠多少 mm³；算不出来返回 None"""
        cut, g = BRepAlgoAPI_Common(), GProp_GProps()
        for add, xs in ((cut.SetArguments, [shape]), (cut.SetTools, bodies)):
            q = TopTools_ListOfShape()
            for x in xs:
                q.Append(x)
            add(q)
        cut.Build()
        if not cut.IsDone() or cut.Shape() is None or cut.Shape().IsNull():
            return None
        BRepGProp.VolumeProperties_s(cut.Shape(), g)
        return g.Mass()
    for pc in sch["pieces"]:
        bodies = []
        if pc["name"] == "仿形座":                          # 窝照零件的下表面铣（ADR-0260 S36）：贴着是应该的
            continue
        bx, pin = pc["boxes"], pc["kind"].startswith("locating_pin") or pc["name"] == "托板"
        if pc["kind"] in ("rest_pad", "spacer") or pc["kind"] == "stop" and pc.get("made"):      # 切成条的圆柱：合成一个
            bx = [[[min(b[0][k] for b in bx) for k in range(3)], [max(b[1][k] for b in bx) for k in range(3)]]]
            pin = True
        for i, b in enumerate(bx):
            if pc["name"] in ("锁紧座", "扶正架") or pc["name"].startswith("螺钉") or pin and (len(bx) == 1 or (i > 0 if pc["name"] == "托板" else i == len(bx) - 1)):      # 销：盒子是外切的，按圆柱算
                x, y, r, z0, z1 = (b[0][0] + b[1][0]) / 2, (b[0][1] + b[1][1]) / 2, (b[1][0] - b[0][0]) / 2, b[0][2], b[1][2]
                a = gp_Ax2(gp_Pnt(*back((x, y, z0 + 0.02))), gp_Dir(*[m[2][k] for k in range(3)]))
                body = BRepPrimAPI_MakeCylinder(a, r - 0.02, z1 - z0 - 0.04).Shape()
            elif any(1e-6 < abs(x) < 1 - 1e-6 for r in m for x in r):      # 零件斜着放的（ADR-0260 S36）：盒子在零件坐标里也是斜的
                a = gp_Ax2(gp_Pnt(*back([v + 0.02 for v in b[0]])), gp_Dir(*[m[2][k] for k in range(3)]), gp_Dir(*[m[0][k] for k in range(3)]))
                size = [b[1][k] - b[0][k] - 0.04 for k in range(3)]
                if min(size) <= 0.01:
                    continue
                body = BRepPrimAPI_MakeBox(a, *size).Shape()
            else:
                p, q = back([v + 0.02 for v in b[0]]), back([v - 0.02 for v in b[1]])
                body = BRepPrimAPI_MakeBox(gp_Pnt(*[min(c) for c in zip(p, q, strict=True)]), gp_Pnt(*[max(c) for c in zip(p, q, strict=True)])).Shape()
            if near([back([b[i][k] for k, i in enumerate(c)]) for c in itertools.product((0, 1), repeat=3)]):
                bodies.append(body)
        if len(bodies) > 3 and (v := overlap(bodies)) is not None and v <= 1.0:      # 一起求交都不到 1 mm³，单个更不会（ADR-0260 S42）
            continue
        if first and len(bodies) > 3 and v is not None and v > len(bodies):      # 平摊下来也超了：总有一个碰
            return [f"{pc['name']} 和零件重叠 {v:.1f} mm³"]
        for body in bodies:                                 # 超了，或者一起算不出来：逐个算
            v = overlap([body])
            if v is None:
                out.append(f"{pc['name']} 和零件碰不碰没算出来")
            elif v > 1.0:
                out.append(f"{pc['name']} 和零件重叠 {v:.1f} mm³")
            if first and out:
                return out
    return list(dict.fromkeys(out))


@functools.lru_cache(maxsize=4)
def _near(shape):
    """near(八个角点)：这个盒子有没有可能碰到零件。零件没有一个面的包围盒碰得到它、盒子中心又不在零件里，就一定不碰，不用求交（ADR-0260 S42）"""
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_FACE, TopAbs_IN
    from OCP.TopExp import TopExp_Explorer
    lo, hi, e = [], [], TopExp_Explorer(shape, TopAbs_FACE)
    while e.More():
        b = Bnd_Box()
        BRepBndLib.Add_s(e.Current(), b)
        c = b.Get()
        lo.append(c[:3])
        hi.append(c[3:])
        e.Next()
    lo, hi, inside = np.array(lo), np.array(hi), BRepClass3d_SolidClassifier(shape)

    def near(corners) -> bool:
        p = np.array(corners)
        a, b = p.min(axis=0), p.max(axis=0)
        if bool(np.any(np.all((lo <= b + 1e-3) & (hi >= a - 1e-3), axis=1))):
            return True
        inside.Perform(gp_Pnt(*[float(x) for x in (a + b) / 2]), 1e-6)
        return inside.State() == TopAbs_IN
    return near


def _tube_overlap(shape, m, off, r0: float, r1: float, z0: float, z1: float, c=(0.0, 0.0)) -> float:
    """轴线在 c（不给就是原点）、半径 r0–r1、高 z0–z1 的一圈里有多少 mm³ 的零件（ADR-0260 S39：弹簧夹头、胀套心轴），按真实实体求交；算不出来当成全占了"""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Cut
    from OCP.BRepGProp import BRepGProp
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.GProp import GProp_GProps
    at = lambda z: gp_Ax2(gp_Pnt(*[sum(m[r][k] * (p - off[r]) for r, p in enumerate((*c, z))) for k in range(3)]), gp_Dir(*[m[2][k] for k in range(3)]))
    body = BRepPrimAPI_MakeCylinder(at(z0), r1, z1 - z0).Shape()
    if r0 > 0:
        body = BRepAlgoAPI_Cut(body, BRepPrimAPI_MakeCylinder(at(z0 - 1.0), r0, z1 - z0 + 2.0).Shape()).Shape()
    cut, g = BRepAlgoAPI_Common(shape, body), GProp_GProps()
    if not cut.IsDone() or cut.Shape() is None or cut.Shape().IsNull():
        return math.inf
    BRepGProp.VolumeProperties_s(cut.Shape(), g)
    return g.Mass()


def firm(step: str, material: str | None = None) -> CR.Firm | None:
    """模板挑摆法时用的短柱应力（ADR-0260 S24）；材料没有屈服强度的判不了，返回 None"""
    from analysis.common import materials
    y = materials.get(material or CR.table()["default_material"]["id"]).get("yield_strength_mpa")
    if not y:
        return None
    from tools.fixture_m1 import extract_part_occ as X
    shape = X.load_step(step)

    def exact(p) -> list[str]:
        """模板放好的一套先精确复核，碰了就换下一种摆法，不等到最后才整套作废（ADR-0260 S25）"""
        ps = [{"name": q.name, "kind": q.kind, "made": q.made, "boxes": [[list(b.lo), list(b.hi)] for b in q.boxes]} for q in p.pieces]
        return collide({"scheme": {"rotation": p.rotation, "offset": p.offset, "pieces": ps}}, step, shape, first=True)
    f = CR.Firm(*_solid(step), y / float(CR.table()["params"]["yield_safety"]["value"]))
    f.exact = exact
    f.overlap = lambda m, off, r0, r1, z0, z1, c=(0.0, 0.0): _tube_overlap(shape, m, off, r0, r1, z0, z1, c)
    return f


def check(sr: dict, run: dict, geom: dict, step: str, material: str | None = None, ccx: str | None = None) -> dict:
    """同 _check。有限元按面号找面，给它的 STEP 先和几何文件对好面号（ADR-0260 S25）"""
    with tempfile.TemporaryDirectory(prefix="fap-crush-") as tmp:
        return _check(sr, run, geom, step, material, ccx, tmp)


def _check(sr: dict, run: dict, geom: dict, step: str, material: str | None, ccx: str | None, tmp: str) -> dict:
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
    if None in (hold.get("s_star"), hold.get("required")):      # 载荷放大多少倍都夹得住：是靠反力自锁算出来的，最少拧多紧定不了，不当成过关（ADR-0260 S30）
        return out("unknown", "geometry", **base, why="夹得住的倍数没有上限（靠反力自锁），最少要拧多紧定不了，压不压得坏判不了：要人看")
    press, why = CR.forces(cs, run.get("straps") or {})
    loose = CR.slack(run.get("straps") or {})              # 单块压板已经降过力矩的（ADR-0260 S24）
    if loose < 1:
        base["eased"] = True
    if (sr["scheme"].get("template") or "").startswith(("vise-", "chuck-", "soft-")):
        base["share_of"] = "force"                         # 平口钳的力和力矩不成正比：下面的几成都是夹紧力的
    if (sr["scheme"].get("template") or "").startswith(("site-", "vise-", "pocket-", "bolt-")) and (hit := collide(run, step)):
        why = f"精确复核没过，这套不能用：{'；'.join(hit[:3])}"
    dent, cap = [], 1.0
    if why is None:
        dent = CR.bored(run.get("straps") or {}, float(m["elastic_modulus_mpa"]), float(m["poisson_ratio"]))      # 软爪、软钳口按零件加工过
    if why is None and dent is None:
        dent, why = CR.dents(cs, press, run.get("scheme") or {}, geom, float(m["elastic_modulus_mpa"]), float(m["poisson_ratio"]))
    if dent and why is None:                               # 先查压痕（ADR-0260 S26）：便宜，超了就不用做有限元
        lim, (at, p0) = p["dent_yield_ratio"] * m["yield_strength_mpa"], max(dent, key=lambda q: q[1])
        base["dent"], cap = {"pressure_mpa": round(p0, 1), "limit_mpa": round(lim, 1), "where": at}, min(1.0, (lim / p0) ** 2)
        lo = round(hold["required"] / hold["s_star"], 4)
        if cap < max(lo, p["torque_min_share"]):
            return out("fail", "contact", **base, torque_low=lo, torque_high=round(cap, 4))
    def capped(s: float) -> tuple[float, float]:
        a, b = CR.window(s, base["allow_mpa"], hold["s_star"], hold["required"])
        return a, min(b, round(cap, 4))
    if why is None:
        top = CR.straight(cs, press, *_solid(step))
        if top is not None:                                 # 借孔锁紧：几个点其实是一颗螺钉，按整颗的力算的那个数更大（ADR-0260 S41）
            top = max([top, *(s["squeeze_mpa"] for s in (run.get("straps") or {}).values() if "squeeze_mpa" in s)])
        if top is not None and (w := capped(top))[0] <= w[1] and w[1] * loose >= p["torque_min_share"]:
            return out("pass", "geometry", **base, stress_mpa=round(top, 1), torque_low=w[0], torque_high=w[1], yield_need_mpa=round(top * w[0] * p["yield_safety"], 1))
        h = CR.mesh_mm([b - a for a, b in zip(*geom["bbox_mm"], strict=True)])
        from tools.fixture_m1 import extract_part_occ as X
        try:
            step, geom = X.matched_step(step, geom, str(Path(tmp) / "part.step"))
        except ValueError as e:
            return out("unknown", "fem", **base, why=str(e))
        # 抱紧座压在圆弧上：圆片不超过外圆半径的 0.3 倍，不然包到侧面去，方向就不对了（ADR-0260 S35）
        arc = min((0.3 * b["r"] for s in (run.get("straps") or {}).values() if s.get("lean") for b in s["bored"]), default=None)
        make = lambda size: CR.study(sr["id"], cs, press, geom, step, mid, size, arc, next((s["full"] for s in (run.get("straps") or {}).values() if s.get("full")), None))
        why = make(h)[1]
    if why:
        return out("unknown", "fem", **base, why=why)
    ccx = ccx or shutil.which("ccx") or shutil.which("CalculiX")
    if not ccx:
        return out("unknown", "fem", **base, why="这台机器没有 CalculiX，有限元没算")
    from analysis.fea import fixture_crush as FE
    win = capped
    r = FE.run(lambda size: make(size)[0], [h / p["mesh_ratio"] ** k for k in range(3)], ccx, exclude_mm=p["exclude_mm"], agree=p["mesh_agree"], enough=lambda s: win(s)[1] * p["fail_fast"] < win(s)[0],
               walls=len(geom["faces"]) <= FACES_MAX)
    if "why" in r:
        return out("unknown", "fem", **base, **({"meshes": r["meshes"]} if r["meshes"] else {}), why=r["why"])
    lo, hi = win(r["stress_mpa"])
    return out("pass" if lo <= hi and hi * loose >= p["torque_min_share"] else "fail", "fem", **base, stress_mpa=r["stress_mpa"], meshes=r["meshes"], where_mm=r["where_mm"], torque_low=lo, torque_high=hi,
               yield_need_mpa=round(r["stress_mpa"] * lo * p["yield_safety"], 1))


def say(c: dict) -> str:
    """一句人话"""
    if c.get("share_of") == "force":                       # 平口钳：没有压板、支承，几成说的是夹紧力
        t = _say(c)
        for a, b in (("压板都正对支承、下面一路实心", "钳口两边正对着、中间一路实心"), ("单子上的力矩（有的压板已经降过）", "单子上的最大力矩"), ("力矩拧到它的", "夹紧力用到这个力矩时的"),
                     ("力矩拧到额定的", "夹紧力用到最大的"), ("力矩只能拧到额定的", "夹紧力只能用到最大的"), ("力矩最多拧到额定的", "夹紧力最多用到最大的"), ("额定力矩", "单子上的最大力矩")):
            t = t.replace(a, b)
        return t
    return _say(c)


def _say(c: dict) -> str:
    if c["status"] == "unknown":
        return f"压不压得坏没有结论：{c['why']}"
    if c["by"] == "contact":
        q = c["dent"]
        return (f"会压出印子：额定力矩时 {q['where']} 和外圆的接触压强 {q['pressure_mpa']:.0f} MPa，不留印的上限 {q['limit_mpa']:.0f} MPa（{c['material']}{'，没给材料，按它假定' if c['assumed'] else ''}）；"
                f"力矩最多拧到额定的 {c['torque_high']:.1%}，可是至少要 {max(c['torque_low'], CR.table()['params']['torque_min_share']['value']):.0%}")
    if "stress_mpa" not in c:
        return "压板都正对支承，下面一路实心，不会压坏"
    m = f"{c['material']}{'（没给材料，按它假定）' if c['assumed'] else ''}"
    t = "单子上的力矩（有的压板已经降过）" if c.get("eased") else "额定力矩"
    top = f"{t}、压力取上限时，零件最大应力 {c['stress_mpa']:.0f} MPa，许用 {c['allow_mpa']:.0f} MPa（{m}）"
    if c["status"] == "fail":
        if c["torque_low"] <= c["torque_high"]:
            return f"会压坏：{top}；要不压坏，力矩只能拧到额定的 {c['torque_high']:.0%}，太松，切削时容易松脱，不算过关"
        return f"会压坏：{top}；要不压坏，力矩最多拧到额定的 {c['torque_high']:.0%}，可是至少要 {c['torque_low']:.0%} 才夹得住。材料屈服强度要到 {c['yield_need_mpa']:.0f} MPa 这套才能用"
    return f"{'压板都正对支承、下面一路实心，' if c['by'] == 'geometry' else ''}不会压坏：{top}；力矩拧到{'它' if c.get('eased') else '额定'}的 {c['torque_low']:.0%}–{c['torque_high']:.0%}"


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
            with I.solid(by[sha], mat):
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
                    from tools.fixture_m1 import sheet as SH
                    _dump(sent.with_name("case.json"), SH.case_of(note, new, g))      # 单子、说明都从它来
                _dump(RP.STORE / f"{rid}.json", recs[rid])
                print("   ", say(new["runs"]["real"]["crush"]), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

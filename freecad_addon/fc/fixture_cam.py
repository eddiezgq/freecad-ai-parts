"""组合夹具一路走到数控程序（ADR-0164 第 10 节，第 6 步）：零件（带加工特征）→ 问渠CAM 先算刀路 → 刀具扫掠区当禁区拼夹具 →
夹具交给问渠CAM、快移高度抬到夹具以上重算刀路 → 整机仿真（F6）→ 程序。要 FreeCAD（零件实体、FreeCAD CAM 刀路）。

加工特征（零件原坐标，顶面进刀）：
    {"type": "pocket", "box": [x0, y0, z0, x1, y1, z1]}        矩形型腔
    {"type": "hole", "x": …, "y": …, "d": …, "depth": …}        从顶面往下的孔（depth 到底面就是通孔）
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from pathlib import Path

from engine.fixture import assemble as A
from engine.fixture import cam_link as CL
from engine.fixture import plan as P
from engine.result import FAIL, PASS, UNKNOWN, CheckResult, Finding


class FixtureCamError(ValueError):
    pass


@dataclass
class Job:
    """一个零件的加工作业：特征、材料（问渠CAM 的 Kienzle 行）、刀长（对刀测的，人给）、机床"""

    features: list[dict]
    kienzle: str
    tool_lengths: dict[str, float]
    machine: str = "EX-VMC"
    post: str = "fanuc"
    profile: bool = False


@dataclass
class Result:
    evaluation: P.Evaluation
    keepout: list = field(default_factory=list)
    program0: dict | None = None
    program: dict | None = None
    stock: dict | None = None
    setup: dict | None = None
    cam: dict | None = None
    fixtures: list[dict] = field(default_factory=list)
    origin: tuple | None = None
    shape0: object = None
    shape: object = None


def load_job(path: Path) -> Job:
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    return Job(list(d["features"]), d["kienzle"], {str(k): float(v) for k, v in d["tool_lengths"].items()},
               d.get("machine", "EX-VMC"), d.get("post", "fanuc"), bool(d.get("profile", False)))


def part_shape(part: P.PartDef, features: list[dict]):
    """零件实体（零件原坐标）：长方体组合减去加工特征"""
    import FreeCAD as App
    import Part

    s = None
    for b in part.boxes:
        bx = Part.makeBox(*(b.hi[k] - b.lo[k] for k in range(3)), App.Vector(*b.lo))
        s = bx if s is None else s.fuse(bx)
    for f in features:
        if f["type"] == "pocket":
            x0, y0, z0, x1, y1, z1 = map(float, f["box"])
            s = s.cut(Part.makeBox(x1 - x0, y1 - y0, z1 - z0, App.Vector(x0, y0, z0)))
        elif f["type"] == "hole":
            top = max(b.hi[2] for b in part.boxes)
            depth = float(f["depth"])
            s = s.cut(Part.makeCylinder(float(f["d"]) / 2, depth + 1.0, App.Vector(float(f["x"]), float(f["y"]), top - depth),
                                        App.Vector(0, 0, 1)))
        else:
            raise FixtureCamError(f"加工特征 {f['type']!r} 不认识（第 6 步只有 pocket、hole）")
    return s.removeSplitter()


def oriented(shape, part: P.PartDef, cand: P.Candidate):
    """零件实体按候选的基准面转向（同 plan._transform：第一基准面朝下、第二基准面朝 −y，包络最低角在原点）"""
    import FreeCAD as App

    faces = {f.id: f for f in part.faces}
    m = P._orientation(faces[cand.datums[0]].normal, faces[cand.datums[1]].normal)
    if m is None:
        raise FixtureCamError("第一、第二基准面要互相垂直且垂直于坐标轴")
    M = App.Matrix(m[0][0], m[0][1], m[0][2], 0, m[1][0], m[1][1], m[1][2], 0, m[2][0], m[2][1], m[2][2], 0, 0, 0, 0, 1)
    s = shape.copy()
    s.transformShape(M)
    bb = s.BoundBox
    s.translate(App.Vector(-bb.XMin, -bb.YMin, -bb.ZMin))
    return s


def _program(shape, job: Job, clear: float | None = None):
    from analysis.cam import machines
    from analysis.cam import tools as TL
    from freecad_addon.core import cam_study as S
    from freecad_addon.fc import cam_doc, cam_fc

    lib = TL.load()
    iso = S.iso_group(job.kienzle)
    plan = cam_doc.mill_plan(shape, lib, iso, profile=job.profile, max_rpm=float(machines.get(job.machine)["max_rpm"]))
    ops = plan["ops"]
    if clear is not None:
        ops = [{**o, "safe_h": clear, "clear_h": clear} for o in ops]
    prog, stock = cam_fc.program(shape, ops)
    if clear is not None:                                     # 问渠CAM 自己算的工序：横移抬到夹具以上（下刀点不动）
        for op in prog["ops"]:
            op["moves"] = CL.lift_rapids(op["moves"], clear)
            if "safe" in op:
                op["safe"] = max(float(op["safe"]), clear)
    return plan, prog, stock, lib


def tool_shapes(plan: dict, lib: dict) -> dict[int, CL.ToolShape]:
    from analysis.cam import machine_sim as MS

    out = {}
    for o in plan["ops"]:
        parts, notes = MS.tool_parts(o["tool"])
        holder = any(p["part"] == "holder" for p in parts)
        segs = sorted((p["z0"], p["z1"], p["r"]) for p in parts)
        filled = []
        for k, seg in enumerate(segs):                        # 段与段之间缺的（如没写柄径）按上下两段里大的半径补上，偏保守
            if k and seg[0] > filled[-1][1] + 1e-9:
                filled.append((filled[-1][1], seg[0], max(filled[-1][2], seg[2])))
            filled.append(seg)
        out[int(o["number"])] = CL.ToolShape(int(o["number"]), o["tool"]["id"], tuple(filled), holder,
                                             tuple(f"T{o['number']}：{n}" for n in notes))
    return out


def run(part: P.PartDef, job: Job, cand: P.Candidate, plates, stock, comps, settings: P.Settings, *,
        ack_unknowns: bool = False, use_keepout: bool = True) -> Result:
    """一路走到程序。ack_unknowns：把问渠CAM 的“未知”项都确认掉再算一遍（演示用；真用时由人逐条看过再确认）。
    use_keepout=False：拼装时不排除刀具扫掠区（反例用：看整机仿真能不能拦下来）"""
    from freecad_addon.core import cam_study as S

    shape0 = oriented(part_shape(part, job.features), part, cand)
    top = shape0.BoundBox.ZMax
    plan0, prog0, _st0, lib = _program(shape0, job)
    shapes0 = tool_shapes(plan0, lib)
    keep, notes = CL.keepout(prog0, shapes0, top)
    s2 = replace(settings, keepout=tuple(keep), keepout_notes=tuple(notes)) if use_keepout else settings
    ev = P.evaluate(cand, part, plates, stock, comps, s2)
    res = Result(ev, keep, prog0, shape0=shape0)
    f6 = CheckResult("F6 整机仿真")
    ev.results["F6"] = f6
    if not ev.passed:
        f6.findings.append(Finding(UNKNOWN, "夹具没过校核，没交问渠CAM"))
        return res
    a = ev.assembly
    origin = CL.program_origin(a, top)
    pc = next(p for p in plates if p["id"] == a.plate)
    ph = float(pc["params"]["height_mm"]["value"])
    L, W = float(pc["params"]["length_mm"]["value"]), float(pc["params"]["width_mm"]["value"])
    fx, offset = CL.fixtures(a, origin, ph, A.Box((-L / 2, -W / 2, -ph), (L / 2, W / 2, 0.0)))
    clear = CL.clearance_z([f for f in fx if f["id"] != "plate"], settings.clearance_mm)
    if clear is None:
        f6.findings.append(Finding(UNKNOWN, "安全高度余量（Settings.clearance_mm）没给：快移高度定不了，不出程序"))
        return res
    import FreeCAD as App

    rot, tx, ty, _z0 = a.pose
    shape = shape0.copy()
    shape.rotate(App.Vector(0, 0, 0), App.Vector(0, 0, 1), rot)
    shape.translate(App.Vector(tx - origin[0], ty - origin[1], 0.0))
    _plan, prog, st, _lib = _program(shape, job, clear)
    tools = {}
    for o in _plan["ops"]:
        tid = o["tool"]["id"]
        if tid not in job.tool_lengths:
            raise FixtureCamError(f"刀具 {tid} 没给刀长（对刀测的，人给）")
        tools[str(o["number"])] = {"tool": tid, "length_mm": job.tool_lengths[tid]}
    setup = {"mode": "program", "machine": job.machine, "item": part.name, "kienzle": job.kienzle, "program": prog,
             "stock": st, "machine_sim": {"work_offset_mm": offset, "fixtures": fx, "tools": tools}, "post": job.post}
    final, _n = CL.keepout(prog, tool_shapes(_plan, _lib), 0.0)   # 放行的程序本身再查一遍（转了向，刀路起点可能变）
    f4 = ev.results["F4"]
    hit = [f["name"] for f in fx if f["id"] != "plate" and any(CL.overlap6(f["box_mm"], b) for b in final)]
    if hit:
        f4.findings.append(Finding(FAIL, f"最终程序的刀具扫掠区碰到：{'、'.join(dict.fromkeys(hit))}"))
    r = S.run(setup)
    if ack_unknowns:
        ids = [u["id"] for u in S.unconfirmed(r)]
        if ids:
            r = S.run({**setup, "ack_unknowns": ids})
    res.program, res.stock, res.setup, res.cam, res.fixtures, res.origin, res.shape = prog, st, setup, r, fx, origin, shape
    _f6(f6, r)
    ev.passed = ev.passed and f6.status != FAIL
    return res


def released_programs(item: str, cam: dict | None) -> list[dict]:
    """放行了的程序：文件名、正式程序文本的 SHA-256（存进夹具记录，ADR-0164 第 11 节）"""
    from analysis.cam import program_filename

    return [{"name": program_filename(item, p), "sha256": p["release"]["sha256"]}
            for p in ((cam or {}).get("data") or {}).get("programs") or [] if p.get("release")]


def _f6(f6: CheckResult, r: dict) -> None:
    """问渠CAM 的结果 → F6：整机仿真碰了判 fail；有查不了的判 unknown；都查过、程序放行判 pass"""
    for p in r["data"]["programs"]:
        ms = p.get("machine_sim") or {}
        errs = [c["text"] for c in p.get("checks") or [] if c["level"] == "error"]
        for e in errs:
            f6.findings.append(Finding(FAIL, e))
        unk = [c["text"] for c in p.get("checks") or [] if c["level"] == "unknown"]
        for u in unk[:6]:
            f6.findings.append(Finding(UNKNOWN, u))
        if not errs:
            st = (ms.get("status") if isinstance(ms, dict) else None) or "—"
            if p.get("release"):
                f6.findings.append(Finding(PASS, f"程序 O{p.get('number')}：整机仿真结论 {st}，已放行（出正式程序）"))
            else:
                f6.findings.append(Finding(UNKNOWN, f"程序 O{p.get('number')}：整机仿真结论 {st}，没放行"))

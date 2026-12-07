"""问渠 WQ-LS 机壳 F 版的加工要求：上件、下件、合件三份 `part-requirements/1`（ADR-0164 第 13.2.2 节 B1a）。

照问渠仓库三份工艺规程的特性表逐条录入（`factory/digital/std/HSG-LS-{U,L,P}_process.yaml`，问渠 `tools/wqls/g5_process.py`
生成；上件 C1–C10、下件 C1–C10、合件 P1–P29），每条写出处。规则：
- 粗加工后由合件工序 70 再精加工的中间尺寸（上件 C4、C5，下件 C9）是工序尺寸，放进工序数据（B1b），不进零件要求；
- 没有单一要素的（螺纹孔清单、铸件质量、合箱要求、操纵件小孔）写 `scope: part` 并注特性号，不硬指面；
- 与 Eddie 12-04 对 A1 待定项的决定、或与模型对不上的，列成待定项（相关特性判 unknown），不在这里改；
- 距离尺寸（62、262、40.5、507.9、31.058）核对程序这一版不量，这里用模型几何算一遍，对不上的也列成待定项。

    FC=~/.freecad/squashfs-root
    PYTHONPATH=$FC/usr/lib $FC/usr/bin/python tools/partreq_media/build_housing_f.py <STEP 目录> [问渠提交号]

STEP 由问渠仓库 tools/wqls/cad/housing.py 生成（`WQ_OUT=<目录>`，得 housing_upper.step、housing_lower.step），不进本仓库；
合件 = 两件按装配位置（同一坐标，接合面 z = 0）在内存里拼成的复合体（不另存 STEP，见 partreq_model.load_assembly）。文件指纹写进输出。
坐标与问渠 spec.py 一致：原点在针板上表面、机针中心线上；X 向右（手轮），Y 向后，Z 向上；下件底面 A 在 z = −62。
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from freecad_addon.core.partreq_doc import ReqDoc

WQ = sys.argv[2] if len(sys.argv) > 2 else "42a09ee"
YAML = "问渠仓库 factory/digital/std/HSG-LS-{}_process.yaml（问渠 {}）特性 {}"


def src(part: str, cid: str, note: str = "") -> dict:
    return {"kind": "design_doc", "ref": YAML.format(part, WQ, cid) + (f"：{note}" if note else "")}


D5 = {"kind": "person", "ref": "Eddie 2026-12-04 定（G5 表外的要求，按建议；ADR-0164 第 13.1 节实现记录）"}
D5_CAST = {"kind": "person", "ref": "Eddie 2026-12-04 定（按建议）：铸造厂书面确认能做到"}
D3 = "Eddie 2026-12-04 定（按建议）：针杆孔是轴线要素，垂直度、位置度用 Ø 圆柱公差带"
G5_138 = "问渠仓库 docs/实施细则/第138轮_2026-11-10_真正设计一台平缝机WQ-LS.md，G5“精度要求”表"

EVERY = {"method": "bore_gauge", "sampling": {"kind": "all"}}
PLUG = {"method": "plug_gauge", "sampling": {"kind": "all"}}
CMM = {"method": "cmm", "sampling": {"kind": "sample", "n": 1, "per": 50}, "note": "另加首件三坐标全检（Eddie 12-04）"}
CMM_ALL = {"method": "cmm", "sampling": {"kind": "first_article"}}
ROUGH = {"method": "roughness_tester", "sampling": {"kind": "first_article"}}
THREAD = {"method": "thread_gauge", "sampling": {"kind": "all"}}
VISUAL = {"method": "visual", "sampling": {"kind": "all"}}


# ---------------------------------------------------------------- 按几何找面（代替人点选；模型一改，几何条件比面序号稳）

def _ax(v) -> str:
    return "xyz"[max(range(3), key=lambda i: abs(v[i]))]


def holes(faces, dia: float, axis: str, at: dict, inner: bool = True) -> list[int]:
    """直径 dia、轴线沿 axis、轴线过 at 给的坐标（如 {"y": 0, "z": 200}）、形心沿轴向坐标在 at["along"] 区间里的圆柱面"""
    out = []
    lo, hi = at.get("along", (-1e9, 1e9))
    for f in faces:
        if f["surface"] != "cylinder" or abs(2 * f["radius_mm"] - dia) > 0.01 or _ax(f["axis_dir"]) != axis:
            continue
        if bool(f.get("inner")) != inner:
            continue
        if any(abs(f["axis_point"]["xyz".index(k)] - v) > 0.05 for k, v in at.items() if k != "along"):
            continue
        if lo <= f["center"]["xyz".index(axis)] <= hi:
            out.append(f["index"])
    return out


def planes(faces, axis: str, value: float, sign: int, box: dict | None = None, min_area: float = 0.0) -> list[int]:
    i = "xyz".index(axis)
    out = []
    for f in faces:
        if f["surface"] != "plane" or abs(f["normal"][i] - sign) > 1e-6 or abs(f["point"][i] - value) > 0.01:
            continue
        if f["area_mm2"] < min_area:
            continue
        if box and any(not (lo <= f["center"]["xyz".index(k)] <= hi) for k, (lo, hi) in box.items()):
            continue
        out.append(f["index"])
    return out


def one(idx: list[int], what: str, n: int = 1) -> list[int]:
    if len(idx) != n:
        raise SystemExit(f"{what}：要找 {n} 个面，找到 {len(idx)} 个 {idx}（模型变了？）")
    return idx


def _camera(look, center):
    n = math.sqrt(sum(x * x for x in look))
    d = [x / n for x in look]
    return {"position": [round(center[i] - 2000 * d[i], 3) for i in range(3)], "direction": [round(x, 6) for x in d], "up": [0, 0, 1]}


# ---------------------------------------------------------------- 模型核对（距离尺寸：核对程序这一版不量）

def axis_of(faces, idx: int):
    f = faces[idx]
    return f["axis_point"], f["axis_dir"]


def dist_point_line(p, a, d):
    v = [p[i] - a[i] for i in range(3)]
    t = sum(v[i] * d[i] for i in range(3))
    return math.sqrt(max(sum(x * x for x in v) - t * t, 0.0))


def model_checks(rows: list[tuple]) -> list[tuple[str, str | None]]:
    """rows：(说明, 模型值, 公称, 公差半宽, 问渠特性号, 本文件的特性 id 或 None)。模型值偏离公称超过公差的十分之一就报出来（模型是名义尺寸，应当正好等于公称）"""
    bad = []
    for what, got, nom, half, cid, link in rows:
        ok = abs(got - nom) <= max(0.1 * half, 1e-3)
        print(f"  模型核对 {cid} {what}：模型 {got:.4f}，公称 {nom}" + ("" if ok else "  ← 对不上"))
        if not ok:
            bad.append((f"{cid} {what}：模型量出 {got:.3f}，特性表公称 {nom}（公差 ±{half}）", link))
    return bad


# ---------------------------------------------------------------- 上件

def upper(step: str) -> ReqDoc:
    from freecad_addon.fc import partreq_model as M

    shape = M.load_step(step)
    F = M.read_faces(shape)
    d = ReqDoc.new("WQ-LS 机壳上件 HSG-LS-U（机头、机臂、立柱，F 版）", F, M.sha256_file(step),
                   f"问渠仓库 tools/wqls/cad/housing.py（问渠 {WQ}，外观 B，G8.0 F 版上轴三孔；上下分件，HT250 砂型铸件）")
    joint = one(planes(F, "z", 0.0, -1, {"x": (290, 410)}), "接合面 C", 3)
    d.add_feature("接合面 C（z = 0，立柱脚，与下件贴合）", "plane", joint, fid="joint")
    d.add_feature("针杆导套下段 Ø12", "hole", one(holes(F, 12, "z", {"x": 0, "y": 0, "along": (45, 80)}), "针杆下孔"), fid="needle_lo")
    d.add_feature("针杆导套上段 Ø10（卷制轴套）", "hole", one(holes(F, 10, "z", {"x": 0, "y": 0, "along": (160, 195)}), "针杆上孔"),
                  fid="needle_up")
    d.add_feature("压脚杆导套孔（上、下）", "hole", one(holes(F, 12, "z", {"x": -16, "y": 6}), "压脚杆孔", 2), fid="presser")
    d.add_feature("工艺孔 2 × Ø9（立柱脚）", "pattern", one(holes(F, 9, "z", {"along": (0, 13)}), "工艺孔", 2), fid="proc")
    d.add_datum("C", ["joint"])
    d.add_datum("N", ["needle_lo", "needle_up"])
    C = d.add_datum_system(["C"])
    N = d.add_datum_system(["N"])
    c = {}
    c["jflat"] = d.add_characteristic("geometric", ["joint"], src("U", "C1", "平面度 0.02"), symbol="flatness", tolerance_mm=0.02,
                                      modifiers=["CZ"], inspection=CMM)
    c["jra"] = d.add_characteristic("roughness", ["joint"], src("U", "C1", "Ra 1.6"), ra_um=1.6, inspection=ROUGH)
    c["n12"] = d.add_characteristic("fit", ["needle_lo"], src("U", "C2", "下 Ø12 H7（+0.018/0）"), nominal_mm=12, fit="H7",
                                    size_kind="diameter", inspection=PLUG)
    c["n10"] = d.add_characteristic("fit", ["needle_up"], src("U", "C2", "上 Ø10 H7（+0.015/0，G8.0 卷制轴套）"), nominal_mm=10,
                                    fit="H7", size_kind="diameter", inspection=PLUG)
    c["nra"] = d.add_characteristic("roughness", ["needle_lo", "needle_up"], src("U", "C2", "Ra 1.6"), ra_um=1.6, inspection=ROUGH)
    c["nperp"] = d.add_characteristic("geometric", ["needle_lo", "needle_up"], {"kind": "design_doc", "ref": YAML.format("U", WQ, "C3") + "；Ø 公差带：" + D3},
                                      symbol="perpendicularity", tolerance_mm=0.02, per_length_mm=100, zone="diameter",
                                      datum_system=C, inspection=CMM)
    c["proc"] = d.add_characteristic("fit", ["proc"], src("U", "C6", "2 × Ø9 H7，粗加工定位用；合件工序 70 配铰成 1:50 锥销孔"),
                                     nominal_mm=9, fit="H7", size_kind="diameter", inspection=PLUG)
    c["thr"] = d.add_characteristic("note", [], src("U", "C7"), text="4 × M10-6H 螺纹深 18、底孔深 22（接合面）", scope="part",
                                    inspection=THREAD)
    c["cast"] = d.add_characteristic("note", [], src("U", "C8"), scope="part", inspection=VISUAL,
                                     text="HT250 硬度 190–240 HBW；首件 X 光查电机座、立柱脚、针杆导套座无缩松；首件三坐标测分油块平台处铸出顶面 ≥ 251.5")
    c["p12"] = d.add_characteristic("fit", ["presser"], src("U", "C9", "2 × Ø12 H7，轴线 x −16、y 6（G4.7）"), nominal_mm=12,
                                    fit="H7", size_kind="diameter", inspection=PLUG)
    c["pra"] = d.add_characteristic("roughness", ["presser"], src("U", "C9", "Ra 1.6"), ra_um=1.6, inspection=ROUGH)
    c["ppar"] = d.add_characteristic("geometric", ["presser"], src("U", "C10", "0.03/100，同一次装夹由机床保证"),
                                     symbol="parallelism", tolerance_mm=0.03, per_length_mm=100, zone="diameter", datum_system=N,
                                     inspection=CMM)
    c["gen"] = d.add_characteristic("general_tolerance", [], D5, standard="ISO 2768-mK（GB/T 1804-m、GB/T 1184-K）", scope="part")
    c["dctg"] = d.add_characteristic("casting_tolerance", [], D5_CAST, dctg="10", scope="part")
    d.add_question("接合面 C：问渠上件特性表 C1 写平面度 0.02、Ra 1.6；Eddie 12-04 按 A1 的建议定的是平面度 0.05、Ra 3.2（当时 A1 只看了"
                   "第 138 轮 G5 表，没看问渠工艺规程）。按问渠工艺规程录入，请确认以它为准。", "Eddie", [c["jflat"], c["jra"]],
                   [YAML.format("U", WQ, "C1"), D5["ref"]])
    d.add_question("针杆导套孔：Eddie 12-04（A1 待定项 Q2）定的是“上下两段同按 Ø12 H7、按公共轴线评价”，问渠 G8.0（11-16）已把上段改成"
                   "Ø10 H7 卷制轴套。按问渠现在的设计录入（下 Ø12 H7、上 Ø10 H7，仍按公共轴线 N 评价），请确认。", "Eddie",
                   [c["n12"], c["n10"]], [YAML.format("U", WQ, "C2"), "Eddie 2026-12-04 A1 待定项 Q2"])
    bb = shape.BoundBox
    ctr = (bb.Center.x, bb.Center.y, bb.Center.z)
    d.add_view("接合面 C 与工艺孔", [c["jflat"], c["jra"], c["proc"], c["thr"]], _camera((0.35, 1.0, 0.6), ctr))
    d.add_view("针杆孔与压脚杆孔", [c["n12"], c["n10"], c["nra"], c["nperp"], c["p12"], c["pra"], c["ppar"]],
               _camera((0.25, 1.0, -0.25), ctr))
    d.add_view("全部", list(c.values()), _camera((0.35, 1.0, -0.45), ctr))
    return d


# ---------------------------------------------------------------- 下件

def lower(step: str) -> tuple[ReqDoc, list[str]]:
    from freecad_addon.fc import partreq_model as M

    shape = M.load_step(step)
    F = M.read_faces(shape)
    d = ReqDoc.new("WQ-LS 机壳下件 HSG-LS-L（机座，F 版）", F, M.sha256_file(step),
                   f"问渠仓库 tools/wqls/cad/housing.py（问渠 {WQ}，外观 B；上下分件，HT250 砂型铸件）")
    d.add_feature("底面 A（z = −62）", "plane", one(planes(F, "z", -62.0, -1), "底面 A"), fid="bottom")
    d.add_feature("机座顶面（接合面，z = 0）", "plane", one(planes(F, "z", 0.0, 1), "顶面"), fid="top")
    d.add_feature("针板座（z = −2.5）", "plane", one(planes(F, "z", -2.5, 1), "针板座"), fid="nps")
    d.add_feature("滑板座（z = −1.5）", "plane", one(planes(F, "z", -1.5, 1), "滑板座"), fid="slide")
    proc = one(holes(F, 10, "z", {"along": (-62, -50)}), "底边法兰工艺孔", 2)
    d.add_feature("工艺孔 2 × Ø10（底边法兰，对角）", "pattern", proc, fid="proc")
    d.add_feature("铰链销孔 2 × Ø8.2", "pattern", one(holes(F, 8.2, "x", {"y": 123, "z": -33}), "铰链销孔", 2), fid="hinge")
    d.add_datum("A", ["bottom"])
    A = d.add_datum_system(["A"])
    c = {}
    c["aflat"] = d.add_characteristic("geometric", ["bottom"], src("L", "C1", "平面度 0.05"), symbol="flatness", tolerance_mm=0.05,
                                      inspection=CMM)
    c["ara"] = d.add_characteristic("roughness", ["bottom"], src("L", "C1", "Ra 3.2"), ra_um=3.2, inspection=ROUGH)
    c["tflat"] = d.add_characteristic("geometric", ["top"], src("L", "C2", "平面度 0.02"), symbol="flatness", tolerance_mm=0.02,
                                      inspection=CMM)
    c["tpar"] = d.add_characteristic("geometric", ["top"], src("L", "C2", "对 A 平行度 0.03"), symbol="parallelism",
                                     tolerance_mm=0.03, datum_system=A, inspection=CMM)
    c["tra"] = d.add_characteristic("roughness", ["top"], src("L", "C2", "Ra 1.6"), ra_um=1.6, inspection=ROUGH)
    c["h62"] = d.add_characteristic("size", ["bottom", "top"], src("L", "C3", "62 ± 0.05"), nominal_mm=62, upper_mm=0.05,
                                    lower_mm=-0.05, size_kind="distance", inspection={"method": "height_gauge", "sampling": {"kind": "all"}})
    c["nps"] = d.add_characteristic("size", ["top", "nps"], src("L", "C4", "深 2.5 ± 0.03"), nominal_mm=2.5, upper_mm=0.03,
                                    lower_mm=-0.03, size_kind="distance", inspection={"method": "height_gauge", "sampling": {"kind": "all"}})
    c["npsf"] = d.add_characteristic("geometric", ["nps"], src("L", "C4", "平面度 0.03"), symbol="flatness", tolerance_mm=0.03,
                                     inspection=CMM)
    c["npsp"] = d.add_characteristic("geometric", ["nps"], src("L", "C4", "对 A 平行度 0.03"), symbol="parallelism",
                                     tolerance_mm=0.03, datum_system=A, inspection=CMM)
    c["sl"] = d.add_characteristic("size", ["top", "slide"], src("L", "C5", "深 1.5 ± 0.05"), nominal_mm=1.5, upper_mm=0.05,
                                   lower_mm=-0.05, size_kind="distance", inspection={"method": "height_gauge", "sampling": {"kind": "all"}})
    c["proc"] = d.add_characteristic("fit", ["proc"], src("L", "C6", "2 × Ø10 H7"), nominal_mm=10, fit="H7", size_kind="diameter",
                                     inspection=PLUG)
    c["pdist"] = d.add_characteristic("size", ["proc"], src("L", "C6", "中心距 507.9 ± 0.02，合件精加工（工序 70）和检测的基准"),
                                      nominal_mm=507.9, upper_mm=0.02, lower_mm=-0.02, size_kind="distance", inspection=CMM)
    c["bolt"] = d.add_characteristic("note", [], src("L", "C7"), text="4 × Ø11 螺钉过孔，背面锪平 Ø18 深 1.5", scope="part",
                                     inspection={"method": "caliper", "sampling": {"kind": "first_article"}})
    c["m3"] = d.add_characteristic("note", [], src("L", "C8", "4 × M3-6H（针板）"), text="4 × M3-6H（针板）", scope="part",
                                   inspection=THREAD)
    c["hinge"] = d.add_characteristic("fit", ["hinge"], src("L", "C8", "2 × Ø8.2 H11 铰链销孔"), nominal_mm=8.2, fit="H11",
                                      size_kind="diameter", inspection=PLUG)
    c["cast"] = d.add_characteristic("note", [], src("L", "C10"), scope="part", inspection=VISUAL,
                                     text="HT250 硬度 190–240 HBW；首件 X 光查立柱脚凸台、轴承座、旋梭轴座无缩松")
    c["gen"] = d.add_characteristic("general_tolerance", [], D5, standard="ISO 2768-mK（GB/T 1804-m、GB/T 1184-K）", scope="part")
    c["dctg"] = d.add_characteristic("casting_tolerance", [], D5_CAST, dctg="10", scope="part")
    # 距离尺寸用模型几何核对
    zb, zt = F[planes(F, "z", -62.0, -1)[0]]["point"][2], F[planes(F, "z", 0.0, 1)[0]]["point"][2]
    p1, p2 = (F[i]["axis_point"] for i in proc)
    bad = model_checks([("机座高度 A—顶面", zt - zb, 62, 0.05, "L-C3", c["h62"]),
                        ("针板座深", zt - F[planes(F, "z", -2.5, 1)[0]]["point"][2], 2.5, 0.03, "L-C4", c["nps"]),
                        ("滑板座深", zt - F[planes(F, "z", -1.5, 1)[0]]["point"][2], 1.5, 0.05, "L-C5", c["sl"]),
                        ("工艺孔中心距（问渠 g5_drawings / g5_process 按坐标 (−94.4, −30)、(401.4, 80) 算出 507.856 后取一位小数写成 507.9；合件夹具涨销距写 507.9 ± 0.005）", math.hypot(p1[0] - p2[0], p1[1] - p2[1]), 507.9, 0.02, "L-C6", c["pdist"])])
    bb = shape.BoundBox
    ctr = (bb.Center.x, bb.Center.y, bb.Center.z)
    d.add_view("底面 A 与工艺孔", [c["aflat"], c["ara"], c["proc"], c["pdist"], c["h62"]], _camera((0.3, 0.8, 0.6), ctr))
    d.add_view("顶面、针板座、滑板座", [c["tflat"], c["tpar"], c["tra"], c["nps"], c["npsf"], c["npsp"], c["sl"]],
               _camera((0.3, 0.8, -0.6), ctr))
    d.add_view("全部", list(c.values()), _camera((0.3, 0.8, -0.6), ctr))
    return d, bad


# ---------------------------------------------------------------- 合件

def pair(upper_step: str, lower_step: str) -> tuple[ReqDoc, list]:
    from freecad_addon.fc import partreq_model as M

    shape, sha = M.load_assembly([upper_step, lower_step])
    F = M.read_faces(shape)
    d = ReqDoc.new("WQ-LS 机壳合件 HSG-LS-P（上件 + 下件，配对；F 版）", F, sha,
                   f"问渠仓库 tools/wqls/cad/housing.py（问渠 {WQ}）的上件、下件按装配位置在内存里拼成的复合体（接合面 z = 0，"
                   "面序号先上件后下件；指纹见 freecad_addon/fc/partreq_model.load_assembly）")
    ZU, ZH = 200.0, -21.5
    yD, zD = 27.79, -35.36
    feat = {
        "bottom": ("下件底面 A（z = −62）", "plane", one(planes(F, "z", -62.0, -1), "底面 A")),
        "proc": ("下件工艺孔 2 × Ø10 H7（底边法兰）", "pattern", one(holes(F, 10, "z", {"along": (-62, -50)}), "工艺孔", 2)),
        "b40": ("前轴承孔 Ø40（6203）", "hole", one(holes(F, 40, "x", {"y": 0, "z": ZU}), "前轴承孔")),
        "b35": ("中间轴套孔 Ø35（含油轴套）", "hole", one(holes(F, 35, "x", {"y": 0, "z": ZU}), "中间轴套孔")),
        "b32": ("后轴承孔 Ø32（6201）", "hole", one(holes(F, 32, "x", {"y": 0, "z": ZU}), "后轴承孔")),
        "needle_lo": ("针杆导套下段 Ø12", "hole", one(holes(F, 12, "z", {"x": 0, "y": 0, "along": (45, 80)}), "针杆下孔")),
        "needle_up": ("针杆导套上段 Ø10", "hole", one(holes(F, 10, "z", {"x": 0, "y": 0, "along": (160, 195)}), "针杆上孔")),
        "hook": ("旋梭轴孔 Ø14（z −21.5）", "hole", one(holes(F, 14, "x", {"y": 0, "z": ZH}), "旋梭轴孔")),
        "low": ("下轴两孔 2 × Ø32（6201）", "hole", one(holes(F, 32, "x", {"y": yD, "z": zD}), "下轴孔", 2)),
        "spigot": ("电机止口 Ø52", "boss", one(holes(F, 52, "x", {"y": 0, "z": ZU, "along": (396, 410)}, inner=False), "电机止口")),
        "flange": ("电机座端面（x = 408）", "plane", one(planes(F, "x", 408.0, 1), "电机座端面")),
        "panel": ("面板口法兰端面（x = −62）", "plane", one(planes(F, "x", -62.0, -1), "面板口端面", 2)),
        "shaft20": ("轴过孔 Ø20（电机座）", "hole", one(holes(F, 20, "x", {"y": 0, "z": ZU}), "轴过孔")),
        "feed": ("送布摆轴两孔 2 × Ø14（y 76、z −40）", "hole", one(holes(F, 14, "x", {"y": 76, "z": -40, "along": (0, 320)}), "送布摆轴孔", 2)),
        "lift_f": ("抬牙摆轴前孔 Ø16", "hole", one(holes(F, 16, "x", {"y": -45, "z": -28}), "抬牙前孔")),
        "lift_r": ("抬牙摆轴后孔 Ø14", "hole", one(holes(F, 14, "x", {"y": -45, "z": -28}), "抬牙后孔")),
        "reg": ("调节器轴孔 Ø10（y 0、z −50）", "hole", one(holes(F, 10, "x", {"y": 0, "z": -50, "along": (290, 320)}), "调节器轴孔")),
    }
    for fid, (name, kind, idx) in feat.items():
        d.add_feature(name, kind, idx, fid=fid)
    d.add_datum("A", ["bottom"])
    d.add_datum("B", ["b40", "b32"])
    d.add_datum("D", ["low"])
    d.add_datum("E", ["hook"])
    d.add_datum("F", ["feed"])
    d.add_datum("L", ["lift_f", "lift_r"])
    _, B, D, E = (d.add_datum_system([x]) for x in "ABDE")
    c = {}
    pos = {"method": "cmm", "sampling": {"kind": "sample", "n": 1, "per": 50}, "note": "另加首件三坐标全检（Eddie 12-04）"}
    c["P1"] = d.add_characteristic("geometric", ["needle_lo", "needle_up"], src("P", "P1", "Ø0.05，针杆轴线与旋梭轴线垂直相交"), symbol="position",
                                   tolerance_mm=0.05, zone="diameter", datum_system=E, inspection=pos,
                                   basic={"point_mm": [0, 0, ZH], "direction": [0, 0, 1],
                                          "note": "针杆轴线竖直，与旋梭轴孔轴线 E 垂直相交（偏距 0）"})
    c["P2"] = d.add_characteristic("geometric", ["needle_lo", "needle_up"], src("P", "P2", "Ø0.05，针杆轴线与 B 垂直相交，x = 0"), symbol="position",
                                   tolerance_mm=0.05, zone="diameter", datum_system=B, inspection=pos,
                                   basic={"point_mm": [0, 0, ZU], "direction": [0, 0, 1],
                                          "note": "针杆轴线竖直，在 x = 0 与上轴公共轴线 B 垂直相交"})
    c["P3"] = d.add_characteristic("fit", ["b40"], src("P", "P3"), nominal_mm=40, fit="H7", size_kind="diameter", inspection=EVERY)
    c["P3m"] = d.add_characteristic("fit", ["b35"], src("P", "P3m"), nominal_mm=35, fit="H7", size_kind="diameter", inspection=EVERY)
    c["P4"] = d.add_characteristic("fit", ["b32"], src("P", "P4"), nominal_mm=32, fit="H7", size_kind="diameter", inspection=EVERY)
    c["Pra_b"] = d.add_characteristic("roughness", ["b40", "b35", "b32"], src("P", "P3、P3m、P4", "Ra 1.6"), ra_um=1.6, inspection=ROUGH)
    c["P5"] = d.add_characteristic("geometric", ["b40", "b32"], src("P", "P5", "Ø0.02（公共轴线 B）"), symbol="coaxiality", tolerance_mm=0.02,
                                   zone="diameter", datum_system=B, inspection=pos)
    c["P5m"] = d.add_characteristic("geometric", ["b35"], src("P", "P5m"), symbol="coaxiality", tolerance_mm=0.03, zone="diameter",
                                    datum_system=B, inspection=pos)
    c["P6"] = d.add_characteristic("size", ["bottom", "b40", "b32"], src("P", "P6", "262 ± 0.05"), nominal_mm=262, upper_mm=0.05,
                                   lower_mm=-0.05, size_kind="distance", inspection=pos)
    c["P7"] = d.add_characteristic("fit", ["low"], src("P", "P7"), nominal_mm=32, fit="H7", size_kind="diameter", inspection=EVERY)
    c["Pra_d"] = d.add_characteristic("roughness", ["low"], src("P", "P7", "Ra 1.6"), ra_um=1.6, inspection=ROUGH)
    c["P8"] = d.add_characteristic("geometric", ["low"], src("P", "P8", "Ø0.02（公共轴线 D）"), symbol="coaxiality", tolerance_mm=0.02,
                                   zone="diameter", datum_system=D, inspection=pos)
    c["P9"] = d.add_characteristic("fit", ["hook"], src("P", "P9", "压两个铜套"), nominal_mm=14, fit="H7", size_kind="diameter",
                                   inspection=EVERY)
    c["Pra_e"] = d.add_characteristic("roughness", ["hook"], src("P", "P9", "Ra 1.6"), ra_um=1.6, inspection=ROUGH)
    c["P10"] = d.add_characteristic("size", ["bottom", "hook"], src("P", "P10", "40.5 ± 0.05"), nominal_mm=40.5, upper_mm=0.05,
                                    lower_mm=-0.05, size_kind="distance", inspection=pos)
    c["P11"] = d.add_characteristic("size", ["hook", "low"], src("P", "P11", "齿轮中心距 31.058 ± 0.015"), nominal_mm=31.058,
                                    upper_mm=0.015, lower_mm=-0.015, size_kind="distance", inspection=pos)
    c["P12"] = d.add_characteristic("geometric", ["hook"], src("P", "P12", "0.012/100（斜齿轮 6 级的轴线平行度）"),
                                    symbol="parallelism", tolerance_mm=0.012, per_length_mm=100, zone="diameter", datum_system=D,
                                    inspection=pos)
    c["P13"] = d.add_characteristic("geometric", ["b40", "b32"], src("P", "P13", "0.03/300（同步带两轮对齐）"), symbol="parallelism",
                                    tolerance_mm=0.03, per_length_mm=300, zone="diameter", datum_system=D, inspection=pos)
    c["P14"] = d.add_characteristic("fit", ["spigot"], src("P", "P14"), nominal_mm=52, fit="h7", size_kind="diameter",
                                    inspection={"method": "micrometer", "sampling": {"kind": "all"}})
    c["Pra_s"] = d.add_characteristic("roughness", ["spigot"], src("P", "P14", "Ra 1.6"), ra_um=1.6, inspection=ROUGH)
    c["P15"] = d.add_characteristic("geometric", ["spigot"], src("P", "P15"), symbol="coaxiality", tolerance_mm=0.03, zone="diameter",
                                    datum_system=B, inspection=pos)
    c["P16"] = d.add_characteristic("geometric", ["flange"], src("P", "P16"), symbol="perpendicularity", tolerance_mm=0.02,
                                    datum_system=B, inspection=pos)
    c["Pra_f"] = d.add_characteristic("roughness", ["flange"], D5, ra_um=3.2, inspection=ROUGH)
    c["P17"] = d.add_characteristic("note", [], src("P", "P17"), scope="part",
                                    text="合箱找正：针杆轴线对针板座 Ø0.1——找正检棒插进针板孔基准检具的 Ø12 H6 衬套（合件工序 60）",
                                    inspection={"method": "other", "sampling": {"kind": "all"}, "note": "找正检棒 + 针板孔基准检具"})
    c["P18"] = d.add_characteristic("note", [], src("P", "P18"), scope="part", inspection={"method": "other", "sampling": {"kind": "all"}},
                                    text="接合面 0.02 塞尺塞不进；4 × M10（10.9 级）45 N·m 对角两次拧紧；2 × 锥销 10 × 40（GB/T 117，1:50）"
                                         "红丹接触 ≥ 75 %、露出 3–4 mm")
    c["P19"] = d.add_characteristic("note", [], src("P", "P19"), scope="part", inspection=VISUAL,
                                    text="上、下件在立柱脚打同一配对编号，此后不得与别的件互换")
    c["P20"] = d.add_characteristic("note", [], src("P", "P20"), scope="part", inspection=THREAD,
                                    text="电机座 4 × M5-6H ↧9（PCD 40）；面板口 4 × M4-6H、前窗口 6 × M4-6H、顶盖 4 × M4-6H")
    c["P21a"] = d.add_characteristic("fit", ["shaft20"], src("P", "P21", "轴过孔 Ø20 H11"), nominal_mm=20, fit="H11",
                                     size_kind="diameter", inspection=PLUG)
    c["P21b"] = d.add_characteristic("geometric", ["panel"], src("P", "P21", "面板口端面平面度 0.1；两块面按一个组合公差带（Eddie 12-04 Q4）"),
                                     symbol="flatness", tolerance_mm=0.1, modifiers=["CZ"], inspection=pos)
    c["P21c"] = d.add_characteristic("roughness", ["panel"], src("P", "P21", "Ra 3.2"), ra_um=3.2, inspection=ROUGH)
    c["P22"] = d.add_characteristic("fit", ["feed"], src("P", "P22", "压含油轴套 Ø10 × Ø14"), nominal_mm=14, fit="H7",
                                    size_kind="diameter", inspection=PLUG)
    c["P23"] = d.add_characteristic("geometric", ["feed"], src("P", "P23", "Ø0.04（公共轴线 F）"), symbol="coaxiality",
                                    tolerance_mm=0.04, zone="diameter", datum_system=d.add_datum_system(["F"]), inspection=pos)
    c["P24a"] = d.add_characteristic("fit", ["lift_f"], src("P", "P24", "前 Ø16 H7"), nominal_mm=16, fit="H7", size_kind="diameter",
                                     inspection=PLUG)
    c["P24b"] = d.add_characteristic("fit", ["lift_r"], src("P", "P24", "后 Ø14 H7"), nominal_mm=14, fit="H7", size_kind="diameter",
                                     inspection=PLUG)
    c["P25"] = d.add_characteristic("geometric", ["lift_f", "lift_r"], src("P", "P25", "Ø0.03（公共轴线 L）"), symbol="coaxiality",
                                    tolerance_mm=0.03, zone="diameter", datum_system=d.add_datum_system(["L"]), inspection=pos)
    c["P26"] = d.add_characteristic("fit", ["reg"], src("P", "P26"), nominal_mm=10, fit="H7", size_kind="diameter", inspection=PLUG)
    c["Pra_x"] = d.add_characteristic("roughness", ["feed", "lift_f", "lift_r", "reg"], src("P", "P22、P24、P26", "Ra 1.6"), ra_um=1.6,
                                      inspection=ROUGH)
    c["P27a"] = d.add_characteristic("geometric", ["feed"], src("P", "P27", "F 对下轴公共轴线 D 的平行度 0.05/100"),
                                     symbol="parallelism", tolerance_mm=0.05, per_length_mm=100, zone="diameter", datum_system=D,
                                     inspection=pos)
    c["P27b"] = d.add_characteristic("geometric", ["lift_f", "lift_r"], src("P", "P27", "L 对下轴公共轴线 D 的平行度 0.05/100"),
                                     symbol="parallelism", tolerance_mm=0.05, per_length_mm=100, zone="diameter", datum_system=D,
                                     inspection=pos)
    c["P27c"] = d.add_characteristic("note", [], src("P", "P27", "送布摆轴、抬牙摆轴、调节器轴的位置对旋梭轴孔 ± 0.1（y、z）"),
                                     scope="part", inspection=CMM_ALL,
                                     text="送布摆轴 F、抬牙摆轴 L、调节器轴孔的位置：对旋梭轴孔轴线 E 在 y、z 两向各 ± 0.1")
    c["P28"] = d.add_characteristic("note", [], src("P", "P28"), scope="part", inspection={"method": "plug_gauge", "sampling": {"kind": "first_article"}},
                                    text="压脚与操纵件的轴孔、销孔（G4.7）：夹线柱 Ø5 H7；针距旋钮、倒缝扳手、手抬扳手轴孔 Ø8 H7；"
                                         "松线轴、C1、C2、松线拨杆 Ø6 H7；位置 ± 0.1")
    c["P29"] = d.add_characteristic("note", [], src("P", "P29"), scope="part", inspection=THREAD,
                                    text="调压螺钉孔 M18 × 1.5-6H 螺纹深 15（机头顶，压脚杆轴线上）")
    d.add_question("面板口法兰端面粗糙度：问渠合件特性表 P21 写 Ra 3.2，Eddie 12-04 按 A1 的建议定的是 Ra 6.3。按问渠工艺规程录入，请确认。",
                   "Eddie", [c["P21c"]], [YAML.format("P", WQ, "P21"), D5["ref"]])
    d.add_question("电机法兰端面粗糙度：问渠合件特性表 P16 只写垂直度、没写粗糙度；按 Eddie 12-04 定的 Ra 3.2 录入（出处写 Eddie 12-04）。"
                   "请问渠仓库在特性表 P16 补上，两边一致。", "问渠仓库（补特性表）", [], [YAML.format("P", WQ, "P16"), D5["ref"]])
    d.add_question("前盖板（前窗口）法兰面平面度 0.1（第 138 轮 G5 表“盖板法兰面”）：问渠合件特性表里没有这一条，模型前窗口外侧也还没有"
                   "加工平面（前窗口四周 y ≈ −48 处没有朝 −y 的平面）；合件工序 80 在 B 270° 攻前窗口 6 × M4。请问渠仓库定：要不要这条要求；要的话在"
                   "housing.py 做出加工平面、特性表加一条。", "问渠仓库（改模型、补特性表）", [], [G5_138])
    d.add_question("毛坯余量（RMAG）等级跟铸造厂签（Eddie 12-04 定）；B1c 做工序余量链时核对每道工序余量够不够。", "铸造厂", [], [D5["ref"]])
    # 距离尺寸、理论位置用模型几何核对
    a0 = F[feat["bottom"][2][0]]["point"][2]
    pb, db = axis_of(F, feat["b40"][2][0])
    ph, _ = axis_of(F, feat["hook"][2][0])
    pd, dd = axis_of(F, feat["low"][2][0])
    pn, _ = axis_of(F, feat["needle_lo"][2][0])
    p1, p2 = (F[i]["axis_point"] for i in feat["proc"][2])
    bad = model_checks([("上轴中心高 B—A", pb[2] - a0, 262, 0.05, "P6", c["P6"]),
                        ("旋梭轴孔中心高 E—A", ph[2] - a0, 40.5, 0.05, "P10", c["P10"]),
                        ("齿轮中心距 E—D", dist_point_line(ph, pd, dd), 31.058, 0.015, "P11", c["P11"]),
                        ("针杆轴线到 B 的偏距（理论 0）", dist_point_line([pn[0], pn[1], pb[2]], pb, db), 0.0, 0.025, "P2", c["P2"]),
                        ("针杆轴线到 E 的偏距（理论 0）", dist_point_line([pn[0], pn[1], ph[2]], ph, [1, 0, 0]), 0.0, 0.025, "P1", c["P1"]),
                        ("下件工艺孔中心距（同下件文件待定项；合件精加工、检测都以这两孔为基准）", math.hypot(p1[0] - p2[0], p1[1] - p2[1]), 507.9, 0.02, "L-C6", None)])
    bb = shape.BoundBox
    ctr = (bb.Center.x, bb.Center.y, bb.Center.z)
    d.add_view("上轴孔系与基准 B", [c[k] for k in ("P3", "P3m", "P4", "Pra_b", "P5", "P5m", "P6", "P13")], _camera((0.35, 1.0, -0.45), ctr))
    d.add_view("针杆、旋梭与下轴", [c[k] for k in ("P1", "P2", "P7", "Pra_d", "P8", "P9", "Pra_e", "P10", "P11", "P12")],
               _camera((0.25, 1.0, -0.25), ctr))
    d.add_view("电机座与面板口", [c[k] for k in ("P14", "Pra_s", "P15", "P16", "Pra_f", "P21a", "P21b", "P21c")], _camera((-0.9, 0.6, -0.35), ctr))
    d.add_view("送布、抬牙、调节器", [c[k] for k in ("P22", "P23", "P24a", "P24b", "P25", "P26", "Pra_x", "P27a", "P27b", "P27c")],
               _camera((0.3, 0.8, 0.5), ctr))
    d.add_view("合箱与整件", [c[k] for k in ("P17", "P18", "P19", "P20", "P28", "P29")], _camera((0.35, 1.0, -0.45), ctr))
    d.add_view("全部", list(c.values()), _camera((0.35, 1.0, -0.45), ctr))
    return d, bad


def _report(name: str, doc: ReqDoc, out: Path, record: dict) -> None:
    errs = doc.save(out)
    _, rep = doc.check()
    record[out.name] = {"model_sha256": doc.sha256, "status": rep.status if rep else None,
                        "by_characteristic": dict(sorted(rep.by_characteristic.items(), key=lambda kv: int(kv[0][1:]))) if rep else {}}
    print(f"{name} → {out.relative_to(ROOT)}：schema 错误 {errs}，核对 {rep.status if rep else None}")
    if rep:
        st: dict[str, int] = {}
        for v in rep.by_characteristic.values():
            st[v] = st.get(v, 0) + 1
        print("   按条：", st)
        for r in rep.results:
            for f in r.findings:
                if f.status != "pass":
                    print(f"   [{f.status}] {r.check}: {f.message}")


if __name__ == "__main__":
    import FreeCAD  # noqa: F401

    stepdir = Path(sys.argv[1])
    out = ROOT / "examples" / "partreq"
    u = upper(str(stepdir / "housing_upper.step"))
    lo, bad_l = lower(str(stepdir / "housing_lower.step"))
    p, bad_p = pair(str(stepdir / "housing_upper.step"), str(stepdir / "housing_lower.step"))
    for doc, bad in ((lo, bad_l), (p, bad_p)):
        for b, link in bad:
            doc.add_question("模型与特性表对不上：" + b + "。请问渠仓库核对模型或特性表。", "问渠仓库", [link] if link else [], [])
    rec: dict = {"note": "带模型（问渠 STEP）核对的结果：指面、孔径都核过；STEP 不进仓库，测试拿这份对照", "wenquest": WQ}
    _report("上件", u, out / "wqls_hsg_u.json", rec)
    _report("下件", lo, out / "wqls_hsg_l.json", rec)
    _report("合件", p, out / "wqls_hsg_p.json", rec)
    (out / "wqls_hsg_check.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

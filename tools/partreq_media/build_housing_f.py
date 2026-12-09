"""问渠 WQ-LS 机壳 F 版的加工要求：上件、下件、合件三份 `part-requirements/1`（ADR-0164 第 13.2.2 节 B1a）。

照问渠仓库三份工艺规程的特性表逐条录入（`factory/digital/std/HSG-LS-{U,L,P}_process.yaml`，问渠 `tools/wqls/g5_process.py`
生成；上件 C1–C10、下件 C1–C10、合件 P1–P29），每条写出处。规则：
- 按尺寸判、不按特性号整条判：后面还要再加工的中间尺寸（上件 C4、C5 的粗镗，C6 的 Ø9 H7 工艺孔——合件工序 70 配铰成锥销孔；
  下件 C9 的粗镗）是工序尺寸，放进工序数据（B1b）；C9 里以后不再加工的左端壁 2 × Ø20 过孔照录；
- 检验方法与频次照问渠规程最终检验工序（insp()），读问渠的 yaml，不手抄；
- 没有单一要素的（螺纹孔清单、铸件质量、合箱要求、操纵件小孔）写 `scope: part` 并注特性号，不硬指面；
- 与 Eddie 12-04 对 A1 待定项的决定、或与模型对不上的，列成待定项（相关特性判 unknown），不在这里改；
- 距离尺寸（62、262、40.5、507.9、31.058）核对程序这一版不量，这里用模型几何算一遍，对不上的也列成待定项。

    FC=~/.freecad/squashfs-root
    PYTHONPATH=$FC/usr/lib $FC/usr/bin/python tools/partreq_media/build_housing_f.py <STEP 目录> <问渠仓库目录>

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

WQ = "?"                      # 问渠提交号，main 里按问渠仓库取
WQDIR: Path | None = None
YAML = "问渠仓库 factory/digital/std/HSG-LS-{}_process.yaml（问渠 {}）特性 {}"
FINAL_OP = {"U": 60, "L": 60, "P": 90}       # 三份规程的最终检验工序
_PLANS: dict = {}


def _plan(part: str) -> dict:
    if part not in _PLANS:
        import yaml

        _PLANS[part] = yaml.safe_load((WQDIR / f"factory/digital/std/HSG-LS-{part}_process.yaml").read_text(encoding="utf-8"))
    return _PLANS[part]


def spec(part: str, cid: str) -> str:
    """问渠特性表原文（录说明文字用原文，不删节）"""
    return next(c["spec"] for c in _plan(part)["characteristics"] if c["id"] == cid)


def _method(gauge: str) -> str:
    for key, m in (("三坐标", "cmm"), ("螺纹塞规", "thread_gauge"), ("粗糙度", "roughness_tester"), ("内径千分表", "bore_gauge"),
                   ("气动", "bore_gauge"), ("千分尺", "micrometer"), ("塞规", "plug_gauge"), ("游标卡尺", "caliper")):
        if key in gauge:
            return m
    return "other"


def insp(part: str, cid: str) -> dict:
    """检验方法与频次照问渠规程最终检验工序（上件、下件工序 60，合件工序 90）对这条特性写的；没写就报错，不猜"""
    d = _plan(part)
    op = next(o for o in d["operations"] if o["seq"] == FINAL_OP[part])
    it = next((i for i in op.get("inspect") or [] if i["char"] == cid), None)
    if it is None:
        raise SystemExit(f"问渠 HSG-LS-{part} 工序 {op['seq']} 没写 {cid} 怎么检")
    gauge = next((g["name"] for g in d["gauges"] if g["id"] == it["gauge"]), it["gauge"])
    freq = it["freq"]
    if freq == "每件":
        sampling = {"kind": "all"}
    elif freq.startswith("每 ") and freq.endswith(" 件"):
        sampling = {"kind": "sample", "n": 1, "per": int(freq[2:-2])}
    else:
        raise SystemExit(f"检验频次 {freq} 读不懂")
    return {"method": _method(gauge), "sampling": sampling,
            "note": f"问渠 HSG-LS-{part} 工序 {op['seq']} 检验（问渠 {WQ}）：{it['gauge']} {gauge}，{freq}（Eddie 2026-12-07 确认照问渠）"}


E7 = ("Eddie 2026-12-07 确认（按建议）：与 12-04 对 A1 的决定不一致处以问渠工艺规程为准——接合面（上件 C、下件顶面）平面度 0.02 / Ra 1.6、"
      "针杆上段 Ø10 H7、面板口端面 Ra 3.2、检验频次照问渠最终检验工序")


def src(part: str, cid: str, note: str = "") -> dict:
    return {"kind": "design_doc", "ref": YAML.format(part, WQ, cid) + (f"：{note}" if note else "")}


D5 = {"kind": "person", "ref": "Eddie 2026-12-04 定（G5 表外的要求，按建议；ADR-0164 第 13.1 节实现记录）"}
D5_CAST = {"kind": "person", "ref": "Eddie 2026-12-04 定（按建议）：铸造厂书面确认能做到"}
D3 = "Eddie 2026-12-04 定（按建议）：针杆孔是轴线要素，垂直度、位置度用 Ø 圆柱公差带"
G5_138 = "问渠仓库 docs/实施细则/第138轮_2026-11-10_真正设计一台平缝机WQ-LS.md，G5“精度要求”表"

# 粗糙度问渠规程没单列检验，照 Eddie 12-04：首件粗糙度仪
ROUGH = {"method": "roughness_tester", "sampling": {"kind": "first_article"}, "note": "Eddie 2026-12-04 定（问渠规程没单列粗糙度的检验）"}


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

CZ_JOINT = "接合面在模型上被过带孔、凸台分成 3 块面，按一个平面评（组合公差带 CZ）"
ZONE_Q = ("轴线平行度的公差带形状问渠没写（“0.03/100”“0.03/300”“0.05/100”只给了数）：Ø 圆柱带还是某个方向的两平行面，B1c 算误差占比"
          "要用。建议：两轴线在两个方向都要平行的（压脚杆对针杆、上轴对下轴、送布/抬牙摆轴对下轴）按 Ø 圆柱带；斜齿轮轴线平行度按齿轮标准"
          "（GB/T 18620.3 / ISO/TR 10064-3）分轴线平面内 f_Σδ 与垂直平面上 f_Σβ 两个值，后者是前者的一半，请问渠按此拆成两条。"
          "定之前按缺省（两平行面、方向未定）录入，判不了。")


def upper(step: str) -> ReqDoc:
    from freecad_addon.fc import partreq_model as M

    shape = M.load_step(step)
    F = M.read_faces(shape)
    d = ReqDoc.new("WQ-LS 机壳上件 HSG-LS-U（机头、机臂、立柱，F 版）", F, M.sha256_file(step),
                   f"问渠仓库 tools/wqls/cad/housing.py（问渠 {WQ}，外观 B，G8.0 F 版上轴三孔；上下分件，HT250 砂型铸件）")
    d.add_feature("接合面 C（z = 0，立柱脚，与下件贴合）", "plane", one(planes(F, "z", 0.0, -1, {"x": (290, 410)}), "接合面 C", 3),
                  fid="joint")
    d.add_feature("针杆导套下段 Ø12", "hole", one(holes(F, 12, "z", {"x": 0, "y": 0, "along": (45, 80)}), "针杆下孔"), fid="needle_lo")
    d.add_feature("针杆导套上段 Ø10（卷制轴套）", "hole", one(holes(F, 10, "z", {"x": 0, "y": 0, "along": (160, 195)}), "针杆上孔"),
                  fid="needle_up")
    d.add_feature("压脚杆导套孔（上、下）", "hole", one(holes(F, 12, "z", {"x": -16, "y": 6}), "压脚杆孔", 2), fid="presser")
    d.add_datum("C", ["joint"])
    d.add_datum("N", ["needle_lo", "needle_up"])
    C = d.add_datum_system(["C"])
    N = d.add_datum_system(["N"])
    c = {}
    c["jflat"] = d.add_characteristic("geometric", ["joint"], src("U", "C1", "平面度 0.02；" + CZ_JOINT + "。" + E7), symbol="flatness",
                                      tolerance_mm=0.02, modifiers=["CZ"], inspection=insp("U", "C1"))
    c["jra"] = d.add_characteristic("roughness", ["joint"], src("U", "C1", "Ra 1.6。" + E7), ra_um=1.6, inspection=ROUGH)
    c["n12"] = d.add_characteristic("fit", ["needle_lo"], src("U", "C2", "下 Ø12 H7（+0.018/0）"), nominal_mm=12, fit="H7",
                                    size_kind="diameter", inspection=insp("U", "C2"))
    c["n10"] = d.add_characteristic("fit", ["needle_up"], src("U", "C2", "上 Ø10 H7（+0.015/0，G8.0 卷制轴套）。" + E7), nominal_mm=10,
                                    fit="H7", size_kind="diameter", inspection=insp("U", "C2"))
    c["nra"] = d.add_characteristic("roughness", ["needle_lo", "needle_up"], src("U", "C2", "Ra 1.6"), ra_um=1.6, inspection=ROUGH)
    c["nperp"] = d.add_characteristic("geometric", ["needle_lo", "needle_up"],
                                      {"kind": "design_doc", "ref": YAML.format("U", WQ, "C3") + "：0.02/100；Ø 公差带：" + D3 +
                                       "；两段按一条轴线评（组合公差带 CZ）"},
                                      symbol="perpendicularity", tolerance_mm=0.02, per_length_mm=100, zone="diameter",
                                      modifiers=["CZ"], datum_system=C, inspection=insp("U", "C3"))
    c["thr"] = d.add_characteristic("note", [], src("U", "C7"), text="4 × M10-6H 螺纹深 18、底孔深 22（接合面）", scope="part",
                                    inspection=insp("U", "C7"))
    c["cast"] = d.add_characteristic("note", [], src("U", "C8"), scope="part", inspection=insp("U", "C8"),
                                     text=spec("U", "C8"))
    c["p12"] = d.add_characteristic("fit", ["presser"], src("U", "C9", "2 × Ø12 H7，轴线 x −16、y 6（G4.7）"), nominal_mm=12,
                                    fit="H7", size_kind="diameter", inspection=insp("U", "C9"))
    c["pra"] = d.add_characteristic("roughness", ["presser"], src("U", "C9", "Ra 1.6"), ra_um=1.6, inspection=ROUGH)
    c["ppar"] = d.add_characteristic("geometric", ["presser"], src("U", "C10", "0.03/100，同一次装夹由机床保证；两孔按一条轴线评（CZ）"),
                                     symbol="parallelism", tolerance_mm=0.03, per_length_mm=100, modifiers=["CZ"], datum_system=N,
                                     inspection=insp("U", "C10"))
    c["gen"] = d.add_characteristic("general_tolerance", [], D5, standard="ISO 2768-mK（GB/T 1804-m、GB/T 1184-K）", scope="part")
    c["dctg"] = d.add_characteristic("casting_tolerance", [], D5_CAST, dctg="10", scope="part")
    d.add_question(ZONE_Q, "问渠仓库（补公差带形状）", [c["ppar"]], [YAML.format("U", WQ, "C10")])
    bb = shape.BoundBox
    ctr = (bb.Center.x, bb.Center.y, bb.Center.z)
    d.add_view("接合面 C", [c["jflat"], c["jra"], c["thr"]], _camera((0.35, 1.0, 0.6), ctr))
    d.add_view("针杆孔与压脚杆孔", [c["n12"], c["n10"], c["nra"], c["nperp"], c["p12"], c["pra"], c["ppar"]],
               _camera((0.25, 1.0, -0.25), ctr))
    d.add_view("全部", list(c.values()), _camera((0.35, 1.0, -0.45), ctr))
    return d


# ---------------------------------------------------------------- 下件

def lower(step: str) -> tuple[ReqDoc, list]:
    from freecad_addon.fc import partreq_model as M

    shape = M.load_step(step)
    F = M.read_faces(shape)
    d = ReqDoc.new("WQ-LS 机壳下件 HSG-LS-L（机座，F 版）", F, M.sha256_file(step),
                   f"问渠仓库 tools/wqls/cad/housing.py（问渠 {WQ}，外观 B；上下分件，HT250 砂型铸件）")
    d.add_feature("底面 A（z = −62）", "plane", one(planes(F, "z", -62.0, -1), "底面 A"), fid="bottom")
    d.add_feature("机座顶面（接合面，z = 0）", "plane", one(planes(F, "z", 0.0, 1), "顶面"), fid="top")
    d.add_feature("针板座（z = −2.5）", "plane", one(planes(F, "z", -2.5, 1), "针板座"), fid="nps")
    d.add_feature("滑板座（z = −1.5）", "plane", one(planes(F, "z", -1.5, 1), "滑板座"), fid="slide")
    # 问渠 housing.py BED_PROC_HOLES = (−94.4, −30)、(401.4, 80)
    proc = (one(holes(F, 10, "z", {"x": -94.4, "y": -30.0, "along": (-62, -50)}), "工艺孔 1")
            + one(holes(F, 10, "z", {"x": 401.4, "y": 80.0, "along": (-62, -50)}), "工艺孔 2"))
    d.add_feature("工艺孔 2 × Ø10（底边法兰，对角）", "pattern", proc, fid="proc")
    d.add_feature("铰链销孔 2 × Ø8.2", "pattern", one(holes(F, 8.2, "x", {"y": 123, "z": -33}), "铰链销孔", 2), fid="hinge")
    d.add_feature("左端壁 2 × Ø20 过孔（下轴 D、旋梭轴 E 轴线上）", "pattern",
                  one(holes(F, 20, "x", {"y": 27.79, "z": -35.36, "along": (-110, -95)}), "左端壁过孔 D")
                  + one(holes(F, 20, "x", {"y": 0.0, "z": -21.5, "along": (-110, -95)}), "左端壁过孔 E"), fid="wall20")
    d.add_datum("A", ["bottom"])
    A = d.add_datum_system(["A"])
    c = {}
    c["aflat"] = d.add_characteristic("geometric", ["bottom"], src("L", "C1", "平面度 0.05"), symbol="flatness", tolerance_mm=0.05,
                                      inspection=insp("L", "C1"))
    c["ara"] = d.add_characteristic("roughness", ["bottom"], src("L", "C1", "Ra 3.2"), ra_um=3.2, inspection=ROUGH)
    c["tflat"] = d.add_characteristic("geometric", ["top"], src("L", "C2", "平面度 0.02。" + E7), symbol="flatness", tolerance_mm=0.02,
                                      inspection=insp("L", "C2"))
    c["tpar"] = d.add_characteristic("geometric", ["top"], src("L", "C2", "对 A 平行度 0.03"), symbol="parallelism",
                                     tolerance_mm=0.03, datum_system=A, inspection=insp("L", "C2"))
    c["tra"] = d.add_characteristic("roughness", ["top"], src("L", "C2", "Ra 1.6。" + E7), ra_um=1.6, inspection=ROUGH)
    c["h62"] = d.add_characteristic("size", ["bottom", "top"], src("L", "C3", "62 ± 0.05"), nominal_mm=62, upper_mm=0.05,
                                    lower_mm=-0.05, size_kind="distance", inspection=insp("L", "C3"))
    c["nps"] = d.add_characteristic("size", ["top", "nps"], src("L", "C4", "深 2.5 ± 0.03"), nominal_mm=2.5, upper_mm=0.03,
                                    lower_mm=-0.03, size_kind="distance", inspection=insp("L", "C4"))
    c["npsf"] = d.add_characteristic("geometric", ["nps"], src("L", "C4", "平面度 0.03"), symbol="flatness", tolerance_mm=0.03,
                                     inspection=insp("L", "C4"))
    c["npsp"] = d.add_characteristic("geometric", ["nps"], src("L", "C4", "对 A 平行度 0.03"), symbol="parallelism",
                                     tolerance_mm=0.03, datum_system=A, inspection=insp("L", "C4"))
    c["sl"] = d.add_characteristic("size", ["top", "slide"], src("L", "C5", "深 1.5 ± 0.05"), nominal_mm=1.5, upper_mm=0.05,
                                   lower_mm=-0.05, size_kind="distance", inspection=insp("L", "C5"))
    c["proc"] = d.add_characteristic("fit", ["proc"], src("L", "C6", "2 × Ø10 H7"), nominal_mm=10, fit="H7", size_kind="diameter",
                                     inspection=insp("L", "C6"))
    c["pdist"] = d.add_characteristic("size", ["proc"], src("L", "C6", "中心距 507.9 ± 0.02，合件精加工（工序 70）和检测的基准"),
                                      nominal_mm=507.9, upper_mm=0.02, lower_mm=-0.02, size_kind="distance", inspection=insp("L", "C6"))
    c["bolt"] = d.add_characteristic("note", [], src("L", "C7"), text="4 × Ø11 螺钉过孔，背面锪平 Ø18 深 1.5", scope="part",
                                     inspection=insp("L", "C7"))
    c["m3"] = d.add_characteristic("note", [], src("L", "C8", "4 × M3-6H（针板）"), text="4 × M3-6H（针板）", scope="part",
                                   inspection=insp("L", "C8"))
    c["hinge"] = d.add_characteristic("fit", ["hinge"], src("L", "C8", "2 × Ø8.2 H11 铰链销孔"), nominal_mm=8.2, fit="H11",
                                      size_kind="diameter", inspection=insp("L", "C8"))
    c["wall20"] = d.add_characteristic("note", ["wall20"], src("L", "C9", "左端壁 2 × Ø20 过孔（工序 30 铣出，以后不再加工）"),
                                       text="左端壁 2 × Ø20 过孔（下轴、旋梭轴镗杆导向用；特性表没给公差，按未注公差）",
                                       inspection=insp("L", "C9"))
    c["cast"] = d.add_characteristic("note", [], src("L", "C10"), scope="part", inspection=insp("L", "C10"),
                                     text=spec("L", "C10"))
    c["gen"] = d.add_characteristic("general_tolerance", [], D5, standard="ISO 2768-mK（GB/T 1804-m、GB/T 1184-K）", scope="part")
    c["dctg"] = d.add_characteristic("casting_tolerance", [], D5_CAST, dctg="10", scope="part")
    zb, zt = F[planes(F, "z", -62.0, -1)[0]]["point"][2], F[planes(F, "z", 0.0, 1)[0]]["point"][2]
    p1, p2 = (F[i]["axis_point"] for i in proc)
    bad = model_checks([("机座高度 A—顶面", zt - zb, 62, 0.05, "L-C3", c["h62"]),
                        ("针板座深", zt - F[planes(F, "z", -2.5, 1)[0]]["point"][2], 2.5, 0.03, "L-C4", c["nps"]),
                        ("滑板座深", zt - F[planes(F, "z", -1.5, 1)[0]]["point"][2], 1.5, 0.05, "L-C5", c["sl"]),
                        (("工艺孔中心距（问渠图纸 g5_drawings.py、规程 g5_process.py 里写死 507.9；精度分析 g5_precision.py 按坐标 "
                          "(−94.4, −30)、(401.4, 80) 用 math.dist 算的是 507.856；合件夹具涨销距也写 507.9 ± 0.005）"),
                         math.hypot(p1[0] - p2[0], p1[1] - p2[1]), 507.9, 0.02, "L-C6", c["pdist"])])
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
                   "面序号先上件后下件）。step_sha256 不是哪个文件的哈希，是 partreq_model.load_assembly 的合件指纹（两个 STEP 的 "
                   "SHA-256 用“+”连起来再取 SHA-256）；FreeCAD 面板只开单个 STEP，合件这份由 build_housing_f.py 核对")
    ZU, ZH = 200.0, -21.5
    yD, zD = 27.79, -35.36
    feat = {
        "bottom": ("下件底面 A（z = −62）", "plane", one(planes(F, "z", -62.0, -1), "底面 A")),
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
    B, D, E = (d.add_datum_system([x]) for x in "BDE")
    NEEDLE = ["needle_lo", "needle_up"]
    PQ = "两段按一条针杆轴线评（组合公差带 CZ）；Ø 公差带：" + D3
    c = {}
    c["P1"] = d.add_characteristic("geometric", NEEDLE, src("P", "P1", spec("P", "P1") + "。" + PQ),
                                   symbol="position", tolerance_mm=0.05, zone="diameter", modifiers=["CZ"], datum_system=E,
                                   inspection=insp("P", "P1"),
                                   basic={"point_mm": [0, 0, ZH], "direction": [0, 0, 1],
                                          "note": "只控制针杆轴线竖直、与旋梭轴孔轴线 E 垂直相交（偏距 0）；沿 E 的位置不由这条定（测量时按 A + 两工艺孔建坐标系，问渠工序 90）"})
    c["P2"] = d.add_characteristic("geometric", NEEDLE, src("P", "P2", spec("P", "P2") + "。" + PQ),
                                   symbol="position", tolerance_mm=0.05, zone="diameter", modifiers=["CZ"], datum_system=B,
                                   inspection=insp("P", "P2"),
                                   basic={"point_mm": [0, 0, ZU], "direction": [0, 0, 1],
                                          "note": "只控制针杆轴线竖直、与上轴公共轴线 B 垂直相交；沿 B 的位置（x = 0 是坐标原点的定义）不由这条定"})
    c["P3"] = d.add_characteristic("fit", ["b40"], src("P", "P3"), nominal_mm=40, fit="H7", size_kind="diameter", inspection=insp("P", "P3"))
    c["P3m"] = d.add_characteristic("fit", ["b35"], src("P", "P3m"), nominal_mm=35, fit="H7", size_kind="diameter",
                                    inspection=insp("P", "P3m"))
    c["P4"] = d.add_characteristic("fit", ["b32"], src("P", "P4"), nominal_mm=32, fit="H7", size_kind="diameter", inspection=insp("P", "P4"))
    c["Pra_b"] = d.add_characteristic("roughness", ["b40", "b35", "b32"], src("P", "P3、P3m、P4", "Ra 1.6"), ra_um=1.6, inspection=ROUGH)
    c["P5"] = d.add_characteristic("geometric", ["b40", "b32"], src("P", "P5", "Ø0.02（公共轴线 B）；两孔分别对 B 评"),
                                   symbol="coaxiality", tolerance_mm=0.02, zone="diameter", datum_system=B, inspection=insp("P", "P5"))
    c["P5m"] = d.add_characteristic("geometric", ["b35"], src("P", "P5m"), symbol="coaxiality", tolerance_mm=0.03, zone="diameter",
                                    datum_system=B, inspection=insp("P", "P5m"))
    c["P6"] = d.add_characteristic("size", ["bottom", "b40", "b32"], src("P", "P6", "262 ± 0.05"), nominal_mm=262, upper_mm=0.05,
                                   lower_mm=-0.05, size_kind="distance", inspection=insp("P", "P6"))
    c["P7"] = d.add_characteristic("fit", ["low"], src("P", "P7"), nominal_mm=32, fit="H7", size_kind="diameter", inspection=insp("P", "P7"))
    c["Pra_d"] = d.add_characteristic("roughness", ["low"], src("P", "P7", "Ra 1.6"), ra_um=1.6, inspection=ROUGH)
    c["P8"] = d.add_characteristic("geometric", ["low"], src("P", "P8", "Ø0.02（公共轴线 D）；两孔分别对 D 评"), symbol="coaxiality",
                                   tolerance_mm=0.02, zone="diameter", datum_system=D, inspection=insp("P", "P8"))
    c["P9"] = d.add_characteristic("fit", ["hook"], src("P", "P9", "压两个铜套"), nominal_mm=14, fit="H7", size_kind="diameter",
                                   inspection=insp("P", "P9"))
    c["Pra_e"] = d.add_characteristic("roughness", ["hook"], src("P", "P9", "Ra 1.6"), ra_um=1.6, inspection=ROUGH)
    c["P10"] = d.add_characteristic("size", ["bottom", "hook"], src("P", "P10", "40.5 ± 0.05"), nominal_mm=40.5, upper_mm=0.05,
                                    lower_mm=-0.05, size_kind="distance", inspection=insp("P", "P10"))
    c["P11"] = d.add_characteristic("size", ["hook", "low"], src("P", "P11", "齿轮中心距 31.058 ± 0.015"), nominal_mm=31.058,
                                    upper_mm=0.015, lower_mm=-0.015, size_kind="distance", inspection=insp("P", "P11"))
    c["P12"] = d.add_characteristic("geometric", ["hook"], src("P", "P12", "0.012/100（斜齿轮 6 级的轴线平行度）"),
                                    symbol="parallelism", tolerance_mm=0.012, per_length_mm=100, datum_system=D,
                                    inspection=insp("P", "P12"))
    c["P13"] = d.add_characteristic("geometric", ["b40", "b32"], src("P", "P13", "0.03/300（同步带两轮对齐）；被测是上轴两孔的公共轴线（CZ）"),
                                    symbol="parallelism", tolerance_mm=0.03, per_length_mm=300, modifiers=["CZ"], datum_system=D,
                                    inspection=insp("P", "P13"))
    c["P14"] = d.add_characteristic("fit", ["spigot"], src("P", "P14"), nominal_mm=52, fit="h7", size_kind="diameter",
                                    inspection=insp("P", "P14"))
    c["Pra_s"] = d.add_characteristic("roughness", ["spigot"], src("P", "P14", "Ra 1.6"), ra_um=1.6, inspection=ROUGH)
    c["P15"] = d.add_characteristic("geometric", ["spigot"], src("P", "P15"), symbol="coaxiality", tolerance_mm=0.03, zone="diameter",
                                    datum_system=B, inspection=insp("P", "P15"))
    c["P16"] = d.add_characteristic("geometric", ["flange"], src("P", "P16"), symbol="perpendicularity", tolerance_mm=0.02,
                                    datum_system=B, inspection=insp("P", "P16"))
    c["Pra_f"] = d.add_characteristic("roughness", ["flange"], D5, ra_um=3.2, inspection=ROUGH)
    c["P17"] = d.add_characteristic("note", [], src("P", "P17"), scope="part", inspection=insp("P", "P17"),
                                    text="合箱找正：针杆轴线对针板座 Ø0.1——找正检棒插进针板孔基准检具的 Ø12 H6 衬套（合件工序 60）")
    c["P18"] = d.add_characteristic("note", [], src("P", "P18"), scope="part", inspection=insp("P", "P18"),
                                    text=spec("P", "P18"))
    c["P19"] = d.add_characteristic("note", [], src("P", "P19"), scope="part", inspection=insp("P", "P19"),
                                    text=spec("P", "P19"))
    c["P20"] = d.add_characteristic("note", [], src("P", "P20"), scope="part", inspection=insp("P", "P20"),
                                    text=spec("P", "P20"))
    c["P21a"] = d.add_characteristic("fit", ["shaft20"], src("P", "P21", "轴过孔 Ø20 H11"), nominal_mm=20, fit="H11",
                                     size_kind="diameter", inspection=insp("P", "P21"))
    c["P21b"] = d.add_characteristic("geometric", ["panel"], src("P", "P21", "面板口端面平面度 0.1；两块面按一个组合公差带（Eddie 12-04 Q4）"),
                                     symbol="flatness", tolerance_mm=0.1, modifiers=["CZ"], inspection=insp("P", "P21"))
    c["P21c"] = d.add_characteristic("roughness", ["panel"], src("P", "P21", "Ra 3.2。" + E7), ra_um=3.2, inspection=ROUGH)
    c["P22"] = d.add_characteristic("fit", ["feed"], src("P", "P22", "压含油轴套 Ø10 × Ø14"), nominal_mm=14, fit="H7",
                                    size_kind="diameter", inspection=insp("P", "P22"))
    c["P23"] = d.add_characteristic("geometric", ["feed"], src("P", "P23", "Ø0.04（公共轴线 F）；两孔分别对 F 评"), symbol="coaxiality",
                                    tolerance_mm=0.04, zone="diameter", datum_system=d.add_datum_system(["F"]), inspection=insp("P", "P23"))
    c["P24a"] = d.add_characteristic("fit", ["lift_f"], src("P", "P24", "前 Ø16 H7"), nominal_mm=16, fit="H7", size_kind="diameter",
                                     inspection=insp("P", "P24"))
    c["P24b"] = d.add_characteristic("fit", ["lift_r"], src("P", "P24", "后 Ø14 H7"), nominal_mm=14, fit="H7", size_kind="diameter",
                                     inspection=insp("P", "P24"))
    c["P25"] = d.add_characteristic("geometric", ["lift_f", "lift_r"], src("P", "P25", "Ø0.03（公共轴线 L）；两孔分别对 L 评"),
                                    symbol="coaxiality", tolerance_mm=0.03, zone="diameter", datum_system=d.add_datum_system(["L"]),
                                    inspection=insp("P", "P25"))
    c["P26"] = d.add_characteristic("fit", ["reg"], src("P", "P26"), nominal_mm=10, fit="H7", size_kind="diameter", inspection=insp("P", "P26"))
    c["Pra_x"] = d.add_characteristic("roughness", ["feed", "lift_f", "lift_r", "reg"], src("P", "P22、P24、P26", "Ra 1.6"), ra_um=1.6,
                                      inspection=ROUGH)
    c["P27a"] = d.add_characteristic("geometric", ["feed"], src("P", "P27", "F 对下轴公共轴线 D 的平行度 0.05/100；被测是两孔公共轴线 F（CZ）"),
                                     symbol="parallelism", tolerance_mm=0.05, per_length_mm=100, modifiers=["CZ"], datum_system=D,
                                     inspection=insp("P", "P27"))
    c["P27b"] = d.add_characteristic("geometric", ["lift_f", "lift_r"], src("P", "P27", "L 对下轴公共轴线 D 的平行度 0.05/100；被测是两孔公共轴线 L（CZ）"),
                                     symbol="parallelism", tolerance_mm=0.05, per_length_mm=100, modifiers=["CZ"], datum_system=D,
                                     inspection=insp("P", "P27"))
    # P27 位置（ADR-0202）：三个摆轴孔对 E 在 y、z 两向各 ± 0.1 → 6 条宽度带位置度（全宽 0.2），每条一个方向、一个球标
    p27_pos = []
    for key, fids, label in (("F", ["feed"], "送布摆轴 F"), ("L", ["lift_f", "lift_r"], "抬牙摆轴 L"), ("R", ["reg"], "调节器轴孔")):
        ap, ad = axis_of(F, feat[fids[0]][2][0])
        assert abs(abs(ad[0]) - 1) < 1e-9, f"{label} 轴线不沿 x"
        t = -ap[0] / ad[0]
        pt = [0.0, round(ap[1] + t * ad[1], 6) + 0.0, round(ap[2] + t * ad[2], 6) + 0.0]
        for ax, vec in (("y", [0, 1, 0]), ("z", [0, 0, 1])):
            p27_pos.append((key, ax, fids, label, pt, vec))
    P27_NOTE = ("理论正确位置取问渠模型（{wq} 的 housing.py）：轴线过 {pt}、沿 x。y、z 方向由问渠工序 90 的测量坐标系（以下件底面 A 与两工艺孔建坐标系）"
                "定；问渠原文基准只写了 E（旋梭轴孔），只有 E 时绕 E 的转动不受约束、y、z 两向定不下来——已问问渠是否应为 E + A（+ 两工艺孔）")

    def p27(i: int, **ids) -> str:
        _key, ax, fids, label, pt, vec = p27_pos[i]
        cz = {"modifiers": ["CZ"]} if sum(len(feat[f][2]) for f in fids) > 1 else {}     # 两孔按一条公共轴线评
        return d.add_characteristic("geometric", fids, src("P", "P27", f"送布摆轴、抬牙摆轴、调节器轴的位置对旋梭轴孔 ± 0.1（y、z）："
                                                         f"{label} {ax} 向 ± 0.1，宽度带全宽 0.2（ADR-0202）" + ("；被测是两孔公共轴线（CZ）" if cz else "")),
                                    symbol="position", tolerance_mm=0.2, zone="width", zone_direction=vec, **cz, datum_system=E,
                                    inspection=insp("P", "P27"), basic={"point_mm": pt, "direction": [1, 0, 0], "note": P27_NOTE.format(wq=WQ, pt=pt)},
                                    **ids)

    c["P27c"] = p27(0)            # 送布摆轴 y 向保留原 C40、球标 40；其余 5 条接在 P29（C42）后面，见下
    c["P28"] = d.add_characteristic("note", [], src("P", "P28", "十几个小孔，各有单一要素，这一版只作整件要求列出"), scope="part",
                                    inspection=insp("P", "P28"), text=spec("P", "P28"))
    c["P29"] = d.add_characteristic("note", [], src("P", "P29"), scope="part", inspection=insp("P", "P29"),
                                    text=spec("P", "P29"))
    for i in range(1, len(p27_pos)):
        key, ax = p27_pos[i][:2]
        c[f"P27{key}{ax}"] = p27(i, id=f"C{42 + i}", balloon=42 + i)
    d.add_question("电机法兰端面粗糙度：问渠合件特性表 P16 只写垂直度、没写粗糙度；按 Eddie 12-04 定的 Ra 3.2 录入（出处写 Eddie 12-04）。"
                   "请问渠仓库在特性表 P16 补上，两边一致。", "问渠仓库（补特性表）", [], [YAML.format("P", WQ, "P16"), D5["ref"]])
    d.add_question("前盖板（前窗口）法兰面平面度 0.1（第 138 轮 G5 表“盖板法兰面”）：问渠合件特性表里没有这一条，模型前窗口外侧也还没有"
                   "加工平面（前窗口四周 y ≈ −48 处没有朝 −y 的平面）；合件工序 80 在 B 270° 攻前窗口 6 × M4。请问渠仓库定：要不要这条要求；"
                   "要的话在 housing.py 做出加工平面、特性表加一条。", "问渠仓库（改模型、补特性表）", [], [G5_138])
    d.add_question(ZONE_Q, "问渠仓库（补公差带形状）", [c["P12"], c["P13"], c["P27a"], c["P27b"]],
                   [YAML.format("P", WQ, "P12、P13、P27")])
    d.add_question("针杆位置度 P1 原文“Ø0.05，即 y 向偏离 ±0.025”：Ø 带与“y 向 ±0.025”含义不同（Ø 带在 x 向也限 ±0.025）。按 Eddie 12-04 "
                   "（针杆是轴线要素，用 Ø 带）录成 Ø0.05；请问渠在特性表里删掉“即 y 向偏离 ±0.025”或改成只限 y 向的两平行面。",
                   "问渠仓库（统一写法）", [], [YAML.format("P", WQ, "P1")])
    d.add_question("毛坯余量（RMAG）等级跟铸造厂签（Eddie 12-04 定）；B1c 做工序余量链时核对每道工序余量够不够。", "铸造厂", [], [D5["ref"]])
    d.add_question("P27 摆轴孔位置“对旋梭轴孔 ± 0.1（y、z）”只写了基准 E：只有 E 时绕 E 的转动不受约束，y、z 两向定不下来（送布摆轴离 E 约 "
                   "78 mm，转 1.3 mrad 就偏出 0.1）。问渠工序 90 测量时“以下件 A 与两工艺孔建坐标系”，y、z 实际由它定。请问渠确认 P27 的基准"
                   "体系是不是 E + A（+ 两工艺孔），定了改基准体系；没定前这 6 条判 unknown（ADR-0202）。",
                   "问渠仓库（定基准体系）", [c[k] for k in ("P27c", "P27Fz", "P27Ly", "P27Lz", "P27Ry", "P27Rz")],
                   [YAML.format("P", WQ, "P27"), "问渠仓库 factory/digital/std/HSG-LS-P_process.yaml 工序 90"])
    a0 = F[feat["bottom"][2][0]]["point"][2]
    pb, db = axis_of(F, feat["b40"][2][0])
    ph, _ = axis_of(F, feat["hook"][2][0])
    pd, dd = axis_of(F, feat["low"][2][0])
    pn, _ = axis_of(F, feat["needle_lo"][2][0])
    bad = model_checks([("上轴中心高 B—A", pb[2] - a0, 262, 0.05, "P6", c["P6"]),
                        ("旋梭轴孔中心高 E—A", ph[2] - a0, 40.5, 0.05, "P10", c["P10"]),
                        ("齿轮中心距 E—D", dist_point_line(ph, pd, dd), 31.058, 0.015, "P11", c["P11"]),
                        ("针杆轴线到 B 的偏距（理论 0）", dist_point_line([pn[0], pn[1], pb[2]], pb, db), 0.0, 0.025, "P2", c["P2"]),
                        ("针杆轴线到 E 的偏距（理论 0）", dist_point_line([pn[0], pn[1], ph[2]], ph, [1, 0, 0]), 0.0, 0.025, "P1", c["P1"])])
    bb = shape.BoundBox
    ctr = (bb.Center.x, bb.Center.y, bb.Center.z)
    d.add_view("上轴孔系与基准 B", [c[k] for k in ("P3", "P3m", "P4", "Pra_b", "P5", "P5m", "P6", "P13")], _camera((0.35, 1.0, -0.45), ctr))
    d.add_view("针杆、旋梭与下轴", [c[k] for k in ("P1", "P2", "P7", "Pra_d", "P8", "P9", "Pra_e", "P10", "P11", "P12")],
               _camera((0.25, 1.0, -0.25), ctr))
    d.add_view("电机座与面板口", [c[k] for k in ("P14", "Pra_s", "P15", "P16", "Pra_f", "P21a", "P21b", "P21c")], _camera((-0.9, 0.6, -0.35), ctr))
    d.add_view("送布、抬牙、调节器", [c[k] for k in ("P22", "P23", "P24a", "P24b", "P25", "P26", "Pra_x", "P27a", "P27b", "P27c", "P27Fz", "P27Ly", "P27Lz", "P27Ry", "P27Rz")],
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


def _canon(path: Path) -> str:
    import hashlib

    return hashlib.sha256(json.dumps(json.loads(path.read_text(encoding="utf-8")), ensure_ascii=False, sort_keys=True).encode()).hexdigest()


if __name__ == "__main__":
    import subprocess

    import FreeCAD  # noqa: F401

    stepdir, WQDIR = Path(sys.argv[1]), Path(sys.argv[2])
    WQ = subprocess.run(["git", "-C", str(WQDIR), "rev-parse", "--short=7", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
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
    for f in ("wqls_hsg_u.json", "wqls_hsg_l.json", "wqls_hsg_p.json"):
        rec[f]["content_sha256"] = _canon(out / f)          # 要求文件规范化内容的指纹：手改了文件、没重新带模型核对，测试就红
    (out / "wqls_hsg_check.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

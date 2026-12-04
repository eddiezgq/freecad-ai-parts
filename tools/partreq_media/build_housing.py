"""问渠 WQ-LS 机壳上件的加工要求（ADR-0164 第 13.0、13.1 节）：照问渠仓库第 138 轮细则 G5 的精度表逐条录入，
表里没有的不编，列成待定项交人定。

面是人在模型上点选的（这里把点选的面序号写在下面，程序按几何条件存，面序号只用这一次）。

    FC=~/.freecad/squashfs-root
    PYTHONPATH=$FC/usr/lib $FC/usr/bin/python tools/partreq_media/build_housing.py <housing_upper.step> [输出 json]

STEP 由问渠仓库 tools/wqls/cad/housing.py 生成，不进本仓库；文件指纹写进输出。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from freecad_addon.core.partreq_doc import ReqDoc

G5 = {"kind": "design_doc", "ref": "问渠仓库 docs/实施细则/第138轮_2026-11-10_真正设计一台平缝机WQ-LS.md，G5“精度要求”表"}
G43 = "问渠仓库 tools/wqls/cad/housing.py 第③条（G4.3）：“外圆 Ø52 h7 是电机止口、端面加工”"
# 2026-12-04 Eddie 对待定项 Q1–Q4“按建议”
D1 = {"kind": "person", "ref": "Eddie 2026-12-04 定（按建议）：电机止口按 G4.3 设计和模型 Ø52 h7；G5 表的“Ø80 H7”由问渠仓库改正。" + G43}
D3 = {"kind": "person", "ref": "Eddie 2026-12-04 定（按建议）：针杆孔是轴线要素，垂直度、位置度用 Ø 圆柱公差带（G5 表原文没写 Ø）"}
D5 = {"kind": "person", "ref": "Eddie 2026-12-04 定（G5 表外的要求，按建议）"}
D5_CAST = {"kind": "person", "ref": "Eddie 2026-12-04 定（按建议）：铸造厂书面确认能做到"}
D4 = {"kind": "person", "ref": "Eddie 2026-12-04 定（按建议）：面板口法兰端面两块面按一个组合公差带 CZ 评价平面度 0.1（G5“盖板法兰面平面度 0.1”）"}

# 人点选的面（问渠仓库 e438b6e 生成的上件 STEP；序号只在这次点选时有效）
PICK = {
    "bore35": ("前轴承孔（6202）", "hole", [421]),
    "bore32": ("后轴承孔（6201）", "hole", [355]),
    "needle": ("针杆导套孔（上、下两段）", "hole", [504, 513]),
    "spigot": ("电机止口", "boss", [82]),
    "flange": ("电机座端面（电机法兰面）", "plane", [125]),
    "panel": ("面板口法兰端面", "plane", [254, 258]),
    "joint": ("接合面（z = 0，与下件贴合）", "plane", [0, 3, 9]),
    "pins": ("定位销孔 2×Ø10（与下件同钻铰）", "pattern", [15, 31]),
}


# 每个视图从哪儿看（视线方向）；这个视图里的要求，标注面取正对视线的平面（人选标注面，ISO 16792）
LOOK = {"axis": (0.35, 1.0, -0.45), "needle": (0.25, 1.0, -0.25), "motor": (-0.9, 0.6, -0.35), "panel": (0.8, 0.9, -0.3)}


def _face(look):
    n = sum(x * x for x in look) ** 0.5
    return {"plane_normal": [round(-x / n, 6) for x in look]}


def _camera(look, center):
    n = sum(x * x for x in look) ** 0.5
    d = [x / n for x in look]
    return {"position": [round(center[i] - 2000 * d[i], 3) for i in range(3)], "direction": [round(x, 6) for x in d], "up": [0, 0, 1]}


def build(step: str) -> ReqDoc:
    import FreeCAD  # noqa: F401

    from freecad_addon.fc import partreq_model as M

    shape = M.load_step(step)
    d = ReqDoc.new("WQ-LS 机壳上件（机头、机臂、立柱）", M.read_faces(shape), M.sha256_file(step),
                   "问渠仓库 tools/wqls/cad/housing.py（方案 B 上下分件，HT250 砂型铸件）")
    for fid, (name, kind, idx) in PICK.items():
        d.add_feature(name, kind, idx, fid=fid)
    d.add_datum("A", external={"part": "WQ-LS 机壳下件", "feature": "机座底面（与台板贴合）",
                               "note": "下件底面—接合面 z=0（2×Ø10 销、4×M10）—上件接合面—本件；精度预算两件一起算（ADR-0164 第 13.0 节）"})
    d.add_datum("B", ["bore35", "bore32"])
    A = d.add_datum_system(["A"])
    B = d.add_datum_system(["B"])
    c = {}
    ax, nd, mo, pa = (_face(LOOK[k]) for k in ("axis", "needle", "motor", "panel"))
    every = {"method": "bore_gauge", "sampling": {"kind": "all"}}
    cmm = {"method": "cmm", "sampling": {"kind": "sample", "n": 1, "per": 50}, "note": "另加首件三坐标全检"}
    rough = {"method": "roughness_tester", "sampling": {"kind": "first_article"}}
    c["b35"] = d.add_characteristic("fit", ["bore35"], G5, nominal_mm=35, fit="H7", size_kind="diameter", display=ax,
                                    inspection=every)
    c["b32"] = d.add_characteristic("fit", ["bore32"], G5, nominal_mm=32, fit="H7", size_kind="diameter", display=ax,
                                    inspection=every)
    c["coax"] = d.add_characteristic("geometric", ["bore35", "bore32"], G5, symbol="coaxiality", tolerance_mm=0.02,
                                     zone="diameter", datum_system=B, display=ax, inspection=cmm)
    c["ra"] = d.add_characteristic("roughness", ["bore35", "bore32"], G5, ra_um=1.6, display=ax, inspection=rough)
    c["n12"] = d.add_characteristic("fit", ["needle"], G5, nominal_mm=12, fit="H7", size_kind="diameter", display=nd,
                                    inspection=every)
    c["nperp"] = d.add_characteristic("geometric", ["needle"], D3, symbol="perpendicularity", tolerance_mm=0.02,
                                      per_length_mm=100, zone="diameter", datum_system=A, display=nd, inspection=cmm)
    c["npos"] = d.add_characteristic("geometric", ["needle"], D3, symbol="position", tolerance_mm=0.05, zone="diameter",
                                     datum_system=B,
                                     basic={"point_mm": [0, 0, 200], "direction": [0, 0, 1],
                                            "note": "理论正确位置取模型：针杆轴线竖直、与 B 轴线相交（偏距 0）"}, display=nd,
                                     inspection=cmm)
    c["spig"] = d.add_characteristic("fit", ["spigot"], D1, nominal_mm=52, fit="h7", size_kind="diameter", display=mo,
                                     inspection={"method": "micrometer", "sampling": {"kind": "all"}})
    c["scoax"] = d.add_characteristic("geometric", ["spigot"], G5, symbol="coaxiality", tolerance_mm=0.03, zone="diameter",
                                      datum_system=B, display=mo, inspection=cmm)
    c["fperp"] = d.add_characteristic("geometric", ["flange"], G5, symbol="perpendicularity", tolerance_mm=0.02,
                                      datum_system=B, display=mo, inspection=cmm)
    c["pflat"] = d.add_characteristic("geometric", ["panel"], D4, symbol="flatness", tolerance_mm=0.1, modifiers=["CZ"],
                                      display=pa, inspection=cmm)
    # G5 表外的要求（Eddie 12-04“好”）
    c["sra"] = d.add_characteristic("roughness", ["spigot"], D5, ra_um=1.6, display=mo, inspection=rough)
    c["fra"] = d.add_characteristic("roughness", ["flange"], D5, ra_um=3.2, display=mo, inspection=rough)
    c["pra"] = d.add_characteristic("roughness", ["panel"], D5, ra_um=6.3, display=pa, inspection=rough)
    c["jflat"] = d.add_characteristic("geometric", ["joint"], D5, symbol="flatness", tolerance_mm=0.05, modifiers=["CZ"],
                                      inspection=cmm)
    c["jra"] = d.add_characteristic("roughness", ["joint"], D5, ra_um=3.2, inspection=rough)
    c["pin"] = d.add_characteristic("fit", ["pins"], D5, nominal_mm=10, fit="H7", size_kind="diameter",
                                    inspection={"method": "plug_gauge", "sampling": {"kind": "all"}})
    c["pinra"] = d.add_characteristic("roughness", ["pins"], D5, ra_um=1.6, inspection=rough)
    c["gen"] = d.add_characteristic("general_tolerance", [], D5, standard="ISO 2768-mK（GB/T 1804-m、GB/T 1184-K）", scope="part")
    c["dctg"] = d.add_characteristic("casting_tolerance", [], D5_CAST, dctg="10", scope="part")
    c["thr"] = d.add_characteristic("note", [], D5, text="螺孔 M4、M5、M10 螺纹精度 6H，每件用螺纹塞规检", scope="part",
                                    inspection={"method": "thread_gauge", "sampling": {"kind": "all"}})
    d.add_question("前盖板法兰面平面度 0.1（G5“盖板法兰面”）：模型上前窗口外侧没有平面（前面是曲面、圆角面），指不到面，这一条暂缺；"
                   "请问渠仓库 housing.py 在前窗口四周做出加工平面后补录。", "问渠仓库（改模型）", [], [G5["ref"]])
    d.add_question("毛坯余量（RMAG）等级跟铸造厂签；A2 做工序余量链时核对每道工序余量够不够（Eddie 12-04 定）。", "铸造厂", [],
                   [D5["ref"]])
    bb = shape.BoundBox
    ctr = (bb.Center.x, bb.Center.y, bb.Center.z)
    d.add_view("上轴孔系与基准 B", [c["b35"], c["b32"], c["coax"], c["ra"]], _camera(LOOK["axis"], ctr))
    d.add_view("针杆孔", [c["n12"], c["nperp"], c["npos"]], _camera(LOOK["needle"], ctr))
    d.add_view("电机座", [c["spig"], c["scoax"], c["fperp"], c["sra"], c["fra"]], _camera(LOOK["motor"], ctr))
    d.add_view("面板口法兰", [c["pflat"], c["pra"]], _camera(LOOK["panel"], ctr))
    d.add_view("接合面与销孔", [c["jflat"], c["jra"], c["pin"], c["pinra"]], _camera((0.35, 1.0, 0.6), ctr))
    d.add_view("整件通用", [c["gen"], c["dctg"], c["thr"]], _camera(LOOK["axis"], ctr))
    d.add_view("全部", list(c.values()), _camera(LOOK["axis"], ctr))
    return d


if __name__ == "__main__":
    doc = build(sys.argv[1])
    out = Path(sys.argv[2] if len(sys.argv) > 2 else ROOT / "examples" / "partreq" / "wqls_housing_upper.json")
    errs = doc.save(out)
    print("schema errors:", errs)
    _, rep = doc.check()
    print(rep.status if rep else None)
    if rep:
        for r in rep.results:
            for f in r.findings:
                print(f" [{f.status}] {r.check}: {f.message}")
        print(rep.by_characteristic)

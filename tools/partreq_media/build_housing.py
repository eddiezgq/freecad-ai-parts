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

# 人点选的面（问渠仓库 e438b6e 生成的上件 STEP；序号只在这次点选时有效）
PICK = {
    "bore35": ("前轴承孔（6202）", "hole", [421]),
    "bore32": ("后轴承孔（6201）", "hole", [355]),
    "needle": ("针杆导套孔（上、下两段）", "hole", [504, 513]),
    "spigot": ("电机止口", "boss", [82]),
    "flange": ("电机座端面（电机法兰面）", "plane", [125]),
    "panel": ("面板口法兰端面", "plane", [254, 258]),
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
    c["b35"] = d.add_characteristic("fit", ["bore35"], G5, nominal_mm=35, fit="H7", size_kind="diameter", display=ax)
    c["b32"] = d.add_characteristic("fit", ["bore32"], G5, nominal_mm=32, fit="H7", size_kind="diameter", display=ax)
    c["coax"] = d.add_characteristic("geometric", ["bore35", "bore32"], G5, symbol="coaxiality", tolerance_mm=0.02,
                                     zone="diameter", datum_system=B, display=ax)
    c["ra"] = d.add_characteristic("roughness", ["bore35", "bore32"], G5, ra_um=1.6, display=ax)
    c["n12"] = d.add_characteristic("fit", ["needle"], G5, nominal_mm=12, fit="H7", size_kind="diameter", display=nd)
    c["nperp"] = d.add_characteristic("geometric", ["needle"], G5, symbol="perpendicularity", tolerance_mm=0.02,
                                      per_length_mm=100, datum_system=A, display=nd)
    c["npos"] = d.add_characteristic("geometric", ["needle"], G5, symbol="position", tolerance_mm=0.05, datum_system=B,
                                     basic={"point_mm": [0, 0, 200], "direction": [0, 0, 1],
                                            "note": "理论正确位置取模型：针杆轴线竖直、与 B 轴线相交（偏距 0）"}, display=nd)
    c["spig"] = d.add_characteristic("fit", ["spigot"], G5, nominal_mm=80, fit="H7", size_kind="diameter", display=mo)
    c["scoax"] = d.add_characteristic("geometric", ["spigot"], G5, symbol="coaxiality", tolerance_mm=0.03, zone="diameter",
                                      datum_system=B, display=mo)
    c["fperp"] = d.add_characteristic("geometric", ["flange"], G5, symbol="perpendicularity", tolerance_mm=0.02,
                                      datum_system=B, display=mo)
    c["pflat"] = d.add_characteristic("geometric", ["panel"], G5, symbol="flatness", tolerance_mm=0.1, display=pa)
    d.add_question("电机止口：G5 精度表写 Ø80 H7，G4.3 的设计和模型是 Ø52 h7 外圆止口（端盖上是 Ø52 H7 孔）。改正前这一条判 unknown。",
                   "Eddie（问渠仓库改正）", [c["spig"]], [G5["ref"], G43])
    d.add_question("针杆导套孔：G5 只写一条“针杆导套孔 Ø12 H7”，模型上有上、下两段 Ø12 孔（z 41–83、z 160–204，上段被开口切去一块）。"
                   "这里按两段同为这一条要求录入；是否两段都要、垂直度和位置度按两段的公共轴线评价，请定。",
                   "Eddie", [c["n12"], c["nperp"], c["npos"]], [G5["ref"]])
    d.add_question("公差带形状：G5 的针杆孔垂直度 0.02/100、位置度 0.05 都没写 Ø。按 ISO 1101 字面，没写 Ø 是两平行面之间（这里照字面录入）；"
                   "如果本意是 Ø 圆柱公差带，请改。", "Eddie", [c["nperp"], c["npos"]], [G5["ref"]])
    d.add_question("盖板法兰面平面度 0.1：模型上面板口法兰端面是 x = −62 的两块面（各约 303 mm²，被端面外圆角分开），这里两块按一条录入、"
                   "不加组合公差带 CZ；前窗口外侧在模型里没有平面（前盖板法兰面指不到面），这一项暂缺。请定。",
                   "Eddie（问渠仓库改模型）", [c["pflat"]], [G5["ref"]])
    d.add_question("G5 表外还没人定的：其余孔（螺孔、销孔、Ø20 过孔）的公差，轴承孔以外加工面的粗糙度，每条要求的检验方法和抽检方式，"
                   "铸件毛坯余量（RMAG）和未注铸造公差（DCTG），未注尺寸公差。针板安装面平面度 0.03 在下件上，不在本件。",
                   "Eddie")
    bb = shape.BoundBox
    ctr = (bb.Center.x, bb.Center.y, bb.Center.z)
    d.add_view("上轴孔系与基准 B", [c["b35"], c["b32"], c["coax"], c["ra"]], _camera(LOOK["axis"], ctr))
    d.add_view("针杆孔", [c["n12"], c["nperp"], c["npos"]], _camera(LOOK["needle"], ctr))
    d.add_view("电机座", [c["spig"], c["scoax"], c["fperp"]], _camera(LOOK["motor"], ctr))
    d.add_view("面板口法兰", [c["pflat"]], _camera(LOOK["panel"], ctr))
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

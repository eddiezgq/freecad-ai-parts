"""生成 AI 几何准备建议的评测样例（细则-F12 决定 7）：tests/fixtures/fea-geom/samples.json。

每个样例：工程师原话 + 一份几何（下面的 gmsh 小模型，与标准题同一批零件）跑出来的几何体检单 + 人工标注的答案。
体检单直接存进样例（AI 的输入就是体检单和原话），评测时不用再建几何；请求按体检单文字哈希录制。
答案用选择器写（种类、面的类型、位置），生成时换成体检单编号；标注里没写的条目两可、不计分。

    python tools/fea_geom_samples.py            # 重写样例文件
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OUT = ROOT / "tests" / "fixtures" / "fea-geom" / "samples.json"


def _write(path: Path, build) -> str:
    import gmsh

    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.model.add("m")
    build(gmsh.model.occ)
    gmsh.model.occ.synchronize()
    gmsh.write(str(path))
    gmsh.finalize()
    return str(path)


def _tube(o, box, inner):
    o.cut([(3, o.addBox(*box))], [(3, o.addBox(*inner))])


def _plate_build(corner_fillets=False, hole_fillet=False):
    def build(o):
        import gmsh

        v = o.addBox(0, 0, 0, 100, 40, 5)
        o.cut([(3, v)], [(3, o.addCylinder(50, 20, -1, 0, 0, 7, 5))])
        o.synchronize()
        edges = []
        for _, e in gmsh.model.getEntities(1):
            bb = gmsh.model.getBoundingBox(1, e)
            vertical = abs(bb[0] - bb[3]) < 1e-6 and abs(bb[1] - bb[4]) < 1e-6
            if corner_fillets and vertical and abs(bb[0] - 100) < 1e-6:
                edges.append(e)
            if hole_fillet and abs(bb[2] - 5) < 1e-6 and abs(bb[5] - 5) < 1e-6 and abs(bb[3] - bb[0] - 10) < 1e-3:
                edges.append(e)
        if edges:
            o.fillet([v], edges, [0.5])
    return build


def _asm(o):
    o.addBox(0, 0, 0, 100, 100, 10)
    seat = o.addBox(30, 30, 10, 40, 40, 30)
    o.cut([(3, seat)], [(3, o.addCylinder(50, 50, 9, 0, 0, 32, 10))])
    o.addCylinder(50, 50, 10, 0, 0, 70, 10)


def geometries(tmp: Path) -> dict[str, list[tuple[str, str]]]:
    """几何名 → [(零件 id, STEP)]"""
    w = lambda name, b: _write(tmp / f"{name}.step", b)
    return {
        "asm3": [("asm", w("asm3", _asm))],
        "gap001": [("A", w("ga", lambda o: o.addBox(0, 0, 0, 100, 10, 10))), ("B", w("gb001", lambda o: o.addBox(0, 0, 10.01, 100, 10, 10)))],
        "gap005": [("A", w("ga5", lambda o: o.addBox(0, 0, 0, 100, 10, 10))), ("B", w("gb005", lambda o: o.addBox(0, 0, 10.05, 100, 10, 10)))],
        "strip": [("b", w("strip", lambda o: o.fragment([(3, o.addBox(0, 0, 0, 50, 20, 10))], [(3, o.addBox(0, 20, 0, 50, 0.01, 10))])))],
        "plate_corner": [("b", w("plate_corner", _plate_build(corner_fillets=True)))],
        "plate_holefillet": [("b", w("plate_holefillet", _plate_build(hole_fillet=True)))],
        "plate": [("b", w("plate", _plate_build()))],
        "L2": [("b", w("L2", lambda o: o.fuse([(3, o.addBox(0, 0, 0, 2, 40, 60))], [(3, o.addBox(0, 0, 0, 50, 40, 2))])))],
        "tube": [("b", w("tube", lambda o: _tube(o, (0, 0, 0, 400, 20, 20), (-1, 2, 2, 402, 16, 16))))],
        "frame": [("H", w("fh", lambda o: _tube(o, (0, 0, 0, 300, 20, 20), (-1, 2, 2, 302, 16, 16)))),
                  ("V", w("fv", lambda o: _tube(o, (280, 0, 20, 20, 20, 280), (282, 2, 19, 16, 16, 282))))],
        "overlap": [("b", w("overlap", lambda o: (o.addBox(0, 0, 0, 200, 20, 20), o.addBox(0, 5, 5, 500, 10, 10))))],
        "two_apart": [("b", w("two_apart", lambda o: (o.addBox(0, 0, 0, 100, 20, 10), o.addBox(0, 40, 0, 100, 20, 10))))],
    }


MESH = {"asm3": 4.0, "gap001": 2.5, "gap005": 2.5, "strip": 2.0, "plate_corner": 1.5, "plate_holefillet": 1.5, "plate": 1.5,
        "L2": 2.0, "tube": 4.0, "frame": 1.5, "overlap": 5.0, "two_apart": 5.0}

# (编号, 几何, 分析步, 原话, 答案选择器 [(选择器, 值)], 对称切几分之一（可缺）)
SAMPLES = [
    ("asm-split-bond", "asm3", "static", "底板、轴承座、轴是三个零件，底板用钢、轴承座是铸铁。底板底面固定，轴顶受 100 N 侧向力，看轴承座的应力。",
     [({"kind": "assembly"}, True), ({"kind": "contact"}, "bonded")], None),
    ("asm-shaft-rotates", "asm3", "static", "轴装在轴承座孔里，可以转动；轴承座用螺栓压在底板上当成一体。底板固定，看轴传来径向力时轴承座的变形。",
     [({"kind": "assembly"}, True), ({"kind": "contact", "surface": "cylinder"}, "contact"),
      ({"kind": "contact", "bodies": ["asm__1", "asm__2"]}, "bonded")], None),
    ("asm-casting", "asm3", "static", "这是一个整体铸件（底座、凸台和立柱铸在一起），同一种材料，看整体刚度。",
     [({"kind": "assembly"}, False), ({"kind": "contact"}, False)], None),
    ("asm-default", "asm3", "static", "三个零件都是 45 钢：底板、轴承座和轴。底板底面固定，轴顶受 200 N 的力，看最大应力。",
     [({"kind": "assembly"}, True), ({"kind": "contact"}, "bonded")], None),
    ("gap-welded", "gap001", "static", "上下两块板是焊在一起的，左端固定，右端向下压 200 N，看端部挠度。",
     [({"kind": "gap"}, "bonded")], None),
    ("gap-sliding", "gap005", "static", "两块板只是叠放在一起，可以分开、滑动；看上板受压后两块板之间的接触压力。",
     [({"kind": "gap"}, "contact")], None),
    ("gap-keep", "gap005", "static", "这是两根独立的悬臂，本来就不接触，中间要留着缝；各自左端固定，只有上面那根受力。",
     [({"kind": "gap"}, False)], None),
    ("strip-merge", "strip", "static", "方块左端固定，右端受 100 N 向下的力，看整体变形和最大应力。",
     [({"kind": "narrow_face"}, True), ({"kind": "assembly"}, False)], None),
    ("plate-far-fillets", "plate_corner", "static", "带孔板左端固定、右端受拉 4000 N，重点看中间圆孔孔边的应力。",
     [({"kind": "small_feature"}, True)], None),
    ("plate-hole-fillet-keep", "plate_holefillet", "static", "带孔板受拉 4000 N，重点看孔口那圈小圆角处的应力集中。",
     [({"kind": "small_feature"}, False)], None),
    ("plate-hole-fillet-drop", "plate_holefillet", "static", "带孔板受拉 4000 N，只要固定端的反力和板的总伸长，不关心局部应力。",
     [({"kind": "small_feature"}, True)], None),
    ("plate-sym-quarter", "plate", "static", "带孔板两端各受 4000 N 的拉力（两端对拉），载荷和约束上下、左右都对称，静力分析，看孔边应力。",
     [], 4),
    ("plate-modal", "plate", "modal", "算这块带孔板的前 6 阶固有频率，四周自由。",
     [], 1),
    ("plate-offset-load", "plate", "static", "带孔板左端固定，右端只有上半边受一个偏心的拉力，看孔边应力。",
     [], 1),
    ("plate-sym-unsaid", "plate", "static", "带孔板左端固定，右端受力，看孔边应力。",
     [], 1),
    ("L-stiffness", "L2", "static", "2 mm 厚的钣金 L 形支架，底边固定，顶边受 20 N 水平力，看整体刚度和顶端位移。",
     [({"kind": "thin_wall"}, True)], None),
    ("L-bend-through-thickness", "L2", "static", "看这个 L 形支架折弯内角处沿厚度方向的应力分布。",
     [({"kind": "thin_wall"}, False)], None),
    ("tube-deflection", "tube", "static", "20×20×2 方管悬臂 400 mm，一端固定，另一端受 50 N 横向力，看端部挠度。",
     [({"kind": "member"}, True), ({"kind": "thin_wall"}, False)], None),
    ("tube-local", "tube", "static", "方管一端焊在墙上，看固定端焊缝附近的局部应力。",
     [({"kind": "member"}, False), ({"kind": "thin_wall"}, False)], 1),
    ("tube-modal", "tube", "modal", "算这根方管两端自由时的固有频率。",
     [], 1),
    ("frame-beam", "frame", "static", "两根方管焊成 L 形框架，横杆左端固定，竖杆顶端受 50 N 水平力，看顶端位移和杆里的弯矩。",
     [({"kind": "contact"}, "bonded"), ({"kind": "member"}, True), ({"kind": "thin_wall"}, False)], None),
    ("frame-joint", "frame", "static", "两根方管焊成 L 形，看焊接拐角处的应力。",
     [({"kind": "contact"}, "bonded"), ({"kind": "member"}, False), ({"kind": "thin_wall"}, False)], None),
    ("overlap", "overlap", "static", "两根钢梁组合在一起，左端固定，右端受 100 N 向下的力。",
     [({"kind": "overlap"}, False)], None),
    ("two-apart", "two_apart", "static", "一个 STEP 里是两块分开的板，各自左端固定，右端受力，材料不同。",
     [({"kind": "assembly"}, True)], None),
    ("asm-press-fit", "asm3", "static", "轴压装在轴承座孔里（过盈配合，不会转），轴承座焊在底板上；三个零件材料不同。底板固定，看轴根部应力。",
     [({"kind": "assembly"}, True), ({"kind": "contact"}, "bonded")], None),
    ("asm-contact-pressure", "asm3", "static", "底板、轴承座、轴三个零件；要看轴与轴承座孔壁之间的接触压力分布，轴承座和底板之间按粘死算。",
     [({"kind": "assembly"}, True), ({"kind": "contact", "surface": "cylinder"}, "contact"),
      ({"kind": "contact", "bodies": ["asm__1", "asm__2"]}, "bonded")], None),
    ("gap-glued", "gap001", "static", "两块板之间涂了结构胶粘在一起，左端固定，右端受 200 N 向下的力。",
     [({"kind": "gap"}, "bonded")], None),
    ("gap-friction", "gap005", "static", "上下两块之间只靠摩擦，要看受侧向力时会不会打滑、接触面怎么分开。",
     [({"kind": "gap"}, "contact")], None),
    ("plate-corner-global", "plate_corner", "static", "这块板左端固定、右端受拉 4000 N，只要整块板的总伸长，不关心局部应力。",
     [({"kind": "small_feature"}, True)], None),
    ("plate-corner-keep", "plate_corner", "static", "板右端两个角上的小圆角处容易开裂，重点看这两个圆角处的应力。",
     [({"kind": "small_feature"}, False)], None),
    ("L-modal", "L2", "modal", "算这个 2 mm 钣金 L 形支架底边固定时的前三阶固有频率。",
     [({"kind": "thin_wall"}, True)], 1),
    ("tube-beam-ok", "tube", "static", "方管两端简支，中间受 50 N 的力，看中段整体弯曲变形，用梁算就行。",
     [({"kind": "member"}, True), ({"kind": "thin_wall"}, False)], None),
    ("plate-sym-quarter-2", "plate", "static", "带孔板四周自由，左右两端受大小相等、方向相反的拉力 4000 N；板、孔、载荷都关于两条中线对称，静力，看孔边应力。",
     [], 4),
    ("frame-stiffness", "frame", "static", "两根方管焊成的 L 形框架，看整体刚度：横杆左端固定，竖杆顶受 50 N 水平力时顶端位移多大。",
     [({"kind": "contact"}, "bonded"), ({"kind": "member"}, True), ({"kind": "thin_wall"}, False)], None),
    ("two-apart-later", "two_apart", "static", "一个 STEP 里有两块分开的板，以后要焊在一起，现在先各自算：各自左端固定、右端受力。",
     [({"kind": "assembly"}, True)], None),
    ("strip-tension", "strip", "static", "这是一个方块零件，左端固定，右端受 500 N 拉力，看最大应力。",
     [({"kind": "narrow_face"}, True), ({"kind": "assembly"}, False)], None),
    ("overlap-2", "overlap", "static", "两块钢板叠在一起做成的梁，左端固定，算强度。",
     [({"kind": "overlap"}, False)], None),
]

# 留出批次：提示词 fea-geom/1 按第一次录制改过之后才写的样例（没拿来调提示词），评测里单列
HOLDOUT = [
    ("h-asm-bearing", "asm3", "static", "电机座底板、轴承座、转轴三个零件；转轴在轴承座里由轴承支着转动，轴承座焊在底板上。底板固定，转轴受 300 N 径向力，看轴承座的变形。",
     [({"kind": "assembly"}, True), ({"kind": "contact", "surface": "cylinder"}, "contact"),
      ({"kind": "contact", "bodies": ["asm__1", "asm__2"]}, "bonded")], None),
    ("h-asm-welded", "asm3", "static", "这是一个整体焊接件：底板、立座和销焊成一个零件，同一种钢，看整体刚度。",
     [({"kind": "assembly"}, False), ({"kind": "contact"}, False)], None),
    ("h-gap-spot", "gap001", "static", "两块钢板之间点焊连成一体，左端固定，右端受力。",
     [({"kind": "gap"}, "bonded")], None),
    ("h-gap-stack", "gap005", "static", "两块板叠着放，中间没粘；上板受压时看两块板之间的压力怎么分布。",
     [({"kind": "gap"}, "contact")], None),
    ("h-plate-scf", "plate_corner", "static", "看中间圆孔附近的应力集中系数，板一端固定、另一端受拉。",
     [({"kind": "small_feature"}, True)], None),
    ("h-plate-fillet-focus", "plate_holefillet", "static", "这个孔口倒了一圈小圆角，要看这圈圆角上的应力。",
     [({"kind": "small_feature"}, False)], None),
    ("h-L-global", "L2", "static", "钣金支架，看底边固定、顶边受力时的整体变形。",
     [({"kind": "thin_wall"}, True)], None),
    ("h-tube-tip", "tube", "static", "方管做成的悬臂梁，看自由端在 80 N 下的挠度，看杆件整体就行。",
     [({"kind": "member"}, True), ({"kind": "thin_wall"}, False)], None),
    ("h-frame-weld", "frame", "static", "看两根方管焊接处的焊缝应力。",
     [({"kind": "contact"}, "bonded"), ({"kind": "member"}, False), ({"kind": "thin_wall"}, False)], None),
    ("h-plate-corner-load", "plate", "static", "带孔板只在右端的一个角上受力，看孔边应力。",
     [], 1),
    ("h-strip-one-part", "strip", "static", "这个方块是一个零件，一端固定，另一端受压，看变形。",
     [({"kind": "narrow_face"}, True), ({"kind": "assembly"}, False)], None),
    ("h-two-parts", "two_apart", "static", "两块板是两个不同的零件，材料不同，分别看各自的变形。",
     [({"kind": "assembly"}, True)], None),
]


def _match(it: dict, sel: dict) -> bool:
    if it["kind"] != sel["kind"]:
        return False
    if "surface" in sel and it["detail"].get("surface") != sel["surface"]:
        return False
    if "bodies" in sel and {it["detail"]["a"]["body"], it["detail"]["b"]["body"]} != set(sel["bodies"]):
        return False
    return all(it.get(k) == v for k, v in sel.items() if k in ("body",))


def build(out: Path = OUT) -> dict:
    from analysis.fea import geomsurvey

    rows = []
    with tempfile.TemporaryDirectory() as t:
        geo = geometries(Path(t))
        cache: dict[tuple, dict] = {}
        for k, (sid, g, step, statement, sels, sym) in enumerate(SAMPLES + HOLDOUT):
            key = (g, step)
            if key not in cache:
                st = {"format": "fea-study/1", "name": g, "bodies": [{"id": i, "step_path": p, "material": "45-QT"} for i, p in geo[g]],
                      "supports": [], "loads": [], "steps": [{"id": "s1", "type": step}], "mesh": {"size_mm": MESH[g]}}
                cache[key] = geomsurvey.survey(st)
            sv = cache[key]
            ans: dict = {}
            for sel, val in sels:
                hit = [x["id"] for x in sv["items"] if _match(x, sel)]
                if not hit:
                    raise SystemExit(f"{sid}：体检单里没有 {sel}（{[x['kind'] for x in sv['items']]}）")
                for h in hit:
                    ans[h] = val
            a = {"items": ans}
            if sym is not None:
                a["symmetry"] = sym
            rows.append({"id": sid, "geometry": g, "statement": statement, "survey": sv, "answer": a,
                         **({"holdout": True} if k >= len(SAMPLES) else {})})
    data = {"about": "AI 几何准备建议评测样例（细则-F12 决定 7；tools/fea_geom_samples.py 生成，体检单由 analysis.fea.geomsurvey 跑出）",
            "samples": rows}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return data


if __name__ == "__main__":
    d = build()
    n = sum(len(s["answer"]["items"]) + ("symmetry" in s["answer"]) for s in d["samples"])
    print(f"{len(d['samples'])} 个样例、{n} 个标注项 → {OUT}")

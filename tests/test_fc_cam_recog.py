"""问渠CAM 起草识别的错（《数控编程》书第 30 章附录 F30-3，分诊 30-①②③④⑤⑧）：试件同书 fc30_driver.py。

- 30-① 孔面要绕轴整圈：型腔竖直转角 R3.4 圆角不是 Ø6.8 盲孔，也不推测成 M8 螺纹孔；
- 30-② 孔的开口看孔两端外侧是不是实体：从底面钻的盲孔不是通孔，进刀方向 −Z，不进 +Z 装夹的攻丝等工序；
- 30-③ 轴线不沿 Z 的孔写进说明（未知、没编程），不静默漏掉；
- 30-④ 平底孔的孔底归孔、不当型腔底；每块型腔底各自选刀，选不到刀只写说明、不中止起草；
- 30-⑤ 槽（两壁平行相对、至少一端开口）刀径按槽宽选，不按“窄边一半”；
- 30-⑧ 沉孔的 Ø11 圆柱不是要钻的孔，不出“没有刀”的假提示。
"""

from __future__ import annotations

import json
import math

import pytest

pytestmark = pytest.mark.freecad


def _lib():
    from analysis.cam import tools as TL

    return TL.load()


def part_h1():
    """100×60×20：A Ø10 通孔；B Ø10 平底盲孔深 6；C Ø6.8 深 12 + 118° 钻尖；D Ø6.6 通孔 + Ø11 深 6.5 沉孔；
    E Ø6.8 从底面钻的平底盲孔深 10；F Ø6 侧面孔（轴线沿 X）；G Ø8.5 通孔 + 90° 锪孔口到 Ø12"""
    import FreeCAD as App
    import Part

    V = App.Vector
    b = Part.makeBox(100, 60, 20)
    b = b.cut(Part.makeCylinder(5.0, 20, V(20, 15, 0)))
    b = b.cut(Part.makeCylinder(5.0, 6, V(50, 15, 14)))
    tip = 3.4 / math.tan(math.radians(59.0))
    b = b.cut(Part.makeCylinder(3.4, 12, V(80, 15, 8)))
    b = b.cut(Part.makeCone(0.0, 3.4, tip, V(80, 15, 8 - tip)))
    b = b.cut(Part.makeCylinder(3.3, 20, V(20, 45, 0)))
    b = b.cut(Part.makeCylinder(5.5, 6.5, V(20, 45, 13.5)))
    b = b.cut(Part.makeCylinder(3.4, 10, V(50, 45, 0)))
    b = b.cut(Part.makeCylinder(3.0, 15, V(85, 30, 10), V(1, 0, 0)))
    b = b.cut(Part.makeCylinder(4.25, 20, V(80, 45, 0)))
    b = b.cut(Part.makeCone(4.25, 6.0, 1.75, V(80, 45, 18.25)))
    return b.removeSplitter()


def part_f1():
    """100×60×20：型腔 40×30 深 8、竖直转角圆角 R3.4（正好是 Ø6.8 = M8 底孔的半径）；(75, 30) Ø8.5 通孔"""
    import FreeCAD as App
    import Part

    V = App.Vector
    b = Part.makeBox(100, 60, 20)
    pk = Part.makeBox(40, 30, 8, V(10, 10, 12))
    pk = pk.makeFillet(3.4, [e for e in pk.Edges if abs(e.BoundBox.ZLength - 8) < 1e-6])
    b = b.cut(pk)
    b = b.cut(Part.makeCylinder(4.25, 20, V(75, 30, 0)))
    return b.removeSplitter()


def block(*cuts):
    """100×60×30 的块切去轴对齐的长方体 [x0, y0, z0, x1, y1, z1]（书 30 章 P1–P8）"""
    import FreeCAD as App
    import Part

    s = Part.makeBox(100, 60, 30)
    for c in cuts:
        s = s.cut(Part.makeBox(c[3] - c[0], c[4] - c[1], c[5] - c[2], App.Vector(c[0], c[1], c[2])))
    return s.removeSplitter()


POCKET_ONLY = {"pocket": True, "profile": False, "drill": False, "holes": False, "chamfer": False}
FULL = {"pocket": True, "profile": True, "drill": True, "holes": True, "chamfer": True}


def test_corner_fillets_are_not_holes():
    """30-①：F1 的孔表只有 Ø8.5 一个；四个 R3.4 转角圆角不推测成 M8 螺纹孔"""
    from freecad_addon.fc import cam_doc

    shape = part_f1()
    hs = cam_doc.mill_holes(shape)
    assert [(h["x"], h["y"], h["d"]) for h in hs] == [(75.0, 30.0, 8.5)]
    p = cam_doc.mill_plan(shape, _lib(), "P", **FULL)
    assert not [n for n in p["notes"] if "M8" in n], p["notes"]
    assert [c["title"] for c in p["card"]][:3] == ["铣型腔", "铣外轮廓", "钻孔 Ø8.5"]


def test_open_end_and_approach_direction():
    """30-②：E 孔（底面钻的 Ø6.8 盲孔）不是通孔，只在 −Z 开口；顶面进刀的孔照旧；
    攻丝、铣螺纹工序里没有 E 孔，说明里写“从底面进刀、翻面装夹”"""
    from freecad_addon.fc import cam_doc

    shape = part_h1()
    hs = {(h["x"], h["y"]): h for h in cam_doc.mill_holes(shape)}
    e = hs[(50.0, 45.0)]
    assert not e["through"] and e["open_ends"] == ["-Z"] and e["approach"] == "-Z"
    assert e["z_bottom"] == pytest.approx(0.0) and e["z_top"] == pytest.approx(10.0)
    a, b, c = hs[(20.0, 15.0)], hs[(50.0, 15.0)], hs[(80.0, 15.0)]
    assert a["through"] and a["open_ends"] == ["+Z", "-Z"] and a["approach"] == "+Z"
    assert not b["through"] and b["open_ends"] == ["+Z"] and b["z_bottom"] == pytest.approx(14.0)
    assert not c["through"] and c["open_ends"] == ["+Z"] and c["tip"]["angle"] == pytest.approx(118.0, abs=0.01)
    for ho in cam_doc.hole_ops(shape, _lib()):
        assert all((x, y) != (50.0, 45.0) for x, y, *_ in ho["holes"]), ho
    taps = [ho for ho in cam_doc.hole_ops(shape, _lib()) if ho["kind"] == "tap"]
    m8 = next(ho for ho in taps if ho["d"] == 8.0)
    assert [(x, y) for x, y, *_ in m8["holes"]] == [(80.0, 15.0)]
    p = cam_doc.mill_plan(shape, _lib(), "P", **FULL)
    assert any("Ø6.8（50, 45）只在底面开口" in n and "没编程" in n for n in p["notes"]), p["notes"]


def test_side_hole_is_reported():
    """30-③：轴线沿 X 的 Ø6 孔不在 +Z 孔表里，但在 side_holes 里，说明里写“未知……没编程”"""
    from freecad_addon.fc import cam_doc

    shape = part_h1()
    assert all(h["d"] != pytest.approx(6.0) for h in cam_doc.mill_holes(shape))
    sh = cam_doc.side_holes(shape)
    assert len(sh) == 1 and sh[0]["axis"] == "X" and sh[0]["d"] == pytest.approx(6.0)
    assert sh[0]["point"][1:] == pytest.approx([30.0, 10.0])
    p = cam_doc.mill_plan(shape, _lib(), "P", **FULL)
    assert any(n.startswith("未知：孔 Ø6（轴线沿 X") and "没编程" in n for n in p["notes"]), p["notes"]


def test_hole_bottom_is_not_a_pocket_and_draft_continues():
    """30-④⑧：H1 勾“型腔”也能起草（以前 B 孔孔底当型腔底，刀径上限 5，整份起草中止）；B 孔由 DR10 钻；
    沉孔 Ø11 不出“没有刀、没编程”的假提示"""
    from freecad_addon.fc import cam_doc, cam_fc

    shape = part_h1()
    assert cam_fc.pocket_floors(shape, shape.BoundBox.ZMax) == []
    p = cam_doc.mill_plan(shape, _lib(), "P", **FULL)
    titles = [c["title"] for c in p["card"]]
    assert "铣型腔" not in titles and "钻孔 Ø10" in titles, titles
    assert [c["tool"] for c in p["card"] if c["title"] == "钻孔 Ø10"] == ["DR10"]
    assert not [n for n in p["notes"] if "Ø11" in n], p["notes"]
    assert "铣沉孔 Ø11" in titles and "锪孔口 Ø12×90°" in titles


def test_each_pocket_chooses_its_own_tool():
    """30-④⑤：通槽 P2、盲槽 P3 宽 10 → 铣槽，刀径小于槽宽（EM6），不再中止；P8 台阶底（窄边 20）用 EM10、
    台阶底上的盲槽用 EM6，两道工序各点选自己的面；封闭型腔 P4 照旧 EM10、不点选"""
    from freecad_addon.fc import cam_doc

    lib = _lib()
    for cuts in ([[0, 25, 20, 100, 35, 30]], [[0, 25, 20, 60, 35, 30]]):
        shape = block(*cuts)
        fl = cam_doc.floor_kind(shape, "Face4")
        assert fl == {"kind": "slot" if cuts[0][3] == 100 else "blind_slot", "width": 10.0}
        p = cam_doc.mill_plan(shape, lib, "P", **POCKET_ONLY)
        assert [(c["title"], c["tool"]) for c in p["card"]] == [("铣槽 宽 10", "EM6")]
        assert "faces" not in p["ops"][0]                          # 全部型腔底就这一块：不点选
    p4 = cam_doc.mill_plan(block([30, 15, 20, 70, 45, 30]), lib, "P", **POCKET_ONLY)
    assert [(c["title"], c["tool"]) for c in p4["card"]] == [("铣型腔", "EM10")] and "faces" not in p4["ops"][0]
    shape = block([0, 0, 20, 100, 20, 30], [40, 0, 10, 50, 20, 20])
    p = cam_doc.mill_plan(shape, lib, "P", **POCKET_ONLY)
    got = [(c["title"], c["tool"], sorted(o["faces"])) for o, c in zip(p["ops"], p["card"], strict=True)]
    assert got[0][:2] == ("铣型腔", "EM10") and len(got[0][2]) == 2, got
    assert got[1][:2] == ("铣槽 宽 10", "EM6") and len(got[1][2]) == 1, got
    assert cam_doc.floor_kind(shape, got[1][2][0]) == {"kind": "blind_slot", "width": 10.0}
    assert {cam_doc.floor_kind(shape, f)["kind"] for f in got[0][2]} == {"pocket"}    # 台阶：一面是壁
    assert not p["notes"]


def test_pocket_without_tool_is_noted_not_fatal():
    """30-④(c)：Ø6 是库里最小的平底刀；窄边 8 的封闭型腔（要刀径 ≤ 4）只写进说明，旁边 40×30 的型腔照常起草"""
    from freecad_addon.fc import cam_doc

    shape = block([10, 10, 20, 50, 40, 30], [60, 10, 20, 68, 40, 30])
    p = cam_doc.mill_plan(shape, _lib(), "P", **POCKET_ONLY)
    assert [(c["title"], c["tool"]) for c in p["card"]] == [("铣型腔", "EM10")]
    assert len(p["ops"][0]["faces"]) == 1
    assert len(p["notes"]) == 1 and "底面窄边 8" in p["notes"][0] and "没编程" in p["notes"][0], p["notes"]


def test_draft_slot_on_step_selects_faces():
    """起草进 FreeCAD 作业：P8 的两道型腔工序各点选自己的底面；台阶底上的盲槽 EM6 的刀路刀心在槽里（X 43–47）"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("camslot")
    try:
        m = doc.addObject("Part::Feature", "P8")
        m.Shape = block([0, 0, 20, 100, 20, 30], [40, 0, 10, 50, 20, 20])
        doc.recompute()
        job = CO.new_job(doc, m, "mill", post="fanuc")
        job.ToolLengths = json.dumps({"EM10": 120, "EM6": 110})
        CO.draft(job)
        s = CO.setups(job)[0]
        pk = [o for o in CO.ops(s) if o.OpKind == "pocket"]
        assert [o.ToolId for o in pk] == ["EM10", "EM6"]
        assert [len([x for _o, subs in o.Geometry for x in subs]) for o in pk] == [2, 1]
        cut = [x for x in json.loads(pk[1].Moves) if x["t"] == "feed" and "x" in x]
        assert cut and all(43 - 1e-6 <= x["x"] <= 47 + 1e-6 for x in cut)
        assert min(x["z"] for x in cut if "z" in x) == pytest.approx(-20.0)
    finally:
        App.closeDocument(doc.Name)

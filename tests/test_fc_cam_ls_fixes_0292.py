"""ADR-0292：wenquest-cad 平缝机全流程实战查出的问渠CAM 两处错（卡点 22、24）。

- ① 车削读轴段：台阶圆角、倒角占的长度不扣，段长量到台阶面（上轴 LS-101：22 / 10 / 215 / 10 / 40，原来读成 21.5 / 9.2 / 215 / 9.2 / 39.5）；
- ② 铣削起草：同轴沉孔先铣，钻孔 / 螺旋铣孔从沉孔底起（原来沉孔排在最后，螺旋铣孔快移扎进没铣的料）。
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.freecad

SEGS = [(10, 22), (12, 10), (16, 215), (12, 10), (10, 40)]      # 同 wenquest-cad 上轴 LS-101（33.11）


def _upper_shaft():
    """轴线沿 Z、右端 Z 最大：Ø10 → Ø12 → Ø16 → Ø12 → Ø10；台阶内角 R0.5 四处，两端外缘 C0.5，Ø10 → Ø12 台阶外缘 C0.3。"""
    import FreeCAD as App
    import Part

    V = App.Vector
    z, sh = 0.0, None
    zs = [0.0]
    for d, L in SEGS:
        c = Part.makeCylinder(d / 2, L, V(0, 0, z))
        sh = c if sh is None else sh.fuse(c)
        z += L
        zs.append(z)
    sh = sh.removeSplitter()

    def circ(r, zz):
        return [e for e in sh.Edges if type(e.Curve).__name__ == "Circle" and abs(e.Curve.Radius - r) < 1e-6
                and abs(e.Curve.Center.z - zz) < 1e-6]

    sh = sh.makeFillet(0.5, circ(5, zs[1]) + circ(6, zs[2]) + circ(6, zs[3]) + circ(5, zs[4]))

    def circ2(r, zz):
        return [e for e in sh.Edges if type(e.Curve).__name__ == "Circle" and abs(e.Curve.Radius - r) < 1e-6
                and abs(e.Curve.Center.z - zz) < 1e-6]

    sh = sh.makeChamfer(0.5, circ2(5, zs[0]) + circ2(5, zs[5]))
    sh = sh.makeChamfer(0.3, [e for zz in (zs[1], zs[4]) for e in sh.Edges if type(e.Curve).__name__ == "Circle"
                              and abs(e.Curve.Radius - 6) < 1e-6 and abs(e.Curve.Center.z - zz) < 1e-6])
    return sh


def test_turn_segments_measured_to_shoulders():
    from freecad_addon.fc import cam_doc

    ft = cam_doc.turn_features(_upper_shaft())
    assert [d for d, _L in ft["segments"]] == [10, 12, 16, 12, 10]
    assert [L for _d, L in ft["segments"]] == pytest.approx([22, 10, 215, 10, 40], abs=1e-6)
    assert sum(L for _d, L in ft["segments"]) == pytest.approx(297, abs=1e-6)
    assert "profile" in ft                                  # 有圆角、中间倒角：按截面轮廓车（ADR-0106 Q3a）


def test_turn_segments_plain_shaft_unchanged():
    """没有圆角倒角的台阶轴：和原来一样"""
    import FreeCAD as App
    import Part

    sh = Part.makeCylinder(10, 30, App.Vector(0, 0, 0)).fuse(Part.makeCylinder(6, 20, App.Vector(0, 0, 30))).removeSplitter()
    from freecad_addon.fc import cam_doc

    assert cam_doc.turn_features(sh)["segments"] == [[20, 30], [12, 20]]


def _cbore_block():
    """60×40×20：Ø12 通孔 + 同轴 Ø16 深 6 沉孔（刀具库没有 Ø12 钻头 → 螺旋铣孔），Ø10 通孔 + Ø16 深 6 沉孔（有 Ø10 钻头）"""
    import FreeCAD as App
    import Part

    V = App.Vector
    b = Part.makeBox(60, 40, 20)
    b = b.cut(Part.makeCylinder(6, 20, V(15, 20, 0))).cut(Part.makeCylinder(8, 6, V(15, 20, 14)))
    b = b.cut(Part.makeCylinder(5, 20, V(45, 20, 0))).cut(Part.makeCylinder(8, 6, V(45, 20, 14)))
    return b.removeSplitter()


def test_cbore_milled_before_coaxial_hole():
    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_doc

    plan = cam_doc.mill_plan(_cbore_block(), TL.load(), "P", pocket=False, profile=False, chamfer=False)
    kinds = [o["type"] for o in plan["ops"]]
    assert "cbore" in kinds and "helix" in kinds
    first_hole = min(i for i, k in enumerate(kinds) if k in ("helix", "drill", "spot"))
    assert kinds.index("cbore") < first_hole                # 沉孔排在点钻、钻孔、螺旋铣孔前
    hx = next(o for o in plan["ops"] if o["type"] == "helix")
    (x, y, ze, depth), = hx["holes"]
    assert (x, y) == pytest.approx((15, 20))
    assert ze == pytest.approx(-6.0)                        # 从沉孔底起刀
    assert depth == pytest.approx(14.5)                     # 到底再铣透 0.5
    sp = [o for o in plan["ops"] if o["type"] == "spot"]
    for o in sp:                                            # 点钻也点在沉孔底，不在空中
        for hx_, hy_, hz_ in o["holes"]:
            if (round(hx_), round(hy_)) in ((15, 20), (45, 20)):
                assert hz_ == pytest.approx(-6.0)


def test_cbore_not_milled_drill_from_top():
    """不铣孔特征（holes = False）时沉孔没铣：螺旋铣孔从顶面起，不在空料里快移"""
    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_doc

    plan = cam_doc.mill_plan(_cbore_block(), TL.load(), "P", pocket=False, profile=False, chamfer=False, holes=False)
    assert "cbore" not in [o["type"] for o in plan["ops"]]
    hx = next(o for o in plan["ops"] if o["type"] == "helix")
    (_x, _y, ze, depth), = hx["holes"]
    assert ze == pytest.approx(0.0)
    assert depth == pytest.approx(20.5)

"""ADR-0286：铣削毛坯按模型（铸锻件、上一道工序的工件、圆棒）（对标清单 H8）"""
import json
import types

import numpy as np
import pytest

pytestmark = pytest.mark.freecad


def _part_and_casting():
    """零件：100 × 80 × 20 底座 + 中间 60 × 40 × 10 凸台（顶面 Z30）；铸件 = 零件各面放大 3 mm（尖角）"""
    import FreeCAD
    import Part

    part = Part.makeBox(100, 80, 20).fuse(Part.makeBox(60, 40, 10, FreeCAD.Vector(20, 20, 20))).removeSplitter()
    casting = part.makeOffsetShape(3.0, 0.01, join=2)
    return part, casting


def _job(part, casting, **kw):
    bb = part.BoundBox
    pd = json.dumps({"stock": {"box": [bb.XMin, bb.YMin, bb.XMax, bb.YMax], "top": 0.0, "height": bb.ZLength},
                     "z_top": bb.ZMax})
    return types.SimpleNamespace(PartData=pd, StockTop=kw.get("top", 0.0), StockSide=kw.get("side", 0.0), StockBottom=0.0,
                                 StockModel=types.SimpleNamespace(Shape=casting) if casting is not None else None,
                                 Model=types.SimpleNamespace(Shape=part))


def test_stock_model_box_top_and_sim_heights():
    """毛坯模型：mill_stock 取铸件包围盒、stock_top = 3；整机仿真初始高度图凸台上 3、台阶上 −7、铸件外面是空气"""
    from analysis.cam import sim as SM
    from freecad_addon.fc import cam_objects as CO
    from tests.verification import record

    part, casting = _part_and_casting()
    job = _job(part, casting, top=1.0, side=12.0)
    st = CO.mill_stock(job)
    assert st["box"] == pytest.approx([-3.0, -3.0, 103.0, 83.0], abs=1e-6)
    assert st["height"] == pytest.approx(33.0, abs=1e-6)
    assert CO.stock_top(job) == pytest.approx(3.0, abs=1e-6)               # 面铣余量 1 不用
    lo, hi = CO.stock_work(job)
    assert lo == pytest.approx((-3.0, -3.0, -33.0), abs=1e-6) and hi == pytest.approx((103.0, 83.0, 3.0), abs=1e-6)
    assert set(CO._stock_offsets(job)) == {"stock_shape"}
    assert CO._stock_wider(job)

    tris = CO._part_triangles(casting, 30.0)
    s = SM.simulate_mill({"moves": []}, {"box": st["box"], "top": 3.0, "top_triangles": tris}, {1: {"kind": "endmill", "d": 10.0}},
                         h=0.5)
    X, Y = np.meshgrid(np.asarray(s["x"]), np.asarray(s["y"]), indexing="ij")
    H = s["H"]
    boss = (X > 18) & (X < 82) & (Y > 18) & (Y < 62)
    step = ((X > -2.5) & (X < 102.5) & (Y > -2.5) & (Y < 82.5)) & ~((X > 16) & (X < 84) & (Y > 16) & (Y < 64))
    air = (X < -3.5) | (X > 103.5) | (Y < -3.5) | (Y > 83.5)
    dev = max(float(np.abs(H[boss] - 3.0).max()), float(np.abs(H[step] + 7.0).max()))
    assert dev < 1e-6
    assert float(H[air].max()) < -1e5
    record(("毛坯模型（铸件放大 3 mm）：仿真初始高度图与铸件顶面的最大偏差", "Stock model (casting +3 mm): max deviation of the initial heightmap from the casting top"),
           dev, 0.0, tol=1e-6, rel=False, unit="mm", formula="≤ 1e-6")


def test_no_stock_model_is_unchanged():
    from freecad_addon.fc import cam_objects as CO

    part, _ = _part_and_casting()
    job = _job(part, None, top=1.0, side=12.0)
    assert CO.stock_model(job) is None and CO.stock_top(job) == 1.0
    assert CO.mill_stock(job)["box"] == pytest.approx([-12.0, -12.0, 112.0, 92.0])
    assert CO._stock_offsets(job) == {"stock_side": 12.0}


def test_program_with_stock_model():
    """program 带毛坯模型：毛坯范围 = 铸件包围盒、顶面余量 3；外轮廓分圈按铸件截面一圈就够（长方体四周 12 是 3 圈），
    最低铣到零件底面；模型没盖住零件报错"""
    import FreeCAD
    import Part

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc

    part, casting = _part_and_casting()
    assert cam_fc.contour_offsets(casting, part, 10.0, 4.0) == [0.0]
    box12 = Part.makeBox(124, 104, 30, FreeCAD.Vector(-12, -12, 0))
    assert len(cam_fc.contour_offsets(box12, part, 10.0, 4.0)) == 3
    spec = {"type": "profile", "tool": TL.get(TL.load(), "EM10"), "number": 1, "rpm": 4000, "feed_mm_min": 1500,
            "plunge_mm_min": 500, "step_down_mm": 5.0}
    p, st = cam_fc.program(part, [spec], stock_shape=casting)
    assert st["box"] == pytest.approx([-3.0, -3.0, 103.0, 83.0], abs=1e-6)
    assert st["top"] == pytest.approx(3.0, abs=1e-6) and st["height"] == pytest.approx(36.0, abs=1e-6)
    zs = [m["z"] for m in p["ops"][0]["moves"] if "z" in m]
    assert min(zs) > -30.0 - 1e-3
    small = Part.makeBox(90, 80, 30)
    with pytest.raises(cam_fc.CamFcError, match="毛坯模型"):
        cam_fc.program(part, [spec], stock_shape=small)

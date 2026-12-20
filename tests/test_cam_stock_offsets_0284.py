"""ADR-0284：铣削毛坯四周、底面余量 + 外轮廓按毛坯余量自动分圈（对标清单 H8、A3）"""
import json
import types

import numpy as np
import pytest

BASE = {"type": "profile", "number": 1, "rpm": 4000, "feed_mm_min": 1500, "plunge_mm_min": 500, "step_down_mm": 5.0}


def _sim(mv, box):
    from analysis.cam import sim as SM

    segs, p = [], None
    for m in mv:
        if "x" in m:
            q = [m["x"], m["y"], m["z"]]
            if p is not None and m["t"] != "rapid":
                segs.append({"t": "feed", "tool": 1, "a": p, "b": q, "line": 1, "f": 1000.0})
            p = q
    s = SM.simulate_mill({"moves": segs}, {"box": box, "top": 0.0}, {1: {"kind": "endmill", "d": 10.0}}, h=0.25)
    X, Y = np.meshgrid(np.asarray(s["x"]), np.asarray(s["y"]), indexing="ij")
    return s["H"], X, Y


def test_mill_stock_and_stock_work():
    """mill_stock、stock_work 按四周 / 底面余量放大；余量 0（或旧文档没有这两个属性）与原来一样"""
    from freecad_addon.fc import cam_objects as CO

    pd = json.dumps({"stock": {"box": [0.0, 0.0, 100.0, 80.0], "top": 0.0, "height": 20.0}, "z_top": 20.0})
    job = types.SimpleNamespace(PartData=pd, StockTop=1.0, StockSide=12.0, StockBottom=3.0)
    st = CO.mill_stock(job)
    assert st["box"] == [-12.0, -12.0, 112.0, 92.0] and st["height"] == 23.0
    assert CO.stock_work(job) == ((-12.0, -12.0, -23.0), (112.0, 92.0, 1.0))
    assert CO._stock_offsets(job) == {"stock_side": 12.0, "stock_bottom": 3.0}
    old = types.SimpleNamespace(PartData=pd, StockTop=0.0)
    assert CO.mill_stock(old)["box"] == [0.0, 0.0, 100.0, 80.0] and CO.mill_stock(old)["height"] == 20.0
    assert CO.stock_work(old) == ((0.0, 0.0, -20.0), (100.0, 80.0, 0.0))
    assert CO._stock_offsets(old) == {}


@pytest.mark.freecad
def test_contour_passes_clear_stock_side():
    """100 × 80 × 20 方块，毛坯四周余量 12、底面余量 3，φ10 外轮廓（行距 40 % = 4）：
    分 3 圈（偏置 8、4、0），毛坯范围内零件外面全部铣到 −20，不往下铣进底面余量，零件无过切；余量 0 时与原来一样"""
    import FreeCAD  # noqa: F401  先载 FreeCAD 再载 Part
    import Part

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc
    from tests.verification import record

    shape = Part.makeBox(100, 80, 20)
    spec = {**BASE, "tool": TL.get(TL.load(), "EM10")}
    plain, _ = cam_fc.program(shape, [spec])
    same, _ = cam_fc.program(shape, [spec], stock_side=0.0)
    assert same["ops"][0]["moves"] == plain["ops"][0]["moves"]

    p, st = cam_fc.program(shape, [spec], stock_side=12.0, stock_bottom=3.0)
    assert st["box"] == [-12.0, -12.0, 112.0, 92.0] and abs(st["height"] - 23.0) < 1e-9
    mv = p["ops"][0]["moves"]
    assert min(m["z"] for m in mv if "z" in m) > -20.0 - 1e-3      # 铣到零件底面为止
    H, X, Y = _sim(mv, st["box"])
    part = (X > 0) & (X < 100) & (Y > 0) & (Y < 80)
    inb = (X > -12.0) & (X < 112.0) & (Y > -12.0) & (Y < 92.0)        # 毛坯范围（仿真网格比毛坯大，外面是 −1e6）
    out = inb & ~((X > -0.3) & (X < 100.3) & (Y > -0.3) & (Y < 80.3))
    left = float(np.abs(H[out] + 20.0).max())
    assert left < 0.01
    assert float(H[part].min()) >= -0.02
    assert len(mv) > 2 * len(plain["ops"][0]["moves"])
    record(("外轮廓按毛坯余量分圈：四周余量 12 时毛坯外圈与 −20 的最大偏差", "Contour passes for stock side offset: max deviation of the stock ring from −20 with 12 mm side stock"),
           left, 0.0, tol=0.01, rel=False, unit="mm", formula="≤ 0.01")


@pytest.mark.freecad
def test_contour_offsets_count_and_l_notch():
    """分圈数：方块四周 12 → 偏置 [8, 4, 0]（毛坯角离零件角 12√2 ≈ 17，最外一圈 8 + 刀径 10 盖住）；
    L 形零件（60 × 40 去掉 30 × 20 的角）四周余量 15：缺口里的料也铣掉，只剩内角 R5 够不到的那一点"""
    import FreeCAD
    import Part

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc

    box = Part.makeBox(100, 80, 20)
    stock = Part.makeBox(124, 104, 23, FreeCAD.Vector(-12, -12, -3))
    assert cam_fc.contour_offsets(stock, box, 10.0, 4.0) == [8.0, 4.0, 0.0]
    assert cam_fc.contour_offsets(Part.makeBox(100, 80, 20), box, 10.0, 4.0) == [0.0]
    assert cam_fc.contour_offsets(stock, box, 10.0, 4.0, allow=0.3) == pytest.approx([8.3, 4.3, 0.3])

    shape = Part.makeBox(60, 40, 20).cut(Part.makeBox(30, 20, 20, FreeCAD.Vector(30, 20, 0)))
    p, st = cam_fc.program(shape, [{**BASE, "tool": TL.get(TL.load(), "EM10")}], stock_side=15.0)
    H, X, Y = _sim(p["ops"][0]["moves"], st["box"])
    part = ((X > 0) & (X < 60) & (Y > 0) & (Y < 20)) | ((X > 0) & (X < 30) & (Y > 0) & (Y < 40))
    near = (((X > -0.3) & (X < 60.3) & (Y > -0.3) & (Y < 20.3)) | ((X > -0.3) & (X < 30.3) & (Y > -0.3) & (Y < 40.3))
            | ((X > 29.5) & (X < 33) & (Y > 19.5) & (Y < 23)))     # 内角 R5 够不到的那一点
    notch = (X > 31) & (X < 75) & (Y > 21) & (Y < 55) & ~near
    assert float(np.abs(H[notch] + 20.0).max()) < 0.01
    inb = (X > -15.0) & (X < 75.0) & (Y > -15.0) & (Y < 55.0)
    assert float(np.abs(H[inb & ~near] + 20.0).max()) < 0.01
    assert float(H[part].min()) >= -0.02


@pytest.mark.freecad
def test_face_mill_covers_enlarged_stock():
    """面铣（顶面余量 1）按放大后的毛坯走：四周余量 12 的毛坯顶面全部铣到 0"""
    import FreeCAD  # noqa: F401  先载 FreeCAD 再载 Part
    import Part

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc

    shape = Part.makeBox(100, 80, 20)
    spec = {"type": "face", "tool": TL.get(TL.load(), "EM10"), "number": 1, "rpm": 4000, "feed_mm_min": 1500,
            "plunge_mm_min": 500, "step_down_mm": 1.0, "step_over_pct": 70}
    p, st = cam_fc.program(shape, [spec], stock_top=1.0, stock_side=12.0)
    box = st["box"]
    from analysis.cam import sim as SM

    segs, q0 = [], None
    for m in p["ops"][0]["moves"]:
        if "x" in m:
            q = [m["x"], m["y"], m["z"]]
            if q0 is not None and m["t"] != "rapid":
                segs.append({"t": "feed", "tool": 1, "a": q0, "b": q, "line": 1, "f": 1000.0})
            q0 = q
    s = SM.simulate_mill({"moves": segs}, {"box": box, "top": 1.0}, {1: {"kind": "endmill", "d": 10.0}}, h=0.5)
    X, Y = np.meshgrid(np.asarray(s["x"]), np.asarray(s["y"]), indexing="ij")
    inb = (X > box[0] + 0.5) & (X < box[2] - 0.5) & (Y > box[1] + 0.5) & (Y < box[3] - 0.5)
    assert float(s["H"][inb].max()) < 0.01
    assert float(s["H"][inb].min()) > -0.01

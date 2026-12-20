"""ADR-0283：型腔底面、侧壁分开精修——开粗多留精修量，再单铣一层底面、沿壁（含岛屿四周）精修一圈（对标清单 A2）"""
import numpy as np
import pytest

BOX = (0, 0, 100, 80)


def _sim(mv):
    from analysis.cam import sim as SM

    segs, p = [], None
    for m in mv:
        if "x" in m:
            q = [m["x"], m["y"], m["z"]]
            if p is not None and m["t"] != "rapid":
                segs.append({"t": "feed", "tool": 1, "a": p, "b": q, "line": 1, "f": 1000.0})
            p = q
    s = SM.simulate_mill({"moves": segs}, {"box": BOX, "top": 0.0}, {1: {"kind": "endmill", "d": 10.0}}, h=0.2)
    X, Y = np.meshgrid(np.asarray(s["x"]), np.asarray(s["y"]), indexing="ij")
    return s["H"], X, Y


@pytest.mark.freecad
def test_pocket_finish_floor_wall():
    """100 × 80 × 30 方块，60 × 40 深 15 的方腔，中间 10 × 10 凸台到顶面；φ10，层深 3：
    不精修、只开粗（余量 0.5 / 0.3）、分开精修（侧壁 0.5、底面 0.3）、分开精修 + 最终余量（0.2 / 0.1，侧壁精修每层 5）四种比较"""
    import FreeCAD
    import Part

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc
    from tests.verification import record

    shape = (Part.makeBox(100, 80, 30).cut(Part.makeBox(60, 40, 15, FreeCAD.Vector(20, 20, 15)))
             .fuse(Part.makeBox(10, 10, 15, FreeCAD.Vector(45, 35, 15))).removeSplitter())
    base = {"type": "pocket", "tool": TL.get(TL.load(), "EM10"), "number": 1, "rpm": 4000, "feed_mm_min": 1500,
            "plunge_mm_min": 500, "step_down_mm": 3.0, "step_over_pct": 40}
    fin = {"wall_mm": 0.5, "floor_mm": 0.3}

    def run(spec):
        p, _ = cam_fc.program(shape, [spec])
        H, X, Y = _sim(p["ops"][0]["moves"])
        isl = (X > 45) & (X < 55) & (Y > 35) & (Y < 45)
        inp = (X > 20) & (X < 80) & (Y > 20) & (Y < 60) & ~isl
        part = np.where(inp, -15.0, 0.0)
        inb = (X >= BOX[0]) & (X <= BOX[2]) & (Y >= BOX[1]) & (Y <= BOX[3])
        floor = inp & (X > 27) & (X < 73) & (Y > 27) & (Y < 53) & ~((X > 38) & (X < 62) & (Y > 28) & (Y < 52))
        wall = inp & (((X > 20.25) & (X < 20.45)) | ((X > 79.55) & (X < 79.75))) & (Y > 26) & (Y < 54)   # 离外壁 0.25 ~ 0.45
        iwall = inp & (X > 44.55) & (X < 44.75) & (Y > 37) & (Y < 43)                                     # 离凸台 0.25 ~ 0.45
        return {"n": len(p["ops"][0]["moves"]), "floor": H[floor], "wall": float(H[wall].max()), "iwall": float(H[iwall].max()),
                "left": float((H[inp] > part[inp] + 0.01).mean()), "gouge": float((H - part)[inb].min()),
                "isl_top": float(H[isl & (X > 45.5) & (X < 54.5) & (Y > 35.5) & (Y < 44.5)].min())}

    plain = run(base)
    rough = run({**base, "allow_side": 0.5, "allow_floor": 0.3})       # = 分开精修时的开粗那一段
    both = run({**base, "finish": fin})
    final = run({**base, "finish": {**fin, "wall_step_down_mm": 5.0}, "allow_side": 0.2, "allow_floor": 0.1})   # 侧壁分 3 层
    print({k: {a: (round(float(b.max()), 3) if isinstance(b, np.ndarray) else b) for a, b in v.items()}
           for k, v in (("plain", plain), ("rough", rough), ("both", both), ("final", final))})

    # 只开粗：底面停在 −14.7，贴壁 0.5 一条没碰
    assert abs(float(rough["floor"].max()) + 14.7) < 0.01 and abs(float(rough["floor"].min()) + 14.7) < 0.01
    assert rough["wall"] > -1e-6 and rough["iwall"] > -1e-6
    # 分开精修：底面全部 −15，外壁、凸台四周铣到，剩料与不精修一样只在内角；无过切，凸台顶面没碰
    assert float(np.abs(both["floor"] + 15.0).max()) < 0.01
    assert both["wall"] < -14.99 and both["iwall"] < -14.99
    assert abs(both["left"] - plain["left"]) < 0.002 and both["left"] < 0.02
    assert both["gouge"] >= -0.02 and both["isl_top"] > -1e-6
    assert both["n"] > plain["n"]
    record(("型腔底壁分开精修：精修后底面与 −15 的最大偏差", "Pocket floor/wall finishing: max floor deviation from −15 after finishing"),
           float(np.abs(both["floor"] + 15.0).max()), 0.0, tol=0.01, rel=False, unit="mm", formula="≤ 0.01")
    # 精修 + 最终余量：底面停在 −14.9，侧壁留 0.2（离壁 0.25 ~ 0.45 那一条铣到底）
    assert float(np.abs(final["floor"] + 14.9).max()) < 0.01
    assert final["wall"] < -14.89 and final["iwall"] < -14.89
    assert final["gouge"] >= -0.02


@pytest.mark.freecad
def test_finish_off_is_unchanged():
    """精修量只给一个、或都是 0：与原来的一道工序完全一样"""
    import FreeCAD
    import Part

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_fc

    shape = Part.makeBox(100, 80, 30).cut(Part.makeBox(60, 40, 15, FreeCAD.Vector(20, 20, 15)))
    base = {"type": "pocket", "tool": TL.get(TL.load(), "EM10"), "number": 1, "rpm": 4000, "feed_mm_min": 1500,
            "plunge_mm_min": 500, "step_down_mm": 3.0, "step_over_pct": 40}
    assert cam_fc.finish_of({"finish": {"wall_mm": 0.5}}) is None
    assert cam_fc.finish_of({"finish": {"wall_mm": 0.5, "floor_mm": 0.0}}) is None
    assert cam_fc.finish_of({"finish": {"wall_mm": 0.5, "floor_mm": 0.3, "wall_step_down_mm": 5}}) == \
        {"wall_mm": 0.5, "floor_mm": 0.3, "wall_step_down_mm": 5.0}
    a, _ = cam_fc.program(shape, [base])
    b, _ = cam_fc.program(shape, [{**base, "finish": {"wall_mm": 0.5, "floor_mm": 0.0}}])
    assert a["ops"][0]["moves"] == b["ops"][0]["moves"]

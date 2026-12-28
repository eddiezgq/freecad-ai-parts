"""ADR-0352：按链铣轮廓三维链——偏置刀路防过切、分层下压"""

import json

import pytest

from tests.test_cam_chain_3d_0347 import _cut, _job, _slope, _sloped, _spec
from tests.verification import record, record_verdict


def test_trace3d_layers():
    """chain_trace3d 分层：封闭链在起点直接下到下一层；开放链层间抬到链最高处 + 2、回起点再下刀"""
    from analysis.cam import paths as P

    sq = [(0, 0, -1), (10, 0, -1), (10, 5, -1)]
    mv = P.chain_trace3d([{"pts": sq, "closed": True, "layers": [sq, [(x, y, z - 1) for x, y, z in sq]]}], 0.0, 600.0, 200.0)
    i = next(k for k, m in enumerate(mv) if k > 4 and m.get("z") == -2.0)
    assert mv[i] == {"t": "feed", "x": 0.0, "y": 0.0, "z": -2.0, "f": 200.0} and mv[i - 1]["x"] == 0.0 and mv[i - 1]["z"] == -1.0
    assert sum(m["t"] == "rapid" for m in mv) == 3
    ln = [(0, 0, 1), (10, 0, -1)]
    mv = P.chain_trace3d([{"pts": ln, "closed": False, "layers": [ln, [(x, y, z - 1) for x, y, z in ln]]}], 0.0, 600.0, 200.0)
    r = [m for m in mv if m["t"] == "rapid"]
    assert (r[2]["x"], r[2]["z"]) == (10.0, 3.0) and (r[3]["x"], r[3]["z"]) == (0.0, 3.0)   # 链最高 z1 + 2
    assert mv[-1]["t"] == "rapid" and mv[-1]["z"] == 5.0


@pytest.mark.freecad
def test_fc_guard_on_slope():
    """前斜棱（y = 0）左右各偏刀具半径 5、下压 1：在零件上方那侧（y = +5）平底刀落在斜面上，刀尖抬到
    z = −max(x − 4.99, 0) / 6（斜面最高点在刀盘靠 x 小的一边，收 0.01）；在零件外那侧照原样 z = −x/6 − 1、注释“不碰零件”"""
    from freecad_addon.fc import cam_chain as C

    sh = _slope()
    e = _sloped(sh, 0.0)
    got = {}
    for side in ("left", "right"):
        mv = C.moves(sh, _spec(e, chain_side=side, chain_depth=1.0), 20.0, 20.0)
        got[side] = (mv[0]["text"], _cut(mv))
    ins = next(s for s in got if got[s][1][0]["y"] > 0)
    out = "left" if ins == "right" else "right"
    txt, f = got[ins]
    err = max(abs(m["z"] - (-max(m["x"] - 4.99, 0.0) / 6)) for m in f)
    assert err < 1e-6 and "防过切" in txt and "抬高" in txt
    assert max(abs(f[k + 1]["x"] - f[k]["x"]) for k in range(len(f) - 1)) <= 1.25 + 1e-9     # 加密到 R/4
    record(("三维链防过切：刀尖落在斜面上的 Z 偏差", "3D chain gouge guard: tip Z on the slope error"), err, 0.0,
           tol=1e-6, rel=False, unit="mm")
    txt, f = got[out]
    assert "不碰零件" in txt and max(abs(m["z"] - (-m["x"] / 6 - 1)) for m in f) < 1e-6
    record_verdict(("三维链防过切：零件外那侧不误抬", "3D chain gouge guard: no false lift on the free side"), "pass", "pass")


@pytest.mark.freecad
def test_fc_layers_on_chain():
    """链上、下压 3、每层 1 → 分 3 层，各层刀尖比边低 1 / 2 / 3；开放链层间抬刀回起点"""
    from freecad_addon.fc import cam_chain as C

    sh = _slope()
    e = _sloped(sh, 0.0)
    mv = C.moves(sh, _spec(e, chain_depth=3.0, chain_step3d=1.0), 20.0, 20.0)
    assert "分 3 层" in mv[0]["text"]
    plunges = [m for m in mv if m.get("t") == "feed" and m.get("f") == 200.0]
    assert len(plunges) == 3
    x0 = plunges[0]["x"]
    assert all(p["x"] == x0 for p in plunges)
    zs = sorted((p["z"] - (-x0 / 6)) for p in plunges)
    assert zs == pytest.approx([-3.0, -2.0, -1.0], abs=1e-9)
    one = C.moves(sh, _spec(e, chain_depth=3.0, chain_step3d=4.0), 20.0, 20.0)
    assert "分" not in one[0]["text"] and sum(m.get("f") == 200.0 for m in one) == 1
    with pytest.raises(C.ChainError, match="每层下压"):
        C.moves(sh, _spec(e, chain_depth=3.0, chain_step3d=-1.0), 20.0, 20.0)


@pytest.mark.freecad
def test_fc_op_guard_calculate():
    """整步：前斜棱、刀在零件上方一侧、下压 1、每层 0.5 → 防过切后计算没有错误级检查（仿真与零件比对确认不过切）；
    spec 带每层下压；负值报错"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc, m, job, s = _job("chain0352")
    try:
        e = _sloped(m.Shape, 0.0)
        op = CO.add_op(s, "chain", edges=e)
        op.ChainDepth = 1.0
        op.ChainStep3d = 0.5
        for side in ("left", "right"):
            op.ChainSide = side
            CO.regenerate(op)
            mv = json.loads(op.Moves)
            if "防过切" in mv[0]["text"]:
                break
        assert "防过切" in mv[0]["text"] and "分 2 层" in mv[0]["text"]
        assert CO._mill_spec(job, op)["chain_step3d"] == pytest.approx(0.5)
        res = CO.calculate(job)
        cks = [c for p in res["data"]["programs"] for c in p["checks"]]
        errs = [c["text"] for c in cks if c["level"] == "error"]
        assert not errs, errs
        record_verdict(("三维链偏置防过切后整步计算不报过切", "3D chain offset with gouge guard: full calculation reports no gouge"),
                       "pass", "pass")
        op.ChainStep3d = -0.5
        with pytest.raises(CO.CamObjError, match="每层下压"):
            CO.regenerate(op)
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_gui_chain_step3d():
    """界面：每层下压（三维链）写回 ChainStep3d"""
    import os

    import FreeCAD as App
    import FreeCADGui

    if not os.environ.get("DISPLAY"):
        pytest.skip("没有显示环境")
    FreeCADGui.showMainWindow()
    from freecad_addon.fc import cam_objects as CO
    from freecad_addon.gui import cam_tree_panels as GP

    doc, m, _j, s = _job("chain0352g")
    try:
        op = CO.add_op(s, "chain", edges=_sloped(m.Shape, 0.0))
        pn = GP.edit(op)
        pn.chain_depth.setValue(1.0)
        pn.chain_step3d.setValue(0.4)
        assert pn.apply() is True, pn.status.text()
        assert op.ChainStep3d == pytest.approx(0.4) and "分 3 层" in json.loads(op.Moves)[0]["text"]
        GP._close()
    finally:
        App.closeDocument(doc.Name)

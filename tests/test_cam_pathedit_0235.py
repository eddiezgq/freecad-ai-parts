"""ADR-0235：刀路编辑——反向、按最短空走重排、删段、截取 / 拆分（对标清单 H5）"""

import itertools
import json
import math
from pathlib import Path

import pytest

from analysis import cam
from analysis.cam import pathedit as E
from analysis.cam import paths as P


def _feeds(mv):
    return [(round(m["x"], 6), round(m["y"], 6), round(m["z"], 6), m["f"]) for m in mv if m["t"] == "feed"]


def _contour():
    return P.mill_contour((0, 0, 60, 40), 5, 10, 10, 5, 600)


def _holes_like():
    """四个分开的小槽，故意排成来回跑的顺序：重排应缩短空走"""
    mv = [{"t": "comment", "text": "测试"}]
    for x in (0, 60, 10, 50):
        mv += [{"t": "rapid", "x": x, "y": 0, "z": 5}, {"t": "rapid", "x": x, "y": 0, "z": 0.5},
               {"t": "feed", "x": x, "y": 0, "z": -2, "f": 100.0}, {"t": "feed", "x": x, "y": 5, "z": -2, "f": 300.0},
               {"t": "rapid", "x": x, "y": 5, "z": 5}]
    return mv


def _rapid_len(mv):
    pts = [(m["x"], m["y"], m["z"]) for m in mv if "x" in m]
    return sum(math.dist(a, b) for a, b, m in zip(pts, pts[1:], [m for m in mv if "x" in m][1:], strict=False) if m["t"] == "rapid")


def test_blocks_and_reverse_twice_restores_cutting():
    """外轮廓两层是两段；反向两次，切削动作（点、进给）与原来一样；反向一次每一小段沿用原来那一小段的进给"""
    mv = _contour()
    assert E.count(mv) == 2
    r = E.apply(mv, [{"op": "reverse"}])
    assert _feeds(E.apply(r, [{"op": "reverse"}])) == _feeds(mv)
    fr = [m for m in r if m["t"] == "feed"]
    prev = [m for m in r if "x" in m]
    vert = {m["f"] for a, m in itertools.pairwise(prev) if m["t"] == "feed" and (a["x"], a["y"]) == (m["x"], m["y"])}
    horiz = {m["f"] for a, m in itertools.pairwise(prev) if m["t"] == "feed" and (a["x"], a["y"]) != (m["x"], m["y"])}
    assert fr[0]["f"] == 300.0 and vert == {300.0} and horiz == {600}     # 新下刀按原下刀进给，平走按原平走进给
    assert fr[1]["z"] == -10.0                                              # 第二层（更深）先走：段的顺序倒过来了


def test_reverse_refused_for_ramp_and_comp():
    mp = P.mill_pocket((0, 0, 60, 40), 5, 10, 10, 6, 5, 800, 300)
    with pytest.raises(E.PathEditError, match="斜线"):
        E.apply(mp, [{"op": "reverse"}])
    mc = P.mill_contour((0, 0, 60, 40), 5, 10, 10, 5, 600, comp="wear")
    with pytest.raises(E.PathEditError, match="刀补"):
        E.apply(mc, [{"op": "reverse"}])


def test_reorder_shortens_air_and_keeps_levels():
    mv = _holes_like()
    r = E.apply(mv, [{"op": "reorder"}])
    xs = [m["x"] for m in r if m["t"] == "feed" and m["y"] == 0]
    assert xs == [0, 10, 50, 60]
    assert _rapid_len(r) < _rapid_len(mv) - 50
    c = _contour()                                                          # 两层：浅的仍在前
    assert _feeds(E.apply(c, [{"op": "reorder"}])) == _feeds(c)


def test_drop_keep_and_errors():
    mv = _holes_like()
    d = E.apply(mv, [{"op": "drop", "blocks": [2, 4]}])
    assert [m["x"] for m in d if m["t"] == "feed" and m["y"] == 0] == [0, 10]
    k = E.apply(mv, [{"op": "keep", "from": 2, "to": 3}])
    assert [m["x"] for m in k if m["t"] == "feed" and m["y"] == 0] == [60, 10]
    assert k[0]["t"] == "comment"
    with pytest.raises(E.PathEditError, match="第 5 段不存在"):
        E.apply(mv, [{"op": "drop", "blocks": [5]}])
    with pytest.raises(E.PathEditError, match="所有段"):
        E.apply(mv, [{"op": "drop", "blocks": [1, 2, 3, 4]}])
    every_link_safe = [m for m in d if m["t"] == "rapid"]
    assert max(m["z"] for m in every_link_safe) == 5


def test_reversed_contour_flagged_conventional():
    """反向后顺铣变逆铣：计算时按仿真报出（声明顺铣）"""
    r = E.apply(_contour(), [{"op": "reverse"}])
    prog = {"number": 1, "title": "t", "ops": [{"tool": {"n": 1, "d": 10.0, "kind": "endmill", "flutes": 4}, "spindle": {"rpm": 3000},
                                               "safe": 5.0, "moves": r, "title": "外轮廓", "cut_mode": "climb"}]}
    p = cam.run({"mode": "program", "machine": "EX-VMC", "program": prog, "stock": {"box": [-5, -5, 65, 45], "height": 20}})["data"]["programs"][0]
    assert any("逆铣" in c["text"] for c in p["checks"])


def test_parse_blocks_text():
    assert E.parse_blocks("2, 5-7，9、11~12") == [2, 5, 6, 7, 9, 11, 12]


@pytest.mark.freecad
def test_workbench_edits_survive_regenerate_and_undo():
    """工作台：编辑记在工序上，重算刀路后重新套用；拆分成两道；清除编辑恢复原刀路；编辑可以撤销"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO
    from tests.test_cam_finish3d_ui_0173 import _cavity

    lib = str(Path(__file__).resolve().parents[1] / "analysis" / "cam" / "libraries" / "zcc-ct.json")
    doc = App.newDocument("pathedit0235")
    try:
        doc.UndoMode = 1
        m = doc.addObject("Part::Feature", "Cavity")
        m.Shape = _cavity()
        doc.recompute()
        job = CO.new_job(doc, m, "mill", machine="EX-VMC", post="fanuc", tool_library=lib)
        s = CO.setups(job)[0]
        op = CO.add_op(s, "steep_shallow")
        orig = json.loads(op.Moves)
        n = CO.path_blocks(op)
        assert n >= 3
        CO.edit_path(op, {"op": "drop", "blocks": [1]})
        assert CO.path_blocks(op) == n - 1 and json.loads(op.Edits) == [{"op": "drop", "blocks": [1]}]
        CO.regenerate(op)
        assert CO.path_blocks(op) == n - 1                    # 重算后照样删掉第 1 段
        doc.undo()                                            # 撤销重算
        doc.undo()                                            # 撤销删段
        assert json.loads(op.Edits) == [] and json.loads(op.Moves) == orig
        c = CO.split_op(op, 2)
        assert CO.path_blocks(op) == 1 and CO.path_blocks(c) == n - 1 and CO.ops(s).index(c) == CO.ops(s).index(op) + 1
        CO.clear_edits(op)
        assert json.loads(op.Moves) == orig and op.Status == "草稿"
    finally:
        App.closeDocument(doc.Name)

"""ADR-0392：五轴孔加工链——点钻 → 钻（铰前孔）→ 铰孔，五轴逐孔。
修之前：一键五轴逐孔钻只出钻孔一道；铰孔进给退刀（retract=feed）不认（红）；修之后绿。"""

from __future__ import annotations

import copy
import json
import math

import pytest

from analysis.cam import drill5 as D5


def test_ream_feed_retract():
    """孔带 retract=feed：孔底之后是进给退回 R（刀轴不变），其余孔照旧快退"""
    c, R = D5.safe_sphere([-40, -30, 40, 30], 0.0, 40.0)
    hs = [{"p": [0, 0, 0], "axis": [0, 0, 1], "depth": 10, "retract": "feed"}, {"p": [20, 0, 0], "axis": [0, 0, 1], "depth": 10}]
    mv = D5.moves(hs, 120.0, 2.0, c, R)
    i = next(k for k, m in enumerate(mv) if m["t"] == "feed" and abs(m["z"] + 10) < 1e-9 and abs(m["x"]) < 1e-9)
    assert mv[i + 1]["t"] == "feed" and mv[i + 1]["z"] == pytest.approx(2.0) and mv[i + 1]["f"] == 120.0
    j = next(k for k, m in enumerate(mv) if m["t"] == "feed" and abs(m["z"] + 10) < 1e-9 and abs(m["x"] - 20) < 1e-9)
    assert mv[j + 1]["t"] == "rapid"


def _block():
    """80×60×40 块（顶面 Z0）：顶面 Ø10 盲孔深 12、顶面 30° 斜盲孔 Ø10、+X 侧面 Ø10 通孔"""
    import FreeCAD as App
    import Part

    blk = Part.makeBox(80, 60, 40, App.Vector(-40, -30, -40))
    h1 = Part.makeCylinder(5, 12, App.Vector(-20, 0, -12), App.Vector(0, 0, 1))
    a = math.radians(30)
    d2 = App.Vector(math.sin(a), 0, math.cos(a))
    h2 = Part.makeCylinder(5, 30, App.Vector(15, 5, 0) - d2 * 14, d2)
    h3 = Part.makeCylinder(5, 100, App.Vector(-50, 12, -25), App.Vector(1, 0, 0))
    return blk.cut(h1).cut(h2).cut(h3)


@pytest.mark.freecad
def test_drill5_chain_spot_predrill_ream(tmp_path):
    """刀具库加 Ø9.7 钻头、90° Ø10 点钻刀、Ø10 铰刀：一键五轴逐孔钻 = 五轴点钻 Ø9.7×3 → 钻 Ø9.7×3（铰 Ø10 前）→ 铰 Ø10×3，
    按这个顺序；点钻深 4.85（90° 锥口 Ø9.7）；铰孔进给退刀、通孔铰出 1、待确认说明写“公差”；整份程序没有错误"""
    import FreeCAD as App

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_objects as CO

    lib = copy.deepcopy(TL.load())
    src = {"kind": "example", "ref": "测试"}
    cut = [{"iso_group": "P", "vc_m_min": {"min": 20, "max": 40}, "f_mm_rev": {"min": 0.1, "max": 0.2}}]
    lib["tools"] += [{"id": "DR9.7", "number": 31, "kind": "drill", "diameter_mm": 9.7, "tip_angle_deg": 118.0, "flute_length_mm": 80.0,
                      "cutting": cut, "source": src},
                     {"id": "CD10", "number": 32, "kind": "center_drill", "diameter_mm": 10.0, "tip_angle_deg": 90.0, "cutting": cut, "source": src},
                     {"id": "RM10", "number": 33, "kind": "reamer", "diameter_mm": 10.0, "flute_length_mm": 80.0, "cutting": cut, "source": src}]
    lp = tmp_path / "lib.json"
    lp.write_text(json.dumps(lib, ensure_ascii=False), encoding="utf-8")
    doc = App.newDocument("camdrill5chain")
    try:
        m = doc.addObject("Part::Feature", "Block")
        m.Shape = _block()
        doc.recompute()
        job = CO.new_job(doc, m, "mill", machine="EX-5AX-AC", post="fanuc")
        job.ToolLibrary = str(lp)
        job.Kienzle = "C45E"
        for s in CO.setups(job):
            for o in CO.ops(s):
                doc.removeObject(o.Name)
        r = CO.drill5_holes(job)
        assert [o.Label for o in r["ops"]] == ["五轴点钻 Ø9.7×3", "五轴逐孔钻 Ø9.7×3（铰 Ø10 前）", "五轴铰孔 Ø10×3"], r["notes"]
        spot, drill, ream = r["ops"]
        assert {h["depth"] for h in json.loads(spot.HoleData)["holes"]} == {4.85}
        rh = json.loads(ream.HoleData)["holes"]
        assert all(h["retract"] == "feed" for h in rh)
        dh = json.loads(drill.HoleData)["holes"]
        thr = [(a, b) for a, b in zip(dh, rh, strict=True) if abs(a["axis"][0] + 1) < 1e-6 or abs(a["axis"][0] - 1) < 1e-6]
        assert thr and all(b["depth"] == pytest.approx(80.0 + 1.0) for _a, b in thr)   # 通孔长 80，铰出 1
        mv = json.loads(ream.Moves)
        bots = [k for k, x in enumerate(mv) if x["t"] == "feed" and x.get("entry")]
        assert all(mv[k + 1]["t"] == "feed" for k in bots)
        assert "公差" in ream.Reason
        res = CO.calculate(job)
        p = res["data"]["programs"][0]
        assert not [c["text"] for c in p["checks"] if c["level"] == "error"]
    finally:
        App.closeDocument(doc.Name)

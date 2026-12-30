"""从零件模型的孔特征读螺纹（ADR-0312，对标清单 A10）。"""

from __future__ import annotations

import pytest

from tests.verification import record, record_verdict


def _body(doc, holes):
    """40×60×25 的 PartDesign 实体，顶面上按 holes 打孔特征：[(x, y, {属性})] → (body, [孔特征])"""
    import FreeCAD as App
    import Part

    b = doc.addObject("PartDesign::Body", "Body")
    box = doc.addObject("PartDesign::AdditiveBox", "Box")
    b.addObject(box)
    box.Length, box.Width, box.Height = 60, 40, 25
    doc.recompute()
    feats = []
    for i, (x, y, props) in enumerate(holes):
        sk = doc.addObject("Sketcher::SketchObject", f"S{i}")
        b.addObject(sk)
        sk.AttachmentSupport = [(box, "Face6")]
        sk.MapMode = "FlatFace"
        sk.addGeometry(Part.Circle(App.Vector(x, y, 0), App.Vector(0, 0, 1), 2.0))
        doc.recompute()
        h = doc.addObject("PartDesign::Hole", f"Hole{i}")
        b.addObject(h)
        h.Profile = sk
        for k, v in props.items():          # 顺序要紧：先 Threaded、ThreadType，再 ThreadSize
            if k == "ThreadSize" and v not in h.getEnumerationsOfProperty(k):       # 1.0 写 M10，1.1 起写 M10x1.5
                v = next(s for s in h.getEnumerationsOfProperty(k) if s.startswith(v + "x"))
            setattr(h, k, v)
        doc.recompute()
        feats.append(h)
    return b, feats


M10_LEFT = {"Threaded": True, "ThreadType": "ISOMetricProfile", "ThreadSize": "M10", "ThreadDirection": "Left", "Depth": 20,
            "ThreadDepthType": "Dimension", "ThreadDepth": 12}
M8_FINE = {"Threaded": True, "ThreadType": "ISOMetricFineProfile", "ThreadSize": "M8x1.0", "DepthType": "ThroughAll"}
UNC = {"Threaded": True, "ThreadType": "UNC", "ThreadSize": "1/4", "Depth": 15}
PLAIN_68 = {"Diameter": 6.8, "Depth": 15}            # 不带螺纹的 Ø6.8 孔：照原来按底孔径推测 M8×1.25


@pytest.fixture
def part():
    import FreeCAD as App

    doc = App.newDocument("holethr")
    try:
        b, fs = _body(doc, [(10, 10, M10_LEFT), (30, 10, M8_FINE), (50, 10, UNC), (30, 30, PLAIN_68)])
        b.Placement.Base = App.Vector(100, -50, 0)           # 实体挪开：标记要乘实体位置才对得上
        doc.recompute()
        yield doc, b, fs
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_iso_coarse_pitch_table_matches_freecad():
    """ISO 粗牙螺距表与 FreeCAD 孔特征给的攻丝底孔核对：底孔 ≈ d − P（FreeCAD 列出的 M1–M68 全有）"""
    import FreeCAD as App

    from freecad_addon.fc import cam_doc as CD

    doc = App.newDocument("pitch")
    try:
        _b, (h,) = _body(doc, [(10, 10, {"Threaded": True, "ThreadType": "ISOMetricProfile"})])
        sizes = h.getEnumerationsOfProperty("ThreadSize")
        worst = 0.0
        for sz in sizes:
            d = float(sz[1:].split("x")[0])
            assert d in CD.ISO_COARSE_PITCH, sz
            h.ThreadSize = sz
            doc.recompute()
            worst = max(worst, abs(float(h.Diameter.Value) - (d - CD.ISO_COARSE_PITCH[d])))
        assert len(sizes) == len(CD.ISO_COARSE_PITCH)
        assert worst < 0.16
        record(("ISO 粗牙螺距表与 FreeCAD 攻丝底孔（d − P）最大差 mm", "ISO coarse pitch table vs FreeCAD tap drill (d − P), max diff mm"),
               worst, 0.0, tol=0.16, rel=False, unit="mm", formula="ISO 261 / DIN 13-1 粗牙螺距；底孔 ≈ d − P")
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_marks_match_holes(part):
    from freecad_addon.fc import cam_doc as CD

    _doc, b, _fs = part
    mk = CD.hole_thread_marks(b)
    assert len(mk) == 3                              # 不带螺纹的孔不出标记
    hs = {(round(h["x"]), round(h["y"])): h for h in CD.mill_holes(b.Shape, mk)}
    m10 = hs[(110, -40)]["thread"]
    assert (m10["d"], m10["pitch"], m10["hand"], m10["src"], m10["depth"]) == (10.0, 1.5, "L", "model", 12.0)
    m8 = hs[(130, -40)]["thread"]
    assert (m8["d"], m8["pitch"], m8["hand"]) == (8.0, 1.0, "R") and "guess" not in m8
    assert hs[(150, -40)]["thread"]["name"] == "1/4-20 UNC"                   # 英制按 ASME B1.1 表（ADR-0313）
    assert hs[(130, -20)]["thread"] == {"d": 8.0, "pitch": 1.25, "guess": True}
    old = {(round(h["x"]), round(h["y"])): h["thread"] for h in CD.mill_holes(b.Shape)}
    assert old[(110, -40)] == {"d": 10.0, "pitch": 1.5, "guess": True}          # 不给标记：照原来推测
    assert old[(130, -40)] is None                                              # 细牙底孔 7.0 原来认不出


@pytest.mark.freecad
def test_hole_ops_titles_and_depth(part):
    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_doc as CD

    _doc, b, _fs = part
    ops = CD.hole_ops(b.Shape, TL.load(), CD.hole_thread_marks(b))
    taps = {o["title"]: o for o in ops if o["kind"] == "tap"}
    assert set(taps) == {"攻丝 M10×1.5 左旋", "攻丝 M8×1", "攻丝 M8×1.25（推测）", "攻丝 1/4-20 UNC"}   # 英制见 ADR-0313
    t10 = taps["攻丝 M10×1.5 左旋"]
    assert t10["hand"] == "L" and t10["src"] == "model" and t10["tool"]["id"] == "TAP-M10"
    (_x, _y, ze, zb), = t10["holes"]
    assert ze == pytest.approx(0.0) and zb == pytest.approx(-12.0)               # 螺纹深 12（孔深 20 − 3P = 15.5 更深，按特征）
    assert "孔特征 Hole0" in t10["note"]
    assert taps["攻丝 M8×1"]["tool"] is None and "M8×1 的丝锥" in taps["攻丝 M8×1"]["note"]
    assert "guess" in taps["攻丝 M8×1.25（推测）"]
    record(("孔特征 M10 左旋螺纹深 12：攻丝到底 Z", "Hole feature M10 LH, thread depth 12: tap bottom Z"), zb, -12.0,
           tol=1e-6, rel=False, unit="mm", formula="孔口 − 螺纹深（ADR-0312 ⑤）")


@pytest.mark.freecad
def test_workbench_draft_taps_model_thread():
    """CAM 工作台起草：孔特征标的 M10 左旋直接出攻丝（G74），推测的 M8 只写进说明；英制没丝锥写进说明"""
    import json

    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("holethr_wb")
    try:
        b, _fs = _body(doc, [(10, 10, M10_LEFT), (50, 10, UNC), (30, 30, PLAIN_68)])
        job = CO.new_job(doc, b, "mill", post="fanuc")
        d = CO.draft(job)
        ops = [o for s in CO.setups(job) for o in s.Group if getattr(o, "OpKind", "") == "tap"]
        assert [o.Label for o in ops] == ["攻丝 M10×1.5 左旋"]
        assert ops[0].ThreadHand == "left"
        mv = json.loads(ops[0].Moves)
        assert any(m.get("hand") == "L" for m in mv if m["t"] == "tap")
        notes = " ".join(d["notes"])
        assert "1/4-20 UNC 的丝锥" in notes and "M8×1.25 的攻丝底孔" in notes     # 示例刀具库没有英制丝锥（ADR-0313）
        record_verdict(("孔特征标的左旋 M10：起草直接出攻丝、旋向左", "Hole-feature LH M10: draft adds tapping, left hand"),
                       "pass", "pass")
    finally:
        App.closeDocument(doc.Name)

"""孔特征里的英制统一螺纹（UNC / UNF / UNEF）攻丝（ADR-0314，对标清单 A10 / A8）。"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import pytest

from tests.test_cam_hole_feature_threads_0312 import _body
from tests.verification import record, record_verdict

ROOT = Path(__file__).resolve().parent.parent
UNC_14 = {"Threaded": True, "ThreadType": "UNC", "ThreadSize": "1/4", "Depth": 15}
UNF_38_LEFT = {"Threaded": True, "ThreadType": "UNF", "ThreadSize": "3/8", "ThreadDirection": "Left", "Depth": 20,
               "ThreadDepthType": "Dimension", "ThreadDepth": 10}


def _lib(tmp_path) -> str:
    """示例刀具库加一把 1/4-20 UNC 丝锥（大径 6.35、螺距 1.27 是规格本身，不是编的数）"""
    lib = json.loads((ROOT / "analysis" / "cam" / "tools_example.json").read_text(encoding="utf-8"))
    lib["tools"].append({"id": "TAP-1-4-20UNC", "number": 41, "kind": "tap", "diameter_mm": 6.35, "pitch_mm": 1.27,
                         "source": {"kind": "example", "ref": "虚构示例"}})
    p = tmp_path / "lib.json"
    p.write_text(json.dumps(lib, ensure_ascii=False), encoding="utf-8")
    return str(p)


def test_un_major_d():
    """号数 #N = 0.060 + 0.013·N in；分数按英寸（ASME B1.1）"""
    from freecad_addon.fc import cam_doc as CD

    assert CD.un_major_d("#0") == pytest.approx(1.524)
    assert CD.un_major_d("#10") == pytest.approx(4.826)
    assert CD.un_major_d("1/4") == pytest.approx(6.35)
    assert CD.un_major_d("11/16") == pytest.approx(17.4625)
    assert CD.un_major_d("1 1/8") == pytest.approx(28.575)
    assert CD.un_major_d("4") == pytest.approx(101.6)


@pytest.mark.freecad
def test_un_tpi_table_matches_freecad_model_thread():
    """ASME B1.1 牙数表与 FreeCAD 自己画的螺纹（ModelThread）逐个比螺距：FreeCAD 列出的 81 个规格全有、螺距全对"""
    import FreeCAD as App
    import Part

    from freecad_addon.fc import cam_doc as CD

    doc = App.newDocument("untpi")
    try:
        b = doc.addObject("PartDesign::Body", "Body")
        box = doc.addObject("PartDesign::AdditiveBox", "Box")
        b.addObject(box)
        box.Length, box.Width, box.Height = 120, 120, 40
        sk = doc.addObject("Sketcher::SketchObject", "S")
        b.addObject(sk)
        sk.AttachmentSupport, sk.MapMode = [(box, "Face6")], "FlatFace"
        sk.addGeometry(Part.Circle(App.Vector(60, 60, 0), App.Vector(0, 0, 1), 3.0))
        doc.recompute()
        h = doc.addObject("PartDesign::Hole", "H")
        b.addObject(h)
        h.Profile, h.Threaded, h.ModelThread, h.Depth = sk, True, True, 12
        worst, n = 0.0, 0
        for tt in ("UNC", "UNF", "UNEF"):
            h.ThreadType = tt
            sizes = h.getEnumerationsOfProperty("ThreadSize")
            assert set(sizes) <= set(CD.UN_TPI[tt]), (tt, set(sizes) - set(CD.UN_TPI[tt]))      # 1.0 的 UNF 没有 1 3/16
            for sz in sizes:
                h.ThreadSize = sz
                doc.recompute()
                d, p = CD.un_major_d(sz), CD.INCH / CD.UN_TPI[tt][sz]
                r = (float(h.Diameter.Value) / 2 + d / 2) / 2           # 底孔与大径之间：竖线穿过牙，交点按螺距成对重复
                ln = Part.LineSegment(App.Vector(60 + r, 60, 20), App.Vector(60 + r, 60, 45)).toShape()
                zs = sorted(v.Point.z for v in h.AddSubShape.section(ln).Vertexes)
                per = sorted(zs[i + 2] - zs[i] for i in range(len(zs) - 2))
                assert per, (tt, sz)
                worst = max(worst, abs(per[len(per) // 2] - p))
                n += 1
        assert n >= 81 and worst < 1e-3
        record(("ASME B1.1 牙数表与 FreeCAD 螺纹模型的螺距最大差 mm（81 个规格）",
                "ASME B1.1 TPI table vs FreeCAD modelled thread pitch, max diff mm (81 sizes)"),
               worst, 0.0, tol=1e-3, rel=False, unit="mm", formula="P = 25.4 / TPI；FreeCAD ModelThread 沿轴向的交点周期")
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_inch_marks_and_hole_ops(tmp_path):
    import FreeCAD as App

    from analysis.cam import tools as TL
    from freecad_addon.fc import cam_doc as CD

    doc = App.newDocument("inchthr")
    try:
        b, _fs = _body(doc, [(15, 15, UNC_14), (40, 20, UNF_38_LEFT)])
        mk = CD.hole_thread_marks(b)
        hs = {(round(h["x"]), round(h["y"])): h for h in CD.mill_holes(b.Shape, mk)}
        t1 = hs[(15, 15)]["thread"]
        assert t1["name"] == "1/4-20 UNC" and t1["d"] == pytest.approx(6.35) and t1["pitch"] == pytest.approx(1.27)
        t2 = hs[(40, 20)]["thread"]
        assert t2["name"] == "3/8-24 UNF" and t2["hand"] == "L" and t2["depth"] == 10.0
        ops = CD.hole_ops(b.Shape, TL.load(_lib(tmp_path)), mk)
        taps = {o["title"]: o for o in ops if o["kind"] == "tap"}
        assert set(taps) == {"攻丝 1/4-20 UNC", "攻丝 3/8-24 UNF 左旋"}
        assert taps["攻丝 1/4-20 UNC"]["tool"]["id"] == "TAP-1-4-20UNC"
        u = taps["攻丝 3/8-24 UNF 左旋"]
        assert u["tool"] is None and "刀具库里没有 3/8-24 UNF 的丝锥" in u["note"] and u["hand"] == "L"
        assert u["pitch"] == pytest.approx(25.4 / 24)
        (_x, _y, ze, zb), = u["holes"]
        assert zb == pytest.approx(ze - 10.0)                     # 螺纹深 10（孔深 20 − 3P 更深，按特征）
        mills = {o["title"] for o in ops if o["kind"] == "thread_mill"}
        assert mills == {"铣螺纹 1/4-20 UNC", "铣螺纹 3/8-24 UNF 左旋"}
        record(("孔特征 3/8-24 UNF：螺距 mm", "Hole feature 3/8-24 UNF: pitch mm"), u["pitch"], 25.4 / 24,
               tol=1e-9, rel=False, unit="mm", formula="P = 25.4 / TPI（ASME B1.1，24 牙）")
    finally:
        App.closeDocument(doc.Name)


@pytest.mark.freecad
def test_workbench_draft_taps_inch(tmp_path):
    """CAM 工作台起草：刀具库有 1/4-20 UNC 丝锥就直接出攻丝，螺距 1.27；没有丝锥的 3/8-24 UNF 写进说明"""
    import FreeCAD as App

    from freecad_addon.fc import cam_objects as CO

    doc = App.newDocument("inchthr_wb")
    try:
        b, _fs = _body(doc, [(15, 15, UNC_14), (40, 20, UNF_38_LEFT)])
        job = CO.new_job(doc, b, "mill", post="fanuc", tool_library=_lib(tmp_path))
        d = CO.draft(job)
        ops = [o for s in CO.setups(job) for o in s.Group if getattr(o, "OpKind", "") == "tap"]
        assert [o.Label for o in ops] == ["攻丝 1/4-20 UNC"]
        mv = [m for m in json.loads(ops[0].Moves) if m["t"] == "tap"]
        assert mv and all(m["pitch"] == pytest.approx(1.27) for m in mv)
        assert "3/8-24 UNF" in " ".join(d["notes"])
        record_verdict(("孔特征标的 1/4-20 UNC：起草直接出攻丝", "Hole-feature 1/4-20 UNC: draft adds tapping"), "pass", "pass")
    finally:
        App.closeDocument(doc.Name)


def test_inch_pitch_tap_all_mill_posts(tmp_path):
    """3/8-24 UNF（螺距 1.05833… 是长小数）攻丝过各家铣床后处理：每分进给的 F 与螺距 × 转速差不到 0.05，写螺距的写 4 位
    （海德汉 Q239 也写 4 位）；NUM 的 K 只有 3 位小数、乘回去对不上原来的 F，照原规矩不出"""
    from analysis import cam
    from analysis.cam import posttrial

    p_in = 25.4 / 24
    lib = json.loads((ROOT / "analysis" / "cam" / "tools_example.json").read_text(encoding="utf-8"))
    for t in lib["tools"]:
        if t["id"] == "TAP-M10":                   # 整机仿真配置按刀号认这把丝锥：换成 3/8-24 UNF 的规格
            t.update(diameter_mm=9.525, pitch_mm=round(p_in, 4))
    lp = tmp_path / "lib.json"
    lp.write_text(json.dumps(lib, ensure_ascii=False), encoding="utf-8")
    pids = sorted(f[:-5] for f in os.listdir(ROOT / "analysis" / "cam" / "posts")
                  if f.endswith(".json") and "lathe" not in f and f != "gsk.json")
    seen = {}
    for pid in pids:
        prog = copy.deepcopy(posttrial.mill_program())
        op = prog["ops"][2]
        op["tool"].update(d=9.525, pitch=p_in)
        for m in op["moves"]:
            m["pitch"] = p_in
        job = posttrial.mill_job(pid)
        job["machine_sim"] = {**job["machine_sim"], "tool_library": str(lp)}
        pr = cam.run({**job, "program": prog})["data"]["programs"][0]
        errs = [c["text"] for c in pr["checks"] if c["level"] == "error"]
        if pid == "num-flexium":
            assert pr["release"] is None and any("写成 K 后换不回" in e for e in errs), errs
            continue
        assert pr["release"] is not None and not errs, (pid, errs)
        seen[pid] = pr["release"]["text"]
    assert "G98 G84 X20.0 Y45.0 Z-15.0 R3.0 F423.3" in seen["fanuc"]
    assert "Q239=+1.0583 ;THREAD PITCH ~" in seen["heidenhain"]
    assert "G331 Z-15.0 K1.0583 S400" in seen["siemens"]
    assert "F1.0583 S400" in seen["mazak-smooth-mill"]
    err = abs(423.3 / 400 - p_in)
    record(("3/8-24 UNF 攻丝 FANUC 每分进给 F423.3 ÷ S400 与螺距差 mm/r", "3/8-24 UNF tapping, FANUC F423.3 / S400 vs pitch, mm/rev"),
           err, 0.0, tol=0.05 / 400, rel=False, unit="mm/r", formula="|F/S − 25.4/24|，F 写 1 位小数时 ≤ 0.05/S")

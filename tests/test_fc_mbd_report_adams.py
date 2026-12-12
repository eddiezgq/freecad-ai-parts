"""报告对齐 Adams 后处理报告（wenquest-cad 细则-0.7.6 第十三节 3，对标 Adams 3.12）。

界面里算一个钢块摆（转动副 + 拉着它转的弹簧），点“写报告”：报告有模型摘要（各类个数、自由度）、构件惯量表、力元表、
测量量统计（最大、最小、均方根、峰值时刻）和三张动画截图；统计表里的每个数与结果文件逐个对上（出处账，程序比，不手抄）。
"""
from __future__ import annotations

import json
import math

import numpy as np
import pytest

from tests.test_fc_mbd_study import _pump, _steel, gui  # noqa: F401

pytestmark = pytest.mark.freecad


def _doc(name):
    import FreeCAD as App
    import Part

    from freecad_addon.fc import mbd_mates as MMt

    doc = App.newDocument(name)
    frame = doc.addObject("Part::Feature", "Frame")
    frame.Shape = Part.makeBox(100, 20, 100, App.Vector(-50, -40, -50))
    blk = doc.addObject("Part::Feature", "Block")
    blk.Shape = Part.makeBox(40, 40, 40, App.Vector(-20, -20, -20))
    _steel([frame, blk])
    doc.recompute()
    MMt.build_assembly(doc, [frame, blk], "Frame", [
        {"part1": "Frame", "part2": "Block", "type": "revolute", "name": "Pin", "axis": [0, 1, 0], "point_mm": [0, 0, 0]}])
    return doc


def test_ui_report_like_adams(gui, tmp_path):  # noqa: F811
    import FreeCAD as App
    from docx import Document

    from assist.mbd_report import apply_op
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    doc = _doc("rep")
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        jid = next(j["id"] for j in panel.model["joints"] if j["type"] == "revolute")
        bid = panel.model["bodies"][0]["id"]
        assert panel.add_element({"id": "k1", "type": "spring_damper", "body_i": "ground", "point_i_mm": [100, 0, 20], "body_j": bid,
                                  "point_j_mm": [20, 0, 20], "stiffness_n_per_mm": 0.5, "damping_n_s_per_mm": 0.0,
                                  "free_length_mm": 60.0, "preload_n": 0.0}), panel.status.text()
        panel.kind.setCurrentIndex(panel.kind.findData("dynamic"))
        panel.gravity.setCurrentIndex(panel.gravity.findData("none"))
        panel.end.setText("0.2")
        panel.steps.setText("40")
        assert panel.compute() is True
        _pump(gui, lambda: not panel.busy)
        assert panel.data is not None, panel.status.text()
        got = panel.write_report(tmp_path / "rep", use_ai=False)
        assert got is not None, panel.status.text()
        text = "\n".join(pp.text for pp in Document(str(got["docx"])).paragraphs)
        tables = [[[c.text for c in r.cells] for r in t.rows] for t in Document(str(got["docx"])).tables]
        for head in ("模型摘要", "构件惯量", "力元", "测量量统计", "动画截图"):
            assert head in text or any(head in c for t in tables for r in t for c in r), head
        shots = sorted((tmp_path / "rep" / "snapshots").glob("*.png"))
        assert len(shots) == 3
        assert len(Document(str(got["docx"])).inline_shapes) >= 3
        # 统计表：逐个对结果文件
        data = json.loads((tmp_path / "rep" / "result.json").read_text(encoding="utf-8"))
        stat = next(t for t in tables if t[0][:2] == ["量", "最大"])
        row = next(r for r in stat if r[0] == f"运动副 {jid} 反力")
        ptr = f"/joints/{jid}/force_n"
        for cell, op in zip(row[1:4], ("max_norm", "min_norm", "rms_norm"), strict=True):
            v = float(cell.split()[0])
            assert v == pytest.approx(apply_op(data, ptr, op), rel=1e-3)
        f = np.linalg.norm(np.asarray(data["joints"][jid]["force_n"]), axis=1)
        assert float(row[3].split()[0]) == pytest.approx(math.sqrt(float(np.mean(f * f))), rel=1e-3)
        summ = next(t for t in tables if t[0] == ["对象", "个数"])
        assert ["运动构件", "1"] in summ and ["力元（弹簧、衬套等）", "1"] in summ
        ledger = json.loads(got["ledger"].read_text(encoding="utf-8"))
        assert any(e.get("op") == "rms_norm" for e in ledger["entries"] if isinstance(e, dict)) or \
            any(e.get("op") == "rms_norm" for e in ledger if isinstance(e, dict))
        panel.restore()
    finally:
        panel.close()
        App.closeDocument(doc.Name)

"""导入曲线（wenquest-cad 细则-0.7.6 第九节第 4 项，对标 Adams 1.16 样条 / 数据表）。

标准题（手算）：
- 两列数表：表头、逗号 / 分号 / 制表符 / 空格分隔、带 BOM 都能读；x 不递增、只有一列、少于 2 个点报出第几行；
- 冲量：钢轴绕自身轴转动，力矩按导入的折线 (0, 0)、(0.1, 2)、(0.3, 2)、(0.4, 0)、(1, 0) mN·m 加——曲线面积 0.6 mN·m·s，
  末速度 ω = 6e-4 / I（I 取模型里该轴绕轴线的转动惯量）；
- 曲线存进文档，重新打开面板还在；函数编辑器能选曲线模板。
"""

from __future__ import annotations

import pytest

from tests.test_fc_mbd_study import _cardan_doc, _pump, gui  # noqa: F401 — gui 是共用的界面 fixture

pytestmark = pytest.mark.freecad


@pytest.mark.parametrize("text", ["t,F\n0,0\n0.5,1\n1,4\n", "﻿# 注释\nt;F\n0;0\n0.5;1\n1;4\n",
                                  "0\t0\n0.5\t1\n\n1\t4\n", "0 0\n0.5 1\n1 4\n"])
def test_read_curve_csv_formats(tmp_path, text):
    from freecad_addon.fc import mbd_doc as MD

    p = tmp_path / "c.csv"
    p.write_text(text, encoding="utf-8")
    x, y, _head = MD.read_curve_csv(p)
    assert (x, y) == ([0.0, 0.5, 1.0], [0.0, 1.0, 4.0])


@pytest.mark.parametrize(("text", "line"), [("0,0\n1,1\n1,2\n", "第 3 行"), ("0,0\n1\n", "第 2 行"),
                                             ("x,y\n0,0\n", "至少"), ("0,0\nabc,1\n", "第 2 行")])
def test_read_curve_csv_errors(tmp_path, text, line):
    from freecad_addon.fc import mbd_doc as MD

    p = tmp_path / "c.csv"
    p.write_text(text, encoding="utf-8")
    with pytest.raises(MD.CurveError, match=line):
        MD.read_curve_csv(p)


def test_ui_imported_curve_drives_a_torque_impulse(gui, tmp_path):  # noqa: F811
    import FreeCAD as App
    import numpy as np

    from freecad_addon.fc import mbd_doc as MD
    from freecad_addon.gui import mbd_elements as ME
    from freecad_addon.gui.mbd_assembly_panel import MbdAssemblyPanel

    csv = tmp_path / "pulse.csv"
    csv.write_text("t,T\n0,0\n0.1,0.002\n0.3,0.002\n0.4,0\n1,0\n", encoding="utf-8")
    doc, _asm, _s1, _s2, _ax2 = _cardan_doc("curve", 30.0)
    panel = MbdAssemblyPanel()
    try:
        assert panel.load_document(doc) is True, panel.status.text()
        assert panel.import_curve(str(csv), "pulse", "linear") is True, panel.status.text()
        assert "pulse" in panel.curve_label.text() and "pulse" in ME.CURVES
        assert panel.import_curve(str(csv), "1bad", "linear") is False
        bodies = {b["id"]: b for b in panel.model["bodies"]}
        sin = next(b for b, v in bodies.items() if "ShaftIn" in v.get("source", ""))
        assert panel.add_element({"id": "TQ", "type": "torque", "body": sin, "point_mm": [-55, 0, 0], "frame": "ground",
                                  "tx_n_m": "(SPLINE(pulse, time))*(1)", "ty_n_m": 0.0, "tz_n_m": 0.0}), panel.status.text()
        panel.gravity.setCurrentIndex(panel.gravity.findData("none"))
        panel.kind.setCurrentIndex(panel.kind.findData("dynamic"))
        panel.end.setText("1")
        panel.steps.setText("100")
        assert panel.compute() is True, panel.status.text()
        _pump(gui, lambda: not panel.busy)
        assert panel.data is not None, panel.status.text()
        ixx = bodies[sin]["inertia_kg_m2"]["ixx"]
        w = np.array(panel.data["bodies"][sin]["w_deg_s"])[:, 0]
        assert abs(np.radians(w[-1]) - 6e-4 / ixx) < 1e-6 * (6e-4 / ixx)
        dlg = ME.FunctionEditor(None, "", t_end=1.0)
        k = next(i for i in range(dlg.tpl.count()) if dlg.tpl.itemData(i) == "SPLINE(pulse, time)")
        dlg.tpl.setCurrentIndex(k)
        assert dlg.preview() is True and abs(dlg.compiled()(0.2) - 0.002) < 1e-15
        dlg.close()
        panel.close()
        panel = MbdAssemblyPanel()
        assert panel.load_document(doc) is True
        assert [c["id"] for c in MD.curves(panel.study)] == ["pulse"]
    finally:
        panel.close()
        App.closeDocument(doc.Name)

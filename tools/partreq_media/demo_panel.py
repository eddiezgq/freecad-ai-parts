"""标注过程的录屏（ADR-0164 第 13.1 节 A1）：在 FreeCAD 里打开“加工要求”面板，一步步真操作——打开机壳上件 STEP、
在模型上点选前后轴承孔建特征、设公共基准 B、加 Ø35 H7 / Ø32 H7 / 同轴度 Ø0.02、核对；再打开照 G5 录全的要求，
按视图切换、按核对结果上色、看待定项。每步截整个窗口，存帧和字幕，compose.py 编成视频。

    FC=~/.freecad/squashfs-root
    FAP_LANG=zh PYTHONPATH=$FC/usr/lib xvfb-run -a -s "-screen 0 1920x1200x24" \\
        $FC/usr/bin/python tools/partreq_media/demo_panel.py <housing_upper.step> <输出目录>
    python3 tools/fixture_media/compose.py <输出目录> --partreq
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import FreeCAD as App
import FreeCADGui as Gui

Gui.showMainWindow()
from PySide import QtCore, QtWidgets

from freecad_addon.gui.partreq_panel import PartReqPanel

APP = QtWidgets.QApplication.instance()
STEP, OUT = sys.argv[1], Path(sys.argv[2])
(OUT / "frames").mkdir(parents=True, exist_ok=True)
EXAMPLE = ROOT / "examples" / "partreq" / "wqls_housing_upper.json"
caps: list[str] = []


def pump(n: int = 30) -> None:
    for _ in range(n):
        APP.processEvents()


def shot(cap: str, hold: int = 18) -> None:
    """截整个窗口；三维视图（OpenGL）在 Xvfb 下抓不到，另用 saveImage 渲染后贴回它的位置。"""
    pump()
    mw = Gui.getMainWindow()
    img = mw.grab()
    mdi = mw.findChild(QtWidgets.QMdiArea)
    sub = mdi.activeSubWindow() if mdi else None
    if sub is not None and sub.widget() is not None:
        w = sub.widget()
        tl = w.mapTo(mw, QtCore.QPoint(0, 0))
        tmp = OUT / "_view.png"
        Gui.ActiveDocument.ActiveView.saveImage(str(tmp), w.width(), w.height(), "White")
        from PySide import QtGui

        p = QtGui.QPainter(img)
        p.drawImage(tl, QtGui.QImage(str(tmp)))
        p.end()
    for _ in range(hold):
        img.save(str(OUT / "frames" / f"f{len(caps):04d}.png"))
        caps.append(cap)


def select(panel, names) -> None:
    Gui.Selection.clearSelection()
    for n in names:
        Gui.Selection.addSelection(panel.obj.Document.Name, panel.obj.Name, n)
    pump()


def main() -> None:
    mw = Gui.getMainWindow()
    mw.resize(1920, 1200)
    App.newDocument("PartReq")
    panel = PartReqPanel(parent=mw)
    mw.addDockWidget(QtCore.Qt.RightDockWidgetArea, panel)
    panel.setMinimumWidth(720)
    panel.show()
    pump()
    panel.open_step(STEP)
    view = panel.ann.view
    view.setCameraType("Orthographic")
    view.viewIsometric()
    view.fitAll()
    panel.ann.use_shading()
    panel.ann.alpha = 0.55
    panel.show_view()
    shot("① 打开机壳上件 STEP：程序读出 514 个面的几何（平面、圆柱的参数），记下文件指纹")
    panel.strict(pairs=False)
    shot("② 模型严格检查：254 个面“曲线不在曲面上”或自相交，品红色标出、照实列出，不悄悄修", hold=30)
    panel.defects = []
    select(panel, ["Face422"])
    panel.feat_name.setText("前轴承孔（6202）")
    panel.feat_kind.setCurrentIndex(1)
    shot("③ 在模型上点选前轴承孔的面，起名")
    panel.add_feature()
    shot("④ 选中的面 → 新特征：程序读出孔径 Ø35、轴线，人确认；程序不自己“认”特征")
    select(panel, ["Face356"])
    panel.feat_name.setText("后轴承孔（6201）")
    panel.add_feature()
    shot("⑤ 同样点选后轴承孔：Ø32")
    panel.datum_label.setText("B")
    panel.datum_feats.setText("F1, F2")
    panel.add_datum()
    shot("⑥ 两个轴承孔的公共轴线设为基准 B（照 G5 表）")
    src = "问渠第 138 轮细则 G5 精度表"
    for feats, nominal in (("F1", "35"), ("F2", "32")):
        panel.req_type.setCurrentIndex(0)
        panel.req_feats.setText(feats)
        panel.nominal.setText(nominal)
        panel.fit.setText("H7")
        panel.src_kind.setCurrentIndex(1)
        panel.src_ref.setText(src)
        panel.add_requirement()
    shot("⑦ 加配合：Ø35 H7、Ø32 H7；程序按 ISO 286 查出偏差 +0.025/0，并核对模型孔径对得上")
    panel.req_type.setCurrentIndex(2)
    panel.req_feats.setText("F1, F2")
    panel.symbol.setCurrentIndex(10)
    panel.tol.setText("0.02")
    panel.dia_zone.setChecked(True)
    panel.datums.setText("B")
    panel.add_requirement()
    shot("⑧ 加同轴度 Ø0.02 对 B：三维里画出公差框格、球标和引线，面按公差紧松上色", hold=30)
    panel.req_feats.setText("F1")
    panel.symbol.setCurrentIndex(1)
    panel.tol.setText("0.02")
    panel.dia_zone.setChecked(True)
    panel.datums.setText("")
    panel.add_requirement()
    shot("⑨ 填错的不收：平面度写成 Ø 公差带——格式查出来，没加上，红字说明哪里不对")
    panel.open_requirements(str(EXAMPLE))
    panel.ann.alpha = 0.55
    shot("⑩ 打开照 G5 表录全的要求：11 条、5 个视图、5 个待定项", hold=24)
    for i in range(1, panel.view_choice.count()):
        panel.view_choice.setCurrentIndex(i)
        pump()
        shot(f"⑪ 视图「{panel.view_choice.currentText()}」：只显示这一组标注，相机转到存好的方向")
    panel.view_choice.setCurrentIndex(0)
    panel.color_mode.setCurrentIndex(1)
    shot("⑫ 按核对结果上色：电机止口 Ø80 H7 与模型 Ø52 外圆对不上，列为待定项，判 unknown（紫）", hold=36)
    (OUT / "captions.json").write_text(json.dumps(caps, ensure_ascii=False), encoding="utf-8")
    panel.save(str(OUT / "wqls_housing_upper.json"))
    print("frames", len(caps))


main()
sys.exit(0)

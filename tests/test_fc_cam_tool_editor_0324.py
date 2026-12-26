"""ADR-0324：刀具库的“外形与刀柄”页——半剖面图、刀柄外形点表、拖点、从三维模型取刀柄外形（对标清单 E1）"""

from __future__ import annotations

import json

import pytest

from tests.test_fc_cam_library import gui, homes  # noqa: F401 —— 同一套夹具
from tests.verification import record

pytestmark = pytest.mark.freecad


def _holder_shape():
    """回转体刀柄：夹持端 Ø35 长 35（z 0..35），法兰 Ø63.5 长 40（z 35..75），中间 Ø10 的孔通到底"""
    import FreeCAD as App
    import Part

    nose = Part.makeCylinder(17.5, 35.0)
    flange = Part.makeCylinder(31.75, 40.0, App.Vector(0, 0, 35.0))
    cone = Part.makeCone(31.75, 20.0, 15.0, App.Vector(0, 0, 75.0))
    bore = Part.makeCylinder(5.0, 90.0)
    return nose.fuse(flange).fuse(cone).cut(bore)


def test_profile_from_shape():
    """剖面外包络与造型尺寸一致：夹持端放在伸出长 35 处；翻过来放（夹刀端朝上）勾“朝上”结果一样"""
    import FreeCAD as App

    from freecad_addon.fc import cam_holder_shape as HS

    want = [[17.5, 35.0], [17.5, 70.0], [31.75, 70.0], [31.75, 110.0], [20.0, 125.0]]
    got = HS.profile_from_shape(_holder_shape(), 35.0)
    err = max(abs(a - b) for p, q in zip(got, want, strict=True) for a, b in zip(p, q, strict=True))
    assert err < 1e-6, got
    s = _holder_shape()
    s.rotate(App.Vector(0, 0, 0), App.Vector(1, 0, 0), 180)
    flipped = HS.profile_from_shape(s, 35.0, flip=True)
    assert max(abs(a - b) for p, q in zip(flipped, want, strict=True) for a, b in zip(p, q, strict=True)) < 1e-6
    with pytest.raises(HS.HolderShapeError):
        import Part

        HS.profile_from_shape(Part.makeBox(5, 5, 5, App.Vector(50, 50, 0)), 0.0)
    record(("从三维模型取刀柄外形：剖面外包络与造型尺寸的最大差", "holder profile from 3D model: max difference to the modelled dimensions"),
           err, 0.0, tol=1e-6, rel=False, unit="mm", formula="Part 造型")


def test_shape_tab_edit_and_save(gui, homes, monkeypatch):  # noqa: F811
    from PySide import QtWidgets

    from freecad_addon.gui import cam_library as L

    monkeypatch.setattr(QtWidgets.QInputDialog, "getText", lambda *a, **k: ("车间刀具", True))
    dlg = L.ToolLibraryDialog()
    dlg.save_as()
    assert not dlg.readonly
    i = next(i for i, t in enumerate(dlg.lib["tools"]) if (t.get("holder") or {}).get("profile_mm"))
    tid = dlg.lib["tools"][i]["id"]
    row = next(r for r in range(dlg.table.rowCount()) if dlg.table.item(r, 1).text() == tid)
    dlg.table.selectRow(row)
    gui.processEvents()
    n = len(dlg.lib["tools"][i]["holder"]["profile_mm"])
    assert dlg.prof.rowCount() == n and len(dlg.preview.handles()) == n
    assert dlg.tabs.tabText(1) in ("外形与刀柄", "Shape and holder")
    # 拖第 2 个点：改到半径 18.04 → 取整 18.0；离刀尖的距离夹在前后两点之间
    dlg.move_profile_point(1, 18.04, 1e6)
    pts = dlg._prof_rows()
    assert pts[1][0] == 18.0 and pts[1][1] == pts[2][1]
    # 加一点、删掉
    dlg.prof.selectRow(1)
    dlg.add_profile_point()
    assert dlg.prof.rowCount() == n + 1
    dlg.prof.selectRow(2)
    dlg.remove_profile_points()
    assert dlg.prof.rowCount() == n
    # 从模型取 → 写进刀具、保存到文件
    assert dlg.profile_from_selection(_holder_shape())
    dlg.f_hid.setText("BT40-TEST")
    t = dlg.form_tool()
    assert t["holder"]["id"] == "BT40-TEST" and t["holder"]["profile_mm"][0][1] == t["stickout_mm"]
    assert dlg.preview.ol["holder"][1:-1] == [tuple(p) for p in t["holder"]["profile_mm"]]
    dlg._commit()
    dlg.save()
    saved = json.loads((homes / "tools" / "车间刀具.json").read_text(encoding="utf-8"))
    st = next(x for x in saved["tools"] if x["id"] == tid)
    assert st["holder"]["profile_mm"] == t["holder"]["profile_mm"] and st["holder"]["id"] == "BT40-TEST"
    # 点表里只剩一个点：刀柄外形不写（不写半截数据）
    dlg._set_prof([[10.0, 35.0]])
    assert "profile_mm" not in (dlg.form_tool().get("holder") or {})
    # 图能画出来（离屏画一张）
    dlg.preview.resize(300, 420)
    img = dlg.preview.grab()
    assert not img.isNull()
    dlg.close()

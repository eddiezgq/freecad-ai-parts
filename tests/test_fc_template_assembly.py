"""开源整机模板转成装配体（问渠 CAD 0.7.3 工业演示）：装配体导出的动力学模型与直接由 MJCF 建的一致，算出来一样。"""

import numpy as np
import pytest

pytestmark = pytest.mark.freecad
pytest.importorskip("mujoco")

from tests.test_template_mbd import XML


@pytest.fixture
def placed(tmp_path):
    import FreeCAD as App

    from freecad_addon.core.template_model import TemplateModel
    from freecad_addon.fc import template_doc as TD

    p = tmp_path / "mini_arm.xml"
    p.write_text(XML)
    tm = TemplateModel(p)
    doc = App.newDocument("tpl_asm")
    grp = TD.place(tm, "小臂", doc=doc)
    yield doc, grp, tm
    App.closeDocument(doc.Name)


def test_template_becomes_an_assembly_with_the_same_dynamics(placed):
    from analysis.mbd.dae import run as R
    from freecad_addon.core import template_mbd as TM
    from freecad_addon.fc import mbd_assembly as MA
    from freecad_addon.fc import template_assembly as TA

    doc, grp, tm = placed
    asm = TA.to_assembly(doc, grp)
    an = {"type": "dynamic", "end_time_s": 0.2, "output_steps": 20, "integrator": "DOP853", "rtol": 1e-10, "atol": 1e-12}
    got, _msgs = MA.model_from_assembly(asm, gravity_mm_s2=[0, 0, -9810], analysis=an)
    ref = TM.model(tm, analysis=an)
    assert len(got["bodies"]) == 6 and len(got["joints"]) == 6
    assert got["couplers"][0]["ratio"] == -1.0
    gb = sorted(got["bodies"], key=lambda b: b["mass_kg"])
    rb = sorted(ref["bodies"], key=lambda b: b["mass_kg"])
    for a, b in zip(gb, rb, strict=True):
        assert a["mass_kg"] == pytest.approx(b["mass_kg"])
        assert a["cm_mm"] == pytest.approx(b["cm_mm"], abs=1e-9)
        for k in ("ixx", "iyy", "izz", "ixy", "ixz", "iyz"):
            assert a["inertia_kg_m2"][k] == pytest.approx(b["inertia_kg_m2"][k], abs=1e-12)
    da, _ = R.run_model(got)
    db, _ = R.run_model(ref)
    ca = np.array(sorted((b["cm_mm"][-1] for b in da["bodies"].values()), key=lambda v: v[2]))
    cb = np.array(sorted((b["cm_mm"][-1] for b in db["bodies"].values()), key=lambda v: v[2]))
    assert np.abs(ca - cb).max() < 1e-6                          # 末了各质心位置一样（mm）
    assert np.abs(ca - np.array(sorted((b["cm_mm"][0] for b in db["bodies"].values()), key=lambda v: v[2]))).max() > 10


def test_template_group_needs_its_model(placed):
    from freecad_addon.fc import template_assembly as TA
    from freecad_addon.fc import template_doc as TD

    doc, grp, _tm = placed
    TD.PLACED.pop((doc.Name, grp))
    with pytest.raises(ValueError, match="重新下载"):
        TA.to_assembly(doc, grp)


def test_converted_parts_can_be_picked_for_elements(placed):
    """转来的零件在面板里能选来加接触、弹簧（mbd_pick.body_of 按“FreeCAD 对象名”找构件；0.7.3 录屏查出原来找不到）"""
    from freecad_addon.fc import mbd_assembly as MA
    from freecad_addon.fc import mbd_pick as MP
    from freecad_addon.fc import template_assembly as TA

    doc, grp, _tm = placed
    asm = TA.to_assembly(doc, grp)
    model, _ = MA.model_from_assembly(asm, gravity_mm_s2=[0, 0, -9810])
    parts = [o for o in asm.Group if o.TypeId == "Part::Feature" and hasattr(o, "FapMassKg")]
    for o in parts:
        assert MP.body_of(model, o.Name, MP.grounded_members(asm)) in {b["id"] for b in model["bodies"]}
    assert "MJCF" in model["bodies"][0]["source"]

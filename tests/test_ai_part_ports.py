"""ADR-0341：AI 设计的法兰入企业库带接口；接上减速器能判，换个孔型不对的当场不通过。用真实 AI 录制的 J3 法兰，不调 AI。"""

import copy
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
REC = ROOT / "tests" / "recordings" / "flange_j3_design"
RED = "reducer.harmonic-drive-llc.csf-25-100-2uh"


@pytest.fixture
def run_out(tmp_path):
    pytest.importorskip("gmsh")
    from assist import flange_model as FM

    res = json.loads((REC / "result.json").read_text(encoding="utf-8"))
    out = tmp_path / "out"
    out.mkdir()
    g = FM.chosen(res)["geometry"]
    FM.build_step(g, out / "part.step")
    (out / "design-record.json").write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
    return {"result": res, "model": {"readback": "pass", "step": "part.step"}, "out_dir": str(out), "replay": False, "kind": "法兰盘"}


def _confirm(run_out, tmp_path):
    from freecad_addon.core import ai_design as C
    from kb.enterprise import EnterpriseLibrary

    ent = EnterpriseLibrary(tmp_path / "ent", create=True)
    return ent, C.confirm(ent, run_out, drawing_no="J3-01", name="输出法兰", enterprise="demo", actor="t")


def test_flange_enters_the_library_with_both_faces(run_out, tmp_path):
    from freecad_addon.core.attach import choose
    from kb.library import JsonLibrary, LayeredLibrary

    ent, comp = _confirm(run_out, tmp_path)
    a, b = comp["ports"]
    val = lambda p: {k: v["value"] for k, v in p["spec"].items()}
    assert (a["id"], a["frame"], val(a)) == ("a_face", {"origin_mm": [0.0, 0.0, 0.0], "axis": [0, 0, 1]}, {
        "pcd_mm": 42.0, "hole_count": 8, "hole_kind": "through", "hole_angle_offset_deg": 0.0, "hole_diameter_mm": 9.0, "center_hole_diameter_mm": 18.0})
    assert (b["id"], b["frame"], val(b)) == ("b_face", {"origin_mm": [0.0, 0.0, 12.0], "axis": [0, 0, 1]}, {
        "pcd_mm": 68.0, "hole_count": 6, "hole_kind": "threaded", "hole_angle_offset_deg": 22.5, "thread": "M6", "center_hole_diameter_mm": 18.0})
    assert a["spec"]["pcd_mm"]["method"] == "measured"
    assert ent.model_file(comp).suffix == ".step"

    lib = LayeredLibrary(ent, JsonLibrary(ROOT / "data" / "library"))
    pick, _all = choose(lib.get(RED), "output_flange", comp)
    assert (pick.port, pick.status) == ("a_face", "warn"), pick          # 孔都对得上；没有止口，提醒定位靠螺栓
    odd = copy.deepcopy(comp)                                          # 换一个 6 孔的：当场不通过
    odd["ports"][0]["spec"]["hole_count"]["value"] = 6
    from freecad_addon.core.attach import check_link

    bad = check_link(lib.get(RED), "output_flange", odd, "a_face")
    assert bad["status"] == "fail" and any("孔数 8 ≠ 6" in f["message"] or "孔数 6 ≠ 8" in f["message"] for f in bad["findings"]), bad


def test_flange_sits_outside_the_reducer(run_out, tmp_path):
    """接上以后法兰从减速器输出端面往外长，不是钻进减速器里"""
    from freecad_addon.core.geometry import bbox
    from freecad_addon.core.scene import Scene
    from kb.library import JsonLibrary, LayeredLibrary

    ent, comp = _confirm(run_out, tmp_path)
    lib = LayeredLibrary(ent, JsonLibrary(ROOT / "data" / "library"))
    s = Scene()
    s.place("red", lib.get(RED))
    s.place("fl", comp)
    s.connect("red.output_flange", "fl.a_face")
    z = [bbox(s.component(n), s.pose(n)) for n in ("red", "fl")]
    assert z[0]["max_mm"][2] == pytest.approx(46) and (z[1]["min_mm"][2], z[1]["max_mm"][2]) == pytest.approx((46, 58))


def test_model_that_disagrees_with_the_design_gets_no_ports(run_out, tmp_path):
    from freecad_addon.core import ai_design as C

    g = run_out["result"]["rounds"][run_out["result"]["chosen_round"] - 1]["geometry"]
    g["b"]["pcd_mm"] = 66.0                                            # 设计改了，模型没重做
    with pytest.raises(C.ConfirmError, match="量不到"):
        _confirm(run_out, tmp_path)


def test_parts_without_ports_keep_their_envelope(tmp_path):
    from kb.enterprise import EnterpriseLibrary

    ent = EnterpriseLibrary(tmp_path / "ent", create=True)
    assert ent.model_file({"category": "custom_part", "ports": [], "params": {}}) is None

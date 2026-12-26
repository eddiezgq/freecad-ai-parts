"""细则-F16：裂纹表、断裂与裂纹扩展在“分析设置”里的写法，曲线、报告。不需要 FreeCAD。"""

from __future__ import annotations

import pytest

from freecad_addon.fc import fem_crack as CR
from freecad_addon.fc import fem_curves as C
from freecad_addon.fc import fem_setup as S


def test_crack_row_round_trip():
    c = CR.crack_of("深 a mm=3；半长 c mm=4.5；尺寸依据=磁粉探伤；深度方向=0,1,0", "corner")
    assert c == {"shape": "corner", "depth_mm": 3, "half_length_mm": 4.5, "size_basis": "磁粉探伤", "depth_direction": [0, 1, 0]}
    assert CR.crack_of(CR.crack_text(c), "corner") == c
    f = CR.fracture_of("断裂韧度 MPa·√m=60；韧度出处=试验报告 12；C=1e-8；n=3；m=0.6；扩展数据出处=试验报告 13")
    assert f == {"toughness_mpa_sqrt_m": 60, "toughness_basis": "试验报告 12", "growth": {"c": 1e-8, "n": 3, "walker_m": 0.6, "source": "试验报告 13"}}
    assert CR.fracture_of(CR.fracture_text(f)) == f
    lib = CR.fracture_of("扩展数据库=7075-T651-LT")
    assert lib == {"growth": {"library": "7075-T651-LT"}} and CR.fracture_of(CR.fracture_text(lib)) == lib and CR.fracture_of("") == {}


@pytest.mark.parametrize(("fn", "msg"), [
    (lambda: CR.crack_of("深 a mm=3；半长 c mm=3", "surface"), "尺寸依据"),
    (lambda: CR.crack_of("深 a mm=3；半长 c mm=3；尺寸依据=x", "corner"), "深度方向"),
    (lambda: CR.fracture_of("断裂韧度 MPa·√m=60"), "韧度出处"),
    (lambda: CR.fracture_of("C=1e-8；n=3"), "扩展数据出处"),
    (lambda: CR.fracture_of("扩展数据库=没有"), "没有"),
    (lambda: CR.fracture_of("扩展数据库=7075-T651-LT；n=3"), "不要再写"),
    (lambda: S.step_of("crack_growth", {"crack": "k1"}), "最小载荷比最大载荷"),
    (lambda: S.step_of("fracture", {"crack": "k1", "limit_factor": 2.0}), "塑性极限依据"),
    (lambda: S.step_of("fracture", {"crack": "k1", "limit_factor": 2.0, "limit_basis": "x", "compute_limit": True}), "只写一样"),
    (lambda: CR.check([{"id": "k1"}], []), "还没选位置"),
    (lambda: CR.check([], [{"id": "s1", "type": "fracture"}]), "哪条裂纹")])
def test_missing_input_is_refused(fn, msg):
    with pytest.raises(S.SetupError, match=msg):
        fn()


def test_steps_round_trip():
    for kind, text, want in (
            ("fracture", "裂纹=k1；所需系数=1.5；算塑性极限=是；塑性极限时限 s=600", {"required_factor": 1.5, "limit_load": {"method": "compute", "time_limit_s": 600}}),
            ("fracture", "裂纹=k1；塑性极限倍数=2.2；塑性极限依据=净截面", {"limit_load": {"method": "given", "factor": 2.2, "basis": "净截面"}}),
            ("crack_growth", "裂纹=k1；最小载荷比最大载荷=-1；要求次数=1e6；步长核查=否", {"min_over_max": -1, "cycles_required": 1e6, "step_check": False})):
        st = S.step_of(kind, S.parse_params(kind, text))
        assert st == {"type": kind, "crack": "k1", **want}
        assert S.step_of(kind, S.parse_params(kind, S.format_params(st))) == st


def _result(kind):
    from kb.validation import errors  # noqa: F401  结果外壳不在这里校验

    fr = {"s_mm": [0, 1, 2], "angle_deg": [0, 90, 180], **{k: [1.0, 2.0, 1.0] for k in ("k1_mpa_sqrt_m", "k2_mpa_sqrt_m", "k3_mpa_sqrt_m", "k_total_mpa_sqrt_m")}}
    s = {"id": "s1", "type": kind, "front": fr, "crack": {"id": "k1"}}
    if kind == "fracture":
        return {**s, "fad": {"curve": [[0, 1], [1, .6]], "lr": .4, "kr": .3}}
    return {**s, "critical_size_mm": [5, 6], "growth": [{"cycles": 0, "depth_mm": 3, "half_length_mm": 4}, {"cycles": 1e5, "depth_mm": 5, "half_length_mm": 6}]}


def test_result_curves(tmp_path):
    f = C.charts({"data": {"steps": [_result("fracture")]}})
    assert [x["mark"] for x in f] == [(.4, .3), None]
    g = C.charts({"data": {"steps": [_result("crack_growth")]}})
    assert g[0]["mark"] == (1e5, 5) and g[0]["y2"] == [4, 6] and len(g) == 2
    assert C.draw(f + g, tmp_path / "x.png").is_file()

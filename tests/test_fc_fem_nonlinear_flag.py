"""接管手建分析时认不认得“几何非线性”：FreeCAD 1.1 是文字选项，26.3 改成了是 / 否。"""

from types import SimpleNamespace as N

import pytest

pytestmark = pytest.mark.freecad


@pytest.mark.parametrize("value,large", [("nonlinear", True), ("linear", False), (True, True), (False, False)])
def test_large_deformation_is_read_from_both_versions(value, large):
    from freecad_addon.fc.fem_flow import _fem_steps

    steps = _fem_steps(N(Group=[N(AnalysisType="static", GeometricalNonlinearity=value)]))
    assert steps[0].get("large_deformation", False) is large

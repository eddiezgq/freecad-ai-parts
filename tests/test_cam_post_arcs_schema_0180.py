"""cam-post/1 的可选字段 arcs（ADR-0180）：enabled 布尔、fit_tol_mm 0 < x ≤ 0.01，别的键不收；不写照旧有效。"""

from __future__ import annotations

import pytest

from analysis.cam import postcfg

BASE = {"format": "cam-post/1", "id": "t-arcs", "name": "t", "family": "fanuc", "kinds": ["mill"], "source": "测试"}


@pytest.mark.parametrize("arcs", [None, {"enabled": True}, {"enabled": False, "fit_tol_mm": 0.002}, {"fit_tol_mm": 0.01}])
def test_arcs_accepted(arcs):
    postcfg.check({**BASE, **({"arcs": arcs} if arcs is not None else {})})


@pytest.mark.parametrize("arcs", [{"enabled": "yes"}, {"fit_tol_mm": 0}, {"fit_tol_mm": 0.02}, {"tol": 0.002}, True])
def test_arcs_rejected(arcs):
    with pytest.raises(postcfg.PostConfigError):
        postcfg.check({**BASE, "arcs": arcs})

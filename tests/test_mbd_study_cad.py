"""ADR-0216：研究变量指向 CAD 参数（/cad:对象名/属性）时，只能由问渠 CAD 改 CAD、重建模型；脚本直接跑要报清楚。"""

from __future__ import annotations

import pytest

from analysis.mbd import study as SD
from tests.test_mbd_live_series import _pendulum


def test_study_with_cad_variable_needs_the_cad_side():
    st = {"format": "mbd-study/1", "name": "s", "model": _pendulum(), "method": "grid",
          "variables": [{"name": "L", "path": "/cad:Rod/Height", "low": 100, "high": 200, "levels": 2}],
          "metrics": [{"id": "e", "kind": "final", "series": "measures.ang.values"}]}
    with pytest.raises(SD.StudyError, match="CAD"):
        SD.run(st)

"""分步加载还没有计算之前必须拒算（细则-F24）：当没看见的话，各步的载荷会一次全加上，悄悄算错"""

import pytest

from analysis.fea import study as S


def test_stages_are_refused_until_solved():
    st = {"steps": [{"id": "s", "type": "static", "stages": [{"id": "a", "factors": {}}, {"id": "b", "factors": {"c": 1}}]}],
          "load_cases": [{"id": "c", "kind": "operating"}], "loads": []}
    with pytest.raises(S.StudyInvalid, match="分步加载"):
        S._validate_cases(st)
    del st["steps"][0]["stages"]
    S._validate_cases(st)

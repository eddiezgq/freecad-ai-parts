"""装配体多体动力学核查结论在英文界面不夹中文（2026-11-29 本机验证：“不判——有驱动、阻尼或外力…”整行对不上表）。不联网。"""

from __future__ import annotations

import pytest

from assist.i18n import has_cjk, t

ST = pytest.importorskip("freecad_addon.core.mbd_study")


@pytest.mark.freecad
def test_verdict_notes_translate_cleanly():
    data = {"verification": [
        {"name": "能量守恒（无驱动、无阻尼、无外力时的相对漂移）", "value": None, "limit": None, "status": "unknown",
         "note": "有驱动、阻尼或外力，系统不守恒，不判"},
        {"name": "约束残差（全部约束，含删去的冗余约束）", "value": 0.0, "limit": 1e-8, "status": "pass"},
    ]}
    lines = ST.verdict(data)
    assert lines[0].endswith("（有驱动、阻尼或外力，系统不守恒，不判）")
    for line in lines:
        assert not has_cjk(t(line, "en")), t(line, "en")

"""装配体多体动力学核查结论在英文界面不夹中文（2026-11-29 本机验证：“不判——有驱动、阻尼或外力…”整行对不上表）。不联网。"""

from __future__ import annotations

import pytest

from assist.i18n import has_cjk, t

ST = pytest.importorskip("freecad_addon.core.mbd_study")


@pytest.mark.freecad
def test_verdict_notes_translate_cleanly():
    data = {"verification": [
        {"name": "功能平衡（动能变化 = 外力和驱动做的功）", "value": None, "limit": None, "status": "unknown",
         "note": "有运动副摩擦，它们做的功没单独算，不判"},          # 0.5 起有外力、驱动时按动能定理判（线索第 51 条）
        {"name": "约束残差（全部约束，含删掉的冗余约束）", "value": 0.0, "limit": 1e-8, "status": "pass"},
    ]}
    lines = ST.verdict(data)
    assert lines[0].endswith("（有运动副摩擦，它们做的功没单独算，不判）")
    for line in lines:
        assert not has_cjk(t(line, "en")), t(line, "en")

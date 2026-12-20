"""ADR-0260 S2a 补充：方案族模板放件（轴、盘套）的示意载荷放在哪、F3 怎么算。"""

from __future__ import annotations

import json
from pathlib import Path

from engine.fixture import scheme as S

ROOT = Path(__file__).resolve().parent.parent
I3 = ((1, 0, 0), (0, 1, 0), (0, 0, 1))


def _pl(segs=(), axis=None):
    return S.Placement("x", rotation=I3, offset=(0.0, 0.0, 0.0), part_segs=list(segs), axis=axis)


def test_top_spots_plane_uses_outline_extremes_and_center():
    import math
    circ = [[30 + 20 * math.cos(k * math.pi / 28), 20 * math.sin(k * math.pi / 28), 10] for k in range(56)]
    g = {"faces": [
        {"surface": "plane", "normal": [0, 0, 1], "outline": circ, "center": [30, 0, 10]},
        {"surface": "plane", "normal": [0, 0, 1], "outline": [[0, 0, 5], [50, 0, 5], [50, 50, 5], [0, 50, 5]], "center": [25, 25, 5]},
    ]}
    spots, where, width = S.top_spots(g, _pl())
    assert abs(width - 40) < 0.5                                                 # 圆形端面：面宽 ≈ 直径
    assert "F0" in where and len(spots) == 5 and all(abs(p[2] - 10) < 1e-9 for p in spots)
    assert all(math.hypot(p[0] - 30, p[1]) <= 20 + 1e-6 for p in spots)      # 圆形端面：点都在面上，不在外接矩形角上
    assert spots[-1][:2] == (30, 0)


def test_top_spots_uses_top_line_of_highest_revolved_segment():
    """轴横放：外圆没有外轮廓数据，按模板的回转段取最高那段的顶母线两端和中点"""
    from engine.fixture import assemble as A
    segs = [(A.Box((10, -6, 14), (90, 6, 26)), (10, 90, 6.0)), (A.Box((90, -4, 16), (120, 4, 24)), (90, 120, 4.0)),
            (A.Box((0, -9, 11), (10, 9, 29)), (0, 10, None))]                 # 不是整圈外圆的段不算
    g = {"faces": [{"surface": "plane", "normal": [0, 0, 1], "outline": [[0, -2, 23], [5, -2, 23], [5, 2, 23]], "center": [2, 0, 23]}]}
    spots, where, width = S.top_spots(g, _pl(segs, ((0.0, 0.0, 20.0), (1.0, 0.0, 0.0))))
    assert width == 12.0                                                         # 轴横放：面宽取外圆直径
    assert "顶母线" in where and "Ø12" in where
    assert [round(p[0]) for p in spots] == [10, 50, 90] and all(abs(p[2] - 26) < 1e-9 and abs(p[1]) < 1e-9 for p in spots)


def test_scheme_parts_get_illustrative_hold_verdict():
    """轴、盘套模板放件也算 F3，记示意结论，压板力用族表下限"""
    from tools.fixture_m1 import auto_plan as AU
    from tools.fixture_m1 import run_job as J
    rp, rc = J.real_library()
    for part in ("wq_lowershaft", "nist_ftc_11", "wq_gr302"):
        r = AU.one(f"examples/fixtures/parts/{part}_geometry.json", AU.settings(), rp, rc)
        h = r["runs"]["real"]["items"]["夹得住"]
        assert h.get("label") in ("示意通过", "示意不通过"), part
        assert any(m.startswith("F3：") for _, m in h["findings"])
        assert any(m.startswith("用了示意值") for _, m in h["findings"])
        assert any("压在零件上的力下限" in m for _, m in h["findings"])
    assert json.loads((ROOT / "schema/rules/illustrative-cutting.json").read_text(encoding="utf-8"))["operation"]["load_face"] \
        == "top_up_plane_or_top_line"


def test_cut_width_limited_by_face_width():
    """表第 3 版：切宽 = min(刀径, 载荷面宽)；面宽不知道取刀径（偏安全）"""
    import json as _j

    from tools.fixture_m1 import auto_plan as AU
    t_ = _j.loads((ROOT / "schema/rules/illustrative-cutting.json").read_text(encoding="utf-8"))
    assert AU.ae_of(t_, 12.0)[0] == 12.0
    assert AU.ae_of(t_, 80.0)[0] == t_["params"]["d_mm"]["value"]
    assert AU.ae_of(t_, None)[0] == t_["params"]["d_mm"]["value"] and "偏安全" in AU.ae_of(t_, None)[1]
    _, c_w, _ = AU.illustrative("x", "3-2-1", [1], 12.0)
    _, c_d, _ = AU.illustrative("x", "3-2-1", [1], None)
    assert c_w.cutting.fc_n < c_d.cutting.fc_n                                   # 窄面切削力小

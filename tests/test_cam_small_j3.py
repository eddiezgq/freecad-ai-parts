"""M49 P1 包 J 第三批：文档与小错（书 1 章④、15 章②、31 章⑥）。"""

from __future__ import annotations

import math

import pytest

from analysis import cam
from freecad_addon.fc import cam_surface_eval as E
from tests.verification import record, record_verdict


def _flip(threads):
    s = {"mode": "turn", "machine": "EX-LATHE", "segments": [[24, 30], [40, 60]], "stock_d_mm": 44, "threads": threads,
         "machine_sim": {"chuck": {"jaw_len": 20, "jaw_d": 80}}}
    r = cam.run(s)
    assert r["status"] == "ok", r["messages"]
    return {p["side"]: [c["text"] for c in p["checks"] if c["level"] == "warn"] for p in r["data"]["programs"]}


def test_flip_setup_gripping_external_thread_is_flagged():
    """书 1 章④、31 章⑥：右端 M24 外螺纹 Z0 ~ Z−26，调头卡爪夹 20 mm——夹在螺纹上要提示；没有螺纹不提示"""
    w = _flip([{"z_start": 0, "z_end": -26, "d": 24, "pitch": 1.5}])
    hit = [t for t in w["left"] if t.startswith("调头装夹卡爪夹在外螺纹上")]
    assert hit and not [t for t in w["right"] if "夹在外螺纹上" in t], w
    assert not [t for t in _flip([])["left"] if "夹在外螺纹上" in t]
    record_verdict(("调头夹在外螺纹上要提示", "flipped setup gripping a thread is flagged"), "warn" if hit else "pass", "warn")


def test_surface_theory_returns_inf_where_passes_cannot_meet():
    """书 15 章②：R3 球头、等高步距 0.5——缓坡上两圈沿面间距 Δz / sin θ > 2R 时中间切不到，返回 inf（θ = 0 原来除零、
    1°–3° 原来抛异常）；5° 时按式子 (R − √(R² − (Δz/2sinθ)²)) / cosθ"""
    assert all(math.isinf(E.theory_waterline(3.0, 0.5, t)) for t in (0.0, 1.0, 2.0, 3.0))
    s5 = math.sin(math.radians(5.0))
    want = (3.0 - math.sqrt(9.0 - (0.5 / (2 * s5)) ** 2)) / math.cos(math.radians(5.0))
    record(("等高刀路 5° 坡残留（平面式）", "waterline scallop on a 5° slope (flat formula)"), E.theory_waterline(3.0, 0.5, 5.0), want,
           tol=1e-12, unit="mm", formula="(R − √(R² − (Δz / 2 sin θ)²)) / cos θ")
    assert math.isinf(E.theory_parallel(3.0, 7.0, 0.0)) and E.theory_parallel(3.0, 2.0, 0.0) == 3.0 - math.sqrt(8.0)


def test_millturn_path_length_counts_circumference():
    """书 23 章③：车铣铣削段的路程按工件坐标里的小段算——圆柱面上 Ø44 走 90°、Z 走 20：√((22·π/2)² + 20²)（2° 一段的弦长）"""
    from analysis.cam import sim
    from tests.test_cam_millturn_c2b import MT_MACH, PROG

    p = sim.parse(PROG, MT_MACH)
    out = sim.timing(p, MT_MACH)
    mv = [m for m in p["moves"] if m.get("mill") == "cyl" and m["t"] == "feed"][-1]
    chord = sum(math.dist(a, b) for a, b, _w in mv["pieces"])
    want = math.hypot(22 * math.pi / 2, 20)
    record(("车铣圆柱面螺旋段路程", "mill-turn helix path length"), chord, want, tol=2e-4, unit="mm", formula="√((rθ)² + Δz²)")
    assert chord == pytest.approx(want, rel=2e-4) and out["cut_len_mm"] > chord


def test_g28_xy_goes_via_intermediate_point_and_keeps_z():
    """书 3 章⑬：G00 X30 Y20 Z5 / G28 X0 Y0——FANUC、LinuxCNC 经中间点 (0, 0) 回 X、Y 参考点，Z 不动（原来到 Z 行程上限）；
    X、Y 参考点在工件坐标里的位置机床文件没写，报未知"""
    from analysis.cam import machines, sim

    m = machines.get("EX-VMC")
    p = sim.parse("%\nO1\nG21 G17 G90\nT1 M06\nS1000 M03\nG00 X30. Y20. Z5.\nG28 X0 Y0\nM30\n%", m)
    assert p["moves"][-1]["b"] == pytest.approx((0.0, 0.0, 5.0))
    assert any(w["level"] == "unknown" and w["text"].startswith("G28 回 X / Y 参考点") for w in p["warnings"])
    z = sim.parse("%\nO1\nG21 G17 G90\nT1 M06\nS1000 M03\nG00 X30. Y20. Z5.\nG91 G28 Z0\nM30\n%", m)
    assert z["moves"][-1]["b"][:2] == pytest.approx((30.0, 20.0)) and not z["warnings"]

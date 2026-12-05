"""M49 P1 包 K5a：机床与多通道（书 3 章⑦、24 章②⑤）——回读比圆弧分 G02 / G03；同步切断限速取主、副主轴小的；
两刀架互碰取样按速度加密。"""

from __future__ import annotations

import copy
import math
import re

import numpy as np
import pytest

from analysis import cam
from analysis.cam import channels as CH
from analysis.cam import machines, rs274, sim
from tests.verification import record, record_verdict


def test_arc_compare_knows_direction():
    """书 3 章⑦：圆心 (0, 0)、起点 (10, 0)、终点 (0, 10)。逆时针（G03）是 90° 的短弧，第三象限的点 (−7.07, −7.07) 不在上面；
    顺时针（G02）是 270° 的长弧，它在上面——原来只比半径，两个都算 0"""
    a = (10.0, 0.0, 0.0)
    p = (-10 / math.sqrt(2), -10 / math.sqrt(2), 0.0)
    q = (10 / math.sqrt(2), 10 / math.sqrt(2), 0.0)
    ccw = {"t": "arc", "plane": "XY", "b": (0.0, 10.0, 0.0), "c": (0.0, 0.0), "cw": False}
    cw = {**ccw, "cw": True}
    assert rs274._on_arc(q, a, ccw) == pytest.approx(0.0, abs=1e-9)
    assert rs274._on_arc(p, a, ccw) == pytest.approx(math.dist(p, a), abs=1e-9)          # 不在短弧上：按到端点距离算，远大于容差
    assert rs274._on_arc(p, a, cw) == pytest.approx(0.0, abs=1e-9)
    assert rs274._on_arc(q, a, cw) > 1.0
    record_verdict(("回读比圆弧分 G02 / G03", "readback arc comparison tells G02 from G03"), "fail", "fail")


def test_sync_parting_rpm_limited_by_sub_spindle(monkeypatch):
    """书 24 章②：副主轴最高 2000 r/min，同步切断两个主轴一起转——切断那道工序的限速不超过 2000（原来按主主轴照写 S3000）"""
    from tests.test_cam_twin_c4b import PART

    m = copy.deepcopy(machines.get("EX-MT-TS"))
    m["model"]["sub_spindle"]["max_rpm"] = 2000.0
    real = machines.get
    monkeypatch.setattr(machines, "get", lambda mid, env=None: m if mid == "EX-MT-TS" else real(mid, env))
    r = cam.run({**PART, "machine_sim": None})
    assert r["status"] == "ok", r["messages"]
    g = r["data"]["programs"][0]["gcode"]
    seg = g[g.index("(切断)"):]
    lim = [float(x) for x in re.findall(r"G50 S(\d+(?:\.\d+)?)", seg)][:1]
    assert lim and lim[0] <= 2000.0, lim


def test_turret_clash_sampling_follows_speed():
    """书 24 章⑤：刀架快移 500 mm/s，间隙 1 mm——取样一步不超过 2 ms（一步相对走过 ≤ 1 mm）；停着时 0.05 s 一步。
    原来固定 0.05 s，快移一步走 25 mm，擦过时漏"""
    tr_fast = {"segs": [(0.0, 0.2, np.array([0.0, 0, 0]), np.array([100.0, 0, 0]), 1)], "total": 0.2}
    tr_still = {"segs": [], "total": 0.0}
    ts = list(CH.sample_times(tr_fast, tr_still, margin=1.0))
    steps = np.diff(ts)
    record(("快移时两刀架互碰取样步长", "turret clash sampling step during a rapid"), float(steps[:-1].max()), 0.002, tol=1e-9, unit="s",
           formula="dt = margin / (v1 + v2) = 1 / 500")
    assert steps[:-1].max() == pytest.approx(0.002) and ts[-1] == pytest.approx(0.2)
    slow = {"segs": [(0.0, 1.0, np.array([0.0, 0, 0]), np.array([1.0, 0, 0]), 1)], "total": 1.0}
    assert np.diff(list(CH.sample_times(slow, tr_still)))[:-1].max() == pytest.approx(CH.STEP)


def _tt_home2(tmp_path, monkeypatch, x2):
    import json

    m = copy.deepcopy(machines.model("EX-MT-TT"))
    m["id"], m["name"] = "TT-HOME2", "通道 2 换刀点改动（测试）"
    m["channels"][1]["lathe_home_mm"] = [float(x2), m["channels"][1]["lathe_home_mm"][1]]
    d = tmp_path / "machines"
    d.mkdir()
    (d / "tt.json").write_text(json.dumps(m), encoding="utf-8")
    monkeypatch.setenv("FAP_MACHINES", str(d))


def test_parked_lower_turret_checked_at_transfer(tmp_path, monkeypatch):
    """书 24 章④：EX-MT-TT 只把通道 2 换刀点 X 改成 100——副主轴过来接料时卡盘罩过停着的下刀架刀尖，原来两条程序照出、不报；
    现在报“通道 2 停在换刀点的刀”碰撞。换刀点原样（离卡盘够远）不报"""
    from tests.test_cam_channels_c4c import PART as PART_TT

    _tt_home2(tmp_path, monkeypatch, 100.0)
    r = cam.run({**PART_TT, "machine": "TT-HOME2"})
    assert r["status"] == "ok", r["messages"]
    errs = [c["text"] for c in r["data"]["programs"][0]["checks"] if c["level"] == "error"]
    assert any("通道 2 停在换刀点" in e for e in errs), errs
    ok = cam.run(PART_TT)
    assert not [c["text"] for c in ok["data"]["programs"][0]["checks"] if c["level"] == "error" and "通道 2 停在换刀点" in c["text"]]
    record_verdict(("双刀架交接时查停着的另一个刀架", "twin transfer checks the parked second turret"), "fail", "fail")


MUTANTS = [  # 书 28 章②（表 28.3.2）：车间常见的 13 种改错；原来回读只比类型和终点，只查出 2 种
    ("进给多写一位", "F200.0", "F2000.0"),
    ("转速少写一位", "S4000 M03", "S400 M03"),
    ("转向写反", "S4000 M03", "S4000 M04"),
    ("冷却漏了", "G43 Z5.0 H01 M08", "G43 Z5.0 H01"),
    ("换错刀（H 不变）", "T4 M06", "T5 M06"),
    ("工件坐标系写错", "G54\nS4000", "G55\nS4000"),
    ("长度补偿号写错", "H04", "H01"),
    ("长度补偿漏了", "G43 Z5.0 H01 M08", "Z5.0 M08"),
    ("进给方式写错", "G90 G94", "G90 G95"),
    ("小数点丢了", "G43 Z5.0 H01", "G43 Z5 H01"),
    ("终点差 2 µm", "X70.123", "X70.125"),
    ("切削写成快移", "G01 Z-3.0", "G00 Z-3.0"),
    ("主轴停写早了", "G01 Z-3.0", "M05\nG01 Z-3.0"),
]


def test_readback_catches_shop_floor_mistakes():
    """书 28 章②：FANUC 正式程序改一处，13 种改法回读都判“不一致”（原来只查出终点差、G01 写成 G00 两种）；原程序判一致"""
    from tests.test_cam_post_q5 import MSIM_MILL, _mill_prog

    r = cam.run({"mode": "program", "machine": "EX-VMC", "program": _mill_prog(), "stock": {"box": [0, 0, 100, 60], "height": 40},
                 "machine_sim": MSIM_MILL, "post": "fanuc"})
    p = r["data"]["programs"][0]
    t, g = p["release"]["text"], p["gcode"]
    mach = machines.get("EX-VMC")
    assert cam._same_path(g, t, mach, iso=True)
    missed = []
    for what, old, new in MUTANTS:
        assert old in t, what
        if cam._same_path(g, t.replace(old, new, 1), mach, iso=True):
            missed.append(what)
    record(("回读查出的车间常见改错（13 种）", "shop-floor program mistakes caught by readback (of 13)"), 13 - len(missed), 13, tol=0,
           unit="", formula="book table 28.3.2")
    assert not missed, missed


HOME_PROG = "%\nO1\nT1 M06\nG54\nS3000 M03\nG00 X10.0 Y10.0\nG43 Z5.0 H01\nG01 Z-1.0 F300.0\nG00 Z5.0\nG28 G91 Z0.0\nG90\nM30\n%\n"


def test_home_z_from_tool_length_and_work_offset():
    """书 2 章②：HAAS-VF-2（真实机床，基准点 Z 356、Z 上限 254）刀长 120、工件零点 Z −300——起点和 G28 的程序 Z
    = 356 + 254 − 120 − (−300) = 790，不是 Z 上限 254；缺工件零点时报未知"""
    cfg = {"tools": {"1": {"tool": "EM10", "length_mm": 120.0}}, "work_offset_mm": [0.0, 0.0, -300.0]}
    m = cam._with_home_z(machines.get("HAAS-VF-2"), cfg)
    pr = sim.parse(HOME_PROG, m)
    z0 = pr["moves"][0]["a"][2]
    record(("回参考点的程序 Z（刀长 120、工件零点 Z −300）", "program Z at machine home (tool 120, work offset Z −300)"), z0, 790.0,
           tol=1e-9, unit="mm", formula="gauge Z + Z max − tool length − work offset Z = 356 + 254 − 120 + 300")
    assert z0 == pytest.approx(790.0)
    assert not [w for w in pr["warnings"] if "回参考点" in w["text"]]
    m2 = cam._with_home_z(machines.get("HAAS-VF-2"), {"tools": cfg["tools"]})
    assert any(w["level"] == "unknown" and "回参考点（G28）的程序 Z" in w["text"] for w in sim.parse(HOME_PROG, m2)["warnings"])
    assert "home_z_unknown" not in cam._with_home_z(machines.get("EX-VMC"), {})       # 示例机床照旧

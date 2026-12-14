"""ADR-0251：刀具寿命——按刀号统计切削进给用量，一刃能做几件、这批要备几刃；缺数据报未知，不估。"""

import json
import math

import pytest

from analysis import cam
from analysis.cam import toollife as LF
from analysis.cam import tools as TL
from tests import test_cam_machine_sim as MS

DRILL = """%
O1000
G90 G17 G21 G40 G80
T4 M06
G54 G00 X10. Y10. S800 M03
G43 Z50. H4
G81 X10. Y10. Z-10. R2. F100.
X20.
X30. Y20.
G80
G00 Z50.
M30
%"""

LATHE = """%
O1000
G21 G18 G40 G99
T0101
G50 S2000
G96 S200 M03
G00 X52. Z2.
G01 Z-30. F0.2
X60.
G00 X100. Z100.
M30
%"""


def _lib(tmp_path, life, tool_id="EM10"):
    lib = json.loads(TL.EXAMPLE.read_text(encoding="utf-8"))
    for t in lib["tools"]:
        if t["id"] == tool_id:
            if life is None:
                t.pop("life", None)
            else:
                t["life"] = life
    p = tmp_path / "lib.json"
    p.write_text(json.dumps(lib, ensure_ascii=False), encoding="utf-8")
    return str(p)


def _mill(tmp_path, life, **kw):
    ms = {**MS.OK, "tool_library": _lib(tmp_path, life)}
    r = cam.run({**MS.MILL, "machine_sim": ms, **kw})
    assert r["status"] == "ok", r["messages"]
    return r["data"]["programs"][0]


def _life_checks(p):
    return [c for c in p["checks"] if c["text"].startswith("T1 ")]


# ---------------- 用量统计（所有设置都有，不影响检查）----------------

def test_usage_by_tool_matches_cycle_time():
    r = cam.run({**MS.MILL, "machine_sim": MS.OK})
    t = r["data"]["programs"][0]["time"]
    assert set(t["by_tool"]) == {"1"}
    u = t["by_tool"]["1"]
    assert u["cut_s"] == pytest.approx(t["cut_s"], abs=1e-3)
    assert u["cut_len_mm"] == pytest.approx(t["cut_len_mm"], abs=1e-3)
    assert u["rpm_max"] > 0
    assert "tool_life" not in r["data"]["programs"][0]


def test_drill_cycle_counts_holes_and_feed_time():
    r = cam.run({"mode": "check", "machine": "EX-VMC", "gcode": DRILL})
    u = r["data"]["programs"][0]["time"]["by_tool"]["4"]
    assert u["holes"] == 3
    assert u["cut_len_mm"] == pytest.approx(36.0)          # 每孔从 R2 进给到 Z-10，G81 快退
    assert u["cut_s"] == pytest.approx(36.0 / 100.0 * 60.0)
    assert u["rpm_max"] == pytest.approx(800.0)


def test_lathe_cutting_speed_from_css():
    r = cam.run({"mode": "check", "machine": "EX-LATHE", "gcode": LATHE})
    u = r["data"]["programs"][0]["time"]["by_tool"]["1"]
    assert u["vc_work_max_m_min"] == pytest.approx(200.0, rel=1e-6)


def test_no_tool_life_setting_leaves_checks_unchanged(tmp_path):
    base = cam.run({**MS.MILL, "machine_sim": MS.OK})["data"]["programs"][0]
    p = _mill(tmp_path, [{"limit_min": 60.0}])
    assert [c["text"] for c in p["checks"]] == [c["text"] for c in base["checks"]]
    assert "tool_life" not in p


# ---------------- 寿命核对 ----------------

def test_parts_per_edge_and_edges_for_batch(tmp_path):
    p = _mill(tmp_path, [{"limit_min": 60.0, "warn_min": 10.0}], tool_life={"parts": 100})
    use = p["time"]["by_tool"]["1"]["cut_s"] / 60.0
    k = math.floor(60.0 / use)
    row = p["tool_life"][0]
    assert row["tool"] == 1 and row["id"] == "EM10" and row["status"] == "ok"
    assert row["parts_per_edge"] == k
    assert row["edges"] == math.ceil(100 / k)
    assert row["warn_after_part_time"] == math.ceil((60.0 - 10.0) / use)
    (c,) = _life_checks(p)
    assert c["level"] == "info" and f"一刃能做 {k} 件" in c["text"] and f"要 {math.ceil(100 / k)} 刃" in c["text"]


def test_count_life_caps_parts(tmp_path):
    p = _mill(tmp_path, [{"limit_min": 600.0, "limit_count": 3}], tool_life={})
    assert p["tool_life"][0]["parts_per_edge"] == 3


def test_one_part_exceeds_life_warns(tmp_path):
    p = _mill(tmp_path, [{"limit_min": 1.0}], tool_life={})
    (c,) = _life_checks(p)
    assert c["level"] == "warn" and "一件做不完就到寿命" in c["text"]
    assert p["tool_life"][0]["status"] == "warn"


def test_missing_life_is_unknown(tmp_path):
    p = _mill(tmp_path, None, tool_life={})
    (c,) = _life_checks(p)
    assert c["level"] == "unknown" and "没写寿命" in c["text"]


def test_unmapped_tool_is_unknown():
    r = cam.run({**MS.MILL, "machine_sim": {**MS.OK, "tools": {"2": {"tool": "BN6", "length_mm": 100}}}, "tool_life": {}})
    texts = [c["text"] for c in r["data"]["programs"][0]["checks"] if c["level"] == "unknown"]
    assert any(t.startswith("T1：") and "寿命没核对" in t for t in texts)


def test_material_group_selects_entry(tmp_path):
    life = [{"iso_group": "M", "limit_min": 5.0}, {"iso_group": "P", "limit_min": 600.0}]
    p = _mill(tmp_path, life, tool_life={}, kienzle="C45E")      # C45E：P 组
    assert p["tool_life"][0]["iso_group"] == "P" and p["tool_life"][0]["status"] == "ok"
    p = _mill(tmp_path, [{"iso_group": "M", "limit_min": 60.0}], tool_life={}, kienzle="C45E")
    (c,) = _life_checks(p)
    assert c["level"] == "unknown" and "没有 P 组" in c["text"]
    p = _mill(tmp_path, [{"iso_group": "P", "limit_min": 60.0}], tool_life={})
    (c,) = _life_checks(p)
    assert c["level"] == "unknown" and "材料组不知道" in c["text"]


def test_faster_than_recorded_speed_is_unknown(tmp_path):
    p0 = _mill(tmp_path, [{"limit_min": 600.0}], tool_life={})
    vc = math.pi * 10.0 * p0["time"]["by_tool"]["1"]["rpm_max"] / 1000.0
    p = _mill(tmp_path, [{"limit_min": 600.0, "vc_m_min": round(vc * 0.9, 1)}], tool_life={})
    (c,) = _life_checks(p)
    assert c["level"] == "unknown" and "不按泰勒公式估" in c["text"]
    p = _mill(tmp_path, [{"limit_min": 600.0, "vc_m_min": round(vc * 1.1, 1)}], tool_life={})
    assert p["tool_life"][0]["status"] == "ok"


def test_life_unknown_needs_ack_before_release(tmp_path):
    ms = {**MS.OK, "tool_library": _lib(tmp_path, None)}
    r = cam.run({**MS.MILL, "machine_sim": ms, "tool_life": {}, "post": "fanuc"})
    rel = r["data"]["programs"][0]["release"]
    assert rel is not None
    assert any("没写寿命" in u["text"] for u in rel["unconfirmed"])


def test_bad_tool_life_setting_fails():
    for bad in ({"parts": 0}, {"parts": 2.5}, {"part": 3}, "yes"):
        r = cam.run({**MS.MILL, "machine_sim": MS.OK, "tool_life": bad})
        assert r["status"] != "ok", bad


# ---------------- 纯函数与加载时检查 ----------------

def test_per_edge_arithmetic():
    pe = LF.per_edge({"limit_min": 60.0, "warn_min": 10.0, "limit_count": 20, "warn_count": 5}, 7.0)
    assert pe["parts_by_time"] == 8 and pe["parts_by_count"] == 20 and pe["parts_per_edge"] == 8
    assert pe["warn_after_part_time"] == 8            # 做完第 8 件剩 4 min ≤ 10
    assert pe["warn_after_part_count"] == 15


def test_load_rejects_duplicate_group_and_bad_warn(tmp_path):
    for life in ([{"iso_group": "P", "limit_min": 60.0}, {"iso_group": "P", "limit_min": 30.0}],
                 [{"limit_min": 60.0}, {"limit_count": 30}],
                 [{"limit_min": 60.0, "warn_min": 60.0}],
                 [{"limit_count": 10, "warn_count": 12}]):
        with pytest.raises(TL.ToolError):
            TL.load(_lib(tmp_path, life))
    TL.load(_lib(tmp_path, [{"iso_group": "P", "limit_min": 60.0}, {"limit_count": 30}]))

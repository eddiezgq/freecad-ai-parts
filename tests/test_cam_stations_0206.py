"""多工位（ADR-0206，对标清单 A12）：一排虎钳夹同样的零件，每个工位一个工件坐标（G54–G59）。

结果对照用手算基准（ADR-0166 第 3 条第 2 款）：N 个工位、K 把刀——按刀具排换刀 K 次、按工位排 N·K 次；
每个工位的走刀与单件逐段相同（只差工件坐标）；切削时间是单件的 N 倍。
"""

from __future__ import annotations

import copy
import re

import pytest

from analysis import cam
from analysis.cam import posttrial as PT
from tests.verification import record, record_verdict


def _job(post="fanuc", **st):
    job = PT.mill_job(post)
    if st:
        job["stations"] = st
    return job


def _prog(job):
    r = cam.run(job)
    assert r.get("data"), r
    return r["data"]["programs"][0]


@pytest.fixture(scope="module")
def single():
    return _prog(_job())


@pytest.fixture(scope="module")
def by_tool():
    return _prog(_job(count=3, order="tool", pitch_mm=[150, 0, 0]))


def test_no_stations_unchanged(single):
    """count 1、start 1 与不写 stations 出的程序逐字相同（单件程序不受影响）"""
    one = _prog(_job(count=1, start=1, order="tool", pitch_mm=[150, 0, 0]))
    assert one["release"]["text"] == single["release"]["text"]
    assert "STATION" not in single["release"]["text"]


def test_tool_order_fanuc(single, by_tool):
    """按刀具：3 把刀 × 3 个工位，换刀 3 次；同一把刀换工位先 G28 回 Z 参考点再换 G55 / G56；整机仿真按各工位零点查过"""
    txt = by_tool["release"]["text"]
    assert by_tool["machine_sim"]["status"] != "error"
    n_tc = len(re.findall(r"^T\d+ M06$", txt, re.MULTILINE))
    assert n_tc == 3
    assert [ln for ln in txt.splitlines() if re.fullmatch(r"G5[4-9]", ln)] == ["G54", "G55", "G56"] * 3
    assert len(re.findall(r"^G91 G28 Z0\.0$", txt, re.MULTILINE)) == 3 * 2 + 1        # 每把刀换两次工位 + 程序末了
    assert txt.count("M05") == 3                                              # 同一把刀换工位不停主轴
    n1 = len(re.findall(r"^T\d+ M06$", single["release"]["text"], re.MULTILINE))
    record(("多工位按刀具排的换刀次数（3 个工位）", "tool changes, 3 stations ordered by tool"), n_tc, n1, tol=0, rel=False,
           formula="K 把刀 → K 次 / K tools -> K changes")
    ratio = by_tool["time"]["cut_s"] / single["time"]["cut_s"]
    assert abs(ratio - 3.0) < 0.01                                            # 切削时间 = 单件 × 工位数
    assert by_tool["time"]["tool_s"] == single["time"]["tool_s"]              # 换刀时间不变（还是 3 次）
    record(("多工位切削时间 / 单件（3 个工位）", "cutting time ratio to a single part, 3 stations"), ratio, 3.0, tol=0.01,
           formula="N 个工位 → N 倍 / N stations -> N times")
    zh = "多工位按刀具排：3 个工位 3 把刀换刀 3 次，各工位 G54–G56，同刀换工位先回 Z 参考点，正式程序回读与仿真一致"
    en = ("multiple work offsets ordered by tool: 3 stations, 3 tools, 3 tool changes, G54-G56, Z home before each offset change "
          "with the same tool; released program reads back identical to the simulated one")
    record_verdict((zh, en), "pass", "pass")


def test_station_order():
    """按工位：一个工位干完再到下一个，每个工位都换 3 次刀（3 × 3 = 9）"""
    p = _prog(_job(count=3, order="station", pitch_mm=[150, 0, 0]))
    txt = p["release"]["text"]
    assert len(re.findall(r"^T\d+ M06$", txt, re.MULTILINE)) == 9
    assert [ln for ln in txt.splitlines() if re.fullmatch(r"G5[4-9]", ln)] == ["G54"] * 3 + ["G55"] * 3 + ["G56"] * 3


def test_each_station_same_moves(single, by_tool):
    """每个工位的走刀与单件逐段相同（工件坐标里），只差工件坐标系"""
    from analysis.cam import machines as M
    from analysis.cam import sim

    mach = M.get("EX-VMC")
    a = [m for m in sim.parse(single["gcode"], mach)["moves"] if m["t"] != "rapid" and not m.get("home")]
    b = [m for m in sim.parse(by_tool["gcode"], mach)["moves"] if m["t"] != "rapid" and not m.get("home")]
    assert len(b) == 3 * len(a)
    for w in (54, 55, 56):
        bw = [m for m in b if m.get("wcs") == w]
        by_tool_n: dict = {}
        for m in bw:
            by_tool_n.setdefault(m["tool"], []).append(m["b"])
        ref: dict = {}
        for m in a:
            ref.setdefault(m["tool"], []).append(m["b"])
        assert by_tool_n == ref


@pytest.mark.parametrize("post", ["haas-mill", "mitsubishi-m800-mill", "hnc", "fagor-8065", "siemens", "heidenhain"])
def test_posts_release(post):
    """各家都出：ISO 家族 G54–G56；西门子同样；海德汉换预设点 CYCL DEF 247 Q339；正式程序回读与仿真一致才出"""
    p = _prog(_job(post, count=3, order="tool", pitch_mm=[150, 0, 0]))
    assert p.get("release"), [c["text"] for c in p["checks"] if c["level"] == "error"]
    txt = p["release"]["text"]
    if post == "heidenhain":
        assert [int(x) for x in re.findall(r"Q339=\+(\d)", txt)] == [1, 2, 3] * 3
        assert txt.count("M140 MB MAX") == 3 * 2 + 1
    else:
        assert all(f"G5{k}" in txt for k in (4, 5, 6))


def test_siemens_five_six_use_g505():
    """西门子 G58、G59 是可编程平移：第 5、6 个工位写可设定零点 G505、G506，回读还原成第 5、6 个工件坐标"""
    job = _job("siemens", count=6, order="tool", pitch_mm=[110, 0, 0])
    job["program"]["ops"] = job["program"]["ops"][:1]
    job["stock"] = {"box": [0, 0, 100, 60], "height": 40}
    job["machine_sim"] = {**job["machine_sim"], "work_offset_mm": [-330, 0, 40]}
    p = _prog(job)
    txt = p["release"]["text"]
    assert [ln for ln in txt.splitlines() if re.fullmatch(r"G5\d\d?", ln)] == ["G54", "G55", "G56", "G57", "G505", "G506"]
    assert not re.search(r"^G5[89]$", txt, re.MULTILINE)


def test_travel_checked_per_station():
    """整机仿真按各工位的零点查行程：间距 900 mm 时第 2、3 个工位超出 X 行程，程序不出"""
    p = _prog(_job(count=3, pitch_mm=[900, 0, 0]))
    assert p["release"] is None
    assert any("超出行程" in c["text"] and c["level"] == "error" for c in p["checks"])
    record_verdict(("多工位：第 2 个工位超出 X 行程必须报错、不出程序", "multiple work offsets: station beyond X travel must be an error"),
                   "fail", "fail")


def test_fixture_per_station():
    """夹具每个工位一份：夹具放在刀路上，两个工位都报，报错带工位"""
    job = _job(count=2, pitch_mm=[150, 0, 0])
    job["machine_sim"] = {**copy.deepcopy(job["machine_sim"]),
                          "fixtures": [{"id": "clamp", "name": "压板", "box_mm": [45, 25, -1, 55, 35, 10]}]}
    p = _prog(job)
    errs = [c["text"] for c in p["checks"] if c["level"] == "error"]
    assert any("（G54）" in t for t in errs) and any("（G55）" in t for t in errs)


def test_num_refused():
    """NUM 选工件零点不是 G55–G59：多工位不出程序，写明原因"""
    p = _prog(_job("num-flexium", count=2, pitch_mm=[150, 0, 0]))
    assert p["release"] is None
    assert any("NUM" in c["text"] and "ADR-0206" in c["text"] for c in p["checks"])


@pytest.mark.parametrize("st, msg", [
    ({"count": 7, "pitch_mm": [110, 0, 0]}, "G59"),
    ({"count": 2, "start": 6, "pitch_mm": [110, 0, 0]}, "G59"),
    ({"count": 2, "order": "fast", "pitch_mm": [110, 0, 0]}, "order"),
    ({"count": 2}, "pitch_mm"),
    ({"count": 2, "pitch_mm": [50, 0, 0]}, "毛坯重叠"),
    ({"count": 2, "offsets_mm": [[0, 0, 40], [150, 0, 60]]}, "Z 要相同"),
    ({"count": 2, "offsets_mm": [[0, 0, 40]]}, "2 个工位"),
])
def test_setup_errors(st, msg):
    r = cam.run(_job(**st))
    assert r.get("status") == "failed" or not r.get("data"), r
    assert msg in str(r)


def test_explicit_offsets_and_start():
    """offsets_mm 逐个给、start 从第 2 个工件坐标起（G55、G56）"""
    p = _prog(_job(count=2, start=2, offsets_mm=[[-100, 0, 40], [100, 50, 40]]))
    txt = p["release"]["text"]
    assert [ln for ln in txt.splitlines() if re.fullmatch(r"G5[4-9]", ln)] == ["G55", "G56"] * 3


def test_mill_mode_features():
    """2.5 轴特征（mode = mill）同样能多工位"""
    job = {"mode": "mill", "machine": "EX-VMC", "post": "fanuc", "stock": {"box": [0, 0, 80, 60], "height": 30},
           "features": [{"type": "pocket", "rect": [20, 15, 60, 45], "corner_r": 6, "depth": 4, "tool_d": 10}],
           "machine_sim": {"work_offset_mm": [-150, 0, 40], "tools": {"1": {"tool": "EM10", "length_mm": 120}}},
           "stations": {"count": 4, "order": "tool", "pitch_mm": [100, 0, 0]}}
    p = _prog(job)
    assert p.get("release"), [c["text"] for c in p["checks"] if c["level"] == "error"]
    assert any("多工位：4 个工位" in c["text"] for c in p["checks"])


def test_turn_refused():
    r = cam.run({**PT.turn_job("fanuc"), "stations": {"count": 2, "pitch_mm": [0, 100, 0]}})
    assert "只做了铣削" in str(r)


def test_job_properties_to_stations():
    """FreeCAD 作业属性 → stations：单件不写；间距“X, Y”换成 [x, y, 0]；写错报错"""
    from types import SimpleNamespace

    from freecad_addon.fc import cam_objects as CO

    assert CO.station_setup(SimpleNamespace(Stations=1, StationStart=1, StationOrder="tool", StationPitch="")) is None
    assert CO.station_setup(SimpleNamespace(Stations=3, StationStart=2, StationOrder="station", StationPitch="150，0")) == \
        {"count": 3, "start": 2, "order": "station", "pitch_mm": [150.0, 0.0, 0.0]}
    with pytest.raises(CO.CamObjError):
        CO.station_setup(SimpleNamespace(Stations=2, StationStart=1, StationOrder="tool", StationPitch="150"))

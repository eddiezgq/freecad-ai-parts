"""车床刀尖圆弧磨损模式补偿（ADR-0227）：轨迹仍按名义 rε 电脑补偿，精车外圆快移到起点开 G42、最后快移 G40，
精镗开 G41；机床刀补号的刀尖 R 只放磨损。仿真按磨损 0 走，12 家车床后处理出程序、回读一致；大隈 T 码写 6 位。"""

from __future__ import annotations

import re

import pytest

from analysis import cam
from analysis.cam import machines, okuma, paths, posttrial, sim
from tests.verification import record_verdict

LATHES = ["fanuc", "gsk", "hnc", "haas-lathe", "knd-fi-lathe", "mazak-smooth-lathe", "mitsubishi-m800-lathe", "syntec-lathe",
          "okuma-osp-lathe", "siemens", "num-flexium", "fagor-8065"]
PROFILE = [(0.0, 34.0), (-1.0, 36.0), (-20.0, 36.0), (-30.0, 40.0), (-60.0, 40.0)]


def _job(post=None, comp="wear", cycles=False, bore=False, rough_comp=False):
    j = {**posttrial.TURN, "cycles": cycles, "cut": {"finish": {"vc": 150.0, "f": 0.15, **({"comp": comp} if comp else {})},
                                                     **({"rough": {"vc": 180.0, "f": 0.25, "ap": 2.5, "comp": "wear"}} if rough_comp else {})}}
    j.pop("threads")
    if bore:
        j["bore"] = {"segments": [[20, 15]], "drill_d": 12, "cut": {"vc": 120.0, "f": 0.1, "ap": 1.0, "comp": "wear"}}
    if post:
        j["post"] = post
    return j


def _prog(**kw):
    r = cam.run(_job(**kw))
    assert r["status"] == "ok", r["messages"]
    return r["data"]["programs"][0]


def test_paths_only_flag_two_rapids():
    """turn_finish：轨迹与电脑补偿逐点相同，只在第一段快移标 right、最后一段快移标 off"""
    a = paths.turn_finish(PROFILE, 44.0, 0.15, nose_r=0.8)
    b = paths.turn_finish(PROFILE, 44.0, 0.15, nose_r=0.8, comp="wear")
    strip = [{k: v for k, v in m.items() if k not in ("comp", "text")} for m in b]
    assert strip == [{k: v for k, v in m.items() if k != "text"} for m in a]
    flagged = [(i, m["t"], m["comp"]) for i, m in enumerate(b) if m.get("comp")]
    assert flagged == [(1, "rapid", "right"), (len(b) - 1, "rapid", "off")]
    c = paths.turn_bore([(0.0, 20.0), (-15.0, 20.0)], 12.0, 1.0, 0.1, nose_r=0.4, comp="wear")
    fl = [(m["t"], m["comp"]) for m in c if m.get("comp")]
    assert fl == [("rapid", "left"), ("rapid", "off")]
    assert c[-1]["comp"] == "off"


def test_wear_mode_program_matches_computer_comp():
    """出 G42 / G40 的程序去掉这两个字后与电脑补偿的程序（除程序头那一行）逐行相同；仿真过切相同；没有 G41 / G42 的未知项"""
    w, c = _prog(post="fanuc"), _prog(post="fanuc", comp=None)
    gw = w["release"]["text"]
    assert re.search(r"^G00 G42 X38\.0 Z2\.0 M08$", gw, re.MULTILINE)
    assert len(re.findall(r"\bG42\b", gw)) == 1 and len(re.findall(r"\bG40\b", gw)) == 2     # 第一行模态一个，关补偿一个

    def strip(t):
        return [re.sub(r"\s*\bG4[02]\b", "", ln) for ln in t.splitlines()[1:] if "WEAR" not in ln and "FINGERPRINT" not in ln and not ln.startswith("G21 ")]

    assert strip(gw) == strip(c["release"]["text"])
    assert not [x for x in w["checks"] if x["level"] in ("unknown", "error") and re.search(r"G4[12]", x["text"])]
    assert any(x["level"] == "warn" and "只填磨损" in x["text"] for x in w["checks"])
    assert "T0202 TIP3" in gw
    record_verdict(("车床磨损模式刀补：G42 在快移到起点那一段开、G40 在最后快移关，其余与电脑补偿逐行相同",
                    "Lathe wear-mode nose compensation: G42 on the approach rapid, G40 on the final rapid; otherwise identical to computer compensation"),
                   "pass", "pass")


@pytest.mark.parametrize("post", LATHES)
def test_wear_mode_release_all_lathes(post):
    """12 家车床后处理都出程序（回读与仿真刀路一致才出）；精车外圆 G42、精镗 G41，各一次 G40"""
    p = _prog(post=post, bore=True)
    rel = p["release"]
    assert rel, [x["text"] for x in p["checks"] if x["level"] == "error"]
    t = rel["text"]
    assert len(re.findall(r"\bG42\b", t)) == 1 and len(re.findall(r"\bG41\b", t)) == 1
    assert not re.search(r"\bG4[12]\b[^\n]*\bD\d", t)          # 车床 G41 / G42 不带 D
    if post == "okuma-osp-lathe":
        assert re.search(r"^T020202$", t, re.MULTILINE) and re.search(r"^T060606$", t, re.MULTILINE)
        assert re.search(r"^T0101$", t, re.MULTILINE)          # 没开补偿的刀照旧 4 位


def test_cycles_finish_written_as_moves():
    """有固定循环时：G71 粗车照旧，磨损模式的精车不出 G70 / CYCLE95"""
    for post, cyc in (("fanuc", "G70"), ("siemens", "CYCLE95")):
        t = _prog(post=post, cycles=True)["release"]["text"]
        assert "G71" in t or "CYCLE95" in t
        if cyc == "G70":
            assert "G70" not in t
        else:
            assert t.count("CYCLE95(") == 1                        # 只有粗车那一次
        assert re.search(r"\bG42\b", t)


def test_okuma_t_round_trip_and_mismatch():
    text = "%\nO1001\nG21 G18 G40 G97 G99\nT0202\nG00 G42 X38.0 Z2.0\nG01 Z-20.0 F0.15\nG00 G40 Z2.0\nT0303\nM30\n%\n"
    ok = okuma.to_okuma(text, lathe=True)
    assert "\nT020202\n" in ok and "\nT0303\n" in ok
    assert okuma.to_fanuc(ok, lathe=True).count("T0202") == 1
    okuma.check_codes(ok, lathe=True)
    with pytest.raises(okuma.OkumaError):
        okuma.to_fanuc(ok.replace("T020202", "T030202"), lathe=True)


def test_sim_rules_lathe():
    """车床规则：G41 不带 D 不报错；只走 Z 的段可以在补偿中；补偿中车螺纹、换刀、没关补偿报错误"""
    m = machines.get("EX-LATHE")
    good = "G21 G18 G40 G97 G99\nT0202\nG97 S800 M03\nG00 G42 X38.0 Z2.0\nG01 Z-20.0 F0.15\nX44.0\nG00 G40 Z2.0\nM30\n"
    r = sim.parse(good, m, wear_comp=True)
    assert not [w for w in r["warnings"] if w["level"] == "error"]
    bad = "G21 G18 G40 G97 G99\nT0202\nG97 S800 M03\nG00 G42 X38.0 Z2.0\nG32 Z-20.0 F1.5\nG00 X44.0\nT0303\nG00 X50.0\nM30\n"
    errs = [w["text"] for w in sim.parse(bad, m, wear_comp=True)["warnings"] if w["level"] == "error"]
    assert any("车螺纹" in e for e in errs)
    assert any("换了刀" in e for e in errs)
    assert any("程序结束" in e for e in errs)
    arc = "G21 G18 G40 G97 G99\nT0202\nG97 S800 M03\nG00 X38.0 Z2.0\nG01 Z0 F0.1\nG02 G42 X40.0 Z-1.0 R1.0\nG00 G40 X50.0\nM30\n"
    assert any("圆弧" in w["text"] for w in sim.parse(arc, m, wear_comp=True)["warnings"] if w["level"] == "error")


def test_bad_settings_rejected():
    for kw in ({"comp": "cutter"}, {"rough_comp": True}):
        r = cam.run(_job(post="fanuc", **kw))
        assert r["status"] == "failed" and any("comp" in m or "磨损模式" in m for m in r["messages"]), r["messages"]

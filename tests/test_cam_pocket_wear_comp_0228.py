"""型腔的磨损模式刀补（ADR-0228）：每层由里往外的环不变，走到贴壁一圈起点那一段开 G41，贴壁一圈走完回到开补偿前那一点、
这一段 G40；12 家铣床后处理出程序、回读一致。"""

from __future__ import annotations

import re

import pytest

from analysis import cam
from analysis.cam import machines, paths, postproc, posttrial, sim
from analysis.cam.paths import CamError
from freecad_addon.core.cam_input import parse_features
from tests.verification import record_verdict

POSTS = ["fanuc", "hnc", "haas-mill", "knd-fi-mill", "mazak-smooth-mill", "mitsubishi-m800-mill", "syntec-mill", "okuma-osp-mill",
         "siemens", "heidenhain", "num-flexium", "fagor-8065"]


def _run(post=None, comp=None, rect=(0, 0, 60, 40), cr=5):
    f = {"type": "pocket", "rect": list(rect), "corner_r": cr, "depth": 10, **({"comp": comp} if comp else {})}
    job = {"mode": "mill", "machine": "EX-VMC", "stock": {"box": [-5, -5, rect[2] + 5, rect[3] + 5], "height": 40},
           "machine_sim": posttrial.MSIM_MILL, "features": [f], **({"post": post} if post else {})}
    r = cam.run(job)
    assert r["status"] == "ok", r["messages"]
    return r["data"]["programs"][0]


def _pocket(comp=None, entry="ramp", rect=(0, 0, 60, 40)):
    return paths.mill_pocket(rect, 5.0, 10.0, 10.0, 0.5, 5.0, 600.0, 200.0, entry=entry, comp=comp)


@pytest.mark.parametrize("entry", ["ramp", "helix"])
def test_paths_only_one_extra_move_per_layer(entry):
    """磨损模式：去掉每层多出的回程段和 comp 标记后与电脑补偿逐点相同；开在贴壁一圈第一段、回程关，回程终点是开补偿前那一点"""
    a, b = _pocket(entry=entry), _pocket("wear", entry=entry)
    off = [i for i, m in enumerate(b) if m.get("comp") == "off"]
    on = [i for i, m in enumerate(b) if m.get("comp") == "left"]
    assert len(on) == len(off) == 2                       # 深 10、每层 5：两层
    rest = [{k: v for k, v in m.items() if k != "comp"} for i, m in enumerate(b) if i not in off]
    for k, i in enumerate(off):                            # 回程后在开补偿前那一点抬刀（原来在贴壁一圈起点抬刀）
        j = i + 1 - (k + 1)
        assert rest[j]["t"] == "rapid" and (rest[j]["x"], rest[j]["y"]) == (b[i]["x"], b[i]["y"])
        rest[j] = {**rest[j], "x": a[j]["x"], "y": a[j]["y"]}
    assert rest == a
    for i_on, i_off in zip(on, off, strict=True):
        assert (b[i_off]["x"], b[i_off]["y"]) == (b[i_on - 1]["x"], b[i_on - 1]["y"])
        assert b[i_off - 1]["x"] == b[i_on]["x"] and b[i_off - 1]["y"] == b[i_on]["y"]     # 贴壁一圈闭合后才关
        assert math_dist(b[i_on - 1], b[i_on]) > 1.0
        assert b[i_off + 1]["t"] == "rapid"


def math_dist(p, q):
    return ((p["x"] - q["x"]) ** 2 + (p["y"] - q["y"]) ** 2) ** 0.5


def test_single_ring_from_entry_point():
    """窄型腔（里面只剩一条中线）：从中线端点走过去开补偿，开补偿前那一点在贴壁一圈里面"""
    b = paths.mill_pocket((0, 0, 24, 14), 0.0, 5.0, 10.0, 0.5, 5.0, 600.0, 200.0, comp="wear")
    i = next(i for i, m in enumerate(b) if m.get("comp") == "left")
    assert 5.0 < b[i - 1]["x"] < 19.0 and 5.0 < b[i - 1]["y"] < 9.0
    assert (b[i]["x"], b[i]["y"]) != (b[i - 1]["x"], b[i - 1]["y"])


def test_too_narrow_refused():
    with pytest.raises(CamError, match="磨损模式"):
        paths.mill_pocket((0, 0, 10, 40), 0.0, 5.0, 10.0, 0.5, 5.0, 600.0, 200.0, comp="wear")


def test_wear_pocket_program_and_checks():
    """数控编程窗口写法“磨损补偿”→ comp wear；程序 G41 D01 两次、G40 两次，没有 G41 的未知项，有 D 号提醒；仿真过切与电脑补偿相同"""
    assert parse_features("型腔 0 0 60 40 5 10 磨损补偿")[0]["comp"] == "wear"
    w, c = _run(comp="wear"), _run()
    g = w["gcode"]
    assert len(re.findall(r"^G41 D01 ", g, re.MULTILINE)) == 2 and len(re.findall(r"^G40 ", g, re.MULTILINE)) == 2
    assert not [x for x in w["checks"] if x["level"] in ("unknown", "error") and "G41" in x["text"]]
    assert any(x["level"] == "warn" and "几何半径填 0" in x["text"] for x in w["checks"])
    assert w["sim"]["over_cells"] == c["sim"]["over_cells"] == 0
    record_verdict(("型腔磨损模式刀补：贴壁一圈 G41 D01 开、回程 G40 关，刀心路径与电脑补偿相同",
                    "Pocket wear-mode compensation: G41 D01 on the wall pass, G40 on the return move; tool-centre path identical to computer compensation"),
                   "pass", "pass")


@pytest.mark.parametrize("post", POSTS)
def test_wear_pocket_release_all_posts(post):
    """12 家铣床后处理出程序、回读一致；回读后开补偿的 D 号是 1"""
    p = _run(post, "wear")
    assert p["release"] is not None, [x["text"] for x in p["checks"] if x["level"] == "error"]
    back = postproc.to_fanuc(p["release"]["text"], post, False)
    rc = [(m["rc"], m["rcd"]) for m in sim.parse(back, machines.get("EX-VMC"), wear_comp=True)["moves"] if m.get("rc")]
    assert rc and set(rc) == {(41, 1)}


def test_comp_value_checked():
    with pytest.raises(Exception, match="comp 只能是"):
        _run(comp="control")

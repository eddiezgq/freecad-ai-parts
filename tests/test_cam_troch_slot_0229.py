"""摆线铣槽（ADR-0229）：刀心点都在刀心圆或长圆上、每圈起止在右侧、圆心间距 = 步距；仿真不过切不留料；
比整刀径铣槽层数少、时间短；12 家铣床后处理出程序；缺省选刀、切屑变薄进给；报错与窗口写法。"""

from __future__ import annotations

import itertools
import math
import re

import pytest

from analysis import cam
from analysis.cam import arcfit, machines, paths, postcfg, postproc, posttrial, tools
from analysis.cam.paths import CamError
from freecad_addon.core.cam_input import InputError, parse_features
from tests.verification import record_verdict

POSTS = ["fanuc", "hnc", "haas-mill", "knd-fi-mill", "mazak-smooth-mill", "mitsubishi-m800-mill", "syntec-mill", "okuma-osp-mill",
         "siemens", "heidenhain", "num-flexium", "fagor-8065"]
A, B, W, D = (10.0, 20.0), (40.0, 20.0), 16.0, 10.0      # 槽 a→b、槽宽、刀径 → 刀心圆半径 3


def _run(post=None, troch=True, depth=8.0, **kw):
    f = {"type": "slot", "a": list(A), "b": list(B), "width": W, "depth": depth, **({"troch": True} if troch else {}), **kw}
    job = {"mode": "mill", "machine": "EX-VMC", "stock": {"box": [0, 0, 50, 40], "height": 40},
           "machine_sim": posttrial.MSIM_MILL, "features": [f], **({"post": post} if post else {})}
    r = cam.run(job)
    assert r["status"] == "ok", r["messages"]
    return r["data"]["programs"][0]


def _path(pitch=1.0, depth=8.0, ap=4.0):
    return paths.mill_slot_troch(A, B, W, depth, D, ap, 800.0, pitch=pitch)


def test_points_on_circles_and_stadium():
    """切削平走的点：在某个刀心圆上（离圆心 rc），或在长圆上；螺旋下刀的点在 a 端刀心圆上"""
    rc = (W - D) / 2
    mv = _path()
    for m in mv:
        if m["t"] != "feed":
            continue
        da = math.hypot(m["x"] - A[0], m["y"] - A[1])
        # 离槽中线（线段 a-b）的距离：刀心圆上的点 ≤ rc；长圆上的点 = rc
        t = min(max((m["x"] - A[0]) / (B[0] - A[0]), 0.0), 1.0)
        dl = math.hypot(m["x"] - (A[0] + t * (B[0] - A[0])), m["y"] - A[1])
        assert dl <= rc + 1e-9
        if m["z"] > -4.0 + 1e-9 and m["z"] < 0.5 - 1e-9:      # 第一层螺旋下刀
            assert abs(da - rc) < 1e-9
    arcs = [m["arc"] for m in mv if m.get("arc")]
    for m in mv:
        if m.get("arc"):
            assert abs(math.hypot(m["x"] - m["arc"]["cx"], m["y"] - m["arc"]["cy"]) - rc) < 1e-9 and m["arc"]["cw"] is False
    assert arcs


def test_loops_start_right_and_pitch():
    """圆心等分槽长、间距不大于给定步距；圈间连接沿右侧壁（y = 20 − rc）"""
    mv = _path(pitch=1.3)
    xs = sorted({round(m["arc"]["cx"], 9) for m in mv if m.get("arc") and m["z"] == -4.0})
    assert xs[0] == A[0] and xs[-1] == B[0] and len(xs) == math.ceil(30 / 1.3) + 1
    gaps = {round(q - p, 9) for p, q in itertools.pairwise(xs)}
    assert len(gaps) == 1 and gaps.pop() <= 1.3
    links = [m for m in mv if m["t"] == "feed" and m["z"] == -4.0 and not m.get("arc")]
    assert links and all(abs(m["y"] - 17.0) < 1e-9 for m in links[:-1])   # 最后一段是长圆的直边（左侧）


def test_arcs_fit_exactly():
    """标了真圆弧的点按 ADR-0180 照写：每圈两个 G03 半圆，起点终点都在圆上"""
    mv = _path()
    out = arcfit.apply({"ops": [{"moves": mv}]})["ops"][0]["moves"]
    n_loops = 31 * 2                                     # 槽长 30、步距 1：31 个圆心，两层
    arcs = [m for m in out if m["t"] == "arc"]
    assert len(arcs) == n_loops * 2 + 2 * 2              # 每层长圆两端各一个半圆
    pos = None
    for m in out:
        if m["t"] == "arc":
            assert abs(math.hypot(pos[0] - m["cx"], pos[1] - m["cy"]) - 3.0) < 1e-9 and not m["cw"]
        if "x" in m:
            pos = (m["x"], m["y"])


def test_sim_exact_and_faster_than_plain_slot():
    """材料去除仿真：摆线不过切、不留料；比整刀径铣槽（缺省每层 1 mm）层数少、时间短"""
    t, s = _run(), _run(troch=False)
    assert t["sim"]["over_cells"] == 0 and t["sim"]["under_cells"] == 0
    assert t["sim"]["ap_max_mm"] == 4.0 and s["sim"]["ap_max_mm"] == 1.0
    assert t["time"]["total_s"] < s["time"]["total_s"] / 3
    assert "摆线铣槽：宽 16 深 8，刀具 Ø10，步距 1，分 2 层" in t["gcode"]
    record_verdict(("摆线铣槽：刀心绕圈前进、最后沿壁一圈，槽形仿真不过切不留料",
                    "Trochoidal slot: looping tool centre plus a final wall pass; simulated slot has no gouge and no leftover"),
                   "pass", "pass")


def test_default_tool_and_chip_thinning():
    """缺省选刀：不大于槽宽 0.7 倍的最大立铣刀（16 → Ø10）；每齿进给按切屑变薄从 0.45D 换到 ae = 步距"""
    p = _run()
    assert "T01 立铣刀 Ø10" in p["gcode"]
    c = cam.DEFAULT_CUT["endmill"]
    fz = round(tools.thin_chip_fz(c["fz"], c["stepover"] * 10, 1.0, 10), 4)
    assert fz > c["fz"]
    rpm = paths.spindle_rpm(c["vc"], 10, machines.get("EX-VMC")["max_rpm"])
    feed = round(paths.mill_feed(fz, c["z"], rpm), 1)
    assert f"F{feed:g}" in p["gcode"].split("摆线铣槽：")[1]


@pytest.mark.parametrize("post", POSTS)
def test_release_all_posts(post):
    """12 家铣床后处理出程序；配置打开圆弧的出逆时针圆弧（G03 / G3 / DR+），没打开的照折线写"""
    p = _run(post)
    assert p["release"] is not None, [x["text"] for x in p["checks"] if x["level"] == "error"]
    txt = p["release"]["text"]
    arcs = re.search(r"(^|\s)G0?3(\s|$)|DR\+", txt, re.MULTILINE)
    on, _ = arcfit.enabled(postcfg.resolved(postproc.posts()[post]["cfg"]))
    assert bool(arcs) == on                              # NUM、发格配置里圆弧没打开：照折线写


def test_refusals():
    with pytest.raises(CamError, match="摆不开"):
        paths.mill_slot_troch(A, B, 12.0, 5.0, 10.0, 5.0, 800.0)
    with pytest.raises(CamError, match="要小于刀径"):
        paths.mill_slot_troch(A, B, 40.0, 5.0, 10.0, 5.0, 800.0, pitch=10.0)
    f = {"type": "slot", "a": [10, 20], "b": [40, 20], "width": 3.5, "depth": 2, "troch": True}
    r = cam.run({"mode": "mill", "machine": "EX-VMC", "stock": {"box": [0, 0, 50, 40], "height": 40}, "features": [f]})
    assert r["status"] != "ok" and "太窄" in " ".join(r["messages"])


def test_dialog_syntax():
    f = parse_features("槽 0 0 60 0 16 10 摆线 步距 1.5")[0]
    assert f["troch"] is True and f["pitch"] == 1.5 and f["width"] == 16.0
    assert "troch" not in parse_features("槽 0 0 60 0 16 10")[0]
    with pytest.raises(InputError, match="步距只用于摆线"):
        parse_features("槽 0 0 60 0 16 10 步距 1")

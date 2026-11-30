"""问渠CAM 双主轴接料前的动力刀工序（ADR-0106 F4）：主主轴一侧（右端）车完后铣键槽，再接料、切断、背面车削，一个正式程序；
铣削排在副主轴接料、切断之前。副主轴一侧（背面）的动力刀工序还没做，照旧不出、写明原因。示例机床 EX-MT-TS（虚构）。"""

from __future__ import annotations

import json

import pytest

from analysis import cam
from analysis.cam import millturn as MT
from tests.test_cam_millturn_c2b import _keyway_volume
from tests.test_cam_twin_c4b import PART, TWIN
from tests.verification import record_verdict

MILLTURN = {"live_on": ["M13"], "live_off": ["M15"], "c_on": ["M18"], "c_off": ["M19"]}
SIM = {**PART["machine_sim"], "tools": {**PART["machine_sim"]["tools"], "10": {"tool": "EM6", "length_mm": 40}}}


def _key():
    return [{"tool": {"n": 10, "d": 6.0}, "spindle": {"rpm": 3000}, "title": "键槽", "interp": {"cyl": 18.0},
             "moves": MT.keyway_moves(90.0, 18.0, 2.0, -5.0, -20.0, 6, 2, 200, 100)}]


@pytest.fixture()
def tw(tmp_path, monkeypatch):
    d = tmp_path / "posts"
    d.mkdir()
    (d / "tw.json").write_text(json.dumps({"format": "cam-post/1", "id": "tw", "name": "twin", "family": "fanuc", "kinds": ["lathe"],
                                           "source": "测试", "twin": TWIN, "millturn": MILLTURN}), encoding="utf-8")
    monkeypatch.setenv("FAP_POSTS", str(d))
    return "tw"


def test_twin_with_live_keyway_on_main_side(tw):
    """右端 Ø36 上 90° 方向键槽（宽 6、深 2、z −5 ~ −20）：铣掉的体积与积分值差 < 1%；整机仿真无碰撞；
    正式程序一个，键槽（G07.1 C18.0）在副主轴同步（M210）、夹紧（M220）之前；回读与仿真一致"""
    r = cam.run({**PART, "post": tw, "live_ops": {"right": _key()}, "machine_sim": SIM})
    assert r["status"] == "ok", r["messages"]
    right, left = r["data"]["programs"]
    assert right["sim"]["mill_removed_mm3"] == pytest.approx(_keyway_volume(r=18.0, r_bot=16.0, w=6.0, L=15.0), rel=0.01)
    assert not [c["text"] for c in right["checks"] if c["level"] == "error"]
    assert right["release"] is not None and left["release"] is None and right["twin"]["readback"] == "ok"
    t = right["release"]["text"].split("\n")
    i_mill, i_sync, i_clamp = (next(k for k, ln in enumerate(t) if w in ln) for w in ("G07.1 C18.0", "M210", "M220"))
    assert i_mill < i_sync < i_clamp
    record_verdict(("双主轴：主主轴一侧车完铣键槽，再接料、切断、背面车削，一个程序；去料与积分值一致",
                    "twin spindle: keyway milled on the main-spindle side before transfer, parting and back turning in one program; removed volume matches the integral"),
                   "pass", "pass")


def test_twin_live_ops_on_sub_side_refused():
    """副主轴一侧（背面）的动力刀工序：作业不算，写明还没做"""
    r = cam.run({**PART, "live_ops": {"left": _key()}, "machine_sim": SIM})
    assert r["status"] == "failed" and "副主轴一侧" in r["messages"][0]


def test_live_ops_before_parting():
    """车铣工序合并：铣削排在切断之前，其余车削之后"""
    from analysis.cam import _with_live

    ops = [{"title": "粗车"}, {"title": "精车"}, {"title": "切断", "part": True}]
    assert [o["title"] for o in _with_live(ops, [{"title": "键槽"}])] == ["粗车", "精车", "键槽", "切断"]

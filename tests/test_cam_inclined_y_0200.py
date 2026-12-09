"""ADR-0200：Y 轴斜装（在与 X 组成的平面里偏一个角）——程序按直角坐标写 Y，由数控系统的斜轴控制换到斜轴上；
整机仿真按斜轴算行程；检查清单写明要开斜轴控制、角度多少。上刀架（单通道车铣中心）、下刀架（两个刀架）都一样。"""

from __future__ import annotations

import json
import math

import pytest

from analysis import cam
from analysis.cam import machines as M
from analysis.cam import millturn as MT
from tests.test_cam_channels_c4c import CH, PART
from tests.test_cam_lower_turret_y_0197 import _back_flat, _slot_volume
from tests.test_cam_twin_c4b import TWIN
from tests.test_cam_twin_live import BACK_SIM, MILLTURN
from tests.verification import record_verdict

S15, C15 = math.sin(math.radians(15.0)), math.cos(math.radians(15.0))


def _raw(direction, channels=False):
    axes = [{"id": "X", "type": "linear", "direction": [1, 0, 0]}, {"id": "Y", "type": "linear", "direction": direction},
            {"id": "Z", "type": "linear", "direction": [0, 0, 1]}, {"id": "C", "type": "rotary", "direction": [0, 0, 1]}]
    raw = {"axes": axes}
    if channels:
        raw["channels"] = [{"id": 1, "axes": ["X", "Z"]}, {"id": 2, "axes": ["Y"]}]
    return raw


def test_tilt_note_angle_and_side():
    assert cam.y_tilt_note(_raw([0, 1, 0])) is None
    assert cam.y_tilt_note(_raw([0, -1, 0])) is None
    n = cam.y_tilt_note(_raw([S15, C15, 0]))
    assert n["level"] == "warn" and "15.00°" in n["text"] and "偏向 +X" in n["text"] and "斜轴控制" in n["text"]
    assert "偏向 −X" in cam.y_tilt_note(_raw([S15, -C15, 0]))["text"]      # 朝 −Y 装、往 +X 偏：Y 正向走时往 −X 偏
    assert cam.y_tilt_note(_raw([0, 1, 0], channels=True), 1) is None      # 通道 1 没有 Y 轴
    assert cam.lower_y_sign(_raw([-S15, C15, 0], channels=True), 2) == 1   # 斜装按主分量的正负
    assert cam.lower_y_sign(_raw([S15, -C15, 0], channels=True), 2) == -1


@pytest.fixture()
def posts(tmp_path, monkeypatch):
    d = tmp_path / "posts"
    d.mkdir()
    mt = {"live_on": ["M13"], "live_off": ["M15"], "c_on": ["M18"], "c_off": ["M19"]}
    (d / "p.json").write_text(json.dumps({"format": "cam-post/1", "id": "p", "name": "mill-turn", "family": "fanuc", "kinds": ["lathe"],
                                          "source": "测试", "millturn": mt}), encoding="utf-8")
    (d / "tw.json").write_text(json.dumps({"format": "cam-post/1", "id": "tw", "name": "twin", "family": "fanuc", "kinds": ["lathe"],
                                           "source": "测试", "twin": TWIN, "millturn": MILLTURN, "channels": CH["fanuc"]}), encoding="utf-8")
    monkeypatch.setenv("FAP_POSTS", str(d))
    monkeypatch.setenv("FAP_MACHINES_DIR", str(tmp_path / "machines"))


def _upper(direction):
    m = M.copy_model("EX-MT-CY", "MY-CY", "Y 轴斜装")
    next(a for a in m["axes"] if a["id"] == "Y")["direction"] = direction
    M.save_model(m)
    mv = MT.flat_moves({"angle": 90.0, "r_outer": 25.0, "depth": 3.0,
                        "shape": {"type": "slot", "a": [0.0, -10.0], "b": [0.0, -30.0], "width": 12.0}}, 6.0, 3.0, 200.0, 100.0)
    live = {"right": [{"tool": {"n": 10, "d": 6.0}, "spindle": {"rpm": 3000}, "title": "平底槽", "interp": {"index": 90.0}, "moves": mv}]}
    r = cam.run({"mode": "turn", "machine": "MY-CY", "segments": [[40, 30], [50, 40]], "live_ops": live, "post": "p",
                 "machine_sim": {"tools": {"10": {"tool": "EM6", "length_mm": 40}}, "chuck": {"jaw_len": 15, "jaw_d": 80}}})
    return r["data"]["programs"][0]


def test_upper_turret_inclined_y(posts):
    """EX-MT-CY 的 Y 偏向 +X 15°：Ø50 上的平底槽去料与 Y 正装相同、程序除程序头的机床指纹外相同（直角坐标），出程序；检查清单提示开斜轴控制、角度 15°；
    正装时没有这条"""
    straight, tilted = _upper([0, 1, 0]), _upper([S15, C15, 0])
    assert tilted["release"] is not None, [c["text"] for c in tilted["checks"] if c["level"] == "error"]
    assert tilted["sim"]["mill_removed_mm3"] == pytest.approx(straight["sim"]["mill_removed_mm3"])
    body = [[ln for ln in p["release"]["text"].split("\n") if "FINGERPRINT" not in ln] for p in (tilted, straight)]
    assert body[0] == body[1]                                              # 只有程序头里机床文件的指纹不同
    assert any("ADR-0200" in c["text"] and "15.00°" in c["text"] for c in tilted["checks"])
    assert not any("ADR-0200" in c["text"] for c in straight["checks"])


def _lower(direction):
    m = M.copy_model("EX-MT-TT", "MY-TT", "下刀架 Y2 斜装")
    m["axes"].append({"id": "Y2", "type": "linear", "carrier": "tool", "direction": direction, "min": -50.0, "max": 50.0, "rapid": 10000.0})
    m["channels"][1]["axes"].append("Y2")
    M.save_model(m)
    return cam.run({**PART, "machine": "MY-TT", "post": "tw", "back_tools": {**PART["back_tools"], "10": 20},
                    "live_ops": {"left": _back_flat()}, "machine_sim": BACK_SIM})


def test_lower_turret_inclined_y2(posts):
    """EX-MT-TT 加 Y2，朝 +Y、偏向 −X 15°：背面 Ø30 上的平底槽去料与积分值差 < 1%；两条程序都出、回读一致；
    通道 2 程序与 Y2 正装一样（G00 C90.0、Y2.0）；检查清单提示开斜轴控制，只提下刀架的 Y2"""
    r = _lower([-S15, C15, 0])
    assert r["status"] == "ok", r["messages"]
    right, left = r["data"]["programs"]
    assert left["sim"]["mill_removed_mm3"] == pytest.approx(_slot_volume(), rel=0.01)
    assert right["release"] is not None and left["release"] is not None
    notes = [c["text"] for c in left["checks"] if "ADR-0200" in c["text"]]
    assert len(notes) == 1 and "Y 轴 Y2 斜装" in notes[0] and "15.00°" in notes[0], notes
    t = left["release"]["text"].split("\n")
    i = t.index("G19")
    assert t[i - 1] == "G00 C90.0"
    assert " Y2.0 " in f" {next(ln for ln in t[i:] if ln.startswith('G00 X'))} "
    zh = "Y 轴斜装：下刀架 Y2 偏 15°，程序按直角坐标写、整机仿真按斜轴算，两条程序回读一致，去料与积分值一致，提示开斜轴控制"
    en = ("inclined Y axis: lower-turret Y2 tilted 15 deg, program in Cartesian Y and machine simulation on the inclined axis; "
          "both programs read back, removed volume matches the integral, angular axis control flagged")
    record_verdict((zh, en), "pass", "pass")


def test_y_tilted_toward_z_refused(posts):
    """Y 轴往 Z 偏（不在与 X 组成的平面里）：背面整机仿真沿 Z 镜像不了，作业不算、写明（ADR-0106 C4b-2 原有检查）"""
    r = _lower([0, 0.8, 0.6])
    assert r["status"] == "failed" and "镜像不了" in r["messages"][0]

"""ADR-0193：两个刀架的双主轴，背面（副主轴、下刀架）的动力刀工序——ADR-0151 的换算上再转 180°。
换算按几何逐点验算；EX-MT-TT 背面键槽两条程序都出、回读一致。"""

from __future__ import annotations

import json
import math

import pytest

from analysis import cam
from analysis.cam import postproc
from tests.test_cam_channels_c4c import CH, PART
from tests.test_cam_millturn_c2b import _keyway_volume
from tests.test_cam_twin_c4b import TWIN
from tests.test_cam_twin_live import BACK_SIM, MILLTURN, _back_key
from tests.verification import record_verdict


@pytest.mark.parametrize("s", [1, -1])
def test_lower_turret_transform_geometry(s):
    """模型点 (X, Y) 调头后是 (−X, Y)；换算后的值按真机床放回：下刀架 X2 朝机床 −X，
    副主轴 ISO（s = +1，C 绕机床 −Z）或镜像（s = −1，C 绕 +Z），应回到 (X, Y)"""
    for X, Y in ((7.0, 3.0), (-4.0, 9.0), (0.0, -6.0), (5.0, 0.0)):
        # 极坐标：平面一根轴是 X2（机床 −X），另一根是 X2 = r 处 +C 的切向（ISO：机床 +Y；镜像：−Y）
        (op,) = postproc.lower_live_ops([{"interp": "polar", "moves": [{"t": "feed", "x": -2 * X, "c": Y, "z": -1.0}]}], s)
        u, v = op["moves"][0]["x"] / 2, op["moves"][0]["c"]
        assert (-u, v if s == 1 else -v) == pytest.approx((X, Y))
        # 圆柱：特征的模型角 θ 要转到下刀架所在的机床 180°；按 ADR-0151 的约定 ISO 时机床角 = θ + C，镜像时 θ − C
        r = math.hypot(X, Y) or 1.0
        th_model = math.degrees(math.atan2(Y, X)) if (X or Y) else 0.0
        th_flip = math.degrees(math.atan2(Y, -X)) % 360 if (X or Y) else 180.0
        (op,) = postproc.lower_live_ops([{"interp": {"cyl": r}, "moves": [{"t": "feed", "x": 2 * r, "c": th_flip, "z": -1.0}]}], s)
        c = op["moves"][0]["c"]
        at = th_model + c if s == 1 else th_model - c
        assert math.cos(math.radians(at)) == pytest.approx(-1.0, abs=1e-9)


def test_lower_turret_index_refused():
    with pytest.raises(postproc.ReleaseError, match="下刀架"):
        postproc.lower_live_ops([{"interp": {"index": 30.0}, "moves": [{"t": "feed", "x": 10.0, "y": 1.0, "z": -1.0}]}], 1)


@pytest.fixture()
def post_ch(tmp_path, monkeypatch):
    d = tmp_path / "posts"
    d.mkdir()
    (d / "tw.json").write_text(json.dumps({"format": "cam-post/1", "id": "tw", "name": "twin", "family": "fanuc", "kinds": ["lathe"],
                                           "source": "测试", "twin": TWIN, "millturn": MILLTURN, "channels": CH["fanuc"]}), encoding="utf-8")
    monkeypatch.setenv("FAP_POSTS", str(d))
    return "tw"


def test_lower_turret_keyway_on_sub_side(post_ch):
    """EX-MT-TT 背面 Ø30 上 90° 键槽：去料与积分值差 < 1%；两条程序都出、回读一致；
    通道 2 的键槽 C 角 = 90 + 180（ADR-0151）+ 180（下刀架）= 90；检查清单提示下刀架加了 180°"""
    r = cam.run({**PART, "post": post_ch, "back_tools": {**PART["back_tools"], "10": 20}, "live_ops": {"left": _back_key()},
                 "machine_sim": BACK_SIM})
    assert r["status"] == "ok", r["messages"]
    right, left = r["data"]["programs"]
    assert left["sim"]["mill_removed_mm3"] == pytest.approx(_keyway_volume(r=15.0, r_bot=13.0, w=6.0, L=15.0), rel=0.01)
    errs = [c["text"] for p in (right, left) for c in p["checks"] if c["level"] == "error"]
    assert not errs, errs
    assert right["release"] is not None and left["release"] is not None
    assert any("下刀架" in c["text"] and "180" in c["text"] for c in left["checks"])
    t = left["release"]["text"].split("\n")
    i = next(k for k, ln in enumerate(t) if "G07.1 C15.0" in ln)
    first = next(ln for ln in t[i:] if ln.startswith("G00 X"))
    c = float(next(w for w in first.split() if w.startswith("C"))[1:])
    assert c == pytest.approx(90.0)
    record_verdict(("两个刀架：背面下刀架铣键槽，C 角在副主轴坐标上再加 180°，两条程序回读一致；去料与积分值一致",
                    "two turrets: back keyway milled by the lower turret with C turned another 180 deg, both programs read back; removed volume matches"),
                   "pass", "pass")

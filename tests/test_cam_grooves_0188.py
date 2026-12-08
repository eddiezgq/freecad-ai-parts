"""ADR-0188 第三节（书 23 章⑤）：车铣螺旋槽、凸轮槽（圆柱插补，展开图上的折线）。"""

from __future__ import annotations

import json
import math

import pytest

from analysis import cam
from analysis.cam import millturn as MT
from tests.test_cam_millturn_c2b import _keyway_volume
from tests.verification import record_verdict


def _post(tmp_path, monkeypatch):
    d = tmp_path / "posts"
    d.mkdir()
    mt = {"live_on": ["M13"], "live_off": ["M15"], "c_on": ["M18"], "c_off": ["M19"]}
    (d / "p.json").write_text(json.dumps({"format": "cam-post/1", "id": "p", "name": "mill-turn", "family": "fanuc", "kinds": ["lathe"],
                                          "source": "测试", "millturn": mt}), encoding="utf-8")
    monkeypatch.setenv("FAP_POSTS", str(d))


def _run(mv):
    live = {"right": [{"tool": {"n": 10, "d": 6.0}, "spindle": {"rpm": 3000}, "title": "槽", "interp": {"cyl": 25.0}, "moves": mv}]}
    r = cam.run({"mode": "turn", "machine": "EX-MT-CY", "segments": [[40, 30], [50, 40]], "live_ops": live, "post": "p",
                 "machine_sim": {"tools": {"10": {"tool": "EM6", "length_mm": 40}}, "chuck": {"jaw_len": 15, "jaw_d": 80}}})
    assert r["status"] == "ok", r["messages"]
    return r["data"]["programs"][0]


def test_helix_groove_path_and_volume(tmp_path, monkeypatch):
    """导程 40、Z −10 → −30（半圈）、宽 6、深 3：展开图上 C 从 0 到 180°；去料在“槽底半径的路程”与“外圆半径的路程”两个键槽体积之间"""
    _post(tmp_path, monkeypatch)
    mv = MT.helix_groove_moves(25.0, 3.0, -10.0, -30.0, 40.0, 0.0, 3.0, 200.0, 100.0)
    feeds = [m for m in mv if m["t"] == "feed"]
    assert feeds[-1]["c"] == pytest.approx(180.0) and feeds[-1]["z"] == pytest.approx(-30.0)
    p = _run(mv)
    assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
    assert "G07.1 C25.0" in p["release"]["text"]
    lo = _keyway_volume(L=math.hypot(22 * math.pi, 20.0))
    hi = _keyway_volume(L=math.hypot(25 * math.pi, 20.0))
    v = p["sim"]["mill_removed_mm3"]
    assert lo * 0.99 <= v <= hi * 1.01
    record_verdict(("车铣螺旋槽出程序、去料在两个界之间", "mill-turn helical groove released, removal within bounds"), "pass", "pass")


def test_cam_groove_polyline():
    """凸轮槽：展开图折线 (0°, −10) → (90°, −20) → (180°, −10)，分两层往返；每层都经过三个点"""
    mv = MT.groove_path_moves([(0, -10), (90, -20), (180, -10)], 25.0, 3.0, 1.5, 200.0, 100.0)
    feeds = [(m["x"], m["c"], m["z"]) for m in mv if m["t"] == "feed"]
    assert feeds[:3] == [(47.0, 0.0, -10.0), (47.0, 90.0, -20.0), (47.0, 180.0, -10.0)]
    assert feeds[3:] == [(44.0, 180.0, -10.0), (44.0, 90.0, -20.0), (44.0, 0.0, -10.0)]
    with pytest.raises(ValueError):
        MT.helix_groove_moves(25.0, 3.0, -10.0, -10.0, 40.0, 0.0, 3.0, 200.0, 100.0)

"""ADR-0188（书 20 章④）：非 RTCP 五轴程序用反比时间进给 G93。后处理文件写了 dialect.inverse_time 才用；没写照写刀尖进给并提示。"""

from __future__ import annotations

import itertools
import json
import math
import re

import numpy as np
import pytest

from analysis import cam
from analysis.cam import machines, postproc, sim
from tests.test_cam_fiveaxis_c3a import _prog
from tests.test_cam_fiveaxis_c3c2 import OFF, L, _setup
from tests.verification import record


@pytest.fixture()
def nr_machine(tmp_path, monkeypatch):
    monkeypatch.setenv("FAP_MACHINES_DIR", str(tmp_path / "m"))
    m = machines.copy_model("EX-5AX-AC", "MY-5AX-NR", "老五轴（没开刀尖跟随）")
    m["features"] = {"rtcp": False, "tilted_plane": True}
    machines.save_model(m)
    return "MY-5AX-NR"


@pytest.fixture()
def g93_post(tmp_path, monkeypatch):
    d = tmp_path / "posts"
    d.mkdir()
    cfg = {"format": "cam-post/1", "id": "fanuc-g93", "name": "FANUC（测试：带反比时间进给）", "family": "fanuc", "kinds": ["mill"],
           "source": "测试用", "dialect": {"inverse_time": {"on": "G93", "off": "G94"},
                                          "sources": [{"item": "inverse_time", "doc": "测试用示例（不是真实手册）", "version": "—", "section": "—"}]}}
    (d / "fanuc-g93.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setenv("FAP_POSTS", str(d))
    return "fanuc-g93"


def test_inverse_time_feed_blocks_and_time(nr_machine, g93_post):
    """锥面侧刃 90°（C 每段转 3°）：程序在第一段切削前写 G93、最后写 G94；每段切削 F = 刀尖进给 / 刀尖路程（1/min）。
    回读计时：G93 段时间 = 1/F 分钟，合起来 = 刀尖路程 / 刀尖进给（与 RTCP 程序一致，差 < 0.1%）"""
    prog, tips, _axes = _prog(a1=90.0, n=30)
    r = cam.run(_setup(nr_machine, g93_post, prog))
    assert r["status"] == "ok", r["messages"]
    p = r["data"]["programs"][0]
    assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
    t = p["release"]["text"]
    lines = t.splitlines()
    i_on, i_off = lines.index("G93"), lines.index("G94")
    feeds = [ln for ln in lines[i_on:i_off] if ln.startswith("G01") or (re.search(r"\bF", ln) and not ln.startswith("G00"))]
    assert feeds and all(re.search(r"\bF[\d.]+", ln) for ln in feeds)
    mach = {**machines.get(nr_machine), "nonrtcp": {1: {"L": L, "off": OFF}}}
    back = sim.parse(postproc.to_fanuc(t, "fanuc", False), mach)
    inv = [m for m in back["moves"] if m["t"] == "feed" and m.get("inv")]
    t_inv = sum(sim.move_time(m, mach, False) for m in inv)
    path = sum(math.dist(a, b) for a, b in itertools.pairwise(tips)) + 2 * 30.0     # 锥面上的刀位折线 + 径向切入、切出各 30 mm
    want = 60.0 * path / 600.0
    record(("G93 段时间合计（锥面 90°）", "G93 blocks total time (cone 90°)"), t_inv, want, tol=want * 1e-3, unit="s",
           formula="Σ 1/F = 刀尖路程 / 刀尖进给")
    assert t_inv == pytest.approx(want, rel=1e-3)


def test_without_inverse_time_warns(nr_machine):
    prog, _t, _a = _prog(a1=90.0, n=30)
    p = cam.run(_setup(nr_machine, "fanuc", prog))["data"]["programs"][0]
    assert "G93" not in (p.get("release") or {}).get("text", "")
    assert any(c["level"] == "warn" and "反比时间进给" in c["text"] for c in p["checks"])


def test_sim_reads_g93_time():
    """G93 F2.（每段半分钟）：一段 30 s，与路程无关；回 G94 后按 mm/min"""
    m = machines.get("EX-VMC")
    p = sim.parse("%\nO1\nG21 G17 G90\nT1 M06\nS1000 M03\nG00 X0 Y0 Z5.\nG01 Z0 F100.\nG93\nG01 X10. F2.\nX50. F2.\nG94\nG01 X60. F600.\nM30\n%", m)
    f = [mv for mv in p["moves"] if mv["t"] == "feed"]
    ts = [sim.move_time(mv, m, False) for mv in f]
    assert ts[1] == pytest.approx(30.0) and ts[2] == pytest.approx(30.0) and ts[3] == pytest.approx(1.0)
    assert not [w for w in p["warnings"] if "G93" in w["text"]]
    assert np.isfinite(ts).all()

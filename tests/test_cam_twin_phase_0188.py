"""ADR-0188（书 24 章⑥）：双主轴交接相位、外来多通道程序的等待指令联查。示例机床 EX-MT-TS、EX-MT-TT（虚构）。"""

from __future__ import annotations

import json

import pytest

from analysis import cam
from analysis.cam import channels as CH
from analysis.cam import postproc
from tests.test_cam_twin_c4b import PART, TWIN
from tests.test_cam_twin_live import BACK_SIM, MILLTURN, _back_key, _key
from tests.verification import record, record_verdict


def _post(tmp_path, monkeypatch, phase_sync=True):
    d = tmp_path / "posts"
    d.mkdir()
    tw = {**TWIN, **({"phase_sync": ["M213 R{deg}"]} if phase_sync else {})}
    (d / "tw.json").write_text(json.dumps({"format": "cam-post/1", "id": "tw", "name": "twin", "family": "fanuc", "kinds": ["lathe"],
                                           "source": "测试", "twin": tw, "millturn": MILLTURN}), encoding="utf-8")
    monkeypatch.setenv("FAP_POSTS", str(d))
    return "tw"


BOTH = {**PART, "back_tools": {**PART["back_tools"], "10": 20}, "live_ops": {"left": _back_key(), "right": _key()}, "machine_sim": BACK_SIM}


def test_phase_30_writes_phase_sync_and_shifts_back_c(tmp_path, monkeypatch):
    """六方类零件：正面、背面各有铣削，交接相位差 30°——接料时同步之后写带相位的同步（M213 R30.0），
    背面键槽的 C 从同相位时的 270° 变 300°；回读与仿真一致"""
    r = cam.run({**BOTH, "post": _post(tmp_path, monkeypatch), "sub_spindle": {"phase_deg": 30}})
    assert r["status"] == "ok", r["messages"]
    right, left = r["data"]["programs"]
    assert right["release"] is not None and right["twin"]["readback"] == "ok"
    t = right["release"]["text"].split("\n")
    i_on, i_ph = t.index("M210"), t.index("M213 R30.0")
    assert i_ph == i_on + 1
    c = next(float(ln.split("C")[1].split()[0]) for ln in t if ln.startswith("G00 X34.0 C"))
    record(("交接相位 30° 时背面键槽的 C", "back keyway C with 30° transfer phase"), c, 300.0, tol=1e-9, unit="°", formula="90 + 180 + 30")
    assert c == pytest.approx(300.0)
    assert not [x for x in left["checks"] if x["level"] == "unknown" and "phase_deg" in x["text"]]
    record_verdict(("双主轴：交接相位差写进同步指令，背面 C 角按相位换算", "twin spindle: transfer phase written to the sync block, back C shifted by the phase"),
                   "pass", "pass")


def test_phase_missing_with_features_on_both_sides_is_unknown(tmp_path, monkeypatch):
    """两面都有铣削、没写相位：报未知（相对角度没核对）；只有背面铣削的照旧提醒首件核对"""
    r = cam.run({**BOTH, "post": _post(tmp_path, monkeypatch)})
    left = r["data"]["programs"][1]
    assert any(x["level"] == "unknown" and "phase_deg" in x["text"] for x in left["checks"])
    r = cam.run({**BOTH, "live_ops": {"left": _back_key()}, "post": "tw"})
    left = r["data"]["programs"][1]
    assert not any(x["level"] == "unknown" and "phase_deg" in x["text"] for x in left["checks"])
    assert any(x["level"] == "warn" and "相对角度" in x["text"] for x in left["checks"])


def test_phase_without_post_line_is_withheld(tmp_path, monkeypatch):
    """作业写了相位、后处理没写 phase_sync：双主轴程序不出，说明缺什么；相位超范围是设置错误"""
    r = cam.run({**BOTH, "post": _post(tmp_path, monkeypatch, phase_sync=False), "sub_spindle": {"phase_deg": 30}})
    assert r["status"] == "ok" and r["data"]["programs"][0]["release"] is None
    assert any("phase_sync" in x["text"] for p in r["data"]["programs"] for x in p["checks"]) or any("phase_sync" in m for m in r["messages"])
    r = cam.run({**BOTH, "post": "tw", "sub_spindle": {"phase_deg": 400}})
    assert r["status"] == "failed" and "phase_deg" in r["messages"][0]


def test_polar_phase_rotates_plane():
    """极坐标插补：相位 φ 把平面上的点绕中心转 φ（角度与 C 同向）；φ = 0 时与原来的换算一样"""
    import math

    mv = [{"t": "feed", "x": -20.0, "c": 4.0, "z": -1.0}]
    for s in (1, -1):
        (p0,) = postproc.sub_live_ops([{"interp": "polar", "moves": mv}], s)
        (p1,) = postproc.sub_live_ops([{"interp": "polar", "moves": mv}], s, 30.0)
        u0, v0 = p0["moves"][0]["x"] / 2, p0["moves"][0]["c"]
        u1, v1 = p1["moves"][0]["x"] / 2, p1["moves"][0]["c"]
        assert (u0, v0) == pytest.approx((10.0, -s * 4.0))
        assert math.degrees(math.atan2(v1, u1) - math.atan2(v0, u0)) == pytest.approx(30.0)
        assert math.hypot(u1, v1) == pytest.approx(math.hypot(u0, v0))


A = "O1\nT0101\nG97 S800 M03\nG00 X60 Z2\nG01 Z-20 F0.2\nG00 X100 Z50\nM100 P12\n(BACK DONE)\nM101 P12\nM30"
B = "O2\nM100 P12\nT0202\nG97 S800 M03\nG00 X60 Z2\nG01 Z-10 F0.2\nG00 X100 Z50\nM101 P12\nM30"


def test_foreign_channel_programs_pair_waits():
    """外来的两份通道程序：等待指令按先后配对，一致时不报错；把通道 2 的 M101 改成 M102 报错误（指到通道 1 第 9 行）；
    通道 2 少一个等待也报；西门子 WAITM 一样；都没有等待指令报未知"""
    ok = cam.run({"mode": "check", "machine": "EX-MT-TT", "gcode": A, "gcode2": B})
    assert ok["status"] == "ok"
    assert not [c for c in ok["data"]["programs"][0]["checks"] if "等待指令" in c["text"]]
    assert any("互碰" in c["text"] and c["level"] == "unknown" for c in ok["data"]["programs"][0]["checks"])
    bad = cam.run({"mode": "check", "machine": "EX-MT-TT", "gcode": A, "gcode2": B.replace("M101", "M102")})
    errs = [c for c in bad["data"]["programs"][0]["checks"] if c["level"] == "error" and "等待指令" in c["text"]]
    assert len(errs) == 1 and errs[0]["line"] == 9 and "M102 P12" in errs[0]["text"]
    assert bad["data"]["verdict"] == "error"
    assert CH.pair_waits(A, "M100 P12\nM30")[0]["level"] == "error"
    assert CH.pair_waits("WAITM(1,1,2)\nWAITM(2,1,2)", "WAITM(1,1,2) ; X\nWAITM(2,1,2)") == []
    assert CH.pair_waits("WAITM(1,1,2)\nWAITM(2,1,2)", "WAITM(1,1,2)\nWAITM(3,1,2)")[0]["level"] == "error"
    assert CH.pair_waits("G00 X1", "G00 X2")[0]["level"] == "unknown"
    assert CH.wait_codes("M100 (M101)\nM1000\nM99") == [(1, "M100")]
    assert CH.pair_waits("M{n}".replace("{n}", "350") + "\n", "M350\n", "M{n}") == []
    record_verdict(("外来两通道程序：等待指令改错一个报错误", "foreign two-channel programs: one wrong wait code is an error"), "error", "error")

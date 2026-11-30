"""问渠CAM 西门子换刀前后动作（ADR-0106 F2）：配置里的动作只收回读认得的写法（G0 SUPA Z0、单独的 M 代码、G0 / G1 X Y Z 直线），
正式程序里原样写，仿真用的程序里换成 ISO 写法一起走整机仿真，回读一致才出。"""

from __future__ import annotations

from analysis import cam
from analysis.cam import postcfg, postproc
from tests import test_cam_post_q5 as Q5
from tests.test_cam_post_q5 import posts_dir  # noqa: F401  (pytest 夹具)
from tests.verification import record_verdict

TC = {"before": ["G0 SUPA Z0"], "after": ["M88", "G0 Z80"], "optional_stop": True}


def _errs(p):
    return [c["text"] for c in p["checks"] if c["level"] == "error"]


def test_siemens_tool_change_actions_mill_and_lathe(posts_dir):  # noqa: F811
    """铣（开槽、钻孔、攻丝）和车（粗精车、切槽、车螺纹）：每次换刀前 G0 SUPA Z0、换刀后 M88、G0 Z80，第二把刀起换刀前选择停 M1；
    程序能出，回读与整机仿真一致"""
    posts_dir("s-tc", family="siemens", tool_change=TC)
    r = cam.run({"mode": "program", "machine": "EX-VMC", "program": Q5._mill_prog(), "stock": {"box": [0, 0, 100, 60], "height": 40},
                 "machine_sim": Q5.MSIM_MILL, "post": "s-tc"})
    p = r["data"]["programs"][0]
    assert p["release"] is not None and not _errs(p), _errs(p)
    lines = p["release"]["text"].split("\n")
    ks = [k for k, ln in enumerate(lines) if ln in ("T1 M6", "T4 M6", "T5 M6")]
    assert len(ks) == 3
    for i, k in enumerate(ks):
        assert lines[k - 1] == "G0 SUPA Z0" and lines[k + 1:k + 3] == ["M88", "G0 Z80"]
        assert (lines[k - 2] == "M1") == (i > 0)
    for p in cam.run({**Q5.TURN, "post": "s-tc"})["data"]["programs"]:
        assert p["release"] is not None and not _errs(p), _errs(p)
        assert "G0 SUPA Z0" in p["release"]["text"] and "M88" in p["release"]["text"]
    record_verdict(("西门子：换刀前后动作（G0 SUPA Z0、M 代码、直线）进整机仿真，正式程序能出、回读一致",
                    "Siemens: tool-change actions (G0 SUPA Z0, M codes, lines) go through machine simulation; programs output and read back identically"),
                   "pass", "pass")


def test_siemens_unreadable_action_is_rejected(posts_dir):  # noqa: F811
    """回读认不得的写法（G0 SUPA X0、带 F 的 G0、R 参数）：配置不列出，problems() 写明哪一条"""
    for k, a in enumerate(("G0 SUPA X0", "G0 Z50 F1000", "R1=5")):
        posts_dir(f"s-bad{k}", family="siemens", kinds=("mill",), tool_change={"before": [a], "after": []})
    probs = postcfg.problems()
    assert {"s-bad0", "s-bad1", "s-bad2"}.isdisjoint(postproc.posts())
    assert sum("西门子换刀前后动作" in p for p in probs) == 3
    record_verdict(("西门子：换刀前后动作写了回读认不得的写法，配置不列出、点名哪一条",
                    "Siemens: tool-change actions that read-back cannot parse reject the config and name the action"), "error", "error")

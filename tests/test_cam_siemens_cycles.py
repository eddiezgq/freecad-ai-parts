"""问渠CAM 西门子钻孔循环（ADR-0106 F2）：配置 cycles.drill 打开时，一次钻到底写 CYCLE81、啄钻写 CYCLE83（排屑、每刀一样深、重新接近留 0.5 mm）。
参数按《SINUMERIK 840D sl / 828D Job Planning Programming Manual》08/2018（6FC5398-2BP40-6BA2）第 20.1.21、20.1.23 节，
动作按《Milling Operating Manual》07/2021（6FC5398-7CP41-0BA1）第 11.2.5 节。回读换回 FANUC G98 G81 / G83 再与仿真比。"""

from __future__ import annotations

import pytest

from analysis import cam
from analysis.cam import postcfg, postproc
from tests import test_cam_post_q5 as Q5
from tests.test_cam_post_q5 import posts_dir  # noqa: F401  (pytest 夹具)
from tests.verification import record_verdict


def _run(post):
    r = cam.run({"mode": "program", "machine": "EX-VMC", "program": Q5._mill_prog(), "stock": {"box": [0, 0, 100, 60], "height": 40},
                 "machine_sim": Q5.MSIM_MILL, "post": post})
    return r["data"]["programs"][0]


def test_siemens_drill_cycles_release_and_read_back(posts_dir):  # noqa: F811
    """两个孔：Ø8.5 一次钻到底（q = 0）→ CYCLE81；啄钻 q = 6 → CYCLE83。RTP = 安全高度 5、RFP = R 平面 2、SDIS = 0、孔底 −20；
    回读成 G98 G81 / G83（Q6），与仿真一致；提醒“最后两刀平均分，首件单段确认”"""
    posts_dir("s-cy", family="siemens", kinds=("mill",), cycles={"drill": True})
    p = _run("s-cy")
    assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
    lines = p["release"]["text"].split("\n")
    assert "CYCLE81(5.0,2.0,0,-20.0,,0,0,1,12)" in lines
    assert "CYCLE83(5.0,2.0,0,-20.0,,,6.0,100,0,0,1,1,0,6.0,0,0,0.5,0,1,2211112)" in lines
    for k, ln in enumerate(lines):
        if ln.startswith("CYCLE8"):
            assert lines[k - 1] == "F300.0" and lines[k - 2].startswith("G0 X")
    back = postproc.to_fanuc(p["release"]["text"], "s-cy", False)
    assert "G98 G81 X20 Y45 Z-20 R2 F300" in back and "G98 G83 X80 Y45 Z-20 R2 Q6 F300" in back
    assert any("CYCLE83" in c["text"] and "首件单段确认" in c["text"] for c in p["checks"] if c["level"] == "warn")
    record_verdict(("西门子钻孔循环：CYCLE81 / CYCLE83 按手册参数表写，回读成 G81 / G83 与仿真一致",
                    "Siemens drilling cycles: CYCLE81 / CYCLE83 written per the manual's parameter tables; read back as G81 / G83 matching the simulation"),
                   "pass", "pass")


@pytest.mark.parametrize("bad", ["CYCLE83(5.0,2.0,0,-20.0,,,6.0,100,0,0,1,0,0,6.0,0,0,0.5,0,1,2211112)",   # VARI = 0 断屑
                                 "CYCLE83(5.0,2.0,1,-20.0,,,6.0,100,0,0,1,1,0,6.0,0,0,0.5,0,1,2211112)",   # SDIS = 1
                                 "CYCLE81(9.0,2.0,0,-20.0,,0,0,1,12)"])                                     # RTP ≠ 循环前的 Z
def test_siemens_foreign_cycle_parameters_are_not_guessed(bad):
    """不是问渠写的参数（断屑、安全距离不为 0、退回平面与循环前的 Z 不同）：回读不认，正式程序不出"""
    text = "G17 G90 G94 G40 G71\nT4 M6\nD1\nG54\nS2200 M3\nG0 X20 Y45\nG0 Z5 M8\nF300\n" + bad + "\nM30\n"
    with pytest.raises(postproc.ReleaseError, match="CYCLE8"):
        postproc.to_fanuc(text, "siemens", False)
    record_verdict(("西门子钻孔循环：不是问渠写的参数回读不认", "Siemens drilling cycles: parameters not written by WenQuest are not guessed at read-back"),
                   "error", "error")


def test_siemens_turn_cycles_still_refused(posts_dir):  # noqa: F811
    """车削循环（CYCLE95 / 952）还没做：配置打开 cycles.turn 不列出，problems() 点名"""
    posts_dir("s-turn", family="siemens", cycles={"turn": True, "drill": True})
    assert "s-turn" not in postproc.posts() and any("CYCLE95" in p for p in postcfg.problems())

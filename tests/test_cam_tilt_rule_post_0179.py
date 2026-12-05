"""倾斜面挑解规则写进程序（ADR-0161 D1、ADR-0179 第 4 条，书 17-① 写法部分）：
海德汉 master_pos → SEQ+、master_neg → SEQ−、shortest / 没写不写；西门子参考轴就是主轴时 _DIR = ±1，否则维持 −1 并在程序头注明；
FANUC 家族写不进程序，程序头注明“挑解由数控系统参数定”。规则都是测试设定，不是哪台机床的参数。"""

from __future__ import annotations

import copy
import math

import pytest

from analysis.cam import klartext, machines, postproc

FRAME = {"origin": [0, 30, 10], "x": [1, 0, 0], "z": [0, -math.sqrt(0.5), math.sqrt(0.5)]}
OP = {"frame": FRAME}
PROG = {"ops": [OP]}


def _mach(rule=None):
    m = copy.deepcopy(machines.get("EX-5AX-AC"))
    if rule:
        m["model"]["tilt_solution"] = rule
    return m


@pytest.mark.parametrize(("rule", "seq"), [(None, ""), ({"rule": "shortest"}, ""), ({"rule": "master_pos", "master_axis": "A"}, " SEQ+"),
                                           ({"rule": "master_neg", "master_axis": "A"}, " SEQ-")])
def test_heidenhain_seq(rule, seq):
    line = postproc._kl_tilt(OP, _mach(rule))[-1]
    assert line.endswith("TURN MB MAX FMAX" + seq)


def test_heidenhain_plane_with_seq_reads_back():
    """回读：PLANE SPATIAL … SEQ± 同样换成 G68.2（挑解不影响平面）"""
    plain = postproc._kl_tilt(OP, _mach())
    seq = postproc._kl_tilt(OP, _mach({"rule": "master_neg", "master_axis": "A"}))

    def back(lines):
        body = [f"{i} {ln}" for i, ln in enumerate(["BEGIN PGM 1 MM", *lines, "END PGM 1 MM"])]
        return [ln for ln in klartext.to_iso("\n".join(body)).split("\n") if ln.startswith("G68.2")]

    assert back(seq) == back(plain) and back(plain)


@pytest.mark.parametrize(("rule", "d", "note"), [
    (None, -1, False),
    ({"rule": "master_pos", "master_axis": "A", "siemens_ref_axis": "A"}, 1, False),
    ({"rule": "master_neg", "master_axis": "A", "siemens_ref_axis": "A"}, -1, False),
    ({"rule": "master_pos", "master_axis": "A", "siemens_ref_axis": "C"}, -1, True),       # 参考轴不是主轴：维持 −1，程序头注明
    ({"rule": "master_pos", "master_axis": "A"}, -1, True),                                 # 没写参考轴
    ({"rule": "shortest"}, -1, True)])
def test_siemens_dir(rule, d, note):
    line = postproc._sie_tilt(OP, _mach(rule))[0]
    assert line.split(",")[13] == str(d)
    assert bool(postproc._tilt_notes(PROG, _mach(rule), "siemens")) is note


def test_fanuc_header_note_only_with_rule_and_tilt():
    assert postproc._tilt_notes(PROG, _mach(), "fanuc") == []
    assert postproc._tilt_notes({"ops": [{}]}, _mach({"rule": "shortest"}), "fanuc") == []           # 没有倾斜面
    en, cn = postproc._tilt_notes(PROG, _mach({"rule": "master_pos", "master_axis": "A"}), "fanuc")[0]
    assert "TILT SOLUTION BY CNC PARAMETER" in en and "master_pos A" in en and "数控系统参数" in cn
    assert postproc._tilt_notes(PROG, _mach({"rule": "master_pos", "master_axis": "A"}), "heidenhain") == []

"""问渠CAM NUM 子程序（ADR-0106 F3）：每道工序一个子程序，按《Flexium Programming Manual》M00018EN-03 §5.15.1——
主程序 G77 N起 N止，被调的程序段放在 M02 之后（手册：“A subroutine called by addresses N.. N.. can be placed after M02”）；
段号范围 1 ~ 2147483647、跳转从程序开头找第一处（§3.3.1）。回读把 G77 换回那一段内容再与仿真比。"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from analysis import cam
from analysis.cam import num, postproc
from tests import test_cam_post_q5 as Q5
from tests.verification import record_verdict

BUILTIN = json.loads((Path(__file__).resolve().parents[1] / "analysis/cam/posts/num-flexium.json").read_text(encoding="utf-8"))


@pytest.fixture()
def nsub(tmp_path, monkeypatch):
    d = tmp_path / "posts"
    d.mkdir()
    monkeypatch.setenv("FAP_POSTS", str(d))

    def put(**opts):
        (d / "n-sub.json").write_text(json.dumps({**BUILTIN, "id": "n-sub", "name": "n-sub", "subprograms": True, **opts}), encoding="utf-8")
        return "n-sub"
    return put


def _mill(post):
    r = cam.run({"mode": "program", "machine": "EX-VMC", "program": Q5._mill_prog(), "stock": {"box": [0, 0, 100, 60], "height": 40},
                 "machine_sim": Q5.MSIM_MILL, "post": post})
    return r["data"]["programs"][0]


def test_num_subprograms_mill_and_lathe(nsub):
    """铣三道工序：主程序 G77 N9001 N9002 / N9003 N9004 / N9005 N9006 后 M02；M02 之后各段以换刀开头、带首尾段号；能出、回读一致。
    车（粗精车、切槽、车螺纹两个程序）也能出"""
    post = nsub()
    p = _mill(post)
    assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
    t = p["release"]["text"]
    main, after = t.split("\nM02\n")
    assert re.findall(r"^G77 N(\d+) N(\d+)$", main, re.MULTILINE) == [("9001", "9002"), ("9003", "9004"), ("9005", "9006")]
    assert [ln for ln in after.split("\n") if ln.startswith("N9")][::2] == ["N9001 T1 D1 M06", "N9003 T4 D4 M06", "N9005 T5 D5 M06"]
    assert "M06" not in main
    flat = num.from_subroutines(t)
    assert "G77" not in flat and flat.count("M06") == 3 and flat.rstrip().endswith("M02")
    for p in cam.run({**Q5.TURN, "post": post})["data"]["programs"]:
        assert p["release"] is not None and "G77 N" in p["release"]["text"], [c["text"] for c in p["checks"] if c["level"] == "error"]
    record_verdict(("NUM 子程序：G77 N起 N止，程序段放在 M02 之后（手册 §5.15.1），车、铣能出、回读一致",
                    "NUM subroutines: G77 N.. N.. with the blocks after M02 (manual §5.15.1); lathe and mill programs output and read back identically"),
                   "pass", "pass")


def test_num_subprograms_with_sequence_numbers(nsub):
    """配置开了顺序号（N10 起、步长 10）：子程序用现成的段号，不另编"""
    p = _mill(nsub(sequence={"enabled": True, "start": 10, "step": 10}))
    assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
    calls = re.findall(r"^G77 N(\d+) N(\d+)$", p["release"]["text"], re.MULTILINE)
    assert len(calls) == 3 and all(int(a) < 9001 and int(a) % 10 == 0 for a, _ in calls)


def test_num_g77_to_missing_block_is_refused():
    """G77 调的段在 M02 之后找不到：回读不认，不出"""
    text = "%1\nG71 G17 G40 G80 G90 G94\nG77 N9001 N9002\nM02\nN9001 T1 D1 M06\nM05\n"
    with pytest.raises(num.NumError, match="G77"):
        num.from_subroutines(text)
    with pytest.raises(postproc.ReleaseError, match="G77"):
        postproc.to_fanuc(text, "num-flexium", False)

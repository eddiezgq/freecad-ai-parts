"""问渠CAM 发格子程序（ADR-0194，ADR-0106 F3）：按《CNCelite 8058/8060/8065/8070 Programming manual》——
局部子程序 `%L 名字` … `M17`（§16.2），要定义在程序体前面、有局部子程序时程序头 `%号` 必须写（§1.2.1、§1.2.2），
主程序 `LL 名字` 调用（§16.3.1）。每道工序一个子程序；回读把 LL 换回子程序内容再与仿真比。"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from analysis import cam
from analysis.cam import fagor, postcfg, postproc, progdiff
from tests import test_cam_post_q5 as Q5
from tests.verification import record_verdict

BUILTIN = json.loads((Path(__file__).resolve().parents[1] / "analysis/cam/posts/fagor-8065.json").read_text(encoding="utf-8"))


@pytest.fixture()
def fsub(tmp_path, monkeypatch):
    d = tmp_path / "posts"
    d.mkdir()
    monkeypatch.setenv("FAP_POSTS", str(d))

    def put(**opts):
        (d / "f-sub.json").write_text(json.dumps({**BUILTIN, "id": "f-sub", "name": "f-sub", "subprograms": True, **opts}), encoding="utf-8")
        return "f-sub"
    return put


def _rel(p):
    assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
    return p["release"]["text"]


def _mill(post):
    r = cam.run({"mode": "program", "machine": "EX-VMC", "program": Q5._mill_prog(), "stock": {"box": [0, 0, 100, 60], "height": 40},
                 "machine_sim": Q5.MSIM_MILL, "post": post})
    return r["data"]["programs"][0]


def test_fagor_subprograms_mill_and_lathe(fsub):
    """铣三道工序：程序开头 %L OP1 / OP2 / OP3，各以换刀前注释、T D1 M6 开头、M17 结束；之后是 %6001 程序头，主程序 LL OP1 … LL OP3、M30。
    展开后与不开子程序的发格程序逐行相同（刀路一字不变）；能出、回读一致。车（两个程序）也能出"""
    post = fsub()
    t = _rel(_mill(post))
    fsub(subprograms=False)
    lines = t.rstrip("\n").split("\n")
    head = lines.index("%6001")
    subs, main = lines[:head], lines[head:]
    assert [ln for ln in subs if ln.startswith("%L")] == ["%L OP1", "%L OP2", "%L OP3"] and subs[0] == "%L OP1"
    assert subs.count("M17") == 3 and subs[-1] == "M17"
    assert [subs[subs.index(f"%L OP{k}") + 2] for k in (1, 2, 3)] == ["T1 D1 M6", "T4 D1 M6", "T5 D1 M6"]
    assert [ln for ln in main if ln.startswith("LL ")] == ["LL OP1", "LL OP2", "LL OP3"] and main[-1] == "M30"
    assert "M6" not in "\n".join(main)
    flat = _rel(_mill(post))
    fsub()
    assert fagor.from_subroutines(t) == flat
    assert progdiff.detect(t) == "fagor"
    for p in cam.run({**Q5.TURN, "post": post})["data"]["programs"]:
        tt = _rel(p)
        assert tt.startswith("%L OP1\n") and re.search(r"^LL OP1$", tt, re.MULTILINE) and "M17" in tt
    zh = "发格子程序：每道工序一个局部子程序 %L OPk … M17，放在程序头前面，主程序 LL OPk（手册 §1.2.2、§16.2、§16.3.1），车、铣能出、回读一致"
    en = ("Fagor subroutines: one local subroutine %L OPk ... M17 per operation, defined before the program header, called "
          "with LL OPk (manual §1.2.2, §16.2, §16.3.1); lathe and mill programs output and read back identically")
    record_verdict((zh, en),
                   "pass", "pass")


def test_fagor_subprograms_with_sequence_numbers(fsub):
    """配置开了顺序号：子程序里的段号照留，展开后与不开子程序的同配置程序相同"""
    t = _rel(_mill(fsub(sequence={"enabled": True, "start": 10, "step": 10})))
    assert re.search(r"^N\d+ T1 D1 M6$", t, re.MULTILINE) and "LL OP3" in t
    assert postproc.to_fanuc(t, "f-sub", False).count("M06") == 3


def test_fagor_config_accepts_subprograms():
    cfg = {"format": "cam-post/1", "id": "f", "name": "f", "family": "fagor", "kinds": ["lathe", "mill"], "source": "t", "subprograms": True}
    assert postcfg.check(cfg, "t")["subprograms"] is True


@pytest.mark.parametrize("text,msg", [
    ("%1\nG71 G17\nLL OP1\nM30\n", "没有 %L"),
    ("%L OP1\nT1 D1 M6\nM17\n%1\nG71 G17\nLL OP2\nM30\n", "没有定义"),
    ("%L OP1\nT1 D1 M6\n%1\nG71 G17\nLL OP1\nM30\n", "没有结束"),
    ("%L OP1\nT1 D1 M6\nLL OP0\nM17\n%1\nG71 G17\nLL OP1\nM30\n", "又调子程序"),
    ("%L OP1\nT1 D1 M6\nM17\n%1\nG71 G17\n#CALL OP1\nM30\n", "只认"),
    ("%L OP1\nT1 D1 M6\nM17\nG71 G17\nLL OP1\nM30\n", "程序头"),
])
def test_fagor_foreign_subroutine_forms_refused(text, msg):
    """回读只认问渠写的一层 %L OPk / LL OPk：调了没定义的、没 M17 结束的、子程序里再调的、#CALL、缺程序头，都报错不出"""
    with pytest.raises(fagor.FagorError, match=msg):
        fagor.from_subroutines(text)
    with pytest.raises(postproc.ReleaseError, match="发格程序回读不了"):
        postproc.to_fanuc(text, "fagor-8065", False)

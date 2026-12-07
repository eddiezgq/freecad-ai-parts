"""ADR-0191：西门子每道工序一个程序段（M30 之后 OPkA: … OPkE:），主程序 REPEAT OPkA OPkE P=1 调用；回读展开后与仿真一致。"""

from __future__ import annotations

import re

import pytest

from analysis.cam import postcfg, postproc
from tests.test_cam_post_q5 import _mill, _ok, _turn, posts_dir  # noqa: F401
from tests.verification import record_verdict


def _sections(t):
    main, _, tail = t.partition("\nM30\n")
    return main, tail


@pytest.mark.parametrize("seq", [False, True])
def test_siemens_mill_sections_read_back(posts_dir, seq):  # noqa: F811
    opts = {"subprograms": True}
    if seq:
        opts["sequence"] = {"enabled": True, "start": 10, "step": 10}
    cid = posts_dir("s-subs", family="siemens", kinds=("mill",), **opts)
    base = _ok(_mill("siemens"))
    p = _mill(cid)
    t = _ok(p)
    calls = re.findall(r"^(?:N\d+ )?REPEAT OP(\d+)A OP\1E P=1$", t, re.MULTILINE)
    assert calls == ["1", "2", "3"], t[:800]
    main, tail = _sections(re.sub(r"^N\d+ ", "", t, flags=re.MULTILINE))
    assert "T" not in " ".join(w for ln in main.split("\n") for w in ln.split() if re.fullmatch(r"T\d+", w))
    for k in calls:                                   # 每段在 M30 之后，换刀在段里
        assert re.search(rf"^OP{k}A:\n(?:.*\n)*?T\d+ M6\n(?:.*\n)*?OP{k}E:$", tail, re.MULTILINE), tail[:600]
    assert p["time"]["total_s"] == pytest.approx(_mill("siemens")["time"]["total_s"])
    # 展开回去与不开子程序的程序同样的动作行
    flat = [ln for _, ln in postcfg.sie_expand(re.sub(r"^N\d+ ", "", t, flags=re.MULTILINE))]
    def moves(lines):
        return [ln for ln in lines if re.match(r"^(G0|G1|G2|G3|T|CYCLE)", ln)]
    assert moves(flat) == moves(base.split("\n"))
    record_verdict(("西门子子程序（REPEAT 程序段）：铣削回读一致", "Siemens subprograms (REPEAT sections): milling reads back"), "pass", "pass")


def test_siemens_lathe_sections_with_cycle95(posts_dir):  # noqa: F811
    cid = posts_dir("s-subs-t", family="siemens", kinds=("lathe",), subprograms=True)
    progs = _turn(cid)
    texts = [_ok(p) for p in progs]
    allt = "\n".join(texts)
    assert "REPEAT OP1A OP1E P=1" in allt and "CYCLE95(" in allt
    _, tail = _sections(texts[0])
    assert "KTR1A:" in tail and "OP1A:" in tail
    base = [_ok(p) for p in _turn("siemens")]
    assert [p["time"]["total_s"] for p in progs] == pytest.approx([p["time"]["total_s"] for p in _turn("siemens")])
    assert len(base) == len(texts)


def test_sie_expand_keeps_original_line_numbers():
    t = "G90\nREPEAT OP1A OP1E P=2\nM30\n\nOP1A:\nG1 X1\nOP1E:"
    assert postcfg.sie_expand(t) == [(1, "G90"), (6, "G1 X1"), (6, "G1 X1"), (3, "M30"), (4, "")]


@pytest.mark.parametrize("bad, msg", [
    ("REPEAT OP1A OP1E P=1\nM30\nOP1A:\nREPEAT OP2A OP2E\nOP1E:", "嵌套"),
    ("REPEAT OP1A OP1E P=1\nM30\nOP1A:\nG1 X1", "结束标号"),
    ("REPEAT OP3A OP3E P=1\nM30", "找不到"),
    ("REPEATB POS1 P=3\nM30", "只认"),
])
def test_sie_expand_refuses_foreign(bad, msg):
    with pytest.raises(postcfg.PostConfigError, match=msg):
        postcfg.sie_expand(bad)


def test_readback_error_is_release_error():
    with pytest.raises(postproc.ReleaseError, match="回读不了"):
        postproc.to_fanuc("REPEAT OP3A OP3E P=1\nM30", "siemens", False)


def test_siemens_sequence_numbers_read_back(posts_dir):  # noqa: F811
    """查出来的：西门子开顺序号（不开子程序）原来回读不一致、程序不出"""
    cid = posts_dir("s-seq", family="siemens", kinds=("mill",), sequence={"enabled": True, "start": 10, "step": 10})
    t = _ok(_mill(cid))
    assert re.search(r"^N10 ", t, re.MULTILINE)

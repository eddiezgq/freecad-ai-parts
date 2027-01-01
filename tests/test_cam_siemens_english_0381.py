"""西门子程序能出英文注释（ADR-0381）：后处理“注释”选 ASCII 原来不起作用，照样出中文；7 位串口叫人“把注释改成英文”却没处改"""

from __future__ import annotations

import hashlib
import re

import pytest

from analysis.cam import dnc, postcfg, postproc
from tests.test_cam_post_q5 import _mill, _ok, _turn, posts_dir  # noqa: F401

SAFETY = ["; SIM FINGERPRINT ", "; SIM RESULT PASS", "; FIRST PART: DRY RUN AND SINGLE BLOCK REQUIRED", "; POST NOT VERIFIED ON A REAL MACHINE",
          "; EXAMPLE MACHINE - FICTIONAL DATA"]


def _code(text):
    return [ln for ln in text.splitlines() if not ln.startswith(";")]


def _comments(text):
    return [ln for ln in text.splitlines() if ln.startswith(";")]


@pytest.mark.parametrize("run", [lambda post: [_mill(post)], _turn], ids=["mill", "lathe"])
def test_english_comments_same_program(run):
    for zh, en in zip(run("siemens"), run("siemens-en"), strict=True):
        a, b = _ok(zh), _ok(en)
        assert b.isascii() and not a.isascii()
        assert _code(a) == _code(b)                                   # 只差注释，刀路、转速、进给一个字不动
        assert len(_comments(a)) == len(_comments(b))                 # 一条都没少
        for s in SAFETY:
            assert any(ln.startswith(s) for ln in _comments(b)), s
        assert re.search(r"^; OP1 T\d\d", b, re.MULTILINE)
        assert zh["time"] == en["time"]


def test_ascii_switch_works_and_none_keeps_the_safety_header(posts_dir):  # noqa: F811
    zh = _ok(_mill("siemens"))
    a = _ok(_mill(posts_dir("s-ascii", family="siemens", comments="ascii")))
    n = _ok(_mill(posts_dir("s-none", family="siemens", comments="none")))
    u = _ok(_mill(posts_dir("s-utf8", family="siemens", comments="utf8")))
    assert a.isascii() and n.isascii() and _code(a) == _code(n) == _code(u) == _code(zh)
    assert "; OP1" in a and "; OP1" not in n
    for s in SAFETY:
        assert s in n, s
    assert "工序 1" in u                                              # 明写 utf8 仍是中文


def test_seven_bit_serial_accepts_the_english_program():
    zh, en = _mill("siemens")["release"], _mill("siemens-en")["release"]
    levels = [[c["level"] for c in dnc.prepare(r, method="serial", data_bits=7, name="WQ6001")["checks"] if "ASCII" in c["text"]] for r in (zh, en)]
    assert levels == [["error"], []]


def test_default_is_still_chinese():
    """缺省的西门子程序与原来逐字相同：程序身份（SHA-256）和放行记录不受影响"""
    assert postcfg.resolved(postcfg.configs()["siemens"])["comments"] == "utf8"
    t = re.sub(r"(?m)^; 问渠CAM 版本：.*$", "", _ok(_mill("siemens")))
    assert hashlib.sha256(postproc.canonical_text(t).encode()).hexdigest() == "47d1efba7ae00ec8847714cf2929f20798a283c9035834e56826eae0bb5f65f9"

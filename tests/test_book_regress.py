"""书题回归关口的工具（tools/book_regress.py；问渠 CAD 0.7 细则第 4 项，《多体动力学》书第 50 章线索第 89 条）。

书里的验证题（第 50 章）：在 90da112 上第 11、17、21、37 条的验证题不通过，在 8874aa3 上通过——
`python tools/book_regress.py run OUT.json --clues 11,17,21,37 --code <提交>` 实测：90da112 上 16 个运行 1 个通过（四条都没过），
8874aa3 上 16 个全过（要完整的 git 历史，CI 的浅克隆做不了，结果写在 PR 里）。这里测标记、比较与关口。
"""

from __future__ import annotations

from tools import book_regress as B


def test_tags_chinese_english_and_book_titles():
    assert B.clue_tags("《多体动力学》书第 23 章线索第 35、39 条") == ["mbd:35", "mbd:39"]
    assert B.clue_tags("（《有限元》书第 49 章线索第 42 条）") == ["fem:42"]
    assert B.clue_tags("the multibody dynamics book (mbd-ai-textbook), chapter 4, clue 11.") == ["mbd:11"]
    assert B.clue_tags("《多体动力学》……书 F.29.3 第 1 条：毛坯") == []          # CAM 书的条目不是线索
    assert B.clue_tags("细则第 3 条") == []                                       # 前面没有“线索”“书”


def test_every_mbd_clue_fixed_so_far_has_tests():
    """0.6 为止修了的线索都有带标记的测试（第 78 条随第 11 条修好、没有单独的测试；84、88 在 0.7 加）"""
    tags = {t for ts in B.index().values() for t in ts}
    fixed = set(range(1, 77)) | {79, 80, 81, 82, 83, 85, 86, 87}
    assert not {f"mbd:{n}" for n in fixed} - tags


def test_compare_and_gate():
    a = {"values": {"t1": "passed", "t2": "failed", "t3": "passed"}}
    b = {"values": {"t1": "passed", "t2": "passed", "t4": "passed"}}
    r = B.compare(a, b)
    assert r["same"] == ["t1"] and r["changed"] == [{"test": "t2", "a": "failed", "b": "passed"}]
    assert r["missing"] == ["t3"] and r["added"] == ["t4"]
    ok = {"summary": {"run": 10, "passed": 10, "failed": 0, "error": 0, "skipped": 0}, "values": {}}
    assert B.gate(ok, 10) == [] and B.gate(ok, 11)
    bad = {"summary": {"run": 10, "passed": 9, "failed": 1, "error": 0, "skipped": 0}, "values": {"x::y": "failed"}}
    assert "x::y" in B.gate(bad, 1)[0]

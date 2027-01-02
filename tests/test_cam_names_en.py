"""英文界面里没有中文：内置机床、刀具、后处理的名字，加工检查与摘要，AI 设计法兰盘、支架的校核项
（wenquest-cad 细则-智能尺寸与英文界面 第二节）。用户自己起的名字一个字不翻。"""

from __future__ import annotations

import json

import pytest

from assist import bracket_design as B
from assist import flange_design as F
from assist import i18n
from scripts import cam_names_en as G


def test_every_builtin_name_has_an_english_name():
    """加了新刀、新机床没配英文：在 scripts/cam_names_en.py 的 RULES 里补一种写法，再跑一遍那个脚本"""
    have = json.loads(G.OUT.read_text(encoding="utf-8"))
    names = G.names()
    assert len(names) > 1800 and sorted(have) == names and have == G.table()
    assert not [e for e in have.values() if i18n.has_cjk(e)]
    assert len(set(have.values())) == len(have), "两样东西翻成了同一个英文名"
    for n in names:                                       # 型号照抄：去掉中文后剩下的字母数字都还在
        for word in G.CJK.sub(" ", n).split():
            assert word in have[n], (n, have[n])


def test_builtin_names_translate_and_user_names_stay(monkeypatch):
    monkeypatch.setenv("FAP_LANG", "en")
    assert i18n.tr_name("Haas VF-2 立式加工中心") == "Haas VF-2 vertical machining center"
    assert i18n.original("Haas VF-2 vertical machining center") == "Haas VF-2 立式加工中心"      # 存回去还是数据里的名字
    for mine in ("我的立式加工中心", "三车间 Haas VF-2 立式加工中心", "Ø10 四刃平底立铣刀（李工磨过）", "自制刀（虚构）"):
        assert i18n.tr_name(mine) == mine
    monkeypatch.setenv("FAP_LANG", "zh")
    assert i18n.tr_name("Haas VF-2 立式加工中心") == "Haas VF-2 立式加工中心"


def test_workpiece_materials_in_english():
    from analysis.cam import power

    assert not [r["key"] for r in power.rows() if i18n.has_cjk(i18n.t(r["material"], "en"))]


def test_semicolon_inside_brackets_does_not_split_a_sentence():
    miss = ("没填摩擦系数（作业 machine_sim.chuck.friction_coeff 和 friction_source）",
            "没填夹持力安全系数 S_z、S_sp（作业 machine_sim.safety：s_z、s_sp、source；企业自己定，没有缺省）", "机床文件没写卡盘最大夹持力")
    out = i18n.t("右端（第一次装夹）：夹持力没查：" + "；".join(miss), "en")
    assert not i18n.has_cjk(out) and out.startswith("Right end (1st setup): ") and "no default" in out, out


def test_only_tool_libraries_are_offered():
    """刀杆样本、镗杆材料表不是刀具库：原来列在“刀具库”下拉框里，一选就报“不符合 cam-tool/1”"""
    from analysis.cam import tools as TL

    for x in TL.libraries(env={"FAP_TOOLS": "/nonexistent"}):
        assert TL.load(x["path"])["tools"], x["name"]


def test_cam_summary_and_checks_in_english():
    from freecad_addon.core import cam_study as S
    from tests.test_cam_study import _part

    p = _part()
    d = S.draft(p)
    d["setup"]["machine_sim"]["fixtures"] = S.lathe_jaws(p, jaw_len=15, jaw_d=80)
    d["setup"]["post"] = "fanuc"
    r = S.run(d["setup"])
    left = [t for t in S.summary(r) + [c["text"] for c in S.checks(r)] if i18n.has_cjk(i18n.t(t, "en"))]
    assert not left, "\n".join(f"{t} -> {i18n.t(t, 'en')}" for t in left)


def _part_items(mod, tests, good):
    from kb.library import JsonLibrary

    cond = mod.check_conditions(tests.CONDS, tests.TEXT, JsonLibrary(mod.ROOT / "data" / "library"))[0]
    for ld, name in zip(cond["loads"], ("Running", "E-stop"), strict=True):    # 工况名是用户写的，换成英文好查
        ld["name"] = name
    return [x for i in mod.evaluate(good, cond)["items"] for x in (i["item"], i.get("note") or "")]


@pytest.mark.parametrize("which", ["flange", "bracket_ribs", "bracket_plain"])
def test_part_checks_in_english(which):
    from tests import test_bracket_design as TB
    from tests import test_flange_design as TF

    items = {"flange": lambda: _part_items(F, TF, TF.GOOD), "bracket_ribs": lambda: _part_items(B, TB, TB.RIBS),
             "bracket_plain": lambda: _part_items(B, TB, TB.PLAIN)}[which]()
    assert any("E-stop" in x for x in items)
    left = [x for x in items if i18n.has_cjk(i18n.t(x, "en"))]
    assert not left, "\n".join(f"{x} -> {i18n.t(x, 'en')}" for x in left)


def test_every_name_given_to_a_tree_object_goes_through_the_translation():
    """树上的名字按界面语言起：给 Label 写中文必须经过 T()，而且英文表里要有。
    锐边去毛刺、五轴去毛刺、五轴逐孔钻原来直接写中文，英文界面里工序名是中文（0.23.0 验收发现）"""
    import ast
    import json
    import pathlib
    import re

    root = pathlib.Path(__file__).resolve().parents[1]
    en = json.loads((root / "assist/i18n/en.json").read_text(encoding="utf-8"))
    bad = []
    for name in ("cam_objects.py", "cam_doc.py", "cam_fc.py"):
        for node in ast.walk(ast.parse((root / "freecad_addon/fc" / name).read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Assign) and any(isinstance(t, ast.Attribute) and t.attr == "Label" for t in node.targets)):
                continue
            inside = {id(c) for call in ast.walk(node.value) if isinstance(call, ast.Call) and getattr(call.func, "id", "") == "T"
                      for c in ast.walk(call)}
            for c in ast.walk(node.value):
                cjk = isinstance(c, ast.Constant) and isinstance(c.value, str) and re.search("[\u4e00-\u9fff]", c.value)
                if cjk and (id(c) not in inside or c.value not in en):
                    bad.append((name, node.lineno, c.value))
    assert not bad, bad

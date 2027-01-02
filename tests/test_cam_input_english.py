"""“检查 G 代码”窗口的铣削特征中英文词都认；每条填错的报错都有英文（wenquest-cad 细则-G代码窗口与西门子注释 第二节）。
原来英文界面也只认“通孔”“摆线”这些中文词"""

from __future__ import annotations

import pytest

from assist import i18n
from freecad_addon.core import cam_input as C


@pytest.mark.parametrize("zh,en", [
    ("外轮廓 0 0 60 40 5 3", "contour 0 0 60 40 5 3"),
    ("外轮廓 0 0 60 40 5 3 磨损补偿", "Contour 0 0 60 40 5 3 wear comp"),
    ("型腔 10 10 50 30 4 3 磨损补偿", "pocket 10 10 50 30 4 3 Wear  Comp"),
    ("槽 10 10 50 10 12 3", "slot 10 10 50 10 12 3"),
    ("槽 10 10 50 10 12 3 摆线", "slot 10 10 50 10 12 3 trochoidal"),
    ("槽 10 10 50 10 12 3 摆线 步距 1.5", "slot 10 10 50 10 12 3 trochoidal step 1.5"),
    ("孔 8.5 12 10 10 50 10 全径深 顶角 118", "hole 8.5 12 10 10 50 10 full depth tip angle 118"),
    ("孔 8.5 12 10 10 钻尖深", "holes 8.5 12 10 10 tip depth"),
    ("孔 8.5 0 10 10 通孔 破出 1", "hole 8.5 0 10 10 through breakthrough 1"),
    ("孔 8.5 0 10 10 破出 1 通孔", "hole 8.5 0 10 10 BREAKTHROUGH 1 THROUGH"),
])
def test_english_words_mean_the_same(zh, en):
    assert C.parse_features(en) == C.parse_features(zh)


@pytest.mark.parametrize("line", ["circle 1 2 3", "contour 1 2 3", "pocket 1 2 3", "slot 1 2 3", "slot 10 10 50 10 12 3 step 1", "hole 8.5 12 10",
                                  "hole 8.5 12 10 10 tip angle", "hole 8.5 0 10 10 through breakthrough", "contour a b c d e f", ""])
def test_every_input_error_has_english(line):
    with pytest.raises(C.InputError) as e:
        C.parse_features(line)
    out = i18n.t(str(e.value), "en")
    assert not i18n.has_cjk(out), out


def test_stock_error_and_summary_in_english():
    with pytest.raises(C.InputError) as e:
        C.parse_box("0 0 60")
    assert not i18n.has_cjk(i18n.t(str(e.value), "en"))
    for v in ("ok", "warn", "unknown", "error"):
        s = C.summary({"status": "ok", "data": {"verdict": v, "unknowns": 2, "programs": [1, 2], "total_time_s": 90.0}})
        assert not i18n.has_cjk(i18n.t(s, "en")), i18n.t(s, "en")


def test_draft_program_comments_in_english():
    """没放行的程序注释（机床、毛坯、刀具、工步）：每一条都有英文"""
    from analysis import cam

    setups = [{"mode": "turn", "machine": "EX-LATHE", "segments": [[30, 40], [40, 60], [30, 30]], "chamfer_mm": 1},
              {"mode": "mill", "machine": "EX-VMC", "stock": {"box": [0, 0, 100, 60]}, "features": C.parse_features(
                  "contour 5 5 95 55 5 3\npocket 10 10 50 30 4 3\nslot 60 20 90 20 12 3\nhole 8.5 12 70 40")}]
    left = set()
    for s in setups:
        for p in cam.run(s)["data"]["programs"]:
            for ln in p["gcode"].split("\n"):
                if ln.startswith("(") and i18n.has_cjk(ln):
                    c = ln.strip("()").replace("[", "（").replace("]", "）")
                    if i18n.has_cjk(i18n.t(c, "en")):
                        left.add(c)
    assert not left, left


def test_every_turning_tool_name_in_program_comments_has_english():
    """程序头刀具表里软件自己写的刀名：从源码收，每一个都要有英文（翻不全时中文会被去掉，只剩“T06”）。
    01-01 查出镗刀、切槽刀、切断刀、螺纹车刀漏了；以后加新刀忘了配英文，这条会红"""
    import re
    from pathlib import Path

    from analysis import cam

    src = Path(cam.__file__).read_text(encoding="utf-8")
    names = {re.sub(r"\{[^}]*\}", "3", n.replace("{'内' if internal else '外'}", "内")) for n in re.findall(r'"name": f?"([^"]*刀[^"]*)"', src)}
    assert len(names) >= 7, names
    names |= {"外螺纹车刀 P1.5"}
    texts = [f"T06 {n}" for n in names] + [
        "毛坯 Ø44 棒料", "铣内螺纹 M10×1.5 2 头（导程 3）（刀 Ø6，逆时针往上，顺铣）", "铣内螺纹 M10×1.5 2 头（导程 3） 左旋（刀 Ø6，逆时针往下，顺铣）",
        "铣外螺纹 M10×1.5 2 头（导程 3）（刀 Ø6，顺时针往下，顺铣）", "铣外螺纹 M10×1.5 2 头（导程 3） 左旋（刀 Ø6，顺时针往上，顺铣）"]
    left = {t: i18n.t(t, "en") for t in texts if i18n.has_cjk(i18n.t(t, "en"))}
    assert not left, left
    assert i18n.t("T06 镗刀", "en") == "T06 boring tool" and i18n.t("毛坯 Ø44 棒料", "en") == "Stock Ø44 bar"

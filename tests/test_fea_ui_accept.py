"""界面验收宏（细则-F2.5）不开界面能测的部分：九行齐全、参考值公式、判定规则、accept.json 的样子。"""

from __future__ import annotations

import math
import re
from pathlib import Path

import pytest

from tools import fea_ui_accept as A

ROOT = Path(__file__).resolve().parents[1]


def test_nine_rows_match_the_plan():
    plan = (ROOT / "docs/wenquest-fea/细则-F2.5.md").read_text(encoding="utf-8")
    table = re.findall(r"^\| (\d+\.\d+) [^|]*\|", plan.split("## 三、")[1].split("## 四、")[0], flags=re.MULTILINE)
    assert tuple(table) == A.ROWS
    assert tuple(A.FUNCS) == A.ROWS + A.ROWS_F3 + A.ROWS_F6A + A.ROWS_F4 + A.ROWS_F5 + A.ROWS_F5B + A.ROWS_F11 + A.ROWS_F12 + A.ROWS_F13 + A.ROWS_F14 \
        + A.ROWS_F15 + A.ROWS_F16 + A.ROWS_F17 + A.ROWS_F18 + A.ROWS_F19 + A.ROWS_F20 + A.ROWS_F21 + A.ROWS_F22 + A.ROWS_F23 + A.ROWS_F24 + A.ROWS_F25
    # F3 两行、F6a 一行、F4 两行、F5 一行、F5b 四行（细则-F5b 第三节）、F11 四行（细则-F11 第三节“界面”）
    f11 = (ROOT / "docs/wenquest-fea/细则-F11.md").read_text(encoding="utf-8").split("## 三、")[1].split("## 四、")[0]
    assert set(A.ROWS_F11) <= set(re.findall(r"^\| ([\d.]+) [^|]*\|", f11, flags=re.MULTILINE))
    f12 = (ROOT / "docs/wenquest-fea/细则-F12.md").read_text(encoding="utf-8").split("## 三、")[1].split("## 四、")[0]
    f12_ui = f12.split("**界面验收行**")[1]                   # F12 第三节的界面验收行（1.1、1.2、1.3）
    assert set(A.ROWS_F12) <= set(re.findall(r"^\| ([\d.]+) [^|]*\|", f12_ui, flags=re.MULTILINE))
    f13 = (ROOT / "docs/wenquest-fea/细则-F13.md").read_text(encoding="utf-8").split("**界面验收行**")[1].split("## 四、")[0]
    assert set(A.ROWS_F13) == set(re.findall(r"^\| ([\d.]+) [^|]*\|", f13, flags=re.MULTILINE))
    f14 = (ROOT / "docs/wenquest-fea/细则-F14.md").read_text(encoding="utf-8").split("**界面验收行**")[1].split("## 四、")[0]
    assert set(A.ROWS_F14) == set(re.findall(r"^\| ([\d.]+) [^|]*\|", f14, flags=re.MULTILINE))
    f15 = (ROOT / "docs/wenquest-fea/细则-F15.md").read_text(encoding="utf-8").split("**界面验收行**")[1].split("## 四、")[0]
    assert set(A.ROWS_F15) == set(re.findall(r"^\| ([\d.]+) [^|]*\|", f15, flags=re.MULTILINE))
    f16 = (ROOT / "docs/wenquest-fea/细则-F16.md").read_text(encoding="utf-8").split("**界面验收行**")[1].split("## 四、")[0]
    assert set(A.ROWS_F16) == set(re.findall(r"^\| ([\d.]+) [^|]*\|", f16, flags=re.MULTILINE))
    f17 = (ROOT / "docs/wenquest-fea/细则-F17.md").read_text(encoding="utf-8").split("**界面验收行**")[1].split("## 四、")[0]
    assert set(A.ROWS_F17) == set(re.findall(r"^\| (A?[\d.]+) [^|]*\|", f17, flags=re.MULTILINE))
    f18 = (ROOT / "docs/wenquest-fea/细则-F18.md").read_text(encoding="utf-8").split("**界面验收行**")[1].split("## 四、")[0]
    assert set(A.ROWS_F18) == set(re.findall(r"^\| ([\d.]+) [^|]*\|", f18, flags=re.MULTILINE))
    f19 = (ROOT / "docs/wenquest-fea/细则-F19.md").read_text(encoding="utf-8").split("**界面验收行**")[1].split("## 五、")[0]
    assert set(A.ROWS_F19) == set(re.findall(r"^\| ([\d.]+) [^|]*\|", f19, flags=re.MULTILINE))
    f20 = (ROOT / "docs/wenquest-fea/细则-F20.md").read_text(encoding="utf-8").split("**界面验收行**")[1].split("## 五、")[0]
    assert set(A.ROWS_F20) == set(re.findall(r"^\| ([\d.]+) [^|]*\|", f20, flags=re.MULTILINE))
    f21 = (ROOT / "docs/wenquest-fea/细则-F21.md").read_text(encoding="utf-8").split("**界面验收行**")[1].split("## 七、")[0]
    assert set(A.ROWS_F21) == set(re.findall(r"^\| ([\d.]+) [^|]*\|", f21, flags=re.MULTILINE))
    f22 = (ROOT / "docs/wenquest-fea/细则-F22.md").read_text(encoding="utf-8")
    f23 = (ROOT / "docs/wenquest-fea/细则-F23.md").read_text(encoding="utf-8")
    assert set(A.ROWS_F23) == set(re.findall(r"^\| (7\.13\.\d+) [^|]*\|", f23, flags=re.MULTILINE))
    f24 = (ROOT / "docs/wenquest-fea/细则-F24.md").read_text(encoding="utf-8")
    assert set(A.ROWS_F24) == set(re.findall(r"^\| (6\.\d\.\d+) [^|]*\|", f24, flags=re.MULTILINE))
    f25 = (ROOT / "docs/wenquest-fea/细则-F25.md").read_text(encoding="utf-8")
    assert set(A.ROWS_F25) == set(re.findall(r"^\| (7\.11\.\d+) [^|]*\|", f25, flags=re.MULTILINE))
    assert set(A.ROWS_F22) == set(re.findall(r"^\| (7\.13\.\d) [^|]*\|", f22, flags=re.MULTILINE))
    for rid, fn in A.FUNCS.items():
        assert fn.__doc__ and "（" in fn.__doc__, rid          # 每行写明算例与容差


def test_reference_formulas():
    # 悬臂梁端部挠度 PL³/3EI
    assert A._beam_theory(100, 100, 10, 10, 210000) == pytest.approx(100 * 100 ** 3 / (3 * 210000 * 10 * 10 ** 3 / 12))
    # 一维平板突加表面温度，中面无量纲温差的级数解；Fo = 0.3 时高阶项已很小，与一项近似 4/π·e^(−π²Fo/4) ≈ 0.6074 相差 < 0.2 %
    fo = 0.3
    series = sum(4 * (-1) ** n / ((2 * n + 1) * math.pi) * math.exp(-((2 * n + 1) * math.pi / 2) ** 2 * fo) for n in range(50))
    one_term = 4 / math.pi * math.exp(-(math.pi / 2) ** 2 * fo)
    assert series == pytest.approx(one_term, rel=2e-3) and series == pytest.approx(0.6074, abs=2e-3)


def test_check_and_row_rules():
    ok = A.check("挠度", 1.01, 1.0, 0.02, "mm")
    bad = A.check("挠度", 1.05, 1.0, 0.02, "mm")
    miss = A.check("挠度", None, 1.0, 0.02)
    assert ok["ok"] and not bad["ok"] and not miss["ok"] and miss["note"] == "没有读到"
    assert A.check("误差", -0.01, 0.0, 0.02, rel=False)["ok"]
    assert A.row("9.1", "x", [ok], [])["verdict"] == "pass"
    assert A.row("9.1", "x", [ok, bad], [])["verdict"] == "fail"
    assert A.row("9.1", "x", [], [])["verdict"] == "fail"                  # 什么都没核对不算过
    assert A.row("9.1", "x", [ok], [], error="崩了")["verdict"] == "fail"
    assert A.fact("提示", True)["ok"] and not A.fact("提示", False)["ok"]


def test_f6a_cases_match_the_library():
    """细则-F6a 第五节第 4 步：5 个算例的材料都在库里，覆盖脆性塑料、区间下限模量、钛、未增强塑料、铸铝"""
    from analysis.common import materials as M

    ms = [M.get(mid) for mid in A.F6A_CASES]
    assert len(ms) == 5 and {m["family"] for m in ms} >= {"polymer", "cast_iron", "titanium", "aluminum"}
    assert any(m.get("brittle") and m["family"] == "polymer" for m in ms)
    assert any(m["family"] == "polymer" and not m.get("brittle") for m in ms)


def test_field_names_with_and_without_units():
    """新版 FreeCAD 的显示量名字带单位，旧版不带，都要认（修之前 6.4、5.5 在 1.1.4 上红，修之后绿）"""
    from tools import fea_ui_accept as A

    assert A.field_name(["None", "Displacement Magnitude [mm]"], "Displacement Magnitude") == "Displacement Magnitude [mm]"
    assert A.field_name(["von Mises Stress"], "von Mises Stress") == "von Mises Stress"
    with pytest.raises(ValueError, match="可选"):
        A.field_name(["Displacement [mm]"], "Displacement Magnitude")

"""AI 起草多体模型：原话核对与程序建模（问渠 CAD 0.7 细则第 5 项；《多体动力学》书第 43 章线索第 77 条）。

书里的三段原话（本书设定）、正确的抽取、26 种起草错误在“AI 抽参数、程序建模”做法下的样子（书 mini-mbd/ch43_draft/kinds.py）：
书的结果——62 个情形里 36 个不会发生（运动副、机架、惯量、重力大小、转轴、铰点、初始位形、驱动函数都由程序写），
25 个被原话核对拦下，1 个（减速比乘反了）算式交人看；漏网 0。这里逐个复现：适用的 26 个情形全部拦下或交人看，
正确的抽取建出的模型能算、自由度与原话一致。AI 用假客户端（给定的工具输入），不联网。
"""

from __future__ import annotations

import copy
import math

import pytest

from analysis.mbd.dae.run import run_model
from assist import mbd_draft as D

ST = {
    "P": ("双摆：两根相同的钢方杆，各长 500 mm、宽 20 mm、质量 1 kg，首尾铰接，第一根上端铰在机架上；两杆开始时水平向右伸直。"
          "平面内运动，y 轴向上，重力竖直向下。第一根杆以顺时针 30 °/s 的角速度开始摆动，第二根相对第一根不转。"
          "第二根杆末端挂一根拉簧到机架上的点（1000, 300）mm，刚度 0.1 N/mm、阻尼 0.001 N·s/mm、自由长度 300 mm。算 2 s。两自由度。"),
    "F": ("铰链四杆：机架 100 mm，曲柄 40 mm，连杆 120 mm，摇杆 80 mm，杆截面宽 12 mm、厚 6 mm，45 钢，密度 7850 kg/m³。"
          "曲柄起始水平向右，连杆在机架上方，平面内运动，y 轴向上，重力竖直向下。电机 3000 rpm，经 50:1 减速器带动曲柄逆时针匀速转动。算 1 s。单自由度。"),
    "S": ("平缝机针杆机构按曲柄滑块：曲柄 17.5 mm，连杆 60 mm，杆宽 8 mm、厚 5 mm，45 钢，密度 7850 kg/m³；"
          "针杆（滑块）质量 36 g，沿 x 方向滑动，与曲柄轴共线。y 轴向上，重力竖直向下。主轴逆时针匀速 5000 rpm。算 0.012 s。单自由度。"),
}
TPL = {"P": "double_pendulum", "F": "four_bar", "S": "slider_crank"}
DOF = {"P": 2, "F": 1, "S": 1}
REF = {
    "P": [("L", 500, "mm", "各长 500 mm"), ("W", 20, "mm", "宽 20 mm"), ("m", 1, "kg", "质量 1 kg"), ("g_dir", -1, "", "重力竖直向下"),
          ("w0", 30, "°/s", "顺时针 30 °/s 的角速度"), ("w0_dir", -1, "", "第一根杆以顺时针"), ("k", 0.1, "N/mm", "刚度 0.1 N/mm"),
          ("c", 0.001, "N·s/mm", "阻尼 0.001 N·s/mm"), ("L0", 300, "mm", "自由长度 300 mm"), ("ax", 1000, "mm", "点（1000, 300）mm"),
          ("ay", 300, "mm", "点（1000, 300）mm"), ("T", 2, "s", "算 2 s")],
    "F": [("ground", 100, "mm", "机架 100 mm"), ("crank", 40, "mm", "曲柄 40 mm"), ("coupler", 120, "mm", "连杆 120 mm"),
          ("rocker", 80, "mm", "摇杆 80 mm"), ("W", 12, "mm", "宽 12 mm"), ("t", 6, "mm", "厚 6 mm"), ("rho", 7850, "kg/m³", "密度 7850 kg/m³"),
          ("g_dir", -1, "", "重力竖直向下"), ("branch", 1, "", "连杆在机架上方"),
          ("rpm", 60, "rpm", "电机 3000 rpm，经 50:1 减速器带动曲柄", "3000/50"), ("rot_dir", 1, "", "带动曲柄逆时针"), ("T", 1, "s", "算 1 s")],
    "S": [("crank", 17.5, "mm", "曲柄 17.5 mm"), ("rod", 60, "mm", "连杆 60 mm"), ("W", 8, "mm", "宽 8 mm"), ("t", 5, "mm", "厚 5 mm"),
          ("rho", 7850, "kg/m³", "密度 7850 kg/m³"), ("ms", 36, "g", "针杆（滑块）质量 36 g"), ("g_dir", -1, "", "重力竖直向下"),
          ("rpm", 5000, "rpm", "主轴逆时针匀速 5000 rpm"), ("rot_dir", 1, "", "主轴逆时针"), ("T", 0.012, "s", "算 0.012 s")],
}


def ref(base):
    out = []
    for item in REF[base]:
        d = {"name": item[0], "value": item[1], "unit": item[2], "quote": item[3]}
        if len(item) > 4:
            d["formula"] = item[4]
        out.append(d)
    return out


def _p(q, name):
    return next(p for p in q if p["name"] == name)


def _set(q, name, **kw):
    q = copy.deepcopy(q)
    _p(q, name).update(kw)
    return q


def _first_len(b):
    return {"P": "L", "F": "crank", "S": "crank"}[b]


# 书 kinds.py 里做法Ⅱ的变化（返回 None 为对这个机构不适用；字符串为“不会发生”）
KINDS = {
    "K07": lambda q, b: _set(q, _first_len(b), value=_p(q, _first_len(b))["value"] / 1000),
    "K08": lambda q, b: _set(q, "m", value=1000) if b == "P" else _set(q, "ms", unit="kg") if b == "S" else None,
    "K11": lambda q, b: (_set(q, "w0", value=30 * math.pi / 180, unit="°/s") if b == "P"
                         else _set(q, "rpm", value=_p(q, "rpm")["value"] * 2 * math.pi / 60, unit="rpm")),
    "K12": lambda q, b: _set(q, "k", value=100) if b == "P" else None,
    "K13": lambda q, b: _set(q, "g_dir", value=1),
    "K15": lambda q, b: _set(q, "w0_dir" if b == "P" else "rot_dir", value=-_p(q, "w0_dir" if b == "P" else "rot_dir")["value"]),
    "K17": lambda q, b: _set(q, "w0_dir", quote="第二根相对第一根不转") if b == "P" else None,
    "K18": lambda q, b: _set(q, "w0", value=300) if b == "P" else None,
    "K20": lambda q, b: _set(q, "rpm", quote="连杆在机架上方") if b == "F" else (_set(q, "rpm", quote="连杆 60 mm") if b == "S" else None),
    "K22": lambda q, b: _set(q, "rpm", value=150000, formula="3000*50") if b == "F" else None,
    "K23": lambda q, b: copy.deepcopy(q) + [{"name": "damping", "value": 0.01, "unit": "N·s/mm", "quote": ""}],
    "K24": lambda q, b: [p for p in copy.deepcopy(q) if p["name"] not in ("k", "c", "L0", "ax", "ay")] if b == "P" else None,
    "K25": lambda q, b: (_set(_set(q, "w0", quote="30 °/s 的角速度"), "w0_dir", value=1, quote="第一根杆以") if b == "P" else None),
    "K26": lambda q, b: _set(q, "branch", value=-1, quote="曲柄起始水平向右") if b == "F" else None,
}
STMT = {"K25": lambda st: st.replace("顺时针 30 °/s 的角速度", "30 °/s 的角速度").replace("第一根杆以顺时针", "第一根杆以"),
        "K26": lambda st: st.replace("连杆在机架上方，", "")}
CASES = [(k, b) for k in KINDS for b in "PFS" if KINDS[k](ref(b), b) is not None]


def _draft(base, params, statement=None):
    return D.draft(statement or ST[base], D.FakeClient({"template": TPL[base], "params": params, "questions": []}))


@pytest.mark.parametrize("base", "PFS")
def test_reference_extraction_builds_a_runnable_model(base):
    d = _draft(base, ref(base))
    assert not d["rejected"] and not d["questions"], (d["rejected"], d["questions"])
    m = copy.deepcopy(d["model"])
    m["analysis"]["output_steps"] = 40
    data, _ = run_model(m)
    v = next(x for x in data["verification"] if x["key"] == "dof")
    assert v["value"] == DOF[base] and v["redundant"] == (0 if base == "P" else 3)   # 平面闭环在空间里冗余 3 行
    assert all(x["status"] != "fail" for x in data["verification"])
    if base == "F":                                            # 3000 rpm 经 50:1 → 60 rpm，算式交人看
        assert m["motions"][0]["speed"] == pytest.approx(60.0) and any("3000/50 = 60" in f for f in d["formulas"])


def test_book_cases_count():
    """书：适用的 26 个情形（25 个原话核对拦下 + 1 个推导交人看）"""
    assert len(CASES) == 26


@pytest.mark.parametrize(("kid", "base"), CASES)
def test_every_drafting_error_is_caught_or_shown(kid, base):
    st = STMT[kid](ST[base]) if kid in STMT else ST[base]
    d = _draft(base, KINDS[kid](ref(base), base), st)
    if kid == "K22":                                           # 减速比乘反了：算式自洽，交人看
        assert any("3000*50 = 150000" in f for f in d["formulas"])
        return
    assert d["rejected"], kid
    with pytest.raises(D.ConfirmRefused):
        D.confirm(d, "张工")
    if any(r["code"] != "C6" for r in d["rejected"]):          # 抽错的参数：改原话重新起草才行
        with pytest.raises(D.ConfirmRefused):
            D.confirm(d, "张工", questions_handled=True)
    else:                                                      # 只剩“原话里的数没用上”：追问，人看过才能确认
        assert all(r["reason"] in d["questions"] for r in d["rejected"])


def test_missing_direction_becomes_a_question_not_a_guess():
    st = STMT["K25"](ST["P"])
    q = [p for p in ref("P") if p["name"] != "w0_dir"]
    q = _set(q, "w0", quote="30 °/s 的角速度")
    d = _draft("P", q, st)
    assert d["model"] is None and any("转向" in x for x in d["questions"])


def test_confirm_needs_a_name_and_handled_questions():
    d = _draft("S", ref("S"))
    with pytest.raises(D.ConfirmRefused, match="确认人"):
        D.confirm(d, "")
    c = D.confirm(d, "张工")
    assert c["provenance"]["confirmed_by"] == "张工" and c["provenance"]["drafted_by"] == "ai"
    assert c["model"]["format"] == "mbd-model/1"
    d2 = dict(d, questions=["是不是还有负载？"])
    with pytest.raises(D.ConfirmRefused, match="追问"):
        D.confirm(d2, "张工")
    assert D.confirm(d2, "张工", questions_handled=True)["model"]


def test_unknown_mechanism_is_a_question():
    d = D.draft("一个行星齿轮系，太阳轮 20 齿", D.FakeClient({"template": None, "params": [], "questions": []}))
    assert d["model"] is None and any("不在模板里" in q for q in d["questions"])


def test_formula_only_arithmetic():
    with pytest.raises(ValueError):
        D.eval_formula("__import__('os')")
    assert D.eval_formula("3000/50") == 60

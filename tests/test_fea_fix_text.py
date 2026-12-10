"""ADR-0212 F9-9 ②：判“不通过 / 未知”的核查项，文字必须同时有原因和改法（对标表 A11）。

静态检查：遍历问渠有限元全部源码里构造核查项的地方——`trust.item(...)`（含 trust.py 里的 `item(...)`）和报告审核清单的 `row(...)`——
结论不是字面上的“通过”的，原因（text）与改法（fix）都要写，且都不能是空串。缺一处就列出文件与行号。
另有运行检查：核查函数各个分支实际给出的项，没过的都带改法。
"""

from __future__ import annotations

import ast
import copy
import sys
from pathlib import Path

import pytest

from analysis.fea import safety, trust
from assist import fea_report as R

ROOT = Path(__file__).resolve().parents[1]
FILES = sorted([*ROOT.glob("analysis/fea/*.py"), ROOT / "analysis/thermal/__init__.py", ROOT / "assist/fea_report.py"])
PASSES = {"PASS", "通过", "须人工判断"}          # 字面上是这几种的不要求改法（须人工判断：依据里已写由人做什么）


def _is_item_call(node: ast.Call) -> str | None:
    f = node.func
    if isinstance(f, ast.Attribute) and f.attr == "item" and isinstance(f.value, ast.Name) and f.value.id == "trust":
        return "item"
    if isinstance(f, ast.Name) and f.id in ("item", "row"):
        return f.id
    return None


def _literal_pass(v: ast.AST) -> bool:
    if isinstance(v, ast.Attribute):
        return v.attr in PASSES
    if isinstance(v, ast.Name):
        return v.id in PASSES
    return isinstance(v, ast.Constant) and v.value in PASSES


def _empty(v: ast.AST | None) -> bool:
    return v is None or (isinstance(v, ast.Constant) and v.value in (None, ""))


def scan() -> tuple[int, list[str]]:
    """→ (检查过的非“通过”核查项个数, 缺原因或改法的位置)"""
    seen, missing = 0, []
    for path in FILES:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        defs = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            kind = _is_item_call(node)
            if kind is None or (kind == "row" and "checklist" not in defs) or (kind == "item" and isinstance(node.func, ast.Name)
                                                                                 and path.name != "trust.py"):
                continue
            if len(node.args) < 2 or _literal_pass(node.args[1]):
                continue
            seen += 1
            kw = {k.arg: k.value for k in node.keywords}
            text = node.args[2] if len(node.args) > 2 else kw.get("text") or kw.get("basis")
            fix = node.args[3] if len(node.args) > 3 else kw.get("fix")
            where = f"{path.relative_to(ROOT)}:{node.lineno}"
            if _empty(text):
                missing.append(f"{where} 没写原因")
            if _empty(fix):
                missing.append(f"{where} 没写改法")
    return seen, missing


def test_every_failing_or_unknown_item_states_reason_and_fix():
    seen, missing = scan()
    assert seen >= 40                                   # 确实扫到了（防止改名后静默放过）
    assert missing == [], "缺原因或改法的核查项：\n" + "\n".join(missing)


def test_scan_catches_a_missing_fix(tmp_path, monkeypatch):
    bad = tmp_path / "bad.py"
    bad.write_text("from analysis.fea import trust\n"
                   "def f(ok):\n"
                   "    a = trust.item('x', trust.UNKNOWN, '没有数据')\n"
                   "    b = trust.item('y', trust.PASS if ok else trust.FAIL, '不平衡', '')\n"
                   "    c = trust.item('z', trust.PASS, '好')\n", encoding="utf-8")
    mod = sys.modules[__name__]
    monkeypatch.setattr(mod, "FILES", [bad])
    monkeypatch.setattr(mod, "ROOT", tmp_path)
    seen, missing = scan()
    assert seen == 2 and missing == ["bad.py:3 没写改法", "bad.py:4 没写改法"]


@pytest.mark.parametrize("values", [
    [1.0, 2.0],                                   # 层数不够
    [100.0, 130.0, 160.0],                       # 越加密越大：奇异点
    [100.0, 120.0, 105.0],                       # 振荡超限
    [100.0, 150.0, 175.0],                       # 误差超限
    [100.0, 110.0, 110.0],                       # 最后一次加密没变：保守估计超限
])
def test_convergence_branches_give_fix_when_not_passing(values):
    it = trust.convergence(values, 1.5, 0.01)
    assert it["verdict"] != trust.PASS and it["text"] and it["fix"]
    assert "改法" not in it["text"]


def test_runtime_items_have_fix():
    items = [trust.balance({}), trust.balance({"available": True, "force_error_ratio": 0.1, "moment_error_ratio": 0}),
             trust.mesh_quality({}), trust.mesh_quality({"inverted": 2, "gamma_below_0_1": 0, "elements": 10}),
             safety.buckling_item([0.5]), safety.buckling_item([2.0]), safety.buckling_item(None, "网格划不出"),
             safety.zero_freq_item(7, {"done": True, "allowed_rigid": 6}), safety.zero_freq_item(0, {}),
             safety.ill_conditioning_item({"a": {"elastic_modulus_mpa": 1e12}, "b": {"elastic_modulus_mpa": 1}}),
             safety.ill_conditioning_item({"a": {"poisson_ratio": 0.499}}),
             *safety.temperature_items({"name": "钢"}, 300.0)]
    for it in items:
        assert it["verdict"] != trust.PASS and it["text"] and it.get("fix"), it
    assert "fix" not in trust.balance({"available": True, "force_error_ratio": 0, "moment_error_ratio": 0})   # 通过的不带改法


def test_say_does_not_repeat_a_fix_already_in_the_reason():
    a = trust.item("网格收敛", trust.UNKNOWN, "误差 6 %，大于 5 %：再加密网格", "再加密网格")
    assert trust.say(a) == a["text"]
    b = trust.item("反力平衡", trust.UNKNOWN, "没有读到支承反力", "检查支承是否加上")
    assert trust.say(b) == "没有读到支承反力。改法：检查支承是否加上"
    assert trust.say({"text": "好", "verdict": "pass"}) == "好"


def test_withheld_names_the_items_and_says_what_to_do():
    items = [trust.item("反力平衡", trust.PASS, "相抵"),
             trust.item("网格收敛（最大应力）", trust.UNKNOWN, "误差大", "再加密网格")]
    w = trust.withheld(items)
    assert w.startswith("可信度核查没有通过（结论：未知），不给安全系数")
    assert "没过的项：网格收敛（最大应力）" in w and "改法" in w


def test_report_prints_fix_column_and_checklist_fix(tmp_path):
    from tests.test_assist_fea_report import _build, _docx_text

    s, r, _ = _build("ls101-shaft-modal", tmp_path)
    it = r["data"]["steps"][0]["trust"]["items"][0]
    r2 = copy.deepcopy(r)
    r2["data"]["steps"][0]["trust"]["items"][0].update(verdict="unknown", text="没有读到支承反力", fix="检查支承是否加上、结果文件是否完整，再算一次")
    rows = R.checklist(s, r2)
    hit = [x for x in rows if x["item"].startswith(it["name"])]
    assert hit and hit[0]["verdict"] == "未知" and hit[0]["fix"].startswith("检查支承")
    t = _docx_text(_build("ls101-shaft-modal", tmp_path / "b")[2]["docx"])
    assert "改法" in t


def test_real_run_items_carry_fix_and_withheld_names_them(tmp_path):
    """真算一次（不做收敛核查 → 可信度未知）：没过的项带改法，不给安全系数的原因列出没过的项"""
    from tests.test_fea_bench import _need_fea
    from tests.test_fea_check_accuracy_defaults import _plane, _write

    _need_fea()
    import analysis

    step, fl = _write(tmp_path, "blk", lambda o: o.addBox(0, 0, 0, 60, 20, 20))
    study = {"format": "fea-study/1", "name": "fix", "bodies": [{"id": "b1", "step_path": step, "material": "45-QT"}],
             "supports": [{"type": "fixed", "body": "b1", "faces": _plane(fl, 0, 0.0)}],
             "loads": [{"type": "force", "body": "b1", "faces": _plane(fl, 0, 60.0), "vector_n": [0, 0, -2000.0]}],
             "steps": [{"id": "s1", "type": "static"}], "checks": {"convergence": False}}
    r = analysis.run("fea", study)
    assert r["status"] == "ok"
    st = r["data"]["steps"][0]
    bad = [i for i in st["trust"]["items"] if i["verdict"] != trust.PASS]
    assert bad and all(i.get("fix") for i in bad)
    assert st["safety_factor"] is None and "没过的项：" in st["safety_factor_withheld"]
    assert all(i["name"] in st["safety_factor_withheld"] for i in bad)

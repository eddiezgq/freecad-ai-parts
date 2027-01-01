"""有限元报告（ADR-0093 补充十一第 5 步）：真实零件的结果（RJ-201、LS-101、整臂大臂）出报告，报告里每个数字逐个对回文件。

夹具 `tests/fixtures/fea-report/` 是用本仓库真实零件、按第 4 步起草并确认（确认人写“样例（测试用，非真人确认）”）后算出的结果，
原样存（gzip）。测试不联网、不调用真实 LLM；AI 解释用假客户端与录制回放。
"""

from __future__ import annotations

import copy
import json
import re
from datetime import date
from pathlib import Path

import pytest

from assist import fea_report as R
from assist import i18n

ROOT = Path(__file__).resolve().parents[1]
NAMES = R.fixture_names()


def _docx_text(path: Path) -> str:
    from docx import Document

    d = Document(str(path))
    parts = [p.text for p in d.paragraphs]
    for t in d.tables:
        for row in t.rows:
            parts += [c.text for c in row.cells]
    for s in d.sections:
        parts += [p.text for p in s.header.paragraphs]
    return "\n".join(parts)


def _build(name, tmp_path, **kw):
    s, r = R.load_fixture(name)
    kw.setdefault("number", "QR-FEA-0001")
    kw.setdefault("today", date(2026, 11, 16))
    got = R.build(s, r, tmp_path / f"{name}.docx", base_dir=ROOT, study_path=R.FIXTURES / f"{name}.study.json", **kw)
    return s, r, got


def _trace(text: str, ledger: dict, sources: dict) -> None:
    """出处账里每一笔都对得上文件；把账上的字样从报告里拿掉后，报告里不剩任何数字"""
    for e in ledger["entries"]:
        v = R._ptr_get(sources[e["source"]], e["pointer"])
        if e["kind"] == "number":
            assert e["text"] == R.fmt(v), e
            assert float(e["text"]) == pytest.approx(v, rel=5e-4, abs=1e-12), e
        elif "original" in e:                       # 英文报告里翻过的程序说明：原文对得上文件，译文就是对照表译出来的
            assert e["original"] == str(v) and e["text"] == i18n.t(str(v)), e
        else:
            assert e["text"] == str(v), e
    rest = text
    for t in sorted({e["text"] for e in ledger["entries"]} | set(ledger["labels"]), key=len, reverse=True):
        rest = rest.replace(t, "")
    left = re.findall(r".{0,15}[0-9].{0,15}", rest)
    assert not left, f"报告里有来路不明的数字：{left[:5]}"


@pytest.mark.parametrize("name", NAMES)
def test_every_number_in_report_traces_to_files(name, tmp_path):
    from analysis.common import materials

    s, r, got = _build(name, tmp_path)
    ledger = json.loads(got["ledger"].read_text(encoding="utf-8"))
    record = json.loads(got["record"].read_text(encoding="utf-8"))
    # 账上的文件指纹现算一遍
    assert ledger["files"]["study"] == R.sha256_file(R.FIXTURES / f"{name}.study.json")
    for i, b in enumerate(s["bodies"]):
        assert ledger["files"][f"step{i}"] == R.sha256_file(ROOT / b["step_path"])
    assert ledger["files"]["result"] == R.fingerprint(r["data"])
    mats = {b["material"]: materials._table()[b["material"]] for b in s["bodies"] if b.get("material")}
    env = {"code": R.code_version(), "gmsh": R.gmsh_version(), "solver": f"{r['solver']['name']} {r['solver']['version']}",
           "module": f"fea {r['module_version']}"}
    sources = {"study": s, "result": r, "materials": {"materials": mats}, "record": record, "files": ledger["files"],
               "env": env, "library": R.library_sources(s), "explain": {}}
    _trace(_docx_text(got["docx"]), ledger, sources)


@pytest.mark.parametrize("name", NAMES)
def test_english_report_same_numbers_and_only_user_text_in_chinese(name, tmp_path):
    """英文报告（ADR-0096 第 3 步）：每个数字照样追得到文件；印出的数字与中文报告一模一样；
    剩下的中文只能是用户写的话（算例里的原话、名字、确认人）或材料数据的文献出处"""
    from analysis.common import materials

    s, r, zh = _build(name, tmp_path / "zh")
    _s, _r, en = _build(name, tmp_path / "en", lang="en")
    lz, le = (json.loads(x["ledger"].read_text(encoding="utf-8")) for x in (zh, en))
    assert le["lang"] == "en"
    nums = [[(e["source"], e["pointer"], e["text"]) for e in x["entries"] if e["kind"] == "number"] for x in (lz, le)]
    assert nums[0] == nums[1] and le["files"]["result"] == lz["files"]["result"]
    mats = {b["material"]: materials._table()[b["material"]] for b in s["bodies"] if b.get("material")}
    record = json.loads(en["record"].read_text(encoding="utf-8"))
    env = {"code": R.code_version(), "gmsh": R.gmsh_version(), "solver": f"{r['solver']['name']} {r['solver']['version']}",
           "module": f"fea {r['module_version']}"}
    sources = {"study": s, "result": r, "materials": {"materials": mats}, "record": record, "files": le["files"],
               "env": env, "library": R.library_sources(s), "explain": {}}
    text = _docx_text(en["docx"])
    _trace(text, le, sources)
    allowed = json.dumps(s, ensure_ascii=False) + json.dumps([m.get("sources") for m in mats.values()], ensure_ascii=False)
    runs = re.findall(r"[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]+", text)
    stray = sorted({x for x in runs if x not in allowed})
    assert not stray, f"英文报告里有没翻的程序文字：{stray[:10]}"
    assert "Finite element analysis report" in text and "Review checklist" in text


def test_report_content_rj201(tmp_path):
    """RJ-201：网格收敛不通过（轴肩处疑似奇异点）——安全系数不给并写明原因；审核清单把奇异点处理标“须人工判断”；
    外购件、草稿标记、三栏签字只留栏位"""
    _s, _r, got = _build("rj201-torque", tmp_path)
    t = _docx_text(got["docx"])
    assert R.DRAFT_MARK in t and "安全系数：不给" in t and "可信度核查没有通过" in t
    assert "编制（签字 / 日期）" in t and "程序不代签" in t
    rows = R.checklist(*R.load_fixture("rj201-torque"))
    v = {x["item"]: x["verdict"] for x in rows}
    assert v["网格收敛（最大应力）（s1）"] == "不通过" and v["奇异点处理（s1）"] == "须人工判断"
    assert v["材料"] == "通过" and v["载荷来源"] == "通过" and v["反力平衡（s1）"] == "通过"
    assert v["AI 起草的算例"] == "通过"
    assert "GB/T 699-2015" in t and "CalculiX 2.21" in t


def _with_contact_and_links():
    """RJ-201 的结果里加上接触对与连接（细则-F4 PR ④ 报告“接触与连接”一节；数是造的，只验排版与每个数追得到文件）"""
    s, r = R.load_fixture("rj201-torque")
    s, r = copy.deepcopy(s), copy.deepcopy(r)
    s["connections"] = [{"type": "contact", "id": "c1", "a": {"body": "b1", "faces": [3]}, "b": {"body": "b1", "faces": [8]},
                         "friction_coefficient": 0.2},
                        {"type": "bearing", "id": "brg1", "a": {"body": "b1", "faces": [8]}, "axis_dir": [0, 0, 1]},
                        {"type": "joint", "id": "j1", "kind": "revolute", "a": {"body": "b1", "faces": [3]},
                         "b": {"body": "b1", "faces": [8]}, "axis_dir": [0, 0, 1]}]
    r["setup"] = copy.deepcopy(s)
    st = r["data"]["steps"][0]
    st["contact"] = {"max_pressure_mpa": 12.5, "nodes_in_contact": 40,
                     "pairs": [{"id": "c1", "normal_force_n": 980.5, "max_pressure_mpa": 12.5, "open_fraction": 0.12,
                                "stick_fraction": 0.61, "slide_fraction": 0.27, "max_penetration_mm": 0.0012,
                                "max_slip_mm": 0.031, "max_gap_mm": 0.004}],
                     "stabilized": {"bodies": ["b1"], "share": 0.0031, "stiffness_n_per_mm": 2.1}}
    st["links"] = [{"id": "brg1", "type": "bearing", "grounded": True, "force_n": [0.0, 250.0, 0.0], "moment_nmm": [0.0, 0.0, 0.0],
                    "relative_translation_mm": [0.0, 1.2e-9, 0.0021], "relative_rotation_rad": [0.0, 0.0011, 0.0]},
                   {"id": "j1", "type": "joint", "grounded": False, "force_n": [0.0, -50.0, 0.0], "moment_nmm": [500.0, 0.0, 0.0],
                    "relative_translation_mm": [0.0, 0.0, 0.0], "relative_rotation_rad": [0.0, 0.0, 0.0123]}]
    return s, r


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_report_contact_and_links_section(tmp_path, lang):
    from analysis.common import materials

    s, r = _with_contact_and_links()
    sp = tmp_path / "f4.study.json"
    sp.write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")
    got = R.build(s, r, tmp_path / "f4.docx", base_dir=ROOT, study_path=sp, number="QR-FEA-0001",
                  today=date(2026, 12, 15), lang=lang)
    t = _docx_text(got["docx"])
    if lang == "zh":
        assert "接触与连接" in t and "粘着 0.61" in t and "滑动 0.27" in t and "接地" in t and "轴承" in t
        assert "关节（转动）" in t and "(0, 250, 0)" in t and "(500, 0, 0)" in t
    else:
        assert "contact and connections" in t.lower()
    ledger = json.loads(got["ledger"].read_text(encoding="utf-8"))
    record = json.loads(got["record"].read_text(encoding="utf-8"))
    mats = {b["material"]: materials._table()[b["material"]] for b in s["bodies"] if b.get("material")}
    env = {"code": R.code_version(), "gmsh": R.gmsh_version(), "solver": f"{r['solver']['name']} {r['solver']['version']}",
           "module": f"fea {r['module_version']}"}
    sources = {"study": s, "result": r, "materials": {"materials": mats}, "record": record, "files": ledger["files"],
               "env": env, "library": R.library_sources(s), "explain": {}}
    _trace(t, ledger, sources)
    if lang == "en":
        allowed = json.dumps(s, ensure_ascii=False) + json.dumps([m.get("sources") for m in mats.values()], ensure_ascii=False)
        stray = sorted({x for x in re.findall(r"[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]+", t) if x not in allowed})
        assert not stray, f"英文报告里有没翻的程序文字：{stray[:10]}"


def _with_stages():
    """接触算例加上分步加载（细则-F24；数是造的，只验排版与每个数追得到文件）。工况不写名字：格式允许，原来报告在这里出错"""
    s, r = _with_contact_and_links()
    s["load_cases"] = [{"id": "press", "kind": "operating"}, {"id": "push", "kind": "operating"}]
    for x in s.get("loads") or []:
        x["case"] = "press"
    s["steps"][0].pop("combination", None)
    s["steps"][0]["stages"] = [{"id": "p1", "name": "Clamp", "factors": {"press": 1}}, {"id": "p2", "name": "Shove", "factors": {"press": 1, "push": 1.75}},
                               {"id": "p3", "name": "Release", "factors": {}}]
    r["setup"] = copy.deepcopy(s)
    st, sid = r["data"]["steps"][0], s["steps"][0]["id"]
    st["stage"] = {"step": sid, "id": "p2", "name": "Shove", "index": 2, "of": 3, "factors": {"press": 1, "push": 1.75}, "displacement_factor": 1}
    row = {"open_fraction": 0.03, "max_slip_mm": 0.0123, "normal_force_n": 4321.0}
    r["data"]["stage_slip"] = [{"step": sid, "pair": "c1", "first_partial": "p1", "first_full": "p2", "stages": [
        {"stage": "p1", "name": "Clamp", "slide_share": 0.07, **row}, {"stage": "p2", "name": "Shove", "slide_share": 0.99, **row},
        {"stage": "p3", "name": "Release", "slide_share": None, **row}]}]
    return s, r


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_report_staged_loading(tmp_path, lang):
    from analysis.common import materials

    s, r = _with_stages()
    sp = tmp_path / "f24.study.json"
    sp.write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")
    got = R.build(s, r, tmp_path / "f24.docx", base_dir=ROOT, study_path=sp, number="QR-FEA-0001", today=date(2026, 12, 31), lang=lang)
    t = _docx_text(got["docx"])
    if lang == "zh":
        assert "接触 c1：“Clamp”这一步开始有地方滑，到“Shove”这一步整面滑动。" in t and "分步加载第 2 步：Shove" in t
        assert "push × 1.75" in t and "没有外载" in t and "全部脱开" in t and "分 3 步加载" in t
        assert any("整面滑动的一步：Shove" in x for x in R.fact_lines(r))
    else:
        assert "the whole face slides in stage" in t and "Staged loading" in t and "fully open" in t
        allowed = json.dumps(s, ensure_ascii=False) + json.dumps([materials._table()[b["material"]].get("sources") for b in s["bodies"]], ensure_ascii=False)
        stray = sorted({x for x in re.findall(r"[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]+", t) if x not in allowed})
        assert not stray, f"英文报告里有没翻的程序文字：{stray[:10]}"
    mats = {b["material"]: materials._table()[b["material"]] for b in s["bodies"]}
    ledger, record = (json.loads(got[k].read_text(encoding="utf-8")) for k in ("ledger", "record"))
    env = {"code": R.code_version(), "gmsh": R.gmsh_version(), "solver": f"{r['solver']['name']} {r['solver']['version']}", "module": f"fea {r['module_version']}"}
    _trace(t, ledger, {"study": s, "result": r, "materials": {"materials": mats}, "record": record, "files": ledger["files"], "env": env,
                       "library": R.library_sources(s), "explain": {}})


def _with_f5_mesh_shell_beam():
    """RJ-201 的结果里加上细则-F5 的网格说明、壳上下表面、梁截面内力（数是造的，只验排版与每个数追得到文件）"""
    s, r = R.load_fixture("rj201-torque")
    s, r = copy.deepcopy(s), copy.deepcopy(r)
    st = r["data"]["steps"][0]
    st["sweep"] = {"b1": {"not_sweepable": "找不到一对平行、形状相同、其余面都与之垂直的端面（零件不是一个截面直线拉伸出来的）"}}
    st["mesh_quality"].update({"thin_wall": {"min_mm": 1.25, "at_mm": [3.5, 0.0, 12.0], "points": 40}, "straightened": 7,
                               "bad_elements": [{"at_mm": [10.0, 2.5, 3.0], "gamma": 0.05, "min_sj": 0.4, "to_vm_max_mm": 12.5}]})
    st["shell_layers"] = {"vm_top_max_mpa": 75.2, "vm_mid_max_mpa": 3.1, "vm_bottom_max_mpa": 74.8, "vm_top_max_at": [100.0, 10.0, 1.0],
                          "vm_mid_max_at": [0.0, 10.0, 0.0], "vm_bottom_max_at": [100.0, 10.0, -1.0], "max_surface": "top"}
    st["beam"] = {"axis_u_max_mm": 0.5123, "review_u_max_mm": 0.5101, "rotation_max_rad": 0.0021,
                  "section_forces_max": {k: {"value": v, "at_mm": [0.0, 0.0, 0.0]} for k, v in
                                         (("N", 0.0), ("Vy", 0.0), ("Vz", -200.0), ("T", 0.0), ("My", 80000.0), ("Mz", 0.0))}}
    return s, r


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_report_f5_mesh_shell_beam(tmp_path, lang):
    from analysis.common import materials

    s, r = _with_f5_mesh_shell_beam()
    sp = tmp_path / "f5.study.json"
    sp.write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")
    got = R.build(s, r, tmp_path / "f5.docx", base_dir=ROOT, study_path=sp, number="QR-FEA-0001",
                  today=date(2026, 12, 15), lang=lang)
    t = _docx_text(got["docx"])
    if lang == "zh":
        assert "不能扫掠，用了四面体" in t and "按壁厚细分" in t and "1.25" in t and "只把边改直的单元" in t
        assert "上表面" in t and "75.2" in t and "弯矩 My" in t and "8e+4" in t and "独立 Timoshenko" in t
    else:
        assert "swept" in t.lower() or "sweep" in t.lower()
    ledger = json.loads(got["ledger"].read_text(encoding="utf-8"))
    record = json.loads(got["record"].read_text(encoding="utf-8"))
    mats = {b["material"]: materials._table()[b["material"]] for b in s["bodies"] if b.get("material")}
    env = {"code": R.code_version(), "gmsh": R.gmsh_version(), "solver": f"{r['solver']['name']} {r['solver']['version']}",
           "module": f"fea {r['module_version']}"}
    sources = {"study": s, "result": r, "materials": {"materials": mats}, "record": record, "files": ledger["files"],
               "env": env, "library": R.library_sources(s), "explain": {}}
    _trace(t, ledger, sources)
    if lang == "en":
        allowed = json.dumps(s, ensure_ascii=False) + json.dumps([m.get("sources") for m in mats.values()], ensure_ascii=False)
        stray = sorted({x for x in re.findall(r"[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]+", t) if x not in allowed})
        assert not stray, f"英文报告里有没翻的程序文字：{stray[:10]}"


def test_report_content_arm_combination_and_library_source(tmp_path):
    """大臂：按组合算；依据里提到的 CSF-32 外形直径的出处（规格书与页码）进可追溯信息"""
    s, _r, got = _build("arm-upper-combination", tmp_path)
    t = _docx_text(got["docx"])
    assert "按组合" in t and "工况与组合" in t
    lib = R.library_sources(s)
    assert any(x["model"].startswith("CSF-32") and x["doc"] == "src-hd-csg-csf-gear-units" for x in lib), lib
    assert "src-hd-csg-csf-gear-units" in t


def test_report_modal_table(tmp_path):
    _s, r, got = _build("ls101-shaft-modal", tmp_path)
    t = _docx_text(got["docx"])
    m = next(x for x in r["data"]["steps"] if x["type"] == "modal")
    assert "固有频率" in t and R.fmt(m["freqs"][0]["hz"]) in t


def test_revision_history(tmp_path):
    _build("rj201-torque", tmp_path, revision="A", reason="首版")
    _build("rj201-torque", tmp_path, revision="A", reason="首版（重出）")
    _s, _r, got = _build("rj201-torque", tmp_path, revision="B", reason="网格加密后重算")
    rec = json.loads(got["record"].read_text(encoding="utf-8"))
    assert [h["revision"] for h in rec["history"]] == ["A", "B"] and rec["history"][0]["reason"] == "首版（重出）"
    assert rec["number"] == "QR-FEA-0001"
    t = _docx_text(got["docx"])
    assert "网格加密后重算" in t and "首版（重出）" in t


def test_report_refuses_mismatched_or_failed_result(tmp_path):
    s, r = R.load_fixture("rj201-torque")
    s2 = copy.deepcopy(s)
    s2["loads"][0]["value_nm"] = 100.0
    with pytest.raises(ValueError, match="不是用这份算例算的"):
        R.build(s2, r, tmp_path / "x.docx", base_dir=ROOT)
    bad = {**r, "status": "failed", "messages": ["没有算出"]}
    with pytest.raises(ValueError, match="不出报告"):
        R.build(s, bad, tmp_path / "x.docx", base_dir=ROOT)


# ---------------------------------------------------------------- AI 解释

GOOD = {"paragraphs": [
    "在花键段加载后，避开约束面的最大 von Mises 应力为 {{s1.vm_max_mpa}}，出现在轴肩过渡处；最大位移为 {{s1.u_max_mm}}。",
    ("各层网格下该处应力依次为 {{s1.conv2.level0}}、{{s1.conv2.level1}}、{{s1.conv2.level2}}，随加密持续增大，"
     "网格收敛核查不通过，疑似应力奇异点，因此程序没有给出安全系数。")],
    "suggestions": ["核对图纸上轴肩处是否有过渡圆角；如有，在模型中补上后重算。",
                    "若该处确为尖角，评定时避开奇异点，或改用名义应力法并由工程师判断。"]}


def test_explanation_fills_numbers_from_result(tmp_path):
    _s, r = R.load_fixture("rj201-torque")
    e = R.explain(r, R.FakeClient(GOOD))
    assert not e["rejected"] and len(e["paragraphs"]) == 2
    _s, r, got = _build("rj201-torque", tmp_path, explanation=e)
    t = _docx_text(got["docx"])
    st = r["data"]["steps"][0]
    assert f"{R.fmt(st['vm_max_mpa'])} MPa，出现在轴肩过渡处" in t
    assert "{{" not in t and "AI 起草" in t
    ledger = json.loads(got["ledger"].read_text(encoding="utf-8"))
    assert any(x["pointer"] == "/data/steps/0/trust/items/2/values/2" for x in ledger["entries"])


@pytest.mark.parametrize("bad,why", [
    ("最大应力约为 30 MPa。", "数字"),
    ("最大应力约为三十兆帕。", "汉字"),
    ("结构满足强度要求。", "合格判定"),
    ("该零件不合格。", "合格判定"),
    ("网格已收敛，结果可信。", "没有全部通过"),
    ("最大应力为 {{s1.safety_factor}}。", "不在事实清单"),
    ("最大应力为 {s1.vm_max_mpa}。", "格式"),                   # 单花括号：不是占位符
])
def test_bad_explanation_paragraphs_are_rejected(bad, why):
    _s, r = R.load_fixture("rj201-torque")
    e = R.verify_explanation({"paragraphs": [bad, GOOD["paragraphs"][0]], "suggestions": []}, r)
    assert len(e["paragraphs"]) == 1 and e["rejected"] and why in e["rejected"][0]["reason"], e["rejected"]


def test_demonstrative_yi_is_not_a_quantity():
    """“这一点”是“这个地方”，不是数量（录制 49118220399 被误拒）；“大一点”这类比较仍然拒"""
    _s, r = R.load_fixture("rj201-torque")
    e = R.verify_explanation({"paragraphs": ["这一点的应力不能当设计依据。"], "suggestions": []}, r)
    assert not e["rejected"], e["rejected"]
    e = R.verify_explanation({"paragraphs": ["网格再加密一点会更好。"], "suggestions": []}, r)
    assert e["rejected"] and "汉字" in e["rejected"][0]["reason"]


def test_no_judgement_phrase_allowed():
    _s, r = R.load_fixture("rj201-torque")
    e = R.verify_explanation({"paragraphs": ["本说明不作合格判定，是否合格由审核人按清单判断。"], "suggestions": []}, r)
    assert not e["rejected"]


def test_request_lists_facts_with_placeholders():
    _s, r = R.load_fixture("ls101-shaft-modal")
    req = R.build_request(r)
    assert "{{m1.f1_hz}}" in req["user"] and "{{s1.vm_max_mpa}}" in req["user"] and "安全系数：不给" in req["user"]
    assert req == R.build_request(r)


@pytest.mark.parametrize("lang", ["zh", "en"])
@pytest.mark.parametrize("provider", ["claude", "deepseek"])
def test_recorded_explanations_pass(provider, lang):
    """Claude、DeepSeek 的解释各按自己的录制回放，同一套核对（ADR-0096 第 2 步）；英文报告的解释用英文写（第 3 步）"""
    from assist.fea_draft import provider_model
    from ingest.llm_extract import RecordedClient, RecordingMissing

    model = provider_model(provider)
    try:
        res = R.evaluate(RecordedClient(R.RECORDINGS_DIR), model=model, lang=lang)
    except RecordingMissing:
        pytest.skip(f"还没有 {provider}（{lang}）的录制：用 .github/workflows/fea-draft-eval.yml 在云端录制")
    assert res["passed"], json.dumps(res, ensure_ascii=False, indent=1)


# ---------------------------------------------------------------- 复现、PDF、命令行


def test_same_study_reruns_to_same_fingerprint(tmp_path):
    """同一算例文件重算，结果指纹相同（可复现）"""
    from tests.test_fea_bench import _need_fea, _write

    _need_fea()
    from analysis.fea import run_study

    step = _write(tmp_path / "bar.step", lambda o: o.addBox(0, 0, 0, 100, 10, 10))
    study = {"format": "fea-study/1", "name": "bar", "bodies": [{"id": "b1", "step_path": step, "material": "45-QT"}],
             "supports": [{"type": "fixed", "body": "b1", "faces": [1]}],
             "loads": [{"type": "force", "body": "b1", "faces": [2], "vector_n": [0, 0, -100]}],
             "steps": [{"id": "s1", "type": "static"}], "mesh": {"size_mm": 5}, "checks": {"convergence": False}}
    a, b = run_study(study), run_study(study)
    assert a["status"] == b["status"] == "ok"
    assert R.fingerprint(a["data"]) == R.fingerprint(b["data"])


def test_pdf_via_libreoffice(tmp_path):
    import shutil

    if not (shutil.which("soffice") or shutil.which("libreoffice")):
        pytest.skip("本机没有 LibreOffice")
    _s, _r, got = _build("rj201-torque", tmp_path)
    pdf = R.to_pdf(Path(got["docx"]))
    assert pdf and pdf.stat().st_size > 10_000 and pdf.read_bytes()[:4] == b"%PDF"


def test_cli_report_with_existing_result(tmp_path, monkeypatch, capsys):
    import gzip
    import shutil

    name = "rj201-torque"
    shutil.copy(R.FIXTURES / f"{name}.study.json", tmp_path / "s.json")
    with gzip.open(R.FIXTURES / f"{name}.result.json.gz", "rb") as f:
        (tmp_path / "r.json").write_bytes(f.read())
    monkeypatch.chdir(ROOT)
    from assist.fea import main

    assert main(["report", str(tmp_path / "s.json"), "--result", str(tmp_path / "r.json"), "-o", str(tmp_path / "rep.docx"),
                 "--number", "QR-1", "--revision", "A", "--no-pdf"]) == 0
    assert (tmp_path / "rep.docx").is_file() and (tmp_path / "rep.ledger.json").is_file()
    assert "报告" in capsys.readouterr().out


def test_mcp_tools(tmp_path):
    """MCP：fea_draft 先给特征清单与规则、再核对调用方 AI 的提议；fea_report 出报告，不带解释时返回事实清单与规则"""
    from tests.test_fea_bench import _need_fea

    _need_fea()
    from mcp_server import tools

    stmt = "肩关节空心轴 RJ-201，45 钢调质。Ø70 法兰那一端的端面固定，在 Ø42.75 花键段上加峰值扭矩 92.5 N·m。"
    step = str(ROOT / "examples/apps/out/cobot_joint/RJ-201.step")
    a = tools.fea_draft(stmt, [step])
    assert "F6" in a["context"] and "proposal_schema" in a
    prop = {"bodies": [{"part": 1, "material": "45-QT", "material_quote": "45 钢调质"}],
            "items": [{"type": "fixed", "part": 1, "features": ["F6"], "quote": "Ø70 法兰那一端的端面固定"},
                      {"type": "torque", "part": 1, "features": ["F4"], "quote": "峰值扭矩 92.5 N·m",
                       "magnitude": {"value": 92.5, "unit": "N·m", "quote": "峰值扭矩 92.5 N·m"}}], "questions": []}
    b = tools.fea_draft(stmt, [step], prop)
    assert b["study"]["provenance"]["drafted_by"] == "ai" and not b["rejected"] and not b["errors"]
    with pytest.raises(tools.ToolInputError):
        tools.fea_draft(stmt, [str(tmp_path / "none.step")])
    s, r = R.load_fixture("rj201-torque")
    s["bodies"][0]["step_path"] = step
    r["setup"]["bodies"][0]["step_path"] = step
    out = tools.fea_report(s, str(tmp_path / "rep.docx"), result=r, number="QR-2")
    assert out["status"] == "ok" and Path(out["docx"]).is_file() and "{{s1.vm_max_mpa}}" in out["explain_request"]["facts"]
    out = tools.fea_report(s, str(tmp_path / "rep.docx"), result=r, explanation={"paragraphs": ["结构合格。"], "suggestions": []})
    assert out["explanation_rejected"] and "合格判定" in out["explanation_rejected"][0]["reason"]


@pytest.mark.parametrize("text,ok", [
    ("反力平衡核查通过，外载与支承反力相抵。", True),                       # 真实录制里的误判：这一项确实通过
    ("最大位移的网格收敛核查也通过，相互差别很小。", True),
    ("分析步 s1 的可信度不通过，本步结果不能视为已收敛或可信。", True),       # s1 是名字；否定句
    ("在可信度核查通过之前，不使用本次结果计算安全系数。", True),            # 条件句
    ("最大应力的网格收敛核查通过。", False),                              # 这一项其实没通过
    ("结果已收敛。", False),
    ("网格质量与最大应力均已收敛。", False),                              # 混了没通过的项
])
def test_trust_claims_are_judged_per_item(text, ok):
    _s, r = R.load_fixture("rj201-torque")
    why = R.check_text(text, R.facts(r), False, r)
    assert (why is None) == ok, why


def test_recorded_explanation_goes_into_traced_report(tmp_path):
    if not R.RECORDINGS_DIR.is_dir() or not any(R.RECORDINGS_DIR.glob("*.json")):
        pytest.skip("还没有真实 LLM 的录制")
    from analysis.common import materials
    from ingest.llm_extract import RecordedClient

    _s, r = R.load_fixture("rj201-torque")
    e = R.explain(r, RecordedClient(R.RECORDINGS_DIR))
    assert not e["simulated"] and not e["rejected"]
    s, r, got = _build("rj201-torque", tmp_path, explanation=e)
    ledger = json.loads(got["ledger"].read_text(encoding="utf-8"))
    record = json.loads(got["record"].read_text(encoding="utf-8"))
    env = {"code": R.code_version(), "gmsh": R.gmsh_version(), "solver": f"{r['solver']['name']} {r['solver']['version']}",
           "module": f"fea {r['module_version']}"}
    sources = {"study": s, "result": r, "materials": {"materials": {"45-QT": materials._table()["45-QT"]}}, "record": record,
               "files": ledger["files"], "env": env, "library": R.library_sources(s), "explain": e}
    _trace(_docx_text(got["docx"]), ledger, sources)


def test_saying_all_convergence_checks_passed_is_true_when_they_did():
    """LS-101：网格收敛两项都通过、网格质量未知——“两项网格收敛核查都通过”是实话，不退回；说“全部核查通过”仍退回"""
    _s, r = R.load_fixture("ls101-shaft-modal")
    fx = R.facts(r)
    assert R.check_text("Both mesh-convergence checks passed, but mesh quality is still unknown.", fx, False, r) is None
    assert R.check_text("两项网格收敛核查都通过，网格质量未知。", fx, False, r) is None
    assert R.check_text("All checks passed.", fx, False, r) is not None
    _s, r2 = R.load_fixture("rj201-torque")                         # 应力收敛没通过：不能这么说
    assert R.check_text("Both mesh-convergence checks passed.", R.facts(r2), False, r2) is not None


@pytest.mark.parametrize("text,ok", [
    ("反力平衡核查未通过。", False),                                     # 反方向：这一项其实通过了（《有限元》书第 49 章线索第 42 条）
    ("The reaction balance check failed.", False),
    ("最大应力的网格收敛核查没有通过。", True),                           # 这一项确实没通过，是实话
    ("若反力平衡核查没通过，就要检查约束。", True),                       # 条件句
    ("分析步 s1 的可信度不通过，本步结果不能视为已收敛或可信。", True),     # 整体确实没全过
])
def test_reverse_verdicts_are_judged_per_item(text, ok):
    """问渠 CAD 0.3.6 细则 B4：说某项“没通过”而它实际通过，也要退回"""
    _s, r = R.load_fixture("rj201-torque")
    why = R.check_text(text, R.facts(r), False, r)
    assert (why is None) == ok, why


def test_saying_checks_failed_when_all_passed_is_rejected():
    _s, r = R.load_fixture("rj201-torque")
    assert R.check_text("可信度核查没有通过。", R.facts(r), True, r) is not None
    assert R.check_text("可信度核查全部通过之前不要用这个结果。", R.facts(r), True, r) is None


class _SeqClient:
    def __init__(self, *inputs):
        self.inputs, self.requests = list(inputs), []

    def complete(self, request):
        self.requests.append(request)
        return {"id": f"seq{len(self.requests)}", "tool_input": copy.deepcopy(self.inputs[min(len(self.requests), len(self.inputs)) - 1]),
                "simulated": True}


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_rejected_paragraphs_get_one_repair(lang):
    """F9b 第九节 2：退回的段落带理由让模型改一次；改对了就收，第二次还错照旧退回、不再问第三次"""
    _s, r = R.load_fixture("rj201-torque")
    bad = {**GOOD, "paragraphs": ["最大应力约为 30 MPa。"] + GOOD["paragraphs"]}
    c = _SeqClient(bad, GOOD)
    e = R.explain(r, c, lang=lang)
    assert len(c.requests) == 2 and ("退回" in c.requests[1]["user"] or "rejected" in c.requests[1]["user"])
    assert e["repaired"] and e["first_rejected"] and not e["rejected"] and len(e["paragraphs"]) == 2
    c = _SeqClient(bad, bad)
    e = R.explain(r, c, lang=lang)
    assert len(c.requests) == 2 and e["rejected"] and len(e["paragraphs"]) == 2
    c = _SeqClient(GOOD)
    e = R.explain(r, c, lang=lang)
    assert len(c.requests) == 1 and not e["repaired"]


def test_explain_repair_request_does_not_depend_on_key_order():
    req = {"model": "m", "prompt_version": R.PROMPT_VERSION, "system": "s", "user": "u"}
    why = [{"part": "解释第 1 段", "reason": "r"}]
    assert R.repair_request(req, {"paragraphs": [], "suggestions": []}, why) == R.repair_request(req, {"suggestions": [], "paragraphs": []}, why)


def _with_bolts_and_sections():
    """RJ-201 的结果里加上螺栓连接与截面合力探针（细则-F11 PR ②；数是造的，只验排版与每个数追得到文件）"""
    s, r = R.load_fixture("rj201-torque")
    s, r = copy.deepcopy(s), copy.deepcopy(r)
    s["connections"] = [{"type": "bolt", "id": "m8a", "head": {"body": "b1", "faces": [3]}, "thread": {"body": "b1", "faces": [8]},
                         "nominal_diameter_mm": 8, "pitch_mm": 1.25, "material": "45-QT", "property_class": "10.9",
                         "tightening_torque_nm": 25, "torque_coefficient": 0.2},
                        {"type": "bolt", "id": "m8b", "head": {"body": "b1", "faces": [3]}, "thread": {"body": "b1", "faces": [8]},
                         "nominal_diameter_mm": 8, "stress_area_mm2": 36.6, "material": "45-QT", "preload_n": 12000}]
    s["loads"] = s["loads"] + [{"type": "face_temperature", "body": "b1", "faces": [3], "temperature_c": 90}]   # 细则-F11 PR ③
    s["reference_temperature_c"] = 20
    r["setup"] = copy.deepcopy(s)
    st = r["data"]["steps"][0]
    r["data"]["fatigue"] = {"method": "stress_life", "loading": "fully_reversed", "source": "分析步 s1", "cycles_required": 1e6,
                            "factors": {"surface_factor": 0.9, "size_factor": 0.85, "source": "用户填写"},
                            "notch_support": "没算（FKM 材料组常数没有可公开引用的来源，支持系数取 1，偏保守）",
                            "nonproportional_nodes": 0, "findley_nodes": 0, "unknown": [], "notes": [], "bodies": [],
                            "worst": {"at": [1.0, 2.0, 3.0], "life_cycles": 4.6e7, "damage": 0.0217, "sigma_a_eq_mpa": 191.0},
                            "verdict": "pass", "text": "最危险点寿命 4.6e+07 次，要求 1e+06 次（损伤 0.0217）"}
    st["temperatures"] = [{"id": "b1", "source": "faces", "t_min_c": 20.0, "t_max_c": 90.0, "table": True, "safety_factor": 3.21,
                           "strength_mpa": 355.0, "at_temperature_c": 87.5}]
    st["bolts"] = [{"id": "m8a", "kind": "connector", "preload_n": 15625.0, "force_n": 16044.2, "increment_n": 419.2,
                    "residual_clamp_n": 11044.2,
                    "loosening": {"verdict": "pass", "text": "螺栓 m8a：剩余夹紧力 1.104e+04 N，为预紧力的 71%"},
                    "strength": {"axial_stress_mpa": 438.3, "torsion_stress_mpa": 400.1, "equivalent_stress_mpa": 819.6,
                                 "utilization": 0.9875, "proof_stress_mpa": 830.0, "verdict": "pass", "text": "x"}},
                   {"id": "m8b", "kind": "connector", "preload_n": 12000.0, "force_n": 12100.0, "increment_n": 100.0,
                    "loosening": {"verdict": "unknown", "text": "x"},
                    "strength": {"axial_stress_mpa": 330.6, "utilization_axial": 0.3983, "proof_stress_mpa": 830.0,
                                 "verdict": "unknown", "text": "x"}}]
    st["probes"] = [{"id": "mid", "kind": "section", "centroid_mm": [50.0, 5.0, 5.0], "area_mm2": 100.0,
                     "force_n": [0.0, 0.0, -100.0], "moment_nmm": [0.0, 5000.0, 0.0], "nodes": 30}]
    r["data"]["geometry"] = {                              # 细则-F12 PR ②：几何体检（数是造的）
        "tolerance_mm": 0.000102, "prepared": ["零件 asm 的 STEP 有 2 块实体，按几何准备拆成 b1、b2"], "unconnected": [],
        "bodies": {"b1": {"id": "b1", "mesh_size_mm": 2.5, "counts": {"solids": 1, "narrow_faces": 2, "short_edges": 0}}},
        "between": {"candidates": [{"a": {"body": "b1", "faces": [6]}, "b": {"body": "b2", "faces": [5]}, "kind": "plane",
                                    "distance_mm": 0.0, "connected": True}],
                    "gaps": [{"a": {"body": "b1", "faces": [4]}, "b": {"body": "b2", "faces": [3]}, "kind": "cylinder",
                              "distance_mm": 0.05, "connected": False}], "overlaps": []}}
    return s, r


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_report_bolts_and_section_probes(tmp_path, lang):
    from analysis.common import materials

    s, r = _with_bolts_and_sections()
    sp = tmp_path / "f11.study.json"
    sp.write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")
    got = R.build(s, r, tmp_path / "f11.docx", base_dir=ROOT, study_path=sp, number="QR-FEA-0001",
                  today=date(2026, 12, 19), lang=lang)
    t = _docx_text(got["docx"])
    if lang == "zh":
        assert "螺栓连接（d = 8 mm，10.9 级，拧紧力矩 25 N·m，扭矩系数 K = 0.2）" in t
        assert "疲劳" in t and "正负交替（对称循环）" in t and "4.6e+7" in t
        assert "按面温度插值" in t and "3.21（87.5 ℃ 处，355 MPa）" in t and "无应力（参考）温度 20 ℃" in t
        assert "1.604e+4" in t and "1.104e+4" in t and "—（绑定）" in t and "截面合力探针" in t and "(0, 5000, 0)" in t
        assert "布尔容差" in t and "贴合（平面）" in t and "缝隙" in t and "没连" in t and "按几何准备拆成" in t
    else:
        assert "bolt" in t.lower() and "section force probe" in t.lower()
    ledger = json.loads(got["ledger"].read_text(encoding="utf-8"))
    record = json.loads(got["record"].read_text(encoding="utf-8"))
    mats = {b["material"]: materials._table()[b["material"]] for b in s["bodies"] if b.get("material")}
    env = {"code": R.code_version(), "gmsh": R.gmsh_version(), "solver": f"{r['solver']['name']} {r['solver']['version']}",
           "module": f"fea {r['module_version']}"}
    sources = {"study": s, "result": r, "materials": {"materials": mats}, "record": record, "files": ledger["files"],
               "env": env, "library": R.library_sources(s), "explain": {}}
    _trace(t, ledger, sources)
    if lang == "en":
        allowed = json.dumps(s, ensure_ascii=False) + json.dumps([m.get("sources") for m in mats.values()], ensure_ascii=False)
        stray = sorted({x for x in re.findall(r"[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]+", t) if x not in allowed})
        assert not stray, f"英文报告里有没翻的程序文字：{stray[:10]}"

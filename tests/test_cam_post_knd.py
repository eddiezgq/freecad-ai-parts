"""问渠CAM E3 凯恩帝 Fi 系列后处理（ADR-0106 E3，ADR-0124、0125）：按凯恩帝官网《凯恩帝Fi系列车床标准编程手册》《铣床标准编程手册》V5.1 写。
车床按 G 代码体系 A（参数 GSP = 0，FANUC 写法）；不写小数点的数值随参数 PODI 变，凡能带小数点的地址都带小数点；
复合螺纹循环 G76 的 P、Q 随 PQDOT、PODI、POD 变，复合循环不用；车铣没核对、不出；加工中心攻丝按与参数无关的写法出（ADR-0143 补充：
G95 下标准攻丝、刚性攻丝、GTF = 1 三种情况 F 都是螺距），FANUC 刚性攻丝的 M29 在凯恩帝是“冲屑关闭”、不写。"""

from __future__ import annotations

import re

import pytest

from analysis import cam
from analysis.cam import machines, postcfg, postproc, rs274
from tests import test_cam_post_q5 as Q5
from tests.verification import record_verdict

# 凯恩帝手册 8.5：可以带小数点的地址（不带小数点时单位随参数 PODI 变）
_DEC = "XYZUVWABCIJKQRFE"


def _cfg(pid):
    return postcfg.configs()[pid]


def _errs(p):
    return [c["text"] for c in p["checks"] if c["level"] == "error"]


def _body(t):
    return "\n".join(re.sub(r"\([^)]*\)", "", ln) for ln in t.splitlines())


def _no_bare_numbers(t):
    """能带小数点的地址都带了小数点（G、M、T、S、H、N、O、P 是编号或整数，不算）"""
    return re.findall(rf"\b[{_DEC}]-?\d+(?![\d.])", _body(t))


@pytest.mark.parametrize("cycles", [True, False])
def test_knd_lathe_codes_in_manual_table(cycles):
    """粗精车、切槽、车螺纹：能出、回读一致；每个 G、M 代码都在凯恩帝手册的 G 代码体系 A 与 M 代码表里；复合循环不写；数值都带小数点"""
    codes = _cfg("knd-fi-lathe")["dialect"]["codes"]
    progs = cam.run({**Q5.TURN, "cycles": cycles, "post": "knd-fi-lathe"})["data"]["programs"]
    for p in progs:
        assert p["release"] is not None, _errs(p)
        t = p["release"]["text"]
        body = _body(t)
        gs = {postcfg._code_norm(g) for g in re.findall(r"\bG(\d+(?:\.\d)?)", body)}
        ms = {postcfg._code_norm(m) for m in re.findall(r"\bM(\d+)", body)}
        assert gs <= {postcfg._code_norm(g) for g in codes["g"]}
        assert ms <= {postcfg._code_norm(m) for m in codes["m"]}
        assert not re.search(r"\bG7[0-6]\b", body) and "T0101" in t and "G50 S" in t
        assert not _no_bare_numbers(t), _no_bare_numbers(t)
    record_verdict(("凯恩帝车床：代码都在凯恩帝手册的 G 代码体系 A 里，复合循环不用，数值都带小数点，回读一致",
                    "KND lathe: every code is in G code system A of the KND manual, no multiple repetitive cycles, every value has a decimal point, read-back matches"),
                   "pass", "pass")


@pytest.mark.skipif(rs274.find() is None, reason="没有 rs274")
def test_knd_lathe_matches_rs274():
    for p in cam.run({**Q5.TURN, "cycles": False, "post": "knd-fi-lathe"})["data"]["programs"]:
        text = postproc.to_fanuc(p["release"]["text"], "knd-fi-lathe", True)
        res = rs274.compare(text, True, machines.get("EX-LATHE"), own_text=p["gcode"])
        assert res["ok"], res


def test_knd_mill_slot_drill_and_tap_release():
    """加工中心：开槽、钻孔能出（T1 M06、G43 Z H01 同手册例子），数值都带小数点；攻丝按与参数无关的写法出（ADR-0143 补充）——
    手册 14.1.7 标准攻丝 F 是进给速度、14.2.2 刚性攻丝 F 是导程、GTF（P3400.7）= 1 时 F 又是进给速度，三种情况在 G95（5.2.2 每转进给）下都等于螺距：
    每个孔 G95 → G98 G84 X Y Z R F螺距（带小数点）S转速 → G80 → G94；不写 M29（凯恩帝的 M29 是冲屑关闭）；回读与仿真一致；代码都在手册代码表里"""
    codes = _cfg("knd-fi-mill")["dialect"]["codes"]
    prog = Q5._mill_prog()
    prog["ops"] = prog["ops"][:2]
    r = cam.run({"mode": "program", "machine": "EX-VMC", "program": prog, "stock": {"box": [0, 0, 100, 60], "height": 40},
                 "machine_sim": Q5.MSIM_MILL, "post": "knd-fi-mill"})
    p = r["data"]["programs"][0]
    assert p["release"] is not None, _errs(p)
    t = p["release"]["text"]
    body = _body(t)
    assert "T1 M06" in t and "G43 Z5.0 H01" in t and "M08" in t and not re.search(r"\bM29\b", body)
    assert {postcfg._code_norm(m) for m in re.findall(r"\bM(\d+)", body)} <= {postcfg._code_norm(m) for m in codes["m"]}
    assert not _no_bare_numbers(t), _no_bare_numbers(t)
    p2 = Q5._mill("knd-fi-mill")
    assert p2["release"] is not None, _errs(p2)
    t2 = p2["release"]["text"]
    lines = t2.splitlines()
    taps = [k for k, ln in enumerate(lines) if "G84" in ln]
    assert len(taps) == 2
    for k in taps:
        assert lines[k - 1] == "G95" and lines[k + 1] == "G80" and lines[k + 2] == "G94", lines[k - 1:k + 3]
        assert re.fullmatch(r"G98 G84 X-?\d+\.\d* Y-?\d+\.\d* Z-15\.0 R3\.0 F1\.5 S400", lines[k]), lines[k]
    body2 = _body(t2)
    assert not re.search(r"\bM29\b", body2) and not _no_bare_numbers(t2), _no_bare_numbers(t2)
    assert {postcfg._code_norm(g) for g in re.findall(r"\bG(\d+(?:\.\d)?)", body2)} <= {postcfg._code_norm(g) for g in codes["g"]}
    assert {postcfg._code_norm(m) for m in re.findall(r"\bM(\d+)", body2)} <= {postcfg._code_norm(m) for m in codes["m"]}
    back = postproc.to_fanuc(t2, "knd-fi-mill", False)
    assert back.count("M29 S400") == 2 and back.count("G98 G84") == 2 and "F600" in back and "G95" not in back
    record_verdict(("凯恩帝加工中心：开槽、钻孔、攻丝都能出；攻丝按与参数无关的写法（G95 下 F 写螺距，标准、刚性、GTF = 1 都对），回读一致",
                    "KND machining center: slot, drill and tap programs output; tapping uses the parameter-independent form (G95, F = pitch, valid for standard, rigid and GTF = 1), read-back matches"),
                   "pass", "pass")


def test_knd_configs_cite_manual():
    for pid, doc in (("knd-fi-lathe", "车床标准编程手册"), ("knd-fi-mill", "铣床标准编程手册")):
        c = _cfg(pid)
        assert doc in c["source"] and "V5.1" in c["source"] and c.get("verified") is not True
        assert all("yangbentong.com" in s["url"] and "knd" in s["version"] for s in c["dialect"]["sources"])
    lg = _cfg("knd-fi-lathe")["dialect"]["codes"]["g"]
    assert not {"84", "84.5", "93", "12.1", "112", "07.1", "107"} & set(lg)
    m = _cfg("knd-fi-mill")["dialect"]
    assert "84" in m["codes"]["g"] and "93" not in m["codes"]["g"]
    assert "74" in m["codes"]["g"]                 # 左旋刚性攻丝 G74（14.2.2，格式同 G84；ADR-0294 起收，原来“不用”）
    assert any(s["item"] == "codes" and "G74 收" in s["section"] for s in m["sources"])
    assert m["tap"] == ["G95", "G98 G84 X{x} Y{y} Z{z} R{r} F{p} S{s}", "G80", "G94"]
    assert any(s["item"] == "tap" and "14.2.2" in s["section"] and "5.2.2" in s["section"] for s in m["sources"])

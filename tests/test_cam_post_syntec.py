"""新代（Syntec）后处理（ADR-0213）：按新代《Mill Machine Program Manual》V8.20、《Instruction Guide of Lathe Programming》V7.13 写
（代理商网站上的原厂英文版，SHA-256 登记）。与 FANUC 的差别是几个 G 代码换号（dialect.g_rename）：铣床公制 G71；
B 型车床 G95 / G94 / G33、限速 G92 S。换号后代码都在手册表里，回读换回 FANUC 写法逐行一致。"""

from __future__ import annotations

import re

import pytest

from analysis import cam
from analysis.cam import machines, postcfg, postproc, progdiff, rs274
from tests import test_cam_post_q5 as Q5
from tests import test_cam_tilt_c2 as TC
from tests.verification import record_verdict


def _body(t):
    return "\n".join(re.sub(r"\([^)]*\)", "", ln) for ln in t.splitlines())


def _codes_ok(t, cid):
    codes = postcfg.configs()[cid]["dialect"]["codes"]
    body = _body(t)
    gs = {postcfg._code_norm(g) for g in re.findall(r"\bG(\d+(?:\.\d)?)", body)}
    ms = {postcfg._code_norm(m) for m in re.findall(r"\bM(\d+)", body)}
    return gs <= {postcfg._code_norm(g) for g in codes["g"]} and ms <= {postcfg._code_norm(m) for m in codes["m"]}


def test_rename_g_words_only():
    """整码改名只换括号外独立的 G 字（G21 → G71；G210、G21.1、注释里的 G21 不动）；程序里已有换成的号 → 报错"""
    assert postcfg.rename_g(["G21 G17 (G21)", "N10 G210 G21.1 X1."], {"21": "71"}) == ["G71 G17 (G21)", "N10 G210 G21.1 X1."]
    assert postcfg.rename_g(["G01 X1. F0.2", "G99"], {"99": "95", "32": "33"}) == ["G01 X1. F0.2", "G95"]
    with pytest.raises(postcfg.PostConfigError, match="G71"):
        postcfg.rename_g(["G71 P1 Q2", "G21"], {"21": "71"})


@pytest.mark.parametrize("table", [{"21": "71", "20": "71"}, {"21": "71", "71": "21"}])
def test_rename_must_be_one_to_one(table):
    cfg = {k: v for k, v in postcfg.configs()["syntec-mill"].items() if not k.startswith("_")}
    cfg["dialect"] = {**cfg["dialect"], "g_rename": table}
    with pytest.raises(postcfg.PostConfigError, match="一一对应"):
        postcfg.check(cfg)


def test_syntec_mill_slot_drill_and_tap_release():
    """开槽、钻孔、攻丝能出：程序头公制 G71（没有 G21）；T1 M06、G43 Z H01；每个攻丝孔 G95 / G98 G84 … F螺距 S转速 / G80 / G94，没有 M29；
    代码都在手册 1.1、第 2 章表里；回读换回 FANUC（G21、M29 S、F = 螺距 × 转速）"""
    p = Q5._mill("syntec-mill")
    assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
    t = p["release"]["text"]
    body = _body(t)
    assert "G71 G17 G40 G49 G80 G90 G94" in t and not re.search(r"\bG21\b", body)
    assert "T1 M06" in t and "G43 Z5.0 H01 M08" in t and "M30" in t
    lines = t.splitlines()
    taps = [k for k, ln in enumerate(lines) if "G84" in ln]
    assert len(taps) == 2
    for k in taps:
        assert lines[k - 1] == "G95" and lines[k + 1] == "G80" and lines[k + 2] == "G94", lines[k - 1:k + 3]
        assert re.fullmatch(r"G98 G84 X-?\d+\.\d* Y-?\d+\.\d* Z-15\.0 R3\.0 F1\.5 S400", lines[k]), lines[k]
    assert not re.search(r"\bM29\b", body) and _codes_ok(t, "syntec-mill")
    back = postproc.to_fanuc(t, "syntec-mill", False)
    assert "G21 G17 G40 G49 G80 G90 G94" in back and "G71" not in _body(back)
    assert back.count("M29 S400") == 2 and back.count("G98 G84") == 2 and "F600" in back
    record_verdict(("新代加工中心：开槽、钻孔、攻丝能出；公制 G71，攻丝 G95 下 F 写螺距；代码都在手册表里，回读一致",
                    ("Syntec machining center: slot, drill and tap programs output; metric G71, tapping F = pitch under G95; "
                     "every code is in the manual table; read-back matches")),
                   "pass", "pass")


def test_syntec_tilted_plane_refused():
    """倾斜面：G68.2 不在新代铣床代码表里 → 不出、点名 G68.2"""
    st = {"mode": "program", "machine": "EX-5AX-AC", "program": TC._side_prog(), "stock": {"box": [0, 0, 100, 60], "height": 40},
          "post": "syntec-mill", "machine_sim": {"work_offset_mm": [-50, -30, 100], "tools": {"1": {"tool": "EM10", "length_mm": 120}}}}
    p = cam.run(st)["data"]["programs"][0]
    assert p["release"] is None and any("G68.2" in c["text"] for c in p["checks"] if c["level"] == "error")


@pytest.mark.parametrize("cycles", [True, False])
def test_syntec_lathe_release(cycles):
    """B 型车床：粗精车、切槽、车螺纹能出；每转进给 G95（没有 G99）、车螺纹 G33、限速 G92 S；复合循环不用；
    代码都在 B 型列里；回读换回 FANUC A 型（G99、G32、G50 S）"""
    for p in cam.run({**Q5.TURN, "cycles": cycles, "post": "syntec-lathe"})["data"]["programs"]:
        assert p["release"] is not None, [x["text"] for x in p["checks"] if x["level"] == "error"]
        t = p["release"]["text"]
        body = _body(t)
        assert _codes_ok(t, "syntec-lathe")
        assert "G21 G18 G40 G97 G95" in t and not re.search(r"\bG(99|32|50)\b", body)
        assert not re.search(r"\bG7[0-6]\b", body) and "T0101" in t and "G92 S" in t
        back = _body(postproc.to_fanuc(t, "syntec-lathe", True))
        assert "G99" in back and "G50 S" in back and not re.search(r"\bG(95|33|92)\b", back)
        if re.search(r"\bG33\b", body):
            assert re.search(r"\bG32\b", back)
    record_verdict(("新代车床（B 型）：粗精车、切槽、车螺纹能出，G95 / G33 / G92 S 按说明书，代码都在 B 型表里，回读一致",
                    ("Syntec lathe (type B): turning, grooving and threading programs output with G95 / G33 / G92 S per the manual; "
                     "every code is in the type-B table; read-back matches")),
                   "pass", "pass")


def test_syntec_configs_cite_manuals():
    m, lt = postcfg.configs()["syntec-mill"], postcfg.configs()["syntec-lathe"]
    assert "V8.20" in m["source"] and "非官网" in m["source"] and m.get("verified") is not True and m["kinds"] == ["mill"]
    assert "V7.13" in lt["source"] and "B 型" in lt["source"] and lt.get("verified") is not True and lt["kinds"] == ["lathe"]
    md, ld = m["dialect"], lt["dialect"]
    assert md["g_rename"] == {"21": "71"} and "21" not in md["codes"]["g"] and "71" in md["codes"]["g"]
    assert {s["item"] for s in md["sources"]} == {"codes", "g_rename", "tap"}
    assert all("9d31d160000de6cc2a6b21f5cd52958c045b4595216bcf99cd047bc6e55bb457" in s["version"] for s in md["sources"])
    assert not {"68.2", "43.4"} & set(md["codes"]["g"]) and "29" not in md["codes"]["m"]
    assert md["tap"] == ["G95", "G98 G84 X{x} Y{y} Z{z} R{r} F{p} S{s}", "G80", "G94"]
    assert ld["g_rename"] == {"99": "95", "98": "94", "32": "33"} and ld["spindle_limit"] == "G92 S{s}" and ld["turn_cycles"] == "none"
    assert {s["item"] for s in ld["sources"]} == {"codes", "g_rename", "spindle_limit", "turn_cycles"}
    assert all("cb1cc6036bbb7aba45c13aad816cf5f235049c628a46915228b4ba1c9e8e212f" in s["version"] for s in ld["sources"])
    assert not {"32", "50"} & set(ld["codes"]["g"]) and {"33", "92", "95", "96", "97"} <= set(ld["codes"]["g"])


@pytest.mark.skipif(rs274.find() is None, reason="没有 rs274")
def test_syntec_lathe_matches_rs274():
    for p in cam.run({**Q5.TURN, "cycles": False, "post": "syntec-lathe"})["data"]["programs"]:
        text = postproc.to_fanuc(p["release"]["text"], "syntec-lathe", True)
        res = rs274.compare(text, True, machines.get("EX-LATHE"), own_text=p["gcode"])
        assert res["ok"], res


def test_syntec_mill_program_compare_detects_syntec():
    """程序比对：新代加工中心程序第一行 G71 G17 但有 G43，认成新代（不是 NUM），换回 FANUC 写法后能回读"""
    t = Q5._mill("syntec-mill")["release"]["text"]
    assert progdiff.detect(t) == "syntec-mill"
    assert "G21 G17" in postproc.to_fanuc(t, progdiff.detect(t), False)

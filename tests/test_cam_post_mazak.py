"""马扎克加工中心 EIA/ISO 后处理（ADR-0211）：按马扎克《MAZATROL MATRIX Programming EIA/ISO》H740PB0030E 的 M 系列写
（非官网下载的原厂说明书，SHA-256 登记）；SmoothEz / SmoothG 沿用同一套 G 代码。攻丝在 G95 下 G84 F 写螺距（同步、非同步都对）；
五轴联动、倾斜面的写法没核对，代码表挡住不出。"""

from __future__ import annotations

import re

import pytest

from analysis import cam
from analysis.cam import machines, postcfg, postproc, rs274
from tests import test_cam_post_q5 as Q5
from tests import test_cam_tilt_c2 as TC
from tests.verification import record_verdict

_DEC = "XYZUVWABCIJKQRFE"   # 手册 5-3：能带小数点的地址（不带时单位随参数 F91 bit 5 变）


def _cfg():
    return postcfg.configs()["mazak-smooth-mill"]


def _body(t):
    return "\n".join(re.sub(r"\([^)]*\)", "", ln) for ln in t.splitlines())


def _codes_ok(t):
    codes = _cfg()["dialect"]["codes"]
    body = _body(t)
    gs = {postcfg._code_norm(g) for g in re.findall(r"\bG(\d+(?:\.\d)?)", body)}
    ms = {postcfg._code_norm(m) for m in re.findall(r"\bM(\d+)", body)}
    return gs <= {postcfg._code_norm(g) for g in codes["g"]} and ms <= {postcfg._code_norm(m) for m in codes["m"]}


def test_mazak_mill_slot_drill_and_tap_release():
    """开槽、钻孔、攻丝能出：T1 M06、G43 Z H01、M08 / M09；每个攻丝孔 G95 → G98 G84 X Y Z R F螺距 S转速 → G80 → G94，没有 M29；
    代码都在手册 M 系列表里；能带小数点的数都带小数点；回读换回 FANUC 三行（F = 螺距 × 转速）"""
    p = Q5._mill("mazak-smooth-mill")
    assert p["release"] is not None, [c["text"] for c in p["checks"] if c["level"] == "error"]
    t = p["release"]["text"]
    assert "T1 M06" in t and "G43 Z5.0 H01 M08" in t and "M09" in t and "M30" in t
    lines = t.splitlines()
    taps = [k for k, ln in enumerate(lines) if "G84" in ln]
    assert len(taps) == 2
    for k in taps:
        assert lines[k - 1] == "G95" and lines[k + 1] == "G80" and lines[k + 2] == "G94", lines[k - 1:k + 3]
        assert re.fullmatch(r"G98 G84 X-?\d+\.\d* Y-?\d+\.\d* Z-15\.0 R3\.0 F1\.5 S400", lines[k]), lines[k]
    body = _body(t)
    assert not re.search(r"\bM29\b", body) and _codes_ok(t)
    assert not re.findall(rf"\b[{_DEC}]-?\d+(?![\d.])", body)
    back = postproc.to_fanuc(t, "mazak-smooth-mill", False)
    assert back.count("M29 S400") == 2 and back.count("G98 G84") == 2 and "F600" in back and "G95" not in back
    record_verdict(("马扎克加工中心（EIA/ISO）：开槽、钻孔、攻丝能出；攻丝 G95 下 F 写螺距，与参数 F94、同步攻丝选购件无关；代码都在手册表里，回读一致",
                    ("Mazak machining center (EIA/ISO): slot, drill and tap programs output; tapping uses F = pitch under G95, independent of parameter F94 "
                     "and the synchronous-tap option; every code is in the manual table; read-back matches")),
                   "pass", "pass")


def test_mazak_tilted_plane_refused():
    """倾斜面：FANUC 写法 G68.2 不在马扎克 M 系列代码表里（马扎克是 G68 三维坐标变换，写法不同、没核对）→ 不出、点名 G68.2"""
    st = {"mode": "program", "machine": "EX-5AX-AC", "program": TC._side_prog(), "stock": {"box": [0, 0, 100, 60], "height": 40},
          "post": "mazak-smooth-mill", "machine_sim": {"work_offset_mm": [-50, -30, 100], "tools": {"1": {"tool": "EM10", "length_mm": 120}}}}
    p = cam.run(st)["data"]["programs"][0]
    assert p["release"] is None and any("G68.2" in c["text"] for c in p["checks"] if c["level"] == "error")


def test_mazak_config_cites_manual():
    c = _cfg()
    assert "H740PB0030E" in c["source"] and "非官网" in c["source"] and c.get("verified") is not True and c["kinds"] == ["mill"]
    d = c["dialect"]
    assert {s["item"] for s in d["sources"]} == {"codes", "tap"}
    assert all("H740PB0030E" in s["doc"] and "b102e4b1209fd1c6675d73d99852b22ed1e60f8e0d9318403a9953b71ced68a5" in s["version"] for s in d["sources"])
    assert not {"43.4", "43.5", "68", "68.2", "12.1", "07.1"} & set(d["codes"]["g"])
    assert {"84", "94", "95"} <= set(d["codes"]["g"]) and "29" not in d["codes"]["m"]
    assert d["tap"] == ["G95", "G98 G84 X{x} Y{y} Z{z} R{r} F{p} S{s}", "G80", "G94"]


@pytest.mark.parametrize("cycles", [True, False])
def test_mazak_lathe_release(cycles):
    """车床（T 系列）：粗精车、切槽、车螺纹能出、回读一致；复合循环不用（马扎克单段写法地址不同、没核对），车螺纹 G32；
    T0101（4 位，参数 F162 bit 4 = 0 为前提）、G50 S 限速；代码都在手册 T 系列表里，能带小数点的都带"""
    c = postcfg.configs()["mazak-smooth-lathe"]
    codes = c["dialect"]["codes"]
    for p in cam.run({**Q5.TURN, "cycles": cycles, "post": "mazak-smooth-lathe"})["data"]["programs"]:
        assert p["release"] is not None, [x["text"] for x in p["checks"] if x["level"] == "error"]
        t = p["release"]["text"]
        body = _body(t)
        gs = {postcfg._code_norm(g) for g in re.findall(r"\bG(\d+(?:\.\d)?)", body)}
        ms = {postcfg._code_norm(m) for m in re.findall(r"\bM(\d+)", body)}
        assert gs <= {postcfg._code_norm(g) for g in codes["g"]} and ms <= {postcfg._code_norm(m) for m in codes["m"]}
        assert not re.search(r"\bG7[0-6]\b", body) and "T0101" in t and "G50 S" in t
        assert not re.findall(rf"\b[{_DEC}]-?\d+(?![\d.])", body)
    record_verdict(("马扎克车床（EIA/ISO）：粗精车、切槽、车螺纹能出，复合循环不用，代码都在手册 T 系列表里，回读一致",
                    "Mazak lathe (EIA/ISO): turning, grooving and threading programs output without multiple repetitive cycles; every code is in the T-series table; read-back matches"),
                   "pass", "pass")


def test_mazak_lathe_config_cites_manual():
    c = postcfg.configs()["mazak-smooth-lathe"]
    assert "H740PB0030E" in c["source"] and "F162" in c["source"] and c["kinds"] == ["lathe"] and c.get("verified") is not True
    d = c["dialect"]
    assert d["turn_cycles"] == "none" and {s["item"] for s in d["sources"]} == {"codes", "turn_cycles"}
    assert not {"12.1", "13.1", "07.1", "43.4", "68.5"} & set(d["codes"]["g"]) and {"32", "50", "96", "99"} <= set(d["codes"]["g"])


@pytest.mark.skipif(rs274.find() is None, reason="没有 rs274")
def test_mazak_lathe_matches_rs274():
    for p in cam.run({**Q5.TURN, "cycles": False, "post": "mazak-smooth-lathe"})["data"]["programs"]:
        text = postproc.to_fanuc(p["release"]["text"], "mazak-smooth-lathe", True)
        res = rs274.compare(text, True, machines.get("EX-LATHE"), own_text=p["gcode"])
        assert res["ok"], res

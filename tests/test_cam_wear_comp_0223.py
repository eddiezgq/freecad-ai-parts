"""外轮廓的磨损模式刀补（ADR-0223）：刀心路径不变，切入段 G41 D、切出段 G40，机床 D 号只放磨损；
仿真按磨损为 0 走，开关补偿按规则核对；第一批 8 家出程序、回读一致；西门子、海德汉、NUM、发格按各家手册写（ADR-0224）。"""

from __future__ import annotations

import re

import pytest

from analysis import cam
from analysis.cam import machines, postproc, posttrial, rs274, sim
from freecad_addon.core.cam_input import parse_features
from tests.verification import record_verdict

FIRST = ["fanuc", "hnc", "haas-mill", "knd-fi-mill", "mazak-smooth-mill", "mitsubishi-m800-mill", "syntec-mill", "okuma-osp-mill"]
LATER = ["siemens", "heidenhain", "num-flexium", "fagor-8065"]


def _run(post=None, comp=None):
    f = {"type": "contour", "rect": [0, 0, 100, 60], "corner_r": 5, "depth": 10, **({"comp": comp} if comp else {})}
    job = {"mode": "mill", "machine": "EX-VMC", "stock": {"box": [-5, -5, 105, 65], "height": 40},
           "machine_sim": posttrial.MSIM_MILL, "features": [f], **({"post": post} if post else {})}
    r = cam.run(job)
    assert r["status"] == "ok", r["messages"]
    return r["data"]["programs"][0]


def _no_comp(text):
    """去掉 G41 D / G40 字与磨损模式程序头那一行"""
    out = []
    for ln in text.splitlines():
        if "磨损模式刀补" in ln or "WEAR COMP" in ln:
            continue
        if ln.startswith("G21 "):
            out.append(ln)
            continue
        out.append(re.sub(r"\s*\bG4[012]\b( D\d+)?", "", ln).strip())
    return out


def test_default_contour_unchanged():
    """不写 comp 与写 computer 一样，程序里没有 G41 / G42"""
    a, b = _run(), _run(comp="computer")
    assert a["gcode"] == b["gcode"]
    assert not re.search(r"\bG4[12]\b", a["gcode"])


def test_wear_mode_writes_g41_g40_on_lead_moves():
    """磨损模式：切入段 G41 D01、切出段 G40，每层一次；其余与电脑补偿的程序逐行相同；没有未知项说 G41，有 D 号提醒"""
    w, c = _run(comp="wear"), _run()
    g = w["gcode"]
    on = re.findall(r"^G41 D01 Y-5\.0", g, re.MULTILINE)
    off = re.findall(r"^G40 Y-15\.0$", g, re.MULTILINE)
    assert len(on) == len(off) == 2                        # 深 10、切深 5：两层
    assert _no_comp(g) == _no_comp(c["gcode"])
    assert not [x for x in w["checks"] if x["level"] in ("unknown", "error") and "G41" in x["text"]]
    assert any(x["level"] == "warn" and "几何半径填 0" in x["text"] for x in w["checks"])
    assert w["sim"]["over_cells"] == c["sim"]["over_cells"] == 0
    record_verdict(("磨损模式刀补：切入段 G41 D01、切出段 G40，刀心路径与电脑补偿相同",
                    "Wear-mode compensation: G41 D01 on the lead-in, G40 on the lead-out; tool-centre path identical to computer compensation"),
                   "pass", "pass")


@pytest.mark.parametrize("post", FIRST)
def test_wear_mode_release_first_batch(post):
    """第一批 8 家：出程序、程序头写 D 号只放磨损、回读与仿真刀路一致（含补偿开关在同一段）"""
    p = _run(post, "wear")
    assert p["release"] is not None, [x["text"] for x in p["checks"] if x["level"] == "error"]
    t = p["release"]["text"]
    assert re.search(r"^G41 D01 ", t, re.MULTILINE) and re.search(r"^G40 Y", t, re.MULTILINE)
    assert "WEAR COMP - D WEAR ONLY, GEOMETRY RADIUS 0 D01" in t
    back = postproc.to_fanuc(t, post, False)
    rc = [(m["rc"], m["rcd"]) for m in sim.parse(back, machines.get("EX-VMC"), wear_comp=True)["moves"] if m.get("rc")]
    assert rc and set(rc) == {(41, 1)}
    record_verdict((f"磨损模式刀补（{post}）：出程序、回读一致", f"Wear-mode compensation ({post}): released, read-back matches"), "pass", "pass")


# 西门子、海德汉、NUM、发格（ADR-0224）：开补偿那一段的写法、程序头
LATER_FORM = {"siemens": (r"^G41 Y-5\.0", "T1 D1"), "num-flexium": (r"^G41 Y-5\.0", "D01"),
              "fagor-8065": (r"^G41 Y-5\.0", "T1 D1"), "heidenhain": (r"^\d+ L Y-5\.0 RL F", "T1 R5.0")}


@pytest.mark.parametrize("post", LATER)
def test_wear_mode_release_later_batch(post):
    """西门子、NUM、发格：G41 段不写 D（D 随 T 选好）；海德汉：TOOL CALL 写 DR-5.0、轮廓段 RL、切出 R0；
    回读补回 G41 D01 / G40，与仿真刀路一致"""
    p = _run(post, "wear")
    assert p["release"] is not None, [x["text"] for x in p["checks"] if x["level"] == "error"]
    t = p["release"]["text"]
    pat, head = LATER_FORM[post]
    assert re.search(pat, t, re.MULTILINE) and head in t
    assert not re.search(r"\bG4[12] D", t)
    if post == "heidenhain":
        assert "TOOL CALL 1 Z S" in t and re.search(r"^\d+ TOOL CALL 1 Z S\d+ DR-5\.0$", t, re.MULTILINE)
        assert re.search(r"^\d+ L Y-15\.0 R0$", t, re.MULTILINE) and "DR-" in t
        assert any("TOOL CALL 写 DR" in x["text"] for x in p["checks"] if x["level"] == "warn")
    else:
        assert re.search(r"^G40 Y-15\.0$", t, re.MULTILINE)
    back = postproc.to_fanuc(t, post, False)
    rc = [(m["rc"], m["rcd"]) for m in sim.parse(back, machines.get("EX-VMC"), wear_comp=True)["moves"] if m.get("rc")]
    assert rc and set(rc) == {(41, 1)}
    record_verdict((f"磨损模式刀补（{post}）：出程序、回读一致", f"Wear-mode compensation ({post}): released, read-back matches"), "pass", "pass")


def test_heidenhain_readback_refuses_bad_comp():
    """海德汉回读：RL 前 TOOL CALL 没 DR、RL 直接换 RR、补偿中换刀、圆弧上开补偿，都回读不了"""
    from analysis.cam import klartext

    base = ["BEGIN PGM 1 MM", "TOOL CALL 1 Z S1000 DR-5.0", "L X+0.0 Y-20.0 R0 FMAX", "L Z-5.0 R0 F200.0"]
    end = ["L Y-20.0 R0", "M30", "END PGM 1 MM"]
    ok = base + ["L Y-10.0 RL", "L X+50.0 RL"] + end
    assert "G41 D01 Y-10" in klartext.to_iso("\n".join(ok))
    bad = [["BEGIN PGM 1 MM", "TOOL CALL 1 Z S1000", *base[2:], "L Y-10.0 RL", *end],
           [*base, "L Y-10.0 RL", "L X+50.0 RR", *end],
           [*base, "L Y-10.0 RL", "TOOL CALL 2 Z S1000 DR-5.0", *end],
           [*base, "CC X+0.0 Y+0.0", "C X+10.0 Y-10.0 DR- RL", *end]]
    for b in bad:
        with pytest.raises(klartext.KlartextError):
            klartext.to_iso("\n".join(b))
    record_verdict(("海德汉回读：没 DR、RL 直接换 RR、补偿中换刀、圆弧上开补偿都拒收",
                    "HEIDENHAIN read-back: no DR, RL straight to RR, tool change under comp, comp on an arc — all refused"),
                   "fail", "fail")


def test_comp_value_checked():
    with pytest.raises(Exception, match="comp 只能是"):
        _run(comp="control")


def _rules(text):
    return [w["text"] for w in sim.parse(text, machines.get("EX-VMC"), wear_comp=True)["warnings"] if w["level"] == "error"]


HEAD = "G21 G17 G40 G49 G80 G90 G94\nT1 M06\nG54\nS1000 M03\nG00 X0.0 Y-20.0\nG43 Z5.0 H01\nG01 Z-5.0 F200.0\n"


def test_comp_rules():
    """开关补偿要在 XY 直线上；补偿中只走 Z、换刀、到程序结束没关，都报错误；正常的一段没有错误"""
    ok = HEAD + "G41 D01 Y-10.0\nX50.0\nY10.0\nX0.0\nY-10.0\nG40 Y-20.0\nG00 Z50.0\nM30\n"
    assert _rules(ok) == []
    arc = HEAD + "G41 D01 G02 X10.0 Y-10.0 I5.0 J5.0\nX50.0\nG40 Y-20.0\nM30\n"
    assert any("开刀具半径补偿的那一段" in t for t in _rules(arc))
    zonly = HEAD + "G41 D01 Y-10.0\nX50.0\nZ-6.0\nX0.0\nG40 Y-20.0\nM30\n"
    assert any("只走 Z 的段" in t for t in _rules(zonly))
    tc = HEAD + "G41 D01 Y-10.0\nX50.0\nT2 M06\nX0.0\nG40 Y-20.0\nM30\n"
    assert any("就换了刀" in t for t in _rules(tc))
    open_end = HEAD + "G41 D01 Y-10.0\nX50.0\nM30\n"
    assert any("还开着" in t for t in _rules(open_end))
    nod = HEAD + "G41 Y-10.0\nX50.0\nG40 Y-20.0\nM30\n"
    assert any("没写 D 号" in t for t in _rules(nod))
    record_verdict(("磨损模式刀补：圆弧上开补偿、补偿中只走 Z、补偿中换刀、结束没关、没写 D，各报错误",
                    "Wear-mode compensation: comp start on an arc, Z-only move, tool change under comp, comp left on, missing D — each an error"),
                   "fail", "fail")


def test_foreign_program_g41_still_unknown():
    """外来程序检查（不按磨损模式读）：G41 照旧报未知"""
    ws = sim.parse(HEAD + "G41 D01 Y-10.0\nX50.0\nG40 Y-20.0\nM30\n", machines.get("EX-VMC"))["warnings"]
    assert any(w["level"] == "unknown" and "G41 刀具半径补偿" in w["text"] for w in ws)


def test_input_keyword():
    """数控编程窗口：外轮廓一行末尾写“磨损补偿”"""
    f = parse_features("外轮廓 0 0 100 60 5 10 磨损补偿\n外轮廓 0 0 100 60 5 10")
    assert f[0]["comp"] == "wear" and "comp" not in f[1]


@pytest.mark.skipif(rs274.find() is None, reason="没有 rs274")
def test_wear_mode_matches_rs274():
    """LinuxCNC rs274（刀具表 D0，相当于磨损为 0）读 FANUC 磨损模式程序，与问渠仿真逐点一致"""
    p = _run("fanuc", "wear")
    res = rs274.compare(p["release"]["text"], False, machines.get("EX-VMC"), own_text=p["gcode"])
    assert res["ok"], res

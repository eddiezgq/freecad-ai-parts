"""哈斯啄式攻丝（ADR-0296，对标清单 A8）：同一孔位连写几段 G84，中间 G99、最后 G98；回读合并成 FANUC G84 Q。"""

from __future__ import annotations

from analysis import cam
from analysis.cam import paths as P
from analysis.cam import postcfg, postproc, sim
from tests.test_cam_peck_tap_0295 import _ok, _prog, _run, _tap_feeds
from tests.test_cam_post_q5 import posts_dir  # noqa: F401  (pytest 夹具)
from tests.verification import record, record_verdict

HOLE = ["G99 G84 X20.0 Y45.0 Z-2.0 R3.0 F600.0", "Z-7.0", "Z-12.0", "G98 Z-15.0", "G80"]


def _lines(t):
    return [x.strip() for x in t.splitlines()]


def test_haas_peck_standard_case():
    """标准题：M10×1.5 盲孔 R4.5、孔底 Z−20、每次 8 → 哈斯写 Z−3.5、Z−11.5、Z−19.5、G98 Z−20（手算）；回读合并成 Q8"""
    lines = ["M29 S400", "G99 G84 X0.0 Y0.0 Z-3.5 R4.5 F600.0", "Z-11.5", "Z-19.5", "G98 Z-20.0", "G80"]
    got = postcfg._merge_haas_peck(lines)
    assert got == ["M29 S400", "G98 G84 X0.0 Y0.0 Z-20.0 R4.5 Q8.0 F600.0", "G80"], got
    record(("哈斯啄式攻丝回读每刀深度 Q（R4.5、第一刀 Z−3.5）", "Haas peck tapping read-back peck depth Q (R4.5, first cut Z−3.5)"),
           float(got[1].split(" Q")[1].split()[0]), 8.0, tol=1e-9, rel=False)
    assert P.tap_pecks(4.5, -20.0, 8.0) == [-3.5, -11.5, -19.5, -20.0]


def test_haas_peck_release_and_readback():
    """哈斯正式程序：同一孔位四段 G84（G99 … G98），不写 M29；回读合并后与整机仿真逐段一致才出；提示设定 133"""
    p = _ok(_run(_prog(), "haas-mill"))
    t = p["release"]["text"]
    ls = _lines(t)
    i = next(k for k, x in enumerate(ls) if x.endswith(HOLE[0]))
    assert [x.split(" ", 1)[-1] if x.startswith("N") else x for x in ls[i:i + 5]] == HOLE, ls[i:i + 5]
    assert "M29" not in t and " Q" not in t.split("G84", 1)[1].split("G80", 1)[0]
    warns = [c["text"] for c in p["checks"] if c["level"] == "warn"]
    assert any("设定 133" in w and "ADR-0296" in w for w in warns), warns
    back = postproc.to_fanuc(t, "haas-mill", False)
    assert "G98 G84 X20.0 Y45.0 Z-15.0 R3.0 Q5.0 F600.0" in back, back
    mach = cam.machines.get("EX-VMC")
    assert _tap_feeds(sim.parse(back, mach)["moves"])[:8] == [-2.0, 3.0, -7.0, 3.0, -12.0, 3.0, -15.0, 3.0]
    record_verdict(("哈斯啄式攻丝（连写几段 G84）", "Haas peck tapping (repeated G84 blocks)"), "pass", "pass")


def test_haas_peck_left_hand():
    t = _ok(_run(_prog(hand="L"), "haas-mill"))["release"]["text"]
    assert "G99 G74 X20.0 Y45.0 Z-2.0 R3.0 F600.0" in t and "G98 Z-15.0" in t


def test_haas_peck_literal_when_not_ours():
    """不是问渠这种写法的不合并：深度不等距、没有 G98 收尾，按字面留着（仿真照字面走，多出的快移段比对不过就不出）"""
    uneven = ["G99 G84 X0.0 Y0.0 Z-3.5 R4.5 F600.0", "Z-10.0", "G98 Z-20.0", "G80"]
    assert postcfg._merge_haas_peck(uneven) == uneven
    open_end = ["G99 G84 X0.0 Y0.0 Z-3.5 R4.5 F600.0", "Z-11.5", "Z-19.5", "Z-20.0", "G80"]
    assert postcfg._merge_haas_peck(open_end) == open_end
    mach = cam.machines.get("EX-VMC")
    lit = sim.parse("G90 G54 G00 X0 Y0 Z10.\nS400 M03\nM29 S400\n" + "\n".join(uneven) + "\nM30\n", mach)["moves"]
    assert _tap_feeds(lit) == [-3.5, 4.5, -10.0, 4.5, -20.0, 4.5]
    record_verdict(("哈斯连写 G84 不等距不合并", "uneven repeated Haas G84 not merged"), "pass", "pass")

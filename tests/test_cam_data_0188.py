"""ADR-0188 第二节的数据字段用起来：程序段处理时间（书 15 章⑤）、出处 unverified（书 2 章③）、机床精度（书 29 章⑥）。"""

from __future__ import annotations

import pytest

from analysis import cam
from analysis.cam import machines, sim
from tests.verification import record

SHORT = "%\nO1\nG21 G17 G90\nT1 M06\nS3000 M03\nG00 X0 Y0 Z5.\nG01 Z-1. F3000.\n" + "".join(
    f"X{(i + 1) * 0.1:.1f}\n" for i in range(200)) + "G00 Z5.\nM30\n%"


@pytest.fixture()
def my_vmc(tmp_path, monkeypatch):
    monkeypatch.setenv("FAP_MACHINES_DIR", str(tmp_path))

    def make(**extra):
        m = machines.copy_model("EX-VMC", "MY-VMC", "测试立加")
        for k, v in extra.items():
            m[k] = {**(m.get(k) or {}), **v} if isinstance(v, dict) else v
        machines.save_model(m)
        return machines.get("MY-VMC")
    return make


def test_block_time_lengthens_short_segments(my_vmc):
    """200 段 0.1 mm、F3000：每段 2 ms；机床文件写程序段处理时间 10 ms 后每段按 10 ms 算，切削时间 = 200 × 0.01 s（加下刀那段）"""
    m = my_vmc(motion={"block_time_ms": 10.0}, field_sources={"motion.block_time_ms": {"kind": "measured", "ref": "测试：实测"}})
    p = sim.parse(SHORT, m)
    sim.timing(p, m)
    short = [mv["dt"] for mv in p["moves"] if mv["t"] == "feed" and abs(mv["b"][2] + 1.0) < 1e-9 and mv["a"][2] == mv["b"][2]]
    record(("程序段处理时间 10 ms 下 200 个短段的时间", "200 short blocks at 10 ms block time"), sum(short), 2.0, tol=1e-6, unit="s",
           formula="200 × 0.010")
    assert len(short) == 200 and sum(short) == pytest.approx(2.0, rel=1e-6)


def test_short_blocks_without_block_time_are_unknown():
    m = machines.get("EX-VMC")
    u = cam.feed_limit_unknowns(sim.parse(SHORT, m), m)
    assert any("程序段处理时间" in c["text"] and c["level"] == "unknown" for c in u)


def test_unverified_field_reported():
    """书 2 章③：field_sources 里 kind = unverified 的字段，检查报一条未知；HAAS-ST-10Y 的 C 轴正向就是这样标的"""
    import json
    from pathlib import Path

    from analysis.cam import machine_model as MM

    m = MM.legacy_view(json.loads((Path(MM.__file__).parent / "machines" / "HAAS-ST-10Y.json").read_text(encoding="utf-8")))
    assert (m["model"]["field_sources"]["axes.C.direction"]["kind"]) == "unverified"
    out = sim.machine_checks(sim.parse("%\nO1\nG21 G18\nG00 X50. Z5.\nM30\n%", m), m)
    assert any("axes.C.direction 没核对" in c["text"] for c in out)


def test_tolerance_below_machine_accuracy_warns(my_vmc):
    """书 29 章⑥：比对公差 0.01 小于机床定位精度 0.02 时提示"""
    my_vmc(accuracy={"positioning_mm": 0.02, "standard": "ISO 230-2"})
    r = cam.run({"mode": "mill", "machine": "MY-VMC", "stock": {"box": [0, 0, 100, 60], "height": 40}, "compare_tol_mm": 0.01,
                 "features": [{"type": "pocket", "rect": [20, 15, 80, 45], "corner_r": 6, "depth": 8, "tool_d": 10}]})
    p = r["data"]["programs"][0]
    assert any(c["level"] == "warn" and "定位精度 0.02" in c["text"] for c in p["checks"])

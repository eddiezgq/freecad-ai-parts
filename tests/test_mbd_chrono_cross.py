"""与 Project Chrono 交叉对比（对标表 6.4，ADR-0226）。只在装了 conda-forge 的 pychrono 时跑（CI 的 chrono-cross.yml）。"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

import numpy as np
import pytest

chrono = pytest.importorskip("pychrono")
if not hasattr(chrono, "ChSystemNSC"):                   # PyPI 上同名的无关包（计时工具），不是 Project Chrono
    pytest.skip("pychrono 不是 Project Chrono（要用 conda-forge 的包）", allow_module_level=True)

from analysis.mbd.benchmarks import chrono_cross as C
from analysis.mbd.dae.run import run_model


def test_spatial_double_pendulum_matches_chrono():
    m = C.double_pendulum()
    d, _ = run_model(m)
    th = C.simulate(m, d["times_s"], dt=1e-4)
    assert C.max_cm_difference(d, th) < 1e-3                      # mm：< 1 µm
    swing = np.max(np.abs(np.asarray(d["bodies"]["b2"]["cm_mm"]) - d["bodies"]["b2"]["cm_mm"][0]))
    assert swing > 300                                            # 真的摆起来了


def test_template_arm_falls_like_chrono():
    pytest.importorskip("mujoco")
    from freecad_addon.core import template_mbd as TM
    from freecad_addon.core.template_model import TemplateModel

    src = (Path(__file__).parent / "test_template_mbd.py").read_text(encoding="utf-8")
    xml = re.search(r'XML = """(.*?)"""', src, re.DOTALL).group(1)
    p = Path(tempfile.mkdtemp()) / "mini_arm.xml"
    p.write_text(xml, encoding="utf-8")
    tm = TemplateModel(p)
    mdl = TM.model(tm, analysis={"type": "dynamic", "end_time_s": 0.3, "output_steps": 30, "integrator": "DOP853",
                                 "rtol": 1e-10, "atol": 1e-12})
    mdl.pop("couplers", None)
    d, _ = run_model(mdl)
    th = C.simulate(mdl, d["times_s"], dt=1e-4)
    assert C.max_cm_difference(d, th) < 1e-3


def test_hertz_ball_contact_matches_chrono():
    m, par = C.hertz_ball()
    d, _ = run_model(m)
    f_ours = max(d["contacts"]["c"]["normal_force_n"])
    pen_ours = par["R_m"] - min(p[2] for p in d["bodies"]["ball"]["cm_mm"]) / 1000
    _t, z, f = C.chrono_ball(par)
    assert np.abs(f).max() == pytest.approx(f_ours, rel=0.02)
    assert par["R_m"] - z.min() == pytest.approx(pen_ours, rel=0.02)
    dmax = (5 * par["m"] * par["v"] ** 2 / (4 * par["k_si"])) ** 0.4      # 赫兹公式
    assert pen_ours == pytest.approx(dmax, rel=1e-3)

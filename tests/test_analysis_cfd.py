"""流体分析（ADR-0059，M11 第三步）：标准题。不联网。CI 中装 OpenFOAM 必须跑；本机没装时跳过。

门槛：平行平板层流压降（Poiseuille，< 3%）、平板层流换热（Pohlhausen，< 5%）、湍流平板通道摩擦与换热（Blasius、
Dittus–Boelter，< 10%）、多孔介质单层与两层串联压降（Darcy-Forchheimer，< 2%，ADR-0259）、绕圆柱 Re = 40 阻力系数在 1.52–1.57 附近（< 5%）；任意零件进虚拟风洞全流程。
"""

from __future__ import annotations

import os

import pytest

import analysis
from analysis.cfd import foam


def _need_foam():
    """CI 测试作业里必须有 OpenFOAM；本机没装时跳过。"""
    if os.environ.get("CI"):
        assert foam.find_openfoam(), "CI 中没有 OpenFOAM"
        import gmsh  # noqa: F401
    elif foam.find_openfoam() is None:
        pytest.skip("本机没装 OpenFOAM")


def test_unavailable_without_openfoam(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.delenv("FAP_OPENFOAM_BIN", raising=False)
    st = next(m for m in analysis.modules() if m["id"] == "cfd")
    assert not st["available"] and any("OpenFOAM" in m for m in st["missing"]) and "WSL" in st["install"]
    out = analysis.run("cfd", {"step_path": "x.step"})
    assert out["status"] == "failed" and "OpenFOAM" in out["messages"][0]
    (tmp_path / "bin").mkdir()
    for n in foam.NEED:
        f = tmp_path / "bin" / n
        f.write_text("#!/bin/sh\n")
        f.chmod(0o755)
    monkeypatch.setenv("FAP_OPENFOAM_BIN", str(tmp_path / "bin"))
    assert foam.find_openfoam() == str(tmp_path / "bin")


def test_bench_laminar(tmp_path):
    _need_foam()
    out = analysis.run("cfd", {"analysis": "bench"})
    assert out["status"] == "ok", out["messages"]
    err = {c["name"]: c["relative_error_ratio"] for c in out["checks"]}
    assert err["平行平板层流压降"] < 0.03 and err["平板层流强制对流平均 Nu"] < 0.05, err
    assert err["多孔介质平板压降"] < 0.02 and err["2 层多孔介质串联压降"] < 0.02, err


def test_porous_coeffs_from_media():
    """滤材实测点换算 Darcy-Forchheimer 系数，再用解析压降反算回去（纯计算，不要 OpenFOAM）"""
    from analysis.cfd import porous as P

    mu, rho, t = 1.849e-5, 1.184, 0.0005
    d, f = 2e9, 3e4
    dp1 = P.layer_dp(d, f, t, 0.05, mu, rho)
    dp2 = P.layer_dp(d, f, t, 0.20, mu, rho)
    c = P.coeffs_from_media(dp1, 0.05, t, mu, rho, dp2_pa=dp2, v2_ms=0.20)
    assert abs(c["d_1_m2"] / d - 1) < 1e-9 and abs(c["f_1_m"] / f - 1) < 1e-9
    c1 = P.coeffs_from_media(10.0, 0.053, t, mu, rho)
    assert c1["f_1_m"] == 0.0 and abs(P.layer_dp(c1["d_1_m2"], 0, t, 0.053, mu, rho) - 10.0) < 1e-9
    with pytest.raises(ValueError):
        P.coeffs_from_media(10.0, 0.05, t, mu, rho, dp2_pa=5.0, v2_ms=0.20)


def test_turbulent_channel_friction_and_heat(tmp_path):
    _need_foam()
    from analysis.cfd import bench as B

    cf, nu = B.duct(str(tmp_path / "d"))
    assert abs(cf["error"]) < 0.10, cf
    assert abs(nu["error"]) < 0.10, nu


def test_duct_filter_block(tmp_path):
    """ADR-0259 第②步：风道里一片滤芯（等效多孔块），滤芯段压降对解析值 < 2 %；模块接口出压降—风量拟合"""
    _need_foam()
    from analysis.cfd import duct as D

    r = D.bench_case(str(tmp_path / "b"))
    assert abs(r["error"]) < 0.02, r
    out = analysis.run("cfd", {"analysis": "duct", "duct": {"width_mm": 244, "height_mm": 143, "upstream_mm": 150,
                                                             "downstream_mm": 200},
                               "filter": {"depth_mm": 32, "pleats": {"count": 30, "height_mm": 30},
                                          "layers": [{"name": "题设层", "thickness_mm": 0.5, "d_1_m2": 2e9, "f_1_m": 3e4}]},
                               "flows_m3_h": [200, 400], "mesh": {"cross_cells": [12, 8]}})
    assert out["status"] == "ok", out["messages"]
    d = out["data"]
    assert d["block"]["area_ratio"] > 7 and d["fit"]["a_pa_per_m3h"] > 0
    assert all(0.9 < p["uniformity_gamma"] <= 1 for p in d["points"])


def test_duct_needs_media_data():
    """滤材层没有 d 就报错，不编参数"""
    from analysis.cfd import duct as D

    with pytest.raises(ValueError):
        D.equivalent_block({"depth_mm": 32, "layers": [{"name": "炭", "thickness_mm": 2}]}, 244, 143)


def test_pleat_wide_cell(tmp_path):
    """ADR-0259 第③步：宽褶单元压降略高于滤材按面积比折算的压降（通道损失小），< 3 %；褶太密的点跳过不崩"""
    _need_foam()
    from analysis.cfd import pleat as PL

    r = PL.bench_case(str(tmp_path / "w"))
    assert 0 <= r["error"] < 0.03, r
    with pytest.raises(ValueError):
        PL.scan({"filter": {"width_mm": 244, "height_mm": 143, "depth_mm": 30,
                            "layers": [{"name": "题设层", "thickness_mm": 0.5, "d_1_m2": 4e9}]},
                 "flow_m3_h": 300, "pleat_counts": [200]}, str(tmp_path / "s"))


def test_cabin_filter_model(tmp_path):
    """ADR-0259 第④步：滤芯参数化模型出 STEP，外形不超安装尺寸，褶包三层各一个实体、两端封边胶、褶沟胶线，都在框内"""
    import importlib.util
    from pathlib import Path

    from analysis.fea.geometry import _LOCK, _gmsh

    path = Path(__file__).resolve().parents[1] / "examples" / "cabin-filter" / "build_model.py"
    spec = importlib.util.spec_from_file_location("cabin_filter_model", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    out = mod.build(tmp_path / "f.step")
    beads = out["volumes"].pop("glue_beads")
    assert beads % 3 == 0 and beads >= 3 * 2 * 35                # 每面 3 条胶线，每条在每个褶沟里一段
    assert out["volumes"] == {"frame": 1, "prefilter_layer": 1, "carbon_layer": 1, "hepa_layer": 1,
                              "end_glue": 2, "seal": 1} and 8 < out["area_ratio"] < 10
    with _LOCK:
        gmsh = _gmsh()
        gmsh.clear()
        gmsh.open(str(tmp_path / "f.step"))
        boxes = [gmsh.model.getBoundingBox(3, tg) for _, tg in gmsh.model.getEntities(3)]
        gmsh.clear()
    lo = [min(b[i] for b in boxes) for i in range(3)]
    hi = [max(b[i + 3] for b in boxes) for i in range(3)]
    assert all(abs(v) < 1e-6 for v in lo) and [round(v, 6) for v in hi] == [244.0, 143.0, 32.0]
    with pytest.raises(ValueError):
        mod.build(tmp_path / "g.step", {"pleats": 200})


def test_cylinder_re40_drag(tmp_path):
    _need_foam()
    from analysis.cfd import bench as B

    r = B.cylinder(str(tmp_path / "c"))
    assert 1.52 * 0.95 < r["value"] < 1.57 * 1.05, r


def _box_step(path, dx, dy, dz):
    from analysis.fea.geometry import _LOCK, _gmsh

    with _LOCK:
        gmsh = _gmsh()
        gmsh.clear()
        gmsh.model.add("box")
        gmsh.model.occ.addBox(-dx / 2, -dy / 2, -dz / 2, dx, dy, dz)
        gmsh.model.occ.synchronize()
        gmsh.write(str(path))
        gmsh.clear()
    return str(path)


def test_wind_tunnel_box(tmp_path):
    """任意零件进虚拟风洞：100×40×20 mm 方块，侧吹 2 m/s、表面 60 ℃。"""
    _need_foam()
    step = _box_step(tmp_path / "box.step", 100, 40, 20)
    out = analysis.run("cfd", {"step_path": step, "flow": {"velocity_ms": 2, "direction": "+x", "air_t_c": 25},
                               "heat": {"wall_t_c": 60}, "mesh": {"cells_target": 40000, "level": 2},
                               "solver": {"iterations": 400}})
    assert out["status"] == "ok", out["messages"]
    d = out["data"]
    assert d["cells"] < 80000 and d["drag_n"] > 0 and 0.3 < d["Cd"] < 3
    assert d["heat_w"] > 0 and 5 < d["h_mean"] < 80
    faces = {f["id"]: f for f in d["faces"]}
    assert len(faces) == 6 and max(f["p_pa"] for f in faces.values()) > 0
    # 面编号与有限元的面编号一致（FreeCAD 中按中心、面积对应）
    fea_ids = {f["id"] for f in analysis.run("fea", {"analysis": "faces", "step_path": step})["data"]["faces"]}
    assert set(faces) == fea_ids
    bad = analysis.run("cfd", {"step_path": step, "flow": {"velocity_ms": 100}})
    assert bad["status"] == "failed" and "风速" in bad["messages"][0]
    assert analysis.run("cfd", {"step_path": step, "flow": {"direction": "up"}})["status"] == "failed"

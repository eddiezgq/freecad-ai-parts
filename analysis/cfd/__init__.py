"""流体分析（ADR-0059，M11 第三步）：OpenFOAM 虚拟风洞——零件放进长方体风洞，算阻力、各面压力与受力；给表面温度时再算强制对流
散热量与平均散热系数。搬自问渠数字工厂第 16 轮。OpenFOAM 不随 FreeCAD 安装，需另装（见 MODULE["install"]）。

设置：
  analysis: "tunnel"（缺省）| "duct"（风道里一片滤芯，ADR-0259：duct {width_mm, height_mm, upstream_mm, downstream_mm}；
          filter {depth_mm, layers: [{name, thickness_mm, d_1_m2, f_1_m}], media_area_ratio 或 pleats {count, height_mm, across}}；
          flows_m3_h: [...]；mesh {filter_cells（≥ 20，缺省 40）, cross_cells}；结果 points（每个风量的滤芯压降、总压降、
          出风均匀度 γ）、fit（Δp = a·Q + b·Q²））| "pleat"（逐褶扫褶数，ADR-0259 第③步：filter {width_mm, height_mm,
          depth_mm（褶高）, layers}；flow_m3_h；pleat_counts [...]；mesh {band_cells}；结果 points、best）| "bench"（标准题核对：平行平板层流压降、平板层流换热、多孔介质单层与两层串联压降（ADR-0259），约一分钟）
  tunnel：step_path（零件 STEP，mm）；flow: {"velocity_ms"（0.01–60）, "direction": "+x" | "-x" | "+y" | "-y" | "+z" | "-z",
          "air_t_c"（缺省 25）}；heat: {"wall_t_c"}（可选：零件表面定温）；domain: {"ground": true}（零件放在地面上）；
          mesh: {"cells_target"（缺省 120000）, "level"（表面加密级别，缺省 3）}；solver: {"iterations"（缺省 800）}；
          turbulence: "auto" | "laminar" | "kOmegaSST"
结果 data（tunnel）：cells、Re、turbulence、converged、drag_n（压差 + 摩擦）、Cd（按迎风投影面积）、
  有换热时 heat_w、h_mean（W/(m²·K)）；faces：每个 CAD 面（编号与有限元的面编号相同）的面积、平均压力、受力、散热量、散热系数。
"""

from __future__ import annotations

import tempfile
import time
from pathlib import Path

from analysis.common import result

MODULE = {
    "id": "cfd", "name": "流体分析", "version": "1",
    "description": "虚拟风洞：阻力、各面压力与受力，强制对流散热量与散热系数（OpenFOAM，本机计算）",
    "python": ["gmsh", "numpy", "scipy"], "solvers": ["openfoam"],
    "install": ("单机安装版不带 OpenFOAM：可在企业数字工厂网页的“流体分析”（/cfd）上传零件 STEP 计算（ADR-0066）；"
                "本机计算需另装 OpenFOAM：Linux 装发行版的 openfoam 包（Ubuntu / Debian：apt install openfoam）；Windows 在 WSL 中装，"
                "或装 blueCFD-Core 并把放 simpleFoam 的目录设到环境变量 FAP_OPENFOAM_BIN。Python 包：pip install -e \".[fea]\""),
}
LIMITS = ["不可压定常（马赫数 < 0.2）；湍流按 k-ω SST + 壁面函数，层流 / 湍流按雷诺数 2000 自动选",
          "换热为强制对流：零件表面定温，空气常物性（25 ℃），不计浮力与辐射",
          "网格按目标单元数自动定；阻力、散热系数对网格敏感，重要结论宜加密网格复核"]
DUCT_LIMITS = [("风道（ADR-0259 第②步）：矩形风道、进口均匀来流；滤芯按等效多孔块，褶间通道局部损失不计，压降偏低，"
                "逐褶几何见第③步"), "滤材系数 d、f 只来自滤材数据（porous.coeffs_from_media），模块不带缺省值"]
PLEAT_LIMITS = ["褶单元（ADR-0259 第③步）：二维矩形褶、层流、对称面周期；三角 / 圆弧褶形、褶的变形、端部密封不计",
                "滤材各层合成一条多孔带；带内单元数少时界面误差约为 −60/N %（ADR-0259 第 4 条）",
                "残差停在 1e-3 量级（SIMPLE + 松弛），收敛按压降变化 ≤ 0.5 % 判"]


def _bench(setup):
    from analysis.cfd import bench as B

    with tempfile.TemporaryDirectory(prefix="fap-cfd-bench-") as tmp:
        cases = [B.poiseuille(str(Path(tmp) / "poiseuille")), B.plate(str(Path(tmp) / "plate")),
                 B.porous(str(Path(tmp) / "porous")), B.porous_series(str(Path(tmp) / "porous2"))]
    checks = [result.check(c["name"], c["value"], c["theory"], c["formula"]) for c in cases]
    return {"cases": [{k: c[k] for k in ("name", "value", "theory", "unit", "formula", "error")} for c in cases]}, checks


def run(setup: dict) -> dict:
    from analysis.cfd import foam
    from analysis.cfd import solver as S

    t0 = time.time()
    kind = setup.get("analysis", "tunnel")
    try:
        if kind == "bench":
            data, checks = _bench(setup)
            return result.make("cfd", MODULE["version"], setup, data, checks=checks, limitations=LIMITS,
                               solver={"name": "OpenFOAM"}, elapsed_s=time.time() - t0)
        if kind == "duct":
            from analysis.cfd import duct as D

            with tempfile.TemporaryDirectory(prefix="fap-cfd-duct-") as tmp:
                data = D.solve(setup, tmp)
            msgs = [f"{pt['flow_m3_h']:g} m³/h 在给定步数内残差没降到收敛标准，结果供参考"
                    for pt in data["points"] if not pt["converged"]]
            return result.make("cfd", MODULE["version"], setup, data, limitations=LIMITS + DUCT_LIMITS, messages=msgs,
                               solver={"name": "OpenFOAM"}, elapsed_s=time.time() - t0)
        if kind == "pleat":
            from analysis.cfd import pleat as PL

            with tempfile.TemporaryDirectory(prefix="fap-cfd-pleat-") as tmp:
                data = PL.scan(setup, tmp)
            msgs = [f"{pt['pleats']} 褶：最后两次输出的压降差超过 0.5 %，可加大迭代步数" for pt in data["points"] if not pt["converged"]]
            if not data["best_is_interior"]:
                msgs.append("压降最低点在所给褶数范围的端点上，最优褶数可能在范围外，宜扩大范围再扫")
            return result.make("cfd", MODULE["version"], setup, data, limitations=LIMITS + PLEAT_LIMITS, messages=msgs,
                               solver={"name": "OpenFOAM"}, elapsed_s=time.time() - t0)
        if kind != "tunnel":
            raise ValueError(f"analysis 要是 tunnel、duct、pleat 或 bench：{kind!r}")
        step = setup.get("step_path")
        if not step or not Path(step).is_file():
            raise ValueError("没有零件 STEP（step_path）")
        direction = (setup.get("flow") or {}).get("direction", "+x")
        if direction not in S.DIRS:
            raise ValueError(f"来流方向要是 {', '.join(S.DIRS)} 之一")
        with tempfile.TemporaryDirectory(prefix="fap-cfd-") as tmp:
            stats, faces = S.solve(step, setup, tmp)
    except (ValueError, foam.FoamError) as exc:
        return result.failed("cfd", MODULE["version"], setup, str(exc))
    msgs = []
    if not stats["converged"]:
        msgs.append(f"{stats['iterations']} 步内残差没有降到收敛标准，结果供参考；可加大迭代步数")
    stats.pop("seconds", None)
    data = {**stats, "faces": faces}
    return result.make("cfd", MODULE["version"], setup, data, limitations=LIMITS, messages=msgs,
                       solver={"name": "OpenFOAM"}, elapsed_s=time.time() - t0)

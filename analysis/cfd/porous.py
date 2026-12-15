"""流体分析的多孔介质区（ADR-0259，M52 第一步）：滤材、活性炭层等按 Darcy-Forchheimer 模型进 simpleFoam。

OpenFOAM 的 explicitPorositySource：动量方程加源项 S = −(μ·d + ½·ρ·|U|·f)·U（不可压按运动黏度写），
一层厚 L、面风速 U 的压降 Δp = (μ·d·U + ½·ρ·f·U²)·L。d（1/m²）= 1/渗透率 K，f（1/m）是惯性系数。
系数只从滤材数据换算（见 coeffs_from_media），本模块不带任何滤材的缺省值（CLAUDE.md：不编参数）。

区的形状先只支持轴对齐长方体（box，单位 m）；逐褶几何的区在后续步骤按 STEP 面选取。
"""

from __future__ import annotations

from analysis.cfd import foam as F


def coeffs_from_media(dp_pa, v_ms, thickness_m, mu_pa_s, rho_kg_m3, dp2_pa=None, v2_ms=None):
    """由滤材实测点换算 Darcy-Forchheimer 系数。

    一个点（dp_pa @ v_ms）：只算黏性项 d，f = 0（低风速滤材常用）。
    两个点（再给 dp2_pa @ v2_ms）：按 Δp/(L·U) = μ·d + ½·ρ·f·U 两点直线求 d、f。
    返回 {"d_1_m2", "f_1_m"}；数据不合理（负值、两点同风速）抛 ValueError。
    """
    if min(dp_pa, v_ms, thickness_m, mu_pa_s, rho_kg_m3) <= 0:
        raise ValueError("压降、风速、厚度、黏度、密度都要大于 0")
    y1 = dp_pa / (thickness_m * v_ms)
    if dp2_pa is None:
        return {"d_1_m2": y1 / mu_pa_s, "f_1_m": 0.0}
    if v2_ms is None or v2_ms <= 0 or dp2_pa <= 0 or v2_ms == v_ms:
        raise ValueError("第二个点要有不同的正风速和正压降")
    y2 = dp2_pa / (thickness_m * v2_ms)
    slope = (y2 - y1) / (v2_ms - v_ms)
    icpt = y1 - slope * v_ms
    if slope < 0 or icpt <= 0:
        raise ValueError("两点换算出负的系数：数据和 Darcy-Forchheimer 模型不符")
    return {"d_1_m2": icpt / mu_pa_s, "f_1_m": 2 * slope / rho_kg_m3}


def layer_dp(d_1_m2, f_1_m, thickness_m, v_ms, mu_pa_s, rho_kg_m3):
    """一层多孔介质的解析压降（Pa）：Δp = (μ·d·U + ½·ρ·f·U²)·L"""
    return (mu_pa_s * d_1_m2 * v_ms + 0.5 * rho_kg_m3 * f_1_m * v_ms * v_ms) * thickness_m


def write_zones(case, zones):
    """zones：[{"name", "box": ((x0, y0, z0), (x1, y1, z1)), "d_1_m2", "f_1_m"}]，各向同性。
    写 system/topoSetDict 并跑 topoSet 建 cellZone，再写 system/fvOptions。"""
    if not zones:
        return
    acts = []
    for z in zones:
        (a, b) = z["box"]
        acts.append(f"{{ name {z['name']}Set; type cellSet; action new; source boxToCell; "
                    f"box ({a[0]:.9g} {a[1]:.9g} {a[2]:.9g}) ({b[0]:.9g} {b[1]:.9g} {b[2]:.9g}); }}")
        acts.append(f"{{ name {z['name']}; type cellZoneSet; action new; source setToCellZone; set {z['name']}Set; }}")
    F.write(case, "system/topoSetDict", "actions (\n" + "\n".join(acts) + "\n);\n")
    F.run(case, "topoSet")
    opts = []
    for z in zones:
        d, f = float(z["d_1_m2"]), float(z["f_1_m"])
        if d < 0 or f < 0:
            raise ValueError(f"{z['name']}：d、f 不能为负")
        opts.append(f"""{z['name']}Porosity {{
  type explicitPorositySource; active yes;
  explicitPorositySourceCoeffs {{
    selectionMode cellZone; cellZone {z['name']};
    type DarcyForchheimer;
    DarcyForchheimerCoeffs {{
      d ({d:.9g} {d:.9g} {d:.9g}); f ({f:.9g} {f:.9g} {f:.9g});
      coordinateSystem {{ type cartesian; origin (0 0 0); rotation {{ type axes; e1 (1 0 0); e2 (0 1 0); }} }}
    }}
  }}
}}""")
    F.write(case, "system/fvOptions", "\n".join(opts) + "\n")

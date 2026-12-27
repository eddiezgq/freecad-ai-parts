"""变异测试的 pytest 插件（ADR-0212 F9-8；移植自《有限元》书第 52 章 book/ch52/code/mutplugin.py），在问渠有限元的测试运行时（不改源码）打上一处“补丁式”变异，按环境变量 MUT：
  VMSHEAR：von Mises 公式里剪应力项的系数 3 写成 1（后处理错误）；
  DATAE105：材料库返回的弹性模量 × 1.05（数据错误：求解与参考值若都从材料库取 E，会同时错）；
  TRUSTTOL：网格收敛核查的容差放宽 10 倍（缺省 5 % → 50 %；核查层错误）；
  CRACKOPEN：裂纹的闭合核查失效，受压的裂纹也当成张开（细则-F16）。
"""
import math
import os


def pytest_configure(config):
    mut = os.environ.get("MUT", "")
    if mut == "VMSHEAR":
        from analysis.fea import solve, structural

        def vm(s):
            sxx, syy, szz, sxy, syz, szx = s[:6]
            return math.sqrt(0.5 * ((sxx - syy) ** 2 + (syy - szz) ** 2 + (szz - sxx) ** 2) + 1 * (sxy ** 2 + syz ** 2 + szx ** 2))
        solve.von_mises = vm
        structural.von_mises = vm                       # structural 用 from … import 取了同一个函数
        try:
            from analysis.thermal import solver as thermal_solver
            if hasattr(thermal_solver, "von_mises"):
                thermal_solver.von_mises = vm           # 热应力也用同一个函数（移植时补上）
        except ImportError:
            pass
    elif mut == "DATAE105":
        from analysis.common import materials
        orig = materials.get

        def get(mid):
            m = orig(mid)
            if "elastic_modulus_mpa" in m:
                m["elastic_modulus_mpa"] *= 1.05
            return m
        materials.get = get
    elif mut == "TRUSTTOL":
        from analysis.fea import trust
        orig = trust.convergence

        def conv(values, r, tol=0.05, what="最大应力", hs=None):
            return orig(values, r, tol=10 * tol, what=what, hs=hs)
        trust.convergence = conv
    elif mut == "CRACKOPEN":
        from analysis.fea import crack
        orig = crack.combine

        def combine(res):
            return orig({**res, "K_disp": abs(res["K_disp"]), "open_share": 1.0})
        crack.combine = combine
    elif mut == "GYRO0":
        from analysis.fea import rotor
        init = rotor.Model.__init__

        def no_gyro(self, M, K, G, C=None, L=None):
            init(self, M, K, 0 * G, C, L)
        rotor.Model.__init__ = no_gyro
    elif mut == "ROTORGUARD":
        from analysis.fea import rotor
        orig = rotor.bearing_list
        rotor.bearing_list = lambda study, st: (orig(study, st)[0], [])
        rotor.AXI_TOL = 1.0

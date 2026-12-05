"""倾斜面角度的独立读法（书 17 章④、28 章④、29 章②；《CAM》书 P1 包 K5b）。

后处理和回读原来共用 `tilt.py` 的同一对函数：约定整套写错（例如把海德汉 SPATIAL 的外旋当成内旋）时往返照样一致，
“回读与仿真一致才出程序”拦不住。这里按手册写明的定义另写一套，**不调用 tilt.py**，也不用矩阵连乘：
把坐标系的三根轴一步一步绕轴转（罗德里格斯公式），转完的三根轴就是倾斜面的 X、Y、Z。

- 海德汉 PLANE SPATIAL SPA SPB SPC（TNC 640 用户手册的 PLANE SPATIAL 说明）：先绕机床固定的 A 轴（X）转 SPA，
  再绕机床固定的 B 轴（Y）转 SPB，再绕机床固定的 C 轴（Z）转 SPC——每一步都绕**固定**轴。
- 西门子 CYCLE800 逐轴旋转（_MODE 57：逐轴、顺序 X→Y→Z）（SINUMERIK 循环编程手册的 CYCLE800 说明）：
  先绕 X 转 A，再绕**已经转过的新** Y 转 B，再绕新的 Z 转 C。
- 角度正方向按右手定则；单位度。

回读时两套读法都算一遍，倾斜面（三根轴方向）差超过 1e-9 就不出程序。
"""

from __future__ import annotations

import math

import numpy as np

TOL = 1e-9


class PlaneReadError(ValueError):
    pass


def _turn(v, axis, deg):
    """向量 v 绕单位轴 axis 按右手定则转 deg 度（罗德里格斯公式）"""
    v, k = np.asarray(v, float), np.asarray(axis, float)
    k = k / np.linalg.norm(k)
    t = math.radians(deg)
    return v * math.cos(t) + np.cross(k, v) * math.sin(t) + k * float(k @ v) * (1.0 - math.cos(t))


_EX, _EY, _EZ = np.eye(3)


def spatial_frame(spa, spb, spc):
    """海德汉 PLANE SPATIAL：三根轴依次绕机床固定的 X、Y、Z 转 → (平面 X, 平面 Y, 平面 Z)"""
    axes = [_EX.copy(), _EY.copy(), _EZ.copy()]
    for fixed, ang in ((_EX, spa), (_EY, spb), (_EZ, spc)):
        axes = [_turn(a, fixed, ang) for a in axes]
    return tuple(axes)


def cycle800_axis_frame(a, b, c):
    """西门子 CYCLE800 逐轴 X→Y→Z：每一步绕坐标系**当前**的那根轴转 → (平面 X, 平面 Y, 平面 Z)"""
    x, y, z = _EX.copy(), _EY.copy(), _EZ.copy()
    y, z = _turn(y, x, a), _turn(z, x, a)
    x, z = _turn(x, y, b), _turn(z, y, b)
    x, y = _turn(x, z, c), _turn(y, z, c)
    return x, y, z


def check_same(frame, R, what):
    """独立读法得到的三根轴与 tilt.py 的旋转矩阵 R（列为平面 X、Y、Z）比；差超过 1e-9 报错"""
    R = np.asarray(R, float)
    dev = max(float(np.max(np.abs(np.asarray(frame[i]) - R[:, i]))) for i in range(3))
    if dev > TOL:
        raise PlaneReadError(f"{what}：两套读法的倾斜面不一致（差 {dev:.3g}）——角度约定可能写错了，不出程序")
    return dev

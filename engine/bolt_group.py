"""螺栓组手算（ADR-0330 第二节）：每颗螺栓分到多少力，接合面滑不滑、分不分开。纯函数，不读文件。

坐标：接合面为 xy（原点任意），z 为孔轴、指向把接合面拉开的一边。单位 mm、N、N·m。
外力给在形心：横向 fx、fy，轴向 fz（正 = 拉开），弯矩 mx、my，扭矩 mz（右手）。
- 横向：q_i = V/n + T × r_i / Σr²；轴向：F_i = fz/n + 按到主轴距离线性分布的弯矩部分（受压侧为负）。
- 偏安全：剩余夹紧力 F0 − F_i（外力全由夹紧力减少承担），螺栓总力 F0 + F_i（外力全加在螺栓上），不估刚度比。
"""

from __future__ import annotations

import math
from collections.abc import Sequence


class BoltGroupError(ValueError):
    """螺栓组算不了；消息说明原因。"""


def preload_from_friction(torque_nm: float, d_mm: float, pitch_mm: float, mu: float, head_bearing_d_mm: float, hole_d_mm: float) -> dict:
    """拧紧力矩 + 摩擦系数（螺纹、头下同一个）→ {preload_n, thread_torque_nm}（VDI 2230 的式子）"""
    if min(torque_nm, d_mm, pitch_mm, mu, head_bearing_d_mm, hole_d_mm) <= 0:
        raise BoltGroupError("拧紧力矩、螺纹、摩擦系数、头下尺寸都要为正")
    d2 = d_mm - 0.649519 * pitch_mm
    thread = pitch_mm / (2 * math.pi) + mu * d2 / (2 * math.cos(math.radians(30)))
    head = mu * (head_bearing_d_mm + hole_d_mm) / 4
    f0 = torque_nm * 1000 / (thread + head)
    return {"preload_n": f0, "thread_torque_nm": f0 * thread / 1000}


def forces(points: Sequence[tuple[float, float]], *, fx: float = 0.0, fy: float = 0.0, fz: float = 0.0, mx: float = 0.0,
           my: float = 0.0, mz: float = 0.0) -> list[dict]:
    """每颗螺栓的横向力 shear_n、轴向外力 axial_n（正 = 拉开）"""
    n = len(points)
    if n < 1:
        raise BoltGroupError("没有螺栓")
    cx, cy = sum(p[0] for p in points) / n, sum(p[1] for p in points) / n
    r = [(x - cx, y - cy) for x, y in points]
    ixx, iyy, ixy = sum(y * y for _, y in r), sum(x * x for x, _ in r), sum(x * y for x, y in r)
    polar, det = ixx + iyy, ixx * iyy - ixy * ixy
    if mz and polar <= 1e-9:
        raise BoltGroupError("只有一颗螺栓，传不了扭矩")
    bending = bool(mx or my)
    line = det <= 1e-9 * max(polar, 1.0) ** 2                 # 排在一条线上：只抗得了使这条线倾斜的弯矩
    # F_i = a·x + b·y，ΣF·y = mx，−ΣF·x = my（右手）
    a = b = 0.0
    if bending:
        tx, ty = -my * 1000, mx * 1000
        if line:                                            # F_i = (a, b)·r_i，(a, b) 沿线；与线垂直的那部分必须为零
            far = max(r, key=lambda p: math.hypot(*p))
            size = math.hypot(*far)
            ux, uy = (far[0] / size, far[1] / size) if size > 1e-9 else (0.0, 0.0)
            along = tx * ux + ty * uy
            if polar <= 1e-9 or math.hypot(tx - along * ux, ty - along * uy) > 1e-9 * math.hypot(tx, ty):
                raise BoltGroupError("螺栓排在一条线上，抗不了绕这条线的弯矩")
            a, b = along * ux / polar, along * uy / polar
        else:
            a = (tx * ixx - ty * ixy) / det
            b = (ty * iyy - tx * ixy) / det
    k = mz * 1000 / polar if mz else 0.0
    out = []
    for x, y in r:
        qx, qy = fx / n - k * y, fy / n + k * x
        out.append({"shear_n": math.hypot(qx, qy), "axial_n": fz / n + a * x + b * y})
    return out


def check(points: Sequence[tuple[float, float]], preload_n: float, mu: float, **load: float) -> dict:
    """{bolts: [...], slip_safety, separation_safety, max_bolt_force_n, max_axial_n, max_shear_n}；没有相应载荷时安全系数为 None（无穷大）"""
    if preload_n <= 0 or mu <= 0:
        raise BoltGroupError("预紧力、接合面摩擦系数要为正")
    bolts = forces(points, **load)
    slip, sep = [], []
    for b in bolts:
        pull = max(b["axial_n"], 0.0)                       # 受压侧不把多出来的压力算成好处
        b["clamp_n"] = preload_n - pull
        b["bolt_n"] = preload_n + pull
        if b["shear_n"] > 1e-9:
            b["slip_safety"] = max(b["clamp_n"], 0.0) * mu / b["shear_n"]
            slip.append(b["slip_safety"])
        if pull > 1e-9:
            sep.append(preload_n / pull)
    return {"bolts": bolts, "slip_safety": min(slip) if slip else None, "separation_safety": min(sep) if sep else None,
            "max_bolt_force_n": max(b["bolt_n"] for b in bolts), "max_axial_n": max(b["axial_n"] for b in bolts),
            "max_shear_n": max(b["shear_n"] for b in bolts)}

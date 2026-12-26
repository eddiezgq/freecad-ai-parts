"""铣削作业的工件坐标设定（ADR-0332，对标清单 H9）：方向矩阵、原点 XY、说明文字、原点核对。纯计算，不依赖 FreeCAD。

约定：新坐标 = R · 模型坐标（R 的行是新 X、Y、Z 在模型坐标里的方向），再平移让原点落在 X0Y0；Z0 仍在零件顶面（PartData.z_top）。
"""

from __future__ import annotations

import math

import numpy as np

from analysis.cam import tilt

ORIENTS = ("model", "face")
ORIGINS = ("model", "lf", "rf", "lb", "rb", "center", "point")
STOCK_ORIGINS = ("lf", "rf", "lb", "rb", "center")
TOL = 1e-6


class WcsError(ValueError):
    """工件坐标设不出来（选的不对、参数不认识）"""


def rotation(orient: str, z=None, x=None, rot_z: float = 0.0) -> np.ndarray:
    """方向 → R（3×3，新坐标 = R · 模型坐标）。face：z 是面朝外的法向，x 是选的边方向（可空）；再绕新 Z 转 rot_z 度（0/90/180/270）"""
    if orient not in ORIENTS:
        raise WcsError(f"不认识的方向：{orient!r}")
    if round(float(rot_z)) % 90 or abs(float(rot_z) - round(float(rot_z))) > 1e-9:
        raise WcsError(f"绕 Z 只能转 0 / 90 / 180 / 270°：{rot_z}")
    if orient == "model":
        B = np.eye(3)
    else:
        if z is None:
            raise WcsError("选的面朝上：要先选一个平面")
        if x is not None:
            zz = np.asarray(z, float) / max(np.linalg.norm(z), 1e-300)
            xx = np.asarray(x, float)
            if np.linalg.norm(xx - zz * float(xx @ zz)) < 1e-9 * max(np.linalg.norm(xx), 1.0):
                raise WcsError("选的边与面的法向平行，定不了 X 方向")
        try:
            B = tilt.matrix({"z": list(z), "x": list(x) if x is not None else None}).T
        except tilt.TiltError as exc:
            raise WcsError(str(exc)) from exc
    a = math.radians(float(rot_z))
    c, s = round(math.cos(a)), round(math.sin(a))      # 只有 90° 的倍数：取整免得 1e-17 的噪声
    Rz = np.array([[c, s, 0.0], [-s, c, 0.0], [0.0, 0.0, 1.0]])   # 新 X 轴转到原 X 轴逆时针 rot_z 处
    return Rz @ B


def origin_xy(mode: str, box=None, point=None) -> tuple[float, float]:
    """原点 X0Y0 在摆好后坐标里的位置。box = [x0, y0, x1, y1] 毛坯框（摆好后）；point = 选的点（摆好后）"""
    if mode not in ORIGINS:
        raise WcsError(f"不认识的原点：{mode!r}")
    if mode == "model":
        return 0.0, 0.0
    if mode == "point":
        if point is None:
            raise WcsError("原点放在选的点：要先选一个顶点或圆边")
        return float(point[0]), float(point[1])
    if box is None or len(box) != 4:
        raise WcsError("没有毛坯框，原点放不到毛坯角点上")
    x0, y0, x1, y1 = (float(v) for v in box)
    return {"lf": (x0, y0), "rf": (x1, y0), "lb": (x0, y1), "rb": (x1, y1),
            "center": ((x0 + x1) / 2, (y0 + y1) / 2)}[mode]


def matrix4(R, origin_model_rotated) -> np.ndarray:
    """R 与（摆好后坐标里的）原点 XY → 4×4 刚体变换（模型坐标 → 新坐标；Z 不平移）"""
    M = np.eye(4)
    M[:3, :3] = np.asarray(R, float)
    M[0, 3], M[1, 3] = -float(origin_model_rotated[0]), -float(origin_model_rotated[1])
    return M


def to_model(points, matrix, z_top: float) -> np.ndarray:
    """程序坐标的点 (n, 3) → 原零件坐标（ADR-0336）：程序坐标 = 工件坐标矩阵 · 模型 − (0, 0, z_top)，这里反过来；
    matrix 为 None 时只加回 z_top"""
    P = np.asarray(points, float).reshape(-1, 3) + np.array([0.0, 0.0, float(z_top)])
    if matrix is None:
        return P
    Mi = np.linalg.inv(np.asarray(matrix, float))
    return P @ Mi[:3, :3].T + Mi[:3, 3]


ORIGIN_TEXT = {"model": "X0Y0 在模型原点", "lf": "X0Y0 在毛坯左前角", "rf": "X0Y0 在毛坯右前角",
               "lb": "X0Y0 在毛坯左后角", "rb": "X0Y0 在毛坯右后角", "center": "X0Y0 在毛坯中心",
               "point": "X0Y0 在选的点", "prev": "X0Y0 同上一作业"}


HEAD_TEXT = {"lf": "工件坐标：X0Y0 在毛坯左前角", "rf": "工件坐标：X0Y0 在毛坯右前角", "lb": "工件坐标：X0Y0 在毛坯左后角",
             "rb": "工件坐标：X0Y0 在毛坯右后角", "center": "工件坐标：X0Y0 在毛坯中心", "point": "工件坐标：X0Y0 在选的点",
             "prev": "工件坐标：X0Y0 同上一作业"}


def describe(spec: dict | None) -> str | None:
    """程序单、工艺卡里的一句话；没设过（模型坐标、模型原点）→ None"""
    if not spec:
        return None
    orient, rz, org = spec.get("orient", "model"), round(float(spec.get("rot_z", 0) or 0)) % 360, spec.get("origin", "model")
    if orient == "model" and rz == 0 and org == "model":
        return None
    # 每句都是代码里的原文（英文界面按“；”断句逐句查表，assist.i18n）
    if spec.get("flip"):                              # 翻面作业（ADR-0333）
        parts = ["工件坐标：翻面装夹（第一次装夹的底面朝上）"] + ([f"绕 Z 转 {rz}°"] if rz else []) + [ORIGIN_TEXT[org]]
    elif orient == "face":
        parts = ["工件坐标：选的面朝上"] + ([f"绕 Z 转 {rz}°"] if rz else []) + [ORIGIN_TEXT[org]]
    elif rz:
        parts = [f"工件坐标：绕 Z 转 {rz}°", ORIGIN_TEXT[org]]
    else:
        parts = [HEAD_TEXT[org]]
    return "；".join([*parts, "Z0 在零件顶面"])


def check_origin(mode: str, box_now) -> str | None:
    """原点放在毛坯角点 / 中心的：按当前毛坯框（已是新坐标）重算，原点不在 (0, 0) 了 → 报错文字；其他情况 None"""
    if mode not in STOCK_ORIGINS or box_now is None:
        return None
    x, y = origin_xy(mode, box_now)
    if math.hypot(x, y) > TOL:
        return f"毛坯改了，工件坐标原点已不在设定的位置（差 X{x:.4g} Y{y:.4g} mm）：请在作业面板重新设定工件坐标后再出程序"
    return None

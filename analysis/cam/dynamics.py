"""机床文件的动态字段（ADR-0161 A 组：加减速、加加速度、拐角容差、前瞻、快移方式、进给上限、伺服）的统一读取。

规则只有一条：**真实机床（`example` 不是 true）里的新字段，`field_sources` 里没有出处的，加载时当它不存在**（ADR-0161 第 3 节）。
所有读新字段的代码都走这里的函数，不直接 `ax.get("accel_mm_s2")`——出处规则才只写一处。
缺了的字段读出来是 None，调用方按“未知”处理，绝不当通过。
"""

from __future__ import annotations

import math

OK_KINDS = ("catalog", "manual", "measured")          # 真实机床认的出处；example 只许示例机床用
RAPID_MODES = ("linear", "dogleg", "unknown")


def sourced(model: dict, path: str) -> bool:
    """字段 path（如 axes.X.accel_mm_s2、motion.rapid_mode）有没有出处。示例机床（example: true）不要求出处；
    真实机床要 field_sources 里有这个路径或它的某个前缀（axes.X、axes、motion……），kind 是 catalog / manual / measured，ref 非空"""
    if (model or {}).get("example") is True:
        return True
    fs = (model or {}).get("field_sources") or {}
    parts = path.split(".")
    for i in range(len(parts), 0, -1):
        e = fs.get(".".join(parts[:i]))
        if isinstance(e, dict) and e.get("kind") in OK_KINDS and str(e.get("ref") or "").strip():
            return True
    return False


def _num(v) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0:
        return None
    return float(v)


def axis_field(model: dict, axis_id: str, key: str) -> float | None:
    """轴 axis_id 的新字段 key（accel_mm_s2 等）；没写、没出处、不是正数 → None"""
    for ax in (model or {}).get("axes") or []:
        if ax.get("id") == axis_id:
            v = _num(ax.get(key))
            return v if v is not None and sourced(model, f"axes.{axis_id}.{key}") else None
    return None


def motion_field(model: dict, key: str):
    """顶层 motion 里的新字段；没写、没出处 → None"""
    v = ((model or {}).get("motion") or {}).get(key)
    if v is None or not sourced(model, f"motion.{key}"):
        return None
    if key == "rapid_mode":
        return v if v in RAPID_MODES else None
    if key == "lookahead_blocks":
        return int(v) if isinstance(v, int) and not isinstance(v, bool) and v >= 1 else None
    return _num(v)


def servo_time_const_s(model: dict, axis_id: str) -> float | None:
    """A7：轴的伺服时间常数 T（s）：直接写的 servo_time_const_s，或 1 / position_loop_gain_per_s。两个都写（schema 不许）按没有"""
    t = axis_field(model, axis_id, "servo_time_const_s")
    kv = axis_field(model, axis_id, "position_loop_gain_per_s")
    if t is not None and kv is not None:
        return None
    return t if t is not None else (1.0 / kv if kv is not None else None)


def rapid_mode(model: dict) -> str:
    """A5：linear / dogleg / unknown（没写、没出处、写 unknown 都是 unknown）"""
    v = motion_field(model, "rapid_mode")
    return v if v in ("linear", "dogleg") else "unknown"


def unsourced_fields(model: dict) -> list[str]:
    """真实机床里写了、但没出处所以不用的 A 组字段路径（机床窗口标“没写出处，不用”）"""
    out = []
    if (model or {}).get("example") is True:
        return out
    keys = ("accel_mm_s2", "jerk_mm_s3", "max_feed_mm_min", "servo_time_const_s", "position_loop_gain_per_s",
            "accel_deg_s2", "jerk_deg_s3", "max_feed_deg_min")
    for ax in (model or {}).get("axes") or []:
        for k in keys:
            if k in ax and not sourced(model, f"axes.{ax.get('id')}.{k}"):
                out.append(f"axes.{ax.get('id')}.{k}")
    for k in ((model or {}).get("motion") or {}):
        if not sourced(model, f"motion.{k}"):
            out.append(f"motion.{k}")
    return out


def axes_dynamics(model: dict, ids) -> dict:
    """直线轴 → {小写轴名: {accel, jerk, max_feed, T}}（单位 mm/s²、mm/s³、mm/min、s；缺的是 None）。ids 是轴字母，如 "XYZ"。
    只认直线轴字段；回转轴不在这里（五轴联动的回转轴时间本版不算）"""
    out = {}
    for i in ids:
        out[i.lower()] = {"accel": axis_field(model, i, "accel_mm_s2"), "jerk": axis_field(model, i, "jerk_mm_s3"),
                          "max_feed": axis_field(model, i, "max_feed_mm_min"), "T": servo_time_const_s(model, i)}
    return out


def dynamics(model: dict, ids) -> dict:
    """时间规划要的全部动态数据"""
    return {"axes": axes_dynamics(model, ids), "corner_tol": motion_field(model, "corner_tol_mm"),
            "lookahead": motion_field(model, "lookahead_blocks"), "rapid_mode": rapid_mode(model)}

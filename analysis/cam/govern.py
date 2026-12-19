"""补偿提议的六条确定性检查（ADR-0163 第 6 节；《CAM》书 37.9.2 节）。

提议（schema/cam-record.schema.json 的 $defs/proposal）：
    {"register": "T0101", "axis": "X", "delta_mm": -0.004, "basis": [记录 id, ...], "by": "ai"}
上下文 ctx：
    records        {id: 记录}（企业目录里读来的 cam-record/1）
    program_sha256、tool_id、machine_id、edge   本工序的程序哈希、刀、机床、刃口
    feature        用哪个测量特征（记录里有多个测量项时必填；只有一项时可省）
    registers      {寄存器: {"axis": "X", "mode": "diameter" | "radius" | None}}（本工序这把刀的寄存器；
                   车床 X 的 mode 取机床文件 offsets.lathe_x_wear，ADR-0161 G1 → fixture.lathe_x_wear）
    meas_mode      测得值是直径还是半径（"diameter" / "radius"）
    sigma_z_mm     单件测得值的标准差（过程能力）
    limits         企业配置：{"k_sig", "max_step_mm", "max_total_mm"}——都没有缺省值，缺哪个哪条报未知
    total_mm       寄存器当前累计磨损值（没给 → 第 6 条未知）
    program_text   本工序正式程序全文（第 1 条查寄存器用上了没有；没给 → 未知，ADR-0282）
    feature_side   测的特征是外（"outer"：外轮廓 / 外圆）还是内（"inner"：内孔 / 型腔）（第 4 条定方向，ADR-0282）

结论三值：error 退回；unknown 交人带理由判；pass 也要人点头。本模块不写任何东西，问渠CAM 不写机床。
"""
from __future__ import annotations

import math
import re

from . import record as RC

MODE_GAIN = {("diameter", "diameter"): 1.0, ("radius", "diameter"): 0.5, ("diameter", "radius"): 2.0, ("radius", "radius"): 1.0}
GAIN_MAX = 1.0                                   # 提议与“一次补满”之比的上限：(0, 1]（ADR-0163 第 6 节第 4 条）


def _f(level: str, rule: int, text: str) -> dict:
    return {"level": level, "rule": rule, "text": text}


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _meas(rec: dict, feature: str | None):
    ms = [m for m in rec.get("measurement") or [] if isinstance(m, dict)]
    if feature is not None:
        return next((m for m in ms if m.get("feature") == feature), None)
    return ms[0] if len(ms) == 1 else None


def register_kind(register) -> tuple[str | None, int | None]:
    """寄存器写法 → (种类, 号)：D 半径补偿、H 长度补偿、T 车床（Tttnn 的补偿号 nn）；认不出 → (None, None)"""
    m = re.fullmatch(r"\s*([DdHh])0*(\d{1,3})\s*", str(register or ""))
    if m:
        return m.group(1).upper(), int(m.group(2))
    m = re.fullmatch(r"\s*[Tt](\d{2})(\d{2})\s*", str(register or ""))
    if m:
        return "T", int(m.group(2))
    return None, None


def _words(text: str) -> str:
    """去掉 G 代码注释 ( … ) 和 ; 到行尾，大写"""
    return re.sub(r"\([^)]*\)|;[^\n]*", " ", text).upper()


def register_used(register, program_text) -> tuple[bool | None, str]:
    """寄存器在程序里用上了没有（ADR-0282）：(True / False / None 判不了, 说明)"""
    kind, n = register_kind(register)
    if kind is None:
        return None, f"寄存器写法 {register!r} 认不出（要像 T0101、D15、H15）：查不了程序里用上没有"
    if not isinstance(program_text, str) or not program_text.strip():
        return None, "没给本工序的正式程序：查不了寄存器在程序里用上没有"
    w = _words(program_text)
    if kind == "T":
        used = any(int(m.group(2)) == n for m in re.finditer(r"(?<![A-Z])T(\d{1,2})(\d{2})(?!\d)", w))
    else:
        used = any(int(m.group(1)) == n for m in re.finditer(rf"(?<![A-Z]){kind}\s*(\d+)", w))
    if not used:
        return False, f"程序里没用寄存器 {register}，改了不起作用"
    if kind == "D" and not re.search(r"(?<![A-Z])G\s*0*4[12](?!\d)", w):
        return False, f"程序里有 {register} 但没有 G41 / G42 半径补偿，改了不起作用"
    return True, ""


def direction(register, axis, side) -> tuple[int | None, str]:
    """寄存器加大时尺寸怎么变（ADR-0282）：+1 变大、-1 变小、None 判不了（带原因）"""
    kind, _ = register_kind(register)
    if kind == "T" and axis == "X":
        return 1, ""                                          # 车床 X 磨损：外圆、内孔都随 X 加大而变大
    if kind == "D":
        if side == "outer":
            return 1, ""
        if side == "inner":
            return -1, ""
        return None, f"寄存器 {register} 是半径补偿：没写测的是外轮廓还是内孔 / 型腔，方向判不了"
    if kind in ("H", "T"):
        return None, f"寄存器 {register} 改的是 {axis} 向面的位置：尺寸变大还是变小要看量的是哪一面，方向判不了"
    return None, f"寄存器写法 {register!r} 认不出：方向判不了"


def check(prop, ctx: dict) -> tuple[str, list[dict]]:
    """返回 (结论, 发现)；结论 ∈ pass / unknown / error，发现 [{level, rule, text}]（rule 0 = 入口格式）"""
    f: list[dict] = []
    if not isinstance(prop, dict):
        return "error", [_f("error", 0, "提议不是对象")]
    for e in RC._validator("proposal").iter_errors(prop):
        f.append(_f("error", 0, f"提议格式不对：{'/'.join(map(str, e.absolute_path)) or '（顶层）'} {e.message}"))
    d = prop.get("delta_mm")
    if not _num(d):
        return "error", f + [_f("error", 0, f"改动量不是有限数：{d!r}")]
    limits = ctx.get("limits") or {}
    # 1 寄存器与轴
    reg = (ctx.get("registers") or {}).get(prop.get("register"))
    if reg is None:
        f.append(_f("error", 1, f"寄存器 {prop.get('register')} 不属于本工序用的刀"))
    elif prop.get("axis") != reg.get("axis"):
        f.append(_f("error", 1, f"寄存器 {prop.get('register')} 是 {reg.get('axis')} 向，提议写的是 {prop.get('axis')}"))
    else:
        used, why = register_used(prop.get("register"), ctx.get("program_text"))
        if used is False:
            f.append(_f("error", 1, why))
        elif used is None:
            f.append(_f("unknown", 1, why))
    # 2 依据
    devs = []
    for rid in prop.get("basis") or []:
        r = (ctx.get("records") or {}).get(rid)
        if r is None:
            f.append(_f("error", 2, f"依据记录 {rid} 不存在"))
            continue
        if RC.level(RC.validate(r, max_step_mm=limits.get("max_step_mm"))) == "error":
            f.append(_f("error", 2, f"依据记录 {rid} 校验不过"))
            continue
        same = (RC.get(r, "program.sha256") == ctx.get("program_sha256"), RC.get(r, "tool.id") == ctx.get("tool_id"),
                RC.get(r, "machine.id") == ctx.get("machine_id"))
        if not all(same):
            what = "、".join(w for w, ok in zip(("程序", "刀", "机床"), same) if not ok)
            f.append(_f("error", 2, f"依据记录 {rid} 不是本{what}的"))
            continue
        if RC.get(r, "tool.edge") != ctx.get("edge"):
            f.append(_f("error", 2, f"依据记录 {rid} 是刃口 {RC.get(r, 'tool.edge')} 的（本刃 {ctx.get('edge')}）：换刃后旧数据不能用来调"))
            continue
        m = _meas(r, ctx.get("feature"))
        if m is None:
            f.append(_f("unknown", 2, f"依据记录 {rid} 里找不到要用的测量项（多个测量项时要指明 feature）"))
            continue
        if not _num(m.get("U_mm")):
            f.append(_f("unknown", 2, f"依据记录 {rid} 的测量没有不确定度"))
        devs.append(m["measured_mm"] - 0.5 * (m["lower_mm"] + m["upper_mm"]))
    if not prop.get("basis"):
        f.append(_f("error", 2, "没有依据记录"))
    if not devs:
        return _level(f), f
    n = len(devs)
    mean = sum(devs) / n
    # 3 显著性：平均偏差要超过 k·σ/√n，否则是在追噪声
    k, sig = limits.get("k_sig"), ctx.get("sigma_z_mm")
    if not _num(k) or not _num(sig):
        f.append(_f("unknown", 3, "企业没配显著性系数 k 或没给过程标准差 σ：判不了是不是在追噪声"))
    elif abs(mean) <= k * sig / math.sqrt(n):
        f.append(_f("error", 3, f"{n} 件平均偏 {mean * 1000:+.1f} μm，不到 {k:g} 倍标准误 {sig / math.sqrt(n) * 1000:.1f} μm：调了只会加大波动"))
    # 4 方向与增益（直径 / 半径按寄存器约定换算；正负按补偿方式与特征内外，ADR-0282）
    if reg is not None:
        g = MODE_GAIN.get((reg.get("mode"), ctx.get("meas_mode")))
        sign, why = direction(prop.get("register"), prop.get("axis"), ctx.get("feature_side"))
        if g is None:
            f.append(_f("unknown", 4, f"寄存器 {prop.get('register')} 按直径还是半径、测得值是直径还是半径，没写全：增益换算不了"
                                      "（车床 X 向看机床文件 offsets.lathe_x_wear）"))
        elif sign is None:
            f.append(_f("unknown", 4, why))
        elif mean != 0:
            full = -mean * g * sign
            ratio = d / full
            if ratio <= 0:
                f.append(_f("error", 4, f"方向反了：偏差 {mean * 1000:+.1f} μm，应改 {full * 1000:+.1f} μm 方向，提议 {d * 1000:+.1f} μm"))
            elif ratio > GAIN_MAX + 1e-9:
                f.append(_f("error", 4, f"改多了：提议是一次补满的 {ratio:.2f} 倍（上限 {GAIN_MAX:g}；直径 / 半径弄混时正好是 2 或 0.5 倍）"))
    # 5 单步上限
    if not _num(limits.get("max_step_mm")):
        f.append(_f("unknown", 5, "企业没配刀补单步上限"))
    elif abs(d) > limits["max_step_mm"]:
        f.append(_f("error", 5, f"一次改 {d:+.4f} mm，超过上限 {limits['max_step_mm']:g} mm（单位写错？）"))
    # 6 累计上限
    tot = ctx.get("total_mm")
    if not _num(limits.get("max_total_mm")) or not _num(tot):
        f.append(_f("unknown", 6, "企业没配刀补累计上限，或没给寄存器当前累计值"))
    elif abs(tot + d) > limits["max_total_mm"]:
        f.append(_f("error", 6, f"累计磨损值将到 {tot + d:+.4f} mm，超过 {limits['max_total_mm']:g} mm：该换刃，不该再补"))
    return _level(f), f


def _level(f) -> str:
    ls = {x["level"] for x in f}
    return "error" if "error" in ls else ("unknown" if "unknown" in ls else "pass")

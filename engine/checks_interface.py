"""接口校验 C1–C3（实施细则第七节；ADR-0017、ADR-0020、ADR-0024、ADR-0025）。纯函数。"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

from engine import rules
from engine.result import FAIL, PASS, UNKNOWN, WARN, CheckResult, Finding, not_applicable
from engine.system import PortRef, System
from engine.values import nominal, text

_PORT_TYPES = Path(__file__).resolve().parent.parent / "schema" / "port-types"
CYL = {"mechanical.cyl_male", "mechanical.cyl_female"}
FLANGE = {"mechanical.flange"}
MOUNT = {"mechanical.mount_face"}
DIAMETER_TOL_MM = 1e-6  # 名义直径“相等”
PCD_TOL_MM = 0.05  # 分度圆直径允许偏差（实施细则 C3）


@cache
def connects_to(port_type: str) -> frozenset[str]:
    data = json.loads((_PORT_TYPES / f"{port_type}.schema.json").read_text(encoding="utf-8"))
    return frozenset(data.get("x-connects-to", []))


def _pair_ok(a: dict, b: dict, rigid: bool = False) -> tuple[bool, str]:
    """rigid：一边是结构件（刚体，“转动”“固定”随对方），不比运动方式（ADR-0142 第 7 节五）"""
    if b["type"] not in connects_to(a["type"]):
        return False, f"端口类型 {a['type']} 不能连接 {b['type']}"
    dirs = {a["dir"], b["dir"]}
    if "bidir" not in dirs and dirs != {"in", "out"}:
        return False, f"方向不匹配（{a['dir']} 与 {b['dir']}）"
    if rigid:
        return True, "类型、方向匹配（一边是结构件，不比运动方式）"
    if a.get("motion") != b.get("motion"):
        return False, f"运动方式不同（{a.get('motion')} 与 {b.get('motion')}）"
    return True, "类型、方向、运动方式匹配"


def rigid(system: System, a: PortRef, b: PortRef) -> bool:
    """连接的一边是结构件"""
    return any(system.instances[r.instance].get("category") == "structural" for r in (a, b))


def c1(system: System) -> CheckResult:
    """端口兼容：类型在可连接列表内；方向为 out→in 或含 bidir；motion 相同。"""
    if not system.connections:
        return not_applicable("C1", "系统中没有连接")
    res = CheckResult("C1")
    for a, b in system.connections:
        pa, pb = system.port(a), system.port(b)
        ok, msg = _pair_ok(pa, pb, rigid(system, a, b))
        status = PASS if ok else FAIL
        if ok and pa["type"] in ("mechanical.zero_point", "mechanical.t_slot"):
            # 零点、T 形槽（ADR-0177）：类型对了还要比两侧、系统、拉钉、位置或槽宽、槽距，缺数据判 unknown
            from engine.fixture.connect import check_t_slot, check_zero_point

            g = (check_zero_point if pa["type"] == "mechanical.zero_point" else check_t_slot)(pa, pb)
            status, msg = g.status, msg + "；" + g.message
        res.findings.append(Finding(status, f"{a} — {b}：{msg}", [str(a), str(b)]))
    return res


def _compatible_links(system: System, types: set[str]) -> list[tuple[PortRef, PortRef]]:
    """类型属于 types 且通过 C1 的连接（C1 不通过的连接由 C1 报告，这里不重复判定）。"""
    out = []
    for a, b in system.connections:
        pa, pb = system.port(a), system.port(b)
        if pa["type"] in types and pb["type"] in types and _pair_ok(pa, pb, rigid(system, a, b))[0]:
            out.append((a, b))
    return out


def _missing_link(system: System, start: tuple[str, str], goal: tuple[str, str],
                  types: set[str], what: str) -> Finding | None:
    """电机与减速器同在时，必须有 start → goal 的连接路径（可经转接件，ADR-0020）。"""
    many = system.too_many("servo_motor", "reducer")
    if many:
        return Finding(UNKNOWN, many)
    motor, reducer = system.one("servo_motor"), system.one("reducer")
    if motor is None or reducer is None:
        return None
    s, g = PortRef(motor, start[1]), PortRef(reducer, goal[1])
    if not (system.has_port(s) and system.has_port(g)):
        return Finding(UNKNOWN, f"缺少标准端口 {s} 或 {g}", [str(s), str(g)])
    if system.connected(s, g, types, lambda a, b: _pair_ok(a, b)[0]):
        return None
    return Finding(FAIL, f"缺少{what}：{s} 与 {g} 之间没有正确的连接（可经转接件；接错的连接见 C1）",
                   [str(s), str(g)])


# ---------------------------------------------------------------- C2


def _fit_finding(system: System, shaft: PortRef, bore: PortRef) -> Finding:
    """公差配合：一侧为轴承时查轴承配合推荐表（ADR-0017），否则查 ISO 286 配合表。"""
    ports = [str(shaft), str(bore)]
    s_sys = text(system.spec(shaft, "fit_system")) or "iso286"
    b_sys = text(system.spec(bore, "fit_system")) or "iso286"
    s_fit, b_fit = text(system.spec(shaft, "fit")), text(system.spec(bore, "fit"))
    if s_sys == "bearing" and b_sys == "bearing":
        return Finding(WARN, "轴承圈与轴承圈直接配合，配合表不适用，须人工确认", ports)
    if "bearing" in (s_sys, b_sys):
        ring_ref, mate_ref, mate_fit = (bore, shaft, s_fit) if b_sys == "bearing" else (shaft, bore, b_fit)
        ring = "inner" if system.port(ring_ref)["type"] == "mechanical.cyl_female" else "outer"
        load = "rotating" if system.port(ring_ref).get("motion") == "rotating" else "stationary"
        kind = text(system.instances[ring_ref.instance]["params"].get("bearing_kind"))
        d = nominal(system.spec(mate_ref, "diameter_mm"))  # 轴径取配合件的名义直径（ADR-0017）
        if mate_fit is None or kind is None or d is None:
            return Finding(UNKNOWN, "轴承配合缺少数据（配合件公差带、轴承类型或直径）", ports)
        classes = rules.bearing_fit_classes(ring, load, kind, d)
        if classes is None:
            return Finding(UNKNOWN, f"轴承配合推荐表未覆盖 {kind}、直径 {d:g} mm", ports)
        mate = "轴" if ring == "inner" else "轴承座"
        if mate_fit in classes:
            return Finding(PASS, f"{mate}公差带 {mate_fit} 在推荐范围 {sorted(classes)} 内（草稿规则表）", ports)
        return Finding(WARN, f"{mate}公差带 {mate_fit} 不在推荐范围 {sorted(classes)} 内（草稿规则表）", ports)
    if s_fit is None or b_fit is None:
        return Finding(UNKNOWN, "缺少公差带", ports)
    fit_class = rules.iso286_pairs().get((b_fit, s_fit))
    clamping = text(system.spec(bore, "clamping"))
    if fit_class == "clearance" and clamping == "press_fit":
        return Finding(FAIL, f"{b_fit}/{s_fit} 为间隙配合，不能压装（压装须过盈或过渡配合，ADR-0028）", ports)
    if fit_class:
        return Finding(PASS, f"{b_fit}/{s_fit} 为 {fit_class} 配合（草稿规则表）", ports)
    return Finding(WARN, f"{b_fit}/{s_fit} 不在配合表内，须人工确认（草稿规则表）", ports)


def _shaft_and_bore(system: System, a: PortRef, b: PortRef) -> tuple[PortRef, PortRef]:
    return (a, b) if system.port(a)["type"] == "mechanical.cyl_male" else (b, a)


def c2_link(system: System, a: PortRef, b: PortRef) -> list[Finding]:
    """一个圆柱配合连接的判定（不含“缺少连接”检查）。"""
    out: list[Finding] = []
    shaft, bore = _shaft_and_bore(system, a, b)
    ports = [str(shaft), str(bore)]
    ds, db = nominal(system.spec(shaft, "diameter_mm")), nominal(system.spec(bore, "diameter_mm"))
    accepted = system.spec(bore, "accepted_diameter_range_mm")
    lo_hi = (accepted.get("min"), accepted.get("max")) if accepted else (None, None)
    if ds is None or db is None:
        out.append(Finding(UNKNOWN, f"{shaft} — {bore}：缺少名义直径", ports))
    elif abs(ds - db) > DIAMETER_TOL_MM:
        if None not in lo_hi and lo_hi[0] <= ds <= lo_hi[1]:
            out.append(Finding(WARN, f"轴径 {ds:g} mm ≠ 孔径 {db:g} mm，在可换轴套范围 "
                                              f"{lo_hi[0]:g}–{lo_hi[1]:g} mm 内，须选配轴套", ports))
        else:
            out.append(Finding(FAIL, f"轴径 {ds:g} mm ≠ 孔径 {db:g} mm", ports))
    else:
        out.append(Finding(PASS, f"直径 {ds:g} mm 相等", ports))
    out.append(_fit_finding(system, shaft, bore))
    sf, bf = text(system.spec(shaft, "feature")), text(system.spec(bore, "feature"))
    clamping = text(system.spec(bore, "clamping"))
    bearing_bore = text(system.spec(bore, "fit_system")) == "bearing"
    if clamping is None and bearing_bore:
        pass  # 轴承内圈的紧固方式由装配设计决定，此项不适用（ADR-0024）
    elif sf is None or bf is None or clamping is None:
        out.append(Finding(UNKNOWN, "缺少轴、孔形式或紧固方式", ports))
    else:
        result, reason = rules.clamping_matrix().get((sf, bf, clamping), (UNKNOWN, "兼容矩阵未覆盖"))
        msg = f"轴 {sf} / 孔 {bf} / 紧固 {clamping}" + (f"：{reason}" if reason else "：兼容")
        out.append(Finding(result, msg + "（草稿规则表）", ports))
    if sf == "keyed" and bf == "keyed":  # 只有一侧有键时由兼容矩阵判定
        ks, kb = nominal(system.spec(shaft, "key_width_mm")), nominal(system.spec(bore, "key_width_mm"))
        if ks is None or kb is None:
            out.append(Finding(UNKNOWN, "缺少键宽", ports))
        elif abs(ks - kb) > DIAMETER_TOL_MM:
            out.append(Finding(FAIL, f"键宽 {ks:g} mm ≠ {kb:g} mm", ports))
        else:
            out.append(Finding(PASS, f"键宽 {ks:g} mm 相等", ports))
    return out


def c2(system: System) -> CheckResult:
    """圆柱配合：直径相等；公差配对；形式与紧固方式兼容；有键时键宽相等。"""
    res = CheckResult("C2")
    for a, b in _compatible_links(system, CYL):
        res.findings += c2_link(system, a, b)
    missing = _missing_link(system, ("motor", "shaft"), ("reducer", "input_bore"), CYL, "电机轴到减速器输入孔的连接")
    if missing:
        res.findings.append(missing)
    if not res.findings:
        return not_applicable("C2", "系统中没有圆柱配合连接")
    return res


# ---------------------------------------------------------------- C3


def c3_link(system: System, a: PortRef, b: PortRef) -> list[Finding]:
    """一个法兰连接的判定（不含“缺少连接”检查）。"""
    out: list[Finding] = []
    ports = [str(a), str(b)]
    pa, pb = system.port(a)["spec"], system.port(b)["spec"]
    da, db = nominal(pa.get("pcd_mm")), nominal(pb.get("pcd_mm"))
    if da is None or db is None:
        out.append(Finding(UNKNOWN, "缺少分度圆直径", ports))
    elif abs(da - db) > PCD_TOL_MM + 1e-9:
        out.append(Finding(FAIL, f"分度圆 {da:g} mm 与 {db:g} mm 相差超过 {PCD_TOL_MM} mm",
                                    ports, abs(da - db), PCD_TOL_MM, "mm"))
    else:
        out.append(Finding(PASS, f"分度圆 {da:g} mm 一致", ports))
    na, nb = nominal(pa.get("hole_count")), nominal(pb.get("hole_count"))
    if na is None or nb is None:
        out.append(Finding(UNKNOWN, "缺少孔数", ports))
    elif na != nb:
        out.append(Finding(FAIL, f"孔数 {na:g} ≠ {nb:g}", ports))
    else:
        out.append(Finding(PASS, f"孔数 {na:g} 相等", ports))
    out.append(_holes(a, pa, b, pb))
    out.append(_pilot(a, pa, b, pb))
    return out


def _mount_holes(spec: dict) -> dict:
    """安装面没有 hole_kind 字段：写了螺纹算螺纹孔，写了孔径算通孔"""
    kind = "threaded" if spec.get("thread") else ("through" if spec.get("hole_diameter_mm") else None)
    return {**spec, "hole_kind": {"value": kind}} if kind else spec


def c3_mount_link(system: System, a: PortRef, b: PortRef) -> list[Finding]:
    """一个安装面（矩形孔位）连接：孔数、两向孔距（两向对调也算对上）、孔径（ISO 273），ADR-0142 第 7 节五。"""
    ports = [str(a), str(b)]
    pa, pb = system.port(a)["spec"], system.port(b)["spec"]
    out: list[Finding] = []
    ka, kb = text(pa.get("pattern")), text(pb.get("pattern"))
    if ka is None or kb is None:
        return [Finding(UNKNOWN, "缺少孔位形式", ports)]
    if ka != kb:
        return [Finding(FAIL, f"孔位形式不同（{ka} 与 {kb}）", ports)]
    na, nb = nominal(pa.get("hole_count")), nominal(pb.get("hole_count"))
    if na is None or nb is None:
        out.append(Finding(UNKNOWN, "缺少孔数", ports))
    elif na != nb:
        out.append(Finding(FAIL, f"孔数 {na:g} ≠ {nb:g}", ports))
    else:
        out.append(Finding(PASS, f"孔数 {na:g} 相等", ports))
    xa, ya = nominal(pa.get("pitch_x_mm")), nominal(pa.get("pitch_y_mm"))
    xb, yb = nominal(pb.get("pitch_x_mm")), nominal(pb.get("pitch_y_mm"))
    if ka != "rect":
        out.append(Finding(UNKNOWN, f"孔位形式 {ka} 还不会比对孔距，请人工核对", ports))
    elif None in (xa, ya, xb, yb):
        out.append(Finding(UNKNOWN, "缺少孔距", ports))
    else:
        same = abs(xa - xb) <= PCD_TOL_MM + 1e-9 and abs(ya - yb) <= PCD_TOL_MM + 1e-9
        swap = abs(xa - yb) <= PCD_TOL_MM + 1e-9 and abs(ya - xb) <= PCD_TOL_MM + 1e-9
        if same or swap:
            out.append(Finding(PASS, f"孔距 {xa:g} × {ya:g} mm 一致" + ("（两向对调）" if swap and not same else ""),
                               ports))
        else:
            out.append(Finding(FAIL, f"孔距 {xa:g} × {ya:g} mm 与 {xb:g} × {yb:g} mm 对不上（容差 {PCD_TOL_MM} mm）",
                               ports))
    out.append(_holes(a, _mount_holes(pa), b, _mount_holes(pb)))
    return out


def c3(system: System) -> CheckResult:
    """法兰配合：分度圆、孔数、孔径（ISO 273 中等系列）、止口；安装面：孔数、孔距、孔径（ADR-0142 第 7 节五）。"""
    res = CheckResult("C3")
    for a, b in _compatible_links(system, FLANGE):
        res.findings += c3_link(system, a, b)
    for a, b in _compatible_links(system, MOUNT):
        res.findings += c3_mount_link(system, a, b)
    missing = _missing_link(system, ("motor", "mount_flange"), ("reducer", "motor_flange"), FLANGE,
                            "电机法兰到减速器电机法兰的连接")
    if missing:
        res.findings.append(missing)
    if not res.findings:
        return not_applicable("C3", "系统中没有法兰连接")
    return res


def _holes(a: PortRef, pa: dict, b: PortRef, pb: dict) -> Finding:
    ports = [str(a), str(b)]
    ka, kb = text(pa.get("hole_kind")), text(pb.get("hole_kind"))
    if ka is None or kb is None:
        return Finding(UNKNOWN, "缺少孔的形式（通孔 / 螺纹孔）", ports)
    if ka == kb == "through":
        return Finding(PASS, "两侧均为通孔，用螺栓螺母连接", ports)
    if ka == kb == "threaded":
        return Finding(WARN, "两侧都是螺纹孔，须用双头螺柱或改为通孔（ADR-0025）", ports)
    thread_side, hole_side = (pa, pb) if ka == "threaded" else (pb, pa)
    thread, hole = text(thread_side.get("thread")), nominal(hole_side.get("hole_diameter_mm"))
    if thread is None or hole is None:
        return Finding(UNKNOWN, "缺少螺纹规格或通孔直径", ports)
    base = thread.split("x")[0]
    need = rules.iso273_medium().get(base)
    if need is None:
        return Finding(UNKNOWN, f"ISO 273 表中没有 {base}", ports)
    if hole + 1e-9 >= need:
        return Finding(PASS, f"通孔 {hole:g} mm ≥ {base} 中等系列间隙孔 {need:g} mm（草稿规则表）", ports)
    return Finding(FAIL, f"通孔 {hole:g} mm < {base} 中等系列间隙孔 {need:g} mm（草稿规则表）", ports,
                   need, hole, "mm")


def _pilot(a: PortRef, pa: dict, b: PortRef, pb: dict) -> Finding:
    ports = [str(a), str(b)]
    ha = "pilot_diameter_mm" in pa or "pilot_kind" in pa  # 写了任一止口字段即视为有止口，缺的另一项判 unknown
    hb = "pilot_diameter_mm" in pb or "pilot_kind" in pb
    if not ha and not hb:
        return Finding(WARN, "两侧都没有止口，定位靠螺栓，须确认同轴度", ports)
    if ha != hb:
        return Finding(WARN, "只有一侧有止口，无法止口定位", ports)
    ka, kb = text(pa.get("pilot_kind")), text(pb.get("pilot_kind"))
    da, db = nominal(pa.get("pilot_diameter_mm")), nominal(pb.get("pilot_diameter_mm"))
    if ka is None or kb is None or da is None or db is None:
        return Finding(UNKNOWN, "缺少止口形式或直径", ports)
    if {ka, kb} != {"male", "female"}:
        return Finding(FAIL, f"止口须一凸一凹（现为 {ka} 与 {kb}）", ports)
    if abs(da - db) > DIAMETER_TOL_MM:
        return Finding(FAIL, f"止口直径 {da:g} mm ≠ {db:g} mm", ports)
    return Finding(PASS, f"止口一凸一凹，直径 {da:g} mm 相等", ports)


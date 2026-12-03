"""模板关节换成“伺服电机 + 减速器”成套（ADR-0142 第 11 节）。

- 需求照第 9 节二（template_load.need：MuJoCo 重力力矩），换成选型需求交给 engine/compose 与 engine/validate（11 项），
  不另写规则；
- 推荐：compose_chain 列出没有一项不通过的组合，最多 10 组，排序照 ADR-0029；
- 自己挑：给定电机、减速器，驱动器、转接件按同一规则配，不通过的也判；
- 成套记成 {电机、减速器、驱动器、转接件 id}，按尺寸生成的转接件打开时按两侧端口重新生成（不存进文档以外的地方）。

除 template_load.need 用到 MuJoCo 外是纯函数。
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterable, Mapping

from engine import adapters as adapters_mod
from engine.adapters import AdapterError
from engine.compose import compose_chain
from engine.result import FAIL, NA, UNKNOWN, worst
from engine.values import capacity
from freecad_addon.core import template_load as L

TOP = 10
GENERATED = "adapter.fap-generated."
PARTS = ("motor", "reducer", "drive", "sleeve", "plate")


def _ok(c: Mapping) -> bool:
    return c.get("status", "active") == "active"


def library_parts(components: Iterable[dict]) -> list[dict]:
    """组合用得到的库里零件：电机、减速器、驱动器、转接件"""
    return [c for c in components if c.get("category") in ("servo_motor", "reducer", "drive", "adapter") and _ok(c)]


def motors(components: Iterable[dict]) -> list[dict]:
    return sorted((c for c in components if c.get("category") == "servo_motor" and _ok(c)), key=lambda c: c["id"])


def reducers(components: Iterable[dict]) -> list[dict]:
    return sorted((c for c in components if c.get("category") == "reducer" and _ok(c)), key=lambda c: c["id"])


def _mass(ids: Iterable[str], lookup: Mapping[str, dict]) -> float | None:
    """电机 + 转接件 + 减速器的质量（驱动器装在电柜里，不算）；有一个没登记就是 None"""
    total = 0.0
    for cid in ids:
        m = capacity((lookup.get(cid) or {}).get("params", {}).get("mass_kg"))
        if m is None:
            return None
        total += m
    return total


def _label(lookup: Mapping[str, dict], cid: str | None) -> str:
    return "" if cid is None else (lookup.get(cid) or {}).get("model", cid)


def summary(parts: Mapping[str, str], lookup: Mapping[str, dict]) -> str:
    """一行写法：电机 + 减速器（转接件）"""
    s = f"{_label(lookup, parts.get('motor'))} + {_label(lookup, parts.get('reducer'))}"
    extra = [_label(lookup, parts[k]) for k in ("sleeve", "plate") if parts.get(k)]
    return s + (f"（{'、'.join(extra)}）" if extra else "")


def _result(n: L.Need, cand, lookup: dict) -> dict:
    report = copy.deepcopy(cand.report)
    checks = report["checks"]
    if n.peak_nm is None:        # 力矩需求不知道：C5 不是“不适用”，是待确认（第 11 节二 3）
        for i, c in enumerate(checks):
            if c["check"] == "C5":
                checks[i] = {"check": "C5", "status": UNKNOWN, "message": f"峰值扭矩：力矩需求不知道（{n.reason}）"}
    overall = worst(c["status"] for c in checks)
    parts = {c["instance"]: c["component"] for c in cand.system["components"]}
    for g in cand.generated:
        lookup.setdefault(g["id"], g)
    body = [parts[k] for k in ("motor", "sleeve", "plate", "reducer") if parts.get(k)]
    drive = f"；驱动器 {_label(lookup, parts['drive'])}（装在电柜里，3D 不画）" if parts.get("drive") else ""
    return {
        "overall": UNKNOWN if overall == NA else overall,
        "checks": checks,
        "system": copy.deepcopy(cand.system),
        "parts": parts,
        "generated": [g["id"] for g in cand.generated],
        "mass_kg": _mass(body, lookup),
        "model": summary(parts, lookup),
        "note": (L.NOTE + "；组合的质量没算进模型，这个关节以内的关节需求会偏小" if n.peak_nm is not None
                 else f"力矩需求不知道：{n.reason}") + drive,
        "need": {"cont_nm": n.cont_nm, "peak_nm": n.peak_nm, "worst": n.worst, "payload_kg": n.payload_kg,
                 "forcerange_nm": n.forcerange_nm},
    }


def recommend(n: L.Need, components: Iterable[dict], safety_factor: float = 1.2,
              speed_rpm: float | None = None, top: int = TOP) -> tuple[list[dict], int]:
    """推荐的组合（没有一项不通过的，最多 top 组，ADR-0029 排序）与试过的电机 × 减速器组数"""
    lib = library_parts(components)
    lookup = {c["id"]: c for c in lib}
    req = L.requirement(n, safety_factor, speed_rpm)
    cands = compose_chain(req, lib, top_n=top, include_unknown=True, generate_adapters=True)
    tried = len(motors(lib)) * len(reducers(lib))
    return [_result(n, c, lookup) for c in cands], tried


def judge_pair(n: L.Need, motor: dict, reducer: dict, components: Iterable[dict], safety_factor: float = 1.2,
               speed_rpm: float | None = None) -> dict:
    """自己挑的电机 + 减速器：驱动器、转接件按推荐的规则配，不通过的也判。接不上（转接件也生成不了）时
    结论不通过，理由写明。"""
    lib = library_parts(components)
    others = [c for c in lib if c.get("category") in ("drive", "adapter")]
    lookup = {c["id"]: c for c in lib}
    lookup.update({motor["id"]: motor, reducer["id"]: reducer})
    req = L.requirement(n, safety_factor, speed_rpm)
    cands = compose_chain(req, [motor, reducer, *others], top_n=1, include_unknown=True, include_fail=True,
                          generate_adapters=True)
    if not cands:
        if not any(c.get("category") == "drive" for c in others):
            status, why = UNKNOWN, "库里没有驱动器，判不了"
        else:
            errs = []
            for make in (adapters_mod.sleeve, adapters_mod.plate):
                try:
                    make(motor, reducer)
                except AdapterError as exc:
                    errs.append(str(exc))
            status = FAIL
            why = "接不上：库里没有合适的轴套或转接板，按尺寸也生成不了" + (f"（{'；'.join(errs)}）" if errs else "")
        return {"overall": status, "checks": [], "system": None, "parts": {"motor": motor["id"], "reducer": reducer["id"]},
                "generated": [], "mass_kg": None, "model": summary({"motor": motor["id"], "reducer": reducer["id"]}, lookup),
                "note": why, "need": {}}
    return _result(n, cands[0], lookup)


def judge_saved(n: L.Need, system: Mapping, resolve: Callable[[str], dict | None], safety_factor: float = 1.2,
                speed_rpm: float | None = None) -> dict:
    """存在文档里的一套重新判（打开时、转关节后）：零件按 id 找，生成的转接件按两侧端口重新生成；
    找不到任何一个 → 待确认，理由写是哪个（第 11 节四）"""
    from engine.validate import validate

    comps, missing = regenerate(system, resolve)
    parts = {c["instance"]: c["component"] for c in system["components"]}
    if missing:
        return {"overall": UNKNOWN, "checks": [], "system": dict(system), "parts": parts, "generated": [],
                "mass_kg": None, "model": summary(parts, {}),
                "note": f"零件库里没有这个零件（{'、'.join(missing)}），结论待确认", "need": {}}
    sysd = {"id": "template-set", "components": system["components"], "connections": system["connections"],
            "requirement": L.requirement(n, safety_factor, speed_rpm)}

    class _Cand:                      # 与 compose 的方案同样的形状，好用同一个 _result
        pass

    cand = _Cand()
    cand.system = sysd
    cand.report = validate(sysd, comps.get)
    cand.generated = [c for c in comps.values() if c["id"].startswith(GENERATED)]
    return _result(n, cand, dict(comps))


def regenerate(system: Mapping, resolve: Callable[[str], dict | None]) -> tuple[dict[str, dict], list[str]]:
    """一套里的零件：库里找；按尺寸生成的转接件按电机、减速器重新生成（生成出来的 id 必须和存的一样）。
    返回 (id → 零件, 找不到的 id)"""
    parts = {c["instance"]: c["component"] for c in system["components"]}
    got: dict[str, dict] = {}
    missing = []
    for inst, cid in parts.items():
        comp = resolve(cid)
        if comp is None and cid.startswith(GENERATED) and inst in ("sleeve", "plate"):
            motor, reducer = resolve(parts.get("motor", "")), resolve(parts.get("reducer", ""))
            if motor is not None and reducer is not None:
                try:
                    comp = (adapters_mod.sleeve if inst == "sleeve" else adapters_mod.plate)(motor, reducer)
                except AdapterError:
                    comp = None
                if comp is not None and comp["id"] != cid:
                    comp = None
        if comp is None:
            missing.append(cid)
        else:
            got[cid] = comp
    return got, missing


def mechanical_system(system: Mapping) -> dict:
    """3D 用：去掉驱动器（装在电柜里，不画）与电气连接"""
    keep = {c["instance"] for c in system["components"] if c["instance"] != "drive"}
    return {"id": system.get("id", "set"), "requirement": system.get("requirement", {}),
            "components": [c for c in system["components"] if c["instance"] in keep],
            "connections": [c for c in system["connections"]
                            if c["a"].split(".")[0] in keep and c["b"].split(".")[0] in keep]}

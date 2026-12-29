"""给人看的选型结论（ADR-0319）。纯函数；不改任何校验判定，只把“待确认”分清是按图订货还是真缺数据。"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from engine.custom import custom_requirements
from engine.result import FAIL, PASS, UNKNOWN, WARN

ORDER = "order"
TEXT = {PASS: ("通过", "Pass"), WARN: ("通过（有提醒）", "Pass with remarks"), FAIL: ("不通过", "Fail"),
        ORDER: ("通过，法兰按图订货", "Pass, order the flange to the drawing"),
        UNKNOWN: ("缺数据，待确认", "Data missing, to be confirmed")}


def _unknown_findings(report: Mapping) -> list[tuple[str, dict]]:
    out = []
    for c in report.get("checks") or []:
        if c.get("status") != UNKNOWN:
            continue
        out += [(c["check"], f) for f in c.get("findings") or [c] if f.get("status") == UNKNOWN]
    return out


def classify(report: Mapping, system: Mapping, resolve: Callable[[str], dict | None]) -> dict:
    """{"key", "text", "text_en", "order": [定制要求], "missing": [{check, message, ports}]}

    order：没有不通过，所有 unknown 都在“按配套件定制”的连接上，而且配套件一侧的数据齐（定制要求没有缺项）。"""
    key = report.get("overall", UNKNOWN)
    reqs, missing = [], []
    if key == UNKNOWN:
        custom = {f"{r['instance']}.{r['port']}": r for r in custom_requirements(system, resolve)}
        for check, f in _unknown_findings(report):
            ports = list(f.get("ports") or [])
            hit = next((custom[p] for p in ports if p in custom), None)
            if hit is None:
                missing.append({"check": check, "message": f.get("message", ""), "ports": ports})
            elif hit not in reqs:
                reqs.append(hit)
        for r in reqs:
            if r["missing"]:
                missing.append({"check": "C3", "message": f"{r['mate']['model']} 的 {r['mate']['port']} 缺：{'、'.join(r['missing'])}",
                                "ports": [f"{r['instance']}.{r['port']}"]})
        if reqs and not missing:
            key = ORDER
    return {"key": key, "text": TEXT.get(key, (key, key))[0], "text_en": TEXT.get(key, (key, key))[1],
            "order": reqs if key == ORDER else [], "missing": missing}

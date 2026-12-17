"""问渠质量服务器的客户端（ADR-0265）：问渠 CAM 推送放行程序等。

地址和令牌用问渠 CAD 的“质量服务器”设置（参数组 Mod/WenQuest 的 QualityServer、QualityToken；环境变量
WQO_TOKEN 优先），与图纸特性推送（wenquest-cad 38c）共用一个设置；令牌要带 cam:send 范围。
每次发送的请求摘要与回答追加到作业旁的 <作业名>.cam-quality.jsonl（企业数据，不进仓库）。
"""

from __future__ import annotations

import datetime as dt
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

PARAM_PATH = "User parameter:BaseApp/Preferences/Mod/WenQuest"


class QualityError(RuntimeError):
    pass


def server() -> tuple[str, str]:
    url, token = "", ""
    try:
        import FreeCAD

        p = FreeCAD.ParamGet(PARAM_PATH)
        url, token = p.GetString("QualityServer", ""), p.GetString("QualityToken", "")
    except ImportError:                       # 不在 FreeCAD 里（测试、命令行）：只看环境变量
        url = os.environ.get("WQO_URL", "")
    return url.strip().rstrip("/"), (os.environ.get("WQO_TOKEN") or token).strip()


def call(method: str, path: str, body: dict | None = None, *, opener=None, url: str | None = None,
         token: str | None = None) -> dict:
    """发一次请求，返回服务器回答（JSON）。服务器拒收时把它给的理由原样报出来。"""
    su, st = server()
    url, token = (url or su), (token or st)
    if not url or not token:
        raise QualityError("先在“质量服务器”里填地址和接口令牌（令牌要带 cam:send）")
    req = urllib.request.Request(url + path, method=method,
                                 data=json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None,
                                 headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        with (opener or urllib.request.urlopen)(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:2000]
        raise QualityError(f"质量服务器拒收（{e.code}）：{detail}") from e
    except urllib.error.URLError as e:
        raise QualityError(f"连不上质量服务器 {url}：{e.reason}") from e


def _log(log: Path | None, entry: dict) -> None:
    if log is None:
        return
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"time": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), **entry}, ensure_ascii=False) + "\n")


def send_program(doc: dict, *, log: Path | None = None, opener=None) -> dict:
    """放行程序（wqo-cam-program/1）→ POST /api/integration/v1/programs；回答含 program_id、status、duplicate。"""
    ans = call("POST", "/api/integration/v1/programs", doc, opener=opener)
    _log(log, {"what": "program", "item_code": doc.get("item_code"), "program_no": doc.get("program_no"),
               "program_sha256": doc.get("program_sha256"), "answer": ans})
    return ans


def send_operations(doc: dict, *, log: Path | None = None, opener=None) -> dict:
    """工序表与特性对应（wqo-cam-operations/1）→ POST /api/integration/v1/operations；
    回答含 table_id、duplicate、每个特性的对应、counts、list_check。"""
    ans = call("POST", "/api/integration/v1/operations", doc, opener=opener)
    _log(log, {"what": "operations", "item_code": doc.get("item_code"),
               "operations": [o["operation"] for o in doc.get("operations") or []],
               "characteristics": len(doc.get("characteristics") or []), "answer": ans})
    return ans


# ---------------------------------------------------------------- 65c 刀补提议与首件

def measurements(item_code: str, characteristic: str, *, opener=None) -> dict:
    """质量服务器记下的这个特性的实测值（GET /api/integration/v1/measurements）：values = [record, date, value, min, max]。"""
    q = urllib.parse.urlencode({"item": item_code, "characteristic": characteristic})
    return call("GET", "/api/integration/v1/measurements?" + q, opener=opener)


def send_offset(doc: dict, *, log: Path | None = None, opener=None) -> dict:
    """刀补提议（wqo-cam-offset/1）→ POST /api/integration/v1/offsets；回答是质量一侧记下的提议（id、status、failed、unknown）。"""
    ans = call("POST", "/api/integration/v1/offsets", doc, opener=opener)
    _log(log, {"what": "offset", "item_code": doc.get("item_code"), "machine": doc.get("machine"), "tool": doc.get("tool"),
               "register": doc.get("register"), "axis": doc.get("axis"), "delta_mm": doc.get("delta_mm"),
               "drafted_by": doc.get("drafted_by"), "checks": {c["no"]: c["result"] for c in doc.get("checks") or []},
               "answer": {k: ans.get(k) for k in ("id", "status", "failed", "unknown")}})
    return ans


def approved_offsets(machine: str, *, opener=None) -> list[dict]:
    """批准了、还没上机床的提议（GET /api/integration/v1/offsets?machine_id=…）；没批的不会在这里。"""
    q = urllib.parse.urlencode({"machine_id": machine})
    return call("GET", "/api/integration/v1/offsets?" + q, opener=opener).get("offsets") or []


def offset_applied(offset_id: int, record_id: str, *, log: Path | None = None, opener=None) -> dict:
    """人在机床上改完刀补后，回报写下的加工记录号（cam-record/1 的 id）。问渠 CAM 自己不写机床。"""
    ans = call("POST", f"/api/integration/v1/offsets/{int(offset_id)}/applied", {"record_id": record_id}, opener=opener)
    _log(log, {"what": "offset_applied", "offset_id": int(offset_id), "record_id": record_id,
               "answer": {k: ans.get(k) for k in ("id", "status", "applied_record")}})
    return ans


def send_first_piece(doc: dict, *, log: Path | None = None, opener=None) -> dict:
    """首件（换刀、换程序、换夹具）→ POST /api/integration/v1/first-piece；同一变更已开着的不会重复开（duplicate）。"""
    ans = call("POST", "/api/integration/v1/first-piece", doc, opener=opener)
    _log(log, {"what": "first_piece", **doc, "answer": {k: ans.get(k) for k in ("id", "status", "duplicate")}})
    return ans


# ---------------------------------------------------------------- 65d 在机测量结果

def send_probe_results(doc: dict, *, log: Path | None = None, opener=None) -> dict:
    """一件的测头结果（wqo-probe-results/1）→ POST /api/integration/v1/probe-results；质量人员确认后才算数。"""
    ans = call("POST", "/api/integration/v1/probe-results", doc, opener=opener)
    _log(log, {"what": "probe_results", "item_code": doc.get("item_code"), "operation": doc.get("operation"),
               "part_serial": doc.get("part_serial"), "program_sha256": doc.get("program_sha256"),
               "results": {r["characteristic"]: r["value"] for r in doc.get("results") or []},
               "answer": {k: ans.get(k) for k in ("id", "status")}})
    return ans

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

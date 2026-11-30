"""问渠CAM 安全底线第 1 条（ADR-0104）：“有一项不通过”不出程序——整机仿真通过、但工艺检查有错误（例如快移切进工件），正式程序也不出。
2026-11-30 收尾全量检查时发现以前只看整机仿真的结论（ADR-0106 F1）。"""

from __future__ import annotations

from analysis import cam
from tests import test_cam_post_q5 as Q5
from tests.verification import record_verdict


def _run(prog, post="fanuc"):
    r = cam.run({"mode": "program", "machine": "EX-VMC", "program": prog, "stock": {"box": [0, 0, 100, 60], "height": 40},
                 "machine_sim": Q5.MSIM_MILL, "post": post})
    return r["data"]["programs"][0]


def test_process_error_blocks_release():
    """开槽前快移直接下到 Z−3（切进工件）：报“快移撞到工件”，正式程序不出，并写明原因；同一程序改成进给下刀就能出"""
    prog = Q5._mill_prog()
    slot = prog["ops"][0]["moves"]
    slot[1] = {**slot[1], "t": "rapid"}
    slot[1].pop("f", None)
    p = _run(prog)
    errs = [c["text"] for c in p["checks"] if c["level"] == "error"]
    assert any("快移" in e for e in errs) and p["machine_sim"]["status"] != "error"
    assert p["release"] is None and any("安全底线第 1 条" in e for e in errs)
    assert _run(Q5._mill_prog())["release"] is not None
    record_verdict(("安全底线：整机仿真通过但工艺检查有错误（快移切进工件），正式程序不出",
                    "Safety baseline: machine simulation passes but a process check fails (rapid into the workpiece) — no released program"),
                   "error", "error")

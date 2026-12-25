# -*- coding: utf-8 -*-
"""刀具管理的接口（本仓库 ADR-0319 第一期），由 hub/enterprise_api.py 挂上。网页“刀具管理”页、问渠CAM、车间终端共用。"""
from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import Response

from hub import tooling as TM


def mount(app, H, A, user_of):
    r = APIRouter()

    def call(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except TM.ToolingError as e:
            raise HTTPException(400, str(e)) from None

    def csv(text, name):
        return Response("\ufeff" + text, media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="{}"'.format(name)})

    @r.get("/api/tooling")
    def overview(u=Depends(user_of)):
        o = TM.overview(H.db, u["mode"])
        o["assemblies"] = TM.assemblies(H.db, u["mode"])
        o["instances"] = TM.instances(H.db, u["mode"])
        o["instance_states"] = TM.INSTANCE_STATES
        o["instance_actions"] = TM.ACTION_CN
        o["can_adjust"] = bool(u.get("teacher")) or u.get("role") == "manager"
        return o

    @r.post("/api/tooling/components")
    def save_component(body: dict = Body(...), u=Depends(user_of)):
        return call(TM.save_component, H.db, u["mode"], body, A.who(u))

    @r.get("/api/tooling/moves")
    def moves(item_code: str = "", limit: int = 200, u=Depends(user_of)):
        return TM.moves(H.db, u["mode"], item_code or None, max(1, min(int(limit), 5000)))

    @r.post("/api/tooling/moves")
    def record(body: dict = Body(...), u=Depends(user_of)):
        if body.get("kind") == "adjust" and not (u.get("teacher") or u.get("role") == "manager"):
            raise HTTPException(403, "盘点调整要管理员或经理角色")
        return call(TM.record, H.db, H.ai, u["mode"], body, A.who(u), role=u.get("role"))

    @r.post("/api/tooling/reorder")
    def reorder(u=Depends(user_of)):
        out = TM.draft_reorder(H.db, H.ai, u["mode"], A.who(u), role=u.get("role"))
        if out is None:
            raise HTTPException(400, "没有低于最低库存的刀具零件")
        return out

    @r.post("/api/tooling/import/cam")
    def import_cam(body: dict = Body(...), u=Depends(user_of)):
        if not isinstance(body.get("tools"), list):
            raise HTTPException(400, "不是问渠CAM 刀具库文件（缺 tools）")
        return call(TM.import_cam, H.db, u["mode"], body, A.who(u))

    @r.post("/api/tooling/assemblies")
    def save_assembly(body: dict = Body(...), u=Depends(user_of)):
        return call(TM.save_assembly, H.db, u["mode"], body)

    @r.post("/api/tooling/instances")
    def add_instance(body: dict = Body(...), u=Depends(user_of)):
        return call(TM.add_instance, H.db, u["mode"], body.get("barcode"), body.get("assembly"), body.get("life_min"))

    @r.get("/api/tooling/instances/{barcode}")
    def get_instance(barcode: str, u=Depends(user_of)):
        x = TM.instance(H.db, u["mode"], barcode)
        if x is None:
            raise HTTPException(404, "没有这个条码")
        return x

    @r.post("/api/tooling/instances/{barcode}/{action}")
    def act(barcode: str, action: str, body: dict = Body(default={}), u=Depends(user_of)):
        kw = {k: body.get(k) for k in ("machine", "pocket", "used_min") if body.get(k) not in (None, "")}
        return call(TM.act_instance, H.db, u["mode"], barcode, action, A.who(u), **kw)

    @r.get("/api/tooling/export/components.csv")
    def export_components(u=Depends(user_of)):
        return csv(TM.csv_components(TM.components(H.db, u["mode"]), TM.stock(H.db, u["mode"])), "tool-components.csv")

    @r.get("/api/tooling/export/moves.csv")
    def export_moves(u=Depends(user_of)):
        return csv(TM.csv_moves(list(reversed(TM.moves(H.db, u["mode"], None, 100000)))), "tool-moves.csv")

    app.include_router(r)

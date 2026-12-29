# -*- coding: utf-8 -*-
"""刀具管理（本仓库 ADR-0323 第一期）：刀具零件、组装、个体（条码）、库存流水、补货，接 ERP 与问渠CAM 刀具库。

- 刀具零件（tool_component）：刀片、整体刀、刀体、刀柄、夹头、拉钉、延长杆、其他；物料编码与 ERP 物料一致。
- 库存分三处：刀具库（crib）、车间在用（use）、修磨（regrind）；数量由流水（tool_move）累加，流水只增不改。
- 刀具组装（tool_assembly）：几个零件组成一把能上机床的刀，可带问渠CAM 刀具定义（cam-tool/1，含刀柄外形）。
- 刀具个体（tool_instance）：一把组装好的刀的实物，条码扫一下找到它；记状态、在哪台机床、已用切削时间、修磨次数。
  第一期个体只跟踪位置与状态，不另扣零件库存（零件领用照常记流水）。
- ERP：每笔流水生成一条库存移动提议（tool_move，记账即确认），桥接在 ERPNext 建物料（没有的话）和库存移动单；
  补货起草请购提议（tool_reorder），人确认后桥接建请购单。没接 ERP 时提议无人执行，本地流水照样是账。
- 不编数：单价、最低库存、补货量、寿命没填就空着，补货、金额不算并写明。

纯函数（不碰数据库）：check_component、balances、plan_move、reorder_rows、from_cam_library、csv_*；其余读写数据库。
"""
import csv
import datetime as dt
import io
import json
import re

KINDS = {"insert": "刀片", "solid": "整体刀", "body": "刀体", "holder": "刀柄", "collet": "夹头", "pull_stud": "拉钉",
         "extension": "延长杆", "other": "其他"}
PLACES = {"crib": "刀具库", "use": "车间在用", "regrind": "修磨"}
# 流水种类 → (从哪, 到哪)；None = 库外（进货、报废）
MOVES = {"receipt": (None, "crib"), "issue": ("crib", "use"), "return": ("use", "crib"), "scrap": ("use", None),
         "regrind_out": ("use", "regrind"), "regrind_in": ("regrind", "crib"), "adjust": (None, "crib")}
MOVE_CN = {"receipt": "入库", "issue": "领用", "return": "归还", "scrap": "报废", "regrind_out": "送修磨",
           "regrind_in": "修磨回来", "adjust": "盘点调整"}
INSTANCE_STATES = {"crib": "在库", "machine": "在机", "regrind": "修磨中", "scrapped": "报废"}
CODE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/+-]{0,59}$")
NUM_FIELDS = ("price", "min_qty", "reorder_qty")
EPS = 1e-9

SCHEMA = """
create table if not exists tool_component (
    mode       text not null,
    item_code  text not null,
    data       jsonb not null,
    updated_at timestamptz not null default now(),
    updated_by text,
    primary key (mode, item_code)
);
create table if not exists tool_move (
    id          bigserial primary key,
    mode        text not null,
    at          timestamptz not null default now(),
    kind        text not null,
    item_code   text not null,
    qty         double precision not null,
    from_place  text,
    to_place    text,
    by_name     text,
    work_order  text,
    machine     text,
    note        text,
    proposal_id text
);
create index if not exists tool_move_item on tool_move (mode, item_code);
create table if not exists tool_assembly (
    mode       text not null,
    id         text not null,
    data       jsonb not null,
    updated_at timestamptz not null default now(),
    primary key (mode, id)
);
create table if not exists tool_instance (
    mode        text not null,
    barcode     text not null,
    assembly    text not null,
    state       text not null default 'crib',
    machine     text,
    pocket      integer,
    used_min    double precision not null default 0,
    life_min    double precision,
    regrinds    integer not null default 0,
    log         jsonb not null default '[]',
    updated_at  timestamptz not null default now(),
    primary key (mode, barcode)
);
"""


class ToolingError(ValueError):
    pass


# ------------------------------------------------------------ 纯函数
def _num(v, name, integer=False):
    if v is None or v == "":
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ToolingError("{} 要是数：{!r}".format(name, v)) from None
    if x < 0:
        raise ToolingError("{} 不能是负数".format(name))
    if integer:
        if abs(x - round(x)) > EPS:
            raise ToolingError("{} 要是整数".format(name))
        return int(round(x))
    return x


def check_component(c: dict) -> dict:
    """刀具零件 → 规整后的字段（空的不写）；不对的抛 ToolingError"""
    code = str(c.get("item_code") or "").strip()
    if not CODE.match(code):
        raise ToolingError("物料编码只能用字母、数字和 . _ / + -，不超过 60 个字符：{!r}".format(code))
    kind = c.get("kind") or ""
    if kind not in KINDS:
        raise ToolingError("刀具零件种类不对：{!r}（可选 {}）".format(kind, "、".join(KINDS)))
    name = str(c.get("name") or "").strip()
    if not name:
        raise ToolingError("刀具零件 {} 没写名称".format(code))
    out = {"item_code": code, "kind": kind, "name": name, "uom": str(c.get("uom") or "Nos")}
    for k in ("vendor", "vendor_code", "spec", "location", "cam_tool", "cam_holder", "note"):
        v = str(c.get(k) or "").strip()
        if v:
            out[k] = v
    for k in NUM_FIELDS:
        v = _num(c.get(k), {"price": "单价", "min_qty": "最低库存", "reorder_qty": "补货量"}[k])
        if v is not None:
            out[k] = v
    rg = _num(c.get("regrind_max"), "最多修磨次数", integer=True)
    if rg is not None:
        out["regrind_max"] = rg
    return out


def balances(moves) -> dict:
    """流水 → {物料编码: {crib, use, regrind}}"""
    out: dict = {}
    for m in moves:
        b = out.setdefault(m["item_code"], {p: 0.0 for p in PLACES})
        q = float(m["qty"])
        if m.get("from_place"):
            b[m["from_place"]] -= q
        if m.get("to_place"):
            b[m["to_place"]] += q
    return out


def plan_move(bal: dict, move: dict, known: set | None = None) -> dict:
    """一笔流水：查种类、数量、够不够，补上从哪到哪。盘点调整 qty 可正可负（只动刀具库）；其余 qty > 0。
    报废可以从刀具库报（from_place = crib，例如入库检验不合格）。返回要写进流水的行"""
    kind = move.get("kind")
    if kind not in MOVES:
        raise ToolingError("流水种类不对：{!r}".format(kind))
    code = str(move.get("item_code") or "")
    if known is not None and code not in known:
        raise ToolingError("没有这个刀具零件：{}".format(code))
    try:
        qty = float(move.get("qty"))
    except (TypeError, ValueError):
        raise ToolingError("数量要是数") from None
    frm, to = MOVES[kind]
    if kind == "scrap" and move.get("from_place") == "crib":
        frm = "crib"
    if kind == "adjust":
        if abs(qty) <= EPS:
            raise ToolingError("盘点调整数量不能是 0")
        if not str(move.get("note") or "").strip():
            raise ToolingError("盘点调整要写原因")
        if qty < 0:
            frm, to, qty = "crib", None, -qty
    elif qty <= EPS:
        raise ToolingError("数量要大于 0")
    if frm:
        have = (bal.get(code) or {}).get(frm, 0.0)
        if have + EPS < qty:
            raise ToolingError("{} 的{}只有 {:g}，{} {:g} 不够".format(code, PLACES[frm], have, MOVE_CN[kind], qty))
    row = {"kind": kind, "item_code": code, "qty": qty, "from_place": frm, "to_place": to}
    for k in ("work_order", "machine", "note"):
        v = str(move.get(k) or "").strip()
        if v:
            row[k] = v
    return row


def reorder_rows(components, bal: dict) -> tuple[list, list]:
    """刀具库数量低于最低库存的 → 补货行 [{item_code, name, crib, min_qty, qty, price?}]；
    补货量没填时补到最低库存。第二个返回值：没填最低库存的物料编码（不提醒，写明）"""
    rows, unset = [], []
    for c in components:
        mq = c.get("min_qty")
        if mq is None:
            unset.append(c["item_code"])
            continue
        crib = (bal.get(c["item_code"]) or {}).get("crib", 0.0)
        if crib + EPS < mq:
            q = c.get("reorder_qty") or (mq - crib)
            r = {"item_code": c["item_code"], "name": c["name"], "crib": crib, "min_qty": mq, "qty": q, "uom": c.get("uom", "Nos")}
            if c.get("price") is not None:
                r["price"] = c["price"]
            rows.append(r)
    return rows, unset


def _cam_code(s: str) -> str:
    code = re.sub(r"[^A-Za-z0-9._/+-]+", "-", str(s)).strip("-")[:60]
    return code or "X"


def from_cam_library(lib: dict) -> tuple[list, list]:
    """问渠CAM 刀具库（cam-tool/1）→ (刀具零件, 刀具组装)。
    铣刀、钻头等：刀本身一个零件（整体刀），有刀柄 id 的刀柄一个零件；组装 = 刀 + 刀柄，带整把刀的定义（含刀柄外形）。
    车刀：刀片（ISO 代号）一个零件，刀杆（ISO 5608 / 6261 或厂家代号）一个零件。刀具库没有的字段不写"""
    comps: dict = {}
    asms = []
    for t in lib.get("tools") or []:
        parts = []
        h = t.get("holder") or {}
        ins = t.get("insert") or {}
        if ins.get("iso"):
            code = _cam_code(ins["iso"])
            comps.setdefault(code, {"item_code": code, "kind": "insert", "name": "刀片 " + ins["iso"], "spec": ins["iso"],
                                    "cam_tool": t["id"]})
            parts.append(code)
            hcode = h.get("iso5608") or h.get("iso6261") or h.get("vendor_code")
            if hcode:
                c2 = _cam_code(hcode)
                comps.setdefault(c2, {"item_code": c2, "kind": "body", "name": "刀杆 " + hcode, "spec": hcode})
                parts.append(c2)
        else:
            code = _cam_code(t["id"])
            spec = []
            if t.get("diameter_mm") is not None:
                spec.append("Ø{:g}".format(t["diameter_mm"]))
            if t.get("flutes"):
                spec.append("{} 刃".format(t["flutes"]))
            if t.get("flute_length_mm") is not None:
                spec.append("刃长 {:g}".format(t["flute_length_mm"]))
            c = {"item_code": code, "kind": "solid", "name": t.get("name") or t["id"], "cam_tool": t["id"]}
            if spec:
                c["spec"] = " ".join(spec)
            comps.setdefault(code, c)
            parts.append(code)
            if h.get("id"):
                hc = _cam_code(h["id"])
                comps.setdefault(hc, {"item_code": hc, "kind": "holder", "name": h.get("name") or "刀柄 " + h["id"],
                                      "cam_holder": h["id"]})
                parts.append(hc)
        asms.append({"id": _cam_code(t["id"]) + ("@" + _cam_code(h["id"]) if h.get("id") else ""), "name": t.get("name") or t["id"],
                     "components": [{"item_code": p, "qty": 1} for p in parts], "cam_tool": t})
    return list(comps.values()), asms


def csv_components(components, bal: dict) -> str:
    """刀具零件与库存（给别的 ERP 导入、或打印盘点表）"""
    f = io.StringIO()
    w = csv.writer(f)
    w.writerow(["item_code", "name", "kind", "spec", "vendor", "vendor_code", "uom", "price", "min_qty", "reorder_qty",
                "location", "crib", "use", "regrind"])
    for c in components:
        b = bal.get(c["item_code"]) or {}
        w.writerow([c["item_code"], c["name"], c["kind"], c.get("spec", ""), c.get("vendor", ""), c.get("vendor_code", ""),
                    c.get("uom", "Nos"), _g(c.get("price")), _g(c.get("min_qty")), _g(c.get("reorder_qty")), c.get("location", ""),
                    _g(b.get("crib", 0.0)), _g(b.get("use", 0.0)), _g(b.get("regrind", 0.0))])
    return f.getvalue()


def csv_moves(moves) -> str:
    """库存流水（给别的 ERP 导入）：每行一笔，from / to 为 crib / use / regrind，空 = 库外"""
    f = io.StringIO()
    w = csv.writer(f)
    w.writerow(["id", "at", "kind", "item_code", "qty", "from", "to", "by", "work_order", "machine", "note", "erp_proposal"])
    for m in moves:
        at = m.get("at")
        w.writerow([m.get("id", ""), at.isoformat() if isinstance(at, dt.datetime) else (at or ""), m["kind"], m["item_code"],
                    _g(m["qty"]), m.get("from_place") or "", m.get("to_place") or "", m.get("by_name") or "", m.get("work_order") or "",
                    m.get("machine") or "", m.get("note") or "", m.get("proposal_id") or ""])
    return f.getvalue()


def _g(v):
    return "" if v is None else "{:g}".format(float(v))


def check_assembly(a: dict, known: set) -> dict:
    aid = str(a.get("id") or "").strip()
    if not CODE.match(aid.replace("@", "-")):
        raise ToolingError("组装编号只能用字母、数字和 . _ / + - @：{!r}".format(aid))
    comps = []
    for x in a.get("components") or []:
        code = str(x.get("item_code") or "")
        if code not in known:
            raise ToolingError("组装 {} 里的 {} 不是登记过的刀具零件".format(aid, code))
        comps.append({"item_code": code, "qty": _num(x.get("qty", 1), "数量") or 1})
    if not comps:
        raise ToolingError("组装 {} 没有零件".format(aid))
    out = {"id": aid, "name": str(a.get("name") or aid), "components": comps}
    if isinstance(a.get("cam_tool"), dict):
        out["cam_tool"] = a["cam_tool"]
    for k in ("length_mm", "radius_mm"):          # 对刀仪实测（第二期接对刀仪；第一期可手填）
        v = _num(a.get(k), {"length_mm": "实测刀长", "radius_mm": "实测半径"}[k])
        if v is not None:
            out[k] = v
    return out


# ------------------------------------------------------------ 数据库
def init(db):
    db.x(SCHEMA)


def components(db, mode) -> list:
    return [r["data"] for r in db.q("select data from tool_component where mode=%s order by item_code", (mode,))]


def save_component(db, mode, c: dict, who: str) -> dict:
    c = check_component(c)
    db.x("insert into tool_component (mode, item_code, data, updated_by) values (%s,%s,%s,%s) "
         "on conflict (mode, item_code) do update set data=excluded.data, updated_at=now(), updated_by=excluded.updated_by",
         (mode, c["item_code"], json.dumps(c, ensure_ascii=False), who))
    return c


def moves(db, mode, item_code=None, limit=500) -> list:
    if item_code:
        return db.q("select * from tool_move where mode=%s and item_code=%s order by id desc limit %s", (mode, item_code, limit))
    return db.q("select * from tool_move where mode=%s order by id desc limit %s", (mode, limit))


def all_moves(db, mode) -> list:
    return db.q("select item_code, qty, from_place, to_place from tool_move where mode=%s", (mode,))


def stock(db, mode) -> dict:
    return balances(all_moves(db, mode))


def overview(db, mode) -> dict:
    comps = components(db, mode)
    bal = stock(db, mode)
    rows, unset = reorder_rows(comps, bal)
    value, unpriced = 0.0, []
    for c in comps:
        b = bal.get(c["item_code"]) or {}
        q = sum(b.values()) if b else 0.0
        if q > EPS:
            if c.get("price") is None:
                unpriced.append(c["item_code"])
            else:
                value += q * c["price"]
    return {"components": [dict(c, **(bal.get(c["item_code"]) or {p: 0.0 for p in PLACES})) for c in comps],
            "reorder": rows, "min_unset": unset, "value": round(value, 2), "unpriced": unpriced,
            "kinds": KINDS, "places": PLACES, "move_kinds": MOVE_CN}


def record(db, ai, mode, move: dict, who: str, role=None) -> dict:
    """记一笔流水（记账即确认）：写流水，并起草、确认一条库存移动提议给 ERP（桥接执行；没接 ERP 时无人执行）"""
    comps = {c["item_code"]: c for c in components(db, mode)}
    row = plan_move(stock(db, mode), move, set(comps))
    c = comps[row["item_code"]]
    pid = None
    if ai is not None:
        pv = {"kind": row["kind"], "item": {"item_code": c["item_code"], "item_name": c["name"], "uom": c.get("uom", "Nos"),
                                             **({"price": c["price"]} if c.get("price") is not None else {})},
              "qty": row["qty"], "from": row["from_place"], "to": row["to_place"], "note": row.get("note", "")}
        title = "刀具{}：{} × {:g}".format(MOVE_CN[row["kind"]], c["item_code"], row["qty"])
        pid = ai.propose("tool_move", pv, mode, who, title, source="tooling", role=role)
        ai.decide(pid, who, True, role=role)
    r = db.one("insert into tool_move (mode, kind, item_code, qty, from_place, to_place, by_name, work_order, machine, note, proposal_id) "
               "values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id, at",
               (mode, row["kind"], row["item_code"], row["qty"], row["from_place"], row["to_place"], who, row.get("work_order"),
                row.get("machine"), row.get("note"), pid))
    return dict(row, id=r["id"], at=r["at"], proposal_id=pid)


def draft_reorder(db, ai, mode, who, role=None) -> dict | None:
    """低于最低库存的刀具零件 → 一条请购提议（待人确认）；没有要补的返回 None"""
    comps = components(db, mode)
    rows, unset = reorder_rows(comps, stock(db, mode))
    if not rows:
        return None
    pv = {"items": rows, "note": "问渠刀具管理 · 低于最低库存自动起草"}
    title = "刀具补货请购：" + "、".join("{} × {:g}".format(r["item_code"], r["qty"]) for r in rows)
    pid = ai.propose("tool_reorder", pv, mode, who, title, source="tooling", role=role)
    return {"proposal_id": pid, "preview": pv, "title": title, "min_unset": unset}


def import_cam(db, mode, lib: dict, who: str) -> dict:
    """问渠CAM 刀具库 → 刀具零件与组装（已有的零件不覆盖：库房里改过的单价、库位不丢）"""
    comps, asms = from_cam_library(lib)
    have = {c["item_code"] for c in components(db, mode)}
    added = []
    for c in comps:
        if c["item_code"] not in have:
            save_component(db, mode, c, who)
            added.append(c["item_code"])
    known = have | set(added)
    for a in asms:
        save_assembly(db, mode, a, known)
    return {"components_added": added, "assemblies": [a["id"] for a in asms]}


def assemblies(db, mode) -> list:
    return [r["data"] for r in db.q("select data from tool_assembly where mode=%s order by id", (mode,))]


def save_assembly(db, mode, a: dict, known=None) -> dict:
    if known is None:
        known = {c["item_code"] for c in components(db, mode)}
    a = check_assembly(a, known)
    db.x("insert into tool_assembly (mode, id, data) values (%s,%s,%s) "
         "on conflict (mode, id) do update set data=excluded.data, updated_at=now()",
         (mode, a["id"], json.dumps(a, ensure_ascii=False)))
    return a


# ------------------------------------------------------------ 刀具个体（条码）
INSTANCE_ACTIONS = {"mount": ("crib", "machine"), "unmount": ("machine", "crib"), "regrind_out": (("crib", "machine"), "regrind"),
                    "regrind_in": ("regrind", "crib"), "scrap": (("crib", "machine", "regrind"), "scrapped")}
ACTION_CN = {"mount": "装上机床", "unmount": "卸下回库", "regrind_out": "送修磨", "regrind_in": "修磨回来", "scrap": "报废"}


def step_instance(inst: dict, action: str, regrind_max=None, machine=None, pocket=None, used_min=None) -> dict:
    """个体状态走一步（纯函数）：返回更新后的字段；状态不对、修磨次数到顶抛 ToolingError"""
    if action not in INSTANCE_ACTIONS:
        raise ToolingError("个体操作不对：{!r}".format(action))
    frm, to = INSTANCE_ACTIONS[action]
    frms = frm if isinstance(frm, tuple) else (frm,)
    if inst["state"] not in frms:
        raise ToolingError("{} 现在是“{}”，不能{}".format(inst["barcode"], INSTANCE_STATES[inst["state"]], ACTION_CN[action]))
    out = dict(inst, state=to)
    if action == "mount":
        if not machine:
            raise ToolingError("装上机床要写哪台机床")
        out["machine"], out["pocket"] = machine, _num(pocket, "刀位", integer=True)
    elif inst["state"] == "machine":
        out["machine"], out["pocket"] = None, None
    if used_min is not None:
        out["used_min"] = float(inst.get("used_min") or 0) + (_num(used_min, "切削时间") or 0.0)
    if action == "regrind_in":
        n = int(inst.get("regrinds") or 0) + 1
        if regrind_max is not None and n > regrind_max:
            raise ToolingError("{} 已修磨 {} 次，到了最多修磨次数 {}，应当报废".format(inst["barcode"], n - 1, regrind_max))
        out["regrinds"], out["used_min"] = n, 0.0
    return out


def instances(db, mode) -> list:
    return db.q("select * from tool_instance where mode=%s order by barcode", (mode,))


def instance(db, mode, barcode) -> dict | None:
    return db.one("select * from tool_instance where mode=%s and barcode=%s", (mode, barcode))


def add_instance(db, mode, barcode: str, assembly: str, life_min=None) -> dict:
    barcode = str(barcode or "").strip()
    if not CODE.match(barcode):
        raise ToolingError("条码只能用字母、数字和 . _ / + -：{!r}".format(barcode))
    if assembly not in {a["id"] for a in assemblies(db, mode)}:
        raise ToolingError("没有这个刀具组装：{}".format(assembly))
    if instance(db, mode, barcode):
        raise ToolingError("条码 {} 已经登记过".format(barcode))
    db.x("insert into tool_instance (mode, barcode, assembly, life_min) values (%s,%s,%s,%s)",
         (mode, barcode, assembly, _num(life_min, "寿命")))
    return instance(db, mode, barcode)


def act_instance(db, mode, barcode, action, who, **kw) -> dict:
    inst = instance(db, mode, barcode)
    if inst is None:
        raise ToolingError("没有这个条码：{}".format(barcode))
    rg = None
    a = next((x for x in assemblies(db, mode) if x["id"] == inst["assembly"]), None)
    if a:
        comps = {c["item_code"]: c for c in components(db, mode)}
        vals = [comps[x["item_code"]].get("regrind_max") for x in a["components"] if x["item_code"] in comps]
        vals = [v for v in vals if v is not None]
        rg = min(vals) if vals else None
    new = step_instance(inst, action, rg, **kw)
    log = list(inst.get("log") or []) + [{"at": dt.datetime.now(dt.timezone.utc).isoformat(), "action": action, "by": who,
                                          **({"machine": new["machine"]} if new.get("machine") else {})}]
    db.x("update tool_instance set state=%s, machine=%s, pocket=%s, used_min=%s, regrinds=%s, log=%s, updated_at=now() "
         "where mode=%s and barcode=%s",
         (new["state"], new.get("machine"), new.get("pocket"), new.get("used_min") or 0, new.get("regrinds") or 0,
          json.dumps(log, ensure_ascii=False), mode, barcode))
    return instance(db, mode, barcode)

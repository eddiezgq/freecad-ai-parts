"""缺口反推（ADR-0218 第 1 节，S1）：拼不出时推出“缺一件什么样的元件”，并用同一套拼装搜索验证。纯函数：不联网、不调 AI、不读文件。

第一版只做侧压：按规则找的夹紧点（ADR-0215 第 4 节）都拼不出、夹具只拼了定位时，对每个侧压点推出元件需求：
- 功能面：水平、朝零件，能夹紧（种类功能表的“能做什么”）；
- 接口：拼出来的定位夹具所用底板的孔系（孔距、螺纹），单螺钉或定位孔装法都行；
- 接触点：在定位拼好的位姿下，离底板顶面的高度、在孔排线上的位置（顶丝沿孔排中心线顶）；
- 本体可用的空间：从接触点沿推力反方向到底板边的距离（元件本体和顶丝都得放在这一段里）；
- 夹紧力下限：要切削力和摩擦系数，作业没给就判“判不了”，不给区间。

验证：把调用方给的候选元件（例如公开库里能侧压的件）逐种加进库（件数 = 侧压点数），用同一套搜索重拼；拼得上就写
“加 N 件 ×× 拼得上”。候选都拼不上时，写明每种卡在哪里——例如本体放不进接触点与底板边之间。
需求是“一种最小能力组合”，不保证唯一。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from engine.fixture import assemble as A
from engine.fixture import chain


@dataclass(frozen=True)
class Need:
    """一个功能点缺的元件"""

    point: str
    role: str                                            # clamp（第一版只做侧压）
    push: tuple[float, float, float]                     # 推力方向（底板坐标，指向零件）
    contact: tuple[float, float, float]                  # 接触点（底板坐标）
    height_mm: float                                     # 接触点离底板顶面
    room_mm: float | None                                # 接触点沿推力反方向到底板边的距离（本体、顶丝要放在这段里）
    interface: str                                       # 接口说明（底板孔系）
    force: str                                           # 夹紧力下限：数或“判不了”及原因

    def text(self) -> str:
        room = f"本体和顶丝要放在接触点外侧 {self.room_mm:.4g} mm 以内（到底板边）" if self.room_mm is not None else "到底板边的距离判不了"
        return (f"{self.point}：缺一件能侧压的元件，功能面水平、朝 {_dir(self.push)} 推，接触点离底板顶面 {self.height_mm:.4g} mm、"
                f"在孔排线上；接口 {self.interface}；{room}；夹紧力下限 {self.force}")


@dataclass
class Verdict:
    needs: list[Need]
    supplied: list[tuple[str, str]]                      # (候选元件, 结果说明)：拼得上的在前
    ok_with: str | None = None                           # 加哪种候选就拼得上
    assembly: A.Assembly | None = None                   # 加上那种候选后的拼装
    design: dict | None = None                           # 候选都不行时按族生成的自研件（ADR-0218 S2）
    design_why: str = ""                                 # 生成说明，或生成不了 / 生成了也拼不上的原因
    design_assembly: A.Assembly | None = None            # 用自研件拼出的夹具
    tries: list = field(default_factory=list)            # [(候选 id, 拼装, 说明)]：补件决策要比较每一条（ADR-0218 S3）
    plated: list = field(default_factory=list)           # [(目录侧压器 id, 拼装或 None, 说明, 生成的合成件)]：目录件加转接板（ADR-0222 C3）
    decision: object | None = None                       # decide.Decision


def _dir(n) -> str:
    names = {(1, 0, 0): "+x", (-1, 0, 0): "−x", (0, 1, 0): "+y", (0, -1, 0): "−y", (0, 0, 1): "+z", (0, 0, -1): "−z"}
    return names.get(tuple(round(v) for v in n), str(tuple(n)))


def side_clamp_needs(a: A.Assembly, plate: Mapping, side: Sequence[A.LocPoint], force_why: str) -> list[Need]:
    """定位已拼好（a.status == ok）时，每个侧压点（零件坐标）要什么元件"""
    if a.status != "ok" or a.pose is None:
        return []
    pl = A.plate_info(plate)
    rot, tx, ty, tz = a.pose
    spec = pl.port["spec"]
    th = spec.get("thread", {}).get("value") if isinstance(spec.get("thread"), Mapping) else None
    iface = f"孔系，孔距 {pl.px:g} × {pl.py:g} mm" + (f"，螺纹 {th}" if th else "") + f"（底板 {plate['id'].rsplit('.', 1)[-1]}）"
    out = []
    for p in side:
        P = A._pose_point(p.point, rot, (tx, ty, tz))
        n = A._pose_dir(p.normal, rot)
        axis = 0 if abs(n[0]) > 0.5 else 1
        edge = -pl.L / 2 if axis == 0 and n[0] > 0 else pl.L / 2 if axis == 0 else (-pl.W / 2 if n[1] > 0 else pl.W / 2)
        room = abs(P[axis] - edge)
        out.append(Need(p.name, "clamp", n, P, P[2], room, iface, force_why))
    return out


def supply(plates: Sequence[Mapping], prob: A.Problem, side: Sequence[A.LocPoint], cands: Mapping[str, Mapping]) -> list:
    """逐种候选加进库（件数 = 侧压点数）重拼：[(候选 id, 拼装)]，只试种类功能表里顶丝端头能夹紧的件。
    库里已有的能侧压的件也试（再加 N 件：可能是件数不够）"""
    out = []
    pool = {**{k: c for k, c in prob.comps.items() if prob.stock.get(k, 0) > 0}, **cands}
    for cid, comp in sorted(pool.items()):
        if chain.row(comp) is None or not chain.can(comp, "clamp") or chain.group(comp) != "adjstop":
            continue
        stock = dict(prob.stock)
        stock[cid] = stock.get(cid, 0) + len(side)
        comps = {**prob.comps, cid: comp}
        pr = replace(prob, stock=stock, comps=comps, zones=[], side_clamps=list(side))
        # 验证只问“补上能不能拼”：底板从大到小逐块，先拼定位，再在这个位姿上把侧压一件件加上去（侧压只是补件，
        # 不必和定位一起重新组合搜索；一起搜在大底板上候选太多，会在结点上限处停住）
        a = None
        for pc in sorted(plates, key=lambda c: -(A._num(c, "length_mm") or 0) * (A._num(c, "width_mm") or 0)):
            located = A.search([pc], replace(prob, zones=[], side_clamps=[]))     # 定位只用原来的库存（补的件只拿来侧压）
            if located.status != "ok":
                continue
            a = add_side_clamps(pc, pr, located, side, only=cid)
            if a is not None:
                break
        if a is None:                                   # 各块底板都加不上：整盘搜一次只为拿卡住的原因，结论一律算拼不上
            full = A.search(plates, pr)
            a = A.Assembly("stuck", stuck=full.stuck if full.status != "ok" else
                           {"侧压": f"在定位拼好的位姿上加不上 {cid.split('.', 2)[-1]}（整盘重搜时混用了别的件，不算）"})
        out.append((cid, a))
    return out


def add_side_clamps(plate: Mapping, prob: A.Problem, located: A.Assembly, side: Sequence[A.LocPoint],
                    only: str | None = None, note: str = "侧压柱加在定位拼好的位姿上（缺口反推验证，ADR-0218 S1）") -> A.Assembly | None:
    """在定位已拼好的位姿上加侧压柱：每个侧压点一根，不碰定位柱、零件、刀具扫掠区，孔不重用、库存够；回溯选。加不上返回 None"""
    from collections import Counter

    pl = A.plate_info(plate)
    s = A._Search(pl, prob)
    rot, tx, ty, tz = located.pose
    t = (tx, ty, tz)

    def posed(boxes):
        out = []
        for b in boxes:
            c1, c2 = A._pose_point(b.lo, rot, t), A._pose_point(b.hi, rot, t)
            out.append(A.Box(tuple(map(min, c1, c2)), tuple(map(max, c1, c2))))
        return out
    part, keep = posed(prob.part.boxes), posed(prob.keepout)
    doms = []
    for p in side:
        P, n = A._pose_point(p.point, rot, t), A._pose_dir(p.normal, rot)
        if not (n[2] == 0 and (abs(n[0]) == 1 or abs(n[1]) == 1)):
            raise ValueError(f"侧压点 {p.name} 的推力方向只能是 ±x、±y")
        cols = s.columns_for_side_clamp(p.name, P, n, p.slide_mm)
        if only is not None:                            # 只用这一种（或这几件）侧压（比较各条路时不混用）；侧压柱最上面那件就是侧压件
            assert all(c.press is not None for c in cols)
            ids = {only} if isinstance(only, str) else set(only)
            cols = [c for c in cols if c.parts[-1].elem.comp_id in ids]
        doms.append(cols)
    base = list(located.columns)
    used0 = Counter(q.elem.comp_id for c in base for q in c.parts)

    def go(k, chosen, used):
        if k == len(doms):
            return chosen
        for c in doms[k]:
            if A._conflict(c, base + chosen, part, prob.stock, used, keep):
                continue
            r = go(k + 1, chosen + [c], used + Counter(q.elem.comp_id for q in c.parts))
            if r is not None:
                return r
        return None
    got = go(0, [], used0)
    if got is None:
        return None
    return A._finish(pl, prob, rot, t, base + got, [*located.notes, note])


def catalog_side_clamps(prob: A.Problem, cands: Mapping[str, Mapping]) -> dict[str, Mapping]:
    """库存和候选里的目录侧压器（种类 side_clamp、不是转接板合成件），按 id 排"""
    pool = {**{k: c for k, c in prob.comps.items() if prob.stock.get(k, 0) > 0}, **cands}
    return {k: c for k, c in sorted(pool.items()) if c["params"]["element_kind"]["value"] in A.SIDE_CLAMPS
            and "adapter_thickness_mm" not in c["params"]}


def on_plates(plates: Sequence[Mapping], prob: A.Problem, side: Sequence[A.LocPoint], catalog: Mapping, force_why: str,
              reselect=None):
    """目录件加转接板（ADR-0222 C3）：底板从大到小逐块，先拼定位，按这个位姿下每个侧压点的需求各生成一块转接板
    （family.side_clamp_for_point），再在位姿上把这几件加上去。返回 (拼装或 None, 说明, [合成件])。
    reselect(定位拼装, 够得着的高度（离底板顶面）) -> (侧压点, 选不出的原因)：给了就按这件目录件加转接板够得着的高度
    重选侧压点（ADR-0222 C4），不给就用 side"""
    from engine.fixture import family as FM
    why = []
    short = catalog["id"].split(".", 2)[-1]
    for pc in sorted(plates, key=lambda c: -(A._num(c, "length_mm") or 0) * (A._num(c, "width_mm") or 0)):
        located = A.search([pc], replace(prob, zones=[], side_clamps=[]))
        if located.status != "ok":
            continue
        tag = f"底板 {pc['id'].rsplit('.', 1)[-1]}"
        pts = side
        if reselect is not None:
            hs, hwhy = FM.adapter_push_heights(catalog, pc)
            if not hs:
                why.append(f"{tag}：够得着的高度算不出（{hwhy}）")
                continue
            pts, pwhy = reselect(located, hs)
            if not pts:
                why.append(f"{tag}：按转接板够得着的高度（离底板 {'、'.join(f'{a:g}–{b:g}' for a, b in hs)} mm）选不出侧压点：{pwhy}")
                continue
        made, bad = {}, []
        for nd in side_clamp_needs(located, pc, pts, force_why):
            m = FM.side_clamp_for_point(catalog, pc, nd.contact, nd.push)
            if m.comp is None:
                bad.append(f"{nd.point}：{m.why}")
            else:
                made[nd.point] = m.comp
        if bad:
            why.append(f"{tag}：" + "；".join(bad))
            continue
        comps, stock = dict(prob.comps), dict(prob.stock)
        for c in made.values():
            comps[c["id"]] = c
            stock[c["id"]] = stock.get(c["id"], 0) + 1
        pr = replace(prob, stock=stock, comps=comps, zones=[], side_clamps=list(pts))
        a = add_side_clamps(pc, pr, located, pts, only={c["id"] for c in made.values()})
        if a is not None:
            ids = sorted({c["id"] for c in made.values()})
            return a, (f"{short} 装在按点设计的转接板上，{len(made)} 个侧压点各一块（{'、'.join(i.rsplit('.', 1)[-1] for i in ids)}），"
                       f"在定位拼好的位姿上加得上（全套 {sum(a.bom.values())} 件，{tag}）"), list(made.values())
        why.append(f"{tag}：生成了 {len(made)} 块转接板，在定位拼好的位姿上加不上（碰零件、碰定位件或进了刀具扫掠区）")
    return None, f"{short} 加转接板拼不上：" + ("；".join(why[:3]) if why else "各块底板都没拼出定位"), []


SIDE_NOTE = "侧推加在上压已拼好的夹具上（ADR-0260 S5 第十六步）"


def push_too(plate: Mapping, prob: A.Problem, located: A.Assembly, cands: Mapping[str, Mapping], datums: Sequence[int], points, name):
    """上压已拼好，再加侧推（ADR-0260 S5 第十六步）：在拼好的夹具上往上加目录侧压器，把零件推向侧面挡块；已有的元件一件不动，
    加不上就原样。推的方向按基准挑：先几个侧面基准都推，再只推靠后的（第三基准）、只推靠前的（第二基准）。
    每个方向一件，沿孔排由近到远逐点试：先目录件直接拧在底板上，不行再装在按点生成的转接板上（族 connection_plate_side_clamp）。
    points(k, 拼装, 离底板的高度范围, 推压面宽) -> (候选点, 一个也没有的原因)；name(k) 是推的方向。
    返回 (新拼装或 None, {合成件 id: 件}, {合成件 id: 目录件 id}, 说明)"""
    from engine.fixture import family as FM
    ks = list(datums)
    cats = {cid: c for cid, c in catalog_side_clamps(prob, cands).items() if A._push(c)[0] is not None}
    if not cats:
        return None, {}, {}, "上压之外再侧推：库里没有推压参数齐全的侧压器，只上压"
    why: list[str] = []

    def one(k: int, cur: A.Assembly, pr: A.Problem):
        for cid, cat in cats.items():
            short, push = cid.split(".", 2)[-1].split("-kg.")[-1], A._push(cat)[0]
            pts, w = points(k, cur, [push[:2]], push[2])
            for p in pts:
                p1 = replace(pr, comps={**pr.comps, cid: cat}, stock={**pr.stock, cid: pr.stock.get(cid, 0) + 1}, zones=[], side_clamps=[p])
                a = add_side_clamps(plate, p1, cur, [p], only=cid, note=SIDE_NOTE)
                if a is not None:
                    return a, p1, {}, {}, f"{name(k)} 推，{short} 直接拧在底板上"
            why.append(f"{name(k)}：{short} 直接拧底板" + (f"试了 {len(pts)} 排孔都加不上（孔位和行程对不上、碰别的件或伸出底板）" if pts else w))
            hs, hwhy = FM.adapter_push_heights(cat, plate)
            pts, w = points(k, cur, hs, push[2]) if hs else ([], hwhy)
            for p in pts:
                nd = side_clamp_needs(cur, plate, [p], "")[0]
                m = FM.side_clamp_for_point(cat, plate, nd.contact, nd.push)
                if m.comp is None:
                    w = m.why
                    continue
                mid = m.comp["id"]
                p2 = replace(pr, comps={**pr.comps, mid: m.comp}, stock={**pr.stock, mid: pr.stock.get(mid, 0) + 1}, zones=[], side_clamps=[p])
                a = add_side_clamps(plate, p2, cur, [p], only=mid, note=SIDE_NOTE)
                if a is not None:
                    return a, p2, {mid: m.comp}, {mid: cid}, f"{name(k)} 推，{short} 装在转接板上（按点生成，要做）"
                w = f"试了 {len(pts)} 排孔都加不上（碰零件、碰别的件、进了刀具禁区或伸出底板）"
            why.append(f"{name(k)}：{short} 加转接板{w}")
        return None

    for sel in ([ks] if len(ks) > 1 else []) + [[k] for k in reversed(ks)]:
        cur, pr, made_all, carry, texts = located, prob, {}, {}, []
        for k in sel:
            got = one(k, cur, pr)
            if got is None:
                break
            cur, pr = got[0], got[1]
            made_all |= got[2]
            carry |= got[3]
            texts.append(got[4])
        else:
            miss = "" if len(sel) == len(ks) else "；另一个方向没加上：" + "；".join(dict.fromkeys(why))
            return cur, made_all, carry, "上压之外再侧推（把零件推向挡块）：" + "；".join(texts) + miss
    return None, {}, {}, "上压之外再侧推加不上，照旧只上压：" + "；".join(dict.fromkeys(why))


def pool_comp(prob: A.Problem, cands: Mapping[str, Mapping], cid: str) -> Mapping:
    return cands.get(cid) or prob.comps[cid]


def diagnose(plates: Sequence[Mapping], prob: A.Problem, located: A.Assembly, side: Sequence[A.LocPoint],
             cands: Mapping[str, Mapping], force_why: str) -> Verdict:
    """located：只拼了定位的夹具；side：按规则找的侧压点（零件坐标）；cands：可以补进来的候选元件（不在库存里的也行）"""
    plate = next((p for p in plates if p["id"] == located.plate), None)
    needs = side_clamp_needs(located, plate, side, force_why) if plate is not None else []
    v = Verdict(needs, [])
    tried = supply(plates, prob, side, cands)
    for cid, a in tried:
        short = cid.rsplit(".", 1)[-1]
        if a.status == "ok":
            have = prob.stock.get(cid, 0)
            used = a.bom.get(cid, 0)
            src = (f"库存原有 {have} 件，够用" if have >= used else
                   f"库存原有 {have} 件，要补 {used - have} 件" if have else f"库存里没有，要补 {used} 件")
            msg = (f"在定位拼好的位姿上加侧压，用 {short} 共 {used} 件拼得上（{src}；全套 {sum(a.bom.values())} 件，"
                   f"底板 {a.plate.rsplit('.', 1)[-1]}）")
            v.supplied.append((cid, msg))
            v.tries.append((cid, a, msg))
            if v.ok_with is None:
                v.ok_with, v.assembly = cid, a
        else:
            why = []
            e = A.elem_info(pool_comp(prob, cands, cid))
            if e.adj is not None:                       # 本体中心离接触点至少 F/2 + 螺母高（ADR-0207），放不放得下
                need_room = e.adj[3] / 2 + e.adj[4]
                tight = [nd for nd in needs if nd.room_mm is not None and nd.room_mm < need_room]
                if tight:
                    why.append("在定位拼好的底板上，" + "、".join(f"{nd.point} 外侧只有 {nd.room_mm:.4g} mm" for nd in tight)
                               + f"，{short} 本体中心离接触点至少要 {need_room:.4g} mm（按 ADR-0207 的最小距离估算：放不下，"
                               "卡在底板边）")
                hs = sorted(e.adj[2])
                off = [nd for nd in needs if all(abs(nd.height_mm - h) > 1e-3 for h in hs)]
                if off:
                    why.append("、".join(f"{nd.point} 要 {nd.height_mm:.4g} mm" for nd in off)
                               + f"，{short} 的顶丝孔离本体底面 {'、'.join(f'{h:g}' for h in hs)} mm（直接装在底板上时对不上）")
            text = f"加 {short} 仍拼不上（在定位拼好的位姿上加侧压）：" + ("；".join(why) if why else
                                                            "；".join(f"{k}：{w}" for k, w in a.stuck.items()))
            v.supplied.append((cid, text))
            v.tries.append((cid, a, text))
    v.supplied.sort(key=lambda t: t[0] != v.ok_with)
    return v


# ---------------------------------------------------------------- 压板缺口（ADR-0256 T3 第四轮）
@dataclass(frozen=True)
class PressNeed:
    """一个压紧区要的压板：压紧点离底板面多高、压板的螺栓孔离压紧点至少多远（螺栓要站在零件外面的空孔上）"""

    zone: str
    point: tuple[float, float, float]          # 压紧点（底板坐标）
    height_mm: float
    reach_mm: float | None                     # 到零件外面最近空孔的水平距离；底板上没有空孔时 None


def _placed_xy(q, pose) -> tuple[float, float]:
    rot, tx, ty, _ = pose
    x, y = A._rot(q[0], q[1], rot)
    return x + tx, y + ty


def press_needs(located: A.Assembly, plate: A.Plate, zones: Sequence[A.ClampZone], part: A.Part) -> list[PressNeed]:
    """定位拼好以后，每个压紧区取离边 margin 的边中点当候选压紧点（压板从零件外面伸进来，最近边上的点伸出最短），
    算要的压紧高度和伸出量。零件的外包盒（底板坐标）下面的孔不能站螺栓"""
    tz = located.pose[3]
    foot = []
    for b in part.boxes:
        xs, ys = zip(*(_placed_xy((x, y), located.pose) for x in (b.lo[0], b.hi[0]) for y in (b.lo[1], b.hi[1])), strict=True)
        foot.append((min(xs), min(ys), max(xs), max(ys)))
    used = {(round(c.contact[0], 3), round(c.contact[1], 3)) for c in located.columns if c.contact is not None}
    holes = [(plate.x0 + i * plate.px, plate.y0 + j * plate.py) for i in range(plate.nx) for j in range(plate.ny)]
    free = [h for h in holes if not any(x0 - 1e-9 <= h[0] <= x1 + 1e-9 and y0 - 1e-9 <= h[1] <= y1 + 1e-9 for x0, y0, x1, y1 in foot)
            and (round(h[0], 3), round(h[1], 3)) not in used]
    out = []
    for z in zones:
        poly = z.polygon
        cx = sum(p[0] for p in poly) / len(poly)
        cy = sum(p[1] for p in poly) / len(poly)
        best = None
        for (ax, ay), (bx, by) in zip(poly, poly[1:] + poly[:1], strict=True):
            mx, my = (ax + bx) / 2, (ay + by) / 2
            d = ((cx - mx) ** 2 + (cy - my) ** 2) ** 0.5
            if d < 1e-9:
                continue
            q = (mx + (cx - mx) / d * z.margin_mm, my + (cy - my) / d * z.margin_mm)
            px, py = _placed_xy(q, located.pose)
            r = min((((h[0] - px) ** 2 + (h[1] - py) ** 2) ** 0.5 for h in free), default=None)
            if r is not None and (best is None or r < best[1]):
                best = ((px, py), r)
        pt = (best[0][0], best[0][1], z.z + tz) if best else (cx, cy, z.z + tz)
        out.append(PressNeed(z.name, pt, z.z + tz, best[1] if best else None))
    return out


def straps_that_fit(needs: Sequence[PressNeed], plate: A.Plate, prob: A.Problem) -> dict[str, list[str]]:
    """每种压板能压到哪些压紧区：用拼装器自己的“压紧柱”（压板 + 下面垫的支承，按库存能叠出来的）查——
    压紧点高度落在某根压紧柱的“垫高 + 压板压紧高度范围”里，压板伸出量不小于要的。只是够不够得着的必要条件，
    拼的时候还要摆得下（不碰零件、不碰定位件）"""
    s = A._Search(plate, prob)
    out: dict[str, list[str]] = {}
    for sh in s.shapes["clamp"]:
        e = sh.top.elem
        if e.clamp_h is None:
            continue
        reach = e.reach if e.reach is not None else (e.arms[1] if getattr(e, "arms", None) else None)
        ok = [n.zone for n in needs if n.reach_mm is not None and reach is not None
              and sh.height + e.clamp_h[0] - 1e-9 <= n.height_mm <= sh.height + e.clamp_h[1] + 1e-9 and reach + 1e-9 >= n.reach_mm]
        if ok:
            out.setdefault(e.comp_id, [])
            out[e.comp_id] = sorted(set(out[e.comp_id]) | set(ok))
    return out

"""旧方案搬到相似零件上（ADR-0260 S15）。确定性，纯函数：不联网、不调用 AI、不读写文件。

- 归并面：很多 CAD 把一个孔切成两块圆柱面、把一个平面切成几块，同一个零件换个软件导出，面数就变。指纹、配面之前先把
  相切相邻、同一张曲面的几块并成一块，切法不同不影响像不像；
- 方案记录（fixture-scheme-record/1）：从自动方案的结果写，接触写成“哪个面、面上的相对位置”；
- 找：先按装夹码大类、定位方式筛，再按归并后的指纹、尺寸比排。像不像只管先后；
- 搬：旧零件的面配到新零件的面（24 种轴向摆法里配得最好的），相对位置代进去，得到压紧点该在哪附近。
  能不能用一律由新零件上的全部校核定（tools/fixture_m1/reuse_plan.py）。
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from engine.fixture import partfamily as PF
from engine.fixture.matrices import PartMatrix, is_template, part_matrix, template_entries

ON_FACE_MM = 0.05                  # 接触点离面这么近算在面上
W_LABEL = 0.3                      # 配面的代价：拓扑标签不同
W_AREA = 0.2                       # 配面的代价：面积占比差一倍（对数）
MAX_COST = 0.6                     # 代价再大就算没配上
FORMAT = "fixture-scheme-record/1"


def _dot(a, b) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


# ---------------------------------------------------------------- 归并面
def _same_surface(f: Mapping, g: Mapping) -> bool:
    if f["surface"] != g["surface"]:
        return False
    if f["surface"] == "plane":
        return _dot(f["normal"], g["normal"]) > 1 - 1e-7 and abs(_dot(f["normal"], [a - b for a, b in zip(f["point"], g["point"], strict=True)])) < 1e-3
    if f["surface"] == "cylinder":
        d = f["axis_dir"]
        if abs(f["radius_mm"] - g["radius_mm"]) > 1e-4 or abs(_dot(d, g["axis_dir"])) < 1 - 1e-7 or f.get("inner") != g.get("inner"):
            return False
        v = [a - b for a, b in zip(g["axis_point"], f["axis_point"], strict=True)]
        k = _dot(v, d)
        return math.sqrt(sum((a - k * b) ** 2 for a, b in zip(v, d, strict=True))) < 1e-3
    if f["surface"] == "cone":
        d = f["axis_dir"]
        if abs(f.get("half_angle_deg", 0.0) - g.get("half_angle_deg", 1.0)) > 1e-6 or abs(_dot(d, g["axis_dir"])) < 1 - 1e-7:
            return False
        v = [a - b for a, b in zip(g["axis_point"], f["axis_point"], strict=True)]
        return math.sqrt(sum(x * x for x in v)) < 1e-3        # 锥面的 axis_point 是固定的一点（锥顶一侧），同锥面就相同
    return False


def merged(geom: Mapping) -> tuple[PartMatrix, list[int]]:
    """归并后的 A_p，和每个原面归到第几组"""
    faces = geom["faces"]
    up = list(range(len(faces)))

    def find(i: int) -> int:
        while up[i] != i:
            up[i] = up[up[i]]
            i = up[i]
        return i
    for e in geom["edges"]:
        a, b = e["faces"]
        if a != b and _same_surface(faces[a], faces[b]):
            up[find(a)] = find(b)
    roots = sorted({find(i) for i in range(len(faces))})
    no = {r: k for k, r in enumerate(roots)}
    grp = [no[find(i)] for i in range(len(faces))]
    pm = part_matrix(geom)
    fs = [dict(pm.faces[r]) for r in roots]
    for k in range(len(fs)):
        fs[k]["area_mm2"] = sum(faces[i]["area_mm2"] for i in range(len(faces)) if grp[i] == k)
    adj: dict[tuple[int, int], dict] = {}
    for (a, b), e in pm.adj.items():
        x, y = sorted((grp[a], grp[b]))
        if x == y:
            continue
        old = adj.get((x, y))
        if old is None:
            adj[(x, y)] = dict(e)
        elif old["kind"] != e["kind"]:
            old["kind"] = "mixed"
    return PartMatrix(tuple(fs), adj), grp


def fingerprint(geom: Mapping) -> dict[str, int]:
    return dict(PF.fingerprint(merged(geom)[0]))


def labels(geom: Mapping) -> list[str]:
    """每个原面的拓扑标签（归并后 WL 末轮）"""
    pm, grp = merged(geom)
    nb: list[list[tuple[str, int]]] = [[] for _ in range(pm.n)]
    for (a, b), e in pm.adj.items():
        nb[a].append((e["kind"], b))
        nb[b].append((e["kind"], a))
    lab = [str(f["surface"]) for f in pm.faces]
    for _ in range(PF.ROUNDS):
        lab = [PF._h(f"{lab[i]}|" + ",".join(sorted(f"{k}:{lab[j]}" for k, j in nb[i]))) for i in range(pm.n)]
    return [lab[g] for g in grp]


# ---------------------------------------------------------------- 面上的位置
def _face_box(f: Mapping) -> tuple[list[float], list[float]]:
    pts = f.get("outline") or [f["center"]]
    return [min(p[k] for p in pts) for k in range(3)], [max(p[k] for p in pts) for k in range(3)]


def _drop(n) -> list[int]:
    k = max(range(3), key=lambda i: abs(n[i]))
    return [i for i in range(3) if i != k]


def _in_poly(p, poly) -> bool:
    ok = False
    for a, b in zip(poly, [*poly[1:], poly[0]], strict=True):
        if (a[1] > p[1]) != (b[1] > p[1]) and p[0] < a[0] + (p[1] - a[1]) * (b[0] - a[0]) / (b[1] - a[1]):
            ok = not ok
    return ok


def _near_poly(p, poly) -> float:
    best = math.inf
    for a, b in zip(poly, [*poly[1:], poly[0]], strict=True):
        d = (b[0] - a[0], b[1] - a[1])
        L = d[0] ** 2 + d[1] ** 2
        s = 0.0 if L == 0 else min(1.0, max(0.0, ((p[0] - a[0]) * d[0] + (p[1] - a[1]) * d[1]) / L))
        best = min(best, math.hypot(p[0] - a[0] - s * d[0], p[1] - a[1] - s * d[1]))
    return best


def face_at(geom: Mapping, p, force) -> int | None:
    """点 p 压在零件哪个平面上（force：零件受力方向，与面的外法向相反）；支承钉靠边放时中心可能在面外，取最近的，最多差 20 mm"""
    got = []
    for i, f in enumerate(geom["faces"]):
        if f["surface"] != "plane" or "outline" not in f or _dot(f["normal"], force) > -1 + 1e-6:
            continue
        if abs(_dot(f["normal"], [a - b for a, b in zip(p, f["point"], strict=True)])) > ON_FACE_MM:
            continue
        u = _drop(f["normal"])
        q, poly = [p[k] for k in u], [[x[k] for k in u] for x in f["outline"]]
        d = 0.0 if _in_poly(q, poly) else _near_poly(q, poly)
        if d <= 20.0:
            got.append((d, i))
    return min(got)[1] if got else None


def rel_at(f: Mapping, p) -> list[float]:
    lo, hi = _face_box(f)
    return [round(min(1.0, max(0.0, (p[k] - lo[k]) / (hi[k] - lo[k]) if hi[k] > lo[k] else 0.5)), 6) for k in _drop(f["normal"])]


# ---------------------------------------------------------------- 写记录
def _to_part(run: Mapping, geom: Mapping):
    """底板坐标 → 零件坐标（点、方向）。拼装搜索：底板 = 转 rot 度(m·v + off) + t，off 使外包的下角在原点；模板放件：底板 = m·v + offset"""
    m = run["rotation"]
    if m is None:
        return None
    pose, sch = (run.get("assembly") or {}).get("pose"), run.get("scheme") or {}
    if pose is not None:
        lo, hi = geom["bbox_mm"]
        cs = [[sum(m[k][j] * c[j] for j in range(3)) for k in range(3)] for c in itertools.product(*zip(lo, hi, strict=True))]
        off = [-min(c[k] for c in cs) for k in range(3)]
        a = math.radians(pose[0])
        cs_, sn = round(math.cos(a), 12), round(math.sin(a), 12)

        def back(v, point: bool):
            x, y, z = (v[0] - pose[1], v[1] - pose[2], v[2] - pose[3]) if point else v
            w = [cs_ * x + sn * y, -sn * x + cs_ * y, z]
            if point:
                w = [w[k] - off[k] for k in range(3)]
            return [sum(m[k][j] * w[k] for k in range(3)) for j in range(3)]
        return back
    if sch.get("offset") is not None:
        o = sch["offset"]

        def back2(v, point: bool):
            w = [v[k] - (o[k] if point else 0.0) for k in range(3)]
            return [sum(m[k][j] * w[k] for k in range(3)) for j in range(3)]
        return back2
    return None


def _hold(run: Mapping) -> dict:
    it = (run.get("items") or {}).get("夹得住") or {}
    lab = it.get("label") or ""
    st = "pass" if lab == "示意通过" else "fail" if lab == "示意不通过" else it.get("status", "unknown")
    return {"status": st if st in ("pass", "fail") else "unknown", "illustrative": lab.startswith("示意")}


def record(rid: str, auto: Mapping, geom: Mapping, rules: Mapping, *, result: str, small: bool, s_star: float | None, required: float | None,
           aux: int, plate: Mapping | None = None, cover: float | None = None, generated_from: str | None = None, change: str | None = None) -> dict:
    """自动方案的结果 → 方案记录。数都从结果取，缺的不写"""
    run = auto["runs"].get("real") or {}
    a = run.get("assembly") or {}
    ok = a.get("status") == "ok"
    lo, hi = geom["bbox_mm"]
    src = {"part": auto["part"], "geometry": auto["geometry"], "step_sha256": geom["step_sha256"], "result": result}
    if generated_from:
        src |= {"generated_from": generated_from, "change": change}
    sysm = run.get("system") or {}
    out = {"format": FORMAT, "id": rid, "source": src,
           "part": {"shape_class": auto["code"]["shape_class"], "faces": len(geom["faces"]), "edges": len(geom["edges"]),
                    "bbox_mm": [round(b - c, 4) for b, c in zip(hi, lo, strict=True)], "small": small, "fingerprint": dict(sorted(fingerprint(geom).items()))},
           "scheme": {"mode": MODE_OF.get(sysm.get("family"), auto["auto"].get("mode")) if run.get("scheme") else auto["auto"]["mode"]},
           "result": {"assembled": ok}, "rules": dict(rules)}
    sch, res = out["scheme"], out["result"]
    if sysm.get("family"):
        sch["template"] = sysm["family"]
    if run.get("datums"):
        sch["datums"] = [{"id": n, "face": int(f[1:])} for n, f in run["datums"]]
    if run.get("clamp_faces"):
        sch["clamp_faces"] = [int(f[1:]) for f in run["clamp_faces"]]
    if auto.get("seconds", {}).get("合计") is not None:
        res["seconds"] = auto["seconds"]["合计"]
    if not ok:
        st = a.get("stuck") or {}
        why = [f"{k}：{v}" for k, v in st.items()] or [m for it in (run.get("items") or {}).values() for s, m in it["findings"] if s == "fail"] or [
            auto.get("stuck") or ""] + [m for it in (run.get("items") or {}).values() for s, m in it["findings"] if s == "unknown"][:3]
        res["stuck"] = [w for w in why if w][:12] or ["没拼出来，结果里没写原因"]
        return out
    back = _to_part(run, geom)
    rows = []
    for r in sysm["rows"]:
        row = {"name": r["name"], "role": r["role"]}
        if r.get("contact"):
            row["contact"] = r["contact"]
        p, n = back(r["point"], True), back(r["normal"], False)
        f = face_at(geom, p, n) if r["contact"] in ("point", "clamp_point") else None
        if f is not None:
            row |= {"face": f, "at": rel_at(geom["faces"][f], p)}
        row |= {"point_mm": [round(v, 4) + 0.0 for v in p], "normal": [round(v, 6) + 0.0 for v in n]}
        if r.get("element"):
            row |= {"element": r["element"], "made": ".fap-design." in r["element"] or not r["element"].startswith("fixture_element.")}      # 定位板、销没有库里的编号，也是要做的
        if r.get("kind"):
            row["kind"] = r["kind"]
        rows.append(row)
    pl = {"id": a["plate"], "drilled": ".fap-design.dbp-" in a["plate"]}
    if plate:
        pl |= dict(plate)
    sch |= {"plate": pl, "contacts": rows, "bom": dict(a["bom"])}
    if "run_kw" in run:
        sch["steps"] = dict(run["run_kw"])
    res["locating"] = (sysm.get("locating") or {}).get("status", "unknown")
    h = _hold(run)
    if s_star is not None:
        h["s_star"] = round(s_star, 4)
    if required is not None:
        h["required"] = round(required, 4)
    if h["status"] != "unknown" and not {"s_star", "required"} <= h.keys():
        h["status"] = "unknown"
    res |= {"hold": h, "aux": aux}
    if cover is not None:
        res["cover"] = round(cover, 4)
    if run.get("crush"):
        res["crush"] = dict(run["crush"])
    return out


MODE_OF = {"shaft-V": "v-block", "disc-H": "hole+face", **{e["id"]: e["mode"] for e in template_entries()}}      # 按模板放件的族：定位方式照模板，不照自动方案原来想用的


# ---------------------------------------------------------------- 找
@dataclass(frozen=True)
class Hit:
    record: Mapping
    similarity: float                 # 归并后指纹的相似度
    size_ratio: float                 # 三边比值里离 1 最远的那个（≥ 1）
    why: str


TRUST = ("illustrative", "confirmed", "used")      # 方案档次，从低到高（fixture-intake.json 的 trust）


def trust(rec: Mapping) -> int:
    """档次高低；没写按“示意通过，没经人确认”"""
    return TRUST.index((rec.get("trust") or {}).get("level", TRUST[0]))


def rank(code: Mapping, geom: Mapping, records: Sequence[Mapping], k: int = 3, skip: Sequence[str] = ()) -> list[Hit]:
    """大类相同（或者拓扑几乎一样：大类按外形比例划，变型件会跨界）、定位方式新零件也能用的，按指纹相似度（取两位小数）、过没过关、方案档次（ADR-0260 S17）、尺寸比排，取前 k 个。没拼出来的、一块压板都没放上的、会把零件压坏、或压不压得坏没有结论的（ADR-0260 S23）不当母件"""
    fp = fingerprint(geom)
    lo, hi = geom["bbox_mm"]
    dims = sorted((b - a for a, b in zip(lo, hi, strict=True)), reverse=True)
    out = []
    for r in records:
        if r["id"] in skip or not r["result"]["assembled"] or (r["result"].get("crush") or {}).get("status") in ("fail", "unknown") or not any(c["role"] == "clamp" for c in r["scheme"]["contacts"]):
            continue
        s = PF.similarity(fp, r["part"]["fingerprint"])
        if is_template(r["scheme"].get("template")):                     # 直接模板不在装夹码里：只给同族零件用（ADR-0260 S18）
            if s < PF.LINK:
                continue
        elif r["scheme"]["mode"] not in code["modes"]:
            continue
        same = r["part"]["shape_class"] == code["shape_class"]
        if not same and s < PF.LINK:
            continue
        q = max(max(a / b, b / a) for a, b in zip(dims, sorted(r["part"]["bbox_mm"], reverse=True), strict=True))
        out.append(Hit(r, round(s, 4), round(q, 4), f"{'大类、定位方式相同' if same else '拓扑几乎一样（大类划在了两边），定位方式能用'}，拓扑相似度 {s:.2f}，三边最多差 {q:.3g} 倍"))
    out.sort(key=lambda h: (-round(h.similarity, 2), h.record["result"]["hold"]["status"] != "pass", -trust(h.record), h.size_ratio, h.record["id"]))
    return out[:k]


# ---------------------------------------------------------------- 配面、搬位置
def _rotations() -> list[tuple]:
    out = []
    for perm in itertools.permutations(range(3)):
        for sg in itertools.product((1, -1), repeat=3):
            m = [[0, 0, 0] for _ in range(3)]
            for i, j in enumerate(perm):
                m[i][j] = sg[i]
            det = (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1]) - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
                   + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))
            if det == 1:
                out.append(tuple(map(tuple, m)))
    out.sort(key=lambda m: m != ((1, 0, 0), (0, 1, 0), (0, 0, 1)))       # 不转的排第一，一样好时用它
    return out


ROTATIONS = _rotations()


def _apply(m, v) -> list[float]:
    return [sum(m[i][j] * v[j] for j in range(3)) for i in range(3)]


def _frac(p, box) -> list[float]:
    lo, hi = box
    return [(p[k] - lo[k]) / (hi[k] - lo[k]) - 0.5 if hi[k] - lo[k] > 1e-9 else 0.0 for k in range(3)]


@dataclass
class Match:
    rotation: tuple                                   # 旧零件坐标 → 新零件坐标的转向
    faces: dict[int, int] = field(default_factory=dict)
    lost: list[int] = field(default_factory=list)     # 配不上的旧面
    cost: float = 0.0


def match_faces(old: Mapping, new: Mapping, need: Sequence[int]) -> Match:
    """把旧零件用到的面配到新零件上：法向（圆柱比轴向、内外）要对得上；代价 = 在零件外包里的相对位置差 + 拓扑标签不同 + 面积占比差。
    24 种轴向摆法各配一遍，取配不上最少、总代价最小的"""
    need = list(dict.fromkeys(need))
    lo_, ln_ = labels(old), labels(new)
    bo, bn = old["bbox_mm"], new["bbox_mm"]

    def share(g):
        tot = sum(f["area_mm2"] for f in g["faces"])
        return [f["area_mm2"] / tot for f in g["faces"]]
    so, sn = share(old), share(new)
    fn = [_frac(f["center"], bn) for f in new["faces"]]
    best: Match | None = None
    for m in ROTATIONS:
        pairs = []
        for i in need:
            f = old["faces"][i]
            c = _apply(m, _frac(f["center"], bo))
            d = _apply(m, f["normal"] if f["surface"] == "plane" else f.get("axis_dir") or (0, 0, 0))
            for j, g in enumerate(new["faces"]):
                if g["surface"] != f["surface"] or f.get("inner") != g.get("inner"):
                    continue
                if f["surface"] == "plane":
                    if _dot(d, g["normal"]) < 1 - 1e-6:
                        continue
                elif not g.get("axis_dir") or abs(_dot(d, g["axis_dir"])) < 1 - 1e-6:
                    continue
                cost = math.dist(c, fn[j]) + (W_LABEL if lo_[i] != ln_[j] else 0.0) + W_AREA * abs(math.log2(so[i] / sn[j]))
                if cost <= MAX_COST:
                    pairs.append((cost, i, j))
        got = Match(m)
        used: set[int] = set()
        for cost, i, j in sorted(pairs):
            if i not in got.faces and j not in used:
                got.faces[i] = j
                used.add(j)
                got.cost += cost
        got.lost = [i for i in need if i not in got.faces]
        if best is None or (len(got.lost), round(got.cost, 6)) < (len(best.lost), round(best.cost, 6)):
            best = got
    return best


def carry(old_face: Mapping, new_face: Mapping, m, p) -> list[float]:
    """旧面上的点 p 按相对位置搬到新面上（零件坐标），沿法向落回新面"""
    q = _apply(m, _frac(p, _face_box(old_face)))
    lo, hi = _face_box(new_face)
    x = [lo[k] + (min(0.5, max(-0.5, q[k])) + 0.5) * (hi[k] - lo[k]) for k in range(3)]
    n = new_face["normal"]
    d = _dot(n, [a - b for a, b in zip(x, new_face["point"], strict=True)])
    return [x[k] - d * n[k] for k in range(3)]


@dataclass
class Moved:
    match: Match
    datums: list[tuple[str, int]]                     # 基准 → 新零件的面
    near: list[tuple[int, tuple[float, float, float]]]   # 压紧点：新零件的面、目标位置
    notes: list[str] = field(default_factory=list)


def move(rec: Mapping, old: Mapping, new: Mapping) -> Moved:
    """旧方案的基准面、压紧点搬到新零件上。压紧面配不上的点丢掉并写明"""
    sch = rec["scheme"]
    press = [c for c in sch["contacts"] if c["role"] == "clamp" and "face" in c]
    dat = sch.get("datums", [])
    mt = match_faces(old, new, [d["face"] for d in dat] + [c["face"] for c in press])
    out = Moved(mt, [(d["id"], mt.faces[d["face"]]) for d in dat if d["face"] in mt.faces], [])
    for c in press:
        j = mt.faces.get(c["face"])
        if j is None:
            out.notes.append(f"旧压紧点 {c['name']} 压的面 F{c['face']} 在新零件上配不上，这个点没搬")
            continue
        out.near.append((j, tuple(round(v, 4) for v in carry(old["faces"][c["face"]], new["faces"][j], mt.rotation, c["point_mm"]))))
    for d in dat:
        if d["face"] not in mt.faces:
            out.notes.append(f"旧基准 {d['id']}（F{d['face']}）在新零件上配不上")
    return out


__all__ = ["FORMAT", "Hit", "Match", "Moved", "carry", "face_at", "fingerprint", "labels", "match_faces", "merged", "move", "rank", "record", "rel_at"]

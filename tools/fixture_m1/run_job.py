"""M1（ADR-0164 第 14 节）：按作业文件在真实零件上拼组合夹具、出可行性五项。不用 FreeCAD。

    python -m tools.fixture_m1.run_job examples/fixtures/m1/wqls_l_op10.json [输出.json]

每种元件库各拼一次：只用公开库里的真实件（看缺什么）；真实底板 ＋ 测试元件（看拼装和校核走得通）；
真实底板 ＋ 真实支承钉 ＋ 测试挡块、压板（M1b：底面支承换成真实件）。
"""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path

import yaml

from analysis.fea import heal as HEAL
from assist import fixture_design as D
from engine.fixture import family as FM
from engine.fixture import plan as P
from engine.fixture import realpart as R
from engine.result import FAIL, PASS, UNKNOWN, WARN
from engine.workholding import cutting as CUT

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "data" / "library" / "fixture_element"
REAL_STOCK = 6              # 公开库真实件每种按 6 件算（只为拼装搜索，不是库存数据；ADR-0215 侧压后可调挡块定位 3 件、侧压 3 件）
WORD = {PASS: "通过", WARN: "提醒", FAIL: "不通过", UNKNOWN: "判不了", "not_applicable": "不适用"}


def real_library():
    comps = {}
    for f in sorted(LIB.glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        comps[d["id"]] = d
    plates = [c for c in comps.values() if c["params"]["element_kind"]["value"] == "base_plate"]
    others = {k: c for k, c in comps.items() if c["params"]["element_kind"]["value"] != "base_plate"}
    return plates, others


def load(job_path: Path):
    job = json.loads(job_path.read_text(encoding="utf-8"))
    geom = R.Geometry.from_dict(json.loads((ROOT / job["geometry"]).read_text(encoding="utf-8")), job["note"])
    req = json.loads((ROOT / job["requirements"]).read_text(encoding="utf-8"))
    plan = json.loads((ROOT / job["plan"]).read_text(encoding="utf-8"))
    feats = {f["id"]: f for f in req["features"]}
    feats.update({a["id"]: a for a in plan.get("aux_features", []) if a["workpiece"] == job["workpiece"]})
    # 带件号的键（ADR-0218 S9）：工序引用别的件的特征（合件 p:b40 在上件上加工）时按件号找；面照几何条件在本件模型上找
    for wp in plan.get("workpieces", []):
        rq = wp.get("requirements", {}).get("path")
        if rq:
            for f in json.loads((ROOT / rq).read_text(encoding="utf-8"))["features"]:
                feats[f"{wp['id']}:{f['id']}"] = f
    feats.update({f"{a['workpiece']}:{a['id']}": a for a in plan.get("aux_features", [])})
    op = next(o for o in plan["operations"] if o["seq"] == job["operation"])
    setup = next(s for s in op["setups"] if s["id"] == job["setup"])
    s = job["settings"]
    v = lambda k: s[k]["value"] if k in s else None
    rj = R.Job(v("edge_margin_mm"), v("clamp_margin_mm"), v("clamp_count"),
               {k: x["value"] for k, x in s.get("tool_radius_mm", {}).items()}, float(v("slide_mm") or 0.0),
               v("spindle"), {k: x["value"] for k, x in s["pin_plate"].items()} if "pin_plate" in s else None,
               tuple(tuple(map(float, d)) for d in v("aux_push")) if "aux_push" in s else None,
               tuple((tuple(map(float, q)), tuple(map(float, d)), f) for q, d, f in
                     zip(s["side_push"]["points_mm"], s["side_push"]["dirs"],
                         list(s["side_push"].get("faces", [])) + [None] * len(s["side_push"]["points_mm"])))
               if "side_push" in s else None)
    return job, geom, setup, feats, rj


NAMES = {"step": "取哪个工步的切削力", "kienzle": "单位切削力表的行", "d_mm": "刀径 mm", "teeth": "齿数",
         "feed_per_rev_mm": "每转进给 mm", "ap_mm": "切深 mm", "ae_mm": "铣削宽度 mm", "kappa_deg": "主偏角 °",
         "radial_ratio": "径向力比", "axial_ratio": "轴向力比", "safety_factor": "安全系数选档",
         "friction_by_rule": "摩擦系数按手册表选", "side_clamp_torque_nm": "顶丝式侧压件拧紧力矩 N·m",
         "tip_mu": "顶丝端头摩擦系数（表的行）", "tightening_torque_nm": "目录侧压器拧紧力矩 N·m",
         "thread_friction": "螺纹摩擦系数", "feature": "算变形的加工面", "tol_mm": "平面度公差 mm",
         "elastic_modulus_mpa": "弹性模量 MPa", "poisson_ratio": "泊松比", "density_kg_m3": "密度 kg/m³",
         "contact_diameter_mm": "接触直径 mm", "friction": "接触摩擦系数", "mesh_sizes_mm": "有限元网格 mm",
         "aux_stiffness_n_per_mm": "辅助支承锁紧后刚度 N/mm", "aux_preload_n": "辅助支承弹簧推力 N", "aux_faces": "辅助支承所在曲面的面号",
         "edges": "刃数", "force_n": "轴向力 N", "direction": "力的方向", "pull_force_n": "拉紧件每点夹紧力 N", "side_push_force_n": "侧推缸每个推力 N",
         "spindle": "主轴方向", "margin_mm": "定位板外沿离销心 mm", "gap_mm": "板面比零件底面低 mm", "engage_mm": "销伸进孔 mm"}


def conditions(job: dict) -> tuple[P.Settings, R.Conditions]:
    """作业文件的工况数据（ADR-0218 S7）→ 设置和工况。数从出处表里读（Kienzle 表、吴拓手册摩擦表、族表），
    作业里只写选哪一行；示意值写明，结论旁边照列。没有 conditions 时返回空的（判不了照旧）"""
    c = job.get("conditions")
    if not c:
        return P.Settings(), R.Conditions()
    v = lambda d, k: d[k]["value"]
    ill = []

    def tag(item, name, d, *only):
        if d["tier"] == "示意值":
            ill.append((item, f"{name} {d['value']}（{d['source']}）", *only))
    cut = None
    if "cutting" in c:
        m = c["cutting"]
        rows = {r["key"]: r for r in yaml.safe_load((ROOT / "analysis/common/kienzle.yaml").read_text(encoding="utf-8"))["rows"]}
        row = rows[v(m, "kienzle")]
        fz = v(m, "feed_per_rev_mm") / v(m, "teeth")
        tooth = CUT.tooth_force_max_n(row["kc11_MPa"], row["mc"], fz, v(m, "ap_mm"), v(m, "ae_mm"), v(m, "d_mm"), v(m, "kappa_deg"))
        n = CUT.teeth_engaged(v(m, "teeth"), v(m, "ae_mm"), v(m, "d_mm"))
        text = (f"Kienzle（{row['key']}：kc1.1 {row['kc11_MPa']} MPa、mc {row['mc']}）：fz {fz:g}、ap {v(m, 'ap_mm'):g}、ae {v(m, 'ae_mm'):g}、"
                f"κ {v(m, 'kappa_deg'):g}°，每齿 {tooth:.0f} N × 同时切削 {n} 齿 = {tooth * n:.0f} N")
        cut = R.Cutting(tooth * n, v(m, "d_mm"), v(m, "radial_ratio"), v(m, "axial_ratio"), text)
        for k, d in m.items():                          # 凡标了示意值的都列（ADR-0218 S7）
            tag("夹得住", NAMES.get(k, k), d)
    cuts = []
    for m in c.get("cuts", []):                         # 按工步类型的切削载荷（ADR-0218 S9）
        cuts.append(_cut(m))
        for k, d in m.items():
            if isinstance(d, dict) and "tier" in d:
                tag("夹得住", f"{m['name']} {NAMES.get(k, k)}", d)
    for k, d in job.get("settings", {}).get("pin_plate", {}).items():   # 一面两销定位板的设计数（ADR-0218 S9）
        tag("装得上", "一面两销定位板" + NAMES.get(k, k), d)
    pull = None
    if "pull_force_n" in c:
        pull = (float(v(c, "pull_force_n")), c["pull_force_n"]["source"])
        tag("夹得住", NAMES["pull_force_n"], c["pull_force_n"])
    push = None
    if "side_push_force_n" in c:                         # 侧推缸推力（ADR-0218 S15）
        push = (float(v(c, "side_push_force_n")), c["side_push_force_n"]["source"])
        tag("夹得住", NAMES["side_push_force_n"], c["side_push_force_n"])
    if "side_push" in job.get("settings", {}):
        tag("装得上", "侧推的位置和方向", job["settings"]["side_push"])
    st = P.Settings(safety_factor=v(c, "safety_factor") if "safety_factor" in c else None,
                    friction_by_rule=bool(c.get("friction_by_rule", {}).get("value")),
                    tightening_torque_nm=dict(v(c, "tightening_torque_nm")) if "tightening_torque_nm" in c else {})
    if c.get("thread_friction", {}).get("value") == "family":
        st = replace(st, self_lock_friction={"thread": {"mu": FM.mu_thread(), "source": c["thread_friction"]["source"]}})
    tip = None
    if "tip_mu" in c:
        rows = {e["id"]: e for e in json.loads((ROOT / "schema/rules/clamp-friction.json").read_text(encoding="utf-8"))["entries"]}
        tip = (rows[v(c, "tip_mu")]["mu_high"], c["tip_mu"]["source"])     # 端头摩擦进推力公式分母：取上端，推力算小（偏安全）
        tag("夹得住", NAMES["tip_mu"], c["tip_mu"], "screw")
    torque = None
    if "side_clamp_torque_nm" in c:
        torque = float(v(c, "side_clamp_torque_nm"))
        tag("夹得住", NAMES["side_clamp_torque_nm"], c["side_clamp_torque_nm"], "screw")
    return st, R.Conditions(cut, torque, tip, tuple(dict.fromkeys(ill)), tuple(cuts), pull, push)


def _cut(m: dict) -> R.Cut:
    """作业里一个工步的切削数据 → R.Cut；主切削力按 Kienzle 从表里算（表的行由作业选）"""
    v = lambda k: m[k]["value"]
    feats = tuple(m["features"])
    if m["kind"] == "axial":
        return R.Cut("axial", feats, float(v("force_n")), f"轴向力 {v('force_n'):g} N（{m['force_n']['source']}）",
                     direction=tuple(map(float, v("direction"))), name=m["name"])
    rows = {r["key"]: r for r in yaml.safe_load((ROOT / "analysis/common/kienzle.yaml").read_text(encoding="utf-8"))["rows"]}
    row = rows[v("kienzle")]
    head = f"Kienzle（{row['key']}：kc1.1 {row['kc11_MPa']} MPa、mc {row['mc']}）"
    if m["kind"] == "mill":
        fz = v("feed_per_rev_mm") / v("teeth")
        tooth = CUT.tooth_force_max_n(row["kc11_MPa"], row["mc"], fz, v("ap_mm"), v("ae_mm"), v("d_mm"), v("kappa_deg"))
        n = CUT.teeth_engaged(v("teeth"), v("ae_mm"), v("d_mm"))
        text = (f"{head}：fz {fz:g}、ap {v('ap_mm'):g}、ae {v('ae_mm'):g}、κ {v('kappa_deg'):g}°，"
                f"每齿 {tooth:.0f} N × 同时切削 {n} 齿 = {tooth * n:.0f} N")
        sp = v("spindle") if "spindle" in m else None
        fd = v("feed") if "feed" in m else None
        if fd == "auto" and m["feed"].get("tier") != "出处":
            raise ValueError(f"{m['name']}：走刀方向“auto”只在工艺写了走刀要求时用，等级要是“出处”（ADR-0218 S12）")
        fd = fd if fd is None or isinstance(fd, str) else tuple(map(float, fd))
        if sp or fd:
            text += f"；主轴 {sp or '正反都算'}、走刀 {('系统选' if fd == 'auto' else fd) if fd else '各方向都算'}（ADR-0218 S12）"
        return R.Cut("mill", feats, tooth * n, text, v("d_mm"), v("radial_ratio"), v("axial_ratio"), name=m["name"],
                     spindle=sp, feed=fd, axial_sign=int(v("axial_sign")) if "axial_sign" in m else None)
    if m["kind"] == "bore":
        e = int(v("edges"))
        fe = v("feed_per_rev_mm") / e
        f1 = CUT.edge_force_n(row["kc11_MPa"], row["mc"], fe, v("ap_mm"), v("kappa_deg"))
        text = (f"{head}：每刃进给 {fe:g}（{v('feed_per_rev_mm'):g} / {e} 刃）、ap {v('ap_mm'):g}、κ {v('kappa_deg'):g}°，"
                f"每刃 {f1:.0f} N；进给力 = {v('axial_ratio'):g} × {f1:.0f} × {e}"
                + (f"；径向力 = {v('radial_ratio'):g} × 主切削力（多刃均布时抵消）" if "radial_ratio" in m else ""))
        rr = v("radial_ratio") if "radial_ratio" in m else None
        return R.Cut("bore", feats, f1, text, None, rr, v("axial_ratio"), e, name=m["name"])
    raise ValueError(f"切削工况类型只能是 mill、bore、axial：{m['kind']!r}")


def library(key: str, lib: dict, real_plates, real_comps):
    """作业里一套元件库 → (底板, 库存, 元件, 缺口反推的候选)。without：这套库不用的型号或整个系列（写系列号）——定版基准作业（附着算好的有限元结果）
    锁定定版那时的库，后来入库的元件不混进来；自动出方案（auto_plan）不锁，总用最新的库"""
    if out := set(lib.get("without", ())):
        names = {k: {c.get("model") or "", (c.get("model") or "").split("-")[0]} for k, c in real_comps.items()}
        if bad := out - set().union(*names.values()):
            raise ValueError(f"元件库 {key}：without 里的型号库里没有 {sorted(bad)}")
        real_comps = {k: c for k, c in real_comps.items() if not names[k] & out}
    if key == "real":
        plates, comps, stock = real_plates, real_comps, {k: REAL_STOCK for k in real_comps}
    else:
        _, stock, comps, _ = D.load_stock(ROOT / lib["stock"])
        plates = real_plates
        if "test_kinds" in lib:            # 只留测试库里这几类，其余换成公开库的真实件
            comps = {k: c for k, c in comps.items() if c["params"]["element_kind"]["value"] in lib["test_kinds"]}
            stock = {k: n for k, n in stock.items() if k in comps}
        for k, c in real_comps.items():
            if c["params"]["element_kind"]["value"] in lib.get("real_kinds", ()):
                comps[k], stock[k] = c, REAL_STOCK
        have = {c["params"]["element_kind"]["value"] for c in comps.values()}
        if bad := [k for k in (*lib.get("test_kinds", ()), *lib.get("real_kinds", ())) if k not in have]:
            raise ValueError(f"元件库 {key}：没有这几类元件 {bad}（类别写错或库里没有）")
    # 缺口反推（ADR-0218 S1）的候选：公开库里库存以外的真实件，加上作业指定的候选文件（ADR-0222 C3：测试目录侧压器）
    cands = {k: c for k, c in real_comps.items() if k not in comps}
    for f in lib.get("candidates", ()):
        c = json.loads((ROOT / f).read_text(encoding="utf-8"))
        cands[c["id"]] = c
    return plates, stock, comps, cands


def run(job_path: Path, adopt: bool = True, only: str | None = None, use_conditions: bool = True) -> dict:
    """adopt：采用补件决策（ADR-0218 S6，默认）；only：只跑这一套库（测试用）；
    use_conditions：用作业里的工况数据（ADR-0218 S7，默认），False 时和 S7 以前一样（缺的判不了）"""
    job, geom, setup, feats, rj = load(job_path)
    st, cond = conditions(job) if use_conditions else (P.Settings(), R.Conditions())
    real_plates, real_comps = real_library()
    out = {"job": str(job_path.relative_to(ROOT)), "note": job["note"], "step_sha256": geom.step_sha256, "runs": {}}
    if use_conditions and job.get("conditions"):
        out["conditions"] = job["conditions"]
        if "pin_plate" in job.get("settings", {}):
            out["pin_plate"] = job["settings"]["pin_plate"]
    for key, lib in job["libraries"].items():
        if only is not None and key != only:
            continue
        plates, stock, comps, cands = library(key, lib, real_plates, real_comps)
        res = R.run(geom, setup, feats, rj, plates, stock, comps, settings=st, candidates=cands, adopt=adopt, cond=cond)
        out["runs"][key] = to_dict(res, lib["text"])
        if use_conditions:
            deform(out["runs"][key], job_path, key, geom.step_sha256, f9_input(job_path, key, job, geom, feats, cond, res))
    return out


def f9_input(job_path: Path, key: str, job, geom, feats, cond, res) -> str | None:
    """有结果文件时重算这次的有限元输入指纹（不跑求解器），给 deform 比对"""
    if not job_path.with_name(job_path.stem + f"_f9_{key}.json").exists():
        return None
    from tools.fixture_m1 import f9_job as F
    try:
        st_, mach, mu, cl, _ = F.study(job, geom, feats, cond, res, Path("part.step"), 1.0)
    except (ValueError, KeyError, StopIteration) as e:
        return f"算不出：{e}"
    return F.fingerprint(st_, mach, mu, cl, job)


def deform(r: dict, job_path: Path, key: str, sha: str, fp: str | None = None) -> None:
    """有限元变形结果（ADR-0218 S8，`f9_job.py` 写的 <作业名>_f9_<库>.json）填进“变形可接受”：零件指纹要对得上、
    算的是同一套夹具（支承、夹紧点名一致）；对不上照旧判不了并写明"""
    f = job_path.with_name(job_path.stem + f"_f9_{key}.json")
    if not f.exists():
        return
    d = json.loads(f.read_text(encoding="utf-8"))
    it = r["items"]["变形可接受"]
    a = r.get("assembly") or {}
    names = sorted(n for n, _, _ in a.get("contacts", []))
    clamps = sorted(c["target"] for c in a.get("columns", []) if c.get("press"))
    if (d.get("step_sha256") != sha or sorted(d.get("info", {}).get("supports", [])) != names
            or (d.get("info", {}).get("clamps") != clamps and not d.get("info", {}).get("pins"))   # 一面两销的拉紧点不是压紧柱，靠输入指纹核
            or d.get("input_sha256") != fp
            or ("error" not in d and "result" not in d)):
        it["findings"].append([UNKNOWN, f"有限元结果 {f.name} 与这次的零件、夹具或输入数据对不上（重跑 f9_job.py）"])
        return
    if "error" in d:
        it["findings"] = [[UNKNOWN, (f"变形没算成：{d['error']}；零件模型要先修（请列进跨仓库需求），修好后重跑 f9_job.py")]]
        it["status"] = UNKNOWN
        return
    fs = [[x["status"], f"有限元（{m['name']}，网格 {'、'.join(f'{h:g}' for h in d['mesh_sizes_mm'])} mm）：{x['message']}"]
          for m in d["result"]["machined"] for x in m["findings"]]
    if "cut_w2_n" in d["info"]:
        cut_txt = f"F3 最不利的单一切削工况“{d['info']['worst_case']}”（不保证是让刀最大的）按半精铣缩放为 {d['info']['cut_w2_n']:.0f} N"
    else:                                          # 一面两销那条路（ADR-0218 S11）：变形工步在 F3 里 s* 最小的工况，力不缩放
        cut_txt = f"变形数据指定的工步在 F3 里 s* 最小的工况“{d['info']['worst_case']}”的切削力（不缩放，不保证是让刀最大的）"
    fs.append([WARN, f"有限元的输入：{cut_txt}；"
                     "接触直径、密度用了示意值，弹性模量取 EN 1561 区间下端（见方案书开头的表）；" + d["note"]])
    for x in d["result"].get("levels", []):          # 没算成的那层写明卡在哪一步、为什么（ADR-0218 S14）
        for k, nm in (("clamp", "只夹紧"), ("full", "加切削")):
            y = x.get(k) or {}
            if y.get("status") not in (None, "ok"):
                fs.append([UNKNOWN, f"有限元网格 {x.get('mesh_size_mm'):g} mm 那层{nm}没算成（{y.get('status')}）：{y.get('message', '')}"])
    lv = [x for x in d["result"].get("levels", []) if x.get("ok")]
    # 销在孔壁正对的两点各一个只推不拉的弹簧（ADR-0218 S11），总有一侧离开，不算“没压住”；只列支承点
    pins = {p[0] if isinstance(p, (list, tuple)) else p for p in d["info"].get("pins", [])}

    def _off(names):                                 # 销只一侧离开不列；两侧都离开（销完全没受力）照列
        names = list(names or [])
        return [n for n in names if n not in pins or (n[:-1] + ("b" if n.endswith("a") else "a")) in names]
    off = {k: _off((lv[-1].get(k) or {}).get("removed")) for k in ("clamp", "full")} if lv else {}
    for m in d["result"]["machined"]:
        if not m.get("trusted") and m.get("cutting_mm") is not None and m.get("springback_mm") is not None:
            # 可信度没过（如只算了一层、没判网格收敛）：照写算出的数，只作量级，不进判定（ADR-0218 S15）
            fs.append([WARN, (f"有限元算出的量级（{m['name']}，{m.get('why_not_trusted') or '可信度没过'}，不进判定）：让刀 {m['cutting_mm']:.3g} mm、"
                              f"夹紧回弹 {m['springback_mm']:.3g} mm，公差 {m['tol_mm']:g} mm")])
    aux = dict(d["info"].get("aux", []))             # 辅助支承（ADR-0218 S16）单列，用工序数据的名字
    off_aux = {k: [aux[n] for n in v if n in aux] for k, v in off.items()}
    off = {k: [n for n in v if n not in aux] for k, v in off.items()}
    if off.get("clamp") or off.get("full"):
        fs.append([WARN, (f"有限元里受拉离开的支承点（只推不拉、去掉后重算）：只夹紧时 {'、'.join(off['clamp']) or '无'}；"
                          f"加切削后 {'、'.join(off['full']) or '无'}——这些点没压住零件，夹紧力的方向、位置要人看")])
    if off_aux.get("full"):
        fs.append([WARN, (f"加切削后离开零件的辅助支承：{'、'.join(off_aux['full'])}——切削力把零件从它上面拉开，"
                          "这一工步它不起作用，位置、撑的方向要人看")])
    if d.get("friction"):
        # 全粘着偏刚、变形偏小：算出的“通过”不可信，降成提醒；“不通过”在偏小的前提下仍成立
        fs = [[WARN if st == PASS else st, m] for st, m in fs]
        fs.append([WARN, f"摩擦按{d['friction']}：支承、挡块与零件之间不滑，结果只作近似（ADR-0218 S10）"])
    h = d.get("heal") or {}
    if h.get("defeature_failed"):
        fs.append([WARN, f"去小圆角（半径不超过 {h.get('defeature_radius_mm') or 0:g} mm）没做成，按没去圆角的模型算（ADR-0218 S10）"])
    if h.get("fills") or h.get("defeatured") or h.get("notches"):
        v0, v1 = h["volume_before_mm3"], h["volume_after_mm3"]
        frac = abs(v1 - v0) / v0
        txt = f"有限元前修了零件模型（ADR-0218 S10）：相切零壁厚补料 {len(h.get('fills', []))} 处、共 {h.get('added_mm3') or 0:.1f} mm³"
        if h.get("outside_mm3"):
            txt += f"（补块两端伸出接触线 {HEAL.FILL_EXT:g} mm，其中落在零件外形外的 {h['outside_mm3']:.1f} mm³，ADR-0218 S13）"
        if h.get("defeature_radius_mm"):
            txt += f"；去掉半径不超过 {h['defeature_radius_mm']:g} mm 的小圆角 {len(h.get('defeatured', []))} 处"
        if h.get("notches"):
            txt += (f"；坏角（顶点公差超过 {HEAL.BAD_TOL:g} mm，圆角没做全）{len(h['bad_vertices'])} 个，连同周围挖掉 {len(h['notches'])} 块、"
                    f"共 {h.get('notch_removed_mm3') or 0:.1f} mm³（少了材料、变形算大，偏保守；原模型坏角处面没封闭，"
                    f"OpenCascade 算的原体积不准，体积变化按补、挖的量看，ADR-0218 S13）")
        changed = frac > 1e-4 or h.get("notches") or h.get("outside_mm3")     # 挖了坏角、补块伸出外形：不管体积变化多少都提醒
        fs.append([WARN if changed else PASS, txt + f"；体积 {v0:.0f} → {v1:.0f} mm³（变化 {100 * frac:.2f}%）"])
    it["findings"] = fs
    it["status"] = worst_status([x[0] for x in fs])
    r["verdict"] = worst_status([x["status"] for x in r["items"].values()])


def worst_status(ss) -> str:
    from engine.result import worst
    return worst(list(ss))


def hold_label(hold: dict, computed: bool, illustrative: bool) -> str | None:
    """“夹得住”的示意标签（ADR-0260 S2a）：F3 真算了、载荷用到示意值时，按 F3 自己的结论记“示意通过 / 示意不通过”。
    F3 以外有不通过的发现（压板碰零件、拧紧力矩超限等）不是示意的事：不加标签，照常记不通过（审查意见）"""
    if not (computed and illustrative):
        return None
    f3 = [s_ for s_, m in hold["findings"] if m.startswith("F3：")]
    if any(s_ == "fail" for s_, m in hold["findings"] if not m.startswith("F3")):
        return None
    if hold["status"] in ("pass", "warn", "unknown") and f3 and all(x == "pass" for x in f3):   # warn：只有“用了示意值”这类提醒
        return "示意通过"                                  # 别的项判不了（例如自研件额定值待复核）时总览另写“另有判不了的项”
    if hold["status"] == "fail" and "fail" in f3:
        return "示意不通过"
    return None


def label_note(hold: dict) -> str:
    """示意标签旁边的注：别的项判不了、或 F3 以外还有提醒时写出来，标签不把它们盖掉（审查意见）"""
    if hold["status"] == "unknown":
        return "另有判不了的项"
    if any(s_ == "warn" for s_, m in hold["findings"] if not m.startswith(("F3", "用了示意值"))):
        return "另有提醒"
    return ""


def to_dict(res: R.Result, text: str) -> dict:
    a = res.assembly
    d = {"library": text, "verdict": R.verdict(res), "datums": [[x, f"F{i}"] for x, i in res.datums],
         "points": [[n, list(p)] for n, p in res.points], "clamp_faces": [f"F{i}" for i in res.clamp_faces],
         "machined": [f"F{i}" for i in res.machined], "rotation": res.rotation,
         "items": {k: {"status": r.status, "findings": [[f.status, f.message] for f in r.findings]} for k, r in res.items.items()},
         "notes": res.notes}
    hold = d["items"].get("夹得住")
    lab = hold_label(hold, bool(res.cases), any(k == "夹得住" for k, *_ in res.illustrative)) if hold is not None else None
    if lab:
        hold["label"] = lab
        if lab == "示意通过" and label_note(hold):
            hold["label_note"] = label_note(hold)           # 读标签的地方别把总状态当成通过（审查意见）
    if a is not None:
        d["assembly"] = {"status": a.status, "plate": a.plate, "pose": a.pose, "bom": a.bom, "steps": a.steps, "stuck": a.stuck,
                         "notes": a.notes, "contacts": [[n, list(p), list(q)] for n, p, q in a.contacts],
                         "columns": [{"target": c.target, "cell": list(c.cell), "rot": c.rot,
                                      "parts": [{"id": p.elem.comp_id, "kind": p.elem.kind, "dims": [p.elem.L, p.elem.W, p.elem.H], "origin": list(p.origin), "rot": p.rot,
                                                 "solids": [[list(b.lo), list(b.hi)] for b in p.solid()]}
                                                for p in c.parts],
                                      "press": list(c.press) if c.press else None,
                                      **({"nose_shift_mm": c.nose_shift_mm} if c.press and c.parts[-1].elem.nose is not None else {}),
                                      "press_dir": list(c.press_dir) if c.press else None,
                                      "contact": list(c.contact) if c.contact else None}
                                     for c in a.columns],
                         "shown": [[n, list(b.lo), list(b.hi)] for n, b in res.shown]}   # 定位板、销等非元件柱的包络（画图用，ADR-0260 S6a）
    if res.bom_lines:                                   # 最终夹具的元件清单按来源分（ADR-0218 S6）
        d["bom_lines"] = res.bom_lines
    if res.adopted is not None:
        d["adopted"] = {"route": res.adopted.route, "comp": res.adopted.comp_id, "new_pieces": res.adopted.new_pieces}
        lo = res.located_only
        d["located_only"] = None if lo is None else {"status": lo.status, "plate": lo.plate, "bom": lo.bom}
    d["keepout"] = [[list(b.lo), list(b.hi)] for b in res.keepout]
    if res.gap is not None:
        d["gap"] = {"needs": [{"point": n.point, "push": list(n.push), "contact": list(n.contact), "height_mm": n.height_mm,
                               "room_mm": n.room_mm, "interface": n.interface, "force": n.force} for n in res.gap.needs],
                    "supplied": [[c, t] for c, t in res.gap.supplied], "ok_with": res.gap.ok_with,
                    "design_why": res.gap.design_why, "design": res.gap.design,
                    "plated": [[cid, a is not None, t, [c["id"] for c in mp]] for cid, a, t, mp in res.gap.plated],
                    "decision": None if res.gap.decision is None else {
                        "choice": None if res.gap.decision.choice is None else {
                            "route": res.gap.decision.choice.route, "comp": res.gap.decision.choice.comp_id,
                            "new_pieces": res.gap.decision.choice.new_pieces},
                        "reason": res.gap.decision.reason,
                        "options": [[o.route, o.comp_id, o.ok, o.new_pieces, o.total_pieces] for o in res.gap.decision.options]}}
    return d


def text(rec: dict) -> str:
    lines = [rec["note"]]
    for r in rec["runs"].values():
        lines.append(f"\n== {r['library']} → 结论 {WORD.get(r['verdict'], r['verdict'])}")
        for k, it in r["items"].items():
            lines.append(f"  {k}：{WORD.get(it['status'], it['status'])}")
            for st, m in it["findings"]:
                if st != PASS:
                    lines.append(f"     [{WORD.get(st, st)}] {m}")
        a = r.get("assembly")
        if a:
            lines.append(f"  拼装：{a['status']}，底板 {a['plate']}，元件 {sum(a['bom'].values()) if a['bom'] else 0} 件")
            for k, why in (a.get("stuck") or {}).items():
                lines.append(f"     卡在 {k}：{why}")
    return "\n".join(lines)


def _short(cid: str) -> str:
    parts = cid.split(".", 2)
    return parts[2] if len(parts) == 3 else cid


def solution_md(rec: dict) -> str:
    """方案书（ADR-0218 S6）：每套元件库一节——结论、元件清单（按来源）、拼装步骤、可行性六项、判不了的缺什么。
    全部取自记录（同一套确定性计算），这里只排版"""
    out = [f"# 夹具方案书：{rec['job']}", "", rec["note"], "",
           f"零件模型指纹 `{rec['step_sha256']}`。本文件由 `tools/fixture_m1/run_job.py` 从记录生成，不手改。", ""]
    c = rec.get("conditions")
    if c:
        rows = [(k, d) for k, d in c.items() if isinstance(d, dict) and "tier" in d]
        rows += [(k, d) for k, d in c.get("cutting", {}).items()]
        rows += [(k, d) for k, d in c.get("deform", {}).items() if isinstance(d, dict)]
        for m in c.get("cuts", []):                     # 按工步的切削数据（ADR-0218 S9）：数名前加工步
            rows += [(f"{m['name']}：{NAMES.get(k, k)}", d) for k, d in m.items() if isinstance(d, dict) and "tier" in d]
        rows += [(f"一面两销定位板：{NAMES.get(k, k)}", d) for k, d in (rec.get("pin_plate") or {}).items()]
        out += ["### 要人确认、现场标定的数", "", c.get("note", ""), "", "| 哪一种 | 数 | 取值 | 理由或出处 |", "|---|---|---|---|"]
        order = ("示意值", "工艺选定", "理论计算")
        for k, d in sorted((x for x in rows if x[1]["tier"] in order), key=lambda x: order.index(x[1]["tier"])):
            val = json.dumps(d["value"], ensure_ascii=False) if not isinstance(d["value"], str) else d["value"]
            out.append(f"| {d['tier']} | {NAMES.get(k, k)} | {val.replace('|', '/')} | {d['source']} |")
        out.append("")
    for key, r in rec["runs"].items():
        out += [f"## {key}", "", r["library"], "", f"**结论：{WORD.get(r['verdict'], r['verdict'])}**", ""]
        if key == "real":
            out += [(f"这套库的库存件数是拼装搜索用的假设（公开库真实件每种按 {REAL_STOCK} 件算，不是库存数据），"
                     "清单里的“库存现有”只表示库里有这种件。"), ""]
        a, ad = r.get("assembly"), r.get("adopted")
        if ad:
            lo = r.get("located_only") or {}
            out += [(f"原库拼不上夹紧（只拼了定位，{sum((lo.get('bom') or {}).values())} 件）；采用补件决策：**{ad['route']}**"
                     f"（{_short(ad['comp'])}，新件 {ad['new_pieces']} 件）。下面的清单、步骤、六项都按采用后的夹具。"), ""]
        if a and a["status"] == "ok":
            out += [f"底板 {_short(a['plate'])}，拼装 {sum(a['bom'].values())} 件。", "", "### 元件清单", "",
                    "| 来源 | 元件 | 件数 | 说明 |", "|---|---|---|---|"]
            for b in r.get("bom_lines", []):
                out.append(f"| {b['source']} | {_short(b['id'])} | {b['count']} | {b.get('note', '')} |")
            out += ["", "### 拼装步骤", ""] + [f"{i}. {t}" for i, t in enumerate(a["steps"], 1)] + [""]
        else:
            out += ["夹具没拼出来。", ""]
            for k, why in ((a or {}).get("stuck") or {}).items():
                out.append(f"- 卡在 {k}：{why}")
            out.append("")
        out += ["### 可行性六项", "", "| 项 | 结论 | 主要原因 |", "|---|---|---|"]
        gaps = []
        for k, it in r["items"].items():
            bad = [m for st, m in it["findings"] if st == it["status"]] or [""]
            bad.sort(key=lambda m: not m.startswith("采用补件决策"))     # 采用了补件决策时先说这一条
            out.append(f"| {k} | {WORD.get(it['status'], it['status'])} | {bad[0][:160].replace('|', '/')} |")
            gaps += [f"{k}：{m}" for st, m in it["findings"] if st == UNKNOWN]
        fix = [m for it in r["items"].values() for st, m in it["findings"] if m.startswith("反算")]
        dv = r["items"].get("变形可接受") or {}
        if dv.get("status") == FAIL:                    # 变形不通过：把超差的数和没压住零件的支承点列出来，给人改夹紧方案（ADR-0218 S10）
            fix += [f"变形：{m}" for st, m in dv["findings"] if st == FAIL or m.startswith("有限元里受拉离开")]
        if fix:
            out += ["", "### 不通过的项怎么改（给人迭代）", ""] + [f"- {m}" for m in dict.fromkeys(fix)]
        out += ["", "### 判不了的项缺什么（补上就能判）", ""]
        out += [f"- {g}" for g in dict.fromkeys(gaps)] or ["- 没有"]
        out.append("")
    return "\n".join(out)


if __name__ == "__main__":
    rec = run(Path(sys.argv[1]).resolve())
    if len(sys.argv) > 2:
        Path(sys.argv[2]).write_text(json.dumps(rec, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        Path(sys.argv[2]).with_suffix(".md").write_text(solution_md(rec), encoding="utf-8")
    print(text(rec))

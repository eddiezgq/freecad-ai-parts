"""七类典型零件的案例链（ADR-0260 S6a）：读语料结果（examples/fixtures/auto/，不重跑搜索），每个案例按方法这条链记一份——
零件模型 → 拓扑（面邻接矩阵 A_p）→ 零件族 → 方案族（骨架模板）→ 三矩阵（接触矩阵 C、夹具连接 A_f）→ 用了哪些砖 → 校核 → 缺口。
    PYTHONPATH=. python3 -m tools.fixture_m1.typical_cases
写 examples/fixtures/cases/<零件>/case.json 和 examples/fixtures/cases/cases.json。只汇总、不判任何东西。
"""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

from engine.fixture import matrices as MX
from tools.fixture_m1 import library_coverage as LC

ROOT = Path(__file__).resolve().parents[2]
AUTO = ROOT / "examples/fixtures/auto"
OUT = ROOT / "examples/fixtures/cases"

# ADR-0260 第三节的七个验收案例：大类 → 零件
CASES = [("箱体", "wqls_l"), ("板", "nist_ftc_09"), ("薄壁", "nist_ctc_03"), ("块", "nist_ftc_06"),
         ("盘套", "nist_ftc_11"), ("轴", "wq_lowershaft"), ("叉架", "wq_takeuplever")]
LIB = "real"                                             # 真件库（目录件 + 自研件）；测试库只用来核对算法

ROLE = {"support": "支承", "locate": "定位", "clamp": "压紧", "aux": "辅助支承"}
SURF = {"plane": "平面", "cylinder": "圆柱面", "cone": "圆锥面", "other": "其他曲面", "torus": "圆环面", "sphere": "球面"}
EDGE = {"concave": "凹", "convex": "凸", "smooth": "相切", "tangent": "相切"}
GAP_WORDS = ("库里没有", "缺", "要做", "没标", "没写", "拼不上", "够不着", "落不到", "放不下", "放不到", "辅助支承")


def _read(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def _geometry(rec: dict) -> Path:
    g = Path(rec["geometry"])
    return g if g.is_absolute() else ROOT / g


def topology(geom: dict) -> dict:
    """A_p 的摘要：面按类型计数、边按凹凸计数（面邻接矩阵的非零元）"""
    faces = Counter(SURF.get(f["surface"], f["surface"]) for f in geom["faces"])
    edges = Counter(EDGE.get(e["kind"], e["kind"]) for e in geom.get("edges", []))
    lo, hi = geom["bbox_mm"]
    return {"faces": len(geom["faces"]), "face_types": dict(faces.most_common()), "edges": sum(edges.values()),
            "edge_types": dict(edges.most_common()), "bbox_mm": [round(hi[k] - lo[k], 1) for k in range(3)]}


def family(part: str, fam: dict) -> dict:
    p = next((x for x in fam["parts"] if x["part"] == part), None)
    grp = next((g for g in fam["groups"] if part in g["members"]), None)
    return {"code": p and p["code"], "class": p and p["class"], "preferred": p and p["preferred"],
            "fingerprint_labels": p and p["labels"],
            "group": grp and {"key": f"{grp['class']} · {grp['mode']}", "members": grp["members"]},
            "nearest": p and [{"part": n[0], "similarity": n[-1]} for n in p["nearest"]]}


def contacts(run: dict) -> dict:
    """接触矩阵 C 的摘要：每行一个接触（角色、接触类型、元件），按角色计数"""
    rows = (run.get("system") or {}).get("rows", [])
    by = Counter(ROLE.get(r["role"], r["role"]) for r in rows)
    kinds = Counter(f"{ROLE.get(r['role'], r['role'])} · {r.get('element') or r.get('kind') or '—'}" for r in rows)
    return {"rows": len(rows), "by_role": dict(by), "by_element": dict(kinds.most_common()),
            "in_rank": sum(1 for r in rows if r.get("in_rank"))}


def bricks(run: dict) -> list[dict]:
    """用了哪些砖：清单每行（元件、件数、来源）"""
    out = []
    for b in run.get("bom_lines") or []:
        src = b.get("source") or ""
        kind = "自研" if "自研" in src or "fap-design" in b["id"] or b["id"].startswith("MADE") else \
            "标准件" if src.startswith("标准件") else ("目录" if "norelem" in b["id"] or ".kurt-" in b["id"] or ".roehm-" in b["id"] or "catalog" in src else "其他")
        out.append({"id": b["id"], "count": b.get("count"), "source": src, "kind": kind})
    return out


def checks(run: dict) -> dict:
    items = run.get("items") or {}
    out = {k: v.get("status") for k, v in items.items()}
    hold = items.get("夹得住") or {}
    msg = next((f[1] for f in hold.get("findings", []) if f[1].startswith("F3：夹")), "")
    s, req = re.search(r"([\d.]+) 倍", msg), re.search(r"不小于 ([\d.]+) 倍", msg)
    out["夹得住_结论"] = hold.get("label")
    out["夹得住_示意"] = (hold.get("label") or "").startswith("示意")   # 示意结论：不是正式通过 / 不通过（ADR-0260 S2a）
    out["夹得住_s"] = float(s[1]) if s else None
    out["夹得住_要求"] = float(req[1]) if req else None
    return out


def gaps(run: dict) -> list[str]:
    """缺口和判不了的：不通过、判不了的在前，提醒在后；同一种自研压板在几个压紧区各报一次的只列一次"""
    seen, out = set(), []
    rows = [(st, k, msg) for k, v in (run.get("items") or {}).items() for st, msg in v.get("findings", [])]
    for st, k, msg in sorted(rows, key=lambda r: r[0] == "warn"):
        if st in ("fail", "unknown", "warn") and any(w in msg for w in GAP_WORDS) and not LC.SKIP.search(msg):
            t = msg[:220]
            made = re.search(r"按自研压板族生成 (\S+?)（", msg)
            key = made[1] if made else t
            if key not in seen:
                seen.add(key)
                out.append(f"{k}：{t}")
    return out[:12] + ([f"（另有 {len(out) - 12} 条没列）"] if len(out) > 12 else [])


def case(cls: str, part: str, fam: dict, rec: dict | None = None) -> dict:
    """rec：现成的方案记录（送件的结果，ADR-0260 S17），不给读语料结果"""
    rec = rec or _read(AUTO / f"{part}_auto.json")
    geom = _read(_geometry(rec))
    run = rec["runs"][LIB]
    sk = rec.get("skeleton") or {}
    if run.get("scheme"):
        sk = {**sk, "template": run["scheme"].get("family")}
        if MX.is_template(sk["template"]):                                    # 直接模板不在装夹码骨架里（ADR-0260 S18）
            e = MX.scheme_family(sk["template"])
            sk |= {"mode": e["mode"], "name": e["name"], "elements": [{"role": "locate", "count": len(e["locate"]), "where": "；".join(e["locate"])}]}
    asm = run.get("assembly") or run.get("scheme") or {}
    return {
        "class": cls, "part": part, "geometry": rec["geometry"], "step_sha256": rec.get("step_sha256"),
        "topology": topology(geom),
        "family": family(part, fam),
        "clamp_code": rec.get("code") or {"text": "—"},
        "scheme_family": {"mode": sk.get("mode"), "name": sk.get("name"), "template": sk.get("template"),
                          "skeleton": sk.get("elements")},
        "contact_matrix": contacts(run),
        "kits": run.get("kits"),                        # 小零件：大砖、小砖两套，两种示意载荷的结果（ADR-0260 S9）；别的零件没有
        **{k: run[k] for k in ("plates", "drill") if run.get(k)},   # 标准底板、按零件开孔两套的比较，开孔表（ADR-0260 S11）
        **({"bend": _read(OUT / part / "bend.json")} if (run.get("drill") or {}).get("pad_loads") and (OUT / part / "bend.json").exists() else {}),   # 零件弯曲估算（ADR-0260 S12，bend_estimate.py）
        **({"side_clamps": sum(1 for c in cols if c.get("press") and (c.get("press_dir") or [0, 0, -1])[2] > -0.5)}
           if (cols := (run.get("assembly") or {}).get("columns")) else {}),   # 从侧面推零件的件数；模板放件没有元件柱，不写
        "fixture_matrix": {"plate": asm.get("plate"), **({"base_plate": run["base_plate"]} if run.get("base_plate") else {}), "elements": sum((asm.get("bom") or {}).values()) or None,
                           "steps": len(asm.get("steps") or [])},
        **({"load_height": {"load_z_mm": float(m[1]), "top_z_mm": float(m[2])}} if (m := next((m for _, t in run["items"]["夹得住"]["findings"] if (m := re.match(
            r"切削载荷放的高度是离底板 ([\d.]+) mm.*?最高到 ([\d.]+) mm", t))), None)) else {}),      # 零件最高处不是平面（ADR-0260 S18）
        "bricks": bricks(run),
        "checks": checks(run),
        **({"crush": run["crush"]} if run.get("crush") else {}),      # 压不压得坏（ADR-0260 S23）：没有这一项就是没查过，不能当过关
        "notes": [n for n in run.get("notes", []) if "ADR-0260 S5" in n or "ADR-0260 S9" in n or "ADR-0260 S11" in n],
        "gaps": gaps(run),
        "seconds": rec.get("seconds"),
    }


def main() -> None:
    fam = _read(AUTO / "part_families.json")
    OUT.mkdir(parents=True, exist_ok=True)
    allc = []
    for cls, part in CASES:
        c = case(cls, part, fam)
        d = OUT / part
        d.mkdir(exist_ok=True)
        (d / "case.json").write_text(json.dumps(c, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        allc.append({"class": cls, "part": part, "label": c["checks"]["夹得住_结论"], "s": c["checks"]["夹得住_s"],
                     "scheme": c["scheme_family"]["name"], "family": c["family"]["group"] and c["family"]["group"]["key"],
                     "bricks": len(c["bricks"]), "gaps": len(c["gaps"]), "crush": (_read(AUTO / f"{part}_auto.json")["runs"]["real"].get("crush") or {}).get("status", "unknown")})
        print(cls, part, c["checks"]["夹得住_结论"], c["checks"]["夹得住_s"], c["scheme_family"]["name"], len(c["bricks"]))
    (OUT / "cases.json").write_text(json.dumps({"format": "fixture-typical-cases/1", "library": LIB,
                                                "note": "ADR-0260 S6a：七类典型零件的案例链，从语料结果汇出",
                                                "cases": allc}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

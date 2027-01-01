"""结果进 FreeCAD 原生后处理（ADR-0093 补充十二第 2 步）。需要 FreeCAD。

本仓库算完（`analysis.fea.run_study(study, keep_dir=…)`）会把各静力 / 模态步最终那次求解的 CalculiX 结果文件留在
`keep_dir/<分析步 id>/job.frd`。这里用 FreeCAD 自带的读取器（`feminout.importCcxFrdResults.importFrd`）读进来：
网格、力学结果对象、VTK 结果管线都是 FEM 工作台的原生对象，剖切、截面、变形放大、等值线、动画、探针直接能用。

结果对象上另记本仓库的结论：可信度、安全系数（或不给的原因）、避开约束面的最大应力及其位置；
可信度不通过 / 未知的，名字上写明。FreeCAD 的“最大 von Mises”是全场最大（含约束面附近的奇异点），
本仓库报告用的是避开约束面的值——两者不同是正常的，任务面板里两个都显示。
"""

from __future__ import annotations

import json
import math
from pathlib import Path

from assist.i18n import tr as T

VERDICT = {"pass": "通过", "fail": "不通过", "unknown": "未知", None: "未知"}


def _prop(obj, name: str, value: str) -> None:
    if name not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", name, T("零件库结论"), T("零件库 / 有限元的结论（只读）"))
        obj.setEditorMode(name, 1)
    setattr(obj, name, value)


def _import_frd(analysis, frd: Path, prefix: str, kind: str) -> list:
    """用 FreeCAD 自带的读取器读一步的结果，返回新建的对象。
    FreeCAD 1.1 的读取器会把结果写进分析里已有的管线：分步加载、多个分析步时，后一步盖掉前一步的应力云图和接触结果
    （12-31 服务器验收 53044499738 查出）。读之前先把已有的管线从分析里拿开，读完放回去，每一步各有一条"""
    from feminout import importCcxFrdResults

    doc = analysis.Document
    before = {o.Name for o in doc.Objects}
    held = [o for o in analysis.Group if o.TypeId == "Fem::FemPostPipeline"]
    for o in held:
        analysis.removeObject(o)
    try:
        importCcxFrdResults.importFrd(str(frd), analysis, prefix, kind)
    finally:
        new = [o for o in doc.Objects if o.Name not in before]
        for o in held:
            analysis.addObject(o)
    return new


def results_to_fem(analysis, result: dict, keep_dir: str | Path) -> dict:
    """把结果读进分析节点。返回 {"results": [对象名…], "pipelines": [对象名…], "error_maps": [误差分布图…], "skipped": [原因…]}"""
    doc = analysis.Document
    out: dict[str, list] = {"results": [], "pipelines": [], "error_maps": [], "skipped": []}
    if result.get("status") != "ok":
        out["skipped"].append("结果没算成，不读")
        return out
    for st in result["data"].get("steps") or []:
        frd = Path(keep_dir) / st["id"] / "job.frd"
        if st["type"] not in ("static", "modal"):
            out["skipped"].append(f"分析步 {st['id']}（{st['type']}）：结果没有逐点场数据可读，点“结果曲线”看曲线，数值看报告"
                                  if st["type"] in ("harmonic", "response_spectrum", "transient", "creep", "collapse", "fracture", "crack_growth", "rotor", "drop") else
                                  f"分析步 {st['id']}（{st['type']}）：结果没有逐点场数据可读，看报告里的数值")
            continue
        if not frd.is_file():
            out["skipped"].append(f"分析步 {st['id']}：没有留下结果文件（计算时要给 keep_dir）")
            continue
        for o in _import_frd(analysis, frd, f"{st['id']}_", "frequency" if st["type"] == "modal" else ""):
            if o.TypeId == "Fem::FemResultObjectPython":
                _annotate(o, st)
                out["results"].append(o.Name)
            elif o.TypeId == "Fem::FemPostPipeline":
                out["pipelines"].append(o.Name)
                if st.get("stage"):                       # 每一步一条应力云图，看得出是哪一步
                    o.Label = f"{o.Label} {st['stage']['name']}"
        if st["type"] == "static":                       # 细则-F5b 决定 3：坏单元、局部改直的单元在模型树里标出来
            g = markers(analysis, st)
            if g:
                out.setdefault("markers", []).append(g)
        fa = result["data"].get("fatigue") or {}
        fstep = fa.get("step") or next((x["id"] for x in result["data"].get("steps") or [] if x["type"] == "static"), None)
        if fa and st["id"] == fstep:                     # 细则-F11 决定 6：疲劳的结论写在这一步的结果对象上，寿命另建一条云图管线
            ro = next((doc.getObject(n) for n in out["results"] if doc.getObject(n) and n.startswith(st["id"])), None)
            if ro is not None:
                _prop(ro, "FapFatigue", "\n".join(fatigue_lines(fa)))
                lf = Path(keep_dir) / st["id"] / "fatigue_life.json"
                if lf.is_file():
                    fm = ro.Mesh.FemMesh
                    vtu = Path(keep_dir) / st["id"] / "fatigue.vtu"
                    vtu.write_text(fatigue_vtu({int(k): tuple(v) for k, v in fm.Nodes.items()},
                                               [list(fm.getElementNodes(e))[:4] for e in fm.Volumes],
                                               json.loads(lf.read_text(encoding="utf-8"))), encoding="utf-8")
                    pl = doc.addObject("Fem::FemPostPipeline", f"{st['id']}_Fatigue")
                    pl.read(str(vtu))
                    pl.Label = T(f"{st['id']} 疲劳寿命（lg 遍，一遍 = 整条历程）") if fa.get("loading") == "history" else T(f"{st['id']} 疲劳寿命（lg 次）")
                    analysis.addObject(pl)
                    pl.touch()
                    doc.recompute()
                    if getattr(pl, "ViewObject", None) is not None:
                        pl.ViewObject.DisplayMode = "Surface"
                        try:                                 # 显示的量直接选寿命（不选就是灰的）
                            pl.ViewObject.Field = T("疲劳寿命 lg(次)")
                        except (ValueError, TypeError, AttributeError):
                            pass
                    out["pipelines"].append(pl.Name)
        ef = Path(keep_dir) / st["id"] / "error_field.json"
        if st["type"] == "static" and ef.is_file():       # 细则-F14 决定 4（9.4）：误差分布云图
            vtu = ef.with_suffix(".vtu")
            vtu.write_text(surface_vtu(json.loads(ef.read_text(encoding="utf-8")), (("error", ERROR_FIELD),)), encoding="utf-8")
            pl = doc.addObject("Fem::FemPostPipeline", f"{st['id']}_Error")
            pl.read(str(vtu))
            pl.Label = T(f"{st['id']} 误差分布（总误差估计 {(st.get('error_estimate') or {}).get('error_ratio') or 0:.2%}）")
            analysis.addObject(pl)
            pl.touch()
            doc.recompute()
            if getattr(pl, "ViewObject", None) is not None:
                pl.ViewObject.DisplayMode = "Surface"
                try:
                    pl.ViewObject.Field = T(ERROR_FIELD)
                except (ValueError, TypeError, AttributeError):
                    pass
                pl.ViewObject.Visibility = False           # 不盖住应力云图；要看时在模型树里显示
            out["error_maps"].append(pl.Name)
        cf = Path(keep_dir) / st["id"] / "contact_fields.json"
        if st["type"] == "static" and cf.is_file():       # 细则-F4 PR ④：FreeCAD 读结果文件不认接触块，另建一条接触结果管线
            vtu = cf.with_suffix(".vtu")
            vtu.write_text(contact_vtu(json.loads(cf.read_text(encoding="utf-8"))), encoding="utf-8")
            pl = doc.addObject("Fem::FemPostPipeline", f"{st['id']}_Contact")
            pl.read(str(vtu))
            pl.Label = T(f"{st['id']} 接触结果（状态、压力、穿透、滑移）")
            analysis.addObject(pl)
            pl.touch()
            doc.recompute()                                   # 先算再设显示方式：FreeCAD 1.1.4 里一次建几条管线时，反过来“显示的量”下拉里只有 None（12-31 服务器验收）
            if getattr(pl, "ViewObject", None) is not None:
                pl.ViewObject.DisplayMode = "Surface"
            pl.touch()
            out["pipelines"].append(pl.Name)
    doc.recompute()
    return out


def rotor_lines(st: dict) -> list[str]:
    """转子（细则-F18）：算完先说临界转速和离工作转速多远，没过的核查说原因与改法"""
    from analysis.fea.trust import say

    c = [f"{x['rpm']:.0f}" for x in st["criticals"] if x["excited"] and x["in_range"]]
    top = f"{st['max_speed_rpm']:g}"
    out = [T(f"会被不平衡量激起来的临界转速：{', '.join(c)} 转/分") if c else T(f"{top} 转/分以内没有会被不平衡量激起来的临界转速")]
    m = st.get("margin") or {}
    if m.get("ratio") is not None:
        out.append(T(f"工作转速离最近的临界转速 {m['ratio']:.0%}（要求的距离：{T('未填') if m.get('required_ratio') is None else format(m['required_ratio'], '.0%')}）：{T(VERDICT[m['verdict']])}"))
    s = st.get("stability")
    if s and not s["stable_to_max"]:
        out.append(T(f"从 {s['threshold_rpm']:.0f} 转/分起不稳定：不用外力也会越晃越大"))
    return out + [f"{T(i['name'])}{T('：')}{T(say(i))}" for i in (st.get("trust") or {}).get("items") or [] if i["verdict"] != "pass"]


def done_text(res: dict, mesh: str, skipped: list[str], notes: list[str]) -> str:
    """算完的提示。逐段翻译再拼：整段拼好再翻，后面跟着别的行时英文界面会漏出中文（细则-F18 服务器验收截图）"""
    v = T({"pass": "通过", "fail": "不通过"}.get(res["data"].get("trust_verdict"), "未知"))
    steps = res["data"].get("steps") or []
    from freecad_addon.fc import fem_drop, fem_stages

    rot = fem_stages.slip_lines(res["data"]) + [x for s in steps if s.get("type") == "rotor" for x in rotor_lines(s)] + [x for s in steps if s.get("type") == "drop" for x in fem_drop.lines(s)]
    return (T(f"算完。整体可信度：{v}。\n结果已放进“分析”节点，可用 FEM 工作台的剖切、变形放大查看。\n") + "".join(x + "\n" for x in rot) + mesh
            + "".join(T(x) + "\n" for x in skipped) + "\n".join(T(x) for x in notes))


def _annotate(o, st: dict) -> None:
    tr = st.get("trust") or {}
    v = tr.get("verdict")
    _prop(o, "FapStep", st["id"])
    if st.get("stage"):                                   # 分步加载（细则-F24）：模型树里看得出是哪一步
        x = st["stage"]
        _prop(o, "FapStage", T(f"第 {x['index']} 步，共 {x['of']} 步：") + x["name"])
        o.Label = f"{o.Label} {x['name']}"
    if st["type"] == "static":
        _prop(o, "FapTrust", T(VERDICT.get(v)) + T("：") + T("；").join(f"{T(i['name'])}{T('：')}{T(VERDICT.get(i['verdict']))}"
                                                                    for i in tr.get("items") or []))
        bad = [i for i in tr.get("items") or [] if i.get("verdict") != "pass"]
        if bad:                                   # F9-9：没过的项说原因与改法
            from analysis.fea.trust import say

            _prop(o, "FapTrustWhy", T("；").join(f"{T(i['name'])}{T('：')}{T(say(i))}" for i in bad))
        _prop(o, "FapVmMaxMpa", json.dumps({"value": st.get("vm_max_mpa"), "at_mm": st.get("vm_max_at"),
                                            "note": "避开约束面的最大 von Mises 应力（本仓库报告用这个值）"}, ensure_ascii=False))
        if st.get("safety_factor") is not None:
            _prop(o, "FapSafetyFactor", T(f"{st['safety_factor']}（按{st.get('strength_kind', '')} {st.get('strength_mpa')} MPa）"))
        else:
            _prop(o, "FapSafetyFactor", T("不给：") + T(str(st.get("safety_factor_withheld") or "没有算出")))
        if v != "pass":
            o.Label = T(o.Label + f"（可信度{VERDICT.get(v)}）")
        if st.get("contact", {}).get("pairs"):
            _prop(o, "FapContact", "\n".join(contact_lines(st)))
        if st.get("links"):
            _prop(o, "FapLinks", "\n".join(link_lines(st)))
        if st.get("bolts"):                              # 细则-F11 决定 2：每根螺栓的预紧、工作力、剩余夹紧力、松脱与强度
            _prop(o, "FapBolts", "\n".join(bolt_lines(st)))
        if st.get("temperatures"):                       # 细则-F11 决定 4、5：各实体温度范围与按温度强度的安全系数
            _prop(o, "FapTemperatures", "\n".join(temperature_lines(st)))
        if any(p.get("kind") == "section" for p in st.get("probes") or []):
            _prop(o, "FapSections", "\n".join(section_lines(st)))
        if st.get("linearized"):                         # 细则-F13 PR ⑥（9.2）：应力线性化
            _prop(o, "FapLinearized", "\n".join(linear_lines(st)))
        if st.get("rubber"):                             # 细则-F14 决定 1
            _prop(o, "FapRubber", "\n".join(rubber_lines(st)))
        if st.get("plies"):                              # 细则-F15 决定 2
            _prop(o, "FapPlies", "\n".join(ply_lines(st)))
        if st.get("ortho"):                              # 细则-F15 决定 1
            _prop(o, "FapOrtho", "\n".join(ortho_lines(st)))
        if st.get("adaptive"):                           # 细则-F14 决定 4
            _prop(o, "FapAdaptive", "\n".join(adaptive_lines(st)))
        if st.get("mesh_quality"):                       # 细则-F5b 决定 4：按壁厚放细、小圆角、坏单元，界面上看得见
            _prop(o, "FapMesh", "\n".join(mesh_lines(st)))
    else:
        items = tr.get("items") or []
        _prop(o, "FapTrust", T("模态：频率见报告；振型可在此查看") + ("\n" + T(VERDICT.get(v)) + T("：") + T("；").join(
            f"{T(i['name'])}{T('：')}{T(VERDICT.get(i['verdict']))}" for i in items) if items else ""))


# ---------------------------------------------------------------- 接触与连接（细则-F4 PR ④）

FIELDS = (("status", "接触状态（0 开，1 粘着 / 合，2 滑动）"), ("pressure_mpa", "接触压力（MPa）"),
          ("penetration_mm", "穿透（mm）"), ("slip_mm", "滑移（mm）"))


ERROR_FIELD = "误差（与平均应力水平之比）"


def contact_vtu(f: dict) -> str:
    """接触结果场 → VTK 非结构网格：从面三角形，节点上四个量"""
    return surface_vtu(f, FIELDS)


def surface_vtu(f: dict, fields) -> str:
    """表面三角形上的节点量 → VTK 非结构网格（XML，ASCII）；量名按界面语言。不需要 FreeCAD"""
    from xml.sax.saxutils import quoteattr

    pts = " ".join(f"{x:.9g} {y:.9g} {z:.9g}" for x, y, z in f["points_mm"])
    con = " ".join(str(i) for t in f["triangles"] for i in t)
    off = " ".join(str(3 * (k + 1)) for k in range(len(f["triangles"])))
    arrays = "".join(f'<DataArray type="Float64" Name={quoteattr(T(name))} format="ascii">'
                     + " ".join(f"{v:.9g}" for v in f[key]) + "</DataArray>\n" for key, name in fields)
    return ('<?xml version="1.0"?>\n<VTKFile type="UnstructuredGrid" version="0.1" byte_order="LittleEndian">\n'
            f'<UnstructuredGrid><Piece NumberOfPoints="{len(f["points_mm"])}" NumberOfCells="{len(f["triangles"])}">\n'
            f'<Points><DataArray type="Float64" NumberOfComponents="3" format="ascii">{pts}</DataArray></Points>\n'
            f'<Cells><DataArray type="Int64" Name="connectivity" format="ascii">{con}</DataArray>\n'
            f'<DataArray type="Int64" Name="offsets" format="ascii">{off}</DataArray>\n'
            f'<DataArray type="UInt8" Name="types" format="ascii">{" ".join(["5"] * len(f["triangles"]))}</DataArray></Cells>\n'
            f"<PointData>{arrays}</PointData>\n</Piece></UnstructuredGrid></VTKFile>\n")


def _pct(x) -> str:
    return f"{100 * x:.1f} %" if isinstance(x, (int, float)) else "—"


def contact_lines(st: dict) -> list[str]:
    """接触报告表（每对一行）：状态面积占比、最大压力、法向合力、最大穿透、滑移、开着处最大间隙、作用—反作用"""
    out = []
    for k, p in enumerate(st["contact"]["pairs"], 1):
        if "stick_fraction" in p:
            state = T(f"开 {_pct(p.get('open_fraction'))}、粘着 {_pct(p.get('stick_fraction'))}、滑动 {_pct(p.get('slide_fraction'))}")
        else:
            state = T(f"开 {_pct(p.get('open_fraction'))}、合 {_pct(p.get('closed_fraction'))}")
        ar = p.get("action_reaction")
        arx = T(f"；作用—反作用差 {_pct(ar['mismatch'])}") if ar else ""
        out.append(T(f"接触 {p.get('id') or k}：{state}；最大压力 {p.get('max_pressure_mpa')} MPa；法向合力 {p.get('normal_force_n')} N；"
                     f"最大穿透 {p.get('max_penetration_mm')} mm；最大滑移 {p.get('max_slip_mm')} mm；"
                     f"开着处最大间隙 {p.get('max_gap_mm')} mm") + arx)
    stab = st["contact"].get("stabilized")
    if stab:
        out.append(T(f"稳定弹簧（零件 {'、'.join(stab.get('bodies') or [])} 只靠接触挂着）分走总载荷的 {_pct(stab.get('share'))}"))
    return out


LINK_ZH = {"spring": "弹簧", "bushing": "衬套", "bearing": "轴承", "joint": "关节", "bolt": "螺栓"}


def link_lines(st: dict) -> list[str]:
    """连接力（每个连接一行，局部坐标）：力、力矩、相对位移、相对转角；接地的注明"""
    def v(x):
        return "(" + ", ".join(f"{float(c):.4g}" for c in x) + ")" if x is not None else "—"
    out = []
    for k in st["links"]:
        name = T(LINK_ZH.get(k.get("type"), k.get("type") or ""))
        ground = T("（接地）") if k.get("grounded") else ""
        out.append(T(f"{name} {k.get('id') or ''}{ground}：力 {v(k.get('force_n'))} N，力矩 {v(k.get('moment_nmm'))} N·mm（局部坐标）；"
                     f"相对位移 {v(k.get('relative_translation_mm'))} mm，相对转角 {v(k.get('relative_rotation_rad'))} rad"))
    return out


def bolt_lines(st: dict) -> list[str]:
    """螺栓（细则-F11 决定 2）：每根一行——预紧力、工作力、增量、剩余夹紧力、利用率，松脱与强度的判定"""
    out = []
    for b in st["bolts"]:
        if b.get("kind") != "connector":                 # 建了螺栓实体的预紧截面
            out.append(T(f"螺栓 {b.get('id') or ''}（预紧截面）：预紧力 {b.get('preload_n')} N，最终 {b.get('force_n')} N"))
            continue
        lo, sg = b.get("loosening") or {}, b.get("strength") or {}
        clamp = f"{b['residual_clamp_n']:.4g} N" if b.get("residual_clamp_n") is not None else T("—（被连件绑定，判不了）")
        u = sg.get("utilization", sg.get("utilization_axial"))
        util = _pct(u) + (T("（只算轴向）") if "utilization" not in sg and u is not None else "")
        out.append(T(f"螺栓 {b['id']}：预紧力 {b['preload_n']:.4g} N，工作力 {b['force_n']:.4g} N（增量 {b['increment_n']:.4g} N），"
                     f"剩余夹紧力 {clamp}；保证应力利用率 {util}；"
                     f"松脱{VERDICT.get(lo.get('verdict'), '未知')}，强度{VERDICT.get(sg.get('verdict'), '未知')}"))
    return out


def temperature_lines(st: dict) -> list[str]:
    """温度（细则-F11）：每个实体一行——来源、温度范围、按该点温度强度的安全系数"""
    src = {"uniform": "均匀温升", "faces": "按面温度插值", "field": "热分析温度场"}
    out = []
    for t in st["temperatures"]:
        if t.get("safety_unknown"):
            sf = T("安全系数未知：") + T(t["safety_unknown"])
        elif t.get("safety_factor") is not None:
            sf = T(f"安全系数 {t['safety_factor']:.3g}（{t['at_temperature_c']:.4g} ℃ 处，强度 {t['strength_mpa']:.4g} MPa）")
        else:
            sf = T("材料没有温度表，按室温性能")
        out.append(T(f"实体 {t['id']}：{src.get(t.get('source'), '—')}，{t['t_min_c']:.4g}–{t['t_max_c']:.4g} ℃；{sf}"))
    return out


LIFE_CAP_LG = 12.0                   # 云图上寿命取 lg(次)；无限寿命（Miner 原式、幅值低于拐点）画成 12


def fatigue_vtu(nodes: dict, tets: list, life: dict) -> str:
    """疲劳寿命云图 → VTK 非结构网格（XML，ASCII）：四面体角点，节点上 lg(寿命)；没算的节点（不在疲劳结果里）画成上限。不需要 FreeCAD"""
    from xml.sax.saxutils import quoteattr

    ids = sorted({int(n) for t in tets for n in t})
    at = {n: i for i, n in enumerate(ids)}
    lf = {int(k): v for k, v in life.items()}

    def lg(n):
        v = lf.get(n)
        return LIFE_CAP_LG if v is None or v <= 0 else min(math.log10(v), LIFE_CAP_LG)
    pts = " ".join("{:.9g} {:.9g} {:.9g}".format(*nodes[n]) for n in ids)
    con = " ".join(str(at[int(n)]) for t in tets for n in t)
    off = " ".join(str(4 * (k + 1)) for k in range(len(tets)))
    vals = " ".join(f"{lg(n):.6g}" for n in ids)
    return ('<?xml version="1.0"?>\n<VTKFile type="UnstructuredGrid" version="0.1" byte_order="LittleEndian">\n'
            f'<UnstructuredGrid><Piece NumberOfPoints="{len(ids)}" NumberOfCells="{len(tets)}">\n'
            f'<Points><DataArray type="Float64" NumberOfComponents="3" format="ascii">{pts}</DataArray></Points>\n'
            f'<Cells><DataArray type="Int64" Name="connectivity" format="ascii">{con}</DataArray>\n'
            f'<DataArray type="Int64" Name="offsets" format="ascii">{off}</DataArray>\n'
            f'<DataArray type="UInt8" Name="types" format="ascii">{" ".join(["10"] * len(tets))}</DataArray></Cells>\n'
            f'<PointData><DataArray type="Float64" Name={quoteattr(T("疲劳寿命 lg(次)"))} format="ascii">{vals}</DataArray>'
            "</PointData>\n</Piece></UnstructuredGrid></VTKFile>\n")


def fatigue_lines(fa: dict) -> list[str]:
    """疲劳（细则-F11 决定 6）：最危险点的寿命、损伤与判定"""
    w = fa.get("worst") or {}
    life = T("无限") if w and w.get("life_cycles") is None else (f"{w['life_cycles']:.3g}" if w else "—")
    say = VERDICT.get(fa.get("verdict"), "未知")
    out = [T(f"疲劳：最危险点寿命 {life} 遍历程，要求 {fa['cycles_required']:.3g} 遍；{say}") if fa.get("loading") == "history"
           else T(f"疲劳：最危险点寿命 {life} 次，要求 {fa['cycles_required']:.3g} 次；{say}")]
    if fa.get("text"):
        out.append(T(fa["text"]))
    from freecad_addon.fc import fem_fatigue

    return out + fem_fatigue.result_lines(fa)


def section_lines(st: dict) -> list[str]:
    """截面合力探针（细则-F11 决定 3）：每个一行——合力、对面形心的合力矩"""
    def v(x):
        return "(" + ", ".join(f"{float(c):.4g}" for c in x) + ")"
    return [T(f"截面 {p['id']}：合力 {v(p['force_n'])} N，对面形心的合力矩 {v(p['moment_nmm'])} N·mm")
            for p in st.get("probes") or [] if p.get("kind") == "section"]


def linear_lines(st: dict) -> list[str]:
    """应力线性化（细则-F13 决定 5）：每条线一行——壁厚、薄膜、薄膜 + 弯曲、峰值（Tresca 当量）与判定"""
    out = []
    for r in st["linearized"]:
        a = r["assessment"]
        if r.get("error"):
            out.append(T(f"线性化 {r['id']}：未知——") + T(r["error"]))
            continue
        mb, pk = max(x["tresca_mpa"] for x in r["membrane_bending"]), max(x["tresca_mpa"] for x in r["peak"])
        out.append(T(f"线性化 {r['id']}：壁厚 {r['thickness_mm']:.4g} mm，薄膜 {r['membrane']['tresca_mpa']:.4g}，薄膜 + 弯曲 {mb:.4g}，"
                     f"峰值 {pk:.4g} MPa（Tresca 当量）；{VERDICT.get(a['verdict'], '未知')}：") + T(a["text"]))
        out += [T("警告：") + T(w) for w in r.get("warnings") or []]
    return out


def rubber_lines(st: dict) -> list[str]:
    """橡胶（细则-F14 决定 1、2）：每个实体一行——最大、最小主伸长比，实际用的体积模量"""
    how = {"given": "填的值", "assumed": "没有填，按缺省取", "capped": "填的值更大，四面体按上限取"}
    return [T(f"橡胶 {r['id']}：最大伸长比 {r['stretch_max']:.4g}，最小伸长比 {r['stretch_min']:.4g}；体积模量 {r['bulk_modulus_mpa']:.4g} MPa（{how[r['bulk_origin']]}）")
            for r in st["rubber"]]


def ply_lines(st: dict) -> list[str]:
    """铺层（细则-F15 决定 2）：每层一行应力范围与储备系数，再列三个判据各自最危险的层"""
    from analysis.fea.composite import CRITERION_ZH, MODE_ZH

    pl = st["plies"]
    out = []
    for r in pl["rows"]:
        s = T(f"第 {r['ply']} 层 {r['angle_deg']:g}°：沿纤维 {r['s1_min_mpa']:.4g}～{r['s1_max_mpa']:.4g} MPa，"
              f"横向 {r['s2_min_mpa']:.4g}～{r['s2_max_mpa']:.4g} MPa，剪切 {r['t12_min_mpa']:.4g}～{r['t12_max_mpa']:.4g} MPa")
        v = (r.get("reserve") or {}).get(pl["criterion"]) or {}
        out.append(s + (T(f"；储备系数 {v['value']:.4g}") if v.get("value") is not None else ""))
    for c, w in (pl.get("worst") or {}).items():
        out.append(T(f"{CRITERION_ZH[c]}：第 {w['ply']} 层（{w['angle_deg']:g}°）最危险，{MODE_ZH[w['mode']]}，储备系数 {w['value']:.4g}"))
    return out


def ortho_lines(st: dict) -> list[str]:
    """各向异性实体（细则-F15 决定 1）：材料方向的应力范围"""
    return [T(f"实体 {o['id']}：沿 1 方向 {o['s1_min_mpa']:.4g}～{o['s1_max_mpa']:.4g} MPa，沿 2 方向 {o['s2_min_mpa']:.4g}～{o['s2_max_mpa']:.4g} MPa，"
              f"1-2 面剪切 {o['t12_min_mpa']:.4g}～{o['t12_max_mpa']:.4g} MPa") for o in st["ortho"]]


def adaptive_lines(st: dict) -> list[str]:
    """按误差自动加密（细则-F14 决定 4）：每轮一行，再列误差降不下去的地方"""
    a = st["adaptive"]
    out = [T(f"第 {r['round']} 轮：{r['nodes']} 个节点，误差 {r['error_ratio_elsewhere']:.2%}，最大应力 {r['vm_max_mpa']:.4g} MPa") for r in a["rounds"]]
    out.append(T(f"目标误差 {a['target_error_ratio']:.2%}：") + (T("达到") if a["reached"] else T("没有达到：") + T(a.get("stopped_by") or "")))
    out += [T(f"误差降不下去的地方（奇异点）：{_fmt_at(h['at_mm'])} mm") for h in a.get("hard_spots") or []]
    return out


# ---------------------------------------------------------------- 网格与坏单元（细则-F5b 决定 3、4）

MARK = "FapBad"                     # 坏单元标记组的对象名前缀（重算时整组删掉重建）
RED, ORANGE = (0.89, 0.2, 0.12), (0.95, 0.6, 0.1)


def bad_list(st: dict) -> list[dict]:
    """坏单元与局部改直的单元：[{kind, at_mm, to_vm_max_mm?, gamma?, min_sj?}]。kind：inverted（翻转）/ distorted（扭曲）/ straightened（局部改直）"""
    mq = st.get("mesh_quality") or {}
    out = []
    for b in mq.get("bad_elements") or []:
        k = "inverted" if (b.get("min_sj") is not None and b["min_sj"] <= 0) else "distorted"
        out.append({"kind": k, **{x: b[x] for x in ("at_mm", "to_vm_max_mm", "gamma", "min_sj") if x in b}})
    for a in mq.get("straightened_at") or []:
        out.append({"kind": "straightened", "at_mm": a})
    return out


def _fmt_at(a) -> str:
    return "(" + ", ".join(f"{float(x):.4g}" for x in a) + ")"


def bad_line(b: dict) -> str:
    s = {"inverted": T("翻转："), "distorted": T("扭曲："), "straightened": T("改直：")}[b["kind"]] + _fmt_at(b["at_mm"]) + " mm"
    if b.get("to_vm_max_mm") is not None:
        s += T(f"，离最大应力点 {b['to_vm_max_mm']:.4g} mm")
    if b.get("gamma") is not None and b["kind"] != "straightened":
        s += T(f"（gamma {b['gamma']:.3g}）")
    return s


def mesh_lines(st: dict) -> list[str]:
    """网格信息（结果对象的 FapMesh、“网格与坏单元”面板、算完的提示共用）"""
    mq = st.get("mesh_quality") or {}
    lines = [T(f"单元 {mq.get('elements', st.get('elements', '?'))} 个，网格尺寸 {st.get('mesh_size_mm', '?')} mm")]
    tw = mq.get("thin_wall")
    if tw:
        lines.append(T(f"按壁厚放细：最薄处 {tw['min_mm']:.4g} mm，在 {_fmt_at(tw['at_mm'])} mm，单元不超过局部壁厚的 3 倍"))
    cf = mq.get("coarse_face")
    if cf:
        lines.append(T(f"面 {cf['face']}（{cf['kind']}，{cf['feature_size_mm']:.4g} mm）没按曲率加密："
                       f"最小单元抬到 {cf['min_size_mm']:.4g} mm，那里的结果判未知"))
    if mq.get("remeshed"):
        lines.append(T(f"第一次划的网格有 {mq['remeshed']['flat_elements']} 个压扁的单元，已自动重划"))
    if mq.get("straight_sided"):
        lines.append(T("整个网格退回直边（局部改直不够）"))
    elif mq.get("straightened"):
        lines.append(T(f"局部改直 {mq['straightened']} 个单元（翻转或很扭曲的，其他单元保持曲边）"))
    nb = len(mq.get("bad_elements") or [])
    lines.append(T(f"坏单元 {nb} 个") + (T("（模型树“坏单元”组里标成红点）") if nb else ""))
    return lines


def markers(analysis, st: dict) -> str | None:
    """在文档里建一组点（Part::Vertex）：坏单元红色、局部改直的橙色；没有就不建。返回组名"""
    items = bad_list(st)
    if not items:
        return None
    doc = analysis.Document
    g = doc.addObject("App::DocumentObjectGroup", f"{MARK}_{st['id']}")
    g.Label = T(f"坏单元（{st['id']}）")
    _prop(g, "FapStep", st["id"])
    for i, b in enumerate(items, 1):
        v = doc.addObject("Part::Vertex", f"{MARK}_{st['id']}_{i}")
        v.X, v.Y, v.Z = (float(x) for x in b["at_mm"])
        v.Label = T(f"{i}. ") + bad_line(b)
        g.addObject(v)
        vo = getattr(v, "ViewObject", None)
        if vo is not None:
            vo.PointColor = RED if b["kind"] != "straightened" else ORANGE
            vo.PointSize = 9
    analysis.addObject(g)
    doc.recompute()                                       # Part::Vertex 的形状在重算时才生成，不重算视图里看不见
    return g.Name


def clear_markers(doc) -> None:
    for o in [o for o in doc.Objects if o.Name.startswith(MARK)]:
        if doc.getObject(o.Name):
            doc.removeObject(o.Name)

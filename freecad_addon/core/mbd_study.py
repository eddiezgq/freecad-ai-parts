"""装配体多体动力学的一次“研究”（ADR-0097 D5c，补充十二）：界面无关的流程，面板只管显示。需要 FreeCAD，不需要界面。

导入 STEP → 找候选、起草（AI 或规则）→ 人确认后建 Assembly → 设驱动和分析 → 生成模型、计算 → 曲线、核查、动画。
"""

from __future__ import annotations

import math

import FreeCAD as App

from analysis.mbd import assembly as A
from analysis.mbd import mates as MT
from assist.i18n import tr as T

ANALYSES = [("kinematic", "运动学（给定驱动，反算驱动力）"), ("dynamic", "动力学"), ("static", "静平衡"),
            ("static_then_dynamic", "先静平衡再动力学"), ("linear", "线性化（模态）"), ("static_then_linear", "先静平衡再线性化"),
            ("stages", "多段仿真脚本（按步骤表依次算）")]
DRIVE_KINDS = [("none", "不驱动"), ("speed", "匀速 rpm（转动副）或 mm/s（移动副）"), ("function", "位移函数（° 或 mm，time 为时间 s）"),
               ("velocity", "速度函数（°/s 或 mm/s，积分成位移）"),
               ("acceleration", "加速度函数（°/s² 或 mm/s²，积分两次；初速度在“函数…”里填）"),
               ("load", "负载：力矩 N·m（转动副）或力 N（移动副），沿运动副轴、右手定则；填数或函数（可用 time 和测量量，如电机特性 20*(1 - speed_运动副/360)）"),
               ("initial", "不驱动，给初速度 °/s（转动副）或 mm/s（移动副），对标 Adams 运动副初始条件")]


def draft_from_step(path, doc, client=None, note=""):
    """STEP → (零件对象, 面摘要, 候选, 草稿)。给了 client（用 AI 起草）时，问渠多体动力学免费版拒绝（ADR-0102 第 4 步）"""
    from assist import mbd_edition
    from assist import mbd_mates as AM

    if client is not None:
        mbd_edition.gate(feature="AI 帮着挑运动副")
    from freecad_addon.fc import mbd_mates as MM

    objs = MM.import_step(path, doc)
    parts, found = MM.find(objs)
    return objs, parts, found, AM.draft(parts, found, client, note=note)


def build(doc, objs, found, accepted, ground):
    """人确认的候选 → Assembly"""
    from freecad_addon.fc import mbd_mates as MM

    return MM.build_assembly(doc, objs, ground, MT.to_assembly_joints(found, accepted))


GRAVITY_DIRS = [("-z", "−Z（竖直向下）"), ("-y", "−Y"), ("+y", "+Y"), ("-x", "−X"), ("+x", "+X"), ("+z", "+Z"), ("none", "不计重力")]


def gravity_vector(direction: str, g_m_s2: float = 9.80665) -> list[float]:
    """重力方向 + 大小 → mm/s² 矢量（对标 Adams 重力设置，对标表 1.14）"""
    if direction == "none":
        return [0.0, 0.0, 0.0]
    k = "xyz".index(direction[1])
    v = [0.0, 0.0, 0.0]
    v[k] = (-1.0 if direction[0] == "-" else 1.0) * g_m_s2 * 1000.0
    return v


def drop_flex_joint_measures(model) -> list[str]:
    """零件定成柔性体以后：自动加的运动副测量量（joint_measures 起的 angle_/speed_/disp_/vel_）涉及柔性零件的去掉。
    测量量还不能挂在柔性零件上（D6a），原来这会让任何“柔性零件 + 转动副”的装配体整个算不了（wenquest-cad 细则-0.7.6
    第十五节平缝机整机柔体查出）。用户自己加的测量量不动（照旧报错说明）。返回去掉的 id"""
    flex_ids = {b["id"] for b in model.get("bodies", []) if b.get("flex")}
    if not flex_ids:
        return []
    joints = {j["id"]: j for j in model.get("joints", [])}
    auto = {m["id"] for m in joint_measures(model)}
    drop = [m["id"] for m in model.get("measures", []) if m["id"] in auto and m.get("joint") in joints
            and {joints[m["joint"]].get("body_i"), joints[m["joint"]].get("body_j")} & flex_ids]
    if drop:
        model["measures"] = [m for m in model["measures"] if m["id"] not in drop]
    return drop


def joint_measures(model) -> list[dict]:
    """每个转动 / 移动 / 圆柱副自动有的测量量（对标 Adams 运动副测量，对标表 1.17）：角度、角速度或位移、速度"""
    out = []
    for j in model["joints"]:
        if j["type"] in ("revolute", "cylindrical"):
            out += [{"id": f"angle_{j['id']}"[:64], "type": "joint_angle", "joint": j["id"]},
                    {"id": f"speed_{j['id']}"[:64], "type": "joint_speed", "joint": j["id"]}]
        if j["type"] in ("translational", "cylindrical"):
            out += [{"id": f"disp_{j['id']}"[:64], "type": "joint_displacement", "joint": j["id"]},
                    {"id": f"vel_{j['id']}"[:64], "type": "joint_velocity", "joint": j["id"]}]
    return out




def _neg(v):
    return f"-({v})" if isinstance(v, str) else -v

def _load_component(value, c):
    """负载沿运动副轴的一个分量：数直接乘；函数（字符串，可用时间和测量量，如电机特性 20*(1 - speed_CrankBearing/360)）
    写成 (函数)*c——对标 Adams 运动副上的单分量力 / 力矩（SFORCE），0.7.3 补"""
    if isinstance(value, str):
        if abs(c) < 1e-12:
            return 0.0
        return f"({value})" if abs(c - 1) < 1e-12 else f"({value})*({c:.12g})"
    return float(value) * c

def make_model(assembly, drives, analysis, *, gravity_mm_s2=None, mass_overrides=None, flex_parts=None, meshes=None,
               elements=None):
    """drives: [{"joint": 模型里的运动副 id, "kind": speed|function|load, "value": 数或表达式}]；有问题抛 AssemblyError。
    flex_parts：构件 id → {"material": 材料库 id, "size_mm"?}，这些零件按实体柔性体算（ADR-0097 D8b，要 gmsh 和 CalculiX）。
    elements：界面里加的力元和测量（mbd-model/1 的 forces、measures 条目，构件用模型里的 id；对标表 1.10、1.11、1.17）"""
    from freecad_addon.fc import mbd_assembly as MA

    model, msgs = MA.model_from_assembly(assembly, gravity_mm_s2=gravity_mm_s2, mass_overrides=mass_overrides,
                                         analysis=analysis, meshes=meshes)
    joints = {j["id"]: j for j in model["joints"]}
    motions, loads = [], []
    for d in drives:
        if d.get("kind", "none") == "none":
            continue
        if d["kind"] == "load":                       # 对标 Adams 单分量力 / 力矩（对标表 1.10）：作用在 body_j 上，沿运动副轴
            j = joints.get(d["joint"])
            if j is None or j["type"] not in ("revolute", "translational", "cylindrical"):
                raise A.AssemblyError([f"运动副 {d['joint']} 不能加负载（要转动、移动或圆柱副）"])
            on, sign = (j["body_j"], 1.0) if j["body_j"] != "ground" else (j["body_i"], -1.0)
            ax = j["axis"]
            comp = [_load_component(d["value"], sign * c) for c in ax]
            other = j["body_i"] if on == j["body_j"] else j["body_j"]
            # 作用—反作用（同 Adams 运动副上的 SFORCE）：另一侧不是机架时加大小相等、方向相反的一份。
            # 运动副轴在两侧构件上都固定（转动、移动副），起始时构件坐标与地面平行，所以两侧都按各自构件坐标写同一个轴
            pairs = [(on, comp, "")] + ([(other, [_neg(x) for x in comp], "_r")] if other != "ground" else [])
            for body, cc, sfx in pairs:
                lid = f"load_{d['joint']}"[:62] + sfx
                if j["type"] == "translational":
                    loads.append({"id": lid, "type": "force", "body": body, "frame": "body",
                                  "point_mm": list(j["point_mm"]), "fx_n": cc[0], "fy_n": cc[1], "fz_n": cc[2]})
                else:
                    loads.append({"id": lid, "type": "torque", "body": body, "frame": "body",
                                  "tx_n_m": cc[0], "ty_n_m": cc[1], "tz_n_m": cc[2]})
            continue
        if d["kind"] == "initial":                    # 只给初速度、自由运动（细则-0.7.6 第十三节 6：IFToMM 双四杆从初速度起摆）
            j = joints.get(d["joint"])
            if j is None or j["type"] not in ("revolute", "translational", "cylindrical"):
                raise A.AssemblyError([f"运动副 {d['joint']} 不能给初速度（要转动、移动或圆柱副）"])
            j["initial_speed"] = float(d["value"])
            continue
        j = joints.get(d["joint"])
        if j is None:
            raise A.AssemblyError([f"驱动的运动副 {d['joint']} 不在模型里"])
        if j["type"] not in ("revolute", "translational", "cylindrical"):
            raise A.AssemblyError([f"运动副 {d['joint']}（{j['type']}）不能加驱动"])
        dof = "translation" if j["type"] == "translational" else "rotation"
        m = {"id": f"drive_{d['joint']}"[:64], "joint": d["joint"], "dof": dof}
        if d["kind"] == "speed":
            m["speed"] = float(d["value"])
        else:
            m["function"] = str(d["value"])
            if d["kind"] in ("velocity", "acceleration"):          # ADR-0186（0.7.6，对标 Adams 1.9）
                m["kind"] = d["kind"]
                if d["kind"] == "acceleration" and d.get("v0"):
                    m["initial_velocity"] = float(d["v0"])
        motions.append(m)
    model["motions"] = motions
    if loads:
        model["forces"] = list(model.get("forces", [])) + loads
    ids = {b["id"] for b in model["bodies"]} | {"ground"}
    for e in elements or []:
        bad = [e[k] for k in ("body", "body_i", "body_j") if k in e and e[k] not in ids]
        bad += [g["body"] for g in e.get("geometries", []) if g["body"] not in ids]
        if bad:
            raise A.AssemblyError([f"{e['id']}：零件 {', '.join(bad)} 不在装配体里（装配体改过？删掉重加）"])
        if e["type"] == "joint":                           # 界面里加的运动副（0.7.6，对标表 1.4、1.5）
            if any(j["id"] == e["id"] for j in model["joints"]):
                raise A.AssemblyError([T("{}：和装配体里的运动副重名，改个名字").format(e["id"])])
            model["joints"].append(dict(e["joint"]))
            continue
        if e["type"] == "controller":                      # 控制器 + 执行器（细则-0.7.6 第十三节 7，对标 Adams Controls）
            model.setdefault("controllers", []).append(dict(e["controller"]))
            model.setdefault("forces", []).extend(dict(a) for a in e["actuators"])
            continue
        if e["type"] == "contact":                         # 实体对实体接触（ADR-0170）：几何 + 接触对
            model.setdefault("geometries", []).extend(dict(g) for g in e["geometries"])
            model.setdefault("contacts", []).append(dict(e["contact"]))
            continue
        (model.setdefault("measures", []) if e["type"].startswith(("point_distance", "joint_")) else
         model.setdefault("forces", [])).append(dict(e))
    have = {m["id"] for m in model.get("measures", [])}
    model.setdefault("measures", []).extend(m for m in joint_measures(model) if m["id"] not in have)
    if flex_parts:
        from freecad_addon.fc import mbd_flex as MF

        try:
            msgs = list(msgs) + MF.make_flexible(model, body_objects(model, assembly.Document), flex_parts)
        except (MF.FlexSetupError, ValueError) as exc:
            raise A.AssemblyError([str(exc)]) from exc
        drop_flex_joint_measures(model)
    return model, msgs


def run(model, base_dir=None, partial_on_error=False):
    """计算；问渠多体动力学免费版用到专业版功能（柔性体、接触、控制器、线性化……）时拒绝，说明是哪一项（ADR-0102 第 4 步）。
    base_dir：模型文件里相对路径（FMU 等）的起点；partial_on_error：中途失败时照常给出已算好的部分（0.7.6 第十节 2.6）"""
    from analysis.mbd.dae import machinery as MACH
    from analysis.mbd.dae import run as R
    from assist import mbd_edition

    mbd_edition.gate(model)
    data, msgs = R.run_model(model, base_dir, partial_on_error=partial_on_error)
    return data, list(msgs) + MACH.notes(data)


def write_report(model, data, out_dir, client=None, lang=None, snapshots=None):
    """结果 → 正式报告（Word，有 LibreOffice 时另出 PDF）与出处账、改版记录，另存 model.json、result.json（ADR-0102 第 1 步）；
    给了 client 就让 AI 写解释段落（数字仍由程序填，不合规的段落退回）。问渠多体动力学免费版拒绝（第 4 步）。
    返回 build_docx 的结果，另加 "explanation"：{"paragraphs", "rejected"}"""
    import json
    from pathlib import Path

    from assist import i18n, mbd_edition, mbd_report

    mbd_edition.gate(feature="正式报告")
    lang = lang or i18n.lang()                          # 缺省同界面语言（ADR-0102 第 2 步）
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "result.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    (out_dir / "model.json").write_text(json.dumps(model, ensure_ascii=False), encoding="utf-8")
    data = json.loads(json.dumps(data))
    ex = mbd_report.explain(data, mbd_report.facts(data), client, mbd_model=model) if client else None
    got = mbd_report.build_docx(model, data, out_dir / "report.docx", explanation=ex, lang=lang, snapshots=snapshots)
    got["explanation"] = ex or {"paragraphs": [], "rejected": []}
    return got


def body_objects(model, doc):
    """模型构件 id → FreeCAD 对象（按 source 里记的对象名）"""
    out = {}
    for b in model["bodies"]:
        src = b.get("source", "")
        name = src.split()[1].split("，")[0] if src.startswith("FreeCAD ") else None
        o = doc.getObject(name) if name else None
        if o is not None:
            out[b["id"]] = o
    return out


class Animator:
    """把结果的第 k 帧摆到 FreeCAD 零件上：x(t) = r(t) + A(t)(x₀ − c₀)，新位姿 = T(t)·T₀⁻¹·原位姿"""

    def __init__(self, model, data, doc, *, flex_scale=1.0):
        """柔性构件（实体，带表面网格）画成变形网格 + 应力云图，原零件隐藏；flex_scale 是变形放大倍数（ADR-0097 D8b）"""
        self.data = data
        objs = body_objects(model, doc)
        self.flex = {}
        for b in model["bodies"]:
            f = b.get("flex")
            if f and f.get("type") == "modal" and f.get("surface_triangles") and b["id"] in (data.get("flex") or {}):
                from freecad_addon.fc.mbd_flex import FlexShow

                self.flex[b["id"]] = FlexShow(doc, f, data, b["id"], scale=flex_scale, hide=objs.get(b["id"]))
            elif f and f.get("type") == "nonlinear_beam" and b["id"] in (data.get("flex") or {}):
                from freecad_addon.fc.mbd_flex import BeamShow

                self.flex[b["id"]] = BeamShow(doc, data, b["id"], hide=objs.get(b["id"]))
        self.objs = {k: o for k, o in objs.items() if k not in self.flex}
        self.cm0 = {b["id"]: App.Vector(*b["cm_mm"]) for b in model["bodies"] if "cm_mm" in b}
        self.objs = {k: o for k, o in self.objs.items() if k in self.cm0}
        self.orig = {bid: App.Placement(o.Placement) for bid, o in self.objs.items()}
        self.frames = len(data["times_s"])

    def placement(self, bid, k):
        bd = self.data["bodies"][bid]
        r = App.Vector(*bd["cm_mm"][k])
        e0, e1, e2, e3 = bd["euler_parameters"][k]
        T = App.Placement(r, App.Rotation(e1, e2, e3, e0))
        T0inv = App.Placement(-self.cm0[bid], App.Rotation())
        return T.multiply(T0inv).multiply(self.orig[bid])

    def apply(self, k):
        k = max(0, min(int(k), self.frames - 1))
        for bid, o in self.objs.items():
            if bid in self.data["bodies"]:
                o.Placement = self.placement(bid, k)
        for fs in self.flex.values():
            fs.apply(k)
        return self.data["times_s"][k]

    def apply_mode(self, shape, s):
        """模态振型（对标 Adams 2.5 的振型动画，0.7.6 第十一节③）：在工作点（第 0 帧）上叠加 s 倍振型——
        质心平移 s·translation_mm、绕质心转 s·rotation_deg（小转角，按转动矢量转）。s 来回变就是振型在摆"""
        for bid, o in self.objs.items():
            base = self.placement(bid, 0)
            sh = (shape or {}).get(bid)
            if not sh:
                o.Placement = base
                continue
            c = App.Vector(*self.data["bodies"][bid]["cm_mm"][0])
            tr = App.Vector(*sh["translation_mm"]) * s
            rv = App.Vector(*sh["rotation_deg"]) * s
            rot = App.Rotation(rv.normalize(), rv.Length) if rv.Length > 1e-12 else App.Rotation()
            o.Placement = App.Placement(c + tr, rot).multiply(App.Placement(-c, App.Rotation())).multiply(base)

    def restore(self):
        for bid, o in self.objs.items():
            o.Placement = self.orig[bid]
        for fs in self.flex.values():
            fs.remove()
        self.flex = {}


FRICTION_TYPES = ("revolute", "translational")


def apply_frictions(model, frictions) -> list[str]:
    """面板里设的运动副摩擦（0.7.6）写进模型 joints[].friction；运动副已不在（装配体改了）的报出来，不算"""
    gone = []
    byid = {j["id"]: j for j in model.get("joints", [])}
    for jid, fr in (frictions or {}).items():
        j = byid.get(jid)
        if j is None or j["type"] not in FRICTION_TYPES:
            gone.append(jid)
            continue
        if "clearance" in fr:                             # 转动副间隙（细则-0.7.6 第十三节 1，对标 Adams 1.8）：与摩擦二选一
            if j["type"] != "revolute":
                gone.append(jid)
                continue
            j["clearance"] = dict(fr["clearance"])
            continue
        j["friction"] = dict(fr)
    return gone


def curves(data) -> dict:
    """能画的曲线：名称 → (单位, 数值列表)"""
    out = {}
    for mid, m in data.get("motions", {}).items():
        out[f"驱动 {mid}（{m['unit']}）"] = (m["unit"], m["effort"])
    for jid, j in data.get("joints", {}).items():
        out[f"运动副 {jid} 反力大小（N）"] = ("N", [math.sqrt(sum(x * x for x in f)) for f in j["force_n"]])
        out[f"运动副 {jid} 反力矩大小（N·m）"] = ("N·m", [math.sqrt(sum(x * x for x in f)) for f in j["torque_n_m"]])
    for bid, b in data.get("bodies", {}).items():
        for k, ax in enumerate("xyz"):
            out[f"{bid} 质心 {ax}（mm）"] = ("mm", [p[k] for p in b["cm_mm"]])
    for mid, m in data.get("measures", {}).items():
        out[f"测量 {mid}（{m['unit']}）"] = (m["unit"], m["values"])
    for jid, j in data.get("joints", {}).items():
        if j.get("friction"):                               # 0.7.6：运动副摩擦（对标 Adams 1.7）
            if j["friction"]["unit"] == "N·m":
                out[f"运动副 {jid} 摩擦力矩（N·m）"] = ("N·m", j["friction"]["values"])
            else:
                out[f"运动副 {jid} 摩擦力（N）"] = ("N", j["friction"]["values"])
    for cid, c in data.get("contacts", {}).items():
        if c.get("type") == "gear_mesh":                       # 弹性啮合力（第十四节 1，对标 Adams Machinery 齿轮）
            out[f"齿轮 {cid} 啮合法向力（N）"] = ("N", c["normal_force_n"])
            if c.get("transmission_error_um"):
                out[f"齿轮 {cid} 传动误差（μm）"] = ("μm", c["transmission_error_um"])
            continue
        out[f"接触 {cid} 法向力（N）"] = ("N", c["normal_force_n"])
    for fid, f in (data.get("force_elements") or {}).items():
        out[f"力元 {fid} 力大小（N）"] = ("N", [math.sqrt(sum(x * x for x in v)) for v in f["force_n"]])
    for cid, g in (data.get("gear_meshes") or {}).items():
        out[f"齿轮 {cid} 啮合切向力（N）"] = ("N", g["tangential_n"])
        if g.get("radial_n"):                                   # 0.7.6 第十节：径向力 = 切向力 × tan 压力角
            out[f"齿轮 {cid} 啮合径向力（N）"] = ("N", g["radial_n"])
    for mid, mc in (data.get("machinery") or {}).items():          # Machinery 力元（ADR-0230）
        if mc.get("type") == "cable":
            out[f"绳索 {mid} 拉力（N）"] = ("N", mc["tension_n"])
        if mc.get("type") == "chain":
            out[f"链 {mid} 紧边拉力（N）"] = ("N", mc["tight_n"])
            out[f"链 {mid} 链速（mm/s）"] = ("mm/s", mc["chain_speed_mm_s"])
        if mc.get("type") == "belt":
            out[f"皮带 {mid} 紧边拉力（N）"] = ("N", mc["tight_n"])
            out[f"皮带 {mid} 松边拉力（N）"] = ("N", mc["slack_n"])
            out[f"皮带 {mid} 有效拉力差（N）"] = ("N", mc["effective_n"])
        if mc.get("type") == "bearing":
            out[f"轴承 {mid} 径向载荷（N）"] = ("N", mc["radial_n"])
            out[f"轴承 {mid} 轴向载荷（N）"] = ("N", mc["axial_n"])
            if "radial_deflection_mm" in mc:
                out[f"轴承 {mid} 径向变形（mm）"] = ("mm", mc["radial_deflection_mm"])
        if mc.get("type") == "motor":
            out[f"电机 {mid} 转速（rpm）"] = ("rpm", mc["motor_speed_rpm"])
            out[f"电机 {mid} 转矩（N·m）"] = ("N·m", mc["motor_torque_n_m"])
            out[f"电机 {mid} 运动副上的力矩（N·m）"] = ("N·m", mc["joint_torque_n_m"])
            out[f"电机 {mid} 功率（W）"] = ("W", mc["power_w"])
    if data.get("energy"):
        out["动能（J）"] = ("J", data["energy"]["kinetic_j"])
    return out


def verdict(data) -> list[str]:
    """核查结论，一条一行"""
    names = {"pass": "通过", "fail": "不通过", "unknown": "不判"}
    lines = []
    for v in data.get("verification", []):
        val = v.get("value")
        lines.append(f"{v['name']}：{names.get(v['status'], v['status'])}"
                     + (f"（{val:.3g}" + (f"，限值 {v['limit']:.3g}）" if v.get("limit") is not None else "）")
                        if isinstance(val, (int, float)) else "")
                     # 说明放括号里：英文界面按句翻得到（原来用“——”接，整行对不上表，夹着中文，2026-11-29 本机验证）
                     + (f"（{v['note']}）" if v["status"] != "pass" and v.get("note") else ""))
    return lines

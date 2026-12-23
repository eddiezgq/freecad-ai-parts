"""刀具库 cam-tool/1（ADR-0105）：读文件、校验、按刀具样本的范围核对切削参数、从 FreeCAD CAM 刀具（.fctb / .fctl）导入。

- `load(path)`：一个刀具库 JSON；`EXAMPLE` 是仓库带的示例库（虚构）。
- `check_cutting(tool, iso_group, vc=…, fz=…, f=…, ap=…, ae=…, operation=…)`：给定的参数是否在刀具样本给的范围内。
  范围缺了（样本没给这一项、或没有这个材料组）结果是“未知”，不当“通过”。**AI 和程序给的参数超出范围就退回**（ADR-0104 第 7 节）。
- 样本参数按工况分条（ADR-0162 T1）：`cutting_for(tool, iso, operation)` 选条目；铣槽只用 `operation: slot` 的条目，没有就是“未知”，
  不借用侧铣的点。`ref_ae_mm`（T2）用于切屑变薄补偿，`ap_min_mm`（T3）是切深下限。
- `from_freecad(fctl_or_fctb)`：FreeCAD CAM 刀具 → cam-tool/1。FreeCAD 的刀具没有刀柄外形、切削参数和出处，
  导入后 `source.kind` 记为 enterprise（企业自己的刀具表），缺的项不写，用户在刀具库里补。
"""

from __future__ import annotations

import json
import math
import numbers
import re
from functools import lru_cache
from pathlib import Path

FORMAT = "cam-tool/1"
ROOT = Path(__file__).resolve().parents[2]
SCHEMA = ROOT / "schema" / "cam-tool.schema.json"
EXAMPLE = Path(__file__).resolve().parent / "tools_example.json"
BUILTIN = Path(__file__).resolve().parent / "libraries"          # 厂商样本刀具库（只读，ADR-0106 Q4b）
MILLING = {"flat_endmill", "ball_endmill", "bull_endmill", "taper_endmill", "barrel_endmill", "drill", "center_drill", "chamfer_mill", "face_mill", "tap", "reamer"}
TURNING = {"turn", "groove", "thread_turn", "bore"}


class ToolError(ValueError):
    pass


@lru_cache(maxsize=1)
def _validator():
    from jsonschema import Draft202012Validator

    return Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8")))


def validate(lib: dict) -> list[str]:
    errs = sorted(_validator().iter_errors(lib), key=lambda e: list(e.absolute_path))
    return [f"{'/'.join(map(str, e.absolute_path)) or '（顶层）'}：{e.message}" for e in errs]


def check(lib: dict, where: str = "") -> dict:
    errs = validate(lib)
    if not errs:
        ids = [t["id"] for t in lib["tools"]]
        dup = sorted({i for i in ids if ids.count(i) > 1})
        if dup:
            errs = [f"刀具 id 重复：{', '.join(dup)}"]
        errs = errs or cutting_errors(lib)
    if errs:
        raise ToolError(f"{where + '：' if where else ''}刀具库 {lib.get('name', '')} 不符合 cam-tool/1：" + "；".join(errs[:5]))
    return lib


def load(path: str | Path = EXAMPLE) -> dict:
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ToolError(f"{p}：读不了刀具库：{exc}") from exc
    return check(data, str(p))


# ---------------- 刀具库窗口用（ADR-0106 Q4a）----------------
TOOL_KINDS = ("flat_endmill", "ball_endmill", "bull_endmill", "taper_endmill", "barrel_endmill", "drill", "center_drill", "chamfer_mill", "face_mill", "tap", "reamer",
              "thread_mill", "turn", "groove", "thread_turn", "bore", "probe")       # probe：测头（ADR-0245）


def user_dir(env=None) -> Path:
    """用户刀具库所在文件夹（FAP_TOOLS 可改）"""
    import os

    env = os.environ if env is None else env
    return Path(env["FAP_TOOLS"]) if env.get("FAP_TOOLS") else Path.home() / ".freecad-ai-parts" / "tools"


def libraries(env=None) -> list[dict]:
    """可选的刀具库：示例库（只读）在前，用户文件夹里的 *.json 在后 → [{"name", "path", "readonly", "error"}]"""
    out = [{"name": json.loads(EXAMPLE.read_text(encoding="utf-8"))["name"], "path": str(EXAMPLE), "readonly": True, "error": ""}]
    for p in sorted(BUILTIN.glob("*.json")):
        j = json.loads(p.read_text(encoding="utf-8"))
        if str(j.get("format", "")).startswith("cam-bar-materials"):      # 镗杆材料表（ADR-0162 T6）不是刀具库
            continue
        out.append({"name": j["name"], "path": str(p), "readonly": True, "error": ""})
    d = user_dir(env)
    for p in sorted(d.glob("*.json")) if d.is_dir() else []:
        try:
            out.append({"name": load(p)["name"], "path": str(p), "readonly": False, "error": ""})
        except ToolError as exc:
            out.append({"name": p.stem, "path": str(p), "readonly": False, "error": str(exc)})
    return out


def engineering_errors(lib: dict) -> list[str]:
    """schema 管不到的工程规则：范围下限不大于上限、刀号不重复"""
    out = []
    nums = [t["number"] for t in lib.get("tools") or [] if "number" in t]
    dup = sorted({n for n in nums if nums.count(n) > 1})
    if dup:
        out.append(f"刀号重复：{', '.join(map(str, dup))}")
    for t in lib.get("tools") or []:
        for c in t.get("cutting") or []:
            for k, v in c.items():
                if isinstance(v, dict) and "min" in v and "max" in v and v["min"] > v["max"]:
                    out.append(f"{t.get('id')}：{c.get('iso_group')} 组 {k} 的下限 {v['min']:g} 大于上限 {v['max']:g}")
    return out + cutting_errors(lib)


def readonly(path: str | Path) -> bool:
    """示例库和厂商样本库只读"""
    p = Path(path).resolve()
    return p == EXAMPLE.resolve() or p.parent == BUILTIN.resolve()


def save(lib: dict, path: str | Path) -> Path:
    """核对后保存（不合格不存，ToolError 写明哪一项）；示例库不能覆盖"""
    p = Path(path)
    if readonly(p):
        raise ToolError("示例刀具库是只读的：另存为自己的刀具库")
    errs = validate(lib) + engineering_errors(lib)
    if not errs:
        ids = [t["id"] for t in lib["tools"]]
        dup = sorted({i for i in ids if ids.count(i) > 1})
        errs = [f"刀具 id 重复：{', '.join(dup)}"] if dup else []
    if errs:
        raise ToolError("不能保存：" + "；".join(errs[:8]))
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(lib, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return p


def template(kind: str, tool_id: str, number: int) -> dict:
    """新建刀具的空模板：只写种类必需的字段（数值留给用户填，不编）"""
    if kind not in TOOL_KINDS:
        raise ToolError(f"没有这种刀具：{kind}")
    t = {"id": tool_id, "number": int(number), "kind": kind, "source": {"kind": "enterprise", "ref": "企业自己的刀具（出处待写明）"}}
    if kind in TURNING:
        t["insert"] = {}
    return t


def get(lib: dict, tool_id: str) -> dict:
    for t in lib["tools"]:
        if t["id"] == tool_id:
            return t
    raise ToolError(f"刀具库 {lib['name']} 里没有刀具 {tool_id!r}")


# ---------------- 样本参数的工况（ADR-0162 T1）----------------
OPERATIONS = ("side", "slot", "face", "general")
MILL_CUT_KINDS = {"flat_endmill", "ball_endmill", "bull_endmill", "taper_endmill", "barrel_endmill", "face_mill", "chamfer_mill", "thread_mill"}
OP_NAME = {"side": "侧铣", "slot": "铣槽", "face": "面铣", "general": "通用"}
_OP_OF_KIND = {"slot": "slot", "face": "face", "pocket": "side", "contour": "side", "adaptive": "side", "rest": "side",
               "helix": "side", "cbore": "side", "chamfer": "side", "surface": "side", "waterline": "side", "thread_mill": "side", "engrave": "side",
               "chain": "side"}   # 按链铣轮廓（ADR-0300）


def operation_for(kind: str | None) -> str | None:
    """起草工序（slot、pocket、contour……）→ 样本工况；车削、钻孔等不分工况返回 None"""
    return _OP_OF_KIND.get(kind or "")


def cutting_for(tool: dict, iso_group: str, operation: str | None = None) -> dict | None:
    """这把刀在这个材料组、这个工况下的样本条目；没有返回 None（不借用别的工况的点）。
    选法：工况相同的条目 → `general` 条目 → 没写工况的老条目（铣削类刀的老条目只给侧铣类用：operation 是 side 或没给；
    铣槽、面铣不用）。车刀、钻头等的条目都当 general。"""
    es = [c for c in tool.get("cutting") or [] if c["iso_group"] == iso_group]
    if not es:
        return None
    milling = tool.get("kind") in MILL_CUT_KINDS
    want = operation or ("side" if milling else "general")
    for w in (want, "general"):
        e = next((c for c in es if c.get("operation") == w), None)
        if e is not None:
            return e
    if not milling or want == "side":
        return next((c for c in es if "operation" not in c), None)
    return None


def other_operations(tool: dict, iso_group: str) -> list[str]:
    """这个材料组里样本给过的工况名（说明“只有侧铣的参数”用）；没写工况的老条目记作 side"""
    return sorted({c.get("operation") or "side" for c in tool.get("cutting") or [] if c["iso_group"] == iso_group})


def cutting_errors(lib: dict) -> list[str]:
    """schema 表达不了的规则（加载时查）：同一把刀 (iso_group, operation) 不重复；ap_min_mm 不大于 ap_max_mm；
    寿命同一材料组一条、预警值小于寿命（ADR-0251）"""
    out = []
    for t in lib.get("tools") or []:
        seen = set()
        for c in t.get("cutting") or []:
            key = (c.get("iso_group"), c.get("operation"))
            if key in seen:
                if c.get("operation"):
                    out.append(f"{t.get('id')}：{c.get('iso_group')} 组的 {c['operation']} 工况有两条样本参数，只能一条")
                else:
                    out.append(f"{t.get('id')}：{c.get('iso_group')} 组（没写工况）有两条样本参数，只能一条")
            seen.add(key)
            if "ap_min_mm" in c and "ap_max_mm" in c and c["ap_min_mm"] > c["ap_max_mm"]:
                out.append(f"{t.get('id')}：{c.get('iso_group')} 组 ap_min_mm {c['ap_min_mm']:g} 大于 ap_max_mm {c['ap_max_mm']:g}")
        groups = set()
        for e in t.get("life") or []:                  # 刀具寿命（ADR-0251 第 1 条）
            g = e.get("iso_group")
            if g in groups:
                out.append(f"{t.get('id')}：寿命{f'（{g} 组）' if g else '（不分材料）'}写了两条，只能一条")
            groups.add(g)
            for w, lim in (("warn_min", "limit_min"), ("warn_count", "limit_count")):
                if w in e and lim in e and e[w] >= e[lim]:
                    out.append(f"{t.get('id')}：寿命预警值 {w} {e[w]:g} 要小于 {lim} {e[lim]:g}")
    return out


def positive_number(v) -> bool:
    """切削参数（vc、f、fz、ap、ae、行距）必须是有限的正实数：布尔、字符串、NaN、无穷、0 与负数都不算"""
    return isinstance(v, numbers.Real) and not isinstance(v, bool) and math.isfinite(v) and v > 0


def _margin(value: float, limit: float) -> float:
    """裕量 = (限值 − 值) / |限值|，上限用；下限时调用方把两边换号（ADR-0188 第一节）"""
    return (limit - value) / abs(limit) if limit else float("inf")


def _range_item(name: str, value: float, rng: dict | None, unit: str, guard: float | None = None) -> dict:
    """样本范围核对。ADR-0188：条目带 limit（离得最近的那条边）、value、margin（负数 = 超出）；给了 guard（与值同单位的
    不确定度上界）时三值判定：值 ± guard 都在范围里才通过，都在外面才错误，跨在边上为未知"""
    # 先查数本身：不是有限正数一律判错误（NaN 与任何数比较都为假，不能靠下面的范围比较挡住）
    if not positive_number(value):
        return {"item": name, "value": str(value), "level": "error", "text": f"{name} = {value!r} 不是大于 0 的有限数"}
    if rng is None:
        return {"item": name, "value": value, "level": "unknown", "text": f"{name} {value:g} {unit}：刀具样本没给范围，待确认"}
    lo, hi = rng.get("min"), rng.get("max")
    edges = [(m, lim) for m, lim in ((_margin(value, hi), hi) if hi is not None else (None, None),
                                      ((value - lo) / abs(lo) if lo else None, lo)) if m is not None]
    mg, lim = min(edges) if edges else (float("inf"), None)
    extra = {} if lim is None else {"limit": lim, "margin": round(mg, 6)}
    g = abs(float(guard)) if guard is not None else 0.0
    span = f"{'' if lo is None else f'{lo:g}'}–{'' if hi is None else f'{hi:g}'}"

    def inside(v):
        return (lo is None or v >= lo - 1e-12) and (hi is None or v <= hi + 1e-12)
    if (hi is not None and value - g > hi + 1e-12) or (lo is not None and value + g < lo - 1e-12):   # 值 ± guard 整个在范围外
        return {"item": name, "value": value, "level": "error", "text": f"{name} {value:g} {unit} 超出刀具样本范围 {span} {unit}", **extra}
    if g and not (inside(value - g) and inside(value + g)):
        return {"item": name, "value": value, "level": "unknown", "guard": g, **extra,
                "text": f"{name} {value:g} ± {g:g} {unit} 跨在刀具样本范围 {span} {unit} 的边上，没下结论（ADR-0188）"}
    return {"item": name, "value": value, "level": "pass", "text": f"{name} {value:g} {unit} 在样本范围内", **extra,
            **({"guard": g} if g else {})}


def hex_factor(ae: float, d: float) -> float:
    """最大切屑厚度 ÷ f_z：a_e < D/2 时 = 2√(u(1−u))（u = a_e/D），否则 = 1（书 32.3 节、推论 32.3.3）"""
    u = min(max(ae / d, 0.0), 1.0)
    return 2.0 * math.sqrt(u * (1.0 - u)) if u < 0.5 else 1.0


def thin_chip_fz(fz_ref: float, ref_ae: float, ae: float, d: float) -> float:
    """样本在 a_e = ref_ae 下给 f_z；换到 a_e 而保持最大切屑厚度不变（切屑变薄补偿）：f_z·hex(ref_ae)/hex(a_e)"""
    return fz_ref * hex_factor(ref_ae, d) / hex_factor(ae, d)


# 组合核对的经验指数（书 32.2 节设定：速度寿命指数 n、进给指数 a）；标明是经验值，有本厂寿命数据后再换
TAYLOR_N, TAYLOR_A, COMBO_LIMIT = 0.25, 0.5, 1.3


def combo_item(tool: dict, c: dict, vc: float, f: float) -> dict | None:
    """速度与进给同时偏高（书 F.32.3 第 3 条）：ρ = (v/v_mid)·(f/f_mid)^a > 1.3 → 提醒，寿命约为样本中点的 ρ^(−1/n) 倍。
    只看车刀（有 vc、f_mm_rev 范围）；样本范围缺中点就不核对（返回 None）。a、n 是经验值，不是样本给的。"""
    vm = (c.get("vc_m_min") or {})
    fm = (c.get("f_mm_rev") or {})
    if tool.get("kind") not in TURNING or not (vm.get("min") and vm.get("max") and fm.get("min") and fm.get("max")):
        return None
    rho = (vc / ((vm["min"] + vm["max"]) / 2)) * (f / ((fm["min"] + fm["max"]) / 2)) ** TAYLOR_A
    if rho <= COMBO_LIMIT:
        return None
    return {"item": "速度与进给的组合", "value": round(rho, 3), "level": "warn",
            "text": f"vc {vc:g} 与 f {f:g} 同时偏高（相对样本中点 ρ = {rho:.2f}）：寿命约为样本中点的 {rho ** (-1 / TAYLOR_N):.1%}"
                    f"（经验指数 n = {TAYLOR_N:g}、a = {TAYLOR_A:g}，不是样本给的；有本厂寿命数据后再核）"}


def check_cutting(tool: dict, iso_group: str, *, vc: float | None = None, fz: float | None = None,
                  f: float | None = None, ap: float | None = None, ae: float | None = None,
                  operation: str | None = None, guard: dict | None = None) -> list[dict]:
    """逐项核对；guard（ADR-0188）：{"vc"|"fz"|"f"|"ap"|"ae": 不确定度上界}，给了的项按三值判定（见 _range_item）。每项 level 为 pass / warn / error / unknown。给了哪个参数就核哪个。
    给的数不是有限正数（NaN、无穷、0、负数、非数）直接判 error，样本有没有这个材料组都一样。
    operation（T1）：按工况选样本条目，没有这个工况的条目是 unknown（铣槽不借用侧铣的点）。
    切深低于 ap_min_mm（T3）是 warn；样本没给 ap_min_mm 时多报一项“切深下限”unknown（ADR-0162 T3：原来静默通过，现报未知）。
    切宽大于 ref_ae_mm（T2）是 warn（参数是按更窄的切宽给的）。
    速度与进给同时偏高（车刀）是 warn。"""
    c = cutting_for(tool, iso_group, operation)
    given = [("切削速度 vc", vc, "vc_m_min", "m/min"), ("每齿进给 fz", fz, "fz_mm", "mm"), ("每转进给 f", f, "f_mm_rev", "mm/r"),
             ("切深 ap", ap, "ap_max_mm", "mm"), ("切宽 ae", ae, "ae_max_mm", "mm")]
    given = [g for g in given if g[1] is not None]
    gkey = {"vc_m_min": "vc", "fz_mm": "fz", "f_mm_rev": "f", "ap_max_mm": "ap", "ae_max_mm": "ae"}
    guard = guard or {}
    if c is None:
        bad = [_range_item(n, v, None, u) for n, v, _, u in given if not positive_number(v)]
        have = other_operations(tool, iso_group)
        if operation and tool.get("kind") in MILL_CUT_KINDS and any(c_["iso_group"] == iso_group for c_ in tool.get("cutting") or []):
            txt = (f"刀具 {tool['id']} 的样本没给{OP_NAME.get(operation, operation)}参数"
                   f"（只有{'、'.join(OP_NAME.get(o, o) for o in have)}的），不借用别的工况的点，待确认")
            return bad + [{"item": "工况", "value": operation, "level": "unknown", "text": txt}]
        return bad + [{"item": "材料组", "value": iso_group, "level": "unknown",
                       "text": f"刀具 {tool['id']} 的样本没有 {iso_group} 组材料的切削参数，待确认"}]
    out = []
    for name, v, key, unit in given:
        if key == "ap_max_mm":
            lo = c.get("ap_min_mm")
            if positive_number(v) and lo is not None and v < lo - 1e-12:
                out.append({"item": name, "value": v, "level": "warn",
                            "text": f"{name} {v:g} {unit} 低于刀具样本的下限 {lo:g} {unit}（断屑槽在这个切深断不了屑）"})
                continue
            if positive_number(v) and lo is None:
                out.append({"item": "切深下限", "value": v, "level": "unknown",
                            "text": f"刀具 {tool['id']} 的样本没给最小切深 ap_min_mm，切深 {v:g} {unit} 的下限没核对"})
        if key in ("ap_max_mm", "ae_max_mm"):
            rng = None if key not in c else {"max": c[key]}
        else:
            rng = c.get(key)
        it = _range_item(name, v, rng, unit, guard.get(gkey[key]))
        if key == "ae_max_mm" and it["level"] == "pass" and "ref_ae_mm" in c and v > c["ref_ae_mm"] + 1e-9:
            it = {**it, "level": "warn", "text": f"{name} {v:g} {unit} 大于样本给这组参数时的参考切宽 {c['ref_ae_mm']:g} {unit}"
                                                 "（参数是按更窄的切宽给的，切屑比样本本意厚）"}
        out.append(it)
    if vc is not None and f is not None and positive_number(vc) and positive_number(f):
        ci = combo_item(tool, c, float(vc), float(f))
        if ci:
            out.append(ci)
    return out


def verdict(items: list[dict]) -> str:
    """整体：有 error 为 error；否则有 warn 为 warn；否则有 unknown 为 unknown；全 pass 才 pass"""
    levels = {i["level"] for i in items}
    if "error" in levels:
        return "error"
    if "warn" in levels:
        return "warn"
    return "unknown" if ("unknown" in levels or not items) else "pass"


# ---------------- FreeCAD CAM 刀具导入 ----------------

_SHAPES = {"endmill": "flat_endmill", "ballend": "ball_endmill", "bullnose": "bull_endmill", "drill": "drill",
           "chamfer": "chamfer_mill", "v-bit": "chamfer_mill", "vbit": "chamfer_mill"}
_Q = re.compile(r"^\s*([-+0-9.eE]+)\s*(mm|°|deg)?\s*$")


def _num(s) -> float | None:
    if isinstance(s, (int, float)):
        return float(s)
    m = _Q.match(str(s or ""))
    return float(m.group(1)) if m else None


def from_fctb(bit: dict, number: int, tool_id: str | None = None) -> dict | None:
    """一个 .fctb（已读成 dict）→ 一把 cam-tool/1 刀具；认不出的形状（探头、锯片、螺纹铣刀）返回 None"""
    shape = Path(str(bit.get("shape", ""))).stem.lower()
    kind = _SHAPES.get(shape)
    if kind is None:
        return None
    p = bit.get("parameter") or {}
    t = {"id": tool_id or f"T{number}", "number": int(number), "name": str(bit.get("name") or shape), "kind": kind}
    for key, field in (("Diameter", "diameter_mm"), ("CuttingEdgeHeight", "flute_length_mm"), ("Length", "overall_length_mm"),
                       ("ShankDiameter", "shank_diameter_mm")):
        v = _num(p.get(key))
        if v is not None and v > 0:
            t[field] = v
    if kind == "bull_endmill":                     # FreeCAD 1.1 叫 CornerRadius（toolbit/migration.py 把旧的 TorusRadius、FlatRadius 迁过去；书 5 章⑤）
        rc = _num(p.get("CornerRadius")) or _num(p.get("TorusRadius"))
        d, flat = _num(p.get("Diameter")), _num(p.get("FlatRadius"))
        if rc is None and d is not None and flat is not None and d / 2 - flat > 0:
            rc = d / 2 - flat
        if rc is not None and rc > 0:
            t["corner_radius_mm"] = round(rc, 6)
    if kind == "drill" and _num(p.get("TipAngle")):
        t["tip_angle_deg"] = _num(p.get("TipAngle"))
    if kind == "chamfer_mill":                     # 倒角刀、V 形刀：FreeCAD 的 CuttingEdgeAngle 是全角，TipDiameter 是刀尖平头直径
        if _num(p.get("CuttingEdgeAngle")):
            t["tip_angle_deg"] = _num(p.get("CuttingEdgeAngle"))
        if _num(p.get("TipDiameter")) is not None:
            t["tip_diameter_mm"] = _num(p.get("TipDiameter"))
    if _num(p.get("Flutes")):
        t["flutes"] = int(_num(p.get("Flutes")))
    t["source"] = {"kind": "enterprise", "ref": "由 FreeCAD CAM 刀具导入：" + str(bit.get("name") or shape)}
    return t


def from_freecad(path: str | Path, name: str | None = None) -> tuple[dict, list[str]]:
    """.fctl（刀具表）或单个 .fctb → (cam-tool/1 刀具库, 没导入的说明)"""
    p = Path(path)
    data = json.loads(p.read_text(encoding="utf-8"))
    entries = [(e.get("nr", i + 1), p.parent.parent / "Bit" / e["path"] if not (p.parent / e["path"]).is_file()
                else p.parent / e["path"]) for i, e in enumerate(data.get("tools") or [])] if "tools" in data else [(1, p)]
    tools, skipped = [], []
    for nr, bp in entries:
        try:
            bit = data if bp == p else json.loads(Path(bp).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            skipped.append(f"T{nr} {Path(bp).name}：读不了（{exc}）")
            continue
        t = from_fctb(bit, nr)
        if t is None:
            skipped.append(f"T{nr} {bit.get('name', Path(bp).stem)}：形状 {bit.get('shape')} 还不支持，没导入")
        else:
            tools.append(t)
    lib = {"format": FORMAT, "name": name or p.stem, "tools": tools}
    return check(lib, str(p)), skipped

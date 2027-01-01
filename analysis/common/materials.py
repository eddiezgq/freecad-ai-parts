"""材料库（ADR-0056）：analysis/common/materials.yaml，每条注明出处，没有出处的性能不写。"""

from __future__ import annotations

from functools import cache
from pathlib import Path

import numpy as np
import yaml

from kb.validation import errors

PATH = Path(__file__).with_name("materials.yaml")


class MissingData(LookupError):
    """计算需要的材料性能缺失；消息说明缺什么。"""


@cache
def _table() -> dict[str, dict]:
    raw = yaml.safe_load(PATH.read_text(encoding="utf-8"))
    srcs = raw["sources"]
    out = {}
    for m in raw["materials"]:
        m = dict(m)
        m["sources"] = [srcs[k] for k in m.pop("src")]
        errs = errors("material.schema.json", m)
        if errs:
            raise ValueError(f"材料 {m.get('id')} 不符合 schema：{'；'.join(errs[:3])}")
        out[m["id"]] = m
    return out


def all_materials() -> list[dict]:
    return [dict(m) for m in _table().values()]


# 结构 / 机器人设计提示（assist/design.py、joint_design.py、robot_design.py）只列 F6a 之前的 10 种金属：
# 提示里有材料清单，清单一变这些流程的录制全部失效；把新材料（塑料、铸铁等）开放给 AI 设计是另一件事，
# 要重录、要看 AI 选塑料时强度核查是否够，单独开 issue（细则-F6a 第七节）。有限元起草用全库。
DESIGN_IDS = ("45-QT", "40Cr-QT", "20CrMnTi-CQ", "Q235", "Q345", "HT200", "QT500-7", "6061-T6", "7075-T6", "304")


def design_materials() -> list[dict]:
    return [dict(_table()[i]) for i in DESIGN_IDS]


def is_test_heat(m: dict) -> bool:
    """只来自公开疲劳试验的一炉料（细则-F25）：给人选、做应变寿命用；不进 AI 起草的清单（清单一变，起草的录制全部失效）"""
    return (m.get("cyclic_basis") or {}).get("kind") == "fitted"


def draft_materials() -> list[dict]:
    """有限元起草提示里列的材料"""
    return [m for m in all_materials() if not is_test_heat(m)]


_EXTRA: dict[str, dict] = {}


class job_materials:
    """作业带的材料（ADR-0218 S8）：材料库只收印出的单值，标准只给区间的（如灰铸铁弹性模量）由作业按取值规则给，
    写明出处和取法，只在这个 with 里可用、不进材料库。id 不许与材料库重名"""

    def __init__(self, mats: dict[str, dict]):
        import math
        for k, m in mats.items():
            if k in _table():
                raise ValueError(f"作业材料 {k} 与材料库重名")
            if not m.get("source"):
                raise ValueError(f"作业材料 {k} 没写出处和取法")
            for f in ("elastic_modulus_mpa", "poisson_ratio", "density_kg_m3"):
                v = m.get(f)
                if not (isinstance(v, (int, float)) and math.isfinite(v) and v > 0):
                    raise ValueError(f"作业材料 {k} 的 {f} 要为正的有限数")
        self.mats = mats

    def __enter__(self):
        if dup := [k for k in self.mats if k in _EXTRA]:
            raise ValueError(f"作业材料 {dup} 已经在用（不许嵌套同名）")
        _EXTRA.update(self.mats)
        return self

    def __exit__(self, *exc):
        for k in self.mats:
            _EXTRA.pop(k, None)


def get(mid: str) -> dict:
    if mid in _EXTRA:
        return dict(_EXTRA[mid])
    m = _table().get(mid)
    if m is None:
        raise MissingData(f"材料库里没有 {mid}")
    return dict(m)


def require(m: dict, fields: list[str], purpose: str) -> None:
    """计算前检查需要的性能是否都有；缺时抛 MissingData，不估。"""
    miss = [f for f in fields if f not in m]
    if miss:
        raise MissingData(f"{m['name']} 缺少{purpose}需要的性能：{'、'.join(miss)}（材料库只收有出处的值）")


def safety(stats: dict, m: dict, optional: bool = False) -> None:
    """按材料强度给 stats 加 strength_mpa、strength_kind、safety_factor；optional=True 时材料没有强度就不加（工厂教学材料表用）。"""
    if optional and not (m.get("yield_strength_mpa") if not m.get("brittle") else m.get("ultimate_strength_mpa")):
        return
    strength, kind = strength_mpa(m)
    stats["strength_mpa"], stats["strength_kind"] = strength, kind
    stats["safety_factor"] = round(strength / max(stats["vm_max_mpa"], 1e-9), 3)


def strength_mpa(m: dict) -> tuple[float, str]:
    """安全系数按屈服强度；脆性材料按抗拉强度。"""
    if m.get("brittle"):
        require(m, ["ultimate_strength_mpa"], "强度校核")
        return m["ultimate_strength_mpa"], "抗拉强度"
    require(m, ["yield_strength_mpa"], "强度校核")
    return m["yield_strength_mpa"], "屈服强度"


def table_points(m: dict, key: str) -> list[tuple[float, float]]:
    """温度表里某项性能的（温度, 值）点，按温度排序；没有温度表或表里没有这一项 → []（细则-F11 决定 5，ADR-0281）"""
    pts = [(float(r["temperature_c"]), float(r[key])) for r in m.get("temperature_table") or [] if key in r]
    return sorted(pts)


def at_temperature(m: dict, key: str, t_c: float) -> float | None:
    """温度 t_c 下的性能：表内线性插值；超出表的温度区间 → None（不外推，判未知）。
    表里没有这一项时：t_c 就是室温（≤ 20 ℃ 起的表首或没有表、t_c ≤ 20）用室温值，否则 None"""
    pts = table_points(m, key)
    if not pts:
        return float(m[key]) if key in m and t_c <= 20.0 + 1e-9 else None
    ts = [p[0] for p in pts]
    if t_c < ts[0] - 1e-9 or t_c > ts[-1] + 1e-9:
        return None
    return float(np.interp(t_c, ts, [p[1] for p in pts]))


POLYMER_NOTE = ("塑料按室温、短时拉伸数据：长期载荷下的蠕变、吸湿（尼龙）与温度对模量和强度的影响没有计入（F6）；"
                "泊松比为 DuPont 设计手册按模量分档的经验值，不是本牌号实测")


def notes(mats) -> list[str]:
    """结果说明里的材料一节（细则-F6a 第二节第 2、5 条）：每种用到的材料写强度依据与出处；有塑料时加塑料提示（不进核查）"""
    out, seen, polymer = [], set(), False
    for m in mats:
        if m["id"] in seen:
            continue
        seen.add(m["id"])
        basis = {"standard_min": "强度为标准的最小保证值", "typical": "强度为典型值（不是保证值，安全系数宜多留余量）"}.get(m.get("basis"))
        out.append(f"材料 {m['name']}：" + (basis + "；" if basis else "") + "出处：" + "；".join(m.get("sources") or []))
        polymer = polymer or (m.get("family") == "polymer" and not m.get("long_term"))      # 用了长期模量（细则-F14）就不再说没计入蠕变
    if polymer:
        out.append(POLYMER_NOTE)
    return out


FAMILIES = (("steel", "钢"), ("stainless", "不锈钢"), ("cast_iron", "铸铁"), ("aluminum", "铝合金"), ("titanium", "钛合金"),
            ("polymer", "工程塑料"))


def choices(tr=lambda x: x) -> list[tuple[str, str]]:
    """界面下拉框用：(id, 显示文字)，按类别排（ADR-0246），文字带类别和“保证值 / 典型值”；tr 是界面的翻译函数"""
    order = {f: i for i, (f, _) in enumerate(FAMILIES)}
    label = {"steel": tr("钢"), "stainless": tr("不锈钢"), "cast_iron": tr("铸铁"), "aluminum": tr("铝合金"),
             "titanium": tr("钛合金"), "polymer": tr("工程塑料")}
    basis = {"standard_min": tr("保证值"), "typical": tr("典型值")}
    out = []
    for m in sorted(all_materials(), key=lambda m: order.get(m.get("family"), len(order))):
        fam = label[m["family"]] + " · " if m.get("family") in label else ""
        b = f"（{basis[m['basis']]}）" if m.get("basis") in basis else ""
        out.append((m["id"], f"{fam}{m['id']} — {tr(m['name'])}{b}"))
    return out


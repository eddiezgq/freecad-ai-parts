"""开源整机模板索引（ADR-0142 第 8 节）：读 data/templates/robots.json、核对、按类型取。纯函数，不联网、不读模型。

模板只有来源、许可证、署名与自由度；自由度来自开源仿真模型，不是厂商规格书，只供浏览，不参加判定。
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from pathlib import Path

from kb.sources import SourceRegistry
from kb.validation import errors

ROOT = Path(__file__).resolve().parent.parent
DEFAULT = ROOT / "data" / "templates" / "robots.json"
CATEGORY = "robot_template"           # 浏览树里模板节点的“品类”（不是零件品类，只用来区分列表怎么显示）
SOURCE_OF = {"menagerie": "mujoco-menagerie", "robot_descriptions": "robot-descriptions"}   # data/sources.yaml 的来源
PLACEABLE = {"menagerie"}             # 本步能放进文档的：MJCF（URDF 待议）
TYPE_NAMES = {
    "arm_industrial": ("工业臂", "Industrial arm"), "arm_cobot": ("协作臂", "Cobot"),
    "arm_desktop": ("桌面、教学臂", "Desktop / educational arm"), "dual_arm": ("双臂", "Dual arm"),
    "mobile_base": ("轮式底盘", "Wheeled base"), "mobile_manipulator": ("移动操作", "Mobile manipulator"),
    "quadruped": ("四足", "Quadruped"), "biped": ("双足", "Biped"), "humanoid": ("人形", "Humanoid"),
    "drone": ("无人机", "Drone"), "hand": ("手与夹爪", "Hand / gripper"),
}
NOTE = "来自开源仿真模型，不是厂商规格书；只供浏览、对比、做起点，不参加判定"


class TemplateError(ValueError):
    pass


def check(doc: Mapping, registry: SourceRegistry | None = None) -> list[str]:
    """schema 表达不了的核对：id 唯一；来源在 data/sources.yaml 登记且已核实条款"""
    problems, seen = [], set()
    reg = registry or SourceRegistry.load()
    for t in doc["templates"]:
        if t["id"] in seen:
            problems.append(f"模板 id 重复：{t['id']}")
        seen.add(t["id"])
        sid = SOURCE_OF[t["source"]["origin"]]
        src = reg.sources.get(sid)
        if src is None or not src.approved:
            problems.append(f"{t['id']}：来源 {sid} 没在 data/sources.yaml 登记或没核实条款")
    return problems


def load(path: str | Path = DEFAULT) -> dict:
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    bad = errors("robot-template.schema.json", doc) or check(doc)
    if bad:
        raise TemplateError(f"模板索引 {Path(path).name} 有问题：" + "；".join(bad))
    return doc


def templates(path: str | Path = DEFAULT) -> list[dict]:
    """浏览用：每台模板加 category（robot_template）与 model（英文名），跟零件一样按厂商分"""
    return [{**t, "category": CATEGORY, "model": t["name_en"]} for t in load(path)["templates"]]


def by_id(items: Iterable[Mapping], tid: str) -> Mapping | None:
    return next((t for t in items if t["id"] == tid), None)


def placeable(t: Mapping) -> bool:
    return t["source"]["origin"] in PLACEABLE


def repo_url(t: Mapping) -> str:
    """原仓库里模型文件（固定提交）的网页地址"""
    s = t["source"]
    return f"{s['repo']}/blob/{s['commit']}/{s['model_path']}"

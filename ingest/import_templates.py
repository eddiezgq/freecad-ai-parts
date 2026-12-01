"""开源整机模板索引（ADR-0142 第 8 节）：从问渠零件库的机器人条目生成 data/templates/robots.json。

问渠零件库（wenquest 仓库 library/catalog/B）已经把 MuJoCo Menagerie 与 robot_descriptions 的模型逐个登记：
固定提交、模型文件路径、按模型文件夹 LICENSE 识别的许可证、署名。这里只读这些条目，不联网、不读模型文件。

- 自由度取问渠零件库发布索引（index-<版本>.json）里由模型算出的 dof；
- 类型细分与厂商由下面的对照表给（问渠库只分到“机械臂”“足式”，很多条目没有厂商字段）；
  对照表必须覆盖收进来的每一台，缺了就报错，不猜；
- 少数条目在问渠库里写的是标签或分支名，不是提交号：用 TAG_COMMITS 里查到的提交号（git ls-remote，2026-11-30）。

用法：
    python -m ingest.import_templates --catalog ~/wenquest/library/catalog/B --index index-2026.11.27.json \\
        --catalog-commit 132db9f7e397bbfb9547d7e61a3399ac5a6de6a0 --out data/templates/robots.json
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import yaml

ORIGINS = ("menagerie", "robot_descriptions")
SKIP_CATEGORIES = {"EDU", "SEN"}       # 教学用摆、单指，深度相机：不是整机
LICENSES = {"MIT", "BSD-2-Clause", "BSD-3-Clause", "BSD-3-Clause-Clear", "Apache-2.0"}
CATALOG_REPO = "https://github.com/eddiezgq/wenquest"
CATALOG_PATH = "library/catalog/B"

# 问渠库里写成标签或分支名的条目 → 该标签（分支）当时指向的提交（git ls-remote，2026-11-30）
TAG_COMMITS = {
    ("https://github.com/openai/roboschool", "1.0.49"): "c8ee2812207ef620af618b065eca3bde10f5823c",
    ("https://github.com/icub-tech-iit/ergocub-software", "v0.7.7"): "02be14c202787c7b9a6108c898b7c2347f64177f",
    ("https://github.com/aubrune/reachy_description", "release-1.0.0"): "ce171a0aac7f665e88e99395690e773adb096f67",
}

COMMUNITY = "Open-source community"
# 问渠编号 → (类型, 厂商)。厂商取名字里写明的；名字里没有、署名也不明确的写“开源社区”，不猜
TABLE: dict[str, tuple[str, str]] = {
    # 机械臂
    "B-ARM-ALOHA": ("dual_arm", "Trossen Robotics"),
    "B-ARM-ARXL5": ("arm_desktop", "ARX"),
    "B-ARM-BAXTER": ("dual_arm", "Rethink Robotics"),
    "B-ARM-DYNAMIXEL2R": ("arm_desktop", COMMUNITY),
    "B-ARM-EDO": ("arm_desktop", "Comau"),
    "B-ARM-ENLIGHTL": ("arm_cobot", "Flexiv Robotics"),
    "B-ARM-FLEXIVRIZON4": ("arm_cobot", "Flexiv Robotics"),
    "B-ARM-FLEXIVRIZON4S": ("arm_cobot", "Flexiv Robotics"),
    "B-ARM-FR3": ("arm_cobot", "Franka Robotics"),
    "B-ARM-FR3V2": ("arm_cobot", "Franka Robotics"),
    "B-ARM-GEN2": ("arm_cobot", "Kinova"),
    "B-ARM-GEN3": ("arm_cobot", "Kinova"),
    "B-ARM-GEN3LITE": ("arm_cobot", "Kinova"),
    "B-ARM-IIWA14": ("arm_cobot", "KUKA"),
    "B-ARM-IIWA7": ("arm_cobot", "KUKA"),
    "B-ARM-JACO2J2N4S300": ("arm_cobot", "Kinova"),
    "B-ARM-JACO2J2N6S200": ("arm_cobot", "Kinova"),
    "B-ARM-JACO2J2N6S300": ("arm_cobot", "Kinova"),
    "B-ARM-JACO2J2N7S300": ("arm_cobot", "Kinova"),
    "B-ARM-JACO2J2S6S200": ("arm_cobot", "Kinova"),
    "B-ARM-JACO2J2S7S300": ("arm_cobot", "Kinova"),
    "B-ARM-LITE6": ("arm_desktop", "UFACTORY"),
    "B-ARM-LOWCOSTROBOTARM": ("arm_desktop", COMMUNITY),
    "B-ARM-M710IC": ("arm_industrial", "FANUC"),
    "B-ARM-MICOCORE": ("dual_arm", "Flexiv Robotics"),
    "B-ARM-OMXF": ("arm_desktop", "ROBOTIS"),
    "B-ARM-OMXL": ("arm_desktop", "ROBOTIS"),
    "B-ARM-OMY3M": ("arm_cobot", "ROBOTIS"),
    "B-ARM-OMYF3M": ("arm_cobot", "ROBOTIS"),
    "B-ARM-OMYL100": ("arm_cobot", "ROBOTIS"),
    "B-ARM-OPENARMV1": ("dual_arm", "Enactic"),
    "B-ARM-OPENARMV2": ("dual_arm", "Enactic"),
    "B-ARM-OPENMANIPULATORX": ("arm_desktop", "ROBOTIS"),
    "B-ARM-PANDA": ("arm_cobot", "Franka Robotics"),
    "B-ARM-PIPER": ("arm_desktop", "AgileX Robotics"),
    "B-ARM-R1PRO": ("mobile_manipulator", "Galaxea AI"),
    "B-ARM-RIZON10": ("arm_cobot", "Flexiv Robotics"),
    "B-ARM-SAWYER": ("arm_cobot", "Rethink Robotics"),
    "B-ARM-SEEEDREBOTDEVARM": ("arm_desktop", "Seeed Studio"),
    "B-ARM-SO101": ("arm_desktop", "The Robot Studio"),
    "B-ARM-SOARM100": ("arm_desktop", "The Robot Studio"),
    "B-ARM-UR10E": ("arm_cobot", "Universal Robots"),
    "B-ARM-UR5E": ("arm_cobot", "Universal Robots"),
    "B-ARM-VX300S": ("arm_desktop", "Trossen Robotics"),
    "B-ARM-WX250S": ("arm_desktop", "Trossen Robotics"),
    "B-ARM-WXAIFOLLOWER": ("arm_desktop", "Trossen Robotics"),
    "B-ARM-XARM6": ("arm_cobot", "UFACTORY"),
    "B-ARM-XARM7": ("arm_cobot", "UFACTORY"),
    "B-ARM-YAM": ("arm_desktop", "I2RT"),
    "B-ARM-Z1": ("arm_cobot", "Unitree Robotics"),
    # 手与夹爪
    "B-EEF-ABILITYHAND": ("hand", "PSYONIC"),
    "B-EEF-FRANKAEMIKAPANDA": ("hand", "Franka Robotics"),
    "B-EEF-LEAPHAND": ("hand", COMMUNITY),
    "B-EEF-ROBOTIQ2F85": ("hand", "Robotiq"),
    "B-EEF-ROBOTIQ2F85V4": ("hand", "Robotiq"),
    "B-EEF-SHADOWDEXEE": ("hand", "Shadow Robot"),
    "B-EEF-SHADOWHAND": ("hand", "Shadow Robot"),
    "B-EEF-SHARPAWAVE": ("hand", "Sharpa"),
    "B-EEF-TETHERIAAEROHANDOPEN": ("hand", "Tetheria"),
    "B-EEF-UFACTORYXARM7": ("hand", "UFACTORY"),
    "B-EEF-UMIGRIPPER": ("hand", COMMUNITY),
    "B-EEF-WONIKALLEGRO": ("hand", "Wonik Robotics"),
    # 人形
    "B-HUM-ADAMLITE": ("humanoid", "PNDbotics"),
    "B-HUM-APPTRONIKAPOLLO": ("humanoid", "Apptronik"),
    "B-HUM-ATLASDRCV3": ("humanoid", "Boston Dynamics"),
    "B-HUM-ATLASV4": ("humanoid", "Boston Dynamics"),
    "B-HUM-BERKELEYHUMANOID": ("humanoid", COMMUNITY),
    "B-HUM-DRACO3": ("humanoid", "Apptronik"),
    "B-HUM-ELF2": ("humanoid", "BXI Robotics"),
    "B-HUM-ERGOCUB": ("humanoid", "IIT"),
    "B-HUM-G1": ("humanoid", "Unitree Robotics"),
    "B-HUM-H1": ("humanoid", "Unitree Robotics"),
    "B-HUM-H12": ("humanoid", "Unitree Robotics"),
    "B-HUM-JVRC1": ("humanoid", "AIST"),
    "B-HUM-LUNA": ("humanoid", "LimX Dynamics"),
    "B-HUM-N1": ("humanoid", "Fourier"),
    "B-HUM-OLI": ("humanoid", "LimX Dynamics"),
    "B-HUM-OP3": ("humanoid", "ROBOTIS"),
    "B-HUM-SIGMABAN": ("humanoid", "Rhoban"),
    "B-HUM-SIMPLEHUMANOID": ("humanoid", COMMUNITY),
    "B-HUM-T1": ("humanoid", "Booster Robotics"),
    "B-HUM-TALOS": ("humanoid", "PAL Robotics"),
    "B-HUM-TODDLERBOT2XC": ("humanoid", COMMUNITY),
    "B-HUM-TODDLERBOT2XM": ("humanoid", COMMUNITY),
    # 足式
    "B-LEG-A1": ("quadruped", "Unitree Robotics"),
    "B-LEG-ALIENGO": ("quadruped", "Unitree Robotics"),
    "B-LEG-ANYMALB": ("quadruped", "ANYbotics"),
    "B-LEG-ANYMALC": ("quadruped", "ANYbotics"),
    "B-LEG-ANYMALD": ("quadruped", "ANYbotics"),
    "B-LEG-B1": ("quadruped", "Unitree Robotics"),
    "B-LEG-B2": ("quadruped", "Unitree Robotics"),
    "B-LEG-BARKOURV0": ("quadruped", "Google"),
    "B-LEG-BARKOURVB": ("quadruped", "Google"),
    "B-LEG-BOLT": ("biped", "ODRI"),
    "B-LEG-CASSIE": ("biped", "Agility Robotics"),
    "B-LEG-GO1": ("quadruped", "Unitree Robotics"),
    "B-LEG-GO2": ("quadruped", "Unitree Robotics"),
    "B-LEG-LAIKAGO": ("quadruped", "Unitree Robotics"),
    "B-LEG-RHEA": ("biped", COMMUNITY),
    "B-LEG-SOLO": ("quadruped", "ODRI"),
    "B-LEG-SPOTARM": ("quadruped", "Boston Dynamics"),
    "B-LEG-UPKIE": ("biped", COMMUNITY),
    "B-LEG-WLP311D": ("quadruped", "LimX Dynamics"),
    "B-LEG-WLP311E": ("quadruped", "LimX Dynamics"),
    # 移动操作、底盘、无人机
    "B-MAN-BAMBOT": ("mobile_manipulator", COMMUNITY),
    "B-MAN-FETCH": ("mobile_manipulator", "Fetch Robotics"),
    "B-MAN-GOOGLEROBOT": ("mobile_manipulator", "Google"),
    "B-MAN-HELLOROBOTSTRETCH3": ("mobile_manipulator", "Hello Robot"),
    "B-MAN-HSRB": ("mobile_manipulator", "Toyota"),
    "B-MAN-HSRC": ("mobile_manipulator", "Toyota"),
    "B-MAN-PEPPER": ("mobile_manipulator", "SoftBank Robotics"),
    "B-MAN-RBY1A12": ("mobile_manipulator", "Rainbow Robotics"),
    "B-MAN-REACHY": ("dual_arm", "Pollen Robotics"),
    "B-MAN-STRETCH": ("mobile_manipulator", "Hello Robot"),
    "B-MAN-STRETCH4": ("mobile_manipulator", "Hello Robot"),
    "B-MAN-TIAGO": ("mobile_manipulator", "PAL Robotics"),
    "B-MAN-TIAGODUAL": ("mobile_manipulator", "PAL Robotics"),
    "B-MAN-TIDYBOT": ("mobile_manipulator", COMMUNITY),
    "B-MOB-ROBOTSOCCERKIT": ("mobile_base", "Rhoban"),
    "B-UAV-CF2": ("drone", "Bitcraze"),
    "B-UAV-X2": ("drone", "Skydio"),
}


class ImportError_(ValueError):
    pass


def _model_path(entry: dict) -> str:
    """模型文件在原仓库里的路径：Menagerie 写在 engine（menagerie:<文件夹>/<文件>），URDF 写在 source.path"""
    src = entry["source"]
    if src["origin"] == "menagerie":
        engine = entry["model"]["engine"]
        if not engine.startswith("menagerie:"):
            raise ImportError_(f"{entry['id']}：Menagerie 条目的 engine 不是 menagerie:…（{engine}）")
        return engine.split(":", 1)[1]
    return src["path"]


def _commit(src: dict) -> str:
    c = str(src.get("commit", ""))
    if re.fullmatch(r"[0-9a-f]{40}", c):
        return c
    if (src["repo"], c) in TAG_COMMITS:
        return TAG_COMMITS[(src["repo"], c)]
    raise ImportError_(f"{src['repo']}：{c!r} 不是提交号，TAG_COMMITS 里也没有")


def template(entry: dict, dof: int) -> dict:
    eid = entry["id"]
    if eid not in TABLE:
        raise ImportError_(f"{eid}：对照表里没有类型与厂商")
    kind, vendor = TABLE[eid]
    src = entry["source"]
    if src.get("license") not in LICENSES:
        raise ImportError_(f"{eid}：许可证 {src.get('license')!r} 不在可收名单")
    return {
        "id": "tpl_" + eid.lower().replace("-", "_"),
        "name": entry["name"]["zh"],
        "name_en": entry["name"]["en"],
        "vendor": vendor,
        "template_type": kind,
        "dof": int(dof),
        "source": {
            "origin": src["origin"],
            "repo": src["repo"],
            "commit": _commit(src),
            "model_path": _model_path(entry),
            "license": src["license"],
            "attribution": src["attribution"],
            "catalog_entry": eid,
        },
    }


def build(catalog: Path, index: dict, catalog_commit: str) -> dict:
    dof = {i["id"]: i["dof"] for i in index["items"] if i.get("kind") == "robot" and "dof" in i}
    out = []
    for f in sorted(catalog.glob("B-*/entry.yaml")):
        e = yaml.safe_load(f.read_text(encoding="utf-8"))
        if (e.get("source") or {}).get("origin") not in ORIGINS or e.get("category") in SKIP_CATEGORIES:
            continue
        if e["id"] not in dof:
            raise ImportError_(f"{e['id']}：发布索引里没有自由度")
        out.append(template(e, dof[e["id"]]))
    extra = set(TABLE) - {t["source"]["catalog_entry"] for t in out}
    if extra:
        raise ImportError_(f"对照表里有问渠库没有的条目：{sorted(extra)}")
    return {"format": "robot-templates/1",
            "catalog": {"repo": CATALOG_REPO, "commit": catalog_commit, "path": CATALOG_PATH},
            "templates": out}


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--catalog", required=True, type=Path, help="问渠零件库 library/catalog/B 目录")
    ap.add_argument("--index", required=True, type=Path, help="问渠零件库发布索引 index-<版本>.json")
    ap.add_argument("--catalog-commit", required=True, help="问渠仓库里这批条目所在的提交")
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args(argv)
    doc = build(a.catalog, json.loads(a.index.read_text(encoding="utf-8")), a.catalog_commit)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"写出 {len(doc['templates'])} 台 → {a.out}")


if __name__ == "__main__":
    main()

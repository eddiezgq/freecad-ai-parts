"""夹具元件数据搬到第 2 版写法（ADR-0177，A3 PR ②）。

    python tools/migrate_fixture_v2.py <目录或文件> ... [--write]

只做两件不用猜的事：
1. 没有 `layer` 的元件按种类补上（基础件、连接板 → base；定位、支承 → contact；压紧件、气液压缸、虎钳 → holding；
   零点卡盘、托盘、拉钉 → zero_point；T 形槽板、T 形螺栓螺母 → machine_interface）。种类没在表里的不补，列出来由人定。
2. 列出旧写法里没写工况的 `clamping_force_n`、`max_load_n`（不改，由人照样本补 condition）。
不给 --write 只报告不改文件。企业私有库（AMF、ZeroClamp、罗姆海德等）在本机跑，公开仓库里没有这些数据。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine.fixture.elements import LAYER

LAYER_V2 = {**{k: "holding" for k in ("clamp_strap", "side_clamp", "toggle_clamp", "hydraulic_swing_clamp", "hydraulic_block_cylinder",
                                      "pneumatic_swing_clamp", "pneumatic_cylinder", "hook_clamp", "eccentric_clamp", "wedge_clamp",
                                      "clamping_screw", "low_profile_clamp", "vise", "multi_clamp_block", "indexing_unit")},
            **{k: "base" for k in ("tombstone", "rail", "angle_support", "riser_5axis", "adapter", "jig_plate")},
            **{k: "contact" for k in ("locating_disc", "locating_key", "mandrel", "center", "locating_bush", "drill_bushing_press_fit",
                                      "drill_bushing_renewable", "drill_bushing_slip", "bushing_liner", "boring_support",
                                      "locating_screw", "adjusting_element")},
            **{k: "zero_point" for k in ("zero_point_chuck", "zero_point_pallet", "pull_stud")},
            **{k: "machine_interface" for k in ("t_slot_plate", "t_slot_bolt", "t_slot_nut", "socket_screw", "washer")},
            **LAYER}


def migrate(comp: dict) -> tuple[bool, list[str]]:
    """返回（改了没有，要人处理的事）。"""
    if comp.get("category") != "fixture_element":
        return False, []
    p = comp.setdefault("params", {})
    kind = (p.get("element_kind") or {}).get("value")
    notes, changed = [], False
    if "layer" not in p:
        if kind in LAYER_V2:
            p["layer"] = {"value": LAYER_V2[kind], "source": {"formula": "按种类定（ADR-0177 第 2 条，tools/migrate_fixture_v2.py）"},
                          "method": "computed", "confidence": 1.0, "reviewed": False}
            changed = True
        else:
            notes.append(f"种类 {kind!r} 不在层表里，layer 要人定")
    for k in ("clamping_force_n", "max_load_n"):
        if k in p and not p[k].get("condition"):
            notes.append(f"{k} 没写工况（condition），照样本补")
    return changed, notes


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args(argv)
    files = [f for p in map(Path, a.paths) for f in (sorted(p.rglob("*.json")) if p.is_dir() else [p])]
    n = 0
    for f in files:
        comp = json.loads(f.read_text(encoding="utf-8"))
        changed, notes = migrate(comp)
        if changed:
            n += 1
            if a.write:
                f.write_text(json.dumps(comp, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        for t in notes:
            print(f"{f}: {t}")
    print(f"{'改了' if a.write else '要改'} {n} 个文件")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

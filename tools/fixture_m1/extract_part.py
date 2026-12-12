"""M1（ADR-0164 第 14 节）：从零件 STEP 读出组合夹具拼装要用的几何，存成 json，纯函数部分（`engine/fixture/realpart.py`）
不用 FreeCAD 就能拼装、校核，测试也不用读 STEP。

    FC=~/.freecad/squashfs-root
    PYTHONPATH=$FC/usr/lib $FC/usr/bin/python tools/fixture_m1/extract_part.py <零件.step> <输出.json> [<来源说明>]

读出：
- 每个面的几何摘要（与零件要求核对同一个 `face_summary`，面序号一致），平面另加外轮廓、内孔（边离散成折线，弦高 0.05 mm）；
- 零件的“只多不少”外包长方体组（`engine.meshgeom.box_cover`，剖分弦高 0.2 mm、单元 5 mm，外扩 2 × 弦高），拼装时查元件碰不碰零件；
- 包围盒、体积、STEP 的 SHA-256。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import FreeCAD  # noqa: F401
import Part

from engine import meshgeom
from freecad_addon.fc import partreq_model as M

CELL_MM = 5.0
DEFLECTION_MM = 0.2
WIRE_DEFLECTION_MM = 0.05


def _poly(wire: Part.Wire) -> list[list[float]]:
    pts = wire.discretize(Deflection=WIRE_DEFLECTION_MM)
    out = [[round(p.x, 6), round(p.y, 6), round(p.z, 6)] for p in pts]
    if len(out) > 1 and out[0] == out[-1]:
        out.pop()
    return out


def extract(step: str, note: str = "") -> dict:
    shape = M.load_step(step)
    faces = []
    for i, f in enumerate(shape.Faces):
        d = M.face_summary(i, f)
        if d["surface"] == "plane":
            outer = f.OuterWire
            d["outline"] = _poly(outer)
            d["holes"] = [_poly(w) for w in f.Wires if not w.isSame(outer)]
        faces.append(d)
    V, T = M.mesh_whole(shape, DEFLECTION_MM)
    pad = meshgeom.CHORD_FACTOR * DEFLECTION_MM
    boxes = meshgeom.box_cover(V, T, CELL_MM, pad)
    bb = shape.BoundBox
    return {"format": "fixture-part-geometry/1", "note": note, "step": Path(step).name, "step_sha256": M.sha256_file(step),
            "bbox_mm": [[bb.XMin, bb.YMin, bb.ZMin], [bb.XMax, bb.YMax, bb.ZMax]], "volume_mm3": float(shape.Volume),
            "faces": faces, "cover": {"cell_mm": CELL_MM, "deflection_mm": DEFLECTION_MM, "pad_mm": pad,
                                      "boxes": [[[round(x, 4) for x in b[0]], [round(x, 4) for x in b[1]]] for b in boxes]}}


if __name__ == "__main__":
    out = extract(sys.argv[1], sys.argv[3] if len(sys.argv) > 3 else "")
    Path(sys.argv[2]).parent.mkdir(parents=True, exist_ok=True)
    Path(sys.argv[2]).write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(len(out["faces"]), "面，", len(out["cover"]["boxes"]), "个外包长方体")

"""孔系连接核对（ADR-0164 第 2a 节）：一个孔网（grid）和一个装到孔网上的面（mount）能不能连、能放在哪里。

纯函数，只看两个端口的 spec。结果用 engine.result 的状态：
- fail：角色不对、定位孔直径或螺纹不同、mount 的位置不是孔距的整数倍、孔网放不下；
- unknown：定位孔直径、孔距、孔数、位置等缺数据（不判通过）；
- pass：能连，并列出全部可放的位置（第一个位置落在哪个孔、绕孔网法向转 0/90/180/270°）。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from engine.result import FAIL, PASS, UNKNOWN
from engine.values import nominal, text

TOL_MM = 1e-6
ROTATIONS = (0, 90, 180, 270)


@dataclass(frozen=True)
class Placement:
    """mount 的第一个位置落在孔网的第 (i, j) 个孔（从 0 数，x 向 i、y 向 j），mount 绕孔网法向转 rot_deg"""

    i: int
    j: int
    rot_deg: int


@dataclass
class Connection:
    status: str
    message: str
    placements: list[Placement] = field(default_factory=list)


def _v(spec: Mapping, name: str):
    pv = spec.get(name)
    if isinstance(pv, Mapping) and isinstance(pv.get("value"), str):
        return text(pv)
    return nominal(pv) if isinstance(pv, Mapping) else None


def _rot(x: float, y: float, deg: int) -> tuple[float, float]:
    return {0: (x, y), 90: (-y, x), 180: (-x, -y), 270: (y, -x)}[deg]


def check(grid: Mapping, mount: Mapping) -> Connection:
    """grid、mount 为两个 mechanical.grid_hole 端口（dict）。参数顺序不限，按 role 认。"""
    for p in (grid, mount):
        if p.get("type") != "mechanical.grid_hole":
            return Connection(FAIL, f"端口 {p.get('id')} 不是孔系连接")
    roles = {_v(grid["spec"], "role"), _v(mount["spec"], "role")}
    if roles != {"grid", "mount"}:
        if None in roles:
            return Connection(UNKNOWN, "端口没写角色（grid / mount），判不了")
        return Connection(FAIL, "孔系连接要一个孔网（grid）对一个装到孔网上的面（mount）")
    if _v(grid["spec"], "role") == "mount":
        grid, mount = mount, grid
    g, m = grid["spec"], mount["spec"]

    bg, bm = _v(g, "locating_bore_diameter_mm"), _v(m, "locating_bore_diameter_mm")
    if bg is None or bm is None:
        return Connection(UNKNOWN, "定位孔直径缺数据，判不了")
    if abs(bg - bm) > TOL_MM:
        return Connection(FAIL, f"定位孔直径不同：孔网 Ø{bg:g}，元件 Ø{bm:g}")
    tg, tm = _v(g, "thread"), _v(m, "thread")
    if tg and tm and tg != tm:
        return Connection(FAIL, f"螺纹不同：孔网 {tg}，元件 {tm}")

    px, py, nx, ny = (_v(g, k) for k in ("pitch_x_mm", "pitch_y_mm", "count_x", "count_y"))
    pos = m.get("positions_mm")
    if None in (px, py, nx, ny) or not pos:
        return Connection(UNKNOWN, "孔距、孔数或元件的安装位置缺数据，判不了")
    nx, ny = int(nx), int(ny)

    placements: list[Placement] = []
    off_grid = False
    for rot in ROTATIONS:
        cells = []
        ok = True
        for x, y in pos:
            u, v = _rot(float(x), float(y), rot)
            a, b = u / px, v / py
            if abs(a - round(a)) > TOL_MM or abs(b - round(b)) > TOL_MM:
                ok = False
                break
            cells.append((round(a), round(b)))
        if not ok:
            off_grid = True
            continue
        lo_i, hi_i = min(c[0] for c in cells), max(c[0] for c in cells)
        lo_j, hi_j = min(c[1] for c in cells), max(c[1] for c in cells)
        for i in range(-lo_i, nx - hi_i):
            for j in range(-lo_j, ny - hi_j):
                placements.append(Placement(i, j, rot))
    if not placements:
        if off_grid:
            return Connection(FAIL, f"元件的安装位置不在孔距 {px:g} × {py:g} 的格点上")
        return Connection(FAIL, f"孔网 {nx} × {ny} 放不下这个元件")
    rots = sorted({p.rot_deg for p in placements})
    return Connection(PASS, f"能连：{len(placements)} 个位置（转角 {'、'.join(f'{r}°' for r in rots)}）", placements)


def cells(positions, px: float, py: float, cell: tuple[int, int], rot: int) -> list[tuple[int, int]]:
    """mount 的各位置按 cell、rot 放上去后占的孔网孔 (i, j)"""
    out = []
    for x, y in positions:
        u, v = _rot(float(x), float(y), rot)
        out.append((cell[0] + round(u / px), cell[1] + round(v / py)))
    return out

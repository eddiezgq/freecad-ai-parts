"""孔系连接核对（ADR-0164 第 2a 节）：一个孔网（grid）和一个装到孔网上的面（mount）能不能连、能放在哪里。

纯函数，只看两个端口的 spec。结果用 engine.result 的状态：
- fail：角色不对、定位孔直径或螺纹不同（外螺纹拧进螺纹孔 mount_kind = thread、一个螺钉穿过本体拧进孔网 screw，都只比螺纹，ADR-0205、ADR-0207）、mount 的位置不是孔距的整数倍、孔网放不下；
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


_PRESS_SHAFT = {"j", "js", "k", "m", "n", "p", "r", "s", "t", "u", "v", "x", "y", "z"}


def _is_press_shaft(fit: str) -> bool:
    """公差带写成轴（小写字母）且落在过渡/过盈区（j…z）时为真；孔的公差带（大写）不算。"""
    zone = fit.strip().split("/")[-1].strip()
    letters = "".join(ch for ch in zone if ch.isalpha())
    return bool(letters) and letters.islower() and letters in _PRESS_SHAFT


def _v(spec: Mapping, name: str):
    pv = spec.get(name)
    if isinstance(pv, Mapping) and isinstance(pv.get("value"), str):
        return text(pv)
    return nominal(pv) if isinstance(pv, Mapping) else None


def _rot(x: float, y: float, deg: int) -> tuple[float, float]:
    return {0: (x, y), 90: (-y, x), 180: (-x, -y), 270: (y, -x)}[deg % 360]     # 退转向时传进来的是 −rot（−90 即 270）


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

    tg, tm = _v(g, "thread"), _v(m, "thread")
    mk = _v(m, "mount_kind")
    if mk in ("thread", "screw"):
        # 外螺纹拧进孔网（ADR-0205）或一个螺钉穿过本体拧进孔网（ADR-0207）：不用定位孔，只比螺纹；孔网没写螺纹就判不了
        if tg is None or tm is None:
            return Connection(UNKNOWN, "元件靠外螺纹拧进孔网，孔网或元件的螺纹缺数据，判不了" if mk == "thread"
                              else "元件用一个螺钉压在孔网上，孔网或元件的螺纹缺数据，判不了")
        if _norm(tg) != _norm(tm):
            return Connection(FAIL, f"螺纹不同：孔网 {tg}，元件 {tm}")
    else:
        bg, bm = _v(g, "locating_bore_diameter_mm"), _v(m, "locating_bore_diameter_mm")
        if bg is None or bm is None:
            return Connection(UNKNOWN, "定位孔直径缺数据，判不了")
        if abs(bg - bm) > TOL_MM:
            return Connection(FAIL, f"定位孔直径不同：孔网 Ø{bg:g}，元件 Ø{bm:g}")
        if tg and tm and tg != tm:
            return Connection(FAIL, f"螺纹不同：孔网 {tg}，元件 {tm}")
    fm = _v(m, "locating_fit")
    if isinstance(fm, str) and _is_press_shaft(fm):
        return Connection(
            FAIL,
            f"元件定位轴是 {fm}（压装/过渡配合），要压进铰好的孔里，不是插在孔系上用的",
        )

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


def _norm(s) -> str:
    return " ".join(str(s).split()).casefold()


def _pair_roles(a: Mapping, b: Mapping, ptype: str, want: tuple[str, str], what: str):
    for p in (a, b):
        if p.get("type") != ptype:
            return None, Connection(FAIL, f"端口 {p.get('id')} 不是{what}")
    ra, rb = _v(a["spec"], "role"), _v(b["spec"], "role")
    if {ra, rb} != set(want):
        if None in (ra, rb):
            return None, Connection(UNKNOWN, f"端口没写角色（{' / '.join(want)}），判不了")
        return None, Connection(FAIL, f"{what}要一个 {want[0]} 对一个 {want[1]}")
    return ((a, b) if ra == want[0] else (b, a)), None


def check_zero_point(a: Mapping, b: Mapping) -> Connection:
    """零点接口（ADR-0177 第 7 条）：一个卡盘侧（chuck）对一个托盘侧（pallet）；系统名、拉钉型号相同；
    托盘的每个拉钉在某个转角（0/90/180/270°）、某个对位下都落在卡盘位置上。缺数据判 unknown。
    placements 里 i 是托盘第一个拉钉落在第几个卡盘上（j 不用，为 0）。"""
    pair, bad = _pair_roles(a, b, "mechanical.zero_point", ("chuck", "pallet"), "零点接口")
    if bad:
        return bad
    chuck, pallet = (p["spec"] for p in pair)
    for key, what in (("system_name", "零点系统"), ("pull_stud_type", "拉钉型号")):
        x, y = _v(chuck, key), _v(pallet, key)
        if x is None or y is None:
            return Connection(UNKNOWN, f"{what}缺数据，判不了")
        if _norm(x) != _norm(y):
            return Connection(FAIL, f"{what}不同：卡盘 {x}，托盘 {y}")
    cp, pp = chuck.get("positions_mm"), pallet.get("positions_mm")
    if not cp or not pp:
        return Connection(UNKNOWN, "卡盘或拉钉位置缺数据，判不了")
    for pts, who in ((cp, "卡盘"), (pp, "拉钉")):
        uniq = {(round(float(x) / TOL_MM), round(float(y) / TOL_MM)) for x, y in pts}
        if len(uniq) != len(pts):
            return Connection(FAIL, f"{who}位置有重复")
    if len(pp) > len(cp):
        return Connection(FAIL, f"托盘有 {len(pp)} 个拉钉，卡盘只有 {len(cp)} 个")
    out = []
    for rot in ROTATIONS:
        rp = [_rot(float(x), float(y), rot) for x, y in pp]
        for i, (cx, cy) in enumerate(cp):
            dx, dy = cx - rp[0][0], cy - rp[0][1]
            if all(any(abs(x + dx - u) <= TOL_MM and abs(y + dy - v) <= TOL_MM for u, v in cp) for x, y in rp):
                out.append(Placement(i, 0, rot))
    if not out:
        return Connection(FAIL, "托盘的拉钉位置对不上卡盘位置（试过 0/90/180/270°）")
    rots = sorted({p.rot_deg for p in out})
    return Connection(PASS, f"能连：{len(out)} 种对位（转角 {'、'.join(f'{r}°' for r in rots)}）", out)


def check_t_slot(a: Mapping, b: Mapping) -> Connection:
    """T 形槽（ADR-0177 第 7 条）：一个带槽的面（slot）对一个用 T 形螺栓装上去的面（bolt）；槽宽相同；
    转角 0/90/180/270° 下各螺栓都落在某条槽的中线上（沿槽方向可任意，但跨度不超过槽长），且用到的槽不超出槽数。
    直角都对不上时判 unknown（斜放没有算）。
    placements 里 i 是第一个螺栓落在第几条槽（从 0 数）。槽形（ISO 299 的 b、c、h）不在这里比。"""
    pair, bad = _pair_roles(a, b, "mechanical.t_slot", ("slot", "bolt"), "T 形槽连接")
    if bad:
        return bad
    slot, bolt = (p["spec"] for p in pair)
    ws, wb = _v(slot, "slot_width_mm"), _v(bolt, "slot_width_mm")
    if ws is None or wb is None:
        return Connection(UNKNOWN, "槽宽缺数据，判不了")
    if abs(ws - wb) > TOL_MM:
        return Connection(FAIL, f"槽宽不同：工作面 {ws:g}，元件 {wb:g}")
    pitch, n, length, pos = _v(slot, "slot_pitch_mm"), _v(slot, "slot_count"), _v(slot, "slot_length_mm"), bolt.get("positions_mm")
    if pitch is None or n is None or length is None or not pos:
        return Connection(UNKNOWN, "槽距、槽数、槽长或螺栓位置缺数据，判不了")
    if not pitch > 0 or not length > 0 or int(n) < 1:
        return Connection(FAIL, f"槽距、槽长要为正、槽数至少 1（槽距 {pitch:g}，槽长 {length:g}，槽数 {n:g}）")
    n = int(n)
    out = []
    too_long = False
    for rot in ROTATIONS:
        pts = [_rot(float(x), float(y), rot) for x, y in pos]
        vs = [p[1] for p in pts]
        ks = [round((v - vs[0]) / pitch) for v in vs]
        if any(abs(v - vs[0] - k * pitch) > TOL_MM for v, k in zip(vs, ks, strict=True)):
            continue
        if max(p[0] for p in pts) - min(p[0] for p in pts) > length + TOL_MM:
            too_long = True
            continue
        lo, hi = min(ks), max(ks)
        for i in range(-lo, n - hi):
            out.append(Placement(i, 0, rot))
    if not out:
        if too_long:
            return Connection(FAIL, f"螺栓沿槽方向的跨度超过槽长 {length:g}")
        # 只试了直角：斜着放可能落在槽上，判不了（不判不通过）
        return Connection(UNKNOWN, f"转 0/90/180/270° 时螺栓位置对不上槽距 {pitch:g}、{n} 条槽；斜放没有算，判不了")
    rots = sorted({p.rot_deg for p in out})
    return Connection(PASS, f"能连：{len(out)} 种放法（转角 {'、'.join(f'{r}°' for r in rots)}，沿槽可移动）", out)

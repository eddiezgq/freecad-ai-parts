"""海德汉 TNC 对话格式（ADR-0106 Q5b）：写好的程序按配置加工（冷却、选择停、换刀前后动作、子程序 LBL、结尾、段号、BEGIN / END PGM），
回读前换回 ISO 写法（交给 sim.parse，与整机仿真刀路逐段比），换刀前后动作检查与换成 ISO（进整机仿真）。

只做铣。对话格式要点：每段有段号（从 0 起步长 1）；`L X+.. Y+.. Z+.. R0 F..` 直线，`FMAX` 快移只管本段，F 一直有效；
`TOOL CALL 号 Z S转速` 换刀（刀长补偿自动生效）；`CYCL DEF 200` 钻孔、`CYCL DEF 201 / 202` 铰孔 / 镗孔（ADR-0289）、`CYCL DEF 204` 背镗（ADR-0293）、`CYCL DEF 207` 刚性攻丝、`CYCL DEF 209` 啄式攻丝（ADR-0295），`M99` 在本段终点调用；
`LBL 号` … `LBL 0` 子程序，`CALL LBL 号` 调用；`M140 MB MAX` 沿刀具轴退到行程尽头。
"""

from __future__ import annotations

import math
import re

TOOL_CALL = re.compile(r"^TOOL CALL (\d+) Z(?: S([\d.]+))?(?: DR([+-]\d+(?:\.\d*)?))?$")
_NUM = r"[+-]?\d+(?:\.\d*)?"
_L = re.compile(rf"^L((?: [XYZABC]{_NUM})*) (R[0LR])(?: (FMAX|F({_NUM})))?((?: M\d+)*)$")
_LAX = re.compile(rf"([XYZABC])({_NUM})")
_Q = re.compile(rf"^Q(\d+)=({_NUM})")


class KlartextError(ValueError):
    pass


def _f(v: float) -> str:
    s = f"{float(v):.6f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def hnum(s: str) -> str:
    """postproc.num 写好的数字加上海德汉要的正号"""
    return s if s.startswith("-") else "+" + s


# ---------------------------------------------------------------- 换刀前后动作
def action_iso(action: str) -> list[str]:
    """配置里的一条换刀前后动作 → ISO 写法（进整机仿真）。只认回读认得的写法，其余拒收"""
    s = " ".join(action.split())
    if s == "M140 MB MAX":
        return ["G91 G28 Z0.0", "G90"]
    if re.fullmatch(r"M\d+", s):
        return [f"M{int(s[1:]):02d}"]
    m = _L.match(s)
    if m and m.group(2) == "R0" and m.group(3) == "FMAX" and m.group(1):
        return [_l_iso(m)]
    raise KlartextError(f"海德汉换刀前后动作 {action!r} 读不懂：只能写 M140 MB MAX、单独的 M 代码、或 L X/Y/Z… R0 FMAX 直线")


def _comp_word(r: str, st: dict, b: str) -> str:
    """半径补偿 R0 / RL / RR → FANUC 的 G41 D / G42 D / G40（磨损模式，ADR-0224）：只在变的那一段写。
    RL / RR 要 TOOL CALL 里有 DR（抵掉名义半径），RL、RR 之间要隔一段 R0（TNC 640 手册 140 页）"""
    cur = st.get("rc", "R0")
    if r == cur:
        return ""
    st["rc"] = r
    if r == "R0":
        return "G40 "
    if cur != "R0":
        raise KlartextError(f"{b!r}：RL、RR 之间要先有一段 R0（手册 140 页）")
    if st.get("dr") is None:
        raise KlartextError(f"{b!r}：半径补偿 {r} 前的 TOOL CALL 没写 DR——磨损模式要用 DR 抵掉名义半径（ADR-0224）")
    return f"{'G41' if r == 'RL' else 'G42'} D{int(st.get('tool') or 0):02d} "


def _l_iso(m, comp: str = "") -> str:
    ax = " ".join(f"{a}{_f(float(v))}" for a, v in _LAX.findall(m.group(1)))
    g = "G00" if m.group(3) == "FMAX" else "G01"
    f = f" F{_f(float(m.group(4)))}" if m.group(4) else ""
    ms = "".join(f" M{int(x):02d}" for x in re.findall(r"M(\d+)", m.group(5) or ""))
    return (f"{g} {comp}{ax}{f}{ms}").replace("  ", " ").strip()


# ---------------------------------------------------------------- 写好以后按配置加工
def finish(head: list[str], body: list[str], cfg: dict, number: int) -> str:
    """head：程序头注释（安全说明，注释“不写”时也保留）；body：程序段（不带段号）"""
    if cfg["comments"] == "none":
        body = [ln for ln in body if not ln.startswith(";")]
    if cfg["coolant"] == "off":
        body = [re.sub(r"\s*\bM[89]\b", "", ln) if not ln.startswith(";") else ln for ln in body]
        body = [ln for ln in body if ln.strip()]
    elif cfg["coolant"] == "mist":
        body = [re.sub(r"\bM8\b", "M7", ln) if not ln.startswith(";") else ln for ln in body]
    tc = cfg["tool_change"]
    out, k = [], 0
    for ln in body:
        if TOOL_CALL.match(ln):
            if k > 0 and tc["optional_stop"]:
                out.append("M1")
            out += [" ".join(a.split()) for a in tc["before"]] + [ln] + [" ".join(a.split()) for a in tc["after"]]
            k += 1
        else:
            out.append(ln)
    body = out
    end = "M2" if cfg["program"]["end"] == "M02" else "M30"
    body = [end if ln == "M30" else ln for ln in body]
    if cfg["subprograms"]:
        body = _labels(body, end)
    lines = [f"BEGIN PGM {int(number)} MM", *head, *body, f"END PGM {int(number)} MM"]
    out, n = [], 0
    for ln in lines:
        if ln.startswith(" "):                 # 循环参数续行（上一段末尾 ~）不编段号
            out.append(ln)
        else:
            out.append(f"{n} {ln}")
            n += 1
    return "\n".join(out) + "\n"


def _labels(body, end):
    """每道工序（从换刀前的注释、换刀前动作起，到下一道之前）一个 LBL，主程序按顺序 CALL LBL；标签放在程序结束之后"""
    starts = []
    for i, ln in enumerate(body):
        if TOOL_CALL.match(ln):
            j = i
            while j > 0 and body[j - 1].startswith(";"):
                j -= 1
            starts.append(j)
    if not starts:
        return body
    end_i = max(i for i, ln in enumerate(body) if ln == end)
    tail = end_i - 1 if body[end_i - 1] == "M140 MB MAX" else end_i      # 程序结束前的退刀留在主程序
    main = body[:starts[0]]
    subs = []
    for k, (s, e) in enumerate(zip(starts, starts[1:] + [tail], strict=True), 1):
        main.append(f"CALL LBL {k}")
        subs += [f"LBL {k}", *body[s:e], "LBL 0"]
    return main + body[tail:end_i + 1] + subs + body[end_i + 1:]


# ---------------------------------------------------------------- 回读：换回 ISO
def _blocks(text: str) -> list[tuple[int, str]]:
    """去掉段号、注释，续行（~）并成一段 → [(原程序行号, 程序段)]"""
    out, cur, at = [], None, 0
    for i, raw in enumerate(text.splitlines(), 1):
        s = raw.strip()
        if not s:
            continue
        if cur is not None:                      # 续行：Q 参数，分号后是说明
            cur += " " + s.split(";")[0].strip().rstrip("~").strip()
            if not s.rstrip().endswith("~"):
                out.append((at, cur))
                cur = None
            continue
        s = re.sub(r"^\d+\s+", "", s)
        if s.startswith(";"):
            continue
        if s.endswith("~"):
            cur, at = s.rstrip("~").strip(), i
            continue
        out.append((i, s.split(";")[0].strip()))
    if cur is not None:
        out.append((at, cur))
    return out


def to_iso(text: str, *, tags: bool = False, probes: dict | None = None) -> str:
    """对话格式 → FANUC 写法（回读用）。子程序展开；钻孔、攻丝循环按 G98 G81 / G83 / G84 写（与 sim.parse 的展开规则相同）。
    tags：每行末尾记原程序行号 (#L行号)。probes：测头 {刀号: 测针球直径}，TCH PROBE 换成雷尼绍宏要用（ADR-0245）"""
    blocks = _blocks(text)
    main, labels, cur = [], {}, None
    for ib in blocks:
        b = ib[1]
        if b.startswith(("BEGIN PGM", "END PGM")):
            continue
        m = re.fullmatch(r"LBL (\d+)", b)
        if m:
            k = int(m.group(1))
            if k == 0:
                cur = None
            else:
                cur = k
                labels[k] = []
            continue
        (labels[cur] if cur is not None else main).append(ib)
    flat = []

    def put(bs, depth=0):
        if depth > 8:
            raise KlartextError("子程序调用层数太多")
        for ib in bs:
            m = re.fullmatch(r"CALL LBL (\d+)", ib[1])
            if m:
                if int(m.group(1)) not in labels:
                    raise KlartextError(f"LBL {m.group(1)} 找不到")
                put(labels[int(m.group(1))], depth + 1)
            else:
                flat.append(ib)
    put(main)
    out = ["%", "O0001", "G54"]                  # 海德汉用当前预设点（PRESET）当工件零点，相当于 G54（书 28 章④）
    st = {"z": None, "rpm": 0.0, "cyc": None, "datum": [0.0, 0.0, 0.0]}
    mark, prev = len(out), 0
    for ln, b in flat:
        if tags:                                 # 上一段换出来的行记上它的原行号
            out[mark:] = [f"{x} (#L{prev})" for x in out[mark:]]
            mark, prev = len(out), ln

        if b in ("M30", "M2"):
            out.append("M30")
            break
        tm = TOOL_CALL.match(b)
        if tm:
            if st.get("rc", "R0") != "R0":
                raise KlartextError(f"{b!r}：半径补偿没取消（R0）就换刀")
            st["tool"] = int(tm.group(1))
            st["dr"] = float(tm.group(3)) if tm.group(3) else None
            out.append(f"T{int(tm.group(1))} M06")
            out.append(f"G43 H{int(tm.group(1))}")  # 海德汉 TOOL CALL 自动带上这把刀的长度补偿（书 28 章④：回读还原长度补偿号）
            if tm.group(2):
                st["rpm"] = float(tm.group(2))
                out.append(f"S{_f(float(tm.group(2)))}")
            continue
        m7 = re.fullmatch(rf"CYCL DEF 7\.([0-3])(?: DATUM SHIFT| ([XYZ])({_NUM}))", b)
        if m7:                                       # 零点平移（倾斜面的平面原点）
            if m7.group(2):
                st["datum"]["XYZ".index(m7.group(2))] = float(m7.group(3))
            continue
        mp = re.fullmatch(rf"PLANE SPATIAL SPA({_NUM}) SPB({_NUM}) SPC({_NUM})(?: TURN)?(?: MB MAX)?(?: FMAX)?(?: SEQ[+-])?", b)
        if mp:                                       # PLANE SPATIAL → G68.2（同一个旋转换成 Z-X-Z 欧拉角）+ G53.1
            from analysis.cam import plane_read, tilt

            ang = [float(x) for x in mp.groups()]
            R = tilt.from_spatial(*ang)
            try:                                     # 另一套按手册定义的读法核对约定（书 17 章④、29 章②）
                plane_read.check_same(plane_read.spatial_frame(*ang), R, b)
            except plane_read.PlaneReadError as exc:
                raise KlartextError(str(exc)) from exc
            i, j, k = tilt.euler_zxz(R)
            d = st["datum"]
            out += [f"G68.2 X{_f(d[0])} Y{_f(d[1])} Z{_f(d[2])} I{_f(i)} J{_f(j)} K{_f(k)}", "G53.1"]
            continue
        if b in ("PLANE RESET STAY", "PLANE RESET TURN", "PLANE RESET"):
            out.append("G69")
            continue
        m247 = re.fullmatch(rf"CYCL DEF 247 DATUM SETTING Q339=({_NUM})", b)
        if m247:                                     # 预设点表第 n 行（多工位，ADR-0206）→ 第 n 个工件坐标 G54–G59
            n = float(m247.group(1))
            if n != int(n) or not 1 <= n <= 6:
                raise KlartextError(f"CYCL DEF 247 预设点号 {m247.group(1)}：回读只认 1–6（对应 G54–G59）")
            out.append(f"G{53 + int(n)}")
            continue
        if b.startswith("TCH PROBE"):                # 测头循环（ADR-0245）→ 同样的雷尼绍宏行（只认问渠写的参数）
            from analysis.cam import probe as _PR

            q = {k: float(v) for k, v in (_Q.match(w).groups() for w in b.split() if _Q.match(w))}
            d = (probes or {}).get(st.get("tool"))
            if d is None:
                raise KlartextError(f"{b.split(' Q')[0]}：T{st.get('tool')} 的测针球径不知道，回读不了")
            try:
                out.append(_PR.kl_to_iso(b[len("TCH PROBE "):].split(" Q")[0], q, float(d) / 2, _f))
            except _PR.ProbeError as exc:
                raise KlartextError(str(exc)) from exc
            continue
        if b.startswith("CYCL DEF"):
            q = {int(k): float(v) for k, v in (_Q.match(w).groups() for w in b.split() if _Q.match(w))}
            num = int(b.split()[2])
            if num not in (200, 201, 202, 203, 204, 207, 209):
                raise KlartextError(f"CYCL DEF {num} 回读不认")
            st["cyc"] = (num, q)
            continue
        if b == "M140 MB MAX":
            out += ["G91 G28 Z0.0", "G90"]
            continue
        if b in ("FUNCTION TCPM F TCP AXIS POS PATHCTRL AXIS", "M128"):   # 刀尖跟随（ADR-0106 C3a）→ G43.4
            out.append(f"G43.4 H{st.get('tool', 0):02d}")
            continue
        if b in ("FUNCTION RESET TCPM", "M129"):
            out.append("G49")
            continue
        if re.fullmatch(r"M\d+", b):
            out.append(f"M{int(b[1:]):02d}")
            continue
        mcc = re.fullmatch(rf"CC X({_NUM}) Y({_NUM})", b)
        if mcc:                                      # 圆心（ADR-0180）：只记下，下一段 C 用
            st["cc"] = (float(mcc.group(1)), float(mcc.group(2)))
            continue
        mc = re.fullmatch(rf"C X({_NUM}) Y({_NUM}) DR([+-]) (R[0LR])(?: F({_NUM}))?", b)
        if mc:                                       # 圆弧 → G02 / G03 X Y I J（I J 相对当前写出来的位置，与 FANUC 同义）
            if st.get("cc") is None or st.get("x") is None or st.get("y") is None:
                raise KlartextError(f"圆弧 {b!r} 前没有 CC 或起点")
            x, y = float(mc.group(1)), float(mc.group(2))
            if _comp_word(mc.group(4), st, b):     # 圆弧上不开关补偿（FANUC 也不许，ADR-0223）
                raise KlartextError(f"{b!r}：半径补偿不在圆弧上开、关")
            w = ["G02" if mc.group(3) == "-" else "G03", f"X{_f(x)}", f"Y{_f(y)}",
                 f"I{_f(st['cc'][0] - st['x'])}", f"J{_f(st['cc'][1] - st['y'])}"]
            if mc.group(5):
                w.append(f"F{_f(float(mc.group(5)))}")
            out.append(" ".join(w))
            st["x"], st["y"] = x, y
            continue
        m = _L.match(b)
        if not m:
            raise KlartextError(f"程序段 {b!r} 回读不认")
        ms = [int(x) for x in re.findall(r"M(\d+)", m.group(5) or "")]
        comp = _comp_word(m.group(2), st, b)
        call = 99 in ms
        if call:
            m2 = _L.match(b.replace(" M99", ""))
            if comp:
                raise KlartextError(f"{b!r}：调循环（M99）的段不能开关半径补偿")
            out.append(_l_iso(m2))
            if not m2.group(1) and not m2.group(5):
                out.pop()
            out += _cycle(st)
        else:
            out.append(_l_iso(m, comp))
        for a, v in _LAX.findall(m.group(1)):
            if a in "XYZ":
                st[a.lower()] = float(v)
    if tags:
        out[mark:] = [f"{x} (#L{prev})" for x in out[mark:]]
    out.append("%")
    return "\n".join(x for x in out if x) + "\n"


def _cycle(st) -> list[str]:
    if not st["cyc"]:
        raise KlartextError("M99 前没有 CYCL DEF")
    num, q = st["cyc"]
    if num == 204:                                 # 背镗（ADR-0293）：只认问渠写的（Q253 = 99999 快移预定位、Q214 1–4、Q336 0–360）→ G98 G87
        try:
            zb = q[203] - q[250]
            z, r, back = zb + q[249] - q[252], zb - q[252] - q[200], q[203] + q[204]
            d, f, e, dw = int(q[214]), q[254], q[251], float(q.get(255, 0.0))
        except KeyError as exc:
            raise KlartextError(f"CYCL DEF 204 缺参数 Q{exc.args[0]}") from exc
        if q.get(253) != 99999 or d not in range(1, 5) or not 0 <= q.get(336, -1) < 360 or q[249] <= 0:
            raise KlartextError("CYCL DEF 204 回读只认问渠写的参数（Q253 = 99999 快移、Q214 1–4、Q336 0–360、Q249 往上为正）")
        if st["z"] is None or abs(back - st["z"]) > 5e-4:
            raise KlartextError("CYCL DEF 204 回读：调用前刀要在第二安全高度（FANUC G87 只能 G98 回初始平面）")
        w = ["G98", "G87", f"Z{_f(z)}", f"R{_f(r)}", f"Q{_f(e)}", *([f"P{round(dw * 1000)}"] if dw > 0 else []), f"F{_f(f)}"]
        st["z"] = back
        return [" ".join(w), "G80"]
    try:
        top, r, z = q[203], q[203] + q[200], q[203] + q[201]
        back = q[203] + max(q[200], q[204])
    except KeyError as exc:
        raise KlartextError(f"CYCL DEF {num} 缺参数 Q{exc.args[0]}") from exc
    del top
    init = st["z"]
    g98 = init is not None and abs(back - init) < 5e-4      # 退回到循环开始的高度：同 G98；否则 G99 退到 R 再快移
    if num == 200:
        depth = -q[201]
        peck = q[202]
        dw = float(q.get(211, 0.0))
        if dw > 0 and peck < depth - 1e-9:
            raise KlartextError("CYCL DEF 200 啄钻带孔底暂停 Q211：FANUC 没有对应写法，回读不认")
        w = ["G98" if g98 else "G99", ("G82" if dw > 0 else "G81") if peck >= depth - 1e-9 else "G83", f"Z{_f(z)}", f"R{_f(r)}"]
        if peck < depth - 1e-9:
            w.append(f"Q{_f(peck)}")
        if dw > 0:
            w.append(f"P{round(dw * 1000)}")
        w.append(f"F{_f(q[206])}")
        out = [" ".join(w), "G80"]
    elif num == 203:                               # 断屑（ADR-0289）：只认问渠写的（不递减、孔底不暂停、回退 0.5、不到孔底不整退）→ G73
        depth, peck = -q[201], q[202]
        if (q.get(212, 0) or q.get(211, 0) or q.get(210, 0) or abs(q.get(256, 0) - 0.5) > 5e-4 or q.get(208) != 99999
                or q.get(213, 0) < math.ceil(depth / peck - 1e-9) or q.get(395, 0)):
            raise KlartextError("CYCL DEF 203 回读只认问渠写的参数（不递减、不暂停、Q256 = 0.5、Q213 不少于啄钻次数）：FANUC 只有 G73 对应")
        out = [" ".join(["G98" if g98 else "G99", "G73", f"Z{_f(z)}", f"R{_f(r)}", f"Q{_f(peck)}", f"F{_f(q[206])}"]), "G80"]
    elif num in (201, 202):                        # 铰孔 / 镗孔（ADR-0289）：只认问渠写的退刀进给（201 = 进给、202 = 99999 快移）
        dw = float(q.get(211, 0.0))
        f, fr = q[206], q.get(208, 0.0)
        if num == 201:
            if abs(fr - f) > 5e-4 and fr != 0:
                raise KlartextError("CYCL DEF 201 退刀进给 Q208 和进给 Q206 不一样：FANUC 没有对应写法，回读不认")
            g = ["G89", f"P{round(dw * 1000)}"] if dw > 0 else ["G85"]
            w = ["G98" if g98 else "G99", g[0], f"Z{_f(z)}", f"R{_f(r)}", *g[1:], f"F{_f(f)}"]
        else:
            d = int(q.get(214, 0))
            if dw > 0 or fr != 99999 or d not in range(5) or not 0 <= q.get(336, -1) < 360:
                raise KlartextError("CYCL DEF 202 回读只认问渠写的参数（孔底不暂停、Q208 = 99999 快退、Q214 0–4、Q336 0–360）")
            if d:
                w = ["G98" if g98 else "G99", "G76", f"Z{_f(z)}", f"R{_f(r)}", f"Q{_f(q[357])}", f"F{_f(f)}"]
            else:
                w = ["G98" if g98 else "G99", "G86", f"Z{_f(z)}", f"R{_f(r)}", f"F{_f(f)}"]
        out = [" ".join(w), "G80"]
    else:
        if st["rpm"] <= 0:
            raise KlartextError(f"CYCL DEF {num} 没有主轴转速")
        g = "G74" if q[239] < 0 else "G84"          # Q239 负 = 左旋（ADR-0294）
        qw = []
        if num == 209:                              # 啄式攻丝（ADR-0295）：只认问渠写的（Q256 = 0 退出孔、Q336 = 0、Q403 = 1）→ G84 Q
            # 断屑式（ADR-0306）：Q256 > 0 时每次只退 Q256 × 螺距，回读同样换成 G84 Q（仿真按每次退回 R 算，偏保守），退刀要小于每刀攻进
            q256 = q.get(256, -1)
            if (q256 < 0 or q256 * abs(q.get(239, 0)) >= q.get(257, 0) - 1e-9 or q.get(336, -1) != 0 or q.get(403, -1) != 1
                    or q.get(257, 0) <= 0):
                raise KlartextError("CYCL DEF 209 回读只认问渠写的参数（Q257 > 0、Q256 = 0 每次退出孔或 Q256 × 螺距小于 Q257 断屑、"
                                    "Q336 = 0、Q403 = 1）")
            qw = [f"Q{_f(q[257])}"]
        out = [f"M29 S{_f(st['rpm'])}", " ".join([f"{'G98' if g98 else 'G99'} {g} Z{_f(z)} R{_f(r)}", *qw, f"F{_f(abs(q[239]) * st['rpm'])}"]), "G80"]
    if not g98:
        out.append(f"G00 Z{_f(back)}")
    st["z"] = back
    return out

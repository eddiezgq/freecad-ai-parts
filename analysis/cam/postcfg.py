"""可配置后处理（ADR-0106 Q5a、ADR-0109 cam-post/1）：读配置、按家族补缺省，写好程序后按配置加工（顺序号、换刀前后动作、选择停、冷却、
程序号与结尾、子程序），回读前按同一套规则还原（子程序展开、顺序号去掉不影响）。

配置只是开关。安全底线（没仿真不出、回读一致才出、程序头的“首件空运行”“未经实机验证”）在 postproc.render 里，配置改不了：
注释选“不写”时，程序头的安全说明照样写。
"""

from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = ROOT / "schema" / "cam-post.schema.json"
BUILTIN = Path(__file__).resolve().parent / "posts"
ISO = ("fanuc", "gsk", "hnc")          # ISO 代码家族：括号注释、O 程序号（华中用 %号）、M98 / M99 子程序

# 各家族的缺省（等于 ADR-0104 C1 的写法；配置里不写的项用这些）
DEFAULTS = {
    "fanuc": {"program": {"number_digits": 4, "percent": True, "end": "M30"}, "sequence": {"enabled": False, "start": 10, "step": 10},
              "decimals": {"coord": 3, "feed": None}, "comments": "ascii", "tool_change": {"before": [], "after": [], "optional_stop": False},
              "coolant": "flood", "cycles": {"drill": False, "turn": True}, "subprograms": False,
              "arcs": {"enabled": True, "fit_tol_mm": 0.002}},
    "siemens": {"program": {"number_digits": 4, "percent": False, "end": "M30"}, "sequence": {"enabled": False, "start": 10, "step": 10},
                "decimals": {"coord": 3, "feed": None}, "comments": "utf8", "tool_change": {"before": [], "after": [], "optional_stop": False},
                "coolant": "flood", "cycles": {"drill": False, "turn": True}, "subprograms": False,     # 车削出 CYCLE95（ADR-0190）
                "arcs": {"enabled": True, "fit_tol_mm": 0.002}},
}
DEFAULTS["heidenhain"] = {"program": {"number_digits": 8, "percent": False, "end": "M30"}, "sequence": {"enabled": False, "start": 0, "step": 1},
                          "decimals": {"coord": 3, "feed": None}, "comments": "ascii",
                          "tool_change": {"before": [], "after": [], "optional_stop": False},
                          "coolant": "flood", "cycles": {"drill": False, "turn": False}, "subprograms": False,
                          "arcs": {"enabled": True, "fit_tol_mm": 0.002}}
DEFAULTS["gsk"] = DEFAULTS["fanuc"]
# 发格（ADR-0126）：按 FANUC 写好再换成发格写法；固定循环、子程序、冷却 M 代码不写（发格另有一套或由机床厂定）
DEFAULTS["fagor"] = {**DEFAULTS["fanuc"], "program": {"number_digits": 4, "percent": False, "end": "M30"}, "coolant": "off",
                     "cycles": {"drill": False, "turn": False}, "arcs": {"enabled": False, "fit_tol_mm": 0.002}}
# NUM（ADR-0127）：按 FANUC 写好再换成 NUM 写法；固定循环、子程序不写（NUM 另有一套）；冷却 M08 / M09 照写；程序结束 M02
DEFAULTS["num"] = {**DEFAULTS["fanuc"], "program": {"number_digits": 4, "percent": False, "end": "M02"},
                   "cycles": {"drill": False, "turn": False}, "arcs": {"enabled": False, "fit_tol_mm": 0.002}}
DEFAULTS["hnc"] = DEFAULTS["fanuc"]
# 大隈 OSP 加工中心（ADR-0214）：按 FANUC 写好再换成大隈写法；钻孔循环、子程序不写；不写 %
DEFAULTS["okuma"] = {**DEFAULTS["fanuc"], "program": {"number_digits": 4, "percent": False, "end": "M30"},
                     "cycles": {"drill": False, "turn": False}}


class PostConfigError(ValueError):
    pass


@lru_cache(maxsize=1)
def _validator():
    from jsonschema import Draft202012Validator

    return Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8")))


def check(cfg: dict, where: str = "") -> dict:
    errs = sorted(_validator().iter_errors(cfg), key=lambda e: list(e.absolute_path))
    if errs:
        raise PostConfigError(f"{where + '：' if where else ''}后处理配置不符合 cam-post/1：" +
                              "；".join(f"{'/'.join(map(str, e.absolute_path)) or '（顶层）'}：{e.message}" for e in errs[:5]))
    fam = cfg["family"]
    dl = cfg.get("dialect") or {}
    if fam == "okuma":                         # ADR-0214 第 4 条、ADR-0216 第 4 条：加工中心（OSP-P200M）、车床（OSP-P200L）两本手册，不混
        w = where + "：" if where else ""
        if cfg["kinds"] not in (["mill"], ["lathe"]):
            raise PostConfigError(f"{w}大隈加工中心（OSP-P200M）、车床（OSP-P200L）是两本手册、两套写法（ADR-0214、ADR-0216），kinds 只能单写 mill 或 lathe")
        if cfg["kinds"] == ["lathe"] and (cfg.get("cycles") or {}).get("turn"):
            raise PostConfigError(f"{w}大隈车床的 G71 / G76 是螺纹复合循环 / 自动倒圆，LAP 复合循环还没按手册做，请关掉 cycles.turn（ADR-0216）")
        if dl:
            raise PostConfigError(f"{w}大隈的写法已按编程手册固定（ADR-0214），不收 dialect")
        if (cfg.get("cycles") or {}).get("drill") or cfg.get("subprograms"):
            raise PostConfigError(f"{w}大隈的钻孔固定循环、子程序还没按手册做，请关掉 cycles.drill、subprograms（ADR-0214）")
        if cfg.get("twin") or cfg.get("channels") or cfg.get("millturn"):
            raise PostConfigError(f"{w}大隈的双主轴、多通道、车铣还没做（ADR-0214）")
    if fam in ("fagor", "num") and (cfg.get("arcs") or {}).get("enabled"):     # ADR-0180：这两家的圆弧写法还没做
        raise PostConfigError(f"{where + '：' if where else ''}{'发格' if fam == 'fagor' else 'NUM'} 的圆弧写法还没做（ADR-0180），请关掉 arcs")
    if fam == "fagor":                         # ADR-0126 第 4 条
        w = where + "：" if where else ""
        if dl:
            raise PostConfigError(f"{w}发格的写法已按官方编程手册固定（ADR-0126），不收 dialect")
        if (cfg.get("cycles") or {}).get("turn") or (cfg.get("cycles") or {}).get("drill"):
            raise PostConfigError(f"{w}发格的 G70 / G71 是英制 / 公制，固定循环的参数另有一套，请关掉 cycles（ADR-0126）")
        if cfg.get("coolant", "off") != "off":
            raise PostConfigError(f"{w}发格手册的 M 代码表里没有冷却，冷却的 M 代码由机床厂定：coolant 写 off，按机床说明书写进换刀后动作（ADR-0126）")
        if (cfg.get("millturn") or {}).get("b_tool_comp") or cfg.get("twin") or cfg.get("channels"):
            raise PostConfigError(f"{w}发格的 B 轴车铣、双主轴、多通道还没做（ADR-0131；端面、圆柱面车铣可以）")
    if fam == "num":                           # ADR-0127 第 4 条
        w = where + "：" if where else ""
        if dl:
            raise PostConfigError(f"{w}NUM 的写法已按官方编程手册固定（ADR-0127），不收 dialect")
        if (cfg.get("cycles") or {}).get("turn") or (cfg.get("cycles") or {}).get("drill"):
            raise PostConfigError(f"{w}NUM 的 G70 / G71 是英制 / 公制，固定循环的参数另有一套（ER、EH……），请关掉 cycles（ADR-0127）")
        if (cfg.get("millturn") or {}).get("b_tool_comp") or cfg.get("twin") or cfg.get("channels"):
            raise PostConfigError(f"{w}NUM 的 B 轴车铣、双主轴、多通道还没做（ADR-0128；端面、圆柱面车铣可以）")
    if dl and fam not in ISO and not (fam == "siemens" and set(dl) <= {"inverse_time", "sources"}):   # 西门子只收反比时间进给（ADR-0188）
        raise PostConfigError(f"{where + '：' if where else ''}写法差别（dialect）只用于 ISO 家族（fanuc / gsk / hnc，ADR-0124）")
    if dl.get("turn_cycles") == "one_block":
        raise PostConfigError(f"{where + '：' if where else ''}复合循环的单段写法还没按官方手册做，请写 two_block 或 none（ADR-0124）")
    for key, v in dl.items():
        if key in ("sources", "turn_cycles", "codes", "inverse_time", "g_rename"):
            continue
        allowed = set(_TAP_PH) if key == "tap" else set(_PH)       # 攻丝模板的占位符另一套（ADR-0143）
        for t in (v if isinstance(v, list) else [v]):
            bad = set(re.findall(r"\{([a-z]+)\}", t)) - allowed
            if bad:
                raise PostConfigError(f"{where + '：' if where else ''}dialect.{key} 里有不认识的占位符 {', '.join(sorted(bad))}")
    if dl.get("g_rename"):                     # 整码改名（ADR-0213）：回读要能一一换回
        keys = {_code_norm(k) for k in dl["g_rename"]}
        vals = [_code_norm(v) for v in dl["g_rename"].values()]
        if len(set(vals)) != len(vals) or keys & set(vals) or len(keys) != len(dl["g_rename"]):
            raise PostConfigError(f"{where + '：' if where else ''}dialect.g_rename 要一一对应：一个号只换成一个号、换成的号不能又是要换的号（ADR-0213）")
    if dl.get("rtcp") and ("{h}" not in dl["rtcp"][0] or "{" in dl["rtcp"][1]):
        raise PostConfigError(f"{where + '：' if where else ''}dialect.rtcp 开的那行要带刀具长度补偿号 {{h}}，关的那行不带占位符（ADR-0154）")
    if dl:
        have = {x["item"] for x in dl["sources"]}
        miss = [k for k in dl if k != "sources" and k not in have]
        if miss:
            raise PostConfigError(f"{where + '：' if where else ''}dialect 的 {'、'.join(miss)} 没写出处（sources，ADR-0124）")
    if fam == "heidenhain":
        from analysis.cam import klartext

        if "lathe" in cfg["kinds"]:
            raise PostConfigError(f"{where}：海德汉后处理只有铣（ADR-0106 Q5b）")
        if (cfg.get("sequence") or {}).get("enabled"):
            raise PostConfigError(f"{where}：海德汉对话格式每段都有段号（从 0 起步长 1），请关掉 sequence")
        if (cfg.get("program") or {}).get("percent"):
            raise PostConfigError(f"{where}：海德汉程序用 BEGIN PGM / END PGM，不写 %，请关掉 program.percent")
        if (cfg.get("cycles") or {}).get("turn"):
            raise PostConfigError(f"{where}：海德汉后处理只有铣，请关掉 cycles.turn")
        tc = cfg.get("tool_change") or {}
        for a in (tc.get("before") or []) + (tc.get("after") or []):
            try:
                klartext.action_iso(a)
            except klartext.KlartextError as exc:
                raise PostConfigError(f"{where}：{exc}") from exc
    if fam == "siemens":
        tc = cfg.get("tool_change") or {}
        for a in (tc.get("before") or []) + (tc.get("after") or []):
            sie_action_iso(a, where)           # 只收回读认得的写法（ADR-0106 F2）
    if cfg.get("coolant") == "through":
        raise PostConfigError(f"{where}：内冷的 M 代码各厂不同，请把它写进 tool_change 的换刀后动作，coolant 写 flood 或 off")
    if fam == "gsk" and "mill" in cfg["kinds"]:
        raise PostConfigError(f"{where}：广数后处理只有车床")
    if fam != "siemens":                          # ADR-0111：括号只给西门子的 SETMS(2)、SPOS[1]=0 用；FANUC 系里圆括号是注释
        for sec in ("millturn", "twin"):
            for k, lines in (cfg.get(sec) or {}).items():
                if any(ch in ln for ln in lines for ch in "()[],"):
                    raise PostConfigError(f"{where}：FANUC 写法的车铣程序行（{sec}.{k}）不该带括号或逗号（ADR-0111）")
        chc = cfg.get("channels") or {}
        if any(ch in ln for ln in [chc.get("wait", ""), *(x for h in chc.get("heads") or [] for x in h)] for ch in "()[],"):
            raise PostConfigError(f"{where}：FANUC 写法的多通道程序行（channels）不该带括号或逗号（ADR-0111、ADR-0123）")
    return cfg


def user_dir(env=None) -> Path:
    env = os.environ if env is None else env
    return Path(env["FAP_POSTS"]) if env.get("FAP_POSTS") else Path.home() / ".freecad-ai-parts" / "posts"


def load(path) -> dict:
    p = Path(path)
    try:
        cfg = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PostConfigError(f"{p}：读不了后处理配置：{exc}") from exc
    return check(cfg, str(p))


def configs(env=None) -> dict:
    """{id: 配置}：内置在前，用户的同 id 覆盖内置。用户配置不合格的不列出（problems() 里写明哪个文件、哪一项）"""
    out = {}
    for p in sorted(BUILTIN.glob("*.json")):
        c = load(p)
        out[c["id"]] = {**c, "_builtin": True}
    for p, c, _err in _user(env):
        if c is not None:
            out[c["id"]] = {**c, "_builtin": False, "_path": str(p)}
    return out


def _user(env=None):
    d = user_dir(env)
    out = []
    for p in sorted(d.glob("*.json")) if d.is_dir() else []:
        try:
            out.append((p, load(p), ""))
        except PostConfigError as exc:
            out.append((p, None, str(exc)))
    return out


def problems(env=None) -> list[str]:
    """用户后处理配置里不合格的（没列进可选后处理的原因）"""
    return [e for _p, c, e in _user(env) if c is None]


# ---------------------------------------------------------------- 后处理配置窗口（ADR-0150）
def copy_post(post_id: str, new_id: str, name: str, env=None) -> dict:
    """复制一份配置做成自己的：改 id、名称；实机验证与核对记录是原配置的，去掉；写法差别、车铣、双主轴、多通道照抄（带出处）"""
    import copy as _copy

    allc = configs(env)
    if post_id not in allc:
        raise PostConfigError(f"没有后处理配置 {post_id}")
    c = {k: v for k, v in _copy.deepcopy(allc[post_id]).items() if not k.startswith("_") and k not in ("verified", "checks")}
    c.update({"id": new_id, "name": name, "source": f"由 {post_id} 复制，待按机床说明书核对"})
    return c


def save_post(cfg: dict, env=None) -> Path:
    """核对后存到用户后处理文件夹（不合格不存，写明哪一项）；编号不能与内置配置相同（窗口里不许盖掉内置的）"""
    c = {k: v for k, v in cfg.items() if not k.startswith("_")}
    check(c, c.get("id", ""))
    if c["id"] in {load(p)["id"] for p in BUILTIN.glob("*.json")}:
        raise PostConfigError(f"编号 {c['id']} 是内置配置的，换一个编号（例如加上车间或机床名）")
    d = user_dir(env)
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{c['id']}.json"
    p.write_text(json.dumps(c, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return p


def delete_post(post_id: str, env=None) -> Path:
    """删掉自己的配置文件（内置的删不了）"""
    for p, c, _e in _user(env):
        if c is not None and c["id"] == post_id:
            p.unlink()
            return p
    raise PostConfigError(f"{post_id} 不是你自己的配置，删不了")


_FAM_CN = {"fanuc": "FANUC 系", "siemens": "西门子", "heidenhain": "海德汉", "gsk": "广州数控", "hnc": "华中数控", "fagor": "发格", "num": "NUM",
           "okuma": "大隈"}
_KIND_CN = {"lathe": "车", "mill": "铣"}


def summary(cfg: dict) -> str:
    """窗口上半的说明文字：家族、机床类型、来源、实机验证、核对记录、写法差别（带出处）、车铣 / 双主轴 / 多通道有没有写"""
    out = [f"{cfg['name']}（{cfg['id']}）",
           f"数控系统家族：{_FAM_CN.get(cfg['family'], cfg['family'])}；机床：{'、'.join(_KIND_CN[k] for k in cfg['kinds'])}",
           f"来源：{cfg.get('source') or '（没写）'}"]
    v = cfg.get("verified")
    out.append(f"实机验证：{v['date']} {v['machine']}（{v['by']}）" if v else "实机验证：没有（程序头写“未经实机验证”）")
    for c in cfg.get("checks") or []:
        out.append(f"核对记录 {c['level']}：{c['tool']}，{c['date']}（{c['by']}）")
    dl = cfg.get("dialect") or {}
    if dl:
        src = {x["item"]: f"{x['doc']} {x['section']}" for x in dl.get("sources") or []}
        out.append("写法差别（按手册，改配置文件）：")
        for k, val in dl.items():
            if k == "sources":
                continue
            txt = " / ".join(val) if isinstance(val, list) else (json.dumps(val, ensure_ascii=False) if isinstance(val, dict) else str(val))
            out.append(f"  {k}：{txt[:120]}" + (f"　出处：{src[k][:80]}" if src.get(k) else ""))
    for sec, cn in (("millturn", "车铣程序行"), ("twin", "双主轴交接"), ("channels", "多通道等待")):
        out.append(f"{cn}：{'写了（改配置文件）' if cfg.get(sec) else '没写（这类程序不出）'}")
    return "\n".join(out)


def resolved(cfg: dict) -> dict:
    """配置 + 家族缺省（逐项合并）；dialect.turn_cycles = none 时不用车削复合循环"""
    base = DEFAULTS[cfg["family"]]
    out = {**cfg}
    for k, v in base.items():
        if isinstance(v, dict):
            out[k] = {**v, **(cfg.get(k) or {})}
        else:
            out[k] = cfg.get(k, v)
    if (cfg.get("dialect") or {}).get("turn_cycles") == "none":
        out["cycles"] = {**out["cycles"], "turn": False}
    return out


# ---------------------------------------------------------------- 写法差别（ADR-0124）
_NUM = r"-?\d+(?:\.\d*)?"
_PH = {"h": r"\d+", "n": r"\d+", "nn": r"\d{2}", "o": r"\d+", "oo": r"\d{2}", "s": r"\d+", "r": _NUM, "d": _NUM, "rpm": r"\d+", "number": r"\d+"}
_TAP_PH = {"x": _NUM, "y": _NUM, "z": _NUM, "r": _NUM, "s": r"\d+", "p": r"\d+\.\d*"}   # 攻丝模板（ADR-0143）
_KEY = {"nn": "n", "oo": "o"}                # 两位写法与一位写法是同一个数


def _fill(t: str, v: dict) -> str:
    def one(m):
        k = m.group(1)
        if k in ("nn", "oo"):
            return f"{int(v[_KEY[k]]):02d}"
        if k in ("n", "o", "s", "rpm", "number"):
            return str(int(v[k]))
        return str(v[k])
    return re.sub(r"\{([a-z]+)\}", one, t)


def _tpl_re(t: str) -> re.Pattern:
    """模板 → 正则；同一个数出现两次（如 T{nn}{oo}{oo}）要相同"""
    seen, out, pos = set(), "", 0
    for m in re.finditer(r"\{([a-z]+)\}", t):
        out += re.escape(t[pos:m.start()])
        k = _KEY.get(m.group(1), m.group(1))
        out += f"(?P={k})" if k in seen else f"(?P<{k}>{_PH[m.group(1)]})"
        seen.add(k)
        pos = m.end()
    return re.compile("^" + out + re.escape(t[pos:]) + "$")


def _rules(dl: dict, lathe: bool) -> list:
    """FANUC 写法（问渠CAM 的基本写法）↔ 这家的写法：[(FANUC 正则, FANUC 模板, 这家的模板行)]"""
    from analysis.cam.post import num

    r = []
    if lathe and dl.get("tool_call_lathe"):
        r.append((re.compile(r"^T(?P<n>\d{2})(?P<o>\d{2})$"), "T{nn}{oo}", [dl["tool_call_lathe"]]))
    if not lathe and dl.get("tool_call_mill"):
        r.append((re.compile(r"^T(?P<n>\d+) M06$"), "T{n} M06", list(dl["tool_call_mill"])))
    if lathe and dl.get("spindle_limit"):
        r.append((re.compile(r"^G50 S(?P<s>\d+)$"), "G50 S{s}", [dl["spindle_limit"]]))
    if dl.get("polar"):
        r += [(re.compile(r"^G12\.1$"), "G12.1", [dl["polar"][0]]), (re.compile(r"^G13\.1$"), "G13.1", [dl["polar"][1]])]
    if dl.get("cylindrical"):
        r += [(re.compile(r"^G07\.1 C0$"), "G07.1 C0", [dl["cylindrical"][1]]),
              (re.compile(rf"^G07\.1 C(?P<r>{_NUM})$"), "G07.1 C{r}", [dl["cylindrical"][0]])]
    if dl.get("rtcp") and not lathe:          # 五轴联动刀尖跟随开、关（ADR-0154），例如哈斯 G234 H{h} / G49
        r.append((re.compile(r"^G43\.4 H(?P<h>\d+)$"), "G43.4 H{h}", [dl["rtcp"][0]]))
        if dl["rtcp"][1] != "G49":
            r.append((re.compile(r"^G49$"), "G49", [dl["rtcp"][1]]))
    if "rigid_tap" in dl:                     # 刚性攻丝 G84 前面的行（ADR-0125）；[] = 不写
        r.append((re.compile(r"^M29 S(?P<s>\d+)$"), "M29 S{s}", list(dl["rigid_tap"])))
    del num
    return r


def _code_norm(c: str) -> str:
    a, _, b = c.partition(".")
    return str(int(a)) + (f".{b}" if b else "")


def check_codes(text: str, cfg: dict) -> None:
    """正式程序里的 G、M 代码都要在这家手册的代码表里（dialect.codes，ADR-0125），否则不出"""
    codes = (cfg.get("dialect") or {}).get("codes")
    if not codes:
        return
    body = "\n".join(re.sub(r"\([^)]*\)", "", ln) for ln in text.split("\n"))
    have_g = {_code_norm(x) for x in codes["g"]}
    have_m = {_code_norm(x) for x in codes["m"]}
    own = " ".join(ln for k in ("collet_open", "collet_close") for ln in (cfg.get("swiss") or {}).get(k) or [])
    have_g |= {_code_norm(g) for g in re.findall(r"\bG(\d+(?:\.\d)?)", own)}   # 走心机夹头代码是机床厂的，按配置认（ADR-0257）
    have_m |= {_code_norm(m) for m in re.findall(r"\bM(\d+)", own)}
    bad_g = sorted({_code_norm(g) for g in re.findall(r"\bG(\d+(?:\.\d)?)", body)} - have_g, key=float)
    bad_m = sorted({_code_norm(m) for m in re.findall(r"\bM(\d+)", body)} - have_m, key=float)
    if bad_g or bad_m:
        miss = "、".join([f"G{g}" for g in bad_g] + [f"M{m}" for m in bad_m])
        raise PostConfigError(f"{cfg['name']} 的手册代码表里没有 {miss}（ADR-0125），程序不出")


def _split_n(line: str):
    m = re.match(r"^(N\d+\s+)(.*)$", line)
    return (m.group(1), m.group(2)) if m else ("", line)


_GWORD = re.compile(r"(?<![A-Za-z0-9.])G(\d+(?:\.\d)?)(?![\d.])")


def rename_g(lines: list, table: dict, where: str = "") -> list:
    """整码改名（ADR-0213）：每行括号注释以外的独立 G 字按表换号（{"21": "71"}：G21 → G71，G210、G21.1 不动）；
    换之前程序里不能已经有要换成的号，否则回读分不清，不出"""
    tbl = {_code_norm(k): v for k, v in table.items()}
    targets = {_code_norm(v) for v in table.values()}
    out = []
    for ln in lines:
        parts = re.split(r"(\([^)]*\))", ln)
        for k in range(0, len(parts), 2):          # 偶数段是括号外
            for m in _GWORD.finditer(parts[k]):
                if _code_norm(m.group(1)) in targets:
                    raise PostConfigError(f"{where}程序里已经有 G{m.group(1)}，再把别的代码换成它回读就分不清了（dialect.g_rename，ADR-0213）")
            parts[k] = _GWORD.sub(lambda m: "G" + tbl.get(_code_norm(m.group(1)), m.group(1)), parts[k])
        out.append("".join(parts))
    return out


def apply_dialect(lines: list, cfg: dict, lathe: bool) -> list:
    """写好的 FANUC 写法逐行换成这家的写法（换刀、限速、车铣插补开关）"""
    from analysis.cam.post import num

    dl = cfg.get("dialect") or {}
    rules = _rules(dl, lathe)
    if not rules:
        return lines
    out = []
    for ln in lines:
        pre, body = _split_n(ln.strip())
        for rx, _f, tpl in rules:
            m = rx.match(body)
            if m:
                v = m.groupdict()
                if "r" in v:
                    v["d"] = num(2.0 * float(v["r"]))
                if tpl:                                     # 模板是空的（rigid_tap: []）：这一行不写
                    out += [pre + _fill(tpl[0], v)] + [_fill(t, v) for t in tpl[1:]]
                break
        else:
            out.append(ln)
    return out


def fill_tap(t: str, v: dict) -> str:
    """整段攻丝模板的一行（ADR-0143）：{x} {y} {z} {r} {s} {p} 换成已经按位数写好的数"""
    return re.sub(r"\{([a-z]+)\}", lambda m: v[m.group(1)], t)


def left_tap(tpl: list) -> list:
    """攻丝模板的左旋写法（ADR-0294）：模板里的 G84 换成 G74（刚性左旋攻丝，格式与 G84 相同）"""
    return [re.sub(r"\bG84\b", "G74", t) for t in tpl]


def _tap_re(t: str) -> re.Pattern:
    out, pos, seen = "", 0, set()
    for m in re.finditer(r"\{([a-z]+)\}", t):
        k = m.group(1)
        out += re.escape(t[pos:m.start()]) + (f"(?P={k})" if k in seen else f"(?P<{k}>{_TAP_PH[k]})")
        seen.add(k)
        pos = m.end()
    return re.compile("^" + out + re.escape(t[pos:]) + "$")


def _undo_tap(lines: list, tpl: list, g: str = "G84") -> list:
    """整段攻丝模板换回 FANUC 的三行：M29 S / G98 G84 X Y Z R F（每分 = 螺距 × 转速）/ G80；原程序行号（#L）跟着各行。
    g="G74"：左旋模板（left_tap）换回 G98 G74（ADR-0294）"""
    rxs = [_tap_re(t) for t in tpl]
    out, i = [], 0
    while i < len(lines):
        parts = []
        for k, rx in enumerate(rxs):
            if i + k >= len(lines):
                break
            raw = lines[i + k].strip()
            mt = re.search(r"\s*\(#L\d+\)$", raw)
            pre, body = _split_n(raw[: len(raw) - len(mt.group(0))] if mt else raw)
            m = rx.match(body)
            if not m:
                break
            parts.append((pre, m.groupdict(), mt.group(0) if mt else ""))
        if len(parts) < len(rxs):
            out.append(lines[i])
            i += 1
            continue
        v = {}
        for _p, d, _t in parts:
            v.update(d)
        if not all(k in v for k in ("x", "y", "z", "r", "s", "p")):
            raise PostConfigError("攻丝模板（dialect.tap）要有 {x} {y} {z} {r} {s} {p}（ADR-0143）")
        f = float(v["p"]) * int(v["s"])
        tails = [t for _p, _d, t in parts]
        k84 = next((k for k, t in enumerate(tpl) if re.search(rf"\b{g}\b", t)), 0)
        k80 = next((k for k, t in enumerate(tpl) if re.search(r"\bG80\b", t)), len(tpl) - 1)
        out += [f"{parts[0][0]}M29 S{v['s']}{tails[0]}", f"G98 {g} X{v['x']} Y{v['y']} Z{v['z']} R{v['r']} F{f:g}{tails[k84]}",
                f"G80{tails[k80]}"]
        i += len(rxs)
    return out


def undo_g76_mm(lines: list[str]) -> list[str]:
    out = []
    for ln in lines:
        m1 = re.match(r"^(\s*(?:N\d+\s+)?)G76 P(\d{6}) R0\.0(\s*\(#L\d+\))?\s*$", ln)
        m2 = re.match(rf"^(\s*(?:N\d+\s+)?G76 X{_NUM} Z{_NUM}(?: R{_NUM})?) P({_NUM}) Q({_NUM})( F{_NUM}(?:\s*\(#L\d+\))?)\s*$", ln)
        if m1:
            ln = f"{m1.group(1)}G76 P{m1.group(2)} Q1 R0{m1.group(3) or ''}"
        elif m2:
            ln = f"{m2.group(1)} P{round(float(m2.group(2)) * 1000)} Q{round(float(m2.group(3)) * 1000)}{m2.group(4)}"
        elif re.search(r"\bG76\b", re.sub(r"\([^)]*\)", "", ln)):
            raise PostConfigError(f"马扎克 G76 只认问渠写的两段（ADR-0217）：{ln.strip()}")
        out.append(ln)
    return out


def _merge_haas_peck(lines: list) -> list:
    """哈斯啄式攻丝回读（ADR-0296）：`G99 G84/G74 X Y Z R F` + 只写 Z 的几段 + `G98 Z` 且深度正好是 tap_pecks(R, 孔底, R − 第一刀)
    → FANUC `G98 G84 X Y Z<孔底> R Q F` 一段；不是这种写法的原样留着（按字面仿真）"""
    from analysis.cam.paths import tap_pecks
    from analysis.cam.post import num

    def body(ln):
        return _split_n(re.sub(r"\s*\(#L\d+\)$", "", ln.strip()))[1].strip()

    head = re.compile(r"^G99 (G[78]4) X(\S+) Y(\S+) Z(\S+) R(\S+) F(\S+)$")
    out, i = [], 0
    while i < len(lines):
        m = head.match(body(lines[i]))
        if m:
            zs, j = [float(m.group(4))], i + 1
            while j < len(lines) and re.fullmatch(r"Z-?[\d.]+", body(lines[j])):
                zs.append(float(body(lines[j])[1:]))
                j += 1
            last = re.fullmatch(r"G98 Z(-?[\d.]+)", body(lines[j])) if j < len(lines) else None
            if last:
                zs.append(float(last.group(1)))
                r = float(m.group(5))
                q = r - zs[0]
                want = tap_pecks(r, zs[-1], q)
                if len(zs) >= 2 and q > 0 and len(want) == len(zs) and all(abs(a - b) < 1e-6 for a, b in zip(want, zs, strict=True)):
                    raw = lines[i].strip()
                    mt = re.search(r"\s*\(#L\d+\)$", raw)
                    tail = mt.group(0) if mt else ""
                    pre = _split_n(raw[: len(raw) - len(tail)])[0]
                    out.append(f"{pre}G98 {m.group(1)} X{m.group(2)} Y{m.group(3)} Z{last.group(1)} R{m.group(5)} Q{num(q)} F{m.group(6)}{tail}")
                    i = j + 1
                    continue
        out.append(lines[i])
        i += 1
    return out


def undo_dialect(text: str, cfg: dict, lathe: bool) -> str:
    """回读前：这家的写法换回 FANUC 写法（apply_dialect 的逆）"""
    from analysis.cam.post import num

    dl = cfg.get("dialect") or {}
    if dl.get("g_rename"):                     # 整码改名先换回（ADR-0213；写的时候最后换）
        text = "\n".join(rename_g(text.split("\n"), {v: k for k, v in dl["g_rename"].items()}, "回读："))
    if lathe and dl.get("turn_cycles") == "two_block_g76_mm":     # 马扎克 G76（ADR-0217）换回 FANUC 写法：第一段补 Q1，P、Q 换回微米
        text = "\n".join(undo_g76_mm(text.split("\n")))
    if dl.get("tap") and not lathe:            # 整段攻丝模板（ADR-0143）先换回 FANUC 三行
        text = "\n".join(_undo_tap(text.split("\n"), dl["tap"]))
        text = "\n".join(_undo_tap(text.split("\n"), left_tap(dl["tap"]), g="G74"))     # 左旋（ADR-0294）
    rules = _rules(dl, lathe)
    if not rules:
        return text
    lines = text.split("\n")
    if dl.get("rigid_tap") == []:              # 这家不写 M29：回读时在 G84 前补回 FANUC 的 M29 S（转速取前面最近的 S）
        fixed, s_last = [], None
        for ln in lines:
            body = _split_n(re.sub(r"\s*\(#L\d+\)$", "", ln.strip()))[1]
            mm = re.search(r"\bS(\d+)\b", body)
            if re.search(r"\bG[78]4\b", body) and s_last is not None:          # G74 左旋同理（ADR-0294）
                fixed.append(f"M29 S{s_last}")
            if mm and not re.search(r"\bG[78]4\b", body):
                s_last = mm.group(1)
            fixed.append(ln)
        lines = _merge_haas_peck(fixed)
    out, i = [], 0
    while i < len(lines):
        raw = lines[i].strip()
        mt = re.search(r"\s*\(#L\d+\)$", raw)                  # 回读时记的原程序行号（postproc.tag）
        tail = mt.group(0) if mt else ""
        pre, body = _split_n(raw[: len(raw) - len(tail)])
        hit = False
        for _rx, fan, tpl in rules:
            if not tpl:
                continue
            m = _tpl_re(tpl[0]).match(body)
            if not m or not all(i + k < len(lines) and _tpl_re(t).match(_split_n(re.sub(r"\s*\(#L\d+\)$", "", lines[i + k].strip()))[1])
                                for k, t in enumerate(tpl[1:], 1)):
                continue
            v = m.groupdict()
            if "d" in v and "r" not in v:
                v["r"] = num(float(v["d"]) / 2.0)
            out.append(pre + _fill(fan, v) + tail)
            i += len(tpl)
            hit = True
            break
        if not hit:
            out.append(lines[i])
            i += 1
    return "\n".join(out)


# ---------------------------------------------------------------- 写好以后按配置加工
_TOOL_CHANGE = {"iso_mill": re.compile(r"^T\d+ M0?6$"), "iso_lathe": re.compile(r"^T\d{4}$"),
                "sie_mill": re.compile(r"^T\d+ M6$"), "sie_lathe": re.compile(r"^T\d+ D1$")}


def _is_comment(line: str, family: str) -> bool:
    s = line.strip()
    return (s.startswith(";") if family == "siemens" else (s.startswith("(") and s.endswith(")")))


def finish(text: str, cfg: dict, lathe: bool, number: int) -> str:
    """按配置加工写好的程序（家族的基本写法已经在 postproc 里写好）"""
    fam = cfg["family"]
    lines = text.rstrip("\n").split("\n")
    # 程序头：程序头部分（安全说明）在第一个 G21 / G17 / G18 行之前，注释“不写”时也保留
    head_end = next(i for i, ln in enumerate(lines) if ln.startswith(("G21", "G17", "G18")))
    head, body = lines[:head_end + 1], lines[head_end + 1:]
    if fam in ISO:
        digits = cfg["program"]["number_digits"]
        if len(str(int(number))) > digits:
            raise PostConfigError(f"程序号 {number} 超过 {digits} 位")
        head = [ln for ln in head if ln != "%"]
        o = next(i for i, ln in enumerate(head) if re.match(r"^O\d+", ln))
        rest = head[o][len(re.match(r"^O\d+", head[o]).group(0)):]
        head[o] = (f"%{int(number):0{digits}d}" if fam == "hnc" else f"O{int(number):0{digits}d}") + rest
        body = [ln for ln in body if ln != "%"]
    if cfg["comments"] == "none":
        body = [ln for ln in body if not _is_comment(ln, fam)]
    # 冷却
    if cfg["coolant"] == "off":
        body = [re.sub(r"\s*\bM0?[89]\b", "", ln) for ln in body]
        body = [ln for ln in body if ln.strip()]
    elif cfg["coolant"] == "mist":
        body = [re.sub(r"\bM08\b", "M07", re.sub(r"\bM8\b", "M7", ln)) for ln in body]
    # 换刀前后动作、选择停（仿真用的程序里也加了同样的，见 tool_change_actions）
    key = ("iso_" if fam in ISO else "sie_") + ("lathe" if lathe else "mill")
    body = _actions(body, cfg, key)
    # 结尾
    if cfg["program"]["end"] == "M02":
        body = ["M02" if ln.strip() == "M30" else ln for ln in body]
    # 子程序（ISO 家族）：每道工序（从一次换刀前的注释或换刀起，到下一次之前）一个子程序，主程序按顺序 M98 调用
    if cfg["subprograms"] and fam in ISO:
        body = _subprograms(body, key, number, cfg)
    elif cfg["subprograms"] and fam == "siemens":    # 西门子：同一文件里的程序段，REPEAT 调用（ADR-0191）
        body = _sie_sections(body, key)
    # 写法差别（ADR-0124）
    body = apply_dialect(body, cfg, lathe)
    # 顺序号
    if cfg["sequence"]["enabled"]:
        body = _sequence(body, cfg, fam)
    gr = (cfg.get("dialect") or {}).get("g_rename")
    if gr and fam in ISO:                      # 整码改名（ADR-0213）：程序头、正文一起，最后换
        head, body = rename_g(head, gr, f"{cfg['name']}："), rename_g(body, gr, f"{cfg['name']}：")
    if fam in ISO and cfg["program"]["percent"]:
        head = ["%"] + head
        body = body + ["%"]
    return "\n".join(head + body) + "\n"


def _actions(lines, cfg, key):
    fam = cfg["family"]
    tc = cfg["tool_change"]
    out, k = [], 0
    for ln in lines:
        if _TOOL_CHANGE[key].match(ln.strip()):
            if k > 0 and tc["optional_stop"]:
                out.append("M01" if fam in ISO else "M1")
            out += list(tc["before"]) + [ln] + list(tc["after"])
            k += 1
        else:
            out.append(ln)
    return out


_SIE_NUM = r"[-+]?\d+(?:\.\d*)?"


def sie_action_iso(action: str, where: str = "") -> list[str]:
    """西门子的一条换刀前后动作 → ISO 写法（进整机仿真；ADR-0106 F2）。只收回读认得的三种：
    G0 SUPA Z0（回机床 Z 零点，同程序结尾的写法）、单独的 M 代码、G0 / G1 X Y Z 直线（工件坐标，G1 可带 F）"""
    s = " ".join(action.split())
    if s in ("G0 SUPA Z0", "G0 SUPA Z0 D0"):
        return ["G91 G28 Z0.0", "G90"]
    if re.fullmatch(r"M\d+", s):
        return [f"M{int(s[1:]):02d}"]
    m = re.fullmatch(rf"(G[01])((?: [XYZ]{_SIE_NUM})+)( F{_SIE_NUM})?", s)
    if m and not (m.group(1) == "G0" and m.group(3)):
        return [("G00" if m.group(1) == "G0" else "G01") + m.group(2) + (m.group(3) or "")]
    raise PostConfigError(f"{where + '：' if where else ''}西门子换刀前后动作 {action!r} 读不懂：只能写 G0 SUPA Z0、单独的 M 代码、"
                          "或 G0 / G1 X Y Z 直线（工件坐标，G1 可带 F）")


def tool_change_actions(gcode: str, cfg: dict, lathe: bool) -> str:
    """仿真用的程序（post.post 写的 FANUC 写法）里加上配置的换刀前后动作和选择停：这些动作会动机床（如 G91 G28 Z0），
    要和正式程序一样进整机仿真，回读才对得上（ADR-0106 Q5a）"""
    lines = gcode.rstrip("\n").split("\n")
    if cfg["family"] == "heidenhain":                # 对话格式的动作换成 ISO 再进仿真
        from analysis.cam import klartext

        tc = cfg["tool_change"]
        cfg = {**cfg, "family": "fanuc", "tool_change": {**tc, "before": [x for a in tc["before"] for x in klartext.action_iso(a)],
                                                         "after": [x for a in tc["after"] for x in klartext.action_iso(a)]}}
    elif cfg["family"] == "siemens":                 # 西门子的动作换成 ISO 再进仿真（ADR-0106 F2）
        tc = cfg["tool_change"]
        cfg = {**cfg, "family": "fanuc", "tool_change": {**tc, "before": [x for a in tc["before"] for x in sie_action_iso(a)],
                                                         "after": [x for a in tc["after"] for x in sie_action_iso(a)]}}
    return "\n".join(_actions(lines, cfg, "iso_" + ("lathe" if lathe else "mill"))) + "\n"


def _op_starts(body, key):
    starts = []
    for i, ln in enumerate(body):
        if _TOOL_CHANGE[key].match(ln.strip()):
            j = i
            while j > 0 and not body[j - 1].strip().startswith(("G", "M", "S", "T", "X", "Y", "Z", "N")):
                j -= 1                       # 换刀前的注释、换刀前动作归这道工序
            starts.append(j)
    return starts


def _subprograms(body, key, number, cfg):
    starts = _op_starts(body, key)
    if not starts:
        return body
    end_i = next(i for i in range(len(body) - 1, -1, -1) if body[i].strip() in ("M30", "M02"))
    pre = body[:starts[0]]
    chunks = [body[s:e] for s, e in zip(starts, starts[1:] + [end_i], strict=True)]
    digits = cfg["program"]["number_digits"]
    main, subs = list(pre), []
    top = 10 ** digits - 1
    n0 = int(number)
    # 子程序号：主程序号 × 10 + k；放不下就主程序号 + k；还放不下（如 O9999）不出程序，不写超位数的 M98 P10000（书稿 28 章⑤）
    base = n0 * 10 if n0 * 10 + len(chunks) <= top else n0
    if base + len(chunks) > top:
        raise PostConfigError(f"程序号 {n0} 后面放不下 {len(chunks)} 个子程序号（最多 {digits} 位）：换一个小一点的程序号")
    for k, ch in enumerate(chunks, 1):
        sub_n = base + k
        main.append(f"M98 P{sub_n:0{digits}d}")
        subs += ["", f"O{sub_n:0{digits}d}", *ch, "M99"]
    return main + body[end_i:] + subs


def _sie_sections(body, key):
    """西门子：每道工序一段，放在 M30 之后、标号 OPkA: 与 OPkE: 之间；主程序按顺序 REPEAT OPkA OPkE P=1
    （《Job Planning》08/2018 §2.11 第 3 种写法：两个标号之间的程序段重复，执行完回到 REPEAT 下一行；ADR-0191）"""
    starts = _op_starts(body, key)
    if not starts:
        return body
    end_i = next(i for i in range(len(body) - 1, -1, -1) if body[i].strip() in ("M30", "M02"))
    chunks = [body[s:e] for s, e in zip(starts, starts[1:] + [end_i], strict=True)]
    main, subs = list(body[:starts[0]]), []
    for k, ch in enumerate(chunks, 1):
        main.append(f"REPEAT OP{k}A OP{k}E P=1")
        subs += ["", f"OP{k}A:", *ch, f"OP{k}E:"]
    return main + body[end_i:] + subs


_SIE_LABEL = re.compile(r"^(?:N\d+\s+)?([A-Z_][A-Z0-9_]*):\s*(?:;.*)?$")
_SIE_REPEAT = re.compile(r"^(?:N\d+\s+)?REPEAT\s+(OP\d+A)\s+(OP\d+E)\s+P=(\d+)\s*(?:;.*)?$")


def sie_expand(text: str) -> list:
    """西门子回读前：REPEAT OPkA OPkE P=n 换成两个标号之间的程序段（n 遍），M30 之后的 OP 段去掉。
    返回 [(原程序行号, 行)]，展开出来的行记程序段里那一行的行号（ADR-0191）"""
    lines = list(enumerate(text.split("\n"), 1))
    sec, keep, cur = {}, [], None
    for i, ln in lines:
        m = _SIE_LABEL.match(ln.strip())
        name = m.group(1) if m else None
        if name and re.fullmatch(r"OP\d+A", name):
            if cur is not None:
                raise PostConfigError(f"西门子程序段 {cur}A: 里又出现标号 {name}:")
            cur = name[:-1]
            sec[cur] = []
            continue
        if cur is not None:
            if name == cur + "E":
                cur = None
            elif re.match(r"^(?:N\d+\s+)?REPEATB?\b", ln.strip()):
                raise PostConfigError(f"西门子程序段 {cur}A: 里不能再 REPEAT（手册 §2.11：不能嵌套）")
            else:
                sec[cur].append((i, ln))
            continue
        keep.append((i, ln))
    if cur is not None:
        raise PostConfigError(f"西门子程序段 {cur}A: 没有结束标号 {cur}E:")
    out = []
    for i, ln in keep:
        m = _SIE_REPEAT.match(ln.strip())
        if not m:
            if re.match(r"^(?:N\d+\s+)?REPEATB?\b", ln.strip()):
                raise PostConfigError(f"西门子 REPEAT 只认问渠写的 REPEAT OPkA OPkE P=n：{ln.strip()}")
            out.append((i, ln))
            continue
        a, e, n = m.group(1), m.group(2), int(m.group(3))
        if a[:-1] != e[:-1] or a[:-1] not in sec:
            raise PostConfigError(f"西门子程序段 {a}: … {e}: 找不到")
        out += sec[a[:-1]] * n
    return out


def _sequence(body, cfg, fam):
    """每个程序段前加 N（注释、空行、O / % 行不加）；G71 / G70 的 P、Q 改成新段号"""
    n, step = cfg["sequence"]["start"], cfg["sequence"]["step"]
    remap, out = {}, []
    for ln in body:
        s = ln.strip()
        if not s or _is_comment(s, fam) or re.match(r"^[O%]\d*", s):
            out.append(ln)
            continue
        m = re.match(r"^N(\d+)\s+(.*)$", s)
        if m:
            remap[int(m.group(1))] = n
            s = m.group(2)
        out.append(f"N{n} {s}")
        n += step
    if remap:
        def fix(m):
            return f"P{remap.get(int(m.group(1)), int(m.group(1)))} Q{remap.get(int(m.group(2)), int(m.group(2)))}"
        out = [re.sub(r"P(\d+) Q(\d+)", fix, ln) if re.search(r"\bG7[01]\b", ln) else ln for ln in out]
    return out


# ---------------------------------------------------------------- 回读前还原
def expand(text: str, cfg: dict) -> str:
    """回读前：子程序调用展开成子程序内容（ISO 家族 M98 P / M99），华中的 %号 程序头换成 O 号；顺序号 sim.parse 自己认"""
    fam = cfg["family"]
    lines = text.split("\n")
    if fam == "hnc":
        lines = [("O" + ln[1:]) if re.match(r"^%\d+", ln.strip()) else ln for ln in lines]
    if fam not in ISO or not any(re.search(r"\bM98\b", ln) for ln in lines):
        return "\n".join(lines)
    subs, cur, main = {}, None, []
    for ln in lines:
        s = re.sub(r"^N\d+\s+", "", ln.strip())
        m = re.match(r"^O(\d+)", s)
        if m and main and any(x.strip() in ("M30", "M02") or re.search(r"\bM(30|02)\b", x) for x in main):
            cur = int(m.group(1))
            subs[cur] = []
            continue
        if cur is not None:
            if re.search(r"\bM99\b", s):
                cur = None
            else:
                subs[cur].append(ln)
            continue
        main.append(ln)
    out = []
    for ln in main:
        m = re.search(r"\bM98\s+P(\d+)", ln)
        if m:
            if int(m.group(1)) not in subs:
                raise PostConfigError(f"子程序 O{m.group(1)} 找不到")
            out += subs[int(m.group(1))]
        else:
            out.append(ln)
    return "\n".join(out)

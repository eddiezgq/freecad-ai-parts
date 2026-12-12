"""计算前单独检查模型（对标 Adams Model Verify，wenquest-cad 细则-0.7.6 第九节第 1 项）。

只建模型、看 t = 0 时的约束，不积分：
- 自由度：只看运动副的秩算出的结构自由度、减去驱动后剩下的自由度，Grübler 粗算数作参照；
- 冗余约束：运动副约束按行做带主元的 QR，线性相关的行（与 Adams 一样会被删掉）逐条列出、属于哪个运动副；
- 没用运动副连到机架的零件：只靠力元件或什么都没连，会自由运动；
- 质量、惯量不对的零件：质量 ≤ 0 或惯量不正定；
- 锁死或驱动多余：驱动数多于结构自由度。

结果是一个字典，items 里每条带 level（error / warning / info）、text 和涉及的零件、运动副 id，界面按它列表、点一条选中模型树里的对象。
"""

from __future__ import annotations

import re

import numpy as np

from analysis.mbd.dae import model as M
from analysis.mbd.dae import solve as S

DRIVE_KINDS = S.DRIVE_KINDS


def _row_joint(sysm, r):
    return r.joint or r.label


def check_model(model: dict, base_dir=None) -> dict:
    items = []

    def add(level, text, bodies=(), joints=()):
        items.append({"level": level, "text": text, "bodies": list(bodies), "joints": list(joints)})

    try:
        sysm = M.build(model, base_dir)
    except M.ModelError as exc:
        # 格式检查报的是下标（bodies/1/mass_kg），换成零件、运动副的 id，界面才能点过去选中
        msg, refs = str(exc), {"bodies": [], "joints": []}
        for key, ids in refs.items():
            for k in sorted({int(x) for x in re.findall(key + r"/(\d+)", msg)}):
                lst = model.get(key) or []
                if k < len(lst) and lst[k].get("id"):
                    ids.append(lst[k]["id"])
        if refs["bodies"] or refs["joints"]:
            msg += "（" + "、".join(refs["bodies"] + refs["joints"]) + "）"
        add("error", f"模型建不起来：{msg}", bodies=refs["bodies"], joints=refs["joints"])
        return {"ok": False, "items": items}
    q, t = sysm.q0(), 0.0
    names = [b.name for b in sysm.bodies]

    # 质量、惯量
    for b in sysm.bodies:
        if b.flex is not None:
            continue
        ev = np.linalg.eigvalsh(0.5 * (np.asarray(b.J, float) + np.asarray(b.J, float).T))
        if not b.mass > 0 or ev.min() <= 0:
            add("error", f"零件 {b.name}：质量 {b.mass:g} kg、主惯量最小 {ev.min():.3g} kg·m²——质量要大于 0、惯量要正定"
                         "（检查材料或手填的质量特性）", bodies=[b.name])

    # 自由度、冗余
    st = S.structural(sysm, q, t)
    drives = len(sysm.motions)
    grub = M.grubler(sysm) + drives
    srows = [k for k, r in enumerate(sysm.rows) if r.kind not in DRIVE_KINDS]
    red_joints, n_red = [], 0
    if srows:
        J = sysm.jac(q, t, [sysm.rows[k] for k in srows])
        _keep, drop = S._qr_rows(J)
        n_red = len(drop)
        red_joints = sorted({_row_joint(sysm, sysm.rows[srows[i]]) for i in drop})
    dof, free = st["dof"], st["dof"] - drives
    add("info", f"自由度：只看运动副 {dof}（Grübler 粗算 {grub}，冗余 {n_red} 条），驱动 {drives} 个，剩下 {free}")
    if n_red:
        add("warning", f"冗余约束 {n_red} 条，计算时会删掉（Adams 也这样处理），涉及运动副：{'、'.join(red_joints)}。"
                       "确实要靠零件间隙装配可以不管；不然把其中一个换成约束更少的运动副", joints=red_joints)
    if drives > dof:
        where = st.get("joints") or []
        add("error", f"锁死或驱动多余：结构自由度 {dof}，驱动 {drives} 个", joints=where)
    an = model.get("analysis") or {}
    if an.get("type") == "kinematic" and free > 0 and drives <= dof:
        add("warning", f"运动学分析要求驱动把自由度用完：还剩 {free} 个自由度没有驱动")

    # 没用运动副连到机架的零件
    adj = {k: set() for k in range(-1, sysm.nb)}
    for r in sysm.rows:
        if r.kind in DRIVE_KINDS or r.kind in ("norm", "couple"):
            continue
        if r.i is not None and r.j is not None and r.i != r.j:
            adj.setdefault(r.i, set()).add(r.j)
            adj.setdefault(r.j, set()).add(r.i)
    seen, todo = {-1}, [-1]
    while todo:
        x = todo.pop()
        for y in adj.get(x, ()):
            if y not in seen:
                seen.add(y)
                todo.append(y)
    loose = [names[k] for k in range(sysm.nb) if k not in seen]
    if loose:
        add("warning", f"没用运动副连到机架的零件：{'、'.join(loose)}——会在重力和力元件作用下自由运动；"
                       "不是有意的话给它加运动副", bodies=loose)

    ok = not any(i["level"] == "error" for i in items)
    return {"ok": ok, "dof": dof, "drives": drives, "free_dof": free, "grubler": grub, "redundant": n_red,
            "redundant_joints": red_joints, "loose_bodies": loose, "items": items}

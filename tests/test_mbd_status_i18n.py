"""装配体多体动力学面板状态区：几条消息换行拼起来后，英文界面逐行翻、不夹中文
（2026-11-29 Eddie 本机 0.4.1-beta：“Controller pd 没计计算延迟（…）”——整段对不上表退成逐词替换）。不联网、不调用 LLM。"""

from __future__ import annotations

from analysis.mbd.dae.run import run_model
from assist.i18n import has_cjk, t_block


def test_status_block_with_controller_message_translates_line_by_line():
    J = 0.05
    model = {"format": "mbd-model/1", "name": "table", "gravity_mm_s2": [0, 0, 0],
             "bodies": [{"id": "b", "mass_kg": 2, "cm_mm": [0, 0, 0], "inertia_kg_m2": {"ixx": 0.01, "iyy": 0.01, "izz": J}}],
             "joints": [{"id": "r", "type": "revolute", "body_i": "ground", "body_j": "b", "point_mm": [0, 0, 0], "axis": [0, 0, 1]}],
             "forces": [{"id": "m", "type": "actuator", "joint": "r"}],
             "measures": [{"id": "th", "type": "joint_angle", "joint": "r"}, {"id": "w", "type": "joint_speed", "joint": "r"}],
             "controllers": [{"id": "pd", "type": "pid", "sensor": "th", "rate_sensor": "w", "setpoint": "10", "actuator": "m",
                              "kp": 0.5, "kd": 0.05}],
             "analysis": {"type": "dynamic", "end_time_s": 0.02, "output_steps": 4}}
    _data, msgs = run_model(model)
    assert any("没计计算延迟" in m for m in msgs)
    status = "\n".join(["算完。", *msgs, "可以播放动画、换曲线看。"])       # 与面板 _done 的拼法一致
    en = t_block(status, "en")
    assert not has_cjk(en), en


def test_dash_tail_and_schema_messages_translate():
    """0.7 走查（2026-12-02）：传动比约束、螺旋副的效率提示后半句“——自锁（…）”和“模型不符合 schema：…”在英文界面留着中文"""
    from assist.i18n import t

    for zh in ("传动比约束 w：正驱效率 0.479、反驱效率 -0.0635——自锁（负载倒拖不动）",
               "传动比约束 w：正驱效率 0.649、反驱效率 0.465——不自锁，负载能倒拖",
               "螺旋副 S：导程角 3°、当量摩擦角 5°，正驱效率 0.37、反驱效率 -0.6——自锁（负载推不动丝杠）",
               "模型不符合 schema：couplers/0: 'efficiency' is a dependency of 'efficiency_back'"):
        en = t(zh)
        assert not has_cjk(en), en
    assert t("传动比约束 w：正驱效率 0.479、反驱效率 -0.0635——自锁（负载倒拖不动）").endswith("self-locking (the load cannot back-drive it)")


def test_planetary_status_block_translates_quickly():
    """2026-12-30：行星轮系算完的十来行提示，英文界面翻了 10–20 分钟（界面一直没反应）——整段套单行模板，字段跨行乱配。
    现在逐行翻；修之前这条要跑十分钟以上，修之后几秒。"""
    import time

    from assist import i18n

    lines = [
        "算完。",
        "删掉了 2 条冗余约束（反力里这些方向的分量不唯一，标为不完整）：GS1 传动比、GS2 传动比",
        "这些运动副的反力不唯一（有 2 组自平衡力系可以叠加上去，取决于装配误差和刚度，刚体模型定不了）：RC、RP0、RP1、RP2。要可信的反力，把冗余的连接写成衬套并给刚度、装配公差",
        "反力不唯一的方向（其余方向唯一、可信）：RC：沿 x、y、z 的力，绕 x 的力矩；RP0、RP1、RP2：沿 x、y、z 的力，绕 x、y 的力矩。",
        "转动副轴线都平行：其中平面外 0 组、平面内 2 组（平面内的反力也有不唯一的）。",
        "删掉的约束行（GS1 传动比、GS2 传动比）只是挑独立约束的一种取法，换一种取法这些方向在各运动副之间的分配会变，对构件的总作用不变。",
        "要可信的反力，把冗余的连接写成衬套并给刚度、装配公差",
        "齿轮“GS0”（行星轮系）的啮合力已算进轴承反力：切向力 = 行星轮一侧啮合转矩 ÷ 节圆半径，径向力 = 切向力 × tan 0°，行星轮轴承的力经行星架传到行星架的转动副；几个相同的行星轮按均载平分（刚体模型定不了怎么分，ISO 6336 K_γ = 1）",
        "齿轮“GR0”（行星轮系）的啮合力已算进轴承反力：切向力 = 行星轮一侧啮合转矩 ÷ 节圆半径，径向力 = 切向力 × tan 0°，行星轮轴承的力经行星架传到行星架的转动副；几个相同的行星轮按均载平分（刚体模型定不了怎么分，ISO 6336 K_γ = 1）",
        "齿轮“GS1”（行星轮系）的啮合力已算进轴承反力：切向力 = 行星轮一侧啮合转矩 ÷ 节圆半径，径向力 = 切向力 × tan 0°，行星轮轴承的力经行星架传到行星架的转动副；几个相同的行星轮按均载平分（刚体模型定不了怎么分，ISO 6336 K_γ = 1）",
        "齿轮“GR1”（行星轮系）的啮合力已算进轴承反力：切向力 = 行星轮一侧啮合转矩 ÷ 节圆半径，径向力 = 切向力 × tan 0°，行星轮轴承的力经行星架传到行星架的转动副；几个相同的行星轮按均载平分（刚体模型定不了怎么分，ISO 6336 K_γ = 1）",
        "齿轮“GS2”（行星轮系）的啮合力已算进轴承反力：切向力 = 行星轮一侧啮合转矩 ÷ 节圆半径，径向力 = 切向力 × tan 0°，行星轮轴承的力经行星架传到行星架的转动副；几个相同的行星轮按均载平分（刚体模型定不了怎么分，ISO 6336 K_γ = 1）",
        "齿轮“GR2”（行星轮系）的啮合力已算进轴承反力：切向力 = 行星轮一侧啮合转矩 ÷ 节圆半径，径向力 = 切向力 × tan 0°，行星轮轴承的力经行星架传到行星架的转动副；几个相同的行星轮按均载平分（刚体模型定不了怎么分，ISO 6336 K_γ = 1）",
        "可以播放动画、换曲线看。",
    ]
    status = "\n".join(lines)
    i18n._table()
    i18n._tr.cache_clear()
    t0 = time.perf_counter()
    en = t_block(status, "en")
    took = time.perf_counter() - t0
    assert took < 30, took
    assert en.count("\n") == status.count("\n") and not has_cjk(en), en

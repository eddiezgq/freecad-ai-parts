# 送件总表

共 12 件：示意通过 5，不适合压板夹具 1，夹得住，但会压坏 4，做不成 2。切削载荷是示意值。由 `python -m tools.fixture_m1.intake_index` 生成。

| 零件 | 结果 | 走哪条路 | 用时，秒 |
|---|---|---|---|
| arm_base | 夹得住，但会压坏 | 从头搜 | 85 |
| arm_fore | 夹得住，但会压坏 | 改旧方案 | 14 |
| arm_upper | 夹得住，但会压坏 | 从头搜 | 14 |
| arm_wrist | 做不成 | 从头搜 | 19 |
| flange | 示意通过 | 套模板 | 5 |
| j2_hsg | 示意通过 | 改旧方案 | 1632 |
| joint_shaft | 示意通过 | 套模板 | 2 |
| ls_hs | 做不成 | 从头搜 | 7 |
| pb_40 | 示意通过 | 从头搜 | 1347 |
| sc_arm1 | 示意通过 | 套模板 | 230 |
| upper_arm_plate | 不适合压板夹具 | 从头搜 | 10 |
| upper_shaft | 夹得住，但会压坏 | 套模板 | 20 |

## 先补什么

| 要补的 | 等着它的零件 |
|---|---|
| 按零件定做的侧面挡块，或孔距更密的底板：标准孔距上落不到侧面 | 1 件：ls_hs |

## 模板套得上谁

| 模板 | 套上了 | 套不上，卡在哪 |
|---|---|---|
| 端面加圆柱 | arm_base、arm_upper | 没有这族模板要的面 6 件（flange、j2_hsg、joint_shaft、ls_hs、sc_arm1、upper_arm_plate）；侧面或圆柱面上靠不住 1 件（upper_shaft）；夹不住 1 件（arm_wrist） |
| 横放的轴 | upper_shaft | 没有这族模板要的面 4 件（flange、joint_shaft、sc_arm1、upper_arm_plate） |
| 一面两销 | flange | 底面上没有两个能插销的孔 3 件（joint_shaft、sc_arm1、upper_arm_plate） |
| 一孔一面 | — | 中间没有能插销的孔 2 件（sc_arm1、upper_arm_plate）；找不到下面是实体的压紧点 1 件（joint_shaft） |
| 四点等高支承 | j2_hsg | 找不到下面是实体的压紧点 3 件（ls_hs、sc_arm1、upper_arm_plate）；没有两个互相垂直的外侧面 2 件（arm_wrist、joint_shaft） |
| 压在厚实处 | joint_shaft、sc_arm1 | — |

## 旧方案被套用

| 旧方案 | 试过 | 成了 | 到时间停下 |
|---|---|---|---|
| arm_upper | 1 | 1 | 0 |
| j2_hsg | 1 | 0 | 1 |
| pb_40 | 1 | 1 | 0 |

## 新零件归进的族

- j2_hsg、pb_40
- arm_fore、arm_upper

# 送件总表

共 32 件：示意通过 19，不适合压板夹具 1，夹得住，但会压坏 6，做不成 6。切削载荷是示意值。由 `python -m tools.fixture_m1.intake_index` 生成。

| 零件 | 结果 | 走哪条路 | 用时，秒 |
|---|---|---|---|
| arm_base | 夹得住，但会压坏 | 从头搜 | 85 |
| arm_fore | 夹得住，但会压坏 | 改旧方案 | 14 |
| arm_upper | 夹得住，但会压坏 | 从头搜 | 14 |
| arm_wrist | 做不成 | 从头搜 | 19 |
| edm_adaptnipple | 示意通过 | 套模板 | 9 |
| edm_anc101 | 示意通过 | 套模板 | 12 |
| edm_connector | 示意通过 | 套模板 | 65 |
| edm_countershaft | 示意通过 | 套模板 | 48 |
| edm_cover_deep | 示意通过 | 套模板 | 138 |
| edm_cover_osc | 夹得住，但会压坏 | 从头搜 | 249 |
| edm_eng_block | 示意通过 | 套模板 | 8 |
| edm_fork | 示意通过 | 套模板 | 60 |
| edm_gimbal | 做不成 | 从头搜 | 8 |
| edm_impeller_shaft | 示意通过 | 套模板 | 13 |
| edm_main_block | 做不成 | 从头搜 | 153 |
| edm_nc_holes | 示意通过 | 套模板 | 15 |
| edm_pinion_shaft | 夹得住，但会压坏 | 从头搜 | 316 |
| edm_rear_plate | 示意通过 | 套模板 | 18 |
| edm_s_bracket | 做不成 | 从头搜 | 369 |
| edm_shift_fork | 示意通过 | 套模板 | 88 |
| edm_sliding_stop | 示意通过 | 套模板 | 7 |
| edm_spacer_66 | 做不成 | 从头搜 | 215 |
| edm_spring_encl | 示意通过 | 套模板 | 58 |
| edm_ss_base | 示意通过 | 套模板 | 20 |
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
| 按零件定做的支承或定位板：标准孔距上没有落脚处 | 2 件：edm_s_bracket、edm_spacer_66 |
| 一族新的方案模板：现有的一面两销、3-2-1、V 形块、孔加端面、端面加圆柱都用不上 | 1 件：edm_gimbal |
| 按零件定做的侧面挡块，或孔距更密的底板：标准孔距上落不到侧面 | 1 件：ls_hs |
| 能调高、能锁紧的辅助支承，带额定承载和外形数据 | 1 件：edm_main_block |

## 模板套得上谁

| 模板 | 套上了 | 套不上，卡在哪 |
|---|---|---|
| 端面加圆柱 | arm_base、arm_upper | 没有这族模板要的面 25 件（flange、j2_hsg、joint_shaft、ls_hs、sc_arm1、upper_arm_plate、edm_adaptnipple、edm_anc101、edm_connector、edm_countershaft、edm_cover_osc、edm_eng_block、edm_fork、edm_gimbal、edm_impeller_shaft、edm_main_block、edm_nc_holes、edm_pinion_shaft、edm_rear_plate、edm_s_bracket、edm_shift_fork、edm_sliding_stop、edm_spacer_66、edm_spring_encl、edm_ss_base）；侧面或圆柱面上靠不住 1 件（upper_shaft）；别的原因 1 件（edm_cover_deep）；夹不住 1 件（arm_wrist） |
| 横放的轴 | upper_shaft、edm_countershaft、edm_impeller_shaft | 没有这族模板要的面 20 件（flange、joint_shaft、sc_arm1、upper_arm_plate、edm_anc101、edm_connector、edm_cover_deep、edm_cover_osc、edm_eng_block、edm_fork、edm_gimbal、edm_main_block、edm_nc_holes、edm_rear_plate、edm_s_bracket、edm_shift_fork、edm_sliding_stop、edm_spacer_66、edm_spring_encl、edm_ss_base）；侧面或圆柱面上靠不住 1 件（edm_adaptnipple）；夹不住 1 件（edm_pinion_shaft） |
| 一面两销 | flange、edm_adaptnipple、edm_anc101、edm_eng_block、edm_nc_holes、edm_rear_plate | 底面上没有两个能插销的孔 12 件（joint_shaft、sc_arm1、upper_arm_plate、edm_cover_osc、edm_fork、edm_gimbal、edm_main_block、edm_pinion_shaft、edm_s_bracket、edm_shift_fork、edm_sliding_stop、edm_spring_encl）；找不到下面是实体的压紧点 3 件（edm_connector、edm_spacer_66、edm_ss_base）；压板伸不进来或围不住重心 1 件（edm_cover_deep） |
| 一孔一面 | — | 中间没有能插销的孔 12 件（sc_arm1、upper_arm_plate、edm_cover_deep、edm_cover_osc、edm_fork、edm_main_block、edm_s_bracket、edm_shift_fork、edm_sliding_stop、edm_spacer_66、edm_spring_encl、edm_ss_base）；找不到下面是实体的压紧点 4 件（joint_shaft、edm_connector、edm_gimbal、edm_pinion_shaft） |
| 四点等高支承 | j2_hsg | 没有两个互相垂直的外侧面 11 件（arm_wrist、joint_shaft、edm_connector、edm_cover_deep、edm_cover_osc、edm_gimbal、edm_main_block、edm_pinion_shaft、edm_s_bracket、edm_shift_fork、edm_spring_encl）；找不到下面是实体的压紧点 5 件（ls_hs、sc_arm1、upper_arm_plate、edm_spacer_66、edm_ss_base）；没有这族模板要的面 2 件（edm_fork、edm_sliding_stop） |
| 压在厚实处 | joint_shaft、sc_arm1、edm_connector、edm_cover_deep、edm_fork、edm_shift_fork、edm_sliding_stop、edm_spring_encl、edm_ss_base | 夹不住 3 件（edm_cover_osc、edm_s_bracket、edm_spacer_66）；底面上没有两个能插销的孔 3 件（edm_gimbal、edm_main_block、edm_pinion_shaft） |

## 旧方案被套用

| 旧方案 | 试过 | 成了 | 到时间停下 |
|---|---|---|---|
| arm_upper | 1 | 1 | 0 |
| j2_hsg | 1 | 0 | 1 |
| pb_40 | 1 | 1 | 0 |
| wqls_u | 1 | 0 | 0 |

## 新零件归进的族

- j2_hsg、pb_40
- arm_fore、arm_upper

# 送件总表

共 52 件：示意通过 28，不适合压板夹具 1，夹得住，但会压坏 11，做不成 12。切削载荷是示意值。由 `python -m tools.fixture_m1.intake_index` 生成。

| 零件 | 结果 | 走哪条路 | 用时，秒 |
|---|---|---|---|
| arm_base | 夹得住，但会压坏 | 从头搜 | 85 |
| arm_fore | 夹得住，但会压坏 | 改旧方案 | 14 |
| arm_upper | 夹得住，但会压坏 | 从头搜 | 14 |
| arm_wrist | 做不成 | 从头搜 | 19 |
| edm_adaptnipple | 示意通过 | 套模板 | 8 |
| edm_anc101 | 示意通过 | 套模板 | 9 |
| edm_bottom_test | 示意通过 | 套模板 | 59 |
| edm_connector | 示意通过 | 套模板 | 50 |
| edm_countershaft | 夹得住，但会压坏 | 从头搜 | 212 |
| edm_cover_deep | 示意通过 | 套模板 | 122 |
| edm_cover_osc | 夹得住，但会压坏 | 从头搜 | 215 |
| edm_cs_gear | 夹得住，但会压坏 | 从头搜 | 373 |
| edm_eng_block | 示意通过 | 套模板 | 7 |
| edm_fork | 示意通过 | 套模板 | 47 |
| edm_fork_rod | 示意通过 | 套模板 | 25 |
| edm_gimbal | 做不成 | 从头搜 | 7 |
| edm_handle_a | 做不成 | 从头搜 | 13 |
| edm_htj | 做不成 | 从头搜 | 32 |
| edm_impeller_shaft | 夹得住，但会压坏 | 从头搜 | 10 |
| edm_low_gear | 做不成 | 从头搜 | 245 |
| edm_lower_carriage | 做不成 | 从头搜 | 141 |
| edm_main_block | 做不成 | 从头搜 | 133 |
| edm_motor_flange | 夹得住，但会压坏 | 从头搜 | 328 |
| edm_nc_holes | 示意通过 | 套模板 | 12 |
| edm_nc_start | 示意通过 | 套模板 | 366 |
| edm_pinion_shaft | 夹得住，但会压坏 | 从头搜 | 192 |
| edm_rear_plate | 示意通过 | 套模板 | 14 |
| edm_rev_shaft | 示意通过 | 套模板 | 12 |
| edm_rod_end | 夹得住，但会压坏 | 从头搜 | 140 |
| edm_rod_fork | 做不成 | 从头搜 | 61 |
| edm_s_bracket | 做不成 | 从头搜 | 286 |
| edm_scan_base | 示意通过 | 套模板 | 4 |
| edm_screw_81 | 示意通过 | 套模板 | 107 |
| edm_seeker_housing | 示意通过 | 套模板 | 22 |
| edm_shift_fork | 示意通过 | 套模板 | 78 |
| edm_sliding_stop | 示意通过 | 套模板 | 7 |
| edm_spacer_66 | 示意通过 | 套模板 | 63 |
| edm_speedo | 示意通过 | 从头搜 | 142 |
| edm_spring_cover | 示意通过 | 套模板 | 80 |
| edm_spring_encl | 示意通过 | 套模板 | 50 |
| edm_spring_seat | 做不成 | 从头搜 | 10 |
| edm_ss_base | 示意通过 | 套模板 | 16 |
| edm_tee | 示意通过 | 套模板 | 14 |
| edm_torp | 做不成 | 从头搜 | 317 |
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
| 按零件定做的支承或定位板：标准孔距上没有落脚处 | 3 件：edm_handle_a、edm_htj、edm_s_bracket |
| 一族新的方案模板：现有的一面两销、3-2-1、V 形块、孔加端面、端面加圆柱都用不上 | 2 件：edm_gimbal、edm_spring_seat |
| 按零件定做的侧面挡块，或孔距更密的底板：标准孔距上落不到侧面 | 2 件：edm_lower_carriage、ls_hs |
| 带出处的夹紧力、允许载荷或尺寸 | 1 件：edm_rod_fork |
| 能调高、能锁紧的辅助支承，带额定承载和外形数据 | 1 件：edm_main_block |
| 能顶到这个高度的侧面支承 | 1 件：edm_lower_carriage |

## 模板套得上谁

| 模板 | 套上了 | 套不上，卡在哪 |
|---|---|---|
| 端面加圆柱 | arm_base、arm_upper | 没有这族模板要的面 44 件（flange、j2_hsg、joint_shaft、ls_hs、sc_arm1、upper_arm_plate、edm_adaptnipple、edm_anc101、edm_bottom_test、edm_connector、edm_countershaft、edm_cover_osc、edm_cs_gear、edm_eng_block、edm_fork、edm_fork_rod、edm_gimbal、edm_handle_a、edm_htj、edm_impeller_shaft、edm_low_gear、edm_lower_carriage、edm_main_block、edm_motor_flange、edm_nc_holes、edm_pinion_shaft、edm_rear_plate、edm_rev_shaft、edm_rod_end、edm_rod_fork、edm_s_bracket、edm_scan_base、edm_screw_81、edm_seeker_housing、edm_shift_fork、edm_sliding_stop、edm_spacer_66、edm_speedo、edm_spring_cover、edm_spring_encl、edm_spring_seat、edm_ss_base、edm_tee、edm_torp）；别的原因 2 件（edm_cover_deep、edm_nc_start）；侧面或圆柱面上靠不住 1 件（upper_shaft）；夹不住 1 件（arm_wrist） |
| 横放的轴 | upper_shaft | 没有这族模板要的面 34 件（flange、joint_shaft、sc_arm1、upper_arm_plate、edm_anc101、edm_bottom_test、edm_connector、edm_cover_deep、edm_cover_osc、edm_cs_gear、edm_eng_block、edm_fork、edm_gimbal、edm_handle_a、edm_htj、edm_low_gear、edm_lower_carriage、edm_main_block、edm_motor_flange、edm_nc_holes、edm_nc_start、edm_rear_plate、edm_s_bracket、edm_scan_base、edm_seeker_housing、edm_shift_fork、edm_sliding_stop、edm_spacer_66、edm_speedo、edm_spring_cover、edm_spring_encl、edm_spring_seat、edm_ss_base、edm_torp）；会压出印子 7 件（edm_countershaft、edm_fork_rod、edm_impeller_shaft、edm_pinion_shaft、edm_rev_shaft、edm_rod_end、edm_screw_81）；侧面或圆柱面上靠不住 1 件（edm_adaptnipple）；别的原因 1 件（edm_tee）；夹不住 1 件（edm_rod_fork） |
| 半圆座托轴 | edm_fork_rod、edm_rev_shaft、edm_screw_81 | 没有这族模板要的面 30 件（edm_anc101、edm_bottom_test、edm_connector、edm_cover_deep、edm_cover_osc、edm_cs_gear、edm_eng_block、edm_fork、edm_gimbal、edm_handle_a、edm_htj、edm_low_gear、edm_lower_carriage、edm_main_block、edm_motor_flange、edm_nc_holes、edm_nc_start、edm_rear_plate、edm_s_bracket、edm_scan_base、edm_seeker_housing、edm_shift_fork、edm_sliding_stop、edm_spacer_66、edm_speedo、edm_spring_cover、edm_spring_encl、edm_spring_seat、edm_ss_base、edm_torp）；夹不住 5 件（edm_countershaft、edm_impeller_shaft、edm_pinion_shaft、edm_rod_end、edm_rod_fork）；别的原因 2 件（edm_adaptnipple、edm_tee） |
| 一面两销 | flange、edm_adaptnipple、edm_anc101、edm_eng_block、edm_nc_holes、edm_rear_plate、edm_scan_base | 底面上没有两个能插销的孔 28 件（joint_shaft、sc_arm1、upper_arm_plate、edm_bottom_test、edm_countershaft、edm_cover_osc、edm_cs_gear、edm_fork、edm_gimbal、edm_handle_a、edm_htj、edm_impeller_shaft、edm_low_gear、edm_lower_carriage、edm_main_block、edm_motor_flange、edm_nc_start、edm_pinion_shaft、edm_rod_end、edm_rod_fork、edm_s_bracket、edm_seeker_housing、edm_shift_fork、edm_sliding_stop、edm_speedo、edm_spring_cover、edm_spring_encl、edm_spring_seat）；找不到下面是实体的压紧点 5 件（edm_connector、edm_spacer_66、edm_ss_base、edm_tee、edm_torp）；压板伸不进来或围不住重心 1 件（edm_cover_deep） |
| 一孔一面 | — | 中间没有能插销的孔 28 件（sc_arm1、upper_arm_plate、edm_bottom_test、edm_cover_deep、edm_cover_osc、edm_cs_gear、edm_fork、edm_handle_a、edm_htj、edm_impeller_shaft、edm_low_gear、edm_lower_carriage、edm_main_block、edm_motor_flange、edm_nc_start、edm_rod_end、edm_rod_fork、edm_s_bracket、edm_seeker_housing、edm_shift_fork、edm_sliding_stop、edm_spacer_66、edm_speedo、edm_spring_cover、edm_spring_encl、edm_spring_seat、edm_ss_base、edm_tee）；找不到下面是实体的压紧点 5 件（joint_shaft、edm_connector、edm_gimbal、edm_pinion_shaft、edm_torp）；压板没地方放 1 件（edm_countershaft） |
| 四点等高支承 | j2_hsg、edm_bottom_test、edm_seeker_housing | 没有两个互相垂直的外侧面 21 件（arm_wrist、joint_shaft、edm_connector、edm_cover_deep、edm_cover_osc、edm_cs_gear、edm_gimbal、edm_htj、edm_low_gear、edm_main_block、edm_motor_flange、edm_pinion_shaft、edm_rod_end、edm_s_bracket、edm_shift_fork、edm_speedo、edm_spring_cover、edm_spring_encl、edm_spring_seat、edm_tee、edm_torp）；找不到下面是实体的压紧点 7 件（ls_hs、sc_arm1、upper_arm_plate、edm_lower_carriage、edm_nc_start、edm_spacer_66、edm_ss_base）；没有这族模板要的面 6 件（edm_countershaft、edm_fork、edm_handle_a、edm_impeller_shaft、edm_rod_fork、edm_sliding_stop） |
| 压在厚实处 | joint_shaft、sc_arm1、edm_connector、edm_cover_deep、edm_fork、edm_nc_start、edm_shift_fork、edm_sliding_stop、edm_spring_cover、edm_spring_encl、edm_ss_base、edm_tee | 底面上没有两个能插销的孔 12 件（edm_cs_gear、edm_gimbal、edm_handle_a、edm_htj、edm_impeller_shaft、edm_low_gear、edm_main_block、edm_pinion_shaft、edm_rod_end、edm_rod_fork、edm_speedo、edm_spring_seat）；夹不住 5 件（edm_cover_osc、edm_lower_carriage、edm_motor_flange、edm_s_bracket、edm_spacer_66）；压板没地方放 1 件（edm_torp）；没有这族模板要的面 1 件（edm_countershaft） |
| 平口钳 | edm_spacer_66 | 没有能用平口钳夹的一对侧面 18 件（edm_countershaft、edm_cover_osc、edm_cs_gear、edm_gimbal、edm_handle_a、edm_htj、edm_impeller_shaft、edm_low_gear、edm_lower_carriage、edm_main_block、edm_motor_flange、edm_pinion_shaft、edm_rod_end、edm_rod_fork、edm_s_bracket、edm_speedo、edm_spring_seat、edm_torp） |

## 旧方案被套用

| 旧方案 | 试过 | 成了 | 到时间停下 |
|---|---|---|---|
| arm_upper | 1 | 1 | 0 |
| edm_speedo | 2 | 0 | 0 |
| j2_hsg | 1 | 0 | 1 |
| pb_40 | 1 | 1 | 0 |
| wqls_u | 1 | 0 | 0 |

## 新零件归进的族

- j2_hsg、pb_40
- arm_fore、arm_upper

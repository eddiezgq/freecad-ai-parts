# ADR-0226：与 Project Chrono 交叉对比（只在 CI 里装）

- 状态：已接受（Eddie 2026-12-10 20:49“好”；wenquest-cad docs/细则-0.7.6.md 第十三节 8，对标 Adams 6.4）
- 日期：2026-12-11

## 背景

对标表 6.4 要“另一个工业级开源求解器算同一模型”。12-03 已用 MuJoCo 比过机械臂；Chrono（BSD-3，多体动力学的主流开源求解器，
做车辆、机器人、颗粒）还没有。Chrono 的 Python 包只在 conda-forge（`pychrono`，Chrono 10.x）上发布；
**PyPI 上同名的 `pychrono` 是一个无关的计时工具包**，不能用 pip 装（写进测试：导入后检查有没有 `ChSystemNSC`）。

## 决策

1. 只在 CI 里用：新工作流 `chrono-cross.yml`，手动触发和每周一次（不在 push、PR 上跑，守“重任务不在 push/PR 重复”的规矩）；
   用 micromamba 从 conda-forge 装 `pychrono`、`numpy`、`scipy`、`jsonschema`，再 pip 装 `mujoco`（模板机械臂要读 MJCF）。
   **不进安装包，不进 `pyproject.toml` 的依赖**；本地没有 Chrono 时测试跳过。
2. `analysis/mbd/benchmarks/chrono_cross.py`：把 mbd-model/1 的刚体模型（构件、转动 / 移动 / 固定 / 球副、重力）原样搭进 Chrono，
   显式 RK4、步长 1e-4 s，逐帧比各构件质心。Chrono 10 的 HHT、Newmark、梯形法实测只有一阶收敛，不用。
3. 三道题（`tests/test_mbd_chrono_cross.py`）：
   - 空间双摆（两个转动副不平行）1 s：质心轨迹最大差 < 1 µm；
   - 6 关节机械臂（含两个移动副手指，取 MJCF 模板）重力下落 0.3 s：< 1 µm；
   - 赫兹落球（接触）：Chrono SMC 的 Hertz 模型，按 k = (4/3)·E*·√R 换算材料（ν = 0、两边 E 相同），恢复系数 1；
     比最大接触力、最大压入量，差 < 2 %（两家接触算法不同）。Chrono 的 Bullet 碰撞不给球对方块的曲率，
     要把缺省等效曲率半径设成球半径，否则接触刚度大 √10 倍。

## 影响

- 新工作流一个、基准模块一个、测试一个；求解器、schema 不变。
- 原计划的 WidowX 250 不在仓库里（模板包运行时下载），用测试里同结构的 6 关节 MJCF 机械臂代替。

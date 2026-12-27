# 问渠有限元验证手册

验证手册逐题列出标准题的参考值和本软件的计算值，做法见 ADR-0096 第 4 步。

- 题目清单：`assist/fea_verification_cases.json`。每题对应一个标准题测试，现有 106 题（12-23 F13 加 VM-70～79，12-24 F14 加 VM-80～87，12-25 F15 加 VM-88～97、F16 加 VM-98～104，12-26 F17 加 VM-105、106），分 8 类：线性静力、多实体与接触、弹塑性与大变形、线性屈曲、模态、动力学、壳与梁、可信度核查。
- 数字的来路：标准题测试除了断言，还用 `tests/verification.record` 记下计算值、参考值和容差（设了 `FAP_VERIFICATION_OUT` 才记）。手册里的数字都是这样记下来的，不另算、不手填。
- 生成：`python -m assist.fea_verification --out <目录>`。命令会跑全部标准题，生成中英两版 Word 和 PDF，外加 `verification.json`。有题没通过或没运行时，手册照样生成，但结论里会写明，命令以非 0 退出。
- 发版：每次发版都从干净的提交重新生成。手册页眉和“运行环境”表写明生成时的代码版本（git 提交号）、求解器版本和网格程序版本。
- 漏题检查：测试 `tests/test_fea_verification.py` 核对清单与测试一一对应。新写的标准题只要记了对照数却没进清单，测试就不通过。

## 当前版本

第 1 版（2026-11-17）：用提交 `03020cc` 生成，CalculiX 2.21、Gmsh 4.13.1。42 题全部通过，64 项对照全部在容差内。文件：`问渠有限元验证手册.pdf`、`WenQuest-FEA-Verification-Manual.pdf`、`verification.json`。

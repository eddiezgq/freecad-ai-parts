# 有限元回归题（ADR-0212 F9-9）

用户对结果提出疑问或报错时，`python -m assist.fea question`（或 MCP 工具 `fea_question`）把算例、原话和当时的结果指纹
写成草稿，放在结果旁的 `fea-regression/pending/`——**草稿不进这里，也不进测试**。

工程师核对后用 `python -m assist.fea regress-confirm 草稿 --by 姓名 --public [--expect corrected --value 键=值 --verdict 分析步=结论]`
确认，才复制成这里的 `<编号>/case.json` 与 STEP 文件，由 `tests/test_fea_regression.py` 每次重算比对。

规矩与 `tests/golden/` 相同：这里的回归题只能由人增删改，不得为了让测试通过改预期。
`--public` 表示确认零件可以公开（本仓库是公开的，企业数据不进仓库）。
状态 `open`：报的错还没修，测试按已知未修跑；修好后测试报“意外通过”，由人改成 `closed`。

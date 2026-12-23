#!/usr/bin/env bash
# CI 跑哪些作业（ADR-0067）：按触发方式与改动的目录决定，结果写到 $GITHUB_OUTPUT。
#   light   单元测试、FreeCAD 测试（有任何改动就跑，只改说明文档的 PR 除外；规则要求数据库测试在 CI 里跑）
#   docs    只改说明文档的 PR（ADR-0199 补充）：改动的全是 docs/ 下和仓库根目录的 .md → 别的都不跑，只跑 lint 作业。
#           别的目录里的 .md 不算：examples/、tests/、factory/ 里有些 .md 是程序生成的，测试要逐字比对
#   factory 数字工厂测试
#   deploy  本地版启动、企业版安装、录帮助视频（较重）
#   windows Windows 安装包与验收（按 2 倍计费）
#   gui     Windows + FreeCAD 1.1（Qt 6）里真的打开界面（问渠 CAD 同一代；按 2 倍计费，只在界面代码有改动时跑）
# 手动触发、PR 带 full-ci 标签：全部跑。ci.yml 的 main 推送：都不跑（PR 上已跑过，只跑 lint 作业，ADR-0199）。每晚定时：main 自上次成功的定时运行以来有新提交才全部跑，否则都不跑。
# 环境变量：WF（工作流文件名）、BASE（PR 的 base 提交或 push 前的提交）、LABELS（PR 标签，逗号分隔）、GH_TOKEN
set -euo pipefail
out() { echo "light=$1"; echo "factory=$2"; echo "deploy=$3"; echo "windows=$4"; echo "gui=${5:-$4}"; echo "docs=${6:-false}"; }
emit() { out "$@" | tee -a "$GITHUB_OUTPUT"; }

case "$GITHUB_EVENT_NAME" in
  workflow_dispatch) emit true true true true true; exit 0 ;;
  schedule)
    last=$(gh api "repos/$GITHUB_REPOSITORY/actions/workflows/$WF/runs?event=schedule&status=success&per_page=1" \
           --jq '.workflow_runs[0].head_sha // ""' 2>/dev/null || echo "")
    if [ "$last" = "$GITHUB_SHA" ]; then echo "自上次成功的定时运行以来 main 没有新提交，跳过"; emit false false false false false
    else emit true true true true true; fi
    exit 0 ;;
  push)
    if [ "${WF:-}" = "ci.yml" ]; then
      echo "合并到 main 的推送：PR 上已跑过完整测试，这里只跑轻量检查，完整测试留给每晚（ADR-0199）"
      emit false false false false false; exit 0
    fi ;;
esac

case ",${LABELS:-}," in *,full-ci,*) echo "PR 带 full-ci 标签：全部跑"; emit true true true true true; exit 0 ;; esac
if [ -z "${BASE:-}" ] || [ "$BASE" = "0000000000000000000000000000000000000000" ] || ! git cat-file -e "$BASE^{commit}" 2>/dev/null; then
  echo "找不到对比的提交，全部跑"; emit true true true true true; exit 0
fi
files=$(git diff --name-only "$BASE" "$GITHUB_SHA")
echo "改动的文件："; echo "$files" | head -50 || true    # 改动超过 50 个文件时 head 先关管道，echo 收到 SIGPIPE，pipefail 下整步失败（#1289 录制文件多踩到）
# 只改说明文档？中文文件名要关掉转义才认得出；改名按“删旧 + 加新”算，代码改名成文档不会混过去
if [ "$GITHUB_EVENT_NAME" = "pull_request" ] && [ -n "$files" ]; then
  other=$(git -c core.quotepath=off diff --name-only --no-renames "$BASE" "$GITHUB_SHA" | grep -vE '^(docs/.+|[^/]+)\.md$' || true)
  if [ -z "$other" ]; then
    echo "只改了说明文档：只跑代码检查、决策记录查重和读文档的测试（ADR-0199 补充）"
    emit false false false false false true; exit 0
  fi
fi
has() { echo "$files" | grep -qE "$1" && echo true || echo false; }
factory=$(has '^(factory/|analysis/|kb/|schema/|licensing/|\.github/workflows/ci\.yml|\.github/scripts/)')
deploy=$(has '^(factory/|licensing/|\.github/workflows/ci\.yml|\.github/scripts/)')
windows=$(has '^(installer/|freecad_addon/(install|bundle)\.py|pyproject\.toml|\.github/workflows/windows\.yml|\.github/scripts/)')
gui=$(has '^(freecad_addon/|assist/i18n/|tests/gui/|pyproject\.toml|\.github/workflows/windows\.yml|\.github/scripts/)')
emit true "$factory" "$deploy" "$windows" "$gui"

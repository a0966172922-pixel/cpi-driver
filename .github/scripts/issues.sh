#!/usr/bin/env bash
# 排程結束後開、留言、關閉 Issue（.github/workflows/update.yml 的 issues 工作呼叫）。
#
# 用法：
#   issues.sh failure   這次執行失敗：開 Issue；已有同標題、開著的 Issue 就留言
#   issues.sh success   這次執行成功：把開著的失敗 Issue 留言「已恢復」並關閉；有補值通知就開 Issue（或留言）
#
# 環境變數（都由 workflow 傳入；內容已經過 build_data.py 處理，不含 API key）：
#   GH_TOKEN、GH_REPO   gh CLI 用（Actions 內建的 GITHUB_TOKEN）
#   RUN_URL             這次執行的網址
#   FAIL_TITLE          失敗原因明確需要人處理時的標題（build_data.py --issue-file），空白就用「CPI 更新失敗」
#   FAIL_BODY           同上的內文
#   ERRORS              ::error:: 那幾行（已去掉前綴）
#   NOTICE_TITLE        照常更新但需要人確認時的標題（build_data.py --notice-file），例如「CPI 補值需要確認：…」
#   NOTICE_BODY         同上的內文
set -euo pipefail

GENERIC="CPI 更新失敗"
WEIGHTS_RE='^需要更新 [0-9]{4} 年 12 月權重表$'

# 開著、標題完全相同的 Issue 編號（沒有就是空字串）
find_open() {
  T="$1" gh issue list --state open --limit 200 --json number,title --jq '.[] | select(.title == env.T) | .number' | head -n1
}

# 有開著的同標題 Issue 就留言，沒有就開新的
post() {
  local title="$1" body="$2" n
  n="$(find_open "$title")"
  if [ -n "$n" ]; then
    printf '%s\n' "$body" | gh issue comment "$n" --body-file -
    echo "已在 #$n「$title」留言"
  else
    printf '%s\n' "$body" | gh issue create --title "$title" --body-file -
    echo "已開 Issue「$title」"
  fi
}

case "${1:-}" in
  failure)
    title="${FAIL_TITLE:-$GENERIC}"
    body=""
    if [ -n "${FAIL_BODY:-}" ]; then body="${FAIL_BODY}"$'\n\n'; fi
    errs="${ERRORS:-}"
    [ -n "$errs" ] || errs="（沒有錯誤訊息，請打開下面的執行紀錄查看）"
    body+="**錯誤訊息**"$'\n\n```\n'"${errs}"$'\n```\n\n'"執行紀錄：${RUN_URL}"
    post "$title" "$body"
    ;;
  success)
    # 失敗的 Issue（「CPI 更新失敗」與「需要更新 YYYY 年 12 月權重表」）：留言「已恢復」並關閉
    gh issue list --state open --limit 200 --json number,title --jq '.[] | "\(.number)\t\(.title)"' |
      while IFS=$'\t' read -r n t; do
        if [ "$t" = "$GENERIC" ] || [[ "$t" =~ $WEIGHTS_RE ]]; then
          printf '%s\n' "已恢復：這次執行成功。${RUN_URL}" | gh issue comment "$n" --body-file -
          gh issue close "$n"
          echo "已關閉 #$n「$t」"
        fi
      done
    # 補值通知：網站照常更新，但開 Issue 請人確認（不會自動關閉，處理完請手動關閉）
    if [ -n "${NOTICE_TITLE:-}" ]; then
      post "$NOTICE_TITLE" "${NOTICE_BODY:-}"$'\n\n'"執行紀錄：${RUN_URL}"
    fi
    ;;
  *)
    echo "用法：issues.sh failure|success" >&2
    exit 2
    ;;
esac

#!/usr/bin/env bash
# run_monthly.sh  月次の購入判定を、1コマンドで最後まで実行する（ローカル実行用）
#
#   bash run_monthly.sh                    # 全部実行
#   bash run_monthly.sh --limit 3          # 判定を先頭3件だけ（試し用）
#   bash run_monthly.sh --force            # Geminiのキャッシュを使わず判定し直す
#   bash run_monthly.sh --skip-sync        # GitHubからのCSV取り込みを省く
#   bash run_monthly.sh --skip-portfolio   # 保有データ(portfolio_result_all.csv)の更新を省く
#   bash run_monthly.sh --skip-judge       # Gemini判定を省き、既存の判定結果で購入プランだけ作り直す
#   bash run_monthly.sh --mode fixed       # 購入量を従来方式で計算する（既定は buy_config.py の PURCHASE_MODE）
#   bash run_monthly.sh --model gemini-3.6-flash
#   bash run_monthly.sh --yes              # mykabu.csv の更新で、確認を聞かずに進める
#   bash run_monthly.sh --no-mykabu        # mykabu.csv の更新を省く
#   bash run_monthly.sh --date 2027/01/04  # Excel用表の日付（約定日）。省略時は明日（休場日をまたぐときに指定）
#   bash run_monthly.sh --key-file ~/keys/gemini.txt   # キーのファイルを指定する
#
# 流れ: テスト → ①CSV取り込み → ②保有データ更新 → ③Gemini判定 → ④購入プラン作成
# APIキーは、次のどれかで渡す（上から順に探す）:
#   ・環境変数 GEMINI_API_KEY
#   ・--key-file で指定したファイル（または環境変数 GEMINI_KEY_FILE）
#   ・local/secrets/gemini_api_key.txt  /  local/gemini_api_key.txt
#   ファイルの中身は、キーだけ（または GEMINI_API_KEY=キー の1行）。.gitignore に入っていることを確認して使う

set -euo pipefail
export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

PY="${PYTHON:-python}"
command -v "$PY" >/dev/null 2>&1 || PY=python3

SKIP_SYNC=0; SKIP_PF=0; SKIP_JUDGE=0; SKIP_MYKABU=0; YES_ARGS=(); LIMITED=0
JUDGE_ARGS=(); PLAN_ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --skip-sync)      SKIP_SYNC=1 ;;
    --skip-portfolio) SKIP_PF=1 ;;
    --skip-judge)     SKIP_JUDGE=1 ;;
    --limit)          JUDGE_ARGS+=(--limit "$2"); LIMITED=1; shift ;;
    --no-mykabu)      SKIP_MYKABU=1 ;;
    --yes)            YES_ARGS=(--yes) ;;
    --model)          JUDGE_ARGS+=(--model "$2"); shift ;;
    --force)          JUDGE_ARGS+=(--force) ;;
    --mode)           PLAN_ARGS+=(--mode "$2"); shift ;;
    --date)           PLAN_ARGS+=(--date "$2"); shift ;;
    --key-file)       export GEMINI_KEY_FILE="$2"; shift ;;
    -h|--help)        sed -n '2,30p' "$0"; exit 0 ;;
    *) echo "不明なオプション: $1（--help で一覧）" >&2; exit 2 ;;
  esac
  shift
done

STEP() { echo; echo "=== $1 ==="; }
YM="$(date +%Y%m)"
FILTERED="local/input/weekly_filtered_output.csv"
PORTFOLIO="local/out/portfolio_result_all.csv"
JUDGE_JSON="gemini/output/judge/judge_result_${YM}.json"

# --- 事前チェック ---
if [ "$SKIP_JUDGE" = 0 ]; then
  # キーの探索は gemini/paths.py が行う（キー自体は表示しない）。.gitignore に入っていないキーのファイルがあれば止まる
  KEY_SRC="$("$PY" -c "import sys; sys.path.insert(0, 'gemini'); import paths; print(paths.KEY_SOURCE)")" || exit 1
  if [ -z "$KEY_SRC" ]; then
    echo "APIキーが見つかりません。次のどれかで渡してください:" >&2
    echo "  ・local/secrets/gemini_api_key.txt にキーだけを書いて保存（local/ は .gitignore 済み）" >&2
    echo "  ・--key-file でファイルを指定 / 環境変数 GEMINI_API_KEY を設定" >&2
    exit 1
  fi
  echo "APIキー: ${KEY_SRC} を使います"
fi
if command -v git >/dev/null 2>&1 && git rev-parse --git-dir >/dev/null 2>&1; then
  for d in local/ gemini/output/; do
    if ! git check-ignore -q "$d"; then
      echo "警告: $d が .gitignore に入っていません（保有データが公開される恐れがあります）。.gitignore に追加してください。" >&2
      exit 1
    fi
  done
fi

STEP "0. テスト"
"$PY" gemini/test_calc_buy_qty.py
"$PY" gemini/test_update_mykabu.py

if [ "$SKIP_SYNC" = 0 ]; then
  STEP "1. GitHub の output/ から最新CSVを取り込む"
  "$PY" gemini/sync_output.py
fi

if [ "$SKIP_PF" = 0 ]; then
  STEP "2. 保有データ（portfolio_result_all.csv）を更新"
  echo "（local/data/mykabu.csv に今月の購入を追記済みか確認してください）"
  "$PY" gemini/portfolio_update.py all
fi

if [ "$SKIP_JUDGE" = 0 ]; then
  STEP "3. Gemini で購入判定"
  [ -f "$FILTERED" ] || { echo "$FILTERED がありません（--skip-sync を外して実行してください）" >&2; exit 1; }
  "$PY" gemini/judge_buy.py "$FILTERED" ${JUDGE_ARGS[@]+"${JUDGE_ARGS[@]}"}
fi

STEP "4. 購入プランを作成"
[ -f "$JUDGE_JSON" ] || { echo "$JUDGE_JSON がありません（今月の判定結果が必要です）" >&2; exit 1; }
[ -f "$PORTFOLIO" ]  || { echo "$PORTFOLIO がありません（保有データの更新が必要です）" >&2; exit 1; }
"$PY" gemini/calc_buy_qty.py "$JUDGE_JSON" "$PORTFOLIO" ${PLAN_ARGS[@]+"${PLAN_ARGS[@]}"}

if [ "$SKIP_MYKABU" = 0 ]; then
  STEP "5. mykabu.csv に購入予定を追記"
  if [ "$LIMITED" = 1 ]; then
    echo "--limit を付けた試し実行のため、mykabu.csv は更新しません。"
  else
    PLAN_CSV="gemini/output/judge/purchase_plan_${YM}.csv"
    [ -f "$PLAN_CSV" ] || { echo "$PLAN_CSV がありません" >&2; exit 1; }
    "$PY" gemini/update_mykabu.py "$PLAN_CSV" ${YES_ARGS[@]+"${YES_ARGS[@]}"}
  fi
fi

echo
echo "完了: gemini/output/judge/purchase_plan_${YM}.md を開いて確認してください。"
echo "（要確認の銘柄、保有0株の警告、備考欄を見てから発注してください）"

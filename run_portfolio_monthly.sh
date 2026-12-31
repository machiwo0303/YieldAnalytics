#!/usr/bin/env bash
# run_portfolio_monthly.sh  月次の保有結果CSV（portfolio_result_YYYYMM.csv）を作る（ローカル実行用）
#
#   bash run_portfolio_monthly.sh                 # 今月分
#   bash run_portfolio_monthly.sh 202612          # 年月を指定（mykabu.csv の購入日がその月の行が対象）
#   bash run_portfolio_monthly.sh 202612 --mykabu path/to/mykabu.csv
#
# 出力（local/ 配下＝.gitignore 済み。Gitには載りません。同じ名前は上書き）:
#   local/data/monthly/portfolio_result_YYYYMM.csv
# mykabu.csv の場所: --mykabu → local/settings.json の mykabu_csv → local/data/mykabu.csv の順

set -euo pipefail
export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

PY="${PYTHON:-python}"
command -v "$PY" >/dev/null 2>&1 || PY=python3

YM=""; MYKABU=""
while [ $# -gt 0 ]; do
  case "$1" in
    --mykabu)     MYKABU="$2"; shift ;;
    -h|--help)    sed -n '2,10p' "$0"; exit 0 ;;
    [0-9][0-9][0-9][0-9][0-9][0-9]) YM="$1" ;;
    *) echo "不明な引数: $1（--help で一覧）" >&2; exit 2 ;;
  esac
  shift
done
[ -n "$YM" ] || YM="$(date +%Y%m)"

# 保有データが公開されないよう、出力先の local/ が .gitignore に入っていることを確認する
if command -v git >/dev/null 2>&1 && git rev-parse --git-dir >/dev/null 2>&1; then
  if ! git check-ignore -q local/; then
    echo "警告: local/ が .gitignore に入っていません（保有データが公開される恐れがあります）。" >&2
    exit 1
  fi
fi

# mykabu.csv の場所
if [ -z "$MYKABU" ]; then
  MYKABU="$("$PY" - <<'PYEOF'
import json, os
p = "local/settings.json"
v = "local/data/mykabu.csv"
if os.path.isfile(p):
    with open(p, encoding="utf-8-sig") as f:
        v = json.load(f).get("mykabu_csv", v)
print(v)
PYEOF
)"
fi
[ -f "$MYKABU" ] || { echo "mykabu.csv が見つかりません: $MYKABU" >&2; exit 1; }
MYKABU_ABS="$(cd "$(dirname "$MYKABU")" && pwd)/$(basename "$MYKABU")"

OUT_DIR="$ROOT/local/data/monthly"
mkdir -p "$OUT_DIR"
RESULT="$OUT_DIR/portfolio_result_${YM}.csv"

echo "=== 1. ${YM} の保有結果を作成（yfinance で株価を取得します）==="
# jpx_portfolio_monthly.py は、カレントフォルダにCSVを書くため、出力先に移動して実行する
( cd "$OUT_DIR" && "$PY" "$ROOT/portfolio/jpx_portfolio_monthly.py" "$MYKABU_ABS" "$YM" )
[ -f "$RESULT" ] || { echo "$RESULT が作られていません（${YM} の購入データがない可能性があります）" >&2; exit 1; }

echo
echo "完了: $RESULT"

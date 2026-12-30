"""
sync_output.py
GitHub Actions が更新した output/ の最新ファイルを、手元の local/input/ に取り込む。
作業ツリー（今開いているブランチやファイル）は変えない。使うのは git fetch と git show だけ。

使い方（YieldAnalytics をクローンしたフォルダで）:
    python sync_output.py
    python sync_output.py --files weekly_filtered_output.csv scored_output.csv
    python sync_output.py --branch main --dest local/input --max-age-days 8

事前に .gitignore へ次の行を追加してください（保有データや判定結果をGitに入れないため）:
    local/
"""
from __future__ import annotations

import paths  # noqa: F401  （ルートへの移動と sys.path の準備）

import argparse
import csv
import datetime as dt
import io
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

DEFAULT_FILES = ["weekly_filtered_output.csv"]


def run_git(*args: str) -> subprocess.CompletedProcess:
    """gitを実行する（出力は生のbytesで受け取り、CSVの文字コードを壊さない）"""
    return subprocess.run(["git", *args], capture_output=True)


def err(msg: str) -> None:
    print(f"エラー: {msg}", file=sys.stderr)
    sys.exit(1)


def commit_age(ref: str, path: str) -> Optional[tuple]:
    r = run_git("log", "-1", "--format=%cI", ref, "--", path)
    s = r.stdout.decode("utf-8", "replace").strip()
    if r.returncode != 0 or not s:
        return None
    when = dt.datetime.fromisoformat(s)
    now = dt.datetime.now(when.tzinfo)
    return when, (now - when).total_seconds() / 86400


def describe_csv(data: bytes) -> str:
    text = data.decode("utf-8-sig", "replace")
    rows = list(csv.DictReader(io.StringIO(text)))
    s = f"{len(rows)}行"
    if rows and "MonthlyPick" in rows[0]:
        s += f" / MonthlyPick=Y {sum(1 for r in rows if r.get('MonthlyPick') == 'Y')}件"
    return s


def main() -> None:
    ap = argparse.ArgumentParser(description="output/ の最新ファイルを local/input/ に取り込む")
    ap.add_argument("--files", nargs="+", default=DEFAULT_FILES, help="output/ 配下のファイル名")
    ap.add_argument("--remote", default="origin")
    ap.add_argument("--branch", default="main")
    ap.add_argument("--dest", default="local/input", help="取り込み先フォルダ")
    ap.add_argument("--max-age-days", type=float, default=8.0, help="これより古いファイルは警告する")
    args = ap.parse_args()

    if run_git("rev-parse", "--is-inside-work-tree").returncode != 0:
        err("gitリポジトリの中で実行してください（YieldAnalyticsをクローンしたフォルダ）")

    ref = f"{args.remote}/{args.branch}"
    print(f"git fetch {args.remote} {args.branch} ...")
    r = run_git("fetch", args.remote, args.branch)
    if r.returncode != 0:
        err("git fetch に失敗しました: " + r.stderr.decode("utf-8", "replace").strip())

    dest = Path(args.dest)
    dest.mkdir(parents=True, exist_ok=True)

    for name in args.files:
        path = f"output/{name}"
        r = run_git("show", f"{ref}:{path}")
        if r.returncode != 0:
            err(f"{ref} に {path} がありません: " + r.stderr.decode("utf-8", "replace").strip())
        (dest / name).write_bytes(r.stdout)

        info = commit_age(ref, path)
        if info:
            when, age = info
            line = f"最終更新 {when.strftime('%Y-%m-%d %H:%M')}（{age:.1f}日前）"
            if age > args.max_age_days:
                line += f"  ← 警告: {args.max_age_days:g}日より古い。Actionsが止まっていないか確認してください"
        else:
            line = "最終更新日を取得できませんでした"
        print(f"  {dest / name}  {describe_csv(r.stdout)} / {line}")

    # 保有データや判定結果を、うっかりコミットしないための確認
    probe = (dest / args.files[0]).as_posix()
    if run_git("check-ignore", "-q", probe).returncode != 0:
        print(f"\n警告: {dest.as_posix()}/ が .gitignore に入っていません。次の行を .gitignore に追加してください:\n    local/")


if __name__ == "__main__":
    main()

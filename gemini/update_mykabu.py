"""
update_mykabu.py
購入プラン（purchase_plan_YYYYMM.csv）の買い対象を、mykabu.csv に追記する。

使い方:
    python gemini/update_mykabu.py gemini/output/judge/purchase_plan_202612.csv
    python gemini/update_mykabu.py <plan.csv> --yes        # 確認なしで実行
    python gemini/update_mykabu.py <plan.csv> --dry-run    # 書き込まず、結果だけ表示

動作:
    ・mykabu.csv の場所は、local/settings.json の mykabu_csv（なければ local/data/mykabu.csv）
    ・書き込む前に、今の mykabu.csv を local/data/backup/mykabu_YYYYMMDD.csv にコピー（同じ日付の名前は上書き）
    ・今の形式を保つ（ヘッダなし・日付のゼロ埋めなし・改行コード）
    ・購入プランと同じ日付の行がすでにあるときは、その日付の行を置き換える（再実行しても二重にならない）
    ・購入プランは「予定」。実際に買わなかった・数量を変えた場合は、mykabu.csv を手で直す
"""
from __future__ import annotations

import paths  # noqa: F401  （ルートへの移動と sys.path の準備）

import argparse
import datetime as dt
import json
import re
import shutil
import sys
from pathlib import Path
from typing import List, Optional, Tuple

import pandas as pd

DEFAULT_MYKABU = "local/data/mykabu.csv"
SETTINGS_FILE = "local/settings.json"
BACKUP_DIR = "local/data/backup"
CODE_RE = re.compile(r"^[0-9][0-9A-Z]{3}$")           # 7508 / 417A


def mykabu_path(arg: Optional[str]) -> Path:
    if arg:
        return Path(arg)
    p = Path(SETTINGS_FILE)
    st = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    return Path(st.get("mykabu_csv", DEFAULT_MYKABU))


def parse_date(text: str) -> dt.date:
    m = re.match(r"^\s*(\d{4})[/-](\d{1,2})[/-](\d{1,2})\s*$", str(text))
    if not m:
        raise ValueError(f"日付の形式が読めません: {text!r}（YYYY/MM/DD）")
    return dt.date(int(m[1]), int(m[2]), int(m[3]))


def split_lines(text: str) -> Tuple[List[str], str]:
    eol = "\r\n" if "\r\n" in text else "\n"
    lines = [ln for ln in text.replace("\r\n", "\n").split("\n") if ln.strip() != ""]
    return lines, eol


def row_date(line: str) -> Optional[dt.date]:
    parts = line.split(",")
    if len(parts) < 3:
        return None
    try:
        return parse_date(parts[2])
    except ValueError:
        return None


def uses_zero_padding(lines: List[str]) -> bool:
    """既存の日付が 2026/05/07 のようにゼロ埋めされているか。1つでも「月・日が1桁でゼロ埋めなし」があればFalse。"""
    padded = unpadded = 0
    for ln in lines:
        parts = ln.split(",")
        if len(parts) >= 3:
            m = re.match(r"^\s*\d{4}[/-](\d{1,2})[/-](\d{1,2})\s*$", parts[2])
            if m:
                for g in m.groups():
                    if len(g) == 2 and g.startswith("0"):
                        padded += 1
                    elif len(g) == 1:
                        unpadded += 1
    return padded > 0 and unpadded == 0


def fmt_date(d: dt.date, padded: bool) -> str:
    return f"{d.year}/{d.month:02d}/{d.day:02d}" if padded else f"{d.year}/{d.month}/{d.day}"


def build_new_text(old_text: str, plan: pd.DataFrame) -> Tuple[str, List[str], List[str], dt.date]:
    """(新しい中身, 置き換えで消える行, 追記する行, 購入日) を返す。"""
    dates = {parse_date(d) for d in plan["日付"]}
    if len(dates) != 1:
        raise ValueError(f"購入プランの日付が1つではありません: {sorted(dates)}")
    day = dates.pop()
    lines, eol = split_lines(old_text)
    padded = uses_zero_padding(lines)
    keep = [ln for ln in lines if row_date(ln) != day]
    removed = [ln for ln in lines if row_date(ln) == day]
    added = []
    for _, r in plan.iterrows():
        code = str(r["証券コード"]).strip().upper()
        qty = int(r["買い足し数量"])
        if not CODE_RE.match(code):
            raise ValueError(f"証券コードの形式が不正です: {code!r}")
        if qty <= 0:
            continue
        added.append(f"{code},{qty},{fmt_date(day, padded)}")
    return eol.join(keep + added) + eol, removed, added, day


def main() -> None:
    ap = argparse.ArgumentParser(description="購入プランの買い対象を mykabu.csv に追記する")
    ap.add_argument("plan_csv", help="calc_buy_qty.py が出した purchase_plan_YYYYMM.csv")
    ap.add_argument("--mykabu", default=None, help="mykabu.csv のパス（省略時は settings.json または local/data/mykabu.csv）")
    ap.add_argument("--yes", action="store_true", help="確認せずに実行する")
    ap.add_argument("--dry-run", action="store_true", help="書き込まず、結果だけ表示する")
    ap.add_argument("--backup-dir", default=BACKUP_DIR, help=f"バックアップ先（既定: {BACKUP_DIR}）")
    args = ap.parse_args()

    plan = pd.read_csv(args.plan_csv, dtype={"証券コード": str}, encoding="utf-8-sig")
    if plan.empty:
        print("購入プランに買い対象がないため、mykabu.csv は更新しません。")
        return
    target = mykabu_path(args.mykabu)
    if not target.exists():
        sys.exit(f"mykabu.csv が見つかりません: {target}")

    with open(target, encoding="utf-8-sig", newline="") as f:      # 改行コードをそのまま読む
        old_text = f.read()
    try:
        new_text, removed, added, day = build_new_text(old_text, plan)
    except ValueError as e:
        sys.exit(f"中止しました: {e}")

    print(f"mykabu.csv: {target}")
    print(f"購入日（約定日）: {day:%Y/%m/%d}")
    if removed:
        print(f"同じ日付の既存行 {len(removed)} 件を置き換えます:")
        for ln in removed:
            print(f"  - {ln}")
    print(f"追記する行 {len(added)} 件:")
    for ln in added:
        print(f"  + {ln}")

    if args.dry_run:
        print("（--dry-run のため、書き込みません）")
        return
    if not args.yes:
        if not sys.stdin.isatty():
            sys.exit("確認できないため中止しました（対話しない実行では --yes を付けてください）")
        ans = input("この内容で mykabu.csv を更新しますか？ 実際に購入する場合のみ y [y/N]: ").strip().lower()
        if ans not in ("y", "yes"):
            print("更新しませんでした。")
            return

    backup = Path(args.backup_dir) / f"mykabu_{dt.date.today():%Y%m%d}.csv"
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(target, backup)                      # 同じ名前は上書き
    tmp = target.with_name(target.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:   # 改行コードを変えない
        f.write(new_text)
    tmp.replace(target)
    print(f"更新しました。バックアップ: {backup}")
    print("※購入プランは「予定」です。実際の約定で数量が違ったり買わなかった場合は、mykabu.csv を手で直してください。")


if __name__ == "__main__":
    main()

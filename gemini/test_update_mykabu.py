"""
test_update_mykabu.py  mykabu.csv の更新と、約定前の行の扱いのテスト（pytest不要）
    python gemini/test_update_mykabu.py
"""
import paths  # noqa: F401

import datetime as dt
import subprocess
import sys
import tempfile
from pathlib import Path

import pandas as pd

import portfolio_update as PU
from update_mykabu import build_new_text

SCRIPT = Path(__file__).resolve().parent / "update_mykabu.py"
OLD_CRLF = "1928,1,2026/5/7\r\n7508,7,2026/12/8\r\n9360,4,2026/12/8\r\n"


def plan(rows, date="2027/01/04"):
    return pd.DataFrame({"証券コード": [r[0] for r in rows], "買い足し数量": [r[1] for r in rows], "日付": [date] * len(rows)})


def test_append_keeps_crlf_and_unpadded_dates():
    new, removed, added, day = build_new_text(OLD_CRLF, plan([("7508", 2), ("417A", 5)]))
    assert new == OLD_CRLF + "7508,2,2027/1/4\r\n417A,5,2027/1/4\r\n", repr(new)
    assert removed == [] and added == ["7508,2,2027/1/4", "417A,5,2027/1/4"] and day == dt.date(2027, 1, 4)


def test_padded_dates_follow_existing_style():
    new, *_ = build_new_text("1928,1,2026/05/07\n", plan([("7508", 2)]))
    assert new == "1928,1,2026/05/07\n7508,2,2027/01/04\n", repr(new)


def test_rerun_replaces_same_date_rows():
    first, *_ = build_new_text(OLD_CRLF, plan([("7508", 2), ("6200", 3)], "2026/12/8"))
    assert first.count("2026/12/8") == 2 and "9360" not in first      # 12/8 の既存2行（7508・9360）は、新しい2行（7508・6200）に置き換わる
    second, removed, added, _ = build_new_text(first, plan([("7508", 2), ("6200", 3)], "2026/12/8"))
    assert second == first and len(removed) == 2 and len(added) == 2     # 二重にならない


def test_bad_input_is_rejected():
    for bad in (plan([("75", 2)]), plan([("7508", 2)], "来週")):
        try:
            build_new_text(OLD_CRLF, bad)
        except ValueError:
            continue
        raise AssertionError("不正な入力を弾けなかった")


def test_script_backup_and_no_tty_abort():
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        (d / "mykabu.csv").write_bytes(OLD_CRLF.encode())
        plan([("7508", 2)]).to_csv(d / "plan.csv", index=False, encoding="utf-8-sig")
        base = [sys.executable, str(SCRIPT), str(d / "plan.csv"), "--mykabu", str(d / "mykabu.csv"),
                "--backup-dir", str(d / "bk")]
        r = subprocess.run(base, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        assert r.returncode != 0 and (d / "mykabu.csv").read_bytes() == OLD_CRLF.encode()      # 確認できないので中止
        r = subprocess.run(base + ["--dry-run"], stdin=subprocess.DEVNULL, capture_output=True, text=True)
        assert r.returncode == 0 and (d / "mykabu.csv").read_bytes() == OLD_CRLF.encode()
        r = subprocess.run(base + ["--yes"], stdin=subprocess.DEVNULL, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        assert (d / "mykabu.csv").read_bytes() == (OLD_CRLF + "7508,2,2027/1/4\r\n").encode()
        bk = d / "bk" / f"mykabu_{dt.date.today():%Y%m%d}.csv"
        assert bk.read_bytes() == OLD_CRLF.encode()


class FakeTicker:
    def __init__(self):
        idx = pd.bdate_range("2026-11-25", "2026-12-30")
        self._h = pd.DataFrame({"Open": 1000.0, "Close": 1010.0}, index=idx)
        self.splits = pd.Series(dtype=float)
        self.dividends = pd.Series(dtype=float)

    def history(self, start=None, auto_adjust=False):
        return self._h[self._h.index >= pd.Timestamp(start)]


def test_pending_purchase_is_excluded_from_portfolio():
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "mykabu.csv"
        f.write_text("7508,5,2026/12/8\n6200,3,2027/1/4\n7508,2,2027/1/4\n", encoding="utf-8")
        df, lots, warnings = PU.build_portfolio(str(f), today=pd.Timestamp("2026-12-30"), ticker_factory=lambda c: FakeTicker())
        row = df[df["銘柄コード"] == "7508"].iloc[0]
        assert float(row["購入株数"]) == 5                      # 約定前の2株は含めない
        assert "6200" not in set(df["銘柄コード"])             # 約定前だけの銘柄は載せない
        assert sum("約定前" in w for w in warnings) == 2
        # 約定日が来たら含まれる
        df2, _, w2 = PU.build_portfolio(str(f), today=pd.Timestamp("2027-01-05"), ticker_factory=lambda c: FakeTicker())
        assert float(df2[df2["銘柄コード"] == "7508"].iloc[0]["購入株数"]) == 7


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test"):
            try:
                fn()
                print(f"OK   {name}")
            except Exception as e:  # noqa
                fails += 1
                print(f"NG   {name}: {type(e).__name__}: {e}")
    print("すべて成功" if not fails else f"失敗 {fails} 件")
    sys.exit(1 if fails else 0)

"""
portfolio_update.py
mykabu.csv（購入記録）から portfolio_result_all.csv を作る。
PortfolioAnalytics の jpx_portfolio_all.py の改良版。

jpx_portfolio_all.py からの変更点:
    1. 取得額を「購入ごと（ロット別）の購入日の始値 × 株数」の合計にした
       （旧: 最初の購入日の終値 × 全株数 だったため、複数回購入の銘柄がずれていた。
        単元未満株を前日に注文し、翌日の始値で約定することが多いため、始値を使う。--price Close で終値に戻せる）
    2. 購入日より後の株式分割を、株数に反映した（yfinanceの分割履歴を使用）
    3. 購入日が休場日なら、次の営業日（7日以内）の価格を使う。始値が取れない日は終値で代替して警告する
    4. 1銘柄あたりの株価取得を1回にまとめた
    5. 過去400日以内に分割があった銘柄は「分割注意」列を Y にした（配当の列が分割の影響を受けるため）
    6. 購入ごとの内訳を portfolio_lots.csv に出す（売却判定で使う）
    7. 旧い portfolio_result_all.csv との差を出せる（--compare）

使い方（YieldAnalytics のフォルダで）:
    python portfolio_update.py diagnose 6368
    python portfolio_update.py all
    python portfolio_update.py all --compare 旧portfolio_result_all.csv
    python portfolio_update.py all --mykabu D:\\path\\mykabu.csv --out-dir local/out

既定の場所（local/settings.json の mykabu_csv / out_dir で変更できる）:
    入力  local/data/mykabu.csv
    出力  local/out/portfolio_result_all.csv, portfolio_lots.csv

出力の列は、旧い portfolio_result_all.csv と同じ10列＋合計行に、「分割注意」を1列足したもの。
取得額は、購入日（mykabu.csv に記録した日＝約定日）の始値から出した目安（実際の約定単価ではない）。
"""
from __future__ import annotations

import paths  # noqa: F401  （ルートへの移動と sys.path の準備）

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import pandas as pd

DEFAULT_MYKABU = "local/data/mykabu.csv"
DEFAULT_OUT_DIR = "local/out"
SETTINGS_FILE = "local/settings.json"
SPLIT_WARN_DAYS = 400
MAX_FALLBACK_DAYS = 7

COLS = ["銘柄コード", "購入株数", "取得額", "現在株価", "評価額", "損益", "損益率",
        "直近1年配当金", "トータル配当金", "配当利回り", "分割注意"]


# ---------- yfinance まわり ----------
def get_ticker(code: str):
    import yfinance as yf  # ここで読み込む（テスト時に差し替えられるようにする）
    return yf.Ticker(f"{code}.T")


def retry(fn: Callable[[], Any], tries: int = 3, wait: float = 2.0) -> Any:
    last: Optional[Exception] = None
    for i in range(tries):
        try:
            return fn()
        except Exception as e:  # 通信エラーなど
            last = e
            time.sleep(wait * (i + 1))
    raise last  # type: ignore[misc]


def naive_index(idx: Any) -> pd.DatetimeIndex:
    """タイムゾーンを外し、日付だけにそろえる"""
    idx = pd.DatetimeIndex(idx)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    return idx.normalize()


def naive_series(s: Optional[pd.Series]) -> pd.Series:
    if s is None or len(s) == 0:
        return pd.Series(dtype=float)
    s = s.copy()
    s.index = naive_index(s.index)
    return s


# ---------- 計算部品 ----------
def applied_splits(splits: Optional[pd.Series], after: pd.Timestamp) -> List[Tuple[pd.Timestamp, float]]:
    """購入日より後に行われた分割の（日付, 比率）。購入日と同じ日の分割は含めない"""
    s = naive_series(splits)
    if s.empty:
        return []
    s = s[(s.index > after.normalize()) & (s != 0)]
    return [(d, float(r)) for d, r in s.items()]


def split_factor(splits: Optional[pd.Series], after: pd.Timestamp) -> float:
    """購入日より後に行われた分割の比率の積（1→5分割なら5）"""
    f = 1.0
    for _, r in applied_splits(splits, after):
        f *= r
    return f


def fmt_splits(items: List[Tuple[pd.Timestamp, float]]) -> str:
    return " / ".join(f"{d:%Y/%m/%d}×{r:g}" for d, r in items)


def price_on_or_after(hist: Optional[pd.DataFrame], date: pd.Timestamp, field: str = "Open"
                      ) -> Tuple[Optional[float], Optional[pd.Timestamp], str]:
    """購入日（休場日なら次の営業日）の始値（field="Close" なら終値）と、実際に使った日付、価格の種別。
    始値が欠けている・0の日は、終値で代替する（種別は "Close(代替)"）"""
    if hist is None or len(hist) == 0 or "Close" not in hist.columns:
        return None, None, ""
    df = hist.copy()
    df.index = naive_index(df.index)
    df = df[df["Close"].notna()]
    after = df[df.index >= date.normalize()]
    if after.empty:
        return None, None, ""
    used = after.index[0]
    if (used - date.normalize()).days > MAX_FALLBACK_DAYS:
        return None, None, ""
    row = after.iloc[0]
    if field == "Open" and "Open" in df.columns:
        o = row["Open"]
        if pd.notna(o) and float(o) > 0:
            return float(o), used, "Open"
        return float(row["Close"]), used, "Close(代替)"
    return float(row["Close"]), used, "Close"


def last_year_dividend(divs: Optional[pd.Series], today: pd.Timestamp) -> float:
    d = naive_series(divs)
    if d.empty:
        return 0.0
    d = d[(d.index >= today - pd.Timedelta(days=365)) & (d.index <= today)]
    return float(d.sum()) if len(d) else 0.0


def recent_split(splits: Optional[pd.Series], today: pd.Timestamp) -> bool:
    s = naive_series(splits)
    return bool((s.index >= today - pd.Timedelta(days=SPLIT_WARN_DAYS)).any()) if not s.empty else False


def _div(a: Optional[float], b: Optional[float]) -> Optional[float]:
    return a / b if (a is not None and b) else None


# ---------- 本体 ----------
def build_portfolio(mykabu_csv: str, today: Optional[pd.Timestamp] = None,
                    ticker_factory: Optional[Callable[[str], Any]] = None,
                    price_field: str = "Open"
                    ) -> Tuple[pd.DataFrame, pd.DataFrame, List[str]]:
    ticker_factory = ticker_factory or get_ticker
    df_pos = pd.read_csv(mykabu_csv, header=None, names=["code", "shares", "purchase_date"], dtype={"code": str})
    df_pos["code"] = df_pos["code"].str.strip().str.upper()
    df_pos["purchase_date"] = pd.to_datetime(df_pos["purchase_date"])
    today = (today or pd.Timestamp.today()).normalize()

    rows: List[Dict[str, Any]] = []
    lots: List[Dict[str, Any]] = []
    warnings: List[str] = []

    # 購入日が今日より後の行は、まだ約定していないので含めない（購入予定を mykabu.csv に先に書く運用のため）
    pending = df_pos[df_pos["purchase_date"] > today]
    for _, r in pending.iterrows():
        warnings.append(f"{r['code']}: 購入日 {r['purchase_date']:%Y/%m/%d} は今日より後のため、まだ約定前として含めていません")
    df_pos = df_pos[df_pos["purchase_date"] <= today]

    codes = list(df_pos["code"].drop_duplicates())
    for n, code in enumerate(codes, 1):
        g = df_pos[df_pos["code"] == code]
        print(f"[{n}/{len(codes)}] {code}", end="\r", flush=True)
        try:
            t = ticker_factory(code)
            first = g["purchase_date"].min()
            start = (first - pd.Timedelta(days=MAX_FALLBACK_DAYS)).to_pydatetime()
            hist = retry(lambda: t.history(start=start, auto_adjust=False))
            splits = retry(lambda: t.splits)
            divs = retry(lambda: t.dividends)
        except Exception as e:
            warnings.append(f"{code}: データ取得に失敗しました（{e}）")
            rows.append({"銘柄コード": code, "購入株数": float(g["shares"].sum()), "分割注意": "?"})
            continue

        total_shares = 0.0
        cost_total: Optional[float] = 0.0
        for _, r in g.iterrows():
            factor = split_factor(splits, r["purchase_date"])
            shares_adj = float(r["shares"]) * factor
            price, used, kind = price_on_or_after(hist, r["purchase_date"], price_field)
            cost = price * shares_adj if price is not None else None
            if kind == "Close(代替)":
                warnings.append(f"{code}: {r['purchase_date']:%Y/%m/%d} は始値を取得できず、終値で代替しました")
            if cost is None:
                cost_total = None
                warnings.append(f"{code}: {r['purchase_date']:%Y/%m/%d} の購入価格を取得できませんでした（取得額は空になります）")
            elif cost_total is not None:
                cost_total += cost
            total_shares += shares_adj
            lots.append({
                "銘柄コード": code,
                "購入日": f"{r['purchase_date']:%Y/%m/%d}",
                "価格日": f"{used:%Y/%m/%d}" if used is not None else "",
                "購入株数(記録)": r["shares"],
                "分割係数": factor,
                "適用した分割": fmt_splits(applied_splits(splits, r["purchase_date"])),
                "購入株数(調整後)": shares_adj,
                "購入時株価(分割調整後)": price,
                "価格種別": kind,
                "取得額": round(cost, 2) if cost is not None else None,
            })

        close = hist["Close"].dropna() if hist is not None and len(hist) else pd.Series(dtype=float)
        current = float(close.iloc[-1]) if len(close) else None
        if current is None:
            warnings.append(f"{code}: 現在株価を取得できませんでした")

        div1y = last_year_dividend(divs, today)
        market = current * total_shares if current is not None else None
        profit = market - cost_total if (market is not None and cost_total is not None) else None
        rows.append({
            "銘柄コード": code,
            "購入株数": round(total_shares, 4),
            "取得額": round(cost_total, 2) if cost_total is not None else None,
            "現在株価": current,
            "評価額": round(market, 2) if market is not None else None,
            "損益": round(profit, 2) if profit is not None else None,
            "損益率": _div(profit, cost_total),
            "直近1年配当金": div1y,
            "トータル配当金": round(div1y * total_shares, 2),
            "配当利回り": _div(div1y, current),
            "分割注意": "Y" if recent_split(splits, today) else "",
        })
    print(" " * 40, end="\r")

    df = pd.DataFrame(rows).reindex(columns=COLS)
    num = lambda c: pd.to_numeric(df[c], errors="coerce").sum()  # noqa: E731
    acq, mv, pf, dv = num("取得額"), num("評価額"), num("損益"), num("トータル配当金")
    total = {"銘柄コード": "合計", "購入株数": num("購入株数"), "取得額": acq, "現在株価": "", "評価額": mv,
             "損益": pf, "損益率": pf / acq if acq else None, "直近1年配当金": "", "トータル配当金": dv,
             "配当利回り": dv / mv if mv else None, "分割注意": ""}
    df = pd.concat([df, pd.DataFrame([total])], ignore_index=True)
    return df, pd.DataFrame(lots), warnings


def compare(old_csv: str, new_df: pd.DataFrame) -> pd.DataFrame:
    """旧い portfolio_result_all.csv と新しい結果の差（株数・取得額・評価額・損益率）"""
    old = pd.read_csv(old_csv, dtype={"銘柄コード": str})
    old_total = old[old["銘柄コード"] == "合計"]
    old = old[old["銘柄コード"] != "合計"]
    new_total = new_df[new_df["銘柄コード"] == "合計"]
    new = new_df[new_df["銘柄コード"] != "合計"]

    keep = ["銘柄コード", "購入株数", "取得額", "評価額", "損益率"]
    m = old[keep].merge(new[keep], on="銘柄コード", how="outer", suffixes=("_旧", "_新"), indicator=True)
    for c in ("購入株数", "取得額", "評価額", "損益率"):
        m[c + "_旧"] = pd.to_numeric(m[c + "_旧"], errors="coerce")
        m[c + "_新"] = pd.to_numeric(m[c + "_新"], errors="coerce")
    m["取得額の差"] = (m["取得額_新"] - m["取得額_旧"]).round(2)
    changed = (m["_merge"] != "both") | (m["購入株数_旧"] != m["購入株数_新"]) | (m["取得額の差"].abs() > 1)
    diff = m[changed].copy()
    diff["_abs"] = diff["取得額の差"].abs().fillna(1e18)
    diff = diff.sort_values("_abs", ascending=False).drop(columns="_abs")

    def tot(df: pd.DataFrame, c: str) -> Optional[float]:
        return float(pd.to_numeric(df[c], errors="coerce").iloc[0]) if len(df) else None

    print("\n[旧と新の比較]")
    print(f"  取得額  旧 {tot(old_total, '取得額')} → 新 {tot(new_total, '取得額')}")
    print(f"  評価額  旧 {tot(old_total, '評価額')} → 新 {tot(new_total, '評価額')}")
    print(f"  損益率  旧 {tot(old_total, '損益率')} → 新 {tot(new_total, '損益率')}")
    print(f"  差があった銘柄: {len(diff)}件（旧のみ/新のみを含む）")
    if len(diff):
        show = diff.rename(columns={"_merge": "存在"})
        print(show.head(20).to_string(index=False))
    return diff


# ---------- 診断 ----------
def diagnose(code: str) -> None:
    """分割後のyfinanceの挙動（終値・配当がどの基準で返るか）を確認する"""
    t = get_ticker(code)
    splits = naive_series(t.splits)
    print(f"=== {code}.T 診断 ===")
    print("\n[分割履歴（日付: 比率）]")
    print(splits.to_string() if not splits.empty else "  なし")

    hist = t.history(period="2y", auto_adjust=False)
    hist.index = naive_index(hist.index)
    divs = naive_series(t.dividends)

    for d, ratio in splits.items():
        before = hist[hist.index < d].tail(3)
        after = hist[hist.index >= d].head(3)
        if before.empty or after.empty:
            print(f"\n[分割 {d:%Y-%m-%d}（比率 {ratio:g}）] 取得した2年分の履歴の外なので、前後の比較は省略します")
            continue
        print(f"\n[分割 {d:%Y-%m-%d}（比率 {ratio:g}）の前後の終値]")
        print(pd.concat([before, after])[["Close", "Adj Close"]].to_string())
        if len(before) and len(after):
            pre, post = float(before["Close"].iloc[-1]), float(after["Close"].iloc[0])
            r = pre / post if post else 0
            if 0.5 <= r <= 2:
                print(f"  → 分割前の終値は分割後と同水準（前/後={r:.2f}）。Closeは分割調整済みと思われます")
            elif abs(r - ratio) / ratio < 0.3:
                print(f"  → 分割前の終値が約{r:.1f}倍（比率{ratio:g}に近い）。Closeは未調整の可能性があります")
            else:
                print(f"  → 前/後={r:.2f}。判断できません。上の表を見てください")

    print("\n[配当履歴（直近3年）]")
    d3 = divs[divs.index >= pd.Timestamp.today().normalize() - pd.Timedelta(days=365 * 3)]
    print(d3.to_string() if not d3.empty else "  なし")
    if not splits.empty and not d3.empty:
        print("  → 分割前の配当が、分割後の配当と同じ水準なら調整済み。分割比の倍の水準なら未調整です")
    print("\nこの出力を、そのまま貼ってください。")


# ---------- コマンド ----------
def load_settings() -> Dict[str, Any]:
    p = Path(SETTINGS_FILE)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def cmd_all(args: argparse.Namespace) -> None:
    st = load_settings()
    mykabu = args.mykabu or st.get("mykabu_csv", DEFAULT_MYKABU)
    out_dir = Path(args.out_dir or st.get("out_dir", DEFAULT_OUT_DIR))
    if not Path(mykabu).exists():
        sys.exit(f"mykabu.csv が見つかりません: {mykabu}\n--mykabu でパスを指定するか、local/settings.json に mykabu_csv を書いてください")
    out_dir.mkdir(parents=True, exist_ok=True)

    price_field = args.price or st.get("purchase_price_field", "Open")
    df, lots, warnings = build_portfolio(mykabu, price_field=price_field)
    out = out_dir / "portfolio_result_all.csv"
    df.to_csv(out, index=False, encoding="utf-8-sig")
    lots.to_csv(out_dir / "portfolio_lots.csv", index=False, encoding="utf-8-sig")

    tot = df[df["銘柄コード"] == "合計"].iloc[0]

    def yen(v: Any) -> str:
        return f"{float(v):,.0f}円" if pd.notna(v) else "不明"

    rate = f"{float(tot['損益率']):.2%}" if pd.notna(tot["損益率"]) else "不明"
    print(f"保存しました: {out} / portfolio_lots.csv（{len(df) - 1}銘柄）")
    print(f"取得額 {yen(tot['取得額'])} / 評価額 {yen(tot['評価額'])} / 損益率 {rate}")
    print(f"取得額の計算: 購入日の{'始値' if price_field == 'Open' else '終値'} × 株数（目安）")
    flagged = df[df["分割注意"] == "Y"]["銘柄コード"].tolist()
    if flagged:
        print(f"分割注意（過去{SPLIT_WARN_DAYS}日以内に分割。配当の列は参考値）: {', '.join(flagged)}")
    for w in warnings:
        print("警告: " + w)
    if args.compare:
        diff = compare(args.compare, df)
        diff.to_csv(out_dir / "portfolio_compare.csv", index=False, encoding="utf-8-sig")


def cmd_splits(args: argparse.Namespace) -> None:
    """購入後に分割があった保有銘柄を一覧にする（証券口座の保有株数と見比べるため）"""
    st = load_settings()
    mykabu = args.mykabu or st.get("mykabu_csv", DEFAULT_MYKABU)
    out_dir = Path(args.out_dir or st.get("out_dir", DEFAULT_OUT_DIR))
    if not Path(mykabu).exists():
        sys.exit(f"mykabu.csv が見つかりません: {mykabu}")
    out_dir.mkdir(parents=True, exist_ok=True)

    df_pos = pd.read_csv(mykabu, header=None, names=["code", "shares", "purchase_date"], dtype={"code": str})
    df_pos["code"] = df_pos["code"].str.strip().str.upper()
    df_pos["purchase_date"] = pd.to_datetime(df_pos["purchase_date"])

    rows: List[Dict[str, Any]] = []
    codes = list(df_pos["code"].drop_duplicates())
    for n, code in enumerate(codes, 1):
        print(f"[{n}/{len(codes)}] {code}", end="\r", flush=True)
        try:
            splits = retry(lambda: get_ticker(code).splits)
        except Exception as e:
            print(f"警告: {code}: 分割履歴を取得できませんでした（{e}）")
            continue
        s = naive_series(splits)
        if s.empty:
            continue
        g = df_pos[df_pos["code"] == code]
        recorded = float(g["shares"].sum())
        adjusted = 0.0
        used: Dict[pd.Timestamp, float] = {}
        near = False
        for _, r in g.iterrows():
            ap = applied_splits(splits, r["purchase_date"])
            adjusted += float(r["shares"]) * split_factor(splits, r["purchase_date"])
            used.update(dict(ap))
            near = near or any(abs((d - r["purchase_date"].normalize()).days) <= 5 for d in s.index)
        if adjusted != recorded or near:
            rows.append({
                "銘柄コード": code, "記録の株数合計": recorded, "調整後の株数": adjusted,
                "適用した分割": fmt_splits(sorted(used.items())),
                "購入日が分割日の前後5日以内": "Y" if near else "",
            })
    print(" " * 40, end="\r")
    if not rows:
        print("購入後に分割があった保有銘柄は、ありませんでした。")
        return
    df = pd.DataFrame(rows)
    df.to_csv(out_dir / "portfolio_splits.csv", index=False, encoding="utf-8-sig")
    print(df.to_string(index=False))
    print(f"\n保存しました: {out_dir / 'portfolio_splits.csv'}")
    print("「調整後の株数」を、証券口座の保有株数と見比べてください。")
    print("「前後5日以内」のYは、分割日と購入日が近く、分割後の株数が正しく反映されているか判断しにくい銘柄です。")


def main() -> None:
    ap = argparse.ArgumentParser(description="mykabu.csv から portfolio_result_all.csv を作る")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("splits", help="購入後に分割があった保有銘柄を一覧にする")
    sp.add_argument("--mykabu", default=None)
    sp.add_argument("--out-dir", default=None)
    a = sub.add_parser("all", help="全銘柄の portfolio_result_all.csv を作る")
    a.add_argument("--mykabu", default=None)
    a.add_argument("--out-dir", default=None)
    a.add_argument("--compare", default=None, help="旧い portfolio_result_all.csv と比べる")
    a.add_argument("--price", choices=["Open", "Close"], default=None,
                   help="取得額に使う購入日の価格（既定: Open＝始値。settings.json の purchase_price_field でも指定可）")
    d = sub.add_parser("diagnose", help="分割後のyfinanceの挙動を確認する")
    d.add_argument("code", help="銘柄コード（例: 6368）")
    args = ap.parse_args()
    if args.cmd == "all":
        cmd_all(args)
    elif args.cmd == "splits":
        cmd_splits(args)
    else:
        diagnose(args.code.upper())


if __name__ == "__main__":
    main()

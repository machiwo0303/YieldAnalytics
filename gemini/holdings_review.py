"""
holdings_review.py
保有株を、スコア・増配率などの閾値で見直す（既存の絞り込みフィルタの逆）。
少額保有の整理（small）と、年1回のリバランス（rebalance）で、同じスクリプトを閾値のプロファイルだけ変えて使う。

結果は判断材料であり、売却を勧めるものではありません。最終判断はご自身で行ってください。
売却コスト（単元未満株の手数料）や税金（損益通算・口座区分）は、証券会社の手数料表・年間取引報告書・税務署で確認してください。

事前に（YieldAnalytics のフォルダで）:
    python sync_output.py --files weekly_scored_output.csv     # Actionsが更新したスコアを取り込む
    python portfolio_update.py all                             # 現在の評価額を作る

使い方:
    python holdings_review.py --profile small --dry-run        # まず点数の分布と、閾値ごとの該当件数を見る
    python holdings_review.py --profile small                  # 少額保有（評価額8,000円未満）の判定
    python holdings_review.py --profile rebalance              # 年1回のリバランス
    python holdings_review.py --write-profiles                 # 閾値の設定ファイル（local/sell_profiles.json）を書き出す

区分:
    売却検討      閾値に該当した（判断材料を表示）
    買い足し候補  該当なし。small では評価額が1万〜1.1万円に収まる最小の株数を計算する
    保持          該当なし（rebalance）
    保持(累進)    累進配当の銘柄（keep_progressive が true のとき）
    要確認        スコアCSVに無い、配当履歴不足、分割注意など、スコアだけで判断できない

出力（local/review/）:
    review_<プロファイル>_<日付>.csv / .md / .json
    local/history/holdings_scores_<日付>.csv に、保有銘柄のスコアを保存（来年の「前回比」に使う）
"""
from __future__ import annotations

import paths  # noqa: F401  （ルートへの移動と sys.path の準備）

import argparse
import datetime as dt
import json
import math
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

PROFILES_FILE = "local/sell_profiles.json"
DEFAULT_PORTFOLIO = "local/out/portfolio_result_all.csv"
DEFAULT_SCORED = "local/input/weekly_scored_output.csv"
DEFAULT_OUT_DIR = "local/review"
HISTORY_DIR = "local/history"

# 閾値の初期値（仮置き）。--dry-run で実際の分布を見てから、local/sell_profiles.json で調整する
DEFAULT_PROFILES: Dict[str, Dict[str, Any]] = {
    "small": {
        "description": "少額保有の整理。基準を高くして、多めに切る",
        "max_value": 8000,
        "min_total_score": 55,
        "min_dividend_score": 25,
        "min_avg_growth_rate": 0.02,
        "problem_keywords": [],
        "review_problem_keywords": ["配当履歴不足"],
        "min_hits": 1,
        "keep_progressive": False,
        "topup": {"enabled": True, "target_min": 10000, "target_max": 11000},
    },
    "rebalance": {
        "description": "年1回のリバランス。ちょっとやそっとでは売らない基準",
        "max_value": None,
        "min_total_score": 30,
        "min_dividend_score": 10,
        "min_avg_growth_rate": None,
        "problem_keywords": [],
        "review_problem_keywords": ["配当履歴不足"],
        "min_hits": 1,
        "keep_progressive": True,
        "topup": {"enabled": False},
    },
}

CATEGORY_ORDER = ["売却検討", "要確認", "買い足し候補", "保持(累進)", "保持"]


# ---------- 部品 ----------
def norm_code(symbol: Any) -> str:
    """8058.T → 8058 / 417A.T → 417A"""
    return str(symbol).strip().split(".")[0].upper()


def num(x: Any) -> Optional[float]:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) else v


def yen(v: Optional[float]) -> str:
    return f"{v:,.0f}円" if v is not None else "不明"


def pct(v: Optional[float]) -> str:
    return f"{v:.1%}" if v is not None else "不明"


def load_profile(name: str) -> Dict[str, Any]:
    base = dict(DEFAULT_PROFILES.get(name, {}))
    p = Path(PROFILES_FILE)
    if p.exists():
        try:
            user = json.loads(p.read_text(encoding="utf-8")).get(name)
        except json.JSONDecodeError as e:
            sys.exit(f"{PROFILES_FILE} のJSONが壊れています: {e}")
        if user:
            base.update(user)
    elif name in DEFAULT_PROFILES:
        print(f"（{PROFILES_FILE} が無いので、初期値を使います。--write-profiles で書き出せます）")
    if not base:
        sys.exit(f"プロファイル「{name}」がありません（{PROFILES_FILE} に追加するか、small / rebalance を指定してください）")
    return base


def write_profiles() -> None:
    p = Path(PROFILES_FILE)
    if p.exists():
        sys.exit(f"{PROFILES_FILE} がすでにあります。上書きしないので、手で編集してください")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(DEFAULT_PROFILES, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"書き出しました: {PROFILES_FILE}（閾値は仮置きです。--dry-run の結果を見て調整してください）")


def load_portfolio(path: str) -> pd.DataFrame:
    if not Path(path).exists():
        sys.exit(f"{path} がありません。先に python portfolio_update.py all を実行してください")
    df = pd.read_csv(path, dtype={"銘柄コード": str}, encoding="utf-8-sig")
    df = df[df["銘柄コード"].astype(str).str.strip() != "合計"].copy()
    df["code"] = df["銘柄コード"].map(norm_code)
    if "分割注意" not in df.columns:
        df["分割注意"] = ""
    return df.reset_index(drop=True)


def load_scored(path: str) -> pd.DataFrame:
    if not Path(path).exists():
        sys.exit(f"{path} がありません。先に python sync_output.py --files weekly_scored_output.csv を実行してください")
    df = pd.read_csv(path, dtype={"Symbol": str}, encoding="utf-8-sig")
    missing = [c for c in ("Symbol", "TotalScore") if c not in df.columns]
    if missing:
        sys.exit(f"{path} に必要な列がありません: {missing}（実際の列: {list(df.columns)}）")
    df["code"] = df["Symbol"].map(norm_code)
    return df.drop_duplicates("code", keep="last").set_index("code")


def build_facts(p: pd.Series, sc: Optional[pd.Series]) -> Dict[str, Any]:
    g = (lambda k: sc.get(k) if sc is not None else None)  # noqa: E731
    cum = g("CumulativeDividend")
    return {
        "code": p["code"],
        "name": str(g("Company") or ""),
        "shares": num(p.get("購入株数")),
        "price": num(p.get("現在株価")),
        "value": num(p.get("評価額")),
        "cost": num(p.get("取得額")),
        "profit": num(p.get("損益")),
        "profit_rate": num(p.get("損益率")),
        "split_flag": str(p.get("分割注意") or "").strip().upper() == "Y",
        "in_scored": sc is not None,
        "total": num(g("TotalScore")),
        "div": num(g("DividendScore")),
        "fin": num(g("FinancialScore")),
        "prof": num(g("ProfitScore")),
        "growth": num(g("AvgGrowthRate")),
        "progressive": isinstance(cum, str) and "累進" in cum,
        "problem": str(g("Problem") or "") if (sc is not None and pd.notna(g("Problem"))) else "",
    }


def judge(f: Dict[str, Any], prof: Dict[str, Any]) -> Dict[str, Any]:
    """閾値に照らして区分を決める"""
    hits: List[str] = []
    review: List[str] = []
    notes: List[str] = []

    if not f["in_scored"]:
        review.append("スコアCSVに銘柄がありません（取得データの欠損、または対象外）")
    elif f["total"] is None:
        review.append("総合点が空です")
    else:
        for kw in prof.get("review_problem_keywords", []):
            if kw in f["problem"]:
                review.append(f"Problem に「{kw}」: スコアが実力より低く出ている可能性があります")

    if f["in_scored"] and f["total"] is not None:
        if prof.get("min_total_score") is not None and f["total"] < prof["min_total_score"]:
            hits.append(f"総合点 {f['total']:.0f} < {prof['min_total_score']}")
        if prof.get("min_dividend_score") is not None and f["div"] is not None and f["div"] < prof["min_dividend_score"]:
            hits.append(f"配当スコア {f['div']:.0f} < {prof['min_dividend_score']}")
        if prof.get("min_avg_growth_rate") is not None:
            if f["growth"] is None:
                notes.append("増配率のデータがありません（この条件は判定していません）")
            elif f["growth"] < prof["min_avg_growth_rate"]:
                hits.append(f"増配率 {pct(f['growth'])} < {pct(prof['min_avg_growth_rate'])}")
        for kw in prof.get("problem_keywords", []):
            if kw in f["problem"]:
                hits.append(f"減点要素「{kw}」")

    if review:
        category = "要確認"
    elif prof.get("keep_progressive") and f["progressive"]:
        category = "保持(累進)"
    elif len(hits) >= prof.get("min_hits", 1):
        if f["split_flag"]:
            category = "要確認"
            review.append("分割注意: スコアの配当関連の項目が、株式分割の影響を受けている可能性があります（該当条件は参考）")
        else:
            category = "売却検討"
    else:
        category = "買い足し候補" if prof.get("topup", {}).get("enabled") else "保持"
    return {"category": category, "hits": hits, "review": review, "notes": notes}


def calc_topup(value: Optional[float], price: Optional[float], lo: float, hi: float) -> Dict[str, Any]:
    """評価額が lo 以上 hi 以下になる最小の買い足し株数"""
    if value is None or not price or price <= 0:
        return {"qty": None, "note": "評価額または株価が不明で計算できません"}
    n = max(1, math.ceil((lo - value) / price))
    after = value + n * price
    if after <= hi:
        return {"qty": n, "add": n * price, "after": after, "note": ""}
    return {"qty": None, "add": n * price, "after": after,
            "note": f"{yen(lo)}〜{yen(hi)}に収まる株数がありません（{n}株で買い足し後 {yen(after)}）"}


# ---------- 出力 ----------
def print_dry_run(facts: List[Dict[str, Any]], prof: Dict[str, Any]) -> None:
    mv = prof.get("max_value")
    in_scope = [f for f in facts if (mv is None or f["value"] is None or f["value"] < mv)]
    print(f"保有 {len(facts)}銘柄 / 対象（評価額が{yen(mv)}未満）{len(in_scope)}銘柄 / スコアCSVに無い {sum(not f['in_scored'] for f in facts)}銘柄")

    scored = sorted([f for f in facts if f["total"] is not None], key=lambda x: x["total"])
    print("\n[スコアの低い順（全保有）]")
    rows = [{
        "コード": f["code"], "銘柄名": f["name"][:12], "評価額": f["value"], "総合": f["total"], "配当": f["div"],
        "財務": f["fin"], "収益": f["prof"], "増配率": f["growth"], "累進": "○" if f["progressive"] else "",
        "分割": "Y" if f["split_flag"] else "", "対象": "○" if f in in_scope else "", "Problem": f["problem"][:40],
    } for f in scored]
    print(pd.DataFrame(rows).to_string(index=False))

    print("\n[Problem列の語と件数（減点要素の候補）]")
    tokens = Counter()
    for f in facts:
        for t in [x.strip() for x in f["problem"].split("/") if x.strip()]:
            tokens[t] += 1
    for t, n in tokens.most_common():
        print(f"  {n:>3}件  {t}")
    if not tokens:
        print("  なし")

    print("\n[閾値ごとの該当件数]  （「この値未満」を切る場合の銘柄数）")
    for label, group in (("対象のみ", in_scope), ("全保有", facts)):
        print(f"  <{label}: {len(group)}銘柄>")
        for key, name, grid in (("total", "総合点", [30, 40, 50, 60, 70]), ("div", "配当スコア", [10, 20, 25, 30, 35]),
                                ("growth", "増配率", [0.0, 0.01, 0.02, 0.03, 0.05])):
            vals = [f[key] for f in group if f[key] is not None]
            cells = " / ".join(f"{g:g}未満 {sum(v < g for v in vals)}件" for g in grid)
            print(f"    {name}: {cells}   （データなし {len(group) - len(vals)}件）")
    print("\n現在の閾値:", {k: prof.get(k) for k in ("min_total_score", "min_dividend_score", "min_avg_growth_rate", "min_hits")})
    print("閾値を決めたら local/sell_profiles.json を編集して、--dry-run なしで実行してください。")


def build_markdown(profile_name: str, prof: Dict[str, Any], items: List[Dict[str, Any]], n_total: int,
                   n_scope: int, tomorrow: str) -> str:
    L: List[str] = [f"# 保有株の見直し（{profile_name}） {dt.date.today():%Y-%m-%d}", "",
                    "> これは判断材料です。売却を勧めるものではなく、最終判断はご自身で行ってください。", "",
                    f"- {prof.get('description', '')}",
                    f"- 閾値: 総合点 {prof.get('min_total_score')} 未満 / 配当スコア {prof.get('min_dividend_score')} 未満 / "
                    f"増配率 {prof.get('min_avg_growth_rate')} 未満（{prof.get('min_hits', 1)}個以上で該当）",
                    f"- 対象: 保有{n_total}銘柄のうち{n_scope}銘柄" + (f"（評価額 {yen(prof['max_value'])} 未満）" if prof.get("max_value") else ""),
                    "- 区分の件数: " + " / ".join(f"{c} {sum(i['category'] == c for i in items)}件" for c in CATEGORY_ORDER
                                                 if any(i['category'] == c for i in items)), ""]

    def table(rows: List[Dict[str, Any]], cols: List[tuple]) -> List[str]:
        out = ["| " + " | ".join(c[0] for c in cols) + " |", "|" + "---|" * len(cols)]
        for r in rows:
            out.append("| " + " | ".join(str(c[1](r)) for c in cols) + " |")
        return out + [""]

    base_cols = [("コード", lambda r: r["code"]), ("銘柄名", lambda r: r["name"]), ("株数", lambda r: f"{r['shares']:g}" if r["shares"] is not None else "不明"),
                 ("評価額", lambda r: yen(r["value"])), ("取得額", lambda r: yen(r["cost"])), ("損益", lambda r: yen(r["profit"])),
                 ("損益率", lambda r: pct(r["profit_rate"]))]
    score_cols = [("総合", lambda r: f"{r['total']:.0f}" if r["total"] is not None else "-"), ("配当", lambda r: f"{r['div']:.0f}" if r["div"] is not None else "-"),
                  ("増配率", lambda r: pct(r["growth"]))]

    sell = [i for i in items if i["category"] == "売却検討"]
    L += ["## ■ 売却検討（閾値に該当）", ""]
    if sell:
        L += table(sell, base_cols + score_cols + [("該当条件", lambda r: " / ".join(r["hits"])), ("Problem", lambda r: r["problem"][:60])])
        L += ["売却を検討する場合の確認先:",
              "- 単元未満株の売却コスト: 証券会社の手数料表",
              "- 損益の扱い（損益通算・口座区分）と税金: 証券会社の年間取引報告書、または税務署", ""]
    else:
        L += ["該当なし", ""]

    buy = [i for i in items if i["category"] == "買い足し候補"]
    if prof.get("topup", {}).get("enabled"):
        L += ["## ■ 買い足し候補（閾値に該当せず、評価額を1万円前後に揃える場合）", ""]
        if buy:
            L += table(buy, base_cols + score_cols + [("現在株価", lambda r: yen(r["price"])),
                                                       ("買い足し数量", lambda r: r["topup"].get("qty") if r["topup"].get("qty") else "-"),
                                                       ("追加購入額", lambda r: yen(r["topup"].get("add"))),
                                                       ("買い足し後評価額", lambda r: yen(r["topup"].get("after"))),
                                                       ("備考", lambda r: r["topup"].get("note", ""))])
            ok = [i for i in buy if i["topup"].get("qty")]
            L += [f"小計（買い足し数量 × 現在株価）: {yen(sum(i['topup']['add'] for i in ok))}", "",
                  "Excel書き出し用表（購入日は実際の約定日に合わせて直してください）:", "", "|証券コード|買い足し数量|日付|", "|---|---|---|"]
            L += [f"|{i['code']}|{i['topup']['qty']}|{tomorrow}|" for i in ok] + [""]
        else:
            L += ["該当なし", ""]

    keep = [i for i in items if i["category"] in ("保持", "保持(累進)")]
    if keep:
        L += ["## ■ 保持", ""]
        L += table(keep, base_cols[:2] + base_cols[3:4] + score_cols + [("区分", lambda r: r["category"])])

    rev = [i for i in items if i["category"] == "要確認"]
    L += ["## ■ 要確認（スコアだけでは判断できない）", ""]
    if rev:
        L += table(rev, base_cols[:2] + base_cols[3:4] + score_cols +
                   [("理由", lambda r: " / ".join(r["review"])), ("参考: 該当条件", lambda r: " / ".join(r["hits"]))])
    else:
        L += ["該当なし", ""]
    return "\n".join(L)


# ---------- 本体 ----------
def main() -> None:
    ap = argparse.ArgumentParser(description="保有株の見直し（スコア・増配率の閾値）")
    ap.add_argument("--profile", default="small", help="small（少額保有の整理）/ rebalance（年1回）/ 自作のプロファイル名")
    ap.add_argument("--portfolio", default=DEFAULT_PORTFOLIO, help="portfolio_update.py all の出力")
    ap.add_argument("--scored", default=DEFAULT_SCORED, help="sync_output.py で取り込んだスコアCSV")
    ap.add_argument("--out-dir", default=DEFAULT_OUT_DIR)
    ap.add_argument("--dry-run", action="store_true", help="判定せず、点数の分布と閾値ごとの該当件数だけを出す")
    ap.add_argument("--write-profiles", action="store_true", help=f"閾値の設定ファイル（{PROFILES_FILE}）を書き出す")
    ap.add_argument("--date", default=None, help="Excel用表の日付（YYYY/MM/DD）。省略時は明日")
    ap.add_argument("--no-snapshot", action="store_true", help="スコアの保存（local/history/）をしない")
    args = ap.parse_args()

    if args.write_profiles:
        write_profiles()
        return

    prof = load_profile(args.profile)
    pf = load_portfolio(args.portfolio)
    sc = load_scored(args.scored)

    facts = [build_facts(p, sc.loc[p["code"]] if p["code"] in sc.index else None) for _, p in pf.iterrows()]

    if not args.no_snapshot:
        hist = Path(HISTORY_DIR)
        hist.mkdir(parents=True, exist_ok=True)
        pd.DataFrame([{"code": f["code"], "name": f["name"], "value": f["value"], "TotalScore": f["total"], "DividendScore": f["div"],
                       "FinancialScore": f["fin"], "ProfitScore": f["prof"], "AvgGrowthRate": f["growth"],
                       "累進": "累進" if f["progressive"] else "", "Problem": f["problem"]} for f in facts]
                      ).to_csv(hist / f"holdings_scores_{dt.date.today():%Y%m%d}.csv", index=False, encoding="utf-8-sig")

    if args.dry_run:
        print_dry_run(facts, prof)
        return

    mv = prof.get("max_value")
    items: List[Dict[str, Any]] = []
    for f in facts:
        if mv is not None and f["value"] is not None and f["value"] >= mv:
            continue  # 評価額が基準以上（値上がりして大きい銘柄）は対象外
        r = judge(f, prof)
        if mv is not None and f["value"] is None:
            r["category"] = "要確認"
            r["review"].append("評価額を取得できず、対象かどうか判断できません")
        item = {**f, **r, "topup": {}}
        if item["category"] == "買い足し候補":
            tp = prof.get("topup", {})
            item["topup"] = calc_topup(f["value"], f["price"], tp.get("target_min", 10000), tp.get("target_max", 11000))
        items.append(item)

    items.sort(key=lambda i: (CATEGORY_ORDER.index(i["category"]), i["value"] if i["value"] is not None else 0))
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"review_{args.profile}_{dt.date.today():%Y%m%d}"
    tomorrow = args.date or (dt.date.today() + dt.timedelta(days=1)).strftime("%Y/%m/%d")

    md = build_markdown(args.profile, prof, items, len(facts), len(items), tomorrow)
    (out_dir / f"{stem}.md").write_text(md, encoding="utf-8")
    (out_dir / f"{stem}.json").write_text(json.dumps({"profile": args.profile, "params": prof, "items": items},
                                                      ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    pd.DataFrame([{
        "コード": i["code"], "銘柄名": i["name"], "区分": i["category"], "株数": i["shares"], "現在株価": i["price"], "評価額": i["value"],
        "取得額": i["cost"], "損益": i["profit"], "損益率": i["profit_rate"], "総合点": i["total"], "配当点": i["div"], "財務点": i["fin"],
        "収益点": i["prof"], "増配率": i["growth"], "累進": "○" if i["progressive"] else "", "分割注意": "Y" if i["split_flag"] else "",
        "該当条件": " / ".join(i["hits"]), "要確認の理由": " / ".join(i["review"]), "Problem": i["problem"],
        "買い足し数量": i["topup"].get("qty"), "追加購入額": i["topup"].get("add"), "買い足し後評価額": i["topup"].get("after"),
        "備考": i["topup"].get("note", ""),
    } for i in items]).to_csv(out_dir / f"{stem}.csv", index=False, encoding="utf-8-sig")

    counts = Counter(i["category"] for i in items)
    print(f"対象 {len(items)}銘柄 / 保有 {len(facts)}銘柄: " + " / ".join(f"{c} {counts[c]}件" for c in CATEGORY_ORDER if counts[c]))
    print(f"保存しました: {out_dir / (stem + '.md')} , .csv , .json")


if __name__ == "__main__":
    main()

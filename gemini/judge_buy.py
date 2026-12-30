"""
judge_buy.py
購入判定（STEP1・STEP2）を、Gemini（URL context）で行う。

使い方:
    python gemini/judge_buy.py local/input/weekly_filtered_output.csv                 # MonthlyPick=Y を全件
    python gemini/judge_buy.py local/input/weekly_filtered_output.csv --limit 3       # 先頭3件だけ試す
    python gemini/judge_buy.py local/input/weekly_filtered_output.csv --model gemini-3.6-flash --force

出力（既定は gemini/output/judge/）:
    judge_result_YYYYMM.json  : 判定結果（calc_buy_qty.py が読む）
    judge_summary_YYYYMM.csv  : 人が見る一覧（Excelで開ける）
    cache_YYYYMM/{code}.json  : 銘柄ごとのGemini出力。再実行時は再利用する（--force で作り直し）

役割分担:
    Gemini : 配当などの事実の抽出と、成長性・総合分析の判断
    Python : 利回り・減配の計算と、枠（高配当枠／特別枠／除外／要確認）の分類
"""
from __future__ import annotations

import paths  # noqa: F401  （ルートへの移動と sys.path の準備）

import argparse
import datetime as dt
import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

import buy_config as C
import llm_client
from judge_prompt import BuyJudgment, build_prompt, yahoo_urls


def norm_code(symbol: Any) -> str:
    """8058.T → 8058 / 417A.T → 417A"""
    return str(symbol).strip().split(".")[0].upper()


@dataclass
class Decision:
    frame: str                       # 高配当枠 / 特別枠 / 除外 / 要確認
    rating: Optional[str] = None
    reasons: List[str] = field(default_factory=list)
    cut_pass: bool = False           # 減配だが通過
    undecided_pass: bool = False     # 配当未定だが通過
    calc_yield: Optional[float] = None
    is_cut: bool = False


def _special_ok(j: BuyJudgment) -> bool:
    s = j.special
    return bool(s.doubles_in_5_10y and s.period and s.reason and len(s.evidence_numbers) >= 1)


def _special_dividend_suspect(j: BuyJudgment) -> Optional[str]:
    """前期の配当が、その前の実績の2倍以上に突出し、予想がその前の水準に近いとき、特別配当を含む可能性を知らせる。"""
    prev = j.previous_ordinary_dividend_yen
    fc = j.latest_dividend_forecast_yen
    actuals = [h.annual_dividend_yen for h in j.dividend_history
               if not h.is_forecast and h.annual_dividend_yen is not None]
    if prev is None or fc is None or len(actuals) < 2:
        return None
    # actuals は新しい順。先頭が前期、残りがその前
    before = [a for a in actuals[1:] if a > 0]
    if not before:
        return None
    base = max(before)
    if prev >= 2 * base and fc >= 0.9 * base:
        return (f"前期の配当{prev:g}円が、その前の実績（最大{base:g}円）の2倍以上に突出しており、"
                f"特別配当・記念配当を含む可能性がある（予想{fc:g}円は従来水準）。決算短信などで普通配当を確認")
    return None


def classify(j: BuyJudgment, price: float, url_ok: bool = True) -> Decision:
    """STEP1：除外判断と枠の分類（makeprompt.py の①〜④と同じルール）"""
    prev = j.previous_ordinary_dividend_yen
    fc = j.latest_dividend_forecast_yen
    y = prev / price if (prev is not None and price and price > 0) else None
    is_cut = prev is not None and fc is not None and fc < prev - 0.005  # 1円でも減少（小数の誤差は除く）
    d = Decision(frame="除外", rating=j.analysis.rating, calc_yield=y, is_cut=is_cut)

    if not url_ok or j.unreadable_pages:
        d.frame = "要確認"
        d.reasons.append("URLを読めなかった: " + (", ".join(j.unreadable_pages) or "取得結果が成功になっていない"))
        return d

    # ① 成長が見込みにくい
    if j.growth_hard_to_expect:
        d.reasons.append("① 長期投資の観点で、今後の成長が見込みにくい")
        return d

    # 配当未定・非開示は、減配とは扱わない
    if fc is None:
        status = j.forecast_status or "不明"
        if j.dividend_sustainable is True:
            d.undecided_pass = True
            d.reasons.append(f"配当予想が{status}だが、配当を維持できる見込み（配当未定だが通過）")
        else:
            d.reasons.append(f"配当予想が{status}で、配当を維持できる見込みを確認できない")
            return d

    # ② 減配（ただし、前期が特別配当で突出していた可能性があるときは、除外せず要確認）
    if is_cut:
        suspect = _special_dividend_suspect(j)
        if suspect:
            d.frame = "要確認"
            d.reasons.append(suspect)
            return d
        if j.large_growth_expected:
            d.cut_pass = True
            d.reasons.append(f"減配（前期{prev:g}円→予想{fc:g}円）だが、大きな成長が見込める（減配だが通過）")
        else:
            d.reasons.append(f"② 減配（前期{prev:g}円→予想{fc:g}円）で、大きな成長は見込めない")
            return d

    # 利回りを計算できない場合は、除外せず要確認
    if y is None:
        d.frame = "要確認"
        d.reasons.append("前期の普通配当が不明で、利回りを計算できない")
        return d

    # ③ 利回り3%以下
    if y <= C.YIELD_LOW and not j.large_growth_expected:
        d.reasons.append(f"③ 利回り{y:.2%}が{C.YIELD_LOW:.1%}以下で、大きな成長は見込めない")
        return d

    # ④ 利回り2.5%以下
    if y <= C.YIELD_SPECIAL_MAX:
        if _special_ok(j):
            d.frame = "特別枠"
            d.reasons.append(f"利回り{y:.2%}だが、株価2倍以上の根拠あり（{j.special.period}）: {j.special.reason}")
        else:
            d.reasons.append(f"④ 利回り{y:.2%}が{C.YIELD_SPECIAL_MAX:.1%}以下で、特別枠の根拠が弱い")
        return d

    d.frame = "高配当枠"
    d.reasons.append(f"利回り{y:.2%}（前期の普通配当{prev:g}円 ÷ 株価{price:g}円）")
    return d


def finalize_rating(d: Decision) -> None:
    """「減配だが通過」「配当未定だが通過」は、総合評価をCにする（Cが上限）"""
    if d.frame in ("高配当枠", "特別枠") and (d.cut_pass or d.undecided_pass):
        d.rating = "C"


def url_statuses(url_status: Any) -> Dict[str, str]:
    """llm_client の url_status から、{URL: status} を取り出す"""
    out: Dict[str, str] = {}

    def walk(o: Any) -> None:
        if isinstance(o, dict):
            if "url" in o and "status" in o:
                out[str(o["url"])] = str(o["status"]).lower()
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(url_status)
    return out


def _num(v: Any) -> Optional[float]:
    return float(v) if v is not None and pd.notna(v) else None


def make_item(row: Any, code: str, symbol: str, price: float, tool_yield: Optional[float],
              j: Optional[BuyJudgment], d: Decision, url_ok: bool, meta: Dict[str, Any]) -> Dict[str, Any]:
    gap = None
    if tool_yield is not None and d.calc_yield is not None:
        gap = round(tool_yield - d.calc_yield, 4)
    return {
        "code": code,
        "symbol": symbol,
        "company": (j.company_name if j and j.company_name else str(row.get("Company", ""))),
        "sector": str(row.get("SectorJP", "")),
        "price": price,
        "signal": str(row.get("BuySignal", "")) if pd.notna(row.get("BuySignal", None)) else "",
        "tool_yield": tool_yield,
        "calc_yield": d.calc_yield,
        "yield_gap": gap,
        "frame": d.frame,
        "rating": d.rating,
        "reasons": d.reasons,
        "cut_pass": d.cut_pass,
        "undecided_pass": d.undecided_pass,
        "url_ok": url_ok,
        "meta": meta,
        "judgment": j.model_dump() if j else None,
    }


def write_outputs(items: List[Dict[str, Any]], out_dir: Path, ym: str, model: str, note: Optional[str]) -> None:
    result = {
        "generated": dt.datetime.now().isoformat(timespec="seconds"),
        "model": model,
        "note": note,
        "items": items,
    }
    (out_dir / f"judge_result_{ym}.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    rows = []
    for it in items:
        j = it.get("judgment") or {}
        rows.append({
            "コード": it["code"], "銘柄名": it["company"], "枠": it["frame"], "評価": it["rating"],
            "株価": it["price"], "買いシグナル": it["signal"],
            "ツール利回り": it["tool_yield"], "再計算利回り": it["calc_yield"], "差": it["yield_gap"],
            "前期普通配当": j.get("previous_ordinary_dividend_yen"), "配当予想": j.get("latest_dividend_forecast_yen"),
            "減配": it["cut_pass"] or any("② 減配" in r for r in it["reasons"]),
            "理由": " / ".join(it["reasons"]),
        })
    pd.DataFrame(rows).to_csv(out_dir / f"judge_summary_{ym}.csv", index=False, encoding="utf-8-sig")


def main() -> None:
    ap = argparse.ArgumentParser(description="購入判定（Gemini URL context）")
    ap.add_argument("csv_file", help="絞り込み結果のCSV（MonthlyPick列があるもの）")
    ap.add_argument("--limit", type=int, default=None, help="先頭N件だけ判定する（試し用）")
    ap.add_argument("--model", default=None, help=f"モデル名（既定: {llm_client.DEFAULT_MODEL}）")
    ap.add_argument("--out-dir", default="gemini/output/judge")
    ap.add_argument("--force", action="store_true", help="キャッシュを使わず、判定をやり直す")
    args = ap.parse_args()

    if not (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")):
        sys.exit("環境変数 GEMINI_API_KEY が設定されていません。Git Bash: export GEMINI_API_KEY=... / "
                 "PowerShell: $env:GEMINI_API_KEY=\"...\" / cmd: set GEMINI_API_KEY=...")
    df = pd.read_csv(args.csv_file, dtype={"Symbol": str})
    if "MonthlyPick" not in df.columns:
        sys.exit("MonthlyPick 列がありません。新しい絞り込み結果のCSVを指定してください。")
    df = df[df["MonthlyPick"] == "Y"]
    if df.empty:
        sys.exit("MonthlyPick=Y の銘柄がありません。")
    if args.limit:
        df = df.head(args.limit)

    model = args.model or llm_client.DEFAULT_MODEL
    ym = dt.date.today().strftime("%Y%m")
    out_dir = Path(args.out_dir)
    cache_dir = out_dir / f"cache_{ym}"
    cache_dir.mkdir(parents=True, exist_ok=True)

    items: List[Dict[str, Any]] = []
    stop_note: Optional[str] = None
    total = len(df)

    for i, (_, row) in enumerate(df.iterrows(), 1):
        symbol = str(row["Symbol"])
        code = norm_code(symbol)
        price = _num(row.get("CurrentPrice")) or 0.0
        tool_yield = _num(row.get("DividendYield"))
        urls = yahoo_urls(symbol)
        cache_file = cache_dir / f"{code}.json"
        print(f"[{i}/{total}] {code} {row.get('Company', '')}", end=" ", flush=True)

        j: Optional[BuyJudgment] = None
        url_ok = False
        meta: Dict[str, Any] = {}

        if cache_file.exists() and not args.force:
            try:
                data = json.loads(cache_file.read_text(encoding="utf-8"))
                j = BuyJudgment.model_validate(data["judgment"])
                url_ok = bool(data["url_ok"])
                meta = data.get("meta", {})
                print("（キャッシュを使用）")
            except Exception:
                j = None  # スキーマが変わった等。作り直す

        if j is None:
            prompt = build_prompt(symbol, str(row.get("SectorJP", "")), price, tool_yield, str(row.get("SplitFlag", "")))
            try:
                r = llm_client.generate_json(prompt, BuyJudgment, model=model, use_url_context=True)
            except RuntimeError as e:
                msg = str(e)
                print(f"失敗: {msg[:120]}")
                d = Decision(frame="要確認", reasons=[f"LLM呼び出しに失敗: {msg[:200]}"])
                items.append(make_item(row, code, symbol, price, tool_yield, None, d, False, {}))
                if "1日あたりの上限" in msg:
                    stop_note = "1日あたりの上限に達したため中断。キャッシュ済みの銘柄はそのままなので、日付が変わってから同じコマンドで続きを実行してください"
                    break
                continue
            j = r.parsed
            statuses = url_statuses(r.url_status)
            url_ok = sum("success" in s for s in statuses.values()) >= len(urls)
            meta = {"model": r.model, "elapsed_sec": r.elapsed_sec, "attempts": r.attempts,
                    "usage": r.usage, "url_status": statuses}
            cache_file.write_text(json.dumps(
                {"judgment": j.model_dump(), "url_ok": url_ok, "meta": meta,
                 "created": dt.datetime.now().isoformat(timespec="seconds")},
                ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"{r.elapsed_sec}秒")

        d = classify(j, price, url_ok)
        finalize_rating(d)
        print(f"    → {d.frame}（{d.rating}）: {' / '.join(d.reasons)[:100]}")
        items.append(make_item(row, code, symbol, price, tool_yield, j, d, url_ok, meta))

    write_outputs(items, out_dir, ym, model, stop_note)

    counts: Dict[str, int] = {}
    for it in items:
        counts[it["frame"]] = counts.get(it["frame"], 0) + 1
    print("\n結果: " + " / ".join(f"{k} {v}件" for k, v in counts.items()))
    print(f"保存先: {out_dir}/judge_result_{ym}.json , judge_summary_{ym}.csv")
    if stop_note:
        print(stop_note)
    gaps = [it for it in items if it.get("yield_gap") is not None and abs(it["yield_gap"]) >= 0.01]
    if gaps:
        print("\n注意: ツール算出の利回りと再計算の利回りが1ポイント以上ずれた銘柄（記念配当・株式分割の影響の可能性）")
        for it in gaps:
            print(f"  {it['code']} {it['company']}: ツール{it['tool_yield']:.2%} / 再計算{it['calc_yield']:.2%}")


if __name__ == "__main__":
    main()

"""
calc_buy_qty.py
買い足し数量の試算（STEP3）と、結果の表の作成（STEP4）。LLMは使わず、Pythonで計算する。

使い方:
    python gemini/calc_buy_qty.py gemini/output/judge/judge_result_202612.json local/out/portfolio_result_all.csv

出力: 判定結果JSONと同じフォルダに purchase_plan_YYYYMM.md

計算ルール（makeprompt.py のSTEP3と同じ）:
    現在評価額 = 現在株価 × 現在保有株数（保有株数は portfolio_result_all.csv の「購入株数」列）
    買い足し数量 = 「基本額（最大額）」と「買い足し後評価額の上限（許容値含む）」のどちらも超えない最大の整数
    ・高配当枠 : 基本額 = 基本額 × 買いシグナル倍率。上限 = 評価ランク別の上限
    ・特別枠   : 基本額 = 基本額（倍率なし）。上限 = 特別枠の上限（評価に関わらず）
    ・減配だが通過／配当未定だが通過 : 基本額 = 基本額（倍率なし）。評価はCにしてある
    ・現在評価額がすでに上限を超えている場合は0（売りの調整はしない）

購入量の決め方は buy_config.PURCHASE_MODE で切り替える（--mode で上書き可）:
    "balance"（底上げ方式）
        高配当枠 : 月予算（BUDGET_HIGH_DIV）の範囲で、買い足し後の評価額がいちばん低い銘柄に1株ずつ配る
                   （保有0株が最優先。同順位は証券コードの文字列順）。
                   銘柄は、買い足し後が上限（許容込み）を超えるか、1株が残予算に収まらなくなったら止まる。
                   上限を使い切って予算が余っても、無理に使わない。
                   減配／配当未定だが通過 は評価Cとして扱い（Gemini側の評価に頼らずここでも強制）、
                   上限 = min(C上限（許容込み）, 現在評価額 + 基本額×MAX_RATIO)
        特別枠   : 予算の外。購入額 ≤ 基本額×MAX_RATIO かつ 買い足し後 ≤ 特別枠上限（許容込み）の最大株数
    "fixed"（従来方式）: 銘柄ごとに 基本額 × シグナル倍率 で計算
"""
from __future__ import annotations

import paths  # noqa: F401  （ルートへの移動と sys.path の準備）

import argparse
import datetime as dt
import heapq
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

import buy_config as C


def norm_code(symbol: Any) -> str:
    return str(symbol).strip().split(".")[0].upper()


def load_holdings(path: str) -> Dict[str, int]:
    df = pd.read_csv(path, dtype={"銘柄コード": str})
    holdings: Dict[str, int] = {}
    for _, r in df.iterrows():
        code = norm_code(r["銘柄コード"])
        if code in ("", "合計", "NAN"):
            continue
        holdings[code] = int(r["購入株数"])
    return holdings


def calc_qty(frame: str, rating: str, price: float, current_value: float, signal: str,
             cut_pass: bool = False, undecided_pass: bool = False) -> int:
    if not price or price <= 0:
        return 0
    if frame == "特別枠":
        base = C.BASE_AMOUNT
        cap = C.SPECIAL_CAP
    else:
        mult = C.SIGNAL_MULTIPLIER.get((signal or "").replace("○", "〇"), 1.0)
        base = C.BASE_AMOUNT if (cut_pass or undecided_pass) else C.BASE_AMOUNT * mult
        cap = C.RATING_CAP.get(rating or "C", C.RATING_CAP["C"])
    base_max = int(round(base * C.MAX_RATIO))
    cap_allow = int(round(cap * C.CAP_ALLOW_RATIO))
    room = min(base_max, cap_allow - current_value)
    return max(0, math.floor(room / price))


# ===== 底上げ方式 =====
@dataclass
class Item:
    code: str
    price: float
    held: int
    rating: str
    conditional: bool = False      # 減配だが通過／配当未定だが通過
    special: bool = False          # 特別枠
    signal: str = ""               # 買いシグナル（fixed モードのみ使用）

    @property
    def price_ok(self) -> bool:
        return isinstance(self.price, (int, float)) and math.isfinite(self.price) and self.price > 0

    @property
    def value(self) -> float:
        return self.price * self.held if self.price_ok else 0.0


def effective_rating(it: Item) -> str:
    """条件付き通過は、Geminiの評価に関わらずC。未知の評価もC扱い。"""
    if it.conditional:
        return "C"
    return it.rating if it.rating in C.RATING_CAP else "C"


def ceiling(it: Item) -> float:
    """買い足し後の評価額の上限（許容値込み）。"""
    if it.special:
        return round(C.SPECIAL_CAP * C.CAP_ALLOW_RATIO)
    cap = round(C.RATING_CAP[effective_rating(it)] * C.CAP_ALLOW_RATIO)
    if it.conditional:
        cap = min(cap, it.value + round(C.BASE_AMOUNT * C.MAX_RATIO))
    return cap


def stop_reason(it: Item, qty: int, spent: float, budget: float) -> str:
    if not it.price_ok:
        return "株価不明"
    if it.value > ceiling(it) + 1e-9:
        return "上限超過（買い足しなし）"
    if it.value + (qty + 1) * it.price > ceiling(it) + 1e-9:
        return "上限到達"
    if spent + it.price > budget + 1e-9:
        return "残予算不足"
    return ""


def allocate_high_div(items: List[Item], budget: float = None) -> Tuple[Dict[str, int], float, Dict[str, str]]:
    """予算内で、買い足し後の評価額が最も低い銘柄に1株ずつ配る。(数量, 使用額, 停止理由) を返す。"""
    budget = C.BUDGET_HIGH_DIV if budget is None else budget
    by_code = {it.code: it for it in items}
    qty = {it.code: 0 for it in items}
    cur = {it.code: it.value for it in items}
    # 株価が不明（0・NaN）の銘柄は配らない（無限ループ防止）
    heap = [(cur[c], c) for c, it in by_code.items() if it.price_ok]
    heapq.heapify(heap)
    spent = 0.0
    while heap:
        v, c = heapq.heappop(heap)
        it = by_code[c]
        if v + it.price > ceiling(it) + 1e-9 or spent + it.price > budget + 1e-9:
            continue   # この銘柄はここで止まる（再投入しない）
        qty[c] += 1
        spent += it.price
        cur[c] = v + it.price
        heapq.heappush(heap, (cur[c], c))
    reasons = {c: stop_reason(it, qty[c], spent, budget) for c, it in by_code.items()}
    return qty, spent, reasons


def special_qty(it: Item) -> int:
    """特別枠：購入額 ≤ 基本額×MAX_RATIO かつ 買い足し後 ≤ 上限（許容込み）の最大株数。"""
    if not it.price_ok:
        return 0
    room = min(round(C.BASE_AMOUNT * C.MAX_RATIO), ceiling(it) - it.value)
    return max(0, int(math.floor(room / it.price + 1e-9)))


def fmt(n: float) -> str:
    if n is None or not math.isfinite(n):
        return "不明"
    return f"{int(round(n)):,}"


def frame_section(title: str, rows: List[Dict[str, Any]], tomorrow: str,
                  budget: Optional[float] = None) -> Tuple[str, int]:
    """budget を渡すと、小計の下に「予算／使用額／残額」の行を出す（底上げ方式の高配当枠）。"""
    lines = [f"## ■ {title}", ""]
    if not rows:
        lines += ["該当なし", ""]
        return "\n".join(lines), 0
    lines += ["### (1) 買い足し試算表", "",
              "| 銘柄コード | 銘柄名 | 評価 | 現在株価 | 現在保有数 | 現在評価額 | 上限（許容込み） | 買い足し数量 | 追加購入額 | 買い足し後評価額 | 備考 |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['code']} | {r['company']} | {r['rating']} | {fmt(r['price'])} | {r['held']} | {fmt(r['current_value'])} "
                     f"| {fmt(r['ceiling'])} | {r['qty']} | {fmt(r['add_amount'])} | {fmt(r['after_value'])} | {r.get('note', '')} |")
    buy = [r for r in rows if r["qty"] > 0]
    subtotal = sum(r["add_amount"] for r in rows)
    lines += ["", "### (2) 買い対象の証券コード", "", ", ".join(r["code"] for r in buy) or "なし", "",
              f"### (3) 小計（買い足し数量 × 現在株価）: {fmt(subtotal)}円"]
    if budget is not None:
        lines += ["", f"予算：{fmt(budget)}円／使用額：{fmt(subtotal)}円／残額：{fmt(budget - subtotal)}円"]
    lines += ["", "### (4) Excel書き出し用表", "", "|証券コード|買い足し数量|明日の日付|", "|---|---|---|"]
    for r in buy:
        lines.append(f"|{r['code']}|{r['qty']}|{tomorrow}|")
    lines.append("")
    return "\n".join(lines), int(subtotal)


ANALYSIS_LABELS = [
    ("sector", "セクター"), ("cyclical", "景気敏感株か"), ("financial_health", "財務健全性"),
    ("strengths", "事業の強み"), ("weaknesses", "事業の弱み"), ("dividend_growth_power", "増配力"),
    ("progressive_dividend", "累進配当を掲げているか"), ("policy_fit", "政策との相性"),
    ("global_expansion", "グローバル展開"), ("long_term_suitability", "10年以上保有の適性（成長性）"),
    ("rating", "総合評価（A〜C）"),
]


def analysis_block(item: Dict[str, Any]) -> str:
    a = (item.get("judgment") or {}).get("analysis") or {}
    lines = [f"**【{item['code']}】{item['company']}**（{item['frame']}）", ""]
    for key, label in ANALYSIS_LABELS:
        v = a.get(key)
        if key == "cyclical":
            v = "〇" if v else "×"
        if key == "rating":
            v = item.get("rating")
        lines.append(f"- {label}：{v}")
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description="買い足し数量の試算（STEP3・STEP4）")
    ap.add_argument("judge_json", help="judge_buy.py が出した judge_result_YYYYMM.json")
    ap.add_argument("portfolio_csv", help="portfolio_result_all.csv")
    ap.add_argument("--date", default=None, help="Excel用表の日付（YYYY/MM/DD）。省略時は明日")
    ap.add_argument("--mode", choices=["balance", "fixed"], default=None,
                    help="購入量の決め方。省略時は buy_config.PURCHASE_MODE")
    args = ap.parse_args()
    mode = args.mode or C.PURCHASE_MODE

    data = json.loads(Path(args.judge_json).read_text(encoding="utf-8"))
    holdings = load_holdings(args.portfolio_csv)
    tomorrow = args.date or (dt.date.today() + dt.timedelta(days=1)).strftime("%Y/%m/%d")

    buckets: Dict[str, List[Dict[str, Any]]] = {"高配当枠": [], "特別枠": []}
    entries: List[Tuple[Dict[str, Any], Item]] = []
    for it in data["items"]:
        if it["frame"] not in buckets:
            continue
        held = holdings.get(it["code"], 0)
        try:
            price = float(it["price"])
        except (TypeError, ValueError):
            price = float("nan")
        conditional = bool(it.get("cut_pass") or it.get("undecided_pass"))
        item = Item(code=it["code"], price=price, held=held, rating=it["rating"],
                    conditional=conditional, special=(it["frame"] == "特別枠"),
                    signal=it.get("signal", ""))
        row = {"code": it["code"], "company": it["company"], "price": price, "held": held,
               "current_value": price * held if item.price_ok else float("nan"), "frame": it["frame"],
               "rating": effective_rating(item) if it["frame"] == "高配当枠" else it["rating"],
               "ceiling": ceiling(item) if item.price_ok else float("nan"), "qty": 0, "note": ""}
        buckets[it["frame"]].append(row)
        entries.append((row, item))

    warnings: List[str] = []
    if mode == "balance":
        high = [(r, i) for r, i in entries if r["frame"] == "高配当枠"]
        qty_map, _, reasons = allocate_high_div([i for _, i in high], C.BUDGET_HIGH_DIV)
        for r, i in high:
            r["qty"] = qty_map[i.code]
            r["note"] = reasons[i.code]
            if i.conditional:
                r["note"] = ("条件付き通過（C扱い）" + ("／" + r["note"] if r["note"] else ""))
            if i.held == 0:
                warnings.append(f"{i.code} {r['company']}")
        for r, i in entries:
            if r["frame"] == "特別枠":
                r["qty"] = special_qty(i)
                r["note"] = "" if i.price_ok else "株価不明"
    else:
        for r, i in entries:
            r["qty"] = calc_qty(r["frame"], effective_rating(i), i.price, i.value, i.signal,
                                i.conditional, False) if i.price_ok else 0
            r["note"] = "" if i.price_ok else "株価不明"
    for r in sum(buckets.values(), []):
        if math.isfinite(r["price"]) and r["price"] > 0:
            r["add_amount"] = r["qty"] * r["price"]
            r["after_value"] = r["current_value"] + r["add_amount"]
        else:
            r["add_amount"] = 0.0
            r["after_value"] = float("nan")

    ym = dt.date.today().strftime("%Y%m")
    parts = [f"# 購入プラン {ym}", "",
             f"判定: {data.get('model')} / 生成: {data.get('generated')} / 保有データ: {Path(args.portfolio_csv).name}", ""]
    parts += [f"購入量の決め方: {'底上げ方式（予算 ' + fmt(C.BUDGET_HIGH_DIV) + '円）' if mode == 'balance' else '従来方式（基本額×シグナル倍率）'}", ""]
    if data.get("note"):
        parts += [f"> 注意: {data['note']}", ""]
    if warnings:
        parts += ["> 警告: 保有0株です。ポートフォリオCSVが最新か確認してください。"
                  f"（{'、'.join(warnings)}）", ""]
    s1, sub1 = frame_section("高配当枠", buckets["高配当枠"], tomorrow,
                             C.BUDGET_HIGH_DIV if mode == "balance" else None)
    s2, sub2 = frame_section("特別枠", buckets["特別枠"], tomorrow)
    parts += [s1, s2, f"## ■ 総合計", "", f"{fmt(sub1)} ＋ {fmt(sub2)} ＝ **{fmt(sub1 + sub2)}円**（今回購入する合計金額）", ""]

    # 減配・配当未定で通過した銘柄
    passed = [it for it in data["items"] if it["frame"] in buckets and (it["cut_pass"] or it["undecided_pass"])]
    if passed:
        parts += ["## ■ 「減配だが通過」「配当未定だが通過」の銘柄（総合評価はC）", ""]
        for it in passed:
            j = it["judgment"]
            nums = j.get("pass_reason_numbers") or []
            warn = "" if len(nums) >= 2 else "（根拠の数字が2つ未満。要確認）"
            parts.append(f"- 【{it['code']}】{it['company']}: {' / '.join(it['reasons'])}。根拠: {'; '.join(nums) or 'なし'}{warn}")
        parts.append("")

    # 除外・要確認
    for frame in ("除外", "要確認"):
        rows = [it for it in data["items"] if it["frame"] == frame]
        if rows:
            parts += [f"## ■ {frame}", ""]
            for it in rows:
                parts.append(f"- 【{it['code']}】{it['company']}: {' / '.join(it['reasons'])}")
            parts.append("")

    # 総合分析（STEP2）
    ok = [it for it in data["items"] if it["frame"] in buckets and it.get("judgment")]
    if ok:
        parts += ["## ■ 総合分析（STEP2）", ""]
        for frame in ("高配当枠", "特別枠"):
            for it in ok:
                if it["frame"] == frame:
                    parts.append(analysis_block(it))

    out = Path(args.judge_json).parent / f"purchase_plan_{ym}.md"
    out.write_text("\n".join(parts), encoding="utf-8")
    # 買い対象の機械可読版（update_mykabu.py が読む）。Excel書き出し用表と同じ内容
    buy_rows = [r for frame in ("高配当枠", "特別枠") for r in buckets[frame] if r["qty"] > 0]
    pd.DataFrame({"証券コード": [r["code"] for r in buy_rows],
                  "買い足し数量": [int(r["qty"]) for r in buy_rows],
                  "日付": [tomorrow] * len(buy_rows)}
                 ).to_csv(out.with_suffix(".csv"), index=False, encoding="utf-8-sig")
    print(f"保存しました: {out}")
    print(f"高配当枠 {fmt(sub1)}円 / 特別枠 {fmt(sub2)}円 / 合計 {fmt(sub1 + sub2)}円")


if __name__ == "__main__":
    main()

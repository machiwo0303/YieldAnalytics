"""
smoke_test_url_context.py
A案（GeminiのURL context）で、Yahooファイナンスのページを読めるかを確認する。

使い方:
    python smoke_test_url_context.py 3733
    python smoke_test_url_context.py 3733 6368 8058 --model gemini-3.5-flash-lite

銘柄コードは「3733」でも「3733.T」でもよい。
出力された数字を、実際のYahooファイナンスのページと見比べてください。
"""

import paths  # noqa: F401  （ルートへの移動と sys.path の準備）
import argparse
import json
from typing import List, Optional

from pydantic import BaseModel, Field

import llm_client

PAGES = ["financials", "profile", "dividend"]


class DividendYear(BaseModel):
    fiscal_year: str = Field(description="決算期（例: 2025年3月期）")
    annual_dividend_yen: Optional[float] = Field(description="年間配当（円）。不明ならnull")
    note: Optional[str] = Field(description="記念配当・特別配当を含む等の注記。なければnull")


class SmokeResult(BaseModel):
    company_name: Optional[str]
    latest_dividend_forecast_yen: Optional[float] = Field(description="最新の年間配当予想（円）。未定・非開示ならnull")
    forecast_status: Optional[str] = Field(description="配当予想が「未定」「非開示」などの場合その旨。通常はnull")
    previous_ordinary_dividend_yen: Optional[float] = Field(description="前期の普通配当実績（円）。記念・特別配当は除く")
    dividend_history: List[DividendYear] = Field(description="直近3〜5期の配当推移")
    payout_ratio_percent: Optional[float]
    equity_ratio_percent: Optional[float]
    revenue_trend_note: Optional[str] = Field(description="売上・営業利益の直近の推移を1〜2文で")
    business_summary: Optional[str] = Field(description="事業内容を1〜2文で")
    unreadable_pages: List[str] = Field(description="内容を読めなかったURL。すべて読めたら空")
    evidence: List[str] = Field(description="どの数字をどのURLから取ったかのメモ")


def yahoo_urls(symbol: str) -> List[str]:
    sym = symbol if "." in symbol else f"{symbol}.T"
    return [f"https://finance.yahoo.co.jp/quote/{sym}/{p}" for p in PAGES]


def build_prompt(symbol: str) -> str:
    urls = "\n".join(yahoo_urls(symbol))
    return f"""以下の3つのURLの内容だけを根拠に、指定の項目を抽出してください。

ルール:
- 自分の知識や推測で数字を補わない。URLの内容に書かれていない項目はnullにする。
- URLの内容を読めなかった場合は、そのURLをunreadable_pagesに入れる。
- 配当は「普通配当」で扱う。記念配当・特別配当を含む年は、noteにその旨を書く。
- 最新の年間配当予想が「未定」「非開示」の場合は、forecast_statusにその旨を書き、latest_dividend_forecast_yenはnullにする。
- evidenceには、どの数字をどのURLから取ったかを短く書く。

URL:
{urls}
"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("codes", nargs="+", help="銘柄コード（例: 3733 または 3733.T）")
    ap.add_argument("--model", default=None)
    args = ap.parse_args()

    for code in args.codes:
        print("=" * 70)
        print(f"銘柄: {code}")
        for u in yahoo_urls(code):
            print(f"  {u}")
        r = llm_client.generate_json(
            build_prompt(code), SmokeResult, model=args.model, use_url_context=True
        )
        print(f"\nmodel={r.model} / {r.elapsed_sec}秒 / 試行{r.attempts}回")
        print(f"usage={json.dumps(r.usage, ensure_ascii=False)}")
        print("\n[URL取得の結果（デバッグ用）]")
        if r.url_status:
            for s in r.url_status:
                print("  " + json.dumps(s, ensure_ascii=False)[:300])
        else:
            print("  url_context_result がありません（URLを読まずに答えた可能性があります）")
        print("\n[抽出結果]")
        print(json.dumps(r.parsed.model_dump(), ensure_ascii=False, indent=2))

    print("\n" + "=" * 70)
    print("確認ポイント:")
    print("  1. 配当予想・前期の普通配当・配当推移が、実際のページと一致しているか")
    print("  2. unreadable_pages が空か（読めないページがないか）")
    print("  3. URL取得の結果に、3つのURLが出ているか（出ていなければモデルの記憶で答えている恐れ）")


if __name__ == "__main__":
    main()

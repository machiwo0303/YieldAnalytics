"""
judge_prompt.py
購入判定（STEP1・STEP2）で使う、出力スキーマ（pydantic）とプロンプト

役割分担:
    Gemini : URLの内容から「事実の抽出」と「定性的な判断（成長性・総合分析）」
    Python : 利回り・減配の計算と、枠の分類（judge_buy.py の classify）
"""
from typing import List, Literal, Optional

from pydantic import BaseModel, Field

Mark4 = Literal["◎", "〇", "△", "×"]
Mark3 = Literal["〇", "△", "×"]
Rating = Literal["A", "B", "C"]

PAGES = ["financials", "profile", "dividend"]


def yahoo_urls(symbol: str) -> List[str]:
    sym = symbol if "." in symbol else f"{symbol}.T"
    return [f"https://finance.yahoo.co.jp/quote/{sym}/{p}" for p in PAGES]


class DividendYear(BaseModel):
    fiscal_year: str = Field(description="決算期（例: 2026年3月期）")
    annual_dividend_yen: Optional[float] = Field(description="年間配当（円）。株式分割があれば分割調整後の値。不明ならnull")
    is_forecast: bool = Field(description="会社予想ならtrue、実績ならfalse")
    note: Optional[str] = Field(description="記念配当・特別配当を含む等の注記。なければnull")


class SpecialCase(BaseModel):
    doubles_in_5_10y: bool = Field(description="今後5〜10年程度で株価2倍以上の成長を見込める明確な根拠があるか")
    period: Optional[str] = Field(description="想定する期間（例: 5〜7年）。falseならnull")
    reason: Optional[str] = Field(description="2倍以上伸びる理由。falseならnull")
    evidence_numbers: List[str] = Field(description="根拠にした数字（受注残、売上成長率、市場規模など）。各項目に出典URLを添える。falseなら空")


class Analysis(BaseModel):
    sector: str
    cyclical: bool = Field(description="景気敏感株か（売上・利益が景気循環に連動しやすい業種）。この点で減点しない")
    financial_health: Mark4
    strengths: str = Field(description="事業の強み")
    weaknesses: str = Field(description="事業の弱み")
    dividend_growth_power: Mark3 = Field(description="増配力")
    progressive_dividend: Mark4 = Field(description="累進配当を掲げているか")
    policy_fit: str = Field(description="政策との相性")
    global_expansion: str = Field(description="グローバル展開")
    long_term_suitability: str = Field(description="10年以上保有の適性（成長性）。A/B/Cなどの記号だけにせず、根拠を一文の文章で書く")
    rating: Rating = Field(description="総合評価。A＝長期投資に非常に適する、C＝長期投資にギリギリ適する")


class BuyJudgment(BaseModel):
    company_name: Optional[str]

    # ---- 事実の抽出（URLに書かれている内容だけ）----
    previous_ordinary_dividend_yen: Optional[float] = Field(
        description="前期（直近の通期実績）の普通配当（円）。記念配当・特別配当は除く。分割調整後の値。不明ならnull")
    previous_dividend_note: Optional[str] = Field(
        description="記念配当・特別配当を含む年なら、含む金額と除いた場合の目安。普通配当が不明ならその旨。なければnull")
    latest_dividend_forecast_yen: Optional[float] = Field(
        description="最新の年間配当予想（円）。未定・非開示ならnull")
    forecast_status: Optional[str] = Field(description="配当予想が「未定」「非開示」の場合のみその旨。通常はnull")
    dividend_history: List[DividendYear] = Field(description="直近3〜5期の配当推移（実績と予想を区別する）")
    payout_ratio_percent: Optional[float]
    equity_ratio_percent: Optional[float]
    split_note: Optional[str] = Field(description="株式分割・併合の記載があれば、その内容と、数字がどの基準か。なければnull")

    # ---- 判断（長期投資の観点）----
    growth_hard_to_expect: bool = Field(description="長期投資の観点から、今後の成長が見込みにくい企業ならtrue")
    large_growth_expected: bool = Field(description="今後大きな成長が見込める企業ならtrue")
    dividend_sustainable: Optional[bool] = Field(
        description="配当予想が未定・非開示のときだけ、配当を維持できる見込みがあるか。予想が出ているときはnull")
    pass_reason_numbers: List[str] = Field(
        description="減配または配当未定でも採用してよいと判断する場合、その根拠になる数字を2つ以上（各項目に出典URL）。該当しなければ空")
    special: SpecialCase
    analysis: Analysis

    # ---- 確認用 ----
    unreadable_pages: List[str] = Field(description="内容を読めなかったURL。すべて読めたら空")
    evidence: List[str] = Field(description="使った主な数字を「項目: 値（URL）」の形で")


def build_prompt(symbol: str, sector: str, price: float, tool_yield: Optional[float], split_flag: str) -> str:
    urls = "\n".join(yahoo_urls(symbol))
    ty = f"{tool_yield:.2%}" if tool_yield is not None else "不明"
    return f"""あなたは日本株の長期投資の分析者です。次の銘柄について、3つのURLの内容だけを根拠に、指定のJSONを作成してください。

# 銘柄
{symbol}（セクター: {sector}）
参考（ツール算出。記念配当や株式分割の影響を受けるため、判断には使わない）: 利回り {ty} / 株価 {price}円 / 分割フラグ {split_flag}

# URL
{urls}

# 守ること
- 数字は、URLの内容に書かれているものだけを使う。書かれていない項目はnullにする（推測や記憶で補わない）。
- URLの内容を読めなかった場合は、そのURLをunreadable_pagesに入れる。
- 配当は「普通配当」で扱う。記念配当・特別配当を含む年は、除いた金額をprevious_ordinary_dividend_yenに入れ、含む金額と除いた目安をprevious_dividend_noteに書く。普通配当が不明な場合は、previous_ordinary_dividend_yenをnullにして、その旨をnoteに書く。
- 年間配当が前期だけ突出している場合（例: 前期が前々期の2倍以上で、予想は元の水準に戻っている。四半期の配当が後半だけ急に増えている場合など）は、特別配当・記念配当を含む可能性がある。ページに内訳が書かれていない場合は、自分で普通配当を推測せず、previous_ordinary_dividend_yenにはページの前期の年間配当をそのまま入れ、previous_dividend_noteに「特別配当の可能性」と根拠の数字を書く（こちらで確認する）。毎年少しずつ増えている（例: 5円→10円→13円）のは増配であり、特別配当ではない。この場合はnoteに書かない。
- 株式分割・併合があった場合は、前期実績・配当予想・配当推移のすべてを、現在の株式数に合わせた（分割調整後の）値にそろえる。ページの数字が調整済みか分からない場合は、split_noteにその旨を書き、自分で換算しない。
- 最新の年間配当予想が「未定」「非開示」の場合は、latest_dividend_forecast_yenをnull、forecast_statusに「未定」または「非開示」を入れる。その場合は、過去3〜5期の配当推移、配当性向、手元資金、直近の利益から、配当を維持できる見込みがあるかをdividend_sustainableで判断する。予想が出ている場合、dividend_sustainableはnull。
- 利回りは計算しなくてよい（こちらで計算する）。
- evidenceには、使った主な数字を「項目: 値（URL）」の形で書く。

# 判断（長期投資の観点。景気敏感だからという理由で減点しない）
- growth_hard_to_expect: 今後の成長が見込みにくい企業ならtrue。
- large_growth_expected: 今後大きな成長が見込める企業ならtrue。減配や低利回りでも採用してよいかの判断に使うので、根拠が弱ければfalse。
- special: 今後5〜10年程度で株価2倍以上の成長を見込める場合のみ、doubles_in_5_10yをtrueにし、period・reason・evidence_numbers（受注残、売上成長率、市場規模などの数字）を書く。根拠が弱い場合はfalseにし、他はnullまたは空にする。
- pass_reason_numbers: 減配、または配当予想が未定でも採用してよいと判断する場合のみ、その根拠になる数字を2つ以上書く。

# 総合分析
- analysisを、長期投資の観点から総合的に書く。long_term_suitabilityなどの文章の項目は、A/B/Cの記号だけにしない。ratingはA〜Cのいずれか（A＝長期投資に非常に適する、C＝長期投資にギリギリ適する）。
"""

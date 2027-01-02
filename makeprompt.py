import pandas as pd
import sys

# 購入額・上限・購入量の決め方の設定は buy_config.py にまとめてあります（gemini/calc_buy_qty.py と共通）
from buy_config import (
    BASE_AMOUNT, MAX_RATIO, SIGNAL_MULTIPLIER,
    RATING_CAP, SPECIAL_CAP, CAP_ALLOW_RATIO,
    PURCHASE_MODE, BUDGET_HIGH_DIV,
)

def generate_prompt(csv_file, target_count=None, output_file="prompt_output.txt"):
    df = pd.read_csv(csv_file)

    # MonthlyPick 列が Y の銘柄だけ（今月の買い時）
    if "MonthlyPick" not in df.columns:
        print("MonthlyPick 列がありません。新しい yield_filtered_output.csv を指定してください。")
        return

    df_pick = df[df["MonthlyPick"] == "Y"].copy()

    # Y が1件もない場合は終了
    if df_pick.empty:
        print("MonthlyPick=Y の銘柄がありません。処理を終了します。")
        return

    # 件数を指定した場合のみ、CSVの並び順（優先度順）で上位だけ使う
    selected = df_pick if target_count is None else df_pick.head(target_count)

    df_selected = selected.copy()

    # セクター順に並び替え
    df_selected = df_selected.sort_values("SectorJP")

    # URL リスト
    url_list = []
    for _, row in df_selected.iterrows():
        sym = row["Symbol"]
        url_list.append(
            f"https://finance.yahoo.co.jp/quote/{sym}/financials\n"
            f"https://finance.yahoo.co.jp/quote/{sym}/profile\n"
            f"https://finance.yahoo.co.jp/quote/{sym}/dividend\n"
        )
    urls_text = "\n".join(url_list)

    # 会社情報（セクター・利回り・買いシグナル・割安度・購入目安額付き）
    company_list = []
    base_lines = []   # STEP3 に埋め込む「銘柄別の購入目安額」
    if PURCHASE_MODE not in ("balance", "fixed"):
        raise ValueError('buy_config.PURCHASE_MODE は "balance" か "fixed" を指定してください')
    for _, row in df_selected.iterrows():
        signal = row.get("BuySignal", "")
        base = int(round(BASE_AMOUNT * SIGNAL_MULTIPLIER.get(signal, 1.0)))
        base_max = int(round(base * MAX_RATIO))
        valuation = row.get("Valuation")
        valuation_text = f"{valuation:.2f}" if pd.notna(valuation) else "不明"
        base_part = f" / 購入目安額: {base:,}円（最大{base_max:,}円）" if PURCHASE_MODE == "fixed" else ""
        company_list.append(
            f"{row['Symbol']}（{row['SectorJP']} / 利回り(ツール算出・記念配当を含む場合あり): {row['DividendYield']:.2%}"
            f" / 株価: {row['CurrentPrice']}円 / 買いシグナル: {signal} / 割安度: {valuation_text}"
            f"{base_part}）"
        )
        base_lines.append(f"・{row['Symbol']}：買いシグナル {signal} → 購入目安額 {base:,}円（最大{base_max:,}円）")
    base_text = "\n".join(base_lines)
    companies_text = "\n".join(company_list)

    # STEP3 の文面（設定ブロックの値から自動で作る）
    cap_lines = "\n".join(
        f"● 評価{rank}：買い足し後の評価額が {cap:,}円以内（{int(round(cap * CAP_ALLOW_RATIO)):,}円までは許容）"
        for rank, cap in RATING_CAP.items()
    )
    special_cap_text = f"{SPECIAL_CAP:,}円以内（{int(round(SPECIAL_CAP * CAP_ALLOW_RATIO)):,}円までは許容）"
    default_base_text = f"{BASE_AMOUNT:,}円（最大{int(round(BASE_AMOUNT * MAX_RATIO)):,}円）"
    example_rank, example_cap = next(iter(RATING_CAP.items()))
    example_price = 1000
    example_qty = int(round(BASE_AMOUNT * MAX_RATIO)) // example_price
    example_text = (
        f"例：購入目安額が{default_base_text}、現在評価額が0円、評価{example_rank}（上限{example_cap:,}円）、株価が{example_price:,}円の場合は、"
        f"買い足し数量は{example_qty}株（{example_qty * example_price:,}円）。評価{example_rank}の上限{example_cap:,}円まで買い足すのではない"
    )

    # STEP3 の文面（buy_config.PURCHASE_MODE で切り替える）
    budget_text = f"{BUDGET_HIGH_DIV:,}"
    step3_fixed = f"""【STEP3：買い足し数量の試算】
portfolio_result_all.csv の現在所有の評価額（＝現在株価 × 現在保有株数）に対して、以下の手順で買い足し数量を計算してください。

＜各銘柄の購入目安額（買いシグナル別）＞
これが、今回1回で買い足す金額です。
{base_text}
※特別枠、および「減配だが通過」「配当未定だが通過」とした銘柄は、上記に関わらず購入目安額を{default_base_text}とする

＜評価ランク別の上限（買い足し後の評価額の天井）＞
{cap_lines}
※特別枠は、評価に関わらず上限{special_cap_text}とする
※上限は「超えてはいけない天井」であり、買い足す金額の目標ではありません。上限まで買い足してはいけません

＜計算手順＞
1. 購入目安額（最大額）を現在株価で割り、小数点を切り捨てて、買い足し数量の候補を出す
2. 「現在評価額 ＋ 買い足し数量 × 現在株価」が、評価ランク別の上限（許容値含む）を超える場合は、超えない最大の数量まで減らす
3. 売却は不要のため、現在評価額がすでに上限を超えている場合は、買い足し数量を0とし、マイナス調整は行わない
{example_text}
※出力する前に、各銘柄の「追加購入額（買い足し数量 × 現在株価）」が、その銘柄の購入目安額（最大額）を超えていないことを確認してください"""
    step3_balance = f"""【STEP3：買い足し数量の試算（予算の範囲で、評価額の少ない銘柄から底上げする）】
portfolio_result_all.csv の現在所有の評価額（＝現在株価 × 現在保有株数）をもとに、高配当枠の買い足し数量を、次の手順で決めてください。特別枠は、この予算とは別枠です（後述）。

＜予算＞
高配当枠の今回の予算は{budget_text}円です。買い足し数量 × 現在株価 の合計が、この金額を超えてはいけません。

＜評価ランク別の上限（買い足し後の評価額の天井）＞
{cap_lines}
※「減配だが通過」「配当未定だが通過」とした銘柄は、買い足し額を{default_base_text}までとする（買い足し後の評価額の上限は、評価Cの上限と、現在評価額＋この買い足し額の最大額のうち、小さいほう）
※上限は「超えてはいけない天井」であり、買い足す金額の目標ではありません

＜計算手順＞
1. 高配当枠で買い対象とした銘柄ごとに、「現在株価」「現在評価額（保有なしは0円）」「上限（許容値込み）」を一覧表にする。上限までに1株も買えない銘柄は、買い足し数量を0とし、以降の計算から外す
2. 現在評価額の少ない順に並べる（保有なしの銘柄が最優先）
3. 「揃える水準」を決める。評価額が最も少ない銘柄から始めて、次に少ない銘柄の評価額に追いつくまで引き上げるのに必要な金額を計算する。残りの予算で足りるなら引き上げて、次の銘柄を仲間に加え、仲間全員を次の水準まで引き上げる、を繰り返す。足りなくなったら、残りの予算を、そのとき引き上げ中の銘柄に均等に配って終了する。途中で上限に達した銘柄は、そこで止めて（それ以上買わず）、残りの銘柄で続ける
4. 各銘柄の買い足し数量 ＝ （揃えた後の目標評価額 − 現在評価額）÷ 現在株価 の小数点切り捨て
5. 端数の調整：予算が余っていれば、買い足し後の評価額が少ない銘柄から順に、1株ずつ追加する（予算と上限を超えない範囲で。1株が買えない銘柄は飛ばす）
6. 売却は不要のため、現在評価額がすでに上限を超えている場合は、買い足し数量を0とし、マイナス調整は行わない

例（数字は説明用）：予算60,000円、株価はいずれも1,000円、現在評価額がA＝0円、B＝10,000円、C＝20,000円の場合。Aを10,000円まで引き上げる（10,000円、残り50,000円）→ AとBを20,000円まで引き上げる（20,000円、残り30,000円）→ AとBとCを30,000円まで引き上げる（30,000円、残り0円）。結果は、Aが30株、Bが20株、Cが10株（合計60,000円）。

＜検算（出力前に必ず確認）＞
・買い足し数量 × 現在株価 の合計が、予算以内であること
・どの銘柄も、買い足し後の評価額が上限（許容値込み）以内であること
・現在評価額の少ない銘柄ほど、買い足し額が多くなっていること（上限で止まった銘柄を除く）

＜特別枠＞
特別枠は予算に含めず、購入目安額を{default_base_text}とし、買い足し後の評価額は評価に関わらず上限{special_cap_text}とする

＜出力の追加＞
高配当枠の「(3) 小計」の下に、「予算：{budget_text}円／使用額：○○円／残額：○○円」を1行で記載する"""
    step3_text = step3_balance if PURCHASE_MODE == "balance" else step3_fixed

    # NotebookLM に渡すプロンプト
    prompt = f"""
以下の銘柄について、URL 一覧を NotebookLM に貼り付けて解析してください。
（抽出条件：MonthlyPick=Y、{len(df_selected)}銘柄）

対象銘柄一覧（セクター順）：
{companies_text}

参照する URL 一覧：
{urls_text}

NotebookLM に問い合わせるプロンプト：

各銘柄について以下を出力し、長期投資の観点から総合分析してください。
（景気敏感だからと減点は不要です）

【STEP1：除外判断と枠の分類】
以下の順番で判断し、各銘柄を「高配当枠」「特別枠」「除外」のいずれかに分類してください。

＜数字の前提（先に整理）＞
・配当は「普通配当」で判断する。記念配当・特別配当を含む年は、除いた金額で利回りと減配判定を行う。普通配当が不明な場合は、「含む金額」と「除いた場合の目安」を併記する。
・利回りは「前期の普通配当実績 ÷ 現在株価」で計算する。「算出不能」を理由に、利回り2.5%以下・3%以下として扱ってはならない。
・最新の年間配当予想が「未定」「非開示」の場合は、減配とは扱わず「配当未定」と明記する。過去3〜5期の配当推移、配当性向、手元資金、直近の利益から、配当が維持できる見込みかを判断し、見込めるなら、通常どおり①〜④で判断する。見込めないなら除外する。

＜判断＞
① 長期投資の観点から今後の成長が見込みにくい企業は除外する
② 最新の年間配当予想が、前期の普通配当実績と比較して「1円でも減少（減配）」している企業は、今後大きな成長が見込めない場合は除外する
③ 利回りが3%以下の企業は、今後大きな成長が見込めない場合のみ除外する
④ 利回りが2.5%以下の企業は、原則除外する。ただし、今後5〜10年程度で株価2倍以上の成長を見込める場合のみ「特別枠」として採用する
※①〜③を通過し、利回りが2.5%を超える銘柄は「高配当枠」とする
※「減配だが通過」「配当未定だが通過」とした銘柄は、その旨を明記し、通過の根拠となる数字を2つ以上示す。総合評価はCを上限とする
※除外した場合は、銘柄名と除外理由を必ず記載する
※特別枠に採用する場合は、銘柄名と「2倍以上伸びる理由」を記載する。理由には、想定する期間と、根拠にした数字（受注残、売上成長率、市場規模など）を必ず含める。根拠が弱い場合は特別枠にせず除外する
※1銘柄は必ず1つの枠にだけ分類する（高配当枠と特別枠の両方に出さない）

【STEP2：総合分析】
除外されなかった銘柄について、「高配当枠」「特別枠」の見出しを分けて、以下を出力してください。

【銘柄コード】
・セクター
・景気敏感株か：〇×
　※景気敏感株＝売上・利益が景気循環に連動しやすい業種（例：自動車、資本財、素材など）
・財務健全性：◎〇△×
・事業の強み：
・事業の弱み：
・増配力：〇△×
・累進配当を掲げているか：◎〇△×
・政策との相性：
・グローバル展開：
・10年以上保有の適性（成長性）：
・総合評価（A〜C）：
　※A＝長期投資に非常に適する、C＝長期投資にギリギリ適する

{step3_text}

【STEP4：出力形式（枠ごとに別々の表で出力）】
以下を「高配当枠」「特別枠」それぞれ別の見出し・別の表で出力してください。2つの枠の銘柄を同じ表に混ぜないでください。

■ 高配当枠
(1) 買い足し試算表
| 銘柄コード | 銘柄名 | 評価 | 現在株価 | 現在保有数 | 現在評価額 | 買い足し数量 | 追加購入額 | 買い足し後評価額 |
(2) 買い対象の証券コードのみ一覧
(3) 小計（買い足し数量 × 現在株価の合計）
(4) Excel書き出し用表（数量0の銘柄は出力不要）
|証券コード|買い足し数量|明日の日付|

■ 特別枠
(1)〜(4) 高配当枠と同じ形式で出力してください。

■ 総合計
高配当枠の小計 ＋ 特別枠の小計 ＝ 今回購入する合計金額

※該当銘柄が0件の枠は、「該当なし」と記載してください
※「明日の日付」は実行日の翌日を YYYY/MM/DD 形式で記載してください
"""

    # 保存
    with open(output_file, "w", encoding="utf-8") as f:
        f.write(prompt)

    print(f"プロンプトを {output_file} に保存しました（UTF-8）")

if __name__ == "__main__":
    csv_file = sys.argv[1]
    # 銘柄数の指定は任意（省略時は MonthlyPick=Y をすべて対象にする）
    target_count = int(sys.argv[2]) if len(sys.argv) > 2 else None
    print(generate_prompt(csv_file, target_count))

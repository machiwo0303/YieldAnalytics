import pandas as pd
import sys

# ===== 購入額の設定（サンプル値です。ご自身の資金に合わせて変更してください）=====
BASE_AMOUNT = 10000                                   # 基本額（円）
MAX_RATIO = 1.1                                       # 許容上限（基本額の1.1倍まで）
SIGNAL_MULTIPLIER = {"☆": 2.0, "◎": 1.5, "〇": 1.0}   # 買いシグナル別の倍率
RATING_CAP = {"A": 200000, "B": 100000, "C": 20000}   # 評価別：買い足し後の評価額の上限（円）
SPECIAL_CAP = 20000                                   # 特別枠：評価に関わらず、買い足し後の評価額の上限（円）
CAP_ALLOW_RATIO = 1.05                                # 上限の許容幅（上限の1.05倍まで）
# ===========================================================================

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

    # 会社情報（セクター・利回り・買いシグナル・割安度・基本額付き）
    company_list = []
    for _, row in df_selected.iterrows():
        signal = row.get("BuySignal", "")
        base = int(round(BASE_AMOUNT * SIGNAL_MULTIPLIER.get(signal, 1.0)))
        base_max = int(round(base * MAX_RATIO))
        valuation = row.get("Valuation")
        valuation_text = f"{valuation:.2f}" if pd.notna(valuation) else "不明"
        company_list.append(
            f"{row['Symbol']}（{row['SectorJP']} / 利回り(ツール算出・記念配当を含む場合あり): {row['DividendYield']:.2%}"
            f" / 株価: {row['CurrentPrice']}円 / 買いシグナル: {signal} / 割安度: {valuation_text}"
            f" / 基本額: {base:,}円（最大{base_max:,}円））"
        )
    companies_text = "\n".join(company_list)

    # STEP3 の文面（設定ブロックの値から自動で作る）
    cap_lines = "\n".join(
        f"● 評価{rank}：買い足し後の評価額が {cap:,}円以内（{int(round(cap * CAP_ALLOW_RATIO)):,}円までは許容）"
        for rank, cap in RATING_CAP.items()
    )
    special_cap_text = f"{SPECIAL_CAP:,}円以内（{int(round(SPECIAL_CAP * CAP_ALLOW_RATIO)):,}円までは許容）"
    default_base_text = f"{BASE_AMOUNT:,}円（最大{int(round(BASE_AMOUNT * MAX_RATIO)):,}円）"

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

【STEP3：買い足し数量の試算】
portfolio_result_all.csv の現在所有の評価額（＝現在株価 × 現在保有株数）に対して、まず各銘柄について、対象銘柄一覧に書かれた「基本額」分の買い足し（「最大」の金額までは許容）を基本としつつ、以下の評価ランク別の上限額になるように買い足し数量を調整してください。
{cap_lines}
※買い足し数量（株数）は、各銘柄の「基本額（最大額）」と「買い足し後評価額の上限（許容値含む）」のどちらも超えない最大の整数（小数点切り捨て）としてください。
※売却は不要のため、現在評価額がすでに上限を超えている場合は買い足し数量を0とし、マイナス調整は行わない
※特別枠は、基本額に関わらず「追加購入{default_base_text}」とし、買い足し後の評価額は評価に関わらず上限{special_cap_text}とする
※「減配だが通過」「配当未定だが通過」とした銘柄は、基本額に関わらず「追加購入{default_base_text}」とする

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

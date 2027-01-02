# 📘 YieldAnalytics — 日本株 累進配当 × 財務 × 収益性 スクリーニングシステム

YieldAnalytics は、JPX 全上場銘柄（約3,700銘柄）から **「累進的に配当を出し続けている優良な高配当株」だけを ウォッチリスト（約100件）に絞り込み、その中から「今月買うべき銘柄」を選ぶ** 分析ツールです。
週次スクリーニング結果から NotebookLM 用プロンプトを生成する経路に加えて、Gemini API を使うローカル月次購入判定の経路があります。AIの結果は判断材料であり、最終的な購入判断は利用者が行います。

データ取得には [yfinance](https://github.com/ranaroussi/yfinance) を使用し、GitHub Actions で定期実行されます。

---

## 🎯 考え方：ウォッチリストと「今月の買い時」を分ける

| | 目的 | 判定に使うもの |
|---|---|---|
| **ウォッチリスト**（約100件） | 長く持ちたい銘柄の母集団を選ぶ | 配当の実績・財務・収益性、**過去2年の平均利回り**（株価に左右されない） |
| **今月の買い時**（10件） | 今月買う銘柄を選ぶ | **現在の利回り**が過去2年の水準と比べて割安か（買いシグナル） |

ウォッチリストの判定に現在利回りを使わないのがポイントです。現在利回りは株価が下がるほど高くなるため、使うと「買い時の銘柄」だけが入り、割高になると抜けてしまいます。
「買い時でない銘柄（シグナル × ）」もウォッチリストに残り、時期が来れば買い時に上がってきます。

---

## 🔄 全体の流れ

```
input/jpx_all.csv
      │
      ▼
① jpx_screening_fetch.py   … 配当・財務データ取得（週次・土曜朝）
      │  output/output_financial_dividend_merged.csv
      ▼
② jpx_scoring_engine.py    … スコアリング（週次）
      │  scored_output.csv
      ▼
③ jpx_yield_filter.py      … ゲート → ウォッチリスト → 今月の買い時（週次）
      │  yield_filtered_output.csv
      ▼
④ makeprompt.py            … NotebookLM 用プロンプト生成（週次）
         prompt_output.txt
```

週次フローとは別に、月次購入判定は `run_monthly.sh` から実行します。週次の `output/weekly_filtered_output.csv` をローカルへ取り込み、保有データ更新、Gemini 判定、Python による購入量計算を行います。

### 絞り込みの目安（2026年10月時点）

```
全銘柄                              3,747
  └ 累進フラグあり                    580   ② の結果
     └ 重大な問題なし                 503   ③ ゲート
        └ TotalScore 75以上           378   ③ ゲート
           └ ウォッチリスト             100   ③ 上限100件（上限に達した状態）
              └ 今月の買い時             10   ③ ☆◎〇から上位10件
```

---

# 🏗️ ① jpx_screening_fetch.py — データ取得

## 概要
銘柄コード一覧（CSV の1列目）を読み込み、各銘柄を `{コード}.T` として yfinance から取得します。

- 配当履歴（暦年ごとの配当合計・配当回数）
- 財務データ：売上高、自己資本比率、営業キャッシュフロー、現金同等物
- ROE / EPS（trailing）/ 時価総額

## 出力
`output_financial_dividend_merged.csv`（1銘柄 = 11行：当年を含む過去10年分）

| 列 | 内容 |
|---|---|
| Symbol / Company / Year | 銘柄コード・会社名・年 |
| Revenue / EquityRatio / OperatingCF / Cash | 年次の財務データ |
| Dividend / Count | その年の配当合計・配当回数 |
| ROE / EPS / MarketCap | 取得時点の値（全年の行に同じ値が入る） |

## 仕様のポイント

- **財務データは yfinance が返す年度分のみ**（通常は直近4年程度）。それより古い年の財務列は空欄になります。配当は10年分取得します。
- **ROE・EPS・時価総額は「現在値」** で、年ごとの値ではありません。
- **安全な取得処理**：`safe_get_info`（info 取得を最大3回リトライ、失敗時は空 dict）、`safe_get_dividends`（None 対策・タイムゾーン除去）、財務諸表の取得失敗時は空の DataFrame で継続。
- 自己資本・総資産の行名は、複数の候補名から自動検出します。
- 配当はこの段階では**生の値**です（特別配当の補正はスコアリング側で行います）。

```bash
python jpx_screening_fetch.py input/jpx_all.csv      # 全銘柄
python jpx_screening_fetch.py input/topix_core30.csv # 動作確認用（30銘柄）
```

---

# 🧮 ② jpx_scoring_engine.py — スコアリング

## 概要
`output_financial_dividend_merged.csv` を読み込み、銘柄ごとに **配当 40 点 + 財務 30 点 + 収益性 30 点 = 最大 100 点** で評価します。
各軸で検出した問題点は `Problem` 列に `/` 区切りで記録されます。

```
例）配当性向100%以上/営業CF合計マイナス/ROE低い
```

## A. 配当スコア（最大40点）

**特別配当の補正（先に実施）**
記念配当などによる見かけ上の増減を補正します。

```
前年 > 0  かつ  当年 ≥ 前年×1.8  かつ  翌年 ≤ 当年×0.7  → 当年を max(前年, 翌年) に補正
```

**連続有配年数による加点**
当年は配当が出揃っていないため、**当年を除いた完了年**で、直近から遡った連続有配年数（streak）を数えます。

| 連続有配 | 加減点 | Problem |
|---|---|---|
| 完了年すべて有配（10年） | +20 | — |
| 5年以上10年未満 | +10 | `有配5年以上10年未満` |
| 4年 | +5 | `有配4年` |
| 4年未満 | −40 | `直近4年に無配あり` |

途中で一時的に無配だった銘柄は、無配より前の実績は評価に入れず、無配の後に続く連続有配の期間だけで評価されます。
5年・4年の枠に入った銘柄は、以降の増配・減配・平均増配率を**有配期間（＋当年）だけ**で計算します（無配期間の 0→0 が「据え置き＝増配」として加点されるのを防ぐため）。

**その他の加点・減点**

| 項目 | 内容 |
|---|---|
| 増配年数 | 据え置きも増配扱い。1回につき +2（最大 +20）。0回なら `増配なし` |
| 減配 | 最新年（当年）の比較は除外して判定。1回以上：−1 ／ 2回以上：さらに −(回数×10)（`2回減配あり`）／ 3回以上：`3回以上減配あり` |
| 配当性向（直近4年） | 配当 ÷ EPS。100%以上：1回ごとに −5（`配当性向100%以上`）／ 70%以上は2回目から −2（`配当性向70%以上2回`） |
| 平均増配率 | 最新年を除く増配率の平均。3%以下：−1 ／ 1.5%以下：さらに −2 ／ 0%：さらに −17 |

- スコアが 38 点以上なら **「累進」フラグ** を付与し、40 点（満点）に補正します。実質的に、10年間有配が続き、減配がほぼない銘柄です。
- マイナスは 0 に丸めます。
- 平均増配率は `AvgGrowthRate` 列、累進フラグは `CumulativeDividend` 列に出力され、③で利用します。

## B. 財務スコア（最大30点）

| 項目 | 内容 |
|---|---|
| 自己資本比率（最新年） | 40%以上：+10 ／ 30%以上：+5 ／ 未満：`自己資本比率低い` |
| 営業CF（直近4年） | 全年プラス：+8 ／ 合計プラス：+4（マイナスなら `営業CF合計マイナス`） |
| 現金 ÷ 時価総額 | 10%以上：+8 ／ 未満：`現金比率低い` |
| 時価総額による減点 | 1,000億円以上：0 ／ 400億円以上：−3 ／ 100億円以上：−5 ／ 未満：−10 |

## C. 収益性スコア（最大30点）

| 項目 | 内容 |
|---|---|
| ROE | 10%以上：+10 ／ 5%以上：+5 ／ 未満：`ROE低い` |
| 売上高（直近4年） | 前年比で増収の回数×2（最大 +6）。3年連続増収なら +4。0回なら `減収傾向` |
| EPS | プラス：+10 ／ 以外：`EPS低い` |

## 出力
`scored_output.csv`（TotalScore の降順）

`Symbol, Company, DividendScore, FinancialScore, ProfitScore, TotalScore, MarketCap, Problem, AvgGrowthRate, CumulativeDividend`

---

# 🎯 ③ jpx_yield_filter.py — ウォッチリストと今月の買い時

## 概要
スコアリング結果から **①ゲート → ②ウォッチリスト → ③今月の買い時** の順に絞り込みます。

```bash
python jpx_yield_filter.py [TotalScore下限] [増配率枠の増配率下限] [ウォッチリスト上限] [今月の買い時の件数]
python jpx_yield_filter.py 75 0.25 100 10     # 既定値（週次ジョブでは 75 0.25 を指定）
```

| 引数 | 既定値 | 内容 |
|---|---|---|
| TotalScore下限 | 75 | ゲートの必須条件 |
| 増配率枠の増配率下限 | 0.25 | 増配率枠にだけ使う（高利回り枠には求めない） |
| ウォッチリスト上限 | 100 | 超えた場合は2年平均利回りの高い順に残す |
| 今月の買い時の件数 | 10 | ☆◎〇の上位から選ぶ件数 |

## ① ゲート（ネット接続不要・すべて必須）

次の3つをすべて満たす銘柄だけが、yfinance への問い合わせ対象になります。

1. **累進フラグあり**（10年間有配を続けている）
2. **重大な問題なし**：`Problem` 列に次の4つが**1つも含まれない**
   - `配当性向100%以上` ／ `営業CF合計マイナス` ／ `自己資本比率低い` ／ `EPS低い`
   - 営業CF・EPS は、データが取得できていない場合も同じタグが付きます。
   - `現金比率低い` `ROE低い` `減収傾向` `配当性向70%以上2回` は、業種や程度の問題なので除外には使いません。
3. **TotalScore が下限以上**

## ② ウォッチリスト

ゲートを通った銘柄のうち、**次のどちらかを満たす銘柄**を残します（過去2年の平均利回りで判定）。

```
高利回り枠 : 2年平均利回り ≥ 規模別の基準
増配率枠   : 2年平均利回り ≥ 3% かつ 平均増配率 ≥ 増配率下限（既定 25%）
```

規模別の基準（大型株ほど低い基準にして、小型株への偏りを抑えます）

| 超大型（1兆円〜） | 大型（3,000億円〜） | 中型（1,000億円〜） | 小型（400億円〜） | 超小型 |
|---|---|---|---|---|
| 3.0% | 3.5% | 4.0% | 4.5% | 5.0% |

- 時価総額が不明な銘柄は、最も厳しい基準（5.0%）を適用します。
- **「高利回り枠」や「増配率枠」のどちらで入ったかは `WatchType` 列で確認できます。**
- 件数が上限を超えたときは、2年平均利回りの高い順に上限まで残します。

## ③ 今月の買い時

ウォッチリストのうち、買いシグナルが ☆ ◎ 〇 の銘柄を、**☆ → ◎ → 〇の順に並べ、同順位なら割安度の高い順**に上位 N 件選び、`MonthlyPick` 列に `Y` を付けます。
同一セクターの上限はありません（毎月の購入で平準化する前提です）。

## 取得・算出する指標

| 指標 | 内容 |
|---|---|
| DividendYield | 直近365日の配当合計 ÷ 現在株価 |
| AvgYield2Y / MaxYield2Y | **直近12か月ごとの2期間**（直近365日と、その前の365日）について「配当 ÷ 期間の最安値」「配当 ÷ 期間の平均株価」を算出し、その平均値・最大値 |
| Valuation（割安度） | 現在利回り ÷ 2年平均利回り（1を超えるほど割安） |
| SizeCategory | 時価総額で 超大型／大型／中型／小型／超小型 |
| SectorJP | yfinance のセクターを GICS 11分類の日本語に変換（`utils/sector_map.py`） |
| SplitFlag | 直近1年以内に株式分割があれば `Split` |

> 2年平均を「暦年」ではなく「直近12か月ごと」で計算するのは、当年の配当が出揃う前でも、常に12か月分どうしで比較するためです。
> 暦年で計算すると、年の途中は当年の配当が少なく、平均利回りが低く出て、買い時が出やすくなってしまいます。

## 買いシグナル（BuySignal）
上から順に判定し、最初に該当したものを採用します。

| 判定 | 条件 |
|---|---|
| × | 利回り取得不可 ／ 現在利回り < 2年平均利回り ／ 利回り 1%未満 ／ 利回り 2%未満かつ平均増配率 50%未満 |
| △ | 利回り 3%未満かつ平均増配率 20%未満 |
| ☆ | 平均増配率 5%以上 かつ 累進フラグあり、かつ（利回り ≥ 平均×1.5 または 利回り ≥ 2年最高） |
| ◎ | 利回り ≥ 平均×1.35 または ≥ 最高×0.95 |
| 〇 | 利回り ≥ 平均×1.2 または ≥ 最高×0.8 |
| △ | 利回り ≥ 平均（上記に該当しない場合） |
| × | 上記以外 |

## 出力
`yield_filtered_output.csv`（ウォッチリスト。今月の買い時が先頭に、☆◎〇の順で並びます）

`Symbol, Company, CurrentPrice, TotalScore, DividendYield, AvgYield2Y, MaxYield2Y, Valuation, MarketCap, SizeCategory, SectorJP, SplitFlag, BuySignal, WatchType, Problem, AvgGrowthRate, CumulativeDividend, MonthlyPick`

---

# 📝 ④ makeprompt.py — NotebookLM 用プロンプト生成

```bash
python makeprompt.py yield_filtered_output.csv        # MonthlyPick=Y をすべて対象
python makeprompt.py yield_filtered_output.csv 5      # 件数を指定すると、優先度順の上位5件だけ
```

1. `MonthlyPick = Y` の銘柄だけを対象にします（Y が1件もない、または `MonthlyPick` 列がない場合は、メッセージを出して終了します）。
2. セクター順に並べ替えます。
3. 各銘柄の Yahoo!ファイナンス（財務・プロフィール・配当）の URL 一覧を作成します。
4. 次の内容を含むプロンプトを `prompt_output.txt` に出力します。
   - 銘柄一覧（セクター・利回り・株価）と参照 URL
   - 除外判断の基準（成長性・減配・低利回り）
   - 銘柄ごとの分析項目（景気敏感、財務健全性、事業の強み・弱み、増配力、累進配当、政策との相性、グローバル展開、10年以上保有の適性、総合評価 A〜C）
   - 評価ランク別の買い足し上限額：A 20万円、B 10万円、C 2万円（それぞれ許容値あり）に応じた買い足し数量の調整指示
   - Excel 貼り付け用の「証券コード｜買い足し数量｜日付」表の出力指示

> 買い足し数量の計算には、手元の保有状況ファイル（`portfolio_result_all.csv`）を NotebookLM に別途読み込ませる前提です。このファイルはリポジトリには含まれません。

---

# 🤖 月次の購入判定（Gemini API）

NotebookLM 用プロンプト生成とは独立して、Gemini API を使った購入判定と購入プラン作成をローカルで実行できます。Gemini は情報抽出と定性的な分析を行い、利回り・減配判定、枠の分類、購入量の計算は Python が担います。AI出力だけで自動発注はしません。

## 役割分担

| 処理 | 担当 |
|---|---|
| Yahoo!ファイナンスの財務・プロフィール・配当ページ（3ページ）の情報抽出、成長性などの定性的な分析 | Gemini（銘柄ごとに1回。結果は銘柄単位でキャッシュ） |
| 前期普通配当と現在株価からの利回り計算、減配判定、`高配当枠`／`特別枠`／`除外`／`要確認` の分類 | Python |
| 購入数量・予算・保有額上限の計算、条件付き通過銘柄の評価上限 | Python |
| 最終的な購入判断・発注 | 利用者 |

「減配だが通過」「配当未定だが通過」の銘柄は、Python 側でも評価を C に固定します。前期配当が特別配当・記念配当を含む可能性がある場合は、減配と決めつけず `要確認` に回します。

## 購入量の計算

`buy_config.py` の既定値は `PURCHASE_MODE="balance"`（底上げ方式）です。`--mode fixed` または設定値を `"fixed"` にすると、従来方式に切り替わります。

- 高配当枠は `BUDGET_HIGH_DIV=100,000` 円の月予算内で、買い足し後の保有評価額が最も低い銘柄に1株ずつ配ります。同額の場合は証券コード順です。上限・残予算を超える株は買わず、予算を無理に使い切りません。
- 評価額の上限は A 20万円、B 10万円、C 2万円で、上限許容率は 5% です。条件付き通過銘柄は C 扱いです。
- 特別枠は高配当枠の予算外です。現在の設定では購入額は基本額の1.1倍（11,000円）まで、買い足し後の保有額は特別枠上限20,000円の許容分を含めて21,000円までです。
- 株価が0または欠損の場合は0株とし、備考に「株価不明」と記録します。

## 実行方法

ルートで実行します（Bash が必要です）。

```bash
pip install -r gemini/requirements.txt
bash run_monthly.sh
bash run_monthly.sh --date 2027/01/04      # 約定日を指定
bash run_monthly.sh --limit 3 --no-mykabu  # 先頭3銘柄だけ試す。mykabu.csv は更新しない
bash run_monthly.sh --force                # 今回の判定対象をキャッシュを使わず再判定
bash run_portfolio_monthly.sh 202612       # 指定月の保有結果CSVを別途作成
```

`run_monthly.sh` はテスト、週次CSVの取り込み、保有データ更新、Gemini 判定、購入プラン作成を順に行い、通常実行では購入予定を `mykabu.csv` に追記します。`--limit` を指定した試し実行では `mykabu.csv` は更新されません。

`--redo 2479` による銘柄指定の再判定は、現行の `run_monthly.sh`／`gemini/judge_buy.py` では未対応です。キャッシュを無視して今回の判定対象全体を再判定する場合は `--force` を使います。

`run_portfolio_monthly.sh` は `run_monthly.sh` からは呼び出されない独立コマンドです。出力先は `local/data/monthly/portfolio_result_YYYYMM.csv` です。

主な出力は `gemini/output/judge/` 配下の判定 JSON・一覧 CSV・購入プラン Markdown/CSV です。銘柄単位の Gemini 判定キャッシュも同じく `gemini/output/` 配下に保存されます。

## APIキーと個人データ

- APIキーはコードや Git に置きません。推奨保存先は `local/secrets/gemini_api_key.txt` です。環境変数 `GEMINI_API_KEY`、`--key-file`／`GEMINI_KEY_FILE` も使えます。
- キーのファイルがリポジトリ内にあり、`.gitignore` で無視されていない場合は、スクリプトが利用を停止します。
- `mykabu.csv`、ポートフォリオCSV、購入プランなどの個人データは `local/` または `gemini/output/` に置き、公開しません。`mykabu.csv` 更新前には `local/data/backup/mykabu_YYYYMMDD.csv` にバックアップします。
- Gemini 用依存パッケージはルートの `requirements.txt` と分け、`gemini/requirements.txt` で管理します。

## ローカルテストと確認状況

月次処理は次のテストを実行してから開始します。個別に実行する場合:

```bash
python gemini/test_calc_buy_qty.py
python gemini/test_update_mykabu.py
```

購入量テストでは予算・上限、特別枠、条件付き通過、株価不明時の停止などを確認します。保有データ更新テストでは CRLF と日付表記、同日再実行時の置換、約定日前ロットの除外、バックアップなどを確認します。

実データでは7〜8銘柄で動作確認済みです。NotebookLM と Gemini の枠分類は10銘柄で一致し、評価は7銘柄中5銘柄で一致しました。評価が A/B 間で揺れる銘柄がありましたが、確認時点の予算では購入量に影響しませんでした。これは確認時点の結果であり、将来の判定一致を保証するものではありません。

## 今後の対応・注意点

- `makeprompt.py` の底上げ方式対応は別作業として進行中です。この月次 Gemini 経路の設定・購入量計算とは別に扱います。
- `gemini/requirements.txt` の push と、追跡中の `utils/__pycache__` の解除は別途対応が必要です。
- 保有銘柄の売却判断（`holdings_review`）は未確定で、しきい値は仮です。Gemini は判断材料の提示に限ります。
- Gemini 評価の揺れを抑える出力固定は未検証です。
- 銘柄コード `7814` は特別配当の疑いがあり、通常配当の確認待ちです。
- グロース株向けのカスタマイズは、友人による動作確認後に検討します。

# ⚙️ GitHub Actions

| ワークフロー | 実行タイミング | 内容 |
|---|---|---|
| `run-fetch.yml` | 毎週金曜 21:10 UTC（土曜 06:10 JST） | ① を実行し、`output/output_financial_dividend_merged.csv` をコミット |
| `weekly_scoring_filter.yml` | 毎週月曜 06:35 UTC（15:35 JST） | ②③④ を実行し、結果を `output/` にコミット |

どちらも手動実行（`workflow_dispatch`）ができます。スケジュール実行は、GitHub 側の混雑で遅れることがあります。月曜の終値を確実に使いたいときは、大引け（15:30）の後に `weekly_scoring_filter.yml` を手動実行してください。

2つのワークフローは同じ実行グループ（`concurrency`）に入れてあり、同時には動きません。先に動いているほうが終わるまで、あとから来たほうは待ちます。

各ワークフローの最後に、GitHub Actions の実行ページへ結果サマリーを出力します。JPXデータ取得は月末週の実行判定も報告し、処理ステップの成否、成果物CSVの列・行数・銘柄数、今月の買い候補数を確認します。処理失敗や空・不正な成果物があれば警告を表示します。買い候補が0件で `No data.` が出力される場合は、正常なケースとして報告します。このチェックは成果物を変更せず、ソース修正やPR作成も行いません。

**週次ジョブの流れ（`weekly_scoring_filter.yml`）**

1. `output/output_financial_dividend_merged.csv` をカレントディレクトリにコピー
2. `python jpx_scoring_engine.py`
3. `python jpx_yield_filter.py 75 0.25`
4. `echo "No data." > prompt_output.txt` のあとに `python makeprompt.py yield_filtered_output.csv`（今月の買い時が0件の週は `No data.` のまま残ります）
5. 次の3ファイルを `output/` に移してコミット・プッシュ

| コミットされるファイル | 内容 |
|---|---|
| `output/weekly_scored_output.csv` | 全銘柄のスコア |
| `output/weekly_filtered_output.csv` | ウォッチリスト（`MonthlyPick` 列で今月の買い時を確認） |
| `output/weekly_prompt_output.txt` | NotebookLM 用プロンプト |

> データ取得は yfinance への負荷が大きく（約1時間）、財務や配当はそれほど頻繁に変わらないため、週1回（土曜朝）に分けています。スコアリング以降は取得済みデータを使い、約10分で終わります。株価と利回りは、スコアリングを動かした時点の値になります。月曜の大引け（15:30）より前に動くと、終値ではなくその時点の株価が使われます。

---

# 🔧 調整できる設定

| 設定 | 場所 | 既定値 |
|---|---|---|
| ゲートの TotalScore 下限 | 週次ジョブの引数（1つ目） | 75 |
| 増配率枠の増配率下限 | 週次ジョブの引数（2つ目） | 0.25 |
| ウォッチリストの上限 | `jpx_yield_filter.py` の引数（3つ目） | 100 |
| 今月の買い時の件数 | `jpx_yield_filter.py` の引数（4つ目） | 10 |
| 規模別の利回り基準 | `jpx_yield_filter.py` の `YIELD_REQ_BY_SIZE` | 3.0〜5.0% |
| 増配率枠の最低2年平均利回り | `jpx_yield_filter.py` の `GROWTH_BRANCH_MIN_YIELD` | 3% |
| ゲートで除外する問題 | `jpx_yield_filter.py` の `CRITICAL_PROBLEMS` | 4種類 |
| 買い時として扱うシグナル | `jpx_yield_filter.py` の `BUY_TIERS` | ☆ ◎ 〇 |

---

# ⚠️ 既知の注意点

- **データ取得に失敗した銘柄は、ウォッチリストに入りません。** yfinance の取得に失敗（アクセス制限など）すると、その銘柄は黙って対象から外れ、週ごとに件数や顔ぶれがぶれることがあります。
- **ウォッチリストが0件になると、その週の出力はコミットされません。** `yield_filtered_output.csv` が空になり、`makeprompt.py` が読み込めずにエラー終了するためです。
- **特別配当の補正は、スコアリング（②）だけです。** ③ の利回り計算は補正していないので、記念配当があった年は2年平均利回りが高めに出ます。
- 財務データ・ROE・EPS・時価総額は、直近の取得（毎週土曜朝）時点の値です。決算発表の直後は、実際より古い値を使うことがあります。
- 配当の支払い日が少しずれると、直近12か月の期間に入る支払い回数が増減し、利回りがぶれることがあります。

---

# 📂 ディレクトリ構成

```
.
├── jpx_screening_fetch.py        # ① データ取得
├── jpx_scoring_engine.py         # ② スコアリング
├── jpx_yield_filter.py           # ③ ウォッチリスト・今月の買い時
├── makeprompt.py                 # ④ プロンプト生成
├── buy_config.py                 # 購入額・上限・判定設定
├── run_monthly.sh                # 月次のGemini購入判定
├── run_portfolio_monthly.sh      # 月次の保有結果CSV作成（独立コマンド）
├── utils/
│   ├── sector_map.py             # セクター日本語化
│   └── pipeline_summary.py       # Actions実行結果の要約・警告
├── tests/test_pipeline_summary.py # 要約・警告のオフラインテスト
├── gemini/
│   ├── judge_buy.py              # Gemini判定
│   ├── calc_buy_qty.py           # Python購入量計算
│   ├── portfolio_update.py       # 保有データ更新
│   ├── update_mykabu.py          # 購入予定のmykabu.csv反映
│   ├── test_calc_buy_qty.py      # 購入量テスト
│   ├── test_update_mykabu.py     # 保有データ更新テスト
│   └── requirements.txt          # Gemini用依存関係
├── portfolio/
│   └── jpx_portfolio_monthly.py  # 月次の保有結果CSV作成
├── input/
│   ├── jpx_all.csv               # JPX 全銘柄コード
│   └── topix_core30.csv          # テスト用（TOPIX Core30）
├── output/
│   ├── output_financial_dividend_merged.csv   # ① の出力（週次更新）
│   ├── weekly_scored_output.csv               # ② の出力（週次更新）
│   ├── weekly_filtered_output.csv             # ③ の出力（週次更新）
│   └── weekly_prompt_output.txt               # ④ の出力（週次更新）
├── .github/workflows/
│   ├── run-fetch.yml                  # 週次（土曜）：データ取得
│   └── weekly_scoring_filter.yml      # 週次：スコアリング〜プロンプト生成
├── old/                          # 初期の仕様メモ・試作
└── requirements.txt
```

要約スクリプトのローカルテストは、リポジトリのルートで次のコマンドを実行します（ネット接続不要）。

```bash
python -m unittest tests.test_pipeline_summary
```

---

# 🚀 ローカルでの実行手順

```bash
pip install -r requirements.txt

# ① データ取得（全銘柄は時間がかかるため、まずは Core30 で動作確認）
python jpx_screening_fetch.py input/topix_core30.csv

# ② スコアリング（カレントディレクトリの output_financial_dividend_merged.csv を読み込む）
python jpx_scoring_engine.py

# ③ ウォッチリスト・今月の買い時
python jpx_yield_filter.py 75 0.25

# ④ プロンプト生成
python makeprompt.py yield_filtered_output.csv
```

各スクリプトは**カレントディレクトリ**のファイルを読み書きします。
GitHub Actions 上では、実行後に `output/` 配下へ移動してコミットしています。
ローカルで生成される `prompt_output.txt` などは、リポジトリにコミットしないようにしてください。

---

# 🚧 今後の拡張案

- 可視化ダッシュボードの追加
- バックテスト機能の実装
- Web UI 化（Streamlit）
- AI による銘柄レポート生成

---

> ⚠️ 本ツールは個人の情報整理を目的としたものであり、投資の勧誘・助言ではありません。
> yfinance のデータには欠損・誤りが含まれる場合があります。投資判断は必ずご自身で行ってください。

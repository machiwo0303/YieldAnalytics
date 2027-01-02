import argparse
import csv
import math
import os
from pathlib import Path


CSV_SPECS = {
    "fetch": [
        {
            "path": Path("output/output_financial_dividend_merged.csv"),
            "label": "取得データ",
            "columns": (
                "Symbol", "Company", "Year", "Revenue", "EquityRatio",
                "OperatingCF", "Cash", "Dividend", "Count", "ROE", "EPS",
                "MarketCap",
            ),
            "keys": ("Symbol", "Year"),
            "numbers": (
                "Year", "Revenue", "EquityRatio", "OperatingCF", "Cash",
                "Dividend", "Count", "ROE", "EPS", "MarketCap",
            ),
            "unique_symbols": False,
        },
    ],
    "weekly": [
        {
            "path": Path("output/weekly_scored_output.csv"),
            "label": "スコア結果",
            "columns": (
                "Symbol", "Company", "DividendScore", "FinancialScore",
                "ProfitScore", "TotalScore", "MarketCap", "Problem",
                "AvgGrowthRate", "CumulativeDividend",
            ),
            "keys": ("Symbol", "TotalScore"),
            "numbers": (
                "DividendScore", "FinancialScore", "ProfitScore", "TotalScore",
                "MarketCap", "AvgGrowthRate",
            ),
            "unique_symbols": True,
        },
        {
            "path": Path("output/weekly_filtered_output.csv"),
            "label": "フィルター結果",
            "columns": (
                "Symbol", "Company", "CurrentPrice", "TotalScore",
                "DividendYield", "AvgYield2Y", "MaxYield2Y", "Valuation",
                "MarketCap", "SizeCategory", "SectorJP", "SplitFlag",
                "BuySignal", "WatchType", "Problem", "AvgGrowthRate",
                "CumulativeDividend", "MonthlyPick",
            ),
            "keys": ("Symbol",),
            "numbers": (
                "CurrentPrice", "TotalScore", "DividendYield", "AvgYield2Y",
                "MaxYield2Y", "Valuation", "MarketCap", "AvgGrowthRate",
            ),
            "unique_symbols": True,
        },
    ],
}

STEP_NAMES = {
    "fetch": (
        ("FETCH_OUTCOME", "銘柄データ取得"),
        ("PUBLISH_OUTCOME", "成果物の保存"),
    ),
    "weekly": (
        ("SCORE_OUTCOME", "スコアリング"),
        ("FILTER_OUTCOME", "利回りフィルター"),
        ("PROMPT_OUTCOME", "プロンプト生成"),
        ("PUBLISH_OUTCOME", "成果物の保存"),
    ),
}


def _read_csv_report(spec, root_dir):
    path = root_dir / spec["path"]
    warnings = []
    lines = [f"### {spec['label']}: `{path.as_posix()}`"]

    try:
        with path.open("r", encoding="utf-8-sig", newline="") as csv_file:
            reader = csv.DictReader(csv_file)
            columns = reader.fieldnames or []
            if not columns:
                warnings.append(f"{path}: CSVにヘッダーがありません。")
                return lines + ["- ヘッダーなし"], warnings

            duplicate_headers = sorted({
                column for column in columns if columns.count(column) > 1
            })
            if duplicate_headers:
                warnings.append(
                    f"{path}: 重複した列名があります: {', '.join(duplicate_headers)}"
                )

            missing_columns = [
                column for column in spec["columns"] if column not in columns
            ]
            if missing_columns:
                warnings.append(
                    f"{path}: 必須列がありません: {', '.join(missing_columns)}"
                )

            row_count = 0
            symbols = set()
            duplicate_symbols = set()
            seen_symbols = set()
            missing_keys = {key: 0 for key in spec["keys"]}
            invalid_numbers = {key: 0 for key in spec["numbers"]}
            years = []
            monthly_picks = 0
            invalid_monthly_picks = 0
            malformed_rows = 0

            for row in reader:
                if not any(value not in (None, "") for value in row.values()):
                    continue
                row_count += 1

                if None in row:
                    malformed_rows += 1

                for key in spec["keys"]:
                    value = row.get(key)
                    if value is None or not value.strip():
                        missing_keys[key] += 1

                symbol = row.get("Symbol")
                if symbol:
                    symbols.add(symbol)
                    if symbol in seen_symbols:
                        duplicate_symbols.add(symbol)
                    seen_symbols.add(symbol)

                for column in spec["numbers"]:
                    value = row.get(column)
                    if value is None or not value.strip():
                        continue
                    try:
                        number = float(value)
                    except ValueError:
                        invalid_numbers[column] += 1
                        continue
                    if not math.isfinite(number):
                        invalid_numbers[column] += 1

                year_value = row.get("Year")
                if year_value:
                    try:
                        years.append(int(float(year_value)))
                    except ValueError:
                        pass

                monthly_pick = row.get("MonthlyPick")
                if monthly_pick == "Y":
                    monthly_picks += 1
                elif monthly_pick not in (None, ""):
                    invalid_monthly_picks += 1

    except (OSError, UnicodeError, csv.Error) as error:
        warnings.append(f"{path}: CSVを読み込めません: {error}")
        return lines + ["- 読み込み失敗"], warnings

    lines.append(f"- データ行数: {row_count:,}")
    if "Symbol" in columns:
        lines.append(f"- 銘柄数: {len(symbols):,}")
    if years:
        lines.append(f"- 対象年: {min(years)}〜{max(years)}")
    if "MonthlyPick" in columns:
        lines.append(f"- MonthlyPick=Y: {monthly_picks:,}件")

    if row_count == 0:
        warnings.append(f"{path}: データ行が0件です。")
    if malformed_rows:
        warnings.append(
            f"{path}: 列数がヘッダーと一致しない行が{malformed_rows:,}件あります。"
        )
    for key, count in missing_keys.items():
        if count:
            warnings.append(f"{path}: `{key}` が空の行が{count:,}件あります。")
    for column, count in invalid_numbers.items():
        if count:
            warnings.append(
                f"{path}: `{column}` が数値でない、または有限値でない行が"
                f"{count:,}件あります。"
            )
    if spec["unique_symbols"] and duplicate_symbols:
        warnings.append(
            f"{path}: 銘柄コード重複が{len(duplicate_symbols):,}件あります。"
        )
    if invalid_monthly_picks:
        warnings.append(
            f"{path}: `MonthlyPick` が空欄または `Y` 以外の行が"
            f"{invalid_monthly_picks:,}件あります。"
        )
    if row_count == 0:
        lines.append("- データ行なし")

    return lines, warnings


def build_pipeline_report(pipeline, env=None, root_dir=None):
    env = os.environ if env is None else env
    root_dir = Path.cwd() if root_dir is None else Path(root_dir)
    names = {"fetch": "JPXデータ取得", "weekly": "週次スコアリング・フィルター"}
    job_status = env.get("JOB_STATUS", "unknown").lower()
    lines = [f"## パイプライン実行結果: {names[pipeline]}", ""]
    warnings = []

    lines.append(f"- ワークフロー結果: **{job_status}**")
    if job_status != "success":
        warnings.append(f"ワークフローの実行結果は `{job_status}` です。")

    outcomes = []
    for env_name, label in STEP_NAMES[pipeline]:
        outcome = env.get(env_name, "unknown").lower()
        outcomes.append(outcome)
        lines.append(f"- {label}: `{outcome}`")
        if outcome in ("failure", "cancelled"):
            warnings.append(f"{label}の結果は `{outcome}` です。")

    if all(outcome == "success" for outcome in outcomes):
        lines.extend(["", "## 成果物チェック", ""])
        for spec in CSV_SPECS[pipeline]:
            report_lines, artifact_warnings = _read_csv_report(spec, root_dir)
            lines.extend(report_lines)
            lines.append("")
            warnings.extend(artifact_warnings)

        if pipeline == "weekly":
            prompt_path = root_dir / "output/weekly_prompt_output.txt"
            try:
                prompt = prompt_path.read_text(encoding="utf-8")
            except (OSError, UnicodeError) as error:
                warnings.append(f"{prompt_path}: プロンプトを読み込めません: {error}")
                lines.append(f"### プロンプト: `{prompt_path.as_posix()}`")
                lines.append("- 読み込み失敗")
            else:
                lines.append(f"### プロンプト: `{prompt_path.as_posix()}`")
                if prompt.strip() == "No data.":
                    lines.append("- 買い候補なし（`No data.`）")
                else:
                    url_count = prompt.count("https://finance.yahoo.co.jp/quote/")
                    lines.append(f"- 文字数: {len(prompt):,}")
                    lines.append(f"- Yahoo!ファイナンス参照URL数: {url_count:,}")
                    if not prompt.strip():
                        warnings.append(f"{prompt_path}: プロンプトが空です。")
    else:
        lines.extend(["", "成果物チェック: 処理または保存が完了していないため省略しました。"])

    if warnings:
        lines.extend(["", "## 警告"])
        lines.extend(f"- {warning}" for warning in warnings)
    else:
        lines.extend(["", "問題を検知しませんでした。"])

    return "\n".join(lines) + "\n", warnings


def main():
    parser = argparse.ArgumentParser(description="Summarize a GitHub Actions pipeline run.")
    parser.add_argument("pipeline", choices=("fetch", "weekly"))
    args = parser.parse_args()

    report, warnings = build_pipeline_report(args.pipeline)
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as summary_file:
            summary_file.write(report)
    else:
        print(report, end="")

    for warning in warnings:
        command_message = (
            warning.replace("%", "%25")
            .replace("\r", "%0D")
            .replace("\n", "%0A")
        )
        print(f"::warning title=Pipeline quality check::{command_message}")


if __name__ == "__main__":
    main()

import csv
import tempfile
import unittest
from pathlib import Path

from utils.pipeline_summary import build_pipeline_report


FETCH_COLUMNS = [
    "Symbol", "Company", "Year", "Revenue", "EquityRatio", "OperatingCF",
    "Cash", "Dividend", "Count", "ROE", "EPS", "MarketCap",
]
SCORED_COLUMNS = [
    "Symbol", "Company", "DividendScore", "FinancialScore", "ProfitScore",
    "TotalScore", "MarketCap", "Problem", "AvgGrowthRate",
    "CumulativeDividend",
]
FILTERED_COLUMNS = [
    "Symbol", "Company", "CurrentPrice", "TotalScore", "DividendYield",
    "AvgYield2Y", "MaxYield2Y", "Valuation", "MarketCap", "SizeCategory",
    "SectorJP", "SplitFlag", "BuySignal", "WatchType", "Problem",
    "AvgGrowthRate", "CumulativeDividend", "MonthlyPick",
]


def write_csv(path, columns, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


class PipelineSummaryTests(unittest.TestCase):
    def test_fetch_success_reports_ticker_and_year_counts(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            write_csv(
                Path(temp_dir) / "output/output_financial_dividend_merged.csv",
                FETCH_COLUMNS,
                [
                    {"Symbol": "1301.T", "Company": "Test", "Year": "2026",
                     "Dividend": "50", "Count": "1"},
                ],
            )
            env = {
                "JOB_STATUS": "success",
                "FETCH_OUTCOME": "success",
                "PUBLISH_OUTCOME": "success",
            }
            report, warnings = build_pipeline_report("fetch", env, temp_dir)

        self.assertIn("銘柄数: 1", report)
        self.assertIn("対象年: 2026〜2026", report)
        self.assertEqual([], warnings)

    def test_failed_stage_does_not_inspect_stale_committed_output(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            write_csv(
                Path(temp_dir) / "output/output_financial_dividend_merged.csv",
                FETCH_COLUMNS,
                [{"Symbol": "1301.T", "Year": "2026"}],
            )
            env = {
                "JOB_STATUS": "failure",
                "FETCH_OUTCOME": "failure",
                "PUBLISH_OUTCOME": "skipped",
            }
            report, warnings = build_pipeline_report("fetch", env, temp_dir)

        self.assertIn("成果物チェック: 処理または保存が完了していないため省略しました。", report)
        self.assertTrue(any("ワークフローの実行結果" in warning for warning in warnings))
        self.assertFalse(any("必須列" in warning for warning in warnings))

    def test_weekly_success_reports_zero_picks_without_warning(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            write_csv(
                Path(temp_dir) / "output/weekly_scored_output.csv",
                SCORED_COLUMNS,
                [{"Symbol": "1301.T", "TotalScore": "80"}],
            )
            write_csv(
                Path(temp_dir) / "output/weekly_filtered_output.csv",
                FILTERED_COLUMNS,
                [{"Symbol": "1301.T", "MonthlyPick": ""}],
            )
            (Path(temp_dir) / "output/weekly_prompt_output.txt").write_text(
                "No data.", encoding="utf-8"
            )
            env = {
                "JOB_STATUS": "success",
                "SCORE_OUTCOME": "success",
                "FILTER_OUTCOME": "success",
                "PROMPT_OUTCOME": "success",
                "PUBLISH_OUTCOME": "success",
            }
            report, warnings = build_pipeline_report("weekly", env, temp_dir)

        self.assertIn("MonthlyPick=Y: 0件", report)
        self.assertIn("買い候補なし（`No data.`）", report)
        self.assertEqual([], warnings)

    def test_weekly_invalid_empty_output_raises_warning(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            write_csv(
                Path(temp_dir) / "output/weekly_scored_output.csv",
                SCORED_COLUMNS,
                [],
            )
            write_csv(
                Path(temp_dir) / "output/weekly_filtered_output.csv",
                FILTERED_COLUMNS,
                [],
            )
            (Path(temp_dir) / "output/weekly_prompt_output.txt").write_text(
                "Generated prompt", encoding="utf-8"
            )
            env = {
                "JOB_STATUS": "success",
                "SCORE_OUTCOME": "success",
                "FILTER_OUTCOME": "success",
                "PROMPT_OUTCOME": "success",
                "PUBLISH_OUTCOME": "success",
            }
            _, warnings = build_pipeline_report("weekly", env, temp_dir)

        self.assertTrue(any(
            "weekly_scored_output.csv" in warning and "0件" in warning
            for warning in warnings
        ))
        self.assertTrue(any(
            "weekly_filtered_output.csv" in warning and "0件" in warning
            for warning in warnings
        ))

    def test_weekly_missing_column_is_reported(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            write_csv(
                Path(temp_dir) / "output/weekly_scored_output.csv",
                ["Symbol", "TotalScore"],
                [{"Symbol": "1301.T", "TotalScore": "80"}],
            )
            write_csv(
                Path(temp_dir) / "output/weekly_filtered_output.csv",
                FILTERED_COLUMNS,
                [],
            )
            (Path(temp_dir) / "output/weekly_prompt_output.txt").write_text(
                "No data.", encoding="utf-8"
            )
            env = {
                "JOB_STATUS": "success",
                "SCORE_OUTCOME": "success",
                "FILTER_OUTCOME": "success",
                "PROMPT_OUTCOME": "success",
                "PUBLISH_OUTCOME": "success",
            }
            _, warnings = build_pipeline_report("weekly", env, temp_dir)

        self.assertTrue(any("必須列がありません" in warning for warning in warnings))


if __name__ == "__main__":
    unittest.main()

"""Purpose: Verify rule semantics, input validation, and data-driven CLI behavior."""

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from fractions import Fraction
from pathlib import Path

from monitor.engine import evaluate
from monitor.models import AlertRule, DiskSnapshot
from monitor.parser import load_rules, load_snapshots


ROOT = Path(__file__).resolve().parents[1]


def row(day: int, host: str, used: float, total: float = 100, inode: float = 50) -> DiskSnapshot:
    return DiskSnapshot(date(2031, 4, day), host, Fraction(str(used)), Fraction(str(total)), Fraction(str(inode)))


def rule(identifier: str, host: str, kind: str, **parameters: object) -> AlertRule:
    exact = {key: Fraction(str(value)) if isinstance(value, float) else value for key, value in parameters.items()}
    return AlertRule(identifier, host, kind, exact)


class RuleBehaviorTests(unittest.TestCase):
    def test_utilization_boundaries_rearm_and_independent_rules(self) -> None:
        history = [row(1, "cedar", 85), row(2, "cedar", 82), row(3, "cedar", 81.9), row(4, "cedar", 85)]
        alerts = evaluate(history, [rule("alarm-z", "cedar", "utilization_pct", threshold_pct=85, hysteresis_pct=3), rule("alarm-a", "cedar", "utilization_pct", threshold_pct=80, hysteresis_pct=2)])
        self.assertEqual([(a.date.day, a.rule_id) for a in alerts], [(1, "alarm-a"), (1, "alarm-z"), (4, "alarm-z")])

    def test_growth_requires_consecutive_calendar_days_and_fires_once_per_streak(self) -> None:
        history = [row(5, "fern", 10), row(4, "fern", 0), row(6, "fern", 20), row(7, "fern", 30), row(8, "fern", 30), row(9, "fern", 40), row(11, "fern", 60), row(12, "fern", 70), row(13, "fern", 80)]
        alerts = evaluate(history, [rule("g", "fern", "daily_growth_gb", min_delta_gb=10, streak_days=2)])
        self.assertEqual([a.date.day for a in alerts], [6, 13])

    def test_prediction_uses_mean_calendar_normalized_transition_rates(self) -> None:
        history = [row(1, "birch", 10, 100), row(2, "birch", 20, 100), row(4, "birch", 40, 100), row(5, "birch", 80, 100), row(6, "birch", 70, 100), row(7, "birch", 90, 100)]
        alerts = evaluate(history, [rule("forecast", "birch", "days_to_full", lookback_days=2, max_days_left=1)])
        self.assertEqual([a.date.day for a in alerts], [5])

    def test_prediction_does_not_alert_without_enough_transitions_or_positive_growth(self) -> None:
        history = [row(1, "elm", 90), row(2, "elm", 95), row(3, "elm", 90)]
        alerts = evaluate(history, [rule("f", "elm", "days_to_full", lookback_days=3, max_days_left=100)])
        self.assertEqual(alerts, [])

    def test_inode_alert_requires_previous_calendar_day_and_upward_crossing(self) -> None:
        history = [row(1, "ash", 40, inode=50), row(2, "ash", 40, inode=70), row(3, "ash", 40, inode=75), row(5, "ash", 40, inode=90), row(6, "ash", 40, inode=75)]
        alerts = evaluate(history, [rule("inode", "ash", "inode_divergence", min_gap_pct=25)])
        self.assertEqual([a.date.day for a in alerts], [2])

    def test_missing_rule_host_is_reported(self) -> None:
        warnings: list[str] = []
        self.assertEqual(evaluate([], [rule("x", "ghost", "inode_divergence", min_gap_pct=1)], warnings), [])
        self.assertIn("ghost", warnings[0])

    def test_daily_growth_one_day_exact_boundary_decrease_and_gap_reset(self) -> None:
        history = [row(1, "fern", 20), row(2, "fern", 30), row(3, "fern", 29), row(4, "fern", 39), row(6, "fern", 49), row(7, "fern", 59)]
        alerts = evaluate(history, [rule("one", "fern", "daily_growth_gb", min_delta_gb=10, streak_days=1)])
        self.assertEqual([alert.date.day for alert in alerts], [2, 4, 7])

    def test_prediction_exact_boundary_stays_active_then_rearms_and_refires(self) -> None:
        history = [row(1, "pine", 40), row(2, "pine", 50), row(3, "pine", 60), row(4, "pine", 60), row(5, "pine", 80)]
        alerts = evaluate(history, [rule("forecast", "pine", "days_to_full", lookback_days=1, max_days_left=5)])
        self.assertEqual([alert.date.day for alert in alerts], [2, 5])

    def test_prediction_zero_and_negative_growth_do_not_alert(self) -> None:
        for history in (
            [row(1, "oak", 30), row(2, "oak", 30)],
            [row(1, "oak", 50), row(2, "oak", 40), row(3, "oak", 30)],
        ):
            with self.subTest(history=history):
                self.assertEqual(evaluate(history, [rule("f", "oak", "days_to_full", lookback_days=1, max_days_left=100)]), [])

    def test_inode_exact_crossing_recross_and_first_high_value(self) -> None:
        history = [row(1, "ash", 40, inode=80), row(2, "ash", 40, inode=64), row(3, "ash", 40, inode=65), row(4, "ash", 40, inode=60), row(5, "ash", 40, inode=70)]
        alerts = evaluate(history, [rule("i", "ash", "inode_divergence", min_gap_pct=25)])
        self.assertEqual([alert.date.day for alert in alerts], [3, 5])

    def test_unsupported_rule_type_raises(self) -> None:
        with self.assertRaisesRegex(ValueError, "unsupported rule type"):
            evaluate([row(1, "host", 10)], [rule("unknown", "host", "other")])


class InputAndCliTests(unittest.TestCase):
    def test_parse_unsorted_csv_and_json(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            csv_path, json_path = Path(directory) / "measure.csv", Path(directory) / "policy.json"
            csv_path.write_text("date,host,used_gb,total_gb,inode_pct\n2032-01-02,nova,60,100,50\n2032-01-01,nova,50,100,50\n", encoding="utf-8")
            json_path.write_text(json.dumps([{"id": "custom-rule", "host": "nova", "type": "utilization_pct", "threshold_pct": 60, "hysteresis_pct": 5}]), encoding="utf-8")
            snapshots, rules = load_snapshots(csv_path), load_rules(json_path)
            self.assertEqual([a.date.isoformat() for a in evaluate(snapshots, rules)], ["2032-01-02"])

    def test_invalid_csv_values_duplicates_and_rule_configuration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.csv"
            path.write_text("date,host,used_gb,total_gb,inode_pct\n2032-01-01,nova,1,0,20\n", encoding="utf-8")
            warnings: list[str] = []
            self.assertEqual(load_snapshots(path, warnings=warnings), [])
            self.assertIn("total_gb", warnings[0])
            path.write_text("date,host,used_gb,total_gb,inode_pct\n2032-01-01,nova,1,10,20\n2032-01-01,nova,2,10,20\n", encoding="utf-8")
            warnings = []
            rows = load_snapshots(path, warnings=warnings)
            self.assertEqual(rows[0].used_gb, Fraction(2))
            self.assertIn("duplicate", warnings[0])
            path.write_text("[]", encoding="utf-8")
            config = Path(directory) / "rules.json"
            config.write_text(json.dumps([{"id": "same", "host": "nova", "type": "inode_divergence", "min_gap_pct": 2}, {"id": "same", "host": "nova", "type": "inode_divergence", "min_gap_pct": 3}]), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "duplicate rule ID"):
                load_rules(config)

    def test_invalid_date_columns_and_rule_parameters_are_actionable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            csv_path = Path(directory) / "input.csv"
            csv_path.write_text("date,host,used_gb\n2032-01-01,nova,4\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "missing required columns.*inode_pct"):
                load_snapshots(csv_path)
            csv_path.write_text("date,host,used_gb,total_gb,inode_pct\nnot-a-date,nova,4,10,20\n", encoding="utf-8")
            warnings: list[str] = []
            self.assertEqual(load_snapshots(csv_path, warnings=warnings), [])
            self.assertIn("CSV row 2", warnings[0])
            config = Path(directory) / "rules.json"
            config.write_text(json.dumps([{"id": "x", "host": "nova", "type": "future_rule"}]), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unknown rule type"):
                load_rules(config)
            config.write_text(json.dumps([{"id": "x", "host": "nova", "type": "daily_growth_gb", "min_delta_gb": 1, "streak_days": 0}]), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "streak_days at least 1"):
                load_rules(config)

    def test_reordered_extra_columns_and_blank_csv_rows(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "measurements.csv"
            path.write_text("extra,inode_pct,host,date,total_gb,used_gb\nnote,30,sky,2034-03-01,50,10\n,,,,,\n", encoding="utf-8-sig")
            snapshots = load_snapshots(path)
            self.assertEqual(len(snapshots), 1)
            self.assertEqual((snapshots[0].host, snapshots[0].used_gb), ("sky", 10))

    def test_csv_rejects_partial_rows_nonfinite_values_and_invalid_utf8(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "measurements.csv"
            for data, message in (
                ("date,host,used_gb,total_gb,inode_pct\n2034-03-01,sky,10,\n", "expected 5 fields"),
                ("date,host,used_gb,total_gb,inode_pct\n,sky,,\n", "expected 5 fields"),
                ("date,host,used_gb,total_gb,inode_pct\n2034-03-01,sky,NaN,50,20\n", "invalid date or numeric"),
                ("date,host,used_gb,total_gb,inode_pct\n2034-03-01,sky,Infinity,50,20\n", "invalid date or numeric"),
                ("date,host,used_gb,total_gb,inode_pct\n2034-03-02,sky,10,50,20,extra\n", "expected 5 fields"),
            ):
                path.write_text(data, encoding="utf-8")
                warnings: list[str] = []
                with self.subTest(message=message):
                    self.assertEqual(load_snapshots(path, warnings=warnings), [])
                    self.assertRegex(warnings[0], message)
            path.write_text('date,host,used_gb,total_gb,inode_pct\n2034-03-01,"sky,10,50,20\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Malformed CSV"):
                load_snapshots(path)
            path.write_bytes(b"date,host,used_gb,total_gb,inode_pct\n\xff")
            with self.assertRaisesRegex(ValueError, "not valid UTF-8"):
                load_snapshots(path)

    def test_duplicate_headers_and_missing_files_are_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.csv"
            path.write_text("date,host,used_gb,total_gb,inode_pct,host\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "duplicate column"):
                load_snapshots(path)
            with self.assertRaisesRegex(ValueError, "Cannot read CSV"):
                load_snapshots(Path(directory) / "missing.csv")
            with self.assertRaisesRegex(ValueError, "Cannot read rules"):
                load_rules(Path(directory) / "missing.json")

    def test_validation_error_reports_physical_row_after_blank_record(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "measurements.csv"
            path.write_text("date,host,used_gb,total_gb,inode_pct\n,,,,\n2034-03-01,sky,-1,50,20\n", encoding="utf-8")
            warnings: list[str] = []
            self.assertEqual(load_snapshots(path, warnings=warnings), [])
            self.assertRegex(warnings[0], "CSV row 3.*used_gb cannot be negative")

    def test_json_duplicate_keys_invalid_constants_and_parameter_types(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rules.json"
            invalid_documents = [
                ('[{"id":"a","id":"b"}]', "Duplicate JSON object key"),
                ('[{"id":"a","host":"h","type":"utilization_pct","threshold_pct":NaN,"hysteresis_pct":0}]', "Non-standard JSON constant"),
                ('[{"id":"a","host":"h","type":"utilization_pct","threshold_pct":Infinity,"hysteresis_pct":0}]', "Non-standard JSON constant"),
                ('[{"id":', "Invalid JSON"),
                ('[{"id":"a","host":"h","type":"daily_growth_gb","min_delta_gb":5,"streak_days":1.0}]', "streak_days must"),
                ('[{"id":"a","host":"h","type":"utilization_pct","threshold_pct":5,"hysteresis_pct":true}]', "hysteresis_pct must"),
                ('[{"id":"a","host":"h","type":"inode_divergence","min_gap_pct":1,"surprise":2}]', "unexpected parameter"),
                ('[{"id":"a","host":"h","type":"inode_divergence"}]', "missing parameter"),
                ('{"id":"a"}', "top-level list"),
            ]
            for content, message in invalid_documents:
                path.write_text(content, encoding="utf-8")
                with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                    load_rules(path)

    def test_hysteresis_cannot_exceed_threshold(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rules.json"
            path.write_text(json.dumps([{"id": "x", "host": "h", "type": "utilization_pct", "threshold_pct": 30, "hysteresis_pct": 31}]), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "hysteresis_pct <= threshold_pct"):
                load_rules(path)

    def test_end_to_end_cli_on_novel_unsorted_inputs_and_alert_order(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            csv_path, json_path = Path(directory) / "new.csv", Path(directory) / "new.json"
            csv_path.write_text(
                "date,host,used_gb,total_gb,inode_pct\n"
                "2033-02-03,quartz,60,100,80\n"
                "2033-02-01,quartz,40,100,55\n"
                "2033-02-02,quartz,50,100,70\n"
                "2033-02-01,willow,20,200,20\n"
                "2033-02-03,willow,80,200,20\n",
                encoding="utf-8",
            )
            json_path.write_text(json.dumps([
                {"id": "zeta", "host": "quartz", "type": "utilization_pct", "threshold_pct": 60, "hysteresis_pct": 5},
                {"id": "reserve", "host": "quartz", "type": "utilization_pct", "threshold_pct": 50, "hysteresis_pct": 5},
                {"id": "alpha", "host": "quartz", "type": "daily_growth_gb", "min_delta_gb": 10, "streak_days": 1},
                {"id": "cross", "host": "quartz", "type": "inode_divergence", "min_gap_pct": 20},
                {"id": "other", "host": "willow", "type": "utilization_pct", "threshold_pct": 90, "hysteresis_pct": 2},
                {"id": "gap-check", "host": "willow", "type": "daily_growth_gb", "min_delta_gb": 10, "streak_days": 1},
            ]), encoding="utf-8")
            result = subprocess.run([sys.executable, str(ROOT / "alerts.py"), str(csv_path), str(json_path)], capture_output=True, text=True, cwd=ROOT, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            lines = result.stdout.splitlines()
            self.assertEqual(lines, [
                "2033-02-02  alpha    quartz  daily_growth_gb >= 10GB (1d)",
                "2033-02-02  cross    quartz  inode_divergence >= 20%",
                "2033-02-02  reserve  quartz  utilization_pct >= 50%",
                "2033-02-03  zeta     quartz  utilization_pct >= 60%",
            ])
            self.assertEqual(len(lines), len(set(lines)))


if __name__ == "__main__":
    unittest.main()

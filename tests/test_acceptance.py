"""Purpose: Cover the revised exact arithmetic, tolerant CLI, and scale contract."""

import json
import random
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import date, timedelta
from fractions import Fraction
from pathlib import Path

from monitor.engine import evaluate
from monitor.models import Alert, AlertRule, DiskSnapshot
from monitor.parser import load_snapshots
from monitor.rules import format_number


ROOT = Path(__file__).resolve().parents[1]


def snap(day: int, host: str, used: str, total: str = "100", inode: str = "50") -> DiskSnapshot:
    return DiskSnapshot(date(2040, 1, day), host, Fraction(used), Fraction(total), Fraction(inode))


def make_rule(identifier: str, host: str, kind: str, **params: object) -> AlertRule:
    exact = {key: Fraction(str(value)) if isinstance(value, float) else value for key, value in params.items()}
    return AlertRule(identifier, host, kind, exact)


def reference_rule(rule: AlertRule, history: list[DiskSnapshot]) -> list[Alert]:
    """Small direct implementation kept in tests as an independent oracle."""
    p = rule.parameters
    result: list[Alert] = []
    if rule.type == "utilization_pct":
        active = False
        for item in history:
            utilization = item.used_gb * 100 / item.total_gb
            if active:
                if utilization < p["threshold_pct"] - p["hysteresis_pct"]:
                    active = False
            elif utilization >= p["threshold_pct"]:
                result.append(Alert(item.date, rule.id, rule.host, f"utilization_pct >= {format_number(p['threshold_pct'])}%"))
                active = True
    elif rule.type == "daily_growth_gb":
        streak = 0
        for before, after in zip(history, history[1:]):
            if after.date - before.date == timedelta(days=1) and after.used_gb - before.used_gb >= p["min_delta_gb"]:
                streak += 1
                if streak == p["streak_days"]:
                    result.append(Alert(after.date, rule.id, rule.host, f"daily_growth_gb >= {format_number(p['min_delta_gb'])}GB ({p['streak_days']}d)"))
            else:
                streak = 0
    elif rule.type == "days_to_full":
        active = False
        for index, item in enumerate(history):
            window = history[max(0, index - p["lookback_days"]):index + 1]
            transitions = [
                (right.used_gb - left.used_gb) / (right.date - left.date).days
                for left, right in zip(window, window[1:])
            ]
            condition = False
            if len(transitions) == p["lookback_days"]:
                average = sum(transitions, Fraction(0)) / len(transitions)
                condition = average > 0 and item.total_gb - item.used_gb <= p["max_days_left"] * average
            if condition and not active:
                result.append(Alert(item.date, rule.id, rule.host, f"days_to_full <= {format_number(p['max_days_left'])}d ({p['lookback_days']}d)"))
            active = condition
    elif rule.type == "inode_divergence":
        previous = None
        for item in history:
            gap = item.inode_pct - item.used_gb * 100 / item.total_gb
            if previous is not None and item.date - previous[0] == timedelta(days=1) and previous[1] < p["min_gap_pct"] <= gap:
                result.append(Alert(item.date, rule.id, rule.host, f"inode_divergence >= {format_number(p['min_gap_pct'])}%"))
            previous = (item.date, gap)
    return result


def reference_engine(rows: list[DiskSnapshot], rules: list[AlertRule]) -> list[Alert]:
    by_host: dict[str, list[DiskSnapshot]] = {}
    for item in rows:
        by_host.setdefault(item.host, []).append(item)
    result = []
    for rule in rules:
        result.extend(reference_rule(rule, sorted(by_host.get(rule.host, []), key=lambda item: item.date)))
    return sorted(result, key=lambda item: (item.date, item.rule_id))


class ExactRuleTests(unittest.TestCase):
    # Exact rational comparisons must trigger even when binary floating point rounds below a boundary.
    def test_fractional_utilization_and_inode_boundaries(self) -> None:
        history = [snap(1, "a", "29", "100"), snap(2, "a", "58", "200"), snap(3, "b", "57", "100")]
        alerts = evaluate(history, [
            make_rule("u29", "a", "utilization_pct", threshold_pct=29, hysteresis_pct=0),
            make_rule("u57", "b", "utilization_pct", threshold_pct=57, hysteresis_pct=0),
        ])
        self.assertEqual([(item.host, item.date.day) for item in alerts], [("a", 1), ("b", 3)])
        inode_history = [snap(1, "c", "1", "3", "100/3"), snap(2, "c", "1", "3", "101/3")]
        self.assertEqual([item.date.day for item in evaluate(inode_history, [make_rule("i", "c", "inode_divergence", min_gap_pct=Fraction(1, 3))])], [2])

    # The reset comparison is strict, so equality at threshold minus hysteresis stays active.
    def test_hysteresis_equality_and_rearm(self) -> None:
        history = [snap(1, "a", "90"), snap(2, "a", "80"), snap(3, "a", "79"), snap(4, "a", "90")]
        alerts = evaluate(history, [make_rule("u", "a", "utilization_pct", threshold_pct=90, hysteresis_pct=10)])
        self.assertEqual([item.date.day for item in alerts], [1, 4])

    # Over-capacity hosts are valid input, and negative remaining capacity satisfies a nonnegative prediction limit.
    def test_days_to_full_over_capacity(self) -> None:
        history = [snap(1, "full", "100"), snap(2, "full", "110")]
        alerts = evaluate(history, [make_rule("full", "full", "days_to_full", lookback_days=1, max_days_left=0)])
        self.assertEqual([item.date.day for item in alerts], [2])

    # IDs consisting of digits are numeric-sorted before lexical IDs on the same date.
    def test_numeric_then_text_rule_id_order(self) -> None:
        history = [snap(1, "a", "100")]
        rules = [make_rule("10", "a", "utilization_pct", threshold_pct=1, hysteresis_pct=0), make_rule("x", "a", "utilization_pct", threshold_pct=1, hysteresis_pct=0), make_rule("2", "a", "utilization_pct", threshold_pct=1, hysteresis_pct=0)]
        self.assertEqual([item.rule_id for item in evaluate(history, rules)], ["2", "10", "x"])

    # A deterministic seed makes hundreds of varied exact timelines reproducible.
    def test_randomized_differential_against_reference(self) -> None:
        generator = random.Random(73421)
        for case in range(250):
            rows: list[DiskSnapshot] = []
            for host in ("oak", "reed"):
                day = 1
                for _ in range(generator.randint(4, 12)):
                    day += generator.choice((1, 1, 2, 3))
                    rows.append(DiskSnapshot(
                        date(2041, 1, 1) + timedelta(days=day), host,
                        Fraction(generator.randint(0, 150), generator.choice((1, 1, 2))),
                        Fraction(generator.choice((100, 150, 200))),
                        Fraction(generator.randint(0, 100)),
                    ))
            rules = [
                make_rule(f"{case}u", "oak", "utilization_pct", threshold_pct=generator.randint(0, 100), hysteresis_pct=0),
                make_rule(f"{case}g", "oak", "daily_growth_gb", min_delta_gb=generator.randint(0, 15), streak_days=generator.randint(1, 3)),
                make_rule(f"{case}d", "oak", "days_to_full", lookback_days=generator.randint(1, 3), max_days_left=generator.randint(0, 8)),
                make_rule(f"{case}i", "oak", "inode_divergence", min_gap_pct=generator.randint(0, 50)),
                make_rule(f"{case}v", "reed", "utilization_pct", threshold_pct=generator.randint(0, 100), hysteresis_pct=0),
            ]
            generator.shuffle(rows)
            with self.subTest(case=case):
                self.assertEqual(evaluate(rows, rules), reference_engine(rows, rules))


class CliAcceptanceTests(unittest.TestCase):
    # The original assessment sample is a full-output contract, including spacing and prediction lookback.
    def test_four_rule_acceptance_output_exactly(self) -> None:
        csv_text = """date,host,used_gb,total_gb,inode_pct
2026-09-03,db-prod-01,865,1000,66.5
2026-09-01,db-prod-01,740,1000,62.0
2026-09-01,app-node-02,310,500,78.5
2026-09-02,db-prod-01,790,1000,64.0
2026-09-02,app-node-02,315,500,80.0
2026-09-03,app-node-02,320,500,82.0
2026-09-04,db-prod-01,860,1000,67.0
2026-09-04,app-node-02,365,500,85.0
2026-09-05,db-prod-01,850,1000,67.5
2026-09-05,app-node-02,410,500,90.0
2026-09-06,db-prod-01,890,1000,68.0
2026-09-06,app-node-02,415,500,95.0
2026-09-07,db-prod-01,900,1000,68.5
2026-09-07,app-node-02,420,500,99.0
2026-09-08,db-prod-01,910,1000,69.0
2026-09-08,app-node-02,300,500,90.0
"""
        rules = [
            {"id": "1", "host": "db-prod-01", "type": "utilization_pct", "threshold_pct": 85, "hysteresis_pct": 3},
            {"id": "2", "host": "app-node-02", "type": "daily_growth_gb", "min_delta_gb": 40, "streak_days": 2},
            {"id": "3", "host": "db-prod-01", "type": "days_to_full", "lookback_days": 4, "max_days_left": 5},
            {"id": "4", "host": "app-node-02", "type": "inode_divergence", "min_gap_pct": 25},
        ]
        with tempfile.TemporaryDirectory() as directory:
            csv_path, json_path = Path(directory) / "input.csv", Path(directory) / "rules.json"
            csv_path.write_text(csv_text, encoding="utf-8")
            json_path.write_text(json.dumps(rules), encoding="utf-8")
            result = subprocess.run([sys.executable, str(ROOT / "alerts.py"), str(csv_path), str(json_path)], capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, (
            "2026-09-03  1  db-prod-01   utilization_pct >= 85%\n"
            "2026-09-05  2  app-node-02  daily_growth_gb >= 40GB (2d)\n"
            "2026-09-06  3  db-prod-01   days_to_full <= 5d (4d)\n"
            "2026-09-08  4  app-node-02  inode_divergence >= 25%\n"
        ))

    # Messy but recoverable rows should warn and allow valid rows to produce alerts.
    def test_tolerant_csv_and_strict_mode(self) -> None:
        content = "\ufeff INODE_PCT ,HOST, date , extra,USED_GB,TOTAL_GB\r\n\r\n 85% , h ,2042-01-01T00:00:00Z,x,9,10\r\nbad,h,2042-01-02,x,NaN,10\r\n"
        rules = [{"id": "u", "host": "h", "type": "utilization_pct", "threshold_pct": 90, "hysteresis_pct": 2}]
        with tempfile.TemporaryDirectory() as directory:
            csv_path, json_path = Path(directory) / "input.csv", Path(directory) / "rules.json"
            csv_path.write_text(content, encoding="utf-8", newline="")
            json_path.write_text(json.dumps(rules), encoding="utf-8")
            args = [sys.executable, str(ROOT / "alerts.py"), str(csv_path), str(json_path)]
            tolerant = subprocess.run(args, capture_output=True, text=True, cwd=ROOT)
            strict = subprocess.run(args + ["--strict"], capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(tolerant.returncode, 0)
        self.assertIn("warning: CSV row", tolerant.stderr)
        self.assertEqual(tolerant.stdout, "2042-01-01  u  h  utilization_pct >= 90%\n")
        self.assertEqual(strict.returncode, 2)
        self.assertIn("error: CSV row", strict.stderr)
        self.assertNotIn("Traceback", strict.stderr)

    # Validation rejects only the malformed row, retaining a valid over-capacity reading.
    def test_invalid_measurement_rows_warn_and_skip(self) -> None:
        content = (
            "date,host,used_gb,total_gb,inode_pct\n"
            "2042-03-01,good,11,10,100\n"
            "2042-03-01,,1,10,10\n"
            "2042-03-01,negative,-1,10,10\n"
            "2042-03-01,zero,1,0,10\n"
            "2042-03-01,inodes,1,10,101\n"
            "bad-date,dates,1,10,10\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rows.csv"
            path.write_text(content, encoding="utf-8")
            warnings: list[str] = []
            result = load_snapshots(path, warnings=warnings)
        self.assertEqual([(item.host, item.used_gb) for item in result], [("good", Fraction(11))])
        self.assertEqual(len(warnings), 5)

    # Duplicate measurements use the final valid row, while an unknown-host rule does not block valid rules.
    def test_duplicate_last_wins_unknown_host_skips_and_header_only_succeeds(self) -> None:
        rules = [
            {"id": "miss", "host": "missing", "type": "inode_divergence", "min_gap_pct": 5},
            {"id": "ok", "host": "h", "type": "utilization_pct", "threshold_pct": 80, "hysteresis_pct": 0},
        ]
        with tempfile.TemporaryDirectory() as directory:
            csv_path, json_path = Path(directory) / "input.csv", Path(directory) / "rules.json"
            csv_path.write_text("date,host,used_gb,total_gb,inode_pct\n2042-02-01,h,10,100,10\n2042-02-01,h,90,100,10\n", encoding="utf-8")
            json_path.write_text(json.dumps(rules), encoding="utf-8")
            result = subprocess.run([sys.executable, str(ROOT / "alerts.py"), str(csv_path), str(json_path)], capture_output=True, text=True, cwd=ROOT)
            self.assertEqual(result.returncode, 0)
            self.assertIn("duplicate", result.stderr)
            self.assertIn("no valid CSV data", result.stderr)
            self.assertEqual(result.stdout, "2042-02-01  ok  h  utilization_pct >= 80%\n")
            csv_path.write_text("date,host,used_gb,total_gb,inode_pct\n", encoding="utf-8")
            json_path.write_text("[]", encoding="utf-8")
            empty = subprocess.run([sys.executable, str(ROOT / "alerts.py"), str(csv_path), str(json_path)], capture_output=True, text=True, cwd=ROOT)
            self.assertEqual((empty.returncode, empty.stdout), (0, ""))

    # Every fatal CLI path must return status 2 without exposing a traceback.
    def test_bad_usage_missing_file_and_invalid_json_are_clean_errors(self) -> None:
        bad_usage = subprocess.run([sys.executable, str(ROOT / "alerts.py")], capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(bad_usage.returncode, 2)
        self.assertNotIn("Traceback", bad_usage.stderr)
        with tempfile.TemporaryDirectory() as directory:
            csv_path, json_path = Path(directory) / "input.csv", Path(directory) / "rules.json"
            missing = subprocess.run([sys.executable, str(ROOT / "alerts.py"), str(csv_path), str(json_path)], capture_output=True, text=True, cwd=ROOT)
            self.assertEqual(missing.returncode, 2)
            self.assertNotIn("Traceback", missing.stderr)
            csv_path.write_text("date,host,used_gb,total_gb,inode_pct\n2042-01-01,h,1,10,1\n", encoding="utf-8")
            json_path.write_text("{bad", encoding="utf-8")
            invalid_json = subprocess.run([sys.executable, str(ROOT / "alerts.py"), str(csv_path), str(json_path)], capture_output=True, text=True, cwd=ROOT)
            self.assertEqual(invalid_json.returncode, 2)
            self.assertIn("Invalid JSON", invalid_json.stderr)
            self.assertNotIn("Traceback", invalid_json.stderr)

    # Strict mode promotes duplicate and unknown-host warnings before printing any alerts.
    def test_strict_duplicate_and_unknown_host_failures(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            csv_path, json_path = Path(directory) / "input.csv", Path(directory) / "rules.json"
            csv_path.write_text("date,host,used_gb,total_gb,inode_pct\n2042-02-01,h,10,100,10\n2042-02-01,h,90,100,10\n", encoding="utf-8")
            json_path.write_text(json.dumps([{"id": "ok", "host": "h", "type": "utilization_pct", "threshold_pct": 80, "hysteresis_pct": 0}]), encoding="utf-8")
            duplicate = subprocess.run([sys.executable, str(ROOT / "alerts.py"), str(csv_path), str(json_path), "--strict"], capture_output=True, text=True, cwd=ROOT)
            self.assertEqual(duplicate.returncode, 2)
            self.assertEqual(duplicate.stdout, "")
            csv_path.write_text("date,host,used_gb,total_gb,inode_pct\n2042-02-01,h,90,100,10\n", encoding="utf-8")
            json_path.write_text(json.dumps([{"id": "missing", "host": "other", "type": "inode_divergence", "min_gap_pct": 2}]), encoding="utf-8")
            unknown = subprocess.run([sys.executable, str(ROOT / "alerts.py"), str(csv_path), str(json_path), "--strict"], capture_output=True, text=True, cwd=ROOT)
            self.assertEqual(unknown.returncode, 2)
            self.assertIn("no valid CSV data", unknown.stderr)

    # Input order must not alter results because the engine sorts each host timeline.
    def test_shuffled_observations_are_deterministic(self) -> None:
        rows = [snap(1, "stable", "50"), snap(2, "stable", "90"), snap(3, "stable", "95"), snap(4, "stable", "70")]
        rules = [make_rule("10", "stable", "utilization_pct", threshold_pct=80, hysteresis_pct=5), make_rule("growth", "stable", "daily_growth_gb", min_delta_gb=20, streak_days=1)]
        expected = evaluate(rows, rules)
        random.Random(10).shuffle(rows)
        self.assertEqual(evaluate(rows, rules), expected)

    # The sliding transition window should parse a large input without quadratic behavior.
    def test_two_hundred_thousand_row_scale(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "large.csv"
            start = date(1800, 1, 1)
            with path.open("w", encoding="utf-8", newline="") as handle:
                handle.write("date,host,used_gb,total_gb,inode_pct\n")
                for index in range(200_000):
                    handle.write(f"{start + timedelta(days=index)},scale-host,1,100,1\n")
            begin = time.perf_counter()
            snapshots = load_snapshots(path)
            alerts = evaluate(snapshots, [make_rule("scale", "scale-host", "utilization_pct", threshold_pct=100, hysteresis_pct=0)])
            self.assertEqual(len(snapshots), 200_000)
            self.assertEqual(alerts, [])
            self.assertLess(time.perf_counter() - begin, 10)


if __name__ == "__main__":
    unittest.main()

"""Purpose: Parse tolerant CSV measurements and strictly validated JSON rules."""

import csv
import json
from datetime import date, datetime
from fractions import Fraction
from pathlib import Path
from typing import Any

from .models import AlertRule, DiskSnapshot
from .validator import validate_rules, snapshot_problem


REQUIRED_COLUMNS = {"date", "host", "used_gb", "total_gb", "inode_pct"}


def _parse_date(value: str) -> date:
    """Accept an ISO date or ISO datetime, discarding any time component."""
    try:
        return date.fromisoformat(value)
    except ValueError:
        normalized = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
        return datetime.fromisoformat(normalized).date()


def _fraction(value: str) -> Fraction:
    """Avoid Fraction's general decimal parser for the common integer case."""
    if not any(character in value for character in ".eE/"):
        return Fraction(int(value))
    return Fraction(value)


def _row_error(message: str, row_number: int, strict: bool, warnings: list[str]) -> None:
    formatted = f"CSV row {row_number}: {message}"
    if strict:
        raise ValueError(formatted)
    warnings.append(formatted + ", skipped")


def load_snapshots(
    path: str | Path, strict: bool = False, warnings: list[str] | None = None
) -> list[DiskSnapshot]:
    """Read CSV rows, skipping invalid records unless strict mode is enabled."""
    warnings = warnings if warnings is not None else []
    snapshots: dict[tuple[date, str], DiskSnapshot] = {}
    try:
        with Path(path).open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle, strict=True)
            header = next(reader, None)
            if header is None:
                raise ValueError("CSV has no header row")
            normalized = [cell.strip().casefold() for cell in header]
            if len(normalized) != len(set(normalized)):
                raise ValueError("CSV header contains duplicate column names")
            missing = REQUIRED_COLUMNS - set(normalized)
            if missing:
                raise ValueError(f"CSV missing required columns: {', '.join(sorted(missing))}")
            date_index = normalized.index("date")
            host_index = normalized.index("host")
            used_index = normalized.index("used_gb")
            total_index = normalized.index("total_gb")
            inode_index = normalized.index("inode_pct")
            for fields in reader:
                row_number = reader.line_num
                if not fields or all(not value.strip() for value in fields):
                    continue
                if len(fields) != len(header):
                    _row_error(f"expected {len(header)} fields, found {len(fields)}", row_number, strict, warnings)
                    continue
                fields = [field.strip() for field in fields]
                date_text = fields[date_index]
                host = fields[host_index]
                used_text = fields[used_index]
                total_text = fields[total_index]
                inode_text = fields[inode_index]
                try:
                    if inode_text.endswith("%"):
                        inode_text = inode_text[:-1].strip()
                    snapshot = DiskSnapshot(
                        date=_parse_date(date_text),
                        host=host,
                        used_gb=_fraction(used_text),
                        total_gb=_fraction(total_text),
                        inode_pct=_fraction(inode_text),
                        source_row=row_number,
                    )
                except (ValueError, ZeroDivisionError) as exc:
                    _row_error(f"invalid date or numeric value ({exc})", row_number, strict, warnings)
                    continue
                problem = snapshot_problem(snapshot)
                if problem:
                    _row_error(problem, row_number, strict, warnings)
                    continue
                key = (snapshot.date, snapshot.host)
                if key in snapshots:
                    message = f"duplicate host/date observation for {snapshot.host!r} on {snapshot.date}; keeping last occurrence"
                    if strict:
                        raise ValueError(f"CSV row {row_number}: {message}")
                    warnings.append(f"CSV row {row_number}: {message}")
                snapshots[key] = snapshot
    except OSError as exc:
        raise ValueError(f"Cannot read CSV file {path}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise ValueError(f"CSV file {path} is not valid UTF-8: {exc}") from exc
    except csv.Error as exc:
        raise ValueError(f"Malformed CSV in {path}: {exc}") from exc
    return list(snapshots.values())


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """JSON object hook that rejects repeated keys rather than losing data."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON object key {key!r}")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError(f"Non-standard JSON constant {value!r} is not allowed")


def load_rules(path: str | Path) -> list[AlertRule]:
    """Read exact JSON numbers as Fractions and validate the rule list."""
    try:
        with Path(path).open("r", encoding="utf-8") as handle:
            raw_rules = json.load(handle, parse_float=Fraction, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {path} at line {exc.lineno}, column {exc.colno}: {exc.msg}") from exc
    except OSError as exc:
        raise ValueError(f"Cannot read rules file {path}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise ValueError(f"Rules file {path} is not valid UTF-8: {exc}") from exc
    if not isinstance(raw_rules, list):
        raise ValueError("Rules JSON must contain a top-level list")
    rules: list[AlertRule] = []
    for index, item in enumerate(raw_rules, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"Rule entry {index} must be an object")
        for name in ("id", "host", "type"):
            if name in item and not isinstance(item[name], str):
                raise ValueError(f"Rule entry {index}: {name} must be a string")
        parameters = {key: value for key, value in item.items() if key not in {"id", "host", "type"}}
        rules.append(AlertRule(item.get("id", "").strip(), item.get("host", "").strip(), item.get("type", "").strip(), parameters))
    validate_rules(rules)
    return rules

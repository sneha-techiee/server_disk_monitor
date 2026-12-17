"""Purpose: Validate exact measurements and rule configuration values."""

from fractions import Fraction

from .models import AlertRule, DiskSnapshot


PARAMETERS: dict[str, dict[str, str]] = {
    "utilization_pct": {"threshold_pct": "number", "hysteresis_pct": "number"},
    "daily_growth_gb": {"min_delta_gb": "number", "streak_days": "integer"},
    "days_to_full": {"lookback_days": "integer", "max_days_left": "number"},
    "inode_divergence": {"min_gap_pct": "number"},
}


def snapshot_problem(snapshot: DiskSnapshot) -> str | None:
    """Return the first row-level measurement problem, if one exists."""
    if not snapshot.host.strip():
        return "host must not be empty"
    if snapshot.used_gb < 0:
        return "used_gb cannot be negative"
    if snapshot.total_gb <= 0:
        return "total_gb must be greater than zero"
    if not 0 <= snapshot.inode_pct <= 100:
        return "inode_pct must be between 0 and 100"
    return None


def validate_snapshots(snapshots: list[DiskSnapshot]) -> None:
    """Raise when a caller supplies duplicate or physically invalid records."""
    seen: set[tuple[object, str]] = set()
    for index, snapshot in enumerate(snapshots, start=2):
        row = snapshot.source_row or index
        prefix = f"CSV row {row} ({snapshot.host!r}, {snapshot.date})"
        if (snapshot.date, snapshot.host) in seen:
            raise ValueError(f"{prefix}: duplicate host/date observation")
        seen.add((snapshot.date, snapshot.host))
        problem = snapshot_problem(snapshot)
        if problem:
            raise ValueError(f"{prefix}: {problem}")


def validate_rules(rules: list[AlertRule]) -> None:
    """Check rule identity, fields, exact JSON types, and sensible ranges."""
    ids: set[str] = set()
    for rule in rules:
        prefix = f"Rule {rule.id!r}"
        if not rule.id.strip():
            raise ValueError("Rule ID must not be empty")
        if rule.id in ids:
            raise ValueError(f"{prefix}: duplicate rule ID")
        ids.add(rule.id)
        if not rule.host.strip():
            raise ValueError(f"{prefix}: host must not be empty")
        if rule.type not in PARAMETERS:
            raise ValueError(f"{prefix}: unknown rule type {rule.type!r}")
        expected = PARAMETERS[rule.type]
        missing = set(expected) - set(rule.parameters)
        extra = set(rule.parameters) - set(expected)
        if missing:
            raise ValueError(f"{prefix}: missing parameter(s): {', '.join(sorted(missing))}")
        if extra:
            raise ValueError(f"{prefix}: unexpected parameter(s): {', '.join(sorted(extra))}")
        for name, kind in expected.items():
            value = rule.parameters[name]
            valid = type(value) is int if kind == "integer" else type(value) is int or isinstance(value, Fraction)
            if not valid:
                expected_type = "JSON integer" if kind == "integer" else "finite JSON number"
                raise ValueError(f"{prefix}: {name} must be a {expected_type}")
        p = rule.parameters
        if rule.type == "utilization_pct" and not 0 <= p["hysteresis_pct"] <= p["threshold_pct"] <= 100:
            raise ValueError(f"{prefix}: require 0 <= hysteresis_pct <= threshold_pct <= 100")
        if rule.type == "daily_growth_gb" and (p["min_delta_gb"] < 0 or p["streak_days"] < 1):
            raise ValueError(f"{prefix}: min_delta_gb must be nonnegative and streak_days at least 1")
        if rule.type == "days_to_full" and (p["lookback_days"] < 1 or p["max_days_left"] < 0):
            raise ValueError(f"{prefix}: lookback_days must be at least 1 and max_days_left nonnegative")
        if rule.type == "inode_divergence" and not 0 <= p["min_gap_pct"] <= 100:
            raise ValueError(f"{prefix}: min_gap_pct must be between 0 and 100")

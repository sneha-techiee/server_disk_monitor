"""Purpose: Evaluate exact, stateful alert rules on one sorted host history."""

from collections import deque
from datetime import timedelta
from fractions import Fraction

from .models import Alert, AlertRule, DiskSnapshot


def format_number(value: Fraction | int) -> str:
    """Render finite decimal inputs compactly (85, 2.5), without float use."""
    value = Fraction(value)
    denominator = value.denominator
    twos = fives = 0
    while denominator % 2 == 0:
        denominator //= 2
        twos += 1
    while denominator % 5 == 0:
        denominator //= 5
        fives += 1
    if denominator == 1:
        places = max(twos, fives)
        scaled = value * (10 ** places)
        digits = str(abs(scaled.numerator)).rjust(places + 1, "0")
        if places:
            result = digits[:-places] + "." + digits[-places:]
            result = result.rstrip("0").rstrip(".")
        else:
            result = digits
        return ("-" if value < 0 else "") + result
    return f"{value.numerator}/{value.denominator}"


def evaluate_rule(rule: AlertRule, snapshots: list[DiskSnapshot]) -> list[Alert]:
    """Return alerts for one rule; rolling prediction evaluation is O(n)."""
    p = rule.parameters
    alerts: list[Alert] = []
    if rule.type == "utilization_pct":
        active = False
        threshold = p["threshold_pct"]
        reset = threshold - p["hysteresis_pct"]
        for snapshot in snapshots:
            # Cross multiplication avoids rounding in used / total * 100.
            scaled_used = snapshot.used_gb * 100
            if active:
                if scaled_used < reset * snapshot.total_gb:
                    active = False
            elif scaled_used >= threshold * snapshot.total_gb:
                alerts.append(Alert(snapshot.date, rule.id, rule.host, f"utilization_pct >= {format_number(threshold)}%"))
                active = True
    elif rule.type == "daily_growth_gb":
        streak = 0
        previous = None
        minimum = p["min_delta_gb"]
        for current in snapshots:
            if previous is not None and current.date - previous.date == timedelta(days=1):
                if current.used_gb - previous.used_gb >= minimum:
                    streak += 1
                    if streak == p["streak_days"]:
                        message = f"daily_growth_gb >= {format_number(minimum)}GB ({p['streak_days']}d)"
                        alerts.append(Alert(current.date, rule.id, rule.host, message))
                else:
                    streak = 0
            else:
                streak = 0
            previous = current
    elif rule.type == "days_to_full":
        lookback = p["lookback_days"]
        rates: deque[Fraction] = deque()
        rate_sum = Fraction(0)
        previous = None
        active = False
        for current in snapshots:
            if previous is not None:
                days = (current.date - previous.date).days
                rate = (current.used_gb - previous.used_gb) / days
                rates.append(rate)
                rate_sum += rate
                if len(rates) > lookback:
                    rate_sum -= rates.popleft()
            condition = False
            if len(rates) == lookback:
                average_growth = rate_sum / lookback
                if average_growth > 0:
                    remaining = current.total_gb - current.used_gb
                    condition = remaining <= p["max_days_left"] * average_growth
            if condition and not active:
                message = f"days_to_full <= {format_number(p['max_days_left'])}d ({lookback}d)"
                alerts.append(Alert(current.date, rule.id, rule.host, message))
            active = condition
            previous = current
    elif rule.type == "inode_divergence":
        previous_gap_scaled = None
        previous_date = None
        threshold = p["min_gap_pct"]
        for current in snapshots:
            # Keep the gap scaled by total_gb to compare without division.
            gap_scaled = current.inode_pct * current.total_gb - current.used_gb * 100
            threshold_scaled = threshold * current.total_gb
            previous_was_below = (
                previous_gap_scaled is not None
                and previous_date is not None
                and previous_date + timedelta(days=1) == current.date
                and previous_gap_scaled < threshold * previous_total
            )
            if previous_was_below and gap_scaled >= threshold_scaled:
                alerts.append(Alert(current.date, rule.id, rule.host, f"inode_divergence >= {format_number(threshold)}%"))
            previous_gap_scaled, previous_date, previous_total = gap_scaled, current.date, current.total_gb
    else:
        raise ValueError(f"Rule {rule.id!r}: unsupported rule type {rule.type!r}")
    return alerts

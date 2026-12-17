"""Purpose: Group host timelines, run independent rules, and order their alerts."""

from collections import defaultdict

from .models import Alert, AlertRule, DiskSnapshot
from .rules import evaluate_rule


def rule_id_key(identifier: str) -> tuple[int, int | str, str]:
    """Place digit-only IDs first numerically, then other IDs lexically."""
    if identifier.isdecimal():
        return (0, int(identifier), identifier)
    return (1, identifier, identifier)


def evaluate(
    snapshots: list[DiskSnapshot], rules: list[AlertRule], warnings: list[str] | None = None
) -> list[Alert]:
    """Evaluate each rule against sorted observations for only its host."""
    warnings = warnings if warnings is not None else []
    by_host: dict[str, list[DiskSnapshot]] = defaultdict(list)
    for snapshot in snapshots:
        by_host[snapshot.host].append(snapshot)
    for history in by_host.values():
        history.sort(key=lambda item: item.date)
    alerts: list[Alert] = []
    for rule in rules:
        history = by_host.get(rule.host)
        if not history:
            warnings.append(f"Rule {rule.id!r}: host {rule.host!r} has no valid CSV data, skipped")
            continue
        alerts.extend(evaluate_rule(rule, history))
    return sorted(alerts, key=lambda alert: (alert.date, rule_id_key(alert.rule_id)))

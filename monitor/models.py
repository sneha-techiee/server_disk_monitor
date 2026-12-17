"""Purpose: Hold exact measurements, configured rules, and generated alerts."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from types import MappingProxyType
from typing import Any


@dataclass(frozen=True)
class DiskSnapshot:
    """Measurements for one host on one date, parsed without precision loss."""

    date: date
    host: str
    used_gb: Fraction
    total_gb: Fraction
    inode_pct: Fraction
    source_row: int | None = None


@dataclass(frozen=True)
class AlertRule:
    """One rule definition; its parameter mapping is copied and read-only."""

    id: str
    host: str
    type: str
    parameters: Mapping[str, Any]

    def __post_init__(self) -> None:
        object.__setattr__(self, "parameters", MappingProxyType(dict(self.parameters)))


@dataclass(frozen=True)
class Alert:
    """An alert emitted for a rule on a specific date and host."""

    date: date
    rule_id: str
    host: str
    message: str

"""Purpose: Run the disk alert CLI and format its deterministic output."""

import argparse
import errno
import os
import sys

from monitor.engine import evaluate
from monitor.parser import load_rules, load_snapshots


def _quiet_stdout_after_pipe_close() -> None:
    """Redirect the shared stdout descriptor before Python shutdown flushes it."""
    try:
        null_fd = os.open(os.devnull, os.O_WRONLY)
        os.dup2(null_fd, sys.stdout.fileno())
        os.close(null_fd)
        sys.stdout.flush()
    except OSError:
        pass
    sys.stdout = open(os.devnull, "w")


def main(argv: list[str] | None = None) -> int:
    """Return 0 for success and 2 for usage, input, or unexpected failures."""
    parser = argparse.ArgumentParser(description="Evaluate CSV disk measurements against JSON alert rules.")
    parser.add_argument("csv_file", help="CSV measurements file")
    parser.add_argument("rules_file", help="JSON rule configuration")
    parser.add_argument("--strict", action="store_true", help="treat row and unknown-host warnings as fatal errors")
    try:
        args = parser.parse_args(argv)
        warnings: list[str] = []
        rules = load_rules(args.rules_file)
        snapshots = load_snapshots(args.csv_file, strict=args.strict, warnings=warnings)
        alerts = evaluate(snapshots, rules, warnings)
        if args.strict and warnings:
            raise ValueError(warnings[0])
        for warning in warnings:
            print(f"warning: {warning}", file=sys.stderr)
        host_width = max((len(alert.host) for alert in alerts), default=0)
        id_width = max((len(alert.rule_id) for alert in alerts), default=0)
        try:
            for alert in alerts:
                print(f"{alert.date.isoformat()}  {alert.rule_id.ljust(id_width)}  {alert.host.ljust(host_width)}  {alert.message}")
            sys.stdout.flush()
        except OSError as exc:
            if exc.errno not in (errno.EPIPE, errno.EINVAL):
                raise
            _quiet_stdout_after_pipe_close()
        return 0
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"error: unexpected failure: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

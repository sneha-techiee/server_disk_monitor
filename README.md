# Server Disk Capacity Monitor

A Python command-line application that analyses historical disk usage measurements across multiple servers and generates alerts based on configurable JSON rules.

The project focuses on reliable input handling, accurate rule evaluation, modular design and efficient processing of server monitoring data.

## How to Run

**Requirements:** Python 3.10 or later. No external dependencies required.

Clone the repository and navigate to the project directory:

```bash
git clone YOUR_GITHUB_REPOSITORY_URL
cd server-disk-monitor
```

Run the application:

```bash
python alerts.py examples/disk_usage.csv examples/rules.json
```

View available options:

```bash
python alerts.py --help
```

Enable strict mode to treat supported data-quality warnings as errors:

```bash
python alerts.py --strict examples/disk_usage.csv examples/rules.json
```

## Input Format

The application accepts two files:

- **CSV:** Daily server measurements containing `date`, `host`, `used_gb`, `total_gb` and `inode_pct`.
- **JSON:** Configurable alert rules, thresholds and evaluation parameters.

Server names, measurement dates and rule thresholds are provided through input files rather than hardcoded into the application.

## Supported Alert Rules

1. **Utilization Percentage:** Detects disk usage reaching a configured threshold. Hysteresis prevents repeated alerts until utilization drops sufficiently below the threshold.
2. **Daily Growth:** Detects sustained increases in disk usage over a specified number of consecutive calendar-day transitions.
3. **Days to Full:** Estimates remaining days before capacity is reached using average daily growth over a configurable lookback period.
4. **Inode Divergence:** Detects when inode utilization crosses a configured divergence threshold relative to disk utilization.

## Implementation and Design

The application follows a modular structure, separating command-line execution, data models, parsing, validation, rule evaluation and orchestration.

Key implementation decisions include:

- Exact rational arithmetic using Python's `Fraction` to avoid floating-point comparison errors.
- Chronological processing of independent server histories.
- Sliding-window evaluation for efficient days-to-full calculations.
- Deterministic alert ordering by date and rule ID.
- Separation of fatal input errors from recoverable row-level warnings.

## Behaviour and Edge Cases

The implementation handles reordered and case-insensitive CSV headers, whitespace, UTF-8 BOM, blank lines, optional percentage signs, duplicate observations, malformed measurement rows and missing calendar days. Duplicate host/date observations retain the last occurrence with a warning. Unknown rule hosts are reported and skipped. Strict mode converts supported data-quality warnings into errors.

## Testing

The project includes automated tests for alert behaviour, threshold boundaries, malformed inputs, duplicate records, calendar gaps, deterministic output, randomized differential testing and performance.

The test suite contains 34 tests. A separate CLI benchmark processed a generated dataset of 1,000,000 rows successfully in approximately 26 seconds on the development machine.

Run the tests:

```bash
python -m unittest discover -s tests -v
```

## AI-Assisted Development

AI tools were used as development assistants for requirement analysis, architecture exploration, implementation guidance, debugging, test design and code review.

Representative prompts from the development process included:

- **Planning:** "Analyse the requirements and identify the functional behaviour, constraints and edge cases before suggesting an implementation."
- **Architecture:** "Design a modular Python CLI application. Explain the responsibility of each module and how data should flow through the system."
- **Implementation:** "Guide the implementation component by component, explaining the Python concepts, data structures and design decisions involved."
- **Rule logic:** "Examine the alert conditions, including hysteresis, consecutive-day growth, rolling windows and calendar gaps. Identify boundary cases."
- **Testing:** "Develop tests for invalid inputs, duplicate observations, threshold boundaries, multiple hosts and unfamiliar datasets."
- **Optimisation:** "Review time complexity and identify performance bottlenecks without unnecessarily complicating the implementation."

The suggestions were reviewed and tested during development, with particular attention to understanding the implementation and validating its behaviour.

**AI limitations and corrections:**  During development, some initial implementation suggestions relied on floating-point arithmetic for threshold comparisons. This could produce precision-related issues at exact boundaries. I reviewed this approach and used Python's Fraction for exact rational arithmetic instead. I also strengthened the tests to cover boundary conditions and verified the behaviour through the CLI
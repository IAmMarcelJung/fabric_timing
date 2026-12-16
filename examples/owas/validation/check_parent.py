"""Replay two fabric releases on the same archived parent netlist and SPEF.

This standalone diagnostic compares measured pin transitions, capacitance
checks and worst slacks. It does not rerun routing or clock tree synthesis.
"""

import argparse
import csv
import json
import sys
from collections.abc import Iterable
from pathlib import Path

# Direct script entry must expose the same package root as python -m.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from examples.owas.validation.owas_paths import OwasPaths
from examples.owas.validation.parent_replay import ParentReplay
from examples.owas.validation.parent_reports import (
    Check,
    ParentSpec,
    Row,
    electrical,
    timing,
    validate,
)


def write_csv(
    folder: Path, name: str, columns: str, rows: Iterable[Iterable[str | float | int | None]]
) -> None:
    """Write a deterministic CSV below the replay report directory.

    Parameters
    ----------
    folder : Path
        Output directory for the replay summary.
    name : str
        Output file name.
    columns : str
        Column labels in order, separated by whitespace.
    rows : Iterable of iterables
        Field values in header order. Missing values produce empty fields.
    """
    with (folder / name).open("w", newline="") as fp:
        writer = csv.writer(fp, lineterminator="\n")
        writer.writerow(columns.split())
        writer.writerows(rows)


def _violation_slack(item: tuple[str, Check]) -> float:
    """Rank the capacitance violations in the parent report.

    Parameters
    ----------
    item : tuple of str and Check
        Name and native violation for one pin.

    Returns
    -------
    float
        Capacitance slack in pF. The smallest value identifies the worst pin.
    """
    return item[1].slack


def summarize(replay: ParentReplay) -> None:
    """Validate the archived runs and write path, violation and provenance reports.

    Parameters
    ----------
    replay : ParentReplay
        Completed baseline and candidate jobs in the report directory.
    """
    summary: list[str] = []
    peaks: list[str] = []
    breaches: list[str] = []
    paths: list[list[str]] = []
    pins: list[Row] = []
    for rev, root, view in replay.cases:
        corner = view.split("_")[0]
        pair = root / corner / "eFPGA_interface"
        work = replay.scratch / f"{rev}_{corner}"
        log = (work / "sta.log").read_text()
        warnings = validate(work, log, pair)
        slacks = timing(work, log)
        for key, vals in slacks.items():
            paths.append([rev, corner, *key, *vals])
        groups, violators = electrical(work, pair)
        samples = [sample for group in groups.values() for sample in group]
        reported = {s.pin: s.cap for s in samples if s.cap is not None}
        if reported:
            pin, top = min(reported.items(), key=_violation_slack)
            slow = sum(s.slow for s in samples if s.cap is not None)
            breaches.append(
                f"| {rev.upper()} | {corner} | {slow} of {len(reported)} | "
                f"{pin} | {top.limit * 1000:.3f} | {top.measured * 1000:.3f} | {-top.slack * 1000:.3f} |"
            )
        pins.extend([rev, corner, *row] for row in violators)
        overslew = sum(s.slow for s in samples)
        overloaded = sum(s.raw for s in samples)
        worst = [
            float(slacks[scope, mode][0])
            for scope, mode in [("overall", "max"), ("overall", "min"), ("debug", "min")]
        ]
        summary.append(
            f"| {rev.upper()} | {corner} | "
            + " | ".join(f"{n:.6f}" for n in worst)
            + f" | {overslew} | {len(reported)} | {overloaded} | {warnings} |"
        )
        fields: list[str] = []
        for group_name in ParentSpec.groups:
            values = groups[group_name]
            fields.append(f"{sum(v.slow for v in values)} / {max(v.peak for v in values):.6f}")
        peaks.append(f"| {rev.upper()} | {corner} | " + " | ".join(fields) + " |")
    replay.report.mkdir(parents=True, exist_ok=True)
    write_csv(
        replay.report,
        "timing.csv",
        "revision corner scope mode slack_ns startpoint endpoint",
        paths,
    )
    write_csv(
        replay.report,
        "violations.csv",
        "revision corner group pin slew_ns sta_slew_violation connected_pf limit_pf raw_excess_ff "
        "sta_cap_violation sta_limit_pf sta_load_pf sta_cap_slack_pf",
        pins,
    )
    (replay.report / "sha256.json").write_text(
        json.dumps(replay.sources(), indent=2, sort_keys=True) + "\n"
    )
    readme = f"""# Archived subsystem replay

Diagnostic only. This historical parent has **840 unannotated drivers** including 248 NPU data
outputs and all eight clocks forwarded from the fabric. Zero drivers are partially annotated.
The archived netlist and nominal SPEF are held fixed. No routing, sizing or CTS was repeated.
Positive slack here cannot establish signoff or predict closure on a new layout.

## Worst clk_i slack in ns and electrical counts at the eFPGA instance

| Pair | Corner | Setup | Hold | DEBUG_OUT3 hold | Slew | STA cap | Raw cap | Warnings |
|---|---|---:|---:|---:|---:|---:|---:|---:|
{chr(10).join(summary)}

Slew and STA cap count distinct macro pins in OpenSTA's native violation reports.
Raw cap compares the larger min/max connected net capacitance to the output's Liberty limit.
The raw comparison includes sub-1 fF excesses. OpenSTA 3.1 tests driver load and treats
capacitance slack within 1 fF of zero as zero (`CheckCapacitances.cc`, `Fuzzy.cc`).
See [violations.csv](violations.csv) for every affected pin, including the small excesses.

## Corners with native fabric max-cap violations

| Pair | Corner | Also over 0.8 ns | Worst pin | Limit (fF) | Load (fF) | Excess (fF) |
|---|---|---:|---|---:|---:|---:|
{chr(10).join(breaches)}

## Slew violations / peak transition in ns

| Pair | Corner | UserCLK (1) | Data in (345) | Data out (622) | Forwarded (8) | FrameData (576) | FrameStrobe (220) |
|---|---|---:|---:|---:|---:|---:|---:|
{chr(10).join(peaks)}

The limit is 0.8 ns. Peaks include both transitions and both min/max analyses.
[timing.csv](timing.csv) lists worst paths for the entire clk_i group, paths to data inputs,
paths through data outputs and paths to Tile_X2Y17_DEBUG_OUT3. All 630 output rise/fall
minimum assignments were checked against the selected SDC within 0.000002 ns.

## Replay assumptions

Run `python3 examples/owas/validation/check_parent.py --archive ARCHIVE --r2 R2 --release RELEASE`
from the repository root with OpenSTA 3.1. [sha256.json](sha256.json) records the inputs.
Full logs and checks are under `runs/`. Only the fabric SDC inclusion changes in the
archived review_dev parent SDC. The propagated clk_i uses 20 ns period, 0.1 ns uncertainty,
0.25 ns specified clock transition, fanout limit 16, no global cap override and 0% derating.
Local I/O assumptions include sg13cmos5l_buf_4/X drivers, 6 fF external loads, 4 ns delays
and 3.5 ns reset minimum. The serial-config false paths and the 88 static PMP hold exclusions
remain. Warning 1551 counts invalid endpoints ignored in the parent's broad PMP wildcard.
"""
    (replay.report / "README.md").write_text(readme)
    print(readme)


def main() -> None:
    """Replay the chosen release and the archived baseline and summarize both."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--archive",
        required=True,
        type=Path,
        help="Directory holding the subsystem and review_dev snapshots",
    )
    parser.add_argument(
        "--r2", required=True, type=Path, help="Extracted revision 2 model directory"
    )
    parser.add_argument("--release", type=Path, default=OwasPaths.output / "owas")
    parser.add_argument("--work", type=Path, default=OwasPaths.output / "parent")
    parser.add_argument("--sta", help="OpenSTA executable (default: STA, then sta on PATH)")
    args = parser.parse_args()
    replay = ParentReplay(args.archive, args.r2, args.release, args.work, args.sta)
    replay.execute()
    summarize(replay)


if __name__ == "__main__":
    main()

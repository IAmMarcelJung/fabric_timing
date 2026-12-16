"""Replay two fabric releases on the same archived parent netlist and SPEF.

This standalone diagnostic compares measured pin transitions, capacitance
checks and worst slacks. It does not rerun routing or clock tree synthesis.
"""

import argparse
import csv
import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TypeAlias

# Direct script entry must expose the same package root as python -m.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from examples.owas.validation.owas_paths import OwasPaths
from examples.owas.validation.parent_reports import (
    Check,
    ParentSpec,
    Row,
    electrical,
    timing,
    validate,
)

Case: TypeAlias = tuple[str, Path, str]


def prepare() -> None:
    """Replace only the embedded fabric SDC include in a scratch copy.

    Raises
    ------
    ValueError
        If the archived constraints lack a unique fabric include. Editing a
        second include could silently change the parent timing assumptions.
    """
    OwasPaths.scratch.mkdir(parents=True, exist_ok=True)
    sdc = OwasPaths.constraints.read_text()
    old = "source [file join [file dirname [info script]] eFPGA_interface eFPGA_interface.sdc]"
    if sdc.count(old) != 1:
        raise ValueError(f"Unexpected fabric SDC inclusion in {OwasPaths.constraints}")
    (OwasPaths.scratch / "parent.sdc").write_text(sdc.replace(old, "source $::env(PAIR).sdc"))


def run(case: Case) -> None:
    """Analyze one release and PVT in an isolated OpenSTA process.

    Parameters
    ----------
    case : Case
        Revision label, release directory and process, voltage and temperature view.
    """
    rev, directory, view = case
    corner = view.split("_")[0]
    pair = directory / corner / "eFPGA_interface"
    work = OwasPaths.scratch / f"{rev}_{corner}"
    work.mkdir(exist_ok=True)
    env = dict(
        os.environ,
        VIEW=view,
        P16_ARCHIVE=str(OwasPaths.archive),
        PAIR=str(pair),
        STD_LIB=str(OwasPaths.standard / f"sg13cmos5l_stdcell_{view}.lib"),
    )
    log = work / "sta.log"
    print("Starting", work.name, flush=True)
    with log.open("w") as stream:
        result = subprocess.run(
            [
                OwasPaths.root / "sta",
                "-no_init",
                "-no_splash",
                "-exit",
                OwasPaths.validation / "parent_paths.tcl",
            ],
            cwd=work,
            env=env,
            stdout=stream,
            stderr=subprocess.STDOUT,
            check=False,
        )
    text = log.read_text()
    if result.returncode or "PARENT_DONE" not in text or "Error:" in text:
        raise RuntimeError(f"OpenSTA failed in {work}: {text[-400:]}")
    print("Complete", work.name, flush=True)


def cases(r3: Path) -> list[Case]:
    """Pair the archived baseline and candidate for each library corner.

    Parameters
    ----------
    r3 : Path
        Candidate release root containing slow, typical and fast views.

    Returns
    -------
    list[Case]
        Revision, release directory and PVT view in report order, with
        the archived baseline first at each corner.
    """
    return [
        (v, release, view)
        for view in ParentSpec.views
        for v, release in (("r2", OwasPaths.previous), ("r3", r3))
    ]


def replay(r3: Path) -> None:
    """Run all six cases with at most two concurrent OpenSTA processes.

    Parameters
    ----------
    r3 : Path
        Candidate release root used alongside the archived baseline.
    """
    sources(r3)  # Fail before any long runs if an archived input or corner is missing.
    prepare()
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(run, cases(r3)))


def write_csv(name: str, columns: str, rows: Iterable[Iterable[str | float | int | None]]) -> None:
    """Write a deterministic CSV below the replay report directory.

    Parameters
    ----------
    name : str
        Output file name.
    columns : str
        Column labels in order, separated by whitespace.
    rows : Iterable of iterables
        Field values in header order. Missing values produce empty fields.
    """
    with (OwasPaths.report / name).open("w", newline="") as fp:
        writer = csv.writer(fp, lineterminator="\n")
        writer.writerow(columns.split())
        writer.writerows(rows)


def sha(path: Path) -> str:
    """Hash a replay input without loading the complete file into memory.

    Parameters
    ----------
    path : Path
        Input file, including large netlists and compressed parasitics.

    Returns
    -------
    str
        Hexadecimal SHA-256 digest of the original file bytes.
    """
    with path.open("rb") as fp:
        return hashlib.file_digest(fp, "sha256").hexdigest()


def sources(r3: Path) -> dict[str, str]:
    """Record the exact inputs used for both revisions of the parent replay.

    Parameters
    ----------
    r3 : Path
        Candidate release root, which may be a temporary staging directory.

    Returns
    -------
    dict[str, str]
        SHA-256 hashes keyed by workspace-relative file names. Model paths
        use the revision label so relocating the candidate leaves keys stable.
    """
    parent = OwasPaths.archive / "subsystem/MACROS/efpga_subsystem_top/views"
    files = [
        OwasPaths.validation / "check_parent.py",
        OwasPaths.validation / "owas_paths.py",
        OwasPaths.validation / "parent_reports.py",
        OwasPaths.validation / "parent_paths.tcl",
        OwasPaths.constraints,
        OwasPaths.root / "sta",
        parent / "nl/efpga_subsystem_top.nl.v",
        parent / "spef/nom/efpga_subsystem_top.nom.spef.gz",
    ]
    for view in ParentSpec.views:
        files.append(OwasPaths.standard / f"sg13cmos5l_stdcell_{view}.lib")
        for sub in ("act_bank_container", "psum_requant_container"):
            files.append(
                OwasPaths.archive
                / f"review_dev/MACROS/{sub}/views/lib/nom_{view}/{sub}__nom_{view}.lib"
            )
    hashes = {str(p.relative_to(OwasPaths.root)): sha(p) for p in files}
    for rev, root, view in cases(r3):
        for suffix in ("lib", "sdc"):
            name = f"{view.split('_')[0]}/eFPGA_interface.{suffix}"
            hashes[f"{rev}/{name}"] = sha(root / name)
    return hashes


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


def summarize(r3: Path) -> None:
    """Validate the archived runs and write path, violation and provenance reports.

    Parameters
    ----------
    r3 : Path
        Candidate release containing the three Liberty and SDC pairs used by Tcl.
    """
    summary: list[str] = []
    peaks: list[str] = []
    breaches: list[str] = []
    paths: list[list[str]] = []
    pins: list[Row] = []
    for rev, root, view in cases(r3):
        corner = view.split("_")[0]
        pair = root / corner / "eFPGA_interface"
        work = OwasPaths.scratch / f"{rev}_{corner}"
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
    OwasPaths.report.mkdir(parents=True, exist_ok=True)
    write_csv("timing.csv", "revision corner scope mode slack_ns startpoint endpoint", paths)
    write_csv(
        "violations.csv",
        "revision corner group pin slew_ns sta_slew_violation connected_pf limit_pf raw_excess_ff "
        "sta_cap_violation sta_limit_pf sta_load_pf sta_cap_slack_pf",
        pins,
    )
    (OwasPaths.report / "sha256.json").write_text(
        json.dumps(sources(r3), indent=2, sort_keys=True) + "\n"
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

Run `python3 fabric_timing/examples/owas/validation/check_parent.py` from project17 with the local project16 archives,
R2 folder, R3 in `output/revision3`, repository OpenSTA 3.1 and CMOS5L PDK present.
Use `--release PATH` for another R3 staging directory. [sha256.json](sha256.json) records inputs.
Full logs and checks are under `.work/parent`. Only the fabric SDC inclusion changes in the
archived review_dev parent SDC. The propagated clk_i uses 20 ns period, 0.1 ns uncertainty,
0.25 ns specified clock transition, fanout limit 16, no global cap override and 0% derating.
Local I/O assumptions include sg13cmos5l_buf_4/X drivers, 6 fF external loads, 4 ns delays
and 3.5 ns reset minimum. The serial-config false paths and the 88 static PMP hold exclusions
remain. Warning 1551 counts invalid endpoints ignored in the parent's broad PMP wildcard.
"""
    (OwasPaths.report / "README.md").write_text(readme)
    print(readme)


def main() -> None:
    """Replay the chosen release and the archived baseline and summarize both."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, default=OwasPaths.output / "revision3")
    release = parser.parse_args().release.resolve()
    replay(release)
    summarize(release)


if __name__ == "__main__":
    main()

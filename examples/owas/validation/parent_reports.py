"""Read and validate per-corner OpenSTA reports from the archived OWAS parent.

The baseline and candidate must use the same parent exceptions and SPEF
coverage. Keep the native electrical checks separate from the direct pin-load
comparison so small capacitance excesses remain visible.
"""

import csv
import re
from collections import defaultdict
from pathlib import Path
from typing import ClassVar, NamedTuple, TypeAlias

Paths: TypeAlias = dict[tuple[str, str], tuple[str, str, str]]
Row: TypeAlias = list[str | float | int | None]


class ParentSpec:
    """Instance prefix, CMOS5L views and column order in the parent replay."""

    instance: ClassVar[str] = "fabric_inst.eFPGA_inst/"
    views: ClassVar[tuple[str, ...]] = ("slow_1p08V_125C", "typ_1p20V_25C", "fast_1p32V_m40C")
    groups: ClassVar[tuple[str, ...]] = (
        "UserCLK",
        "data input",
        "data output",
        "forwarded",
        "FrameData",
        "FrameStrobe",
    )


class Check(NamedTuple):
    """Native electrical violation, in ns for slew or pF for capacitance.

    Attributes
    ----------
    limit, measured : float
        Permitted and reported values in the same units.
    slack : float
        OpenSTA slack, used to identify the worst violation per corner.
    """

    limit: float
    measured: float
    slack: float


class Sample(NamedTuple):
    """One external pin at one cell corner.

    Attributes
    ----------
    peak : float
        Largest transition across both edge polarities and timing modes in ns.
    pin : str
        Macro port without the parent instance prefix.
    slow : bool
        Whether OpenSTA flagged a slew violation.
    cap : Check or None
        Native capacitance violation, when one was reported.
    raw : bool
        Whether the connected load exceeded the Liberty limit before rounding.
    """

    peak: float
    pin: str
    slow: bool
    cap: Check | None
    raw: bool


def validate(work: Path, log: str, pair: Path) -> int:
    """Check coverage, exceptions and per-edge early assignments against the SDC.

    Parameters
    ----------
    work : Path
        Directory containing the annotation report and early-delay readback.
    log : str
        Complete OpenSTA output for this case.
    pair : Path
        Extensionless model path identifying the SDC to check.

    Returns
    -------
    int
        Number of expected invalid endpoint warnings from the PMP wildcard.

    Raises
    ------
    ValueError
        A different warning, annotation pattern or minimum delay was observed.
    """
    if "PMP static regs excluded from hold into the eFPGA: 88 (expect 88)" not in log:
        raise ValueError(f"Unexpected exception set in {work}")
    warnings = [line for line in log.splitlines() if line.startswith("Warning")]
    if any(
        not (s.startswith("Warning 1551:") and s.endswith("is not a valid endpoint."))
        for s in warnings
    ):
        raise ValueError(f"Unexpected warning in {work}")
    # These gaps are expected on the archived parent. A change could make
    # a release comparison reflect different RC coverage instead of timing.
    annotation = (work / "annotation.rpt").read_text()
    missing = {
        s.strip().removeprefix(ParentSpec.instance)
        for s in annotation.splitlines()
        if s.strip().startswith(ParentSpec.instance)
    }
    if not (
        annotation.startswith("Found 840 unannotated drivers.")
        and "Found 0 partially unannotated drivers." in annotation
        and len(missing) == 256
        and sum("_NPU_" in p for p in missing) == 248
        and sum(p.endswith("_FAB_USER_CLK") for p in missing) == 8
    ):
        raise ValueError(f"Different parasitic coverage in {work}")
    rows = re.findall(r"\b(Tile_\w+)\s+([0-9.]+)\s+([0-9.]+)", pair.with_suffix(".sdc").read_text())
    claimed = {pin: (float(a), float(b)) for pin, a, b in rows}
    arcs = (work / "minima.tsv").read_text().splitlines()
    measured = {pin: (float(a), float(b)) for pin, a, b in map(str.split, arcs)}
    if claimed.keys() != measured.keys() or len(claimed) != 630 or len(arcs) != 630:
        raise ValueError(f"Incomplete early annotation in {work}")
    error = max(abs(x - y) for pin in claimed for x, y in zip(claimed[pin], measured[pin]))
    if error > 2e-6:
        raise ValueError(f"Early assignment mismatch in {work}: {error} ns")
    return len(warnings)


def timing(work: Path, log: str) -> Paths:
    """Cross-check the worst paths in the summary log and full timing reports.

    Parameters
    ----------
    work : Path
        Directory with min and max path reports for each scope.
    log : str
        OpenSTA output containing the WORST markers emitted by parent_paths.tcl.

    Returns
    -------
    Paths
        Slack in ns, startpoint and endpoint by scope and mode. Retaining
        the report text preserves the displayed precision in the CSV.

    Raises
    ------
    ValueError
        If a scope is missing or a slack differs by more than 0.000002 ns.
    """
    slacks: Paths = {}
    for scope, mode, short, start, end in re.findall(
        r"^WORST (\w+) (min|max) (\S+) (\S+) (\S+)$", log, re.M
    ):
        report = (work / f"{scope}_{mode}.rpt").read_text()
        slack = re.search(r"^\s*([-+.0-9]+)\s+slack \(", report, re.M)
        if not slack or abs(float(slack[1]) - float(short)) > 2e-6:
            raise ValueError(f"Inconsistent slack in {work} {scope} {mode}")
        slacks[scope, mode] = (slack[1], start, end)
    if len(slacks) != 8:
        raise ValueError(f"Expected eight clock-group reports in {work}")
    return slacks


def violations(path: Path) -> dict[str, Check]:
    """Collect the native electrical violations on the fabric instance.

    Parameters
    ----------
    path : Path
        OpenSTA slew or capacitance violation report.

    Returns
    -------
    dict[str, Check]
        Macro pin names mapped to their limit, observed value and slack.
    """
    hits: dict[str, Check] = {}
    for line in path.read_text().splitlines():
        if line.startswith(ParentSpec.instance) and "(VIOLATED)" in line:
            pin, limit, observed, slack, _ = line.split()
            hits[pin.removeprefix(ParentSpec.instance)] = Check(
                float(limit), float(observed), float(slack)
            )
    return hits


def group(pin: str, direction: str) -> str:
    """Classify a macro pin for the electrical summary.

    Parameters
    ----------
    pin : str
        Macro pin name with any bus bit index.
    direction : str
        Input or output direction reported by OpenSTA.

    Returns
    -------
    str
        Data direction, forwarded clock category or name of a configuration
        bus or source clock.
    """
    if pin.endswith("_FAB_USER_CLK"):
        return "forwarded"
    return "data " + direction if pin.startswith("Tile_") else pin.split("[")[0]


def electrical(work: Path, pair: Path) -> tuple[dict[str, list[Sample]], list[Row]]:
    """Compare native violations with pin transitions and connected loads.

    Parameters
    ----------
    work : Path
        Directory containing pins.tsv and both native violation reports.
    pair : Path
        Extensionless model path identifying the Liberty output load limits.

    Returns
    -------
    groups : dict[str, list[Sample]]
        Every measured pin grouped by signal role.
    rows : list[Row]
        CSV fields for each slew violation or raw load excess. The latter
        preserves small excesses even when OpenSTA treats the slack as zero.
    """
    lib = pair.with_suffix(".lib").read_text()
    limits = {
        pin: float(m[1])
        for pin, entry in re.findall(r'pin \("(Tile_\w+)"\) \{([^{}]*)', lib)
        if (m := re.search(r"max_capacitance\s*:\s*([\d.]+)", entry))
    }
    cap = violations(work / "cap.rpt")
    slew = violations(work / "slew.rpt")
    groups: defaultdict[str, list[Sample]] = defaultdict(list)
    rows: list[Row] = []
    with (work / "pins.tsv").open() as fp:
        reader = csv.reader(fp, delimiter="\t")
        next(reader)
        for pin, direction, *transitions, load in reader:
            name = group(pin, direction)
            peak = max(map(float, transitions))
            limit = limits[pin] if direction == "output" else None
            excess_pf = float(load) - limit if limit is not None and load != "-" else 0.0
            # Keep even sub-fF excesses. The native report rounds near-zero
            # slack, so these two inventories intentionally need not coincide.
            raw = excess_pf > 0
            if (peak > 0.8) != (pin in slew) or (pin in cap and not raw):
                raise ValueError(f"Inconsistent electrical reports in {work}: {pin}")
            groups[name].append(Sample(peak, pin, pin in slew, cap.get(pin), raw))
            if raw or pin in slew:
                excess = f"{excess_pf * 1e3:.6f}" if raw else ""
                row: Row = [name, pin, f"{peak:.6f}", int(pin in slew), load, limit, excess]
                row.extend([int(pin in cap), *cap.get(pin, ("", "", ""))])
                rows.append(row)
    if len(limits) != 630 or sum(map(len, groups.values())) != 1772:
        raise ValueError(f"Incomplete pin inventory in {work}")
    return groups, rows

"""Read the published timing report independently of in-memory provider objects."""

import gzip
import json
from pathlib import Path
from typing import TypedDict

from fabric_timing.domain.interface import ClockTree, Matrix


class ArcRecord(TypedDict):
    """Timing tables by polarity and measurement in a published model."""

    minimum: dict[str, float]
    tables: dict[str, dict[str, Matrix]]


class PinRecord(TypedDict):
    """Fields used to check pin loads, related clocks and pulse widths."""

    capacitance: float | None
    arcs: dict[str, ArcRecord]
    tree: ClockTree | None
    pulse: list[list[float]] | None


class Report(TypedDict):
    """Subset of a corner report required by these structural flow tests."""

    pins: dict[str, PinRecord]
    details: dict[str, object]


def record(path: Path, name: str) -> Report:
    """Load one compressed model from a generated release.

    Parameters
    ----------
    path : Path
        Release root containing the reports directory.
    name : str
        Requested process corner.

    Returns
    -------
    Report
        The emitted model including bus bit names and provider diagnostics.
    """
    with gzip.open(path / "reports" / name / "model.json.gz") as fp:
        report: Report = json.load(fp)
    return report

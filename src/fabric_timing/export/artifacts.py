"""Persist the evidence needed to reproduce and verify a release.

The per-corner model retains the full measurement grid. The manifest covers
all published files, including the readback report, after validation.
"""

import csv
import gzip
import hashlib
import json
from dataclasses import asdict
from pathlib import Path

from fabric_timing.configuration.settings import Project
from fabric_timing.domain.interface import Model


def digest(path: Path) -> str:
    """Hash a file without loading the complete input into memory.

    Parameters
    ----------
    path : Path
        File to fingerprint.

    Returns
    -------
    str
        Lowercase hexadecimal SHA-256 digest.
    """
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def save_measurement(model: Model, reports: Path, limit_ns: float) -> None:
    """Export the validated measurements and derived output load limits.

    Parameters
    ----------
    model : Model
        Validated view with per-pin limits.
    reports : Path
        Existing report directory for this corner.
    limit_ns : float
        Transition threshold in ns used to derive the load limits.
    """
    with gzip.open(reports / "model.json.gz", "wt") as stream:
        json.dump(asdict(model), stream, allow_nan=False)
    with (reports / "limits.csv").open("w", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(("pin", "max_capacitance_pf", "max_transition_ns"))
        for name, pin in model.pins.items():
            if pin.limit is not None:
                writer.writerow((name, pin.limit, limit_ns))


def save_manifest(project: Project, root: Path, records: dict[str, dict[str, object]]) -> None:
    """Record the verified files and the inputs that produced them.

    Parameters
    ----------
    project : Project
        Common settings and OpenSTA executable.
    root : Path
        Staging directory containing all generated files.
    records : dict
        Per-corner library hashes and measurement summaries.
    """
    manifest = dict(
        top=project.fabric.top,
        grid=asdict(project.grid),
        max_transition_ns=project.max_transition_ns,
        period_ns=project.period_ns,
        views=records,
        sta_sha256=digest(project.sta),
        files={
            str(path.relative_to(root)): digest(path)
            for path in sorted(root.rglob("*"))
            if path.is_file()
        },
    )
    if project.fabric.case_analysis:
        manifest["case_analysis"] = dict(project.fabric.case_analysis)
        manifest["mode"] = project.mode
    (root / "manifest.json").write_text(json.dumps(manifest, indent=2, allow_nan=False) + "\n")

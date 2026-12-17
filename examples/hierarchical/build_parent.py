"""Generate a two-clock child, integrate its timing pair and verify the parent."""

import argparse
from dataclasses import replace
from pathlib import Path

from fabric_timing import Characterizer, Fabric, Macro, Project


def build(output: Path, *, jobs: int = 4) -> Path:
    """Characterize two hierarchy levels across the three bundled PVT corners.

    Parameters
    ----------
    output : Path
        New or empty directory for child and parent releases.
    jobs : int, optional
        Maximum concurrent OpenSTA processes per grid sweep.

    Returns
    -------
    Path
        Verified parent release with per-corner comparisons.
    """
    folder = Path(__file__).resolve().parent
    child = Project.load(folder.parent / "rows" / "rows_project.json")
    release = Characterizer(child, jobs=jobs).generate(output / "child")
    corners = []
    for corner in child.corners:
        prefix = release / corner.name / "row_array_interface"
        macro = Macro(prefix.with_suffix(".lib"), prefix.with_suffix(".sdc"))
        corners.append(replace(corner, macros={"tile": macro}, margin_ns=0.0))

    fabric = Fabric("row_system", ("north", "south"), netlist=folder / "parent.v")
    parent = replace(child, fabric=fabric, corners=tuple(corners))
    return Characterizer(parent, jobs=jobs).generate(output / "parent")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-o", "--output", required=True, type=Path)
    parser.add_argument("-j", "--jobs", type=int, default=4)
    args = parser.parse_args()
    print(build(args.output, jobs=args.jobs))

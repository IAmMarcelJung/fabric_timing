"""Compare OWAS Revision 2 timing with a newly measured release.

The older files cover a smaller clock slew range. Compare only coincident
grid points and report changes to the load limits separately.
"""

import argparse
import csv
import gzip
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

# Direct script entry must expose the same package root as python -m.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from examples.owas.validation.owas_paths import OwasPaths


def read_r2(folder: Path) -> tuple[dict[str, str], dict[tuple[str, str], float]]:
    """Extract the original pin blocks and early delays from a Revision 2 view.

    Parameters
    ----------
    folder : Path
        Directory containing the paired Liberty and SDC files.

    Returns
    -------
    pins : dict of str to str
        Liberty declaration body for each modeled pin.
    minima : dict
        Early delay in ns by output name and edge.

    Raises
    ------
    ValueError
        If the inventory differs from the reference fabric.
    """
    lib = (folder / "eFPGA_interface.lib").read_text()
    parts = re.split(r'(?m)^        pin \("([^"]+)"\) \{', lib)
    pins = dict(zip(parts[1::2], parts[2::2], strict=True))
    text = (folder / "eFPGA_interface.sdc").read_text()
    mins = {
        (pin, e): float(v)
        for pin, r, f in re.findall(r"(?m)^ +(\w+) ([\d.]+) ([\d.]+)$", text)
        for e, v in [("rise", r), ("fall", f)]
    }
    if len(mins) != 1260 or len(pins) != 976:
        raise ValueError(f"Unexpected R2 pin inventory {len(mins)}, {len(pins)}")
    return pins, mins


def compare(r2: Path, new: Path, corner: str) -> dict[str, str | int | float]:
    """Compare one view at all shared data, clock and load samples.

    Parameters
    ----------
    r2 : Path
        Root of the reference release.
    new : Path
        Generated release including its serialized model.
    corner : str
        View name shared by both directories.

    Returns
    -------
    dict
        CSV fields for differences, output load limits and peak pulse checks.

    Raises
    ------
    ValueError
        If the grid, pin inventory or shared timing values disagree.
    """
    old, minimum = read_r2(r2 / corner)
    with gzip.open(new / "reports" / corner / "model.json.gz") as fp:
        model = json.load(fp)
    grid = model["grid"]
    reference = [0.0, 0.02, 0.1, 0.25, 0.5, 0.8]
    if (
        grid["clock"][:6] != reference
        or grid["data"] != reference
        or grid["loads"] != [0.0, 0.005, 0.02, 0.05, 0.1, 0.2]
    ):
        raise ValueError("This test compares the shared 6×6 knots")
    deltas: dict[str, list[float]] = defaultdict(list)
    limits: list[tuple[float, float]] = []
    for pin, body in old.items():
        measured = model["pins"][pin]
        if pin == "UserCLK":
            continue
        arc = measured["arcs"]["UserCLK"]
        values = re.findall(r"\w+ \(interface_(?:check|delay)\) \{\s*values \((.*?)\);", body, re.S)
        # Revision 2 orders constraints by check and outputs by polarity.
        if measured["direction"] == "input":
            tags = [(e, m) for m in ["setup", "hold"] for e in ["rise", "fall"]]
        else:
            tags = [(e, m) for e in ["rise", "fall"] for m in ["late", "slew"]]
            match = re.search(r"max_capacitance : ([\d.]+);", body)
            if match is None:
                raise ValueError(f"Missing Revision 2 load limit for {pin}")
            limits.append((float(match[1]), measured["limit"]))
            for edge, delay in arc["minimum"].items():
                deltas["early"].append(delay - minimum[pin, edge])
        for (edge, metric), table in zip(tags, values, strict=True):
            previous = list(map(float, re.findall(r"-?\d+\.\d+", table)))
            current = [value for row in arc["tables"][edge][metric][:6] for value in row[:6]]
            deltas[metric].extend(x - y for x, y in zip(current, previous, strict=True))
    spikes = {m: max(map(abs, d)) for m, d in deltas.items()}
    if max(spikes.values()) > 1e-6 or len(limits) != 630:
        raise ValueError(f"Unexpected change at old knots {corner}, {spikes}")
    return dict(
        corner=corner,
        shared_values=sum(map(len, deltas.values())),
        max_abs_ns=max(spikes.values()),
        min_assignments=len(deltas["early"]),
        tighter_loads=sum(x > y + 1e-9 for x, y in limits),
        looser_loads=sum(x + 1e-9 < y for x, y in limits),
        smallest_limit_pf=min(y for x, y in limits),
        peak_high_ns=max(model["pins"]["UserCLK"]["pulse"][0]),
        peak_low_ns=max(model["pins"]["UserCLK"]["pulse"][1]),
    )


def main() -> None:
    """Write and print the comparison CSV for all three cell corners."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--r2", type=Path, required=True, help="Extracted revision 2 model directory"
    )
    parser.add_argument("--release", type=Path, default=OwasPaths.output / "owas")
    parser.add_argument("--csv", type=Path, default=OwasPaths.output / "comparison.csv")
    args = parser.parse_args()
    rows = [compare(args.r2, args.release, c) for c in ("slow", "typ", "fast")]
    args.csv.parent.mkdir(parents=True, exist_ok=True)
    with args.csv.open("w", newline="") as fp:
        writer = csv.DictWriter(fp, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    print(args.csv.read_text())


if __name__ == "__main__":
    main()

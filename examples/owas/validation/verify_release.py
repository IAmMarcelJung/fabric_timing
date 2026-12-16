"""Check packaged OWAS timing views in independent OpenSTA wrappers.

Run this script from any directory. It compares linked timing paths with
interpolated characterization records and checks each corner's annotated
minimum delays using a separate control without the interface SDC.
"""

import argparse
import csv
import gzip
import json
import math
import re
import subprocess
import sys
from pathlib import Path
from typing import Protocol

# Direct script entry must expose the same package root as python -m.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from examples.owas.validation.owas_paths import OwasPaths, resolve_sta
from examples.owas.validation.release_reference import Measurement, Point, Sweep, Values, expected


class _Writer(Protocol):
    """Accept comparison rows in the same form as csv.writer."""

    def writerow(self, row: tuple[object, ...], /) -> object:
        """Append one case, pin, edge, metric and timing comparison.

        Parameters
        ----------
        row : tuple
            Values in CSV header order.

        Returns
        -------
        object
            Return value of the underlying CSV writer.
        """
        ...


def require(ok: bool, message: str) -> None:
    """Raise a diagnostic if a readback condition fails.

    Parameters
    ----------
    ok : bool
        Condition that must hold even with Python optimizations enabled.
    message : str
        Description for the resulting ValueError.
    """
    if not ok:
        raise ValueError(message)


def fixture(netlist: Path, work: Path) -> list[str]:
    """Write two Verilog wrappers using the physical design's port inventory.

    Parameters
    ----------
    netlist : Path
        Plain or gzipped OWAS eFPGA top-level Verilog.
    work : Path
        Directory for the bare wrapper and the one with clock sink registers.

    Returns
    -------
    list of str
        Forwarded clocks in sink register order.
    """
    with gzip.open(netlist, "rt") if netlist.suffix == ".gz" else netlist.open() as stream:
        src = stream.read().split("endmodule", 1)[0]
    decl = re.findall(r"^\s*(input|output)\s+(\[\d+:\d+\]\s+)?(\w+);", src, re.MULTILINE)
    names = {p for _, _, p in decl}
    clocks = sorted(p for p in names if p.endswith("_FAB_USER_CLK"))
    require(len(names) == len(decl) == 978 and len(clocks) == 8, "Unexpected top netlist")
    ports = [f"{d} {width}{name}" for d, width, name in decl]
    conns = ",\n".join(f".{p}({p})" for _, _, p in decl)
    for top in ("loaded", "bare"):
        extras, cells = [], []
        if top == "loaded":
            extras.append("input test_d")
            for i, clk in enumerate(clocks):
                extras.append(f"output q{i}")
                cells.append(
                    f"sg13cmos5l_dfrbpq_1 sink{i} (.D(test_d), .CLK({clk}), .RESET_B(1'b1), .Q(q{i}));"
                )
        header = ",\n".join(ports + extras)
        macro = "eFPGA \\slot[0].fabric (\n" + conns + ");"
        text = "\n".join([f"module {top}(\n{header});", macro, *cells, "endmodule", ""])
        (work / f"{top}.v").write_text(text)
    return clocks


def compare(tag: str, reference: Values, observed: Values, writer: _Writer) -> None:
    """Verify coverage and write one CSV record for each comparison.

    Parameters
    ----------
    tag : str
        Case identifier.
    reference, observed : dict
        Expected and linked timing values keyed by pin, edge and metric.
    writer : CSV writer
        Output stream for individual comparisons and absolute errors.
    """
    difference = reference.keys() ^ observed.keys()
    require(not difference, f"{tag} missing/extra {sorted(difference)[:5]}")
    for key, target in reference.items():
        value = observed[key]
        writer.writerow((tag, *key, target, value, abs(target - value)))
        require(
            math.isclose(value, target, abs_tol=Sweep.tolerance), f"{tag} {key} {value} vs {target}"
        )
    error = max(abs(v - observed[k]) for k, v in reference.items())
    print(f"{tag:26} {len(reference):5} values, maximum difference {error:.9f} ns", flush=True)


class Readback:
    """Read three packaged corners and test their views in fresh STA processes.

    Parameters
    ----------
    release : Path
        Root containing the timing views and saved measurement records.
    work : Path
        Directory outside the release for scripts, wrappers and reports.
    sta : str or None, optional
        Explicit OpenSTA executable path or command name.
    """

    def __init__(self, release: Path, work: Path, sta: str | None = None) -> None:
        """Load project inputs and measurement references for the wrappers.

        Parameters
        ----------
        release, work : Path
            Resolved release and output directories.
        sta : str or None, optional
            OpenSTA override for the wrapper jobs.
        """
        require(not work.is_relative_to(release), "Keep readback results outside the release")
        self.root, self.work = release, work
        self.work.mkdir(parents=True, exist_ok=True)
        project = OwasPaths()
        self.sta = resolve_sta(sta)
        self.clocks = " ".join(fixture(project.netlist, self.work))
        self.standard = project.standard
        self.alias = project.alias
        self.model: dict[str, Measurement] = {}
        for corner in Sweep.corners:
            with gzip.open(release / "reports" / corner / "model.json.gz", "rt") as fp:
                self.model[corner] = json.load(fp)

    def invoke(
        self, tag: str, mapping: dict[str, str], top: str, point: Point, commands: str
    ) -> str:
        """Link and run one case with its own Tcl script and log.

        Parameters
        ----------
        tag : str
            Basename of the script and report.
        mapping : dict
            OpenSTA scene names mapped to release corners.
        top : str
            Wrapper module name.
        point : tuple of float
            Clock slew and data slew in ns plus output load in pF.
        commands : str
            Case-specific SDC and observation commands.

        Returns
        -------
        str
            OpenSTA log after successful completion.
        """
        clk, data, cap = point
        multi = len(mapping) > 1
        lines = ["define_corners " + " ".join(mapping)] if multi else []
        for scene, corner in mapping.items():
            opt = "-corner " + scene if multi else ""
            for lib in (self.standard[corner], self.root / corner / "eFPGA_interface.lib"):
                lines.append(f"read_liberty {opt} {{{lib}}}")
        lines.append(f"read_verilog {top}.v")
        lines.append(f'if {{![link_design -no_black_boxes {top}]}} {{error "Link failed"}}')
        lines.append(f"set clk {clk}\nset data {data}\nset cap {cap}\nset clocks {{{self.clocks}}}")
        lines.extend(
            (
                OwasPaths.validation.joinpath("release_probes.tcl").read_text(),
                commands,
                'puts "READBACK_DONE"\nexit',
            )
        )
        tcl = self.work / f"{tag}.tcl"
        tcl.write_text("\n".join(lines) + "\n")
        result = subprocess.run(
            [self.sta, "-no_splash", "-no_init", "-exit", tcl.name],
            cwd=self.work,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )
        log = tcl.with_suffix(".log")
        log.write_text(result.stdout)
        require(
            not result.returncode
            and "READBACK_DONE" in result.stdout
            and not re.search(r"^(Warning|Error|Fatal)\b", result.stdout, re.MULTILINE),
            f"OpenSTA failed, see {log}",
        )
        return result.stdout

    def single(self, corner: str, index: int, writer: _Writer) -> None:
        """Check all interface paths, pulse limits and loaded clock outputs.

        Parameters
        ----------
        corner : str
            Release corner to test.
        index : int
            Observation point. The first point also tests capacitance limits.
        writer : CSV writer
            Destination for numeric comparisons.
        """
        point = Sweep.points[index]
        tag = f"{corner}_{index}"
        sdc = self.root / corner / "eFPGA_interface.sdc"
        script = f"source {{{sdc}}}\nmeasure_loaded\n"
        pins = self.model[corner]["pins"]
        limits = {n: p["limit"] for n, p in pins.items() if p["direction"] == "output"}
        if not index:
            require(None not in limits.values(), f"Missing output load limit in {tag}")
            entries = "\n".join(f"{pin} {limit}" for pin, limit in limits.items())
            script += f"measure_limits {{\n{entries}\n}}\n"
        log = self.invoke(tag, {"default": corner}, "loaded", point, script)
        observed = {}
        for n, e, k, v in re.findall(r"^OBS (\w+) (\w+) (\w+) (\S+)$", log, re.MULTILINE):
            require((n, e, k) not in observed, f"Duplicate {n} {e} {k}")
            observed[n, e, k] = float(v)
        compare(tag, expected(self.model[corner], point), observed, writer)
        if not index:
            _, under, over = log.split("LIMIT ")
            require("(VIOLATED)" not in under, f"Early capacitance violation in {tag}")
            hit = set(re.findall(r"/(Tile_\w+)\s+[\d.]+\s+[\d.]+\s+[-.\d]+\s+\(VIOLATED\)", over))
            require(hit == limits.keys(), f"Missing capacitance checks in {tag}: {len(hit)}")
            print(f"{corner} limits checked at ±1 fF on {len(hit)} pins")

    def mapping(self, mode: str, writer: _Writer) -> None:
        """Check all output annotation flags and values with three corners loaded.

        Parameters
        ----------
        mode : str
            Use nominal aliases, a custom mapping or the unassigned control.
        writer : CSV writer
            Destination for numeric comparisons.
        """
        names = {self.alias[c] if mode == "aliases" else f"run_{c}": c for c in Sweep.corners}
        commands = "measure_annotations"
        if mode != "unassigned":
            pairs = " ".join(f"{n} {v}" for n, v in names.items()) if mode == "custom" else ""
            commands = (
                f"set FABRIC_CORNER_MAP {{{pairs}}}\n"
                f"source {{{self.root / 'apply_corners.tcl'}}}\nmeasure_annotations"
            )
        log = self.invoke(mode, names, "bare", Sweep.points[0], commands)
        values: dict[str, Values] = {scene: {} for scene in names}
        for scene, p, e, mm, assigned, value in re.findall(
            r"^ARC (\w+) (\w+) (\w+) (\w+) (\d) (\S+)$", log, re.MULTILINE
        ):
            require(
                int(assigned) == (mm == "min" and mode != "unassigned"),
                f"Wrong annotation flag on {scene} {p} {e} {mm}",
            )
            key = p, e, "early" if mm == "min" else "late"
            require(key not in values[scene], f"Duplicate {key}")
            values[scene][key] = float(value)
        for scene, corner in names.items():
            ref = expected(self.model[corner], Sweep.points[0])
            outputs = {k: v for k, v in ref.items() if k[2] in ("early", "late")}
            if mode == "unassigned":
                for (p, e, k), early in outputs.items():
                    if k == "early":
                        late = outputs[p, e, "late"]
                        require(late - early > Sweep.tolerance, f"Weak negative control {p} {e}")
                        outputs[p, e, k] = late
            compare(f"{mode}_{corner}", outputs, values[scene], writer)


def main() -> None:
    """Run all release checks and save one combined comparison CSV."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, default=OwasPaths.output / "owas")
    parser.add_argument("--work", type=Path, default=OwasPaths.output / "readback")
    parser.add_argument("--sta", help="OpenSTA executable (default: STA, then sta on PATH)")
    args = parser.parse_args()
    print("Case 1 deliberately tests interpolation above the 0.8 ns UserCLK limit at 0.886 ns.")
    check = Readback(args.release.resolve(), args.work.resolve(), args.sta)
    with (check.work / "comparison.csv").open("w", newline="") as fp:
        writer = csv.writer(fp)
        writer.writerow(["case", "pin", "edge", "metric", "expected_ns", "observed_ns", "error_ns"])
        for c in Sweep.corners:
            for i in range(len(Sweep.points)):
                check.single(c, i, writer)
        for mode in ("aliases", "custom", "unassigned"):
            check.mapping(mode, writer)
    print(f"PASS  {check.work / 'comparison.csv'}")


if __name__ == "__main__":
    main()

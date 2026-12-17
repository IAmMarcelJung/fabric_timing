"""Time paths leaving and re-entering the same generated parent in OpenSTA.

A two-clock shell is linked four ways. Explicit gates and RC give a physical
reference, while a parent containing two child pairs isolates the effect of
collapsing just the parent. Omitting the parent's SDC is a negative control.
The checks consume external path reports, independent of the model tables.
"""

import subprocess
from dataclasses import dataclass
from itertools import product
from pathlib import Path
from typing import TypeAlias

import pytest

from fabric_timing import Characterizer, Corner, Fabric, Grid, Macro, Project
from tests.support.workspace import Workspace


@dataclass(frozen=True)
class _Check:
    """Hold a reported path in traversal order with times in nanoseconds.

    Parameters
    ----------
    launch, capture : str
        Actual startpoint and endpoint clock names from OpenSTA.
    slack : float
        Setup or hold slack.
    path : dict[str, float]
        Absolute arrival at each unique pin on this path.
    """

    launch: str
    capture: str
    slack: float
    path: dict[str, float]

    def required(self, via: str, mode: str) -> float:
        """Recover the capture requirement at the common external gate.

        Parameters
        ----------
        via : str
            Output pin of the last external gate before re-entry.
        mode : str
            Maximum or minimum delay analysis, using opposite slack signs.

        Returns
        -------
        float
            Required arrival in nanoseconds at that gate's output.
        """
        return self.path[via] + (self.slack if mode == "max" else -self.slack)


Scenario: TypeAlias = tuple[float, str, str, str]
Readings: TypeAlias = dict[Scenario, _Check]
Floors: TypeAlias = dict[tuple[str, str], float]


def _generate(work: Path, fixtures: Path) -> tuple[Path, Path]:
    """Characterize the shared row, then the buffered parent with two instances.

    Parameters
    ----------
    work : Path
        Location for generated releases.
    fixtures : Path
        Bank and feedback shell design sources.

    Returns
    -------
    tuple[Path, Path]
        Child and parent Liberty paths with adjacent companion scripts.
    """
    example = Workspace.examples / "array"
    grid = Grid(clock=(0, 0.06, 0.25), data=(0, 0.04, 0.12, 0.25), loads=(0, 0.005, 0.02, 0.05))
    row = Fabric("row", ("C",), example / "row.v", example / "row.spef")
    corner = Corner("typ", (Workspace.typical_lib,))
    child = Project(row, (corner,), Workspace.sta, grid, clock_tree=True, pulse=False)
    release = Characterizer(child, jobs=2).generate(work / "child")
    library = release / "typ/row_interface.lib"
    macro = Macro(library, library.with_suffix(".sdc"))
    bank = Fabric("bank", ("north", "south"), fixtures / "feedback_bank.v", feedthroughs=True)
    views = Corner("typ", (Workspace.typical_lib,), macros={"top": macro, "bottom": macro})
    parent = Project(bank, (views,), Workspace.sta, grid, clock_tree=True, pulse=False)
    release = Characterizer(parent, jobs=2).generate(work / "parent")
    return library, release / "typ/bank_interface.lib"


def _run(script: Path, commands: list[str]) -> list[str]:
    """Run a fresh external process with explicit design and constraint inputs.

    Parameters
    ----------
    script : Path
        Unique script to retain for debugging under the test directory.
    commands : list[str]
        Tcl commands following the shared standard cell library.

    Returns
    -------
    list[str]
        Output lines, including any diagnostics.
    """
    script.write_text(f"read_liberty {{{Workspace.typical_lib}}}\n" + "\n".join(commands) + "\n")
    result = subprocess.run(
        [Workspace.sta, "-no_init", "-no_splash", "-exit", script],
        cwd=script.parent,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=30,
    )
    assert result.returncode == 0 and "Error:" not in result.stdout, result.stdout
    return result.stdout.splitlines()


def _read(lines: list[str]) -> Readings:
    """Require exactly one feedback check per external load, route, mode and edge.

    Parameters
    ----------
    lines : list[str]
        Output from the common measurement script.

    Returns
    -------
    Readings
        Path records indexed by the four dimensions of the sweep.
    """
    readings: Readings = {}
    for line in lines:
        if not line.startswith("PATH "):
            continue
        _, load, via, mode, edge, launch, capture, slack, *points = line.split()
        key = float(load), via, mode, edge
        path = dict(zip(points[::2], map(float, points[1::2]), strict=True))
        assert key not in readings and len(path) * 2 == len(points)
        readings[key] = _Check(launch, capture, float(slack), path)
    expected = product(
        (0.005, 0.030), ("returning/Y", "direct/X"), ("min", "max"), ("rise", "fall")
    )
    assert set(readings) == set(expected), lines
    return readings


def _check_topology(via: str, gates: _Check, expanded: _Check, pair: _Check, bare: _Check) -> None:
    """Verify physical endpoints, clock origins and all repeated macro visits.

    Parameters
    ----------
    via : str
        External pin identifying the route.
    gates, expanded, pair, bare : _Check
        Matched checks in the four shell views.
    """
    if via == "returning/Y":
        clocks, rows = ("A", "B"), ("top", "bottom")
        route = "unit/q0 leaving/A leaving/X unit/x unit/z returning/A returning/Y unit/d1"
    else:
        clocks, rows = ("B", "A"), ("bottom", "top")
        route = "unit/q1 direct/A direct/X unit/d0"
    for check in (gates, expanded, pair, bare):
        assert (check.launch, check.capture) == clocks
    for check, suffix in ((gates, "/ff"), (expanded, "")):
        assert next(iter(check.path)) == f"unit/{rows[0]}{suffix}/Q"
        assert next(reversed(check.path)) == f"unit/{rows[1]}{suffix}/D"
    assert list(pair.path) == list(bare.path) == route.split()


def _check_early(
    via: str, edge: str, floors: Floors, gates: _Check, expanded: _Check, pair: _Check, bare: _Check
) -> None:
    """Check each assigned minimum against a separate zero-load expanded run.

    Parameters
    ----------
    via, edge : str
        Last external pin and data edge at capture.
    floors : Floors
        Earliest expanded arrivals at each parent output per polarity.
    gates, expanded, pair, bare : _Check
        Matched hold checks in all four views.
    """
    output = "q0" if via == "returning/Y" else "q1"
    assert pair.path[f"unit/{output}"] == pytest.approx(floors[output, edge], abs=3e-6)
    if via == "returning/Y":
        # The feedthrough and the return gate each invert the data.
        opposite = "rise" if edge == "fall" else "fall"
        delay = pair.path["unit/z"] - pair.path["unit/x"]
        assert delay == pytest.approx(floors["z", opposite], abs=3e-6)

    # In this fixture each collapse replaces load-dependent minimum delays
    # with a lower envelope. Bare Liberty misses the assigned minima.
    assert pair.path[via] < expanded.path[via] < gates.path[via]
    assert pair.slack < expanded.slack < gates.slack
    assert bare.slack > pair.slack + 0.03


@pytest.mark.real
@pytest.mark.skipif(not Workspace.sta.is_file(), reason="OpenSTA unavailable")
def test_macro_feedback(tmp_path: Path) -> None:
    """Compare setup, hold and capture requirements on both feedback routes."""
    fixtures = Path(__file__).with_name("feedback")
    child, parent = _generate(tmp_path, fixtures)
    example = Workspace.examples / "array"
    bank = f"read_verilog {{{fixtures / 'feedback_bank.v'}}}"
    shell = [
        f"read_verilog {{{fixtures / 'feedback_shell.v'}}}",
        "link_design -no_black_boxes shell",
    ]
    measure = f"source {{{fixtures / 'feedback_measure.tcl'}}}"
    gates = [f"read_verilog {{{example / 'row.v'}}}", bank, *shell]
    rows = [f"read_liberty {{{child}}}", bank]
    expanded = [*rows, *shell]
    zero = [*rows, "link_design -no_black_boxes bank"]
    for row in ("top", "bottom"):
        gates.append(f"read_spef -path unit/{row} {{{example / 'row.spef'}}}")
        companion = f"source {{{child.with_suffix('.sdc')}}}"
        expanded.extend([f"set FABRIC_INSTANCE unit/{row}", companion])
        zero.extend([f"set FABRIC_INSTANCE {row}", companion])
    # Hierarchical SPEF annotates the three internal nets of each row. C/D/Q
    # span instance boundaries, so give those six trees their linked names
    # and the same 5 ohm + 3 fF + 5 ohm networks as examples/array/row.spef.
    gates.append(f"read_spef {{{fixtures / 'feedback_crossings.spef'}}}")
    bare = [f"read_liberty {{{parent}}}", *shell]
    paired = [*bare, "set FABRIC_INSTANCE unit", f"source {{{parent.with_suffix('.sdc')}}}"]
    zero.append(f"source {{{fixtures / 'feedback_floor.tcl'}}}")
    floors: Floors = {}
    for line in _run(tmp_path / "zero.tcl", zero):
        if line.startswith("FLOOR "):
            _, pin, edge, arrival = line.split()
            floors[pin, edge] = float(arrival)
    assert len(floors) == 6

    physical = _read(_run(tmp_path / "gates.tcl", [*gates, measure]))
    explicit = _read(_run(tmp_path / "expanded.tcl", [*expanded, measure]))
    collapsed = _read(_run(tmp_path / "paired.tcl", [*paired, measure]))
    control = _read(_run(tmp_path / "bare.tcl", [*bare, measure]))
    for key, pair in collapsed.items():
        load, via, mode, edge = key
        reference, nested, plain = physical[key], explicit[key], control[key]
        _check_topology(via, reference, nested, pair, plain)
        # Compare capture independently of launch. The physical reference
        # retains distributed input RC, which the collapsed pair lumps.
        required = pair.required(via, mode)
        assert required == pytest.approx(nested.required(via, mode), abs=0.0002)
        assert required == pytest.approx(reference.required(via, mode), abs=0.002)
        if mode == "min":
            _check_early(via, edge, floors, reference, nested, pair, plain)
            continue
        # Allow 1 ps for off-grid interpolation and input RC approximation.
        for view in (reference, nested):
            assert pair.path[via] == pytest.approx(view.path[via], abs=0.001)
            assert pair.slack == pytest.approx(view.slack, abs=0.001)
        assert pair.slack == pytest.approx(plain.slack, abs=2e-6)
        assert pair.path[via] == pytest.approx(plain.path[via], abs=2e-6)
        if load == 0.030:
            light = collapsed[0.005, via, mode, edge]
            assert pair.path[via] > light.path[via] + 0.010

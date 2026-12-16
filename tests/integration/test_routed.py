"""Compare characterization of a routed tile with native OpenSTA path reports.

An unmodified tile supplies the reference. The public characterization API
measures the same tile through a wrapper with bus pins and a forwarded clock.
"""

import csv
import re
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import ClassVar, TypeAlias

import pytest

from fabric_timing.characterizer import Characterizer
from fabric_timing.configuration.settings import Corner, Fabric, Grid, Project
from tests.support.workspace import Workspace

ReferenceTimes: TypeAlias = dict[tuple[str, str, str], float]


class _DebugTile:
    """Locate the original routed debug tile for both timing paths.

    Attributes
    ----------
    view : Path
        Final extracted views of the archived module.
    gates : Path
        Gate-level Verilog used directly and through the assembly wrapper.
    spef : Path
        Matching nominal parasitics.
    """

    view: ClassVar[Path] = Workspace.routed_tiles / "SOC_DEBUG_IO/macro/final_views"
    gates: ClassVar[Path] = view / "nl/SOC_DEBUG_IO.nl.v"
    spef: ClassVar[Path] = view / "spef/nom/SOC_DEBUG_IO.nom.spef"


def _routed_project(tmp_path: Path) -> Project:
    """Expose eight registered inputs and outputs on the archived debug tile.

    Parameters
    ----------
    tmp_path : Path
        Working directory for the generated wrapper.

    Returns
    -------
    Project
        A single-corner project whose wrapper adds no logic or RC. The clock
        and data axes differ in length to catch transposed constraint tables.
    """
    latches = list(
        (Workspace.routed_tiles / "include/cmos5l/konrads_cells/lib").glob(
            "kip_smallcells_tt_1p20V_25C-*.lib"
        )
    )
    if not latches or not all(
        p.is_file()
        for p in (Workspace.sta, Workspace.typical_lib, _DebugTile.gates, _DebugTile.spef)
    ):
        pytest.skip(
            "Optional routed SOC_DEBUG_IO tile, libraries, or workspace OpenSTA unavailable"
        )
    (latch,) = latches
    # Expose only registered data and forwarded-clock pins. No logic or RC is
    # added to the original tile. Its unused ports and their loads remain.
    connections = [".UserCLK(clk)", ".UserCLKo(clk_out)"]
    for bit in range(8):
        connections += [f".DEBUG_OUT{bit}(data_in[{bit}])", f".DEBUG_IN{bit}(data_out[{bit}])"]
    top = tmp_path / "wrapped.v"
    top.write_text(
        "module Routed(input clk, output clk_out, input [7:0] data_in, output [7:0] data_out);\n"
        + "SOC_DEBUG_IO debug ("
        + ",\n".join(connections)
        + ");\nendmodule\n"
    )
    fabric = Fabric(
        "Routed",
        ("clk",),
        top,
        tiles={"SOC_DEBUG_IO": (_DebugTile.gates, None)},
        forwarded={"clk_out": "clk"},
    )
    corner = Corner(
        "typ",
        (Workspace.typical_lib, latch),
        margin_ns=0.015,
        tile_spefs={"SOC_DEBUG_IO": _DebugTile.spef},
    )
    grid = Grid(clock=(0.0, 0.25), data=(0.0, 0.12, 0.48), loads=(0.0, 0.02, 0.08))
    return Project(fabric, (corner,), Workspace.sta, grid, period_ns=20.0)


def _reference_script() -> str:
    """Set independent I/O delays and report all four timing polarities.

    Returns
    -------
    str
        OpenSTA commands for the unwrapped tile. The nonzero I/O delays
        expose potential sign errors in the model's zero-delay conversion.
    """
    return r"""
create_clock -name core -period 20 [get_ports UserCLK]
create_clock -name ext -period 20
set_input_transition $clock [get_ports UserCLK]
set_propagated_clock [get_clocks core]
set_input_transition $data [get_ports DEBUG_OUT*]
set_input_delay 0.6 -max -clock ext [get_ports DEBUG_OUT*]
set_input_delay 0.25 -min -clock ext [get_ports DEBUG_OUT*]
set_output_delay 1.0 -max -clock ext [get_ports DEBUG_IN*]
set_output_delay -0.1 -min -clock ext [get_ports DEBUG_IN*]
set_load $load [get_ports {DEBUG_IN* UserCLKo}]
foreach mode {min max} {
    foreach edge {rise fall} {
        puts "INPUT $mode $edge"
        report_checks -${edge}_from [get_ports DEBUG_OUT*] -to [get_clocks core] \
            -path_delay $mode -group_path_count 8 -digits 9
        puts "OUTPUT $mode $edge"
        report_checks -from [get_clocks core] -to [get_ports DEBUG_IN*] \
            -path_delay ${mode}_$edge -group_path_count 8 -digits 9 -fields {slew}
        puts "CLOCK $mode $edge"
        report_path -$mode -digits 9 [get_ports UserCLKo] $edge
    }
}
puts READY
exit
"""


def _direct_report(
    tmp_path: Path, corner: Corner, clock: float, data: float, load: float
) -> ReferenceTimes:
    """Recover reference times from independent nonzero I/O delays.

    Parameters
    ----------
    tmp_path : Path
        Temporary location for the direct OpenSTA script.
    corner : Corner
        Libraries used both here and by the characterizer.
    clock, data : float
        Input transitions in ns.
    load : float
        External output capacitance in pF.

    Returns
    -------
    dict
        Nanoseconds by wrapper pin, mode and edge. The mode is min or max
        for delays and constraints, and slew for output transitions.
    """
    script = tmp_path / "direct.tcl"
    script.write_text(
        "".join(f"read_liberty {{{lib}}}\n" for lib in corner.libraries)
        + f"read_verilog {{{_DebugTile.gates}}}\nlink_design -no_black_boxes SOC_DEBUG_IO\n"
        + f"read_spef {{{_DebugTile.spef}}}\nset clock {clock}\nset data {data}\nset load {load}\n"
        + _reference_script()
    )
    output = subprocess.check_output(
        [Workspace.sta, "-no_init", "-no_splash", "-exit", script],
        cwd=tmp_path,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert "READY" in output and not re.search(r"^(Warning|Error)", output, re.MULTILINE), output
    sections = re.split(
        r"^(INPUT|OUTPUT|CLOCK) (min|max) (rise|fall)\n", output, flags=re.MULTILINE
    )[1:]
    assert len(sections) == 4 * 12
    checks: ReferenceTimes = {}
    for pos in range(0, len(sections), 4):
        kind, mode, edge, block = sections[pos : pos + 4]
        if kind == "CLOCK":
            delay = re.search(r"(\S+)\s+\S+\s+clock network delay", block)
            assert delay is not None, block
            checks["clk_out", mode, edge] = float(delay[1])
            continue
        paths = block.split("Startpoint: ")[1:]
        assert len(paths) == 8
        for path in paths:
            prefix = r"^DEBUG_OUT(\d+) " if kind == "INPUT" else r"^Endpoint: DEBUG_IN(\d+) "
            index = re.search(prefix, path, re.MULTILINE)
            value = re.search(r"(\S+)\s+slack \(", path)
            assert index and value, path
            bit = index[1]
            slack = float(value[1])
            if kind == "INPUT":
                # The max input budget is period minus the 0.6 ns launch delay.
                checks[f"data_in[{bit}]", mode, edge] = (19.4 if mode == "max" else 0.25) - slack
            else:
                checks[f"data_out[{bit}]", mode, edge] = (
                    19.0 - slack if mode == "max" else slack + 0.1
                )
                if mode == "max":
                    slew = re.search(rf"(\S+)\s+\S+\s+\S+ [\^v] DEBUG_IN{bit} \(out\)", path)
                    assert slew is not None, path
                    checks[f"data_out[{bit}]", "slew", edge] = float(slew[1])
    assert len(checks) == 17 * 4 + 8 * 2
    return checks


@pytest.mark.real
def test_routed_registers_data_and_forwarded_clock(tmp_path: Path) -> None:
    """Check pulse widths, every grid point and per-edge early extrema.

    Parameters
    ----------
    tmp_path : Path
        Directory for the wrapper, model reports and reference OpenSTA runs.
    """
    project = _routed_project(tmp_path)
    (corner,) = project.corners
    reports = tmp_path / "reports"
    model = Characterizer(project).measure(corner, tmp_path / "work", reports)
    assert model.details["mode"] == "physical"
    assert model.details["tile_types"] == 1
    # These four unconnected outputs are dummy loads on the real clock network.
    missing = model.details["unannotated_drivers"]
    assert isinstance(missing, (list, tuple, set))
    assert set(missing) == {
        "debug__clkload0/X",
        "debug__clkload1/Y",
        "debug__clkload2/Y",
        "debug__clkload3/Y",
    }
    assert len(model.pins) == 18
    assert model.pins["clk_out"].role == "forwarded"
    clock_pin = model.pins["clk"]
    assert clock_pin.capacitance is not None and clock_pin.capacitance > 0
    assert clock_pin.pulse is not None
    with (reports / "pulse_clk.csv").open() as fp:
        rows = list(csv.DictReader(fp))
    assert len(rows) == 2 * len(project.grid.clock)
    assert all(int(r["pins"]) == 18 for r in rows)
    for k, source in enumerate(("high", "low")):
        actual = clock_pin.pulse[k]
        native = [float(r["native_ns"]) for r in rows if r["source"] == source]
        assert actual == pytest.approx(native, abs=1e-5)

    early: defaultdict[tuple[str, str], list[float]] = defaultdict(list)
    for i, j, clk, data, load in project.grid.points():
        direct = _direct_report(tmp_path, corner, clk, data, load)
        for (pin, mode, edge), value in direct.items():
            arc = model.pins[pin].arcs["clk"]
            table = arc.tables[edge]
            guard = 0 if pin == "clk_out" else corner.margin_ns
            if pin.startswith("data_in"):
                check = "setup" if mode == "max" else "hold"
                assert table[check][j][i] == pytest.approx(value + guard, abs=5e-6)
            elif mode == "max":
                assert table["late"][i][j] == pytest.approx(value + guard, abs=5e-6)
            elif mode == "slew":
                assert table["slew"][i][j] == pytest.approx(value, abs=5e-6)
            else:
                early[pin, edge].append(value - guard)
    assert len(early) == 18
    for (pin, edge), samples in early.items():
        assert model.pins[pin].arcs["clk"].minimum[edge] == pytest.approx(min(samples), abs=5e-6)

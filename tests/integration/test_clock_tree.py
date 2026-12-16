"""Verify clock-tree table bounds and read back a two-clock interface.

The loaded model and its control share the same data tables. Any difference
in propagated data slack would therefore expose an extra clock contribution.
"""

import csv
import json
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import ClassVar

import pytest

from fabric_timing.characterizer import Characterizer
from fabric_timing.cli import main
from fabric_timing.configuration.settings import Corner, Grid, Project
from fabric_timing.domain.interface import Model
from fabric_timing.export.liberty import Writer
from fabric_timing.measurement.clock_pulse import PulseAnalyzer, _sinks
from fabric_timing.measurement.clock_tree import _insertions, tree_groups
from fabric_timing.measurement.opensta import Sta
from tests.support.workspace import Workspace


def test_distinct_latency_witnesses() -> None:
    """Choose separate limiting pins for rise and fall and reject inversion."""
    rows = """COUNT 2
FF\tA/CK\t0\t0.1\t^\t0.35\t^\t0.44\t0\t0.1\tv\t0.30\tv\t0.40
FF\tB/CK\t0\t0.1\t^\t0.38\t^\t0.47\t0\t0.1\tv\t0.23\tv\t0.35
PULSE_DONE
"""
    assert list(_insertions(_sinks(rows))) == [
        ("min", "rise", 0.35, "A/CK"),
        ("max", "rise", 0.47, "B/CK"),
        ("min", "fall", 0.23, "B/CK"),
        ("max", "fall", 0.40, "A/CK"),
    ]
    inverted = rows.translate(str.maketrans("^v", "v^"))
    with pytest.raises(ValueError, match="non-inverting"):
        list(_insertions(_sinks(inverted)))


def test_invalid_tree_rejected() -> None:
    """Reject a reversed fall bound and rows with the wrong number of samples."""
    tree = {
        "min": {"rise": [0.2, 0.3], "fall": [0.1, 0.2]},
        "max": {"rise": [0.3, 0.4], "fall": [0.2, 0.1]},
    }
    with pytest.raises(ValueError, match="Reversed"):
        tree_groups("clk", tree, (0.0, 0.1))
    with pytest.raises(ValueError, match="Invalid"):
        tree_groups("clk", tree, (0.0, 0.1, 0.2))


@dataclass(frozen=True)
class _ClockWrapper:
    """Link one candidate model in the two-clock example fixture.

    Parameters
    ----------
    project : Project
        Grid and row interface to measure.
    corner : Corner
        Cell libraries for the selected PVT.
    work : Path
        Working directory for the candidate and baseline views.
    """

    project: Project
    corner: Corner
    work: Path
    verilog: ClassVar[str] = """module chip(input [1:0] din, input clk_north, clk_south, rst_n,
             output status, grant, clk_export);
  row_array dut(.din(din), .clk_north(clk_north), .clk_south(clk_south),
                .rst_n(rst_n), .status(status), .grant(grant), .clk_export(clk_export));
endmodule
"""

    commands: ClassVar[str] = """
create_clock -name N -period 10 [get_ports clk_north]
create_clock -name S -period 10 [get_ports clk_south]
set_input_transition 0.125 [all_inputs]
set_input_delay -clock N 0 [get_ports {din[0]}]
set_input_delay -clock S 0 [get_ports {din[1]}]
set_output_delay -clock N 0 [get_ports grant]
set_output_delay -clock S 0 [get_ports status]
set_load 0.02 [all_outputs]
set_propagated_clock [all_clocks]
report_clock_latency -include_internal_latency -digits 9
foreach pin {dut/din[0] dut/din[1] status grant} {
    foreach mode {min_rise max_rise min_fall max_fall} {
        set pe [lindex [find_timing_paths -to $pin -path_delay $mode] 0]
        puts "SLACK $pin $mode [get_property $pe slack]"
    }
}
"""

    def run(self, label: str, view: Model) -> str:
        """Load a single candidate view in a fresh wrapper process.

        Parameters
        ----------
        label : str
            Subdirectory identifying the candidate.
        view : Model
            Full or baseline timing model.

        Returns
        -------
        str
            OpenSTA latency and endpoint slack reports.
        """
        wrapper = self.work / "chip.v"
        wrapper.write_text(self.verilog)
        sta = Sta(self.project.sta, self.work)
        release = self.work / label
        Writer(self.project, self.corner, view).write(release)
        lib = release / "typ/row_array_interface.lib"
        script = sta.link((*self.corner.libraries, lib), wrapper, "chip", None)
        script += f"\nset FABRIC_INSTANCE dut\nsource {{{lib.with_suffix('.sdc')}}}\n"
        check = lib.parent / "report_clock_arrivals.tcl"
        script += self.commands
        if check.exists():
            script += f"source {{{check}}}\n"
        return sta.run(script)


@pytest.mark.real
def test_internal_latency_interpolates_without_changing_data_paths(tmp_path: Path) -> None:
    """Compare two-clock wrapper timing with and without insertion tables.

    Parameters
    ----------
    tmp_path : Path
        Temporary directory for the linked netlist and generated Liberty views.
    """
    if not Workspace.sta.is_file():
        pytest.skip("OpenSTA unavailable")
    p = Project.load(Workspace.examples / "rows/rows_project.json")
    grid = Grid(clock=(0.0, 0.25, 0.8), data=(0.0, 0.25), loads=(0.0, 0.02))
    p = replace(p, clock_tree=True, pulse=True, grid=grid)
    c = next(c for c in p.corners if c.name == "typ")
    reports = tmp_path / "reports"
    model = Characterizer(p).measure(c, tmp_path / "work", reports)
    wrapper = _ClockWrapper(p, c, tmp_path)
    full = wrapper.run("full", model)
    no_tree = replace(model, pins={n: replace(pin, tree=None) for n, pin in model.pins.items()})
    baseline = wrapper.run("baseline", no_tree)
    slacks = re.findall(r"^SLACK .+$", full, re.MULTILINE)
    assert len(slacks) == 16 and slacks == re.findall(r"^SLACK .+$", baseline, re.MULTILINE)
    assert "internal clock latency" not in baseline
    assert "CLOCK_PIN" not in baseline
    assert len(re.findall(r"^CLOCK_SPREAD ", full, re.MULTILINE)) == 4
    records = [line.split() for line in full.splitlines() if line.startswith("CLOCK_PIN ")]
    assert len(records) == 8
    totals = {(line[3], line[4], line[5], line[6]): float(line[-1]) for line in records}
    for label, clock in (("N", "clk_north"), ("S", "clk_south")):
        pin = model.pins[clock]
        assert pin.pulse and pin.tree
        text = full.split(f"Clock {label}\n")[1].split("Clock ")[0]
        matches = re.findall(r"([\d.]+)\s+([\d.]+) internal clock latency", text)
        for edge, pair in zip(("rise", "fall"), matches, strict=True):
            for mode, value in zip(("min", "max"), pair, strict=True):
                samples = pin.tree[mode][edge]
                assert float(value) == pytest.approx((samples[0] + samples[1]) / 2, abs=1e-6)
                assert totals[label, clock, edge, mode] == pytest.approx(float(value), abs=1e-6)
        with (reports / f"tree_{clock}.csv").open() as fp:
            rows = list(csv.DictReader(fp))
        assert len(rows) == 4 * len(grid.clock)
        assert {r["pin"] for r in rows} == {clock.removeprefix("clk_") + "/CLK"}

    # Tree-only characterization has no dependency on a pulse-width report.
    work = tmp_path / "tree_only"
    assert p.fabric.netlist is not None
    analyzer = PulseAnalyzer(
        p.sta, c.libraries, p.fabric.netlist, None, "row_array", "clk_north", work
    )
    widths, tree = analyzer.characterize(grid.clock, pulse=False, tree=True)
    assert widths is None and tree == model.pins["clk_north"].tree
    assert not (work / "witnesses.csv").exists()


@pytest.mark.real
def test_shared_parent_clock_report(tmp_path: Path) -> None:
    """Combine two rows on one propagated clock and subtract both ideal edge times.

    Parameters
    ----------
    tmp_path : Path
        Working directory for a small CLI project and its asymmetric parent.
    """
    if not Workspace.sta.is_file():
        pytest.skip("OpenSTA unavailable")
    config = tmp_path / "project.json"
    config.write_text(
        json.dumps(
            {
                "fabric": {
                    "top": "row_array",
                    "netlist": str(Workspace.examples / "rows/rows.v"),
                    "clocks": ["clk_north", "clk_south"],
                    "forwarded": {"clk_export": "clk_north"},
                    "static": ["rst_n"],
                },
                "corners": {"typ": {"libraries": [str(Workspace.typical_lib)]}},
                "grid": {"clock": [0, 0.25], "data": [0, 0.1], "loads": [0, 0.02]},
            }
        )
    )
    release = tmp_path / "release"
    args = [str(config), "--clock-tree", "--sta", str(Workspace.sta), "-o", str(release)]
    assert main(args) == 0
    view = release / "typ"
    parent = tmp_path / "chip.v"
    parent.write_text("""module chip(input clk);
  wire south;
  sg13cmos5l_buf_1 external (.A(clk),.X(south));
  row_array dut(.clk_south(south),.clk_north(clk));
endmodule
""")
    sta = Sta(Workspace.sta, tmp_path)
    script = sta.link(
        (Workspace.typical_lib, view / "row_array_interface.lib"), parent, "chip", None
    )
    script += """
set FABRIC_INSTANCE dut
create_clock -name root -period 10 -waveform {1 4.5} [get_ports clk]
set_input_transition 0.125 [get_ports clk]
set_propagated_clock [all_clocks]
"""
    report = f"source {{{view / 'report_clock_arrivals.tcl'}}}\n"
    text = sta.run(script + report)
    pins = [line.split() for line in text.splitlines() if line.startswith("CLOCK_PIN ")]
    spreads = [line.split() for line in text.splitlines() if line.startswith("CLOCK_SPREAD ")]
    assert len(pins) == 8 and len(spreads) == 2
    for row in pins:
        external, internal, total = map(float, row[-3:])
        if row[4] == "clk_north":
            assert external == pytest.approx(0.0, abs=1e-6)
        else:
            assert row[4] == "clk_south" and external > 0
        assert internal > 0 and total == pytest.approx(external + internal)
    for spread in spreads:
        assert spread[1:4] == ["typ", "dut", "root"]
        arrivals = [float(row[-1]) for row in pins if row[5] == spread[4]]
        assert len(arrivals) == 4
        low, high = min(arrivals), max(arrivals)
        assert list(map(float, spread[-3:])) == pytest.approx([low, high, high - low])
    with pytest.raises(RuntimeError, match="Clock spread exceeds"):
        sta.run(script + "set FABRIC_MAX_SPREAD_NS 0\n" + report)
    with pytest.raises(RuntimeError, match="nonnegative finite"):
        sta.run(script + "set FABRIC_MAX_SPREAD_NS -1\n" + report)
    with pytest.raises(RuntimeError, match="Propagate"):
        sta.run(script.replace("set_propagated_clock [all_clocks]", "") + report)
    with pytest.raises(RuntimeError, match="outside the measured grid"):
        sta.run(script.replace("0.125", "0.5") + report)

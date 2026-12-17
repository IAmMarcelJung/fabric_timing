"""Compare hard child and flat logic paths under external STA constraints.

The expanded design retains the child timing models. A separate chip wrapper
replaces that whole design with its exported pair. Only OpenSTA's path reports
are used as the timing reference, independent of the generation reports.
"""

import re
from dataclasses import dataclass
from itertools import product
from pathlib import Path
from typing import ClassVar, TypeAlias

import pytest

from fabric_timing import Characterizer, Corner, Fabric, Grid, Macro, Project
from fabric_timing.measurement.opensta import Sta
from tests.support.workspace import Workspace

Check: TypeAlias = tuple[str, str, str]
Point: TypeAlias = tuple[float, float, float]


class _Design:
    """Combine two hard children with an ordinary parent register.

    Each branch has a dedicated input and output. The shared input fans out
    to two capture endpoints. Two launchers compete at the joined output.
    Delay gates deliberately make different paths win setup and hold.
    """

    bank: ClassVar[str] = """module bank(input clk, d, output q);
  sg13cmos5l_dfrbpq_1 reg_b(.D(d), .CLK(clk), .RESET_B(1'b1), .Q(q));
endmodule
"""

    parent: ClassVar[str] = """module system_top(input clk, data, b, local_d, shared,
                                               output q, bank_q, local_q, joined);
  wire c, d, delayed, raw, b_inv, b_out, flat_d, flat_q, slow_q;
  sg13cmos5l_buf_4 drive(.A(clk), .X(c));

  sg13cmos5l_nand2_1 gate(.A(data), .B(shared), .Y(d));
  sg13cmos5l_dlygate4sd3_1 hold_in(.A(d), .X(delayed));
  row fabric(.C(c), .D(delayed), .Q(raw));
  sg13cmos5l_inv_1 invert(.A(raw), .Y(q));

  sg13cmos5l_inv_1 invert_b(.A(b), .Y(b_inv));
  bank memory(.clk(c), .d(b_inv), .q(b_out));
  sg13cmos5l_buf_1 buffer_b(.A(b_out), .X(bank_q));

  sg13cmos5l_nor2_1 merge(.A(local_d), .B(shared), .Y(flat_d));
  sg13cmos5l_dfrbpq_1 capture(.D(flat_d), .CLK(c), .RESET_B(1'b1), .Q(flat_q));
  sg13cmos5l_buf_1 buffer_local(.A(flat_q), .X(local_q));

  sg13cmos5l_dlygate4sd3_1 hold_out(.A(raw), .X(slow_q));
  sg13cmos5l_nand2_1 combine(.A(flat_q), .B(slow_q), .Y(joined));
endmodule
"""

    shell: ClassVar[str] = """module chip(input clk, data, b, local_d, shared,
                                        output q, bank_q, local_q, joined);
  system_top dut(.clk(clk), .data(data), .b(b), .local_d(local_d), .shared(shared),
                 .q(q), .bank_q(bank_q), .local_q(local_q), .joined(joined));
endmodule
"""

    inputs: ClassVar[tuple[str, ...]] = ("data", "b", "local_d", "shared")
    outputs: ClassVar[tuple[str, ...]] = ("q", "bank_q", "local_q", "joined")

    # Use a physical propagated clock for both the external launch and capture.
    # These delays and the period differ from the characterization stimulus.
    reports: ClassVar[str] = r"""
create_clock -name sys -period 9.5 [get_ports clk]
set_propagated_clock [all_clocks]
set_input_transition $clock_slew [get_ports clk]
set inputs [get_ports {data b local_d shared}]
set_input_transition $data_slew $inputs
set_input_delay -max 0.62 -clock sys $inputs
set_input_delay -min 0.17 -clock sys $inputs
set_output_delay -max 0.43 -clock sys [all_outputs]
set_output_delay -min -0.07 -clock sys [all_outputs]
set_load $load [all_outputs]
foreach side {from to} {
    if {$side eq "from"} {set ports $inputs} else {set ports [all_outputs]}
    foreach port $ports {
        foreach mode {min max} {
            foreach edge {rise fall} {
                puts "PROBE [get_full_name $port] $edge $mode"
                report_checks -$edge\_$side $port -path_delay $mode \
                    -digits 9 -format full_clock_expanded -no_line_splits
            }
        }
    }
}
"""


@dataclass(frozen=True)
class _Path:
    """One worst slack and its internal endpoint or launching cell."""

    slack: float
    cell: str


def _links(work: Path, grid: Grid) -> tuple[str, str]:
    """Build the expanded parent and a single-instance shell for reloading it.

    Parameters
    ----------
    work : Path
        Directory for temporary netlists and generated releases.
    grid : Grid
        Slews and loads to sweep on both sides.

    Returns
    -------
    tuple of str
        OpenSTA scripts to link and constrain each design.
    """
    folder = Workspace.examples / "array"
    bank = work / "bank.v"
    bank.write_text(_Design.bank)
    macros = {}
    for instance, child in (
        ("fabric", Fabric("row", ("C",), folder / "row.v", folder / "row.spef")),
        ("memory", Fabric("bank", ("clk",), bank)),
    ):
        view = Corner("typ", (Workspace.typical_lib,), margin_ns=0.012)
        child_project = Project(child, (view,), Workspace.sta, grid, clock_tree=True)
        release = Characterizer(child_project).generate(work / instance)
        lib = release / "typ" / f"{child.top}_interface.lib"
        macros[instance] = Macro(lib, lib.with_suffix(".sdc"))

    netlist = work / "system.v"
    netlist.write_text(_Design.parent)
    fabric = Fabric("system_top", ("clk",), netlist)
    corner = Corner("typ", (Workspace.typical_lib,), macros=macros)
    parent = Project(fabric, (corner,), Workspace.sta, grid)
    release = Characterizer(parent).generate(work / "parent")
    lib = release / "typ/system_top_interface.lib"
    shell = work / "chip.v"
    shell.write_text(_Design.shell)

    libraries = [Workspace.typical_lib, *(child.liberty for child in macros.values())]
    expanded = Sta.link(libraries, netlist, "system_top", None)
    for name, macro in macros.items():
        expanded += f"set FABRIC_INSTANCE {name}\nsource {{{macro.sdc}}}\n"
    collapsed = Sta.link((lib,), shell, "chip", None)
    collapsed += f"set FABRIC_INSTANCE dut\nsource {{{lib.with_suffix('.sdc')}}}\n"
    return expanded, collapsed


def _slacks(sta: Sta, link: str, point: Point) -> dict[Check, _Path]:
    """Extract slack from an independent report for each pin, edge and mode.

    Parameters
    ----------
    sta : Sta
        Fresh OpenSTA process runner.
    link : str
        Design and instance-specific timing views.
    point : tuple of float
        Clock slew, data slew and output load.

    Returns
    -------
    dict
        External check identity mapped to the limiting path.
    """
    clock, data, load = point
    setup = f"set clock_slew {clock}\nset data_slew {data}\nset load {load}\n"
    raw = sta.run(link + setup + _Design.reports)
    paths = {}
    for block in raw.split("PROBE ")[1:]:
        header, report = block.split("\n", 1)
        pin, edge, mode = header.split()
        role = "Endpoint" if pin in _Design.inputs else "Startpoint"
        (cell,) = re.findall(rf"^{role}: (\S+)", report, re.MULTILINE)
        (slack,) = re.findall(r"([-.\d]+)\s+slack \(", report)
        paths[pin, edge, mode] = _Path(float(slack), cell)
    return paths


@pytest.mark.real
@pytest.mark.skipif(not Workspace.sta.is_file(), reason="OpenSTA unavailable")
def test_mixed_parent_boundary(tmp_path: Path) -> None:
    """Verify hard and flat endpoints independently on both transitions."""
    grid = Grid(clock=(0.0, 0.18), data=(0.0, 0.09, 0.24), loads=(0.0, 0.012, 0.04))
    sta = Sta(Workspace.sta, tmp_path / "compare")
    expanded, collapsed = _links(tmp_path, grid)
    checks = set(product(_Design.inputs + _Design.outputs, ("rise", "fall"), ("min", "max")))
    points = list(product(grid.clock, grid.data, grid.loads))
    reference = {point: _slacks(sta, expanded, point) for point in points}
    dedicated = {
        "data": "fabric",
        "q": "fabric",
        "b": "memory",
        "bank_q": "memory",
        "local_d": "capture",
        "local_q": "capture",
    }
    for point, expected in reference.items():
        actual = _slacks(sta, collapsed, point)
        assert expected.keys() == actual.keys() == checks
        for key, path in expected.items():
            pin, edge, mode = key
            winner = "fabric" if mode == "max" else "capture"
            assert path.cell == dedicated.get(pin, winner)
            assert actual[key].cell == "dut"
            slack = path.slack
            if pin in _Design.outputs and mode == "min":
                # One scalar for the earliest launch per output polarity. The
                # external hold constraint is constant throughout the sweep.
                slack = min(sample[key].slack for sample in reference.values())
            assert actual[key].slack == pytest.approx(slack, abs=1e-5), (point, pin, edge, mode)

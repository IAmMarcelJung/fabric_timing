"""Check parent clock and pulse aggregation with two independent clock roots."""

import csv
from dataclasses import replace
from pathlib import Path
from typing import ClassVar

import pytest

from fabric_timing import Characterizer, Context, Corner, Fabric, Grid, Model, Pin, Project
from fabric_timing.configuration.macro_view import Macro
from fabric_timing.export.liberty import Writer
from fabric_timing.measurement.child_clocks import ChildClocks, ClockRow
from fabric_timing.measurement.clock_checks import ClockChecks
from fabric_timing.measurement.clock_tree import _Edge
from tests.support.workspace import Workspace


class _Fixture:
    """Forward a clock through a capture-only child to another child and a flop."""

    netlist: ClassVar[str] = """module parent(input a, b, d, output q, tap);
wire branch;
tile first(.CK(a),.D(d),.F(branch));
tile second(.CK(branch),.D(d),.F(tap));
tile third(.CK(b),.D(d));
sg13cmos5l_dfrbpq_1 reg1 (.CLK(branch), .D(d), .RESET_B(1'b1), .Q(q));
endmodule
"""
    constraints: ClassVar[str] = """set clk [get_pins $FABRIC_INSTANCE/CK]
set dst [get_pins $FABRIC_INSTANCE/F]
set_assigned_delay -cell -min -rise -from $clk -to $dst 0.05
set_assigned_delay -cell -min -fall -from $clk -to $dst 0.08
"""
    library: ClassVar[str] = """library (child_typ) {
    delay_model : table_lookup;
    time_unit : "1ns";
    capacitive_load_unit (1,pF);
    voltage_unit : "1V";
    current_unit : "1uA";
    pulling_resistance_unit : "1kohm";
    lu_table_template (tree) {
      variable_1 : input_net_transition;
      index_1 ("0, 0.5");
    }
    cell (tile) {
      pin (CK) {
        direction : input;
        clock : true;
        capacitance : 0.012;
        timing () {
          timing_type : min_clock_tree_path;
          timing_sense : positive_unate;
          cell_rise (tree) { values ("0.1, 0.3"); }
          cell_fall (scalar) { values ("0.15"); }
        }
        timing () {
          timing_type : max_clock_tree_path;
          timing_sense : positive_unate;
          cell_rise (tree) { values ("1.0, 1.5"); }
          cell_fall (tree) { values ("1.3, 1.8"); }
        }
        timing () {
          related_pin : "CK";
          timing_type : min_pulse_width;
          rise_constraint (scalar) { values ("0.57"); }
          fall_constraint (scalar) { values ("0.52"); }
        }
      }
      pin (D) {
        direction : input;
        capacitance : 0.01;
        timing () {
          related_pin : "CK";
          timing_type : setup_rising;
          rise_constraint (scalar) { values ("0.4"); }
          fall_constraint (scalar) { values ("0.45"); }
        }
        timing () {
          related_pin : "CK";
          timing_type : hold_rising;
          rise_constraint (scalar) { values ("0.2"); }
          fall_constraint (scalar) { values ("0.24"); }
        }
      }
      pin (F) {
        direction : output;
        function : "CK";
        timing () {
          related_pin : "CK";
          timing_type : combinational;
          timing_sense : positive_unate;
          cell_rise (scalar) { values ("0.8"); }
          cell_fall (scalar) { values ("0.9"); }
          rise_transition (scalar) { values ("0.10"); }
          fall_transition (scalar) { values ("0.12"); }
        }
      }
    }
}
"""


def _context(tmp_path: Path, library: str = _Fixture.library) -> Context:
    """Prepare a fresh two-point sweep over a shared child library.

    Parameters
    ----------
    tmp_path : Path
        Directory for the fixture and all OpenSTA outputs.
    library : str, optional
        Child model, allowing tests to selectively omit timing information.

    Returns
    -------
    Context
        Measurement settings for one parent and three child instances.
    """
    if not Workspace.sta.is_file():
        pytest.skip("OpenSTA unavailable")
    netlist = tmp_path / "parent.v"
    liberty = tmp_path / "tile.lib"
    sdc = tmp_path / "tile.sdc"
    netlist.write_text(_Fixture.netlist)
    liberty.write_text(library)
    sdc.write_text(_Fixture.constraints)
    child = Macro(liberty, sdc)
    macros = dict.fromkeys(("first", "second", "third"), child)
    corner = Corner("typ", (Workspace.typical_lib, liberty), macros=macros)
    fabric = Fabric("parent", ("a", "b"), netlist=netlist, forwarded={"tap": "a"})
    grid = Grid(clock=(0, 0.25), data=(0, 0.1), loads=(0, 0.01))
    project = Project(fabric, (corner,), Workspace.sta, grid, clock_tree=True)
    return Context(project, corner, tmp_path / "work", tmp_path / "reports", jobs=1)


def _clocks(context: Context) -> Model:
    """Measure only the clock portion of the structural interface.

    Parameters
    ----------
    context : Context
        Fixture including all child scripts and the parent netlist.

    Returns
    -------
    Model
        Two input clocks with their measured widths and insertion delay tables.
    """
    project = context.project
    netlist = project.fabric.netlist
    assert netlist
    pins = {clock: Pin("input", "clock") for clock in project.fabric.clocks}
    model = Model(project.fabric.top, pins, project.grid)
    context.pulses(model, netlist, None, project.fabric.top)
    return model


@pytest.mark.real
def test_forwarded_clock_separates_internal_insertion_and_pulse(tmp_path: Path) -> None:
    """Apply the child's SDC every time and add internal latency at each sink once."""
    context = _context(tmp_path)
    process = Characterizer(context.project, jobs=1)
    pins = process.measure(context.corner, context.work, context.reports).pins
    # Two cascaded forwarding arcs carry no extra internal clock latency.
    arc = pins["tap"].arcs["a"]
    assert arc.minimum == pytest.approx({"rise": 0.10, "fall": 0.16}, abs=1e-6)
    assert arc.tables["rise"]["late"][0][0] == pytest.approx(1.6, abs=1e-6)
    tree, pulse = pins["a"].tree, pins["a"].pulse
    assert tree and pulse
    # The earliest sink is the parent flop behind the first forwarded clock.
    assert tree["min"]["rise"] == pytest.approx([0.05, 0.05], abs=1e-6)
    assert tree["min"]["fall"] == pytest.approx([0.08, 0.08], abs=1e-6)
    # The latest sink is the second child. Its incoming local rise and fall
    # slews are 0.10/0.12 ns, independent of each source slew.
    assert tree["max"]["rise"] == pytest.approx([0.8 + 1.10] * 2, abs=1e-6)
    assert tree["max"]["fall"] == pytest.approx([0.9 + 1.42] * 2, abs=1e-6)
    # Pulse checks see the network up to each child clock pin. The child's
    # pulse limit already contains its own internal clock distortion.
    assert pulse[0] == pytest.approx([0.57, 0.57], abs=1e-6)
    assert pulse[1] == pytest.approx([0.52 + 0.1] * 2, abs=1e-6)

    # Root b only drives a capture clock, absent from all_registers.
    tree = pins["b"].tree
    assert tree
    assert tree["min"]["rise"] == pytest.approx([0.1, 0.2], abs=1e-6)
    assert tree["min"]["fall"] == pytest.approx([0.15, 0.15], abs=1e-6)
    assert tree["max"]["rise"] == pytest.approx([1.0, 1.25], abs=1e-6)
    assert tree["max"]["fall"] == pytest.approx([1.3, 1.55], abs=1e-6)
    with (context.reports / "child_clocks_a.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 16
    assert {row["pin"] for row in rows} == {"first/CK", "second/CK"}
    assert {row["model"] for row in rows} == {"clock_tree_path"}
    with (context.reports / "pulse_a.csv").open() as stream:
        low = [r for r in csv.DictReader(stream) if r["source"] == "low"]
    assert {row["pin"] for row in low} == {"second/CK"}
    assert all(row["native_ns"] == "" for row in low)


@pytest.mark.real
def test_missing_tree_is_reported_but_missing_pulse_stops_requested_sweep(tmp_path: Path) -> None:
    """Treat absent insertion tables as boundary-only and require actual width checks."""
    text = _Fixture.library
    no_tree = text[: text.index("        timing ()")] + text[text.index("      }\n      pin (D)") :]
    context = _context(tmp_path, no_tree)
    with pytest.raises(RuntimeError, match="Missing rise pulse check at first/CK"):
        _clocks(context)
    model = _clocks(replace(context, project=replace(context.project, pulse=False)))
    tree = model.pins["b"].tree
    assert tree and tree["max"]["fall"] == [0, 0]
    with (context.reports / "child_clocks_b.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    assert {r["model"] for r in rows} == {"boundary_only"}


@pytest.mark.real
def test_two_clock_pins_on_one_child(tmp_path: Path) -> None:
    """Pool only sinks in the probed domain when one child has multiple clocks."""
    if not Workspace.sta.is_file():
        pytest.skip("OpenSTA unavailable")
    rows = Project.load(Workspace.examples / "rows/rows_project.json")
    typ = next(corner for corner in rows.corners if corner.name == "typ")
    grid = Grid(clock=(0, 0.25), data=(0, 0.1), loads=(0, 0.01))
    child = replace(rows, corners=(typ,), grid=grid)
    model = Characterizer(child, jobs=1).measure(typ, tmp_path / "work", tmp_path / "reports")
    Writer(child, typ, model).write(tmp_path / "child")
    lib = tmp_path / "child/typ/row_array_interface.lib"
    corner = replace(typ, macros={"tile": Macro(lib, lib.with_suffix(".sdc"))})
    netlist = Workspace.examples / "hierarchical/parent.v"
    fabric = Fabric("row_system", ("north", "south"), netlist=netlist)
    project = replace(child, fabric=fabric, corners=(corner,))
    reports = tmp_path / "parent_reports"
    Characterizer(project, jobs=1).measure(corner, tmp_path / "parent_work", reports)
    # The north clock is forwarded to the external observer flip-flop too.
    for clock, count in (("north", 2), ("south", 1)):
        with (reports / f"tree_{clock}.csv").open() as stream:
            rows_by_pin = list(csv.DictReader(stream))
        assert {int(r["pins"]) for r in rows_by_pin} == {count}
        with (reports / f"child_clocks_{clock}.csv").open() as stream:
            assert {r["pin"] for r in csv.DictReader(stream)} == {f"tile/clk_{clock}"}


@pytest.mark.real
def test_child_clock_origin_and_forwarding(tmp_path: Path) -> None:
    """Check capture-only roots, static clock inputs and forwarded output provenance."""
    context = _context(tmp_path)
    netlist = context.project.fabric.netlist
    assert netlist
    base = context.sta.link(context.corner.libraries, netlist, "parent", None)
    base += context.child_constraints
    base += "\ncreate_clock -name A -period 20 [get_ports a]\n"
    base += "set_propagated_clock [all_clocks]\n"
    instances = tuple(context.corner.macros)
    check = ClockChecks.commands({"tap": "a"}, macros=instances)
    with pytest.raises(RuntimeError, match="active source for child clock third/CK"):
        context.sta.run(base + check)
    context.sta.run(base + "set_case_analysis 0 [get_ports b]\n" + check)
    base += "create_clock -name B -period 20 [get_ports b]\nset_propagated_clock [all_clocks]\n"
    context.sta.run(base + check)
    with pytest.raises(RuntimeError, match="unique forwarded clock path"):
        context.sta.run(base + ClockChecks.commands({"tap": "b"}, macros=instances))


def test_incomplete_child_tree_is_rejected(tmp_path: Path) -> None:
    """Reject missing polarities instead of inventing a zero-valued internal path."""
    liberty = tmp_path / "tile.lib"
    bad = _Fixture.library.replace('cell_fall (scalar) { values ("0.15"); }', "")
    liberty.write_text(bad)
    with pytest.raises(ValueError, match="Expected one cell_fall"):
        ChildClocks.read({"child": Macro(liberty)})


def test_nested_pin_slew_uses_its_own_mode_and_polarity(tmp_path: Path) -> None:
    """Keep local early and late slews separate and leave the pulse inputs intact."""
    liberty = tmp_path / "tile.lib"
    liberty.write_text(_Fixture.library)
    clocks = ChildClocks.read({"u/tile": Macro(liberty)})
    rise = _Edge("high", None, 0.25, 0.4, 0.7)
    fall = _Edge("low", None, 0.60, 0.5, 0.8)
    pin = "u/tile/CK"
    sinks = {pin: (rise, fall)}
    rows: list[ClockRow] = []
    events = clocks.combine(f"CHILD {pin} 0.15 0.20\n", sinks, 0.3, rows)
    assert events[pin][0].early == pytest.approx(0.4 + 0.16)
    assert events[pin][0].late == pytest.approx(0.7 + 1.25)
    assert events[pin][1].early == pytest.approx(0.5 + 0.15)
    assert events[pin][1].late == pytest.approx(0.8 + 1.90)
    assert [r["extrapolated"] for r in rows] == [0, 0, 0, 1]
    assert sinks[pin] == (rise, fall)
    with pytest.raises(ValueError, match="Missing child clock measurements"):
        clocks.combine("", sinks, 0.3, [])

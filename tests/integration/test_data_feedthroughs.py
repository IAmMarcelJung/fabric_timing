"""Check data feedthroughs against mapped cells and a reloaded child macro."""

from dataclasses import replace
from pathlib import Path
from typing import TypeAlias

import pytest

from fabric_timing import Characterizer, Corner, Fabric, Grid, Macro, Project
from fabric_timing.measurement.feedthroughs import _sense
from fabric_timing.measurement.opensta import Sta
from tests.support.model_report import record
from tests.support.workspace import Workspace

Point: TypeAlias = tuple[str, str, str, str, int, int]


def _project(folder: Path) -> Project:
    """Create both unate senses and a mixed registered and non-unate output.

    Parameters
    ----------
    folder : Path
        Directory for the mapped reference.

    Returns
    -------
    Project
        Single view with distinct clock, input and load axes.
    """
    netlist = folder / "mixed.v"
    netlist.write_text("""module mixed(input a,d,x,s, output p,n,u,q);
wire y;
sg13cmos5l_dfrbpq_1 f0(.D(d),.CLK(a),.RESET_B(1'b1),.Q(y));
sg13cmos5l_buf_1 buffer(.A(d),.X(p));
sg13cmos5l_inv_1 invert(.A(x),.Y(n));
sg13cmos5l_mux2_1 sel(.A0(y),.A1(d),.S(s),.X(u));
sg13cmos5l_buf_1 dly(.A(y),.X(q));
endmodule
""")
    return Project(
        Fabric("mixed", ("a",), netlist, feedthroughs=True),
        (Corner("typ", (Workspace.typical_lib,), margin_ns=0.002),),
        Workspace.sta,
        grid=Grid((0, 0.1), (0, 0.1, 0.25), (0, 0.02, 0.05, 0.08)),
        pulse=False,
    )


def _delays(sta: Sta, link: str, grid: Grid) -> dict[Point, float]:
    """Independently query one source and destination at a time in OpenSTA.

    Parameters
    ----------
    sta : Sta
        Runner for an isolated OpenSTA process.
    link : str
        Tcl for the mapped design or the exported Liberty and SDC.
    grid : Grid
        Input slew and output load axes for exhaustive comparison.

    Returns
    -------
    dict
        Delays in ns by arc, output edge, analysis mode, row and column.
    """
    raw = sta.run(
        link
        + f"set data {{{' '.join(map(str, grid.data))}}}\n"
        + f"set loads {{{' '.join(map(str, grid.loads))}}}\n"
        + r"""
create_clock -name v -period 20
create_clock -period 20 [get_ports a]
set_propagated_clock [get_clocks a]
set_input_transition 0 [get_ports a]
set_input_delay 0 -clock v [get_ports {d x s}]
set_output_delay 0 -clock v [all_outputs]
set i -1
foreach slew $data {
    incr i
    set_input_transition $slew [get_ports {d x s}]
    set j -1
    foreach load $loads {
        incr j
        set_load $load [all_outputs]
        foreach {source pin} {d p d u x n s u} {
            foreach edge {rise fall} {
                foreach mode {min max} {
                    set paths [find_timing_paths -from [get_ports $source] -to [get_ports $pin] \
                        -path_delay ${mode}_${edge}]
                    set last [lindex [get_property [lindex $paths 0] points] end]
                    puts "POINT $source $pin $edge $mode $i $j [get_property $last arrival]"
                }
            }
        }
    }
}
"""
    )
    delays = {}
    for line in raw.splitlines():
        if line.startswith("POINT "):
            _, source, pin, edge, mode, i, j, delay = line.split()
            delays[source, pin, edge, mode, int(i), int(j)] = float(delay)
    return delays


def test_reject_one_sided_polarity() -> None:
    """An incomplete edge set cannot be represented by an unconditional timing group."""
    with pytest.raises(ValueError, match="Unsupported feedthrough polarities"):
        _sense({("rise", "rise")}, "d", "q")


@pytest.mark.real
@pytest.mark.skipif(not Workspace.sta.exists(), reason="OpenSTA unavailable")
class TestDataFeedthroughs:
    """Exercise all data senses through the child and parent characterization flows."""

    def test_expanded_and_collapsed(self, tmp_path: Path) -> None:
        """Check all load and slew pairs, per-edge minima and the parent reload."""
        project = _project(tmp_path)
        child = Characterizer(project).generate(tmp_path / "child")
        lib = child / "typ/mixed_interface.lib"
        macro = Macro(lib, lib.with_suffix(".sdc"))
        wrapper = tmp_path / "parent.v"
        wrapper.write_text("""module parent(input a,d,x,s, output p,n,u,q);
mixed dut(.a(a),.d(d),.x(x),.s(s),.p(p),.n(n),.u(u),.q(q));
endmodule
""")
        reference = record(child, "typ")
        assert reference["details"]["feedthroughs"] == 4
        pins = reference["pins"]
        assert set(pins["d"]["arcs"]) == {"a"}
        assert not pins["x"]["arcs"] and not pins["s"]["arcs"]
        assert set(pins["u"]["arcs"]) == {"a", "s", "d"}
        assert pins["u"]["arcs"]["s"].get("sense") == "non_unate"
        assert pins["u"]["arcs"]["d"].get("sense") == "positive_unate"
        assert pins["n"]["arcs"]["x"].get("sense") == "negative_unate"
        sta = Sta(Workspace.sta, tmp_path / "compare")
        expanded = sta.link((Workspace.typical_lib,), tmp_path / "mixed.v", "mixed", None)
        reloaded = sta.link((lib,), wrapper, "parent", None)
        reloaded += f"set FABRIC_INSTANCE dut\nsource {{{macro.sdc}}}\n"
        flat = _delays(sta, expanded, project.grid)
        actual = _delays(sta, reloaded, project.grid)
        assert len(flat) == 4 * 2 * 2 * 3 * 4
        assert flat.keys() == actual.keys()
        margin = project.corners[0].margin_ns
        for key, value in flat.items():
            source, pin, edge, mode, i, j = key
            arc = pins[pin]["arcs"][source]
            if mode == "max":
                expected = value + margin
                assert arc["tables"][edge]["late"][i][j] == pytest.approx(expected, abs=1e-5)
            else:
                expected = min(v for k, v in flat.items() if k[:4] == key[:4]) - margin
                assert arc["minimum"][edge] == pytest.approx(expected, abs=1e-5)
            assert actual[key] == pytest.approx(expected, abs=1e-5)

        parent = replace(
            project,
            fabric=replace(project.fabric, top="parent", netlist=wrapper),
            corners=(replace(project.corners[0], macros={"dut": macro}, margin_ns=0),),
        )
        outer = Characterizer(parent).generate(tmp_path / "outer")
        observed = record(outer, "typ")
        assert observed["details"]["feedthroughs"] == 4
        # A nonzero unrelated slew can mask a smaller data or clock slew
        # at a mixed output and change the next level of hierarchy.
        for source, arc in pins["u"]["arcs"].items():
            reread = observed["pins"]["u"]["arcs"][source]
            for edge, tables in arc["tables"].items():
                for row, values in enumerate(tables["slew"]):
                    assert reread["tables"][edge]["slew"][row] == pytest.approx(values, abs=1e-5)
        assert (outer / "reports/typ/hierarchy.json").is_file()

    def test_loaded_capture_branch(self, tmp_path: Path) -> None:
        """Reject a feedthrough output that also drives an input capture path."""
        project = _project(tmp_path)
        netlist = tmp_path / "mixed.v"
        netlist.write_text(netlist.read_text().replace(".D(d)", ".D(p)"))
        with pytest.raises(RuntimeError, match="Output p shares driver buffer/X with capture"):
            Characterizer(project).generate(tmp_path / "invalid")

    def test_case_analysis(self, tmp_path: Path) -> None:
        """Fix the selector to the registered branch and exclude inactive data arcs."""
        project = _project(tmp_path)
        fabric = replace(project.fabric, static=("s",), case_analysis={"s": 0})
        child = Characterizer(replace(project, fabric=fabric)).generate(tmp_path / "child")
        report = record(child, "typ")
        assert report["details"]["feedthroughs"] == 2
        assert set(report["pins"]["u"]["arcs"]) == {"a"}

    def test_reset_feedthrough_rejected(self, tmp_path: Path) -> None:
        """A reset release edge alone cannot describe arbitrary data propagation."""
        project = _project(tmp_path)
        netlist = tmp_path / "mixed.v"
        netlist.write_text(netlist.read_text().replace("RESET_B(1'b1)", "RESET_B(x)"))
        fabric = replace(project.fabric, resets={"x": "rise"})
        with pytest.raises(RuntimeError, match="Unsupported feedthrough from x to n"):
            Characterizer(replace(project, fabric=fabric)).generate(tmp_path / "invalid")

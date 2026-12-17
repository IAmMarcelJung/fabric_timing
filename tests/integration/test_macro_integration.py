"""Exercise hard children in a routed parent and reload its published timing pair."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from fabric_timing import Characterizer, Corner, Fabric, Grid, Macro, Project
from fabric_timing.cli import main
from fabric_timing.measurement.opensta import Sta
from tests.support.model_report import record
from tests.support.workspace import Workspace


@pytest.fixture
def child(tmp_path: Path) -> Macro:
    """Generate an RC-extracted child with distinguishable early and late delays.

    Parameters
    ----------
    tmp_path : Path
        Isolated path for generated files.

    Returns
    -------
    Macro
        Child pair shared by the three independently constrained instances.
    """
    folder = Workspace.examples / "array"
    fabric = Fabric("row", ("C",), folder / "row.v", folder / "row.spef")
    corner = Corner("typ", (Workspace.typical_lib,), margin_ns=0.02)
    grid = Grid(clock=(0.0, 0.25, 0.8), data=(0.0, 0.25), loads=(0.0, 0.02, 0.10))
    project = Project(fabric, (corner,), Workspace.sta, grid, clock_tree=True)
    release = Characterizer(project).generate(tmp_path / "row views")
    library = release / "typ/row_interface.lib"
    return Macro(library, library.with_suffix(".sdc"))


def _project(child: Macro) -> Project:
    """Place three copies of the same library under parent wire RC.

    Parameters
    ----------
    child : Macro
        One row implementation.

    Returns
    -------
    Project
        Parent with an independently named corner and no additional margin.
    """
    folder = Workspace.examples / "array"
    fabric = Fabric("fabric", ("clk",), folder / "fabric.v", folder / "fabric.spef")
    views = {f"row{i}": replace(child, view="typ") for i in range(3)}
    corner = Corner("system", (Workspace.typical_lib,), macros=views)
    grid = Grid(clock=(0.0, 0.25), data=(0.0, 0.25), loads=(0.0, 0.02))
    return Project(fabric, (corner,), Workspace.sta, grid)


@pytest.mark.real
@pytest.mark.skipif(not Workspace.sta.is_file(), reason="OpenSTA unavailable")
class TestHierarchy:
    """Check that the parent depends on the child companions at every link."""

    def test_pipeline_stops_at_boundary_registers(self, tmp_path: Path, child: Macro) -> None:
        """Change internal register paths without moving either boundary clock."""
        template = """module pipe(input a,b,d0,d1,output q0,q1);
wire x, y, w, z;
sg13cmos5l_dfrbpq_1 first(.D(d0),.CLK(a),.RESET_B(1'b1),.Q(x));
DELAY internal0(.A(x),.X(y));
row last_row(.C(b),.D(y),.Q(q0));
row first_row(.C(b),.D(d1),.Q(w));
DELAY internal1(.A(w),.X(z));
sg13cmos5l_dfrbpq_1 last(.D(z),.CLK(a),.RESET_B(1'b1),.Q(q1));
endmodule
"""
        corner = Corner(
            "typ", (Workspace.typical_lib,), macros={"first_row": child, "last_row": child}
        )
        sta = Sta(Workspace.sta, tmp_path / "compare")
        interfaces = []
        internal = []
        for gate in ("buf_1", "dlygate4sd3_1"):
            netlist = tmp_path / f"{gate}.v"
            netlist.write_text(template.replace("DELAY", f"sg13cmos5l_{gate}"))
            fabric = Fabric("pipe", ("a", "b"), netlist)
            grid = Grid(clock=(0, 0.25), data=(0, 0.25), loads=(0, 0.02))
            project = Project(fabric, (corner,), Workspace.sta, grid)
            release = Characterizer(project).generate(tmp_path / gate)
            pins = record(release, "typ")["pins"]
            for pin, clock in (("d0", "a"), ("q0", "b"), ("d1", "b"), ("q1", "a")):
                assert set(pins[pin]["arcs"]) == {clock}
            interfaces.append(pins)
            # Confirm the perturbation actually changes both internal paths.
            link = sta.link((Workspace.typical_lib, child.liberty), netlist, "pipe", None)
            report = sta.run(
                link
                + f"""
foreach instance {{first_row last_row}} {{
    set FABRIC_INSTANCE $instance
    source {{{child.sdc}}}
}}
foreach c {{a b}} {{create_clock -name $c -period 10 [get_ports $c]}}
set_propagated_clock [all_clocks]
foreach {{src dst}} {{a b b a}} {{
    set paths [find_timing_paths -from [get_clocks $src] -to [get_clocks $dst] -path_delay max]
    puts "INTERNAL [get_property [lindex $paths 0] slack]"
}}
"""
            )
            slacks = [float(s.split()[1]) for s in report.splitlines() if s.startswith("INTERNAL ")]
            assert len(slacks) == 2
            internal.append(slacks)
        assert all(a > b + 0.05 for a, b in zip(*internal, strict=True))
        assert interfaces[0] == interfaces[1]

    def test_scoped_child_minima(self, tmp_path: Path, child: Macro) -> None:
        """Drop one SDC as a control and check only that instance's early timing moves."""
        project = _project(child)
        release = Characterizer(project).generate(tmp_path / "paired")
        corner = project.corners[0]
        macros = {**corner.macros, "row1": Macro(child.liberty)}
        control = replace(project, corners=(replace(corner, macros=macros),))
        unpaired = Characterizer(control).generate(tmp_path / "missing")
        reference = record(release, "system")
        observed = record(unpaired, "system")
        assert reference["details"]["unannotated_drivers"] == []
        macros_seen = reference["details"]["macros"]
        assert isinstance(macros_seen, dict) and len(macros_seen) == 3
        assert reference["pins"]["clk"]["tree"] == observed["pins"]["clk"]["tree"]
        for bit in range(3):
            name = f"q[{bit}]"
            first = reference["pins"][name]["arcs"]["clk"]
            second = observed["pins"][name]["arcs"]["clk"]
            assert first["tables"] == second["tables"]
            for edge in ("rise", "fall"):
                if bit == 1:
                    assert second["minimum"][edge] - first["minimum"][edge] > 0.03
                else:
                    assert first["minimum"][edge] == second["minimum"][edge]
        proof = json.loads((release / "reports/system/hierarchy.json").read_text())
        assert proof["minimum"]["count"] == 6
        assert proof["tree"]["count"] == 8
        loads = proof.pop("capacitance")
        assert loads["count"] == 4 and loads["maximum_pf"] < 1e-7
        assert all(metric["maximum_ns"] < 1e-5 for metric in proof.values())
        assert "row1" not in (release / "system/fabric_interface.sdc").read_text()

    def test_missing_child_and_empty_script(self, tmp_path: Path, child: Macro) -> None:
        """Fail before publishing if a hard instance or an assigned minimum is absent."""
        project = _project(child)
        corner = project.corners[0]
        macros = corner.macros.copy()
        del macros["row2"]
        incomplete = replace(project, corners=(replace(corner, macros=macros),))
        target = tmp_path / "release"
        with pytest.raises(RuntimeError, match="Undeclared row instance row2"):
            Characterizer(incomplete).generate(target)
        assert not target.exists()
        broken = tmp_path / "empty.sdc"
        broken.write_text("# No minimum assignments\n")
        macros["row2"] = Macro(child.liberty, broken, view="typ")
        invalid = replace(project, corners=(replace(corner, macros=macros),))
        with pytest.raises(RuntimeError, match="Expected only minimum delays"):
            Characterizer(invalid).generate(target)
        assert not target.exists()

        assert child.sdc is not None
        broken.write_text(
            child.sdc.read_text() + "\nset_assigned_delay -cell -min -rise -from [get_pins row1/C] "
            "-to [get_pins row1/Q] 0.1\n"
        )
        macros["row1"] = Macro(child.liberty)
        leaked = replace(project, corners=(replace(corner, macros=macros),))
        with pytest.raises(RuntimeError, match="Expected no assigned delays from row1"):
            Characterizer(leaked).generate(target)
        assert not target.exists()

    def test_direct_command(self, tmp_path: Path, child: Macro) -> None:
        """Use repeated CLI instance arguments and explicit ideal parent wiring."""
        target = tmp_path / "cli"
        args = [
            "--netlist",
            str(Workspace.examples / "array/fabric.v"),
            "--top",
            "fabric",
            "--clock",
            "clk",
            "--lib",
            str(Workspace.typical_lib),
            "--no-spef",
            "--no-pulse",
            "-c",
            "typ",
            "-o",
            str(target),
        ]
        for i in range(3):
            args.extend(["--macro", f"row{i}", str(child.liberty), str(child.sdc)])
        assert main(args) == 0
        assert "max_clock_tree_path" in (target / "typ/fabric_interface.lib").read_text()
        assert "Verified 6 minimum" in (target / "reports/readback.txt").read_text()

    def test_direct_pin_roles(self, tmp_path: Path) -> None:
        """Expose reset release and forwarding at the command line."""
        target = tmp_path / "direct"
        args = [
            "--netlist",
            str(Workspace.examples / "rows/rows.v"),
            "--top",
            "row_array",
            "--clock",
            "clk_north",
            "--clock",
            "clk_south",
            "--forwarded",
            "clk_export",
            "clk_north",
            "--reset",
            "rst_n",
            "rise",
            "--feedthroughs",
            "--lib",
            str(Workspace.typical_lib),
            "-o",
            str(target),
        ]
        with pytest.raises(SystemExit, match="2"):
            main([*args, "--reset", "rst_n", "fall"])
        assert main(args) == 0
        timing = (target / "nominal/row_array_interface.lib").read_text()
        assert "recovery_rising" in timing and "removal_rising" in timing
        assert "combinational" in timing

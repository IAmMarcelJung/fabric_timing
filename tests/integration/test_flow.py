"""Exercise the public API and CLI with OpenSTA and real CMOS5L cells.

Read the serialized model to check the published pin, table and clock
relationships independently of the characterizer's in-memory state.
"""

from dataclasses import replace
from pathlib import Path

import pytest

from fabric_timing import Characterizer, Fabric, Grid, Project
from fabric_timing.cli import main
from tests.support.model_report import Report, record
from tests.support.tile_fixtures import make_chain
from tests.support.workspace import Workspace


def row_project() -> Project:
    """Load the two-row example.

    Returns
    -------
    Project
        Validated multi-clock project with three real library corners.
    """
    return Project.load(Workspace.examples / "rows/rows_project.json")


def _input_cap(report: Report, name: str) -> float:
    """Read the measured input load.

    Parameters
    ----------
    report : Report
        Generated model for a single view.
    name : str
        Input pin to examine.

    Returns
    -------
    float
        Input capacitance in pF.
    """
    capacitance = report["pins"][name]["capacitance"]
    assert capacitance is not None, name
    return capacitance


@pytest.mark.real
@pytest.mark.skipif(not Workspace.sta.exists(), reason="OpenSTA unavailable")
class TestStructuralFlow:
    """Check linked single- and multi-clock designs through the public runner."""

    def test_cli_tiled_buses(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Run the CLI outside the project directory and verify bus pins and RC."""
        cfg = Workspace.examples / "array/array_project.json"
        monkeypatch.chdir(tmp_path)
        assert main([str(cfg), "-o", "outputs", "-j", "2"]) == 0
        data = record(tmp_path / "outputs", "typ")
        assert set(data["pins"]) == {"clk", "q[0]", "q[1]", "q[2]", "d[0]", "d[1]", "d[2]"}
        assert data["details"]["unannotated_drivers"] == []
        assert "Verified 6 minimum" in Path("outputs/reports/readback.txt").read_text()
        assert _input_cap(data, "clk") > 0.012
        assert _input_cap(data, "d[1]") > 0.006

    def test_corner_override_tiles_and_rc_changes(self, tmp_path: Path) -> None:
        """Compare parasitics supplied by a corner override with an ideal array."""
        base = Project.load(Workspace.examples / "array/array_project.json")
        assembly = make_chain(tmp_path, 2)
        tile = assembly.tiles["row"]
        assert tile.spef is not None
        fabric = Fabric(
            "fabric", ("clk",), assembly.netlist, assembly.spef, tiles={"row": (tile.netlist, None)}
        )
        corner = replace(base.corners[0], tile_spefs={"row": tile.spef})
        grid = Grid((0, 0.2), (0, 0.2), (0, 0.02))
        project = replace(base, fabric=fabric, corners=(corner,), grid=grid)
        structural = replace(
            project, fabric=replace(fabric, spef=None), corners=(replace(corner, tile_spefs={}),)
        )
        extracted = record(Characterizer(project).generate(tmp_path / "a"), "typ")
        ideal = record(Characterizer(structural).generate(tmp_path / "b"), "typ")
        assert _input_cap(extracted, "d[0]") > _input_cap(ideal, "d[0]")
        assert extracted["pins"]["q[0]"]["arcs"] != ideal["pins"]["q[0]"]["arcs"]

    def test_two_clock_and_multicorner_selection(self, tmp_path: Path) -> None:
        """Verify related clocks, selected corners and load dependence of delays."""
        p = replace(row_project(), grid=Grid((0, 0.8), (0, 0.2, 0.8), (0, 0.01, 0.05, 0.1)))
        out = Characterizer(p).generate(tmp_path / "rows", corners=("typ", "slow"))
        assert not (out / "fast").exists()
        assert "Verified 12 minimum" in (out / "reports/readback.txt").read_text()
        pins = record(out, "typ")["pins"]
        for name in ("grant", "din[0]", "clk_export"):
            assert list(pins[name]["arcs"]) == ["clk_north"]
        for name in ("status", "din[1]"):
            assert list(pins[name]["arcs"]) == ["clk_south"]
        assert pins["rst_n"]["arcs"] == {}
        late = pins["status"]["arcs"]["clk_south"]["tables"]["rise"]["late"]
        assert len(late) == 2 and len(late[0]) == 4
        assert late[0][-1] > late[0][0]
        slow = record(out, "slow")["pins"]["status"]["arcs"]["clk_south"]
        assert slow["tables"]["rise"]["late"][0][0] > late[0][0]

    def test_no_accidental_feedthrough(self, tmp_path: Path) -> None:
        """Reject a combinational bypass on a registered interface."""
        p = row_project()
        net = tmp_path / "bypass.v"
        net.write_text(
            "module bypass(input c,input a,output b); sg13cmos5l_buf_1 x(.A(a),.X(b)); endmodule"
        )
        f = Fabric("bypass", ("c",), net)
        p = replace(
            p, fabric=f, pulse=False, clock_tree=False, grid=Grid((0, 0.1), (0, 0.1), (0, 0.02))
        )
        with pytest.raises(RuntimeError, match="feedthrough"):
            Characterizer(p, jobs=1).generate(tmp_path / "bad", corners=("typ",))

    def test_row_count_18(self, tmp_path: Path) -> None:
        """Keep 18 independent clock domains and pulse checks distinct."""
        names = tuple(f"row{i}_clk" for i in range(18))
        ports = ", ".join(f"input {c}, input data{i}, output out{i}" for i, c in enumerate(names))
        instances = [
            f"sg13cmos5l_dfrbpq_1 f{i}(.D(data{i}),.Q(out{i}),.CLK({c}),.RESET_B(1'b1));"
            for i, c in enumerate(names)
        ]
        v = tmp_path / "matrix.v"
        v.write_text(f"module array18({ports});\n" + "\n".join(instances) + "\nendmodule\n")
        p = replace(
            row_project(),
            fabric=Fabric("array18", names, v),
            clock_tree=False,
            grid=Grid((0, 0.25), (0, 0.25), (0, 0.02)),
        )
        out = Characterizer(p).generate(tmp_path / "array", corners=("typ",))
        pins = record(out, "typ")["pins"]
        for index, name in enumerate(names):
            pulse = pins[name]["pulse"]
            assert pulse is not None and len(pulse[0]) == 2
            for pin in ("data", "out"):
                assert list(pins[pin + str(index)]["arcs"]) == [name]

    def test_static_mode_selects_registered_path(self, tmp_path: Path) -> None:
        """Verify the buffered mux leg increases setup time in its static mode."""
        design = tmp_path / "select.v"
        design.write_text("""module variant(input clk,input a,input choose,output q);
wire n, b, d;
sg13cmos5l_buf_1 s0(.A(a),.X(n));
sg13cmos5l_buf_1 s1(.A(n),.X(b));
sg13cmos5l_mux2_1 sel(.A0(a),.A1(b),.S(choose),.X(d));
sg13cmos5l_dfrbpq_1 ff(.CLK(clk),.D(d),.Q(q),.RESET_B(1'b1));
endmodule
""")
        p = row_project()
        values = []
        for mode in (0, 1):
            f = Fabric(
                "variant", ("clk",), design, static=("choose",), case_analysis={"choose": mode}
            )
            case = replace(p, fabric=f, grid=Grid((0, 0.25), (0, 0.1), (0, 0.01)))
            view = Characterizer(case).generate(tmp_path / str(mode), corners=("typ",))
            pins = record(view, "typ")["pins"]
            values.append(pins["a"]["arcs"]["clk"]["tables"]["rise"]["setup"][1][1])
        assert values[1] > values[0]

    def test_falling_clock_is_never_silently_timed_as_rising(self, tmp_path: Path) -> None:
        """Require an explicit failure for a register driven by an inverted clock."""
        design = tmp_path / "inverted.v"
        design.write_text("""module inverted(input clk,input a,output q);
wire inverted_clock;
sg13cmos5l_inv_1 iv(.A(clk),.Y(inverted_clock));
sg13cmos5l_dfrbpq_1 ff(.CLK(inverted_clock),.D(a),.Q(q),.RESET_B(1'b1));
endmodule
""")
        p = replace(
            row_project(),
            fabric=Fabric("inverted", ("clk",), design),
            clock_tree=False,
            grid=Grid((0, 0.25), (0, 0.1), (0, 0.01)),
        )
        with pytest.raises(RuntimeError, match="Falling-edge"):
            Characterizer(p, jobs=1).generate(tmp_path / "fall", corners=("typ",))

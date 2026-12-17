"""Exercise registered route sampling from mapped designs through the public API."""

import gzip
import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from fabric_timing import Characterizer, Fabric, Grid, Project, RegisterCell, Sampling
from fabric_timing.cli import main
from tests.support.model_report import record
from tests.support.workspace import Workspace


def test_sampling_is_explicit() -> None:
    """Reject ambiguous requests before invoking any measurements."""
    project = Project.load(
        Workspace.examples / "programmable/programmable_project.json", sta=Path(sys.executable)
    )
    assert project.sampling
    with pytest.raises(ValueError, match="positive"):
        replace(project.sampling, paths_per_pin=0)
    with pytest.raises(ValueError, match="tied"):
        replace(project.sampling, ties={"RESET_B": 2})
    with pytest.raises(ValueError, match="case analysis"):
        replace(project, fabric=replace(project.fabric, case_analysis={"bypass": 0}))
    with pytest.raises(ValueError, match="structural fabric"):
        replace(project, fabric=Fabric("other", ("clock",), source={"view": "gates.v"}))


@pytest.mark.real
@pytest.mark.skipif(not Workspace.sta.is_file(), reason="OpenSTA unavailable")
class TestSampledTiming:
    """Confirm domain partitioning, RC retention and explicit coverage limits."""

    def test_registered_only(self, tmp_path: Path) -> None:
        """Keep bypass rejection by default and record it on an explicit sampled run."""
        cfg = Workspace.examples / "programmable/programmable_project.json"
        project = Project.load(cfg)
        with pytest.raises(RuntimeError, match="Combinational I/O feedthrough"):
            Characterizer(replace(project, sampling=None)).generate(tmp_path / "structural")

        assert project.sampling
        reduced = replace(project, sampling=replace(project.sampling, paths_per_pin=1))
        release = Characterizer(reduced).generate(tmp_path / "registered")
        report = record(release, "typ")
        assert report["details"]["excluded_feedthrough_outputs"] == ["q"]
        assert report["details"]["sampled_paths"] == 4
        for suffix in ("lib", "sdc"):
            path = release / f"typ/sampled_interface.{suffix}"
            assert "Combinational bypasses are excluded" in path.read_text().splitlines()[0]
        for pin in ("d", "q"):
            assert set(report["pins"][pin]["arcs"]) == {"north", "south"}
        q = report["pins"]["q"]["arcs"]
        assert q["north"]["minimum"]["rise"] < q["south"]["minimum"]["rise"]
        assert (
            q["north"]["tables"]["rise"]["late"][1][1] < q["south"]["tables"]["rise"]["late"][1][1]
        )
        assert "Verified 4 minimum" in (release / "reports/readback.txt").read_text()
        with gzip.open(release / "reports/typ/selection.json.gz") as f:
            assert json.load(f)["register_clocks"] == {"nreg": "north", "sreg": "south"}
        with gzip.open(release / "reports/typ/route_paths.json.gz") as f:
            routes = json.load(f)
        assert sorted(len(route["steps"]) for route in routes) == [0, 0, 2, 2]

    @pytest.mark.parametrize(
        ("parent", "tiles"), [(False, False), (False, True), (True, False), (True, True)]
    )
    def test_compare_to_structural(self, tmp_path: Path, parent: bool, tiles: bool) -> None:
        """Retain receiver and wire loads on isolated copies of a routed array."""
        d = Workspace.examples / "array"
        base = Project.load(d / "array_project.json")
        fabric = Fabric(
            "fabric",
            ("clk",),
            netlist=d / "fabric.v",
            tile_dir=d,
            tile_rc="nom" if tiles else None,
            spef=d / "fabric.spef" if parent else None,
        )
        plain = replace(base, fabric=fabric, grid=Grid((0, 0.25), (0, 0.25), (0, 0.02)))
        sampled = replace(
            plain, sampling=Sampling(RegisterCell("sg13cmos5l_dfrbpq_1"), ties={"RESET_B": 1})
        )
        reference = Characterizer(plain).measure(
            plain.corners[0], tmp_path / "ref", tmp_path / "ref_reports"
        )
        result = Characterizer(sampled).measure(
            sampled.corners[0], tmp_path / "sample", tmp_path / "sample_reports"
        )
        assert reference.pins.keys() == result.pins.keys()
        for pin, original in reference.pins.items():
            copy = result.pins[pin]
            if original.capacitance is not None:
                assert copy.capacitance == pytest.approx(original.capacitance, abs=1e-8)
            if pin == "clk":
                continue
            for edge in ("rise", "fall"):
                expected = original.arcs["clk"].tables[edge]
                actual = copy.arcs["clk"].tables[edge]
                for metric, table in expected.items():
                    for row, values in enumerate(table):
                        if metric == "hold":
                            # The independent all-choice search can be more restrictive.
                            for col, value in enumerate(values):
                                assert actual[metric][row][col] >= value - 1e-5
                        else:
                            assert actual[metric][row] == pytest.approx(values, abs=1e-5)

    def test_missing_driver_only_spef(self, tmp_path: Path) -> None:
        """Allow an unextracted inverter output only while it has no receiver."""
        folder = Workspace.examples / "array"
        base = Project.load(folder / "array_project.json")
        row = tmp_path / "row.v"
        spef = tmp_path / "row.spef"
        # Retain the inverter input as a physical load on the register clock.
        # The extractor omits the dangling output wire on all three rows.
        rc = (folder / "row.spef").read_text()
        rc = rc.replace("*I ff:CLK I", "*I ff:CLK I\n*I extra:A I")
        spef.write_text(rc.replace("2 ff:CLK *2:1 5", "2 ff:CLK *2:1 5\n3 extra:A *2:1 5"))
        original = (folder / "row.v").read_text()
        stub = original.replace(
            "endmodule", "wire stub;\nsg13cmos5l_inv_1 extra (.A(ci), .Y(stub));\nendmodule"
        )
        row.write_text(stub)
        project = replace(
            base,
            fabric=replace(base.fabric, tiles={"row": (row, spef)}),
            grid=Grid((0, 0.25), (0, 0.25), (0, 0.02)),
            clock_tree=True,
            sampling=Sampling(RegisterCell("sg13cmos5l_dfrbpq_1"), ties={"RESET_B": 1}),
        )
        release = Characterizer(project, jobs=2).generate(tmp_path / "stub")
        details = json.loads((release / "manifest.json").read_text())["views"]["typ"]["details"]
        expected = ["row0__stub", "row1__stub", "row2__stub"]
        assert details["driver_only_ideal_nets"] == expected
        assert details["selected_ideal_nets"] == expected

        # Leaving the output open must give the same insertion and data tables.
        row.write_text(stub.replace("wire stub;\n", "").replace(".Y(stub)", ".Y()"))
        reference = Characterizer(project, jobs=2).generate(tmp_path / "open")
        measured = record(release, "typ")["pins"]
        assert measured["clk"]["tree"] is not None
        assert measured == record(reference, "typ")["pins"]

        row.write_text(
            stub.replace("endmodule", "sg13cmos5l_inv_1 sink (.A(stub), .Y());\nendmodule")
        )
        with pytest.raises(ValueError, match=r"Missing selected SPEF net row[0-2]__stub\b"):
            Characterizer(project, jobs=2).generate(tmp_path / "loaded")

    def test_eighteen_buffered_clocks(self, tmp_path: Path) -> None:
        """Exercise all 18 non-inverting tree groups including zero-gate data paths."""
        names = [f"lane_{i}" for i in range(18)]
        ports = ", ".join(f"input {c}, input d{i}, output q{i}" for i, c in enumerate(names))
        lines = [f"module multi({ports});"]
        for i, clk in enumerate(names):
            lines.extend(
                [
                    f"wire t{i};",
                    f"sg13cmos5l_buf_1 b{i}(.A({clk}),.X(t{i}));",
                    f"sg13cmos5l_dfrbpq_1 f{i}(.CLK(t{i}),.D(d{i}),.Q(q{i}),.RESET_B(1'b1));",
                ]
            )
        netlist = tmp_path / "multi.v"
        netlist.write_text("\n".join([*lines, "endmodule", ""]))
        base = Project.load(Workspace.examples / "programmable/programmable_project.json")
        view = replace(base, fabric=Fabric("multi", tuple(names), netlist))
        root = Characterizer(view).generate(tmp_path / "views")
        lib = (root / "typ/multi_interface.lib").read_text()
        pins = record(root, "typ")["pins"]
        for i, clk in enumerate(names):
            body = lib.split(f'pin ("{clk}") {{')[1].split('        pin ("')[0]
            for metric in ("min", "max"):
                group = body.split(f"timing_type : {metric}_clock_tree_path;")[1].split(
                    "            }"
                )[0]
                assert "positive_unate" in group and "cell_rise" in group and "cell_fall" in group
            assert list(pins[f"d{i}"]["arcs"]) == [clk]
            assert list(pins[f"q{i}"]["arcs"]) == [clk]

    def test_packed_clock_bus(self, tmp_path: Path) -> None:
        """Resolve clock bits separately in fixtures, Liberty and SDC readback."""
        folder = Workspace.examples / "programmable"
        base = Project.load(folder / "programmable_project.json")
        text = (folder / "sampled.v").read_text()
        text = text.replace("input north, south, d", "input [1:0] clocks, input d")
        netlist = tmp_path / "vector.v"
        netlist.write_text(text.replace("north", "clocks[1]").replace("south", "clocks[0]"))
        fabric = replace(base.fabric, clocks=("clocks[1]", "clocks[0]"), netlist=netlist)
        root = Characterizer(replace(base, fabric=fabric)).generate(tmp_path / "clock-bus")
        pins = record(root, "typ")["pins"]
        for name in ("d", "q"):
            assert set(pins[name]["arcs"]) == set(fabric.clocks)

    def test_direct_cli(self, tmp_path: Path) -> None:
        """Support sampled route discovery through the direct command as well as JSON."""
        d = Workspace.examples / "programmable"
        dest = tmp_path / "cli"
        assert (
            main(
                [
                    "--netlist",
                    str(d / "sampled.v"),
                    "--top",
                    "sampled",
                    "--lib",
                    str(Workspace.typical_lib),
                    "--clock",
                    "north",
                    "--clock",
                    "south",
                    "--static",
                    "bypass",
                    "--static",
                    "select_row",
                    "--sample-register",
                    "sg13cmos5l_dfrbpq_1",
                    "--register-tie",
                    "RESET_B=1",
                    "--paths-per-pin",
                    "1",
                    "-o",
                    str(dest),
                ]
            )
            == 0
        )
        assert record(dest, "nominal")["details"]["sampled_paths"] == 4

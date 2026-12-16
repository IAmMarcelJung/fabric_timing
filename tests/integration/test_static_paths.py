"""Exercise configuration-dependent timing using actual OpenSTA path searches.

The selectable example keeps one register and changes only the data or clock
branch. This isolates the expected signs of setup, hold and output delay changes.
"""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from fabric_timing import Characterizer, Project
from fabric_timing.cli import main
from fabric_timing.domain.interface import Polarity
from tests.support.model_report import Report, record
from tests.support.workspace import Workspace


@pytest.mark.real
@pytest.mark.skipif(
    not Workspace.sta.exists() or not Workspace.typical_lib.exists(),
    reason="OpenSTA and the CMOS5L libraries are required",
)
class TestStaticPaths:
    """Check mode isolation in both the API and command-line entry points."""

    @pytest.mark.parametrize("corner", ["typ", "slow", "fast"])
    def test_select_data_or_clock(self, tmp_path: Path, corner: str) -> None:
        """Check both polarities and separate min/max delays at each PVT."""
        config = Workspace.examples / "selectable/selectable_project.json"
        reports: dict[str, Report] = {}
        for mode in ("direct", "buffered_data", "buffered_clock"):
            project = Project.load(config, mode=mode)
            output = Characterizer(project).generate(tmp_path / mode, corners=(corner,))
            manifest = json.loads((output / "manifest.json").read_text())
            assert manifest["mode"] == mode
            assert manifest["case_analysis"] == {
                "cfg[0]": int(mode == "buffered_data"),
                "cfg[1]": int(mode == "buffered_clock"),
                "reset_n": 1,
            }
            report = record(output, corner)
            assert report["details"]["case_analysis"] == manifest["case_analysis"]
            for name in manifest["case_analysis"]:
                assert not report["pins"][name]["arcs"]
            sdc = (output / corner / "selectable_paths_interface.sdc").read_text()
            assert f"Characterized mode {mode}" in sdc
            assert "Verified 2 minimum" in (output / "reports/readback.txt").read_text()
            reports[mode] = report

        direct, data, clock = (reports[name]["pins"] for name in reports)
        assert direct["clk"]["tree"] == data["clk"]["tree"]
        assert direct["clk"]["pulse"] == data["clk"]["pulse"]
        assert direct["clk"]["pulse"] != clock["clk"]["pulse"]
        baseline = direct["clk"]["tree"]
        delayed = clock["clk"]["tree"]
        assert baseline is not None and delayed is not None
        for edge in Polarity.names:
            for bound in ("min", "max"):
                assert delayed[bound][edge][1] > baseline[bound][edge][1]
            # Delaying data increases setup. Delaying the capture clock relaxes it.
            checks = direct["d"]["arcs"]["clk"]["tables"][edge]
            by_data = data["d"]["arcs"]["clk"]["tables"][edge]
            by_clock = clock["d"]["arcs"]["clk"]["tables"][edge]
            assert by_data["setup"][1][1] > checks["setup"][1][1] > by_clock["setup"][1][1]
            assert by_data["hold"][1][1] < checks["hold"][1][1] < by_clock["hold"][1][1]
            # Both extra output buffers and a later launch delay the output.
            original = direct["q"]["arcs"]["clk"]
            for variant in (clock, data):
                measured = variant["q"]["arcs"]["clk"]
                assert measured["minimum"][edge] > original["minimum"][edge]
                assert (
                    measured["tables"][edge]["late"][1][1] > original["tables"][edge]["late"][1][1]
                )

    @pytest.mark.parametrize(
        ("pin", "reason"), [("q", "input pins"), ("missing", "Missing declared pins")]
    )
    def test_reject_invalid_static_port(self, tmp_path: Path, pin: str, reason: str) -> None:
        """Reject an output or absent pin before sending case commands to OpenSTA."""
        config = Workspace.examples / "selectable/selectable_project.json"
        project = Project.load(config, mode="direct")
        fabric = replace(
            project.fabric,
            static=(*project.fabric.static, pin),
            case_analysis={**project.fabric.case_analysis, pin: 1},
        )
        output = tmp_path / "invalid"
        with pytest.raises(ValueError, match=reason):
            Characterizer(replace(project, fabric=fabric)).generate(output, corners=("typ",))
        assert not output.exists()

    def test_cli_with_additional_static_input(self, tmp_path: Path) -> None:
        """Apply an explicit reset level without defining a preset mode."""
        config = Workspace.examples / "rows/rows_project.json"
        output = tmp_path / "active"
        assert main([str(config), "-c", "typ", "--case", "rst_n=1", "-o", str(output)]) == 0
        assert record(output, "typ")["details"]["case_analysis"] == {"rst_n": 1}

    def test_cli_mode_from_another_directory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Keep bit-select spelling intact across JSON, CLI, Tcl and SDC."""
        config = Workspace.examples / "selectable/selectable_project.json"
        monkeypatch.chdir(tmp_path)
        assert main([str(config), "--mode", "buffered_clock", "-c", "typ", "-o", "result"]) == 0
        script = Path("result/typ/selectable_paths_interface.sdc").read_text()
        assert "cfg[0]=0 cfg[1]=1 reset_n=1" in script

"""Run the public CLI with local structural views and independently optional RC."""

import json
from pathlib import Path

import pytest

from fabric_timing import Characterizer, Corner, Fabric, Project
from fabric_timing.cli import main
from tests.support.model_report import record
from tests.support.workspace import Workspace


@pytest.mark.real
@pytest.mark.skipif(not Workspace.sta.is_file(), reason="OpenSTA unavailable")
@pytest.mark.parametrize(
    ("top", "tiles", "coverage"),
    [
        (False, False, "ideal"),
        (False, True, "partial"),
        (True, False, "partial"),
        (True, True, "all_supplied"),
    ],
)
def test_direct_cli(
    top: bool,
    tiles: bool,
    coverage: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Discover the same row for every combination of parent and tile extraction."""
    work = tmp_path / "run with spaces"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setenv("STA", str(Workspace.sta))
    folder = Workspace.examples / "array"
    args = [
        "--netlist",
        str(folder / "fabric.v"),
        "--top",
        "fabric",
        "--clock",
        "clk",
        "--lib",
        str(Workspace.typical_lib),
        "--tile-dir",
        str(folder),
        "-o",
        "timing",
    ]
    if coverage == "ideal":
        args += ["--no-spef"]
    if top:
        args += ["--spef", str(folder / "fabric.spef")]
        args.append("--require-tile-spef" if tiles else "--no-tile-spef")
    assert main(args) == 0
    release = work / "timing"
    manifest = json.loads((release / "manifest.json").read_text())
    view = manifest["views"]["nominal"]
    assert (view["pins"], view["arcs"]) == (7, 6)
    details = view["details"]
    assert details["parasitics"] == {
        "coverage": coverage,
        "top": "default" if top else "ideal",
        "tiles": {"row": "default" if tiles else "ideal"},
    }
    assert details.get("spef_disabled", False) == (coverage == "ideal")
    assert (release / "nominal/fabric_interface.lib").is_file()
    assert (release / "nominal/fabric_interface.sdc").is_file()
    # Each input buffer contributes the upper Liberty pin capacitance in pF.
    # Only the clock fans out to all three rows. Each extracted wire adds 3 fF.
    pins = record(release, "nominal")["pins"]
    per_row = 0.00245048 + (0.003 if tiles else 0.0)
    parent = 0.003 if top else 0.0
    assert pins["clk"]["capacitance"] == pytest.approx(parent + 3 * per_row, abs=1e-8)
    assert pins["d[0]"]["capacitance"] == pytest.approx(parent + per_row, abs=1e-8)
    if top and not tiles:
        assert "row0__cb/X" in details["intentional_ideal_drivers"]
        assert "clk" not in details["intentional_ideal_drivers"]
    if coverage == "ideal":
        # Rebuild in another directory and compare hashes including gzip reports.
        args[args.index("timing")] = "repeat"
        assert main(args) == 0
        assert json.loads(Path("repeat/manifest.json").read_text()) == manifest


@pytest.mark.real
@pytest.mark.skipif(not Workspace.sta.is_file(), reason="OpenSTA unavailable")
def test_partial_run_still_requires_supplied_clock(tmp_path: Path) -> None:
    """Catch missing parent clock RC even when every tile uses ideal wires."""
    root = Workspace.examples / "array"
    source = (root / "fabric.spef").read_text()
    parent = tmp_path / "incomplete.spef"
    parent.write_text(source[: source.index("*D_NET *1 ")] + source[source.index("*D_NET *2 ") :])
    fabric = Fabric(
        "fabric", ("clk",), netlist=root / "fabric.v", spef=parent, tile_dir=root, tile_rc=None
    )
    project = Project(fabric, (Corner("typ", (Workspace.typical_lib,)),), Workspace.sta)
    with pytest.raises(ValueError, match=r"missing clock drivers .*clk"):
        Characterizer(project).generate(tmp_path / "release")
    assert not (tmp_path / "release").exists()

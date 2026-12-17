"""Check simultaneous early and late clock constraints with real OpenSTA paths."""

from pathlib import Path
from unittest.mock import patch

import pytest

from fabric_timing import Context, FixtureWriter, ProgrammableProvider, Project
from fabric_timing.measurement.opensta import Sta
from fabric_timing.programmable.isolated_routes import RouteSweep
from fabric_timing.programmable.route_wires import RouteWire
from fabric_timing.tiles.parasitic_network import header
from fabric_timing.tiles.tile_metadata import TileMetadata
from fabric_timing.tiles.verilog_parser import read_module
from tests.support.workspace import Workspace


@pytest.mark.real
@pytest.mark.skipif(not Workspace.sta.is_file(), reason="OpenSTA unavailable")
def test_paired_sweep_matches_separate_clocks(tmp_path: Path) -> None:
    """Compare paired extremes with uniform early-only and late-only runs."""
    folder = Workspace.examples / "programmable"
    project = Project.load(folder / "programmable_project.json")
    assert project.sampling
    corner = project.corners[0]
    context = Context(project, corner, tmp_path, tmp_path, jobs=1)
    provider = ProgrammableProvider(project.sampling)
    module = read_module(folder / "sampled.v", project.fabric.top)
    design, _ = provider._circuit(context, module, {}, TileMetadata())
    wires = {net: RouteWire(net, None) for net in design.nets}
    FixtureWriter(design, wires, header(design.top)).write(tmp_path)
    sweep = RouteSweep(design, context.sta, corner, project.period_ns)

    # Each register has both a capture and a launch copy. Use deliberately
    # different arrival times and slews to expose any crossed constraints.
    clocks = {"nreg": (0.10, 0.45, 0.05, 0.22), "sreg": (0.35, 0.62, 0.09, 0.31)}
    early = {ff: (a, a, s, s) for ff, (a, _, s, _) in clocks.items()}
    late = {ff: (b, b, t, t) for ff, (_, b, _, t) in clocks.items()}
    with patch.object(Sta, "run", wraps=context.sta.run) as run:
        paired = sweep.measure(clocks, 0.25, 0.02)
        run.assert_called_once()
    early_only = sweep.measure(early, 0.25, 0.02)
    late_only = sweep.measure(late, 0.25, 0.02)

    assert len(design.routes) == 4
    assert len(sweep.clock_names) == 2
    for i, route in enumerate(design.routes):
        if route["capture"]:
            assert paired["min"][i] == late_only["min"][i]
            assert paired["max"][i] == early_only["max"][i]
        else:
            assert paired["min"][i] == early_only["min"][i]
            assert paired["max"][i] == late_only["max"][i]

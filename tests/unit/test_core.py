"""Check the generic configuration, timing invariants and publication contract."""

import math
import sys
from dataclasses import replace
from pathlib import Path
from typing import Never

import pytest

from fabric_timing import Characterizer, Context, Corner, Fabric, Grid, Model, Pin, Project
from fabric_timing.cli import _provider
from fabric_timing.domain.interface import crossing
from fabric_timing.export.library_units import library_metadata
from fabric_timing.export.sdc import minima
from fabric_timing.measurement.structural import Structural
from tests.support.workspace import Workspace


@pytest.mark.parametrize("bad", [(0,), (1, 2), (0, -1), (0, 0), (0, math.nan), (0, math.inf)])
def test_bad_axes(bad: tuple[float, ...]) -> None:
    """Reject axes with missing, unordered or nonfinite samples."""
    with pytest.raises(ValueError, match="strictly"):
        Grid(loads=bad)


def test_points() -> None:
    """Repeat the last load when the data axis contains more samples."""
    grid = Grid((0, 1), (0, 0.1, 0.2), (0, 0.01))
    assert len(list(grid.points())) == 6
    assert list(grid.points())[-1] == (1, 2, 1, 0.2, 0.01)


def test_limit_respects_worst_row_and_first_crossing() -> None:
    """Bound a nonmonotone response at the first failing interval."""
    xs = (0.0, 0.04, 0.12, 0.2)
    assert crossing([[0.1, 0.2, 0.5, 0.75]], xs, 0.8) == 0.2
    assert crossing([[0.1, 0.2, 0.5, 0.75], [0.2, 0.6, 1.0, 0.75]], xs, 0.8) == pytest.approx(0.08)
    assert crossing([[1.0, 0.2, 0.5, 0.75]], xs, 0.8) == 0


@pytest.fixture
def job() -> Project:
    """Create a small project for validation without invoking OpenSTA.

    Returns
    -------
    Project
        Single-view fixture using existing files as path placeholders.
    """
    fabric = Fabric("core", ("clk",), Path(__file__))
    corner = Corner("nominal", (Path(__file__),), aliases=("N",))
    grid = Grid((0, 0.8), (0, 0.25), (0, 0.1))
    return Project(fabric, (corner,), Path(sys.executable), grid)


def test_reject_ambiguous_alias(job: Project) -> None:
    """Check that corner aliases are unique under case folding."""
    another = replace(job.corners[0], name="new", aliases=("n",))
    with pytest.raises(ValueError, match="Ambiguous"):
        replace(job, corners=(*job.corners, another))


def test_unrecognized_tile(job: Project) -> None:
    """Reject a corner RC override for a tile absent from the fabric."""
    c = replace(job.corners[0], tile_spefs={"absent": Path(__file__)})
    with pytest.raises(ValueError, match="unknown tile"):
        replace(job, corners=(c,))


def test_unsupported_unit(tmp_path: Path) -> None:
    """Require the reference library to use the project's physical units."""
    p = tmp_path / "bad.lib"
    p.write_text('time_unit : "1ps";')
    with pytest.raises(ValueError, match="ns and pF"):
        library_metadata(p)


def test_output_integrity(job: Project) -> None:
    """Require complete output arcs and explicit per-corner early delays."""
    model = Model("core", {"clk": Pin("input", "clock", 0.01), "o": Pin("output")}, job.grid)
    with pytest.raises(ValueError, match="arcs"):
        model.validate(("clk",), 0.8)
    for edge in ("rise", "fall"):
        model.edge(
            "o",
            "clk",
            edge,
            first=[[1.0, 2.0], [1.0, 2.0]],
            second=[[0.0, 1.0], [0.2, 1.4]],
            early=0.5,
        )
    model.validate(("clk",), 0.8)
    assert model.pins["o"].limit == pytest.approx(0.05)
    script = minima(job, model, job.corners[0])
    assert "-corner $corner -cell -min" in script
    assert "set_timing_derate" not in script
    model.pins["o"].arcs["clk"].minimum["rise"] = 1.5
    with pytest.raises(ValueError, match="min/max"):
        model.validate(("clk",), 0.8)


class Fault:
    """Simulate a provider that fails after writing a partial report."""

    def measure(self, context: Context) -> Never:
        """Raise after touching the provider's report directory.

        Parameters
        ----------
        context : Context
            Staging directories under test.

        Raises
        ------
        ValueError
            Always raised to exercise failed publication.
        """
        (context.reports / "unfinished").touch()
        raise ValueError("failed measurement")


def test_failed_measurement_does_not_publish(job: Project, tmp_path: Path) -> None:
    """Leave no incomplete release and preserve existing destination files."""
    out = tmp_path / "out"
    with pytest.raises(ValueError, match="failed measurement"):
        Characterizer(job, Fault()).generate(out)
    assert not out.exists()
    out.mkdir()
    (out / "owner").write_text("mine")
    with pytest.raises(FileExistsError):
        Characterizer(job, Fault()).generate(out)
    assert (out / "owner").read_text() == "mine"


def test_external_provider_is_opt_in(job: Project) -> None:
    """Ensure JSON alone cannot enable application code."""
    application = replace(job.fabric, netlist=None, source={"path": "untrusted"})
    with pytest.raises(ValueError, match="explicit provider"):
        Characterizer(replace(job, fabric=application))


def test_absolute_adapter_imports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Load a nested adapter and its sibling from outside their package root."""
    package = tmp_path / "source" / "demo_fabric"
    adapter = package / "adapter"
    adapter.mkdir(parents=True)
    (package / "__init__.py").touch()
    (package / "backend.py").write_text(
        "from fabric_timing.measurement.structural import Structural"
    )
    (adapter / "__init__.py").write_text("from demo_fabric.backend import Structural as Provider")
    monkeypatch.chdir(tmp_path)
    original_path = sys.path.copy()
    try:
        assert isinstance(_provider(adapter), Structural)
        assert sys.path == original_path
        # A previous import under the same name must never silently select the wrong adapter.
        shadow = tmp_path / "other" / "demo_fabric" / "adapter"
        shadow.mkdir(parents=True)
        (shadow.parent / "__init__.py").touch()
        (shadow / "__init__.py").touch()
        with pytest.raises(ImportError, match="shadows"):
            _provider(shadow)
        assert sys.path == original_path
    finally:
        for name in ("demo_fabric.adapter", "demo_fabric.backend", "demo_fabric"):
            sys.modules.pop(name, None)


def test_generic_wheel_code_is_independent() -> None:
    """Keep application-specific names and policies outside the wheel."""
    package = Workspace.timing / "src/fabric_timing"
    for f in package.rglob("*.py"):
        text = f.read_text().lower()
        for token in ("owas", "sg13cmos", "userclk", "b907341", "project16"):
            assert token not in text, f

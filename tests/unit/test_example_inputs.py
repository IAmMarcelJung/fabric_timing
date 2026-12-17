"""Check portability, input provenance and selection of optional RC files."""

import gzip
import hashlib
import json
import sys
from dataclasses import replace
from pathlib import Path
from typing import Never

import pytest

from fabric_timing import Characterizer, Context, Project
from fabric_timing.cli import main
from tests.support.workspace import Workspace


class _BasicProvider:
    """Stand in for an adapter without support for parasitic selection."""

    def measure(self, context: Context) -> Never:
        """Reject a call that should have been blocked by capability checks.

        Parameters
        ----------
        context : Context
            Unexpected measurement request.
        """
        raise AssertionError(f"Unexpected measurement for {context.corner.name}")


def test_input_manifest() -> None:
    """Verify the packaged inputs independently of all external tools."""
    root = Workspace.examples
    hashes = (root / "inputs.sha256").read_text().splitlines()
    listed = set()
    for line in hashes:
        checksum, name = line.split("  ", 1)
        path = root / name
        assert path.resolve().is_relative_to(root)
        assert hashlib.sha256(path.read_bytes()).hexdigest() == checksum, name
        listed.add(path)
    assert listed == {
        p
        for p in root.rglob("*")
        if p.suffix in {".v", ".lib", ".lef", ".spef", ".json", ".zip", ".gz"}
        and not p.name.endswith("_project.json")
    }


def test_original_spef_checksums() -> None:
    """Check all extracted bytes against the original top and tile records."""
    root = Workspace.examples / "owas/inputs"
    top = json.loads((root / "top_rc_summary.json").read_text())
    checks = (root / "tile_spefs/SHA256SUMS").read_text().splitlines()
    expected = {root / "eFPGA.spef.gz": top["sha256"]["eFPGA.spef"]}
    for line in checks:
        digest, name = line.split()
        expected[root / "tile_spefs" / f"{name}.gz"] = digest
    assert len(expected) == 14
    for path, digest in expected.items():
        data = path.read_bytes()
        assert data[4:8] == bytes(4), path  # No packaging timestamp.
        assert hashlib.sha256(gzip.decompress(data)).hexdigest() == digest, path


@pytest.mark.parametrize("name", ["array", "rows", "selectable", "programmable", "local", "owas"])
def test_inputs_are_local(name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Resolve each project from an unrelated working directory without STA."""
    monkeypatch.chdir(tmp_path)
    root = Workspace.examples
    config = root / name / f"{name}_project.json"
    assert "sta" not in json.loads(config.read_text())
    project = Project.load(
        config, sta=Path(sys.executable), mode="direct" if name == "selectable" else None
    )
    fabric = project.fabric
    paths = [fabric.netlist, fabric.spef]
    for corner in project.corners:
        paths.extend([*corner.libraries, corner.spef, *corner.tile_spefs.values()])
    for netlist, spef in fabric.tiles.values():
        paths.extend([netlist, spef])
    for item in (fabric.source or {}).values():
        paths.append(Path(item))
    for path in paths:
        if path is not None:
            assert path.exists() and path.resolve().is_relative_to(root), path


def test_spef_opt_out(tmp_path: Path) -> None:
    """Discard stale paths at both hierarchy levels only on explicit request."""
    root = Workspace.examples / "array"
    data = json.loads((root / "array_project.json").read_text())
    data["fabric"]["netlist"] = str(root / "fabric.v")
    data["fabric"]["tiles"]["row"]["netlist"] = str(root / "row.v")
    data["corners"]["typ"].update(
        libraries=[str(Workspace.typical_lib)],
        spef="missing.spef",
        tile_spefs={"row": "missing_row.spef"},
    )
    config = tmp_path / "test.json"
    config.write_text(json.dumps(data))
    with pytest.raises(FileNotFoundError):
        Project.load(config, sta=Path(sys.executable))
    data["use_spef"] = False
    config.write_text(json.dumps(data))
    project = Project.load(config, sta=Path(sys.executable))
    assert project.fabric.spef is project.corners[0].spef is None
    assert project.fabric.tiles["row"][1] is None
    assert not project.corners[0].tile_spefs
    with pytest.raises(FileNotFoundError):
        Project.load(config, sta=Path(sys.executable), use_spef=True)


def test_unsupported_adapter(tmp_path: Path) -> None:
    """Reject unsupported settings even when a provider would silently ignore them."""
    config = Workspace.examples / "owas/owas_project.json"
    project = Project.load(config, sta=Path(sys.executable))
    view = replace(project.corners[0], tile_spefs={"row": Workspace.examples / "array/row.spef"})
    runner = Characterizer(project, _BasicProvider())
    with pytest.raises(ValueError, match="tile_spefs"):
        runner.measure(view, tmp_path, tmp_path)
    with pytest.raises(ValueError, match="omit"):
        Characterizer(replace(project, use_spef=False), _BasicProvider())


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (["--netlist", "x.v"], "requires --top"),
        (["x.json", "--lib", "x.lib"], "require --netlist"),
        (
            [
                "--netlist",
                "x.v",
                "--top",
                "x",
                "--clock",
                "clk",
                "--lib",
                "x.lib",
                "--no-spef",
                "--spef",
                "x.spef",
            ],
            "conflicts",
        ),
        (
            [
                "--netlist",
                "x.v",
                "--top",
                "x",
                "--clock",
                "clk",
                "--lib",
                "x.lib",
                "--tile-rc",
                "slow",
            ],
            "require --tile-dir",
        ),
    ],
)
def test_direct_option_conflicts(
    extra: list[str], message: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Explain incompatible inputs before attempting to open a project or run STA."""
    with pytest.raises(SystemExit) as failure:
        main([*extra, "-o", "unused"])
    assert failure.value.code == 2
    assert message in capsys.readouterr().err

"""Exercise the OWAS example adapter independently of the bundled providers."""

import gzip
import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from examples.owas import Provider
from examples.owas.source import OwasSource
from examples.owas.source.layout_inputs import Tile, cell_pins
from examples.owas.source.parasitic_inputs import Parasitics
from examples.owas.source.tile_binding import PinGraph
from examples.owas.source.tile_parasitics import Fragment, Spef, Tree
from examples.owas.source.wire_stitching import ideal_tile, ideal_wire
from fabric_timing.characterizer import Characterizer
from fabric_timing.configuration.settings import Project
from fabric_timing.export.artifacts import digest
from fabric_timing.measurement.opensta import Sta, unannotated
from tests.support.workspace import Workspace


def test_invalid_paths(tmp_path: Path) -> None:
    """Distinguish a missing configuration field from a missing file.

    Parameters
    ----------
    tmp_path : Path
        Temporary directory for this test's input files and generated fixtures.
    """
    with pytest.raises(ValueError, match="top_netlist"):
        OwasSource.from_dict({}, tmp_path)
    with pytest.raises(FileNotFoundError, match="top_netlist"):
        OwasSource.from_dict({"top_netlist": "absent.v"}, tmp_path)


def _example_source() -> OwasSource:
    """Load the shipped example without depending on an OpenSTA executable.

    Returns
    -------
    OwasSource
        Checked design inputs resolved relative to the project file.
    """
    example = Workspace.examples / "owas"
    project = json.loads((example / "owas_project.json").read_text())
    return OwasSource.from_dict(project["fabric"]["source"], example)


def test_plain_and_compressed_inputs(tmp_path: Path) -> None:
    """Preserve the release hashes when a caller supplies plain source files."""
    source = _example_source()
    assert source.tile_spefs is not None
    assert source.selection is None
    typ = "N_term_IO_W"
    files = [
        source.top_netlist,
        source.top_lef,
        source.tiles / f"{typ}.json.gz",
        source.tile_spefs / f"{typ}.nom.spef.gz",
    ]
    for file in files:
        (tmp_path / file.stem).write_bytes(gzip.decompress(file.read_bytes()))
    plain = replace(
        source,
        top_netlist=tmp_path / "eFPGA.nl.v",
        top_lef=tmp_path / "eFPGA.lef",
        tiles=tmp_path,
        tile_spefs=tmp_path,
    )
    hashes = source.fingerprints([typ])
    assert plain.fingerprints([typ]) == hashes
    assert hashes["eFPGA.nl.v"] == digest(plain.top_netlist)
    assert hashes["eFPGA.lef"] == digest(plain.top_lef)
    assert hashes[f"{typ}.json"] == digest(tmp_path / f"{typ}.json")
    assert hashes[source.routes.name] == digest(source.routes)
    assert "selection.json" not in hashes
    checks = (source.tile_spefs / "SHA256SUMS").read_bytes()
    (tmp_path / "SHA256SUMS").write_bytes(checks)
    wired = Parasitics.select(source, [typ], None, None)
    copied = Parasitics.select(plain, [typ], None, None)
    assert wired.fingerprints() == copied.fingerprints()
    assert copied.tiles[typ].read(typ) is not None
    (tmp_path / f"{typ}.nom.spef").write_bytes(b"modified")
    with pytest.raises(ValueError, match="checksum mismatch"):
        Parasitics.select(plain, [typ], None, None)


def test_missing_spefs_require_intentional_omission(tmp_path: Path) -> None:
    """Treat absent settings as ideal and reject invalid or incomplete paths."""
    example = Workspace.examples / "owas"
    project = json.loads((example / "owas_project.json").read_text())
    inputs = project["fabric"]["source"]
    assert Provider.parasitic_inputs == ("top_spef", "tile_spefs")
    for field in Provider.parasitic_inputs:
        inputs.pop(field)
    source = OwasSource.from_dict(inputs, example)
    assert source.top_spef is None and source.tile_spefs is None
    tiles = {"north", "south"}
    ideal = Parasitics.select(source, tiles, None, None)
    assert ideal.record()["ideal_wires"] is True
    assert ideal.record()["mixed_sources"] is False
    assert ideal.fingerprints() == {
        "eFPGA.spef": None,
        "north.nom.spef": None,
        "south.nom.spef": None,
    }
    missing = tmp_path / "missing"
    with pytest.raises(ValueError, match="Unknown OWAS source"):
        OwasSource.from_dict({**inputs, "tile_spef": missing}, example)
    with pytest.raises(FileNotFoundError, match="top_spef"):
        OwasSource.from_dict({**inputs, "top_spef": missing}, example)
    with pytest.raises(NotADirectoryError, match="tile_spefs"):
        OwasSource.from_dict({**inputs, "tile_spefs": missing}, example)
    with pytest.raises(FileNotFoundError, match="north.nom.spef"):
        Parasitics.select(replace(source, tile_spefs=tmp_path), tiles, None, None)
    with pytest.raises(ValueError, match="Unknown OWAS tile"):
        Parasitics.select(source, tiles, None, {"wrong": missing})
    with pytest.raises(ValueError, match="Missing tile SPEF overrides.*south"):
        Parasitics.select(source, tiles, None, {"north": missing})


def test_per_corner_overrides_use_actual_files(tmp_path: Path) -> None:
    """Hash and check the selected physical extraction even when renamed."""
    assert Provider.supports_tile_spefs
    source = _example_source()
    assert source.tile_spefs is not None and source.top_spef is not None
    first = "N_term_IO_W"
    second = "S_term_IO_W"
    top = tmp_path / "top_rc.spef"
    tile = tmp_path / "another.spef"
    first_file = source.tile_spefs / f"{first}.nom.spef.gz"
    second_file = source.tile_spefs / f"{second}.nom.spef.gz"
    top.write_bytes(gzip.decompress(source.top_spef.read_bytes()) + b"\n")
    tile.write_bytes(gzip.decompress(first_file.read_bytes()) + b"\n")
    chosen = Parasitics.select(source, {first, second}, top, {first: tile})
    assert chosen.fingerprints() == {
        "eFPGA.spef": digest(top),
        f"{first}.nom.spef": digest(tile),
        f"{second}.nom.spef": hashlib.sha256(gzip.decompress(second_file.read_bytes())).hexdigest(),
    }
    assert chosen.record()["mixed_sources"] is True
    assert chosen.record()["ideal_wires"] is False
    assert chosen.tiles[first].record() == {
        "file": tile.name,
        "origin": "override",
        "sha256": digest(tile),
    }
    assert chosen.tiles[second].origin == "default"
    assert chosen.top.read("eFPGA") is not None
    assert chosen.tiles[first].read(first) is not None
    with pytest.raises(ValueError, match="DESIGN"):
        chosen.tiles[first].read(second)
    tile.write_text(tile.read_text().replace("1 PF", "1 FF"))
    with pytest.raises(ValueError, match="checksum mismatch"):
        chosen.tiles[first].read(first)
    without = replace(source, tile_spefs=None)
    alternate = Parasitics.select(without, {first, second}, top, {first: tile, second: second_file})
    with pytest.raises(ValueError, match="C_UNIT"):
        alternate.tiles[first].read(first)


@pytest.mark.parametrize("top_rc,tile_rc", [(False, False), (False, True), (True, False)])
def test_ideal_wire_contacts(top_rc: bool, tile_rc: bool) -> None:
    """Short omitted wiring while retaining each neighboring physical contact."""
    template: Tile = {
        "ports": {"a": "input", "b": "output"},
        "aliases": {"b": "a"},
        "cells": {"ff": ("register", {"CLK": "a"})},
    }
    top = (
        Fragment({"clk": 0.1}, [("clk", "u:a", "2")], {"clk", "u:a"})
        if top_rc
        else ideal_wire(["clk", "u:a"])
    )
    tile = (
        Fragment({"a": 0.2}, [("a", "b", "3"), ("b", "ff:CLK", "4")], {"a", "b", "ff:CLK"})
        if tile_rc
        else ideal_tile("test", template, {"a"})["a"]
    )
    tree = Tree("clk")
    tree.append(top)
    tree.append(tile, {"a": "clk", "b": "abut"}, "u", {"clk"})
    tree.validate({"clk", "u__ff:CLK"})
    assert sum(tree.caps.values()) == pytest.approx(0.1 * top_rc + 0.2 * tile_rc)
    assert sum(float(r) for _, _, r in tree.resistors) == 2 * top_rc + 7 * tile_rc


def test_liberty_mixed_supply(tmp_path: Path) -> None:
    """Reject cell libraries built for different supply voltages.

    Parameters
    ----------
    tmp_path : Path
        Temporary directory for this test's input files and generated fixtures.
    """
    files = []
    for cell, supply in (("buf", 1.08), ("latch", 1.35)):
        path = tmp_path / (cell + ".lib")
        path.write_text(f"""
time_unit : "1ns";
nom_temperature : 125;
nom_voltage : {supply};
capacitive_load_unit (1,pf);
cell({cell}) {{
 pin (A) {{ direction : input; capacitance : 0.1; }}
}}
""")
        files.append(path)
    with pytest.raises(ValueError, match="voltage"):
        cell_pins(tuple(files), {"buf", "latch"})


def test_tile_mapping_retains_the_input_of_an_unconnected_inverter() -> None:
    """Preserve input capacitance even when the inverter output is a stub."""
    inv = "sg13cmos5l_inv_16"
    template: Tile = {
        "ports": {"west": "input", "east": "output"},
        "aliases": {"east": "west"},
        "cells": {"placed": (inv, {"A": "west", "Y": "stub"})},
    }
    meta = {inv: {"A": ("input", 0.02), "Y": ("output", 0.0)}}
    body = f"*1 0\n*CONN\n*P west I\n*P east O\n*I *2:A I *D {inv}\n*CAP\n"
    layout = PinGraph.from_layout("tile", template)
    assert layout.omitted == {"stub"}
    extracted = PinGraph.from_spef("tile", {"1": body}, meta)
    assert layout.match(extracted) == {"1": "west", "2": "placed"}
    extracted.ports["east"] = "I"
    with pytest.raises(ValueError, match="ports"):
        layout.match(extracted)


def test_coupling_uses_only_the_local_node(tmp_path: Path) -> None:
    """Count a coupling capacitor once and check units and total net load.

    Parameters
    ----------
    tmp_path : Path
        Temporary directory for this test's input files and generated fixtures.
    """
    body = """*1 0.052
*CONN
*P port I
*I *2:CLK I
*CAP
1 *1:1 0.012
2 *3:4 *1:1 0.040
*RES
1 port *1:1 2
2 *1:1 *2:CLK 3
*END
"""
    names = {"1": "local", "2": "ff", "3": "neighbor"}
    fragment = Fragment.parse(body, names)
    assert fragment.caps == {"local:1": pytest.approx(0.052)}
    with pytest.raises(ValueError, match="inconsistent total"):
        Fragment.parse(body.replace("0.052", "0.092"), names)
    with pytest.raises(ValueError, match="ambiguous"):
        Fragment.parse(body.replace("*3:4", "port"), names)
    bad = tmp_path / "tile.nom.spef"
    bad.write_text('*DESIGN "tile"\n*C_UNIT 1 FF\n*NAME_MAP\n')
    with pytest.raises(ValueError, match="checksum"):
        Spef(bad, "tile", "0" * 64)
    with pytest.raises(ValueError, match="C_UNIT"):
        Spef(bad, "tile")


def test_separate_contacts_on_one_clock_net() -> None:
    """Keep pass-through resistance between distinct contacts of a shared net."""
    tree = Tree("clk")
    top = Fragment({"clk": 0.04}, [("clk", "west:in", "1")], {"clk", "west:in"})
    through = Fragment({"in": 0.1, "out": 0.1}, [("in", "out", "6")], {"in", "out"})
    leaf = Fragment({"in": 0.02}, [("in", "ff:CLK", "3")], {"in", "ff:CLK"})
    tree.append(top)
    tree.append(through, {"in": "clk", "out": "link"}, "west", {"clk"})
    tree.append(leaf, {"in": "link"}, "east", {"clk"})
    assert len(tree.internal) == 2
    assert tree.resistors == [
        ("clk", "clk:1", "1"),
        ("clk:1", "clk:2", "6"),
        ("clk:2", "east__ff:CLK", "3"),
    ]
    assert tree.caps["clk:2"] == pytest.approx(0.12)
    tree.validate({"clk", "east__ff:CLK"})
    with pytest.raises(ValueError, match="disconnected"):
        tree.validate({"clk", "east__ff:CLK", "unknown"})


@pytest.mark.real
@pytest.mark.skipif(not Workspace.sta.is_file(), reason="OpenSTA unavailable")
def test_owas_disable_parasitics() -> None:
    """Verify that the generic ideal-wire setting clears the adapter's inputs."""
    path = Workspace.examples / "owas" / "owas_project.json"
    project = Project.load(path, sta=Workspace.sta, use_spef=False)
    effective = Characterizer(project, Provider()).project
    source = OwasSource.from_dict(effective.fabric.source, path.parent)
    assert source.top_spef is None and source.tile_spefs is None


@pytest.mark.real
@pytest.mark.parametrize(
    "top_rc,tile_rc,coverage",
    [
        (True, True, "all_supplied"),
        (True, False, "partial"),
        (False, True, "partial"),
        (False, False, "ideal"),
    ],
)
def test_owas_rebuild_and_link(tmp_path: Path, top_rc: bool, tile_rc: bool, coverage: str) -> None:
    """Check all physical inputs without using previous timing results or generated fixtures.

    Parameters
    ----------
    tmp_path : Path
        Temporary directory for this test's input files and generated fixtures.
    top_rc, tile_rc : bool
        Retain extracted wiring at the respective hierarchy level.
    coverage : str
        Expected description of the effective interconnect assumption.
    """
    example = Workspace.examples / "owas"
    project = json.loads((example / "owas_project.json").read_text())
    inputs = project["fabric"]["source"]
    if not top_rc:
        del inputs["top_spef"]
    if not tile_rc:
        del inputs["tile_spefs"]
    libraries = tuple((example / p).resolve() for p in project["corners"]["slow"]["libraries"])
    source = OwasSource.from_dict(inputs, example)
    design = source.build(libraries, tmp_path)
    provenance = design.parasitics.record()
    assert provenance["coverage"] == coverage
    assert provenance["mixed_sources"] == (top_rc != tile_rc)
    hashes = design.parasitics.fingerprints()
    assert (hashes["eFPGA.spef"] is not None) == top_rc
    assert all((hashes[f"{typ}.nom.spef"] is not None) == tile_rc for typ in design.tiles)
    assert (len(design.top), len(design.tiles)) == (166, 13)
    assert (len(design.cells), len(design.registers)) == (475099, 2979)
    assert (len(design.direct), len(design.programmable)) == (643, 324)
    assert (len(design.clocks), len(design.inactive)) == (8, 796)
    assert len(design.routes) == 895
    assert design.input_caps.keys() == design.pins.keys()
    extracted = top_rc or tile_rc
    for pin in design.inactive:
        assert (design.input_caps[pin] > design.receiver_cap[pin]) == extracted
    rc = json.loads((tmp_path / "rc.json").read_text())
    assert len(rc) == 1075
    assert rc["UserCLK"]["terminals"] == 37
    if top_rc and tile_rc:
        assert rc["UserCLK"]["resistors"] == 195
    # The 36 receiver loads remain attached regardless of the two SPEFs.
    wire_pf = 1.055805517 * top_rc + 0.786025777146 * tile_rc
    assert rc["UserCLK"]["wire_pf"] == pytest.approx(wire_pf)
    assert design.input_caps["UserCLK"] == pytest.approx(0.16422012 + wire_pf)
    copies = json.loads((tmp_path / "isolated/paths.json").read_text())
    assert copies == design.routes
    for path in copies:
        if not path["capture"]:
            assert (path["out_wire_pf"] > 0) == extracted
    copies[0]["steps"][0]["input"] = "wrong"
    design.routes = copies
    with pytest.raises(ValueError, match="wrong arc"):
        design._check_routes()
    executable = Workspace.sta
    if executable.is_file():
        sta = Sta(executable, tmp_path)
        boundary = Sta.link(
            libraries, tmp_path / "boundary.v", "boundary", tmp_path / "boundary.spef"
        )
        skipped = unannotated(sta.run(boundary))
        assert skipped == {
            name + "/Q" for name, pins in design.ffs.items() if pins["Q"] not in design.selected
        }
        directory = tmp_path / "isolated"
        chains = Sta.link(
            libraries[:1], directory / "chains.v", "chains", directory / "chains.spef"
        )
        skipped = unannotated(sta.run(chains))
        assert not any(n.startswith("g") for n in skipped)
        assert not any(f"ff{i}/Q" in skipped for i, r in enumerate(copies) if not r["capture"])

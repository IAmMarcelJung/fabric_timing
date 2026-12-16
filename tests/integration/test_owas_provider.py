"""Exercise the OWAS example adapter independently of the bundled providers."""

import json
from pathlib import Path

import pytest

from examples.owas.source import OwasSource
from examples.owas.source.layout_inputs import Tile, cell_pins
from examples.owas.source.tile_binding import PinGraph
from examples.owas.source.tile_parasitics import Fragment, Spef, Tree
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
def test_owas_rebuild_and_link(tmp_path: Path) -> None:
    """Check all physical inputs without using previous timing results or generated fixtures.

    Parameters
    ----------
    tmp_path : Path
        Temporary directory for this test's input files and generated fixtures.
    """
    example = Workspace.examples / "owas"
    project = json.loads((example / "owas_project.json").read_text())
    inputs = project["fabric"]["source"]
    libraries = tuple((example / p).resolve() for p in project["corners"]["slow"]["libraries"])
    if not all((example / path).exists() for path in [*inputs.values(), *libraries]):
        pytest.skip("OWAS layout data and CMOS5L libraries are required")
    source = OwasSource.from_dict(inputs, example)
    design = source.build(libraries, tmp_path)
    assert (len(design.top), len(design.tiles)) == (166, 13)
    assert (len(design.cells), len(design.registers)) == (475099, 2979)
    assert (len(design.direct), len(design.programmable)) == (643, 324)
    assert (len(design.clocks), len(design.inactive)) == (8, 796)
    assert len(design.routes) == 895
    assert design.input_caps.keys() == design.pins.keys()
    assert all(design.input_caps[p] > design.receiver_cap[p] for p in design.inactive)
    rc = json.loads((tmp_path / "rc.json").read_text())
    assert len(rc) == 1075
    assert (rc["UserCLK"]["resistors"], rc["UserCLK"]["terminals"]) == (195, 37)
    assert rc["UserCLK"]["wire_pf"] == pytest.approx(1.841831294146)
    assert design.input_caps["UserCLK"] == pytest.approx(2.006051414146)
    copies = json.loads((tmp_path / "isolated/paths.json").read_text())
    assert copies == design.routes
    assert all(path.get("out_wire_pf", 0) > 0 for path in copies if not path["capture"])
    copies[0]["steps"][0]["input"] = "wrong"
    design.routes = copies
    with pytest.raises(ValueError, match="wrong arc"):
        design._check_routes()
    executable = (example / project["sta"]).resolve()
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

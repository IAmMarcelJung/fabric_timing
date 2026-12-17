"""Check that the tile assembler retains identities from the physical hierarchy."""

from dataclasses import replace
from pathlib import Path

import pytest

from fabric_timing.tiles import Assembly, Tile, TileMetadata, read_module
from tests.support.tile_fixtures import make_chain


def test_repeated_types_and_name_collisions(tmp_path: Path) -> None:
    """Distinguish two tiles and a parent leaf sharing a flattened name stem."""
    tile = tmp_path / "row.v"
    tile.write_text("""module row(input [1:0] control, input d, output q);
wire enable, reset, intermediate;
assign enable = control[1];
assign reset = control[0];
gate ff (.D(d), .EN(enable), .RST(reset), .Q(intermediate));
buffer driver (.A(intermediate), .X(q));
endmodule
""")
    top = tmp_path / "array.v"
    top.write_text(r"""module array(input req, input [0:1] data, input aux, output [1:0] result);
wire request, scratch;
assign request = req;
buffer east_A__ff (.A(aux), .X(scratch));
row east_A (.control({req, 1'b0}), .d(data[0]), .q(result[0]));
row \east-A  (.control({request, request}), .d(data[1]), .q(result[1]));
endmodule
""")
    design = Assembly("array", top, None, {"row": Tile(tile)})
    flat, spef, ideal, meta = design.build_with_metadata(tmp_path / "views")
    assert spef is None and not ideal
    assert meta.tile_types == {"east-A": "row", "east_A": "row"}
    assert meta.port_owners == {
        "req": ("east-A", "east_A"),
        "data[0]": ("east_A",),
        "data[1]": ("east-A",),
        "result[0]": ("east_A",),
        "result[1]": ("east-A",),
    }
    assert meta.local_nets["east_A", "reset"] == "1'b0"
    assert meta.local_nets["east-A", "reset"] == "req"
    assert meta.local_nets["east_A", "intermediate"] != meta.local_nets["east-A", "intermediate"]
    cells = read_module(flat, "array").instances
    assert cells.keys() - meta.cell_owners.keys() == {"east_A__ff"}
    assert len(meta.cell_owners) == 4
    for name, owner in meta.cell_owners.items():
        cell = cells[name]
        local = meta.local_nets
        assert local[owner, "enable"] == local[owner, "control[1]"] == "req"
        if cell.kind == "gate":
            assert cell.connections["D"] == (local[owner, "d"],)
            assert cell.connections["Q"] == (local[owner, "intermediate"],)
        else:
            assert cell.connections["A"] == (local[owner, "intermediate"],)
            assert cell.connections["X"] == (local[owner, "q"],)


def test_passive_contacts(tmp_path: Path) -> None:
    """Follow aliases through a tile and stop at an active leaf cell."""
    bridge = tmp_path / "link.v"
    bridge.write_text("""module link(input i, output o);
assign o = i;
endmodule
""")
    leaf = tmp_path / "leaf.v"
    leaf.write_text("""module leaf(input i, output o);
buffer cell0 (.A(i), .X(o));
endmodule
""")
    top = tmp_path / "line.v"
    top.write_text("""module line(input a, output z);
wire mid, end_net;
link west (.i(a), .o(mid));
leaf east (.i(mid), .o(end_net));
assign z = end_net;
endmodule
""")
    design = Assembly("line", top, None, {"link": Tile(bridge), "leaf": Tile(leaf)})
    _, _, _, meta = design.build_with_metadata(tmp_path / "flat")
    assert meta.tile_types == {"west": "link", "east": "leaf"}
    assert meta.port_owners == {"a": ("east", "west"), "z": ("east",)}
    assert meta.local_nets == {
        ("west", "i"): "a",
        ("west", "o"): "a",
        ("east", "i"): "a",
        ("east", "o"): "z",
    }


def test_flat_design(tmp_path: Path) -> None:
    """A parent leaf with a tile-like name creates no implicit ownership."""
    top = tmp_path / "top.v"
    top.write_text("""module top(input d, output q);
gate west__ff (.D(d), .Q(q));
endmodule
""")
    design = Assembly("top", top, None, {})
    flat, spef, ideal, meta = design.build_with_metadata(tmp_path / "view")
    assert flat.is_file() and spef is None and not ideal
    assert meta == TileMetadata()


@pytest.mark.parametrize("with_tiles", [False, True])
def test_identical_extracted_views(tmp_path: Path, with_tiles: bool) -> None:
    """Metadata retrieval preserves both the merged SPEF and missing RC coverage."""
    design = make_chain(tmp_path, 2)
    if not with_tiles:
        design = replace(design, tiles={"row": Tile(design.tiles["row"].netlist)})
    old_flat, old_spef, old_ideal = design.build_with_coverage(tmp_path / "original")
    flat, spef, ideal, meta = design.build_with_metadata(tmp_path / "expanded")
    assert flat.read_bytes() == old_flat.read_bytes()
    assert spef and old_spef and spef.read_bytes() == old_spef.read_bytes()
    assert ideal == old_ideal
    assert bool(ideal) != with_tiles
    assert meta.port_owners["clk"] == ("row0", "row1")
    assert meta.port_owners["q[1]"] == ("row1",)
    assert meta.cell_owners["row0__ff"] == "row0"
    assert meta.local_nets["row1", "D"] == "d[1]"

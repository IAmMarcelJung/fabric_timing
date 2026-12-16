"""Exercise tile reuse and contact stitching with synthetic and routed gates.

The small array exposes predictable RC totals. The routed clock buffer checks
that flattening preserves OpenSTA arrivals from an actual extracted network.
"""

import gzip
import re
from dataclasses import replace
from pathlib import Path

import pytest

from fabric_timing.tiles import Assembly, Tile
from tests.support.tile_fixtures import check_view, clock_tile, make_chain, make_spef
from tests.support.workspace import Workspace


@pytest.mark.real
@pytest.mark.parametrize("count", [1, 3])
@pytest.mark.parametrize("top_rc", [True, False])
def test_registered_chain(tmp_path: Path, count: int, top_rc: bool) -> None:
    """Check all early and late paths and exact RC totals across array sizes.

    Parameters
    ----------
    tmp_path : Path
        Parent, tile and merged views for this case.
    count : int
        Number of rows sharing the routed clock.
    top_rc : bool
        Include parent RC when set.
    """
    model = make_chain(tmp_path, count)
    if not top_rc:
        model = replace(model, spef=None)
    log = check_view(
        tmp_path,
        model,
        """create_clock -name main -period 10 [get_ports clk]
set_propagated_clock [all_clocks]
set_input_transition 0.1 [all_inputs]
set_input_delay -clock main 0 [get_ports d*]
set_output_delay -clock main 0 [all_outputs]
foreach mode {min max} {
    report_checks -path_delay $mode -group_path_count 100 -fields {cap slew} -format full_clock_expanded -digits 9
}""",
    )
    assert "Found 0 unannotated drivers." in log
    assert "Found 0 partially unannotated drivers." in log
    for i in range(count):
        assert log.count(f"Startpoint: d[{i}] ") == 2
        assert log.count(f"Endpoint: q[{i}] ") == 2
        assert f"row{i}__ff/CLK" in log
    assert log.count("slack (") == 4 * count
    merged = (tmp_path / "view/flat.spef").read_text()
    assert "*I row0:C" not in merged
    clock = re.search(r"\*D_NET clk (\S+)", merged)
    data = re.search(r"\*D_NET d\[0\] (\S+)", merged)
    assert clock and data
    assert float(clock[1]) == pytest.approx(0.003 * (count + top_rc))
    assert float(data[1]) == pytest.approx(0.003 * (1 + top_rc))


def _arrivals(tmp_path: Path, design: Assembly, *, original: bool) -> list[float]:
    """Recover the clock buffer's early and late arrivals on both edges.

    Parameters
    ----------
    tmp_path : Path
        Directory for the OpenSTA script and any flattened views.
    design : Assembly
        Clock buffer assembly to analyze.
    original : bool
        Read the untouched tile directly when set.

    Returns
    -------
    list of float
        Four output arrivals in ns, first early and then late.
    """
    checks = """create_clock -name main -period 10
set_input_transition 0.1 [get_ports UserCLK]
set_input_delay -clock main 0 [get_ports UserCLK]
set_output_delay -clock main 0 [get_ports UserCLKo]
foreach mode {min_rise min_fall max_rise max_fall} {
    report_checks -to [get_ports UserCLKo] -path_delay $mode -digits 9
}"""

    log = check_view(tmp_path, design, checks, original=original)
    values = re.findall(r"^\s+(\d+\.\d+)\s+data arrival time", log, re.MULTILINE)
    assert len(values) == 4
    return list(map(float, values))


@pytest.mark.real
def test_routed_fabulous_tile_equivalence(tmp_path: Path) -> None:
    """Compare four edge arrivals on a flattened and an untouched tile."""
    tile = clock_tile()
    top = tmp_path / "single.v"
    top.write_text("""module Single (input UserCLK,output UserCLKo);
N_term_IO_W u(.UserCLK(UserCLK),.UserCLKo(UserCLKo));
endmodule
""")
    expanded = Assembly("Single", top, None, {"N_term_IO_W": tile})
    original = Assembly("N_term_IO_W", tile.netlist, tile.spef, {})
    observed = _arrivals(tmp_path, expanded, original=False)
    reference = _arrivals(tmp_path, original, original=True)
    assert observed == pytest.approx(reference, abs=1e-6)


@pytest.mark.real
def test_routed_fabulous_tile_abutment(tmp_path: Path) -> None:
    """Check the path through two discovered tiles on an ideal parent wire."""
    tile = clock_tile()
    top = tmp_path / "couple.v"
    top.write_text("""module Couple (input clk,output out);
wire middle;
N_term_IO_W a(.UserCLK(clk),.UserCLKo(middle));
N_term_IO_W b(.UserCLK(middle), .UserCLKo(out));
endmodule
""")
    model = Assembly.discover("Couple", top, Workspace.routed_tiles)
    assert model.tiles == {"N_term_IO_W": tile}
    log = check_view(
        tmp_path,
        model,
        """create_clock -name main -period 10
set_input_transition 0.1 [all_inputs]
set_input_delay -clock main 0 [all_inputs]
set_output_delay -clock main 0 [all_outputs]
report_checks -group_path_count 1 -fields {cap slew} -digits 9""",
    )
    assert "Found 2 unannotated drivers." in log
    assert "Found 0 partially unannotated drivers." in log
    for owner in ("a", "b"):
        # Dummy inverter outputs in this extraction have no load or wire.
        assert f"{owner}__clkload0/Y" in log
        assert f"{owner}__clkbuf_0_UserCLK/X" in log
    arrival = re.search(r"(\d+\.\d+)\s+data arrival time", log)
    assert arrival and 0.6 < float(arrival[1]) < 0.8


def test_ports_aliases_and_escaped_identifiers(tmp_path: Path) -> None:
    """Resolve opposing bus ranges, a concatenation and an escaped alias."""
    tile = tmp_path / "dual.v"
    tile.write_text(r"""module dual(input wire [0:1] i, output [1:0] o);
wire \unusual.thing ;
assign \unusual.thing = i[0];
B \first.gate (.A(\unusual.thing ),.X(o[1]));
B b(.A(i[1]),.X(o[0]));
endmodule""")
    top = tmp_path / "wrap.v"
    top.write_text("""module Wrap(input [2:0] d, output [1:0] q);
dual u (.i({d[0],d[2]}), .o(q[1:0]));
endmodule""")
    flat, spef = Assembly("Wrap", top, None, {"dual": Tile(tile)}).build(tmp_path)
    assert spef is None
    text = flat.read_text()
    assert "B u__first_gate (.A(d[0]), .X(q[1]))" in text
    assert "B u__b (.A(d[2]), .X(q[0]))" in text


def test_bad_parent_spef_rejected(tmp_path: Path) -> None:
    """Refuse a parent SPEF contact assigned to a different instance."""
    model = make_chain(tmp_path, 2)
    assert model.spef is not None
    model.spef.write_text(model.spef.read_text().replace("row0:D I", "row1:D I"))
    with pytest.raises(ValueError, match="Invalid tile contact"):
        model.build(tmp_path / "broken")


def test_bad_tile_spef_rejected(tmp_path: Path) -> None:
    """Reject an unknown capacitance unit before combining the networks."""
    model = make_chain(tmp_path, 1)
    tile = model.tiles["row"].spef
    assert tile is not None
    tile.write_text(tile.read_text().replace("*C_UNIT 1 FF", "*C_UNIT 1 mystery"))
    with pytest.raises(ValueError, match="Unknown C unit"):
        model.build(tmp_path / "broken")


def test_bad_width_rejected(tmp_path: Path) -> None:
    """Reject connecting a full bus to a scalar tile port."""
    model = make_chain(tmp_path, 3)
    model.netlist.write_text(model.netlist.read_text().replace(".D(d[1])", ".D(d)"))
    with pytest.raises(ValueError, match="expected 1 bits, got 3"):
        model.build(tmp_path / "broken")


@pytest.mark.real
def test_unrouted_tile_on_routed_parent(tmp_path: Path) -> None:
    """Keep the routed boundary while exposing missing internal parasitics."""
    model = make_chain(tmp_path, 2)
    model = replace(model, tiles={"row": Tile(model.tiles["row"].netlist)})
    log = check_view(tmp_path, model, "")
    # Only cb/X, db/X and ff/Q inside each row are missing parasitics.
    assert "Found 6 unannotated drivers." in log
    assert "Found 0 partially unannotated drivers." in log
    assert "row0__ff/Q" in log


@pytest.mark.real
def test_routed_tile_drives_top_leaf(tmp_path: Path) -> None:
    """Retain the external buffer as a load on the tile's extracted output."""
    model = make_chain(tmp_path, 1)
    model.netlist.write_text("""module fabric(input clk, input d, output q);
wire internal, alias_data;
assign alias_data = d;
row u(.C(clk), .D(alias_data), .Q(internal));
sg13cmos5l_buf_1 final_buf(.A(internal),.X(q));
endmodule
""")
    model = replace(model, spef=None)
    log = check_view(
        tmp_path,
        model,
        """create_clock -name main -period 10 [get_ports clk]
set_propagated_clock [all_clocks]
set_output_delay -clock main 0 [all_outputs]
report_checks -group_path_count 1 -fields {cap slew} -digits 9""",
    )
    assert "Found 1 unannotated drivers." in log
    assert "Found 0 partially unannotated drivers." in log
    assert "u__qb/X" in log and "final_buf/X" in log


def test_passive_contacts_stay_distinct(tmp_path: Path) -> None:
    """Keep the extracted resistance of a feedthrough despite its logic alias."""
    design = make_chain(tmp_path, 1)
    tile = tmp_path / "pass.v"
    tile.write_text("module pass(input a,output b); assign b=a; endmodule")
    rc = tmp_path / "pass.spef"
    rc.write_text(make_spef("pass", {"a": ["a I", "b O"]}))
    design.netlist.write_text("""module fabric(input clk, input d,output q);
wire inside;
pass contact(.a(clk), .b(inside));
row u(.C(inside), .D(d), .Q(q));
endmodule""")
    model = replace(design, spef=None, tiles={**design.tiles, "pass": Tile(tile, rc)})
    flat, spef = model.build(tmp_path / "joined")
    assert spef is not None
    assert ".A(clk)" in flat.read_text()
    clk = spef.read_text().split("*D_NET clk ")[1].split("*END")[0]
    assert float(clk.splitlines()[0]) == pytest.approx(0.006)
    # The pass tile has its own RC section between the outside and the row.
    assert len(clk.split("*RES\n")[1].splitlines()) == 4


def test_compressed_corner_uses_local_names(tmp_path: Path) -> None:
    """Keep the parent delimiter and numeric aliases independent of its children."""
    model = make_chain(tmp_path, 3)
    expected_net, expected_rc = model.build(tmp_path / "plain")
    row = model.tiles["row"]
    assert row.spef is not None and expected_rc is not None
    views = tmp_path / "row/macro/final_views"
    gates = views / "nl/row.nl.v"
    gates.parent.mkdir(parents=True)
    gates.write_bytes(row.netlist.read_bytes())
    spef = views / "spef/best/row.best.spef.gz"
    spef.parent.mkdir(parents=True)
    # Both files use *1, but the child's *1 means C and the parent's means clk.
    spef.write_bytes(gzip.compress(row.spef.read_bytes().replace(b":", b"|")))
    candidate = Assembly.discover(model.top, model.netlist, tmp_path, rc="best", spef=model.spef)
    actual_net, actual_rc = candidate.build(tmp_path / "compressed")
    assert actual_rc is not None
    assert actual_net.read_bytes() == expected_net.read_bytes()
    assert actual_rc.read_bytes() == expected_rc.read_bytes()


def test_disconnected_clock_contact(tmp_path: Path) -> None:
    """Detect a child clock contact isolated by a missing parent resistor."""
    model = make_chain(tmp_path, 2)
    assert model.spef is not None
    text = model.spef.read_text().replace("2 row0:C *1:1 5\n", "")
    model.spef.write_text(text)
    with pytest.raises(ValueError, match="clk: disconnected SPEF network"):
        model.build(tmp_path / "broken")


def test_reject_duplicate_pin_loads(tmp_path: Path) -> None:
    """Reject SPEF pin capacitances that Liberty already provides."""
    model = make_chain(tmp_path, 1)
    spef = model.tiles["row"].spef
    assert spef is not None
    spef.write_text(spef.read_text().replace("PIN_CAP NONE", "PIN_CAP INCLUDED"))
    with pytest.raises(ValueError, match="pin capacitance"):
        model.build(tmp_path / "broken")


def test_build_preserves_source_views(tmp_path: Path) -> None:
    """Ensure a conflicting output path leaves both source views intact."""
    model = make_chain(tmp_path, 1)
    assert model.spef is not None
    netlist, spef = tmp_path / "flat.v", tmp_path / "flat.spef"
    netlist.write_bytes(model.netlist.read_bytes())
    spef.write_bytes(model.spef.read_bytes())
    overlap = replace(model, netlist=netlist, spef=spef)
    with pytest.raises(ValueError, match="work directory separate"):
        overlap.build(tmp_path)
    assert netlist.read_bytes() == model.netlist.read_bytes()
    assert spef.read_bytes() == model.spef.read_bytes()


def test_optional_compact_tile_discovery(tmp_path: Path) -> None:
    """Discover gates without RC and honor strict or explicitly disabled extraction."""
    base = make_chain(tmp_path, 2)
    root = tmp_path / "views"
    folder = root / "row"
    folder.mkdir(parents=True)
    gates = folder / "row.nl.v.gz"
    gates.write_bytes(gzip.compress(base.tiles["row"].netlist.read_bytes()))
    model = Assembly.discover("fabric", base.netlist, root)
    assert model.tiles == {"row": Tile(gates)}
    assert model.build(tmp_path / "ideal")[1] is None
    with pytest.raises(FileNotFoundError, match="row.nom.spef"):
        Assembly.discover("fabric", base.netlist, root, require_spef=True)
    with pytest.raises(ValueError, match="extraction corner"):
        Assembly.discover("fabric", base.netlist, root, require_spef=True, rc=None)
    spef = folder / "row.spef"
    source = base.tiles["row"].spef
    assert source is not None
    spef.write_bytes(source.read_bytes())
    routed = Assembly.discover("fabric", base.netlist, root, require_spef=True)
    assert routed.tiles["row"].spef == spef
    assert Assembly.discover("fabric", base.netlist, root, rc=None).tiles == model.tiles
    assert Assembly.discover("fabric", base.netlist, root, rc="best").tiles == model.tiles
    with pytest.raises(FileNotFoundError, match="row.best.spef"):
        Assembly.discover("fabric", base.netlist, root, rc="best", require_spef=True)


def test_wrong_or_ambiguous_tile_paths(tmp_path: Path) -> None:
    """Reject explicit missing paths and duplicate netlist or SPEF candidates."""
    model = make_chain(tmp_path, 1)
    wrong = tmp_path / "missing.spef"
    with pytest.raises(FileNotFoundError, match="missing.spef"):
        Assembly.discover(model.top, model.netlist, tmp_path, spef=wrong)
    tile = replace(model.tiles["row"], spef=wrong)
    with pytest.raises(FileNotFoundError, match="missing.spef"):
        replace(model, tiles={"row": tile}).build(tmp_path / "wrong")
    (tmp_path / "row.nom.spef").touch()
    with pytest.raises(ValueError, match="Ambiguous"):
        Assembly.discover(model.top, model.netlist, tmp_path)
    (tmp_path / "row.nl.v").touch()
    with pytest.raises(ValueError, match="Ambiguous"):
        Assembly.discover(model.top, model.netlist, tmp_path, rc=None)


def test_raw_name_map_and_bus_delimiters(tmp_path: Path) -> None:
    """Read alternate bus indices, mapped pin names and comments from a raw SPEF."""
    model = make_chain(tmp_path, 2)
    assert model.spef is not None
    _, baseline = model.build(tmp_path / "baseline")
    raw = model.spef.read_text().replace("[", "<").replace("]", ">")
    raw = raw.replace("*NAME_MAP", "*NAME_MAP\n*200 D").replace("row0:D", "row0:*200")
    raw = raw.replace("PIN_CAP NONE", "PIN_CAP   NONE").replace("*RES", "*RES // segment")
    model.spef.write_bytes(gzip.compress(raw.encode()))
    _, merged = model.build(tmp_path / "alternate")
    assert baseline and merged
    assert merged.read_bytes() == baseline.read_bytes()


def test_missing_nominal_fabulous_spef(tmp_path: Path) -> None:
    """Always use the routed gate file even if adjacent RTL has the same type name."""
    model = make_chain(tmp_path / "source", 1)
    folder = tmp_path / "row"
    gates = folder / "macro/final_views/nl/row.nl.v"
    gates.parent.mkdir(parents=True)
    gates.write_bytes(model.tiles["row"].netlist.read_bytes())
    (folder / "row.v").write_text("module row(); endmodule")
    candidate = Assembly.discover(model.top, model.netlist, tmp_path)
    assert candidate.tiles["row"] == Tile(gates)
    assert candidate.build(tmp_path / "assembled")[1] is None
    with pytest.raises(FileNotFoundError, match="row.nom.spef"):
        Assembly.discover(model.top, model.netlist, tmp_path, require_spef=True)


def test_incomplete_extracted_net_is_not_ideal(tmp_path: Path) -> None:
    """Keep missing pins within an extracted net distinct from omitted nets."""
    model = make_chain(tmp_path, 1)
    spef = model.tiles["row"].spef
    assert spef
    spef.write_text(spef.read_text().replace("*I db:A I\n", ""))
    with pytest.raises(ValueError, match="missing SPEF pin row0__db:A"):
        model.build(tmp_path / "broken")

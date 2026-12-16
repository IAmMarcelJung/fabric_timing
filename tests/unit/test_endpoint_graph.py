"""Verify endpoint discovery and path sampling without external timing tools."""

from typing import TypeAlias

import pytest

from fabric_timing.programmable.endpoint_graph import EndpointGraph
from fabric_timing.programmable.signal_topology import Directions

Netlist: TypeAlias = dict[str, tuple[str, dict[str, str]]]


def _graph(cells: Netlist) -> EndpointGraph:
    """Link a circuit with registers, closed latches and two gate types.

    Parameters
    ----------
    cells : Netlist
        Test circuit with flattened connectivity.

    Returns
    -------
    EndpointGraph
        Combinational connectivity between external ports and registers.
    """
    meta: Directions = {
        "ff": {"D": "input", "Q": "output", "CLK": "input", "RST": "input"},
        "store": {"D": "input", "Q": "output"},
        "buffer": {"I": "input", "O": "output"},
        "mux": {"A": "input", "B": "input", "Y": "output"},
    }
    registers = {i: pins for i, (cell, pins) in cells.items() if cell == "ff"}
    return EndpointGraph(cells, meta, registers, closed_cells=("store",))


def _rows() -> Netlist:
    """Build a bank with two clock trees, tied endpoints and a data bypass.

    Returns
    -------
    Netlist
        Three registers immediately on the input net. A fourth, more
        distant register is the only one driven by the other clock.
    """
    return {
        "row1": ("buffer", {"I": "clk1", "O": "tap1"}),
        "row2": ("buffer", {"I": "clk2", "O": "tap2"}),
        "relay": ("buffer", {"I": "tap2", "O": "forwarded"}),
        "a": ("ff", {"D": "data", "Q": "qa", "CLK": "tap1"}),
        "b": ("ff", {"D": "data", "Q": "qb", "CLK": "tap1"}),
        "c": ("ff", {"D": "data", "Q": "qc", "CLK": "tap1"}),
        "d": ("ff", {"D": "delayed", "Q": "qd", "CLK": "tap2"}),
        "first": ("buffer", {"I": "data", "O": "stage"}),
        "second": ("buffer", {"I": "stage", "O": "delayed"}),
        "combine": ("mux", {"A": "qa", "B": "qd", "Y": "combined"}),
        "bypass": ("mux", {"A": "combined", "B": "data", "Y": "out"}),
    }


def test_domain_coverage() -> None:
    """Guarantee one sample in each domain, even when count requests only one."""
    graph = _graph(_rows())
    found = graph.discover(
        {"data": "input", "out": "output"}, ("clk2", "clk1"), forwarded=("forwarded",)
    )
    assert found.register_clocks == {"a": "clk1", "b": "clk1", "c": "clk1", "d": "clk2"}
    assert found.forwarded_clocks == {"forwarded": "clk2"}
    assert found.clock_nets == found.selected == {"clk1", "clk2", "tap1", "tap2", "forwarded"}
    assert found.feedthroughs == {"out"}
    assert found.selection()["candidates"] == {"data": [0, 1, 2, 3], "out": [0, 3]}
    routes = graph.nearby(found, count=1)
    assert [(r["pin"], r["ff"]) for r in routes] == [
        ("data", "a"),
        ("data", "d"),
        ("out", "a"),
        ("out", "d"),
    ]
    assert [r["capture"] for r in routes] == [True, True, False, False]
    assert routes[0]["steps"] == []
    assert [step["instance"] for step in routes[1]["steps"]] == ["first", "second"]
    assert [step["instance"] for step in routes[3]["steps"]] == ["combine", "bypass"]
    assert routes[3]["steps"][0]["in_net"] == "qd"
    assert routes[3]["steps"][-1]["out_net"] == "out"
    assert len({r["id"] for r in routes}) == len(routes)


def test_ties_and_exclusions() -> None:
    """Reserve a slot for a distant clock and diversify equal-depth endpoints."""
    graph = _graph(_rows())
    found = graph.discover({"data": "input"}, ("clk1", "clk2"))
    groups = {"a": "same", "b": "same", "c": "other", "d": "distant"}
    routes = graph.nearby(found, 3, groups=groups)
    assert [r["ff"] for r in routes] == ["a", "c", "d"]
    assert [r["ff"] for r in graph.nearby(found, 4, eligible={"b", "d"})] == ["b", "d"]
    with pytest.raises(ValueError, match="no eligible register.*clk2"):
        graph.nearby(found, eligible={"a"})
    with pytest.raises(ValueError, match="exclusions block.*clk2"):
        graph.nearby(found, excluded_nets=("stage",))
    with pytest.raises(ValueError, match="Unknown eligible"):
        graph.nearby(found, eligible={"missing"})
    with pytest.raises(ValueError, match="positive integer"):
        graph.nearby(found, 0)


def test_choose_an_alternative_path() -> None:
    """Block a short control path while preserving longer paths to the same FF."""
    cells = _rows()
    cells["ctrl"] = ("mux", {"A": "control", "B": "delayed", "Y": "actual"})
    cells["short"] = ("buffer", {"I": "data", "O": "control"})
    cells["d"][1]["D"] = "actual"
    graph = _graph(cells)
    found = graph.discover({"data": "input"}, ("clk1", "clk2"))
    default = graph.nearby(found)[1]["steps"]
    alternate = graph.nearby(found, excluded_nets=["control"])[1]["steps"]
    assert [step["instance"] for step in default] == ["short", "ctrl"]
    assert [step["instance"] for step in alternate] == ["first", "second", "ctrl"]


def test_single_registers() -> None:
    """Retain the fixed path through a gate and exclude an unused side branch."""
    graph = _graph(
        {
            "to_capture": ("buffer", {"I": "in", "O": "capture"}),
            "side": ("buffer", {"I": "in", "O": "unused"}),
            "a": ("ff", {"D": "capture", "Q": "out", "CLK": "clk", "RST": "reset"}),
            "b": ("ff", {"D": "out", "Q": "next", "CLK": "clk", "RST": "reset"}),
        }
    )
    found = graph.discover({"in": "input", "out": "output"}, ["clk"], controls=["RST"])
    assert found.direct == {"in": "a", "out": "a"}
    assert found.selected == {"in", "capture", "out", "clk"}
    assert not found.feedthroughs and not found.programmable
    assert graph.nearby(found) == []
    routes = graph.nearby(found, include_direct=True)
    assert [len(r["steps"]) for r in routes] == [1, 0]
    assert routes[0]["steps"][0]["instance"] == "to_capture"
    with pytest.raises(ValueError, match="reaches register control a.RST"):
        graph.discover({"reset": "input"}, ["clk"], controls=["RST"])


def test_feedback_and_filtered_domains() -> None:
    """Propagate every source across routing cycles, stopping at closed storage."""
    cells: Netlist = {
        "left": ("mux", {"A": "i", "B": "right", "Y": "left"}),
        "right": ("mux", {"A": "j", "B": "left", "Y": "right"}),
        "one": ("ff", {"D": "left", "Q": "x", "CLK": "clk"}),
        "two": ("ff", {"D": "right", "Q": "y", "CLK": "clk"}),
        "closed": ("store", {"D": "i", "Q": "static"}),
        "three": ("ff", {"D": "static", "Q": "unused", "CLK": "clk"}),
        "pick": ("mux", {"A": "x", "B": "feedback", "Y": "out"}),
        "return": ("mux", {"A": "y", "B": "out", "Y": "feedback"}),
    }
    graph = _graph(cells)
    data = {"i": "input", "j": "input", "out": "output"}
    found = graph.discover(data, ["clk"])
    assert found.candidates == {pin: ["one", "two"] for pin in data}
    routes = graph.nearby(found)
    assert len(routes) == 6
    reordered = _graph(dict(reversed(cells.items())))
    assert routes == reordered.nearby(reordered.discover(data, ["clk"]))


def test_clock_conflicts() -> None:
    """Reject missing and ambiguous register roots and missing forwarded outputs."""
    graph = _graph(_rows())
    with pytest.raises(ValueError, match="tap2: expected one clock root"):
        graph.discover({}, ["clk1"])
    with pytest.raises(ValueError, match="unknown: expected one clock root"):
        graph.discover({}, ["clk1", "clk2"], forwarded=["unknown"])
    cells = _rows()
    cells["row1"] = ("mux", {"A": "clk1", "B": "clk2", "Y": "tap1"})
    with pytest.raises(ValueError, match="tap1: expected one clock root"):
        _graph(cells).discover({}, ["clk1", "clk2"])


def test_custom_terminal_names() -> None:
    """Use alternative FF terminals and explicit arcs of a multi-output cell."""
    regs = {
        "first": {"X": "in", "Z": "a", "CP": "clk"},
        "second": {"X": "b", "Z": "c", "CP": "clk"},
    }
    cells: Netlist = {k: ("register", v) for k, v in regs.items()}
    cells["pair"] = ("dual", {"I": "a", "J": "c", "O": "out", "P": "other"})
    meta: Directions = {
        "register": {"X": ("input", 0.1), "Z": ("output", 0.0), "CP": ("input", 0.2)},
        "dual": {"I": "input", "J": "input", "O": "output", "P": "output"},
    }
    graph = EndpointGraph(
        cells,
        meta,
        regs,
        register_pins=("X", "Z", "CP"),
        arcs={"dual": [("I", "O"), ("J", "P")]},
    )
    found = graph.discover({"out": "output", "other": "output"}, ["clk"])
    assert found.direct == {"out": "first", "other": "second"}
    with pytest.raises(ValueError, match="Invalid arc"):
        EndpointGraph(cells, meta, regs, arcs={"dual": [("O", "I")]})


def test_malformed_connectivity() -> None:
    """Reject duplicate drivers, broken endpoints, unknown roles and stray pins."""
    cells = _rows()
    cells["extra"] = ("buffer", {"I": "data", "O": "stage"})
    with pytest.raises(ValueError, match="Multiple drivers on stage"):
        _graph(cells)
    del cells["extra"]
    with pytest.raises(ValueError, match="no first register"):
        _graph(cells).discover({"stray": "input"}, ["clk1", "clk2"])
    del cells["a"][1]["CLK"]
    with pytest.raises(ValueError, match="register input a.CLK"):
        _graph(cells)
    cells["a"][1]["clock"] = "clk1"
    with pytest.raises(ValueError, match="Invalid connection a.clock"):
        _graph(cells)

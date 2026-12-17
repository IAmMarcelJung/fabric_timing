"""Check deterministic breadth-first ties and direction-specific exclusions."""

import pytest

from fabric_timing import EndpointGraph
from fabric_timing.programmable.signal_topology import Directions


def _fork() -> EndpointGraph:
    """Build two equal-depth routes to a common capture register.

    Returns
    -------
    EndpointGraph
        Each branch also drives its own register. The first branch in
        instance order drives the last register in lexical order.
    """
    cells = {
        "first": ("buffer", {"I": "din", "O": "left"}),
        "second": ("buffer", {"I": "din", "O": "right"}),
        "join": ("mux", {"A": "left", "B": "right", "Y": "merged"}),
        "z": ("ff", {"D": "left", "Q": "qz", "CLK": "clk"}),
        "a": ("ff", {"D": "right", "Q": "qa", "CLK": "clk"}),
        "m": ("ff", {"D": "merged", "Q": "qm", "CLK": "clk"}),
        "output": ("mux", {"A": "qz", "B": "qa", "Y": "dout"}),
    }
    roles: Directions = {
        "buffer": {"I": "input", "O": "output"},
        "mux": {"A": "input", "B": "input", "Y": "output"},
        "ff": {"D": "input", "Q": "output", "CLK": "input"},
    }
    registers = {name: pins for name, (cell, pins) in cells.items() if cell == "ff"}
    return EndpointGraph(cells, roles, registers)


def test_reconvergent_ties() -> None:
    """Sort tied registers while preserving the original traversal for reconvergence."""
    graph = _fork()
    found = graph.discover({"din": "input"}, ["clk"])
    paths = graph.nearby(found, count=3)
    assert [path["ff"] for path in paths] == ["a", "z", "m"]
    assert [step["instance"] for step in paths[2]["steps"]] == ["first", "join"]


def test_exclusions_are_capture_only() -> None:
    """Block an origin or branch without suppressing launch paths or modifying coverage."""
    graph = _fork()
    found = graph.discover({"din": "input", "dout": "output"}, ["clk"])
    with pytest.raises(ValueError, match="din: exclusions block clock domains"):
        graph.nearby(found, excluded_nets=["din"])
    paths = graph.nearby(found, 3, excluded_nets=["left", "qa", "dout"])
    assert [path["ff"] for path in paths] == ["a", "m", "a", "z"]
    assert [step["instance"] for step in paths[1]["steps"]] == ["second", "join"]
    assert found.candidates == {"din": ["a", "m", "z"], "dout": ["a", "z"]}

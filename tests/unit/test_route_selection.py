"""Verify separation of late path preferences and legal programmable placements."""

from dataclasses import replace
from typing import TypeAlias

import pytest

from fabric_timing import (
    Coverage,
    EndpointGraph,
    EndpointPolicy,
    Endpoints,
    RegisterCell,
    RouteSelector,
    Sampling,
    TileMetadata,
)
from fabric_timing.programmable.signal_topology import Directions

Wires: TypeAlias = dict[str, tuple[str, dict[str, str]]]


def _setup() -> tuple[EndpointGraph, Endpoints, TileMetadata]:
    """Make two clocks, shared FF inputs, a shortcut, and a fixed IO register.

    Returns
    -------
    tuple
        Connected graph, all physical endpoints and owner metadata.
    """
    cells: Wires = {
        "io": ("ff", {"D": "din", "Q": "qio", "CLK": "k"}),
        "direct": ("ff", {"D": "bare", "Q": "fixed", "CLK": "k"}),
        "a1": ("ff", {"D": "tap", "Q": "qa", "CLK": "k"}),
        "a2": ("ff", {"D": "tap", "Q": "qb", "CLK": "k"}),
        "b": ("ff", {"D": "tap", "Q": "qc", "CLK": "k"}),
        "c": ("ff", {"D": "extra", "Q": "qd", "CLK": "k2"}),
        "first": ("buf", {"A": "din", "Y": "via"}),
        "second": ("buf", {"A": "via", "Y": "delay"}),
        "shortcut": ("buf", {"A": "din", "Y": "fast"}),
        "choose": ("mux", {"A": "delay", "B": "fast", "Y": "tap"}),
        "other": ("buf", {"A": "tap", "Y": "extra"}),
        "last": ("mux", {"A": "qa", "B": "qc", "Y": "q"}),
    }
    meta: Directions = {
        "ff": {"D": "input", "Q": "output", "CLK": "input"},
        "buf": {"A": "input", "Y": "output"},
        "mux": {"A": "input", "B": "input", "Y": "output"},
    }
    graph = EndpointGraph(cells, meta, {i: pins for i, (t, pins) in cells.items() if t == "ff"})
    found = graph.discover(
        {"din": "input", "bare": "input", "fixed": "output", "q": "output"},
        ["k", "k2"],
    )
    metadata = TileMetadata(
        cell_owners={
            "io": "edge",
            "direct": "edge",
            "a1": "X1Y2",
            "a2": "X1Y2",
            "b": "X2Y2",
            "c": "X1Y5",
        },
        tile_types={"edge": "pad", "X1Y2": "logic", "X2Y2": "logic", "X1Y5": "logic"},
        port_owners={"din": ("edge",), "q": ("X1Y2",)},
        local_nets={("X1Y2", "route_EN[2]"): "fast", ("edge", "route_EN[2]"): "delay"},
    )
    return graph, found, metadata


def _window() -> Coverage:
    """Place the two data pins near the register cluster with one explicit override.

    Returns
    -------
    Coverage
        Window including two logic tiles and one IO tile.
    """
    return Coverage(
        mode="local",
        max_row_distance=0,
        max_column_distance=1,
        coordinate_pattern=r"X(?P<x>\d+)Y(?P<y>\d+)",
        tile_coordinates={"edge": (1, 2)},
    )


def test_capture_only_and_diversity() -> None:
    """Block a tile-local shortcut without narrowing the independent search."""
    graph, found, metadata = _setup()
    policy = EndpointPolicy(("logic",), True, ("logic:*_EN[2]",))
    settings = Sampling(RegisterCell("ff"), 3, endpoints=policy)
    result = RouteSelector(settings, metadata).select(graph, found)
    assert result.exclusions == {"logic:*_EN[2]": ["fast"]}
    assert result.direct == {"bare": "direct", "fixed": "direct"}
    assert result.candidates == found.candidates and "io" in result.candidates["din"]
    captures = [r for r in result.routes if r["capture"]]
    assert [r["ff"] for r in captures] == ["a1", "b", "c"]
    assert {s["instance"] for s in captures[0]["steps"]} == {"first", "second", "choose"}
    assert result.summary["excluded_pin_clock_pairs"] == 0
    assert {r["ff"] for r in result.routes if not r["capture"]} == {"a1", "b"}


def test_membership_even_on_shared_nets() -> None:
    """Select only allowed registers even when several share a clock and D net."""
    graph, found, metadata = _setup()
    local = replace(
        _window(),
        allowed_tile_types=("logic",),
        max_column_distance=0,
        pin_coordinates={"q": (2, 2)},
    )
    result = RouteSelector(Sampling(RegisterCell("ff"), coverage=local), metadata).select(
        graph, found
    )
    assert result.candidates["q"] == ["b"]
    assert result.candidates["din"] == ["a1", "a2"]
    assert [(r["pin"], r["ff"]) for r in result.routes] == [
        ("din", "a1"),
        ("din", "a2"),
        ("q", "b"),
    ]
    assert result.anchors == {"din": (1, 2), "q": (2, 2)}
    assert result.summary["excluded_pin_clock_pairs"] == 1
    assert len(found.candidates["din"]) == 5
    assert result.direct == {"bare": "direct", "fixed": "direct"}


def test_sample_filter_does_not_remove_domains() -> None:
    """Fail if sampling preferences alone cannot cover all required clocks."""
    graph, found, metadata = _setup()
    policy = EndpointPolicy(eligible_tile_types=("pad",))
    with pytest.raises(ValueError, match="no eligible register.*k2"):
        RouteSelector(Sampling(RegisterCell("ff"), endpoints=policy), metadata).select(graph, found)
    with pytest.raises(ValueError, match="exclusions block.*k2"):
        blocked = EndpointPolicy(exclude_capture_nets=("tap",))
        RouteSelector(Sampling(RegisterCell("ff"), endpoints=blocked), metadata).select(
            graph, found
        )


def test_exclusions_leave_launch_intact() -> None:
    """Ignore blocked nets in the output traversal and preserve singletons."""
    graph, found, metadata = _setup()
    policy = EndpointPolicy(exclude_capture_nets=("qa", "bare"))
    result = RouteSelector(Sampling(RegisterCell("ff"), endpoints=policy), metadata).select(
        graph, found
    )
    assert "a1" in {r["ff"] for r in result.routes if r["pin"] == "q"}
    assert result.direct["bare"] == "direct"


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"mode": "auto"}, "mode"),
        ({"max_row_distance": 1}, "require local"),
        ({"mode": "local"}, "row or column"),
        ({"mode": "local", "max_row_distance": -1}, "nonnegative"),
        ({"mode": "local", "max_row_distance": True}, "nonnegative"),
        ({"mode": "local", "max_row_distance": 1}, "tile_coordinates"),
        ({"mode": "local", "max_row_distance": 1, "coordinate_pattern": "["}, "Invalid"),
        ({"mode": "local", "max_row_distance": 1, "coordinate_pattern": "X.*"}, "named"),
        ({"tile_coordinates": {"a": [0.1, 1]}}, "integer"),
        ({"pin_coordinates": {"p": [0]}}, "integer"),
        ({"max_rows": 1}, "Unknown"),
    ],
)
def test_invalid_scope_settings(kwargs: dict[str, object], message: str) -> None:
    """Reject malformed or ignored placement declarations at parse time."""
    with pytest.raises(ValueError, match=message):
        Coverage.from_dict(kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"eligible_tile_types": "logic"},
        {"eligible_tile_types": ["logic", "logic"]},
        {"prefer_distinct_tiles": 1},
        {"exclude_capture_nets": ["bad:"]},
        {"exclude_capture_nets": [None]},
        {"unused": True},
    ],
)
def test_invalid_selector_settings(kwargs: dict[str, object]) -> None:
    """Reject malformed selector settings rather than broadening the sample."""
    with pytest.raises(ValueError):
        EndpointPolicy.from_dict(kwargs)


def test_placement_validation() -> None:
    """Require real coordinates and unambiguous ownership for inference."""
    graph, found, metadata = _setup()
    settings = Sampling(RegisterCell("ff"), coverage=_window())
    ambiguous = replace(metadata, port_owners={"din": ("edge", "X1Y2")})
    with pytest.raises(ValueError, match="pin_coordinates"):
        RouteSelector(settings, ambiguous).select(graph, found)
    with pytest.raises(ValueError, match="No coordinates"):
        coverage = replace(_window(), coordinate_pattern=None)
        RouteSelector(replace(settings, coverage=coverage), metadata).select(graph, found)
    with pytest.raises(ValueError, match="excludes every"):
        coverage = replace(_window(), pin_coordinates={"q": (20, 100)})
        RouteSelector(replace(settings, coverage=coverage), metadata).select(graph, found)
    with pytest.raises(ValueError, match="Unknown or single-endpoint"):
        coverage = replace(_window(), pin_coordinates={"fixed": (0, 0)})
        RouteSelector(replace(settings, coverage=coverage), metadata).select(graph, found)
    with pytest.raises(ValueError, match="No connected net"):
        policy = EndpointPolicy(exclude_capture_nets=("logic:nonexistent",))
        RouteSelector(replace(settings, endpoints=policy), metadata).select(graph, found)
    with pytest.raises(ValueError, match="Unknown eligible"):
        policy = EndpointPolicy(eligible_tile_types=("typo",))
        RouteSelector(replace(settings, endpoints=policy), metadata).select(graph, found)

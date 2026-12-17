"""Check which selected nets may lack SPEF records in a supplied extraction."""

import pytest

from fabric_timing.configuration.register_cell import RegisterCell
from fabric_timing.programmable.mapped_routes import ProgrammableProvider
from fabric_timing.programmable.route_circuit import RouteCircuit


def _circuit() -> RouteCircuit:
    """Load a register output with an inverter whose output drives nothing.

    Returns
    -------
    RouteCircuit
        One directly connected input, one output port, a driver-only net
        and a net with a receiver but no driver.
    """
    cells = {
        "ff": ("DFF", {"D": "d", "Q": "q", "CLK": "clk"}),
        "load": ("INV", {"A": "q", "Y": "stub"}),
        "drive": ("INV", {"A": "q", "Y": "o"}),
        "sink": ("INV", {"A": "undriven", "Y": "spare"}),
    }
    meta = {
        "DFF": {"D": ("input", 0.001), "Q": ("output", 0.0), "CLK": ("input", 0.001)},
        "INV": {"A": ("input", 0.001), "Y": ("output", 0.0)},
    }
    return RouteCircuit(
        top="top",
        pins={"clk": "input", "d": "input", "o": "output"},
        data={"d": "input"},
        cells=cells,
        meta=meta,
        ffs={"ff": cells["ff"][1]},
        register=RegisterCell("DFF"),
        register_clocks={"ff": "clk"},
        forwarded={},
        selected={"clk", "q", "stub", "o"},
        direct={"d": "ff"},
        candidates={"d": ["ff"]},
        routes=[],
        receiver_cap={},
        input_caps={},
    )


def test_driver_only_net_needs_no_extraction() -> None:
    """Accept a net without receivers or wire, such as a dummy load output."""
    assert ProgrammableProvider._check_missing(_circuit(), {"stub"}, frozenset()) == {"stub"}


@pytest.mark.parametrize("net", ["q", "o", "undriven"])
def test_wired_net_needs_extraction(net: str) -> None:
    """Keep rejecting holes on nets with a receiver or a port, driven or not."""
    with pytest.raises(ValueError, match=f"Missing selected SPEF net {net} "):
        ProgrammableProvider._check_missing(_circuit(), {net}, frozenset())


def test_omitted_extraction_separates_driver_only_nets() -> None:
    """Distinguish unloaded outputs from intentionally ideal signal paths."""
    circuit = _circuit()
    missing = {"stub", "q", "o"}
    assert ProgrammableProvider._check_missing(
        circuit, missing, frozenset(), spef_supplied=False
    ) == {"stub"}
    omitted = frozenset({"ff/Q", "load/A", "drive/A", "drive/Y"})
    assert ProgrammableProvider._check_missing(circuit, missing, omitted) == {"stub"}


def test_ideal_receiver_still_counts_as_a_load() -> None:
    """A missing record for an extracted driver cannot hide behind an ideal receiver."""
    with pytest.raises(ValueError, match="Missing selected SPEF net q at ff/Q"):
        ProgrammableProvider._check_missing(
            _circuit(), {"q", "stub"}, frozenset({"load/A", "drive/A"})
        )


def test_two_output_terminals_are_not_an_open_output() -> None:
    """Require exactly one output when checking an internal stub."""
    circuit = _circuit()
    circuit.cells["sink"][1]["Y"] = "stub"
    with pytest.raises(ValueError, match="Missing selected SPEF net stub"):
        ProgrammableProvider._check_missing(circuit, {"stub"}, frozenset())

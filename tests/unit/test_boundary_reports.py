"""Verify line boundaries and validation in both OpenSTA report formats."""

from pathlib import Path
from unittest.mock import patch

import pytest

from fabric_timing import Corner, Fabric, RegisterCell, RouteCircuit
from fabric_timing.measurement.boundary_probe import BoundaryProbe
from fabric_timing.measurement.opensta import Sta
from fabric_timing.programmable.fixed_boundary import Boundary, forwarded
from tests.support.workspace import Workspace


def test_fixed_samples(tmp_path: Path) -> None:
    """Keep adjacent markers, skip mid-line tags and require both output slews."""
    data = {"d": "input", "q": "output"}
    pins = {"D": "d", "Q": "q", "CP": "clk"}
    circuit = RouteCircuit(
        top="array",
        pins={"clk": "input", **data},
        data=data,
        cells={"reg": ("DFF", pins)},
        meta={},
        ffs={"reg": pins},
        register=RegisterCell("DFF", clock="CP"),
        register_clocks={"reg": "clk"},
        forwarded={},
        selected={"clk", "d", "q"},
        direct={"d": "reg", "q": "reg"},
        candidates={"d": ["reg"], "q": ["reg"]},
        routes=[],
        receiver_cap={},
        input_caps={},
    )
    corner = Corner("typ", (Workspace.typical_lib,))
    boundary = Boundary(circuit, Sta(Workspace.sta, tmp_path), corner, 20)
    report = """FF reg/CP 0.1 0.2 0.03 0.04
Found 0 unannotated drivers.
Found 0 partially unannotated drivers.
ignore FF other/CP 0 0 0 0
ignore DATA unknown min_fall 0.0
DATA d min_rise 0.25
DATA d min_fall 0.15
DATA d max_rise 19.5
DATA d max_fall 19.75
DATA q min_rise 0.2
DATA q min_fall 0.3
DATA q max_rise 0.3
  0.13 0 0.3 ^ q (out)
DATA q max_fall 0.43
  0.17 0 0.43 v q (out)"""
    with patch.object(Sta, "run", return_value=report):
        sample = boundary.measure(0, 0, 0, check_clocks=False)
    assert sample.registers == {"reg": (0.1, 0.2, 0.03, 0.04)}
    assert sample.data["d"]["max_rise"] == 0.5
    assert sample.data["d"]["min_fall"] == -0.15
    assert sample.data["q"]["slew_rise"] == 0.13
    assert sample.data["q"]["slew_fall"] == 0.17
    with patch.object(Sta, "run", return_value=report + " ignored"):
        with pytest.raises(ValueError, match="Missing timing"):
            boundary.measure(0, 0, 0, check_clocks=False)


def test_fixed_clock_samples() -> None:
    """Measure from the proper launch edge and reject inverted clock paths."""
    report = """CLOCK tap max fall
  0.01 0 10.0 v clk (in)
  0.2 0.1 10.5 v tap (out)
CLOCK tap min rise
  0.1 0.1 0.3 ^ tap (out)"""
    assert forwarded(report, 20) == {"tap": {"max_fall": [0.5, 0.2], "min_rise": [0.3, 0.1]}}
    with pytest.raises(ValueError, match="non-inverting"):
        forwarded(report.replace("v tap", "^ tap"), 20)


def test_structural_samples() -> None:
    """Read sparse markers and validate the forwarded edge and indexed source."""
    fabric = Fabric("array", ("clk[1]",), source={"view": "test"}, forwarded={"tap": "clk[1]"})
    report = """TIMING d clk[1] rise min -0.5 0
ignore TIMING q clk[1] rise min 0.5 0
FORWARD tap fall max
  Slew  Delay   Time  Description
----------------------------------
  0.0 0 10.0 v clk[1] (in)
  0.2 0.1 10.5 v tap (out)"""
    assert BoundaryProbe._parse(report, fabric, 20) == {
        ("d", "clk[1]", "rise", "min"): (-0.5, 0.0),
        ("tap", "clk[1]", "fall", "max"): (0.5, 0.2),
    }
    with pytest.raises(ValueError, match="wrong source"):
        BoundaryProbe._parse(report.replace("clk[1] (in)", "clk[2] (in)"), fabric, 20)
    with pytest.raises(ValueError, match="positive-unate"):
        BoundaryProbe._parse(report.replace("v tap", "^ tap"), fabric, 20)
    with pytest.raises(ValueError, match="Duplicate measurement"):
        BoundaryProbe._parse(report + "\nTIMING d clk[1] rise min -0.5 0", fabric, 20)
    with pytest.raises(ValueError, match="Nonfinite measurement"):
        BoundaryProbe._parse(report.replace("-0.5", "nan"), fabric, 20)
    with pytest.raises(ValueError, match="Nonfinite forwarded clock"):
        BoundaryProbe._parse(report.replace("10.5", "inf"), fabric, 20)

"""Test same-pin pulse arithmetic and physical clock propagation.

Synthetic reports isolate endpoint selection and polarity. Small CMOS5L
netlists independently exercise Liberty, inverter and SPEF behavior.
"""

import csv
from dataclasses import replace
from pathlib import Path
from typing import ClassVar

import pytest

from fabric_timing.measurement.clock_pulse import PulseAnalyzer, _analyze
from tests.support.workspace import Workspace


class _Report:
    """Provide two sinks with different limiting pulse polarities."""

    # At A, rise - fall = .05 early, .08 late. At B, it is -.06 and -.02.
    sample: ClassVar[str] = """COUNT 2
FF\tA/CK\t0.2\t0.1\t^\t0.35\t^\t0.48\t0.1\t0.1\tv\t0.30\tv\t0.40
FF\tB/CK\t0.2\t0.1\t^\t0.80\t^\t0.90\t0.1\t0.1\tv\t0.86\tv\t0.92
A/CK (high) 0.20 9.92 9.72 (MET)
A/CK (low) 0.10 10.05 9.95 (MET)
B/CK (high) 0.20 10.02 9.82 (MET)
B/CK (low) 0.10 9.94 9.84 (MET)
PULSE_DONE
"""


def test_same_endpoint_paired_edges() -> None:
    """Keep opening and closing edges on the same sink for each pulse."""
    count, bounds = _analyze(_Report.sample)
    assert count == 2
    assert bounds["high"].pin == "A/CK"
    assert bounds["high"].required_ns == pytest.approx(0.28)
    assert bounds["low"].pin == "B/CK"
    assert bounds["low"].required_ns == pytest.approx(0.16)


@pytest.mark.parametrize(
    "bad",
    [
        _Report.sample.replace("COUNT 2", "COUNT 3"),
        _Report.sample.replace("9.72", "9.62"),
        _Report.sample.replace("B/CK (low)", "B/CK (ignored)"),
        _Report.sample.replace("PULSE_DONE", ""),
        _Report.sample.replace("^\t0.90", "v\t0.90"),
    ],
)
def test_rejects_bad_reports(bad: str) -> None:
    """Reject partial sweeps and inconsistent clock reports.

    Parameters
    ----------
    bad : str
        A synthetic report with one corrupted count, measurement or edge.
    """
    with pytest.raises(ValueError):
        _analyze(bad)


def _design(tmp_path: Path, buffer: str = "assign ci = C;") -> PulseAnalyzer:
    """Write a one-flop CMOS5L wrapper and configure its pulse sweep.

    Parameters
    ----------
    tmp_path : Path
        Temporary test directory.
    buffer : str, optional
        Verilog connection from the clock input to the register clock.

    Returns
    -------
    PulseAnalyzer
        An analyzer using the nominal library and the local OpenSTA binary.
    """
    if not Workspace.sta.is_file():
        pytest.skip("OpenSTA unavailable")
    assert Workspace.typical_lib.is_file(), "Missing bundled nominal CMOS5L standard cells"
    netlist = tmp_path / "direct.v"
    netlist.write_text(
        f"""module direct(C, D, Q);
  input C, D;
  output Q;
  wire ci;
  {buffer}
  sg13cmos5l_dfrbpq_1 ff (.CLK(ci), .D(D), .RESET_B(1'b1), .Q(Q));
endmodule
"""
    )
    return PulseAnalyzer(
        Workspace.sta, (Workspace.typical_lib,), netlist, None, "direct", "C", tmp_path / "pulse"
    )


@pytest.mark.real
def test_direct_clock_reads_liberty_in_requested_order(tmp_path: Path) -> None:
    """Match two known Liberty knots with the sweep order reversed.

    Parameters
    ----------
    tmp_path : Path
        Directory for the direct-clock fixture and OpenSTA outputs.
    """
    analyzer = _design(tmp_path)
    high, low = analyzer.measure((0.51636, 0.0186))
    # First two knots of the CLK pin's min_pulse_width arc, in reverse order.
    assert high == pytest.approx([0.852051, 0.0926208], abs=2e-6)
    assert low == pytest.approx([0.852051, 0.131073], abs=2e-6)


@pytest.mark.real
def test_inverted_clock_swaps_source_polarities(tmp_path: Path) -> None:
    """Check that the inverter swaps the local and source pulse levels.

    Parameters
    ----------
    tmp_path : Path
        Directory for the inverted clock design and witness report.
    """
    analyzer = _design(tmp_path, "sg13cmos5l_inv_1 cb (.A(C), .Y(ci));")
    analyzer.measure((0.25,))
    with (analyzer.work / "witnesses.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    assert [(r["source"], r["local"]) for r in rows] == [("high", "low"), ("low", "high")]
    for row in rows:
        assert float(row["native_ns"]) == pytest.approx(float(row["required_ns"]), abs=1e-5)


@pytest.mark.real
def test_wire_slew_changes_local_check_and_missing_clock_rc_is_rejected(tmp_path: Path) -> None:
    """Confirm clock RC changes widths and that stale annotations cannot mask lost RC.

    Parameters
    ----------
    tmp_path : Path
        Isolated directory containing the two successive SPEF revisions.
    """
    analyzer = _design(tmp_path)
    spef = tmp_path / "direct.spef"
    spef.write_text(
        """*SPEF "IEEE 1481-1999"
*DESIGN "direct"
*DATE "test"
*VENDOR "test"
*PROGRAM "test"
*VERSION "1"
*DESIGN_FLOW "PIN_CAP NONE"
*DIVIDER /
*DELIMITER :
*BUS_DELIMITER []
*T_UNIT 1 NS
*C_UNIT 1 PF
*R_UNIT 1 OHM
*L_UNIT 1 HENRY
*NAME_MAP
*1 C
*D_NET *1 0.15
*CONN
*P C I
*I ff:CLK I
*CAP
1 C 0.075
2 ff:CLK 0.075
*RES
1 C ff:CLK 700
*END
"""
    )
    analyzer = replace(analyzer, spef=spef)
    high, low = analyzer.measure((0.0186,))
    assert high[0] == pytest.approx(0.208303, abs=1e-5)
    assert low[0] == pytest.approx(0.240901, abs=1e-5)
    # Only the D net remains annotated. A clean process must detect missing C.
    text = spef.read_text()
    spef.write_text(text.replace(" C", " D").replace("ff:CLK", "ff:D"))
    with pytest.raises(ValueError, match="missing clock drivers"):
        analyzer.measure((0.0186,))

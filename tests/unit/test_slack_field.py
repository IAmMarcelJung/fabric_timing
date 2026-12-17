"""Check the field lookup before the OpenSTA slack label."""

import pytest

from fabric_timing.programmable.isolated_routes import _slack_field


def _report() -> str:
    """Build a shortened OpenSTA path report with the trailing slack line.

    Returns
    -------
    str
        One expanded path as the route sweep receives it.
    """
    return """Startpoint: din3 (input port clocked by c3)
Endpoint: ff3 (rising edge-triggered flip-flop clocked by c3)
Path Group: c3
Path Type: max

   Delay     Time   Description
---------------------------------------------------------
   0.250    0.250 v din3 (in)
   0.112    0.362 ^ g3_0/Y (sg13cmos5l_inv_1)
            2.937   data required time
           -0.362   data arrival time
---------------------------------------------------------
            2.575   slack (MET)
"""


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (_report(), "2.575"),
        ("-0.5 slack (VIOLATED)", "-0.5"),
        ("slack (MET) first\n  2.0 slack (MET)", "2.0"),
        ("x\nslack (MET)", "x"),
        ("abcslack (MET)  3 slack (MET)", "3"),
        ("abcslack (MET)", None),
        ("   slack (MET)", None),
        ("", None),
        ("a slack (MET)", "a"),
        ("1.0\t \n  slack (MET) 2.0 slack (MET)", "1.0"),
        ("1.0\u2003slack (MET)", "1.0"),
    ],
)
def test_slack_field(text: str, expected: str | None) -> None:
    """Return the field before the first label preceded by whitespace and a field."""
    assert _slack_field(text) == expected

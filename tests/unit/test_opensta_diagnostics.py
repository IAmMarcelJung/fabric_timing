"""Verify diagnostic precedence and line boundaries in OpenSTA output."""

import pytest

from fabric_timing.measurement.opensta import _diagnostic


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Error: no input\ncontinued", "Error: no input"),
        ("Warning: first\nFatal failure\nError: later", "Fatal failure"),
        ("[WARNING STA-1] first\n[ERROR STA-2] second", "[ERROR STA-2] second"),
        ("\n\n[WARNING STA-4] missing pin\n", "[WARNING STA-4] missing pin"),
        ("report\nWarning: last", "Warning: last"),
        ("Warning: first\n[WARNING] later", "Warning: first"),
        ("  Fatal failure\nnet ErrorFlag\ncell [WARNING] text", None),
        ("", None),
    ],
)
def test_diagnostic(text: str, expected: str | None) -> None:
    """Prefer the first error to any warning, including on the very first line."""
    assert _diagnostic(text, allow_warnings=False) == expected
    if expected and expected.startswith(("Warning", "[WARNING")):
        expected = None
    assert _diagnostic(text, allow_warnings=True) == expected

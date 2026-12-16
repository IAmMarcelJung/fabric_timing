"""Exercise the external OWAS configuration example using the pinned RTL."""

from pathlib import Path

import pytest

from examples.owas.configuration.check_protocol import check, inputs, unpack


def test_bundled_rtl(tmp_path: Path) -> None:
    """Check all eleven bundled files independently of the simulator.

    Parameters
    ----------
    tmp_path : Path
        Temporary copy of the bundled sources for integrity checks.
    """
    folder = unpack(tmp_path)
    sources = inputs(folder)
    assert len(set(sources)) == 11
    assert all(p.is_relative_to(folder) for p in sources)
    sources[0].write_bytes(b"modified")
    with pytest.raises(ValueError, match="differs from the pinned"):
        inputs(folder)


@pytest.mark.real
def test_config_protocol(tmp_path: Path) -> None:
    """Check transient and final frame writes in both configuration modes.

    Parameters
    ----------
    tmp_path : Path
        Temporary build directory for the Verilator testbench.
    """
    try:
        report = check(temp=tmp_path)
    except FileNotFoundError as exc:
        pytest.skip(str(exc))
    rows = [tuple(row.split()) for row in report.splitlines() if row[:2] in {"0 ", "1 "}]
    # The second trial changes just the header spacing. A temporary Q1 change
    # is distinct from a failure of the final programmed state.
    expected = [
        (mode, *row.split())
        for mode in ("0", "1")
        for row in (
            "2 2 110 01/10/00 011 59 10",
            "2 5 110 01/01/00 000 59 10",
            "5 5 110 01/01/00 000 59 10",
        )
    ]
    assert rows == expected, report

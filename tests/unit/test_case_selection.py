"""Validate static mode selection before launching the timing engine."""

import json
import sys
from pathlib import Path

import pytest

from fabric_timing import Project
from fabric_timing.cli import main
from fabric_timing.configuration.case_analysis import CaseAnalysis


@pytest.fixture
def configuration(tmp_path: Path) -> Path:
    """Write a portable project whose placeholder files never reach OpenSTA.

    Parameters
    ----------
    tmp_path : Path
        Directory for the JSON fixture.

    Returns
    -------
    Path
        Project with one shared enable and two alternative mux settings.
    """
    config = tmp_path / "input.json"
    config.write_text(
        json.dumps(
            {
                "sta": sys.executable,
                "fabric": {
                    "top": "test_core",
                    "netlist": __file__,
                    "clocks": ["clk"],
                    "static": ["en", "sel[0]", "sel[1]"],
                    "case_analysis": {"en": 1},
                },
                "corners": {"nominal": {"libraries": [__file__]}},
                "modes": {"first": {"sel[0]": 0}, "second": {"sel[0]": 1}},
            }
        )
    )
    return config


def test_independent_modes(configuration: Path) -> None:
    """Ensure mode selection and extra pins do not leak across project loads."""
    first = Project.load(configuration, mode="first", cases={"sel[1]": 1})
    second = Project.load(configuration, mode="second")
    assert first.fabric.case_analysis == {"en": 1, "sel[0]": 0, "sel[1]": 1}
    assert second.fabric.case_analysis == {"en": 1, "sel[0]": 1}


@pytest.mark.parametrize("value", [2, -1, 0.0, True, "0", None])
def test_invalid_json_level(configuration: Path, value: object) -> None:
    """Reject implicit type conversions in any declared mode."""
    content = json.loads(configuration.read_text())
    content["modes"]["first"]["sel[0]"] = value
    configuration.write_text(json.dumps(content))
    with pytest.raises(ValueError, match="0 or 1"):
        Project.load(configuration, mode="first")


@pytest.mark.parametrize("entry", ["sel", "sel=2", "=1", "sel[*]=0", "sel=1=0", "sel;exit=1"])
def test_bad_cli_case(entry: str) -> None:
    """Reject malformed values, wildcard indices and Tcl syntax."""
    with pytest.raises(ValueError):
        CaseAnalysis.parse([entry])


@pytest.mark.parametrize(
    ("arguments", "reason"),
    [
        ([], "Choose a mode"),
        (["--mode", "absent"], "Choose a mode"),
        (["--mode", "first", "--mode", "second"], "one --mode"),
        (["--mode", "first", "--case", "en=0"], "Conflicting"),
        (["--mode", "first", "--case", "sel[0]=1"], "Conflicting"),
        (["--mode", "second", "--case", "clk=0"], "static pins"),
        (["--mode", "first", "--case", "en=1", "--case", "en=1"], "Duplicate"),
    ],
)
def test_invalid_cases_leave_no_release(
    configuration: Path,
    arguments: list[str],
    reason: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Report ambiguous pin assignments before creating an output directory."""
    output = configuration.parent / "release"
    with pytest.raises(SystemExit) as failure:
        main([str(configuration), "-o", str(output), *arguments])
    assert failure.value.code == 2
    assert reason in capsys.readouterr().err
    assert not output.exists()

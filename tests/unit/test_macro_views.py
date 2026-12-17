"""Validate child identities, paths, corner consistency and selection rules."""

import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from fabric_timing import Characterizer, Corner, Fabric, Hierarchical, Macro, Project
from fabric_timing.hierarchical.child_views import constraints
from tests.support.workspace import Workspace


def _macro(tmp_path: Path) -> Macro:
    """Make a single-cell library and a sibling companion in a path with spaces.

    Parameters
    ----------
    tmp_path : Path
        Root of the temporary project.

    Returns
    -------
    Macro
        Checked file references. This fixture is never passed to a Tcl interpreter.
    """
    folder = tmp_path / "child views"
    folder.mkdir()
    library = folder / "leaf.lib"
    library.write_text('library (leaf_lib) { /* cell(fake) {} */ cell ("leaf") {} }')
    script = folder / "minimum.sdc"
    script.write_text('error "Project loading must never execute this file"')
    return Macro(library, script)


def test_relative_macro_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Resolve children relative to JSON regardless of the current directory."""
    child = _macro(tmp_path)
    assert child.sdc is not None
    data = {
        "fabric": {"top": "parent", "clocks": ["clk"], "netlist": "parent.v"},
        "corners": {
            "slow": {
                "libraries": [str(Workspace.typical_lib)],
                "macros": {
                    "core/row[1].bank": {
                        "liberty": "child views/leaf.lib",
                        "sdc": "child views/minimum.sdc",
                        "view": "ss",
                    }
                },
            }
        },
    }
    (tmp_path / "parent.v").touch()
    path = tmp_path / "project.json"
    path.write_text(json.dumps(data))
    monkeypatch.chdir(child.sdc.parent)
    project = Project.load(path, sta=Path(sys.executable))
    view = project.corners[0]
    assert project.clock_tree is True
    assert view.macros["core/row[1].bank"] == replace(child, view="ss")
    assert str(child.sdc) in constraints(view)
    assert isinstance(Characterizer(project).provider, Hierarchical)
    assert not replace(project, clock_tree=False).clock_tree


@pytest.mark.parametrize("name", ["", "top/*", "a[?]", "../data", "x;exit", "u}", "u//v"])
def test_nonliteral_instance_paths(tmp_path: Path, name: str) -> None:
    """Refuse wildcards and Tcl syntax in instance names."""
    with pytest.raises(ValueError, match="literal macro instance"):
        Corner("typ", (Workspace.typical_lib,), macros={name: _macro(tmp_path)})


def test_reference_and_corner_identity(tmp_path: Path) -> None:
    """Reject ambiguous cell names, conflicting definitions and missing instances."""
    one = _macro(tmp_path)
    multi = tmp_path / "multi.lib"
    multi.write_text("library(L) { cell(leaf) {} cell(other) {} }")
    with pytest.raises(ValueError, match="Specify the child cell"):
        Macro(multi)
    with pytest.raises(ValueError, match="absent"):
        Macro(multi, cell="absent")
    with pytest.raises(ValueError, match="requires a companion"):
        Macro(one.liberty, view="typ")
    two = Macro(multi, cell="leaf")
    libraries = (Workspace.typical_lib,)
    with pytest.raises(ValueError, match="Conflicting"):
        Corner("typ", libraries, macros={"a": one, "b": two})
    with pytest.raises(ValueError, match="Duplicate child definitions"):
        Corner("typ", (*libraries, multi), macros={"a": one})
    with pytest.raises(ValueError, match="Duplicate child definitions"):
        Corner("typ", libraries, macros={"a": one, "b": Macro(multi, cell="other")})
    Corner("typ", (*libraries, one.liberty), macros={"a": one})
    corner = Corner("typ", libraries, macros={"a": one})
    parent = Fabric("fabric", ("clk",), Workspace.examples / "array/fabric.v")
    with pytest.raises(ValueError, match="Inconsistent child"):
        Project(parent, (corner, Corner("slow", libraries)), Path(sys.executable))

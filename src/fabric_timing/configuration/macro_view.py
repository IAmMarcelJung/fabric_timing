"""Describe one hard macro view at a specific instance and process corner."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from fabric_timing.configuration.inputs import file, identifier, optional_path
from fabric_timing.tiles.view_io import load


def _cell_names(path: Path) -> list[str]:
    """Find cell definitions without parsing large delay tables.

    Parameters
    ----------
    path : Path
        Plain or compressed Liberty file.

    Returns
    -------
    list of str
        Cell identifiers in file order, including duplicates.
    """
    text = re.sub(r"/\*.*?\*/|//[^\n]*", "", load(path), flags=re.S)
    return re.findall(r'\bcell\s*\(\s*"?([\w$]+)"?\s*\)\s*\{', text)


@dataclass(frozen=True)
class Macro:
    """Bind one child Liberty and its optional trusted minimum-delay script.

    Parameters
    ----------
    liberty : Path
        Timing library for this corner, including the child's internal RC.
    sdc : Path or None, optional
        Companion Tcl script to source after linking. Omission uses Liberty
        timing for both modes without any minimum-delay overrides.
    cell : str or None, optional
        Expected reference cell. Inferred for a single-cell library.
    view : str or None, optional
        Child corner name in its SDC if different from the parent name.
    """

    liberty: Path
    sdc: Path | None = None
    cell: str | None = None
    view: str | None = None

    def __post_init__(self) -> None:
        """Resolve the files and require an unambiguous cell identity."""
        path = file(self.liberty)
        object.__setattr__(self, "liberty", path)
        if self.sdc is not None:
            object.__setattr__(self, "sdc", file(self.sdc))
        if self.view is not None:
            identifier(self.view)
            if self.sdc is None:
                raise ValueError("A child view mapping requires a companion SDC")
        names = _cell_names(path)
        name = self.cell
        if name is None:
            if len(names) != 1:
                raise ValueError(f"Specify the child cell for {path.name}")
            name = names[0]
        if names.count(identifier(name)) != 1:
            raise ValueError(f"Expected exactly one {name} definition in {path.name}")
        object.__setattr__(self, "cell", name)

    @classmethod
    def from_dict(cls, data: dict[str, str], root: Path) -> Macro:
        """Resolve a JSON macro entry relative to the project.

        Parameters
        ----------
        data : dict
            Child view fields for one instance.
        root : Path
            Project directory.

        Returns
        -------
        Macro
            Checked input with absolute paths and an explicit cell name.
        """
        if not isinstance(data, dict) or not data.get("liberty"):
            raise ValueError("Every macro needs a liberty file")
        fields = data.copy()
        return cls(
            root / fields.pop("liberty"),
            optional_path(root, fields.pop("sdc", None)),
            **fields,
        )


def validate_macros(macros: dict[str, Macro], linked: tuple[Path, ...]) -> None:
    """Reject ambiguous Tcl selectors and conflicting physical views.

    Parameters
    ----------
    macros : dict
        Child views keyed by literal instance path after linking.
    linked : tuple of Path
        Libraries already selected for the parent at this corner.
    """
    libraries: dict[str, Path] = {}
    for path, macro in macros.items():
        if not isinstance(macro, Macro) or macro.cell is None:
            raise ValueError(f"Expected a Macro for {path}")
        if not path or any(
            not re.fullmatch(r"[a-zA-Z_][\w$.]*(?:\[\d+\][\w$.]*)*", part)
            for part in path.split("/")
        ):
            raise ValueError(f"Expected a literal macro instance path, got {path!r}")
        if libraries.setdefault(macro.cell, macro.liberty) != macro.liberty:
            raise ValueError(f"Conflicting libraries for child cell {macro.cell}")
    if not libraries:
        return
    # OpenSTA can silently bind the first definition. Include multi-cell
    # child files here since they can also redefine a different child.
    for library in dict.fromkeys((*linked, *libraries.values())):
        other = {name for name, owner in libraries.items() if owner != library}
        if other and (duplicates := other.intersection(_cell_names(library))):
            raise ValueError(f"Duplicate child definitions in {library}: {sorted(duplicates)}")

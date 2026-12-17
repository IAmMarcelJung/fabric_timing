"""Validate characterization inputs shared by the API and command line.

The JSON loader resolves paths relative to its file before constructing
the same objects as the Python API. Times use ns and loads use pF.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from fabric_timing.configuration.case_analysis import CaseAnalysis
from fabric_timing.configuration.fabric_spec import Fabric as Fabric
from fabric_timing.configuration.inputs import file, identifier, optional_path, resolve_sta
from fabric_timing.configuration.macro_view import Macro, validate_macros
from fabric_timing.configuration.route_settings import Sampling


@dataclass(frozen=True)
class Grid:
    """Define the three strictly increasing axes of a timing sweep.

    Parameters
    ----------
    clock : tuple of float
        Input clock transition times in ns, starting at zero.
    data : tuple of float
        Data transition times in ns for input constraints.
    loads : tuple of float
        Capacitive loads in pF for output timing.
    """

    clock: tuple[float, ...] = (0.0, 0.02, 0.1, 0.25, 0.5, 0.8, 1.0, 1.2)
    data: tuple[float, ...] = (0.0, 0.02, 0.1, 0.25, 0.5, 0.8)
    loads: tuple[float, ...] = (0.0, 0.005, 0.02, 0.05, 0.1, 0.2)

    def __post_init__(self) -> None:
        """Normalize JSON arrays and reject unusable interpolation axes."""
        for name in ("clock", "data", "loads"):
            axis = tuple(map(float, getattr(self, name)))
            if (
                len(axis) < 2
                or axis[0] != 0
                or not all(map(math.isfinite, axis))
                or sorted(set(axis)) != list(axis)
            ):
                raise ValueError(f"Grid {name} must increase strictly from zero")
            object.__setattr__(self, name, axis)

    def points(self) -> Iterator[tuple[int, int, float, float, float]]:
        """Pair independent data and load sweeps at each clock slew.

        Yields
        ------
        tuple of int, int, float, float, float
            Clock index, shared column index, clock slew, data slew and load.
            The shorter axis repeats its final point. Consumers only record
            samples whose column falls within the corresponding table.
        """
        for i, clk in enumerate(self.clock):
            for j in range(max(len(self.data), len(self.loads))):
                yield (
                    i,
                    j,
                    clk,
                    self.data[min(j, len(self.data) - 1)],
                    self.loads[min(j, len(self.loads) - 1)],
                )


@dataclass(frozen=True)
class Corner:
    """Select timing libraries, guard band and optional RC overrides.

    Parameters
    ----------
    name : str
        Unique view name used for output paths.
    libraries : tuple of Path
        Liberty inputs for this operating condition.
    margin_ns : float, optional
        Nonnegative time margin in ns.
    aliases : tuple of str, optional
        Additional names recognized by the multi-corner SDC loader.
    spef : Path or None, optional
        Top-level parasitics overriding the fabric default.
    tile_spefs : dict of str to Path, optional
        Parasitic overrides keyed by tile type.
    macros : dict of str to Macro, optional
        Child timing views keyed by literal instance path in the linked parent.
    """

    name: str
    libraries: tuple[Path, ...]
    margin_ns: float = 0.0
    aliases: tuple[str, ...] = ()
    spef: Path | None = None
    tile_spefs: dict[str, Path] = field(default_factory=dict)
    macros: dict[str, Macro] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Resolve input files and protect reserved output directories."""
        identifier(self.name)
        if self.name in {"reports", "release", "readback"}:
            raise ValueError(f"Reserved corner directory {self.name}")
        if not self.libraries or not math.isfinite(self.margin_ns) or self.margin_ns < 0:
            raise ValueError("Supply at least one library and a finite nonnegative margin")
        for alias in self.aliases:
            identifier(alias)
        object.__setattr__(self, "libraries", tuple(file(p) for p in self.libraries))
        object.__setattr__(self, "aliases", tuple(self.aliases))
        if self.spef is not None:
            object.__setattr__(self, "spef", file(self.spef))
        object.__setattr__(self, "tile_spefs", {k: file(v) for k, v in self.tile_spefs.items()})
        validate_macros(self.macros, self.libraries)
        object.__setattr__(self, "macros", dict(self.macros))


@dataclass(frozen=True)
class Project:
    """Collect all inputs needed to generate a consistent set of corner views.

    Parameters
    ----------
    fabric : Fabric
        Interface and measurement inputs shared across corners.
    corners : tuple of Corner
        Views to generate, in publication order.
    sta : Path
        Executable OpenSTA binary.
    grid : Grid, optional
        Sampling axes for all corners.
    max_transition_ns : float, optional
        Output slew threshold for deriving per-pin load limits.
    period_ns : float, optional
        Reference clock period in ns.
    pulse : bool, optional
        Measure minimum high and low clock pulse widths.
    clock_tree : bool or None, optional
        Include clock insertion delay tables. By default enable them for
        parents with hard macros and omit them for other projects.
    instance_variable : str, optional
        Tcl variable selecting the macro instance.
    mapping_variable : str, optional
        Tcl variable mapping analysis corners to generated views.
    mode : str or None, optional
        Selected configuration label for the release manifest.
    use_spef : bool, optional
        Set false to request ideal wires for all views. The JSON loader then
        disregards SPEF paths before checking for files.
    sampling : Sampling or None, optional
        Explicitly request a sampled, registered-only model. Defaults to
        structural timing with active bypass rejection.
    """

    fabric: Fabric
    corners: tuple[Corner, ...]
    sta: Path
    grid: Grid = field(default_factory=Grid)
    max_transition_ns: float = 0.8
    period_ns: float = 20.0
    pulse: bool = True
    clock_tree: bool | None = None
    instance_variable: str = "FABRIC_INSTANCE"
    mapping_variable: str = "FABRIC_CORNER_MAP"
    mode: str | None = None
    use_spef: bool = True
    sampling: Sampling | None = None

    def __post_init__(self) -> None:
        """Validate runtime settings and require unambiguous corner names."""
        object.__setattr__(self, "sta", file(self.sta))
        identifier(self.instance_variable)
        identifier(self.mapping_variable)
        if self.mode is not None:
            identifier(self.mode)
            if not self.fabric.case_analysis:
                raise ValueError("A named mode requires static assignments")
        if not os.access(self.sta, os.X_OK):
            raise ValueError("OpenSTA is not executable")
        if self.clock_tree is None:
            object.__setattr__(self, "clock_tree", bool(self.corners and self.corners[0].macros))
        if any(type(x) is not bool for x in (self.pulse, self.clock_tree, self.use_spef)):
            raise ValueError("pulse, clock_tree and use_spef must be boolean")
        if not self.use_spef:
            fabric = replace(
                self.fabric,
                spef=None,
                tiles={name: (netlist, None) for name, (netlist, _) in self.fabric.tiles.items()},
            )
            corners = tuple(replace(view, spef=None, tile_spefs={}) for view in self.corners)
            object.__setattr__(self, "fabric", fabric)
            object.__setattr__(self, "corners", corners)
        if self.sampling is not None:
            if self.fabric.source is not None or not isinstance(self.sampling, Sampling):
                raise ValueError("Sampling requires a mapped structural fabric")
            if self.fabric.case_analysis:
                raise ValueError("Use structural timing for case analysis or a configured netlist")
        if not self.corners:
            raise ValueError("No corners")
        children = {name: m.cell for name, m in self.corners[0].macros.items()}
        if children or self.fabric.resets or self.fabric.mixed_resets or self.fabric.feedthroughs:
            if self.fabric.source is not None or self.sampling:
                raise ValueError("Macros, reset checks and feedthroughs require structural timing")
        if not all(math.isfinite(x) and x > 0 for x in (self.max_transition_ns, self.period_ns)):
            raise ValueError("Invalid period or maximum transition")
        seen: set[str] = set()
        for corner in self.corners:
            if {n: m.cell for n, m in corner.macros.items()} != children:
                raise ValueError(f"Inconsistent child macro instances or cells in {corner.name}")
            keys = {x.lower() for x in (corner.name, *corner.aliases)}
            if keys & seen:
                raise ValueError(f"Ambiguous corner aliases {keys & seen}")
            seen |= keys
            if self.fabric.source is None:
                if set(corner.tile_spefs) - self.fabric.tiles.keys():
                    raise ValueError("Corner overrides unknown tile SPEFs")

    @classmethod
    def load(
        cls,
        path: Path | str,
        *,
        sta: Path | None = None,
        mode: str | None = None,
        cases: Mapping[str, int] | None = None,
        use_spef: bool | None = None,
    ) -> Project:
        """Load a JSON project with file-relative input paths.

        Parameters
        ----------
        path : Path or str
            Project JSON file.
        sta : Path or None, optional
            Executable override. Subsequent choices are the STA environment
            variable, the JSON setting and finally sta on PATH.
        mode : str or None, optional
            Select one named entry from the project's modes.
        cases : mapping of str to int or None, optional
            Additional static input levels for this run.
        use_spef : bool or None, optional
            Override the project setting. False skips top and tile RC inputs
            including all corner overrides, even when the files are absent.

        Returns
        -------
        Project
            Validated configuration with resolved input paths.
        """
        cfg = file(path)
        root = cfg.parent
        obj = json.loads(cfg.read_text())

        configured_rc = obj.pop("use_spef", True)
        if use_spef is None:
            use_spef = configured_rc
        if type(use_spef) is not bool:
            raise ValueError("use_spef must be boolean")
        data = obj.pop("fabric")
        if not use_spef:
            data.pop("spef", None)
            data["tile_rc"] = None
            data["require_tile_spef"] = False
            for tile in data.get("tiles", {}).values():
                tile.pop("spef", None)
            for view in obj["corners"].values():
                view.pop("spef", None)
                view.pop("tile_spefs", None)
        selection = CaseAnalysis.select(
            data.get("static", ()),
            data.pop("case_analysis", {}),
            obj.pop("modes", {}),
            mode,
            cases,
        )
        if "source" in data:
            data["source"] = {
                k: str((root / v).resolve()) for k, v in data["source"].items() if v is not None
            }
        fabric = Fabric(
            case_analysis=selection.levels,
            netlist=optional_path(root, data.pop("netlist", None)),
            tile_dir=optional_path(root, data.pop("tile_dir", None)),
            spef=optional_path(root, data.pop("spef", None)),
            tiles={
                t: (root / x["netlist"], optional_path(root, x.get("spef")))
                for t, x in data.pop("tiles", {}).items()
            },
            **data,
        )
        corners = tuple(
            Corner(
                name=name,
                libraries=tuple(root / x for x in view.pop("libraries")),
                spef=optional_path(root, view.pop("spef", None)),
                tile_spefs={k: root / v for k, v in view.pop("tile_spefs", {}).items()},
                macros={
                    instance: Macro.from_dict(data, root)
                    for instance, data in view.pop("macros", {}).items()
                },
                **view,
            )
            for name, view in obj.pop("corners").items()
        )
        configured = optional_path(root, obj.pop("sta", None))
        sampling = obj.pop("sampling", None)
        return cls(
            fabric,
            corners,
            resolve_sta(sta, configured),
            use_spef=use_spef,
            sampling=Sampling.from_dict(**sampling) if sampling is not None else None,
            grid=Grid(**obj.pop("grid", {})),
            mode=selection.name,
            **obj,
        )

"""Validate characterization inputs shared by the API and command line.

The JSON loader resolves paths relative to its file before constructing
the same objects as the Python API. Times use ns and loads use pF.
"""

from __future__ import annotations

import json
import math
import os
import shutil
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from fabric_timing.configuration.case_analysis import CaseAnalysis
from fabric_timing.configuration.inputs import file, identifier, optional_path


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
    """

    name: str
    libraries: tuple[Path, ...]
    margin_ns: float = 0.0
    aliases: tuple[str, ...] = ()
    spef: Path | None = None
    tile_spefs: dict[str, Path] = field(default_factory=dict)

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


@dataclass(frozen=True)
class Fabric:
    """Describe macro pins and the source of the timing measurements.

    Parameters
    ----------
    top : str
        Macro name in the generated Liberty.
    clocks : tuple of str
        Distinct input clock pins.
    netlist : Path or None, optional
        Structural Verilog for the built-in provider.
    spef : Path or None, optional
        Default top-level parasitics.
    tiles : dict, optional
        Tile types mapped to netlist and optional SPEF pairs.
    static : tuple of str, optional
        Pins excluded from synchronous timing.
    forwarded : dict of str to str, optional
        Output clocks mapped to their input clocks.
    area : float or None, optional
        Positive macro area for Liberty.
    power : tuple of str or None, optional
        Supply and ground pin names, in that order.
    source : dict of str to str or None, optional
        Named input paths for an external provider.
    case_analysis : dict of str to int, optional
        Static pins held at logic zero or one during measurement.
    """

    top: str
    clocks: tuple[str, ...]
    netlist: Path | None = None
    spef: Path | None = None
    tiles: dict[str, tuple[Path, Path | None]] = field(default_factory=dict)
    static: tuple[str, ...] = ()
    forwarded: dict[str, str] = field(default_factory=dict)
    area: float | None = None
    power: tuple[str, str] | None = None
    source: dict[str, str] | None = None
    case_analysis: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Normalize pin lists and enforce mutually exclusive source modes."""
        identifier(self.top)
        for key in ("clocks", "static", "power"):
            names = getattr(self, key)
            if isinstance(names, str):
                raise ValueError(f"{key} must be a sequence of pin names")
            if names is not None:
                object.__setattr__(self, key, tuple(names))
        self._validate_pins()
        self._resolve_inputs()

    def _validate_pins(self) -> None:
        """Check pin roles, clock references and physical attributes."""
        CaseAnalysis.validate(self.case_analysis, self.static)
        if not self.clocks or len(set(self.clocks)) != len(self.clocks):
            raise ValueError("Supply distinct clock pin names")
        if self.area is not None and (not math.isfinite(self.area) or self.area <= 0):
            raise ValueError("Area must be positive")
        if self.power is not None and (len(self.power) != 2 or len(set(self.power)) != 2):
            raise ValueError("Provide two distinct supply pin names")
        for name in (*self.clocks, *self.forwarded, *self.static, *(self.power or ())):
            identifier(name, bus=True)
        if not set(self.forwarded.values()) <= set(self.clocks):
            raise ValueError("Unknown source of a forwarded clock")
        if len(set(self.clocks) | set(self.static) | set(self.forwarded)) != (
            len(self.clocks) + len(self.static) + len(self.forwarded)
        ):
            raise ValueError("Overlapping clock, forwarded or static roles")

    def _resolve_inputs(self) -> None:
        """Resolve structural file paths or leave external inputs to the provider."""
        if self.source is not None:
            if self.netlist or self.spef or self.tiles:
                raise ValueError("Provide either an external source or a structural netlist")
            return
        if not self.netlist:
            raise ValueError("Missing structural netlist")
        object.__setattr__(self, "netlist", file(self.netlist))
        if self.spef:
            object.__setattr__(self, "spef", file(self.spef))
        object.__setattr__(
            self,
            "tiles",
            {identifier(t): (file(p), file(s) if s else None) for t, (p, s) in self.tiles.items()},
        )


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
    clock_tree : bool, optional
        Include clock insertion delay tables.
    instance_variable : str, optional
        Tcl variable selecting the macro instance.
    mapping_variable : str, optional
        Tcl variable mapping analysis corners to generated views.
    mode : str or None, optional
        Selected configuration label for the release manifest.
    """

    fabric: Fabric
    corners: tuple[Corner, ...]
    sta: Path
    grid: Grid = field(default_factory=Grid)
    max_transition_ns: float = 0.8
    period_ns: float = 20.0
    pulse: bool = True
    clock_tree: bool = False
    instance_variable: str = "FABRIC_INSTANCE"
    mapping_variable: str = "FABRIC_CORNER_MAP"
    mode: str | None = None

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
        if any(type(x) is not bool for x in (self.pulse, self.clock_tree)):
            raise ValueError("pulse and clock_tree must be boolean")
        if not self.corners:
            raise ValueError("No corners")
        if not all(math.isfinite(x) and x > 0 for x in (self.max_transition_ns, self.period_ns)):
            raise ValueError("Invalid period or maximum transition")
        seen: set[str] = set()
        for corner in self.corners:
            keys = {x.lower() for x in (corner.name, *corner.aliases)}
            if keys & seen:
                raise ValueError(f"Ambiguous corner aliases {keys & seen}")
            seen |= keys
            if self.fabric.source is None:
                if set(corner.tile_spefs) - self.fabric.tiles.keys():
                    raise ValueError("Corner overrides unknown tile SPEFs")
            elif corner.tile_spefs:
                raise ValueError("Set tile_spefs in the external source definition")

    @classmethod
    def load(
        cls,
        path: Path | str,
        *,
        sta: Path | None = None,
        mode: str | None = None,
        cases: Mapping[str, int] | None = None,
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

        Returns
        -------
        Project
            Validated configuration with resolved input paths.
        """
        cfg = file(path)
        root = cfg.parent
        obj = json.loads(cfg.read_text())

        data = obj.pop("fabric")
        selection = CaseAnalysis.select(
            data.get("static", ()),
            data.pop("case_analysis", {}),
            obj.pop("modes", {}),
            mode,
            cases,
        )
        if "source" in data:
            data["source"] = {k: str((root / v).resolve()) for k, v in data["source"].items()}
        fabric = Fabric(
            case_analysis=selection.levels,
            netlist=optional_path(root, data.pop("netlist", None)),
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
                **view,
            )
            for name, view in obj.pop("corners").items()
        )
        configured = optional_path(root, obj.pop("sta", None))
        executable = sta or os.environ.get("STA") or configured or shutil.which("sta")
        if not executable:
            raise ValueError("Set sta in the project or supply --sta /path/to/sta")
        return cls(
            fabric,
            corners,
            Path(executable),
            grid=Grid(**obj.pop("grid", {})),
            mode=selection.name,
            **obj,
        )

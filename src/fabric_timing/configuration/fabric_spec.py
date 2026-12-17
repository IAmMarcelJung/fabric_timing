"""Describe the logical macro boundary independently of any technology or layout.

Structural inputs can be either a flat mapped netlist or a parent and reusable
tile types. An external provider may instead declare its own input paths.
"""

import math
from dataclasses import InitVar, dataclass, field
from pathlib import Path

from fabric_timing.configuration.case_analysis import CaseAnalysis
from fabric_timing.configuration.inputs import file, identifier
from fabric_timing.tiles import Assembly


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
    tile_dir : Path or None, optional
        Discover instantiated gate-level tile views in this directory.
        Supply either this directory or an explicit tiles mapping.
    tile_rc : str or None, optional
        Extraction name for discovered tiles. Defaults to nom. None skips RC.
    require_tile_spef : bool, optional
        Reject missing SPEFs during discovery, e.g. for a physical release.
    resets : dict of str to str, optional
        Asynchronous inputs and their deasserting edge, rise or fall.
    feedthroughs : bool, optional
        Measure active combinational data paths between input and output ports.
    mixed_resets : dict of str to str, optional
        Inputs with both synchronous checks and asynchronous reset release.
        Supply the asynchronous deassertion edge for each such input.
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

    tile_dir: InitVar[Path | None] = None
    tile_rc: InitVar[str | None] = "nom"
    require_tile_spef: InitVar[bool] = False
    resets: dict[str, str] = field(default_factory=dict)
    feedthroughs: bool = False
    mixed_resets: dict[str, str] = field(default_factory=dict)

    def __post_init__(
        self, tile_dir: Path | None, tile_rc: str | None, require_tile_spef: bool
    ) -> None:
        """Resolve discovery options into the same representation as explicit tiles.

        Parameters
        ----------
        tile_dir : Path or None
            Optional search root for instantiated modules.
        tile_rc : str or None
            RC view name or None to skip discovery of parasitics.
        require_tile_spef : bool
            Whether every discovered type must have an extraction.
        """
        identifier(self.top)
        for key in ("clocks", "static", "power"):
            names = getattr(self, key)
            if isinstance(names, str):
                raise ValueError(f"{key} must be a sequence of pin names")
            if names is not None:
                object.__setattr__(self, key, tuple(names))
        self._validate_pins()
        if type(require_tile_spef) is not bool:
            raise ValueError("require_tile_spef must be boolean")
        if tile_dir is not None:
            if self.tiles or self.source is not None or not self.netlist:
                raise ValueError(
                    "Use tile_dir with a parent netlist and no explicit tiles or source"
                )
            assembly = Assembly.discover(
                self.top,
                file(self.netlist),
                Path(tile_dir),
                rc=tile_rc,
                spef=self.spef,
                require_spef=require_tile_spef,
            )
            object.__setattr__(
                self,
                "tiles",
                {kind: (tile.netlist, tile.spef) for kind, tile in assembly.tiles.items()},
            )
        elif require_tile_spef or tile_rc not in (None, "nom"):
            raise ValueError("Tile discovery options require tile_dir")
        self._resolve_inputs()

    def _validate_pins(self) -> None:
        """Check pin roles, clock references and physical attributes."""
        CaseAnalysis.validate(self.case_analysis, self.static)
        if type(self.feedthroughs) is not bool:
            raise ValueError("feedthroughs must be boolean")
        if self.resets.keys() & self.mixed_resets.keys():
            raise ValueError("Choose one reset declaration per pin")
        for name, edge in (self.resets | self.mixed_resets).items():
            identifier(name, bus=True)
            if edge not in ("rise", "fall"):
                raise ValueError(f"Reset {name} needs a rise or fall deassertion edge")
            if name in (*self.clocks, *self.static, *self.forwarded):
                raise ValueError(f"Overlapping reset role on {name}")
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

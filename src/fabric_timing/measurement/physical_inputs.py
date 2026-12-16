"""Choose the effective netlists and interconnect for one structural corner.

An omitted SPEF deliberately leaves ideal wires at that hierarchy level.
Explicit views are validated as files before this selection step.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Self

from fabric_timing.configuration.settings import Corner, Fabric
from fabric_timing.export.artifacts import digest
from fabric_timing.tiles import Assembly, Tile


@dataclass(frozen=True)
class PhysicalInputs:
    """Hold the resolved design and the origin of its RC views.

    Attributes
    ----------
    assembly : Assembly
        Top netlist, selected SPEF and zero or more tile types.
    corner : Corner
        Override information used in the published coverage report.
    """

    assembly: Assembly
    corner: Corner

    @classmethod
    def resolve(cls, fabric: Fabric, corner: Corner) -> Self:
        """Resolve parent and tile extractions independently for one PVT.

        Parameters
        ----------
        fabric : Fabric
            Shared logical design and default wiring.
        corner : Corner
            Cell and interconnect corner to characterize.

        Returns
        -------
        PhysicalInputs
            Selected input paths before flattening.

        Raises
        ------
        ValueError
            For a missing logical design or an override of an unknown type.
        """
        if fabric.netlist is None:
            raise ValueError("The structural provider requires a netlist")
        if corner.tile_spefs.keys() - fabric.tiles.keys():
            raise ValueError("Corner overrides unknown tile SPEFs")
        tiles = {
            name: Tile(verilog, corner.tile_spefs.get(name, default_rc))
            for name, (verilog, default_rc) in fabric.tiles.items()
        }
        return cls(Assembly(fabric.top, fabric.netlist, corner.spef or fabric.spef, tiles), corner)

    def prepare(self, work: Path) -> tuple[Path, Path | None, frozenset[str]]:
        """Pass flat inputs through or assemble the supplied tile views.

        Parameters
        ----------
        work : Path
            Scratch directory for any generated flat files.

        Returns
        -------
        tuple
            Netlist, optional parasitics and the set of intentionally ideal
            terminals when combining extracted and unextracted views.
        """
        if self.assembly.tiles:
            return self.assembly.build_with_coverage(work)
        return self.assembly.netlist, self.assembly.spef, frozenset()

    @staticmethod
    def _origin(path: Path | None, override: bool) -> str:
        """Classify one hierarchy level's interconnect assumption.

        Parameters
        ----------
        path : Path or None
            Selected SPEF if available.
        override : bool
            Whether this file came from the corner.

        Returns
        -------
        str
            Ideal, default or override status.
        """
        if path is None:
            return "ideal"
        return "override" if override else "default"

    def coverage(self) -> dict[str, object]:
        """Report which hierarchy levels rely on ideal wires.

        Returns
        -------
        dict
            Top-level status, status per tile type and overall file coverage.
            The separate driver annotation report checks nets within the files.
        """
        top = self._origin(self.assembly.spef, self.corner.spef is not None)
        tiles = {
            name: self._origin(tile.spef, name in self.corner.tile_spefs)
            for name, tile in self.assembly.tiles.items()
        }
        levels = [top, *tiles.values()]
        status = "all_supplied"
        if "ideal" in levels:
            status = "ideal" if set(levels) == {"ideal"} else "partial"
        return {"top": top, "tiles": tiles, "coverage": status}

    def hashes(self) -> dict[str, str | None]:
        """Fingerprint the selected inputs before publishing the model.

        Returns
        -------
        dict
            Hashes indexed by hierarchy and role, including null for absent RC.
            Hierarchical keys avoid collisions between equal filenames.
        """
        inputs = {"top/netlist": self.assembly.netlist, "top/spef": self.assembly.spef}
        for name, tile in self.assembly.tiles.items():
            inputs[f"tiles/{name}/netlist"] = tile.netlist
            inputs[f"tiles/{name}/spef"] = tile.spef
        return {key: digest(path) if path is not None else None for key, path in inputs.items()}

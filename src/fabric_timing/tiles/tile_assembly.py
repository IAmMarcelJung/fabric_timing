"""Expand one level of a structural tile array for static timing analysis.

Each instance receives its own physical network. The assembly keeps the
parent's port order and bit indices so constraints still name the same pins.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Self

from fabric_timing.tiles.tile_connectivity import TileConnectivity
from fabric_timing.tiles.verilog_parser import read_module


@dataclass(frozen=True)
class Tile:
    """Supply the physical view reused by instances of one tile type.

    Parameters
    ----------
    netlist : Path
        Gate-level Verilog containing the tile module and its leaf cells.
    spef : Path or None, optional
        Distributed parasitics at the selected corner. When absent, only
        the parent can contribute extracted RC at this tile's boundary.
    """

    netlist: Path
    spef: Path | None = None


@dataclass(frozen=True)
class Assembly:
    """Describe a structural fabric and its tile views for one extraction corner.

    Parameters
    ----------
    top : str
        Parent module to flatten.
    netlist : Path
        Verilog netlist with named instance connections.
    spef : Path or None
        Parent parasitics. Without them, tiles on a parent wire share an
        ideal contact while the extracted networks inside each tile remain.
    tiles : dict of str to Tile
        Map module names to tile views. Other instances remain library cells.
    """

    top: str
    netlist: Path
    spef: Path | None
    tiles: dict[str, Tile]

    @classmethod
    def discover(
        cls,
        top: str,
        netlist: Path,
        tile_dir: Path,
        *,
        rc: str | None = "nom",
        spef: Path | None = None,
    ) -> Self:
        """Find the FABulous final views used by one parent.

        Parameters
        ----------
        top : str
            Parent module name.
        netlist : Path
            Parent Verilog, used to identify instantiated types.
        tile_dir : Path
            Directory containing one subdirectory per tile type.
        rc : str or None, optional
            Extraction subdirectory, e.g. ``nom``. Set to None to skip tile SPEFs.
        spef : Path or None, optional
            Explicit path to the parent SPEF, independent of `rc`.

        Returns
        -------
        Assembly
            Views for the instantiated types with matching directories.

        Raises
        ------
        FileNotFoundError
            A matching tile lacks its netlist or requested SPEF.
        ValueError
            No tile directories match the parent.
        """
        types = {instance.kind for instance in read_module(netlist, top).instances.values()}
        tiles = {}
        for kind in sorted(types):
            folder = tile_dir / kind
            if not folder.is_dir():
                continue  # library cells can also appear directly in the parent
            views = folder / "macro/final_views"
            gates = views / "nl" / f"{kind}.nl.v"
            rc_path = None
            if rc is not None:
                rc_path = views / "spef" / rc / f"{kind}.{rc}.spef"
                if not rc_path.exists() and rc_path.with_suffix(".spef.gz").exists():
                    rc_path = rc_path.with_suffix(".spef.gz")
                rc_path = rc_path.resolve(strict=True)
            tiles[kind] = Tile(gates.resolve(strict=True), rc_path)
        if not tiles:
            raise ValueError(f"No matching tile views under {tile_dir}")
        return cls(top, netlist, spef, tiles)

    def build(self, work: Path) -> tuple[Path, Path | None]:
        """Write a flat netlist and stitch the available RC networks.

        Parameters
        ----------
        work : Path
            Destination directory. Existing flat outputs are replaced.

        Returns
        -------
        netlist : Path
            Verilog file containing the original top and its leaf instances.
        spef : Path or None
            Merged SPEF, or None when no instantiated view supplied RC.

        Raises
        ------
        ValueError
            Output files would overwrite sources or the views disagree on
            connectivity, pin widths, parasitics or module hierarchy.
        """
        work = work.resolve()
        work.mkdir(parents=True, exist_ok=True)
        flat = work / "flat.v"
        merged = work / "flat.spef"
        inputs = [
            self.netlist,
            self.spef,
            *(p for t in self.tiles.values() for p in (t.netlist, t.spef)),
        ]
        if any(f.resolve() in {flat.resolve(), merged.resolve()} for f in inputs if f is not None):
            raise ValueError("Use a work directory separate from the source views")
        model = TileConnectivity(self)
        model.write_netlist(flat)
        if not any(model.fragments.values()):
            return flat, None
        model.write_spef(merged)
        return flat, merged

"""Expand one level of a structural tile array for static timing analysis.

Each instance receives its own physical network. The assembly keeps the
parent's port order and bit indices so constraints still name the same pins.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Self

from fabric_timing.tiles.tile_connectivity import TileConnectivity
from fabric_timing.tiles.tile_metadata import TileMetadata
from fabric_timing.tiles.verilog_parser import read_module


def _view(paths: list[Path], *, required: bool) -> Path | None:
    """Find a unique plain or gzip-compressed view.

    Parameters
    ----------
    paths : list of Path
        Permitted filenames before adding an optional gzip suffix.
    required : bool
        Fail if neither representation exists. A broken symlink or a
        directory in place of a file always fails.

    Returns
    -------
    Path or None
        Resolved filename, or None for a missing optional view.
    """
    files = []
    for path in paths:
        for candidate in (path, path.with_suffix(path.suffix + ".gz")):
            if candidate.exists() or candidate.is_symlink():
                resolved = candidate.resolve(strict=True)
                if not resolved.is_file():
                    raise ValueError(f"Expected a regular file: {candidate}")
                files.append(resolved)
    if len(files) > 1:
        raise ValueError("Ambiguous tile views: " + ", ".join(map(str, files)))
    if files:
        return files[0]
    if required:
        raise FileNotFoundError(f"Missing tile view {paths[0]} or a supported alternative")
    return None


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

    @classmethod
    def _locate(cls, root: Path, kind: str, rc: str | None, require_spef: bool) -> Self | None:
        """Resolve the matching routed views for one instantiated type.

        Parameters
        ----------
        root : Path
            Search directory for all tile types.
        kind : str
            Verilog module name.
        rc : str or None
            Selected extraction corner or None to ignore SPEFs.
        require_spef : bool
            Whether a missing extraction is an error.

        Returns
        -------
        Tile or None
            Files for this tile, or None for a library leaf without a view.
        """
        if kind in {".", ".."} or Path(kind).name != kind:
            raise ValueError(f"Expected a tile name, got {kind!r}")
        folder = root / kind
        views = folder / "macro/final_views"
        # A FABulous type folder often contains RTL as well as a routed view.
        # Always use the routed netlist when final_views is present.
        if views.is_dir():
            netlist = _view([views / "nl" / f"{kind}.nl.v"], required=True)
            assert netlist is not None
            extracts = [views / "spef" / rc / f"{kind}.{rc}.spef"] if rc else []
        else:
            candidates = [
                parent / f"{kind}{ext}" for parent in (root, folder) for ext in (".nl.v", ".v")
            ]
            netlist = _view(candidates, required=folder.is_dir())
            if netlist is None:
                return None
            extracts = [netlist.parent / f"{kind}.{rc}.spef"] if rc else []
            if rc == "nom":
                extracts.append(netlist.parent / f"{kind}.spef")
        return cls(netlist, _view(extracts, required=require_spef))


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
        require_spef: bool = False,
    ) -> Self:
        """Find FABulous final views or compact gate-level tile files.

        Parameters
        ----------
        top : str
            Parent module name.
        netlist : Path
            Parent Verilog, used to identify instantiated types.
        tile_dir : Path
            Root of the tile views. Types without matching files or folders
            remain library leaves.
        rc : str or None, optional
            Extraction subdirectory. The default looks for ``nom`` independently
            for each tile. Set to None to skip tile extraction entirely.
        spef : Path or None, optional
            Explicit parent SPEF. A supplied path must exist.
        require_spef : bool, optional
            Require a matching SPEF for every discovered tile. The parent
            extraction remains optional. Defaults to False.

        Returns
        -------
        Assembly
            Views for the instantiated types with matching gate files.

        Raises
        ------
        FileNotFoundError
            A netlist, requested parent file or required tile SPEF is missing.
        ValueError
            No tiles match, the selected files are ambiguous, or extraction
            is both required and disabled.

        Notes
        -----
        For type T, a ``T/macro/final_views`` directory selects FABulous
        ``nl/T.nl.v`` and ``spef/<rc>/T.<rc>.spef``, ignoring adjacent RTL.
        Otherwise supply ``T.v`` or ``T.nl.v`` directly in `tile_dir` or
        ``tile_dir/T`` with a sibling ``T.<rc>.spef``. Only the nominal corner
        also accepts ``T.spef``. Every filename may have a ``.gz`` suffix.
        """
        if rc is not None and (rc in {"", ".", ".."} or Path(rc).name != rc):
            raise ValueError(f"Invalid extraction corner: {rc!r}")
        if require_spef and rc is None:
            raise ValueError("require_spef=True needs an extraction corner")
        if not tile_dir.is_dir():
            raise NotADirectoryError(tile_dir)
        if spef is not None and not spef.is_file():
            raise FileNotFoundError(spef)
        types = {instance.kind for instance in read_module(netlist, top).instances.values()}
        tiles = {}
        for kind in sorted(types):
            tile = Tile._locate(tile_dir, kind, rc, require_spef)
            if tile is not None:
                tiles[kind] = tile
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
        flat, spef, _ = self.build_with_coverage(work)
        return flat, spef

    def build_with_coverage(self, work: Path) -> tuple[Path, Path | None, frozenset[str]]:
        """Build the design and identify intentional gaps in mixed extraction.

        Parameters
        ----------
        work : Path
            Destination for the flattened inputs.

        Returns
        -------
        tuple
            Flat Verilog, optional merged SPEF and terminals confined to
            omitted views for auditing a partially extracted design.
        """
        flat, spef, model = self._assemble(work)
        return flat, spef, model.ideal_terminals()

    def build_with_metadata(
        self, directory: Path
    ) -> tuple[Path, Path | None, frozenset[str], TileMetadata]:
        """Build the normal timing views and preserve their original ownership.

        Parameters
        ----------
        directory : Path
            Destination for the flattened inputs.

        Returns
        -------
        tuple
            Flat Verilog, optional merged SPEF, ideal terminals as in
            build_with_coverage, and tile ownership for the same assembly.
        """
        flat, spef, model = self._assemble(directory)
        return flat, spef, model.ideal_terminals(), model.metadata()

    def _assemble(self, work: Path) -> tuple[Path, Path | None, TileConnectivity]:
        """Write the selected physical views using one shared name allocation.

        Parameters
        ----------
        work : Path
            Destination directory distinct from the original views.

        Returns
        -------
        tuple
            Netlist path, optional SPEF path and the linked design for
            deriving coverage and ownership before discarding the graph.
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
        destinations = {flat.resolve(), merged.resolve()}
        for source in inputs:
            if source is None:
                continue
            if not source.is_file():
                raise FileNotFoundError(source)
            if source.resolve() in destinations:
                raise ValueError("Use a work directory separate from the source views")
        model = TileConnectivity(self)
        model.write_netlist(flat)
        if not any(model.fragments.values()):
            return flat, None, model
        model.write_spef(merged)
        return flat, merged, model

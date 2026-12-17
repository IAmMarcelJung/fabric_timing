"""Preserve original tile identities across flattening and alias resolution."""

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class TileMetadata:
    """Relate a flat electrical design to its placed tile instances.

    Attributes
    ----------
    cell_owners : dict of str to str
        Flat leaf name to original tile instance. Parent-level leaves have
        no entry, even if their names resemble flattened tile instances.
    tile_types : dict of str to str
        Tile instance to its Verilog module name.
    local_nets : dict of tuple of str to str
        Original (tile instance, local bit) to canonical flat net or tied
        literal. Multiple local names can resolve to the same conductor.
    port_owners : dict of str to tuple of str
        External bit to all tiles contacting its logical net, sorted by
        instance name. A port with no tile contact has no entry. This
        includes clock and static ports as assembly has no role information.

    Notes
    -----
    Original names use the parser's unescaped spelling and preserve bus
    indices. Flat designs without tile views have four empty mappings.
    """

    cell_owners: dict[str, str] = field(default_factory=dict)
    tile_types: dict[str, str] = field(default_factory=dict)
    local_nets: dict[tuple[str, str], str] = field(default_factory=dict)
    port_owners: dict[str, tuple[str, ...]] = field(default_factory=dict)

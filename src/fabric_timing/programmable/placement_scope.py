"""Resolve allowed register locations from physical tile and port identities."""

import re
from collections.abc import Mapping

from fabric_timing.configuration.selection_policy import Coverage, Position
from fabric_timing.programmable.endpoint_graph import Endpoints
from fabric_timing.tiles.tile_metadata import TileMetadata


class PlacementScope:
    """Restrict first registers while preserving the original graph and loads."""

    def __init__(self, policy: Coverage, metadata: TileMetadata) -> None:
        """Index physical locations independently of the clock pin naming convention.

        Parameters
        ----------
        policy : Coverage
            Declared placement limits.
        metadata : TileMetadata
            Source of leaf ownership and canonical port attachments.
        """
        self.policy = policy
        self.metadata = metadata
        self.coordinates = dict(policy.tile_coordinates)
        self.pattern = re.compile(policy.coordinate_pattern) if policy.coordinate_pattern else None
        self.anchors: dict[str, Position] = {}
        if unknown := self.coordinates.keys() - metadata.tile_types.keys():
            raise ValueError(f"Unknown tile_coordinates instances: {sorted(unknown)}")
        if invalid := set(policy.allowed_tile_types) - set(metadata.tile_types.values()):
            raise ValueError(f"Unknown allowed_tile_types: {sorted(invalid)}")

    def _position(self, owner: str) -> Position:
        """Resolve a tile once, preferring explicit coordinates.

        Parameters
        ----------
        owner : str
            Original instance name before flattening.

        Returns
        -------
        tuple
            Integer column and row.
        """
        if owner in self.coordinates:
            return self.coordinates[owner]
        match = self.pattern.search(owner) if self.pattern else None
        if not match:
            raise ValueError(f"No coordinates for {owner}. Supply tile_coordinates")
        try:
            result = int(match["x"]), int(match["y"])
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Expected integer x and y for tile {owner}") from exc
        self.coordinates[owner] = result
        return result

    def _anchor(self, pin: str) -> Position:
        """Find a pin location without guessing among multiple physical contacts.

        Parameters
        ----------
        pin : str
            Functional port bit.

        Returns
        -------
        tuple
            Explicit override or the position of the sole attached tile.
        """
        if pin in self.policy.pin_coordinates:
            return self.policy.pin_coordinates[pin]
        owners = self.metadata.port_owners.get(pin, ())
        if len(owners) != 1:
            raise ValueError(f"{pin}: found {len(owners)} tile contacts. Supply pin_coordinates")
        return self._position(owners[0])

    def _inside(self, anchor: Position, point: Position) -> bool:
        """Check inclusive limits on each constrained axis.

        Parameters
        ----------
        anchor, point : tuple
            Boundary pin location and candidate register location.

        Returns
        -------
        bool
            Whether this placement is allowed.
        """
        dx = self.policy.max_column_distance
        dy = self.policy.max_row_distance
        return (dx is None or abs(anchor[0] - point[0]) <= dx) and (
            dy is None or abs(anchor[1] - point[1]) <= dy
        )

    def candidates(self, found: Endpoints) -> dict[str, list[str]]:
        """Compute the endpoint contract used by both sampling and minimum search.

        Parameters
        ----------
        found : Endpoints
            Original reachability, including fixed paths and all clock roots.

        Returns
        -------
        dict
            Allowed registers per pin in the original deterministic order.
        """
        if self.policy.mode == "all_reachable":
            return found.candidates
        if invalid := self.policy.pin_coordinates.keys() - found.programmable.keys():
            raise ValueError(f"Unknown or single-endpoint pin_coordinates: {sorted(invalid)}")
        result = found.candidates.copy()
        locations = self._register_positions(found.candidates)
        for pin in sorted(found.programmable):
            anchor = self._anchor(pin)
            self.anchors[pin] = anchor
            result[pin] = [
                ff
                for ff in found.candidates[pin]
                if ff in locations and self._inside(anchor, locations[ff])
            ]
            if not result[pin]:
                raise ValueError(f"{pin}: local coverage excludes every reachable register")
        return result

    def _register_positions(self, candidates: Mapping[str, list[str]]) -> dict[str, Position]:
        """Resolve all multi-endpoint registers before discarding any for distance.

        Parameters
        ----------
        candidates : mapping
            Complete first-register sets.

        Returns
        -------
        dict
            Position of each permitted register type.
        """
        positions = {}
        allowed = self.policy.allowed_tile_types
        for ff in sorted({ff for regs in candidates.values() if len(regs) > 1 for ff in regs}):
            tile = self.metadata.cell_owners.get(ff)
            if tile is None or tile not in self.metadata.tile_types:
                raise ValueError(f"No tile ownership for {ff}. Local coverage needs tile metadata")
            if not allowed or self.metadata.tile_types[tile] in allowed:
                positions[ff] = self._position(tile)
        return positions

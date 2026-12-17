"""Define how to choose late samples and which endpoints a model covers.

The two policies have deliberately separate responsibilities. An endpoint
preference never removes a clock or a possible early path. Only an explicit
placement restriction can narrow the interface contract.
"""

import re
from dataclasses import dataclass, field
from typing import Self, TypeAlias

Position: TypeAlias = tuple[int, int]


def _names(values: object, key: str) -> tuple[str, ...]:
    """Normalize names from JSON arrays or Python tuples.

    Parameters
    ----------
    values : object
        Array of tile types or net patterns.
    key : str
        Setting to mention on error.

    Returns
    -------
    tuple
        Nonempty entries without duplicates.
    """
    if not isinstance(values, (list, tuple)) or any(
        not isinstance(item, str) or not item.strip() for item in values
    ):
        raise ValueError(f"{key} must be an array of nonempty names")
    if len(set(values)) != len(values):
        raise ValueError(f"Duplicate name in {key}")
    return tuple(values)


def _positions(values: object, key: str) -> dict[str, Position]:
    """Validate positions without coercing floats or Boolean values.

    Parameters
    ----------
    values : object
        Instance or port names mapped to ordered column and row pairs.
    key : str
        Configuration key for diagnostics.

    Returns
    -------
    dict
        Normalized coordinates.
    """
    if not isinstance(values, dict):
        raise ValueError(f"{key} must be a mapping")
    result = {}
    for name, pair in values.items():
        if (
            not isinstance(name, str)
            or not name
            or not isinstance(pair, (list, tuple))
            or len(pair) != 2
            or any(type(i) is not int for i in pair)
        ):
            raise ValueError(f"{key} needs a name and integer [column, row] for each entry")
        result[name] = pair[0], pair[1]
    return result


@dataclass(frozen=True)
class EndpointPolicy:
    """Select representative programmable paths independently of placement limits.

    Parameters
    ----------
    eligible_tile_types : tuple of str, optional
        Candidate register tile types. An empty tuple accepts every type.
    prefer_distinct_tiles : bool, optional
        Prefer an unused tile instance among equal-depth candidates.
    exclude_capture_nets : tuple of str, optional
        Net names with optional * and ? wildcards. Prefix a local net
        with its tile type and a colon to restrict the match to that type.
    """

    eligible_tile_types: tuple[str, ...] = ()
    prefer_distinct_tiles: bool = False
    exclude_capture_nets: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """Check tile filters and shortcut selectors before graph traversal."""
        if type(self.prefer_distinct_tiles) is not bool:
            raise ValueError("prefer_distinct_tiles must be a boolean")
        for key in ("eligible_tile_types", "exclude_capture_nets"):
            object.__setattr__(self, key, _names(getattr(self, key), key))
        for pattern in self.exclude_capture_nets:
            if pattern.count(":") > 1 or pattern.startswith(":") or pattern.endswith(":"):
                raise ValueError(f"Expected a net or tile_type:net pattern, got {pattern!r}")

    @classmethod
    def from_dict(cls, data: object) -> Self:
        """Load a sampling.endpoints object.

        Parameters
        ----------
        data : object
            Decoded JSON settings.

        Returns
        -------
        EndpointPolicy
            Validated sampling filters.
        """
        if not isinstance(data, dict):
            raise ValueError("sampling.endpoints must be an object")
        if extra := data.keys() - cls.__dataclass_fields__.keys():
            raise ValueError(f"Unknown sampling.endpoints keys {sorted(extra)}")
        return cls(**data)


@dataclass(frozen=True)
class Coverage:
    """Declare the permitted first capture and final launch register locations.

    Parameters
    ----------
    mode : str, optional
        Use all reachable registers by default. Local mode requires an
        explicit placement guarantee from the fabric user.
    max_row_distance, max_column_distance : int or None, optional
        Inclusive per-axis distance. Omit an axis to leave it unrestricted.
    tile_coordinates : dict, optional
        Tile instance to (column, row). Entries override the pattern.
    pin_coordinates : dict, optional
        Physical pin anchors for ambiguous connections or multi-row tiles.
    coordinate_pattern : str or None, optional
        Regular expression for tile instances, with named groups x and y.
    allowed_tile_types : tuple of str, optional
        Optional additional restriction on legal register placement in local
        mode. Unlike sample eligibility this affects both early and late arcs.
    """

    mode: str = "all_reachable"
    max_row_distance: int | None = None
    max_column_distance: int | None = None
    tile_coordinates: dict[str, Position] = field(default_factory=dict)
    pin_coordinates: dict[str, Position] = field(default_factory=dict)
    coordinate_pattern: str | None = None
    allowed_tile_types: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """Fail on incomplete placement contracts and unused restrictions."""
        if self.mode not in ("all_reachable", "local"):
            raise ValueError("coverage.mode must be all_reachable or local")
        names = _names(self.allowed_tile_types, "allowed_tile_types")
        object.__setattr__(self, "allowed_tile_types", names)
        for key in ("tile_coordinates", "pin_coordinates"):
            object.__setattr__(self, key, _positions(getattr(self, key), key))
        distances = self.max_row_distance, self.max_column_distance
        for distance in distances:
            if distance is not None and (type(distance) is not int or distance < 0):
                raise ValueError("Placement distances must be nonnegative integers")
        if self.mode == "all_reachable":
            if (
                distances != (None, None)
                or self.tile_coordinates
                or self.pin_coordinates
                or self.coordinate_pattern is not None
                or names
            ):
                raise ValueError("Placement restrictions require local coverage")
            return
        if distances == (None, None):
            raise ValueError("Local coverage needs a row or column distance")
        if self.coordinate_pattern is None:
            if not self.tile_coordinates:
                raise ValueError("Local coverage needs tile_coordinates or coordinate_pattern")
            return
        if not isinstance(self.coordinate_pattern, str):
            raise ValueError("coordinate_pattern must be a string")
        try:
            groups = re.compile(self.coordinate_pattern).groupindex
        except re.error as exc:
            raise ValueError(f"Invalid coordinate_pattern: {exc}") from exc
        if not {"x", "y"} <= groups.keys():
            raise ValueError("coordinate_pattern needs named x and y groups")

    @classmethod
    def from_dict(cls, data: object) -> Self:
        """Load a sampling.coverage object.

        Parameters
        ----------
        data : object
            Decoded JSON placement contract.

        Returns
        -------
        Coverage
            Validated placement settings.
        """
        if not isinstance(data, dict):
            raise ValueError("sampling.coverage must be an object")
        if extra := data.keys() - cls.__dataclass_fields__.keys():
            raise ValueError(f"Unknown sampling.coverage keys {sorted(extra)}")
        return cls(**data)

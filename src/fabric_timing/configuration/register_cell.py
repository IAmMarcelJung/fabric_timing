"""Configure the common first-register timing endpoints for a route search."""

from dataclasses import dataclass


@dataclass(frozen=True)
class RegisterCell:
    """Identify the rising-edge register and the cells outside the search.

    Parameters
    ----------
    name : str
        Liberty name of the register type used throughout the graph.
    data, output, clock : str
        Pins for data capture, data launch and the related rising clock.
    ignored_cells : frozenset of str
        Types excluded from both traversal and receiver load floors. Use for
        inactive configuration storage or passive structures only.
    """

    name: str
    data: str = "D"
    output: str = "Q"
    clock: str = "CLK"
    ignored_cells: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        """Reject ambiguous endpoints before inspecting the library."""
        pins = (self.data, self.output, self.clock)
        if (
            not all(isinstance(item, str) and item for item in (self.name, *pins))
            or len(set(pins)) != 3
        ):
            raise ValueError("Provide a register type and three distinct pin names")
        if not isinstance(self.ignored_cells, (list, tuple, set, frozenset)) or not all(
            isinstance(item, str) and item for item in self.ignored_cells
        ):
            raise ValueError("ignored_cells must be a collection of cell names")
        object.__setattr__(self, "ignored_cells", frozenset(self.ignored_cells))
        if self.name in self.ignored_cells:
            raise ValueError(f"Cannot ignore register type {self.name}")

"""Specify the scope and register conventions for sampled route timing."""

from dataclasses import dataclass, field
from typing import NotRequired, Self, TypedDict

from fabric_timing.configuration.inputs import identifier
from fabric_timing.configuration.register_cell import RegisterCell


class _CellSpec(TypedDict):
    """JSON cell roles, converted to an immutable register description."""

    name: str
    data: NotRequired[str]
    output: NotRequired[str]
    clock: NotRequired[str]
    ignored_cells: NotRequired[list[str]]


@dataclass(frozen=True)
class Sampling:
    """Opt into a sampled registered interface for a programmable netlist.

    Parameters
    ----------
    register : RegisterCell
        Cell and pin names shared by the data registers in this design.
    paths_per_pin : int, optional
        Number of nearby endpoints to sample. Each reachable clock gets
        at least one path even when that exceeds the requested count.
    ties : dict, optional
        Constant values on additional register inputs such as reset.
    """

    register: RegisterCell
    paths_per_pin: int = 2
    ties: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Reject ambiguous cell names, counts and tie values."""
        if type(self.paths_per_pin) is not int or self.paths_per_pin < 1:
            raise ValueError("paths_per_pin must be a positive integer")
        if not isinstance(self.register, RegisterCell):
            raise ValueError("sampling requires a register cell")
        for name in (
            self.register.name,
            self.register.clock,
            self.register.data,
            self.register.output,
        ):
            identifier(name)
        if not isinstance(self.ties, dict):
            raise ValueError("ties must map register pins to levels")
        for pin, value in self.ties.items():
            identifier(pin)
            if type(value) is not int or value not in (0, 1):
                raise ValueError(f"{pin} must be tied to integer 0 or 1")

    @classmethod
    def from_dict(
        cls, *, register: _CellSpec, paths_per_pin: int = 2, ties: dict[str, int] | None = None
    ) -> Self:
        """Parse the explicit sampling block in a JSON project.

        Parameters
        ----------
        register : dict
            RegisterCell constructor arguments.
        paths_per_pin : int, optional
            Requested endpoint count.
        ties : dict or None, optional
            Controls on the sampled register.

        Returns
        -------
        Sampling
            Validated route settings.
        """
        if not isinstance(register, dict) or not isinstance(register.get("name"), str):
            raise ValueError("sampling.register needs a cell name")
        extra = set(register) - {"name", "data", "output", "clock", "ignored_cells"}
        if extra:
            raise ValueError(f"Unknown sampling.register keys {sorted(extra)}")
        ignored = register.get("ignored_cells", [])
        if not isinstance(ignored, list) or not all(isinstance(t, str) for t in ignored):
            raise ValueError("ignored_cells must be a list of library cell names")
        cell = RegisterCell(
            register["name"],
            register.get("data", "D"),
            register.get("output", "Q"),
            register.get("clock", "CLK"),
            frozenset(ignored),
        )
        return cls(cell, paths_per_pin, {} if ties is None else ties)

"""Select one static configuration before constructing a timing project.

A mode holds a set of input levels for the whole grid and all PVT corners.
Combining contradictory values would produce a release for an ambiguous
configuration, so the selector reports the conflicting pin before launching STA.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from fabric_timing.configuration.inputs import identifier


@dataclass(frozen=True)
class CaseAnalysis:
    """Describe the effective logic levels for one characterization run.

    Parameters
    ----------
    levels : dict of str to int
        Values keyed by static port name, including explicit bus indices.
    name : str or None, optional
        Mode selected from the JSON project, if any.
    """

    levels: dict[str, int]
    name: str | None = None

    @staticmethod
    def parse(assignments: Iterable[str]) -> dict[str, int]:
        """Parse repeated CLI assignments without discarding duplicates.

        Parameters
        ----------
        assignments : iterable of str
            Entries in PIN=0 or PIN=1 form.

        Returns
        -------
        dict of str to int
            One integer logic value per pin.

        Raises
        ------
        ValueError
            If a pin appears twice or a name or value is malformed.
        """
        values: dict[str, int] = {}
        for assignment in assignments:
            pin, separator, level = assignment.partition("=")
            if not pin or not separator or level not in ("0", "1"):
                raise ValueError(f"Expected PIN=0 or PIN=1, got {assignment!r}")
            identifier(pin, bus=True)
            if pin in values:
                raise ValueError(f"Duplicate case assignment for {pin}")
            values[pin] = int(level)
        return values

    @staticmethod
    def validate(levels: Mapping[str, int], static: Iterable[str]) -> None:
        """Check static membership and reject implicit Boolean or float conversion.

        Parameters
        ----------
        levels : mapping of str to int
            Proposed input levels.
        static : iterable of str
            Pins declared static by the fabric.

        Raises
        ------
        ValueError
            If a value is not a binary integer or a pin has a timing role.
        """
        if not isinstance(levels, Mapping):
            raise ValueError("case_analysis must be a mapping of pins to 0 or 1")
        unknown = set(levels) - set(static)
        if unknown:
            raise ValueError(f"case_analysis expects static pins, got {sorted(unknown)}")
        for pin, level in levels.items():
            if type(level) is not int or level not in (0, 1):
                raise ValueError(f"case_analysis expects 0 or 1 on {pin}, got {level!r}")

    @classmethod
    def select(
        cls,
        static: Iterable[str],
        fixed: Mapping[str, int],
        modes: Mapping[str, Mapping[str, int]],
        mode: str | None,
        extra: Mapping[str, int] | None,
    ) -> "CaseAnalysis":
        """Resolve fixed inputs, one named mode and any additional pin values.

        Parameters
        ----------
        static : iterable of str
            Static port inventory.
        fixed : mapping of str to int
            Assignments applied to every mode.
        modes : mapping
            Named pin maps from the project file.
        mode : str or None
            Selected name, required if the project declares modes.
        extra : mapping of str to int or None
            Additional assignments supplied by the caller.

        Returns
        -------
        CaseAnalysis
            Merged values for one unambiguous configuration.

        Raises
        ------
        ValueError
            If the selection is missing, invalid or contradictory.
        """
        pins = set(static)
        cls.validate(fixed, pins)
        if not isinstance(modes, Mapping):
            raise ValueError("modes must map names to static pin assignments")
        for name, assignments in modes.items():
            identifier(name)
            cls.validate(assignments, pins)
            if not assignments:
                raise ValueError(f"Empty case analysis for mode {name}")
        if (modes or mode is not None) and mode not in modes:
            raise ValueError(f"Choose a mode with --mode from {sorted(modes)}")
        selected = modes[mode] if mode is not None else {}
        values = dict(fixed)
        for group in (selected, extra if extra is not None else {}):
            cls.validate(group, pins)
            for pin, value in group.items():
                if pin in values and values[pin] != value:
                    raise ValueError(f"Conflicting case assignments for {pin}")
                values[pin] = value
        return cls(values, mode)

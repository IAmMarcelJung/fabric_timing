"""External measurement provider for the OWAS b907341 example."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from examples.owas.characterize_owas import Provider

__all__ = ["Provider"]


def __getattr__(name: str) -> type[Provider]:
    """Load the provider only when a caller requests characterization.

    Parameters
    ----------
    name : str
        Attribute requested from this example package.

    Returns
    -------
    type[Provider]
        Measurement provider class. Deferring the engine import lets the
        independent report and RTL checks run with the standard library.

    Raises
    ------
    AttributeError
        If the requested attribute is not exported here.
    """
    if name != "Provider":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from examples.owas.characterize_owas import Provider

    return Provider

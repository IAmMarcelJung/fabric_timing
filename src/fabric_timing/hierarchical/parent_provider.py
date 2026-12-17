"""Characterize a routed parent with hard children as timing library cells."""

from dataclasses import replace
from typing import ClassVar

from fabric_timing.domain.interface import Model
from fabric_timing.export.artifacts import digest
from fabric_timing.measurement.context import Context
from fabric_timing.measurement.structural import Structural


class Hierarchical:
    """Apply child timing views and measure the parent's external pins.

    The structural sweep owns the parent wires, case analysis and clock
    propagation. Child libraries already include their internal wiring.
    """

    supports_tile_spefs: ClassVar[bool] = True

    def measure(self, context: Context) -> Model:
        """Link child libraries once per type and constrain each copy separately.

        Parameters
        ----------
        context : Context
            Parent netlist, pin roles, child views and selected process corner.

        Returns
        -------
        Model
            Parent timing and an inventory of child timing inputs.
        """
        corner = context.corner
        if not corner.macros:
            raise ValueError("Hierarchical characterization requires at least one child macro")
        libraries = dict.fromkeys(corner.libraries)
        libraries.update(dict.fromkeys(child.liberty for child in corner.macros.values()))
        linked = replace(corner, libraries=tuple(libraries))
        model = Structural().measure(replace(context, corner=linked))

        paths = {m.liberty for m in corner.macros.values()}
        paths.update(m.sdc for m in corner.macros.values() if m.sdc)
        hashes = {path: digest(path) for path in paths}
        model.details["mode"] = "hierarchical"
        model.details["macros"] = {
            instance: {
                "cell": child.cell,
                "view": child.view or corner.name,
                "liberty_sha256": hashes[child.liberty],
                "sdc_sha256": hashes[child.sdc] if child.sdc else None,
            }
            for instance, child in corner.macros.items()
        }
        return model

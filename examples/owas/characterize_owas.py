"""Characterize the b907341 eFPGA through the external provider interface.

Measure the extracted fixed boundary first. Use its register-specific clocks
to time sampled programmable routes and to search the full mux graph for
restrictive hold requirements and early output arrivals.
"""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

from examples.owas.b907341 import B907341
from examples.owas.source import OwasSource
from fabric_timing import Context, Model
from fabric_timing.programmable.route_measurement import RouteMeasurement


class Provider:
    """Adapt the fixed OWAS topology to the generic timing model.

    Notes
    -----
    Input slew and output load share a sweep index because they exercise
    distinct paths. Register clocks must be independent of that index.
    Each isolated route then reuses the measured clock at its own register.
    """

    supports_tile_spefs: ClassVar[bool] = True
    parasitic_inputs: ClassVar[tuple[str, ...]] = ("top_spef", "tile_spefs")

    def measure(self, context: Context) -> Model:
        """Generate the model and evidence for a single cell corner.

        Parameters
        ----------
        context : Context
            Runner, input configuration, sweep grid and per-corner directories.

        Returns
        -------
        Model
            Interface pins, edge tables, timing limits and input provenance.

        Raises
        ------
        ValueError
            For inconsistent topology, unsupported overrides or incomplete
            physical timing observations.
        """
        project = context.project
        corner = context.corner
        source = OwasSource.from_dict(project.fabric.source, Path.cwd())
        if project.fabric.top != B907341.top or tuple(project.fabric.clocks) != (B907341.clock,):
            raise ValueError("This example uses the single-UserCLK eFPGA at b907341")
        if project.fabric.static or project.fabric.forwarded or project.fabric.area is not None:
            raise ValueError("The recovered layout determines area, clock and configuration pins")
        print(f"{corner.name}  assembling interconnect", flush=True)
        design = source.build(
            corner.libraries,
            context.work,
            top_override=corner.spef,
            tile_overrides=corner.tile_spefs,
        )
        parasitics = design.parasitics
        origins = sorted({wire.origin for wire in parasitics.tiles.values()})
        print(
            f"{corner.name}  top RC: {parasitics.top.origin}, tile RC: {', '.join(origins)}",
            flush=True,
        )
        model = RouteMeasurement(design.circuit()).measure(context)
        model.details.update(
            inputs_sha256={**source.fingerprints(design.tiles), **parasitics.fingerprints()},
            parasitics=parasitics.record(),
            tiles=len(design.top),
            tile_types=len(design.tiles),
        )
        return model

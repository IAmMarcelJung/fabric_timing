"""Characterize registered eFPGA interfaces with OpenSTA.

Build a Project from configuration or Python objects and run Characterizer.
Applications with their own measurement flow can implement Provider to
populate the same Model used by the Liberty and SDC writers.
"""

from fabric_timing.characterizer import Characterizer
from fabric_timing.configuration.macro_view import Macro
from fabric_timing.configuration.register_cell import RegisterCell
from fabric_timing.configuration.route_settings import Sampling
from fabric_timing.configuration.selection_policy import Coverage, EndpointPolicy
from fabric_timing.configuration.settings import Corner, Fabric, Grid, Project
from fabric_timing.domain.interface import Model, Pin
from fabric_timing.hierarchical.parent_provider import Hierarchical
from fabric_timing.measurement.context import Context, Provider
from fabric_timing.programmable.endpoint_graph import EndpointGraph, Endpoints
from fabric_timing.programmable.fixture_writer import FixtureWriter
from fabric_timing.programmable.mapped_routes import ProgrammableProvider
from fabric_timing.programmable.route_circuit import RouteCircuit
from fabric_timing.programmable.route_measurement import RouteMeasurement
from fabric_timing.programmable.route_selection import RouteSelection, RouteSelector
from fabric_timing.tiles import Assembly, Tile, TileMetadata

__all__ = [
    "Assembly",
    "Characterizer",
    "Context",
    "Corner",
    "Coverage",
    "EndpointPolicy",
    "EndpointGraph",
    "Endpoints",
    "Fabric",
    "FixtureWriter",
    "Grid",
    "Hierarchical",
    "Macro",
    "Model",
    "Pin",
    "Project",
    "Provider",
    "ProgrammableProvider",
    "RegisterCell",
    "RouteCircuit",
    "RouteMeasurement",
    "RouteSelection",
    "RouteSelector",
    "Sampling",
    "Tile",
    "TileMetadata",
]

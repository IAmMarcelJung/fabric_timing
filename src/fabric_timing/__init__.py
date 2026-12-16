"""Characterize registered eFPGA interfaces with OpenSTA.

Build a Project from configuration or Python objects and run Characterizer.
Applications with their own measurement flow can implement Provider to
populate the same Model used by the Liberty and SDC writers.
"""

from fabric_timing.characterizer import Characterizer
from fabric_timing.configuration.register_cell import RegisterCell
from fabric_timing.configuration.route_settings import Sampling
from fabric_timing.configuration.settings import Corner, Fabric, Grid, Project
from fabric_timing.domain.interface import Model, Pin
from fabric_timing.measurement.context import Context, Provider
from fabric_timing.programmable.endpoint_graph import EndpointGraph, Endpoints
from fabric_timing.programmable.fixture_writer import FixtureWriter
from fabric_timing.programmable.mapped_routes import ProgrammableProvider
from fabric_timing.programmable.route_circuit import RouteCircuit
from fabric_timing.programmable.route_measurement import RouteMeasurement
from fabric_timing.tiles import Assembly, Tile

__all__ = [
    "Assembly",
    "Characterizer",
    "Context",
    "Corner",
    "EndpointGraph",
    "Endpoints",
    "Fabric",
    "FixtureWriter",
    "Grid",
    "Model",
    "Pin",
    "Project",
    "Provider",
    "ProgrammableProvider",
    "RegisterCell",
    "RouteCircuit",
    "RouteMeasurement",
    "Sampling",
    "Tile",
]

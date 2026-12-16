"""Characterize registered eFPGA interfaces with OpenSTA.

Build a Project from configuration or Python objects and run Characterizer.
Applications with their own measurement flow can implement Provider to
populate the same Model used by the Liberty and SDC writers.
"""

from fabric_timing.characterizer import Characterizer
from fabric_timing.configuration.settings import Corner, Fabric, Grid, Project
from fabric_timing.domain.interface import Model, Pin
from fabric_timing.measurement.context import Context, Provider
from fabric_timing.tiles import Assembly, Tile

__all__ = [
    "Assembly",
    "Characterizer",
    "Context",
    "Corner",
    "Fabric",
    "Grid",
    "Model",
    "Pin",
    "Project",
    "Provider",
    "Tile",
]

"""A measurement adapter receives the same context from Python or the CLI."""

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from fabric_timing.configuration.settings import Corner, Project
from fabric_timing.domain.interface import Model
from fabric_timing.measurement.clock_pulse import PulseAnalyzer
from fabric_timing.measurement.opensta import Sta


@dataclass(frozen=True)
class Context:
    """Supply one measurement provider with isolated per-corner resources.

    Parameters
    ----------
    project : Project
        Validated configuration shared by all corners.
    corner : Corner
        Libraries and parasitic overrides for this run.
    work : Path
        Scratch space removed after generation.
    reports : Path
        Destination for evidence to keep with the published model.
    jobs : int
        Maximum parallel measurement workers.
    """

    project: Project
    corner: Corner
    work: Path
    reports: Path
    jobs: int

    @property
    def sta(self) -> Sta:
        """Create an isolated runner for the current view.

        Returns
        -------
        Sta
            OpenSTA runner rooted in this corner's scratch directory.
        """
        return Sta(self.project.sta, self.work)

    def pulses(self, model: Model, netlist: Path, spef: Path | None, top: str) -> None:
        """Attach requested pulse widths and insertion delays to clock pins.

        Parameters
        ----------
        model : Model
            Interface updated in place for each declared clock.
        netlist : Path
            Linked design used to trace the clock network.
        spef : Path or None
            Parasitics for the same hierarchy, if available.
        top : str
            Module to link in the measurement netlist.
        """
        if not (self.project.pulse or self.project.clock_tree):
            return
        self.reports.mkdir(exist_ok=True, parents=True)
        for i, clock in enumerate(self.project.fabric.clocks):
            work = self.work / f"pulse_{i}"
            analyzer = PulseAnalyzer(
                self.project.sta,
                self.corner.libraries,
                netlist,
                spef,
                top,
                clock,
                work,
                tuple(self.project.fabric.case_analysis.items()),
            )
            pin = model.pins[clock]
            pin.pulse, pin.tree = analyzer.characterize(
                self.project.grid.clock, pulse=self.project.pulse, tree=self.project.clock_tree
            )
            if pin.pulse is not None:
                shutil.copyfile(work / "witnesses.csv", self.reports / f"pulse_{clock}.csv")
            if pin.tree is not None:
                shutil.copyfile(work / "insertions.csv", self.reports / f"tree_{clock}.csv")


@runtime_checkable
class Provider(Protocol):
    """Define the measurement contract shared by built-in and external providers."""

    def measure(self, context: Context) -> Model:
        """Measure the interface at one process corner.

        Parameters
        ----------
        context : Context
            Corner configuration, scratch directory and persistent reports.

        Returns
        -------
        Model
            Pin inventory and timing tables on the requested grid.
        """
        ...

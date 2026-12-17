"""Replay b907341 endpoint selection and explore a hypothetical clock per row.

Run with ``python -m examples.owas.validation.check_endpoint_policy`` from the
repository root. Add ``--report file.json`` for the diagnostic anchors and
excluded historical witnesses. Only structural connectivity is exercised.
Neither sensitization nor a placement guarantee follows from this experiment.
"""

import argparse
import json
import re
from collections import Counter, defaultdict
from dataclasses import replace
from pathlib import Path
from typing import Final, TypeAlias

from examples.owas.b907341 import B907341, Cmos5l
from examples.owas.source import OwasBuild, OwasSource
from examples.owas.source.layout_inputs import Instances, require
from fabric_timing import (
    Coverage,
    EndpointGraph,
    EndpointPolicy,
    Endpoints,
    RegisterCell,
    RouteSelector,
    Sampling,
    TileMetadata,
)
from fabric_timing.export.artifacts import compressed_report
from fabric_timing.programmable.endpoint_graph import Route, Step

Position: TypeAlias = tuple[int, int]
Report: TypeAlias = dict[str, object]


def _position(owner: str) -> Position:
    """Decode a b907341 instance placement.

    Parameters
    ----------
    owner : str
        Placed tile instance.

    Returns
    -------
    tuple
        Column and starting row, in tile units.
    """
    match = re.fullmatch(r"Tile_X(\d+)Y(\d+)_.+", owner)
    if not match:
        raise ValueError(f"Unknown tile location {owner}")
    return int(match[1]), int(match[2])


def _chains(routes: list[Route]) -> dict[tuple[str, str], list[Step]]:
    """Index ordered arcs independently of route IDs and provenance labels.

    Parameters
    ----------
    routes : list
        Nearby routes, one per distinct pin and register.

    Returns
    -------
    dict
        Gate sequences keyed by the two endpoints.
    """
    return {(r["pin"], r["ff"]): r["steps"] for r in routes}


class EndpointExperiment:
    """Translate the recovered OWAS naming conventions into selector metadata."""

    tile: Final = "FLUT51PSDM"
    # Recovered FLUT51PSDM switch-matrix nets in LA..LH order. Within each
    # pair SR precedes EN. The numbers are specific to this tile fingerprint.
    controls: Final = (
        ("n2542", "n2753"),
        ("n2588", "n2683"),
        ("n370", "n347"),
        ("n1668", "n1692"),
        ("n1815", "n1806"),
        ("n1866", "n1915"),
        ("n332", "n214"),
        ("n13", "n367"),
    )

    def __init__(self) -> None:
        """Load the bundled fixture and bind control aliases to flat nets."""
        root = Path(__file__).resolve().parents[1]
        cfg = json.loads((root / "owas_project.json").read_text())
        source = OwasSource.from_dict(cfg["fabric"]["source"], root)
        libs = tuple((root / name).resolve() for name in cfg["corners"]["typ"]["libraries"])
        self.design = design = OwasBuild(source, libs)
        self.nearby = [r for r in design.routes if "nearby" in r["source"]]
        self.minimum = [r for r in design.routes if "minimum" in r["source"]]
        kinds = {owner: kind for owner, (kind, _) in design.top.items()}
        controls = [net for pair in self.controls for net in pair]
        self.metadata = TileMetadata(
            cell_owners={ff: ff.split("__")[0] for ff in design.ffs},
            tile_types=kinds,
            local_nets={
                (owner, net): design.flat(owner, net)
                for owner, kind in kinds.items()
                if kind == self.tile
                for net in controls
            },
            port_owners={
                p: tuple(sorted(owner for owner, _ in contacts))
                for p, contacts in design.owners.items()
            },
        )
        self.policy = EndpointPolicy(
            eligible_tile_types=(self.tile,),
            prefer_distinct_tiles=True,
            exclude_capture_nets=tuple(f"{self.tile}:{n}" for n in controls),
        )
        self.register = RegisterCell(Cmos5l.register, ignored_cells=Cmos5l.excluded_from_search)
        self.details: Report = {}
        self.routes: dict[str, list[Route]] = {}

    def _local(self) -> Coverage:
        """Construct an illustrative two-tile placement window around each pin.

        For multi-row west tiles, estimate each contact row by rounding down
        the mean of its two historical nearby register rows within the tile
        span. Estimate PMOD columns analogously. These history-derived anchors
        cannot independently validate the saved routes or constrain a router.

        Returns
        -------
        Coverage
            FLUT-only placement restriction for the split-clock diagnostic.
        """
        xy = {owner: _position(owner) for owner in self.design.top}
        locations = defaultdict[str, list[Position]](list)
        for route in self.nearby:
            locations[route["pin"]].append(xy[self.metadata.cell_owners[route["ff"]]])
        anchors = {}
        for pin in self.design.programmable:
            (owner,) = self.metadata.port_owners[pin]
            x, y = xy[owner]
            kind = self.metadata.tile_types[owner]
            (x1, y1), (x2, y2) = locations[pin]
            if kind in {"AXI_M_IO_W", "AXIL_S_IO_W"}:
                last = 10 if kind == "AXI_M_IO_W" else 16
                y = min(last, max(y, (y1 + y2) // 2))
            elif kind == "EXT_PMOD":
                x = (x1 + x2) // 2
            anchors[pin] = x, y
        return Coverage(
            mode="local",
            max_row_distance=2,
            max_column_distance=2,
            tile_coordinates=xy,
            pin_coordinates=anchors,
            allowed_tile_types=(self.tile,),
        )

    def _discover(self, cells: Instances, clocks: list[str]) -> tuple[EndpointGraph, Endpoints]:
        """Recompute clock membership and confirm unchanged data reachability.

        Parameters
        ----------
        cells : Instances
            Flat connectivity, possibly with split clock roots.
        clocks : list
            Primary clock net names in this graph.

        Returns
        -------
        tuple
            Indexed graph and first-register endpoints.
        """
        design = self.design
        graph = EndpointGraph(
            cells, design.meta, design.ffs, closed_cells=Cmos5l.excluded_from_search
        )
        found = graph.discover(design.data, clocks, forwarded=design.clocks, controls=["RESET_B"])
        require(found.candidates == design.candidates, "Changed data connectivity")
        return graph, found

    def _single(self, graph: EndpointGraph, found: Endpoints) -> Report:
        """Compare endpoint identity and exact chains separately on the real root.

        Parameters
        ----------
        graph : EndpointGraph
            Single-clock physical graph.
        found : Endpoints
            All reachable registers.

        Returns
        -------
        dict
            Default and filtered sample overlap with the archived nearby routes.
        """
        historical = _chains(self.nearby)
        require(len(historical) == len(self.nearby) == 648, "Unexpected nearby catalogue")
        report: Report = {"historical_routes": len(historical)}
        for label, policy in [("default", EndpointPolicy()), ("filtered", self.policy)]:
            settings = Sampling(register=self.register, endpoints=policy)
            result = RouteSelector(settings, self.metadata).select(graph, found)
            require(result.direct == self.design.direct, "Fixed endpoints changed")
            require(result.candidates == self.design.candidates, "Sample filters narrowed coverage")
            self.routes[label] = result.routes
            chains = _chains(result.routes)
            same = historical.keys() & chains.keys()
            changed = sorted(k for k in same if historical[k] != chains[k])
            report[label] = {
                "routes": len(result.routes),
                "fixed_pins": len(result.direct),
                "matching_endpoints": len(same),
                "matching_chains": len(same) - len(changed),
            }
            if label == "filtered":
                require(len(same) == len(result.routes) == 648, "Nearby endpoint regression")
                excluded = {n for matches in result.exclusions.values() for n in matches}
                require(len(excluded) == 144 * 16, "Incomplete SR/EN exclusion across FLUTs")
                report["excluded_capture_nets"] = len(excluded)
                self.details["changed_chains"] = changed
        return report

    def _split(self, graph: EndpointGraph) -> tuple[Instances, list[str]]:
        """Give each physical row driver a private clock input in a copy.

        Parameters
        ----------
        graph : EndpointGraph
            Original graph used to locate the first stage of UserCLK.

        Returns
        -------
        tuple
            Copied flat cell map and synthetic clock roots.
        """
        cells = self.design.cells.copy()
        roots = []
        for edge in graph.forward[B907341.clock]:
            cell, pins = cells[edge.instance]
            require(pins[edge.src] == B907341.clock, "Unexpected clock connection")
            require(edge.after.endswith("_UserCLKo"), "Unexpected row clock driver")
            root = edge.after.removesuffix("o")
            roots.append(root)
            cells[edge.instance] = cell, {**pins, edge.src: root}
        expected = [f"Tile_X0Y{y}_UserCLK" for y in range(B907341.clock_contacts)]
        require(sorted(roots) == sorted(expected), "Expected one driver per physical row")
        return cells, expected

    def _rows(self, cells: Instances, roots: list[str]) -> Report:
        """Compare unrestricted, archived and locally allowed pin-clock pairs.

        Parameters
        ----------
        cells : Instances
            Graph rewired at the row clock inputs only.
        roots : list
            One independent root per physical row.

        Returns
        -------
        dict
            Programmable coverage and the cost of the local placement assumption.
        """
        graph, found = self._discover(cells, roots)
        clocks = found.register_clocks
        pins = self.design.programmable
        all_pairs = {(p, clocks[ff]) for p in pins for ff in found.candidates[p]}
        require(len(all_pairs) == len(roots) * len(pins), "Changed structural row coverage")
        flut_roots = {
            clock
            for ff, clock in clocks.items()
            if self.metadata.tile_types[self.metadata.cell_owners[ff]] == self.tile
        }
        near = {(r["pin"], clocks[r["ff"]]) for r in self.nearby}
        minimum = {(r["pin"], clocks[r["ff"]]) for r in self.minimum}
        settings = Sampling(register=self.register, endpoints=self.policy, coverage=self._local())
        result = RouteSelector(settings, self.metadata).select(graph, found)
        require(result.direct == self.design.direct, "Local filter changed fixed pins")
        allowed = {(p, clocks[ff]) for p in pins for ff in result.candidates[p]}
        selected = {(r["pin"], clocks[r["ff"]]) for r in result.routes}
        require(result.anchors == settings.coverage.pin_coordinates, "Changed contact anchors")
        require(allowed == selected, "Unrepresented local pin-clock pairs")
        per_pin = Counter(pin for pin, _ in allowed)
        report: Report = {
            "scope": "Synthetic clock roots and history-derived anchors. No signoff guarantee.",
            "allowed_tile_types": settings.coverage.allowed_tile_types,
            "max_column_distance": settings.coverage.max_column_distance,
            "max_row_distance": settings.coverage.max_row_distance,
            "programmable_pins": len(pins),
            "unrestricted_pairs": len(all_pairs),
            "roots_without_flut": sorted(set(roots) - flut_roots),
            "nearby_pairs": len(near),
            "minimum_pairs": len(minimum),
            "minimum_only_pairs": len(minimum - near),
            "historical_pairs": len(near | minimum),
            "local_pairs": len(allowed),
            "local_routes": len(result.routes),
            "local_clocks_per_pin_histogram": dict(Counter(per_pin.values())),
        }
        for label, routes, pairs in [
            ("nearby", self.nearby, near),
            ("minimum", self.minimum, minimum),
        ]:
            excluded = sorted(
                (r["pin"], r["ff"]) for r in routes if r["ff"] not in result.candidates[r["pin"]]
            )
            report[f"excluded_{label}_routes"] = len(excluded)
            report[f"excluded_{label}_pairs"] = len(pairs - allowed)
            self.details[f"excluded_{label}_endpoints"] = excluded
            self.details[f"excluded_{label}_pairs"] = sorted(pairs - allowed)
        self.details["local_pairs"] = sorted(allowed)
        self.details["diagnostic_anchor_xy"] = result.anchors
        self.details["placement_summary"] = result.summary
        # Keep the same anchors and distances. Remove both FLUT restrictions
        # to distinguish tile-type exclusions from geometric exclusions.
        inclusive = replace(
            settings,
            coverage=replace(settings.coverage, allowed_tile_types=()),
            endpoints=replace(settings.endpoints, eligible_tile_types=()),
        )
        other = RouteSelector(inclusive, self.metadata).select(graph, found)
        wider = {(p, clocks[ff]) for p in pins for ff in other.candidates[p]}
        require(allowed <= wider, "Allowing more types removed a physical root")
        require(other.direct == self.design.direct, "Distance filter changed fixed pins")
        report["distance_only"] = {
            "local_pairs": len(wider),
            "local_routes": len(other.routes),
            "excluded_minimum_pairs": len(minimum - wider),
            "excluded_nearby_pairs": len(near - wider),
        }
        for label, paths in (("minimum", self.minimum), ("nearby", self.nearby)):
            lost = sorted(
                (r["pin"], r["ff"]) for r in paths if r["ff"] not in other.candidates[r["pin"]]
            )
            self.details[f"distance_only_excluded_{label}_endpoints"] = lost
            report[f"distance_only_excluded_{label}_routes"] = len(lost)
        return report

    def run(self) -> Report:
        """Run both experiments without retaining two indexed graphs at once.

        Returns
        -------
        dict
            Summary counters for the real and synthetic clock topologies.
        """
        graph, found = self._discover(self.design.cells, [B907341.clock])
        single = self._single(graph, found)
        cells, roots = self._split(graph)
        del graph, found
        return {"UserCLK": single, "split_18_rows": self._rows(cells, roots)}


def main() -> None:
    """Print the compact regression results and optionally save detailed evidence."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, help="Write summary and per-pin details as JSON")
    parser.add_argument("--routes-dir", type=Path, help="New folder for both single-clock samples")
    args = parser.parse_args()
    if args.routes_dir and args.routes_dir.exists():
        parser.error("--routes-dir needs a new directory")
    experiment = EndpointExperiment()
    summary = experiment.run()
    print(json.dumps(summary, indent=2, sort_keys=True))
    if args.routes_dir:
        args.routes_dir.mkdir(parents=True)
        for label, routes in experiment.routes.items():
            with compressed_report(args.routes_dir / f"{label}.json.gz") as stream:
                json.dump(routes, stream, sort_keys=True)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        report = {"summary": summary, "details": experiment.details}
        args.report.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()

"""Select representative paths without silently changing endpoint coverage.

Only the placement contract narrows reachability. Candidate filters apply to
sampling after that decision and must still cover every retained clock.
"""

import re
from collections import defaultdict
from dataclasses import asdict, dataclass, replace

from fabric_timing.configuration.route_settings import Sampling
from fabric_timing.configuration.selection_policy import Position
from fabric_timing.programmable.endpoint_graph import EndpointGraph, Endpoints
from fabric_timing.programmable.nearby_routes import NearbySearch, Route
from fabric_timing.programmable.placement_scope import PlacementScope
from fabric_timing.tiles.tile_metadata import TileMetadata


@dataclass
class RouteSelection:
    """Keep the original reachability alongside the effective timing contract.

    Attributes
    ----------
    settings : Sampling
        Applied filters and placement assumptions.
    found : Endpoints
        Unfiltered physical graph result.
    candidates : dict
        Registers allowed for each port, including unsampled early paths.
    direct : dict
        Ports wired directly to a single register.
    routes : list
        Selected chains in fixture order for all other data ports.
    anchors : dict
        Effective local pin positions, including inferred positions.
    exclusions : dict
        Capture-only selectors and the canonical nets each resolved to.
    register_tiles, tile_types : dict
        Physical owners and types for checking the declared filters.
    positions : dict
        Resolved grid positions for the placement study, including those
        inferred from tile instance names.
    """

    settings: Sampling
    found: Endpoints
    candidates: dict[str, list[str]]
    direct: dict[str, str]
    routes: list[Route]
    anchors: dict[str, Position]
    exclusions: dict[str, list[str]]
    register_tiles: dict[str, str]
    tile_types: dict[str, str]
    positions: dict[str, Position]

    def _clocks(self, registers: list[str]) -> set[str]:
        """Resolve clock roots from electrical connectivity.

        Parameters
        ----------
        registers : list
            Registers in one physical or allowed endpoint set.

        Returns
        -------
        set
            Distinct clock input names.
        """
        return {self.found.register_clocks[ff] for ff in registers}

    @property
    def summary(self) -> dict[str, object]:
        """Count coverage only on the multi-register pins subject to policy.

        Returns
        -------
        dict
            Counters for the view manifest.
        """
        pins = self.found.programmable
        physical = sum(len(self._clocks(self.found.candidates[p])) for p in pins)
        retained = sum(len(self._clocks(self.candidates[p])) for p in pins)
        return {
            "mode": self.settings.coverage.mode,
            "multi_endpoint_pins": len(pins),
            "reachable_pin_clock_pairs": physical,
            "retained_pin_clock_pairs": retained,
            "excluded_pin_clock_pairs": physical - retained,
            "excluded_pin_register_pairs": sum(
                len(self.found.candidates[p]) - len(self.candidates[p]) for p in pins
            ),
        }

    def report(self) -> dict[str, object]:
        """Record all placement decisions, including dropped same-clock endpoints.

        Returns
        -------
        dict
            JSON-ready evidence. The allowed register indices use the same
            sorted name order as selection.json.gz. All-reachable runs can
            reuse the original candidate lists in that report.
        """
        index = {ff: i for i, ff in enumerate(sorted(self.found.register_clocks))}
        samples: dict[str, list[str]] = defaultdict(list)
        for route in self.routes:
            samples[route["pin"]].append(route["ff"])
        records: dict[str, dict[str, object]] = {}
        for pin, regs in sorted(self.candidates.items()):
            physical = self.found.candidates[pin]
            roots = self._clocks(regs)
            records[pin] = {
                "reachable_registers": len(physical),
                "allowed_registers": len(regs),
                "retained_clocks": sorted(roots),
                "excluded_clocks": sorted(self._clocks(physical) - roots),
                "sampled_registers": samples[pin],
                "fixed_register": self.direct.get(pin),
            }
            if pin in self.anchors:
                records[pin]["anchor"] = self.anchors[pin]
                records[pin]["allowed_indices"] = [index[ff] for ff in regs]
        return {
            "summary": self.summary,
            "coverage": asdict(self.settings.coverage),
            "endpoints": asdict(self.settings.endpoints),
            "excluded_capture_nets": self.exclusions,
            "paths_per_pin": self.settings.paths_per_pin,
            "register_tiles": self.register_tiles,
            "tile_types": self.tile_types,
            "resolved_tile_coordinates": self.positions,
            "pins": records,
        }


@dataclass(frozen=True)
class RouteSelector:
    """Resolve placement, then sample each required physical clock input.

    Parameters
    ----------
    settings : Sampling
        Register, path-count and coverage settings.
    metadata : TileMetadata
        Mapping from flattened leaf and net names to physical instances.
    """

    settings: Sampling
    metadata: TileMetadata

    def _excluded(self, graph: EndpointGraph) -> dict[str, list[str]]:
        """Resolve capture shortcuts, treating bus subscripts literally.

        Parameters
        ----------
        graph : EndpointGraph
            Connectivity used for flat net lookups.

        Returns
        -------
        dict
            Canonical net identities for each pattern. A typo cannot silently
            disable an exclusion.
        """
        result: dict[str, list[str]] = {}
        if not self.settings.endpoints.exclude_capture_nets:
            return result
        # A bare register connection has no incident combinational arc.
        terminals = {
            pins[terminal]
            for pins in graph.ffs.values()
            for terminal in (graph.data_pin, graph.output_pin)
        }
        for selector in self.settings.endpoints.exclude_capture_nets:
            kind, _, part = selector.rpartition(":")
            # Only * and ? are wildcards. Brackets identify a single bus bit.
            regex = re.compile(re.escape(part).replace(r"\*", ".*").replace(r"\?", "."))
            matches = {
                flat
                for (owner, name), flat in self.metadata.local_nets.items()
                if (not kind or self.metadata.tile_types.get(owner) == kind)
                and regex.fullmatch(name)
                and (flat in graph.forward or flat in graph.backward or flat in terminals)
            }
            if not kind:
                for nets in (graph.forward.keys(), graph.backward.keys(), terminals):
                    matches.update(net for net in nets if regex.fullmatch(net))
            if not matches:
                raise ValueError(f"No connected net matches capture exclusion {selector!r}")
            result[selector] = sorted(matches)
        return result

    def _eligible(self, candidates: dict[str, list[str]], pins: dict[str, str]) -> set[str]:
        """Limit representative endpoints without changing the early search.

        Parameters
        ----------
        candidates : dict
            Allowed registers by pin after placement restrictions.
        pins : dict
            Original multi-endpoint ports and directions.

        Returns
        -------
        set
            Eligible registers for sampling, shared between ports.
        """
        policy = self.settings.endpoints
        types = set(policy.eligible_tile_types)
        if unknown := types - set(self.metadata.tile_types.values()):
            raise ValueError(f"Unknown eligible_tile_types: {sorted(unknown)}")
        registers = {ff for p in pins for ff in candidates[p]}
        if not (types or policy.prefer_distinct_tiles):
            return registers
        eligible = set()
        for ff in sorted(registers):
            owner = self.metadata.cell_owners.get(ff)
            if owner is None or owner not in self.metadata.tile_types:
                raise ValueError(f"No tile ownership for {ff}. Endpoint filters need tile metadata")
            if not types or self.metadata.tile_types[owner] in types:
                eligible.add(ff)
        return eligible

    def select(self, graph: EndpointGraph, found: Endpoints) -> RouteSelection:
        """Choose endpoints for late timing and retain the independent early scope.

        Parameters
        ----------
        graph : EndpointGraph
            Assembled register and gate connectivity.
        found : Endpoints
            Complete first-register discovery for this graph.

        Returns
        -------
        RouteSelection
            Validated route samples and effective per-pin register sets.
        """
        scope = PlacementScope(self.settings.coverage, self.metadata)
        candidates = scope.candidates(found)
        exclusions = self._excluded(graph)
        groups = (
            self.metadata.cell_owners if self.settings.endpoints.prefer_distinct_tiles else None
        )
        eligible = self._eligible(candidates, found.programmable)
        selected = NearbySearch(
            graph,
            replace(found, candidates=candidates),
            self.settings.paths_per_pin,
            eligible,
            {n for matches in exclusions.values() for n in matches},
            groups,
        )
        # Preserve a unique register even on a tile excluded from the sample
        # policy. A unique endpoint behind a mux still needs the early search.
        unique = NearbySearch(graph, found, 1, None, (), None)
        direct = {}
        routes = []
        for pin in sorted(found.data):
            if pin in found.direct:
                route = unique.routes(pin)[0]
                if not route["steps"]:
                    direct[pin] = route["ff"]
                else:
                    routes.append(route)
            else:
                routes.extend(selected.routes(pin))
        return RouteSelection(
            self.settings,
            found,
            candidates,
            direct,
            routes,
            scope.anchors,
            exclusions,
            {
                ff: self.metadata.cell_owners[ff]
                for ff in found.register_clocks
                if ff in self.metadata.cell_owners
            },
            self.metadata.tile_types,
            scope.coordinates,
        )

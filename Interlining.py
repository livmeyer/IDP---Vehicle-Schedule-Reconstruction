"""
Transit Route Interlining Optimizer.

Evaluates pairs of public transit routes that terminate at the same parent station
or at nearby stations (within a specified threshold) to determine whether
combining (interlining) them reduces total fleet requirements and non-operational
(layover/deadhead) service time.
"""

import itertools
from collections import defaultdict

import numpy as np
import pandas as pd
from gtfs_parser import GTFS

import Scheduler
from Configuration import Config
from Deadhead_Calculator import DeadheadDistanceLookup


def try_combining_routes(first_line: str, second_line: str, connection_dict: dict[str, dict[str, str]], trips: pd.DataFrame,
                         dist_lookup: DeadheadDistanceLookup, config: Config, vehicles_per_line: dict[str, tuple[int, int]], gtfs: GTFS,
                         start_idx: int) -> tuple[
    dict[str, int], pd.DataFrame, int, int]:
    """
    Evaluates the fleet and non-operational time savings of interlining two specific routes.

    Filters trip terminal events for both routes, merges them chronologically, and runs
    the vehicle scheduler with cross-line transition rules enabled. Compares the resulting
    vehicle count and non-service time against the sum of both routes operated independently.

    :param first_line: GTFS ``route_id`` of the first line to combine.
    :param second_line: GTFS ``route_id`` of the second line to combine.
    :param connection_dict: Nested mapping ``{route_id: {parent_station: target_start_stop_id}}``
                            defining designated terminal-to-terminal interlining transitions.
    :param trips: DataFrame of all trip arrival and departure events across all routes.
    :param dist_lookup: Lookup helper providing deadhead travel durations between stops.
    :param config: Configuration object containing terminal layover bounds and transition times (in minutes).
    :param vehicles_per_line: Baseline performance mapping ``{route_short_name: (vehicles_used, non_op_time)}``
                              for each route prior to interlining.
    :param gtfs: Parsed GTFS dataset containing route and stop metadata.
    :param start_idx: First available integer ``vehicle_id`` to assign in the combined schedule.
    :return: A 4-tuple containing:
             1. ``trips_vehicle_dict``: Mapping of ``trip_id`` to assigned ``vehicle_id``.
             2. ``combined_trips``: Chronological DataFrame of revenue and generated deadhead events.
             3. ``reduction_vehicles``: Net reduction in required vehicles (positive indicates savings).
             4. ``reduction_noop_time``: Net reduction in non-operational service time in seconds.
    """

    # Extract terminal arrival/departure events for each candidate line and sort chronologically
    trips_first_line = trips[trips["route_id"] == first_line]
    trips_second_line = trips[trips["route_id"] == second_line]
    combined_trips = pd.concat([trips_first_line, trips_second_line], ignore_index=True).sort_values("time")

    # Run the vehicle scheduler across the merged timeline
    trips_vehicle_dict, deadhead_list, required_vehicles, non_service = Scheduler.schedule_tasks(
        combined_trips,
        start_idx,
        dist_lookup,
        config,
        connection_dict
    )

    # Append any deadhead trips inserted by the scheduler and compute net vehicle count above start_idx
    combined_trips = pd.concat([combined_trips, pd.DataFrame(deadhead_list)], ignore_index=True)
    required_vehicles = required_vehicles - start_idx

    # Look up human-readable route short names to retrieve baseline (non-interlined) metrics
    first_short_name = gtfs.routes[gtfs.routes["route_id"] == first_line]["route_short_name"].item()
    second_short_name = gtfs.routes[gtfs.routes["route_id"] == second_line]["route_short_name"].item()

    # Calculate net savings compared to operating both lines separately
    reduction_vehicles = vehicles_per_line[first_short_name][0] + vehicles_per_line[second_short_name][0] - required_vehicles
    reduction_noop_time = vehicles_per_line[first_short_name][1] + vehicles_per_line[second_short_name][1] - non_service

    return trips_vehicle_dict, combined_trips, reduction_vehicles, reduction_noop_time


def interlining(trips: pd.DataFrame, gtfs: GTFS, dist_lookup: DeadheadDistanceLookup, vehicles_per_line: dict[str, tuple[int, int]], config: Config,
                output_trips: pd.DataFrame):
    """
    Identifies beneficial route pairs for interlining, greedily selects disjoint pairs,
    and exports the updated trip schedule and vehicle assignment CSV files.

    Workflow:
      1. Enriches trip terminal events with GTFS ``parent_station`` identifiers.
      2. Identifies the primary terminal ``parent_station``(s) for each route with at least 8 terminal events.
      3. Evaluates same-station route pairs and cross-station route pairs within a 300s deadhead limit.
      4. Greedily selects non-overlapping route pairs ranked by vehicle reduction, then non-operational time saved.
      5. Replaces the selected single-line schedules in ``output_trips`` and writes ``sup_interlined_trips.csv``
         and ``sup_interlined_assignments.csv``.

    :param trips: DataFrame containing individual trip arrival
    :param gtfs: Parsed GTFS dataset containing stop-to-parent-station mappings and route metadata.
    :param dist_lookup: DeadheadDistanceLookup instance used to compute inter-station travel times.
    :param vehicles_per_line: Baseline performance mapping ``{route_short_name: (vehicles_used, non_op_time)}``
                              for non-interlined routes.
    :param config: Configuration parameters controlling layover limits and interlining transition times.
    :param output_trips: Existing baseline schedule DataFrame (one row per trip with ``vehicle_id``) to be updated.
    """

    # Enrich departure and arrival events with parent_station metadata from GTFS stops
    trips = trips.merge(gtfs.stops, on="stop_id")[
        ["stop_id", "route_id", "trip_id", "time", "start", "parent_station"]
    ]

    # Maps parent_station -> list of (departure_stop_id, arrival_stop_id, route_id) for routes terminating there
    stop_id_lines = defaultdict(list[tuple[str, str, str]])
    # Stores tuples of (route_a, route_b, assignments, combined_trips_df, vehicle_savings, noop_time_savings)
    tested_Combinations: list[tuple[str, str, dict[str, int], pd.DataFrame, int, int]] = []
    # Next unused vehicle_id offset so newly scheduled interlined vehicles do not collide with existing IDs
    start_idx: int = output_trips["vehicle_id"].max() + 1

    # Step 1: Identify dominant terminal parent station(s) for each route
    for route_name in trips["route_id"].unique().__iter__():
        trips_on_route = trips[trips["route_id"] == route_name]
        sum_terminals = len(trips_on_route.index)
        # Skip low-frequency routes
        if sum_terminals < 8:
            continue

        # Register the route under its most frequently visited parent_station(s)
        parent_stations_count = trips_on_route["parent_station"].value_counts()
        for parent_station in parent_stations_count[parent_stations_count == parent_stations_count.max()].index:
            stop_id_lines[parent_station].append(
                (trips_on_route[(trips_on_route["parent_station"] == parent_station) & (trips_on_route["start"])]["stop_id"].max(),
                 trips_on_route[(trips_on_route["parent_station"] == parent_station) & (~trips_on_route["start"])]["stop_id"].max(),
                 route_name)
            )

    # Step 2: Evaluate adjacent pairs of routes sharing the exact same terminal parent_station
    for stop, line_list in stop_id_lines.items():
        for a_tuple, b_tuple in itertools.pairwise(line_list):
            (a_start, a_end, a_route) = a_tuple
            (b_start, b_end, b_route) = b_tuple
            interlining_dict = {
                a_route: {stop: b_start},
                b_route: {stop: a_start},
            }
            tnv, tr, rv, rt = try_combining_routes(a_route, b_route, interlining_dict, trips, dist_lookup, config, vehicles_per_line, gtfs, start_idx)
            start_idx = max(tnv.values()) + 1
            # Keep combinations that do not increase vehicle count and strictly reduce non-operational time
            if rv >= 0 and rt > 0:
                tested_Combinations.append((a_route, b_route, tnv, tr, rv, rt))

    # Step 3: Build a symmetric lower-triangular deadhead matrix across active terminal stations
    # and find distinct station pairs within maxInterliningDeadhead threshold from config
    deadheads = dist_lookup.construct_mat(stop_id_lines.values())
    deadheads = np.maximum(deadheads, deadheads.T)
    np.fill_diagonal(deadheads, np.inf)
    deadheads[np.triu_indices_from(deadheads, k=1)] = np.inf
    possible_combinations = np.argwhere(deadheads <= config.maxInterliningDeadhead)

    # Evaluate all cross-station route pairs connecting nearby parent stations
    for u, v in possible_combinations:
        a_parent_stop, a_list_tuples = list(stop_id_lines.items())[u]
        b_parent_stop, b_list_tuples = list(stop_id_lines.items())[v]
        for a_start, a_end, a_route in a_list_tuples:
            for b_start, b_end, b_route in b_list_tuples:
                if a_route != b_route:
                    interlining_dict = {
                        a_route: {a_parent_stop: b_start},
                        b_route: {b_parent_stop: a_start},
                    }
                    tnv, tr, rv, rt = try_combining_routes(a_route, b_route, interlining_dict, trips, dist_lookup, config, vehicles_per_line, gtfs,
                                                           start_idx)
                    start_idx = max(tnv.values()) + 1
                    if rv >= 0 and rt > 0:
                        tested_Combinations.append((a_route, b_route, tnv, tr, rv, rt))

    # Step 4: Rank candidate pairs by highest vehicle reduction first, then highest non-operational time reduction
    tested_Combinations = sorted(tested_Combinations, reverse=True, key=lambda x: (x[4], x[5]))

    # Greedily select disjoint route pairs (each route can be interlined at most once)
    used_lines = []
    interlined_trips = pd.DataFrame()
    interlined_assignments: dict[str, int] = {}
    for r1, r2, combinedAssignments, combinedTrips, _, _ in tested_Combinations:
        if r1 not in used_lines and r2 not in used_lines:
            used_lines.append(r1)
            used_lines.append(r2)
            # Remove standalone entries for both routes from the baseline schedule
            output_trips = output_trips[~output_trips["route_id"].isin([r1, r2])]
            interlined_trips = pd.concat([interlined_trips, pd.DataFrame(combinedTrips)], ignore_index=True)
            interlined_assignments.update(combinedAssignments)

    # Step 5: Reconstruct trip-level records from separate departure/arrival rows and export updated CSVs
    if not interlined_trips.empty:
        interlined_trips = pd.merge(
            interlined_trips[interlined_trips["start"]][["stop_id", "route_id", "trip_id", "time"]]
            .rename(columns={"time": "departure_time", "stop_id": "start_terminal_id"}),

            interlined_trips[~interlined_trips["start"]][["stop_id", "trip_id", "time"]]
            .rename(columns={"time": "arrival_time", "stop_id": "arrival_terminal_id"}),

            on="trip_id",
            how="inner"
        )

        # Attach assigned vehicle IDs and merge back with the remaining non-interlined routes
        interlined_assignments_df = pd.DataFrame(interlined_assignments.items(), columns=["trip_id", "vehicle_id"])
        interlined_trips = interlined_trips.merge(interlined_assignments_df, on="trip_id", how="inner")
        output_trips = pd.concat([output_trips, interlined_trips], ignore_index=True)

        # Export full trip schedule and minimal (trip_id, vehicle_id) assignment table
        output_trips.to_csv("sup_interlined_trips.csv", index=False)
        output_trips.drop(columns=["start_terminal_id", "route_id", "departure_time", "arrival_terminal_id", "arrival_time"]).to_csv(
            "sup_interlined_assignments.csv", index=False)
    else:
        print("No suitable Interlining found")

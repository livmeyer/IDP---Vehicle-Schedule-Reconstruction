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
    # Find Connecting Points
    trips_first_line = trips[trips["route_id"] == first_line]
    trips_second_line = trips[trips["route_id"] == second_line]

    combined_trips = pd.concat([trips_first_line, trips_second_line], ignore_index=True).sort_values("time")

    trips_vehicle_dict, deadhead_list, required_vehicles, non_service = Scheduler.schedule_tasks(
        combined_trips,
        start_idx,
        config.minimumTerminal * 60,
        config.maximumTerminal * 60,
        dist_lookup,
        config.interlining_Transition * 60,
        connection_dict
    )

    combined_trips = pd.concat([combined_trips, pd.DataFrame(deadhead_list)], ignore_index=True)
    required_vehicles = required_vehicles - start_idx

    first_short_name = gtfs.routes[gtfs.routes["route_id"] == first_line]["route_short_name"].item()
    second_short_name = gtfs.routes[gtfs.routes["route_id"] == second_line]["route_short_name"].item()

    reduction_vehicles = vehicles_per_line[first_short_name][0] + vehicles_per_line[second_short_name][0] - required_vehicles
    reduction_noop_time = vehicles_per_line[first_short_name][1] + vehicles_per_line[second_short_name][1] - non_service

    return trips_vehicle_dict, combined_trips, reduction_vehicles, reduction_noop_time


def interlining(trips: pd.DataFrame, gtfs: GTFS, dist_lookup: DeadheadDistanceLookup, vehicles_per_line: dict[str, tuple[int, int]], config: Config,
                output_trips: pd.DataFrame):
    trips = trips.merge(gtfs.stops, on="stop_id")[
        ["stop_id", "route_id", "trip_id", "time", "start", "parent_station"]
    ]

    stop_id_lines = defaultdict(list[tuple[str, str, str]])

    #trips = trips[trips["route_id"].isin(["3-142-G-016-1", "3-54-G-016-3"])]

    tested_Combinations: list[tuple[str, str, dict[str, int], pd.DataFrame, int, int]] = []
    start_idx: int = output_trips["vehicle_id"].max() + 1

    for route_name in trips["route_id"].unique().__iter__():
        trips_on_route = trips[trips["route_id"] == route_name]
        sum_terminals = len(trips_on_route.index)
        if sum_terminals < 8:
            continue

        parent_stations_count = trips_on_route["parent_station"].value_counts()
        for parent_station in parent_stations_count[parent_stations_count == parent_stations_count.max()].index:
            stop_id_lines[parent_station].append(
                (trips_on_route[(trips_on_route["parent_station"] == parent_station) & (trips_on_route["start"])]["stop_id"].max(),
                 trips_on_route[(trips_on_route["parent_station"] == parent_station) & (~trips_on_route["start"])]["stop_id"].max(),
                 route_name)
            )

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
            if rv >= 0 and rt > 0:
                tested_Combinations.append((a_route, b_route, tnv, tr, rv, rt))

    deadheads = dist_lookup.construct_mat(stop_id_lines.values())
    deadheads = np.maximum(deadheads, deadheads.T)
    np.fill_diagonal(deadheads, np.inf)
    deadheads[np.triu_indices_from(deadheads, k=1)] = np.inf
    possible_combinations = np.argwhere(deadheads <= 300)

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

    tested_Combinations = sorted(tested_Combinations, reverse=True, key=lambda x: (x[4], x[5]))

    used_lines = []
    interlined_trips = pd.DataFrame()
    interlined_assignments: dict[str, int] = {}
    for r1, r2, combinedAssignments, combinedTrips, _, _ in tested_Combinations:
        if r1 not in used_lines and r2 not in used_lines:
            used_lines.append(r1)
            used_lines.append(r2)
            #print(f"Accepted line: {r1} <--> {r2}")
            output_trips = output_trips[~output_trips["route_id"].isin([r1, r2])]
            interlined_trips = pd.concat([interlined_trips, pd.DataFrame(combinedTrips)], ignore_index=True)
            interlined_assignments.update(combinedAssignments)

    if not interlined_trips.empty:
        interlined_trips = pd.merge(
            interlined_trips[interlined_trips["start"]][["stop_id", "route_id", "trip_id", "time"]]
            .rename(columns={"time": "departure_time", "stop_id": "start_terminal_id"}),

            interlined_trips[~interlined_trips["start"]][["stop_id", "trip_id", "time"]]
            .rename(columns={"time": "arrival_time", "stop_id": "arrival_terminal_id"}),

            on="trip_id",
            how="inner"
        )

        interlined_assignments_df = pd.DataFrame(interlined_assignments.items(), columns=["trip_id", "vehicle_id"])
        interlined_trips = interlined_trips.merge(interlined_assignments_df, on="trip_id", how="inner")
        output_trips = pd.concat([output_trips, interlined_trips], ignore_index=True)

        output_trips.to_csv("sup_interlined_trips.csv", index=False)
        output_trips.drop(columns=["start_terminal_id", "route_id", "departure_time", "arrival_terminal_id", "arrival_time"]).to_csv(
            "sup_interlined_assignments.csv", index=False)
    else:
        print("No suitable Interlining found")

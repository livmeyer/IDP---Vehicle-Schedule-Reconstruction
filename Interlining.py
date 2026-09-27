import itertools
from collections import defaultdict

import numpy as np
import pandas as pd
from gtfs_parser import GTFS

import Scheduler
from Configuration import Config
from Deadhead_Calculator import DeadheadDistanceLookup


def try_combining_routes(first_line: str, second_line: str, connection_dict: dict[str, dict[str, str]], trips: pd.DataFrame,
                         dist_lookup: DeadheadDistanceLookup, config: Config, vehicles_per_line: dict[str, tuple[int, int]], gtfs: GTFS) -> tuple[
    dict[str, int], list[dict[str, str | bool | int]], int, int]:
    # Find Connecting Points
    trips_first_line = trips[trips["route_id"] == first_line]
    trips_second_line = trips[trips["route_id"] == second_line]

    trips_vehicle_dict, trip_list, required_vehicles, non_service = Scheduler.schedule_tasks(
        pd.concat([trips_first_line, trips_second_line], ignore_index=True).sort_values("time"),
        0,
        config.minimumTerminal * 60,
        config.maximumTerminal * 60,
        dist_lookup,
        connection_dict
    )

    first_short_name = gtfs.routes[gtfs.routes["route_id"] == first_line]["route_short_name"].item()
    second_short_name = gtfs.routes[gtfs.routes["route_id"] == second_line]["route_short_name"].item()

    reduction_vehicles = vehicles_per_line[first_short_name][0] + vehicles_per_line[second_short_name][0] - required_vehicles
    reduction_noop_time = vehicles_per_line[first_short_name][1] + vehicles_per_line[second_short_name][1] - non_service

    return trips_vehicle_dict, trip_list, reduction_vehicles, reduction_noop_time


def interlining(trips: pd.DataFrame, gtfs: GTFS, dist_lookup: DeadheadDistanceLookup, vehicles_per_line: dict[str, tuple[int, int]], config: Config):
    trips = trips.merge(gtfs.stops, on="stop_id")[
        ["stop_id", "route_id", "trip_id", "time", "start", "parent_station"]
    ]

    stop_id_lines = defaultdict(list[tuple[str, str,str]])

    tested_Combinations: list[tuple[str, str, dict[str, int], list[dict[str, str | bool | int]], int, int]] = []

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
                a_route: {a_end: b_start},
                b_route: {b_end: a_start},
            }
            tnv, tr, rv, rt = try_combining_routes(a_route, b_route, interlining_dict, trips, dist_lookup, config, vehicles_per_line, gtfs)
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
            for b_start, b_end ,b_route in b_list_tuples:
                if a_route != b_route:
                    interlining_dict = {
                        a_route: {a_end: b_start},
                        b_route: {b_end: a_start},
                    }
                    tnv, tr, rv, rt = try_combining_routes(a_route,  b_route, interlining_dict, trips, dist_lookup, config, vehicles_per_line, gtfs)
                    if rv > 0 and rt > 0:
                        tested_Combinations.append((a_route, b_route, tnv, tr, rv, rt))

    tested_Combinations = sorted(tested_Combinations, reverse=True, key=lambda x: (x[4], x[5]))

    used_lines = []
    for r1, r2, u1, u2, u3, u4 in tested_Combinations:
        if r1 not in used_lines and r2 not in used_lines:
            used_lines.append(r1)
            used_lines.append(r2)
            print(f"Accepted line: {r1} <--> {r2}")
            trips = trips[~trips["route_id"].isin([r1,r2])]
            trips = pd.concat([trips, pd.DataFrame(u2)], ignore_index=True) # Todo: Add Vehicle Assignments and export as file

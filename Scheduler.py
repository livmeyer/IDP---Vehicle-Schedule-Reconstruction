"""
Transit Vehicle Scheduling Engine.
"""

import heapq
from collections import defaultdict

import pandas as pd

from Configuration import Config
from Deadhead_Calculator import DeadheadDistanceLookup


def time_to_seconds(time_str: str) -> int:
    """
    Converts a GTFS-style ``HH:MM:SS`` timestamp string into elapsed seconds from midnight.

    Supports hours >= 24 (e.g., ``25:30:00`` for service extending past midnight).

    :param time_str: Timestamp formatted as ``"HH:MM:SS"``.
    :return: Total elapsed seconds as an integer.
    """
    h, m, s = time_str.split(":")
    return int(h) * 3600 + int(m) * 60 + int(s)


def seconds_to_time(total_seconds: int) -> str:
    """
    Formats a non-negative integer number of seconds into a zero-padded ``HH:MM:SS`` string.

    :param total_seconds: Elapsed seconds from midnight (must be >= 0).
    :return: Formatted timestamp string ``"HH:MM:SS"``.
    :raises ValueError: If ``total_seconds`` is negative.
    """
    if total_seconds < 0:
        raise ValueError("Resulting time cannot be negative.")
    hours = int(total_seconds // 3600)
    minutes = int((total_seconds % 3600) // 60)
    seconds = int(total_seconds % 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def schedule_tasks(tasks: pd.DataFrame, start_vehicle_id_counter: int, deadhead_lookup: DeadheadDistanceLookup, config: Config,
                   interlining_mapping: dict[str, dict[str, str]] = {}
                   ) -> tuple[dict[str, int], list[dict[str, str | bool | int]], int, int]:
    """
    Assigns vehicles to a chronological sequence of trip departure and arrival events.

    :param tasks: Chronologically sorted DataFrame of trip terminal events containing columns
                  ``stop_id``, ``route_id``, ``trip_id``, ``time``, ``start``, and ``parent_station``.
    :param start_vehicle_id_counter: First integer ``vehicle_id`` available for allocation.
    :param deadhead_lookup: Lookup helper providing depot distances and inter-stop deadhead durations.
    :param config: Configuration parameters
    :param interlining_mapping: Optional nested dictionary
                                ``{route_id: {arrival_parent_station: target_departure_stop_id}}``
                                specifying allowed cross-route terminal connections.
    :return: A 4-tuple containing:
             1. ``vehicles_and_trips``: Mapping of ``trip_id`` (including deadhead IDs) to ``vehicle_id``.
             2. ``deadhead_interlining_rows``: List of start/end event dicts for generated interlining
                and depot deadhead trips.
             3. ``vehicle_id_counter``: Next unused integer ``vehicle_id`` after scheduling all tasks.
             4. ``non_service_sec``: Total non-revenue time (layover wait + deadhead travel) in seconds.
    """
    # Per-station min-heaps storing tuples of (ready_time_sec, max_wait_expiry_sec, vehicle_id)
    available_vehicles: defaultdict[str, list[str]] = defaultdict(list)
    # Final mapping of every revenue, interlining, and depot trip_id -> vehicle_id
    vehicles_and_trips: dict[str, int] = {}
    # Precompute integer seconds for fast chronological comparisons
    tasks["time_sec"] = tasks["time"].apply(time_to_seconds)
    # Tracks currently active (in-transit) trips: trip_id -> vehicle_id
    assigned_vehicles : dict[str, int] = {}

    vehicle_id_counter = start_vehicle_id_counter
    non_service_sec: int = 0

    # Track each vehicle's first departure and final arrival
    vehicle_first_trip = {}
    vehicle_last_trip = {}

    deadhead_interlining_rows: list[dict[str, str | bool | int]] = []
    for trip in tasks.itertuples():
        t_sec: int = int(trip.time_sec)
        station: str = trip.parent_station

        if trip.start:
            # --- DEPARTURE EVENT: Match an available vehicle at this parent_station
            matched_vehicle = None

            station_heap = available_vehicles[station]
            # Discard vehicles whose maximum allowed terminal wait window has already expired
            while station_heap and station_heap[0][1] < t_sec:
                heapq.heappop(station_heap)

            # Reuse the vehicle that became ready earliest if its minimum layover is satisfied
            if station_heap and station_heap[0][0] <= t_sec:
                avail_time_sec, max_wait_sec, v_id = heapq.heappop(station_heap)
                assigned_vehicles[trip.trip_id] = v_id
                matched_vehicle = v_id
                # Accumulate idle layover wait time accrued since the vehicle became ready
                non_service_sec += int(t_sec) - int(avail_time_sec)

            # No eligible vehicle waiting at station -> dispatch a new vehicle from the depot
            if matched_vehicle is None:
                v_id = vehicle_id_counter
                assigned_vehicles[trip.trip_id] = v_id
                vehicle_id_counter += 1

            v_assigned = assigned_vehicles[trip.trip_id]
            vehicles_and_trips[trip.trip_id] = v_assigned

            if v_assigned not in vehicle_first_trip:
                vehicle_first_trip[v_assigned] = trip

        else:
            # --- ARRIVAL EVENT: Release vehicle and compute next availability window ---
            if (trip.route_id in interlining_mapping.keys()) and (trip.parent_station in interlining_mapping[trip.route_id].keys()):
                destination_id: str = interlining_mapping[trip.route_id][trip.parent_station]
                station = tasks[tasks["stop_id"] == destination_id]["parent_station"].unique()[0]
                if station != trip.parent_station:
                    # Cross-station interlining: insert a deadhead repositioning trip between stations
                    dh_time: int = deadhead_lookup.get_duration(trip.stop_id, destination_id)
                    ready_sec = t_sec + dh_time + (config.interlining_transition_time * 60)
                    max_wait_sec = t_sec + dh_time + (config.max_terminal_sec * 60)
                    non_service_sec += dh_time

                    interlining_id: str = f"interlining_{trip.trip_id}"

                    deadhead_interlining_rows.extend([
                        {
                            "stop_id": trip.stop_id,
                            "route_id": trip.route_id,
                            "trip_id": interlining_id,
                            "time": seconds_to_time(t_sec),
                            "start": True,
                        },
                        {
                            "stop_id": destination_id,
                            "route_id": trip.route_id,
                            "trip_id": interlining_id,
                            "time": seconds_to_time(t_sec + dh_time),
                            "start": False,
                        },
                    ])
                    vehicles_and_trips[interlining_id] = assigned_vehicles[trip.trip_id]
                else:
                    # Same-station interlining: apply interlining transition time without deadheading
                    ready_sec = t_sec + (config.interlining_Transition * 60)
                    max_wait_sec = t_sec + (config.maximumTerminal * 60)
            else:
                # Standard turnaround on the same route
                ready_sec = t_sec + (config.minimumTerminal * 60)
                max_wait_sec = t_sec + (config.maximumTerminal * 60)
            v_id : int = assigned_vehicles.pop(trip.trip_id)

            # Return vehicle to the target station's availability heap
            heapq.heappush(available_vehicles[station], (ready_sec, max_wait_sec, v_id))

            vehicle_last_trip[v_id] = trip

    # --- DEPOT PULL-OUT AND PULL-IN GENERATION ---
    for vehicle in range(start_vehicle_id_counter, vehicle_id_counter):
        first_trip = vehicle_first_trip[vehicle]
        last_trip = vehicle_last_trip[vehicle]

        first_stop, first_route, first_time_sec = (
            first_trip.stop_id,
            first_trip.route_id,
            first_trip.time_sec,
        )
        last_stop, last_route, last_time_sec = (
            last_trip.stop_id,
            last_trip.route_id,
            last_trip.time_sec,
        )

        # Look up nearest/assigned depot and deadhead durations before first trip and after last trip
        depot, deadhead_begin = deadhead_lookup.from_depot(first_stop)
        deadhead_end = deadhead_lookup.get_duration(last_stop, depot)

        # Account for initial terminal staging time plus both depot deadhead legs
        non_service_sec += (config.minimumTerminal * 60) + deadhead_begin + deadhead_end

        depart_trip_name = f"{vehicle}_fromDepot"
        return_trip_name = f"{vehicle}_toDepot"

        # Arrive at first terminal min_terminal_sec prior to first scheduled departure
        depot_depart_sec = first_time_sec - (config.minimumTerminal * 60) - int(deadhead_begin)
        station_arrive_sec = first_time_sec - (config.minimumTerminal * 60)
        depot_return_sec = last_time_sec + int(deadhead_end)

        deadhead_interlining_rows.extend([
            {
                "stop_id": depot,
                "route_id": first_route,
                "trip_id": depart_trip_name,
                "time": seconds_to_time(depot_depart_sec),
                "start": True,
            },
            {
                "stop_id": first_stop,
                "route_id": first_route,
                "trip_id": depart_trip_name,
                "time": seconds_to_time(station_arrive_sec),
                "start": False,
            },
            {
                "stop_id": last_stop,
                "route_id": last_route,
                "trip_id": return_trip_name,
                "time": seconds_to_time(last_time_sec),
                "start": True,
            },
            {
                "stop_id": depot,
                "route_id": first_route,
                "trip_id": return_trip_name,
                "time": seconds_to_time(depot_return_sec),
                "start": False,
            },
        ])

        vehicles_and_trips[depart_trip_name] = vehicle
        vehicles_and_trips[return_trip_name] = vehicle

    return vehicles_and_trips, deadhead_interlining_rows, vehicle_id_counter, non_service_sec


def build_schedule(
        trips: pd.DataFrame,
        deadhead_lookup: DeadheadDistanceLookup,
        gtfs,
        config: Config
) -> tuple[pd.DataFrame, dict[str, tuple[int, int]]]:
    """
    Constructs a baseline (non-interlined) vehicle schedule per route and writes CSV outputs.

    :param trips: DataFrame of trip arrival (``start=False``) and departure (``start=True``) events.
    :param deadhead_lookup: DeadheadDistanceLookup instance for depot and inter-stop travel times.
    :param gtfs: Parsed GTFS dataset providing ``stops`` and ``routes`` tables.
    :param config: Configuration parameters
    :return: A 2-tuple containing:
             1. ``trips``: Consolidated schedule DataFrame with columns
                ``[start_terminal_id, route_id, trip_id, departure_time, arrival_terminal_id, arrival_time, vehicle_id]``.
             2. ``route_vehicle_num``: Dictionary mapping ``route_short_name`` to
                ``[vehicles_required, non_service_sec]`` for baseline evaluation.
    """
    # Attach parent_station identifiers from GTFS stops
    trips = trips.merge(gtfs.stops, on="stop_id")[
        ["stop_id", "route_id", "trip_id", "time", "start", "parent_station"]
    ]

    # Map GTFS route_id to human-readable route_short_name
    route_map = gtfs.routes.set_index("route_id")["route_short_name"].to_dict()
    trips["route_short_name"] = trips["route_id"].map(route_map)

    vehicle_id_counter = 0
    vehicles_and_trips: dict[str, int] = {}
    total_nonservice_sec = 0
    deadhead_rows: list[dict[str, str | bool | int]] = []
    route_vehicle_num: dict[str, tuple[int, int]] = {}

    # Schedule each route independently before interlining optimization
    for route_name in trips["route_short_name"].unique().__iter__():
        tasks_on_route = trips[trips["route_short_name"] == route_name].sort_values(
            "time"
        )
        # Only schedule routes with at least 8 terminal events (4 complete trips)
        if len(tasks_on_route) >= 8:
            vnt, dhr, vi, non_service_sec = schedule_tasks(tasks_on_route, vehicle_id_counter, deadhead_lookup, config)
            vehicles_and_trips.update(vnt)
            route_vehicle_num[route_name] = [vi - vehicle_id_counter, non_service_sec]
            vehicle_id_counter = vi
            deadhead_rows.extend(dhr)
            total_nonservice_sec += non_service_sec

    # Append generated depot deadhead events to the revenue trip events
    trips = pd.concat([trips.drop(columns=["time_sec", "route_short_name", "parent_station"], errors="ignore"), pd.DataFrame(deadhead_rows)],
                      ignore_index=True)

    # Collapse separate departure (start=True) and arrival (start=False) rows into one row per trip
    trips = pd.merge(
        trips[trips["start"]][["stop_id", "route_id", "trip_id", "time"]]
        .rename(columns={"time": "departure_time", "stop_id": "start_terminal_id"}),

        trips[~trips["start"]][["stop_id", "trip_id", "time"]]
        .rename(columns={"time": "arrival_time", "stop_id": "arrival_terminal_id"}),

        on="trip_id",
        how="inner"
    )

    # Join assigned vehicle IDs onto the consolidated trip table
    vehicle_assignment_df = pd.DataFrame(vehicles_and_trips.items(), columns=["trip_id", "vehicle_id"])
    trips = trips.merge(vehicle_assignment_df, on="trip_id", how="inner")

    # Persist baseline schedule and vehicle-to-trip lookup tables to disk
    trips.to_csv("sup_trips.csv", index=False)
    vehicle_assignment_df.to_csv("sup_vehicleAssignments.csv", index=False)

    return trips, route_vehicle_num

"""
GTFS Revenue Trip Task List Builder.
"""

import datetime
import pandas as pd
from gtfs_parser import GTFS
from Configuration import Config

def build_task_list(gtfs_data: GTFS, config: Config) -> pd.DataFrame:
    """
    Constructs a DataFrame of trip endpoint events (departures and arrivals) for a given date.

    :param gtfs_data: Parsed :class:`GTFS` container exposing ``routes``, ``trips``,
                      ``calendar``, ``calendar_dates``, and ``stop_times`` DataFrames.
    :param config: Configuration parameters
    :return: DataFrame containing two rows per active trip (origin and destination) with columns:
             ``["route_id", "trip_id", "time", "stop_id", "start"]``, where ``start`` is
             ``True`` for origin events and ``False`` for destination events.
    """
    # Filter GTFS routes matching the requested route_type codes (e.g., bus routes)
    bus_route_ids = gtfs_data.routes.loc[gtfs_data.routes["route_type"].isin(config.routeTypes), "route_id"]

    # Retain trips belonging to the filtered routes
    bus_trips = gtfs_data.trips.loc[gtfs_data.trips["route_id"].isin(bus_route_ids), ["route_id", "trip_id", "service_id"]]

    # Filter trips by active service_id on schedule_date using calendar and calendar_dates exceptions
    if gtfs_data.calendar is not None and gtfs_data.calendar_dates is not None:
        # Select regular weekly services active on schedule_date's weekday and date range,
        # excluding services cancelled on this date (exception_type == "2") via left-anti join
        relevant_services = gtfs_data.calendar[
            (gtfs_data.calendar[config.date.strftime("%A").lower()] == "1") &
            (gtfs_data.calendar["start_date"] <= config.date.strftime("%Y%m%d")) &
            (gtfs_data.calendar["end_date"] >= config.date.strftime("%Y%m%d"))
            ].merge(
            gtfs_data.calendar_dates[
                (gtfs_data.calendar_dates["date"] == config.date.strftime("%Y%m%d")) &
                (gtfs_data.calendar_dates["exception_type"] == "2")
                ],
            on="service_id",
            how="left_anti"
        )["service_id"]
        # Append special/added services explicitly activated on schedule_date (exception_type == "1")
        relevant_services = pd.concat([
            relevant_services,
            gtfs_data.calendar_dates[
                (gtfs_data.calendar_dates["date"] == config.date.strftime("%Y%m%d")) &
                (gtfs_data.calendar_dates["exception_type"] == "1")
            ]["service_id"]
        ])
        # Keep only trips operating under an active service_id
        bus_trips = bus_trips.merge(relevant_services, on="service_id", how="inner")[["route_id", "trip_id"]]

    # Join filtered trips with stop_times to obtain stop sequences and arrival/departure timestamps
    stop_times = gtfs_data.stop_times[["trip_id", "arrival_time", "departure_time", "stop_id", "stop_sequence"]]
    st = stop_times.merge(bus_trips, on="trip_id", how="inner")

    # Sort sequentially by trip and stop sequence to cleanly locate endpoints
    st_sorted = st.sort_values(["trip_id", "stop_sequence"])

    # Extract each trip's origin terminal event (marked start=True)
    first_stops = (st_sorted.groupby("trip_id", as_index=False).first()
                   [["route_id", "trip_id", "arrival_time", "stop_id"]]
                   .rename(columns={"arrival_time": "time"}))
    first_stops["start"] = True

    # Extract each trip's destination terminal event (marked start=False)
    last_stops = (st_sorted.groupby("trip_id", as_index=False).last()
                  [["route_id", "trip_id", "departure_time", "stop_id"]]
                  .rename(columns={"departure_time": "time"}))
    last_stops["start"] = False

    # Combine origin and destination events into a unified task event table
    trip_data = pd.concat([first_stops, last_stops], ignore_index=True)
    return trip_data

"""
Vehicle Depot Location Parser.
"""

import pandas as pd

def read_depot(file_path: str) -> pd.DataFrame:
    """
    Loads depot records from a CSV file and casts geographic coordinates to floats.

    Expects the input CSV to contain at least ``stop_id``, ``stop_lon``, and ``stop_lat``
    columns matching the GTFS stops schema.

    :param file_path: Path to the CSV file containing vehicle depot definitions.
    :return: DataFrame of depot locations
    """
    depots_df = pd.read_csv(file_path)
    depots_df["stop_lon"] = depots_df["stop_lon"].astype(float)
    depots_df["stop_lat"] = depots_df["stop_lat"].astype(float)
    return depots_df
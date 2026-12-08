"""
Deadhead Travel Time Calculation and Lookup Module.

Computes or loads a sparse matrix of pairwise deadhead travel durations between trip
starting stops, depot locations, and trip ending stops using the OpenRouteService Matrix
API.
"""
from Configuration import Config
from collections import defaultdict
import numpy as np
from gtfs_parser import GTFS
from openrouteservice import Client
import pandas as pd
from scipy import sparse as sp
import sys


class DeadheadDistanceLookup:
    """
    Lookup wrapper around a precomputed sparse deadhead duration matrix.

    Maps GTFS ``stop_id`` values (which may appear in both starting and ending roles)
    to their corresponding row/column indices in the matrix and provides helper methods
    for querying travel durations, nearest depots, and submatrices for candidate
    interlining stations.
    """

    def __init__(self, deadhead_mat: sp.csc_array, starting_stops: pd.Series, depot_stops: pd.Series, ending_stops: pd.Series):
        """
        Initializes the lookup index mapping stop IDs to matrix coordinates.

        :param deadhead_mat: Pairwise travel durations (in seconds), ordered along both axes as
                    ``[starting_stops, depot_stops, ending_stops]``.
        :param starting_stops: Series of GTFS ``stop_id`` values where revenue trips depart.
        :param depot_stops: Series of GTFS ``stop_id`` values representing vehicle depots.
        :param ending_stops: Series of GTFS ``stop_id`` values where revenue trips arrive.
        """
        self.depots = depot_stops               # Pandas Series containing the list of depots
        self.matrix = deadhead_mat              # Matrix with all the Deadheading costs to get from one stop to another
        self.stop_to_index = defaultdict(list)  # That maps all stop_ids to their indices in the matrix

        # Concatenate stop IDs in the exact row/column order used when building deadhead_mat
        all_stops = pd.concat([
            starting_stops,
            depot_stops,
            ending_stops
        ], ignore_index=True)
        # Record all matrix indices where each stop_id appears (first = origin role, last = destination role)
        for idx, stop_id in enumerate(all_stops):
            self.stop_to_index[stop_id].append(idx)

    def from_depot(self, stop_id: str) -> tuple[str, int]:
        """
        Finds the depot with the shortest deadhead travel time for a given stop.

        :param stop_id: GTFS ``stop_id`` of the terminal stop to query.
        :return: Tuple ``(depot_stop_id, min_duration_sec)`` for the closest depot.
        """
        minTime = sys.maxsize
        dep = ""
        for depot in self.depots:
            time = self.get_duration(stop_id,depot)
            if time < minTime:
                minTime = time
                dep = depot

        if dep == "":
            print(self.stop_to_index[stop_id])
            raise Exception(f"Stop ID {stop_id} was not found in the compiled deadhead matrix.")
        return dep, minTime

    def get_duration(self, origin_id: str, destination_id: str) -> int:
        """
        Retrieves the deadhead travel duration (in seconds) from ``origin_id`` to ``destination_id``.

        Uses the first recorded index for ``origin_id`` (origin block) and the last recorded
        index for ``destination_id`` (destination block) to index into ``self.matrix``.

        :param origin_id: GTFS ``stop_id`` of the departure/origin stop.
        :param destination_id: GTFS ``stop_id`` of the arrival/destination stop.
        :return: Travel duration in seconds.
        """
        try:
            from_idx = self.stop_to_index[origin_id][0]
            to_idx = self.stop_to_index[destination_id][-1]
            return self.matrix[from_idx, to_idx]

        except KeyError as e:
            raise KeyError(f"Stop ID {e} was not found in the compiled deadhead matrix.")

    def construct_mat(self, stops: list[tuple[str, str, str]]) -> np.ndarray:
        """
        Constructs a dense pairwise deadhead duration matrix across candidate station route groups..

        :param stops: Sequence of station route lists, where each element contains tuples of
                      ``(start_stop_id, end_stop_id, route_id)``.
        :return: 2D NumPy array of shape ``(len(stops), len(stops))`` containing travel durations in seconds.
        """
        res = np.zeros((len(stops), len(stops)))
        for x_idx, x_stop_tuple in enumerate(stops):
            for y_idx, y_stop_tuple in enumerate(stops):
                res[x_idx][y_idx] = self.get_duration(x_stop_tuple[0][0], y_stop_tuple[0][1])
        return res


def calculate_all_deadheads(trips: pd.DataFrame, depots: pd.DataFrame, parsed_gtfs: GTFS, config : Config) -> DeadheadDistanceLookup:
    """
    Builds or loads the deadhead travel-time matrix and returns a :class:`DeadheadDistanceLookup`.

    :param trips: DataFrame of trip terminal events containing
    :param depots: DataFrame of depot locations
    :param parsed_gtfs: Parsed GTFS dataset
    :param config: Configuration parameters

    :return: An initialized :class:`DeadheadDistanceLookup` instance.
    """
    # Deduplicate terminal stops by role (start vs. end) and join longitude/latitude coordinates
    trips = (trips[['stop_id', 'start']].drop_duplicates()
             .merge(parsed_gtfs.stops[['stop_id', 'stop_lon', 'stop_lat']], on='stop_id'))
    startingPoints = trips[trips["start"]]
    endingPoints = trips[trips["start"] == False]

    if config.generateDeadheadMat:
        coords = list(pd.concat([
            startingPoints[["stop_lon", "stop_lat"]],
            depots[["stop_lon", "stop_lat"]],
            endingPoints[["stop_lon", "stop_lat"]],
        ], ignore_index=True).itertuples(index=False, name=None))

        # Construct Matrix of Deadheading Distances (rows = origins [starts + depots], cols = destinations [depots + ends])
        deadhead_mat : sp.lil_array = sp.lil_array((len(coords), len(coords)), dtype= int)
        ors_client = Client(key=config.api_key)
        # Query OpenRouteService in 50x50 batches to respect API matrix size limits
        for i in range(0, startingPoints.shape[0] + depots.shape[0], 50):
            for j in range(startingPoints.shape[0], len(coords), 50):
                resp = ors_client.distance_matrix(
                    locations=coords,
                    sources=list(range(i, min(len(coords), i + 50))),
                    destinations=list(range(j, min(len(coords), j + 50))),
                    metrics=["duration"],
                )
                deadhead_mat[i:min(len(coords), i + 50), j:min(len(coords), j + 50)] = resp['durations']
        # Convert to Compressed Sparse Column format and persist to disk
        deadhead_mat : sp.csc_array = deadhead_mat.tocsc()
        sp.save_npz(config.deadheadFile, deadhead_mat)
    else:
        # Load precomputed sparse deadhead duration matrix from disk
        deadhead_mat : sp.csc_array = sp.csc_array(sp.load_npz(config.deadheadFile))

    return DeadheadDistanceLookup(deadhead_mat, startingPoints['stop_id'], depots['stop_id'], endingPoints['stop_id'])

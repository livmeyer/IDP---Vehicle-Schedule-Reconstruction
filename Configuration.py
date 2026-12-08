"""
Defines project Configuration Schema.
"""

import json
from datetime import datetime
from pydantic import BaseModel


class Config(BaseModel):
    """
    Validated configuration parameters
    """
    gtfs_path: str = ""                 # File path to GTFS data
    depot_path: str = ""                # Path to the depot location file
    routeTypes: list[str] = []          # List of GTFS route types to include in processing
    date: datetime = datetime.today()   # Target date for schedule extraction
    generateDeadheadMat: bool = True    # Flag indicating whether to compute a new deadhead matrix
    api_key: str = ""                   # API key for OpenStreetMap routing services
    deadheadFile: str = "config.json"   # Target file path for loading or saving the deadhead matrix
    minimumTerminal: int = 5            # Minimum required terminal buffer time (in minutes)
    maximumTerminal: int = 40           # Maximum allowable terminal buffer time (in minutes)
    calculateInterlining: bool = True   # Flag enabling interlining detection across routes
    interlining_Transition: int = 1     # Buffer time required when transitioning between interlined routes
    maxInterliningDeadhead: int = 5     # Maximum allowable deadhead time for interlining transfers

    @classmethod
    def generate_config(cls, filepath: str = 'config.json'):
        """
        Generates a default config file

        :param filepath: Destination path
        """
        default_config = cls()
        with open(filepath, "w") as json_file:
            json.dump(default_config.model_dump(), json_file, indent=4)


def load_config(filepath: str = 'config.json') -> Config:
    """
    Reads a JSON configuration file and validates it into a `Config` instance.

    :param filepath: Path to the JSON configuration file to load.
    :return: Populated `Config` object.
    """
    with open(filepath) as json_file:
        config = json.load(json_file)
        return Config(**config)

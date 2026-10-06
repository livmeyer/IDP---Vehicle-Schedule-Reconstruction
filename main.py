import argparse
from ftplib import print_line

import gtfs_parser

import Configuration
import Deadhead_Calculator
import Depot_Parser
import Interlining
import Scheduler
import Task_List_Builder


def print_message(message: str):
    print("-" * 100)
    print(message)


def create_schedule(config_path: str = 'config.json'):
    # Parse Config
    print_message("Reading Config")
    config = Configuration.load_config(config_path)

    # Parse GTFS
    print_message("Reading GTFS Archive")
    gtfs_data = gtfs_parser.GTFSFactory(config.gtfs_path)

    # Parse Depots
    print_message("Reading Depots")
    depots = Depot_Parser.read_depot(config.depot_path)

    # Identify Bus Tasks
    print_message("Identifying Bus Tasks")
    tasks = Task_List_Builder.build_task_list_no_block(gtfs_data, config.date, config.routeTypes)

    # Identify Deadheading Distances
    print_message("Calculate Deadheading Costs")
    deadhead_lookup = Deadhead_Calculator.calculate_all_deadheads(tasks, depots, gtfs_data, config.generateDeadheadMat, config.api_key,
                                                                 config.deadheadFile)

    # Construct Vehicle Schedule
    print_message("Calculating Vehicle Schedule")
    trips, vehicles_line = Scheduler.build_schedule(tasks, deadhead_lookup, gtfs_data, config)

    # Create Interlining Connections
    print_message("Find suitable Interlining")
    Interlining.interlining(tasks, gtfs_data, deadhead_lookup, vehicles_line, config, trips)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(
        prog='Vehicle Schedule Builder',
        description='A Program to reconstruct a possible Vehicle Schedule from GTFS Archive',
        epilog='TUM - Lehrstuhl für Verkehrstechnik - 2026')
    parser.add_argument('--generate-config', nargs='?', const='config.json', default=argparse.SUPPRESS,
                        help='Generate an empty config file to call; Defaults to "config.json"')
    parser.add_argument('--config', nargs='?', default='config.json',
                        help='Config file path; Defaults to "config.json"')
    args = parser.parse_args()

    if 'generate_config' in args:
        Configuration.Config.generate_config(
            args.generate_config if args.generate_config is not None else 'config.json')
    else:
        create_schedule(args.config)

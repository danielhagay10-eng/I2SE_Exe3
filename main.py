"""Command-line entry point for the Smart Elevator Allocation Simulator.

Supports five main workflows aligned with the shared class contract:
    1. Interactive GUI with startup dialog asking for floors, elevators, and calls:
           python main.py --gui
    2. Direct custom building size (headless or GUI) without editing any JSON:
           python main.py --floors 100 --elevators 5 --num-calls 150 --profile UP_PEAK
           python main.py --floors 100 --elevators 5 --gui --speed 10
    3. Full end-to-end headless run from a JSON config:
           python main.py
           python main.py --config data/skyscraper_100.json --num-calls 150
    4. Run simulator on an existing contract `requests.csv`:
           python main.py --config data/building_config.json --requests path/to/requests.csv --output output/output.csv
    5. Generate a standalone `requests.csv` file only:
           python main.py --generate-only --num-calls 100 --duration 600 --profile UP_PEAK --save-requests output/requests.csv
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from simulator import (
    Building,
    ElevatorAllocator,
    RequestGenerator,
    SimulationEngine,
)
from simulator.gui import launch_gui

DEFAULT_CONFIG_PATH = Path("data") / "building_config.json"
DEFAULT_REQUESTS_OUT = Path("output") / "requests.csv"
DEFAULT_OUTPUT_PATH = Path("output") / "output.csv"


def build_arg_parser() -> argparse.ArgumentParser:
    """Create and return the CLI argument parser for `main.py`."""
    parser = argparse.ArgumentParser(
        description="Smart Elevator Allocation Simulator (Destination Dispatch)"
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help=(
            f"Path to SimulationConfig JSON file (default in headless mode: {DEFAULT_CONFIG_PATH}; "
            "omitting --config with --gui opens the interactive setup dialog)."
        ),
    )
    parser.add_argument(
        "--floors",
        type=int,
        default=None,
        help="Dynamically build a custom tower with this many floors (>= 2) instead of loading a JSON file.",
    )
    parser.add_argument(
        "--min-floor",
        type=int,
        default=0,
        help="Lowest floor index when using --floors/--elevators (default: 0; e.g., -2 for basement).",
    )
    parser.add_argument(
        "--elevators",
        type=int,
        default=None,
        help="Dynamically build a custom tower with this many elevators (>= 1) instead of loading a JSON file.",
    )
    parser.add_argument(
        "--no-smart-zoning",
        action="store_true",
        help="When using --floors/--elevators, make every elevator serve all floors (disables local/express zoning).",
    )
    parser.add_argument(
        "--requests",
        type=Path,
        default=None,
        help="Path to an existing contract requests.csv to simulate (skips generation).",
    )
    parser.add_argument(
        "--save-requests",
        type=Path,
        default=DEFAULT_REQUESTS_OUT,
        help=f"Where to save generated requests.csv when --requests is not provided (default: {DEFAULT_REQUESTS_OUT}).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help=f"Destination path for contract output.csv (default: {DEFAULT_OUTPUT_PATH}).",
    )
    parser.add_argument(
        "--export-excel",
        type=Path,
        default=None,
        help="Optional destination path to export a multi-sheet per-elevator Excel (.xlsx) report.",
    )
    parser.add_argument(
        "--num-calls",
        type=int,
        default=50,
        help="Number of passenger calls to generate when --requests is omitted (default: 50).",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=300.0,
        help="Time horizon in seconds for generated requests (default: 300.0).",
    )
    parser.add_argument(
        "--profile",
        choices=("UNIFORM", "UP_PEAK", "DOWN_PEAK"),
        default="UNIFORM",
        help="Traffic profile for generated requests (default: UNIFORM).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="Optional random seed override for RequestGenerator (defaults to config seed).",
    )
    parser.add_argument(
        "--dt",
        type=float,
        default=0.1,
        help="Simulation time step resolution in seconds (default: 0.1).",
    )
    parser.add_argument(
        "--mode",
        choices=("LOCAL", "ESP32"),
        default="LOCAL",
        help="Allocator execution mode (default: LOCAL).",
    )
    parser.add_argument(
        "--esp32-endpoint",
        type=str,
        default=None,
        help="ESP32 endpoint URL/address when running with --mode ESP32 (e.g. http://192.168.1.50).",
    )
    parser.add_argument(
        "--esp32-timeout",
        type=float,
        default=5.0,
        help="HTTP timeout in seconds for ESP32 allocator requests (default: 5.0).",
    )
    parser.add_argument(
        "--esp32-fallback",
        action="store_true",
        help="Fall back to LOCAL allocator if the ESP32 endpoint is unreachable or times out.",
    )
    parser.add_argument(
        "--generate-only",
        action="store_true",
        help="Generate and save requests.csv without running the simulation.",
    )
    parser.add_argument(
        "--gui",
        action="store_true",
        help="Launch the interactive Tkinter visualizer instead of running headlessly.",
    )
    parser.add_argument(
        "--speed",
        type=float,
        default=1.0,
        help="Initial GUI playback speed multiplier (0.25 to 50.0, preserves exact time ratio; default: 1.0).",
    )
    return parser


def format_metrics_report(
    building: Building,
    metrics: dict,
    output_path: Path,
    requests_source: str,
) -> str:
    """Format a human-readable summary report of the completed simulation run.

    Args:
        building: The simulated `Building` instance.
        metrics: Metrics dictionary returned by `SimulationEngine.get_metrics()`.
        output_path: Path where `output.csv` was exported.
        requests_source: Short description of where the requests came from.

    Returns:
        Multi-line formatted report string suitable for terminal output.
    """
    lines = [
        "=" * 58,
        f"Smart Elevator Simulation Complete — {building.name}",
        "=" * 58,
        f"Seed                  : {building.seed}",
        f"Floors                : {building.min_floor}..{building.max_floor} ({len(building.floors)} floors)",
        f"Elevators             : {', '.join(e.elevator_id for e in building.elevators)}",
        f"Requests source       : {requests_source}",
        f"Output CSV            : {output_path}",
        "-" * 58,
        f"Total requests        : {metrics['total_requests']}",
        f"Completed requests    : {metrics['completed_requests']}",
        f"Re-issued (full car)  : {metrics['reissued_requests']}",
        f"Avg waiting time      : {metrics['avg_waiting_time_s']:.2f} s",
        f"Avg ride time         : {metrics['avg_ride_time_s']:.2f} s",
        f"Avg total system time : {metrics['avg_system_time_s']:.2f} s",
        f"Total system time     : {metrics['total_system_time_s']:.2f} s",
        f"Simulation duration   : {metrics['simulation_duration_s']:.2f} s",
        "=" * 58,
    ]
    return "\n".join(lines)


def run_simulation_cli(args: argparse.Namespace) -> dict:
    """Execute the requested CLI workflow (GUI setup dialog, generate-only, or headless run).

    Args:
        args: Parsed CLI arguments from `build_arg_parser()`.

    Returns:
        Summary dictionary (either `SimulationEngine.get_metrics()` or generation metadata
        when `args.generate_only` is True).
    """
    if args.generate_only and args.gui:
        raise ValueError("--generate-only cannot be combined with --gui.")

    using_custom_size = args.floors is not None or args.elevators is not None
    if using_custom_size and args.config is not None:
        raise ValueError("Cannot combine --config with --floors/--elevators.")

    # Interactive GUI startup dialog when user runs `python main.py --gui` without specifying
    # a fixed --config file, --floors/--elevators, or --requests file.
    if args.gui and not using_custom_size and args.config is None and args.requests is None:
        return launch_gui(
            dt=args.dt,
            initial_speed=args.speed,
            output_path=args.output,
            mode=args.mode,
            esp32_endpoint=args.esp32_endpoint,
            esp32_timeout_s=args.esp32_timeout,
            fallback_to_local=args.esp32_fallback,
            prompt_on_start=True,
            setup_defaults={
                "num_calls": args.num_calls,
                "duration": args.duration,
                "profile": args.profile,
                "speed": args.speed,
                "seed": 42 if args.seed is None else args.seed,
                "smart_zoning": not args.no_smart_zoning,
            },
        )

    # 1. Build or load validated Building configuration (SimulationConfig JSON)
    custom_config: dict | None = None
    if using_custom_size:
        num_floors = 20 if args.floors is None else args.floors
        num_elevators = 3 if args.elevators is None else args.elevators
        custom_config = Building.create_custom_config(
            num_floors=num_floors,
            num_elevators=num_elevators,
            min_floor=args.min_floor,
            seed=42 if args.seed is None else args.seed,
            smart_zoning=not args.no_smart_zoning,
        )
        building = Building(custom_config)
        resolved_config_path: Path | None = None
    else:
        resolved_config_path = args.config if args.config is not None else DEFAULT_CONFIG_PATH
        building = Building.from_json(resolved_config_path)

    generator = RequestGenerator(building, seed=args.seed)

    # 2. Load existing requests.csv or generate a new deterministic request stream
    if args.requests is not None:
        if args.generate_only:
            raise ValueError("--generate-only cannot be combined with --requests.")
        calls = generator.load_calls_csv(args.requests, validate_building=True)
        requests_source = f"loaded from {args.requests}"
    else:
        calls = generator.generate(
            num_calls=args.num_calls,
            duration=args.duration,
            profile=args.profile,
        )
        generator.save_calls_csv(calls, args.save_requests)
        requests_source = (
            f"generated ({len(calls)} calls, {args.profile}, saved to {args.save_requests})"
        )

    if args.generate_only:
        print(
            f"Generated {len(calls)} requests ({args.profile}, seed={generator.seed}) "
            f"-> {args.save_requests}"
        )
        return {
            "generated_calls": len(calls),
            "requests_path": str(args.save_requests),
            "profile": args.profile,
            "seed": generator.seed,
        }

    # 3a. Interactive Tkinter GUI mode with explicit config or --floors/--elevators
    if args.gui:
        return launch_gui(
            config_path=resolved_config_path,
            config_dict=custom_config,
            calls_template=calls,
            dt=args.dt,
            initial_speed=args.speed,
            output_path=args.output,
            mode=args.mode,
            esp32_endpoint=args.esp32_endpoint,
            esp32_timeout_s=args.esp32_timeout,
            fallback_to_local=args.esp32_fallback,
            setup_defaults={
                "num_floors": len(building.floors),
                "min_floor": building.min_floor,
                "num_elevators": len(building.elevators),
                "num_calls": len(calls),
                "duration": args.duration,
                "profile": args.profile,
                "speed": args.speed,
                "seed": building.seed,
                "smart_zoning": not args.no_smart_zoning,
            },
        )

    # 3b. Headless simulation engine and export contract output.csv
    allocator = ElevatorAllocator(
        mode=args.mode,
        esp32_endpoint=args.esp32_endpoint,
        esp32_timeout_s=args.esp32_timeout,
        fallback_to_local=args.esp32_fallback,
    )
    engine = SimulationEngine(building=building, allocator=allocator, calls=calls, dt=args.dt)
    metrics = engine.run()
    engine.export_output(args.output)
    if args.export_excel is not None:
        excel_path = engine.export_excel_report(args.export_excel)
        print(f"Exported per-elevator Excel report -> {excel_path}")

    print(format_metrics_report(building, metrics, args.output, requests_source))
    return metrics


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments, run the workflow, and return a standard process exit code."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    try:
        run_simulation_cli(args)
        return 0
    except (FileNotFoundError, ValueError, KeyError, NotImplementedError, RuntimeError) as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

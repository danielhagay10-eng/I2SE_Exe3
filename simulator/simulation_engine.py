from __future__ import annotations

import csv
import random
from pathlib import Path
from typing import Callable

from simulator.allocator import ElevatorAllocator
from simulator.building import Building
from simulator.call import Call, _is_strict_number


class SimulationEngine:
    """Coordinates the virtual clock, dispatching, elevator kinematics, `output.csv`, and metrics.

    Implements the full PC simulation loop described in `docs/design.md` and
    `docs/low_level_design.md`:
        - Initializes a deterministic RNG from `building.seed` for stochastic `boarding_time_s`.
        - Dispatches each `Call` at its arrival time (`call.time_s`) via `allocator.allocate()`.
        - Emits `ASSIGN`, `PICKUP`, and `DROPOFF` records strictly matching `OutputCsvRow`
          (`request_id,time_s,src,dst,elevator_id,event,floor`) from Contract Section 12.
        - Handles full-elevator rejections by issuing a new `Call` with a unique `request_id`
          per Contract Section 9.
        - Supports an optional `on_tick(current_time, building)` callback for real-time GUI playback.
    """

    OUTPUT_CSV_HEADER = (
        "request_id",
        "time_s",
        "src",
        "dst",
        "elevator_id",
        "event",
        "floor",
    )

    def __init__(
        self,
        building: Building,
        allocator: ElevatorAllocator,
        calls: list[Call],
        dt: float = 0.1,
    ) -> None:
        """Initialize the simulation engine with a building, allocator, and request stream.

        Args:
            building: Validated `Building` instance (also supplies deterministic `building.seed`).
            allocator: Active `ElevatorAllocator` (`"LOCAL"` or `"ESP32"`).
            calls: List of `Call` requests to serve (automatically sorted by `(time_s, request_id)`).
            dt: Positive simulation time step resolution in seconds (default `0.1`).

        Raises:
            ValueError: If any argument has an invalid type, `dt <= 0`, or `calls` contains
                duplicate `request_id` values.
        """
        if not isinstance(building, Building):
            raise ValueError(
                f"Expected a Building instance, got {type(building).__name__}."
            )
        if not isinstance(allocator, ElevatorAllocator):
            raise ValueError(
                f"Expected an ElevatorAllocator instance, got {type(allocator).__name__}."
            )
        if not isinstance(calls, list):
            raise ValueError(f"Expected a list of Call objects, got {type(calls).__name__}.")
        if not _is_strict_number(dt) or dt <= 0:
            raise ValueError(f"dt must be a positive finite number, got {dt!r}.")

        seen_ids: set[str] = set()
        for call in calls:
            if not isinstance(call, Call):
                raise ValueError(
                    f"Every item in calls must be a Call, got {type(call).__name__}."
                )
            if call.request_id in seen_ids:
                raise ValueError(
                    f"Duplicate request_id {call.request_id!r} in simulation calls."
                )
            seen_ids.add(call.request_id)

        self.building: Building = building
        self.allocator: ElevatorAllocator = allocator
        self.calls: list[Call] = sorted(calls, key=lambda c: (c.time_s, c.request_id))
        self.current_time: float = 0.0
        self.dt: float = float(dt)
        self.output_records: list[dict] = []

        # Deterministic RNG seeded from SimulationConfig.seed for boarding/exiting times
        self._rng: random.Random = random.Random(building.seed)
        # Tracks all calls including any re-issued calls caused by full elevators
        self._all_calls: list[Call] = list(self.calls)
        self._used_request_ids: set[str] = set(seen_ids)
        self._reissued_count: int = 0

    def _all_elevators_idle(self) -> bool:
        """Return True only when every elevator is IDLE with no pending stops or active calls."""
        return all(
            e.state == "IDLE" and not e.stop_queue and not e.active_calls
            for e in self.building.elevators
        )

    def _next_reissue_request_id(self, original_id: str) -> str:
        """Generate a unique new `request_id` for a passenger rejected by a full elevator."""
        suffix = 1
        while True:
            candidate = f"{original_id}_retry{suffix}"
            if candidate not in self._used_request_ids:
                self._used_request_ids.add(candidate)
                return candidate
            suffix += 1

    def _dispatch_call(self, call: Call) -> None:
        """Allocate a single incoming `call` and record its contract `ASSIGN` event row.

        Per Contract Section 12, the `ASSIGN` event records `time_s = call.time_s` and
        `floor = call.src`.
        """
        elevator_id = self.allocator.allocate(
            self.building, call, current_time=self.current_time
        )
        self.output_records.append(
            {
                "request_id": call.request_id,
                "time_s": call.time_s,
                "src": call.src,
                "dst": call.dst,
                "elevator_id": elevator_id,
                "event": "ASSIGN",
                "floor": call.src,
            }
        )

    def run(
        self,
        on_tick: Callable[[float, Building], None] | None = None,
        max_time_s: float | None = None,
    ) -> dict:
        """Execute the full simulation loop until all requests are served and elevators are IDLE.

        At each simulation step:
            1. Dispatches all pending calls whose `time_s <= current_time`.
            2. Invokes the optional `on_tick(current_time, building)` GUI callback.
            3. Advances every elevator by `self.dt` using the shared deterministic RNG.
            4. Logs all emitted `DROPOFF` and `PICKUP` events to `self.output_records`.
            5. Re-issues any full-car rejected passengers as new requests with fresh `request_id`s.

        When running headless (`on_tick is None`) and all elevators are idle with a gap before
        the next incoming request, the clock fast-forwards directly to that request's `time_s`
        without affecting determinism.

        Args:
            on_tick: Optional callback `on_tick(current_time, building)` invoked each tick.
            max_time_s: Optional safety upper bound on virtual simulation time in seconds.

        Returns:
            Summary metrics dictionary produced by `self.get_metrics()`.

        Raises:
            RuntimeError: If `max_time_s` is exceeded before all requests complete.
        """
        if max_time_s is not None and (not _is_strict_number(max_time_s) or max_time_s < 0):
            raise ValueError(
                f"max_time_s must be a non-negative number or None, got {max_time_s!r}."
            )

        pending: list[Call] = list(self.calls)
        eps = 1e-9

        while pending or not self._all_elevators_idle():
            if max_time_s is not None and self.current_time > max_time_s + eps:
                raise RuntimeError(
                    f"Simulation exceeded max_time_s={max_time_s}s with "
                    f"{len(pending)} pending calls remaining."
                )

            # Fast-forward idle gaps during headless runs so sparse schedules finish rapidly
            if on_tick is None and pending and self._all_elevators_idle():
                next_call_t = pending[0].time_s
                if next_call_t > self.current_time + eps:
                    self.current_time = next_call_t

            # 1. Dispatch every call that has arrived by `self.current_time`
            while pending and pending[0].time_s <= self.current_time + eps:
                call = pending.pop(0)
                self._dispatch_call(call)

            # 2. Optional GUI / telemetry callback for the current tick
            if on_tick is not None:
                on_tick(self.current_time, self.building)

            # Exit cleanly if nothing remains pending and all elevators are idle
            if not pending and self._all_elevators_idle():
                break

            # 3. Advance all elevators by `self.dt` and collect PICKUP/DROPOFF events
            tick_events: list[dict] = []
            next_time = round(self.current_time + self.dt, 9)
            reissued_calls: list[Call] = []

            for elevator in self.building.elevators:
                tick_events.extend(
                    elevator.step(self.dt, self.current_time, rng=self._rng)
                )

                # Contract Section 9: if car arrived full, passenger emits a new Request
                for rejected in elevator.pop_rejected_calls():
                    new_id = self._next_reissue_request_id(rejected.request_id)
                    new_call = Call(
                        request_id=new_id,
                        time_s=next_time,
                        src=rejected.src,
                        dst=rejected.dst,
                    )
                    reissued_calls.append(new_call)
                    self._all_calls.append(new_call)
                    self._reissued_count += 1

            # Sort events chronologically within the tick (Timsort preserves DROPOFF before PICKUP)
            tick_events.sort(key=lambda record: record["time_s"])
            self.output_records.extend(tick_events)

            if reissued_calls:
                pending.extend(reissued_calls)
                pending.sort(key=lambda c: (c.time_s, c.request_id))

            # 4. Advance virtual simulation clock
            self.current_time = next_time

        return self.get_metrics()

    @staticmethod
    def _format_time_s(time_s: float) -> str:
        """Format `time_s` cleanly with `.` decimal point (2 decimals when exact, else up to 6)."""
        rounded_2 = round(time_s, 2)
        if abs(time_s - rounded_2) < 1e-6:
            return f"{rounded_2:.2f}"
        formatted = f"{time_s:.6f}".rstrip("0").rstrip(".")
        return formatted if formatted else "0.00"

    def export_output(self, output_path: str | Path) -> None:
        """Write all recorded events to UTF-8 `output.csv` strictly matching Contract Section 12.

        Writes exact header:
            `request_id,time_s,src,dst,elevator_id,event,floor`
        sorted stably by `time_s` ascending (preserving `ASSIGN`, `DROPOFF`, `PICKUP` order
        within identical timestamps).

        Args:
            output_path: Destination path for `output.csv` (parent dirs created automatically).
        """
        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)

        # Stable sort by timestamp keeps exact chronological event order
        sorted_records = sorted(self.output_records, key=lambda r: r["time_s"])

        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, delimiter=",")
            writer.writerow(self.OUTPUT_CSV_HEADER)
            for record in sorted_records:
                writer.writerow(
                    [
                        record["request_id"],
                        self._format_time_s(float(record["time_s"])),
                        record["src"],
                        record["dst"],
                        record["elevator_id"],
                        record["event"],
                        record["floor"],
                    ]
                )

    def get_metrics(self) -> dict:
        """Compute aggregate performance metrics defined in Contract Section 12.

        Metrics across all completed calls:
            - Waiting time: `PICKUP - ASSIGN` (`call.waiting_time()`)
            - Ride time: `DROPOFF - PICKUP` (`call.ride_time()`)
            - Total system time (primary objective): `DROPOFF - ASSIGN` (`call.total_time()`)

        Returns:
            Dictionary containing request counts, total/average waiting, ride, and system times,
            and final simulation duration in seconds.
        """
        completed = [
            call
            for call in self._all_calls
            if call.pickup_time is not None and call.arrival_time is not None
        ]

        total_waiting = sum(call.waiting_time() or 0.0 for call in completed)
        total_ride = sum(call.ride_time() or 0.0 for call in completed)
        total_system = sum(call.total_time() or 0.0 for call in completed)
        count = len(completed)

        return {
            "total_requests": len(self.calls),
            "completed_requests": count,
            "reissued_requests": self._reissued_count,
            "total_waiting_time_s": total_waiting,
            "avg_waiting_time_s": total_waiting / count if count > 0 else 0.0,
            "total_ride_time_s": total_ride,
            "avg_ride_time_s": total_ride / count if count > 0 else 0.0,
            "total_system_time_s": total_system,
            "avg_system_time_s": total_system / count if count > 0 else 0.0,
            "simulation_duration_s": self.current_time,
        }

    def __repr__(self) -> str:
        """Return a concise developer-friendly summary of the simulation engine state."""
        return (
            f"SimulationEngine(building={self.building.name!r}, "
            f"calls={len(self.calls)}, current_time={self.current_time:.2f}s, "
            f"records={len(self.output_records)})"
        )

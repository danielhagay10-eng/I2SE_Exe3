from __future__ import annotations

import math

from simulator.building import Building
from simulator.call import Call
from simulator.elevator import Elevator


class ElevatorAllocator:
    """Assigns each incoming Destination Dispatch `Call` to the optimal eligible elevator.

    Supports two modes defined in `docs/low_level_design.md`:
        - `"LOCAL"`: Runs the marginal-system-time insertion heuristic locally in Python.
        - `"ESP32"`: Reserved for the final hardware-in-the-loop phase (currently raises
          `NotImplementedError` until the local simulator, generator, and GUI are verified).
    """

    _VALID_MODES = frozenset({"LOCAL", "ESP32"})
    # Large penalty applied only if an insertion would temporarily exceed `max_persons`,
    # ensuring feasible insertions always win while preventing crashes if all cars are full.
    _CAPACITY_OVERFLOW_PENALTY_S = 1_000_000.0

    def __init__(
        self, mode: str = "LOCAL", esp32_endpoint: str | None = None
    ) -> None:
        """Initialize the allocator in `"LOCAL"` or `"ESP32"` mode.

        Args:
            mode: Allocation execution mode (`"LOCAL"` or `"ESP32"`).
            esp32_endpoint: Optional IP/port or BLE address used in `"ESP32"` mode.

        Raises:
            ValueError: If `mode` is not `"LOCAL"` or `"ESP32"`.
        """
        if mode not in self._VALID_MODES:
            raise ValueError(
                f"Invalid allocator mode {mode!r}; expected one of {sorted(self._VALID_MODES)}."
            )

        self.mode: str = mode
        self.esp32_endpoint: str | None = esp32_endpoint

    @staticmethod
    def _simulate_stop_open_times(
        elevator: Elevator, stops: list[int]
    ) -> list[tuple[int, float]]:
        """Compute the door-open arrival timestamp (relative to now) for every stop in `stops`.

        Uses the elevator's exact kinematic `travel_time()` and deterministic stop duration
        (`door_open_s + boarding_time_mean + door_close_s`).

        Args:
            elevator: The elevator whose kinematics and current floor are used.
            stops: Deduplicated ordered sequence of floors to visit.

        Returns:
            List of `(floor, door_open_time_s)` tuples matching each entry in `stops`.
        """
        schedule: list[tuple[int, float]] = []
        pos = elevator.current_floor
        t = 0.0
        post_open_s = elevator.boarding_time_mean + elevator.door_close_s

        for floor in stops:
            t += elevator.travel_time(abs(float(floor) - pos))
            door_open_t = t + elevator.door_open_s
            schedule.append((floor, door_open_t))
            t = door_open_t + post_open_s
            pos = float(floor)

        return schedule

    @staticmethod
    def _estimate_call_dropoff_time(
        call: Call,
        schedule: list[tuple[int, float]],
        already_onboard: bool,
    ) -> float | None:
        """Find the estimated door-open timestamp when `call` reaches `call.dst` in `schedule`.

        Respects precedence: if the passenger is not yet onboard (`already_onboard=False`),
        their dropoff is matched only at a stop occurring strictly after their pickup at `src`.

        Args:
            call: Passenger call to locate in `schedule`.
            schedule: List of `(floor, door_open_time_s)` tuples from `_simulate_stop_open_times`.
            already_onboard: True if the passenger is already riding inside the elevator.

        Returns:
            Estimated relative dropoff timestamp in seconds, or `None` if not found.
        """
        picked_up = already_onboard
        for floor, open_t in schedule:
            if not picked_up:
                if floor == call.src:
                    picked_up = True
            else:
                if floor == call.dst:
                    return open_t
        return None

    @staticmethod
    def _peak_occupancy(
        elevator: Elevator,
        stops: list[int],
        new_call: Call,
    ) -> int:
        """Simulate passenger occupancy along `stops` to check `max_persons` feasibility.

        At each stop, exiting passengers leave before waiting passengers board (matching
        `Elevator._complete_door_open()`).

        Args:
            elevator: Candidate elevator with current `persons` and `active_calls`.
            stops: Deduplicated candidate stop sequence.
            new_call: The incoming call being evaluated for insertion.

        Returns:
            Maximum number of passengers simultaneously inside the elevator along `stops`.
        """
        onboard: list[Call] = [
            c for c in elevator.active_calls if c.pickup_time is not None
        ]
        waiting: list[Call] = [
            c for c in elevator.active_calls if c.pickup_time is None
        ] + [new_call]

        # Start from the tracked passenger count (covers cases where tests set persons directly)
        load = max(elevator.persons, len(onboard))
        peak = load

        for floor in stops:
            # 1. Dropoffs free space first
            exiting = [c for c in onboard if c.dst == floor]
            if exiting:
                onboard = [c for c in onboard if c.dst != floor]
                load = max(0, load - len(exiting))

            # 2. Pickups board next
            boarding = [c for c in waiting if c.src == floor]
            if boarding:
                waiting = [c for c in waiting if c.src != floor]
                onboard.extend(boarding)
                load += len(boarding)
                if load > peak:
                    peak = load

        return peak

    def _evaluate_insertions(
        self, elevator: Elevator, call: Call
    ) -> tuple[float, list[int], tuple[int, int]]:
        """Evaluate every valid `(src_idx, dst_idx)` insertion of `call` into `elevator.stop_queue`.

        For each candidate insertion (always keeping `src` strictly before `dst`), computes
        the marginal increase in total system time across all passengers:
            marginal_cost = new_passenger_dropoff_time
                          + sum(extra delay caused to existing active_calls)
                          + capacity_penalty (if peak occupancy > elevator.max_persons)

        Does not mutate `elevator` or `call`.

        Args:
            elevator: Eligible elevator capable of serving `call`.
            call: Incoming passenger request.

        Returns:
            Tuple `(best_cost, best_cleaned_queue, best_insert_positions)`.

        Raises:
            ValueError: If `elevator` cannot serve both `call.src` and `call.dst`.
        """
        if not elevator.can_serve_call(call):
            raise ValueError(
                f"Elevator {elevator.elevator_id!r} cannot serve call {call.request_id!r} "
                f"(src={call.src}, dst={call.dst})."
            )

        base_queue = list(elevator.stop_queue)
        base_cleaned = Elevator._deduplicate_consecutive_stops(base_queue)
        base_schedule = self._simulate_stop_open_times(elevator, base_cleaned)

        # Baseline dropoff times for passengers already assigned to this elevator
        base_dropoffs: dict[str, float] = {}
        for existing in elevator.active_calls:
            base_t = self._estimate_call_dropoff_time(
                existing,
                base_schedule,
                already_onboard=(existing.pickup_time is not None),
            )
            if base_t is not None:
                base_dropoffs[existing.request_id] = base_t

        best_cost = math.inf
        best_queue: list[int] = []
        best_positions: tuple[int, int] = (len(base_queue), len(base_queue) + 1)

        n = len(base_queue)
        for src_idx in range(n + 1):
            for dst_idx in range(src_idx + 1, n + 2):
                candidate = list(base_queue)
                candidate.insert(src_idx, call.src)
                candidate.insert(dst_idx, call.dst)
                cleaned = Elevator._deduplicate_consecutive_stops(candidate)

                schedule = self._simulate_stop_open_times(elevator, cleaned)

                # 1. New passenger's estimated system time (from now until DROPOFF)
                new_dropoff_t = self._estimate_call_dropoff_time(
                    call, schedule, already_onboard=False
                )
                if new_dropoff_t is None:
                    continue

                # 2. Extra delay imposed on currently assigned / onboard passengers
                existing_delay = 0.0
                for existing in elevator.active_calls:
                    old_t = base_dropoffs.get(existing.request_id)
                    if old_t is None:
                        continue
                    new_t = self._estimate_call_dropoff_time(
                        existing,
                        schedule,
                        already_onboard=(existing.pickup_time is not None),
                    )
                    if new_t is not None:
                        existing_delay += max(0.0, new_t - old_t)

                # 3. Capacity feasibility check (prefer feasible insertions over overflowing ones)
                peak_load = self._peak_occupancy(elevator, cleaned, call)
                overflow = max(0, peak_load - elevator.max_persons)
                capacity_penalty = overflow * self._CAPACITY_OVERFLOW_PENALTY_S

                total_marginal_cost = new_dropoff_t + existing_delay + capacity_penalty

                if total_marginal_cost < best_cost - 1e-9:
                    best_cost = total_marginal_cost
                    best_queue = cleaned
                    best_positions = (src_idx, dst_idx)

        return best_cost, best_queue, best_positions

    def compute_marginal_cost(
        self, elevator: Elevator, call: Call
    ) -> tuple[float, list[int]]:
        """Evaluate the best insertion of `(call.src, call.dst)` into `elevator.stop_queue`.

        This method is pure (does not mutate `elevator` or `call`) and matches the exact
        public API defined in `docs/low_level_design.md`.

        Args:
            elevator: Candidate elevator serving both `call.src` and `call.dst`.
            call: Incoming passenger request.

        Returns:
            Tuple `(marginal_system_time_s, optimal_queue)`.

        Raises:
            ValueError: If `elevator` cannot serve `call`.
        """
        best_cost, best_queue, _ = self._evaluate_insertions(elevator, call)
        return best_cost, best_queue

    def _allocate_local(
        self, capable_elevators: list[Elevator], call: Call
    ) -> str:
        """Select the lowest-marginal-cost eligible elevator locally and assign `call` to it.

        Tie-breaking order for determinism:
            1. Lowest marginal system time cost.
            2. Fewest active calls.
            3. Lexicographically smallest `elevator_id`.

        Args:
            capable_elevators: Non-empty list of elevators serving both `call.src` and `call.dst`.
            call: Incoming passenger request.

        Returns:
            The chosen elevator's string `elevator_id`.
        """
        best_elevator: Elevator | None = None
        best_positions: tuple[int, int] | None = None
        best_key: tuple[float, int, str] | None = None

        for elevator in capable_elevators:
            cost, _, positions = self._evaluate_insertions(elevator, call)
            # Round cost slightly for stable deterministic tie-breaking across floats
            candidate_key = (round(cost, 9), len(elevator.active_calls), elevator.elevator_id)
            if best_key is None or candidate_key < best_key:
                best_key = candidate_key
                best_elevator = elevator
                best_positions = positions

        assert best_elevator is not None and best_positions is not None
        best_elevator.add_call(call, insert_positions=best_positions)
        return best_elevator.elevator_id

    def _allocate_esp32(
        self,
        building: Building,
        capable_elevators: list[Elevator],
        call: Call,
        current_time: float | None,
    ) -> str:
        """Placeholder for ESP32 hardware-in-the-loop allocation (deferred to final phase).

        Will transmit `Request` and `ElevatorState` JSON payloads to `self.esp32_endpoint`
        and validate the returned contract `Response` (`{"request_id", "elevator_id"}`).

        Raises:
            NotImplementedError: Always, until ESP32 integration phase is implemented.
        """
        raise NotImplementedError(
            "ESP32 allocation mode is deferred until the local simulator, request generator, "
            "and GUI are complete and verified end-to-end."
        )

    def allocate(
        self,
        building: Building,
        call: Call,
        current_time: float | None = None,
    ) -> str:
        """Assign `call` to an eligible elevator in `building` and return its `elevator_id`.

        Enforces Contract Rules 6 & 8: verifies at least one elevator serves both
        `call.src` and `call.dst`, dispatches to `_allocate_local` or `_allocate_esp32`,
        and confirms the chosen elevator can serve the request.

        Args:
            building: The simulated `Building` containing all elevators.
            call: Incoming passenger `Call` to dispatch.
            current_time: Optional current simulation timestamp in seconds (used by ESP32 mode).

        Returns:
            String `elevator_id` of the assigned elevator (e.g., `"E1"`).

        Raises:
            ValueError: If no elevator in `building` can serve both `call.src` and `call.dst`.
            NotImplementedError: If `self.mode == "ESP32"`.
        """
        capable = building.get_capable_elevators(call.src, call.dst)
        if not capable:
            raise ValueError(
                f"No elevator in building {building.name!r} can serve call "
                f"{call.request_id!r} (src={call.src}, dst={call.dst})."
            )

        if self.mode == "LOCAL":
            return self._allocate_local(capable, call)

        return self._allocate_esp32(building, capable, call, current_time)

    def __repr__(self) -> str:
        """Return a concise developer-friendly summary of the allocator configuration."""
        return (
            f"ElevatorAllocator(mode={self.mode!r}, "
            f"esp32_endpoint={self.esp32_endpoint!r})"
        )

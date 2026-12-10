from __future__ import annotations

import math
import random

from simulator.call import Call, _is_strict_int, _is_strict_number


def parse_floors(floors_spec: dict | list) -> frozenset[int]:
    """Parse and validate a contract `Floors` definition into an immutable set of floors.

    The shared JSON contract allows two forms for `Floors`:
        1. Range object: `{"min": int, "max": int}` with `max >= min` and no extra keys.
        2. Explicit array: non-empty list of unique integers (e.g., `[0, 10, 11, 12]`).

    Args:
        floors_spec: Raw JSON-decoded `Floors` object (dict or list).

    Returns:
        A `frozenset[int]` containing every floor represented by `floors_spec`.

    Raises:
        ValueError: If the structure, types, uniqueness, or `max >= min` rule is violated.
    """
    if isinstance(floors_spec, dict):
        expected_keys = {"min", "max"}
        keys = set(floors_spec.keys())
        missing = expected_keys - keys
        extra = keys - expected_keys
        if missing:
            raise ValueError(f"Floors range missing required keys: {sorted(missing)}.")
        if extra:
            raise ValueError(
                f"Floors range contains forbidden extra keys: {sorted(extra)}."
            )

        min_floor = floors_spec["min"]
        max_floor = floors_spec["max"]
        if not _is_strict_int(min_floor) or not _is_strict_int(max_floor):
            raise ValueError(
                f"Floors range min/max must be integers, got min={min_floor!r}, max={max_floor!r}."
            )
        if max_floor < min_floor:
            raise ValueError(
                f"Floors range must satisfy max >= min, got min={min_floor}, max={max_floor}."
            )

        return frozenset(range(min_floor, max_floor + 1))

    if isinstance(floors_spec, list):
        if len(floors_spec) < 1:
            raise ValueError("Floors array must contain at least one floor.")

        for floor in floors_spec:
            if not _is_strict_int(floor):
                raise ValueError(
                    f"Every floor in Floors array must be an integer, got {floor!r}."
                )

        floor_set = frozenset(floors_spec)
        if len(floor_set) != len(floors_spec):
            raise ValueError("Floors array must not contain duplicate floors.")

        return floor_set

    raise ValueError(
        f"Floors must be a range dict or an integer list, got {type(floors_spec).__name__}."
    )


class Elevator:
    """Models a single smart elevator car: static specs, kinematics, and real-time state.

    All static parameters and state snapshots strictly conform to the `Elevator` and
    `ElevatorState` schemas in `data/elevator-contract.schema.json`.
    """

    # Required keys and optional contract keys (additionalProperties: false).
    # Note: `max_weight_kg` is accepted for shared-contract JSON compatibility but not used;
    # elevator capacity is tracked strictly by passenger count (`persons` vs `max_persons`).
    _ELEVATOR_REQUIRED_KEYS = frozenset(
        {
            "id",
            "floors",
            "initial_floor",
            "max_persons",
            "door_open_s",
            "door_close_s",
            "max_speed_floors_per_s",
            "acceleration_floors_per_s2",
            "boarding_time_s",
        }
    )
    _ELEVATOR_ALLOWED_KEYS = _ELEVATOR_REQUIRED_KEYS | frozenset({"max_weight_kg"})
    _BOARDING_TIME_KEYS = frozenset({"mean", "std", "min"})

    def __init__(self, config: dict) -> None:
        """Initialize and validate an Elevator from a contract `Elevator` config dict.

        Enforces `additionalProperties: false`, valid `Floors`, `initial_floor in floors`,
        positive speed/acceleration/capacity values, and `boarding_time_s.min <= mean`.
        Capacity is modeled strictly by `max_persons` (no passenger weight tracking).

        At t = 0 the elevator starts idle (`state == "IDLE"`), with closed doors,
        empty queue, zero passengers, and positioned at `initial_floor`.

        Args:
            config: Dictionary matching `$defs.Elevator` in `data/elevator-contract.schema.json`.

        Raises:
            ValueError: If any key is missing/extra or violates schema/semantic rules.
        """
        if not isinstance(config, dict):
            raise ValueError(
                f"Elevator config must be a dict, got {type(config).__name__}."
            )

        keys = set(config.keys())
        missing = self._ELEVATOR_REQUIRED_KEYS - keys
        extra = keys - self._ELEVATOR_ALLOWED_KEYS
        if missing:
            raise ValueError(f"Elevator config missing required keys: {sorted(missing)}.")
        if extra:
            raise ValueError(
                f"Elevator config contains forbidden extra keys: {sorted(extra)}."
            )

        # 1. Identifier & serviceable floors
        elevator_id = config["id"]
        if not isinstance(elevator_id, str) or len(elevator_id) < 1:
            raise ValueError(
                f"Elevator id must be a non-empty string, got {elevator_id!r}."
            )

        floors = parse_floors(config["floors"])

        initial_floor = config["initial_floor"]
        if not _is_strict_int(initial_floor):
            raise ValueError(
                f"initial_floor must be an integer, got {initial_floor!r}."
            )
        if initial_floor not in floors:
            raise ValueError(
                f"initial_floor ({initial_floor}) must be one of elevator {elevator_id!r}'s floors."
            )

        # 2. Capacity limit (passenger count only; validate max_weight_kg only if present in JSON)
        if "max_weight_kg" in config:
            raw_weight = config["max_weight_kg"]
            if not _is_strict_number(raw_weight) or raw_weight <= 0:
                raise ValueError(
                    f"max_weight_kg must be a number > 0, got {raw_weight!r}."
                )

        max_persons = config["max_persons"]
        if not _is_strict_int(max_persons) or max_persons < 1:
            raise ValueError(
                f"max_persons must be an integer >= 1, got {max_persons!r}."
            )

        # 3. Door durations
        door_open_s = config["door_open_s"]
        if not _is_strict_number(door_open_s) or door_open_s < 0:
            raise ValueError(f"door_open_s must be a number >= 0, got {door_open_s!r}.")

        door_close_s = config["door_close_s"]
        if not _is_strict_number(door_close_s) or door_close_s < 0:
            raise ValueError(
                f"door_close_s must be a number >= 0, got {door_close_s!r}."
            )

        # 4. Kinematics parameters
        max_speed = config["max_speed_floors_per_s"]
        if not _is_strict_number(max_speed) or max_speed <= 0:
            raise ValueError(
                f"max_speed_floors_per_s must be a number > 0, got {max_speed!r}."
            )

        acceleration = config["acceleration_floors_per_s2"]
        if not _is_strict_number(acceleration) or acceleration <= 0:
            raise ValueError(
                f"acceleration_floors_per_s2 must be a number > 0, got {acceleration!r}."
            )

        # 5. Per-passenger boarding/exiting time distribution
        boarding = config["boarding_time_s"]
        if not isinstance(boarding, dict):
            raise ValueError(
                f"boarding_time_s must be a dict, got {type(boarding).__name__}."
            )

        b_keys = set(boarding.keys())
        b_missing = self._BOARDING_TIME_KEYS - b_keys
        b_extra = b_keys - self._BOARDING_TIME_KEYS
        if b_missing:
            raise ValueError(
                f"boarding_time_s missing required keys: {sorted(b_missing)}."
            )
        if b_extra:
            raise ValueError(
                f"boarding_time_s contains forbidden extra keys: {sorted(b_extra)}."
            )

        b_mean = boarding["mean"]
        b_std = boarding["std"]
        b_min = boarding["min"]
        if not _is_strict_number(b_mean) or b_mean <= 0:
            raise ValueError(
                f"boarding_time_s.mean must be a number > 0, got {b_mean!r}."
            )
        if not _is_strict_number(b_std) or b_std < 0:
            raise ValueError(
                f"boarding_time_s.std must be a number >= 0, got {b_std!r}."
            )
        if not _is_strict_number(b_min) or b_min < 0:
            raise ValueError(
                f"boarding_time_s.min must be a number >= 0, got {b_min!r}."
            )
        if b_min > b_mean:
            raise ValueError(
                f"boarding_time_s must satisfy min <= mean, got min={b_min}, mean={b_mean}."
            )

        # Static configuration attributes
        self.elevator_id: str = elevator_id
        self.floors: frozenset[int] = floors
        self.initial_floor: int = initial_floor
        self.max_persons: int = max_persons
        self.door_open_s: float = float(door_open_s)
        self.door_close_s: float = float(door_close_s)
        self.max_speed_floors_per_s: float = float(max_speed)
        self.acceleration_floors_per_s2: float = float(acceleration)
        self.boarding_time_mean: float = float(b_mean)
        self.boarding_time_std: float = float(b_std)
        self.boarding_time_min: float = float(b_min)

        # Dynamic real-time state attributes (at t = 0: idle, closed doors, at initial_floor)
        self.current_floor: float = float(initial_floor)
        self.last_passed_floor: int = initial_floor
        self.state: str = "IDLE"
        self.stop_queue: list[int] = []
        self.active_calls: list[Call] = []
        self.persons: int = 0

        # Internal kinematics & door-cycle state (used by `step()`)
        self._leg_start_floor: float | None = None
        self._leg_target_floor: int | None = None
        self._leg_duration: float = 0.0
        self._leg_elapsed: float = 0.0
        self._door_phase: str | None = None  # "OPENING" -> "CLOSING"
        self._door_timer: float = 0.0
        self._door_floor: int | None = None
        self._rejected_calls: list[Call] = []

    def can_serve(self, floor: int) -> bool:
        """Return True if this elevator stops at `floor`, False otherwise.

        Args:
            floor: Integer floor number to check.
        """
        return _is_strict_int(floor) and floor in self.floors

    def can_serve_call(self, call: Call) -> bool:
        """Return True if this elevator serves both `call.src` and `call.dst` (Contract Rule 8).

        Args:
            call: Passenger request to check for serviceability.
        """
        return self.can_serve(call.src) and self.can_serve(call.dst)

    def travel_time(self, distance_floors: float) -> float:
        """Compute exact point-to-point travel time (in seconds) for `distance_floors`.

        Uses the contract's symmetric constant-acceleration kinematics model:
            - Let v_max = max_speed_floors_per_s and a = acceleration_floors_per_s2.
            - Critical distance to reach v_max and decelerate back to 0:
                  d_crit = v_max^2 / a
            - If d >= d_crit (trapezoidal velocity profile — reaches full cruise speed):
                  t = d / v_max + v_max / a
            - If d < d_crit (triangular velocity profile — accelerates halfway then brakes):
                  t = 2 * sqrt(d / a)

        Args:
            distance_floors: Non-negative distance in floors (|target_floor - start_floor|).

        Returns:
            Pure motion time in seconds (excluding door open/close and boarding times).

        Raises:
            ValueError: If `distance_floors` is negative or not a finite number.
        """
        if not _is_strict_number(distance_floors) or distance_floors < 0:
            raise ValueError(
                f"distance_floors must be a non-negative number, got {distance_floors!r}."
            )

        distance = float(distance_floors)
        if distance == 0.0:
            return 0.0

        v_max = self.max_speed_floors_per_s
        accel = self.acceleration_floors_per_s2

        # Distance required to accelerate from 0 -> v_max and decelerate v_max -> 0
        d_crit = (v_max * v_max) / accel
        if distance >= d_crit:
            # Trapezoidal profile: accel (v_max/a) + cruise ((d - d_crit)/v_max) + decel (v_max/a)
            return (distance / v_max) + (v_max / accel)

        # Triangular profile: accelerates for d/2 and decelerates for d/2 -> t = 2 * sqrt(d / a)
        return 2.0 * math.sqrt(distance / accel)

    def sample_boarding_time(self, rng: random.Random) -> float:
        """Sample a single passenger's boarding (or exiting) time in seconds.

        Drawn from Normal(mean, std) using the shared simulation `rng` (initialized from
        `SimulationConfig.seed`) and clamped below at `boarding_time_min` so durations
        can never drop below the configured minimum or become negative.

        Args:
            rng: Deterministic `random.Random` instance owned by the simulation.

        Returns:
            Sampled boarding/exiting duration in seconds (>= self.boarding_time_min).
        """
        if self.boarding_time_std == 0.0:
            return self.boarding_time_mean

        sampled = rng.gauss(self.boarding_time_mean, self.boarding_time_std)
        return max(self.boarding_time_min, sampled)

    def get_state_snapshot(
        self, time_s: float, include_sensors: bool = True
    ) -> dict:
        """Return a strict contract `ElevatorState` JSON dictionary for the allocator/ESP32.

        Conforms strictly to `$defs.ElevatorState` (`additionalProperties: false`):
            - Required keys: `elevator_id`, `time_s`, `floor` (integer), `queue`.
            - Optional sensor key (when `include_sensors=True`): `persons`.

        Args:
            time_s: Current simulation timestamp in seconds (>= 0).
            include_sensors: Whether to include the optional `persons` occupancy count.

        Returns:
            JSON-serializable dictionary representing the elevator's current state.

        Raises:
            ValueError: If `time_s` is negative or not a finite number.
        """
        if not _is_strict_number(time_s) or time_s < 0:
            raise ValueError(f"time_s must be a non-negative number, got {time_s!r}.")

        snapshot: dict = {
            "elevator_id": self.elevator_id,
            "time_s": float(time_s),
            "floor": self.last_passed_floor,
            "queue": list(self.stop_queue),
        }
        if include_sensors:
            snapshot["persons"] = self.persons

        return snapshot

    @staticmethod
    def _deduplicate_consecutive_stops(stops: list[int]) -> list[int]:
        """Remove adjacent duplicate floors while preserving exact visit order.

        For example: `[0, 0, 5, 5, 0]` becomes `[0, 5, 0]`.
        Non-adjacent repeats (like returning to floor `0` later) are preserved.

        Args:
            stops: Ordered list of floor numbers.

        Returns:
            New list with consecutive identical stops collapsed into one stop.
        """
        cleaned: list[int] = []
        for floor in stops:
            if not cleaned or cleaned[-1] != floor:
                cleaned.append(floor)
        return cleaned

    def add_call(
        self, call: Call, insert_positions: tuple[int, int] | None = None
    ) -> None:
        """Assign a passenger Call to this elevator and insert its stops into `stop_queue`.

        Enforces serviceability (Contract Rule 8: elevator must serve both `call.src` and
        `call.dst`) and precedence (`call.src` is always scheduled strictly before `call.dst`).

        Args:
            call: Passenger request to assign to this elevator.
            insert_positions: Optional `(src_idx, dst_idx)` indices for optimal insertion:
                - `src_idx`: Index in the *current* `stop_queue` where `call.src` is inserted
                  (`0 <= src_idx <= len(self.stop_queue)`).
                - `dst_idx`: Index in the *updated* queue (after inserting `call.src`) where
                  `call.dst` is inserted (`src_idx < dst_idx <= len(self.stop_queue) + 1`).
                - If `None`, appends `call.src` and then `call.dst` to the end of `stop_queue`.

        Raises:
            ValueError: If `call` is not a `Call`, cannot be served by this elevator,
                is already active on this elevator, or `insert_positions` is invalid.
        """
        if not isinstance(call, Call):
            raise ValueError(f"Expected a Call instance, got {type(call).__name__}.")
        if not self.can_serve_call(call):
            raise ValueError(
                f"Elevator {self.elevator_id!r} cannot serve call {call.request_id!r} "
                f"(src={call.src}, dst={call.dst})."
            )
        if call in self.active_calls:
            raise ValueError(
                f"Call {call.request_id!r} is already assigned to elevator {self.elevator_id!r}."
            )

        updated_queue = list(self.stop_queue)

        if insert_positions is None:
            # Default behavior: append pickup then dropoff at the end of the queue
            updated_queue.append(call.src)
            updated_queue.append(call.dst)
        else:
            if (
                not isinstance(insert_positions, tuple)
                or len(insert_positions) != 2
                or not _is_strict_int(insert_positions[0])
                or not _is_strict_int(insert_positions[1])
            ):
                raise ValueError(
                    f"insert_positions must be a tuple of two ints (src_idx, dst_idx), "
                    f"got {insert_positions!r}."
                )

            src_idx, dst_idx = insert_positions
            n = len(updated_queue)
            if not (0 <= src_idx <= n):
                raise ValueError(
                    f"src_idx ({src_idx}) out of valid range [0, {n}]."
                )
            if not (src_idx < dst_idx <= n + 1):
                raise ValueError(
                    f"dst_idx ({dst_idx}) must satisfy src_idx ({src_idx}) < dst_idx <= {n + 1}."
                )

            # Insert src first, then dst at dst_idx in the updated queue (guarantees src before dst)
            updated_queue.insert(src_idx, call.src)
            updated_queue.insert(dst_idx, call.dst)

        # Collapse consecutive duplicate floors (e.g., two passengers boarding at the same floor)
        self.stop_queue = self._deduplicate_consecutive_stops(updated_queue)

        # Record assignment on both the Call and this Elevator
        call.assigned_elevator = self.elevator_id
        self.active_calls.append(call)

    def estimate_completion_time(self, candidate_queue: list[int]) -> float:
        """Estimate total deterministic time (in seconds) to complete `candidate_queue`.

        Starting from `self.current_floor`, sums for each stop in `candidate_queue`:
            1. Exact kinematic travel time (`self.travel_time(|stop - pos|)`).
            2. Door open + expected (mean) single-passenger boarding/exiting + door close:
               `door_open_s + boarding_time_mean + door_close_s`.

        Consecutive duplicate floors in `candidate_queue` are collapsed before estimation so
        shared stops are not double-counted. Used by `ElevatorAllocator` to evaluate
        candidate insertions without mutating elevator state.

        Args:
            candidate_queue: Ordered list of target floors to evaluate.

        Returns:
            Estimated total time in seconds to finish all stops in `candidate_queue`.
            Returns `0.0` if `candidate_queue` is empty.

        Raises:
            ValueError: If `candidate_queue` is not a list or contains a floor this
                elevator cannot serve.
        """
        if not isinstance(candidate_queue, list):
            raise ValueError(
                f"candidate_queue must be a list of floor integers, "
                f"got {type(candidate_queue).__name__}."
            )

        for floor in candidate_queue:
            if not self.can_serve(floor):
                raise ValueError(
                    f"Elevator {self.elevator_id!r} cannot serve floor {floor!r} "
                    f"in candidate_queue."
                )

        if not candidate_queue:
            return 0.0

        cleaned_stops = self._deduplicate_consecutive_stops(candidate_queue)
        stop_service_time = (
            self.door_open_s + self.boarding_time_mean + self.door_close_s
        )

        total_time_s = 0.0
        pos = self.current_floor
        for stop in cleaned_stops:
            distance = abs(float(stop) - pos)
            total_time_s += self.travel_time(distance)
            total_time_s += stop_service_time
            pos = float(stop)

        return total_time_s

    def _displacement_at(
        self, distance: float, elapsed: float, total_duration: float
    ) -> float:
        """Compute exact analytical distance covered after `elapsed` seconds of a trip.

        Matches the symmetric constant-acceleration/deceleration model in `travel_time()`
        with zero numerical drift across different `dt` step sizes:
            - Trapezoidal profile (reaches v_max): accel -> cruise -> symmetric decel.
            - Triangular profile (short trip): accel halfway -> symmetric decel halfway.

        Args:
            distance: Total positive distance of the current leg in floors.
            elapsed: Elapsed time since leg start in seconds (0 <= elapsed <= total_duration).
            total_duration: Exact total travel time for `distance` from `travel_time()`.

        Returns:
            Distance traveled from `self._leg_start_floor` in floors (0.0 <= s <= distance).
        """
        if elapsed <= 0.0 or distance <= 0.0:
            return 0.0
        if elapsed >= total_duration:
            return distance

        v_max = self.max_speed_floors_per_s
        accel = self.acceleration_floors_per_s2
        d_crit = (v_max * v_max) / accel

        if distance >= d_crit:
            # Trapezoidal profile
            t_accel = v_max / accel
            s_accel = 0.5 * accel * t_accel * t_accel
            t_cruise = (distance - d_crit) / v_max
            t_decel_start = t_accel + t_cruise

            if elapsed <= t_accel:
                return 0.5 * accel * elapsed * elapsed
            if elapsed <= t_decel_start:
                return s_accel + v_max * (elapsed - t_accel)
            remaining = total_duration - elapsed
            return distance - 0.5 * accel * remaining * remaining

        # Triangular profile (never reaches v_max)
        t_half = total_duration / 2.0
        if elapsed <= t_half:
            return 0.5 * accel * elapsed * elapsed
        remaining = total_duration - elapsed
        return distance - 0.5 * accel * remaining * remaining

    def _begin_stop(self, floor: int) -> None:
        """Enter the DOORS_OPEN cycle at `floor`, starting with the door-opening phase.

        Args:
            floor: Integer floor where the elevator has stopped.
        """
        self.current_floor = float(floor)
        self.last_passed_floor = floor
        self.state = "DOORS_OPEN"
        self._door_floor = floor
        self._door_phase = "OPENING"
        self._door_timer = self.door_open_s
        self._leg_start_floor = None
        self._leg_target_floor = None
        self._leg_duration = 0.0
        self._leg_elapsed = 0.0

    def _start_next_leg(self) -> None:
        """Start traveling toward `stop_queue[0]`, or open doors immediately if already there.

        If `stop_queue` is empty, transitions the elevator to `"IDLE"`.
        """
        if not self.stop_queue:
            self.state = "IDLE"
            self._leg_start_floor = None
            self._leg_target_floor = None
            self._leg_duration = 0.0
            self._leg_elapsed = 0.0
            return

        target_floor = self.stop_queue[0]
        distance = abs(float(target_floor) - self.current_floor)

        if distance <= 1e-9:
            # Already at the target floor: pop it and open doors immediately
            self.stop_queue.pop(0)
            self._begin_stop(target_floor)
            return

        self._leg_start_floor = self.current_floor
        self._leg_target_floor = target_floor
        self._leg_duration = self.travel_time(distance)
        self._leg_elapsed = 0.0
        self.state = "UP" if target_floor > self.current_floor else "DOWN"

    def _complete_door_open(
        self, event_time: float, rng: random.Random | None
    ) -> list[dict]:
        """Execute passenger dropoffs and pickups at the exact instant doors finish opening.

        Per Contract Section 12, both `DROPOFF` and `PICKUP` timestamps are recorded at
        the moment the doors finish opening (`event_time`). Exiting passengers leave first
        (freeing capacity), then waiting passengers board up to `self.max_persons`.
        Any waiting passenger who cannot board because the car is full is removed from
        `active_calls` and recorded in `self._rejected_calls` so `SimulationEngine` can
        issue a new request with a fresh `request_id` (Contract Section 9).

        After handling passengers, sets the door sub-phase to `"CLOSING"` with duration:
            sum(boarding/exiting time per passenger) + self.door_close_s.

        Args:
            event_time: Exact simulation timestamp (seconds) when the doors opened.
            rng: Simulation RNG for sampling `boarding_time_s`, or `None` to use the mean.

        Returns:
            List of contract `OutputCsvRow` dicts for all `DROPOFF` and `PICKUP` events.
        """
        assert self._door_floor is not None
        stop_floor = self._door_floor
        events: list[dict] = []
        total_boarding_s = 0.0

        def next_boarding_s() -> float:
            if rng is None:
                return self.boarding_time_mean
            return self.sample_boarding_time(rng)

        # 1. Dropoffs first so exiting passengers free up capacity for boarding passengers
        exiting = [
            call
            for call in self.active_calls
            if call.pickup_time is not None and call.dst == stop_floor
        ]
        for call in exiting:
            call.arrival_time = event_time
            self.persons = max(0, self.persons - 1)
            self.active_calls.remove(call)
            total_boarding_s += next_boarding_s()
            events.append(
                {
                    "request_id": call.request_id,
                    "time_s": event_time,
                    "src": call.src,
                    "dst": call.dst,
                    "elevator_id": self.elevator_id,
                    "event": "DROPOFF",
                    "floor": stop_floor,
                }
            )

        # 2. Pickups next, strictly respecting `max_persons`
        waiting = [
            call
            for call in self.active_calls
            if call.pickup_time is None and call.src == stop_floor
        ]
        for call in waiting:
            if self.persons < self.max_persons:
                call.pickup_time = event_time
                self.persons += 1
                total_boarding_s += next_boarding_s()
                events.append(
                    {
                        "request_id": call.request_id,
                        "time_s": event_time,
                        "src": call.src,
                        "dst": call.dst,
                        "elevator_id": self.elevator_id,
                        "event": "PICKUP",
                        "floor": stop_floor,
                    }
                )
            else:
                # Car arrived full: remove from this elevator and queue for re-request
                self.active_calls.remove(call)
                self._rejected_calls.append(call)

        # 3. Transition to boarding + door closing phase
        self._door_phase = "CLOSING"
        self._door_timer = total_boarding_s + self.door_close_s
        return events

    def pop_rejected_calls(self) -> list[Call]:
        """Return and clear calls rejected because this elevator arrived at `max_persons`.

        Used by `SimulationEngine` to emit new requests with fresh `request_id`s per
        Contract Section 9.
        """
        rejected = list(self._rejected_calls)
        self._rejected_calls.clear()
        return rejected

    def step(
        self,
        dt: float,
        current_time: float,
        rng: random.Random | None = None,
    ) -> list[dict]:
        """Advance elevator kinematics and door state over `[current_time, current_time + dt]`.

        Handles multiple sub-transitions accurately within a single tick (for example,
        arriving at a floor and opening doors within the same `dt`), ensuring exact
        analytical arrival and `PICKUP` / `DROPOFF` timestamps regardless of `dt`.

        Args:
            dt: Positive time step duration in seconds (> 0).
            current_time: Simulation timestamp at the start of this step (>= 0).
            rng: Optional `random.Random` instance (seeded from `SimulationConfig.seed`)
                for sampling per-passenger `boarding_time_s`. If `None`, uses
                `self.boarding_time_mean` deterministically.

        Returns:
            Chronological list of `OutputCsvRow` dicts for all `DROPOFF` and `PICKUP`
            events that occurred during this step.

        Raises:
            ValueError: If `dt <= 0` or `current_time < 0` or either is not finite.
        """
        if not _is_strict_number(dt) or dt <= 0:
            raise ValueError(f"dt must be a positive number, got {dt!r}.")
        if not _is_strict_number(current_time) or current_time < 0:
            raise ValueError(
                f"current_time must be a non-negative number, got {current_time!r}."
            )

        events: list[dict] = []
        remaining_dt = float(dt)
        clock = float(current_time)
        eps = 1e-12

        while remaining_dt > eps:
            # --- Case 1: Elevator is IDLE ---
            if self.state == "IDLE":
                if not self.stop_queue:
                    break
                self._start_next_leg()
                continue

            # --- Case 2: Elevator is in DOORS_OPEN cycle (OPENING -> CLOSING) ---
            if self.state == "DOORS_OPEN":
                if self._door_timer <= remaining_dt + eps:
                    # Finish current door sub-phase within this tick
                    consumed = max(0.0, self._door_timer)
                    clock += consumed
                    remaining_dt = max(0.0, remaining_dt - consumed)
                    self._door_timer = 0.0

                    if self._door_phase == "OPENING":
                        # Doors just finished opening: process DROPOFFs and PICKUPs
                        events.extend(self._complete_door_open(clock, rng))
                        # If boarding + close time is 0, finish closing immediately too
                        if self._door_timer <= eps:
                            self._door_phase = None
                            self._door_floor = None
                            self._start_next_leg()
                            if self.state == "IDLE":
                                break
                    else:
                        # Doors finished closing: start next stop or become IDLE
                        self._door_phase = None
                        self._door_floor = None
                        self._start_next_leg()
                        if self.state == "IDLE":
                            break
                else:
                    # Still inside current door sub-phase at end of tick
                    self._door_timer -= remaining_dt
                    clock += remaining_dt
                    remaining_dt = 0.0
                continue

            # --- Case 3: Elevator is moving (UP or DOWN) ---
            if not self.stop_queue:
                # Queue was cleared externally; stop safely
                self.state = "IDLE"
                self._leg_start_floor = None
                self._leg_target_floor = None
                break

            # If stop_queue[0] changed mid-flight (e.g. allocator inserted a closer stop), replan leg
            if self._leg_target_floor != self.stop_queue[0]:
                self._start_next_leg()
                continue

            assert self._leg_start_floor is not None and self._leg_target_floor is not None
            target_floor = self._leg_target_floor
            leg_remaining = self._leg_duration - self._leg_elapsed

            if leg_remaining <= remaining_dt + eps:
                # Arrives at target_floor during this tick
                consumed = max(0.0, leg_remaining)
                clock += consumed
                remaining_dt = max(0.0, remaining_dt - consumed)

                self.stop_queue.pop(0)
                self._begin_stop(target_floor)
                # If door_open_s == 0, process doors-open immediately at exact arrival time
                if self._door_timer <= eps:
                    events.extend(self._complete_door_open(clock, rng))
                    if self._door_timer <= eps:
                        self._door_phase = None
                        self._door_floor = None
                        self._start_next_leg()
                        if self.state == "IDLE":
                            break
            else:
                # Advance smoothly along the current kinematic leg
                self._leg_elapsed += remaining_dt
                clock += remaining_dt
                remaining_dt = 0.0

                distance = abs(float(target_floor) - self._leg_start_floor)
                direction = 1.0 if target_floor > self._leg_start_floor else -1.0
                covered = self._displacement_at(
                    distance, self._leg_elapsed, self._leg_duration
                )
                self.current_floor = self._leg_start_floor + direction * covered

                # Update last_passed_floor (integer floor last passed in travel direction)
                if direction > 0:
                    self.last_passed_floor = math.floor(self.current_floor + 1e-9)
                else:
                    self.last_passed_floor = math.ceil(self.current_floor - 1e-9)

        return events

    def __repr__(self) -> str:
        """Return a concise developer-friendly summary of the elevator's current status."""
        return (
            f"Elevator(id={self.elevator_id!r}, floor={self.current_floor:.2f}, "
            f"state={self.state!r}, queue={self.stop_queue}, "
            f"persons={self.persons}/{self.max_persons})"
        )

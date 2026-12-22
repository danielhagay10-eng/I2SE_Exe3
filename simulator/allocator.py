from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.request
from typing import Callable

from simulator.building import Building
from simulator.call import Call, _is_strict_int, _is_strict_number
from simulator.elevator import Elevator


class ElevatorAllocator:
    """Assigns each incoming Destination Dispatch `Call` to the optimal eligible elevator.

    Supports two modes defined in `docs/low_level_design.md`:
        - `"LOCAL"`: Runs an upgraded Destination Dispatch heuristic locally in Python:
            1. Exact real-time stop schedule estimation (accounts for active door timer,
               in-flight leg remainder, and multi-passenger boarding/exiting per stop).
            2. Direction-consistent LOOK / SCAN re-sequencing (`O(m log m)`, ESP32-friendly)
               combined with bounded pairwise insertion to eliminate stop zigzags.
            3. Motion consistency (avoids abrupt mid-flight reversals against active travel).
            4. Zone specialization opportunity cost (keeps broad connector elevators free
               for cross-zone trips whenever specialized local/express cars can serve a call).
            5. Capacity-aware peak occupancy checking (`max_persons`).
        - `"ESP32"`: Hardware-in-the-loop (HIL) mode communicating over WiFi HTTP+JSON with
          an ESP32 microcontroller (or local HIL emulator). Transmits contract-compliant
          `SimulationConfig`, `ElevatorState`, and `Request` JSON payloads, validates the
          returned contract `Response` (`{"request_id", "elevator_id"}`), and enforces
          Contract Rule 8 (serviceability) before updating simulator state.
    """

    _VALID_MODES = frozenset({"LOCAL", "ESP32"})
    _RESPONSE_KEYS = frozenset({"request_id", "elevator_id"})
    # Large penalty applied only if an insertion would temporarily exceed `max_persons`,
    # ensuring feasible insertions always win while preventing crashes if all cars are full.
    _CAPACITY_OVERFLOW_PENALTY_S = 1_000_000.0
    # Cap pairwise O(n^2) insertion search on long queues; LOOK sweep handles long queues in O(m log m)
    _MAX_PAIRWISE_QUEUE_LEN = 22
    # Opportunity-cost weight (seconds) encouraging specialized cars over broad connector cars
    _ZONE_SPECIALIZATION_WEIGHT_S = 12.0

    def __init__(
        self,
        mode: str = "LOCAL",
        esp32_endpoint: str | None = None,
        *,
        esp32_timeout_s: float = 5.0,
        esp32_retries: int = 1,
        fallback_to_local: bool = False,
        transport: Callable[[str, str, dict | None, float], dict] | None = None,
    ) -> None:
        """Initialize the allocator in `"LOCAL"` or `"ESP32"` mode.

        Args:
            mode: Allocation execution mode (`"LOCAL"` or `"ESP32"`).
            esp32_endpoint: Base HTTP URL/host of the ESP32 controller when `mode == "ESP32"`
                (e.g., `"http://192.168.1.50"` or `"http://127.0.0.1:8080"`).
            esp32_timeout_s: Per-request HTTP timeout in seconds (`> 0`, default `5.0`).
            esp32_retries: Number of retry attempts after a transient transport error (`>= 0`).
            fallback_to_local: If True and ESP32 communication fails after retries, falls back
                to `_allocate_local()` instead of raising `RuntimeError`.
            transport: Optional custom transport callable `(method, url, payload, timeout_s) -> dict`
                for mocked unit testing without network sockets.

        Raises:
            ValueError: If `mode`, `esp32_endpoint`, `esp32_timeout_s`, or `esp32_retries` is invalid.
        """
        if mode not in self._VALID_MODES:
            raise ValueError(
                f"Invalid allocator mode {mode!r}; expected one of {sorted(self._VALID_MODES)}."
            )
        if not _is_strict_number(esp32_timeout_s) or esp32_timeout_s <= 0:
            raise ValueError(
                f"esp32_timeout_s must be a positive finite number, got {esp32_timeout_s!r}."
            )
        if not _is_strict_int(esp32_retries) or esp32_retries < 0:
            raise ValueError(
                f"esp32_retries must be a non-negative integer, got {esp32_retries!r}."
            )

        normalized_endpoint: str | None = None
        if esp32_endpoint is not None:
            if not isinstance(esp32_endpoint, str) or not esp32_endpoint.strip():
                raise ValueError("esp32_endpoint must be a non-empty string when provided.")
            cleaned = esp32_endpoint.strip().rstrip("/")
            if "://" not in cleaned:
                cleaned = f"http://{cleaned}"
            normalized_endpoint = cleaned

        if mode == "ESP32" and normalized_endpoint is None:
            raise ValueError(
                "ESP32 mode requires a non-empty esp32_endpoint (e.g., 'http://192.168.1.50')."
            )

        self.mode: str = mode
        self.esp32_endpoint: str | None = normalized_endpoint
        self.esp32_timeout_s: float = float(esp32_timeout_s)
        self.esp32_retries: int = esp32_retries
        self.fallback_to_local: bool = bool(fallback_to_local)
        self._transport: Callable[[str, str, dict | None, float], dict] = (
            transport if transport is not None else self._http_json_request
        )

        # HIL session state & telemetry
        self._synced_building_id: int | None = None
        self.esp32_request_count: int = 0
        self.esp32_fallback_count: int = 0
        self.esp32_last_latency_ms: float | None = None

    @staticmethod
    def _initial_time_offset(elevator: Elevator) -> float:
        """Return remaining seconds before `elevator` can begin moving to `stop_queue[0]`.

        Accounts for remaining door-opening/closing duration when `state == "DOORS_OPEN"`.
        """
        if elevator.state != "DOORS_OPEN":
            return 0.0
        remaining = max(0.0, getattr(elevator, "_door_timer", 0.0))
        if getattr(elevator, "_door_phase", None) == "OPENING":
            remaining += elevator.boarding_time_mean + elevator.door_close_s
        return remaining

    @staticmethod
    def _simulate_schedule_and_load(
        elevator: Elevator,
        stops: list[int],
        calls: list[Call],
    ) -> tuple[dict[str, float], int]:
        """Simulate exact door-open dropoff times and peak occupancy for `calls` along `stops`.

        Accounts for:
            - Remaining door-cycle delay if `elevator.state == "DOORS_OPEN"`.
            - Remaining leg travel time if `stops[0]` matches `elevator._leg_target_floor`.
            - Multi-passenger boarding/exiting duration (`(exiting + boarding) * boarding_time_mean`).
            - Strict precedence (`src` before `dst`) and dropoff-before-pickup capacity freeing.

        Args:
            elevator: Candidate elevator providing kinematics and current real-time state.
            stops: Deduplicated ordered sequence of target stops.
            calls: All calls being evaluated on `elevator` (existing active_calls + optional new call).

        Returns:
            Tuple `(dropoff_times_by_request_id, peak_occupancy)`.
        """
        onboard: list[Call] = [c for c in calls if c.pickup_time is not None]
        waiting: list[Call] = [c for c in calls if c.pickup_time is None]

        load = max(elevator.persons, len(onboard))
        peak = load
        dropoffs: dict[str, float] = {}

        t = ElevatorAllocator._initial_time_offset(elevator)
        pos = elevator.current_floor
        leg_target = getattr(elevator, "_leg_target_floor", None)
        leg_duration = getattr(elevator, "_leg_duration", 0.0)
        leg_elapsed = getattr(elevator, "_leg_elapsed", 0.0)

        for idx, floor in enumerate(stops):
            # Use exact remaining leg duration if continuing toward the already-committed first stop
            if (
                idx == 0
                and elevator.state in ("UP", "DOWN")
                and leg_target == floor
                and leg_duration > 0.0
            ):
                travel_s = max(0.0, leg_duration - leg_elapsed)
            else:
                travel_s = elevator.travel_time(abs(float(floor) - pos))

            t += travel_s
            door_open_t = t + elevator.door_open_s

            # 1. Dropoffs free capacity first
            exiting = [c for c in onboard if c.dst == floor]
            if exiting:
                for c in exiting:
                    dropoffs[c.request_id] = door_open_t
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

            # Accurate multi-passenger boarding/exiting duration at this stop
            pax_transfers = len(exiting) + len(boarding)
            boarding_s = (
                pax_transfers * elevator.boarding_time_mean
                if pax_transfers > 0
                else elevator.boarding_time_mean
            )
            t = door_open_t + boarding_s + elevator.door_close_s
            pos = float(floor)

        return dropoffs, peak

    @staticmethod
    def _build_look_queue(
        elevator: Elevator,
        all_calls: list[Call],
        initial_direction: int,
    ) -> list[int]:
        """Construct a zigzag-free LOOK / SCAN stop sequence respecting precedence and capacity.

        Sweeps in `initial_direction` (`+1` UP or `-1` DOWN), serving onboard dropoffs and
        same-direction pickups along the way before reversing cleanly at the farthest needed
        stop. Runs in `O(m log m)` time, making it fast for 100-floor skyscrapers and ESP32.

        Args:
            elevator: Candidate elevator (provides `current_floor` and `max_persons`).
            all_calls: Combined list of `elevator.active_calls` plus the incoming call.
            initial_direction: Starting sweep direction (`1` for UP, `-1` for DOWN).

        Returns:
            Deduplicated ordered list of stops serving every call in `all_calls`.
        """
        onboard: list[Call] = [c for c in all_calls if c.pickup_time is not None]
        waiting: list[Call] = [c for c in all_calls if c.pickup_time is None]

        pos = elevator.current_floor
        direction = 1 if initial_direction >= 0 else -1
        stops: list[int] = []
        eps = 1e-9
        max_steps = 4 * len(all_calls) + 8

        for _ in range(max_steps):
            if not onboard and not waiting:
                break

            has_room = len(onboard) < elevator.max_persons

            if direction == 1:
                # 1. Onboard dropoffs and UP-bound pickups ahead (>= pos)
                ahead_same = [c.dst for c in onboard if c.dst >= pos - eps]
                if has_room:
                    ahead_same.extend(
                        c.src for c in waiting if c.src >= pos - eps and c.direction() == 1
                    )
                if ahead_same:
                    next_floor = min(ahead_same)
                else:
                    # 2. If a DOWN-bound passenger waits above us, go up to the highest one to turn around
                    ahead_turnaround = (
                        [c.src for c in waiting if c.src >= pos - eps] if has_room else []
                    )
                    if ahead_turnaround:
                        next_floor = max(ahead_turnaround)
                        direction = -1
                    else:
                        direction = -1
                        continue
            else:
                # 1. Onboard dropoffs and DOWN-bound pickups ahead (<= pos)
                ahead_same = [c.dst for c in onboard if c.dst <= pos + eps]
                if has_room:
                    ahead_same.extend(
                        c.src for c in waiting if c.src <= pos + eps and c.direction() == -1
                    )
                if ahead_same:
                    next_floor = max(ahead_same)
                else:
                    # 2. If an UP-bound passenger waits below us, go down to the lowest one to turn around
                    ahead_turnaround = (
                        [c.src for c in waiting if c.src <= pos + eps] if has_room else []
                    )
                    if ahead_turnaround:
                        next_floor = min(ahead_turnaround)
                        direction = 1
                    else:
                        direction = 1
                        continue

            if not stops or stops[-1] != next_floor:
                stops.append(next_floor)

            # Update simulated onboard/waiting state at `next_floor`
            onboard = [c for c in onboard if c.dst != next_floor]
            still_waiting: list[Call] = []
            for c in waiting:
                if c.src == next_floor and len(onboard) < elevator.max_persons:
                    onboard.append(c)
                else:
                    still_waiting.append(c)
            waiting = still_waiting
            pos = float(next_floor)

        return stops

    @staticmethod
    def _violates_motion_consistency(elevator: Elevator, candidate_stops: list[int]) -> bool:
        """Return True if `candidate_stops[0]` forces an abrupt mid-flight reversal.

        While moving UP with active passengers, the first stop should not jump behind
        `current_floor` (and symmetrically while moving DOWN).
        """
        if not candidate_stops or not elevator.active_calls:
            return False
        first = candidate_stops[0]
        if elevator.state == "UP" and first < elevator.current_floor - 1e-6:
            return True
        if elevator.state == "DOWN" and first > elevator.current_floor + 1e-6:
            return True
        return False

    def _score_candidate_queue(
        self,
        elevator: Elevator,
        cleaned_queue: list[int],
        new_call: Call,
        base_dropoffs: dict[str, float],
    ) -> tuple[float, float] | None:
        """Compute true marginal system-time cost for placing `new_call` on `elevator`.

        Returns:
            Tuple `(intra_elevator_cost, cross_elevator_cost)` where:
                - `intra_elevator_cost = new_dropoff_t + sum(new_t - old_t) + capacity_penalty`
                  (exact change in total system time on this elevator — rewards genuine queue
                  improvements when selecting the best stop order for this elevator).
                - `cross_elevator_cost = new_dropoff_t + max(0.0, sum(new_t - old_t)) + capacity_penalty`
                  (prevents a messy queue's reordering gain from giving a false credit against
                  an idle/cleaner elevator).
            Returns `None` if `new_call` is not completed by `cleaned_queue`.
        """
        all_calls = list(elevator.active_calls) + [new_call]
        dropoffs, peak_load = self._simulate_schedule_and_load(
            elevator, cleaned_queue, all_calls
        )

        new_dropoff_t = dropoffs.get(new_call.request_id)
        if new_dropoff_t is None:
            return None

        existing_delta = 0.0
        for existing in elevator.active_calls:
            old_t = base_dropoffs.get(existing.request_id)
            new_t = dropoffs.get(existing.request_id)
            if old_t is not None and new_t is not None:
                existing_delta += new_t - old_t

        overflow = max(0, peak_load - elevator.max_persons)
        capacity_penalty = overflow * self._CAPACITY_OVERFLOW_PENALTY_S

        intra_cost = new_dropoff_t + existing_delta + capacity_penalty
        cross_cost = new_dropoff_t + max(0.0, existing_delta) + capacity_penalty
        return intra_cost, cross_cost

    @staticmethod
    def _select_candidate_indices(queue: list[int], target_floor: int, max_indices: int = 12) -> list[int]:
        """Select the most promising insertion indices in `queue` for `target_floor`.

        When `len(queue) <= max_indices`, returns all indices `0..len(queue)` (exhaustive).
        For very long queues (e.g., 100-floor skyscrapers under heavy load), keeps the
        front, back, exact floor matches, and indices with smallest distance to `target_floor`
        so search stays bounded and ESP32-friendly without sacrificing insertion quality.
        """
        n = len(queue)
        if n + 1 <= max_indices:
            return list(range(n + 1))

        # Always include front, back, and exact floor matches
        chosen: set[int] = {0, n}
        scored: list[tuple[int, int]] = []
        for idx in range(n + 1):
            dist_left = abs(queue[idx - 1] - target_floor) if idx > 0 else 0
            dist_right = abs(queue[idx] - target_floor) if idx < n else 0
            if (idx > 0 and queue[idx - 1] == target_floor) or (idx < n and queue[idx] == target_floor):
                chosen.add(idx)
            scored.append((min(dist_left, dist_right), idx))

        scored.sort()
        for _, idx in scored:
            if len(chosen) >= max_indices:
                break
            chosen.add(idx)

        return sorted(chosen)

    def _evaluate_candidates(
        self, elevator: Elevator, call: Call
    ) -> tuple[float, list[int], tuple[int, int] | None]:
        """Evaluate LOOK / SCAN re-sequenced queues and smart pairwise insertions for `call`.

        Combines:
            1. Direction-consistent LOOK sweeps (`+1` and `-1`) — eliminates stop zigzags
               and scales cleanly to 100-floor skyscrapers and ESP32 hardware.
            2. Pairwise `(src_idx, dst_idx)` insertions (exhaustive for compact queues,
               proximity-pruned for long queues so search stays fast even at 100 floors).

        Does not mutate `elevator` or `call`.

        Args:
            elevator: Eligible elevator capable of serving `call`.
            call: Incoming passenger request.

        Returns:
            Tuple `(cross_elevator_cost, best_cleaned_queue, best_insert_positions)` where
            `best_insert_positions` is `(src_idx, dst_idx)` if a direct insertion won,
            or `None` if a LOOK re-sequenced queue won.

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
        base_dropoffs, _ = self._simulate_schedule_and_load(
            elevator, base_cleaned, list(elevator.active_calls)
        )

        best_intra_cost = math.inf
        best_cross_cost = math.inf
        best_queue: list[int] = []
        best_positions: tuple[int, int] | None = None

        # Candidate pool A: LOOK / SCAN re-sequenced sweeps (zigzag-free, O(m log m))
        all_calls = list(elevator.active_calls) + [call]
        if elevator.state == "UP":
            sweep_dirs = (1, -1)
        elif elevator.state == "DOWN":
            sweep_dirs = (-1, 1)
        else:
            sweep_dirs = (call.direction(), -call.direction())

        for sweep_dir in sweep_dirs:
            look_queue = self._build_look_queue(elevator, all_calls, sweep_dir)
            if self._violates_motion_consistency(elevator, look_queue):
                continue
            scored = self._score_candidate_queue(elevator, look_queue, call, base_dropoffs)
            if scored is not None:
                intra_c, cross_c = scored
                if intra_c < best_intra_cost - 1e-9:
                    best_intra_cost = intra_c
                    best_cross_cost = cross_c
                    best_queue = look_queue
                    best_positions = None

        # Candidate pool B: Pairwise (src_idx, dst_idx) insertions (exhaustive or proximity-pruned)
        src_indices = self._select_candidate_indices(
            base_queue, call.src, max_indices=self._MAX_PAIRWISE_QUEUE_LEN
        )
        dst_base_indices = self._select_candidate_indices(
            base_queue, call.dst, max_indices=self._MAX_PAIRWISE_QUEUE_LEN
        )
        for src_idx in src_indices:
            # Valid dst indices in the post-src-insertion queue: src_idx + 1 and shifted dst candidates
            dst_candidates = sorted(
                {src_idx + 1} | {d + 1 for d in dst_base_indices if d >= src_idx}
            )
            for dst_idx in dst_candidates:
                candidate = list(base_queue)
                candidate.insert(src_idx, call.src)
                candidate.insert(dst_idx, call.dst)
                cleaned = Elevator._deduplicate_consecutive_stops(candidate)

                if self._violates_motion_consistency(elevator, cleaned):
                    continue

                scored = self._score_candidate_queue(elevator, cleaned, call, base_dropoffs)
                if scored is not None:
                    intra_c, cross_c = scored
                    if intra_c < best_intra_cost - 1e-9:
                        best_intra_cost = intra_c
                        best_cross_cost = cross_c
                        best_queue = cleaned
                        best_positions = (src_idx, dst_idx)

        # Fallback if every motion-consistent candidate was filtered out (rare edge case)
        if not best_queue:
            fallback = Elevator._deduplicate_consecutive_stops(
                base_queue + [call.src, call.dst]
            )
            scored = self._score_candidate_queue(elevator, fallback, call, base_dropoffs)
            best_cross_cost = scored[1] if scored is not None else math.inf
            best_queue = fallback
            best_positions = (len(base_queue), len(base_queue) + 1)

        return best_cross_cost, best_queue, best_positions

    def compute_marginal_cost(
        self, elevator: Elevator, call: Call
    ) -> tuple[float, list[int]]:
        """Evaluate the best stop queue for adding `call` to `elevator`.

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
        best_cost, best_queue, _ = self._evaluate_candidates(elevator, call)
        return best_cost, best_queue

    def _zone_specialization_penalty(
        self, elevator: Elevator, capable_elevators: list[Elevator]
    ) -> float:
        """Return an opportunity-cost penalty for using a broad connector car on a local/express call.

        When a building has both specialized elevators (e.g., high-rise express `E3`/`E4` or
        low-rise local `E1`/`E2`) and a universal all-floor connector (`E5`), assigning local
        trips to specialized cars keeps the universal connector available for cross-zone trips
        that only it can serve. Returns `0.0` when all capable elevators serve the same count
        of floors.
        """
        min_floors = min(len(e.floors) for e in capable_elevators)
        extra_ratio = (len(elevator.floors) - min_floors) / max(1, min_floors)
        return extra_ratio * self._ZONE_SPECIALIZATION_WEIGHT_S

    def _allocate_local(
        self, capable_elevators: list[Elevator], call: Call
    ) -> str:
        """Select the lowest-cost eligible elevator locally and apply its optimal stop queue.

        Combines true marginal system time with zone specialization opportunity cost, with
        deterministic tie-breaking by `(cost, len(active_calls), elevator_id)`.

        Args:
            capable_elevators: Non-empty list of elevators serving both `call.src` and `call.dst`.
            call: Incoming passenger request.

        Returns:
            The chosen elevator's string `elevator_id`.
        """
        best_elevator: Elevator | None = None
        best_queue: list[int] | None = None
        best_positions: tuple[int, int] | None = None
        best_key: tuple[float, int, str] | None = None

        for elevator in capable_elevators:
            marginal_cost, optimal_queue, positions = self._evaluate_candidates(
                elevator, call
            )
            zone_penalty = self._zone_specialization_penalty(
                elevator, capable_elevators
            )
            effective_cost = marginal_cost + zone_penalty

            # Round cost slightly for stable deterministic tie-breaking across floats
            candidate_key = (
                round(effective_cost, 9),
                len(elevator.active_calls),
                elevator.elevator_id,
            )
            if best_key is None or candidate_key < best_key:
                best_key = candidate_key
                best_elevator = elevator
                best_queue = optimal_queue
                best_positions = positions

        assert best_elevator is not None and best_queue is not None
        if best_positions is not None:
            best_elevator.add_call(call, insert_positions=best_positions)
        else:
            # LOOK re-sequencing selected a zigzag-free queue: register call and install queue
            best_elevator.add_call(call)
            best_elevator.stop_queue = list(best_queue)

        return best_elevator.elevator_id

    @staticmethod
    def _http_json_request(
        method: str,
        url: str,
        payload: dict | None,
        timeout_s: float,
    ) -> dict:
        """Send an HTTP JSON request to the ESP32 endpoint using Python's stdlib urllib.

        Args:
            method: HTTP method (`"GET"` or `"POST"`).
            url: Full target URL (e.g., `"http://192.168.1.50/allocate"`).
            payload: Optional JSON-serializable request body dictionary.
            timeout_s: Socket timeout in seconds.

        Returns:
            Decoded JSON response object (`dict`).

        Raises:
            RuntimeError: On HTTP error status, network failure, timeout, or invalid JSON body.
        """
        data_bytes = (
            json.dumps(payload, separators=(",", ":")).encode("utf-8")
            if payload is not None
            else None
        )
        headers = {"Accept": "application/json"}
        if data_bytes is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"

        req = urllib.request.Request(
            url=url,
            data=data_bytes,
            headers=headers,
            method=method.upper(),
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                status = getattr(resp, "status", 200)
                raw_body = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace") if exc.fp else str(exc)
            raise RuntimeError(
                f"ESP32 HTTP {exc.code} from {url}: {detail}"
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise RuntimeError(
                f"ESP32 connection failed for {url}: {exc}"
            ) from exc

        if not (200 <= status < 300):
            raise RuntimeError(f"ESP32 returned unexpected HTTP status {status} from {url}.")

        try:
            parsed = json.loads(raw_body)
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                f"ESP32 returned malformed JSON from {url}: {exc}"
            ) from exc

        if not isinstance(parsed, dict):
            raise RuntimeError(
                f"ESP32 JSON response from {url} must be an object, got {type(parsed).__name__}."
            )
        return parsed

    def _request_esp32(
        self,
        path: str,
        *,
        method: str = "POST",
        payload: dict | None = None,
    ) -> dict:
        """Invoke an ESP32 HTTP endpoint with configured retries on transient errors."""
        if not self.esp32_endpoint:
            raise ValueError("esp32_endpoint is not configured.")

        url = f"{self.esp32_endpoint}/{path.lstrip('/')}"
        last_error: Exception | None = None
        for attempt in range(self.esp32_retries + 1):
            try:
                return self._transport(method, url, payload, self.esp32_timeout_s)
            except (RuntimeError, TimeoutError, OSError) as exc:
                last_error = exc
                if attempt >= self.esp32_retries:
                    break

        raise RuntimeError(
            f"ESP32 request {method} {url} failed after {self.esp32_retries + 1} attempt(s): "
            f"{last_error}"
        ) from last_error

    def check_esp32_health(self) -> dict:
        """Query `GET /health` on the configured ESP32 endpoint to verify connectivity."""
        return self._request_esp32("/health", method="GET", payload=None)

    def sync_esp32_config(self, building: Building) -> dict:
        """Push the validated contract `SimulationConfig` JSON to `POST /config` on the ESP32."""
        response = self._request_esp32(
            "/config",
            method="POST",
            payload=building.to_config_dict(),
        )
        self._synced_building_id = id(building)
        return response

    @staticmethod
    def build_esp32_allocate_payload(
        building: Building,
        call: Call,
        current_time: float | None = None,
    ) -> dict:
        """Build the strict contract HIL allocation payload for `POST /allocate`.

        Embeds:
            - `"request"`: Strict contract `Request` JSON (`{"request_id", "time_s", "src", "dst"}`).
            - `"states"`: List of strict contract `ElevatorState` JSON snapshots for all elevators.
        """
        effective_time = call.time_s if current_time is None else float(current_time)
        if not _is_strict_number(effective_time) or effective_time < 0:
            raise ValueError(
                f"current_time must be a non-negative finite number, got {effective_time!r}."
            )
        return {
            "request": call.to_request_dict(),
            "states": building.get_all_snapshots(
                time_s=effective_time, include_sensors=True
            ),
        }

    @classmethod
    def validate_esp32_response(
        cls,
        response: object,
        call: Call,
        capable_elevators: list[Elevator],
    ) -> str:
        """Validate a contract `Response` JSON object returned by the ESP32 allocator.

        Enforces:
            - Exact keys `{"request_id", "elevator_id"}` (`additionalProperties: false`).
            - `request_id` matches `call.request_id`.
            - `elevator_id` is a non-empty string belonging to `capable_elevators` (Rule 8).

        Returns:
            Validated `elevator_id` string.

        Raises:
            ValueError: If any schema or semantic contract rule is violated.
        """
        if not isinstance(response, dict):
            raise ValueError(
                f"ESP32 Response must be a JSON object, got {type(response).__name__}."
            )

        keys = set(response.keys())
        missing = cls._RESPONSE_KEYS - keys
        extra = keys - cls._RESPONSE_KEYS
        if missing:
            raise ValueError(
                f"ESP32 Response missing required keys: {sorted(missing)}."
            )
        if extra:
            raise ValueError(
                f"ESP32 Response contains forbidden extra keys: {sorted(extra)}."
            )

        resp_req_id = response["request_id"]
        resp_el_id = response["elevator_id"]
        if not isinstance(resp_req_id, str) or resp_req_id != call.request_id:
            raise ValueError(
                f"ESP32 Response request_id mismatch: expected {call.request_id!r}, "
                f"got {resp_req_id!r}."
            )
        if not isinstance(resp_el_id, str) or len(resp_el_id) < 1:
            raise ValueError(
                f"ESP32 Response elevator_id must be a non-empty string, got {resp_el_id!r}."
            )

        capable_ids = {e.elevator_id for e in capable_elevators}
        if resp_el_id not in capable_ids:
            raise ValueError(
                f"ESP32 assigned elevator {resp_el_id!r} which cannot serve call "
                f"{call.request_id!r} ({call.src} -> {call.dst}); eligible: {sorted(capable_ids)}."
            )

        return resp_el_id

    def _apply_assignment_to_elevator(self, elevator: Elevator, call: Call) -> str:
        """Attach `call` to `elevator` using the optimal motion-consistent stop queue."""
        _, optimal_queue, positions = self._evaluate_candidates(elevator, call)
        if positions is not None:
            elevator.add_call(call, insert_positions=positions)
        else:
            elevator.add_call(call)
            elevator.stop_queue = list(optimal_queue)
        return elevator.elevator_id

    def _allocate_esp32(
        self,
        building: Building,
        capable_elevators: list[Elevator],
        call: Call,
        current_time: float | None,
    ) -> str:
        """Delegate elevator selection to an ESP32 microcontroller over WiFi HTTP+JSON.

        Synchronizes `SimulationConfig` once per building via `POST /config`, transmits
        strict contract `Request` + `ElevatorState` snapshots to `POST /allocate`, validates
        the returned contract `Response` (`{"request_id", "elevator_id"}`) against Rule 8,
        and updates the selected elevator's queue in the PC simulator.

        If `self.fallback_to_local` is True and transport/timeout errors occur, falls back
        transparently to `_allocate_local()`.
        """
        payload = self.build_esp32_allocate_payload(building, call, current_time)
        start_s = time.perf_counter()

        try:
            if self._synced_building_id != id(building):
                self.sync_esp32_config(building)
            response = self._request_esp32("/allocate", method="POST", payload=payload)
        except RuntimeError:
            if self.fallback_to_local:
                self.esp32_fallback_count += 1
                return self._allocate_local(capable_elevators, call)
            raise

        self.esp32_last_latency_ms = (time.perf_counter() - start_s) * 1000.0
        self.esp32_request_count += 1

        chosen_id = self.validate_esp32_response(response, call, capable_elevators)
        chosen_elevator = building.get_elevator(chosen_id)
        return self._apply_assignment_to_elevator(chosen_elevator, call)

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
            ValueError: If no elevator in `building` can serve both `call.src` and `call.dst`,
                or if an ESP32 response violates the shared JSON contract / Rule 8.
            RuntimeError: If ESP32 communication fails and `fallback_to_local` is False.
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

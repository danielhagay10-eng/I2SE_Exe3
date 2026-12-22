# Low-Level Design (LLD) — Class Abstraction & Public API

Each class is implemented in its own dedicated module under `simulator/` to maintain clean separation of concerns and strict compliance with the shared class contract (`data/elevator-contract.schema.json`).

### Contract Validation Rules (Enforced in Code)
All JSON inputs/outputs enforce `additionalProperties: false` and the following semantic rules (Contract Section 13):
1. Elevator IDs within a building are unique non-empty strings.
2. Each elevator's `floors` is a subset of the building's `floors`.
3. Each elevator's `initial_floor` is included in that elevator's `floors`.
4. Range-format `Floors` (`{"min", "max"}`) satisfies `max >= min`; array-format `Floors` is non-empty with unique integers.
5. `boarding_time_s` satisfies `min <= mean` (with `mean > 0`, `std >= 0`, `min >= 0`).
6. Every request satisfies `src != dst`, and at least one elevator in the building serves both `src` and `dst`.
7. If `metadata.lobby_floor` is specified, it belongs to the building's `floors`.
8. In every `Response`, the assigned `elevator_id` serves both `src` and `dst`.

---

## 1. `Call` (`simulator/call.py`)
Represents a single passenger elevator request (`Request`) in a Destination Dispatch system and tracks its lifecycle (`ASSIGN` -> `PICKUP` -> `DROPOFF`).

### Attributes
* `request_id: str` — Unique non-empty identifier for the request (e.g., `"R1"`).
* `time_s: float` — Timestamp (in seconds, `>= 0`) when the passenger made the request.
* `src: int` — Origin floor.
* `dst: int` — Pre-selected destination floor (`dst != src`).
* `assigned_elevator: str | None` — String ID of the allocated elevator (`None` before dispatch).
* `pickup_time: float | None` — Simulation timestamp when doors opened at `src` (`PICKUP`).
* `arrival_time: float | None` — Simulation timestamp when doors opened at `dst` (`DROPOFF`).

### Public Methods
* `__init__(self, request_id: str, time_s: float, src: int, dst: int) -> None` — Validates `request_id` (non-empty `str`), `time_s >= 0`, and `src != dst`.
* `from_request_dict(cls, data: dict) -> "Call"` — Parses and strictly validates a contract `Request` JSON object (rejecting missing or extra keys).
* `direction(self) -> int` — Returns `1` for UP (`dst > src`) or `-1` for DOWN (`dst < src`).
* `waiting_time(self) -> float | None` — Returns `pickup_time - time_s` once picked up, else `None`.
* `ride_time(self) -> float | None` — Returns `arrival_time - pickup_time` once completed, else `None`.
* `total_time(self) -> float | None` — Returns `arrival_time - time_s` once completed, else `None`.
* `to_request_dict(self) -> dict` — Returns strict contract `Request` dict: `{"request_id", "time_s", "src", "dst"}`.
* `to_response_dict(self) -> dict` — Returns strict contract `Response` dict: `{"request_id", "elevator_id"}` (raises `ValueError` if unassigned).
* `to_dict(self) -> dict` — Returns full internal representation (all lifecycle fields + `direction`) for debugging/internal logging.

---

## 2. `Elevator` (`simulator/elevator.py`)
Models the static configuration, constant-acceleration kinematics, door/boarding timing, real-time state, and stop queue of a single smart elevator car.

### Kinematics Model
For a trip of distance $d = |\Delta f| > 0$ with `max_speed_floors_per_s` ($v_{\max}$) and symmetric `acceleration_floors_per_s2` ($a$):
* Critical distance to reach full speed: $d_{\text{crit}} = v_{\max}^2 / a$.
* If $d \ge d_{\text{crit}}$ (trapezoidal velocity profile): $t_{\text{travel}}(d) = d / v_{\max} + v_{\max} / a$.
* If $d < d_{\text{crit}}$ (triangular velocity profile): $t_{\text{travel}}(d) = 2\sqrt{d / a}$.
* Per passenger boarding or exiting: sampled from $\max(\text{min}, \mathcal{N}(\text{mean}, \text{std}^2))$ using the simulation RNG (`seed`).

### Attributes
* `elevator_id: str` — Unique elevator identifier (e.g., `"E1"`).
* `floors: frozenset[int]` — Set of floors served by this elevator.
* `initial_floor: int` — Starting floor at `t = 0` (idle, doors closed).
* `max_persons: int` — Maximum passenger count (`>= 1`). *(Weight is not tracked; `max_weight_kg` is accepted in JSON config only for shared-schema compatibility.)*
* `door_open_s: float` / `door_close_s: float` — Door open/close durations (`>= 0`).
* `max_speed_floors_per_s: float` — Maximum speed in floors/sec (`> 0`).
* `acceleration_floors_per_s2: float` — Constant acceleration and deceleration in floors/sec² (`> 0`).
* `boarding_time_mean: float` / `boarding_time_std: float` / `boarding_time_min: float` — Normal boarding/exiting parameters (`min <= mean`).
* `current_floor: float` — Continuous floor position during simulation.
* `last_passed_floor: int` — Last integer floor passed (reported in `ElevatorState.floor`).
* `state: str` — Current state (`"IDLE"`, `"UP"`, `"DOWN"`, `"DOORS_OPEN"`).
* `stop_queue: list[int]` — Ordered sequence of scheduled target floors.
* `active_calls: list[Call]` — Passengers currently assigned to or riding inside this elevator.
* `persons: int` — Current passenger count inside the elevator.

### Public Methods
* `__init__(self, config: dict) -> None` — Strictly validates an `Elevator` contract dict (`additionalProperties: false`, valid `Floors`, `initial_floor in floors`, `boarding_time_s.min <= mean`).
* `can_serve(self, floor: int) -> bool` — Returns whether `floor` is in `self.floors`.
* `can_serve_call(self, call: Call) -> bool` — Returns whether both `call.src` and `call.dst` are in `self.floors`.
* `travel_time(self, distance_floors: float) -> float` — Computes exact travel time using the constant-acceleration kinematics model.
* `sample_boarding_time(self, rng: random.Random) -> float` — Draws a single passenger boarding/exiting duration from `boarding_time_s`.
* `add_call(self, call: Call, insert_positions: tuple[int, int] | None = None) -> None` — Validates serviceability and inserts `call.src` and `call.dst` into `stop_queue`.
* `step(self, dt: float, current_time: float, rng: random.Random | None = None) -> list[dict]` — Advances elevator physics by `dt` seconds; emits `PICKUP`/`DROPOFF` event records when doors open at a stop.
* `estimate_completion_time(self, candidate_queue: list[int]) -> float` — Computes deterministic travel + door + mean boarding estimate for a candidate stop sequence.
* `get_state_snapshot(self, time_s: float, include_sensors: bool = True) -> dict` — Returns strict contract `ElevatorState` dict (`elevator_id`, `time_s`, `floor`, `queue`, and optionally `persons`).

---

## 3. `Building` (`simulator/building.py`)
Encapsulates `SimulationConfig` (`seed` + `building`) and validates all building-level and cross-entity contract rules.

### Attributes
* `seed: int` — Deterministic simulation random seed from `SimulationConfig`.
* `name: str` — Building name.
* `address: str | None` — Optional address.
* `floors: frozenset[int]` — All floors existing in the building.
* `metadata: dict` — Optional validated `BuildingMetadata` (`building_type`, `lobby_floor`, `occupants`, `timezone`, `notes`).
* `elevators: list[Elevator]` — List of `Elevator` instances (at least one, unique string IDs).

### Public Methods
* `__init__(self, config: dict) -> None` — Strictly parses and validates a `SimulationConfig` dict (including all Section 13 rules).
* `from_json(cls, json_path: str) -> "Building"` — Factory method to load and validate `SimulationConfig` from a JSON file.
* `create_custom_config(cls, num_floors: int, num_elevators: int, ...) -> dict` — Dynamically builds a contract-compliant `SimulationConfig` dict with optional local/express/connector zoning.
* `to_config_dict(self) -> dict` — Returns a deep copy of the validated `SimulationConfig` dict (used to synchronize static building specs to the ESP32 via `POST /config`).
* `get_elevator(self, elevator_id: str) -> Elevator` — Retrieves an elevator instance by string ID.
* `get_capable_elevators(self, src: int, dst: int) -> list[Elevator]` — Returns all elevators that serve both `src` and `dst`.
* `get_all_snapshots(self, time_s: float) -> list[dict]` — Collects strict `ElevatorState` snapshots from all elevators.

---

## 4. `ElevatorAllocator` (`simulator/allocator.py`)
Computes the optimal `elevator_id: str` for an incoming `Call`, supporting both local Python execution and hardware-in-the-loop execution on an ESP32 over WiFi/BLE using the shared `Request` / `Response` / `ElevatorState` JSON messages.

### Attributes
* `mode: str` — `"LOCAL"` or `"ESP32"`.
* `esp32_endpoint: str | None` — Normalized HTTP base URL of the ESP32 controller when running in `"ESP32"` mode.
* `esp32_timeout_s: float` — Per-request HTTP timeout in seconds (`> 0`, default `5.0`).
* `esp32_retries: int` — Number of retry attempts on transient network/timeout errors (`>= 0`, default `1`).
* `fallback_to_local: bool` — Optional fallback to `_allocate_local()` when ESP32 communication fails after retries.
* `esp32_request_count: int` / `esp32_fallback_count: int` / `esp32_last_latency_ms: float | None` — Live HIL session telemetry.

### Public Methods
* `__init__(self, mode: str = "LOCAL", esp32_endpoint: str | None = None, *, esp32_timeout_s: float = 5.0, esp32_retries: int = 1, fallback_to_local: bool = False, transport: Callable | None = None) -> None`
* `allocate(self, building: Building, call: Call, current_time: float | None = None) -> str` — Dispatches to `_allocate_local` or `_allocate_esp32`, validates that the returned `elevator_id` serves both `call.src` and `call.dst`, and returns `elevator_id`.
* `compute_marginal_cost(self, elevator: Elevator, call: Call) -> tuple[float, list[int]]` — Evaluates the best insertion of `(call.src, call.dst)` into `elevator.stop_queue` and returns `(added_system_time, optimal_queue)`.
* `check_esp32_health(self) -> dict` — Calls `GET /health` on `esp32_endpoint`.
* `sync_esp32_config(self, building: Building) -> dict` — Pushes `building.to_config_dict()` to `POST /config`.
* `build_esp32_allocate_payload(building: Building, call: Call, current_time: float | None = None) -> dict` — Constructs the strict contract `{"request", "states"}` JSON payload.
* `validate_esp32_response(cls, response: object, call: Call, capable_elevators: list[Elevator]) -> str` — Enforces strict `Response` schema (`additionalProperties: false`), `request_id` match, and Contract Rule 8.

---

## 5. `RequestGenerator` (`simulator/request_generator.py`)
Generates chronological passenger requests (`Call` objects) conforming to the building's serviceable floor pairs and exports/loads `requests.csv`.

### Attributes
* `building: Building` — Validated building configuration (provides `floors`, `elevators`, `metadata`, and default `seed`).
* `seed: int` — Random seed for reproducible generation.

### Public Methods
* `__init__(self, building: Building, seed: int | None = None) -> None`
* `generate(self, num_calls: int, duration: float, profile: str = "UNIFORM") -> list[Call]` — Generates requests with `request_id` (`"R1"`, `"R2"`, ...), `src != dst`, at least one capable elevator per request, sorted by `(time_s, request_id)`.
* `save_calls_csv(self, calls: list[Call], output_path: str) -> None` — Exports UTF-8 CSV with exact header `request_id,time_s,src,dst`.
* `load_calls_csv(self, input_path: str) -> list[Call]` — Loads and validates `requests.csv` into `Call` objects.

---

## 6. `SimulationEngine` (`simulator/simulation_engine.py`)
Coordinates the simulation clock, deterministic RNG (`building.seed`), request dispatching, elevator kinematics, full-car re-requests, `output.csv` logging, and performance metrics.

### Attributes
* `building: Building` — The simulated building.
* `allocator: ElevatorAllocator` — Active allocation strategy (`"LOCAL"` or `"ESP32"`).
* `calls: list[Call]` — Chronological list of incoming calls.
* `current_time: float` — Virtual simulation clock (in seconds).
* `dt: float` — Simulation time step resolution.
* `output_records: list[dict]` — Recorded `OutputCsvRow` events (`ASSIGN`, `PICKUP`, `DROPOFF`).

### Public Methods
* `__init__(self, building: Building, allocator: ElevatorAllocator, calls: list[Call], dt: float = 0.1) -> None`
* `run(self, on_tick: callable = None) -> dict` — Executes the full simulation loop until all calls are served; supports optional GUI callback per tick and returns summary metrics.
* `export_output(self, output_path: str) -> None` — Writes UTF-8 `output.csv` with exact header `request_id,time_s,src,dst,elevator_id,event,floor` (3 rows per completed request).
* `get_metrics(self) -> dict` — Computes total/average waiting time (`PICKUP - ASSIGN`), ride time (`DROPOFF - PICKUP`), and total system time (`DROPOFF - ASSIGN`).

---

## 7. `PlaybackController` & `ElevatorVisualizerGUI` (`simulator/gui.py`)
Provides a pure-Python, time-ratio-preserving playback controller (`PlaybackController`, `0.25x`–`50x`) and an interactive Tkinter building visualizer (`ElevatorVisualizerGUI`) supporting live building/elevator reconfiguration, animated boarding/exiting transfers (`PassengerTransfer`), real-time Hebrew explanations, live metrics, and one-click `output.csv` export.


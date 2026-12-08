# Low-Level Design (LLD) — Class Abstraction & Public API

Each class is implemented in its own dedicated module under `simulator/` to maintain clean separation of concerns and mirror the object-oriented design.

---

## 1. `Call` (`simulator/call.py`)
Represents a single passenger elevator request in a Destination Dispatch system.

### Attributes
* `call_id: int` — Unique sequential identifier for the request.
* `time: float` — Timestamp (in seconds) when the passenger made the request.
* `src: int` — Origin floor.
* `target: int` — Pre-selected destination floor.
* `assigned_elevator: int | None` — ID of the allocated elevator (`None` before dispatch).
* `pickup_time: float | None` — Simulation timestamp when the passenger boarded.
* `arrival_time: float | None` — Simulation timestamp when the passenger reached `target`.

### Public Methods
* `__init__(self, call_id: int, time: float, src: int, target: int) -> None`
* `direction(self) -> int` — Returns `1` for UP (`target > src`) or `-1` for DOWN (`target < src`).
* `waiting_time(self) -> float` — Returns `pickup_time - time` once picked up.
* `total_time(self) -> float` — Returns `arrival_time - time` once completed.
* `to_dict(self) -> dict` — Serializes the call for JSON logging or ESP32 transmission.

---

## 2. `Elevator` (`simulator/elevator.py`)
Models the physical parameters, real-time state, and stop queue of a single smart elevator car.

### Attributes
* `elevator_id: int` — Unique elevator identifier.
* `min_floor: int` / `max_floor: int` — Operational floor boundaries.
* `speed: float` — Travel speed (floors per second).
* `floor_time: float` — Time to traverse a single floor.
* `open_time: float` / `close_time: float` — Door operation durations.
* `start_time: float` / `stop_time: float` — Acceleration and deceleration times.
* `capacity: int` — Maximum passenger capacity.
* `current_floor: float` — Current continuous/discrete floor position.
* `state: str` — Current state (`"IDLE"`, `"UP"`, `"DOWN"`, `"DOORS_OPEN"`).
* `stop_queue: list[int]` — Ordered sequence of scheduled target floors.
* `active_calls: list[Call]` — Passengers currently assigned to or riding inside this elevator.

### Public Methods
* `__init__(self, elevator_id: int, config: dict) -> None`
* `add_call(self, call: Call, insert_positions: tuple[int, int] | None = None) -> None` — Assigns a `Call` and inserts its `src` and `target` into `stop_queue`.
* `step(self, dt: float, current_time: float) -> list[dict]` — Advances elevator physics by `dt` seconds; returns stop log events if a floor stop occurred.
* `estimate_completion_time(self, candidate_queue: list[int]) -> float` — Computes total travel + door time for a given stop sequence.
* `get_state_snapshot(self) -> dict` — Returns compact state dictionary (`id`, `floor`, `state`, `load`, `stop_queue`) for the allocator / ESP32.

---

## 3. `Building` (`simulator/building.py`)
Encapsulates the building configuration and manages the collection of elevators.

### Attributes
* `min_floor: int` — Lowest floor in the building.
* `max_floor: int` — Highest floor in the building.
* `elevators: list[Elevator]` — List of `Elevator` instances operating in the building.

### Public Methods
* `__init__(self, config: dict) -> None` — Initializes floors and instantiates elevators from parsed JSON config.
* `from_json(cls, json_path: str) -> "Building"` — Factory method to load building configuration from a JSON file.
* `get_elevator(self, elevator_id: int) -> Elevator` — Retrieves an elevator instance by ID.
* `get_all_snapshots(self) -> list[dict]` — Collects state snapshots from all elevators.

---

## 4. `ElevatorAllocator` (`simulator/allocator.py`)
Computes the optimal `elevator_id` for an incoming request, supporting both local Python execution and hardware-in-the-loop execution on an ESP32 over WiFi/BLE.

### Attributes
* `mode: str` — `"LOCAL"` or `"ESP32"`.
* `esp32_endpoint: str | None` — IP/port or BLE address when running in `"ESP32"` mode.

### Public Methods
* `__init__(self, mode: str = "LOCAL", esp32_endpoint: str | None = None) -> None`
* `allocate(self, building: Building, call: Call) -> int` — Dispatches the request to either `_allocate_local` or `_allocate_esp32` and returns the chosen `elevator_id`.
* `compute_marginal_cost(self, elevator: Elevator, call: Call) -> tuple[float, list[int]]` — Evaluates the best insertion of `(call.src, call.target)` into `elevator.stop_queue` and returns `(added_wait_time, optimal_queue)`.

---

## 5. `RequestGenerator` (`simulator/request_generator.py`)
Generates chronological passenger requests `(time, src, target)` based on the building/simulation JSON parameters.

### Attributes
* `config: dict` — Simulation and building parameters loaded from JSON.
* `seed: int | None` — Random seed for reproducible benchmark generation.

### Public Methods
* `__init__(self, config: dict, seed: int | None = None) -> None`
* `generate(self, num_calls: int, duration: float, profile: str = "UNIFORM") -> list[Call]` — Generates a time-sorted list of `Call` objects (`"UNIFORM"`, `"UP_PEAK"`, `"DOWN_PEAK"`).
* `save_calls_csv(self, calls: list[Call], output_path: str) -> None` — Exports generated calls to the standard `(time, src, target)` format.
* `load_calls_csv(self, input_path: str) -> list[Call]` — Loads an existing request list from file.

---

## 6. `SimulationEngine` (`simulator/simulation_engine.py`)
Coordinates the simulation clock, request dispatching, elevator movement, output logging, and performance metrics.

### Attributes
* `building: Building` — The simulated building.
* `allocator: ElevatorAllocator` — The active allocation strategy (local or ESP32).
* `calls: list[Call]` — Chronological list of incoming calls.
* `current_time: float` — Virtual simulation clock (in seconds).
* `dt: float` — Simulation time step resolution.
* `output_records: list[dict]` — Recorded allocations and per-stop elevator events.

### Public Methods
* `__init__(self, building: Building, allocator: ElevatorAllocator, calls: list[Call], dt: float = 0.1) -> None`
* `run(self, on_tick: callable = None) -> dict` — Executes the full simulation loop until all calls are served; supports optional GUI callback per tick and returns summary metrics.
* `export_output(self, output_path: str) -> None` — Writes the standardized output file containing request allocations and individual stop lines with `elevator_id`.
* `get_metrics(self) -> dict` — Computes total waiting time, average waiting time, and total system time.
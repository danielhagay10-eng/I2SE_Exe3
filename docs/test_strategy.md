# Test Strategy & Living Test Inventory

This document defines the testing strategy for the **Smart Elevator Allocation System** and serves as a **living inventory** updated whenever new tests are added to `tests/`.

---

## 1. Objectives

1. **Functional Correctness:** Every class in `simulator/` adheres strictly to the public API and behavior defined in `docs/low_level_design.md`.
2. **Constraint Enforcement:** Verify core Destination Dispatch constraints from `docs/design.md` — valid floor transitions (`src != target`), precedence (`src` before `target`), elevator capacity limits, and motion consistency.
3. **JSON & ESP32 Compatibility:** Validate that configuration parsing (`data/building_config.json`) and serialized payloads (`to_dict()`, `get_state_snapshot()`) are strictly JSON-serializable and schema-consistent.
4. **Determinism & Regression Safety:** Random traffic generation and simulation runs remain reproducible when given a fixed seed (`random_seed`).

---

## 2. Testing Levels

| Level | Scope | Location | Goal |
| :--- | :--- | :--- | :--- |
| **Unit Tests** | Single class/module in isolation | `tests/test_<module>.py` | Verify attributes, calculations, state transitions, edge cases, and input validation. |
| **Integration Tests** | Multi-class workflows (`Building` + `Allocator` + `SimulationEngine`) | `tests/test_integration.py` (planned) | Verify full end-to-end simulation runs, zero dropped calls, and accurate aggregate metrics. |
| **Protocol / HIL Tests** | JSON payloads & ESP32 allocator interface (mocked transport) | `tests/test_esp32_protocol.py` (planned) | Verify request/response schemas, timeouts, and error handling without requiring physical hardware. |

---

## 3. Conventions & Execution

* **Framework:** Python standard library `unittest` (fully compatible with `pytest` as well).
* **Structure:** One test file per module under `tests/` mirroring `simulator/` (e.g., `simulator/call.py` -> `tests/test_call.py`).
* **Naming:** `test_<method_or_behavior>_<scenario>` for clear failure diagnostics.
* **Living Documentation Rule:** Whenever a new test file or test case is added, update the **Test Inventory** section below in the same step.

### Running Tests
```bash
# Using standard library unittest
python -m unittest discover -s tests -v

# Or using pytest (if installed)
pytest -v
```

---

## 4. Test Inventory

### 4.1 `Call` — `tests/test_call.py` (Implemented)

Covers `simulator/call.py`.

| Test Case | Category | Description | Expected Behavior |
| :--- | :--- | :--- | :--- |
| `test_init_valid_call_defaults` | Happy Path | Initializes a valid `Call` with `call_id`, `time`, `src`, `target`. | Stores attributes (`time` as `float`) and initializes `assigned_elevator`, `pickup_time`, `arrival_time` to `None`. |
| `test_init_negative_floors_allowed` | Edge Case | Creates calls involving negative (basement) floors. | Accepts negative floor indices without error. |
| `test_init_zero_time_allowed` | Boundary | Creates a call at `time = 0`. | Succeeds and stores `time == 0.0`. |
| `test_init_same_src_and_target_raises` | Validation | Attempts to create a call with `src == target`. | Raises `ValueError`. |
| `test_init_negative_time_raises` | Validation | Attempts to create a call with `time < 0`. | Raises `ValueError`. |
| `test_direction_up` | Happy Path | Checks `direction()` when `target > src`. | Returns `1`. |
| `test_direction_down` | Happy Path | Checks `direction()` when `target < src`. | Returns `-1`. |
| `test_waiting_time_before_and_after_pickup` | State / Edge Case | Checks `waiting_time()` before and after `pickup_time` is assigned. | Returns `None` before pickup; returns `pickup_time - time` afterward. |
| `test_total_time_before_and_after_arrival` | State / Edge Case | Checks `total_time()` before and after `arrival_time` is assigned. | Returns `None` before arrival; returns `arrival_time - time` afterward. |
| `test_to_dict_initial_and_completed_json_serializable` | Serialization | Calls `to_dict()` in initial and completed states and serializes via `json.dumps`. | Returns expected dictionary schema including `direction`, and round-trips cleanly as JSON. |
| `test_repr_contains_key_fields` | Utility | Checks `repr(call)` string formatting. | Includes `call_id`, `src`, `target`, and `assigned_elevator`. |

---

### 4.2 Planned Modules

| Module | Planned Test File | Status | Focus Areas |
| :--- | :--- | :--- | :--- |
| `Elevator` | `tests/test_elevator.py` | Planned | Physics/kinematics (`step`), door timings, `add_call`, `estimate_completion_time`, capacity, `get_state_snapshot`. |
| `Building` | `tests/test_building.py` | Planned | JSON loading (`from_json`), elevator lookup, boundary checks, `get_all_snapshots`. |
| `ElevatorAllocator` | `tests/test_allocator.py` | Planned | Marginal cost calculation, precedence/capacity constraints, local vs. mocked ESP32 dispatch. |
| `RequestGenerator` | `tests/test_request_generator.py` | Planned | Time sorting, valid floors (`src != target`), traffic profiles (`UNIFORM`, `UP_PEAK`, `DOWN_PEAK`), seed reproducibility, CSV save/load. |
| `SimulationEngine` | `tests/test_simulation_engine.py` | Planned | Simulation loop completion, `on_tick` callback, metrics aggregation, output file export format. |
| End-to-End & HIL | `tests/test_integration.py` | Planned | Full simulation on `data/building_config.json`, invariants across all calls and elevators. |

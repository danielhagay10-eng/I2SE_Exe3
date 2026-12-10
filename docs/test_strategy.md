# Test Strategy & Living Test Inventory

This document defines the testing strategy for the **Smart Elevator Allocation System** and serves as a **living inventory** updated whenever new tests are added to `tests/`.

All tests verify strict conformance to the shared class contract (`data/elevator-contract.schema.json`).

---

## 1. Objectives

1. **Functional Correctness:** Every class in `simulator/` adheres strictly to the public API and behavior defined in `docs/low_level_design.md`.
2. **Contract & Semantic Validation (Section 13 Rules):** Enforce `additionalProperties: false`, exact key names/types, unique elevator IDs, floor subsets, `initial_floor` membership, `max >= min`, `boarding_time_s.min <= mean`, `src != dst`, `lobby_floor` membership, and serviceable elevator assignments.
3. **Physics & Constraint Accuracy:** Verify constant-acceleration/deceleration kinematics, door timings, normal-distributed `boarding_time_s` (clamped at `min`), capacity limits (`max_persons`), and full-car re-request handling.
4. **CSV & JSON Interoperability:** Verify strict JSON schemas (`SimulationConfig`, `ElevatorState`, `Request`, `Response`) and exact CSV headers/sorting (`requests.csv`, `output.csv`).
5. **Determinism & Regression Safety:** Identical `SimulationConfig` (`seed`) + `requests.csv` produces identical results across runs.

---

## 2. Testing Levels

| Level | Scope | Location | Goal |
| :--- | :--- | :--- | :--- |
| **Unit Tests** | Single class/module in isolation | `tests/test_<module>.py` | Verify attributes, calculations, state transitions, edge cases, and contract validation. |
| **Integration Tests** | Multi-class workflows (`Building` + `Allocator` + `SimulationEngine`) | `tests/test_integration.py` (planned) | Verify full end-to-end simulation runs on `data/building_config.json`, valid `output.csv` (3 rows/request), and accurate aggregate metrics. |
| **Protocol / HIL Tests** | JSON payloads & ESP32 allocator interface (mocked transport) | `tests/test_esp32_protocol.py` (planned) | Verify strict `Request` / `Response` / `ElevatorState` schemas (`additionalProperties: false`), timeouts, and error handling without physical hardware. |

---

## 3. Conventions & Execution

* **Framework:** Python standard library `unittest` (fully compatible with `pytest` as well).
* **Structure:** One test file per module under `tests/` mirroring `simulator/` (e.g., `simulator/call.py` -> `tests/test_call.py`).
* **Naming:** `test_<method_or_behavior>_<scenario>` with a one-line docstring describing the exact assertion.
* **Living Documentation Rule:** Whenever a new test file or test case is added or updated, update the **Test Inventory** section below in the same step.

### Running Tests
```bash
# Using standard library unittest
python -m unittest discover -s tests -v

# Or using pytest (if installed)
pytest -v
```

---

## 4. Test Inventory

### 4.1 `Call` — `tests/test_call.py` (Implemented — 19 tests)

Covers `simulator/call.py` against Contract `Request` and `Response` schemas.

| Test Case | Category | Description | Expected Behavior |
| :--- | :--- | :--- | :--- |
| `test_init_valid_call_defaults` | Happy Path | Initializes a valid `Call` with `request_id`, `time_s`, `src`, `dst`. | Stores attributes (`time_s` as `float`) and initializes tracking fields to `None`. |
| `test_init_negative_floors_allowed` | Edge Case | Creates calls involving negative (basement) floors. | Accepts negative floor indices without error. |
| `test_init_zero_time_allowed` | Boundary | Creates a call at `time_s = 0`. | Succeeds and stores `time_s == 0.0`. |
| `test_init_empty_or_non_string_request_id_raises` | Contract Validation | Passes `""` or integer as `request_id`. | Raises `ValueError` (enforces non-empty string). |
| `test_init_same_src_and_dst_raises` | Contract Validation | Attempts to create a call with `src == dst` (Rule 6). | Raises `ValueError`. |
| `test_init_negative_or_invalid_time_raises` | Contract Validation | Passes negative, boolean, `NaN`, or `inf` as `time_s`. | Raises `ValueError`. |
| `test_init_non_integer_floors_raises` | Contract Validation | Passes float or boolean as `src` / `dst`. | Raises `ValueError`. |
| `test_from_request_dict_valid` | Deserialization | Parses a valid `Request` JSON dict via `from_request_dict()`. | Returns matching `Call` instance. |
| `test_from_request_dict_extra_key_raises` | Contract Validation | Passes a `Request` dict containing an unexpected key. | Raises `ValueError` (enforces `additionalProperties: false`). |
| `test_from_request_dict_missing_key_raises` | Contract Validation | Passes a `Request` dict missing a required key (`dst`). | Raises `ValueError`. |
| `test_direction_up` | Happy Path | Checks `direction()` when `dst > src`. | Returns `1`. |
| `test_direction_down` | Happy Path | Checks `direction()` when `dst < src`. | Returns `-1`. |
| `test_waiting_time_before_and_after_pickup` | State / Metric | Checks `waiting_time()` before and after `pickup_time` is set. | Returns `None` before pickup; `pickup_time - time_s` afterward. |
| `test_ride_time_before_and_after_completion` | State / Metric | Checks `ride_time()` before pickup, after pickup only, and after arrival. | Returns `None` until both are set; `arrival_time - pickup_time` afterward. |
| `test_total_time_before_and_after_arrival` | State / Metric | Checks `total_time()` before and after `arrival_time` is set. | Returns `None` before arrival; `arrival_time - time_s` afterward. |
| `test_to_request_dict_strict_contract_schema` | Serialization | Calls `to_request_dict()` on an assigned `Call` and round-trips through JSON. | Emits strictly `{"request_id", "time_s", "src", "dst"}` with no extra keys. |
| `test_to_response_dict_unassigned_raises_and_assigned_strict_schema` | Serialization | Calls `to_response_dict()` before and after assignment. | Raises `ValueError` when unassigned; emits strictly `{"request_id", "elevator_id"}` when assigned. |
| `test_to_dict_internal_representation_json_serializable` | Serialization | Calls `to_dict()` for internal debugging/logging and round-trips through JSON. | Returns full lifecycle fields + `direction` as valid JSON. |
| `test_repr_contains_key_fields` | Utility | Checks `repr(call)` string formatting. | Includes `request_id`, `src`, `dst`, and `assigned_elevator`. |

---

### 4.2 `Elevator` & `parse_floors` — `tests/test_elevator.py` (Implemented — 19 tests)

Covers `simulator/elevator.py` against Contract `Floors`, `Elevator`, `ElevatorState`, and `OutputCsvRow` schemas.

| Test Case | Category | Description | Expected Behavior |
| :--- | :--- | :--- | :--- |
| `test_parse_floors_range_valid` | Happy Path | Parses range-format `Floors` including negative floors and `min == max`. | Returns expected `frozenset[int]`. |
| `test_parse_floors_array_valid` | Happy Path | Parses array-format `Floors` (`[0, 10, 11, 12]`). | Returns expected `frozenset[int]`. |
| `test_parse_floors_range_invalid_raises` | Contract Validation | Tests `max < min` (Rule 4), extra/missing keys, and non-integer bounds. | Raises `ValueError`. |
| `test_parse_floors_array_invalid_raises` | Contract Validation | Tests empty list, duplicate floors, non-integer items, and invalid type. | Raises `ValueError`. |
| `test_init_valid_from_building_config_json` | Integration / Init | Loads `E1` (range) and `E2` (array) directly from `data/building_config.json`. | Initializes `IDLE`, `persons == 0`, correct floors, and no weight attributes. |
| `test_init_valid_without_max_weight_kg` | Config Flexibility | Initializes an `Elevator` dict without `max_weight_kg`. | Succeeds cleanly using `max_persons` only. |
| `test_init_contract_validation_errors` | Contract Validation | Tests extra/missing keys, `initial_floor` outside `floors` (Rule 3), `min > mean` (Rule 5), extra `boarding_time_s` key, and `max_persons < 1`. | Raises `ValueError` for every violation. |
| `test_can_serve_and_can_serve_call` | Serviceability | Checks express elevator `E2` against serviceable and unserviceable calls (Rule 8). | Returns `True` iff both `src` and `dst` are in `elevator.floors`. |
| `test_travel_time_zero_triangular_and_trapezoidal` | Kinematics | Verifies `d == 0`, triangular ($d < v_{\max}^2/a$), boundary ($d = d_{\text{crit}}$), trapezoidal ($d > d_{\text{crit}}$), and negative distance error. | Matches exact analytical formulas; raises `ValueError` for `d < 0`. |
| `test_sample_boarding_time_clamping_and_determinism` | Stochastic / Seed | Tests `std == 0` exact mean, `min` lower clamping under high `std`, and identical seed reproducibility. | Exact `mean` for `std == 0`, all samples `>= min`, identical sequences for same seed. |
| `test_get_state_snapshot_strict_contract_schema` | Serialization | Checks `ElevatorState` dict with/without sensors, no `load_kg`, integer `floor`, JSON round-trip, and negative `time_s`. | Exact schema keys, JSON-safe, raises `ValueError` for `time_s < 0`. |
| `test_add_call_default_and_insert_positions_dedup` | Queue Management | Tests default append, custom `(src_idx, dst_idx)`, adjacent stop deduplication, duplicate call rejection, unserviceable call rejection, and invalid indices. | Maintains precedence (`src` before `dst`), collapses consecutive duplicates, rejects invalid calls/indices. |
| `test_estimate_completion_time_matches_physics` | Estimation | Checks empty queue, multi-stop queue with adjacent duplicates, and unserviceable floor rejection. | Matches exact travel + door + mean boarding time; raises `ValueError` on unserviceable floor. |
| `test_step_single_passenger_full_lifecycle_exact_timestamps` | Simulation Physics | Runs a full trip (`0 -> 10`) and checks exact `PICKUP` and `DROPOFF` timestamps and `OutputCsvRow` keys. | `PICKUP` at `t=2.0`, `DROPOFF` at `t=14.0`, exact schema keys, ends `IDLE` with `persons == 0`. |
| `test_step_dt_independence` | Numerical Accuracy | Runs the same trip with `dt = 0.05` and `dt = 0.5`. | Produces identical `pickup_time` and `arrival_time` (zero numerical drift). |
| `test_step_last_passed_floor_up_and_down` | State Reporting | Observes `last_passed_floor` during upward (`0 -> 4`) and downward (`4 -> 0`) legs. | Always `int`, non-decreasing going UP, non-increasing going DOWN. |
| `test_step_capacity_full_rejects_and_dropoff_frees_space` | Capacity / Re-request | Tests `max_persons == 1`: second waiting passenger rejected into `pop_rejected_calls()`; exiting passenger frees space for waiting passenger at same stop. | `R2` rejected cleanly; `R1 DROPOFF` precedes `R3 PICKUP` at floor 5. |
| `test_step_deterministic_rng_boarding_times` | Determinism | Runs two elevators with `std > 0` and identical `random.Random(42)`. | Produces identical `pickup_time` and `arrival_time`. |
| `test_step_invalid_arguments_raise` | Validation | Calls `step()` with `dt <= 0` or `current_time < 0`. | Raises `ValueError`. |

---

### 4.3 `Building` — `tests/test_building.py` (Implemented — 12 tests)

Covers `simulator/building.py` against Contract `SimulationConfig`, `Building`, `BuildingMetadata`, and Section 13 Rules 1, 2, 6, 7, 8.

| Test Case | Category | Description | Expected Behavior |
| :--- | :--- | :--- | :--- |
| `test_from_json_valid_building_config` | Integration / Init | Loads `data/building_config.json` via `Building.from_json()`. | Populates `seed`, `name`, `address`, `floors`, `metadata`, and both elevators (`E1`, `E2`). |
| `test_init_minimal_valid_without_optional_fields` | Happy Path | Initializes a building without optional `address` or `metadata` and using array `Floors`. | Succeeds with `address=None` and `metadata={}`. |
| `test_init_root_validation_errors` | Contract Validation | Tests extra root key (`additionalProperties: false`), missing `seed`, and non-int `seed`. | Raises `ValueError`. |
| `test_init_building_validation_errors` | Contract Validation | Tests extra building key, empty `name`, empty `elevators`, and non-string `address`. | Raises `ValueError`. |
| `test_init_duplicate_elevator_ids_raises` | Contract Validation | Tests two elevators sharing `"E1"` (Rule 1). | Raises `ValueError`. |
| `test_init_elevator_floors_not_subset_raises` | Contract Validation | Tests an elevator serving floor `11` outside building max `10` (Rule 2). | Raises `ValueError`. |
| `test_init_metadata_validation_errors` | Contract Validation | Tests extra metadata key, invalid `building_type`, `lobby_floor` outside building floors (Rule 7), negative `occupants`, and non-string `timezone`. | Raises `ValueError` for every violation. |
| `test_get_elevator_found_and_missing` | Lookup | Looks up `"E1"`, `"E2"`, and nonexistent `"E99"`. | Returns matching `Elevator` or raises `KeyError`. |
| `test_get_capable_elevators_filters_by_floors` | Serviceability | Queries capable elevators for `(0, 8)`, `(0, 3)`, `(-1, 5)`, and `(0, 99)`. | Returns exact subset of elevators serving both `src` and `dst`. |
| `test_get_all_snapshots_matches_contract_schema` | Serialization | Calls `get_all_snapshots()` with and without sensors and round-trips through JSON. | Returns valid `ElevatorState` list matching schema without `load_kg`. |
| `test_from_json_missing_file_raises` | Error Handling | Calls `Building.from_json()` on a nonexistent path. | Raises `FileNotFoundError`. |
| `test_repr_contains_summary` | Utility | Checks `repr(building)` formatting. | Includes building name, floor bounds, elevator count, and seed. |

---

### 4.4 `ElevatorAllocator` — `tests/test_allocator.py` (Implemented — 10 tests)

Covers `simulator/allocator.py` (`"LOCAL"` marginal-cost heuristic + `"ESP32"` deferred stub).

| Test Case | Category | Description | Expected Behavior |
| :--- | :--- | :--- | :--- |
| `test_init_valid_modes_and_invalid_mode_raises` | Validation | Tests `"LOCAL"`, `"ESP32"` initialization, `repr()`, and invalid mode `"CLOUD"`. | Accepts valid modes; raises `ValueError` for invalid mode. |
| `test_allocate_esp32_raises_not_implemented` | Stub / HIL | Calls `allocate()` in `"ESP32"` mode (deferred to final phase). | Raises `NotImplementedError`. |
| `test_allocate_respects_serviceability_rule8` | Contract Validation | Competes distant full-range `E1` vs nearby express `E2` on `(0->5)` and `(0->15)`. | Routes `(0->5)` to `E1` (only eligible car) and `(0->15)` to `E2`. |
| `test_allocate_unserviceable_call_raises` | Contract Validation | Attempts to allocate a call (`0->99`) served by no elevator (Rules 6 & 8). | Raises `ValueError`. |
| `test_allocate_prefers_closer_idle_elevator` | Optimization | Competes two idle cars at floors `0` and `10` for calls starting at `9` and `1`. | Assigns each call to the nearer idle elevator. |
| `test_allocate_prefers_idle_over_heavily_loaded_car` | Optimization | Competes a car with 3 queued trips against an idle car. | Selects the idle car to minimize new passenger system time. |
| `test_compute_marginal_cost_inserts_on_the_way_and_is_pure` | Optimization / Purity | Evaluates inserting `(3->7)` into `[0, 10]` via `compute_marginal_cost()`. | Returns optimal queue `[0, 3, 7, 10]` without mutating elevator or call. |
| `test_allocate_avoids_full_elevator_using_capacity_penalty` | Capacity | Competes a full car (`1/1`) at floor `0` against a farther idle car at floor `8`. | Assigns to the car with free capacity (`E2`) instead of overflowing `E1`. |
| `test_allocate_deterministic_tie_breaking` | Determinism | Dispatches two identical calls when identical cars `E2`, `E1` start at floor `0`. | Picks `E1` first (lexicographic tie-break), then `E2` (load balance). |
| `test_allocate_updates_call_and_valid_response_dict` | Integration / Contract | Verifies post-allocation side effects on `Call` and `Elevator`. | Sets `assigned_elevator`, appends to `active_calls`, updates `stop_queue`, and emits valid `Response`. |

---

### 4.5 Planned Modules

| Module | Planned Test File | Status | Focus Areas |
| :--- | :--- | :--- | :--- |
| `RequestGenerator` | `tests/test_request_generator.py` | Planned | Serviceable `(src, dst)` generation (Rule 6), `src != dst`, sorting by `(time_s, request_id)`, seed reproducibility, exact `requests.csv` header & round-trip. |
| `SimulationEngine` | `tests/test_simulation_engine.py` | Planned | Deterministic simulation with `seed`, `ASSIGN`/`PICKUP`/`DROPOFF` timestamps (doors open), full-car re-request, exact `output.csv` format (3 rows/request), metrics (`PICKUP-ASSIGN`, `DROPOFF-PICKUP`, `DROPOFF-ASSIGN`). |
| End-to-End & HIL | `tests/test_integration.py` | Planned | Full simulation on `data/building_config.json`, JSON Schema compliance across all emitted messages and CSV outputs. |

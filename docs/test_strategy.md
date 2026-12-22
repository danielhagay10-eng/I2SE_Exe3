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
| **Integration Tests** | Multi-class workflows (`Building` + `Allocator` + `SimulationEngine`) | `tests/test_simulation_engine.py`, `tests/test_main.py` | Verify full end-to-end simulation runs on `data/building_config.json`, valid `output.csv` (3 rows/request), and accurate aggregate metrics. |
| **Protocol / HIL Tests** | JSON payloads & ESP32 allocator interface (mocked transport & HTTP loopback) | `tests/test_esp32_protocol.py` | Verify strict `SimulationConfig` / `Request` / `Response` / `ElevatorState` schemas (`additionalProperties: false`), Rule 8, retries, timeouts, fallback, and HTTP HIL emulator end-to-end runs. |

---

## 3. Conventions & Execution

* **Framework:** Python standard library `unittest` (fully compatible with `pytest` as well).
* **Structure:** One test file per module under `tests/` mirroring `simulator/` (e.g., `simulator/call.py` -> `tests/test_call.py`).
* **Naming:** `test_<method_or_behavior>_<scenario>` with a one-line docstring describing the exact assertion.
* **Living Documentation Rule:** Whenever a new test file or test case is added or updated, update the **Test Inventory** section below in the same step.

### Running Tests
Use the built-in runner [run_tests.py](../run_tests.py) to run everything in one command or target any module / test case individually:

```bash
# Run ALL tests in one command
python run_tests.py

# Run a single module's tests
python run_tests.py call
python run_tests.py elevator
python run_tests.py building
python run_tests.py allocator
python run_tests.py request_generator
python run_tests.py simulation_engine
python run_tests.py main
python run_tests.py gui
python run_tests.py esp32_protocol

# Run multiple modules at once
python run_tests.py call elevator

# Run only tests matching a keyword (or a single dotted test ID)
python run_tests.py -k capacity
python run_tests.py test_call.TestCall.test_direction_up

# List all available modules or all tests inside a module
python run_tests.py --list
python run_tests.py --list call

# Interactive numbered menu
python run_tests.py --menu
```

Standard `unittest` / `pytest` commands also work directly:
```bash
python -m unittest discover -s tests -v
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

### 4.3 `Building` — `tests/test_building.py` (Implemented — 14 tests)

Covers `simulator/building.py` against Contract `SimulationConfig`, `Building`, `BuildingMetadata`, Section 13 Rules 1, 2, 6, 7, 8, and dynamic `create_custom_config()`.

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
| `test_create_custom_config_any_floors_and_elevators` | Dynamic Builder | Generates 100-floor/5-elevator configs (with and without smart zoning) and a basement tower. | Strictly passes `Building(cfg)` validation with full serviceability. |
| `test_create_custom_config_invalid_arguments_raise` | Validation | Passes `num_floors < 2`, `num_elevators < 1`, or `max_persons < 1`. | Raises `ValueError`. |

---

### 4.4 `ElevatorAllocator` — `tests/test_allocator.py` (Implemented — 14 tests)

Covers `simulator/allocator.py` (`"LOCAL"` LOOK/SCAN + pairwise marginal-cost heuristic, motion consistency, zone specialization + `"ESP32"` endpoint validation) and `data/skyscraper_100.json`.

| Test Case | Category | Description | Expected Behavior |
| :--- | :--- | :--- | :--- |
| `test_init_valid_modes_and_invalid_mode_raises` | Validation | Tests `"LOCAL"`, `"ESP32"` initialization, `repr()`, and invalid mode `"CLOUD"`. | Accepts valid modes; raises `ValueError` for invalid mode. |
| `test_esp32_mode_requires_endpoint` | Validation / HIL | Constructs `ElevatorAllocator(mode="ESP32")` with `None` or blank endpoint. | Raises `ValueError` requiring a valid `esp32_endpoint`. |
| `test_allocate_respects_serviceability_rule8` | Contract Validation | Competes distant full-range `E1` vs nearby express `E2` on `(0->5)` and `(0->15)`. | Routes `(0->5)` to `E1` (only eligible car) and `(0->15)` to `E2`. |
| `test_allocate_unserviceable_call_raises` | Contract Validation | Attempts to allocate a call (`0->99`) served by no elevator (Rules 6 & 8). | Raises `ValueError`. |
| `test_allocate_prefers_closer_idle_elevator` | Optimization | Competes two idle cars at floors `0` and `10` for calls starting at `9` and `1`. | Assigns each call to the nearer idle elevator. |
| `test_allocate_prefers_idle_over_heavily_loaded_car` | Optimization | Competes a car with 3 queued trips against an idle car. | Selects the idle car to minimize new passenger system time. |
| `test_compute_marginal_cost_inserts_on_the_way_and_is_pure` | Optimization / Purity | Evaluates inserting `(3->7)` into `[0, 10]` via `compute_marginal_cost()`. | Returns optimal queue `[0, 3, 7, 10]` without mutating elevator or call. |
| `test_allocate_avoids_full_elevator_using_capacity_penalty` | Capacity | Competes a full car (`1/1`) at floor `0` against a farther idle car at floor `8`. | Assigns to the car with free capacity (`E2`) instead of overflowing `E1`. |
| `test_allocate_deterministic_tie_breaking` | Determinism | Dispatches two identical calls when identical cars `E2`, `E1` start at floor `0`. | Picks `E1` first (lexicographic tie-break), then `E2` (load balance). |
| `test_allocate_updates_call_and_valid_response_dict` | Integration / Contract | Verifies post-allocation side effects on `Call` and `Elevator`. | Sets `assigned_elevator`, appends to `active_calls`, updates `stop_queue`, and emits valid `Response`. |
| `test_look_resequencing_eliminates_zigzags` | Optimization / LOOK | Evaluates overlapping UP calls `(10->40)`, `(30->60)`, `(20->50)`. | Produces zigzag-free monotonic sweep `[10, 20, 30, 40, 50, 60]`. |
| `test_motion_consistency_avoids_midflight_reversal` | Motion Consistency | Tests adding `(2->0)` while elevator moves UP past floor `5` toward `12`. | Finishes `12` first (`[12, 2, 0]`) instead of abruptly reversing mid-flight. |
| `test_zone_specialization_protects_connector_elevator` | Zoning | Competes equal-speed 100-floor connector vs 51-floor express car on `(0->80)`. | Assigns to `E_express` to keep connector free for cross-zone trips. |
| `test_skyscraper_100_end_to_end_all_calls_served` | Scale / Integration | Runs 40 `UP_PEAK` calls on `data/skyscraper_100.json` (100 floors, 5 elevators). | All 40 calls complete cleanly with every assignment satisfying Rule 8. |

---

### 4.5 `RequestGenerator` — `tests/test_request_generator.py` (Implemented — 10 tests)

Covers `simulator/request_generator.py` against Contract Section 11 (`requests.csv`) and Section 13 Rule 6.

| Test Case | Category | Description | Expected Behavior |
| :--- | :--- | :--- | :--- |
| `test_init_default_and_custom_seed_and_validation` | Validation / Init | Tests default `building.seed`, custom seed override, and invalid `building`/`seed` types. | Stores resolved integer seed; raises `ValueError` on invalid arguments. |
| `test_generate_uniform_valid_and_sorted` | Happy Path / Contract | Generates 50 `UNIFORM` calls on `data/building_config.json`. | Unique IDs, valid timestamps, `src != dst`, serviceable pairs (Rule 6), sorted by `(time_s, request_id)`. |
| `test_generate_disjoint_zones_only_serviceable_pairs` | Contract Validation | Generates 80 calls on a building with two disjoint elevator banks (`[0,1,2]` and `[10,11,12]`). | Never generates a call crossing between disjoint banks (Rule 6). |
| `test_generate_zero_calls_and_zero_duration` | Edge Case / Tie-break | Tests `num_calls=0` and `duration=0.0` (12 simultaneous calls). | Returns `[]` for 0 calls; breaks `time_s == 0.0` ties by `request_id` ascending. |
| `test_generate_up_peak_and_down_peak_profiles` | Traffic Profiles | Generates 100 `UP_PEAK` and 100 `DOWN_PEAK` calls using `lobby_floor`. | Strong majority leave lobby upward (`UP_PEAK`) or return to lobby from above (`DOWN_PEAK`). |
| `test_generate_deterministic_by_seed` | Determinism | Compares two generators with seed `42` against seed `43`. | Identical seed produces identical request stream; different seed differs. |
| `test_generate_invalid_arguments_and_single_floor_building` | Validation | Tests negative `num_calls`/`duration`, unknown profile, and 1-floor building. | Raises `ValueError` for every invalid case. |
| `test_save_and_load_calls_csv_roundtrip_and_format` | Serialization / CSV | Writes unsorted calls to `requests.csv` and reloads via `load_calls_csv()`. | Exact header `request_id,time_s,src,dst`, sorted rows, exact decimal formatting, lossless round-trip. |
| `test_save_calls_csv_duplicate_id_raises` | Validation | Attempts to save calls with duplicate `request_id`. | Raises `ValueError`. |
| `test_load_calls_csv_validation_errors` | Contract Validation | Tests wrong header, wrong columns, invalid numbers, duplicate IDs, and unserviceable `(src, dst)`. | Raises `ValueError` for all malformed/unserviceable files; supports `validate_building=False`. |

---

### 4.6 `SimulationEngine` & End-to-End Integration — `tests/test_simulation_engine.py` (Implemented — 9 tests)

Covers `simulator/simulation_engine.py` and full end-to-end integration against Contract Section 9 (full-car re-requests) and Section 12 (`output.csv` & metrics).

| Test Case | Category | Description | Expected Behavior |
| :--- | :--- | :--- | :--- |
| `test_init_validation_and_sorting` | Validation / Init | Sorts input calls by `(time_s, request_id)` and rejects invalid types, `dt <= 0`, or duplicate `request_id`. | Stores sorted calls; raises `ValueError` on invalid inputs. |
| `test_run_empty_calls` | Edge Case | Runs engine with an empty request list. | Completes immediately with `0` metrics and empty `output_records`. |
| `test_run_single_call_exact_events_and_metrics` | Physics / Metrics | Runs 1 call (`3.0s: 0 -> 10`) with deterministic kinematics and checks all 3 events + metrics. | `ASSIGN=3.0`, `PICKUP=5.0`, `DROPOFF=17.0`; `wait=2.0`, `ride=12.0`, `total=14.0`. |
| `test_run_end_to_end_ariel_tower_full_contract_check` | Integration | Runs 30 `UP_PEAK` calls on `data/building_config.json` (`E1` + express `E2`). | All 30 calls complete, all elevators end `IDLE` with `persons == 0`, every row matches `OutputCsvRow` and Rule 8. |
| `test_run_deterministic_reproducibility` | Determinism | Runs two independent end-to-end simulations with the same `building_config.json` (`seed=42`). | Produces identical `metrics` and `output_records`. |
| `test_export_output_csv_contract_format` | Serialization / CSV | Exports `output.csv` and verifies exact header, 3 rows/request, chronological timestamps, and metrics consistency. | Exact header `request_id,time_s,src,dst,elevator_id,event,floor`; CSV `DROPOFF - ASSIGN` matches `get_metrics()`. |
| `test_run_on_tick_callback_invoked` | GUI Hook | Registers an `on_tick(current_time, building)` callback during a simulation run. | Invoked monotonically from `t=0.0` through completion with the active `Building`. |
| `test_run_full_car_reissues_request_with_new_id` | Capacity / Section 9 | Runs 2 simultaneous calls on a `max_persons=1` elevator. | Rejects overflow passenger and re-issues `R2_retry1` until both passengers complete (`reissued_requests == 1`). |
| `test_run_max_time_s_guard_raises` | Safety / Validation | Tests `max_time_s < 0` and too-small `max_time_s=1.0`. | Raises `ValueError` for negative bound and `RuntimeError` when exceeded. |

---

### 4.7 `main.py` CLI Entry Point — `tests/test_main.py` (Implemented — 6 tests)

Covers `main.py` end-to-end CLI workflows (`--config`, `--floors`, `--elevators`, `--requests`, `--generate-only`, `--output`, and error handling).

| Test Case | Category | Description | Expected Behavior |
| :--- | :--- | :--- | :--- |
| `test_main_end_to_end_generate_and_simulate` | Integration / CLI | Runs full CLI generation + simulation + export (`10` `UP_PEAK` calls). | Returns exit code `0`, writes valid `requests.csv` (10 rows) and `output.csv` (30 rows), prints report. |
| `test_main_generate_only_creates_requests_without_output` | CLI Mode | Runs `--generate-only` with `8` calls. | Returns `0`, writes `requests.csv`, does not create `output.csv`. |
| `test_main_with_existing_requests_csv` | Interoperability | Runs `--requests` on a pre-existing contract `requests.csv`. | Returns `0`, simulates exact loaded requests, writes 6 `output.csv` rows. |
| `test_main_invalid_flags_and_missing_config_return_nonzero` | Error Handling | Tests missing config path, `--generate-only` + `--requests` conflict, and `--mode ESP32` without `--esp32-endpoint`. | Returns exit code `1` cleanly without unhandled exceptions. |
| `test_main_custom_floors_and_elevators_cli` | Dynamic CLI | Runs `--floors 30 --elevators 4 --num-calls 12` without a JSON file. | Returns `0`, builds 30-floor/4-elevator tower, writes valid `output.csv`. |
| `test_main_floors_and_config_conflict_returns_error` | CLI Validation | Combines `--config` with `--floors`. | Returns exit code `1` cleanly. |

---

### 4.8 `PlaybackController` & GUI Integration — `tests/test_gui.py` (Implemented — 10 tests)

Covers `simulator/gui.py` (`PlaybackController` exact time-ratio speed scaling, stepping, reset, waiting queues, boarding/exiting transfer animations, Hebrew status formatting) and `--gui` CLI flags in `main.py`.

| Test Case | Category | Description | Expected Behavior |
| :--- | :--- | :--- | :--- |
| `test_speed_multiplier_validation` | Validation | Tests valid multipliers in `[0.25, 50.0]` and invalid values (`0`, negative, `>50`, `bool`, `NaN`). | Stores valid floats; raises `ValueError` for invalid multipliers. |
| `test_advance_real_time_preserves_exact_wall_to_sim_ratio` | Time Ratio | Runs 1.0 real second at `0.5x`, `1.0x`, `5.0x`, and while paused. | Advances virtual time by exact `0.5s`, `1.0s`, `5.0s`, and `0.0s` when paused. |
| `test_different_playback_speeds_produce_identical_simulation_results` | Invariance / Determinism | Compares headless `run()`, constant `1x`, and dynamic `0.5x -> 10x -> 50x` on `Ariel Tower`. | All three produce bit-for-bit identical `output_records` and `total_system_time_s`. |
| `test_step_single_and_reset_reproducible` | Controls | Tests `step_single()` (auto-pauses and steps 1 `dt`) and `reset()` back to `t=0.0`. | Clean state transitions and full reset of clock and event logs. |
| `test_waiting_calls_by_floor_updates_during_playback` | Live Telemetry | Inspects `get_waiting_calls_by_floor()` after `ASSIGN` and after `PICKUP`. | Shows waiting call on `src` before boarding and clears it once picked up. |
| `test_advance_real_time_negative_raises` | Validation | Passes negative `real_dt_s` to `advance_real_time()`. | Raises `ValueError`. |
| `test_main_gui_conflict_with_generate_only_returns_error` | CLI Validation | Runs `main(["--gui", "--generate-only"])`. | Returns exit code `1` cleanly. |
| `test_passenger_transfers_spawn_on_pickup_and_dropoff_and_prune` | Animation / State | Verifies `IN`/`OUT` `PassengerTransfer` entries spawn on `PICKUP`/`DROPOFF`, normalize progress in `[0,1]`, and prune after duration. | Both `"IN"` and `"OUT"` transfers observed; progress bounded cleanly. |
| `test_describe_event_hebrew_for_all_event_types` | Localization / UI | Calls `describe_event_hebrew()` for `ASSIGN`, `PICKUP`, and `DROPOFF`. | Produces clear Hebrew explanation strings containing elevator/event details. |
| `test_advance_real_time_wall_time_budget_prevents_freeze` | UI Responsiveness | Runs `advance_real_time()` with `max_wall_time_s=0.0001` at `25x` and compares with unthrottled run. | Yields across frames smoothly while producing bit-for-bit identical `output_records`. |

---

### 4.9 ESP32 Protocol & HIL — `tests/test_esp32_protocol.py` (Implemented — 12 tests)

Covers `simulator/allocator.py` (`"ESP32"` mode), `Building.to_config_dict()`, `esp32/esp32_mock_server.py` (`EmbeddedAllocatorCore` + HTTP server), and `main.py --mode ESP32` end-to-end integration.

| Test Case | Category | Description | Expected Behavior |
| :--- | :--- | :--- | :--- |
| `test_esp32_init_validation_and_url_normalization` | Validation | Normalizes bare host/trailing slash and tests missing endpoint, non-positive timeout, and negative retries. | Normalizes `" 192.168.1.50/ "` -> `"http://192.168.1.50"`; raises `ValueError` on invalid settings. |
| `test_building_to_config_dict_roundtrip_and_isolation` | Serialization | Exports `SimulationConfig` via `to_config_dict()`, mutates the copy, and reconstructs a `Building`. | Deep-copy isolation preserved; rebuilt `Building` matches original config. |
| `test_build_allocate_payload_strict_contract_schemas` | Contract Schema | Builds `POST /allocate` payload and round-trips through JSON. | Contains strict `Request` and `ElevatorState` dicts (`additionalProperties: false`, no `load_kg`). |
| `test_validate_esp32_response_contract_and_rule8` | Contract Validation | Validates valid `Response`, extra/missing keys, mismatched `request_id`, unknown ID, and Rule 8 violation (`E2` on floor 5). | Accepts only valid serviceable `Response`; raises `ValueError` on every violation. |
| `test_http_json_request_handles_success_errors_and_bad_json` | HTTP Transport | Mocks `urllib.request.urlopen` for POST JSON success, HTTP 500 `HTTPError`, malformed JSON, and non-dict JSON. | Sends proper `Content-Type` UTF-8 JSON and maps all HTTP/JSON failures to `RuntimeError`. |
| `test_allocate_esp32_mock_transport_syncs_config_once` | Protocol Flow | Allocates two calls against a mocked transport recording every URL. | Calls `POST /config` once per building followed by one `POST /allocate` per request. |
| `test_allocate_esp32_retries_transient_timeout_and_succeeds` | Resilience | Fails first `POST /allocate` with `TimeoutError`, succeeds on retry (`esp32_retries=1`). | Retries transparently and returns the ESP32's assigned `elevator_id`. |
| `test_allocate_esp32_timeout_raises_without_fallback` | Error Handling | Exhausts retries with `fallback_to_local=False`. | Raises `RuntimeError`. |
| `test_allocate_esp32_fallback_to_local_on_disconnect` | Resilience / Fallback | Disconnects ESP32 with `fallback_to_local=True`. | Falls back seamlessly to `_allocate_local()` and increments `esp32_fallback_count`. |
| `test_esp32_emulator_core_end_to_end_simulation` | HIL Integration | Runs 20 `UP_PEAK` calls on `data/building_config.json` against `EmbeddedAllocatorCore` over JSON wire. | All 20 calls complete (60 rows), 1 config sync, 20 allocations, 100% Rule 8 compliance. |
| `test_main_cli_esp32_mode_end_to_end` | CLI / HIL | Runs `main.py --mode ESP32` end-to-end against `EmbeddedAllocatorCore` and exports `output.csv`. | Exit code `0`, valid 24-row `output.csv`, exact `EmbeddedAllocatorCore` request count. |
| `test_esp32_http_loopback_live_socket` | Live TCP Smoke | Spins up `create_esp32_mock_server("127.0.0.1", 0)` and performs real HTTP `GET /health` + `POST /config` + `POST /allocate` (skips cleanly if sandbox restricts TCP loopback). | Verifies real socket round-trip end-to-end when sockets are permitted. |

---

### 4.10 Per-Elevator Excel (`.xlsx`) Report — `tests/test_excel_report.py` (Implemented — 3 tests)

Covers `simulator/excel_report.py` (`build_elevator_activity_rows`, pure-Python OpenXML `export_excel_report`), `SimulationEngine.export_excel_report()`, and `--export-excel` in `main.py`.

| Test Case | Category | Description | Expected Behavior |
| :--- | :--- | :--- | :--- |
| `test_build_elevator_activity_rows_tracks_inside_and_waiting_counts` | Telemetry / Accounting | Runs 2 simultaneous calls and checks onboard passenger counts, floor waiting counts, Hebrew descriptions, and peak occupancy. | Exact `persons_inside` and `waiting_on_floor` at every `ASSIGN`/`PICKUP`/`DROPOFF` and accurate summary row. |
| `test_export_excel_report_produces_valid_multisheet_xlsx` | OpenXML `.xlsx` | Exports a 12-call `Ariel Tower` run to `.xlsx` and parses internal ZIP + XML structure. | Valid `.xlsx` with 4 RTL worksheets (`סיכום מעליות`, `יומן מלא`, `מעלית E1`, `מעלית E2`). |
| `test_main_cli_export_excel_flag` | CLI Integration | Runs `main.py --export-excel report.xlsx`. | Exit code `0`, writes valid `.xlsx` ZIP workbook. |



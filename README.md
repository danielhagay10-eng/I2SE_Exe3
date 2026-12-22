# Smart Elevator Allocation System — Ex3 (End-to-End Design)

**Ariel University — Introduction to Software Engineering (OOP / OOD)**

An end-to-end **Destination Dispatch** smart elevator system featuring a physics-accurate discrete-time simulator, an online marginal-cost + LOOK/SCAN allocation algorithm, an interactive Tkinter visualization GUI, an automated request generator, an **ESP32 Hardware-in-the-Loop (HIL)** WiFi HTTP+JSON allocator (Arduino C++, MicroPython, and local PC HIL emulator), and a 116-test verification suite — all strictly conforming to the shared class contract ([`data/elevator-contract.schema.json`](data/elevator-contract.schema.json)).

> **Personal Note:** This assignment was developed and completed while serving on active military reserve duty (*מילואים*). Although I invested genuine effort to deliver a complete, well-structured, and thoroughly tested end-to-end solution covering every requirement, the limited time and lack of continuous access to lab hardware during reserve service meant that this submission does not reflect the absolute highest level of polish and experimentation I am capable of under normal circumstances. Thank you for your understanding.

---

## Assignment Checklist (Ex3 ToDo 1–12)

| # | Requirement | Implementation / Artifact |
| :-: | :--- | :--- |
| **1** | Construct repository | Clean modular repo (`simulator/`, `esp32/`, `data/`, `docs/`, `tests/`, `output/`, `main.py`, `run_tests.py`) |
| **2** | Define the optimization problem | [`docs/design.md`](docs/design.md) — Section 1 (online Destination Dispatch minimizing total system time $W_j + R_j$) |
| **3** | High-Level Design (PC Simulator + ESP32) | [`docs/design.md`](docs/design.md) — Section 2 & Section 4 |
| **4** | Low-Level Design (classes, attributes, public API) | [`docs/low_level_design.md`](docs/low_level_design.md) (`Call`, `Elevator`, `Building`, `ElevatorAllocator`, `RequestGenerator`, `SimulationEngine`, `PlaybackController`/`GUI`) |
| **5** | Design the allocation method | [`docs/design.md`](docs/design.md) — Section 3 & [`simulator/allocator.py`](simulator/allocator.py) |
| **6** | Shared JSON simulation parameters | [`data/elevator-contract.schema.json`](data/elevator-contract.schema.json), [`data/building_config.json`](data/building_config.json), [`data/skyscraper_100.json`](data/skyscraper_100.json) |
| **7** | Time-based request list & auto-generator | [`simulator/request_generator.py`](simulator/request_generator.py) (`UNIFORM`, `UP_PEAK`, `DOWN_PEAK`, `requests.csv`) |
| **8** | Full building simulation + output allocation GUI | [`simulator/simulation_engine.py`](simulator/simulation_engine.py), [`simulator/elevator.py`](simulator/elevator.py), [`simulator/gui.py`](simulator/gui.py), [`main.py`](main.py) |
| **9** | Testing strategy | [`docs/test_strategy.md`](docs/test_strategy.md), [`run_tests.py`](run_tests.py), and 10 test modules in [`tests/`](tests/) (116 tests) |
| **10** | Contract-compliant simulator output (`output.csv`) | `request_id,time_s,src,dst,elevator_id,event,floor` (`ASSIGN`, `PICKUP`, `DROPOFF`) in [`output/output.csv`](output/output.csv) |
| **11** | ESP32 microcontroller allocator over WiFi | [`esp32/elevator_allocator_esp32/elevator_allocator_esp32.ino`](esp32/elevator_allocator_esp32/elevator_allocator_esp32.ino), [`esp32/micropython/main.py`](esp32/micropython/main.py), [`esp32/esp32_mock_server.py`](esp32/esp32_mock_server.py), and `ElevatorAllocator(mode="ESP32")` |
| **12** | Conclusion & description of results | [Experimental Results & Conclusion](#experimental-results--conclusion) below |

---

## Repository Structure

```text
├── main.py                                    # CLI & GUI entry point
├── run_tests.py                               # One-command test runner (--list, --menu, -k)
├── data/
│   ├── elevator-contract.schema.json          # Shared class JSON Schema contract
│   ├── building_config.json                   # Ariel Tower (23 floors: -2..20, 2 elevators: E1 local + E2 express)
│   └── skyscraper_100.json                    # Skyscraper 100 (100 floors: 0..99, 5 zoned elevators)
├── docs/
│   ├── design.md                              # Problem definition, HLD, allocation algorithm, ESP32 wire protocol
│   ├── low_level_design.md                    # Class abstraction & public API reference
│   └── test_strategy.md                       # Testing strategy & living test inventory (112 tests)
├── simulator/
│   ├── call.py                                # Call lifecycle (ASSIGN -> PICKUP -> DROPOFF) & Request/Response JSON
│   ├── elevator.py                            # Constant-acceleration kinematics, doors, normal boarding, capacity
│   ├── building.py                            # SimulationConfig loader, Rule 1-7 validator, dynamic tower builder
│   ├── allocator.py                           # LOCAL (LOOK + marginal-cost) & ESP32 (WiFi HTTP+JSON) allocator
│   ├── request_generator.py                   # Deterministic UNIFORM / UP_PEAK / DOWN_PEAK generator + CSV I/O
│   ├── simulation_engine.py                   # Discrete-time clock, full-car re-requests, output.csv & metrics
│   ├── excel_report.py                        # Multi-sheet RTL Hebrew Excel (.xlsx) per-elevator activity exporter
│   └── gui.py                                 # Fit-to-screen Tkinter visualizer, layered renderer, & report viewer
├── esp32/
│   ├── elevator_allocator_esp32/
│   │   └── elevator_allocator_esp32.ino       # Arduino C++ firmware for ESP32 (WiFi + WebServer + ArduinoJson)
│   ├── micropython/main.py                    # MicroPython firmware for ESP32 (zero external dependencies)
│   ├── esp32_mock_server.py                   # Local PC HIL emulator mirroring the exact ESP32 HTTP+JSON API
│   └── README.md                              # ESP32 flashing, WiFi configuration, and HIL usage guide
├── output/
│   ├── requests.csv                           # Sample generated contract requests (Ariel Tower, UP_PEAK, seed=42)
│   └── output.csv                             # Corresponding simulation output (150 rows = 50 calls × 3 events)
└── tests/                                     # 112 unit, integration, GUI, CLI, and ESP32 HIL protocol tests
```

---

## Quick Start

Requires **Python 3.10+** (standard library only — no third-party `pip` packages required for the simulator, GUI, or test suite).

### 1. Run Headless Simulation (Default: Ariel Tower)
```bash
python main.py --config data/building_config.json --num-calls 50 --duration 300 --profile UP_PEAK --export-excel output/elevators_report.xlsx
```

### 2. Launch Interactive Tkinter GUI
```bash
# Opens setup dialog (choose floors, elevators, calls, traffic profile, speed)
python main.py --gui

# Or launch directly on a custom 100-floor / 5-elevator tower at 10x playback speed
python main.py --floors 100 --elevators 5 --num-calls 100 --profile UP_PEAK --gui --speed 10
```

### 3. Run Against an Existing `requests.csv` or Generate Requests Only
```bash
python main.py --generate-only --num-calls 100 --duration 600 --profile UP_PEAK --save-requests output/requests.csv
python main.py --config data/building_config.json --requests output/requests.csv --output output/output.csv
```

### 4. Run in ESP32 Hardware-in-the-Loop (HIL) Mode
```bash
# With a physical ESP32 running esp32/elevator_allocator_esp32/elevator_allocator_esp32.ino (or micropython/main.py):
python main.py --mode ESP32 --esp32-endpoint http://<ESP32_IP> --num-calls 30

# Or locally without hardware using the built-in ESP32 HIL emulator:
# Terminal 1:
python esp32/esp32_mock_server.py --port 8080 --verbose
# Terminal 2:
python main.py --mode ESP32 --esp32-endpoint http://127.0.0.1:8080 --num-calls 30
```
Optional resilience flags: `--esp32-timeout <seconds>` and `--esp32-fallback` (transparently falls back to the local allocator if WiFi disconnects). See [`esp32/README.md`](esp32/README.md) for flashing instructions.

### 5. Run the Test Suite
```bash
python run_tests.py                  # Run all 116 tests across 10 modules
python run_tests.py --list           # List all modules and test counts
python run_tests.py esp32_protocol   # Run only ESP32 HIL protocol tests
```

---

## Experimental Results & Conclusion

### 1. Allocator Benchmark Comparison

To evaluate our Destination Dispatch design, we compared three allocation strategies on identical deterministic request streams (`seed = 42`, `dt = 0.1 s`) across both **`Ariel Tower`** (23 floors `-2..20`, 2 elevators: full-range `E1` + express `E2`) and **`Skyscraper 100`** (100 floors `0..99`, 5 zoned elevators: 2 low-rise local, 2 high-rise express, 1 universal connector):

1. **Baseline Nearest-FCFS:** Picks the closest eligible elevator by floor distance and appends `(src, dst)` to its queue (no LOOK re-sequencing, no marginal-cost or capacity awareness).
2. **Local DD (`LOCAL`):** Full PC Destination Dispatch heuristic (exact real-time schedule simulation, LOOK/SCAN monotonic re-sequencing + bounded pairwise insertion, motion consistency, capacity overflow penalty, and zone specialization).
3. **ESP32 HIL Core (`ESP32`):** Lightweight embedded allocator transmitted over the contract JSON wire protocol (`POST /config` + `POST /allocate`), designed for microcontroller RAM/CPU budgets.

#### Ariel Tower (23 floors, 2 elevators, 50 calls / 300 s, `seed=42`)

| Traffic Profile | Baseline Nearest-FCFS<br>Avg Wait / Avg System (Re-issues) | Local DD (`LOCAL`)<br>Avg Wait / Avg System | Local DD Improvement | ESP32 HIL Core (`ESP32`)<br>Avg Wait / Avg System | ESP32 Improvement |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **`UNIFORM`** | 247.76 s / 426.28 s (0) | **84.23 s / 144.04 s** | **-66.2%** | **84.23 s / 144.04 s** | **-66.2%** |
| **`UP_PEAK`** | 109.95 s / 465.30 s (119) | **38.99 s / 84.22 s** | **-81.9%** | **29.27 s / 73.89 s** | **-84.1%** |
| **`DOWN_PEAK`** | 232.02 s / 298.88 s (0) | **55.30 s / 85.93 s** | **-71.2%** | **64.55 s / 102.20 s** | **-65.8%** |

#### Skyscraper 100 (100 floors, 5 zoned elevators, 100 calls / 300 s, `seed=42`)

| Traffic Profile | Baseline Nearest-FCFS<br>Avg Wait / Avg System | Local DD (`LOCAL`)<br>Avg Wait / Avg System | Local DD Improvement | ESP32 HIL Core (`ESP32`)<br>Avg Wait / Avg System | ESP32 Improvement |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **`UNIFORM`** | 406.92 s / 515.45 s | **95.93 s / 145.43 s** | **-71.8%** | **103.60 s / 153.54 s** | **-70.2%** |
| **`UP_PEAK`** | 109.10 s / 326.02 s | **39.96 s / 80.62 s** | **-75.3%** | **33.76 s / 83.03 s** | **-74.5%** |
| **`DOWN_PEAK`** | 543.70 s / 609.24 s | **45.61 s / 81.92 s** | **-86.6%** | **56.12 s / 94.81 s** | **-84.4%** |

### 2. Sample `output/output.csv` Analysis (`Ariel Tower`, `UP_PEAK`, 50 calls, `seed=42`)

The repository includes a matched pair of contract files ([`output/requests.csv`](output/requests.csv) and [`output/output.csv`](output/output.csv)) generated by `main.py`:

* **Contract Verification:** 150 rows (exact 3 lifecycle events `ASSIGN`, `PICKUP`, `DROPOFF` per request), 0 full-car re-issues, 100% Rule 8 serviceability compliance, and all elevators end `IDLE` with `persons == 0`.
* **Load Distribution:** `E1` (all floors `-2..20`) served **32 requests**; `E2` (express `0, 10..20`) served **18 requests** — offloading upper-zone lobby traffic onto the faster express car.
* **Latency Breakdown:**
  * **Waiting Time (`PICKUP - ASSIGN`):** min `1.99 s` | median `26.83 s` | avg `38.99 s` | max `193.31 s`
  * **Ride Time (`DROPOFF - PICKUP`):** min `7.94 s` | median `38.38 s` | avg `45.23 s` | max `105.12 s`
  * **Total System Time (`DROPOFF - ASSIGN`):** min `11.34 s` | median `77.92 s` | avg `84.22 s` | max `280.66 s`

### 3. Conclusion

1. **Massive Reduction in Total System Time (66%–87%):** Knowing each passenger's destination upfront enables monotonic LOOK/SCAN stop grouping and marginal-cost assignment, eliminating the stop zigzags and lobby crowding that cause naive nearest-car dispatchers to degrade sharply under peak load (including eliminating all **119 full-car overflow re-issues** observed on `Ariel Tower UP_PEAK`).
2. **Zone Specialization Matters at Scale:** Penalizing unnecessary assignments to universal all-floor connectors keeps them available for cross-zone trips while express cars absorb high-rise traffic — achieving an **86.6%** reduction in average system time on the 100-floor `DOWN_PEAK` scenario.
3. **Microcontroller-Ready Architecture:** The compact embedded allocator designed for the ESP32 achieves performance within a few seconds of the full desktop heuristic (and even slightly outperforms it on `Ariel Tower UP_PEAK` due to lighter queue weighting) while keeping memory usage bounded and adhering strictly to the shared JSON contract (`SimulationConfig`, `ElevatorState`, `Request`, `Response`).
4. **Determinism & Testability:** Decoupling kinematics, time-ratio-preserving GUI playback, and HIL transport behind strict JSON schemas ensures bit-for-bit reproducibility across runs and playback speeds, backed by 116 automated tests.

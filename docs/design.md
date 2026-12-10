# Smart Elevator Allocation System — Problem Definition & High-Level Design

All data structures, configuration files, CSV formats, and inter-component messages conform strictly to the shared class contract in `data/elevator-contract.schema.json`.

## 1. Optimization Problem Definition (Destination Dispatch)

### System Model
* **Building:** A multi-story building with a defined set of integer floors $F$ (specified either as a range `{"min": f_min, "max": f_max}` or an explicit unique list of floors), optional metadata (`building_type`, `lobby_floor`, `occupants`, `timezone`, `notes`), and a deterministic random `seed`.
* **Elevators:** A set of $k \ge 1$ smart elevators $E = \{e_1, e_2, \dots, e_k\}$ with unique string IDs (e.g., `"E1"`). Each elevator $e_i$ serves a subset of floors $F_i \subseteq F$, starts idle with closed doors at `initial_floor` $\in F_i$, and has physical parameters:
  * Capacity limit: `max_persons` (passenger count only; weight is not tracked).
  * Door durations: `door_open_s` and `door_close_s`.
  * Kinematics: `max_speed_floors_per_s` ($v_{\max}$) and constant symmetric acceleration/deceleration `acceleration_floors_per_s2` ($a$).
  * Stochastic per-passenger boarding/exiting duration `boarding_time_s` $\sim \max(\text{min}, \mathcal{N}(\text{mean}, \text{std}^2))$ sampled deterministically using the simulation `seed`.
* **Dynamic State (`ElevatorState`):** At time $t$ (`time_s`), each elevator reports its integer `floor` (last passed floor while moving), ordered `queue` of upcoming stops, and optional occupancy count (`persons`).

### Input (Online Requests)
Requests arrive dynamically over time (online setting) without prior knowledge of future arrivals:
$$r_j = (\text{request\_id}_j,\; t_j,\; \text{src}_j,\; \text{dst}_j)$$
where `request_id` is a unique string (e.g., `"R1"`), $t_j \ge 0$ (`time_s`) is the call timestamp in seconds, $\text{src}_j \in F$ is the origin floor, and $\text{dst}_j \in F$ ($\text{dst}_j \neq \text{src}_j$) is the pre-selected destination floor, with at least one elevator serving both $\text{src}_j$ and $\text{dst}_j$.

### Decision & Constraints
Upon receiving request $r_j$ at time $t_j$, the allocator returns a `Response` (`{"request_id", "elevator_id"}`) assigning $r_j$ to a single elevator $e^* \in E$ subject to:
1. **Serviceability:** $\text{src}_j \in F_{e^*}$ and $\text{dst}_j \in F_{e^*}$.
2. **Precedence:** $\text{src}_j$ must be visited before $\text{dst}_j$.
3. **Capacity:** Passenger count (`persons <= max_persons`) cannot be exceeded; if an assigned elevator arrives full, the passenger emits a new request with a new `request_id`.
4. **Motion Consistency:** Stop ordering respects elevator kinematics (constant acceleration, cruise, symmetric deceleration) and avoids unnecessary direction reversals.

### Objective Function
Minimize the **total system time** across all $N$ requests:
$$\min \sum_{j=1}^{N} \left( T^{\text{DROPOFF}}_{j} - T^{\text{ASSIGN}}_{j} \right) = \min \sum_{j=1}^{N} \left( W_j + R_j \right)$$
where:
* $W_j = T^{\text{PICKUP}}_{j} - T^{\text{ASSIGN}}_{j}$ is the **waiting time** (from request creation until doors open at `src`).
* $R_j = T^{\text{DROPOFF}}_{j} - T^{\text{PICKUP}}_{j}$ is the **ride time** (from doors opening at `src` until doors open at `dst`).

*(In an online setting, each incoming request $r_j$ is assigned greedily/heuristically to the eligible elevator $e^*$ that minimizes the marginal increase in total waiting and travel time across both the new passenger and currently assigned passengers.)*

---

## 2. High-Level Design (HLD)

To ensure cross-compatibility across simulators, request generators, allocation algorithms, and **ESP32 hardware controllers**, all components communicate strictly through the shared JSON / CSV contract (`data/elevator-contract.schema.json`):

```text
+-----------------------+   SimulationConfig    +------------------------+
|   Request Generator   | <-------------------- |  building_config.json  |
+-----------------------+                       +------------------------+
            |                                                |
            v  requests.csv (request_id,time_s,src,dst)      v
+--------------------------------------------------------------------------+
|                         Simulation Engine (PC)                           |
|  - Initializes Building & RNG from shared SimulationConfig (seed)        |
|  - Dispatches Request JSON & publishes ElevatorState updates             |
|  - Simulates constant-accel kinematics, doors, & normal boarding times   |
|  - Exports output.csv (ASSIGN / PICKUP / DROPOFF per request)            |
+------------------------------------+-------------------------------------+
          | (Local Mode)             | (Hardware-in-the-Loop Mode: WiFi/BLE)
          v                          v
+-------------------+      +-----------------------------------------------+
|  Local Allocator  |      |            ESP32 Hardware Controller          |
|  (Python Module)  |      |  - Receives SimulationConfig, ElevatorState,  |
|                   |      |    and Request JSON                           |
|                   |      |  - Returns Response {"request_id",            |
|                   |      |    "elevator_id"}                             |
+-------------------+      +-----------------------------------------------+
                                     |
                                     v
                         +-----------------------+
                         |   Analysis / GUI      |
                         |  - Metrics & playback |
                         |    from output.csv    |
                         +-----------------------+
```

```
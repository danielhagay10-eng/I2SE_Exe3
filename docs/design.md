# Smart Elevator Allocation System — Problem Definition & High-Level Design

## 1. Optimization Problem Definition (Destination Dispatch)

### System Model
* **Building:** A multi-story building with floors $F = \{f_{\min}, \dots, f_{\max}\}$.
* **Elevators:** A set of $k$ smart elevators $E = \{e_1, e_2, \dots, e_k\}$. Each elevator $e_i$ has physical parameters defined by the building configuration: speed (floors/sec), acceleration/deceleration time, door open/close time, floor transition time, and passenger capacity.
* **Dynamic State:** At any time $t$, each elevator $e_i$ has a current position $p_i(t)$, a movement state/direction $d_i(t) \in \{\text{UP}, \text{DOWN}, \text{IDLE}\}$, current load, and an ordered queue of scheduled stops $Q_i(t)$.

### Input (Online Requests)
Requests arrive dynamically over time (online setting) without prior knowledge of future arrivals:
$$r_j = (t_j, \text{src}_j, \text{target}_j)$$
where $t_j$ is the call timestamp, $\text{src}_j \in F$ is the origin floor, and $\text{target}_j \in F$ ($\text{target}_j \neq \text{src}_j$) is the pre-selected destination floor.

### Decision & Constraints
Upon receiving request $r_j$ at time $t_j$, the dispatcher must immediately assign $r_j$ to a single elevator $e^* \in E$ and insert $\text{src}_j$ and $\text{target}_j$ into $Q_{e^*}(t_j)$ subject to:
1. **Precedence:** $\text{src}_j$ must be visited before $\text{target}_j$.
2. **Capacity:** The number of passengers inside $e^*$ at any segment cannot exceed its maximum capacity.
3. **Motion Consistency:** Stop ordering should respect elevator physics and avoid unnecessary direction reversals.

### Objective Function
Minimize the **total system time** (overall waiting + travel time) across all $N$ requests:
$$\min \sum_{j=1}^{N} \left( T^{\text{arr}}_{j} - t_j \right) = \min \sum_{j=1}^{N} \left( W_j + R_j \right)$$
where:
* $W_j = T^{\text{pickup}}_{j} - t_j$ is the **waiting time** from call creation until pickup at $\text{src}_j$.
* $R_j = T^{\text{arr}}_{j} - T^{\text{pickup}}_{j}$ is the **ride time** from $\text{src}_j$ to $\text{target}_j$.

*(In an online setting, each incoming request $r_j$ is assigned greedily/heuristically to the elevator $e^*$ that minimizes the marginal increase in total waiting and travel time across both the new passenger and currently assigned passengers.)*

---

## 2. High-Level Design (HLD)

To support both PC-based simulation and real-time hardware execution on an **ESP32 microcontroller**, the system is decoupled into four core modules communicating via well-defined JSON interfaces:

```text
+-----------------------+       JSON Config       +------------------------+
|   Request Generator   | <---------------------- |  Building Config JSON  |
+-----------------------+                         +------------------------+
            |                                                 |
            v  (Time-based Request Stream)                    v
+--------------------------------------------------------------------------+
|                         Simulation Engine (PC)                           |
|  - Manages simulation clock, building state, and elevator kinematics     |
|  - Dispatches incoming calls & executes assigned stop queues             |
|  - Logs allocation & stop events to output file                          |
+------------------------------------+-------------------------------------+
          | (Local Mode)             | (Hardware-in-the-Loop Mode: WiFi/BLE)
          v                          v
+-------------------+      +-----------------------------------------------+
|  Local Allocator  |      |            ESP32 Hardware Controller          |
|  (Python Module)  |      |  - Receives building/elevator state + call    |
+-------------------+      |  - Runs Allocation Algorithm on MCU           |
          |                |  - Returns selected Elevator ID               |
          +----------------+-----------------------------------------------+
                                     |
                                     v
                         +-----------------------+
                         |   Visualization GUI   |
                         |  - Real-time building |
                         |    & elevator status  |
                         +-----------------------+
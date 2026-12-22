"""MicroPython firmware for ESP32 Smart Elevator Allocator (WiFi HTTP+JSON).

Uses only built-in MicroPython standard modules (`network`, `socket`, `json`, `math`)
and exposes the exact same contract HTTP+JSON protocol as the Arduino C++ firmware:
    - GET  /health   -> {"status": "ok", "device": "esp32-micropython-allocator"}
    - POST /config   -> Loads contract SimulationConfig JSON (`seed`, `building`)
    - POST /allocate -> Accepts {"request": Request, "states": [ElevatorState, ...]}
                        Returns strict contract Response {"request_id", "elevator_id"}
"""

import json
import math
import socket

try:
    import network
except ImportError:  # Allows syntax inspection on desktop Python
    network = None

WIFI_SSID = "YOUR_WIFI_SSID"
WIFI_PASSWORD = "YOUR_WIFI_PASSWORD"
HTTP_PORT = 80

CAPACITY_OVERFLOW_PENALTY_S = 1_000_000.0
ZONE_SPECIALIZATION_WEIGHT_S = 12.0
MAX_PAIRWISE_QUEUE_LEN = 22

_building_name = ""
_elevators = []  # List of dicts with parsed floor sets and kinematics


def _parse_floors(floors_spec):
    if isinstance(floors_spec, dict):
        return set(range(int(floors_spec["min"]), int(floors_spec["max"]) + 1))
    return set(int(f) for f in floors_spec)


def _dedup(stops):
    out = []
    for f in stops:
        if not out or out[-1] != f:
            out.append(f)
    return out


def _travel_time(spec, dist):
    if dist <= 0:
        return 0.0
    v_max = spec["max_speed"]
    acc = spec["accel"]
    d_crit = (v_max * v_max) / acc
    if dist >= d_crit:
        return (dist / v_max) + (v_max / acc)
    return 2.0 * math.sqrt(dist / acc)


def _estimate_queue(spec, start_floor, stops, target_floor):
    t = 0.0
    pos = start_floor
    target_arrival = None
    for nxt in stops:
        t += _travel_time(spec, abs(nxt - pos))
        t += spec["door_open_s"]
        if nxt == target_floor and target_arrival is None:
            target_arrival = t
        t += spec["boarding_mean_s"] + spec["door_close_s"]
        pos = nxt
    if target_arrival is None:
        target_arrival = t
    return t, target_arrival


def _evaluate_elevator(spec, state, src, dst, min_capable_floors):
    base = _dedup(state.get("queue", []))
    start_floor = int(state.get("floor", spec["initial_floor"]))
    persons = int(state.get("persons", 0))
    base_dur, _ = _estimate_queue(spec, start_floor, base, start_floor)

    best_cost = 1e18
    n = len(base)
    if n <= MAX_PAIRWISE_QUEUE_LEN:
        for i in range(n + 1):
            for j in range(i + 1, n + 2):
                cand = list(base)
                cand.insert(i, src)
                cand.insert(j, dst)
                cleaned = _dedup(cand)
                total_dur, dropoff_t = _estimate_queue(spec, start_floor, cleaned, dst)
                added = max(0.0, total_dur - base_dur) * (1.0 + 0.35 * persons)
                score = dropoff_t + added
                if score < best_cost:
                    best_cost = score
    else:
        cleaned = _dedup(base + [src, dst])
        total_dur, dropoff_t = _estimate_queue(spec, start_floor, cleaned, dst)
        best_cost = dropoff_t + max(0.0, total_dur - base_dur)

    if persons >= spec["max_persons"]:
        best_cost += CAPACITY_OVERFLOW_PENALTY_S * (persons - spec["max_persons"] + 1)

    if len(spec["floors"]) > min_capable_floors:
        extra_ratio = (len(spec["floors"]) - min_capable_floors) / max(1, min_capable_floors)
        best_cost += extra_ratio * ZONE_SPECIALIZATION_WEIGHT_S

    return best_cost


def _handle_config(payload):
    global _building_name, _elevators
    building = payload.get("building")
    if not isinstance(building, dict) or not building.get("elevators"):
        return 400, {"error": "Invalid SimulationConfig"}

    parsed = []
    for el in building["elevators"]:
        parsed.append(
            {
                "id": str(el["id"]),
                "floors": _parse_floors(el["floors"]),
                "initial_floor": int(el["initial_floor"]),
                "max_persons": int(el["max_persons"]),
                "door_open_s": float(el["door_open_s"]),
                "door_close_s": float(el["door_close_s"]),
                "max_speed": float(el["max_speed_floors_per_s"]),
                "accel": float(el["acceleration_floors_per_s2"]),
                "boarding_mean_s": float(el["boarding_time_s"]["mean"]),
            }
        )

    _building_name = str(building.get("name", ""))
    _elevators = parsed
    return 200, {
        "status": "configured",
        "building": _building_name,
        "elevators": len(_elevators),
    }


def _handle_allocate(payload):
    if not _elevators:
        return 409, {"error": "Building config not loaded; POST /config first"}

    req = payload.get("request")
    states_list = payload.get("states")
    if not isinstance(req, dict) or not isinstance(states_list, list):
        return 400, {"error": "Expected 'request' and 'states'"}

    req_id = str(req["request_id"])
    src = int(req["src"])
    dst = int(req["dst"])
    states_by_id = {str(s["elevator_id"]): s for s in states_list}

    capable = [e for e in _elevators if src in e["floors"] and dst in e["floors"]]
    if not capable:
        return 422, {"error": "No elevator serves both src and dst"}

    min_floors = min(len(e["floors"]) for e in capable)
    best_key = None
    best_id = None

    for spec in capable:
        st = states_by_id.get(
            spec["id"],
            {"floor": spec["initial_floor"], "queue": [], "persons": 0},
        )
        cost = _evaluate_elevator(spec, st, src, dst, min_floors)
        key = (round(cost, 6), len(st.get("queue", [])), spec["id"])
        if best_key is None or key < best_key:
            best_key = key
            best_id = spec["id"]

    # Strict contract Response JSON (additionalProperties: false)
    return 200, {"request_id": req_id, "elevator_id": best_id}


def _connect_wifi():
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    if not wlan.isconnected():
        wlan.connect(WIFI_SSID, WIFI_PASSWORD)
        while not wlan.isconnected():
            pass
    print("ESP32 MicroPython Allocator IP:", wlan.ifconfig()[0])


def _read_http_request(conn):
    raw = b""
    while b"\r\n\r\n" not in raw:
        chunk = conn.recv(1024)
        if not chunk:
            break
        raw += chunk
    header_part, _, body = raw.partition(b"\r\n\r\n")
    lines = header_part.decode("utf-8", "ignore").split("\r\n")
    parts = lines[0].split(" ")
    method = parts[0] if len(parts) > 0 else "GET"
    path = parts[1] if len(parts) > 1 else "/"

    content_length = 0
    for line in lines[1:]:
        if line.lower().startswith("content-length:"):
            content_length = int(line.split(":", 1)[1].strip())
    while len(body) < content_length:
        chunk = conn.recv(min(2048, content_length - len(body)))
        if not chunk:
            break
        body += chunk
    return method, path, body


def _send_json(conn, status_code, obj):
    reason = {200: "OK", 400: "Bad Request", 404: "Not Found", 409: "Conflict", 422: "Unprocessable"}.get(
        status_code, "Error"
    )
    body = json.dumps(obj).encode("utf-8")
    resp = (
        "HTTP/1.1 %d %s\r\n"
        "Content-Type: application/json\r\n"
        "Content-Length: %d\r\n"
        "Connection: close\r\n\r\n" % (status_code, reason, len(body))
    ).encode("utf-8") + body
    conn.sendall(resp)


def serve():
    if network is not None:
        _connect_wifi()
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("0.0.0.0", HTTP_PORT))
    sock.listen(4)
    print("Listening on port", HTTP_PORT)

    while True:
        conn, _ = sock.accept()
        try:
            method, path, body = _read_http_request(conn)
            if method == "GET" and path == "/health":
                _send_json(
                    conn,
                    200,
                    {
                        "status": "ok",
                        "device": "esp32-micropython-allocator",
                        "configured": bool(_elevators),
                        "elevators": len(_elevators),
                    },
                )
            elif method == "POST" and path == "/config":
                code, res = _handle_config(json.loads(body.decode("utf-8")))
                _send_json(conn, code, res)
            elif method == "POST" and path == "/allocate":
                code, res = _handle_allocate(json.loads(body.decode("utf-8")))
                _send_json(conn, code, res)
            else:
                _send_json(conn, 404, {"error": "Not found"})
        except Exception as exc:
            _send_json(conn, 400, {"error": str(exc)})
        finally:
            conn.close()


if __name__ == "__main__":
    serve()

"""Local ESP32 Hardware-in-the-Loop (HIL) HTTP+JSON Emulator Server.

Mirrors the exact HTTP+JSON protocol and embedded allocation algorithm implemented in
`esp32/elevator_allocator_esp32/elevator_allocator_esp32.ino` and `esp32/micropython/main.py`.

Use this server to test `main.py --mode ESP32` end-to-end on a PC when physical ESP32
hardware is unavailable, or as an in-process loopback server in `tests/test_esp32_protocol.py`.

Example:
    # Terminal 1: start emulator
    python esp32/esp32_mock_server.py --port 8080

    # Terminal 2: run simulator in ESP32 HIL mode against the emulator
    python main.py --mode ESP32 --esp32-endpoint http://127.0.0.1:8080 --num-calls 30
"""

from __future__ import annotations

import argparse
import json
import math
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


CAPACITY_OVERFLOW_PENALTY_S = 1_000_000.0
ZONE_SPECIALIZATION_WEIGHT_S = 12.0
MAX_PAIRWISE_QUEUE_LEN = 22


def _parse_floors(floors_spec: dict | list) -> set[int]:
    if isinstance(floors_spec, dict):
        fmin = int(floors_spec["min"])
        fmax = int(floors_spec["max"])
        if fmax < fmin:
            raise ValueError("Invalid Floors range: max < min")
        return set(range(fmin, fmax + 1))
    if isinstance(floors_spec, list) and floors_spec:
        return {int(f) for f in floors_spec}
    raise ValueError("Invalid Floors specification")


def _dedup(stops: list[int]) -> list[int]:
    out: list[int] = []
    for floor in stops:
        if not out or out[-1] != floor:
            out.append(floor)
    return out


class EmbeddedAllocatorCore:
    """Pure-Python mirror of the ESP32 microcontroller allocator state and logic."""

    def __init__(self) -> None:
        self.building_name: str = ""
        self.elevators: list[dict[str, Any]] = []
        self.config_count: int = 0
        self.allocate_count: int = 0
        self._lock = threading.Lock()

    @staticmethod
    def _travel_time(spec: dict[str, Any], dist: float) -> float:
        if dist <= 0.0:
            return 0.0
        v_max = spec["max_speed"]
        acc = spec["accel"]
        d_crit = (v_max * v_max) / acc
        if dist >= d_crit:
            return (dist / v_max) + (v_max / acc)
        return 2.0 * math.sqrt(dist / acc)

    @classmethod
    def _estimate_queue(
        cls,
        spec: dict[str, Any],
        start_floor: int,
        stops: list[int],
        target_floor: int,
    ) -> tuple[float, float]:
        t = 0.0
        pos = start_floor
        target_arrival: float | None = None
        for nxt in stops:
            t += cls._travel_time(spec, abs(nxt - pos))
            t += spec["door_open_s"]
            if nxt == target_floor and target_arrival is None:
                target_arrival = t
            t += spec["boarding_mean_s"] + spec["door_close_s"]
            pos = nxt
        if target_arrival is None:
            target_arrival = t
        return t, target_arrival

    @classmethod
    def _evaluate_elevator(
        cls,
        spec: dict[str, Any],
        state: dict[str, Any],
        src: int,
        dst: int,
        min_capable_floors: int,
    ) -> float:
        base = _dedup([int(f) for f in state.get("queue", [])])
        start_floor = int(state.get("floor", spec["initial_floor"]))
        persons = int(state.get("persons", 0))
        base_dur, _ = cls._estimate_queue(spec, start_floor, base, start_floor)

        best_cost = math.inf
        n = len(base)
        if n <= MAX_PAIRWISE_QUEUE_LEN:
            for i in range(n + 1):
                for j in range(i + 1, n + 2):
                    cand = list(base)
                    cand.insert(i, src)
                    cand.insert(j, dst)
                    cleaned = _dedup(cand)
                    total_dur, dropoff_t = cls._estimate_queue(spec, start_floor, cleaned, dst)
                    added = max(0.0, total_dur - base_dur) * (1.0 + 0.35 * persons)
                    score = dropoff_t + added
                    if score < best_cost:
                        best_cost = score
        else:
            cleaned = _dedup(base + [src, dst])
            total_dur, dropoff_t = cls._estimate_queue(spec, start_floor, cleaned, dst)
            best_cost = dropoff_t + max(0.0, total_dur - base_dur)

        if persons >= spec["max_persons"]:
            best_cost += CAPACITY_OVERFLOW_PENALTY_S * (persons - spec["max_persons"] + 1)

        if len(spec["floors"]) > min_capable_floors:
            extra_ratio = (len(spec["floors"]) - min_capable_floors) / max(1, min_capable_floors)
            best_cost += extra_ratio * ZONE_SPECIALIZATION_WEIGHT_S

        return best_cost

    def load_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        building = payload.get("building")
        if not isinstance(building, dict) or not building.get("elevators"):
            raise ValueError("Invalid SimulationConfig: missing building.elevators")

        parsed: list[dict[str, Any]] = []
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

        with self._lock:
            self.building_name = str(building.get("name", ""))
            self.elevators = parsed
            self.config_count += 1
            return {
                "status": "configured",
                "building": self.building_name,
                "elevators": len(self.elevators),
            }

    def allocate(self, payload: dict[str, Any]) -> dict[str, str]:
        req = payload.get("request")
        states_list = payload.get("states")
        if not isinstance(req, dict) or not isinstance(states_list, list):
            raise ValueError("Expected 'request' object and 'states' list")

        req_id = str(req["request_id"])
        src = int(req["src"])
        dst = int(req["dst"])
        if not req_id or src == dst:
            raise ValueError("Invalid Request: empty request_id or src == dst")

        states_by_id = {str(s["elevator_id"]): s for s in states_list}

        with self._lock:
            if not self.elevators:
                raise RuntimeError("Building config not loaded; POST /config first")

            capable = [
                spec for spec in self.elevators if src in spec["floors"] and dst in spec["floors"]
            ]
            if not capable:
                raise ValueError(f"No elevator serves both src={src} and dst={dst}")

            min_floors = min(len(e["floors"]) for e in capable)
            best_key: tuple[float, int, str] | None = None
            best_id: str | None = None

            for spec in capable:
                st = states_by_id.get(
                    spec["id"],
                    {"floor": spec["initial_floor"], "queue": [], "persons": 0},
                )
                cost = self._evaluate_elevator(spec, st, src, dst, min_floors)
                key = (round(cost, 6), len(st.get("queue", [])), spec["id"])
                if best_key is None or key < best_key:
                    best_key = key
                    best_id = spec["id"]

            assert best_id is not None
            self.allocate_count += 1
            # Strict contract Response JSON (additionalProperties: false)
            return {"request_id": req_id, "elevator_id": best_id}


def create_esp32_mock_server(
    host: str = "127.0.0.1",
    port: int = 0,
    *,
    quiet: bool = True,
) -> tuple[ThreadingHTTPServer, EmbeddedAllocatorCore]:
    """Create a configured `ThreadingHTTPServer` bound to `(host, port)`.

    Pass `port=0` to let the OS assign a free ephemeral port (ideal for automated tests).
    """
    core = EmbeddedAllocatorCore()

    class _Handler(BaseHTTPRequestHandler):
        def _send_json(self, status: int, body: dict[str, Any]) -> None:
            raw = json.dumps(body, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("JSON body must be an object")
            return parsed

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/health":
                self._send_json(
                    200,
                    {
                        "status": "ok",
                        "device": "esp32-hil-emulator",
                        "configured": bool(core.elevators),
                        "elevators": len(core.elevators),
                    },
                )
                return
            self._send_json(404, {"error": f"Unknown route {self.path}"})

        def do_POST(self) -> None:  # noqa: N802
            try:
                body = self._read_json()
                if self.path == "/config":
                    self._send_json(200, core.load_config(body))
                    return
                if self.path == "/allocate":
                    self._send_json(200, core.allocate(body))
                    return
                self._send_json(404, {"error": f"Unknown route {self.path}"})
            except RuntimeError as exc:
                self._send_json(409, {"error": str(exc)})
            except (ValueError, KeyError, json.JSONDecodeError) as exc:
                self._send_json(400, {"error": str(exc)})

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            if not quiet:
                super().log_message(format, *args)

    server = ThreadingHTTPServer((host, port), _Handler)
    return server, core


def main() -> int:
    parser = argparse.ArgumentParser(description="ESP32 Elevator Allocator HIL Emulator Server")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8080, help="Bind port (default: 8080)")
    parser.add_argument("--verbose", action="store_true", help="Print HTTP request logs")
    args = parser.parse_args()

    server, _ = create_esp32_mock_server(args.host, args.port, quiet=not args.verbose)
    print(f"ESP32 HIL Emulator listening on http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down ESP32 HIL Emulator.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Protocol and Hardware-in-the-Loop (HIL) tests for ESP32 allocator integration.

Verifies:
    - Strict contract JSON payloads (`SimulationConfig`, `Request`, `ElevatorState`, `Response`)
      with `additionalProperties: false`.
    - Contract Rule 8 enforcement (rejects unserviceable `elevator_id` from ESP32).
    - HTTP client (`_http_json_request`) encoding, headers, HTTP errors, and malformed JSON.
    - Retry logic on transient timeouts, error raising on disconnect, and optional
      `fallback_to_local` behavior.
    - Full end-to-end simulation (`SimulationEngine` + `main.py` CLI) against the
      embedded ESP32 allocator core (`esp32/esp32_mock_server.py`), plus a live TCP
      loopback HTTP smoke test when loopback sockets are permitted by the OS.
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from esp32.esp32_mock_server import EmbeddedAllocatorCore, create_esp32_mock_server
from main import main
from simulator.allocator import ElevatorAllocator
from simulator.building import Building
from simulator.call import Call
from simulator.request_generator import RequestGenerator
from simulator.simulation_engine import SimulationEngine


def _make_json_wire_transport(core: EmbeddedAllocatorCore):
    """Build an in-memory JSON-over-wire transport backed by `EmbeddedAllocatorCore`."""

    def transport(
        method: str, url: str, payload: dict | None, timeout_s: float
    ) -> dict:
        raw_out = json.dumps(payload) if payload is not None else None
        decoded_in = json.loads(raw_out) if raw_out is not None else None

        if method == "GET" and url.endswith("/health"):
            resp = {
                "status": "ok",
                "device": "esp32-hil-emulator",
                "configured": bool(core.elevators),
                "elevators": len(core.elevators),
            }
        elif method == "POST" and url.endswith("/config"):
            assert decoded_in is not None
            resp = core.load_config(decoded_in)
        elif method == "POST" and url.endswith("/allocate"):
            assert decoded_in is not None
            resp = core.allocate(decoded_in)
        else:
            raise RuntimeError(f"Unknown route {method} {url}")

        return json.loads(json.dumps(resp))

    return transport


class _FakeHTTPResponse:
    """Minimal context-manager stand-in for `urllib.request.urlopen()` responses."""

    def __init__(self, body: str, status: int = 200) -> None:
        self._body = body.encode("utf-8")
        self.status = status

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False


class TestESP32Protocol(unittest.TestCase):
    """Unit and HIL integration tests for `ElevatorAllocator(mode='ESP32')`."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.config_path = (
            Path(__file__).resolve().parent.parent / "data" / "building_config.json"
        )

    def _fresh_building(self) -> Building:
        return Building.from_json(self.config_path)

    def test_esp32_init_validation_and_url_normalization(self) -> None:
        """Normalizes bare host endpoints and rejects missing endpoint or invalid timeout/retries."""
        alloc = ElevatorAllocator(mode="ESP32", esp32_endpoint=" 192.168.1.50/ ")
        self.assertEqual(alloc.esp32_endpoint, "http://192.168.1.50")

        with self.assertRaises(ValueError):
            ElevatorAllocator(mode="ESP32", esp32_endpoint=None)
        with self.assertRaises(ValueError):
            ElevatorAllocator(mode="ESP32", esp32_endpoint="   ")
        with self.assertRaises(ValueError):
            ElevatorAllocator(
                mode="ESP32", esp32_endpoint="http://127.0.0.1:8080", esp32_timeout_s=0
            )
        with self.assertRaises(ValueError):
            ElevatorAllocator(
                mode="ESP32", esp32_endpoint="http://127.0.0.1:8080", esp32_retries=-1
            )

    def test_building_to_config_dict_roundtrip_and_isolation(self) -> None:
        """Building.to_config_dict() returns a deep copy that reconstructs an identical Building."""
        building = self._fresh_building()
        cfg = building.to_config_dict()
        self.assertEqual(set(cfg.keys()), {"seed", "building"})

        # Mutating exported dict must not affect original Building
        cfg["building"]["name"] = "Mutated"
        self.assertEqual(building.name, "Ariel Tower")

        rebuilt = Building(building.to_config_dict())
        self.assertEqual(rebuilt.name, building.name)
        self.assertEqual(rebuilt.seed, building.seed)
        self.assertEqual(
            [e.elevator_id for e in rebuilt.elevators],
            [e.elevator_id for e in building.elevators],
        )

    def test_build_allocate_payload_strict_contract_schemas(self) -> None:
        """Builds JSON-serializable payload with strict Request and ElevatorState schemas."""
        building = self._fresh_building()
        call = Call("R1", 12.5, 0, 15)
        payload = ElevatorAllocator.build_esp32_allocate_payload(
            building, call, current_time=12.5
        )

        # Round-trip through JSON to verify pure JSON compatibility
        decoded = json.loads(json.dumps(payload))
        self.assertEqual(set(decoded.keys()), {"request", "states"})
        self.assertEqual(
            set(decoded["request"].keys()), {"request_id", "time_s", "src", "dst"}
        )
        self.assertEqual(decoded["request"]["request_id"], "R1")
        self.assertEqual(len(decoded["states"]), 2)

        for state in decoded["states"]:
            self.assertEqual(
                set(state.keys()), {"elevator_id", "time_s", "floor", "queue", "persons"}
            )
            self.assertNotIn("load_kg", state)
            self.assertIsInstance(state["floor"], int)

    def test_validate_esp32_response_contract_and_rule8(self) -> None:
        """Accepts strict serviceable Response and rejects schema/ID/Rule 8 violations."""
        building = self._fresh_building()
        # Floor 0 -> 5 can ONLY be served by E1 (E2 is express [0, 10..20])
        call = Call("R7", 1.0, 0, 5)
        capable = building.get_capable_elevators(call.src, call.dst)

        self.assertEqual(
            ElevatorAllocator.validate_esp32_response(
                {"request_id": "R7", "elevator_id": "E1"}, call, capable
            ),
            "E1",
        )

        # Forbidden extra key (additionalProperties: false)
        with self.assertRaises(ValueError):
            ElevatorAllocator.validate_esp32_response(
                {"request_id": "R7", "elevator_id": "E1", "extra": 1}, call, capable
            )

        # Missing required key
        with self.assertRaises(ValueError):
            ElevatorAllocator.validate_esp32_response(
                {"request_id": "R7"}, call, capable
            )

        # Mismatched request_id
        with self.assertRaises(ValueError):
            ElevatorAllocator.validate_esp32_response(
                {"request_id": "R999", "elevator_id": "E1"}, call, capable
            )

        # Rule 8 violation: E2 exists in building but does not serve floor 5
        with self.assertRaises(ValueError):
            ElevatorAllocator.validate_esp32_response(
                {"request_id": "R7", "elevator_id": "E2"}, call, capable
            )

        # Unknown elevator_id
        with self.assertRaises(ValueError):
            ElevatorAllocator.validate_esp32_response(
                {"request_id": "R7", "elevator_id": "E99"}, call, capable
            )

    def test_http_json_request_handles_success_errors_and_bad_json(self) -> None:
        """Verifies _http_json_request encodes POST JSON and maps HTTP/network/JSON errors."""
        captured: dict = {}

        def fake_urlopen(req, timeout=None):
            captured["url"] = req.full_url
            captured["method"] = req.get_method()
            captured["content_type"] = req.get_header("Content-type")
            captured["body"] = json.loads(req.data.decode("utf-8"))
            captured["timeout"] = timeout
            return _FakeHTTPResponse('{"request_id":"R1","elevator_id":"E1"}', status=200)

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = ElevatorAllocator._http_json_request(
                "POST", "http://192.168.1.50/allocate", {"hello": "esp32"}, 3.5
            )
        self.assertEqual(res, {"request_id": "R1", "elevator_id": "E1"})
        self.assertEqual(captured["method"], "POST")
        self.assertIn("application/json", captured["content_type"])
        self.assertEqual(captured["body"], {"hello": "esp32"})
        self.assertEqual(captured["timeout"], 3.5)

        # HTTP 500 error -> RuntimeError
        http_err = urllib.error.HTTPError(
            "http://esp32/allocate", 500, "Server Error", hdrs=None, fp=io.BytesIO(b"fail")
        )
        with mock.patch("urllib.request.urlopen", side_effect=http_err):
            with self.assertRaises(RuntimeError):
                ElevatorAllocator._http_json_request("POST", "http://esp32/allocate", {}, 1.0)

        # Malformed JSON -> RuntimeError
        with mock.patch(
            "urllib.request.urlopen", return_value=_FakeHTTPResponse("{not-json", 200)
        ):
            with self.assertRaises(RuntimeError):
                ElevatorAllocator._http_json_request("GET", "http://esp32/health", None, 1.0)

        # Non-object JSON array -> RuntimeError
        with mock.patch(
            "urllib.request.urlopen", return_value=_FakeHTTPResponse("[1,2,3]", 200)
        ):
            with self.assertRaises(RuntimeError):
                ElevatorAllocator._http_json_request("GET", "http://esp32/health", None, 1.0)

    def test_allocate_esp32_mock_transport_syncs_config_once(self) -> None:
        """Pushes /config once per building and sends strict /allocate payloads per request."""
        building = self._fresh_building()
        seen_calls: list[tuple[str, str, dict | None]] = []

        def fake_transport(
            method: str, url: str, payload: dict | None, timeout_s: float
        ) -> dict:
            seen_calls.append((method, url, payload))
            if url.endswith("/config"):
                return {"status": "configured", "elevators": 2}
            if url.endswith("/allocate"):
                assert payload is not None
                req = payload["request"]
                return {"request_id": req["request_id"], "elevator_id": "E1"}
            raise AssertionError(f"Unexpected URL {url}")

        allocator = ElevatorAllocator(
            mode="ESP32",
            esp32_endpoint="http://esp32.local",
            transport=fake_transport,
        )

        c1 = Call("R1", 0.0, 0, 5)
        c2 = Call("R2", 2.0, 3, 8)
        self.assertEqual(allocator.allocate(building, c1, current_time=0.0), "E1")
        self.assertEqual(allocator.allocate(building, c2, current_time=2.0), "E1")

        # 1x /config + 2x /allocate
        self.assertEqual(
            [url for _, url, _ in seen_calls],
            [
                "http://esp32.local/config",
                "http://esp32.local/allocate",
                "http://esp32.local/allocate",
            ],
        )
        self.assertEqual(allocator.esp32_request_count, 2)
        self.assertEqual(c1.assigned_elevator, "E1")
        self.assertEqual(c2.assigned_elevator, "E1")
        self.assertEqual(len(building.get_elevator("E1").active_calls), 2)

    def test_allocate_esp32_retries_transient_timeout_and_succeeds(self) -> None:
        """Retries transient timeout once and succeeds when the ESP32 responds on retry."""
        building = self._fresh_building()
        allocate_attempts = 0

        def flaky_transport(
            method: str, url: str, payload: dict | None, timeout_s: float
        ) -> dict:
            nonlocal allocate_attempts
            if url.endswith("/config"):
                return {"status": "configured"}
            allocate_attempts += 1
            if allocate_attempts == 1:
                raise TimeoutError("Simulated WiFi packet drop")
            assert payload is not None
            return {
                "request_id": payload["request"]["request_id"],
                "elevator_id": "E2",
            }

        allocator = ElevatorAllocator(
            mode="ESP32",
            esp32_endpoint="http://esp32.local",
            esp32_retries=1,
            transport=flaky_transport,
        )
        chosen = allocator.allocate(building, Call("R1", 0.0, 0, 15), current_time=0.0)
        self.assertEqual(chosen, "E2")
        self.assertEqual(allocate_attempts, 2)

    def test_allocate_esp32_timeout_raises_without_fallback(self) -> None:
        """Raises RuntimeError after exhausting retries when fallback_to_local is False."""
        building = self._fresh_building()

        def dead_transport(
            method: str, url: str, payload: dict | None, timeout_s: float
        ) -> dict:
            raise TimeoutError("ESP32 unreachable")

        allocator = ElevatorAllocator(
            mode="ESP32",
            esp32_endpoint="http://esp32.local",
            esp32_retries=1,
            fallback_to_local=False,
            transport=dead_transport,
        )
        with self.assertRaises(RuntimeError):
            allocator.allocate(building, Call("R1", 0.0, 0, 10), current_time=0.0)

    def test_allocate_esp32_fallback_to_local_on_disconnect(self) -> None:
        """Falls back cleanly to local allocation when ESP32 disconnects and fallback is enabled."""
        building = self._fresh_building()

        def dead_transport(
            method: str, url: str, payload: dict | None, timeout_s: float
        ) -> dict:
            raise RuntimeError("WiFi disconnected")

        allocator = ElevatorAllocator(
            mode="ESP32",
            esp32_endpoint="http://esp32.local",
            esp32_retries=0,
            fallback_to_local=True,
            transport=dead_transport,
        )
        call = Call("R1", 0.0, 0, 15)
        chosen = allocator.allocate(building, call, current_time=0.0)
        self.assertIn(chosen, {"E1", "E2"})
        self.assertEqual(call.assigned_elevator, chosen)
        self.assertEqual(allocator.esp32_fallback_count, 1)

    def test_esp32_emulator_core_end_to_end_simulation(self) -> None:
        """Runs a full 20-call UP_PEAK simulation against EmbeddedAllocatorCore over JSON wire."""
        core = EmbeddedAllocatorCore()
        building = self._fresh_building()
        calls = RequestGenerator(building, seed=42).generate(
            num_calls=20, duration=120.0, profile="UP_PEAK"
        )
        allocator = ElevatorAllocator(
            mode="ESP32",
            esp32_endpoint="http://127.0.0.1:8080",
            transport=_make_json_wire_transport(core),
        )

        health = allocator.check_esp32_health()
        self.assertEqual(health["status"], "ok")

        engine = SimulationEngine(building, allocator, calls, dt=0.1)
        metrics = engine.run()

        self.assertEqual(metrics["completed_requests"], 20)
        self.assertEqual(len(engine.output_records), 60)
        self.assertEqual(core.config_count, 1)
        self.assertEqual(core.allocate_count, 20)
        self.assertEqual(allocator.esp32_request_count, 20)
        self.assertEqual(allocator.esp32_fallback_count, 0)
        self.assertIsNotNone(allocator.esp32_last_latency_ms)

        # Verify every assignment satisfied Contract Rule 8
        for record in engine.output_records:
            el = building.get_elevator(record["elevator_id"])
            self.assertTrue(el.can_serve(record["src"]))
            self.assertTrue(el.can_serve(record["dst"]))

    def test_main_cli_esp32_mode_end_to_end(self) -> None:
        """Runs main.py CLI with --mode ESP32 against EmbeddedAllocatorCore and exports output.csv."""
        core = EmbeddedAllocatorCore()
        wire = _make_json_wire_transport(core)

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            req_path = tmp / "req.csv"
            out_path = tmp / "out.csv"

            stdout = io.StringIO()
            with (
                mock.patch.object(ElevatorAllocator, "_http_json_request", side_effect=wire),
                contextlib.redirect_stdout(stdout),
            ):
                code = main(
                    [
                        "--config",
                        str(self.config_path),
                        "--num-calls",
                        "8",
                        "--duration",
                        "45",
                        "--profile",
                        "UNIFORM",
                        "--mode",
                        "ESP32",
                        "--esp32-endpoint",
                        "http://127.0.0.1:8080",
                        "--save-requests",
                        str(req_path),
                        "--output",
                        str(out_path),
                    ]
                )

            self.assertEqual(code, 0)
            self.assertTrue(out_path.is_file())
            self.assertEqual(core.config_count, 1)
            self.assertEqual(core.allocate_count, 8)
            with out_path.open("r", encoding="utf-8", newline="") as handle:
                rows = list(csv.reader(handle))
            self.assertEqual(len(rows) - 1, 24)

    def test_esp32_http_loopback_live_socket(self) -> None:
        """Smoke-tests real TCP/HTTP loopback against esp32_mock_server when sockets are allowed."""
        try:
            server, core = create_esp32_mock_server("127.0.0.1", 0, quiet=True)
        except OSError as exc:
            self.skipTest(f"Loopback server bind restricted in this environment: {exc}")

        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            host, port = server.server_address
            endpoint = f"http://{host}:{port}"
            allocator = ElevatorAllocator(
                mode="ESP32", esp32_endpoint=endpoint, esp32_timeout_s=3.0, esp32_retries=0
            )
            try:
                health = allocator.check_esp32_health()
            except RuntimeError as exc:
                if "10013" in str(exc) or "PermissionError" in str(exc):
                    self.skipTest(f"Loopback TCP connect restricted by sandbox: {exc}")
                raise

            self.assertEqual(health["status"], "ok")
            building = self._fresh_building()
            chosen = allocator.allocate(building, Call("R1", 0.0, 0, 15), current_time=0.0)
            self.assertIn(chosen, {"E1", "E2"})
            self.assertEqual(core.config_count, 1)
            self.assertEqual(core.allocate_count, 1)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2.0)


if __name__ == "__main__":
    unittest.main()

import csv
import tempfile
import unittest
from pathlib import Path

from simulator.allocator import ElevatorAllocator
from simulator.building import Building
from simulator.call import Call
from simulator.request_generator import RequestGenerator
from simulator.simulation_engine import SimulationEngine


def _make_simple_building(max_persons: int = 4) -> Building:
    """Create a deterministic single-elevator building with clean physics numbers."""
    return Building(
        {
            "seed": 42,
            "building": {
                "name": "Simple Test Tower",
                "floors": {"min": 0, "max": 10},
                "elevators": [
                    {
                        "id": "E1",
                        "floors": {"min": 0, "max": 10},
                        "initial_floor": 0,
                        "max_persons": max_persons,
                        "door_open_s": 2.0,
                        "door_close_s": 2.0,
                        "max_speed_floors_per_s": 2.0,
                        "acceleration_floors_per_s2": 1.0,
                        "boarding_time_s": {"mean": 1.0, "std": 0.0, "min": 0.0},
                    }
                ],
            },
        }
    )


class TestSimulationEngine(unittest.TestCase):
    """Unit and end-to-end integration tests for simulator.simulation_engine.SimulationEngine."""

    def test_init_validation_and_sorting(self) -> None:
        """Sorts incoming calls by (time_s, request_id) and rejects invalid constructor arguments."""
        building = _make_simple_building()
        allocator = ElevatorAllocator(mode="LOCAL")
        calls = [Call("R2", 5.0, 0, 4), Call("R1", 1.0, 2, 8)]

        engine = SimulationEngine(building, allocator, calls, dt=0.1)
        self.assertEqual([c.request_id for c in engine.calls], ["R1", "R2"])
        self.assertIn("Simple Test Tower", repr(engine))

        with self.assertRaises(ValueError):
            SimulationEngine("bad", allocator, calls)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            SimulationEngine(building, "bad", calls)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            SimulationEngine(building, allocator, calls, dt=0.0)
        with self.assertRaises(ValueError):
            SimulationEngine(
                building, allocator, [Call("R1", 1.0, 0, 2), Call("R1", 2.0, 1, 3)]
            )

    def test_run_empty_calls(self) -> None:
        """Finishes immediately with zero metrics and zero output records when calls is empty."""
        engine = SimulationEngine(_make_simple_building(), ElevatorAllocator(), [])
        metrics = engine.run()

        self.assertEqual(metrics["total_requests"], 0)
        self.assertEqual(metrics["completed_requests"], 0)
        self.assertEqual(metrics["avg_waiting_time_s"], 0.0)
        self.assertEqual(metrics["avg_system_time_s"], 0.0)
        self.assertEqual(engine.output_records, [])

    def test_run_single_call_exact_events_and_metrics(self) -> None:
        """Verifies exact ASSIGN/PICKUP/DROPOFF timestamps and Contract Section 12 metrics."""
        # v_max=2, a=1, door_open=2, door_close=2, boarding=1 (std=0) -> travel(10) = 7.0s
        building = _make_simple_building()
        allocator = ElevatorAllocator(mode="LOCAL")
        call = Call("R1", 3.0, 0, 10)

        engine = SimulationEngine(building, allocator, [call], dt=0.1)
        metrics = engine.run()

        self.assertEqual(len(engine.output_records), 3)
        assign_ev, pickup_ev, dropoff_ev = engine.output_records

        # ASSIGN at t=3.0, floor=0
        self.assertEqual(assign_ev["event"], "ASSIGN")
        self.assertAlmostEqual(assign_ev["time_s"], 3.0, places=6)
        self.assertEqual(assign_ev["floor"], 0)

        # PICKUP at t=3.0 + door_open(2.0) = 5.0, floor=0
        self.assertEqual(pickup_ev["event"], "PICKUP")
        self.assertAlmostEqual(pickup_ev["time_s"], 5.0, places=6)
        self.assertEqual(pickup_ev["floor"], 0)

        # Doors close at 5 + 1 + 2 = 8.0; travel(10) = 7.0 -> arrive 15.0; DROPOFF at 15 + 2 = 17.0
        self.assertEqual(dropoff_ev["event"], "DROPOFF")
        self.assertAlmostEqual(dropoff_ev["time_s"], 17.0, places=6)
        self.assertEqual(dropoff_ev["floor"], 10)

        self.assertEqual(metrics["total_requests"], 1)
        self.assertEqual(metrics["completed_requests"], 1)
        self.assertEqual(metrics["reissued_requests"], 0)
        self.assertAlmostEqual(metrics["avg_waiting_time_s"], 2.0, places=6)
        self.assertAlmostEqual(metrics["avg_ride_time_s"], 12.0, places=6)
        self.assertAlmostEqual(metrics["avg_system_time_s"], 14.0, places=6)
        self.assertAlmostEqual(
            metrics["total_system_time_s"],
            metrics["total_waiting_time_s"] + metrics["total_ride_time_s"],
            places=6,
        )

    def test_run_end_to_end_ariel_tower_full_contract_check(self) -> None:
        """Runs a 30-call UP_PEAK simulation on data/building_config.json and verifies all invariants."""
        config_path = Path(__file__).resolve().parent.parent / "data" / "building_config.json"
        building = Building.from_json(config_path)
        calls = RequestGenerator(building).generate(num_calls=30, duration=120.0, profile="UP_PEAK")
        allocator = ElevatorAllocator(mode="LOCAL")

        engine = SimulationEngine(building, allocator, calls, dt=0.1)
        metrics = engine.run()

        self.assertEqual(metrics["total_requests"], 30)
        self.assertEqual(metrics["completed_requests"], 30)
        self.assertGreater(metrics["avg_system_time_s"], 0.0)

        # Every elevator ends IDLE with 0 passengers
        for elevator in building.elevators:
            self.assertEqual(elevator.state, "IDLE")
            self.assertEqual(elevator.persons, 0)
            self.assertEqual(elevator.stop_queue, [])
            self.assertEqual(elevator.active_calls, [])

        # Group output_records by request_id and verify 3 valid rows per completed call
        by_req: dict[str, dict[str, dict]] = {}
        expected_keys = {"request_id", "time_s", "src", "dst", "elevator_id", "event", "floor"}
        for rec in engine.output_records:
            self.assertEqual(set(rec.keys()), expected_keys)
            self.assertIn(rec["event"], {"ASSIGN", "PICKUP", "DROPOFF"})
            # Contract Rule 8: assigned elevator serves both src and dst
            el = building.get_elevator(rec["elevator_id"])
            self.assertTrue(el.can_serve(rec["src"]) and el.can_serve(rec["dst"]))
            by_req.setdefault(rec["request_id"], {})[rec["event"]] = rec

        for req_id, evs in by_req.items():
            if "DROPOFF" in evs:
                self.assertEqual(set(evs.keys()), {"ASSIGN", "PICKUP", "DROPOFF"})
                self.assertLessEqual(evs["ASSIGN"]["time_s"], evs["PICKUP"]["time_s"])
                self.assertLess(evs["PICKUP"]["time_s"], evs["DROPOFF"]["time_s"])
                self.assertEqual(evs["ASSIGN"]["floor"], evs["ASSIGN"]["src"])
                self.assertEqual(evs["PICKUP"]["floor"], evs["PICKUP"]["src"])
                self.assertEqual(evs["DROPOFF"]["floor"], evs["DROPOFF"]["dst"])

    def test_run_deterministic_reproducibility(self) -> None:
        """Two runs with the same Building JSON (seed) and requests produce identical results."""
        config_path = Path(__file__).resolve().parent.parent / "data" / "building_config.json"

        def run_once() -> tuple[dict, list[dict]]:
            b = Building.from_json(config_path)
            calls = RequestGenerator(b).generate(num_calls=15, duration=60.0, profile="UNIFORM")
            eng = SimulationEngine(b, ElevatorAllocator(mode="LOCAL"), calls, dt=0.1)
            m = eng.run()
            return m, eng.output_records

        metrics_a, records_a = run_once()
        metrics_b, records_b = run_once()

        self.assertEqual(metrics_a, metrics_b)
        self.assertEqual(records_a, records_b)

    def test_export_output_csv_contract_format(self) -> None:
        """Exports exact Contract Section 12 output.csv and verifies CSV-computed metrics match."""
        building = _make_simple_building()
        calls = [Call("R1", 1.0, 0, 5), Call("R2", 4.5, 2, 8)]
        engine = SimulationEngine(building, ElevatorAllocator(), calls, dt=0.1)
        metrics = engine.run()

        with tempfile.TemporaryDirectory() as tmp_dir:
            out_path = Path(tmp_dir) / "logs" / "output.csv"
            engine.export_output(out_path)

            with out_path.open("r", encoding="utf-8", newline="") as handle:
                rows = list(csv.reader(handle, delimiter=","))

            self.assertEqual(
                rows[0],
                ["request_id", "time_s", "src", "dst", "elevator_id", "event", "floor"],
            )
            # 2 completed calls * 3 events each = 6 data rows
            self.assertEqual(len(rows) - 1, 6)

            # Timestamps are non-decreasing
            timestamps = [float(r[1]) for r in rows[1:]]
            self.assertEqual(timestamps, sorted(timestamps))

            # Recompute total system time directly from output.csv (DROPOFF - ASSIGN)
            times_by_req: dict[str, dict[str, float]] = {}
            for r in rows[1:]:
                times_by_req.setdefault(r[0], {})[r[5]] = float(r[1])

            csv_total_system = sum(
                ev["DROPOFF"] - ev["ASSIGN"] for ev in times_by_req.values()
            )
            self.assertAlmostEqual(csv_total_system, metrics["total_system_time_s"], places=2)

    def test_run_on_tick_callback_invoked(self) -> None:
        """Invokes optional on_tick(current_time, building) callback monotonically for GUI playback."""
        building = _make_simple_building()
        engine = SimulationEngine(building, ElevatorAllocator(), [Call("R1", 0.0, 0, 2)], dt=0.5)

        seen_ticks: list[float] = []

        def recorder(current_time: float, bld: Building) -> None:
            self.assertIs(bld, building)
            seen_ticks.append(current_time)

        engine.run(on_tick=recorder)
        self.assertGreater(len(seen_ticks), 5)
        self.assertEqual(seen_ticks[0], 0.0)
        self.assertEqual(seen_ticks, sorted(seen_ticks))

    def test_run_full_car_reissues_request_with_new_id(self) -> None:
        """Re-issues a rejected passenger as a new Request with a fresh request_id (Contract Section 9)."""
        # Single elevator with max_persons=1; two passengers request 0 -> 5 at t = 0.0
        building = _make_simple_building(max_persons=1)
        calls = [Call("R1", 0.0, 0, 5), Call("R2", 0.0, 0, 5)]

        engine = SimulationEngine(building, ElevatorAllocator(), calls, dt=0.1)
        metrics = engine.run()

        self.assertEqual(metrics["total_requests"], 2)
        self.assertEqual(metrics["completed_requests"], 2)
        self.assertEqual(metrics["reissued_requests"], 1)

        # R2_retry1 was created, assigned, picked up, and dropped off at floor 5
        reissued_events = [
            rec["event"]
            for rec in engine.output_records
            if rec["request_id"] == "R2_retry1"
        ]
        self.assertEqual(reissued_events, ["ASSIGN", "PICKUP", "DROPOFF"])

    def test_run_max_time_s_guard_raises(self) -> None:
        """Raises RuntimeError when max_time_s is exceeded and ValueError when max_time_s < 0."""
        building = _make_simple_building()
        engine = SimulationEngine(building, ElevatorAllocator(), [Call("R1", 0.0, 0, 10)], dt=0.1)

        with self.assertRaises(ValueError):
            engine.run(max_time_s=-1.0)
        with self.assertRaises(RuntimeError):
            engine.run(max_time_s=1.0)


if __name__ == "__main__":
    unittest.main()

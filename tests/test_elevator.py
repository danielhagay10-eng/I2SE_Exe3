import json
import math
import random
import unittest
from pathlib import Path

from simulator.call import Call
from simulator.elevator import Elevator, parse_floors


def _make_elevator_config(**overrides) -> dict:
    """Build a valid baseline Elevator config dict (with clean numbers for exact physics checks)."""
    cfg = {
        "id": "E1",
        "floors": {"min": -2, "max": 10},
        "initial_floor": 0,
        "max_weight_kg": 1000,
        "max_persons": 4,
        "door_open_s": 2.0,
        "door_close_s": 2.0,
        "max_speed_floors_per_s": 2.0,
        "acceleration_floors_per_s2": 1.0,
        "boarding_time_s": {"mean": 1.0, "std": 0.0, "min": 0.3},
    }
    cfg.update(overrides)
    return cfg


class TestParseFloors(unittest.TestCase):
    """Unit tests for simulator.elevator.parse_floors."""

    def test_parse_floors_range_valid(self) -> None:
        """Parses valid range Floors (including negative floors and single-floor min == max)."""
        self.assertEqual(parse_floors({"min": -2, "max": 2}), frozenset({-2, -1, 0, 1, 2}))
        self.assertEqual(parse_floors({"min": 5, "max": 5}), frozenset({5}))

    def test_parse_floors_array_valid(self) -> None:
        """Parses valid unique integer list Floors into a frozenset."""
        self.assertEqual(parse_floors([0, 10, 11, 12]), frozenset({0, 10, 11, 12}))

    def test_parse_floors_range_invalid_raises(self) -> None:
        """Rejects range Floors with max < min, extra/missing keys, or non-integer bounds."""
        for bad in (
            {"min": 5, "max": 2},
            {"min": 0, "max": 5, "step": 1},
            {"min": 0},
            {"min": 0.5, "max": 5},
            {"min": False, "max": 5},
        ):
            with self.assertRaises(ValueError):
                parse_floors(bad)

    def test_parse_floors_array_invalid_raises(self) -> None:
        """Rejects array Floors that are empty, contain duplicates, or have non-int elements."""
        for bad in ([], [0, 1, 1], [0, 1.5], [0, True], "0-10"):
            with self.assertRaises(ValueError):
                parse_floors(bad)  # type: ignore[arg-type]


class TestElevator(unittest.TestCase):
    """Unit tests for simulator.elevator.Elevator aligned with the shared JSON contract."""

    def test_init_valid_from_building_config_json(self) -> None:
        """Loads E1 (range floors) and E2 (array floors) from data/building_config.json cleanly."""
        config_path = Path(__file__).resolve().parent.parent / "data" / "building_config.json"
        data = json.loads(config_path.read_text(encoding="utf-8"))

        e1 = Elevator(data["building"]["elevators"][0])
        e2 = Elevator(data["building"]["elevators"][1])

        self.assertEqual(e1.elevator_id, "E1")
        self.assertEqual(e1.initial_floor, 0)
        self.assertEqual(e1.last_passed_floor, 0)
        self.assertEqual(e1.state, "IDLE")
        self.assertEqual(e1.persons, 0)
        self.assertFalse(hasattr(e1, "load_kg"))
        self.assertFalse(hasattr(e1, "max_weight_kg"))
        self.assertIn(-2, e1.floors)
        self.assertIn(20, e1.floors)

        self.assertEqual(e2.elevator_id, "E2")
        self.assertEqual(e2.initial_floor, 10)
        self.assertIn(0, e2.floors)
        self.assertNotIn(5, e2.floors)
        self.assertIn(20, e2.floors)

    def test_init_valid_without_max_weight_kg(self) -> None:
        """Initializes cleanly without max_weight_kg since capacity uses passenger count only."""
        cfg = _make_elevator_config()
        del cfg["max_weight_kg"]
        elevator = Elevator(cfg)

        self.assertEqual(elevator.max_persons, 4)
        self.assertEqual(elevator.persons, 0)

    def test_init_contract_validation_errors(self) -> None:
        """Rejects extra/missing keys, invalid initial_floor, invalid boarding_time_s, and bad capacity."""
        # Extra top-level key (additionalProperties: false)
        with self.assertRaises(ValueError):
            Elevator(_make_elevator_config(brand="Otis"))

        # Missing required key
        missing_speed = _make_elevator_config()
        del missing_speed["max_speed_floors_per_s"]
        with self.assertRaises(ValueError):
            Elevator(missing_speed)

        # Rule 3: initial_floor must belong to elevator's floors
        with self.assertRaises(ValueError):
            Elevator(_make_elevator_config(floors=[0, 10, 11], initial_floor=5))

        # Rule 5: boarding_time_s.min <= mean
        with self.assertRaises(ValueError):
            Elevator(
                _make_elevator_config(
                    boarding_time_s={"mean": 0.5, "std": 0.1, "min": 1.0}
                )
            )

        # Extra key inside boarding_time_s
        with self.assertRaises(ValueError):
            Elevator(
                _make_elevator_config(
                    boarding_time_s={"mean": 1.0, "std": 0.1, "min": 0.3, "max": 2.0}
                )
            )

        # Invalid max_persons (< 1)
        with self.assertRaises(ValueError):
            Elevator(_make_elevator_config(max_persons=0))

    def test_can_serve_and_can_serve_call(self) -> None:
        """Express elevator serves only calls where both src and dst are in its floors."""
        express = Elevator(
            _make_elevator_config(id="E2", floors=[0, 10, 15, 20], initial_floor=0)
        )
        valid_call = Call("R1", 0.0, 0, 15)
        bad_dst_call = Call("R2", 0.0, 0, 5)
        bad_src_call = Call("R3", 0.0, 5, 15)

        self.assertTrue(express.can_serve(10))
        self.assertFalse(express.can_serve(5))
        self.assertTrue(express.can_serve_call(valid_call))
        self.assertFalse(express.can_serve_call(bad_dst_call))
        self.assertFalse(express.can_serve_call(bad_src_call))

    def test_travel_time_zero_triangular_and_trapezoidal(self) -> None:
        """Computes exact zero, triangular (d < v^2/a), and trapezoidal (d >= v^2/a) travel times."""
        # v_max = 2.0, a = 1.0 -> d_crit = v_max^2 / a = 4.0
        elevator = Elevator(_make_elevator_config(max_speed_floors_per_s=2.0, acceleration_floors_per_s2=1.0))

        self.assertEqual(elevator.travel_time(0), 0.0)
        # Triangular: d = 1.0 < 4.0 -> t = 2 * sqrt(1 / 1) = 2.0
        self.assertAlmostEqual(elevator.travel_time(1.0), 2.0)
        # Exact boundary: d = 4.0 == d_crit -> t = 4/2 + 2/1 = 4.0 == 2 * sqrt(4/1)
        self.assertAlmostEqual(elevator.travel_time(4.0), 4.0)
        # Trapezoidal: d = 10.0 > 4.0 -> t = 10/2 + 2/1 = 7.0
        self.assertAlmostEqual(elevator.travel_time(10.0), 7.0)

        with self.assertRaises(ValueError):
            elevator.travel_time(-1.0)

    def test_sample_boarding_time_clamping_and_determinism(self) -> None:
        """Returns exact mean when std == 0; clamps Gaussian samples at min and stays deterministic by seed."""
        fixed_el = Elevator(
            _make_elevator_config(boarding_time_s={"mean": 1.2, "std": 0.0, "min": 0.3})
        )
        self.assertAlmostEqual(fixed_el.sample_boarding_time(random.Random(1)), 1.2)

        noisy_el = Elevator(
            _make_elevator_config(boarding_time_s={"mean": 1.0, "std": 5.0, "min": 0.4})
        )
        rng_a = random.Random(42)
        rng_b = random.Random(42)
        samples_a = [noisy_el.sample_boarding_time(rng_a) for _ in range(100)]
        samples_b = [noisy_el.sample_boarding_time(rng_b) for _ in range(100)]

        self.assertEqual(samples_a, samples_b)
        self.assertTrue(all(s >= 0.4 for s in samples_a))
        # With std=5.0 over 100 samples, clamping at min=0.4 must actually have triggered
        self.assertIn(0.4, samples_a)

    def test_get_state_snapshot_strict_contract_schema(self) -> None:
        """Emits strict ElevatorState JSON with no load_kg and integer floor, with/without sensors."""
        elevator = Elevator(_make_elevator_config())
        elevator.add_call(Call("R1", 1.0, 2, 7))

        with_sensors = elevator.get_state_snapshot(time_s=1.5, include_sensors=True)
        self.assertEqual(
            with_sensors,
            {
                "elevator_id": "E1",
                "time_s": 1.5,
                "floor": 0,
                "queue": [2, 7],
                "persons": 0,
            },
        )
        self.assertNotIn("load_kg", with_sensors)
        self.assertIsInstance(with_sensors["floor"], int)
        self.assertEqual(json.loads(json.dumps(with_sensors)), with_sensors)

        without_sensors = elevator.get_state_snapshot(time_s=1.5, include_sensors=False)
        self.assertEqual(
            without_sensors,
            {"elevator_id": "E1", "time_s": 1.5, "floor": 0, "queue": [2, 7]},
        )

        with self.assertRaises(ValueError):
            elevator.get_state_snapshot(time_s=-0.5)

    def test_add_call_default_and_insert_positions_dedup(self) -> None:
        """Supports default append, custom insert_positions, adjacent dedup, and strict validation."""
        elevator = Elevator(_make_elevator_config(floors=[0, 2, 5, 8], initial_floor=0))

        c1 = Call("R1", 0.0, 2, 8)
        elevator.add_call(c1)
        self.assertEqual(elevator.stop_queue, [2, 8])
        self.assertEqual(c1.assigned_elevator, "E1")

        # Insert R2 (src=0 at idx 0, dst=5 at idx 2 -> [0, 2, 5, 8])
        c2 = Call("R2", 0.5, 0, 5)
        elevator.add_call(c2, insert_positions=(0, 2))
        self.assertEqual(elevator.stop_queue, [0, 2, 5, 8])

        # Adjacent duplicate floors collapse cleanly
        c3 = Call("R3", 0.6, 0, 5)
        elevator.add_call(c3, insert_positions=(0, 3))
        self.assertEqual(elevator.stop_queue, [0, 2, 5, 8])

        # Reject duplicate assignment of same Call
        with self.assertRaises(ValueError):
            elevator.add_call(c1)

        # Reject unserviceable floor (floor 3 not in [0, 2, 5, 8])
        with self.assertRaises(ValueError):
            elevator.add_call(Call("R4", 1.0, 0, 3))

        # Reject invalid insert_positions (dst_idx <= src_idx)
        with self.assertRaises(ValueError):
            elevator.add_call(Call("R5", 1.0, 2, 5), insert_positions=(2, 2))

    def test_estimate_completion_time_matches_physics(self) -> None:
        """Computes exact deterministic travel + door + mean boarding estimate for candidate queues."""
        # v_max=2, a=1, door_open=2, door_close=2, boarding_mean=1 -> 5s per stop
        elevator = Elevator(_make_elevator_config())

        self.assertEqual(elevator.estimate_completion_time([]), 0.0)

        # Queue [0, 0, 10] deduplicates to [0, 10]:
        # Stop 0: travel(0)=0 + 5 = 5s; Stop 10: travel(10)=7 + 5 = 12s -> total 17.0s
        self.assertAlmostEqual(elevator.estimate_completion_time([0, 0, 10]), 17.0)

        # Unserviceable floor raises ValueError
        with self.assertRaises(ValueError):
            elevator.estimate_completion_time([0, 99])

    def test_step_single_passenger_full_lifecycle_exact_timestamps(self) -> None:
        """Simulates a full trip and verifies exact PICKUP/DROPOFF timestamps and OutputCsvRow schema."""
        # Start at floor 0; v_max=2, a=1, door_open=2, door_close=2, boarding=1 (std=0)
        elevator = Elevator(_make_elevator_config())
        call = Call("R1", 0.0, 0, 10)
        elevator.add_call(call)

        t = 0.0
        dt = 0.1
        all_events: list[dict] = []
        for _ in range(250):
            all_events.extend(elevator.step(dt, t))
            t += dt
            if elevator.state == "IDLE" and not elevator.stop_queue:
                break

        self.assertEqual(len(all_events), 2)
        pickup_ev, dropoff_ev = all_events

        # PICKUP at t = 0 + door_open(2.0) = 2.0
        self.assertEqual(pickup_ev["event"], "PICKUP")
        self.assertEqual(pickup_ev["request_id"], "R1")
        self.assertEqual(pickup_ev["elevator_id"], "E1")
        self.assertEqual(pickup_ev["floor"], 0)
        self.assertAlmostEqual(pickup_ev["time_s"], 2.0, places=6)
        self.assertAlmostEqual(call.pickup_time, 2.0, places=6)

        # Doors close at t = 2 + 1 + 2 = 5.0; travel(10) = 7.0 -> arrive at 12.0; DROPOFF at 12 + 2 = 14.0
        self.assertEqual(dropoff_ev["event"], "DROPOFF")
        self.assertEqual(dropoff_ev["request_id"], "R1")
        self.assertEqual(dropoff_ev["elevator_id"], "E1")
        self.assertEqual(dropoff_ev["floor"], 10)
        self.assertAlmostEqual(dropoff_ev["time_s"], 14.0, places=6)
        self.assertAlmostEqual(call.arrival_time, 14.0, places=6)

        # Exact OutputCsvRow keys
        expected_keys = {"request_id", "time_s", "src", "dst", "elevator_id", "event", "floor"}
        self.assertEqual(set(pickup_ev.keys()), expected_keys)
        self.assertEqual(set(dropoff_ev.keys()), expected_keys)

        # Elevator finishes cleanly IDLE at floor 10 with 0 passengers
        self.assertEqual(elevator.state, "IDLE")
        self.assertEqual(elevator.last_passed_floor, 10)
        self.assertEqual(elevator.persons, 0)
        self.assertEqual(elevator.active_calls, [])

    def test_step_dt_independence(self) -> None:
        """Produces identical analytical PICKUP and DROPOFF timestamps across different dt resolutions."""
        def run_with_dt(dt: float) -> tuple[float, float]:
            el = Elevator(_make_elevator_config())
            c = Call("R1", 0.0, 1, 8)
            el.add_call(c)
            t = 0.0
            while t < 40.0:
                el.step(dt, t)
                t += dt
                if el.state == "IDLE" and not el.stop_queue:
                    break
            assert c.pickup_time is not None and c.arrival_time is not None
            return c.pickup_time, c.arrival_time

        pickup_fine, dropoff_fine = run_with_dt(0.05)
        pickup_coarse, dropoff_coarse = run_with_dt(0.5)

        self.assertAlmostEqual(pickup_fine, pickup_coarse, places=6)
        self.assertAlmostEqual(dropoff_fine, dropoff_coarse, places=6)

    def test_step_last_passed_floor_up_and_down(self) -> None:
        """Tracks integer last_passed_floor monotonically while moving UP and DOWN."""
        elevator = Elevator(
            _make_elevator_config(door_open_s=0.0, door_close_s=0.0, boarding_time_s={"mean": 0.1, "std": 0.0, "min": 0.0})
        )
        elevator.add_call(Call("R1", 0.0, 4, 0))

        seen_up: list[int] = []
        seen_down: list[int] = []
        t = 0.0
        for _ in range(200):
            elevator.step(0.1, t)
            t += 0.1
            self.assertIsInstance(elevator.last_passed_floor, int)
            if elevator.state == "UP":
                seen_up.append(elevator.last_passed_floor)
            elif elevator.state == "DOWN":
                seen_down.append(elevator.last_passed_floor)
            if elevator.state == "IDLE" and not elevator.stop_queue:
                break

        self.assertTrue(len(seen_up) > 0)
        self.assertTrue(len(seen_down) > 0)
        self.assertEqual(seen_up, sorted(seen_up))
        self.assertEqual(seen_down, sorted(seen_down, reverse=True))
        self.assertEqual(elevator.last_passed_floor, 0)

    def test_step_capacity_full_rejects_and_dropoff_frees_space(self) -> None:
        """Enforces max_persons: rejects excess passenger at pickup, and lets dropoff free space first."""
        elevator = Elevator(
            _make_elevator_config(
                max_persons=1,
                door_open_s=0.5,
                door_close_s=0.5,
                boarding_time_s={"mean": 0.5, "std": 0.0, "min": 0.0},
            )
        )
        c1 = Call("R1", 0.0, 0, 5)
        c2 = Call("R2", 0.0, 0, 5)
        c3 = Call("R3", 0.0, 5, 2)

        elevator.add_call(c1)
        elevator.add_call(c2, insert_positions=(0, 2))
        elevator.add_call(c3, insert_positions=(1, 3))

        t = 0.0
        events: list[dict] = []
        for _ in range(300):
            events.extend(elevator.step(0.1, t))
            t += 0.1
            if elevator.state == "IDLE" and not elevator.stop_queue:
                break

        # R2 was rejected because max_persons == 1
        rejected = elevator.pop_rejected_calls()
        self.assertEqual([c.request_id for c in rejected], ["R2"])
        self.assertIsNone(c2.pickup_time)
        self.assertEqual(elevator.pop_rejected_calls(), [])

        # Event sequence: R1 PICKUP(0) -> R1 DROPOFF(5) -> R3 PICKUP(5) -> R3 DROPOFF(2)
        summary = [(e["request_id"], e["event"], e["floor"]) for e in events]
        self.assertEqual(
            summary,
            [
                ("R1", "PICKUP", 0),
                ("R1", "DROPOFF", 5),
                ("R3", "PICKUP", 5),
                ("R3", "DROPOFF", 2),
            ],
        )
        self.assertEqual(elevator.persons, 0)

    def test_step_deterministic_rng_boarding_times(self) -> None:
        """Two elevators stepped with the same RNG seed produce identical stochastic timestamps."""
        def run_stochastic(seed: int) -> tuple[float, float]:
            el = Elevator(
                _make_elevator_config(
                    boarding_time_s={"mean": 1.2, "std": 0.4, "min": 0.3}
                )
            )
            c = Call("R1", 0.0, 0, 6)
            el.add_call(c)
            rng = random.Random(seed)
            t = 0.0
            while t < 30.0:
                el.step(0.1, t, rng=rng)
                t += 0.1
                if el.state == "IDLE" and not el.stop_queue:
                    break
            assert c.pickup_time is not None and c.arrival_time is not None
            return c.pickup_time, c.arrival_time

        self.assertEqual(run_stochastic(42), run_stochastic(42))

    def test_step_invalid_arguments_raise(self) -> None:
        """Rejects non-positive dt and negative current_time in step()."""
        elevator = Elevator(_make_elevator_config())
        with self.assertRaises(ValueError):
            elevator.step(0.0, 0.0)
        with self.assertRaises(ValueError):
            elevator.step(-0.1, 0.0)
        with self.assertRaises(ValueError):
            elevator.step(0.1, -1.0)


if __name__ == "__main__":
    unittest.main()

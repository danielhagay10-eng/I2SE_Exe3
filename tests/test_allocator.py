import unittest
from pathlib import Path

from simulator.allocator import ElevatorAllocator
from simulator.building import Building
from simulator.call import Call
from simulator.request_generator import RequestGenerator
from simulator.simulation_engine import SimulationEngine


def _make_elevator_dict(
    elevator_id: str,
    floors: dict | list,
    initial_floor: int = 0,
    max_persons: int = 8,
    max_speed: float = 1.5,
    accel: float = 0.5,
) -> dict:
    """Build a valid contract Elevator dictionary for allocator unit tests."""
    return {
        "id": elevator_id,
        "floors": floors,
        "initial_floor": initial_floor,
        "max_persons": max_persons,
        "door_open_s": 1.5,
        "door_close_s": 1.5,
        "max_speed_floors_per_s": max_speed,
        "acceleration_floors_per_s2": accel,
        "boarding_time_s": {"mean": 1.0, "std": 0.0, "min": 0.3},
    }


def _make_building(elevators: list[dict], min_floor: int = -2, max_floor: int = 20) -> Building:
    """Build a valid Building instance wrapping the provided elevator configs."""
    return Building(
        {
            "seed": 42,
            "building": {
                "name": "Allocator Test Tower",
                "floors": {"min": min_floor, "max": max_floor},
                "elevators": elevators,
            },
        }
    )


class TestElevatorAllocator(unittest.TestCase):
    """Unit tests for simulator.allocator.ElevatorAllocator (LOCAL mode + ESP32 stub)."""

    def test_init_valid_modes_and_invalid_mode_raises(self) -> None:
        """Accepts LOCAL and ESP32 modes and rejects any unrecognized mode string."""
        local_alloc = ElevatorAllocator()
        self.assertEqual(local_alloc.mode, "LOCAL")
        self.assertIsNone(local_alloc.esp32_endpoint)

        esp_alloc = ElevatorAllocator(mode="ESP32", esp32_endpoint="http://192.168.1.50")
        self.assertEqual(esp_alloc.mode, "ESP32")
        self.assertEqual(esp_alloc.esp32_endpoint, "http://192.168.1.50")
        self.assertIn("ESP32", repr(esp_alloc))

        with self.assertRaises(ValueError):
            ElevatorAllocator(mode="CLOUD")

    def test_allocate_esp32_raises_not_implemented(self) -> None:
        """Raises NotImplementedError in ESP32 mode (deferred to final HIL phase)."""
        building = _make_building([_make_elevator_dict("E1", {"min": 0, "max": 10})], 0, 10)
        allocator = ElevatorAllocator(mode="ESP32", esp32_endpoint="http://192.168.1.50")

        with self.assertRaises(NotImplementedError):
            allocator.allocate(building, Call("R1", 0.0, 0, 5), current_time=0.0)

    def test_allocate_respects_serviceability_rule8(self) -> None:
        """Assigns only to elevators serving both src and dst even if an ineligible car is closer."""
        # E1 serves all floors but starts far away at floor 20; E2 is express [0, 10..20] at floor 0.
        building = _make_building(
            [
                _make_elevator_dict("E1", {"min": -2, "max": 20}, initial_floor=20),
                _make_elevator_dict("E2", [0, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20], initial_floor=0),
            ]
        )
        allocator = ElevatorAllocator(mode="LOCAL")

        # Floor 5 is only served by E1 -> must pick E1 despite E2 sitting at floor 0
        chosen_low = allocator.allocate(building, Call("R1", 0.0, 0, 5))
        self.assertEqual(chosen_low, "E1")

        # Floor 0 -> 15 is served by both -> must pick E2 (already at floor 0 and idle)
        chosen_high = allocator.allocate(building, Call("R2", 1.0, 0, 15))
        self.assertEqual(chosen_high, "E2")

    def test_allocate_unserviceable_call_raises(self) -> None:
        """Raises ValueError when no elevator in the building serves both src and dst (Rules 6 & 8)."""
        building = _make_building([_make_elevator_dict("E1", {"min": 0, "max": 10})], 0, 10)
        allocator = ElevatorAllocator(mode="LOCAL")

        with self.assertRaises(ValueError):
            allocator.allocate(building, Call("R1", 0.0, 0, 99))

    def test_allocate_prefers_closer_idle_elevator(self) -> None:
        """Selects the closer idle elevator to minimize waiting and total system time."""
        building = _make_building(
            [
                _make_elevator_dict("E1", {"min": 0, "max": 10}, initial_floor=0),
                _make_elevator_dict("E2", {"min": 0, "max": 10}, initial_floor=10),
            ],
            0,
            10,
        )
        allocator = ElevatorAllocator(mode="LOCAL")

        self.assertEqual(allocator.allocate(building, Call("R1", 0.0, 9, 2)), "E2")
        self.assertEqual(allocator.allocate(building, Call("R2", 0.0, 1, 8)), "E1")

    def test_allocate_prefers_idle_over_heavily_loaded_car(self) -> None:
        """Assigns to an idle car instead of appending to a busy car with a long stop queue."""
        building = _make_building(
            [
                _make_elevator_dict("E1", {"min": 0, "max": 15}, initial_floor=0),
                _make_elevator_dict("E2", {"min": 0, "max": 15}, initial_floor=0),
            ],
            0,
            15,
        )
        e1 = building.get_elevator("E1")
        # Give E1 a long sequence of existing calls/stops
        e1.add_call(Call("R_busy_1", 0.0, 2, 5))
        e1.add_call(Call("R_busy_2", 0.0, 6, 9))
        e1.add_call(Call("R_busy_3", 0.0, 10, 12))

        allocator = ElevatorAllocator(mode="LOCAL")
        chosen = allocator.allocate(building, Call("R_new", 1.0, 12, 14))
        self.assertEqual(chosen, "E2")

    def test_compute_marginal_cost_inserts_on_the_way_and_is_pure(self) -> None:
        """Inserts an on-the-way call (3 -> 7) inside [0, 10] as [0, 3, 7, 10] without mutating state."""
        building = _make_building([_make_elevator_dict("E1", {"min": 0, "max": 10})], 0, 10)
        e1 = building.get_elevator("E1")
        e1.add_call(Call("R1", 0.0, 0, 10))

        new_call = Call("R2", 0.5, 3, 7)
        allocator = ElevatorAllocator(mode="LOCAL")

        cost, optimal_queue = allocator.compute_marginal_cost(e1, new_call)

        self.assertGreater(cost, 0.0)
        self.assertEqual(optimal_queue, [0, 3, 7, 10])
        # Purity check: neither elevator nor call was mutated
        self.assertEqual(e1.stop_queue, [0, 10])
        self.assertEqual(len(e1.active_calls), 1)
        self.assertIsNone(new_call.assigned_elevator)

        # Unserviceable call raises ValueError
        with self.assertRaises(ValueError):
            allocator.compute_marginal_cost(e1, Call("R3", 0.5, 0, 15))

    def test_allocate_avoids_full_elevator_using_capacity_penalty(self) -> None:
        """Routes a new passenger to a farther car with free capacity instead of overflowing a full car."""
        building = _make_building(
            [
                _make_elevator_dict("E1", {"min": 0, "max": 10}, initial_floor=0, max_persons=1),
                _make_elevator_dict("E2", {"min": 0, "max": 10}, initial_floor=8, max_persons=4),
            ],
            0,
            10,
        )
        e1 = building.get_elevator("E1")
        existing = Call("R1", 0.0, 0, 10)
        e1.add_call(existing)
        # Simulate R1 already onboard E1 at floor 0 -> E1 is at full capacity (1/1)
        existing.pickup_time = 1.5
        e1.persons = 1
        e1.stop_queue = [10]

        allocator = ElevatorAllocator(mode="LOCAL")
        chosen = allocator.allocate(building, Call("R2", 2.0, 0, 10))
        self.assertEqual(chosen, "E2")

    def test_allocate_deterministic_tie_breaking(self) -> None:
        """Breaks ties deterministically by elevator_id and balances subsequent identical calls."""
        building = _make_building(
            [
                _make_elevator_dict("E2", {"min": 0, "max": 10}, initial_floor=0),
                _make_elevator_dict("E1", {"min": 0, "max": 10}, initial_floor=0),
            ],
            0,
            10,
        )
        allocator = ElevatorAllocator(mode="LOCAL")

        # Both identical at floor 0 -> E1 wins lexicographically
        self.assertEqual(allocator.allocate(building, Call("R1", 0.0, 2, 8)), "E1")
        # Now E2 is idle while E1 has an active call -> E2 wins
        self.assertEqual(allocator.allocate(building, Call("R2", 0.0, 2, 8)), "E2")

    def test_allocate_updates_call_and_valid_response_dict(self) -> None:
        """Sets call.assigned_elevator, attaches call to elevator, and produces valid Response JSON."""
        building = _make_building([_make_elevator_dict("E1", {"min": 0, "max": 10})], 0, 10)
        allocator = ElevatorAllocator(mode="LOCAL")
        call = Call("R42", 5.0, 0, 7)

        chosen_id = allocator.allocate(building, call)

        self.assertEqual(chosen_id, "E1")
        self.assertEqual(call.assigned_elevator, "E1")
        self.assertEqual(call.to_response_dict(), {"request_id": "R42", "elevator_id": "E1"})
        self.assertIn(call, building.get_elevator("E1").active_calls)
        self.assertEqual(building.get_elevator("E1").stop_queue, [0, 7])

    def test_look_resequencing_eliminates_zigzags(self) -> None:
        """LOOK sweep re-sequences multiple same-direction calls into a clean monotonic sweep."""
        building = _make_building(
            [_make_elevator_dict("E1", {"min": 0, "max": 80}, initial_floor=0)], 0, 80
        )
        e1 = building.get_elevator("E1")
        e1.add_call(Call("R1", 0.0, 10, 40))
        e1.add_call(Call("R2", 0.0, 30, 60))

        allocator = ElevatorAllocator(mode="LOCAL")
        _, optimal_queue = allocator.compute_marginal_cost(e1, Call("R3", 0.0, 20, 50))
        self.assertEqual(optimal_queue, [10, 20, 30, 40, 50, 60])

    def test_motion_consistency_avoids_midflight_reversal(self) -> None:
        """Does not place a stop behind an elevator currently moving UP with onboard passengers."""
        building = _make_building(
            [_make_elevator_dict("E1", {"min": 0, "max": 20}, initial_floor=0)], 0, 20
        )
        e1 = building.get_elevator("E1")
        onboard_call = Call("R1", 0.0, 0, 12)
        e1.add_call(onboard_call)
        # Simulate E1 moving UP past floor 5 with R1 onboard heading to floor 12
        onboard_call.pickup_time = 1.5
        e1.persons = 1
        e1.current_floor = 5.0
        e1.last_passed_floor = 5
        e1.state = "UP"
        e1.stop_queue = [12]

        allocator = ElevatorAllocator(mode="LOCAL")
        _, optimal_queue = allocator.compute_marginal_cost(e1, Call("R2", 6.0, 2, 0))
        # First stop must remain ahead (>= 5.0), finishing 12 before reversing to 2 -> 0
        self.assertEqual(optimal_queue[0], 12)
        self.assertEqual(optimal_queue, [12, 2, 0])

    def test_zone_specialization_protects_connector_elevator(self) -> None:
        """Prefers specialized express/local car over a broad all-floor connector when costs tie."""
        building = _make_building(
            [
                _make_elevator_dict("E_all", {"min": 0, "max": 99}, initial_floor=0, max_speed=3.5),
                _make_elevator_dict(
                    "E_express", [0] + list(range(50, 100)), initial_floor=0, max_speed=3.5
                ),
            ],
            0,
            99,
        )
        allocator = ElevatorAllocator(mode="LOCAL")
        chosen = allocator.allocate(building, Call("R1", 0.0, 0, 80))
        self.assertEqual(chosen, "E_express")

    def test_skyscraper_100_end_to_end_all_calls_served(self) -> None:
        """Loads data/skyscraper_100.json (100 floors, 5 elevators) and serves 40 UP_PEAK calls."""
        cfg_path = Path(__file__).resolve().parent.parent / "data" / "skyscraper_100.json"
        building = Building.from_json(cfg_path)
        self.assertEqual(len(building.floors), 100)
        self.assertEqual(len(building.elevators), 5)

        calls = RequestGenerator(building).generate(num_calls=40, duration=120.0, profile="UP_PEAK")
        engine = SimulationEngine(building, ElevatorAllocator(mode="LOCAL"), calls, dt=0.1)
        metrics = engine.run()

        self.assertEqual(metrics["completed_requests"], 40)
        for rec in engine.output_records:
            el = building.get_elevator(rec["elevator_id"])
            self.assertTrue(el.can_serve(rec["src"]) and el.can_serve(rec["dst"]))


if __name__ == "__main__":
    unittest.main()

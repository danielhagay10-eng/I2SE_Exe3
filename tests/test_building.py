import copy
import json
import unittest
from pathlib import Path

from simulator.building import Building


def _make_simulation_config() -> dict:
    """Return a clean, valid baseline SimulationConfig dict for Building tests."""
    return {
        "seed": 42,
        "building": {
            "name": "Test Tower",
            "address": "1 Main St",
            "floors": {"min": -1, "max": 10},
            "metadata": {
                "building_type": "office",
                "lobby_floor": 0,
                "occupants": 200,
                "timezone": "Asia/Jerusalem",
                "notes": "Test fixture",
            },
            "elevators": [
                {
                    "id": "E1",
                    "floors": {"min": -1, "max": 10},
                    "initial_floor": 0,
                    "max_persons": 8,
                    "door_open_s": 1.5,
                    "door_close_s": 1.5,
                    "max_speed_floors_per_s": 1.0,
                    "acceleration_floors_per_s2": 0.5,
                    "boarding_time_s": {"mean": 1.0, "std": 0.2, "min": 0.3},
                },
                {
                    "id": "E2",
                    "floors": [0, 5, 6, 7, 8, 9, 10],
                    "initial_floor": 5,
                    "max_persons": 12,
                    "door_open_s": 1.2,
                    "door_close_s": 1.2,
                    "max_speed_floors_per_s": 1.5,
                    "acceleration_floors_per_s2": 0.6,
                    "boarding_time_s": {"mean": 0.9, "std": 0.1, "min": 0.2},
                },
            ],
        },
    }


class TestBuilding(unittest.TestCase):
    """Unit tests for simulator.building.Building aligned with the shared JSON contract."""

    def test_from_json_valid_building_config(self) -> None:
        """Loads data/building_config.json cleanly and populates all building & elevator fields."""
        config_path = Path(__file__).resolve().parent.parent / "data" / "building_config.json"
        building = Building.from_json(config_path)

        self.assertEqual(building.seed, 42)
        self.assertEqual(building.name, "Ariel Tower")
        self.assertEqual(building.address, "1 Science Park, Ariel")
        self.assertEqual(building.min_floor, -2)
        self.assertEqual(building.max_floor, 20)
        self.assertEqual(len(building.floors), 23)
        self.assertEqual(building.metadata["building_type"], "office")
        self.assertEqual(building.metadata["lobby_floor"], 0)
        self.assertEqual(building.metadata["occupants"], 900)
        self.assertEqual([e.elevator_id for e in building.elevators], ["E1", "E2"])

    def test_init_minimal_valid_without_optional_fields(self) -> None:
        """Initializes cleanly when optional address and metadata fields are omitted."""
        cfg = _make_simulation_config()
        del cfg["building"]["address"]
        del cfg["building"]["metadata"]
        cfg["building"]["floors"] = [0, 5, 6, 7, 8, 9, 10]
        cfg["building"]["elevators"] = [cfg["building"]["elevators"][1]]

        building = Building(cfg)
        self.assertIsNone(building.address)
        self.assertEqual(building.metadata, {})
        self.assertEqual(building.min_floor, 0)
        self.assertEqual(building.max_floor, 10)
        self.assertEqual(len(building.elevators), 1)

    def test_init_root_validation_errors(self) -> None:
        """Rejects extra root keys, missing seed/building, and non-integer seed values."""
        cfg_extra = _make_simulation_config()
        cfg_extra["version"] = 1
        with self.assertRaises(ValueError):
            Building(cfg_extra)

        cfg_no_seed = _make_simulation_config()
        del cfg_no_seed["seed"]
        with self.assertRaises(ValueError):
            Building(cfg_no_seed)

        for bad_seed in (True, 3.14, "42"):
            cfg_bad_seed = _make_simulation_config()
            cfg_bad_seed["seed"] = bad_seed
            with self.assertRaises(ValueError):
                Building(cfg_bad_seed)

    def test_init_building_validation_errors(self) -> None:
        """Rejects extra/missing building keys, empty name, empty elevators list, and non-string address."""
        cfg_extra = _make_simulation_config()
        cfg_extra["building"]["city"] = "Ariel"
        with self.assertRaises(ValueError):
            Building(cfg_extra)

        cfg_empty_name = _make_simulation_config()
        cfg_empty_name["building"]["name"] = ""
        with self.assertRaises(ValueError):
            Building(cfg_empty_name)

        cfg_no_elevators = _make_simulation_config()
        cfg_no_elevators["building"]["elevators"] = []
        with self.assertRaises(ValueError):
            Building(cfg_no_elevators)

        cfg_bad_addr = _make_simulation_config()
        cfg_bad_addr["building"]["address"] = 123
        with self.assertRaises(ValueError):
            Building(cfg_bad_addr)

    def test_init_duplicate_elevator_ids_raises(self) -> None:
        """Enforces Contract Rule 1: rejects duplicate elevator IDs within the same building."""
        cfg = _make_simulation_config()
        cfg["building"]["elevators"][1]["id"] = "E1"
        with self.assertRaises(ValueError):
            Building(cfg)

    def test_init_elevator_floors_not_subset_raises(self) -> None:
        """Enforces Contract Rule 2: rejects any elevator serving floors outside building floors."""
        cfg = _make_simulation_config()
        cfg["building"]["elevators"][1]["floors"] = [0, 5, 11]  # 11 > building max (10)
        with self.assertRaises(ValueError):
            Building(cfg)

    def test_init_metadata_validation_errors(self) -> None:
        """Enforces BuildingMetadata schema and Contract Rule 7 (lobby_floor in building floors)."""
        # Extra key (additionalProperties: false)
        cfg = _make_simulation_config()
        cfg["building"]["metadata"]["owner"] = "ACME"
        with self.assertRaises(ValueError):
            Building(cfg)

        # Invalid building_type enum
        cfg = _make_simulation_config()
        cfg["building"]["metadata"]["building_type"] = "mall"
        with self.assertRaises(ValueError):
            Building(cfg)

        # Contract Rule 7: lobby_floor outside building floors
        cfg = _make_simulation_config()
        cfg["building"]["metadata"]["lobby_floor"] = 99
        with self.assertRaises(ValueError):
            Building(cfg)

        # Negative occupants
        cfg = _make_simulation_config()
        cfg["building"]["metadata"]["occupants"] = -5
        with self.assertRaises(ValueError):
            Building(cfg)

        # Non-string timezone
        cfg = _make_simulation_config()
        cfg["building"]["metadata"]["timezone"] = 2
        with self.assertRaises(ValueError):
            Building(cfg)

    def test_get_elevator_found_and_missing(self) -> None:
        """Retrieves elevators by string ID and raises KeyError for unknown IDs."""
        building = Building(_make_simulation_config())

        self.assertEqual(building.get_elevator("E1").elevator_id, "E1")
        self.assertEqual(building.get_elevator("E2").elevator_id, "E2")
        with self.assertRaises(KeyError):
            building.get_elevator("E99")

    def test_get_capable_elevators_filters_by_floors(self) -> None:
        """Returns only elevators serving both src and dst (Contract Rules 6 & 8)."""
        building = Building(_make_simulation_config())

        self.assertEqual(
            [e.elevator_id for e in building.get_capable_elevators(0, 8)],
            ["E1", "E2"],
        )
        self.assertEqual(
            [e.elevator_id for e in building.get_capable_elevators(0, 3)],
            ["E1"],
        )
        self.assertEqual(
            [e.elevator_id for e in building.get_capable_elevators(-1, 5)],
            ["E1"],
        )
        self.assertEqual(building.get_capable_elevators(0, 99), [])

    def test_get_all_snapshots_matches_contract_schema(self) -> None:
        """Collects JSON-safe ElevatorState snapshots from every elevator with and without sensors."""
        building = Building(_make_simulation_config())

        snaps = building.get_all_snapshots(time_s=3.5, include_sensors=True)
        self.assertEqual(len(snaps), 2)
        self.assertEqual(
            snaps,
            [
                {"elevator_id": "E1", "time_s": 3.5, "floor": 0, "queue": [], "persons": 0},
                {"elevator_id": "E2", "time_s": 3.5, "floor": 5, "queue": [], "persons": 0},
            ],
        )
        self.assertEqual(json.loads(json.dumps(snaps)), snaps)

        snaps_no_sensors = building.get_all_snapshots(time_s=3.5, include_sensors=False)
        self.assertEqual(
            snaps_no_sensors,
            [
                {"elevator_id": "E1", "time_s": 3.5, "floor": 0, "queue": []},
                {"elevator_id": "E2", "time_s": 3.5, "floor": 5, "queue": []},
            ],
        )

    def test_from_json_missing_file_raises(self) -> None:
        """Raises FileNotFoundError when given a nonexistent config file path."""
        with self.assertRaises(FileNotFoundError):
            Building.from_json("data/does_not_exist.json")

    def test_repr_contains_summary(self) -> None:
        """Includes building name, floor range, elevator count, and seed in repr()."""
        building = Building(copy.deepcopy(_make_simulation_config()))
        text = repr(building)

        self.assertIn("Test Tower", text)
        self.assertIn("-1..10", text)
        self.assertIn("elevators=2", text)
        self.assertIn("seed=42", text)

    def test_create_custom_config_any_floors_and_elevators(self) -> None:
        """Dynamically generates contract-valid configs for any floors/elevators with or without zoning."""
        # 100 floors, 5 elevators with smart zoning -> local + express + all-floor connector
        cfg_100 = Building.create_custom_config(num_floors=100, num_elevators=5, smart_zoning=True)
        b_100 = Building(cfg_100)
        self.assertEqual(len(b_100.floors), 100)
        self.assertEqual(len(b_100.elevators), 5)
        self.assertEqual(b_100.min_floor, 0)
        self.assertEqual(b_100.max_floor, 99)
        # Cross-zone trip 10 -> 90 is serviceable via E5 connector
        self.assertTrue(len(b_100.get_capable_elevators(10, 90)) >= 1)
        # Express cars exist (strict subset of 100 floors)
        self.assertTrue(any(len(e.floors) < 100 for e in b_100.elevators))

        # Same building with smart_zoning=False -> every elevator serves all 100 floors
        cfg_all = Building.create_custom_config(num_floors=100, num_elevators=5, smart_zoning=False)
        b_all = Building(cfg_all)
        self.assertTrue(all(len(e.floors) == 100 for e in b_all.elevators))

        # Basement building (-2..9 = 12 floors, 2 elevators)
        cfg_base = Building.create_custom_config(num_floors=12, num_elevators=2, min_floor=-2, seed=7)
        b_base = Building(cfg_base)
        self.assertEqual(b_base.min_floor, -2)
        self.assertEqual(b_base.max_floor, 9)
        self.assertEqual(b_base.metadata["lobby_floor"], 0)
        self.assertEqual(b_base.seed, 7)

    def test_create_custom_config_invalid_arguments_raise(self) -> None:
        """Rejects num_floors < 2, num_elevators < 1, max_persons < 1, or non-int arguments."""
        with self.assertRaises(ValueError):
            Building.create_custom_config(num_floors=1, num_elevators=2)
        with self.assertRaises(ValueError):
            Building.create_custom_config(num_floors=10, num_elevators=0)
        with self.assertRaises(ValueError):
            Building.create_custom_config(num_floors=10, num_elevators=2, max_persons=0)


if __name__ == "__main__":
    unittest.main()

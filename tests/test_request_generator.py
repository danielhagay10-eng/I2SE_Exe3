import tempfile
import unittest
from pathlib import Path

from simulator.building import Building
from simulator.call import Call
from simulator.request_generator import RequestGenerator


def _make_elevator_dict(elevator_id: str, floors: dict | list, initial_floor: int) -> dict:
    """Build a valid contract Elevator dict for RequestGenerator tests."""
    return {
        "id": elevator_id,
        "floors": floors,
        "initial_floor": initial_floor,
        "max_persons": 8,
        "door_open_s": 1.5,
        "door_close_s": 1.5,
        "max_speed_floors_per_s": 1.5,
        "acceleration_floors_per_s2": 0.5,
        "boarding_time_s": {"mean": 1.0, "std": 0.1, "min": 0.3},
    }


class TestRequestGenerator(unittest.TestCase):
    """Unit tests for simulator.request_generator.RequestGenerator and requests.csv contract."""

    @classmethod
    def setUpClass(cls) -> None:
        config_path = Path(__file__).resolve().parent.parent / "data" / "building_config.json"
        cls.ariel_building = Building.from_json(config_path)

    def test_init_default_and_custom_seed_and_validation(self) -> None:
        """Defaults seed to building.seed, supports custom int seed, and rejects invalid inputs."""
        gen_default = RequestGenerator(self.ariel_building)
        self.assertEqual(gen_default.seed, self.ariel_building.seed)
        self.assertIn("Ariel Tower", repr(gen_default))

        gen_custom = RequestGenerator(self.ariel_building, seed=999)
        self.assertEqual(gen_custom.seed, 999)

        with self.assertRaises(ValueError):
            RequestGenerator("not_a_building")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            RequestGenerator(self.ariel_building, seed=True)
        with self.assertRaises(ValueError):
            RequestGenerator(self.ariel_building, seed=1.5)  # type: ignore[arg-type]

    def test_generate_uniform_valid_and_sorted(self) -> None:
        """Generates valid serviceable calls sorted strictly by (time_s, request_id)."""
        gen = RequestGenerator(self.ariel_building, seed=42)
        calls = gen.generate(num_calls=50, duration=300.0, profile="UNIFORM")

        self.assertEqual(len(calls), 50)
        ids = [c.request_id for c in calls]
        self.assertEqual(len(set(ids)), 50)

        # Verify exact Contract Section 11 sort order and Rule 6 serviceability
        sort_keys = [(c.time_s, c.request_id) for c in calls]
        self.assertEqual(sort_keys, sorted(sort_keys))

        for call in calls:
            self.assertGreaterEqual(call.time_s, 0.0)
            self.assertLessEqual(call.time_s, 300.0)
            self.assertNotEqual(call.src, call.dst)
            self.assertTrue(
                len(self.ariel_building.get_capable_elevators(call.src, call.dst)) >= 1
            )

    def test_generate_disjoint_zones_only_serviceable_pairs(self) -> None:
        """Enforces Contract Rule 6: never generates (src, dst) across disjoint elevator banks."""
        disjoint_building = Building(
            {
                "seed": 7,
                "building": {
                    "name": "Split Bank Tower",
                    "floors": [0, 1, 2, 10, 11, 12],
                    "elevators": [
                        _make_elevator_dict("E_low", [0, 1, 2], 0),
                        _make_elevator_dict("E_high", [10, 11, 12], 10),
                    ],
                },
            }
        )
        gen = RequestGenerator(disjoint_building)
        calls = gen.generate(num_calls=80, duration=100.0, profile="UNIFORM")

        low_set = {0, 1, 2}
        high_set = {10, 11, 12}
        for call in calls:
            both_low = call.src in low_set and call.dst in low_set
            both_high = call.src in high_set and call.dst in high_set
            self.assertTrue(both_low or both_high)

    def test_generate_zero_calls_and_zero_duration(self) -> None:
        """Returns [] for num_calls=0 and handles duration=0 with request_id tie-breaking."""
        gen = RequestGenerator(self.ariel_building, seed=10)

        self.assertEqual(gen.generate(num_calls=0, duration=60.0), [])

        simultaneous = gen.generate(num_calls=12, duration=0.0)
        self.assertEqual(len(simultaneous), 12)
        self.assertTrue(all(c.time_s == 0.0 for c in simultaneous))
        # At identical time_s, sorted by request_id string ascending
        ids = [c.request_id for c in simultaneous]
        self.assertEqual(ids, sorted(ids))

    def test_generate_up_peak_and_down_peak_profiles(self) -> None:
        """UP_PEAK biases trips upward from lobby_floor; DOWN_PEAK biases trips down to lobby_floor."""
        gen = RequestGenerator(self.ariel_building, seed=123)

        up_calls = gen.generate(num_calls=100, duration=200.0, profile="UP_PEAK")
        up_from_lobby = sum(1 for c in up_calls if c.src == 0 and c.dst > 0)
        self.assertGreaterEqual(up_from_lobby, 65)

        down_calls = gen.generate(num_calls=100, duration=200.0, profile="DOWN_PEAK")
        down_to_lobby = sum(1 for c in down_calls if c.dst == 0 and c.src > 0)
        self.assertGreaterEqual(down_to_lobby, 65)

    def test_generate_deterministic_by_seed(self) -> None:
        """Same seed reproduces identical request streams; different seeds produce different streams."""
        gen_a = RequestGenerator(self.ariel_building, seed=42)
        gen_b = RequestGenerator(self.ariel_building, seed=42)
        gen_c = RequestGenerator(self.ariel_building, seed=43)

        seq_a = [c.to_request_dict() for c in gen_a.generate(30, 120.0, "UP_PEAK")]
        seq_b = [c.to_request_dict() for c in gen_b.generate(30, 120.0, "UP_PEAK")]
        seq_c = [c.to_request_dict() for c in gen_c.generate(30, 120.0, "UP_PEAK")]

        self.assertEqual(seq_a, seq_b)
        self.assertNotEqual(seq_a, seq_c)

    def test_generate_invalid_arguments_and_single_floor_building(self) -> None:
        """Rejects invalid num_calls/duration/profile and buildings with no serviceable floor pairs."""
        gen = RequestGenerator(self.ariel_building)

        with self.assertRaises(ValueError):
            gen.generate(num_calls=-1, duration=10.0)
        with self.assertRaises(ValueError):
            gen.generate(num_calls=5, duration=-1.0)
        with self.assertRaises(ValueError):
            gen.generate(num_calls=5, duration=10.0, profile="RUSH_HOUR")

        one_floor_building = Building(
            {
                "seed": 1,
                "building": {
                    "name": "One Floor",
                    "floors": [0],
                    "elevators": [_make_elevator_dict("E1", [0], 0)],
                },
            }
        )
        one_floor_gen = RequestGenerator(one_floor_building)
        with self.assertRaises(ValueError):
            one_floor_gen.generate(num_calls=1, duration=10.0)

    def test_save_and_load_calls_csv_roundtrip_and_format(self) -> None:
        """Writes exact Contract Section 11 requests.csv header/format and reloads losslessly."""
        gen = RequestGenerator(self.ariel_building, seed=42)
        # Include unsorted input and high-precision timestamp to verify sorting & lossless formatting
        calls = [
            Call("R2", 9.85, 0, 12),
            Call("R1", 3.1, 0, 7),
            Call("R3", 3.125, 10, 0),
        ]

        with tempfile.TemporaryDirectory() as tmp_dir:
            csv_path = Path(tmp_dir) / "nested" / "requests.csv"
            gen.save_calls_csv(calls, csv_path)

            lines = csv_path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(lines[0], "request_id,time_s,src,dst")
            self.assertEqual(lines[1], "R1,3.10,0,7")
            self.assertEqual(lines[2], "R3,3.125,10,0")
            self.assertEqual(lines[3], "R2,9.85,0,12")

            reloaded = gen.load_calls_csv(csv_path)
            self.assertEqual(
                [c.to_request_dict() for c in reloaded],
                [
                    {"request_id": "R1", "time_s": 3.1, "src": 0, "dst": 7},
                    {"request_id": "R3", "time_s": 3.125, "src": 10, "dst": 0},
                    {"request_id": "R2", "time_s": 9.85, "src": 0, "dst": 12},
                ],
            )

    def test_save_calls_csv_duplicate_id_raises(self) -> None:
        """Rejects saving a call list that contains duplicate request_id values."""
        gen = RequestGenerator(self.ariel_building)
        dup_calls = [Call("R1", 1.0, 0, 5), Call("R1", 2.0, 1, 6)]

        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaises(ValueError):
                gen.save_calls_csv(dup_calls, Path(tmp_dir) / "dup.csv")

    def test_load_calls_csv_validation_errors(self) -> None:
        """Rejects bad header, wrong column count, bad numbers, duplicate IDs, and unserviceable pairs."""
        gen = RequestGenerator(self.ariel_building)

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)

            # 1. Wrong header
            bad_header = tmp / "bad_header.csv"
            bad_header.write_text("id,time,src,target\nR1,1.0,0,5\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                gen.load_calls_csv(bad_header)

            # 2. Wrong column count
            bad_cols = tmp / "bad_cols.csv"
            bad_cols.write_text("request_id,time_s,src,dst\nR1,1.0,0\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                gen.load_calls_csv(bad_cols)

            # 3. Invalid number
            bad_num = tmp / "bad_num.csv"
            bad_num.write_text("request_id,time_s,src,dst\nR1,abc,0,5\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                gen.load_calls_csv(bad_num)

            # 4. Duplicate request_id
            dup_id = tmp / "dup_id.csv"
            dup_id.write_text(
                "request_id,time_s,src,dst\nR1,1.0,0,5\nR1,2.0,1,4\n", encoding="utf-8"
            )
            with self.assertRaises(ValueError):
                gen.load_calls_csv(dup_id)

            # 5. Unserviceable floor (floor 99 doesn't exist in Ariel Tower)
            unserviceable = tmp / "unserviceable.csv"
            unserviceable.write_text(
                "request_id,time_s,src,dst\nR1,1.0,0,99\n", encoding="utf-8"
            )
            with self.assertRaises(ValueError):
                gen.load_calls_csv(unserviceable, validate_building=True)

            # Allowed only if validate_building=False
            loaded_unchecked = gen.load_calls_csv(unserviceable, validate_building=False)
            self.assertEqual(len(loaded_unchecked), 1)
            self.assertEqual(loaded_unchecked[0].dst, 99)


if __name__ == "__main__":
    unittest.main()

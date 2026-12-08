import json
import unittest

from simulator.call import Call


class TestCall(unittest.TestCase):
    """Unit tests for simulator.call.Call."""

    def test_init_valid_call_defaults(self) -> None:
        """Valid Call stores input fields (time as float) and initializes tracking fields to None."""
        call = Call(call_id=1, time=10, src=0, target=5)

        self.assertEqual(call.call_id, 1)
        self.assertIsInstance(call.time, float)
        self.assertEqual(call.time, 10.0)
        self.assertEqual(call.src, 0)
        self.assertEqual(call.target, 5)
        self.assertIsNone(call.assigned_elevator)
        self.assertIsNone(call.pickup_time)
        self.assertIsNone(call.arrival_time)

    def test_init_negative_floors_allowed(self) -> None:
        """Supports negative (basement) origin and destination floors."""
        call_up = Call(call_id=2, time=1.5, src=-2, target=3)
        call_down = Call(call_id=3, time=2.5, src=1, target=-1)

        self.assertEqual(call_up.src, -2)
        self.assertEqual(call_up.target, 3)
        self.assertEqual(call_down.src, 1)
        self.assertEqual(call_down.target, -1)

    def test_init_zero_time_allowed(self) -> None:
        """Allows a call created at exact simulation start (time == 0)."""
        call = Call(call_id=0, time=0, src=0, target=1)
        self.assertEqual(call.time, 0.0)

    def test_init_same_src_and_target_raises(self) -> None:
        """Rejects a call whose origin floor equals its destination floor (src == target)."""
        with self.assertRaises(ValueError):
            Call(call_id=4, time=5.0, src=3, target=3)

    def test_init_negative_time_raises(self) -> None:
        """Rejects a call with a negative timestamp (time < 0)."""
        with self.assertRaises(ValueError):
            Call(call_id=5, time=-0.1, src=0, target=4)

    def test_direction_up(self) -> None:
        """Returns 1 when traveling up (target > src)."""
        call = Call(call_id=6, time=0.0, src=2, target=9)
        self.assertEqual(call.direction(), 1)

    def test_direction_down(self) -> None:
        """Returns -1 when traveling down (target < src)."""
        call = Call(call_id=7, time=0.0, src=8, target=1)
        self.assertEqual(call.direction(), -1)

    def test_waiting_time_before_and_after_pickup(self) -> None:
        """Returns None before pickup, and pickup_time - time once picked up."""
        call = Call(call_id=8, time=12.5, src=0, target=6)
        self.assertIsNone(call.waiting_time())

        call.pickup_time = 20.0
        self.assertAlmostEqual(call.waiting_time(), 7.5)

    def test_total_time_before_and_after_arrival(self) -> None:
        """Returns None before arrival, and arrival_time - time once arrived."""
        call = Call(call_id=9, time=12.5, src=0, target=6)
        self.assertIsNone(call.total_time())

        call.arrival_time = 35.25
        self.assertAlmostEqual(call.total_time(), 22.75)

    def test_to_dict_initial_and_completed_json_serializable(self) -> None:
        """Serializes Call fields (including direction) to a JSON-safe dict before and after completion."""
        call = Call(call_id=10, time=4.0, src=7, target=2)

        initial_dict = call.to_dict()
        self.assertEqual(
            initial_dict,
            {
                "call_id": 10,
                "time": 4.0,
                "src": 7,
                "target": 2,
                "direction": -1,
                "assigned_elevator": None,
                "pickup_time": None,
                "arrival_time": None,
            },
        )
        self.assertEqual(json.loads(json.dumps(initial_dict)), initial_dict)

        call.assigned_elevator = 1
        call.pickup_time = 9.5
        call.arrival_time = 18.0

        completed_dict = call.to_dict()
        self.assertEqual(
            completed_dict,
            {
                "call_id": 10,
                "time": 4.0,
                "src": 7,
                "target": 2,
                "direction": -1,
                "assigned_elevator": 1,
                "pickup_time": 9.5,
                "arrival_time": 18.0,
            },
        )
        self.assertEqual(json.loads(json.dumps(completed_dict)), completed_dict)

    def test_repr_contains_key_fields(self) -> None:
        """Includes call_id, src, target, and assigned_elevator in repr() for debugging."""
        call = Call(call_id=11, time=3.0, src=1, target=4)
        text = repr(call)

        self.assertIn("call_id=11", text)
        self.assertIn("src=1", text)
        self.assertIn("target=4", text)
        self.assertIn("assigned_elevator=None", text)


if __name__ == "__main__":
    unittest.main()

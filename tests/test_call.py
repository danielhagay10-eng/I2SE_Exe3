import json
import math
import unittest

from simulator.call import Call


class TestCall(unittest.TestCase):
    """Unit tests for simulator.call.Call aligned with the shared JSON contract."""

    def test_init_valid_call_defaults(self) -> None:
        """Valid Call stores input fields (time_s as float) and initializes tracking fields to None."""
        call = Call(request_id="R1", time_s=10, src=0, dst=5)

        self.assertEqual(call.request_id, "R1")
        self.assertIsInstance(call.time_s, float)
        self.assertEqual(call.time_s, 10.0)
        self.assertEqual(call.src, 0)
        self.assertEqual(call.dst, 5)
        self.assertIsNone(call.assigned_elevator)
        self.assertIsNone(call.pickup_time)
        self.assertIsNone(call.arrival_time)

    def test_init_negative_floors_allowed(self) -> None:
        """Supports negative (basement) origin and destination floors."""
        call_up = Call(request_id="R2", time_s=1.5, src=-2, dst=3)
        call_down = Call(request_id="R3", time_s=2.5, src=1, dst=-1)

        self.assertEqual(call_up.src, -2)
        self.assertEqual(call_up.dst, 3)
        self.assertEqual(call_down.src, 1)
        self.assertEqual(call_down.dst, -1)

    def test_init_zero_time_allowed(self) -> None:
        """Allows a call created at exact simulation start (time_s == 0)."""
        call = Call(request_id="R0", time_s=0, src=0, dst=1)
        self.assertEqual(call.time_s, 0.0)

    def test_init_empty_or_non_string_request_id_raises(self) -> None:
        """Rejects empty strings or non-string request_id values per contract schema."""
        with self.assertRaises(ValueError):
            Call(request_id="", time_s=0.0, src=0, dst=1)
        with self.assertRaises(ValueError):
            Call(request_id=123, time_s=0.0, src=0, dst=1)  # type: ignore[arg-type]

    def test_init_same_src_and_dst_raises(self) -> None:
        """Rejects a call whose origin floor equals its destination floor (src == dst)."""
        with self.assertRaises(ValueError):
            Call(request_id="R4", time_s=5.0, src=3, dst=3)

    def test_init_negative_or_invalid_time_raises(self) -> None:
        """Rejects negative, boolean, or non-finite time_s values."""
        for bad_time in (-0.1, True, math.nan, math.inf):
            with self.assertRaises(ValueError):
                Call(request_id="R5", time_s=bad_time, src=0, dst=4)

    def test_init_non_integer_floors_raises(self) -> None:
        """Rejects non-integer (float or bool) floor indices."""
        with self.assertRaises(ValueError):
            Call(request_id="R6", time_s=1.0, src=1.5, dst=4)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            Call(request_id="R7", time_s=1.0, src=0, dst=True)

    def test_from_request_dict_valid(self) -> None:
        """Parses a valid contract Request dictionary into a Call instance."""
        payload = {"request_id": "R10", "time_s": 3.1, "src": 0, "dst": 7}
        call = Call.from_request_dict(payload)

        self.assertEqual(call.request_id, "R10")
        self.assertAlmostEqual(call.time_s, 3.1)
        self.assertEqual(call.src, 0)
        self.assertEqual(call.dst, 7)

    def test_from_request_dict_extra_key_raises(self) -> None:
        """Rejects Request payloads with extra keys (enforces additionalProperties: false)."""
        payload = {
            "request_id": "R11",
            "time_s": 3.1,
            "src": 0,
            "dst": 7,
            "priority": "high",
        }
        with self.assertRaises(ValueError):
            Call.from_request_dict(payload)

    def test_from_request_dict_missing_key_raises(self) -> None:
        """Rejects Request payloads missing any required schema key."""
        payload = {"request_id": "R12", "time_s": 3.1, "src": 0}
        with self.assertRaises(ValueError):
            Call.from_request_dict(payload)

    def test_direction_up(self) -> None:
        """Returns 1 when traveling up (dst > src)."""
        call = Call(request_id="R13", time_s=0.0, src=2, dst=9)
        self.assertEqual(call.direction(), 1)

    def test_direction_down(self) -> None:
        """Returns -1 when traveling down (dst < src)."""
        call = Call(request_id="R14", time_s=0.0, src=8, dst=1)
        self.assertEqual(call.direction(), -1)

    def test_waiting_time_before_and_after_pickup(self) -> None:
        """Returns None before pickup, and pickup_time - time_s once picked up."""
        call = Call(request_id="R15", time_s=12.5, src=0, dst=6)
        self.assertIsNone(call.waiting_time())

        call.pickup_time = 20.0
        self.assertAlmostEqual(call.waiting_time(), 7.5)

    def test_ride_time_before_and_after_completion(self) -> None:
        """Returns None until both pickup and arrival are set, then arrival_time - pickup_time."""
        call = Call(request_id="R16", time_s=3.1, src=0, dst=7)
        self.assertIsNone(call.ride_time())

        call.pickup_time = 5.1
        self.assertIsNone(call.ride_time())

        call.arrival_time = 22.22
        self.assertAlmostEqual(call.ride_time(), 17.12)

    def test_total_time_before_and_after_arrival(self) -> None:
        """Returns None before arrival, and arrival_time - time_s once arrived."""
        call = Call(request_id="R17", time_s=3.1, src=0, dst=7)
        self.assertIsNone(call.total_time())

        call.arrival_time = 22.22
        self.assertAlmostEqual(call.total_time(), 19.12)

    def test_to_request_dict_strict_contract_schema(self) -> None:
        """Serializes strictly to contract Request keys with no extra fields and valid JSON."""
        call = Call(request_id="R18", time_s=9.85, src=0, dst=12)
        call.assigned_elevator = "E1"

        req_dict = call.to_request_dict()
        self.assertEqual(
            req_dict,
            {"request_id": "R18", "time_s": 9.85, "src": 0, "dst": 12},
        )
        self.assertEqual(json.loads(json.dumps(req_dict)), req_dict)

    def test_to_response_dict_unassigned_raises_and_assigned_strict_schema(self) -> None:
        """Raises ValueError before assignment; emits strict contract Response dict after."""
        call = Call(request_id="R19", time_s=4.0, src=0, dst=10)
        with self.assertRaises(ValueError):
            call.to_response_dict()

        call.assigned_elevator = "E2"
        resp_dict = call.to_response_dict()
        self.assertEqual(resp_dict, {"request_id": "R19", "elevator_id": "E2"})
        self.assertEqual(json.loads(json.dumps(resp_dict)), resp_dict)

    def test_to_dict_internal_representation_json_serializable(self) -> None:
        """Serializes full internal Call state (including direction and timestamps) to JSON."""
        call = Call(request_id="R20", time_s=4.0, src=7, dst=2)
        call.assigned_elevator = "E1"
        call.pickup_time = 9.5
        call.arrival_time = 18.0

        data = call.to_dict()
        self.assertEqual(
            data,
            {
                "request_id": "R20",
                "time_s": 4.0,
                "src": 7,
                "dst": 2,
                "direction": -1,
                "assigned_elevator": "E1",
                "pickup_time": 9.5,
                "arrival_time": 18.0,
            },
        )
        self.assertEqual(json.loads(json.dumps(data)), data)

    def test_repr_contains_key_fields(self) -> None:
        """Includes request_id, src, dst, and assigned_elevator in repr() for debugging."""
        call = Call(request_id="R21", time_s=3.0, src=1, dst=4)
        text = repr(call)

        self.assertIn("request_id='R21'", text)
        self.assertIn("src=1", text)
        self.assertIn("dst=4", text)
        self.assertIn("assigned_elevator=None", text)


if __name__ == "__main__":
    unittest.main()

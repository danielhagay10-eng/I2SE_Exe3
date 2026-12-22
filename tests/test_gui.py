import contextlib
import io
import math
import unittest
from pathlib import Path

from main import main
from simulator.allocator import ElevatorAllocator
from simulator.building import Building
from simulator.call import Call
from simulator.gui import (
    PassengerTransfer,
    PlaybackController,
    describe_event_hebrew,
)
from simulator.request_generator import RequestGenerator
from simulator.simulation_engine import SimulationEngine


class TestPlaybackControllerAndGUI(unittest.TestCase):
    """Unit tests for simulator.gui.PlaybackController (exact time-ratio speed scaling)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.config_path = (
            Path(__file__).resolve().parent.parent / "data" / "building_config.json"
        )

    def _make_engine_factory(self, calls_template: list[Call], dt: float = 0.1):
        """Return a factory creating fresh SimulationEngine instances for deterministic replays."""
        def factory() -> SimulationEngine:
            building = Building.from_json(self.config_path)
            calls = [Call(c.request_id, c.time_s, c.src, c.dst) for c in calls_template]
            return SimulationEngine(building, ElevatorAllocator(mode="LOCAL"), calls, dt=dt)

        return factory

    def test_speed_multiplier_validation(self) -> None:
        """Accepts speeds in [0.25, 50.0] and rejects out-of-range or non-numeric values."""
        calls = [Call("R1", 0.0, 0, 10)]
        ctrl = PlaybackController(self._make_engine_factory(calls), initial_speed=1.0)

        for valid in (0.25, 0.5, 1.0, 5.0, 25.0, 50.0):
            self.assertEqual(ctrl.set_speed(valid), valid)

        for invalid in (0.0, -1.0, 0.1, 50.5, True, math.nan, math.inf):
            with self.assertRaises(ValueError):
                ctrl.set_speed(invalid)

    def test_advance_real_time_preserves_exact_wall_to_sim_ratio(self) -> None:
        """Advances virtual simulation time by exactly speed_multiplier * real_dt_s (0 when paused)."""
        calls = [Call("R1", 20.0, 0, 10)]  # Keeps simulation running past 20s

        # 1. Paused: zero advancement
        ctrl_paused = PlaybackController(self._make_engine_factory(calls), initial_speed=5.0)
        ctrl_paused.advance_real_time(0.2)
        self.assertEqual(ctrl_paused.engine.current_time, 0.0)

        # 2. Check exact ratio for 0.5x, 1.0x, and 5.0x over 1.0 real second (10 frames of 0.1s)
        for mult in (0.5, 1.0, 5.0):
            ctrl = PlaybackController(self._make_engine_factory(calls), initial_speed=mult)
            ctrl.play()
            for _ in range(10):
                ctrl.advance_real_time(0.1)
            self.assertAlmostEqual(ctrl.engine.current_time, mult * 1.0, places=6)

    def test_different_playback_speeds_produce_identical_simulation_results(self) -> None:
        """Proves exact time-ratio invariance: headless, 1x, and dynamic 0.5x->10x->50x yield identical output."""
        base_building = Building.from_json(self.config_path)
        calls_template = RequestGenerator(base_building).generate(
            num_calls=12, duration=60.0, profile="UP_PEAK"
        )
        factory = self._make_engine_factory(calls_template, dt=0.1)

        # Reference: headless SimulationEngine.run()
        headless_engine = factory()
        headless_metrics = headless_engine.run()

        # Run A: PlaybackController at constant 1.0x
        ctrl_1x = PlaybackController(factory, initial_speed=1.0)
        ctrl_1x.play()
        while ctrl_1x.is_playing:
            ctrl_1x.advance_real_time(0.1)

        # Run B: PlaybackController switching speed dynamically mid-run (0.5x -> 10x -> 50x)
        ctrl_dynamic = PlaybackController(factory, initial_speed=0.5)
        ctrl_dynamic.play()
        frame = 0
        while ctrl_dynamic.is_playing:
            if frame == 20:
                ctrl_dynamic.set_speed(10.0)
            elif frame == 60:
                ctrl_dynamic.set_speed(50.0)
            ctrl_dynamic.advance_real_time(0.05)
            frame += 1

        self.assertEqual(ctrl_1x.engine.output_records, headless_engine.output_records)
        self.assertEqual(ctrl_dynamic.engine.output_records, headless_engine.output_records)
        self.assertEqual(
            ctrl_1x.engine.get_metrics()["total_system_time_s"],
            headless_metrics["total_system_time_s"],
        )
        self.assertEqual(
            ctrl_dynamic.engine.get_metrics()["total_system_time_s"],
            headless_metrics["total_system_time_s"],
        )

    def test_step_single_and_reset_reproducible(self) -> None:
        """step_single() pauses and steps one dt; reset() restores t=0.0 cleanly for exact replay."""
        calls = [Call("R1", 0.0, 0, 5)]
        ctrl = PlaybackController(self._make_engine_factory(calls, dt=0.1), initial_speed=2.0)

        ctrl.play()
        self.assertTrue(ctrl.is_playing)

        ctrl.step_single()
        self.assertFalse(ctrl.is_playing)
        self.assertAlmostEqual(ctrl.engine.current_time, 0.1, places=6)
        self.assertGreaterEqual(len(ctrl.recent_events), 1)

        ctrl.reset()
        self.assertFalse(ctrl.is_playing)
        self.assertEqual(ctrl.engine.current_time, 0.0)
        self.assertEqual(ctrl.recent_events, [])
        self.assertEqual(ctrl.engine.output_records, [])

    def test_waiting_calls_by_floor_updates_during_playback(self) -> None:
        """Tracks waiting passengers on src between ASSIGN and PICKUP for live canvas rendering."""
        calls = [Call("R1", 0.0, 0, 5)]
        ctrl = PlaybackController(self._make_engine_factory(calls, dt=0.1), initial_speed=1.0)

        # After 1 tick (t=0.1): R1 is assigned at floor 0, doors still opening -> waiting on floor 0
        ctrl.step_single()
        waiting = ctrl.engine.get_waiting_calls_by_floor()
        self.assertIn(0, waiting)
        self.assertEqual([c.request_id for c in waiting[0]], ["R1"])

        # Advance 5.0s (past E1 door_open_s = 2.0s) -> R1 has boarded, no longer waiting
        ctrl.play()
        for _ in range(50):
            ctrl.advance_real_time(0.1)
        self.assertEqual(ctrl.engine.get_waiting_calls_by_floor(), {})

    def test_advance_real_time_negative_raises(self) -> None:
        """Rejects negative or non-finite real_dt_s values."""
        ctrl = PlaybackController(self._make_engine_factory([Call("R1", 0.0, 0, 5)]))
        with self.assertRaises(ValueError):
            ctrl.advance_real_time(-0.05)

    def test_main_gui_conflict_with_generate_only_returns_error(self) -> None:
        """main.py returns exit code 1 cleanly if --gui is combined with --generate-only."""
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = main(
                ["--config", str(self.config_path), "--gui", "--generate-only"]
            )
        self.assertEqual(code, 1)

    def test_passenger_transfers_spawn_on_pickup_and_dropoff_and_prune(self) -> None:
        """Spawns IN/OUT walking transfer animations on PICKUP/DROPOFF and prunes them after duration."""
        calls = [Call("R1", 0.0, 0, 5)]
        ctrl = PlaybackController(self._make_engine_factory(calls, dt=0.1), initial_speed=1.0)

        seen_directions: set[str] = set()
        ctrl.play()
        while ctrl.is_playing:
            ctrl.advance_real_time(0.1)
            for tr in ctrl.active_transfers:
                seen_directions.add(tr.direction)
                prog = tr.progress(ctrl.engine.current_time)
                self.assertGreaterEqual(prog, 0.0)
                self.assertLessEqual(prog, 1.0)

        self.assertEqual(seen_directions, {"IN", "OUT"})
        self.assertIn("הסתיימה", ctrl.last_action_hebrew)

        # Direct unit check of PassengerTransfer bounds
        sample_tr = PassengerTransfer("R1", "E1", 0, "IN", start_time_s=2.0, duration_s=2.0, dst=5)
        self.assertAlmostEqual(sample_tr.progress(2.0), 0.0)
        self.assertAlmostEqual(sample_tr.progress(3.0), 0.5)
        self.assertAlmostEqual(sample_tr.progress(5.0), 1.0)
        self.assertTrue(sample_tr.is_active(3.0))
        self.assertFalse(sample_tr.is_active(4.5))

    def test_describe_event_hebrew_for_all_event_types(self) -> None:
        """Formats clear Hebrew status messages for ASSIGN, PICKUP, and DROPOFF events."""
        assign_msg = describe_event_hebrew(
            {"request_id": "R1", "elevator_id": "E2", "src": 0, "dst": 15, "floor": 0, "event": "ASSIGN"}
        )
        pickup_msg = describe_event_hebrew(
            {"request_id": "R1", "elevator_id": "E2", "src": 0, "dst": 15, "floor": 0, "event": "PICKUP"}
        )
        dropoff_msg = describe_event_hebrew(
            {"request_id": "R1", "elevator_id": "E2", "src": 0, "dst": 15, "floor": 15, "event": "DROPOFF"}
        )

        self.assertIn("הקצאה", assign_msg)
        self.assertIn("E2", assign_msg)
        self.assertIn("כניסת נוסע", pickup_msg)
        self.assertIn("יציאת נוסע", dropoff_msg)

    def test_advance_real_time_wall_time_budget_prevents_freeze(self) -> None:
        """Respects max_wall_time_s cap per GUI frame while still producing exact deterministic output."""
        building_ref = Building.from_json(self.config_path)
        calls_src = RequestGenerator(building_ref, seed=42).generate(10, 60.0, "UP_PEAK")

        # Reference unthrottled run
        ref_ctrl = PlaybackController(
            self._make_engine_factory(calls_src, dt=0.1), initial_speed=25.0
        )
        ref_ctrl.play()
        while ref_ctrl.is_playing:
            ref_ctrl.advance_real_time(0.05)

        # Budget-capped run (tiny wall budget forces multiple UI frames, zero freeze)
        budget_ctrl = PlaybackController(
            self._make_engine_factory(calls_src, dt=0.1), initial_speed=25.0
        )
        budget_ctrl.play()
        frames = 0
        while budget_ctrl.is_playing:
            budget_ctrl.advance_real_time(0.05, max_wall_time_s=0.0001)
            frames += 1

        self.assertGreater(frames, 10)
        self.assertEqual(budget_ctrl.engine.output_records, ref_ctrl.engine.output_records)


if __name__ == "__main__":
    unittest.main()

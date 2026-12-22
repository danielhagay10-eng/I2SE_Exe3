import contextlib
import csv
import io
import tempfile
import unittest
from pathlib import Path

from main import main


class TestMainCLI(unittest.TestCase):
    """End-to-end CLI tests for main.py."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.config_path = (
            Path(__file__).resolve().parent.parent / "data" / "building_config.json"
        )

    def test_main_end_to_end_generate_and_simulate(self) -> None:
        """Runs full CLI pipeline: generates requests.csv, simulates, exports output.csv, prints report."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            req_path = tmp / "requests.csv"
            out_path = tmp / "output.csv"

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(
                    [
                        "--config",
                        str(self.config_path),
                        "--num-calls",
                        "10",
                        "--duration",
                        "60",
                        "--profile",
                        "UP_PEAK",
                        "--save-requests",
                        str(req_path),
                        "--output",
                        str(out_path),
                    ]
                )

            self.assertEqual(exit_code, 0)
            self.assertTrue(req_path.is_file())
            self.assertTrue(out_path.is_file())

            with req_path.open("r", encoding="utf-8", newline="") as handle:
                req_rows = list(csv.reader(handle))
            self.assertEqual(req_rows[0], ["request_id", "time_s", "src", "dst"])
            self.assertEqual(len(req_rows) - 1, 10)

            with out_path.open("r", encoding="utf-8", newline="") as handle:
                out_rows = list(csv.reader(handle))
            self.assertEqual(
                out_rows[0],
                ["request_id", "time_s", "src", "dst", "elevator_id", "event", "floor"],
            )
            self.assertEqual(len(out_rows) - 1, 30)
            self.assertIn("Smart Elevator Simulation Complete", stdout.getvalue())

    def test_main_generate_only_creates_requests_without_output(self) -> None:
        """Runs --generate-only to export requests.csv without creating output.csv."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            req_path = tmp / "only_requests.csv"
            out_path = tmp / "should_not_exist.csv"

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(
                    [
                        "--config",
                        str(self.config_path),
                        "--generate-only",
                        "--num-calls",
                        "8",
                        "--duration",
                        "40",
                        "--save-requests",
                        str(req_path),
                        "--output",
                        str(out_path),
                    ]
                )

            self.assertEqual(exit_code, 0)
            self.assertTrue(req_path.is_file())
            self.assertFalse(out_path.exists())
            self.assertIn("Generated 8 requests", stdout.getvalue())

    def test_main_with_existing_requests_csv(self) -> None:
        """Loads an existing contract requests.csv via --requests and exports matching output.csv."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            req_path = tmp / "input_requests.csv"
            out_path = tmp / "sim_output.csv"
            req_path.write_text(
                "request_id,time_s,src,dst\nR1,1.00,0,10\nR2,5.50,15,0\n",
                encoding="utf-8",
            )

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(
                    [
                        "--config",
                        str(self.config_path),
                        "--requests",
                        str(req_path),
                        "--output",
                        str(out_path),
                    ]
                )

            self.assertEqual(exit_code, 0)
            self.assertTrue(out_path.is_file())

            with out_path.open("r", encoding="utf-8", newline="") as handle:
                out_rows = list(csv.reader(handle))
            self.assertEqual(len(out_rows) - 1, 6)
            self.assertIn("loaded from", stdout.getvalue())

    def test_main_invalid_flags_and_missing_config_return_nonzero(self) -> None:
        """Returns exit code 1 cleanly for missing config, conflicting flags, or missing ESP32 endpoint."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            req_path = tmp / "req.csv"
            req_path.write_text("request_id,time_s,src,dst\nR1,0.00,0,5\n", encoding="utf-8")

            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code_missing = main(["--config", str(tmp / "nope.json")])
                code_conflict = main(
                    [
                        "--config",
                        str(self.config_path),
                        "--generate-only",
                        "--requests",
                        str(req_path),
                    ]
                )
                code_esp32 = main(
                    [
                        "--config",
                        str(self.config_path),
                        "--requests",
                        str(req_path),
                        "--output",
                        str(tmp / "out.csv"),
                        "--mode",
                        "ESP32",
                    ]
                )

            self.assertEqual(code_missing, 1)
            self.assertEqual(code_conflict, 1)
            self.assertEqual(code_esp32, 1)

    def test_main_custom_floors_and_elevators_cli(self) -> None:
        """Runs dynamically generated custom tower via --floors and --elevators CLI flags."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            req_path = tmp / "custom_req.csv"
            out_path = tmp / "custom_out.csv"

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                exit_code = main(
                    [
                        "--floors",
                        "30",
                        "--elevators",
                        "4",
                        "--num-calls",
                        "12",
                        "--duration",
                        "50",
                        "--save-requests",
                        str(req_path),
                        "--output",
                        str(out_path),
                    ]
                )

            self.assertEqual(exit_code, 0)
            self.assertTrue(out_path.is_file())
            report = stdout.getvalue()
            self.assertIn("30 floors", report)
            self.assertIn("E1, E2, E3, E4", report)

    def test_main_floors_and_config_conflict_returns_error(self) -> None:
        """Returns exit code 1 cleanly when --config is combined with --floors/--elevators."""
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = main(["--config", str(self.config_path), "--floors", "50", "--elevators", "4"])
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()

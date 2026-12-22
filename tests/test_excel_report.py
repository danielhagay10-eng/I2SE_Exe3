"""Unit and integration tests for per-elevator Excel (.xlsx) reporting (`simulator/excel_report.py`)."""

from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from main import main
from simulator import (
    Building,
    Call,
    ElevatorAllocator,
    RequestGenerator,
    SimulationEngine,
    build_elevator_activity_rows,
    export_excel_report,
)


class TestExcelReport(unittest.TestCase):
    """Tests for per-elevator activity tracking and pure-Python OpenXML .xlsx export."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.config_path = (
            Path(__file__).resolve().parent.parent / "data" / "building_config.json"
        )

    def test_build_elevator_activity_rows_tracks_inside_and_waiting_counts(self) -> None:
        """Tracks exact onboard passenger count and floor waiting count across ASSIGN/PICKUP/DROPOFF."""
        building = Building(
            {
                "seed": 1,
                "building": {
                    "name": "Report Test",
                    "floors": {"min": 0, "max": 10},
                    "elevators": [
                        {
                            "id": "E1",
                            "floors": {"min": 0, "max": 10},
                            "initial_floor": 0,
                            "max_persons": 5,
                            "door_open_s": 1.0,
                            "door_close_s": 1.0,
                            "max_speed_floors_per_s": 2.0,
                            "acceleration_floors_per_s2": 1.0,
                            "boarding_time_s": {"mean": 1.0, "std": 0.0, "min": 0.3},
                        }
                    ],
                },
            }
        )
        calls = [Call("R1", 0.0, 0, 5), Call("R2", 0.0, 0, 8)]
        engine = SimulationEngine(building, ElevatorAllocator("LOCAL"), calls, dt=0.1)
        engine.run()

        all_rows, by_el, summary = build_elevator_activity_rows(building, engine.output_records)
        self.assertEqual(len(all_rows), 6)
        self.assertEqual(len(by_el["E1"]), 6)
        self.assertEqual(len(summary), 2)  # E1 + building total row

        # After both ASSIGNs at floor 0: 2 waiting on floor 0, 0 inside
        assigns = [r for r in by_el["E1"] if r["event"] == "ASSIGN"]
        self.assertEqual([r["waiting_on_floor"] for r in assigns], [1, 2])
        self.assertEqual([r["persons_inside"] for r in assigns], [0, 0])

        # During PICKUPs at floor 0: inside climbs 1 -> 2, waiting drops 1 -> 0
        pickups = [r for r in by_el["E1"] if r["event"] == "PICKUP"]
        self.assertEqual([r["persons_inside"] for r in pickups], [1, 2])
        self.assertEqual([r["waiting_on_floor"] for r in pickups], [1, 0])
        self.assertIn("אספה אדם", pickups[0]["description_he"])

        # During DROPOFFs at floors 5 and 8: inside drops 1 -> 0
        dropoffs = [r for r in by_el["E1"] if r["event"] == "DROPOFF"]
        self.assertEqual([r["persons_inside"] for r in dropoffs], [1, 0])
        self.assertIn("הורידה אדם", dropoffs[0]["description_he"])

        # Summary row verifies peak occupancy == 2
        self.assertEqual(summary[0]["elevator_id"], "E1")
        self.assertEqual(summary[0]["peak_persons"], 2)
        self.assertEqual(summary[0]["pickups_count"], 2)
        self.assertEqual(summary[0]["dropoffs_count"], 2)

    def test_export_excel_report_produces_valid_multisheet_xlsx(self) -> None:
        """Generates a valid OpenXML .xlsx ZIP with RTL summary, full log, and per-elevator tabs."""
        building = Building.from_json(self.config_path)
        calls = RequestGenerator(building, seed=42).generate(12, 90.0, "UP_PEAK")
        engine = SimulationEngine(building, ElevatorAllocator("LOCAL"), calls, dt=0.1)
        engine.run()

        with tempfile.TemporaryDirectory() as tmp_dir:
            dest = Path(tmp_dir) / "ariel_report.xlsx"
            saved = engine.export_excel_report(dest)
            self.assertEqual(saved, dest)
            self.assertTrue(saved.is_file())

            with zipfile.ZipFile(saved, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("[Content_Types].xml", names)
                self.assertIn("_rels/.rels", names)
                self.assertIn("xl/workbook.xml", names)
                self.assertIn("xl/styles.xml", names)

                # Parse workbook.xml to verify sheet names (Summary + Full + E1 + E2 = 4 sheets)
                wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
                ns = {"main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
                sheet_names = [
                    el.attrib["name"] for el in wb_root.findall(".//main:sheet", ns)
                ]
                self.assertEqual(
                    sheet_names, ["סיכום מעליות", "יומן מלא", "מעלית E1", "מעלית E2"]
                )

                # Verify every worksheet is well-formed XML with RTL enabled
                for idx in range(1, 5):
                    sheet_xml = zf.read(f"xl/worksheets/sheet{idx}.xml")
                    root = ET.fromstring(sheet_xml)
                    view = root.find(".//main:sheetView", ns)
                    self.assertIsNotNone(view)
                    assert view is not None
                    self.assertEqual(view.attrib.get("rightToLeft"), "1")

    def test_main_cli_export_excel_flag(self) -> None:
        """Supports --export-excel in main.py CLI and writes a valid .xlsx workbook."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            req_path = tmp / "req.csv"
            out_path = tmp / "out.csv"
            xlsx_path = tmp / "report.xlsx"

            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = main(
                    [
                        "--config",
                        str(self.config_path),
                        "--num-calls",
                        "6",
                        "--duration",
                        "40",
                        "--save-requests",
                        str(req_path),
                        "--output",
                        str(out_path),
                        "--export-excel",
                        str(xlsx_path),
                    ]
                )

            self.assertEqual(code, 0)
            self.assertTrue(xlsx_path.is_file())
            self.assertTrue(zipfile.is_zipfile(xlsx_path))
            self.assertIn("Exported per-elevator Excel report", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()

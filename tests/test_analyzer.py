"""Unit and regression tests for analyzer.py (Thermal-Clamp Profiler)."""

from __future__ import annotations

import ast
import csv
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import analyzer

REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE_CSV = REPO_ROOT / "telemetry_baseline.csv"


def _make_series(points: list[tuple[int, float, int, int]], start_hhmmss: str = "10:00:00") -> list[dict]:
    """Build canonical sample dicts from (elapsed_s, temp_c, voltage_mv, amperage_ma)."""
    base = datetime.strptime(start_hhmmss, "%H:%M:%S")
    rows = []
    for elapsed_s, temp_c, mv, ma in points:
        ts = (base + timedelta(seconds=elapsed_s)).strftime("%H:%M:%S")
        rows.append(
            {
                "timestamp": ts,
                "temp_c": temp_c,
                "voltage_mv": mv,
                "amperage_ma": ma,
                "power_w": analyzer.compute_power_w(mv, ma),
                "soc_pct": 90,
                "charging": False,
            }
        )
    return rows


class TestArchitecturalInvariants(unittest.TestCase):
    def test_analyzer_has_zero_forbidden_imports(self) -> None:
        source = (REPO_ROOT / "analyzer.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])

        forbidden = {"pymobiledevice3", "http", "urllib", "socket", "subprocess", "os", "pathlib"}
        self.assertEqual(imported & forbidden, set())


class TestNormalizationEdgeCases(unittest.TestCase):
    def test_centidegree_temperature_normalization(self) -> None:
        self.assertEqual(analyzer.normalize_temp_c(3719), 37.19)
        self.assertEqual(analyzer.normalize_temp_c(4059), 40.59)
        self.assertEqual(analyzer.normalize_temp_c("3689"), 36.89)
        # Values <= 100 are already in degrees Celsius
        self.assertEqual(analyzer.normalize_temp_c(37.19), 37.19)
        self.assertEqual(analyzer.normalize_temp_c(100.0), 100.0)
        self.assertEqual(analyzer.normalize_temp_c(101), 1.01)
        self.assertEqual(analyzer.normalize_temp_c(0), 0.0)

    def test_unsigned_64bit_current_wraparound(self) -> None:
        self.assertEqual(analyzer.normalize_amperage_ma(2**64 - 243), -243)
        self.assertEqual(analyzer.normalize_amperage_ma(str(2**64 - 243)), -243)
        self.assertEqual(analyzer.normalize_amperage_ma(2**64 - 271), -271)
        self.assertEqual(analyzer.normalize_amperage_ma(2**64 - 1), -1)
        self.assertEqual(analyzer.normalize_amperage_ma(2**63 + 1), -(2**63 - 1))
        # Boundary: strictly > 2**63 wraps
        self.assertEqual(analyzer.normalize_amperage_ma(2**63), 2**63)
        # Normal positive, zero, and already-signed negative currents pass unchanged
        self.assertEqual(analyzer.normalize_amperage_ma(0), 0)
        self.assertEqual(analyzer.normalize_amperage_ma(1), 1)
        self.assertEqual(analyzer.normalize_amperage_ma(850), 850)
        self.assertEqual(analyzer.normalize_amperage_ma(-271), -271)

    def test_normalize_battery_reading_end_to_end(self) -> None:
        raw = {
            "Temperature": 4019,
            "Voltage": 4279,
            "InstantAmperage": 2**64 - 271,
            "CurrentCapacity": 95,
            "IsCharging": False,
        }
        row = analyzer.normalize_battery_reading(raw, timestamp="07:06:46")
        self.assertEqual(row["timestamp"], "07:06:46")
        self.assertEqual(row["temp_c"], 40.19)
        self.assertEqual(row["voltage_mv"], 4279)
        self.assertEqual(row["amperage_ma"], -271)
        self.assertEqual(row["power_w"], 1.16)
        self.assertEqual(row["soc_pct"], 95)
        self.assertFalse(row["charging"])


class TestBaselineRegression(unittest.TestCase):
    def test_telemetry_baseline_regression(self) -> None:
        """Mandatory regression check calibrated against telemetry_baseline.csv (agents.md)."""
        with BASELINE_CSV.open("r", newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))

        report = analyzer.analyze_samples(rows)

        # Duration = 1131 seconds (18m 51s)
        self.assertEqual(report["duration_s"], 1131)
        self.assertEqual(report["duration_formatted"], "18m 51s")
        self.assertEqual(report["sample_count"], 378)
        self.assertEqual(report["sensor_update_count"], 50)

        # Peak temp = 40.59 °C
        self.assertEqual(report["peak_temp_c"], 40.59)
        self.assertEqual(report["temp"]["start_c"], 37.19)
        self.assertEqual(report["temp"]["min_c"], 36.89)
        self.assertEqual(report["temp"]["end_c"], 40.29)

        # Clamp detected = True, timestamp between 13.5 and 14.5 minutes (07:08:00-07:09:30)
        self.assertTrue(report["clamp_detected"])
        self.assertEqual(report["clamp_status"], "CLAMPED")
        self.assertGreaterEqual(report["clamp_elapsed_min"], 13.5)
        self.assertLessEqual(report["clamp_elapsed_min"], 14.5)
        self.assertGreaterEqual(report["clamp_timestamp"], "07:08:00")
        self.assertLessEqual(report["clamp_timestamp"], "07:09:30")
        self.assertEqual(report["clamp_timestamp"], "07:08:44")
        self.assertEqual(report["clamp"]["elapsed_formatted"], "13m 53s")
        self.assertEqual(report["clamp"]["temp_c"], 40.59)

        # Voltage sag detected = False (min voltage 4279 mV >= 3600 mV)
        self.assertFalse(report["voltage_sag_detected"])
        self.assertEqual(report["min_voltage_mv"], 4279)
        self.assertGreaterEqual(report["min_voltage_mv"], 3600)
        self.assertEqual(report["voltage_health"], "OK")

        # Power & time-to-throttle
        self.assertEqual(report["power"]["peak_discharge_ma"], -271)
        self.assertEqual(report["power"]["peak_discharge_w"], 1.16)
        self.assertEqual(report["time_to_throttle"], "CLAMPED")


class TestSyntheticScenarios(unittest.TestCase):
    def test_cool_stable_run_no_clamp(self) -> None:
        # Cool phone warming slightly early, then running stable/cooling around 35.8-36.2 °C
        pts = [
            (0, 35.0, 4290, -180),
            (30, 35.5, 4288, -140),
            (60, 35.9, 4292, -90),
            (90, 36.2, 4296, 0),
            (120, 36.2, 4296, 1),
            (150, 36.2, 4296, 0),
            (180, 36.1, 4296, 1),
            (210, 36.0, 4296, 0),
            (240, 35.9, 4296, 0),
            (270, 35.8, 4296, 0),
            (300, 35.8, 4296, 0),
        ]
        report = analyzer.analyze_samples(_make_series(pts))
        self.assertFalse(report["clamp_detected"])
        self.assertEqual(report["clamp_status"], "OK")
        self.assertFalse(report["voltage_sag_detected"])
        self.assertEqual(report["voltage_health"], "OK")
        self.assertIsNone(report["time_to_throttle"])
        self.assertEqual(report["throttle_prediction"]["display"], "STABLE")

    def test_voltage_sag_below_3600mv_flagged(self) -> None:
        pts = [
            (0, 34.0, 3820, -250),
            (20, 34.5, 3710, -450),
            (40, 35.0, 3540, -680),  # < 3600 mV sag!
            (60, 35.2, 3660, -320),
        ]
        report = analyzer.analyze_samples(_make_series(pts))
        self.assertTrue(report["voltage_sag_detected"])
        self.assertEqual(report["voltage_health"], "SAG")
        self.assertEqual(report["min_voltage_mv"], 3540)
        self.assertGreaterEqual(len(report["voltage"]["sag_events"]), 1)

    def test_voltage_sag_250mv_drop_under_load_flagged(self) -> None:
        pts = [
            (0, 35.0, 4180, 0),
            (20, 35.2, 4160, -10),
            (40, 35.5, 3900, -520),  # 280 mV drop under load (>= 250 mV)
            (60, 35.6, 4050, -50),
        ]
        report = analyzer.analyze_samples(_make_series(pts))
        self.assertTrue(report["voltage_sag_detected"])
        self.assertEqual(report["voltage_health"], "SAG")
        self.assertGreaterEqual(report["voltage"]["max_load_drop_mv"], 250)

    def test_time_to_throttle_countdown_math(self) -> None:
        # Linear heating: 36.5 °C at t=0 -> 38.5 °C at t=300s (5 min) => exact +0.400 °C/min
        pts = [
            (0, 36.5, 4295, -120),
            (60, 36.9, 4295, -120),
            (120, 37.3, 4295, -120),
            (180, 37.7, 4295, -120),
            (240, 38.1, 4295, -120),
            (300, 38.5, 4295, -120),
        ]
        series = _make_series(pts)

        # Default thermal cliff 40.5 °C: (40.5 - 38.5) / 0.4 = 5.0 min
        report_default = analyzer.analyze_samples(series)
        self.assertAlmostEqual(report_default["heating_slope"]["recent_c_per_min"], 0.4, places=2)
        self.assertAlmostEqual(report_default["time_to_throttle"], 5.0, places=1)
        self.assertEqual(report_default["clamp_status"], "WARNING")

        # Custom thermal cliff 41.5 °C: (41.5 - 38.5) / 0.4 = 7.5 min
        report_custom = analyzer.analyze_samples(series, thermal_cliff_c=41.5)
        self.assertAlmostEqual(report_custom["time_to_throttle"], 7.5, places=1)
        self.assertEqual(report_custom["clamp_status"], "OK")

        # Standalone predictor check
        pred_clamped = analyzer.predict_time_to_throttle(40.2, 0.2, clamp_detected=True)
        self.assertEqual(pred_clamped["time_to_throttle"], "CLAMPED")

    def test_repeated_polls_deduplication_invariance(self) -> None:
        # Simulate iOS 20s sensor refresh polled every 2s (10 identical rows per sensor update)
        base_updates = [
            (0, 37.0, 4300, -150),
            (60, 37.5, 4300, -150),
            (120, 38.0, 4300, -150),
            (180, 38.5, 4300, -150),
        ]
        duplicated_pts = []
        for t, temp, mv, ma in base_updates:
            for offset in range(0, 18, 2):
                duplicated_pts.append((t + offset, temp, mv, ma))

        rep_clean = analyzer.analyze_samples(_make_series(base_updates))
        rep_duped = analyzer.analyze_samples(_make_series(duplicated_pts))

        self.assertEqual(rep_clean["sensor_update_count"], 4)
        self.assertEqual(rep_duped["sensor_update_count"], 4)
        self.assertAlmostEqual(
            rep_clean["heating_slope"]["recent_c_per_min"],
            rep_duped["heating_slope"]["recent_c_per_min"],
            places=2,
        )

    def test_no_false_clamp_without_prior_load_or_heating(self) -> None:
        # Phone sits idle at 40.2 °C with 0 mA from t=0 to t=180s (no prior heating, no load)
        pts = [(t, 40.2, 4296, 0) for t in range(0, 181, 20)]
        report = analyzer.analyze_samples(_make_series(pts))
        self.assertFalse(report["clamp_detected"])

    def test_static_plateau_still_detects_clamp_after_90s(self) -> None:
        # Heating + active load, followed by completely static (40.2, 4296, 0) every 2s for 110s
        pts = [
            (0, 37.5, 4290, -180),
            (20, 38.5, 4290, -180),
            (40, 39.6, 4290, -180),
        ]
        for t in range(60, 172, 2):
            pts.append((t, 40.2, 4296, 0))
        report = analyzer.analyze_samples(_make_series(pts))
        self.assertTrue(report["clamp_detected"])
        self.assertGreaterEqual(report["clamp_elapsed_s"], 150)

    def test_midnight_rollover_and_empty_series(self) -> None:
        empty = analyzer.analyze_samples([])
        self.assertEqual(empty["sample_count"], 0)
        self.assertFalse(empty["clamp_detected"])

        rows = [
            {"timestamp": "23:59:50", "temp_c": 36.0, "voltage_mv": 4200, "amperage_ma": -50, "power_w": 0.21, "soc_pct": 80, "charging": False},
            {"timestamp": "00:00:20", "temp_c": 36.2, "voltage_mv": 4200, "amperage_ma": -50, "power_w": 0.21, "soc_pct": 80, "charging": False},
        ]
        rep = analyzer.analyze_samples(rows)
        self.assertEqual(rep["duration_s"], 30)


if __name__ == "__main__":
    unittest.main()

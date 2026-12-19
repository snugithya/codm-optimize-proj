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
        self.assertFalse(empty["cooldown_ready"])
        self.assertEqual(empty["cooldown_status"], "WAITING")

        rows = [
            {"timestamp": "23:59:50", "temp_c": 36.0, "voltage_mv": 4200, "amperage_ma": -50, "power_w": 0.21, "soc_pct": 80, "charging": False},
            {"timestamp": "00:00:20", "temp_c": 36.2, "voltage_mv": 4200, "amperage_ma": -50, "power_w": 0.21, "soc_pct": 80, "charging": False},
        ]
        rep = analyzer.analyze_samples(rows)
        self.assertEqual(rep["duration_s"], 30)


class TestCooldownEvaluation(unittest.TestCase):
    def test_cooldown_states_and_eta_math(self) -> None:
        # Ready at or below target
        ready = analyzer.evaluate_cooldown(34.8, -0.4, cooldown_target_c=35.0)
        self.assertTrue(ready["ready"])
        self.assertEqual(ready["status"], "READY")
        self.assertEqual(ready["eta_minutes"], 0.0)
        self.assertEqual(ready["display"], "READY TO PLAY")
        self.assertAlmostEqual(ready["headroom_c"], 5.7, places=1)

        # Cooling above target: 3.0 °C above target at -0.5 °C/min -> 6.0 min ETA
        cooling = analyzer.evaluate_cooldown(38.0, -0.5, cooldown_target_c=35.0)
        self.assertFalse(cooling["ready"])
        self.assertTrue(cooling["rearm_needed"])
        self.assertEqual(cooling["status"], "COOLING")
        self.assertAlmostEqual(cooling["eta_minutes"], 6.0, places=1)
        self.assertEqual(cooling["display"], "~6.0 min")

        # Hysteresis band: 35.1 °C is above target (not ready) but below rearm threshold (35.3 °C)
        hyst = analyzer.evaluate_cooldown(35.1, 0.0, cooldown_target_c=35.0)
        self.assertFalse(hyst["ready"])
        self.assertFalse(hyst["rearm_needed"])
        self.assertEqual(hyst["status"], "HOLDING")

        # Heating above target
        heating = analyzer.evaluate_cooldown(38.5, 0.3, cooldown_target_c=35.0)
        self.assertFalse(heating["ready"])
        self.assertEqual(heating["status"], "HEATING")
        self.assertIsNone(heating["eta_minutes"])

    def test_cooldown_integrated_in_analyze_samples(self) -> None:
        # Cooling linearly at -0.5 °C/min from 39.5 °C to 38.0 °C over 3 minutes
        pts = [
            (0, 39.5, 4296, 0),
            (60, 39.0, 4296, 0),
            (120, 38.5, 4296, 0),
            (180, 38.0, 4296, 0),
        ]
        rep = analyzer.analyze_samples(_make_series(pts), cooldown_target_c=35.0)
        self.assertFalse(rep["cooldown_ready"])
        self.assertEqual(rep["cooldown_status"], "COOLING")
        self.assertAlmostEqual(rep["cooldown"]["eta_minutes"], 6.0, places=1)

        # Same series with a higher target (38.0 °C) is immediately ready
        rep_ready = analyzer.analyze_samples(_make_series(pts), cooldown_target_c=38.0)
        self.assertTrue(rep_ready["cooldown_ready"])
        self.assertEqual(rep_ready["cooldown_status"], "READY")


class TestABComparator(unittest.TestCase):
    @staticmethod
    def _load_baseline_rows() -> list[dict]:
        with BASELINE_CSV.open("r", newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))

    def test_compare_identical_baseline_emits_reject(self) -> None:
        rows = self._load_baseline_rows()
        cmp = analyzer.compare_runs(
            rows,
            rows,
            baseline_label="telemetry_baseline.csv",
            candidate_label="telemetry_baseline.csv",
        )
        self.assertEqual(cmp["verdict"], "REJECT")
        self.assertEqual(cmp["alignment"]["mode_used"], "temp")
        self.assertEqual(cmp["alignment"]["align_temp_c"], 37.19)
        self.assertEqual(cmp["deltas"]["heating_slope_c_per_min"], 0.0)
        self.assertEqual(cmp["deltas"]["peak_temp_matched_c"], 0.0)
        self.assertEqual(cmp["root_cause"]["baseline"]["code"], "THERMAL_CLAMP")
        self.assertEqual(cmp["root_cause"]["candidate"]["code"], "THERMAL_CLAMP")

    def test_compare_aligns_by_starting_temp_and_passes_slower_cooler_candidate(self) -> None:
        baseline_rows = self._load_baseline_rows()
        # Candidate starts cooler at 34.8 °C, reaches 37.2 °C at 240s, then heats slowly (+0.12 °C/min) without clamping
        cand_pts = [
            (0, 34.8, 4296, -120),
            (60, 35.4, 4295, -120),
            (120, 36.0, 4295, -120),
            (180, 36.6, 4295, -120),
            (240, 37.2, 4294, -120),  # crosses Baseline's 37.19 °C start here!
            (360, 37.44, 4294, -120),
            (480, 37.68, 4294, -120),
            (600, 37.92, 4294, -120),
            (720, 38.16, 4294, -120),
            (840, 38.40, 4294, -120),
            (960, 38.64, 4294, -120),
            (1080, 38.88, 4294, -120),
        ]
        cmp = analyzer.compare_runs(baseline_rows, _make_series(cand_pts), align_mode="temp")
        self.assertEqual(cmp["verdict"], "PASS")
        self.assertEqual(cmp["alignment"]["mode_used"], "temp")
        self.assertEqual(cmp["alignment"]["baseline_offset_s"], 0)
        self.assertEqual(cmp["alignment"]["candidate_offset_s"], 240)
        self.assertLess(cmp["deltas"]["heating_slope_c_per_min"], -0.1)
        self.assertEqual(cmp["root_cause"]["baseline"]["code"], "THERMAL_CLAMP")
        self.assertEqual(cmp["root_cause"]["candidate"]["code"], "NONE")

    def test_compare_candidate_completely_below_baseline_start_temp_falls_back_cleanly(self) -> None:
        baseline_rows = self._load_baseline_rows()
        # Candidate with fan stays 33.5 -> 36.0 °C over 15 minutes (never even hits 37.19 °C)
        cand_pts = [(t, round(33.5 + (t / 900.0) * 2.5, 2), 4296, -120) for t in range(0, 901, 60)]
        cmp = analyzer.compare_runs(baseline_rows, _make_series(cand_pts), align_mode="temp")
        self.assertEqual(cmp["alignment"]["mode_used"], "time_fallback")
        self.assertFalse(cmp["alignment"]["overlap_found"])
        self.assertEqual(cmp["verdict"], "PASS")
        self.assertEqual(cmp["root_cause"]["candidate"]["code"], "NONE")

    def test_compare_separates_voltage_sag_and_rejects_sag_regression(self) -> None:
        baseline_rows = self._load_baseline_rows()
        # Candidate stays cool (no clamp) over 14 min, but introduces severe battery voltage sag (< 3600 mV)
        cand_pts = [
            (t, round(37.2 + (t / 840.0) * 1.4, 2), 3520 if t == 420 else 3900, -450)
            for t in range(0, 841, 60)
        ]
        cmp = analyzer.compare_runs(baseline_rows, _make_series(cand_pts), align_mode="temp")
        self.assertEqual(cmp["verdict"], "REJECT")
        self.assertEqual(cmp["root_cause"]["baseline"]["code"], "THERMAL_CLAMP")
        self.assertEqual(cmp["root_cause"]["candidate"]["code"], "VOLTAGE_SAG")

    def test_compare_rejects_aborted_short_candidate(self) -> None:
        baseline_rows = self._load_baseline_rows()
        short_pts = [(0, 37.2, 4296, -80), (20, 37.25, 4296, -80)]
        cmp = analyzer.compare_runs(baseline_rows, _make_series(short_pts))
        self.assertEqual(cmp["verdict"], "REJECT")


class TestUnpluggedClampAndDeviceMetadata(unittest.TestCase):
    def test_verdansk_unplugged_clamp_and_isolated_no_false_positives(self) -> None:
        verdansk_wifi = REPO_ROOT / "telemetry_verdansk_wifi_1.csv"
        if verdansk_wifi.is_file():
            with verdansk_wifi.open("r", newline="", encoding="utf-8") as f:
                v_rows = list(csv.DictReader(f))
            rep = analyzer.analyze_samples(v_rows)
            self.assertTrue(rep["clamp_detected"])
            self.assertEqual(rep["clamp"]["mode"], "battery")
            self.assertEqual(rep["clamp_timestamp"], "14:13:59")
            self.assertEqual(rep["clamp"]["elapsed_formatted"], "16m 32s")
            self.assertEqual(rep["clamp"]["temp_c"], 40.0)

            with BASELINE_CSV.open("r", newline="", encoding="utf-8") as f:
                b_rows = list(csv.DictReader(f))
            cmp = analyzer.compare_runs(b_rows, v_rows)
            self.assertEqual(cmp["verdict"], "REJECT")

        for clean_name in (
            "telemetry_isolated_usb_1.csv",
            "telemetry_isolated_usb_2.csv",
            "telemetry_isolated_wifi_1.csv",
            "telemetry_isolated_wifi_2.csv",
        ):
            path = REPO_ROOT / clean_name
            if path.is_file():
                with path.open("r", newline="", encoding="utf-8") as f:
                    rows = list(csv.DictReader(f))
                rep = analyzer.analyze_samples(rows)
                self.assertFalse(rep["clamp_detected"], f"Unexpected false clamp in {clean_name}")

    def test_unplugged_no_false_clamp_when_bursts_continue(self) -> None:
        # Unplugged phone reaches 40.0 °C but keeps sustaining 6.0 W combat bursts -> NOT clamped
        pts = [
            (0, 35.0, 3900, -1000),
            (60, 37.0, 3850, -1600),
            (120, 39.8, 3800, -1550),
            (150, 39.9, 3795, -1600),
            (180, 40.0, 3790, -1580),
            (210, 40.0, 3795, -1560),
            (240, 40.0, 3792, -1610),
        ]
        rep = analyzer.analyze_samples(_make_series(pts))
        self.assertFalse(rep["clamp_detected"])

    def test_normalize_device_metadata_omits_pii_and_computes_health(self) -> None:
        ld = {
            "ProductType": "iPhone14,5",
            "ProductVersion": "27.2.1",
            "BuildVersion": "24B156",
            "DeviceName": "Private User iPhone",
            "UniqueDeviceID": "00008110-SECRET",
        }
        bat = {
            "Temperature": 3239,
            "CurrentCapacity": 76,
            "CycleCount": 1138,
            "ExternalConnected": False,
            "Serial": "SECRET-SERIAL",
            "BatteryData": {
                "DesignCapacity": 3208,
                "NominalChargeCapacity": 2439,
                "FullChargeCapacity": 2484,
            },
            "PowerTelemetryData": {
                "SystemLoad": 3540,
                "SystemPowerIn": 0,
            },
            "AdapterDetails": {
                "Description": None,
                "Watts": 0,
            },
        }
        meta = analyzer.normalize_device_metadata(ld, bat, transport="wifi")
        self.assertEqual(meta["model_name"], "iPhone 13")
        self.assertEqual(meta["ios_version"], "27.2.1")
        self.assertEqual(meta["cycle_count"], 1138)
        self.assertAlmostEqual(meta["battery_health_pct"], 76.0, places=1)
        self.assertAlmostEqual(meta["system_load_w"], 3.54, places=2)
        self.assertEqual(meta["transport"], "wifi")
        # Ensure no PII leaks into normalized metadata
        serialized = str(meta)
        self.assertNotIn("Private User", serialized)
        self.assertNotIn("SECRET", serialized)


if __name__ == "__main__":
    unittest.main()

"""Unit and integration tests for collector.py and server.py."""

from __future__ import annotations

import json
import re
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import collector
import server

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestCollectorUtilities(unittest.TestCase):
    def test_strip_ansi_and_parse_cli_json(self) -> None:
        ansi_payload = '\x1b[32m{"Temperature": 4019, "Voltage": 4279, "InstantAmperage": 18446744073709551345}\x1b[0m\n'
        parsed = collector.parse_cli_json(ansi_payload)
        self.assertEqual(parsed["Temperature"], 4019)
        self.assertEqual(parsed["Voltage"], 4279)

    def test_parse_cli_json_rejects_empty_or_garbage(self) -> None:
        with self.assertRaises(collector.DeviceReadError):
            collector.parse_cli_json("   \x1b[0m  ")
        with self.assertRaises(collector.DeviceReadError):
            collector.parse_cli_json("No device connected")

    def test_sanitize_label_and_collision_protection(self) -> None:
        self.assertEqual(collector.sanitize_label("  fan + case off! "), "fan_case_off")
        self.assertEqual(collector.sanitize_label("telemetry_baseline.csv"), "baseline")
        self.assertEqual(collector.sanitize_label("../../etc/passwd"), "etc_passwd")

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            existing = base / "telemetry_baseline.csv"
            existing.write_text("header\n", encoding="utf-8")
            out_path = collector.build_output_path(
                base,
                "baseline",
                now_fn=lambda: datetime(2026, 12, 19, 10, 30, 0),
            )
            self.assertNotEqual(out_path, existing)
            self.assertEqual(out_path.name, "telemetry_baseline_20261219_103000.csv")

    def test_live_collector_handles_disconnect_and_recovers(self) -> None:
        call_count = {"n": 0}
        base_dt = datetime(2026, 12, 19, 12, 0, 0)

        def fake_reader() -> dict:
            call_count["n"] += 1
            if call_count["n"] == 1:
                raise collector.DeviceReadError("No iPhone detected over USB.")
            return {
                "Temperature": 3719,
                "Voltage": 4303,
                "InstantAmperage": 2**64 - 243,
                "CurrentCapacity": 95,
                "IsCharging": False,
            }

        def fake_now() -> datetime:
            return base_dt + timedelta(seconds=call_count["n"] * 2)

        with tempfile.TemporaryDirectory() as tmp:
            coll = collector.LiveCollector(base_dir=tmp, battery_reader=fake_reader, now_fn=fake_now)
            q = coll.subscribe()
            coll.start(label="unit_test", interval_sec=1.0)

            got_sample = False
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                try:
                    msg = q.get(timeout=0.5)
                    if msg["event"] == "sample":
                        got_sample = True
                        break
                except Exception:
                    pass

            final_status = coll.stop()
            coll.unsubscribe(q)

            self.assertTrue(got_sample)
            self.assertTrue(final_status["file_written"])
            saved_csv = Path(tmp) / final_status["output_file"]
            self.assertTrue(saved_csv.is_file())
            rows = collector.load_csv_samples(saved_csv)
            self.assertGreaterEqual(len(rows), 1)
            self.assertEqual(rows[0]["temp_c"], 37.19)
            self.assertEqual(rows[0]["amperage_ma"], -243)

    def test_live_collector_watch_only_writes_no_csv_and_updates_config(self) -> None:
        ticks = {"n": 0}
        base_dt = datetime(2026, 12, 19, 13, 0, 0)

        def fake_reader() -> dict:
            ticks["n"] += 1
            return {
                "Temperature": 3620,
                "Voltage": 4296,
                "InstantAmperage": 0,
                "CurrentCapacity": 95,
                "IsCharging": False,
            }

        with tempfile.TemporaryDirectory() as tmp:
            coll = collector.LiveCollector(
                base_dir=tmp,
                battery_reader=fake_reader,
                now_fn=lambda: base_dt + timedelta(seconds=ticks["n"] * 2),
            )
            q = coll.subscribe()
            coll.start(label="cooldown_watch", interval_sec=1.0, cooldown_target_c=35.0, save_csv=False)

            got_sample = False
            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline:
                try:
                    msg = q.get(timeout=0.5)
                    if msg["event"] == "sample":
                        got_sample = True
                        break
                except Exception:
                    pass

            self.assertTrue(got_sample)
            snap_before = coll.get_snapshot(include_series=False)
            self.assertFalse(snap_before["report"]["cooldown"]["ready"])

            # Raise target above current 36.2 °C live without restarting
            updated = coll.update_config(cooldown_target_c=36.5)
            self.assertEqual(updated["cooldown_target_c"], 36.5)
            self.assertTrue(updated["report"]["cooldown"]["ready"])

            final_status = coll.stop()
            coll.unsubscribe(q)
            self.assertFalse(final_status["file_written"])
            self.assertEqual(list(Path(tmp).glob("*.csv")), [])

    def test_live_collector_auto_mode_fails_over_from_usb_to_wifi(self) -> None:
        base_dt = datetime(2026, 12, 19, 13, 10, 0)
        ticks = {"n": 0}

        def usb_unplugged() -> dict:
            raise collector.DeviceReadError("No iPhone detected over USB.")

        def wifi_ok() -> dict:
            ticks["n"] += 1
            return {
                "Temperature": 3840,
                "Voltage": 4090,
                "InstantAmperage": 2**64 - 410,
                "CurrentCapacity": 78,
                "IsCharging": False,
            }

        with tempfile.TemporaryDirectory() as tmp:
            coll = collector.LiveCollector(
                base_dir=tmp,
                battery_reader=usb_unplugged,
                wifi_battery_reader=wifi_ok,
                now_fn=lambda: base_dt + timedelta(seconds=ticks["n"] * 2),
            )
            q = coll.subscribe()
            coll.start(label="wifi_test", interval_sec=1.0, save_csv=False, connection="auto")

            sample_payload = None
            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline:
                try:
                    msg = q.get(timeout=0.5)
                    if msg["event"] == "sample":
                        sample_payload = msg["data"]
                        break
                except Exception:
                    pass

            coll.stop()
            coll.unsubscribe(q)

            self.assertIsNotNone(sample_payload)
            self.assertEqual(sample_payload["status"]["active_transport"], "wifi")
            self.assertEqual(sample_payload["sample"]["temp_c"], 38.4)
            self.assertEqual(sample_payload["sample"]["amperage_ma"], -410)


class TestServerAPI(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()

        def disconnected_reader() -> dict:
            raise collector.DeviceReadError("No iPhone detected over USB.")

        self.live_collector = collector.LiveCollector(
            base_dir=self._tmp.name,
            battery_reader=disconnected_reader,
            wifi_battery_reader=disconnected_reader,
        )
        self._mock_device_info = {
            "model_id": "iPhone14,5",
            "model_name": "iPhone 13",
            "ios_version": "27.2.1",
            "cycle_count": 1138,
            "battery_health_pct": 76.0,
            "system_load_w": 0.22,
            "transport": "wifi",
        }
        self._device_connected_flag = True

        def fake_device_reader(conn: str) -> dict:
            if not self._device_connected_flag:
                raise collector.DeviceReadError("No iPhone detected.")
            return dict(self._mock_device_info)

        self.httpd = server.create_server(
            host="127.0.0.1",
            port=0,
            base_dir=REPO_ROOT,
            web_dir=REPO_ROOT / "web",
            live_collector=self.live_collector,
            device_reader=fake_device_reader,
        )
        self.port = self.httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3.0)
        self._tmp.cleanup()

    def _get_json(self, path: str) -> dict:
        with urlopen(f"{self.base_url}{path}", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            return json.loads(resp.read().decode("utf-8"))

    def _post_json(self, path: str, payload: dict) -> dict:
        body = json.dumps(payload).encode("utf-8")
        req = Request(
            f"{self.base_url}{path}",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            return json.loads(resp.read().decode("utf-8"))

    def test_static_frontend_and_runs_and_analyze_endpoints(self) -> None:
        with urlopen(f"{self.base_url}/", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            html = resp.read().decode("utf-8")
            self.assertIn("Thermal-Clamp Profiler", html)
            self.assertIn("canvas-temp", html)

        runs_data = self._get_json("/api/runs")
        self.assertEqual(runs_data["default_file"], "telemetry_baseline.csv")
        self.assertTrue(any(r["file"] == "telemetry_baseline.csv" for r in runs_data["runs"]))

        analysis = self._get_json("/api/analyze?file=telemetry_baseline.csv")
        self.assertEqual(analysis["file"], "telemetry_baseline.csv")
        self.assertEqual(analysis["report"]["duration_s"], 1131)
        self.assertEqual(analysis["report"]["peak_temp_c"], 40.59)
        self.assertTrue(analysis["report"]["clamp_detected"])
        self.assertEqual(len(analysis["series"]), 378)

    def test_analyze_blocks_path_traversal(self) -> None:
        with self.assertRaises(HTTPError) as ctx:
            urlopen(f"{self.base_url}/api/analyze?file=../logger.py", timeout=5)
        try:
            self.assertEqual(ctx.exception.code, 400)
        finally:
            ctx.exception.close()

    def test_live_start_stop_without_iphone_never_crashes(self) -> None:
        started = self._post_json("/api/live/start", {"label": "no_phone_test"})
        self.assertTrue(started["running"])
        time.sleep(0.25)
        status = self._get_json("/api/live/status")
        self.assertIn(status["state"], {"connecting", "waiting_for_device"})
        stopped = self._post_json("/api/live/stop", {})
        self.assertFalse(stopped["running"])
        # No empty 0-row CSV clutter created when no device ever responded
        self.assertFalse(stopped["file_written"])

    def test_sse_stream_pushes_initial_snapshot(self) -> None:
        with urlopen(f"{self.base_url}/api/live/stream", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("text/event-stream", resp.headers.get("Content-Type", ""))
            event_line = resp.readline().decode("utf-8").strip()
            data_line = resp.readline().decode("utf-8").strip()
            self.assertEqual(event_line, "event: snapshot")
            self.assertTrue(data_line.startswith("data: "))
            snap = json.loads(data_line[len("data: ") :])
            self.assertIn("running", snap)
            self.assertIn("report", snap)

    def test_static_assets_and_dom_id_contract(self) -> None:
        with urlopen(f"{self.base_url}/styles.css", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("text/css", resp.headers.get("Content-Type", ""))
        with urlopen(f"{self.base_url}/app.js", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("javascript", resp.headers.get("Content-Type", ""))
            js_text = resp.read().decode("utf-8")
        with urlopen(f"{self.base_url}/index.html", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            html_text = resp.read().decode("utf-8")

        html_ids = set(re.findall(r'id="([^"]+)"', html_text))
        js_ids = set(re.findall(r'getElementById\("([^"]+)"\)', js_text))
        self.assertTrue(js_ids, "Expected app.js to reference DOM element IDs")
        self.assertEqual(js_ids - html_ids, set(), f"Missing IDs in index.html: {js_ids - html_ids}")
        # Prevent HiDPI canvas resize feedback loop: never read back mutable height attribute
        self.assertNotIn('getAttribute("height")', js_text)
        self.assertIn("data-height=", html_text)

    def test_agents_md_shorthand_api_aliases(self) -> None:
        started = self._post_json("/api/start", {"label": "alias_test"})
        self.assertTrue(started["running"])
        stopped = self._post_json("/api/stop", {})
        self.assertFalse(stopped["running"])
        with urlopen(f"{self.base_url}/api/stream", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.readline().decode("utf-8").strip(), "event: snapshot")

    def test_cooldown_query_param_and_live_config_endpoint(self) -> None:
        # Baseline ends at 40.29 °C: not ready at 35.0 °C, ready at 40.5 °C
        cool_35 = self._get_json("/api/analyze?file=telemetry_baseline.csv&cooldown_target=35.0")
        self.assertFalse(cool_35["report"]["cooldown_ready"])
        self.assertEqual(cool_35["report"]["cooldown"]["target_temp_c"], 35.0)

        cool_405 = self._get_json("/api/analyze?file=telemetry_baseline.csv&cooldown_target=40.5")
        self.assertTrue(cool_405["report"]["cooldown_ready"])
        self.assertEqual(cool_405["report"]["cooldown"]["status"], "READY")

        # Live config endpoint updates target temperature immediately
        cfg = self._post_json("/api/live/config", {"cooldown_target_c": 34.5})
        self.assertEqual(cfg["cooldown_target_c"], 34.5)
        self.assertEqual(cfg["report"]["cooldown"]["target_temp_c"], 34.5)

        # Watch-only start accepted cleanly (including wireless connection modes)
        started = self._post_json(
            "/api/live/start",
            {"label": "watch_test", "save_csv": False, "cooldown_target_c": 34.0, "connection": "wifi"},
        )
        self.assertTrue(started["running"])
        self.assertFalse(started["save_csv"])
        self.assertIsNone(started["output_file"])
        self.assertEqual(started["cooldown_target_c"], 34.0)
        self.assertEqual(started["connection"], "wifi")
        self._post_json("/api/live/stop", {})

        # Reject invalid connection mode
        req = Request(
            f"{self.base_url}/api/live/start",
            data=json.dumps({"label": "bad", "connection": "bluetooth"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(HTTPError) as ctx_conn:
            urlopen(req, timeout=5)
        try:
            self.assertEqual(ctx_conn.exception.code, 400)
        finally:
            ctx_conn.exception.close()

    def test_compare_endpoint_and_validation(self) -> None:
        cmp = self._get_json(
            "/api/compare?baseline=telemetry_baseline.csv&candidate=telemetry_baseline.csv&align=temp"
        )
        self.assertEqual(cmp["verdict"], "REJECT")
        self.assertEqual(cmp["alignment"]["mode_used"], "temp")
        self.assertEqual(cmp["root_cause"]["baseline"]["code"], "THERMAL_CLAMP")
        self.assertEqual(len(cmp["series"]["baseline"]), 378)
        self.assertEqual(len(cmp["series"]["candidate"]), 378)

        # Reject invalid align mode
        with self.assertRaises(HTTPError) as ctx_align:
            urlopen(
                f"{self.base_url}/api/compare?baseline=telemetry_baseline.csv&candidate=telemetry_baseline.csv&align=bogus",
                timeout=5,
            )
        try:
            self.assertEqual(ctx_align.exception.code, 400)
        finally:
            ctx_align.exception.close()

        # Block path traversal in compare params
        with self.assertRaises(HTTPError) as ctx_path:
            urlopen(
                f"{self.base_url}/api/compare?baseline=telemetry_baseline.csv&candidate=../logger.py",
                timeout=5,
            )
        try:
            self.assertEqual(ctx_path.exception.code, 400)
        finally:
            ctx_path.exception.close()

    def test_device_endpoint_and_release_assets(self) -> None:
        resp_ok = self._get_json("/api/device?connection=auto")
        self.assertTrue(resp_ok["connected"])
        self.assertEqual(resp_ok["device"]["model_name"], "iPhone 13")
        self.assertEqual(resp_ok["device"]["cycle_count"], 1138)

        # Graceful response when disconnected
        self._device_connected_flag = False
        resp_off = self._get_json("/api/device?connection=wifi")
        self.assertFalse(resp_off["connected"])
        self.assertIsNone(resp_off["device"])
        self.assertIn("No iPhone", resp_off["error"])

        # Release files present
        self.assertTrue((REPO_ROOT / "start_profiler.bat").is_file())
        self.assertTrue((REPO_ROOT / "LICENSE").is_file())
        self.assertTrue((REPO_ROOT / "README.md").is_file())


if __name__ == "__main__":
    unittest.main()

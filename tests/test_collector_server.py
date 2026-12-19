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


class TestServerAPI(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()

        def disconnected_reader() -> dict:
            raise collector.DeviceReadError("No iPhone detected over USB.")

        self.live_collector = collector.LiveCollector(
            base_dir=self._tmp.name,
            battery_reader=disconnected_reader,
        )
        self.httpd = server.create_server(
            host="127.0.0.1",
            port=0,
            base_dir=REPO_ROOT,
            web_dir=REPO_ROOT / "web",
            live_collector=self.live_collector,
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

    def test_agents_md_shorthand_api_aliases(self) -> None:
        started = self._post_json("/api/start", {"label": "alias_test"})
        self.assertTrue(started["running"])
        stopped = self._post_json("/api/stop", {})
        self.assertFalse(stopped["running"])
        with urlopen(f"{self.base_url}/api/stream", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.readline().decode("utf-8").strip(), "event: snapshot")


if __name__ == "__main__":
    unittest.main()

"""Hardware acquisition and offline CSV replay layer for USB Thermal-Clamp Profiler.

Architectural invariants (see agents.md):
- Wraps `pymobiledevice3 diagnostics battery single` with NO_COLOR=1 and ANSI stripping.
- Normalizes centidegree Temperature and 64-bit unsigned InstantAmperage wraparound via analyzer.py.
- Handles USB disconnects / missing devices cleanly without crashing the server.
- Writes canonical CSV schema:
    timestamp,temp_c,voltage_mv,amperage_ma,power_w,soc_pct,charging
- Supports offline CSV replay so the dashboard and server work without a phone attached.
"""

from __future__ import annotations

import csv
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator

import analyzer

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
SAFE_LABEL_RE = re.compile(r"[^a-zA-Z0-9_-]+")
DEFAULT_POLL_INTERVAL_SEC = 2.0
DEFAULT_SUBPROCESS_TIMEOUT_SEC = 8.0
SUBSCRIBER_QUEUE_MAXSIZE = 256


class DeviceReadError(RuntimeError):
    """Raised when reading battery telemetry from an attached iOS device fails."""


def strip_ansi(text: str) -> str:
    """Remove ANSI terminal escape sequences from CLI output."""
    return ANSI_RE.sub("", text)


def parse_cli_json(raw_output: str) -> dict[str, Any]:
    """Strip ANSI codes and extract JSON object from pymobiledevice3 output."""
    clean = strip_ansi(raw_output).strip()
    if not clean:
        raise DeviceReadError("Empty response from pymobiledevice3.")

    try:
        parsed = json.loads(clean)
    except json.JSONDecodeError:
        # Fallback: extract outermost JSON object if CLI printed prefix/suffix logs
        start = clean.find("{")
        end = clean.rfind("}")
        if start == -1 or end == -1 or end <= start:
            raise DeviceReadError(f"Non-JSON output from pymobiledevice3: {clean[:160]}")
        try:
            parsed = json.loads(clean[start : end + 1])
        except json.JSONDecodeError as exc:
            raise DeviceReadError(f"Malformed JSON from pymobiledevice3: {exc}") from exc

    if not isinstance(parsed, dict):
        raise DeviceReadError("Unexpected non-object battery telemetry payload.")
    return parsed


def _summarize_cli_error(stderr_text: str, stdout_text: str, returncode: int) -> str:
    combined = strip_ansi(f"{stderr_text}\n{stdout_text}").strip()
    lower = combined.lower()
    if "no device" in lower or "nodeviceconnected" in lower or "muxerror" in lower or "usbmux" in lower:
        return "No iPhone detected over USB — waiting for device connection."
    if "passwordprotected" in lower or "passcode" in lower or "pairing" in lower or "invalidhostid" in lower:
        return "iPhone is locked or not trusted — unlock device and tap Trust."
    if "connection" in lower or "broken pipe" in lower or "reset" in lower:
        return "USB connection interrupted — attempting reconnect."

    lines = [ln.strip() for ln in combined.splitlines() if ln.strip()]
    detail = lines[-1] if lines else f"exit code {returncode}"
    return f"Unable to read iPhone battery ({detail[:140]})."


def read_battery_single(
    python_executable: str | None = None,
    timeout_sec: float = DEFAULT_SUBPROCESS_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Read a single raw battery telemetry snapshot via pymobiledevice3 CLI."""
    exe = python_executable or sys.executable
    env = {**os.environ, "NO_COLOR": "1", "TERM": "dumb"}
    cmd = [exe, "-m", "pymobiledevice3", "diagnostics", "battery", "single"]

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout_sec,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise DeviceReadError(
            f"Timed out after {timeout_sec:.0f}s waiting for iPhone USB response."
        ) from exc
    except OSError as exc:
        raise DeviceReadError(f"Failed to invoke pymobiledevice3: {exc}") from exc

    if proc.returncode != 0:
        raise DeviceReadError(_summarize_cli_error(proc.stderr or "", proc.stdout or "", proc.returncode))

    return parse_cli_json(proc.stdout or "")


def read_normalized_sample(
    battery_reader: Callable[[], dict[str, Any]] = read_battery_single,
    now_fn: Callable[[], datetime] = datetime.now,
) -> dict[str, Any]:
    """Read a single battery sample and normalize it to the canonical CSV schema."""
    raw = battery_reader()
    timestamp = now_fn().strftime("%H:%M:%S")
    return analyzer.normalize_battery_reading(raw, timestamp=timestamp)


def sanitize_label(label: str) -> str:
    """Sanitize user-provided run label into a safe filename token."""
    raw = (label or "").strip()
    if raw.lower().endswith(".csv"):
        raw = raw[:-4]
    if raw.lower().startswith("telemetry_"):
        raw = raw[len("telemetry_") :]
    cleaned = SAFE_LABEL_RE.sub("_", raw).strip("_-")
    return cleaned[:64] or "live"


def build_output_path(base_dir: Path, label: str, now_fn: Callable[[], datetime] = datetime.now) -> Path:
    """Create a collision-free telemetry_<label>.csv path inside base_dir."""
    safe = sanitize_label(label)
    candidate = base_dir / f"telemetry_{safe}.csv"
    if not candidate.exists():
        return candidate
    stamp = now_fn().strftime("%Y%m%d_%H%M%S")
    return base_dir / f"telemetry_{safe}_{stamp}.csv"


def resolve_run_path(base_dir: str | Path, filename: str) -> Path:
    """Safely resolve a saved telemetry CSV filename strictly within base_dir."""
    root = Path(base_dir).resolve()
    name = (filename or "").strip()
    if not name or "/" in name or "\\" in name or ".." in name:
        raise ValueError("Invalid telemetry filename.")
    if not name.lower().endswith(".csv"):
        raise ValueError("Only .csv telemetry files are supported.")
    target = (root / name).resolve()
    if target.parent != root:
        raise ValueError("Path traversal outside workspace is not allowed.")
    if not target.is_file():
        raise FileNotFoundError(f"Telemetry file not found: {name}")
    return target


def _count_csv_rows(csv_path: Path) -> int:
    try:
        with csv_path.open("r", newline="", encoding="utf-8") as handle:
            reader = csv.reader(handle)
            header = next(reader, None)
            if not header:
                return 0
            return sum(1 for row in reader if row)
    except OSError:
        return 0


def list_runs(base_dir: str | Path = ".") -> list[dict[str, Any]]:
    """List available telemetry_*.csv runs in base_dir (baseline first, then newest)."""
    root = Path(base_dir).resolve()
    runs: list[dict[str, Any]] = []
    for path in root.glob("telemetry_*.csv"):
        if not path.is_file():
            continue
        stat = path.stat()
        runs.append(
            {
                "file": path.name,
                "size_bytes": stat.st_size,
                "modified_ts": int(stat.st_mtime),
                "modified_iso": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                "row_count": _count_csv_rows(path),
            }
        )

    runs.sort(
        key=lambda item: (
            0 if item["file"] == "telemetry_baseline.csv" else 1,
            -item["modified_ts"],
            item["file"],
        )
    )
    return runs


def load_csv_samples(csv_path: str | Path) -> list[dict[str, Any]]:
    """Load and enrich canonical telemetry samples from a CSV file (Offline Replay Mode)."""
    path = Path(csv_path)
    with path.open("r", newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        parsed = analyzer.parse_csv_rows(reader)
    return analyzer.enrich_series(parsed)


class OfflineReplayer:
    """Offline CSV replay helper for testing dashboard & streaming without an iPhone."""

    def __init__(self, csv_path: str | Path) -> None:
        self.csv_path = Path(csv_path)

    def load_all(self) -> list[dict[str, Any]]:
        """Load the complete saved CSV series immediately."""
        return load_csv_samples(self.csv_path)

    def analyze(
        self,
        thermal_cliff_c: float = analyzer.DEFAULT_THERMAL_CLIFF_C,
        slope_window_s: int = analyzer.DEFAULT_SLOPE_WINDOW_S,
    ) -> dict[str, Any]:
        """Load and run full analyzer.py report on the saved CSV."""
        series = self.load_all()
        report = analyzer.analyze_samples(
            series,
            thermal_cliff_c=thermal_cliff_c,
            slope_window_s=slope_window_s,
        )
        return {
            "file": self.csv_path.name,
            "report": report,
            "series": series,
        }

    def iter_samples(
        self,
        delay_sec: float = 0.0,
        stop_event: threading.Event | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Yield canonical samples sequentially, optionally paced by delay_sec."""
        series = self.load_all()
        for idx, sample in enumerate(series):
            if stop_event is not None and stop_event.is_set():
                break
            yield sample
            if delay_sec > 0 and idx < len(series) - 1:
                if stop_event is not None:
                    if stop_event.wait(delay_sec):
                        break
                else:
                    time.sleep(delay_sec)


class LiveCollector:
    """Thread-safe Live USB acquisition manager with bounded SSE pub/sub.

    Polls an attached iPhone every `interval_sec` seconds (default 2s), appends
    canonical rows to `telemetry_<label>.csv`, computes live analyzer.py metrics,
    and broadcasts updates to subscribed clients without leaking threads or RAM.
    """

    def __init__(
        self,
        base_dir: str | Path = ".",
        battery_reader: Callable[[], dict[str, Any]] = read_battery_single,
        now_fn: Callable[[], datetime] = datetime.now,
    ) -> None:
        self.base_dir = Path(base_dir).resolve()
        self._battery_reader = battery_reader
        self._now_fn = now_fn

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._subscribers: set[queue.Queue[dict[str, Any]]] = set()

        # Session state
        self._running = False
        self._state = "idle"  # idle | connecting | recording | waiting_for_device | stopped
        self._label = "live"
        self._output_file: str | None = None
        self._output_path: Path | None = None
        self._file_written = False
        self._device_connected = False
        self._last_error: str | None = None
        self._interval_sec = DEFAULT_POLL_INTERVAL_SEC
        self._thermal_cliff_c = analyzer.DEFAULT_THERMAL_CLIFF_C
        self._samples: list[dict[str, Any]] = []
        self._latest_report: dict[str, Any] = analyzer.analyze_samples([])

    def subscribe(self) -> queue.Queue[dict[str, Any]]:
        """Register a bounded queue for receiving live events."""
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=SUBSCRIBER_QUEUE_MAXSIZE)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        """Remove a subscriber queue cleanly."""
        with self._lock:
            self._subscribers.discard(q)

    def _publish(self, event_type: str, payload: dict[str, Any]) -> None:
        message = {"event": event_type, "data": payload}
        with self._lock:
            subscribers = list(self._subscribers)

        for q in subscribers:
            try:
                q.put_nowait(message)
            except queue.Full:
                # Drop oldest event so slow consumers never cause unbounded memory growth
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(message)
                except queue.Full:
                    pass

    def get_snapshot(self, include_series: bool = True) -> dict[str, Any]:
        """Return a thread-safe snapshot of current live session status and data."""
        with self._lock:
            snap: dict[str, Any] = {
                "running": self._running,
                "state": self._state,
                "label": self._label,
                "output_file": self._output_file,
                "file_written": self._file_written,
                "device_connected": self._device_connected,
                "last_error": self._last_error,
                "interval_sec": self._interval_sec,
                "sample_count": len(self._samples),
                "report": self._latest_report,
            }
            if include_series:
                snap["series"] = list(self._samples)
            return snap

    def start(
        self,
        label: str = "live",
        interval_sec: float = DEFAULT_POLL_INTERVAL_SEC,
        thermal_cliff_c: float = analyzer.DEFAULT_THERMAL_CLIFF_C,
    ) -> dict[str, Any]:
        """Start Live USB telemetry polling in a single background worker thread."""
        safe_interval = max(1.0, min(60.0, float(interval_sec)))
        safe_cliff = float(thermal_cliff_c)

        with self._lock:
            if self._running and self._thread and self._thread.is_alive():
                return self._status_locked()

            safe_label = sanitize_label(label)
            output_path = build_output_path(self.base_dir, safe_label, now_fn=self._now_fn)

            self._stop_event.clear()
            self._running = True
            self._state = "connecting"
            self._label = safe_label
            self._output_path = output_path
            self._output_file = output_path.name
            self._file_written = False
            self._device_connected = False
            self._last_error = None
            self._interval_sec = safe_interval
            self._thermal_cliff_c = safe_cliff
            self._samples = []
            self._latest_report = analyzer.analyze_samples([], thermal_cliff_c=safe_cliff)

            worker = threading.Thread(
                target=self._poll_loop,
                name="usb-telemetry-collector",
                daemon=True,
            )
            self._thread = worker
            status = self._status_locked()

        self._publish("status", status)
        worker.start()
        return status

    def stop(self) -> dict[str, Any]:
        """Stop Live USB polling cleanly and return final session summary."""
        with self._lock:
            worker = self._thread
            was_running = self._running
            self._stop_event.set()
            self._running = False

        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=max(2.0, DEFAULT_SUBPROCESS_TIMEOUT_SEC + 1.0))

        with self._lock:
            self._thread = None
            self._state = "stopped" if was_running or self._samples else "idle"
            self._device_connected = False
            status = self._status_locked()

        self._publish("status", status)
        return status

    def _status_locked(self) -> dict[str, Any]:
        return {
            "running": self._running,
            "state": self._state,
            "label": self._label,
            "output_file": self._output_file,
            "file_written": self._file_written,
            "device_connected": self._device_connected,
            "last_error": self._last_error,
            "interval_sec": self._interval_sec,
            "sample_count": len(self._samples),
            "report": self._latest_report,
        }

    def _poll_loop(self) -> None:
        csv_handle = None
        csv_writer: csv.DictWriter[str] | None = None

        try:
            while not self._stop_event.is_set():
                loop_started = time.monotonic()

                try:
                    raw_sample = read_normalized_sample(
                        battery_reader=self._battery_reader,
                        now_fn=self._now_fn,
                    )
                except Exception as exc:  # noqa: BLE001 — never crash background thread
                    err_msg = str(exc) or "USB battery read failed."
                    with self._lock:
                        changed = (
                            self._state != "waiting_for_device"
                            or self._last_error != err_msg
                            or self._device_connected
                        )
                        self._device_connected = False
                        self._state = "waiting_for_device"
                        self._last_error = err_msg
                        status = self._status_locked()
                    if changed:
                        self._publish("status", status)
                else:
                    if self._stop_event.is_set():
                        break

                    # Lazily create CSV only when first real sample arrives
                    if csv_handle is None and self._output_path is not None:
                        csv_handle = self._output_path.open("w", newline="", encoding="utf-8")
                        csv_writer = csv.DictWriter(csv_handle, fieldnames=list(analyzer.CANONICAL_FIELDS))
                        csv_writer.writeheader()
                        csv_handle.flush()

                    if csv_writer is not None and csv_handle is not None:
                        csv_writer.writerow(
                            {field: raw_sample.get(field) for field in analyzer.CANONICAL_FIELDS}
                        )
                        csv_handle.flush()

                    with self._lock:
                        raw_list = [*self._samples, raw_sample]
                        cliff_c = self._thermal_cliff_c

                    enriched = analyzer.enrich_series(raw_list)
                    report = analyzer.analyze_samples(
                        enriched,
                        thermal_cliff_c=cliff_c,
                    )

                    with self._lock:
                        self._samples = enriched
                        self._latest_report = report
                        self._file_written = True
                        self._device_connected = True
                        self._state = "recording"
                        self._last_error = None
                        latest_sample = enriched[-1]
                        payload = {
                            "sample": latest_sample,
                            "report": report,
                            "status": {
                                "running": self._running,
                                "state": self._state,
                                "label": self._label,
                                "output_file": self._output_file,
                                "file_written": self._file_written,
                                "device_connected": self._device_connected,
                                "last_error": self._last_error,
                                "sample_count": len(self._samples),
                            },
                        }

                    self._publish("sample", payload)

                elapsed = time.monotonic() - loop_started
                wait_time = max(0.25, self._interval_sec - elapsed)
                self._stop_event.wait(wait_time)
        finally:
            if csv_handle is not None:
                try:
                    csv_handle.close()
                except OSError:
                    pass
            with self._lock:
                self._running = False
                if self._state != "stopped":
                    self._state = "stopped" if self._samples else "idle"
                self._device_connected = False

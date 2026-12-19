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

import asyncio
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
DEFAULT_WIFI_TIMEOUT_SEC = 12.0
SUBSCRIBER_QUEUE_MAXSIZE = 256
VALID_CONNECTIONS = ("auto", "usb", "wifi")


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


def _summarize_cli_error(
    stderr_text: str,
    stdout_text: str,
    returncode: int,
    transport: str = "usb",
) -> str:
    combined = strip_ansi(f"{stderr_text}\n{stdout_text}").strip()
    lower = combined.lower()
    if (
        "no device" in lower
        or "nodeviceconnected" in lower
        or "muxerror" in lower
        or "usbmux" in lower
        or "nomobdev" in lower
        or "not found" in lower
    ):
        if transport == "wifi":
            return (
                "No iPhone found on Wi-Fi — make sure iPhone is unlocked, "
                "on the same Wi-Fi network, and Wi-Fi sync is enabled."
            )
        return "No iPhone detected over USB — waiting for device connection."
    if "passwordprotected" in lower or "passcode" in lower or "pairing" in lower or "invalidhostid" in lower:
        return "iPhone is locked or not trusted — unlock device and tap Trust."
    if "connection" in lower or "broken pipe" in lower or "reset" in lower or "timed out" in lower:
        label = "Wi-Fi" if transport == "wifi" else "USB"
        return f"{label} connection interrupted — attempting reconnect."

    lines = [ln.strip() for ln in combined.splitlines() if ln.strip()]
    detail = lines[-1] if lines else f"exit code {returncode}"
    return f"Unable to read iPhone battery ({detail[:140]})."


def read_battery_single(
    python_executable: str | None = None,
    timeout_sec: float | None = None,
    transport: str = "usb",
    wifi_host: str | None = None,
) -> dict[str, Any]:
    """Read a single raw battery telemetry snapshot via pymobiledevice3 CLI.

    Supports transport='usb' (default) and transport='wifi' (Bonjour --mobdev2
    or explicit --mobdev2-host).
    """
    exe = python_executable or sys.executable
    env = {**os.environ, "NO_COLOR": "1", "TERM": "dumb"}
    mode = "wifi" if str(transport).strip().lower() == "wifi" else "usb"
    effective_timeout = (
        float(timeout_sec)
        if timeout_sec is not None
        else (DEFAULT_WIFI_TIMEOUT_SEC if mode == "wifi" else DEFAULT_SUBPROCESS_TIMEOUT_SEC)
    )

    cmd = [exe, "-m", "pymobiledevice3", "diagnostics", "battery", "single"]
    if mode == "wifi":
        host = (wifi_host or "").strip()
        if host:
            cmd.extend(["--mobdev2-host", host])
        else:
            cmd.append("--mobdev2")

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            env=env,
            timeout=effective_timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        label = "Wi-Fi" if mode == "wifi" else "USB"
        raise DeviceReadError(
            f"Timed out after {effective_timeout:.0f}s waiting for iPhone {label} response."
        ) from exc
    except OSError as exc:
        raise DeviceReadError(f"Failed to invoke pymobiledevice3: {exc}") from exc

    if proc.returncode != 0:
        raise DeviceReadError(
            _summarize_cli_error(proc.stderr or "", proc.stdout or "", proc.returncode, transport=mode)
        )

    return parse_cli_json(proc.stdout or "")


def read_battery_wifi(
    python_executable: str | None = None,
    timeout_sec: float = DEFAULT_WIFI_TIMEOUT_SEC,
    wifi_host: str | None = None,
) -> dict[str, Any]:
    """Read a single raw battery snapshot wirelessly over Wi-Fi (--mobdev2)."""
    return read_battery_single(
        python_executable=python_executable,
        timeout_sec=timeout_sec,
        transport="wifi",
        wifi_host=wifi_host,
    )


class PersistentDeviceSession:
    """Persistent native async pymobiledevice3 DiagnosticsService session.

    Eliminates per-poll CLI subprocess spawning (~30ms/poll over Wi-Fi vs ~3.2s CLI)
    while capturing both battery telemetry and privacy-safe device metadata.
    Owns a private asyncio event loop dedicated to its calling thread.
    """

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._transport: str | None = None
        self._lockdown: Any = None
        self._diag: Any = None
        self._short_info: dict[str, Any] = {}

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is None or self._loop.is_closed():
            self._loop = asyncio.new_event_loop()
        return self._loop

    async def _close_async(self) -> None:
        if self._diag is not None:
            try:
                await self._diag.__aexit__(None, None, None)
            except Exception:  # noqa: BLE001
                try:
                    close_res = self._diag.close()
                    if asyncio.iscoroutine(close_res):
                        await close_res
                except Exception:  # noqa: BLE001
                    pass
            self._diag = None

        if self._lockdown is not None:
            try:
                close_fn = getattr(self._lockdown, "close", None)
                if callable(close_fn):
                    res = close_fn()
                    if asyncio.iscoroutine(res):
                        await res
            except Exception:  # noqa: BLE001
                pass
            self._lockdown = None

        self._transport = None
        self._short_info = {}

    def close(self) -> None:
        if self._loop is not None and not self._loop.is_closed():
            try:
                self._loop.run_until_complete(self._close_async())
            except Exception:  # noqa: BLE001
                pass
            try:
                self._loop.close()
            except Exception:  # noqa: BLE001
                pass
        self._loop = None

    async def _connect_transport(self, transport: str) -> None:
        from pymobiledevice3 import lockdown
        from pymobiledevice3.services.diagnostics import DiagnosticsService

        await self._close_async()

        if transport == "usb":
            ld = await asyncio.wait_for(lockdown.create_using_usbmux(), timeout=5.0)
        else:
            ld = None

            async def _first_mobdev2() -> Any:
                async for _ip, found_ld in lockdown.get_mobdev2_lockdowns():
                    return found_ld
                return None

            ld = await asyncio.wait_for(_first_mobdev2(), timeout=8.0)
            if ld is None:
                raise DeviceReadError(
                    "No iPhone found on Wi-Fi — make sure iPhone is unlocked, "
                    "on the same Wi-Fi network, and Wi-Fi sync is enabled."
                )

        diag = DiagnosticsService(ld)
        await asyncio.wait_for(diag.__aenter__(), timeout=6.0)
        self._lockdown = ld
        self._diag = diag
        self._transport = transport
        raw_info = getattr(ld, "short_info", None)
        self._short_info = dict(raw_info) if isinstance(raw_info, dict) else {}

    async def _poll_async(self, mode: str) -> tuple[dict[str, Any], dict[str, Any], str]:
        # Reuse existing persistent connection when compatible with requested mode
        if self._diag is not None and (mode == "auto" or self._transport == mode):
            try:
                raw = await asyncio.wait_for(self._diag.get_battery(), timeout=5.0)
                if isinstance(raw, dict):
                    return raw, dict(self._short_info), self._transport or "usb"
            except Exception:  # noqa: BLE001
                await self._close_async()

        if mode == "usb":
            order = ("usb",)
        elif mode == "wifi":
            order = ("wifi",)
        else:
            order = ("wifi", "usb") if self._transport == "wifi" else ("usb", "wifi")

        last_err: Exception | None = None
        for transport in order:
            try:
                await self._connect_transport(transport)
                raw = await asyncio.wait_for(self._diag.get_battery(), timeout=5.0)
                if isinstance(raw, dict):
                    return raw, dict(self._short_info), transport
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                await self._close_async()

        if mode == "wifi":
            raise DeviceReadError(
                "No iPhone found on Wi-Fi — make sure iPhone is unlocked, "
                "on the same Wi-Fi network, and Wi-Fi sync is enabled."
            ) from last_err
        if mode == "usb":
            raise DeviceReadError(
                "No iPhone detected over USB — waiting for device connection."
            ) from last_err
        raise DeviceReadError(
            "No iPhone found over USB or Wi-Fi — plug in USB or keep iPhone unlocked on the same Wi-Fi."
        ) from last_err

    def poll(self, mode: str = "auto") -> tuple[dict[str, Any], dict[str, Any], str]:
        loop = self._ensure_loop()
        return loop.run_until_complete(self._poll_async(mode))


def read_device_metadata(connection: str = "auto") -> dict[str, Any]:
    """One-shot query returning privacy-safe iPhone hardware & battery-health metadata."""
    mode = str(connection or "auto").strip().lower()
    if mode not in VALID_CONNECTIONS:
        raise ValueError(f"Invalid connection mode '{connection}'.")

    session = PersistentDeviceSession()
    try:
        raw_battery, short_info, used_transport = session.poll(mode=mode)
        return analyzer.normalize_device_metadata(short_info, raw_battery, transport=used_transport)
    finally:
        session.close()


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


def compare_csv_files(
    baseline_path: str | Path,
    candidate_path: str | Path,
    align_mode: str = "temp",
    thermal_cliff_c: float = analyzer.DEFAULT_THERMAL_CLIFF_C,
    slope_window_s: int = analyzer.DEFAULT_SLOPE_WINDOW_S,
    cooldown_target_c: float = analyzer.DEFAULT_COOLDOWN_TARGET_C,
) -> dict[str, Any]:
    """Load two saved telemetry CSV runs and run Milestone 2 A/B comparison."""
    path_a = Path(baseline_path)
    path_b = Path(candidate_path)
    samples_a = load_csv_samples(path_a)
    samples_b = load_csv_samples(path_b)
    return analyzer.compare_runs(
        samples_a,
        samples_b,
        baseline_label=path_a.name,
        candidate_label=path_b.name,
        align_mode=align_mode,
        thermal_cliff_c=thermal_cliff_c,
        slope_window_s=slope_window_s,
        cooldown_target_c=cooldown_target_c,
    )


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
        cooldown_target_c: float = analyzer.DEFAULT_COOLDOWN_TARGET_C,
    ) -> dict[str, Any]:
        """Load and run full analyzer.py report on the saved CSV."""
        series = self.load_all()
        report = analyzer.analyze_samples(
            series,
            thermal_cliff_c=thermal_cliff_c,
            slope_window_s=slope_window_s,
            cooldown_target_c=cooldown_target_c,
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
        battery_reader: Callable[[], dict[str, Any]] | None = None,
        wifi_battery_reader: Callable[[], dict[str, Any]] | None = None,
        now_fn: Callable[[], datetime] = datetime.now,
    ) -> None:
        self.base_dir = Path(base_dir).resolve()
        self._use_native_session = battery_reader is None and wifi_battery_reader is None
        self._battery_reader = battery_reader or read_battery_single
        self._wifi_battery_reader = wifi_battery_reader or read_battery_wifi
        self._now_fn = now_fn

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._subscribers: set[queue.Queue[dict[str, Any]]] = set()

        # Session state
        self._running = False
        self._state = "idle"  # idle | connecting | recording | waiting_for_device | stopped
        self._label = "live"
        self._connection_mode = "usb"  # usb | wifi | auto
        self._active_transport: str | None = None
        self._device_info: dict[str, Any] | None = None
        self._output_file: str | None = None
        self._output_path: Path | None = None
        self._file_written = False
        self._device_connected = False
        self._last_error: str | None = None
        self._interval_sec = DEFAULT_POLL_INTERVAL_SEC
        self._thermal_cliff_c = analyzer.DEFAULT_THERMAL_CLIFF_C
        self._cooldown_target_c = analyzer.DEFAULT_COOLDOWN_TARGET_C
        self._save_csv = True
        self._samples: list[dict[str, Any]] = []
        self._latest_report: dict[str, Any] = analyzer.analyze_samples(
            [],
            thermal_cliff_c=self._thermal_cliff_c,
            cooldown_target_c=self._cooldown_target_c,
        )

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
                "connection": self._connection_mode,
                "active_transport": self._active_transport,
                "device": self._device_info,
                "output_file": self._output_file,
                "save_csv": self._save_csv,
                "file_written": self._file_written,
                "device_connected": self._device_connected,
                "last_error": self._last_error,
                "interval_sec": self._interval_sec,
                "cooldown_target_c": self._cooldown_target_c,
                "sample_count": len(self._samples),
                "report": self._latest_report,
            }
            if include_series:
                snap["series"] = list(self._samples)
            return snap

    def update_config(
        self,
        cooldown_target_c: float | None = None,
    ) -> dict[str, Any]:
        """Update live analysis thresholds without interrupting USB polling."""
        with self._lock:
            if cooldown_target_c is not None:
                clamped = round(
                    max(
                        analyzer.COOLDOWN_MIN_TARGET_C,
                        min(analyzer.COOLDOWN_MAX_TARGET_C, float(cooldown_target_c)),
                    ),
                    1,
                )
                self._cooldown_target_c = clamped
            samples_copy = list(self._samples)
            cliff_c = self._thermal_cliff_c
            target_c = self._cooldown_target_c

        recomputed = analyzer.analyze_samples(
            samples_copy,
            thermal_cliff_c=cliff_c,
            cooldown_target_c=target_c,
        )

        with self._lock:
            self._latest_report = recomputed
            status = self._status_locked()

        self._publish("status", status)
        return status

    def start(
        self,
        label: str = "live",
        interval_sec: float = DEFAULT_POLL_INTERVAL_SEC,
        thermal_cliff_c: float = analyzer.DEFAULT_THERMAL_CLIFF_C,
        cooldown_target_c: float | None = None,
        save_csv: bool = True,
        connection: str = "usb",
    ) -> dict[str, Any]:
        """Start Live USB/Wi-Fi telemetry polling in a single background worker thread."""
        safe_interval = max(1.0, min(60.0, float(interval_sec)))
        safe_cliff = float(thermal_cliff_c)
        conn_mode = str(connection or "usb").strip().lower()
        if conn_mode not in VALID_CONNECTIONS:
            raise ValueError(f"Invalid connection mode '{connection}' (expected usb, wifi, or auto).")

        with self._lock:
            if self._running and self._thread and self._thread.is_alive():
                return self._status_locked()

            if cooldown_target_c is not None:
                self._cooldown_target_c = round(
                    max(
                        analyzer.COOLDOWN_MIN_TARGET_C,
                        min(analyzer.COOLDOWN_MAX_TARGET_C, float(cooldown_target_c)),
                    ),
                    1,
                )

            safe_label = sanitize_label(label)
            do_save = bool(save_csv)
            output_path = (
                build_output_path(self.base_dir, safe_label, now_fn=self._now_fn)
                if do_save
                else None
            )

            self._stop_event.clear()
            self._running = True
            self._state = "connecting"
            self._label = safe_label
            self._connection_mode = conn_mode
            self._active_transport = None
            self._save_csv = do_save
            self._output_path = output_path
            self._output_file = output_path.name if output_path is not None else None
            self._file_written = False
            self._device_connected = False
            self._last_error = None
            self._interval_sec = safe_interval
            self._thermal_cliff_c = safe_cliff
            self._samples = []
            self._latest_report = analyzer.analyze_samples(
                [],
                thermal_cliff_c=safe_cliff,
                cooldown_target_c=self._cooldown_target_c,
            )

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
            self._active_transport = None
            status = self._status_locked()

        self._publish("status", status)
        return status

    def _status_locked(self) -> dict[str, Any]:
        return {
            "running": self._running,
            "state": self._state,
            "label": self._label,
            "connection": self._connection_mode,
            "active_transport": self._active_transport,
            "device": self._device_info,
            "output_file": self._output_file,
            "save_csv": self._save_csv,
            "file_written": self._file_written,
            "device_connected": self._device_connected,
            "last_error": self._last_error,
            "interval_sec": self._interval_sec,
            "cooldown_target_c": self._cooldown_target_c,
            "sample_count": len(self._samples),
            "report": self._latest_report,
        }

    def _read_via_configured_transport(
        self,
        native_session: PersistentDeviceSession | None = None,
    ) -> tuple[dict[str, Any], str, dict[str, Any] | None]:
        mode = self._connection_mode

        if native_session is not None:
            raw_battery, short_info, used_transport = native_session.poll(mode=mode)
            timestamp = self._now_fn().strftime("%H:%M:%S")
            sample = analyzer.normalize_battery_reading(raw_battery, timestamp=timestamp)
            dev_meta = analyzer.normalize_device_metadata(short_info, raw_battery, transport=used_transport)
            return sample, used_transport, dev_meta

        if mode == "usb":
            raw = self._battery_reader()
            ts = self._now_fn().strftime("%H:%M:%S")
            sample = analyzer.normalize_battery_reading(raw, timestamp=ts)
            dev_meta = analyzer.normalize_device_metadata(None, raw, transport="usb") if "CycleCount" in raw else None
            return sample, "usb", dev_meta
        if mode == "wifi":
            raw = self._wifi_battery_reader()
            ts = self._now_fn().strftime("%H:%M:%S")
            sample = analyzer.normalize_battery_reading(raw, timestamp=ts)
            dev_meta = analyzer.normalize_device_metadata(None, raw, transport="wifi") if "CycleCount" in raw else None
            return sample, "wifi", dev_meta

        # Auto mode: prefer last working transport, fall back to the other seamlessly
        order = ("wifi", "usb") if self._active_transport == "wifi" else ("usb", "wifi")
        errors: list[str] = []
        for transport in order:
            if self._stop_event.is_set():
                raise DeviceReadError("Stopped.")
            reader = self._wifi_battery_reader if transport == "wifi" else self._battery_reader
            try:
                raw = reader()
                ts = self._now_fn().strftime("%H:%M:%S")
                sample = analyzer.normalize_battery_reading(raw, timestamp=ts)
                dev_meta = (
                    analyzer.normalize_device_metadata(None, raw, transport=transport)
                    if "CycleCount" in raw
                    else None
                )
                return sample, transport, dev_meta
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{transport.upper()}: {exc}")

        raise DeviceReadError(
            "No iPhone found over USB or Wi-Fi — plug in USB or keep iPhone unlocked on the same Wi-Fi."
        )

    def _poll_loop(self) -> None:
        csv_handle = None
        csv_writer: csv.DictWriter[str] | None = None
        native_session = PersistentDeviceSession() if self._use_native_session else None

        try:
            while not self._stop_event.is_set():
                loop_started = time.monotonic()

                try:
                    raw_sample, used_transport, dev_meta = self._read_via_configured_transport(
                        native_session=native_session
                    )
                except Exception as exc:  # noqa: BLE001 — never crash background thread
                    err_msg = str(exc) or "Battery telemetry read failed."
                    with self._lock:
                        changed = (
                            self._state != "waiting_for_device"
                            or self._last_error != err_msg
                            or self._device_connected
                        )
                        self._device_connected = False
                        self._active_transport = None
                        self._state = "waiting_for_device"
                        self._last_error = err_msg
                        status = self._status_locked()
                    if changed:
                        self._publish("status", status)
                else:
                    if self._stop_event.is_set():
                        break

                    # Lazily create CSV only when save_csv is enabled and first real sample arrives
                    if csv_handle is None and self._save_csv and self._output_path is not None:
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
                        target_c = self._cooldown_target_c

                    enriched = analyzer.enrich_series(raw_list)
                    report = analyzer.analyze_samples(
                        enriched,
                        thermal_cliff_c=cliff_c,
                        cooldown_target_c=target_c,
                    )

                    with self._lock:
                        self._samples = enriched
                        self._latest_report = report
                        self._file_written = csv_writer is not None
                        self._device_connected = True
                        self._active_transport = used_transport
                        if dev_meta is not None:
                            self._device_info = dev_meta
                        self._state = "recording"
                        self._last_error = None
                        latest_sample = enriched[-1]
                        payload = {
                            "sample": latest_sample,
                            "report": report,
                            "device": self._device_info,
                            "status": {
                                "running": self._running,
                                "state": self._state,
                                "label": self._label,
                                "connection": self._connection_mode,
                                "active_transport": self._active_transport,
                                "device": self._device_info,
                                "output_file": self._output_file,
                                "save_csv": self._save_csv,
                                "file_written": self._file_written,
                                "device_connected": self._device_connected,
                                "last_error": self._last_error,
                                "cooldown_target_c": self._cooldown_target_c,
                                "sample_count": len(self._samples),
                            },
                        }

                    self._publish("sample", payload)

                elapsed = time.monotonic() - loop_started
                wait_time = max(0.25, self._interval_sec - elapsed)
                self._stop_event.wait(wait_time)
        finally:
            if native_session is not None:
                native_session.close()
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

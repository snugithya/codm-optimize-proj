"""Local threaded HTTP + Server-Sent Events (SSE) server for Thermal-Clamp Profiler.

Serves the zero-build static frontend from `web/` on http://127.0.0.1:8765 and
exposes JSON/SSE API endpoints backed strictly by `collector.py` and `analyzer.py`.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import queue
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

import analyzer
import collector

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
SSE_KEEPALIVE_SEC = 10.0

STATIC_MIME_OVERRIDES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}


class ProfilerHTTPServer(ThreadingHTTPServer):
    """Threaded HTTP server carrying shared collector and clean SSE shutdown state."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        base_dir: Path,
        web_dir: Path,
        live_collector: collector.LiveCollector,
        device_reader: Callable[[str], dict[str, Any]] = collector.read_device_metadata,
    ) -> None:
        self.base_dir = base_dir.resolve()
        self.web_dir = web_dir.resolve()
        self.live_collector = live_collector
        self.device_reader = device_reader
        self.shutdown_event = threading.Event()
        super().__init__(server_address, ProfilerRequestHandler)

    def shutdown(self) -> None:
        self.shutdown_event.set()
        self.live_collector.stop()
        super().shutdown()

    def handle_error(self, request: Any, client_address: Any) -> None:
        # Suppress benign client disconnect noise (e.g., browser closing SSE stream)
        _, exc, _ = sys.exc_info()
        if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
            return
        super().handle_error(request, client_address)


class ProfilerRequestHandler(BaseHTTPRequestHandler):
    """HTTP request handler for static files, JSON APIs, and SSE streaming."""

    protocol_version = "HTTP/1.1"
    server: ProfilerHTTPServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Keep console output clean; print concise server activity only for non-SSE errors
        return

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        length_header = self.headers.get("Content-Length", "0")
        try:
            length = int(length_header)
        except ValueError:
            raise ValueError("Invalid Content-Length header.")
        if length <= 0:
            return {}
        if length > 65536:
            raise ValueError("Request body too large.")
        raw = self.rfile.read(length)
        if not raw.strip():
            return {}
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("JSON body must be an object.")
        return parsed

    def _serve_static(self, req_path: str) -> None:
        rel = "index.html" if req_path in {"", "/"} else req_path.lstrip("/")
        if ".." in rel or "\\" in rel:
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden path."})
            return

        target = (self.server.web_dir / rel).resolve()
        try:
            target.relative_to(self.server.web_dir)
        except ValueError:
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden path."})
            return

        if not target.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Not found: {req_path}"})
            return

        data = target.read_bytes()
        mime = STATIC_MIME_OVERRIDES.get(target.suffix.lower())
        if not mime:
            guessed, _ = mimetypes.guess_type(str(target))
            mime = guessed or "application/octet-stream"

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _handle_get_runs(self) -> None:
        runs = collector.list_runs(self.server.base_dir)
        names = [r["file"] for r in runs]
        default_file = (
            "telemetry_baseline.csv"
            if "telemetry_baseline.csv" in names
            else (names[0] if names else None)
        )
        self._send_json(HTTPStatus.OK, {"runs": runs, "default_file": default_file})

    def _handle_get_analyze(self, query: dict[str, list[str]]) -> None:
        file_param = (query.get("file") or ["telemetry_baseline.csv"])[0].strip()
        cliff_raw = (query.get("cliff") or [None])[0]
        cooldown_raw = (query.get("cooldown_target") or [None])[0]

        cliff_c = analyzer.DEFAULT_THERMAL_CLIFF_C
        if cliff_raw is not None and cliff_raw != "":
            try:
                cliff_c = float(cliff_raw)
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid cliff parameter."})
                return

        cooldown_target_c = analyzer.DEFAULT_COOLDOWN_TARGET_C
        if cooldown_raw is not None and cooldown_raw != "":
            try:
                cooldown_target_c = float(cooldown_raw)
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid cooldown_target parameter."})
                return

        try:
            csv_path = collector.resolve_run_path(self.server.base_dir, file_param)
            replayer = collector.OfflineReplayer(csv_path)
            result = replayer.analyze(
                thermal_cliff_c=cliff_c,
                cooldown_target_c=cooldown_target_c,
            )
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        except FileNotFoundError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
            return
        except Exception as exc:  # noqa: BLE001
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Analysis failed: {exc}"})
            return

        self._send_json(HTTPStatus.OK, result)

    def _handle_get_compare(self, query: dict[str, list[str]]) -> None:
        baseline_param = (query.get("baseline") or ["telemetry_baseline.csv"])[0].strip()
        candidate_param = (query.get("candidate") or [baseline_param])[0].strip()
        align_mode = (query.get("align") or ["temp"])[0].strip().lower()
        cliff_raw = (query.get("cliff") or [None])[0]
        cooldown_raw = (query.get("cooldown_target") or [None])[0]

        if align_mode not in {"temp", "time"}:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid align mode (expected 'temp' or 'time')."})
            return

        cliff_c = analyzer.DEFAULT_THERMAL_CLIFF_C
        if cliff_raw is not None and cliff_raw != "":
            try:
                cliff_c = float(cliff_raw)
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid cliff parameter."})
                return

        cooldown_target_c = analyzer.DEFAULT_COOLDOWN_TARGET_C
        if cooldown_raw is not None and cooldown_raw != "":
            try:
                cooldown_target_c = float(cooldown_raw)
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid cooldown_target parameter."})
                return

        try:
            path_a = collector.resolve_run_path(self.server.base_dir, baseline_param)
            path_b = collector.resolve_run_path(self.server.base_dir, candidate_param)
            result = collector.compare_csv_files(
                path_a,
                path_b,
                align_mode=align_mode,
                thermal_cliff_c=cliff_c,
                cooldown_target_c=cooldown_target_c,
            )
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        except FileNotFoundError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
            return
        except Exception as exc:  # noqa: BLE001
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Comparison failed: {exc}"})
            return

        self._send_json(HTTPStatus.OK, result)

    def _handle_get_live_status(self) -> None:
        snap = self.server.live_collector.get_snapshot(include_series=True)
        self._send_json(HTTPStatus.OK, snap)

    def _handle_get_device(self, query: dict[str, list[str]]) -> None:
        conn = (query.get("connection") or ["auto"])[0].strip().lower()
        if conn not in collector.VALID_CONNECTIONS:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid connection mode."})
            return

        # Reuse cached live metadata immediately if live collector is connected
        snap = self.server.live_collector.get_snapshot(include_series=False)
        if snap.get("running") and snap.get("device_connected") and snap.get("device"):
            self._send_json(HTTPStatus.OK, {"connected": True, "device": snap["device"]})
            return

        try:
            info = self.server.device_reader(conn)
        except Exception as exc:  # noqa: BLE001
            self._send_json(HTTPStatus.OK, {"connected": False, "device": None, "error": str(exc)})
            return

        self._send_json(HTTPStatus.OK, {"connected": True, "device": info})

    def _write_sse(self, event_name: str, payload: dict[str, Any]) -> None:
        data_json = json.dumps(payload, ensure_ascii=False)
        frame = f"event: {event_name}\ndata: {data_json}\n\n".encode("utf-8")
        self.wfile.write(frame)
        self.wfile.flush()

    def _handle_sse_stream(self) -> None:
        self.close_connection = True
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        sub_queue = self.server.live_collector.subscribe()
        try:
            snapshot = self.server.live_collector.get_snapshot(include_series=True)
            self._write_sse("snapshot", snapshot)
            last_send = time.monotonic()

            while not self.server.shutdown_event.is_set():
                try:
                    msg = sub_queue.get(timeout=1.0)
                except queue.Empty:
                    if (time.monotonic() - last_send) >= SSE_KEEPALIVE_SEC:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                        last_send = time.monotonic()
                    continue

                self._write_sse(msg["event"], msg["data"])
                last_send = time.monotonic()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            self.server.live_collector.unsubscribe(sub_queue)

    def _handle_post_live_start(self) -> None:
        try:
            body = self._read_json_body()
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        label = str(body.get("label") or "live")
        interval_sec = body.get("interval_sec", collector.DEFAULT_POLL_INTERVAL_SEC)
        cliff_c = body.get("cliff_c", analyzer.DEFAULT_THERMAL_CLIFF_C)
        cooldown_target = body.get("cooldown_target_c")
        save_csv = body.get("save_csv", True)
        connection = str(body.get("connection") or "usb")

        try:
            status = self.server.live_collector.start(
                label=label,
                interval_sec=float(interval_sec),
                thermal_cliff_c=float(cliff_c),
                cooldown_target_c=float(cooldown_target) if cooldown_target is not None else None,
                save_csv=bool(save_csv),
                connection=connection,
            )
        except (ValueError, TypeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        self._send_json(HTTPStatus.OK, status)

    def _handle_post_live_config(self) -> None:
        try:
            body = self._read_json_body()
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        cooldown_target = body.get("cooldown_target_c")
        try:
            status = self.server.live_collector.update_config(
                cooldown_target_c=float(cooldown_target) if cooldown_target is not None else None,
            )
        except (ValueError, TypeError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        self._send_json(HTTPStatus.OK, status)

    def _handle_post_live_stop(self) -> None:
        status = self.server.live_collector.stop()
        self._send_json(HTTPStatus.OK, status)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path == "/api/runs":
            self._handle_get_runs()
            return
        if path == "/api/analyze":
            self._handle_get_analyze(query)
            return
        if path == "/api/compare":
            self._handle_get_compare(query)
            return
        if path == "/api/live/status":
            self._handle_get_live_status()
            return
        if path == "/api/device":
            self._handle_get_device(query)
            return
        if path in {"/api/live/stream", "/api/stream"}:
            self._handle_sse_stream()
            return

        self._serve_static(path)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path

        if path in {"/api/live/start", "/api/start"}:
            self._handle_post_live_start()
            return
        if path in {"/api/live/config", "/api/config"}:
            self._handle_post_live_config()
            return
        if path in {"/api/live/stop", "/api/stop"}:
            self._handle_post_live_stop()
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})


def create_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    base_dir: str | Path | None = None,
    web_dir: str | Path | None = None,
    live_collector: collector.LiveCollector | None = None,
    device_reader: Callable[[str], dict[str, Any]] = collector.read_device_metadata,
) -> ProfilerHTTPServer:
    """Create a configured ProfilerHTTPServer instance."""
    root = Path(base_dir).resolve() if base_dir is not None else Path(__file__).resolve().parent
    static_dir = Path(web_dir).resolve() if web_dir is not None else (root / "web")
    coll = live_collector if live_collector is not None else collector.LiveCollector(base_dir=root)
    return ProfilerHTTPServer(
        (host, port),
        base_dir=root,
        web_dir=static_dir,
        live_collector=coll,
        device_reader=device_reader,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="iOS USB Thermal-Clamp Profiler local server")
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"Bind host (default: {DEFAULT_HOST})")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"Bind port (default: {DEFAULT_PORT})")
    args = parser.parse_args()

    srv = create_server(host=args.host, port=args.port)
    url = f"http://{args.host}:{args.port}"
    print(f"Thermal-Clamp Profiler running at {url}", flush=True)
    print("Press Ctrl+C to stop.", flush=True)

    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nShutting down Thermal-Clamp Profiler...")
    finally:
        srv.shutdown_event.set()
        srv.live_collector.stop()
        srv.server_close()


if __name__ == "__main__":
    main()

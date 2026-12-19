# agents.md — Architectural Invariants & Rules

These invariants are mandatory for all coding agents modifying `codm-optimize-proj`. Do not violate them when adding features or fixing bugs.

## 1. Runtime & Resource Budget
* **Pure Python 3 backend + zero-build vanilla HTML/CSS/JS frontend.** Do NOT introduce Node.js, npm, React build pipelines, Electron, Docker, or heavy ORMs.
* **Minimal dependencies:** Prefer Python standard library (`http.server`, `threading`, `csv`, `json`, `statistics`, `unittest`) plus `pymobiledevice3` (already installed in `.venv`). Any third-party JS charting must work offline or via a single lightweight self-contained `<canvas>` renderer (preferred: zero-dependency HTML5 `<canvas>`).
* **Low RAM / CPU footprint:** Backend polling and SSE streaming must stay lightweight on low-spec Windows machines without spawning unbounded threads or leaking memory during 60+ minute sessions.

## 2. Module Boundaries (Separation of Concerns)
* `analyzer.py` — **Pure, stateless telemetry math.** Zero I/O, zero `pymobiledevice3` imports, zero HTTP code. Takes lists of sample dicts and returns summary stats, heating slope (`°C/min`), thermal-clamp detection events, voltage-sag flags, and time-to-throttle predictions.
* `collector.py` — **Hardware acquisition layer.** Wraps `pymobiledevice3` battery reads, normalizes fields, handles disconnects cleanly, and writes CSV logs. Must support an offline CSV replay mode so the UI and server can be tested without an iPhone plugged in.
* `server.py` — **Local HTTP + Server-Sent Events (SSE) server** serving static frontend files (`web/`) and JSON/SSE endpoints (`/api/stream`, `/api/runs`, `/api/analyze`, `/api/start`, `/api/stop`).
* `web/` — Static UI (`index.html`, `app.js`, `styles.css`). No business logic or clamp-detection math in JS—UI only renders values computed by `analyzer.py`.
* Keep `logger.py` and `pack.py` working and backward-compatible.

## 3. Telemetry Data Invariants
* **Canonical CSV Schema (DO NOT BREAK):**
  `timestamp,temp_c,voltage_mv,amperage_ma,power_w,soc_pct,charging`
* **Temperature normalization:** If raw iOS `Temperature` > `100`, divide by `100.0` (centidegrees to °C).
* **Unsigned 64-bit current wraparound:** If `InstantAmperage > 2**63`, subtract `2**64` so discharge currents are negative integers in mA.
* **ANSI hygiene:** Any CLI subprocess call to `pymobiledevice3` must pass `NO_COLOR=1` and strip ANSI escape codes before JSON parsing.
* **Sensor refresh deduplication:** iOS only refreshes battery sensors roughly every ~20 seconds even when polled every 2–3 seconds. Slope (`dT/dt`) and clamp-detection math in `analyzer.py` MUST account for repeated identical samples (deduplicate sensor updates or use time-based windows, never raw row counts).

## 4. Clamp Detection & Verification Invariants
* **Thermal-clamp signature (calibrated on `telemetry_baseline.csv`):**
  1. Battery temperature reaches a high plateau (`>= 39.8 °C`) after a prior heating phase.
  2. Prior to the plateau, battery current showed active load/overflow (`<= -20 mA` spikes while on USB, or sustained discharge).
  3. Once the plateau is reached, net battery current collapses to near-zero (`-5 mA <= amperage_ma <= +5 mA`) for a sustained window (`>= 90 seconds`) while voltage remains flat (`delta <= 10 mV`).
* **Automated Regression Test Requirement:** Every change to `analyzer.py` or `collector.py` must pass `python -m unittest discover -s tests`. The test suite MUST include a regression test running `analyzer.py` directly against `telemetry_baseline.csv` and asserting:
  * Duration = `1131` seconds (`18m 51s`)
  * Peak temp = `40.59 °C`
  * Clamp detected = `True`, with clamp timestamp between `13.5` and `14.5` minutes (`07:08:00`–`07:09:30`)
  * Voltage sag detected = `False` (min voltage `4279 mV` >= `3600 mV`)
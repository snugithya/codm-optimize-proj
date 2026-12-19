# iOS Thermal-Clamp Profiler (`codm-optimize-proj`)

A lightweight, cross-platform **USB & Wireless Wi-Fi iPhone thermal, power, and voltage profiler** for diagnosing mobile gaming FPS collapse on Windows, macOS, and Linux — built with **pure Python 3** and a **zero-build, zero-dependency HTML5 `<canvas>` dashboard**.

> **Honest Scope Note:** On stock (non-jailbroken) iOS, no safe software can modify game FPS or disable iOS thermal throttling. This tool is an empirical diagnostic profiler and cooldown monitor so you can measure real hardware behavior (thermal clamping vs. battery voltage sag), time cooldowns between matches, and objectively prove whether physical/settings changes (case off, fan/cooler, brightness, Airplane Mode + Wi-Fi, battery health) actually work.

---

## Features

- **USB & Wireless Wi-Fi Telemetry (`Auto` Failover):** Uses persistent native async `pymobiledevice3` `DiagnosticsService` (~30 ms/poll over Wi-Fi) with seamless USB ↔ Wi-Fi failover and clean disconnect recovery.
- **Dual-Mode Thermal-Clamp Detection:**
  - **USB Mode:** Detects `>= 39.8 °C` plateau where battery overflow current collapses into `[-5, +5] mA` with flat voltage (`Δ <= 10 mV`) for `>= 90 s`.
  - **Unplugged / Battery-Only Mode:** Detects `>= 39.8 °C` flat plateau (`<= 0.30 °C` span, `>= 90 s`) where prior `>= 5.0 W` combat bursts collapse to a throttled power ceiling while discharging.
- **Voltage-Sag Detection & Battery Health Panel:** Flags `< 3,600 mV` or `>= 250 mV` load drops and surfaces privacy-safe hardware metadata (iPhone model, iOS version, battery cycle count, real capacity health `%`, and live `PowerTelemetryData.SystemLoad` watts).
- **"Cool Enough to Play" Cooldown Target Alert:** Adjustable play target temp (default `35.0 °C`) with live cooldown ETA (`~X.X min`), green chart target line, synthesized Web Audio chime, optional Desktop Notification, and **Save CSV** watch-only mode for between-match cooldowns.
- **A/B Experiment Comparator (`Compare Runs`):** Aligns any two CSV runs by common starting temperature (or `00:00` time), computes heating-slope delta (`°C/min`), separates thermal clamping from voltage sag, overlays synchronized 3-panel traces, and emits an objective **`PASS / REJECT`** verdict.
- **One-Click Shareable Reports:** Export privacy-safe dark-mode **PNG Benchmark Cards** and structured **JSON Reports** for both single runs and A/B comparisons (personal phone name, serial, and UDID are never exported).

---

## Quick Start (Windows)

### Prerequisites
1. Windows with standalone **iTunes** (for Apple Mobile Device Service / USB drivers) and your iPhone trusted once via USB.
2. Python 3 virtual environment with `pymobiledevice3`:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\pip install pymobiledevice3
   ```

### Launch (One-Click)
Double-click **`start_profiler.bat`** — it starts the local server and opens `http://127.0.0.1:8765` in your browser automatically.

*(Or run manually from PowerShell inside the repo folder:)*
```powershell
.\.venv\Scripts\python.exe server.py
```

### Enable Wireless Wi-Fi Mode (One-Time Setup)
With your iPhone plugged in via USB and unlocked, run once:
```powershell
.\.venv\Scripts\python.exe -m pymobiledevice3 lockdown wifi-connections on
```
After that, unplug your iPhone (stay on the same Wi-Fi network), open **Live USB Monitor**, choose **Auto (USB / Wi-Fi)** or **Wi-Fi (Wireless)**, and click **Start Recording**.

---

## Architecture & Module Boundaries

Strictly adheres to [agents.md](agents.md):
- **`analyzer.py`** — Pure, stateless telemetry math (zero I/O, zero `pymobiledevice3`, zero HTTP).
- **`collector.py`** — Hardware acquisition (native async `DiagnosticsService` + CLI fallback with `NO_COLOR=1` and ANSI stripping) and offline CSV replay.
- **`server.py`** — Threaded stdlib `http.server` + SSE (`/api/runs`, `/api/analyze`, `/api/compare`, `/api/device`, `/api/live/*`).
- **`web/`** — Pure presentation (`index.html`, `styles.css`, `app.js`) with zero telemetry math in JS and zero npm/CDN dependencies.
- **`logger.py` & `pack.py`** — Original standalone CLI scripts preserved unchanged.

Canonical CSV schema:
```text
timestamp,temp_c,voltage_mv,amperage_ma,power_w,soc_pct,charging
```

---

## Running Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

---

## License

Licensed under **GNU General Public License v3.0 (GPL-3.0)** — see [LICENSE](LICENSE).

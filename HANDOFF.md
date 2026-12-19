# Project Handoff — iOS Thermal-Clamp Profiler & Optimization R&D

**Repository:** `https://github.com/snugithya/codm-optimize-proj.git`  
**Local Path:** `D:\Personal Projects\CODM optimize proj`  
**Active Target:** Phase 1 — Cross-Platform USB & Wireless Thermal-Clamp Profiler (**Milestones 1, 2 & 3 COMPLETE — v1.0 Ready!**)  
**Paused Target:** Phase 2 — Automated AI Discovery Loop (`OpenEvolve`) for Low-Resource Mobile Rendering/Pacing  
**Last Updated:** 2026-12-19

---

## 1. Environment & Working Assets

* **Test Device:** iPhone 13 (`iPhone14,5`, A15 Bionic, 4 GB RAM, iOS `27.2.1`, **`1,137` battery cycles**, `2,442 / 3,208 mAh` nominal capacity ≈ `76.1%` / 77% reported battery health).
* **Host Setup:** Windows + standalone iTunes desktop installer (Apple Mobile Device Service working & paired) + Python `.venv` (`Python 3.15.1` + `pymobiledevice3`).
* **Wireless Setup:** Apple `EnableWifiConnections` enabled (`pymobiledevice3 lockdown wifi-connections on`); verified live wireless polling over home Wi-Fi via `pymobiledevice3 diagnostics battery single --mobdev2` (~3.2 s/poll, full `IOPMPowerSource` + `PowerTelemetryData` available wirelessly).
* **Current Codebase:**
  * `analyzer.py` — Pure, stateless telemetry math engine (zero I/O, zero `pymobiledevice3`/HTTP imports): canonical parsing, centidegree & exact-integer 64-bit `InstantAmperage` wraparound normalization, iOS ~20 s sensor deduplication, sliding-window OLS heating slopes (`°C/min`), thermal-clamp detection, voltage-sag detection (`< 3600 mV` or `>= 250 mV` load drop), time-to-throttle predictor, between-match **"Cool Enough to Play"** cooldown readiness/ETA engine, and **Milestone 2 A/B comparator** (starting-temperature alignment, thermal-clamp vs. voltage-sag bottleneck separation, objective `PASS / REJECT` verdict).
  * `collector.py` — Resilient hardware acquisition + offline replay layer: `usb`, `wifi` (`--mobdev2`), and `auto` (seamless USB ↔ Wi-Fi failover) transports with `NO_COLOR=1` and ANSI stripping; lazy collision-safe CSV logging (`telemetry_<label>.csv`); watch-only (`save_csv=False`) cooldown mode; live threshold reconfiguration (`update_config`); offline replay & A/B file loader.
  * `server.py` — Local `ThreadingHTTPServer` on `http://127.0.0.1:8765` serving `web/` and endpoints: `GET /api/runs`, `GET /api/analyze`, `GET /api/compare`, `GET /api/live/status`, `POST /api/live/start` (`/api/start`), `POST /api/live/config` (`/api/config`), `POST /api/live/stop` (`/api/stop`), `GET /api/live/stream` (`/api/stream` SSE).
  * `web/` (`index.html`, `styles.css`, `app.js`) — Zero-build, zero-dependency dark-mode engineering dashboard:
    * 3 modes: **Inspect Saved Run**, **Compare Runs (A/B)**, and **Live Monitor (Auto / Wi-Fi / USB)**.
    * **Cooldown Target Alert:** Adjustable Play Target Temp (`28.0–39.5 °C`, default `35.0 °C`), green dashed target line on Panel 1, 6th Cooldown KPI card, synthesized Web Audio chime (+ Test Chime), optional Desktop Notification, dynamic browser tab title, and **Save CSV** watch-only toggle.
    * **High-DPI HTML5 `<canvas>` 3-Panel Synchronized Charts** (`Temp °C`, `Net Current mA`, `Voltage mV`) with synchronized hover crosshair and A/B overlay support (fixed CSS heights, width-only debounced `ResizeObserver`).
  * `tests/` (`test_analyzer.py`, `test_collector_server.py`) — **34/34 passing `unittest` tests** covering architectural invariants, baseline regression (`telemetry_baseline.csv`), normalization edge cases, cooldown math, A/B comparator verdicts, Wi-Fi/Auto failover, HTTP/SSE APIs, path-traversal protection, and DOM ID contract.
  * `logger.py` & `pack.py` — Untouched and backward-compatible.

---

## 2. Real Empirical Telemetry Gathered (6 Full BR Matches)

All datasets follow the canonical CSV schema (`timestamp,temp_c,voltage_mv,amperage_ma,power_w,soc_pct,charging`):

| File | Map & Conditions | Duration (Updates) | Temp (Start → Peak → End) | Heating Slope (`°C/min`) | Voltage (Min / Mean / Max Drop) | Power (Avg / Peak Disch) | Battery SoC | Thermal Clamp? | vs. Baseline (`PASS/REJECT`) |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `telemetry_baseline.csv` | **Verdansk BR**, USB, case ON, Low+Max FPS | `18m 51s` (50) | `37.19 → 40.59 → 40.29 °C` (`40 °C` @ `11m 15s`) | `+0.282` (peak `+0.431`) | `4,279 / 4,298 mV` (`35 mV`, `OK`) | `0.112 W` / `-271 mA` (`1.16 W`) | `95% → 95%` | **YES @ `13m 53s` (`40.59 °C`)** | Reference Baseline |
| `telemetry_isolated_usb_1.csv` | **Isolated BR**, USB charging, cool start | `16m 11s` (51) | `32.39 → 38.69 → 38.69 °C` | `+0.389` (peak `+0.535`) | `4,060 / 4,140 mV` (`76 mV`, `OK`) | `1.614 W` / `-416 mA` (`1.69 W`) | `73% → 76%` | **NO** | *(Different map)* |
| `telemetry_isolated_usb_2.csv` | **Isolated BR**, USB (charging paused @ 80%) | `19m 39s` (62) | `38.79 → 39.59 → 39.59 °C` | `+0.034` (peak `+0.136`) | `4,138 / 4,164 mV` (`46 mV`, `OK`) | `1.191 W` / `-106 mA` (`0.44 W`) | `76% → 80%` | **NO** | *(Different map)* |
| `telemetry_isolated_wifi_1.csv` | **Isolated BR**, Wi-Fi unplugged | `17m 37s` (56) | `38.29 → 40.19 → 39.29 °C` (`40 °C` @ `16m 02s`) | `+0.088` (peak `+0.391`) | `3,885 / 4,026 mV` (`202 mV`, `WARNING`) | `2.916 W` / `-2,235 mA` (`8.68 W`) | `80% → 73%` | **NO** | *(Different map)* |
| `telemetry_isolated_wifi_2.csv` | **Isolated BR**, Wi-Fi unplugged | `16m 39s` (55) | `37.50 → 39.29 → 39.00 °C` | `+0.155` (peak `+0.408`) | `3,817 / 3,898 mV` (`116 mV`, `OK`) | `2.910 W` / `-1,643 mA` (`6.27 W`) | `71% → 62%` | **NO** | *(Different map)* |
| `telemetry_verdansk_wifi_1.csv` | **Verdansk BR**, Wi-Fi unplugged, **case OFF**, cooled start (`≤ 35 °C`) | `18m 03s` (62) | `34.89 → 40.00 → 39.69 °C` (`40 °C` @ `15m 55s`) | `+0.363` (peak `+0.515`) | `3,725 / 3,795 mV` (`119 mV`, `WARNING`) | `3.542 W` / `-1,835 mA` (`6.85 W`) | `60% → 48%` | **YES (Unplugged) @ `16m 32s` (`40.00 °C`)** | **REJECT** (clamped `4m 37s` earlier from `37.19 °C`; faster `+0.036 °C/min` unplugged heating) |

### Key Verdansk A/B Result (`telemetry_baseline.csv` vs. `telemetry_verdansk_wifi_1.csv`)
* **Verdict:** **`REJECT`** (matches real-world severe final-circle lag reported by user!).
* **Why Unplugged Heated Faster Despite Case OFF:** Starting cool at `34.89 °C` delayed `40.0 °C` from `11m 15s` to `15m 55s`, **but** once aligned at `37.19 °C`, pulling `3.54 W` avg (`6.85 W` peaks) through the degraded **1,138-cycle (`76.0%` capacity)** battery generated heavy internal `I²R` cell heat (`+0.318` vs. `+0.282 °C/min`), hitting an unplugged thermal clamp at **`16m 32s` (`14:13:59`, `40.00 °C`)** where `6.85 W` combat bursts collapsed to a flat `3.64 W` ceiling for `2m 35s`.

---

## 3. Hard Engineering Findings (Do Not Re-Litigate)

1. **Root Cause on USB:** Pure **thermal throttling**, not voltage sag (`telemetry_baseline.csv` stayed `4,279–4,314 mV`). Core thermal balance is `T_steady = T_ambient + P_total * R_thermal`.
2. **Map Power Load Difference (Measured Unplugged):** Verdansk BR draws **`3.54 W` average** vs. Isolated BR **`2.91 W` average** (**+22% higher average power**). Always run A/B comparisons strictly **same map vs. same map**.
3. **USB Charging Heat vs. Unplugged Cell `I²R` Heat:**
   * Active USB charging (`73% → 76%` in `isolated_usb_1`) pushes heating slope to `+0.389 °C/min` by stacking ~2 W of battery charging heat onto gaming heat.
   * Playing unplugged forces all `3.54 W` (with `6.85–8.68 W` combat spikes) through the degraded **1,137-cycle / 76.1%-capacity** cell, creating internal `I²R` battery heating (`+0.335 °C/min` above `37.19 °C` vs. `+0.282 °C/min` on non-charging 95% USB pass-through).
   * Even with that extra cell heating, **cooled start (`34.89 °C`) + case OFF** still beat the USB case-ON baseline and avoided clamping.
4. **Unplugged Voltage Headroom Tracks SoC (Degraded Battery Risk Below ~40%):**
   * Observed minimum unplugged voltage dropped monotonically with SoC: `80→73%` (`3,885 mV`, `202 mV` dip @ `8.68 W`) → `71→62%` (`3,817 mV`) → `60→48%` (`3,725 mV`, `WARNING`, only `125 mV` above the `3,600 mV` sag floor).
   * Playing Verdansk unplugged below `~40%` battery on this 1,137-cycle cell is high-risk for dipping `< 3,600 mV` (**voltage sag**).
5. **Stock iOS Sandbox Limits:** No safe, non-jailbreak software or App Store "game booster" can inject into CoD:M, control game FPS, or alter iOS clock/thermal policies. Beating thermal clamping on stock iOS comes strictly from lowering starting temperature (cooldown waits), reducing `R_thermal` (case OFF + airflow), lowering `P_total` (brightness / Airplane Mode + Wi-Fi), and avoiding charging heat or low-SoC voltage sag.
6. **Why Existing iOS Tools Fall Short & Why Manual RL Was Scrapped:**
   * Daemon killers (`Nugget`, `thermalmonitordDisabler`) rely on exploits patched on iOS 27 and remove battery thermal safety.
   * On-device loopback tools (`LocalDevVPN`) require Mac/dev certs; macOS GUIs (`Phosphor`) don't support Windows.
   * True AI discovery loops need fast automated evaluation and deep action spaces, not 20-minute manual BR matches.

---

## 4. Phase 1 Roadmap — USB & Wireless Thermal-Clamp Profiler

* **Milestone 1 (Core Engine + Live Dashboard) — COMPLETE:**
  * `analyzer.py`, `collector.py`, `server.py`, zero-dependency dark-mode HTML5 `<canvas>` dashboard in `web/`, real-time SSE streaming + offline CSV replay, thermal-clamp & voltage-sag detectors, time-to-throttle countdown, **Cooldown Target Alert** (default `35.0 °C`, Web Audio chime, optional Desktop Notification, watch-only `Save CSV` toggle), and **Wireless Wi-Fi (`--mobdev2`) + Auto USB↔Wi-Fi failover**.
* **Milestone 2 (A/B Experiment Comparator) — COMPLETE:**
  * **Compare Runs (A/B)** tab (`GET /api/compare`) with starting-temperature alignment (+ automatic time fallback & manual toggle), aligned heating-slope delta (`°C/min` & `%`), matched peak-temp delta, thermal-clamp vs. voltage-sag bottleneck separation, 3-panel synchronized A/B overlay chart, and objective **`PASS / REJECT`** verdict with criteria scorecard.
* **Milestone 3 (One-Click Shareable Reports & Polish) — COMPLETE:**
  * Dual-mode **Thermal-Clamp Detection** (USB + Unplugged battery-only power-ceiling suppression calibrated on `telemetry_verdansk_wifi_1.csv`).
  * Fast persistent native async `pymobiledevice3` `DiagnosticsService` polling (~30 ms/poll over Wi-Fi) with clean reconnect and CLI fallback.
  * Privacy-safe **Device & Battery Health Metadata + Total System Watts** panel (`/api/device` + live SSE updates: model, iOS version, cycle count, capacity health `%`, `SystemLoad` W).
  * One-click offline **Export PNG Benchmark Card** & **Export JSON** for both single runs and A/B comparisons.
  * Double-click **`start_profiler.bat`** Windows launcher, full **`README.md`**, and **GPL-3.0 `LICENSE`**.

---

## 5. High-Leverage Next Experiments & Upgrades

### A. Next Hardware Verification Runs (Verdansk BR)
* **Experiment 1 — Best-Case Thermal Ceiling (No Cell `I²R` Heat + Case OFF + Airflow):** Start at `≤ 35 °C`, case OFF, direct fan airflow on bare back, battery at `80–95%` on USB (non-charging pass-through) *or* unplugged above `70%` — test whether Verdansk peak stays `< 38 °C`.
* **Experiment 2 — Low-Battery Voltage-Sag Floor Check:** Record one unplugged Wi-Fi Verdansk run when battery naturally sits around `~30–40%` SoC (`verdansk_wifi_lowbatt`) to pinpoint the exact SoC where `voltage_mv` crosses `< 3,600 mV`.

### B. Deeper Hardware Telemetry (Phase 1 Upgrades)
* **True Total System Power (`PowerTelemetryData`):** Already confirmed present in this iPhone's `diagnostics battery single` JSON (`SystemLoad`, `SystemPowerIn`, `SystemCurrentIn`, `SystemVoltageIn`, `AdapterDetails.Watts`, `ChargerData.TimeChargingThermallyLimited`). Surfacing total system watts alongside battery overflow watts will reveal exact SoC throttling both on USB and unplugged.
* **Unplugged Battery-Only Clamp Detection:** Extend `analyzer.py` with a secondary battery-only clamp signature (detecting sustained power collapse from `>= 3.5 W` to a flat `~2.0–2.5 W` ceiling while `temp_c >= 40.3 °C` and `charging == False`), without breaking the USB baseline clamp invariants in `agents.md`.
* **Direct Python API Migration:** Replace per-poll CLI subprocesses with `pymobiledevice3`'s native Python `DiagnosticsService` over persistent USB / `mobdev2` connections to cut Windows CPU overhead and drop Wi-Fi poll time from ~3.2 s to < 0.5 s.
* **CPU / RAM / Energy Correlation Without a Mac:** Optional iOS 17+ developer tunnel (`sysmon` / `energy`) to separate thermal clamping from 4 GB RAM pressure.

### C. Phase 2 — Automated AI Discovery Loop (Resume After Phase 1)
Run an automated evolutionary discovery loop (`OpenEvolve` / MAP-Elites on cloud GPU compute) guarded by fast edge-case evaluators:
1. **Target 1 — Zero-NN Mobile Frame Synthesizer:** Evolve an ultra-cheap pure-math / tiny-kernel interpolator tested on real Verdansk screen recordings (180° flicks, scopes, smoke, distant targets) scored on `runtime_ms` + edge-weighted SSIM + ghosting/HUD-smear penalties.
2. **Target 2 — Predictive Thermal-Pacing Governor:** Calibrate a fast physics simulator directly from Phase 1's real CSV logs (heating slope + clamp ceiling + hysteresis + unplugged `I²R` heating) and evolve a proactive dynamic resolution/FPS controller that eliminates `60 → 5 FPS` panic cliffs.
3. **Target 3 — Perceptual Shader / Overdraw Crusher:** Evolve simplified mobile fragment shaders (smoke, foliage, PBR passes) compiled and timed automatically under strict perceptual error caps.

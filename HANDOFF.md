\# Project Handoff — iOS Thermal-Clamp Profiler \& Optimization R\&D



\*\*Repository:\*\* `https://github.com/snugithya/codm-optimize-proj.git`

\*\*Local Path:\*\* `D:\\Personal Projects\\CODM optimize proj`

\*\*Active Target:\*\* Phase 1 — Cross-Platform USB Thermal-Clamp Profiler (Windows/macOS/Linux)

\*\*Paused Target:\*\* Phase 2 — Automated AI Discovery Loop (`OpenEvolve`) for Low-Resource Mobile Rendering/Pacing



\---



\## 1. Environment \& Working Assets



\* \*\*Test Device:\*\* iPhone 13 (A15 Bionic, 4 GB RAM, 77% battery health, iOS 27.2.1).

\* \*\*Host Setup:\*\* Windows + standalone iTunes desktop installer (Apple Mobile Device Service working and paired) + Python `.venv` with `pymobiledevice3`.

\* \*\*Existing Files:\*\*

&#x20; \* `logger.py` — Polls `pymobiledevice3 diagnostics battery single` every \~2–3 s, handles 64-bit unsigned `InstantAmperage` wraparound, writes `telemetry\_<label>.csv`.

&#x20; \* `pack.py` — Summarizes telemetry CSVs into `history.json` and builds an audit prompt.

&#x20; \* `telemetry\_baseline.csv` — Full 18m 51s \*Call of Duty: Mobile\* Battle Royale (Verdansk) baseline dataset.



\---



\## 2. Real Telemetry Gathered (`telemetry\_baseline.csv`)



\*\*Run Conditions:\*\* CoD:M Battle Royale (Verdansk), Low graphics + Max FPS, phone case ON, tethered to laptop USB port, fresh reinstall.

\*\*Observed Gameplay:\*\* Smooth early/mid game; severe lag during the final 3–4 minutes; unplayable \*\*3–10 FPS\*\* collapse in the final minute.



| Metric | Measured Value | Engineering Interpretation |

| :--- | :--- | :--- |

| \*\*Duration \& Cadence\*\* | `18m 51s` (`06:54:51`–`07:13:42`), 378 rows (\~3.0 s poll) | iOS refreshed the underlying battery sensor 50 times (\~20 s median interval). |

| \*\*Battery Temp\*\* | `37.19 °C` start → `36.89 °C` min → `40.59 °C` peak → `40.29 °C` end | Crossed `40.00 °C` at `11m 15s`; hit hard clamp ceiling (`40.59 °C`) at `13m 53s`. |

| \*\*Heating Slope\*\* | `+0.374 °C/min` (min 1–7) → `+0.192 °C/min` (min 7–13.9) | Linear average `+0.284 °C/min`; started hot with only `3.4 °C` of headroom. |

| \*\*Battery Voltage\*\* | `4,279–4,314 mV` (mean `4,298 mV`; flat `4,296 mV` last 4 min) | \*\*Rules out battery voltage sag\*\* while tethered to USB. |

| \*\*Battery Charge\*\* | `95%` flat start to finish (`IsCharging` went `False` at `0m 15s`) | USB carried steady-state baseline power; active charging paused by iOS. |

| \*\*Battery Net Current\*\* | Combat spikes to `-271 mA` (`1.160 W` at `11m 55s`), then `0` to `+1 mA` | \*\*Smoking gun:\*\* zero battery overflow after `13m 53s`—iOS clamped A15 clocks below USB supply (\~2.5 W), holding the clamp through the final 5 minutes even as temp dipped to `40.29 °C` (thermal hysteresis). |



\---



\## 3. Hard Engineering Findings (Do Not Re-Litigate)



1\. \*\*Root Cause on USB:\*\* Pure \*\*thermal throttling\*\*, not voltage sag. Core thermal balance is `T\_steady = T\_ambient + P\_total \* R\_thermal`.

2\. \*\*Stock iOS Sandbox Limits:\*\* No safe, non-jailbreak software or App Store "game booster" can inject into CoD:M, kill background processes, or alter iOS clock/thermal policies. Apple's built-in Game Mode already covers OS-level priority.

3\. \*\*Why Existing iOS Tools Fall Short:\*\*

&#x20;  \* Daemon killers (`Nugget`, `thermalmonitordDisabler`) rely on exploits patched on iOS 27 (data-loss risk) and strip critical battery heat safety.

&#x20;  \* On-device loopback tools (`LocalDevVPN`) face App Store removal and require a Mac/paid dev certs to build and distribute cleanly.

&#x20;  \* Desktop `pymobiledevice3` GUIs (e.g., `Phosphor`) are macOS-only; Windows lacks a dedicated gaming thermal-clamp profiler.

4\. \*\*Why Manual RL on CoD:M Was Scrapped:\*\* True AI discovery loops require a deep editable action space, sub-second automated scoring, and low noise—the exact opposite of 20-minute manual BR matches with \~5 coarse settings toggles.



\---



\## 4. Phase 1 Roadmap — USB Thermal-Clamp Profiler (Build Now)



Turn `logger.py` into a lightweight, cross-platform desktop profiler with a local browser UI and zero heavy runtimes:



\* \*\*Milestone 1 (Core Engine + Live Dashboard):\*\* Real-time USB streaming + offline CSV replay (`telemetry\_baseline.csv`), live 3-panel chart (`temp\_c`, `amperage\_ma`, `voltage\_mv`), automatic \*\*Thermal-Clamp Detector\*\*, and \*\*Time-to-Throttle\*\* countdown.

\* \*\*Milestone 2 (A/B Experiment Comparator):\*\* Load any two CSV runs aligned by starting temperature, compute heating-slope delta (`°C/min`), separate thermal clamping from voltage sag, and emit an objective \*\*PASS / REJECT\*\* verdict.

\* \*\*Milestone 3 (One-Click Shareable Reports \& Polish):\*\* Export clean multi-panel PNG + JSON benchmark cards, add device metadata (model/iOS version/battery cycle count \& health), and package cleanly for public GitHub release.



\---



\## 5. High-Leverage Areas to Explore \& Improve Further



\### A. Deeper Hardware Telemetry (Phase 1 Upgrades)

\* \*\*True Total System Power (Not Just Battery Overflow):\*\* While on USB, `InstantAmperage` only reveals overflow drawn from the cell. Explore `pymobiledevice3`'s `DiagnosticsService` → `IOPMPowerSource` (`PowerTelemetryData`, `AdapterDetails`, `BatteryData`) to read total adapter input watts alongside battery draw.

\* \*\*CPU / RAM / Energy Correlation Without a Mac:\*\* `pymobiledevice3` supports no-root tunnels on Windows/Linux for iOS 17+ developer services (`sysmon`, `energy`). Adding optional process CPU \& memory tracking lets the profiler prove whether a final-circle FPS drop was thermal clamping or 4 GB RAM pressure.

\* \*\*Direct Python API Migration:\*\* Replace per-poll CLI subprocesses with `pymobiledevice3`'s native Python `DiagnosticsService` (`get\_battery\_info()` / `ioregistry()`) to slash Windows CPU overhead and cut poll jitter.

\* \*\*Battery-Only vs. USB Comparison:\*\* Capture one unplugged/low-charge baseline later (using a short-poll or wireless tunnel if supported) to see if degraded 77% battery health introduces voltage sag + extra `I^2 \* R` cell heating when off USB.

\* \*\*One Decisive CoD:M Verification Run:\*\* Whenever ready to fix personal gameplay, run one full Verdansk match with case OFF, \~45% brightness, Airplane Mode + Wi-Fi, rebooted phone, and direct fan airflow on the bare back—then compare against `telemetry\_baseline.csv` in Milestone 2.

\* \*\*Open-Source License Check:\*\* `pymobiledevice3` is licensed under \*\*GPL-3.0\*\*. Keep this tool open-source under a GPL-3.0-compatible license (or isolate any CLI invocation cleanly) before public distribution.



\### B. Phase 2 — Automated AI Discovery Loop (Resume After Phase 1)

Run an automated evolutionary discovery loop (`OpenEvolve` / MAP-Elites on cloud GPU compute) guarded by ruthless edge-case evaluators so hallucinations fail in < 2 seconds:

1\. \*\*Target 1 — Zero-NN Mobile Frame Synthesizer:\*\* Evolve an ultra-cheap pure-math / tiny-kernel interpolator tested on real Verdansk screen recordings (180° flicks, scopes, smoke, distant targets) scored on `runtime\_ms` + edge-weighted SSIM + ghosting/HUD-smear penalties.

2\. \*\*Target 2 — Predictive Thermal-Pacing Governor:\*\* Calibrate a fast physics simulator directly from Phase 1's real CSV logs (heating slope + clamp ceiling + hysteresis) and evolve a proactive dynamic resolution/FPS controller that eliminates `60 → 5 FPS` panic cliffs.

3\. \*\*Target 3 — Perceptual Shader / Overdraw Crusher:\*\* Evolve simplified mobile fragment shaders (smoke, foliage, PBR passes) compiled and timed automatically under strict perceptual error caps.


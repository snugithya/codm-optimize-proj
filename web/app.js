/**
 * Thermal-Clamp Profiler Frontend — Pure Presentation & HTML5 Canvas Renderer
 *
 * Architectural invariant (agents.md):
 * Zero telemetry math or clamp-detection logic lives in JS.
 * All metrics, slopes, clamp flags, voltage health, and countdowns are
 * computed exclusively by analyzer.py on the backend.
 */
(() => {
  "use strict";

  const PAD_LEFT = 68;
  const PAD_RIGHT = 24;
  const PAD_TOP = 26;
  const PAD_BOTTOM_INNER = 16;
  const PAD_BOTTOM_AXIS = 28;

  const BASE_TITLE = "Thermal-Clamp Profiler — iOS USB Telemetry";
  const STORAGE_KEYS = {
    cooldownTarget: "tcp_cooldown_target_c",
    soundEnabled: "tcp_cooldown_sound",
    connectionMode: "tcp_connection_mode",
  };

  const COLORS = {
    grid: "rgba(148, 163, 184, 0.11)",
    axisText: "#8394ab",
    tempLine: "#fb923c",
    tempFillTop: "rgba(251, 146, 60, 0.22)",
    tempFillBot: "rgba(251, 146, 60, 0.0)",
    thresh40: "#f59e0b",
    readyTarget: "#22c55e",
    clampLine: "#ff4d6d",
    cmpBaseline: "#f59e0b",
    cmpCandidate: "#38bdf8",
    cmpAlignLine: "#a78bfa",
    clampZone: "rgba(255, 77, 109, 0.09)",
    preClampZone: "rgba(245, 158, 11, 0.07)",
    currentLine: "#38bdf8",
    currentZero: "rgba(148, 163, 184, 0.35)",
    currentBand: "rgba(255, 77, 109, 0.08)",
    currentNegFill: "rgba(56, 189, 248, 0.20)",
    voltageLine: "#34d399",
    voltageFillTop: "rgba(52, 211, 153, 0.16)",
    voltageFillBot: "rgba(52, 211, 153, 0.0)",
    voltageSagLine: "#ff4d6d",
    crosshair: "rgba(226, 232, 240, 0.45)",
  };

  function loadSavedTarget() {
    try {
      const raw = Number(localStorage.getItem(STORAGE_KEYS.cooldownTarget));
      if (Number.isFinite(raw) && raw >= 28.0 && raw <= 39.5) {
        return Math.round(raw * 2) / 2;
      }
    } catch (_) {
      // Ignore storage restrictions
    }
    return 35.0;
  }

  function loadSavedSound() {
    try {
      const raw = localStorage.getItem(STORAGE_KEYS.soundEnabled);
      if (raw !== null) return raw === "true";
    } catch (_) {
      // Ignore storage restrictions
    }
    return true;
  }

  function loadSavedConnection() {
    try {
      const raw = localStorage.getItem(STORAGE_KEYS.connectionMode);
      if (raw === "auto" || raw === "usb" || raw === "wifi") return raw;
    } catch (_) {
      // Ignore storage restrictions
    }
    return "auto";
  }

  const state = {
    mode: "inspect", // "inspect" | "compare" | "live"
    runs: [],
    selectedFile: null,
    inspectData: null, // { file, report, series }
    compareBaseline: null,
    compareCandidate: null,
    compareAlign: "temp",
    compareData: null,
    compareHoverElapsed: null,
    deviceInfo: null,
    liveData: {
      running: false,
      state: "idle",
      label: "live",
      connection: loadSavedConnection(),
      active_transport: null,
      output_file: null,
      save_csv: true,
      file_written: false,
      device_connected: false,
      last_error: null,
      cooldown_target_c: 35.0,
      report: null,
      series: [],
    },
    cooldownTargetC: loadSavedTarget(),
    soundEnabled: loadSavedSound(),
    desktopEnabled: false,
    cooldownWasWarm: false,
    cooldownAlertFired: false,
    cooldownBannerDismissed: false,
    audioCtx: null,
    eventSource: null,
    hoverIndex: null,
  };

  // DOM References
  const el = {
    headerPulse: document.getElementById("header-pulse"),
    deviceBar: document.getElementById("device-bar"),
    devModel: document.getElementById("dev-model"),
    devBattery: document.getElementById("dev-battery"),
    devPower: document.getElementById("dev-power"),
    btnDetectDevice: document.getElementById("btn-detect-device"),
    btnModeInspect: document.getElementById("btn-mode-inspect"),
    btnModeCompare: document.getElementById("btn-mode-compare"),
    btnModeLive: document.getElementById("btn-mode-live"),
    controlsInspect: document.getElementById("controls-inspect"),
    controlsCompare: document.getElementById("controls-compare"),
    controlsLive: document.getElementById("controls-live"),
    runSelect: document.getElementById("run-select"),
    btnRefreshRuns: document.getElementById("btn-refresh-runs"),
    btnInspectPng: document.getElementById("btn-inspect-png"),
    btnInspectJson: document.getElementById("btn-inspect-json"),
    inspectMeta: document.getElementById("inspect-meta"),
    compareBaselineSelect: document.getElementById("compare-baseline-select"),
    compareCandidateSelect: document.getElementById("compare-candidate-select"),
    btnCompareSwap: document.getElementById("btn-compare-swap"),
    compareAlignSelect: document.getElementById("compare-align-select"),
    btnCompareRefresh: document.getElementById("btn-compare-refresh"),
    btnComparePng: document.getElementById("btn-compare-png"),
    btnCompareJson: document.getElementById("btn-compare-json"),
    liveConnectionSelect: document.getElementById("live-connection-select"),
    liveLabelWrap: document.getElementById("live-label-wrap"),
    liveLabelInput: document.getElementById("live-label-input"),
    liveSaveCsv: document.getElementById("live-save-csv"),
    btnLiveStart: document.getElementById("btn-live-start"),
    btnLiveStop: document.getElementById("btn-live-stop"),
    liveStatusPill: document.getElementById("live-status-pill"),
    liveStatusText: document.getElementById("live-status-text"),
    liveBanner: document.getElementById("live-banner"),
    sessionDurationChip: document.getElementById("session-duration-chip"),
    sessionUpdatesChip: document.getElementById("session-updates-chip"),

    cooldownBar: document.getElementById("cooldown-bar"),
    btnTargetDown: document.getElementById("btn-target-down"),
    cooldownTargetInput: document.getElementById("cooldown-target-input"),
    btnTargetUp: document.getElementById("btn-target-up"),
    cooldownSoundToggle: document.getElementById("cooldown-sound-toggle"),
    btnTestChime: document.getElementById("btn-test-chime"),
    cooldownDesktopToggle: document.getElementById("cooldown-desktop-toggle"),
    cooldownAlertNote: document.getElementById("cooldown-alert-note"),
    cooldownReadyBanner: document.getElementById("cooldown-ready-banner"),
    cooldownReadyText: document.getElementById("cooldown-ready-text"),
    btnDismissReady: document.getElementById("btn-dismiss-ready"),

    compareVerdictCard: document.getElementById("compare-verdict-card"),
    compareVerdictBadge: document.getElementById("compare-verdict-badge"),
    compareVerdictHeadline: document.getElementById("compare-verdict-headline"),
    compareVerdictSummary: document.getElementById("compare-verdict-summary"),
    compareAlignNote: document.getElementById("compare-align-note"),
    compareCriteriaList: document.getElementById("compare-criteria-list"),
    compareSameFileHint: document.getElementById("compare-same-file-hint"),
    compareKpiGrid: document.getElementById("compare-kpi-grid"),
    cmpSlopeDelta: document.getElementById("cmp-slope-delta"),
    cmpSlopeSub: document.getElementById("cmp-slope-sub"),
    cmpPeakDelta: document.getElementById("cmp-peak-delta"),
    cmpPeakSub: document.getElementById("cmp-peak-sub"),
    cmpClampBadge: document.getElementById("cmp-clamp-badge"),
    cmpClampSub: document.getElementById("cmp-clamp-sub"),
    cmpVoltageDelta: document.getElementById("cmp-voltage-delta"),
    cmpVoltageSub: document.getElementById("cmp-voltage-sub"),
    cmpBottleneckVal: document.getElementById("cmp-bottleneck-val"),
    cmpBottleneckSub: document.getElementById("cmp-bottleneck-sub"),

    singleKpiGrid: document.getElementById("single-kpi-grid"),
    kpiTempCurrent: document.getElementById("kpi-temp-current"),
    kpiTempPeak: document.getElementById("kpi-temp-peak"),
    kpiTempSub: document.getElementById("kpi-temp-sub"),
    kpiSlopeRecent: document.getElementById("kpi-slope-recent"),
    kpiSlopeSub: document.getElementById("kpi-slope-sub"),
    kpiTtt: document.getElementById("kpi-ttt"),
    kpiTttSub: document.getElementById("kpi-ttt-sub"),
    kpiClampBadge: document.getElementById("kpi-clamp-badge"),
    kpiClampSub: document.getElementById("kpi-clamp-sub"),
    kpiVoltageBadge: document.getElementById("kpi-voltage-badge"),
    kpiVoltageSub: document.getElementById("kpi-voltage-sub"),
    kpiCooldownBadge: document.getElementById("kpi-cooldown-badge"),
    kpiCooldownValue: document.getElementById("kpi-cooldown-value"),
    kpiCooldownSub: document.getElementById("kpi-cooldown-sub"),

    chartsTitle: document.getElementById("charts-title"),
    legendSingle: document.getElementById("legend-single"),
    legendCompare: document.getElementById("legend-compare"),
    hoverReadout: document.getElementById("hover-readout"),
    canvasStack: document.getElementById("canvas-stack"),
    canvasTemp: document.getElementById("canvas-temp"),
    canvasCurrent: document.getElementById("canvas-current"),
    canvasVoltage: document.getElementById("canvas-voltage"),

    singleDiagCard: document.getElementById("single-diag-card"),
    diagReason: document.getElementById("diag-reason"),
    diag40c: document.getElementById("diag-40c"),
    diagPower: document.getElementById("diag-power"),
    diagSoc: document.getElementById("diag-soc"),
    diagWindow: document.getElementById("diag-window"),

    compareDiagCard: document.getElementById("compare-diag-card"),
    cmpDiagRootCause: document.getElementById("cmp-diag-root-cause"),
    cmpDiagDurA: document.getElementById("cmp-diag-dur-a"),
    cmpDiagDurB: document.getElementById("cmp-diag-dur-b"),
    cmpDiagShared: document.getElementById("cmp-diag-shared"),
    cmpDiagPower: document.getElementById("cmp-diag-power"),
  };

  function fmtMMSS(seconds) {
    if (seconds == null || !Number.isFinite(seconds)) return "--";
    const s = Math.max(0, Math.round(seconds));
    const m = Math.floor(s / 60);
    const rem = s % 60;
    return `${String(m).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
  }

  function fmtSigned(val, decimals = 2) {
    if (val == null || !Number.isFinite(val)) return "--";
    const sign = val > 0 ? "+" : "";
    return `${sign}${val.toFixed(decimals)}`;
  }

  function fmtInt(val) {
    if (val == null || !Number.isFinite(val)) return "--";
    return Math.round(val).toLocaleString("en-US");
  }

  function activePayload() {
    if (state.mode === "live") {
      let liveTitle = "Live USB Monitor";
      if (state.liveData.output_file) {
        liveTitle = `Live USB Stream · ${state.liveData.output_file}`;
      } else if (state.liveData.running && !state.liveData.save_csv) {
        liveTitle = "Live USB Monitor · Watch Only (No CSV)";
      }
      return {
        title: liveTitle,
        report: state.liveData.report,
        series: state.liveData.series || [],
      };
    }
    return {
      title: state.inspectData?.file
        ? `Saved Run · ${state.inspectData.file}`
        : "Saved Run",
      report: state.inspectData?.report || null,
      series: state.inspectData?.series || [],
    };
  }

  // ---- Zero-Dependency Web Audio Chime & Desktop Notification ----

  function playReadyChime() {
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return;
      if (!state.audioCtx) {
        state.audioCtx = new AudioCtx();
      }
      if (state.audioCtx.state === "suspended") {
        state.audioCtx.resume();
      }

      const now = state.audioCtx.currentTime;
      const notes = [
        { freq: 523.25, start: 0.0, dur: 0.22 }, // C5
        { freq: 783.99, start: 0.16, dur: 0.36 }, // G5
      ];
      for (const note of notes) {
        const osc = state.audioCtx.createOscillator();
        const gain = state.audioCtx.createGain();
        osc.type = "sine";
        osc.frequency.setValueAtTime(note.freq, now + note.start);
        gain.gain.setValueAtTime(0.0001, now + note.start);
        gain.gain.exponentialRampToValueAtTime(0.18, now + note.start + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + note.start + note.dur);
        osc.connect(gain);
        gain.connect(state.audioCtx.destination);
        osc.start(now + note.start);
        osc.stop(now + note.start + note.dur + 0.02);
      }
    } catch (_) {
      // Ignore audio errors if blocked by browser policy
    }
  }

  function showDesktopNotification(report) {
    if (typeof Notification === "undefined" || Notification.permission !== "granted") return;
    try {
      const curTemp = report?.temp?.current_c;
      const title =
        curTemp != null
          ? `Cool Enough to Play (${curTemp.toFixed(1)} °C)`
          : "iPhone Cool Enough to Play";
      new Notification(title, {
        body: report?.cooldown?.message || "Your iPhone reached your cooldown target temperature.",
        tag: "thermal-clamp-cooldown-ready",
      });
    } catch (_) {
      // Non-fatal
    }
  }

  function processLiveCooldownAlert(report) {
    const live = state.liveData;
    const cd = report?.cooldown;
    if (!live.running || !report || report.sample_count === 0 || !cd) {
      document.title = BASE_TITLE;
      return;
    }

    const tempVal = report.temp?.current_c;
    if (tempVal != null) {
      document.title = cd.ready
        ? `[READY ${tempVal.toFixed(1)}°C] Thermal-Clamp Profiler`
        : `[${cd.status} ${tempVal.toFixed(1)}°C] Thermal-Clamp Profiler`;
    }

    if (!cd.ready) {
      state.cooldownWasWarm = true;
      if (cd.rearm_needed) {
        state.cooldownAlertFired = false;
        state.cooldownBannerDismissed = false;
      }
      return;
    }

    // Fire chime & desktop notification once per warm -> ready transition
    if (state.cooldownWasWarm && !state.cooldownAlertFired) {
      state.cooldownAlertFired = true;
      state.cooldownBannerDismissed = false;
      if (state.soundEnabled) {
        playReadyChime();
      }
      if (state.desktopEnabled) {
        showDesktopNotification(report);
      }
    }
  }

  // ---- Mode & Live Status Rendering ----

  function setMode(nextMode) {
    state.mode = nextMode;
    state.hoverIndex = null;
    state.compareHoverElapsed = null;

    const isInspect = nextMode === "inspect";
    const isCompare = nextMode === "compare";
    const isLive = nextMode === "live";

    el.btnModeInspect.classList.toggle("active", isInspect);
    el.btnModeInspect.setAttribute("aria-selected", String(isInspect));
    el.btnModeCompare.classList.toggle("active", isCompare);
    el.btnModeCompare.setAttribute("aria-selected", String(isCompare));
    el.btnModeLive.classList.toggle("active", isLive);
    el.btnModeLive.setAttribute("aria-selected", String(isLive));

    el.controlsInspect.classList.toggle("hidden", !isInspect);
    el.controlsCompare.classList.toggle("hidden", !isCompare);
    el.controlsLive.classList.toggle("hidden", !isLive);

    el.cooldownBar.classList.toggle("hidden", isCompare);
    el.singleKpiGrid.classList.toggle("hidden", isCompare);
    el.singleDiagCard.classList.toggle("hidden", isCompare);
    el.legendSingle.classList.toggle("hidden", isCompare);

    el.compareVerdictCard.classList.toggle("hidden", !isCompare);
    el.compareKpiGrid.classList.toggle("hidden", !isCompare);
    el.compareDiagCard.classList.toggle("hidden", !isCompare);
    el.legendCompare.classList.toggle("hidden", !isCompare);

    if (isLive) {
      ensureSSEConnected();
    } else if (isCompare && !state.compareData && state.compareBaseline && state.compareCandidate) {
      runComparison();
    }
    renderAll();
  }

  function updateLiveControlsUI() {
    const live = state.liveData;
    const saveChecked = el.liveSaveCsv.checked;
    el.btnLiveStart.disabled = live.running;
    el.btnLiveStop.disabled = !live.running;
    el.liveConnectionSelect.disabled = live.running;
    el.liveSaveCsv.disabled = live.running;
    el.liveLabelInput.disabled = live.running || !saveChecked;
    el.liveLabelWrap.classList.toggle("dimmed", !saveChecked);
    el.btnLiveStart.textContent = saveChecked ? "Start Recording" : "Start Cooldown Watch";
    el.btnLiveStop.textContent = live.save_csv ? "Stop Recording" : "Stop Watch";
    el.headerPulse.classList.toggle("recording", live.running && live.device_connected);

    el.liveStatusPill.classList.remove("status-idle", "status-recording", "status-waiting");

    const linkTag =
      live.active_transport === "wifi"
        ? "WI-FI"
        : live.active_transport === "usb"
          ? "USB"
          : (el.liveConnectionSelect.value || "auto").toUpperCase();

    if (live.running && live.device_connected) {
      el.liveStatusPill.classList.add("status-recording");
      el.liveStatusText.textContent = live.output_file
        ? `RECORDING · ${linkTag} · ${live.output_file}`
        : `WATCHING · ${linkTag} (NO CSV)`;
    } else if (live.running && live.state === "waiting_for_device") {
      el.liveStatusPill.classList.add("status-waiting");
      el.liveStatusText.textContent = `WAITING FOR IPHONE (${linkTag})`;
    } else if (live.running) {
      el.liveStatusPill.classList.add("status-waiting");
      el.liveStatusText.textContent = `CONNECTING (${linkTag})…`;
    } else if (live.state === "stopped" && live.file_written) {
      el.liveStatusPill.classList.add("status-idle");
      el.liveStatusText.textContent = `SAVED · ${live.output_file}`;
    } else if (live.state === "stopped" && !live.save_csv) {
      el.liveStatusPill.classList.add("status-idle");
      el.liveStatusText.textContent = "WATCH STOPPED";
    } else {
      el.liveStatusPill.classList.add("status-idle");
      el.liveStatusText.textContent = "READY · IDLE";
    }

    // Ready-to-Play celebration banner (Live mode only)
    const liveCooldown = live.report?.cooldown;
    const showReadyBanner =
      state.mode === "live" &&
      live.running &&
      live.report?.sample_count > 0 &&
      Boolean(liveCooldown?.ready) &&
      !state.cooldownBannerDismissed;
    el.cooldownReadyBanner.classList.toggle("hidden", !showReadyBanner);
    if (showReadyBanner) {
      el.cooldownReadyText.textContent = liveCooldown.message;
    }

    // Banner only shown in Live mode when there is a meaningful message
    if (state.mode === "live" && live.last_error) {
      el.liveBanner.textContent = live.last_error;
      el.liveBanner.className = "notice-banner";
    } else if (state.mode === "live" && !live.running && (!live.series || live.series.length === 0)) {
      el.liveBanner.textContent =
        "Live Monitor ready. Keep iPhone unlocked on USB or the same Wi-Fi network, pick Link mode, and click Start.";
      el.liveBanner.className = "notice-banner info";
    } else {
      el.liveBanner.className = "notice-banner hidden";
    }
  }

  // ---- KPI & Diagnostic Rendering (strictly from backend report) ----

  function applyBadge(element, statusText) {
    const normalized = String(statusText || "OK").toUpperCase();
    element.textContent = normalized;
    element.className = "status-badge";
    if (normalized === "CLAMPED") {
      element.classList.add("badge-clamped");
    } else if (normalized === "SAG") {
      element.classList.add("badge-sag");
    } else if (normalized === "WARNING") {
      element.classList.add("badge-warning");
    } else if (normalized === "READY") {
      element.classList.add("badge-ready");
    } else if (normalized === "COOLING") {
      element.classList.add("badge-cooling");
    } else if (normalized === "HOLDING") {
      element.classList.add("badge-holding");
    } else if (normalized === "HEATING") {
      element.classList.add("badge-heating");
    } else if (normalized === "WAITING") {
      element.classList.add("badge-waiting");
    } else {
      element.classList.add("badge-ok");
    }
  }

  function renderKPIs(report) {
    if (!report || report.sample_count === 0) {
      el.sessionDurationChip.textContent = "Duration: 0m 00s";
      el.sessionUpdatesChip.textContent = "Updates: 0";
      el.kpiTempCurrent.textContent = "--";
      el.kpiTempPeak.textContent = "--";
      el.kpiTempSub.textContent = "Waiting for telemetry samples…";
      el.kpiSlopeRecent.textContent = "--";
      el.kpiSlopeSub.textContent = "Overall -- · Peak --";
      el.kpiTtt.textContent = report?.throttle_prediction?.display || "WAITING";
      el.kpiTtt.className = "kpi-value";
      el.kpiTttSub.textContent = `Thermal Cliff ${(report?.throttle_prediction?.thermal_cliff_c ?? 40.5).toFixed(1)} °C`;
      applyBadge(el.kpiClampBadge, report?.clamp?.status || "OK");
      el.kpiClampSub.textContent = "Awaiting telemetry";
      applyBadge(el.kpiVoltageBadge, report?.voltage?.health || "OK");
      el.kpiVoltageSub.textContent = "Min -- mV · Peak -- mA";
      const emptyCd = report?.cooldown;
      applyBadge(el.kpiCooldownBadge, emptyCd?.status || "WAITING");
      el.kpiCooldownValue.textContent = "";
      el.kpiCooldownSub.textContent = `Target ≤ ${(emptyCd?.target_temp_c ?? state.cooldownTargetC).toFixed(1)} °C`;
      el.diagReason.textContent =
        state.mode === "live"
          ? "Ready to capture live USB battery telemetry."
          : "No samples available in selected file.";
      el.diag40c.textContent = "40.0 °C Crossed: --";
      el.diagPower.textContent = "Peak Discharge: --";
      el.diagSoc.textContent = "Battery SoC: --";
      el.diagWindow.textContent = "Time Range: --";
      return;
    }

    const temp = report.temp;
    const slope = report.heating_slope;
    const voltage = report.voltage;
    const power = report.power;
    const clamp = report.clamp;
    const pred = report.throttle_prediction;
    const bat = report.battery;

    el.sessionDurationChip.textContent = `Duration: ${report.duration_formatted}`;
    el.sessionUpdatesChip.textContent = `Updates: ${report.sensor_update_count} (${report.sample_count} rows)`;

    el.kpiTempCurrent.textContent = `${temp.current_c.toFixed(2)} °C`;
    el.kpiTempPeak.textContent = `${temp.peak_c.toFixed(2)} °C`;
    el.kpiTempSub.textContent = `Start ${temp.start_c.toFixed(2)} °C · Min ${temp.min_c.toFixed(2)} °C`;

    el.kpiSlopeRecent.textContent = fmtSigned(slope.recent_c_per_min, 3);
    el.kpiSlopeSub.textContent = `Heating ${fmtSigned(slope.overall_c_per_min, 3)} · Peak ${fmtSigned(slope.peak_c_per_min, 3)}`;

    el.kpiTtt.textContent = pred.display;
    el.kpiTtt.className = "kpi-value";
    if (pred.display === "CLAMPED") {
      el.kpiTtt.classList.add("accent-clamped");
    } else if (pred.display === "IMMINENT" || clamp.status === "WARNING") {
      el.kpiTtt.classList.add("accent-warn");
    } else if (pred.display === "STABLE") {
      el.kpiTtt.classList.add("accent-ok");
    }
    el.kpiTttSub.textContent = `Thermal Cliff ${pred.thermal_cliff_c.toFixed(1)} °C`;

    applyBadge(el.kpiClampBadge, clamp.status);
    if (clamp.detected) {
      const modePrefix = clamp.mode === "battery" ? "Unplugged · " : "USB · ";
      el.kpiClampSub.textContent = `${modePrefix}${clamp.elapsed_formatted} (${clamp.timestamp}) @ ${clamp.temp_c.toFixed(2)} °C`;
    } else {
      el.kpiClampSub.textContent =
        clamp.status === "WARNING" ? "Approaching thermal ceiling" : "No clamp detected";
    }

    applyBadge(el.kpiVoltageBadge, voltage.health);
    el.kpiVoltageSub.textContent = `Min ${fmtInt(voltage.min_mv)} mV · Mean ${fmtInt(voltage.mean_mv)} mV`;

    const cd = report.cooldown;
    if (cd) {
      applyBadge(el.kpiCooldownBadge, cd.status);
      el.kpiCooldownValue.textContent = cd.ready ? "" : cd.display;
      el.kpiCooldownSub.textContent = cd.ready
        ? `≤ ${cd.target_temp_c.toFixed(1)} °C · ${cd.headroom_c.toFixed(1)} °C headroom`
        : `Target ≤ ${cd.target_temp_c.toFixed(1)} °C · ${cd.headroom_c.toFixed(1)} °C headroom`;
      el.kpiCooldownSub.title = cd.message;
    }

    el.diagReason.textContent = clamp.reason;
    el.diag40c.textContent = temp.crossed_40c_timestamp
      ? `40.0 °C Crossed: ${fmtMMSS(temp.crossed_40c_elapsed_s)} (${temp.crossed_40c_timestamp})`
      : "40.0 °C Crossed: Never";
    el.diagPower.textContent = `Peak Discharge: ${power.peak_discharge_ma} mA (${power.peak_discharge_w.toFixed(3)} W)`;
    el.diagSoc.textContent =
      bat.start_soc_pct != null
        ? `Battery SoC: ${bat.start_soc_pct}% → ${bat.end_soc_pct}% · Charging: ${bat.charging_now ? "Yes" : "No"}`
        : "Battery SoC: --";
    el.diagWindow.textContent = `Time Range: ${report.start_timestamp} – ${report.end_timestamp}`;
  }

  // ---- High-DPI HTML5 Canvas 3-Panel Renderer ----

  function prepareCanvas(canvas) {
    const dpr = Math.min(2, Math.max(1, window.devicePixelRatio || 1));
    const container = canvas.parentElement || el.canvasStack;
    const width = Math.max(300, Math.floor(container.clientWidth || 800));
    const height = Math.max(120, Number(canvas.dataset.height) || 180);

    // Lock CSS display height explicitly so changing backing-store pixels never alters layout height
    const cssH = `${height}px`;
    if (canvas.style.height !== cssH) canvas.style.height = cssH;

    const backingW = Math.floor(width * dpr);
    const backingH = Math.floor(height * dpr);
    if (canvas.width !== backingW || canvas.height !== backingH) {
      canvas.width = backingW;
      canvas.height = backingH;
    }

    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);
    return { ctx, width, height };
  }

  function computeNiceTicks(minVal, maxVal, targetCount = 4) {
    if (!Number.isFinite(minVal) || !Number.isFinite(maxVal) || minVal === maxVal) {
      return [minVal];
    }
    const rawStep = (maxVal - minVal) / targetCount;
    const mag = Math.pow(10, Math.floor(Math.log10(rawStep)));
    const norm = rawStep / mag;
    let step;
    if (norm <= 1.2) step = 1 * mag;
    else if (norm <= 2.5) step = 2 * mag;
    else if (norm <= 5.5) step = 5 * mag;
    else step = 10 * mag;

    const start = Math.ceil(minVal / step) * step;
    const ticks = [];
    for (let v = start; v <= maxVal + step * 0.001; v += step) {
      ticks.push(Number(v.toFixed(6)));
    }
    return ticks;
  }

  function drawEmptyPanel(canvas, message) {
    const { ctx, width, height } = prepareCanvas(canvas);
    const plotW = width - PAD_LEFT - PAD_RIGHT;
    const plotH = height - PAD_TOP - PAD_BOTTOM_INNER;

    ctx.strokeStyle = COLORS.grid;
    ctx.lineWidth = 1;
    for (let i = 0; i <= 3; i++) {
      const y = PAD_TOP + (plotH * i) / 3;
      ctx.beginPath();
      ctx.moveTo(PAD_LEFT, y);
      ctx.lineTo(PAD_LEFT + plotW, y);
      ctx.stroke();
    }

    ctx.fillStyle = "#64758c";
    ctx.font = '12px "Cascadia Code", Consolas, monospace';
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(message, PAD_LEFT + plotW / 2, PAD_TOP + plotH / 2);
  }

  function drawTimeGrid(ctx, plotW, plotH, padBottom, maxX, showLabels) {
    const height = PAD_TOP + plotH + padBottom;
    const tickCount = Math.max(4, Math.min(10, Math.floor(plotW / 110)));
    const rawStep = Math.max(10, maxX / tickCount);
    const candidates = [10, 15, 30, 60, 120, 180, 300, 600, 900];
    let step = candidates[candidates.length - 1];
    for (const c of candidates) {
      if (c >= rawStep) {
        step = c;
        break;
      }
    }

    ctx.strokeStyle = COLORS.grid;
    ctx.lineWidth = 1;
    ctx.fillStyle = COLORS.axisText;
    ctx.font = '11px "Cascadia Code", Consolas, monospace';
    ctx.textAlign = "center";
    ctx.textBaseline = "top";

    for (let t = 0; t <= maxX; t += step) {
      const x = PAD_LEFT + (maxX > 0 ? (t / maxX) * plotW : 0);
      ctx.beginPath();
      ctx.moveTo(x, PAD_TOP);
      ctx.lineTo(x, PAD_TOP + plotH);
      ctx.stroke();

      if (showLabels) {
        ctx.fillText(fmtMMSS(t), x, PAD_TOP + plotH + 8);
      }
    }

    // Also render exact end timestamp tick label on the right edge if separated cleanly
    if (showLabels && maxX > 0) {
      const endX = PAD_LEFT + plotW;
      ctx.textAlign = "right";
      ctx.fillStyle = "#64758c";
      ctx.fillText(fmtMMSS(maxX), endX, height - 18);
    }
  }

  function drawClampOverlay(ctx, plotW, plotH, maxX, clamp, showCallout) {
    if (!clamp || !clamp.detected || clamp.elapsed_s == null || maxX <= 0) return;

    const xClamp = PAD_LEFT + (clamp.elapsed_s / maxX) * plotW;

    // Subtle pre-confirmation collapse window shading
    if (clamp.window_start_s != null && clamp.window_start_s < clamp.elapsed_s) {
      const xStart = PAD_LEFT + (clamp.window_start_s / maxX) * plotW;
      ctx.fillStyle = COLORS.preClampZone;
      ctx.fillRect(xStart, PAD_TOP, Math.max(1, xClamp - xStart), plotH);
    }

    // Post-clamp hysteresis plateau region
    ctx.fillStyle = COLORS.clampZone;
    ctx.fillRect(xClamp, PAD_TOP, Math.max(0, PAD_LEFT + plotW - xClamp), plotH);

    // Vertical crimson dashed clamp marker
    ctx.save();
    ctx.strokeStyle = COLORS.clampLine;
    ctx.lineWidth = 1.6;
    ctx.setLineDash([5, 4]);
    ctx.beginPath();
    ctx.moveTo(xClamp, PAD_TOP);
    ctx.lineTo(xClamp, PAD_TOP + plotH);
    ctx.stroke();
    ctx.restore();

    if (showCallout) {
      const tag = clamp.mode === "battery" ? "UNPLUGGED CLAMP" : "CLAMP";
      const label = `${tag} · ${clamp.elapsed_formatted} (${clamp.temp_c.toFixed(2)} °C)`;
      ctx.font = '600 11px "Cascadia Code", Consolas, monospace';
      const textW = ctx.measureText(label).width;
      const boxW = textW + 14;
      const boxH = 20;
      const fitsRight = xClamp + 8 + boxW <= PAD_LEFT + plotW;
      const boxX = fitsRight ? xClamp + 8 : Math.max(PAD_LEFT + 4, xClamp - 8 - boxW);
      const boxY = PAD_TOP + 6;

      ctx.fillStyle = "rgba(255, 77, 109, 0.22)";
      ctx.strokeStyle = COLORS.clampLine;
      ctx.lineWidth = 1;
      ctx.beginPath();
      if (typeof ctx.roundRect === "function") {
        ctx.roundRect(boxX, boxY, boxW, boxH, 4);
      } else {
        ctx.rect(boxX, boxY, boxW, boxH);
      }
      ctx.fill();
      ctx.stroke();

      ctx.fillStyle = "#ffd1da";
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      ctx.fillText(label, boxX + 7, boxY + boxH / 2 + 0.5);
    }
  }

  function drawCrosshair(ctx, plotW, plotH, maxX, series, yAccessor, yMin, yMax, dotColor) {
    if (state.hoverIndex == null || !series[state.hoverIndex]) return;
    const pt = series[state.hoverIndex];
    const x = PAD_LEFT + (maxX > 0 ? (pt.elapsed_s / maxX) * plotW : 0);
    const val = yAccessor(pt);
    const y = PAD_TOP + plotH - ((val - yMin) / (yMax - yMin)) * plotH;

    ctx.save();
    ctx.strokeStyle = COLORS.crosshair;
    ctx.lineWidth = 1;
    ctx.setLineDash([3, 3]);
    ctx.beginPath();
    ctx.moveTo(x, PAD_TOP);
    ctx.lineTo(x, PAD_TOP + plotH);
    ctx.stroke();
    ctx.restore();

    ctx.fillStyle = dotColor;
    ctx.strokeStyle = "#090d12";
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.arc(x, y, 4.2, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();
  }

  function renderTempPanel(series, report, maxX) {
    const { ctx, width, height } = prepareCanvas(el.canvasTemp);
    const plotW = width - PAD_LEFT - PAD_RIGHT;
    const plotH = height - PAD_TOP - PAD_BOTTOM_INNER;

    const vals = series.map((s) => s.temp_c);
    const targetC = report?.cooldown?.target_temp_c;
    const rawMin = Math.min(...vals, targetC != null ? targetC : 36.5);
    const rawMax = Math.max(...vals, 40.5);
    const yMin = Math.floor((rawMin - 0.5) * 2) / 2;
    const yMax = Math.ceil((rawMax + 0.5) * 2) / 2;

    const xOf = (t) => PAD_LEFT + (maxX > 0 ? (t / maxX) * plotW : 0);
    const yOf = (v) => PAD_TOP + plotH - ((v - yMin) / (yMax - yMin)) * plotH;

    drawTimeGrid(ctx, plotW, plotH, PAD_BOTTOM_INNER, maxX, false);

    // Horizontal Y ticks
    const yTicks = computeNiceTicks(yMin, yMax, 4);
    ctx.font = '11px "Cascadia Code", Consolas, monospace';
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    for (const tick of yTicks) {
      const y = yOf(tick);
      ctx.strokeStyle = COLORS.grid;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(PAD_LEFT, y);
      ctx.lineTo(PAD_LEFT + plotW, y);
      ctx.stroke();

      ctx.fillStyle = COLORS.axisText;
      ctx.fillText(`${tick.toFixed(1)}°`, PAD_LEFT - 8, y);
    }

    // Clamp overlay + shaded post-clamp zone
    drawClampOverlay(ctx, plotW, plotH, maxX, report?.clamp, true);

    // 40.0 °C threshold reference line
    if (40.0 >= yMin && 40.0 <= yMax) {
      const y40 = yOf(40.0);
      ctx.save();
      ctx.strokeStyle = COLORS.thresh40;
      ctx.lineWidth = 1.25;
      ctx.setLineDash([6, 4]);
      ctx.beginPath();
      ctx.moveTo(PAD_LEFT, y40);
      ctx.lineTo(PAD_LEFT + plotW, y40);
      ctx.stroke();
      ctx.restore();

      ctx.fillStyle = COLORS.thresh40;
      ctx.font = '600 10.5px "Cascadia Code", Consolas, monospace';
      ctx.textAlign = "left";
      ctx.textBaseline = "bottom";
      ctx.fillText("40.0 °C", PAD_LEFT + 6, y40 - 3);
    }

    // Cooldown "Ready to Play" target reference line
    if (targetC != null && targetC >= yMin && targetC <= yMax) {
      const yTarget = yOf(targetC);
      ctx.save();
      ctx.strokeStyle = COLORS.readyTarget;
      ctx.lineWidth = 1.25;
      ctx.setLineDash([5, 4]);
      ctx.beginPath();
      ctx.moveTo(PAD_LEFT, yTarget);
      ctx.lineTo(PAD_LEFT + plotW, yTarget);
      ctx.stroke();
      ctx.restore();

      ctx.fillStyle = COLORS.readyTarget;
      ctx.font = '600 10.5px "Cascadia Code", Consolas, monospace';
      ctx.textAlign = "left";
      ctx.textBaseline = "bottom";
      ctx.fillText(`READY ≤ ${targetC.toFixed(1)} °C`, PAD_LEFT + 6, yTarget - 3);
    }

    // Area fill under temperature curve
    const grad = ctx.createLinearGradient(0, PAD_TOP, 0, PAD_TOP + plotH);
    grad.addColorStop(0, COLORS.tempFillTop);
    grad.addColorStop(1, COLORS.tempFillBot);

    ctx.beginPath();
    series.forEach((pt, idx) => {
      const x = xOf(pt.elapsed_s);
      const y = yOf(pt.temp_c);
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.lineTo(xOf(series[series.length - 1].elapsed_s), PAD_TOP + plotH);
    ctx.lineTo(xOf(series[0].elapsed_s), PAD_TOP + plotH);
    ctx.closePath();
    ctx.fillStyle = grad;
    ctx.fill();

    // Temperature trace
    ctx.strokeStyle = COLORS.tempLine;
    ctx.lineWidth = 2;
    ctx.lineJoin = "round";
    ctx.beginPath();
    series.forEach((pt, idx) => {
      const x = xOf(pt.elapsed_s);
      const y = yOf(pt.temp_c);
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();

    // Highlight exact clamp point on temperature curve
    if (report?.clamp?.detected && report.clamp.elapsed_s != null && report.clamp.temp_c != null) {
      const cx = xOf(report.clamp.elapsed_s);
      const cy = yOf(report.clamp.temp_c);
      ctx.fillStyle = COLORS.clampLine;
      ctx.strokeStyle = "#ffffff";
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(cx, cy, 4.5, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
    }

    drawCrosshair(ctx, plotW, plotH, maxX, series, (p) => p.temp_c, yMin, yMax, COLORS.tempLine);
  }

  function renderCurrentPanel(series, report, maxX) {
    const { ctx, width, height } = prepareCanvas(el.canvasCurrent);
    const plotW = width - PAD_LEFT - PAD_RIGHT;
    const plotH = height - PAD_TOP - PAD_BOTTOM_INNER;

    const vals = series.map((s) => s.amperage_ma);
    const rawMin = Math.min(...vals, -20);
    const rawMax = Math.max(...vals, 20);
    const pad = Math.max(15, (rawMax - rawMin) * 0.12);
    const yMin = Math.floor((rawMin - pad) / 10) * 10;
    const yMax = Math.ceil((rawMax + pad) / 10) * 10;

    const xOf = (t) => PAD_LEFT + (maxX > 0 ? (t / maxX) * plotW : 0);
    const yOf = (v) => PAD_TOP + plotH - ((v - yMin) / (yMax - yMin)) * plotH;

    drawTimeGrid(ctx, plotW, plotH, PAD_BOTTOM_INNER, maxX, false);

    // Y ticks
    const yTicks = computeNiceTicks(yMin, yMax, 4);
    ctx.font = '11px "Cascadia Code", Consolas, monospace';
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    for (const tick of yTicks) {
      const y = yOf(tick);
      ctx.strokeStyle = COLORS.grid;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(PAD_LEFT, y);
      ctx.lineTo(PAD_LEFT + plotW, y);
      ctx.stroke();

      ctx.fillStyle = COLORS.axisText;
      ctx.fillText(`${Math.round(tick)}`, PAD_LEFT - 8, y);
    }

    // Near-zero clamp deadband [-5, +5] mA
    const yTopBand = yOf(5);
    const yBotBand = yOf(-5);
    ctx.fillStyle = COLORS.currentBand;
    ctx.fillRect(PAD_LEFT, yTopBand, plotW, Math.max(2, yBotBand - yTopBand));

    // Zero baseline
    const yZero = yOf(0);
    ctx.strokeStyle = COLORS.currentZero;
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    ctx.moveTo(PAD_LEFT, yZero);
    ctx.lineTo(PAD_LEFT + plotW, yZero);
    ctx.stroke();

    drawClampOverlay(ctx, plotW, plotH, maxX, report?.clamp, false);

    // Fill from current curve to 0 mA baseline
    ctx.beginPath();
    ctx.moveTo(xOf(series[0].elapsed_s), yZero);
    series.forEach((pt) => {
      ctx.lineTo(xOf(pt.elapsed_s), yOf(pt.amperage_ma));
    });
    ctx.lineTo(xOf(series[series.length - 1].elapsed_s), yZero);
    ctx.closePath();
    ctx.fillStyle = COLORS.currentNegFill;
    ctx.fill();

    // Current trace
    ctx.strokeStyle = COLORS.currentLine;
    ctx.lineWidth = 1.8;
    ctx.lineJoin = "round";
    ctx.beginPath();
    series.forEach((pt, idx) => {
      const x = xOf(pt.elapsed_s);
      const y = yOf(pt.amperage_ma);
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();

    drawCrosshair(ctx, plotW, plotH, maxX, series, (p) => p.amperage_ma, yMin, yMax, COLORS.currentLine);
  }

  function renderVoltagePanel(series, report, maxX) {
    const { ctx, width, height } = prepareCanvas(el.canvasVoltage);
    const plotW = width - PAD_LEFT - PAD_RIGHT;
    const plotH = height - PAD_TOP - PAD_BOTTOM_AXIS;

    const vals = series.map((s) => s.voltage_mv);
    const rawMin = Math.min(...vals);
    const rawMax = Math.max(...vals);
    const span = Math.max(20, rawMax - rawMin);
    const pad = Math.max(8, span * 0.18);
    let yMin = Math.floor((rawMin - pad) / 5) * 5;
    let yMax = Math.ceil((rawMax + pad) / 5) * 5;
    if (report?.voltage?.health && report.voltage.health !== "OK") {
      yMin = Math.min(yMin, 3550);
    }

    const xOf = (t) => PAD_LEFT + (maxX > 0 ? (t / maxX) * plotW : 0);
    const yOf = (v) => PAD_TOP + plotH - ((v - yMin) / (yMax - yMin)) * plotH;

    drawTimeGrid(ctx, plotW, plotH, PAD_BOTTOM_AXIS, maxX, true);

    // Y ticks
    const yTicks = computeNiceTicks(yMin, yMax, 4);
    ctx.font = '11px "Cascadia Code", Consolas, monospace';
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    for (const tick of yTicks) {
      const y = yOf(tick);
      ctx.strokeStyle = COLORS.grid;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(PAD_LEFT, y);
      ctx.lineTo(PAD_LEFT + plotW, y);
      ctx.stroke();

      ctx.fillStyle = COLORS.axisText;
      ctx.fillText(`${Math.round(tick)}`, PAD_LEFT - 8, y);
    }

    // Show 3600 mV sag line if within plot range
    if (3600 >= yMin && 3600 <= yMax) {
      const ySag = yOf(3600);
      ctx.save();
      ctx.strokeStyle = COLORS.voltageSagLine;
      ctx.lineWidth = 1.2;
      ctx.setLineDash([5, 4]);
      ctx.beginPath();
      ctx.moveTo(PAD_LEFT, ySag);
      ctx.lineTo(PAD_LEFT + plotW, ySag);
      ctx.stroke();
      ctx.restore();

      ctx.fillStyle = COLORS.voltageSagLine;
      ctx.font = '600 10.5px "Cascadia Code", Consolas, monospace';
      ctx.textAlign = "left";
      ctx.textBaseline = "bottom";
      ctx.fillText("3600 mV SAG FLOOR", PAD_LEFT + 6, ySag - 3);
    }

    drawClampOverlay(ctx, plotW, plotH, maxX, report?.clamp, false);

    // Area fill
    const grad = ctx.createLinearGradient(0, PAD_TOP, 0, PAD_TOP + plotH);
    grad.addColorStop(0, COLORS.voltageFillTop);
    grad.addColorStop(1, COLORS.voltageFillBot);

    ctx.beginPath();
    series.forEach((pt, idx) => {
      const x = xOf(pt.elapsed_s);
      const y = yOf(pt.voltage_mv);
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.lineTo(xOf(series[series.length - 1].elapsed_s), PAD_TOP + plotH);
    ctx.lineTo(xOf(series[0].elapsed_s), PAD_TOP + plotH);
    ctx.closePath();
    ctx.fillStyle = grad;
    ctx.fill();

    // Voltage trace
    ctx.strokeStyle = COLORS.voltageLine;
    ctx.lineWidth = 1.9;
    ctx.lineJoin = "round";
    ctx.beginPath();
    series.forEach((pt, idx) => {
      const x = xOf(pt.elapsed_s);
      const y = yOf(pt.voltage_mv);
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();

    drawCrosshair(ctx, plotW, plotH, maxX, series, (p) => p.voltage_mv, yMin, yMax, COLORS.voltageLine);
  }

  // ---- Milestone 2 A/B Comparison Rendering (strictly from backend analyzer.compare_runs) ----

  function renderCompareSummary(cmp) {
    if (!cmp) {
      el.sessionDurationChip.textContent = "Shared: --";
      el.sessionUpdatesChip.textContent = "Mode: A/B Compare";
      el.compareVerdictBadge.textContent = "--";
      el.compareVerdictBadge.className = "verdict-badge";
      el.compareVerdictHeadline.textContent = "Select two runs to compare";
      el.compareVerdictSummary.textContent = "Loading comparison…";
      el.compareAlignNote.textContent = "Alignment: --";
      el.compareCriteriaList.innerHTML = "";
      el.compareSameFileHint.classList.add("hidden");
      return;
    }

    const isPass = cmp.verdict === "PASS";
    el.compareVerdictCard.classList.remove("verdict-pass-card", "verdict-reject-card");
    el.compareVerdictCard.classList.add(isPass ? "verdict-pass-card" : "verdict-reject-card");

    el.compareVerdictBadge.textContent = cmp.verdict;
    el.compareVerdictBadge.className = `verdict-badge ${isPass ? "verdict-pass" : "verdict-reject"}`;
    el.compareVerdictHeadline.textContent = cmp.verdict_headline;
    el.compareVerdictSummary.textContent = cmp.verdict_summary;
    el.compareAlignNote.textContent = cmp.alignment?.note || "Alignment: --";

    el.compareSameFileHint.classList.toggle(
      "hidden",
      !(cmp.baseline_label && cmp.baseline_label === cmp.candidate_label)
    );

    el.compareCriteriaList.innerHTML = "";
    for (const c of cmp.criteria || []) {
      const chip = document.createElement("span");
      chip.className = `criterion-chip outcome-${c.outcome}`;
      const icon = c.outcome === "pass" ? "✓" : c.outcome === "fail" ? "✕" : "•";
      chip.textContent = `${icon} ${c.label}: ${c.detail}`;
      el.compareCriteriaList.appendChild(chip);
    }

    const d = cmp.deltas || {};
    const repA = cmp.baseline || {};
    const repB = cmp.candidate || {};
    const sharedS = cmp.alignment?.shared_duration_s ?? 0;

    el.sessionDurationChip.textContent = `Shared: ${fmtMMSS(sharedS)}`;
    el.sessionUpdatesChip.textContent = `A: ${repA.sensor_update_count ?? 0} · B: ${repB.sensor_update_count ?? 0} upd`;

    // Slope Delta Card
    const sDelta = d.heating_slope_c_per_min;
    el.cmpSlopeDelta.textContent = fmtSigned(sDelta, 3);
    el.cmpSlopeDelta.className = "kpi-value";
    if (sDelta != null && sDelta < 0) el.cmpSlopeDelta.classList.add("accent-ok");
    else if (sDelta != null && sDelta > 0) el.cmpSlopeDelta.classList.add("accent-clamped");
    const pctNote = d.heating_slope_change_pct != null ? ` (${fmtSigned(d.heating_slope_change_pct, 1)}%)` : "";
    el.cmpSlopeSub.textContent =
      `A ${fmtSigned(d.baseline_heating_slope_c_per_min, 3)} vs B ${fmtSigned(d.candidate_heating_slope_c_per_min, 3)}${pctNote}`;

    // Peak Temp Delta Card
    const pDelta = d.peak_temp_matched_c;
    el.cmpPeakDelta.textContent = pDelta != null ? `${fmtSigned(pDelta, 2)} °C` : "--";
    el.cmpPeakDelta.className = "kpi-value";
    if (pDelta != null && pDelta < 0) el.cmpPeakDelta.classList.add("accent-ok");
    else if (pDelta != null && pDelta > 0) el.cmpPeakDelta.classList.add("accent-clamped");
    el.cmpPeakSub.textContent =
      d.baseline_matched_peak_c != null && d.candidate_matched_peak_c != null
        ? `Matched A ${d.baseline_matched_peak_c.toFixed(2)} °C vs B ${d.candidate_matched_peak_c.toFixed(2)} °C`
        : "Matched peak --";

    // Thermal Clamp Outcome Card
    const clampCriterion = (cmp.criteria || []).find((c) => c.id === "thermal_clamp");
    if (repA.clamp_detected && !repB.clamp_detected) {
      applyBadge(el.cmpClampBadge, clampCriterion?.outcome === "pass" ? "READY" : "WAITING");
      el.cmpClampBadge.textContent = clampCriterion?.outcome === "pass" ? "ELIMINATED" : "NO CLAMP (SHORT)";
    } else if (!repA.clamp_detected && repB.clamp_detected) {
      applyBadge(el.cmpClampBadge, "CLAMPED");
      el.cmpClampBadge.textContent = "INTRODUCED";
    } else if (repA.clamp_detected && repB.clamp_detected) {
      const delay = d.clamp_delay_s ?? 0;
      applyBadge(el.cmpClampBadge, clampCriterion?.outcome === "pass" ? "READY" : clampCriterion?.outcome === "fail" ? "CLAMPED" : "WARNING");
      el.cmpClampBadge.textContent =
        delay > 0 ? `+${fmtMMSS(delay)} LATER` : delay < 0 ? `-${fmtMMSS(Math.abs(delay))} EARLIER` : "SAME TIMING";
    } else {
      applyBadge(el.cmpClampBadge, "OK");
      el.cmpClampBadge.textContent = "NEITHER CLAMPED";
    }
    el.cmpClampSub.textContent =
      `A: ${repA.clamp_detected ? repA.clamp.elapsed_formatted : "None"} · ` +
      `B: ${repB.clamp_detected ? repB.clamp.elapsed_formatted : "None"}`;

    // Min Voltage Delta Card
    const vDelta = d.min_voltage_mv;
    el.cmpVoltageDelta.textContent = vDelta != null ? `${vDelta > 0 ? "+" : ""}${fmtInt(vDelta)} mV` : "--";
    el.cmpVoltageDelta.className = "kpi-value";
    if (repB.voltage_sag_detected) el.cmpVoltageDelta.classList.add("accent-clamped");
    else if (vDelta != null && vDelta >= 0) el.cmpVoltageDelta.classList.add("accent-ok");
    el.cmpVoltageSub.textContent = `A: ${fmtInt(repA.min_voltage_mv)} mV · B: ${fmtInt(repB.min_voltage_mv)} mV`;

    // Bottleneck Separation Card
    const bA = cmp.root_cause?.baseline?.label || "--";
    const bB = cmp.root_cause?.candidate?.label || "--";
    el.cmpBottleneckVal.textContent = `${bA} → ${bB}`;
    el.cmpBottleneckSub.textContent = "A (Baseline) → B (Candidate)";

    // Compare Diagnostic Footer
    el.cmpDiagRootCause.textContent = cmp.root_cause?.summary || "--";
    el.cmpDiagDurA.textContent = `Baseline (A): ${repA.duration_formatted || "--"} (${repA.sample_count || 0} rows)`;
    el.cmpDiagDurB.textContent = `Candidate (B): ${repB.duration_formatted || "--"} (${repB.sample_count || 0} rows)`;
    el.cmpDiagShared.textContent = `Shared Aligned Window: ${fmtMMSS(sharedS)}`;
    el.cmpDiagPower.textContent = `Avg Power Δ: ${fmtSigned(d.avg_power_w, 3)} W`;
  }

  function drawCompareClampMarker(ctx, plotW, plotH, maxX, elapsedS, labelText, color, yOffsetPx) {
    if (elapsedS == null || elapsedS < 0 || maxX <= 0) return;
    const x = PAD_LEFT + (elapsedS / maxX) * plotW;

    ctx.save();
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.5;
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(x, PAD_TOP);
    ctx.lineTo(x, PAD_TOP + plotH);
    ctx.stroke();
    ctx.restore();

    if (labelText) {
      ctx.font = '600 10.5px "Cascadia Code", Consolas, monospace';
      const boxW = ctx.measureText(labelText).width + 12;
      const boxH = 18;
      const fitsRight = x + 6 + boxW <= PAD_LEFT + plotW;
      const boxX = fitsRight ? x + 6 : Math.max(PAD_LEFT + 4, x - 6 - boxW);
      const boxY = PAD_TOP + 5 + yOffsetPx;

      ctx.fillStyle = "rgba(16, 22, 31, 0.88)";
      ctx.strokeStyle = color;
      ctx.lineWidth = 1;
      ctx.beginPath();
      if (typeof ctx.roundRect === "function") ctx.roundRect(boxX, boxY, boxW, boxH, 4);
      else ctx.rect(boxX, boxY, boxW, boxH);
      ctx.fill();
      ctx.stroke();

      ctx.fillStyle = color;
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      ctx.fillText(labelText, boxX + 6, boxY + boxH / 2 + 0.5);
    }
  }

  function drawCompareTrace(ctx, series, xOf, yOf, accessor, color, dashed) {
    if (!series || series.length === 0) return;
    ctx.save();
    ctx.strokeStyle = color;
    ctx.lineWidth = dashed ? 1.8 : 2.2;
    ctx.lineJoin = "round";
    if (dashed) ctx.setLineDash([6, 4]);
    ctx.beginPath();
    series.forEach((pt, idx) => {
      const x = xOf(pt.aligned_elapsed_s);
      const y = yOf(accessor(pt));
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();
    ctx.restore();
  }

  function drawCompareCrosshair(ctx, plotW, plotH, maxX, seriesA, seriesB, accessor, yMin, yMax) {
    if (state.compareHoverElapsed == null) return;
    const x = PAD_LEFT + (maxX > 0 ? (state.compareHoverElapsed / maxX) * plotW : 0);

    ctx.save();
    ctx.strokeStyle = COLORS.crosshair;
    ctx.lineWidth = 1;
    ctx.setLineDash([3, 3]);
    ctx.beginPath();
    ctx.moveTo(x, PAD_TOP);
    ctx.lineTo(x, PAD_TOP + plotH);
    ctx.stroke();
    ctx.restore();

    const yOf = (v) => PAD_TOP + plotH - ((v - yMin) / (yMax - yMin)) * plotH;
    const drawDot = (series, color) => {
      if (!series || series.length === 0) return;
      const lastT = series[series.length - 1].aligned_elapsed_s;
      if (state.compareHoverElapsed > lastT + 5) return;
      const pt = series[findNearestSampleIndex(series, state.compareHoverElapsed)];
      const dx = PAD_LEFT + (maxX > 0 ? (pt.aligned_elapsed_s / maxX) * plotW : 0);
      const dy = yOf(accessor(pt));
      ctx.fillStyle = color;
      ctx.strokeStyle = "#090d12";
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(dx, dy, 4, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
    };

    drawDot(seriesA, COLORS.cmpBaseline);
    drawDot(seriesB, COLORS.cmpCandidate);
  }

  function renderCompareCharts(cmp) {
    if (!cmp || !cmp.series) {
      drawEmptyPanel(el.canvasTemp, "Select Baseline (A) and Candidate (B) runs to compare.");
      drawEmptyPanel(el.canvasCurrent, "Select Baseline (A) and Candidate (B) runs to compare.");
      drawEmptyPanel(el.canvasVoltage, "Select Baseline (A) and Candidate (B) runs to compare.");
      el.hoverReadout.textContent = "Hover any panel to compare Baseline (A) vs Candidate (B)";
      return;
    }

    const seriesA = cmp.series.baseline || [];
    const seriesB = cmp.series.candidate || [];
    el.chartsTitle.textContent = `A/B Overlay · A: ${cmp.baseline_label}  vs  B: ${cmp.candidate_label}`;

    if (seriesA.length === 0 || seriesB.length === 0) {
      drawEmptyPanel(el.canvasTemp, "One or both selected CSV files have no telemetry rows.");
      drawEmptyPanel(el.canvasCurrent, "One or both selected CSV files have no telemetry rows.");
      drawEmptyPanel(el.canvasVoltage, "One or both selected CSV files have no telemetry rows.");
      return;
    }

    const maxA = seriesA[seriesA.length - 1].aligned_elapsed_s || 0;
    const maxB = seriesB[seriesB.length - 1].aligned_elapsed_s || 0;
    const maxX = Math.max(1, maxA, maxB);
    const clampA = cmp.deltas?.clamp_baseline_aligned_s;
    const clampB = cmp.deltas?.clamp_candidate_aligned_s;

    // Panel 1: Temperature Overlay
    {
      const { ctx, width, height } = prepareCanvas(el.canvasTemp);
      const plotW = width - PAD_LEFT - PAD_RIGHT;
      const plotH = height - PAD_TOP - PAD_BOTTOM_INNER;
      const vals = [...seriesA.map((s) => s.temp_c), ...seriesB.map((s) => s.temp_c)];
      const rawMin = Math.min(...vals, 36.5);
      const rawMax = Math.max(...vals, 40.5);
      const yMin = Math.floor((rawMin - 0.5) * 2) / 2;
      const yMax = Math.ceil((rawMax + 0.5) * 2) / 2;
      const xOf = (t) => PAD_LEFT + (t / maxX) * plotW;
      const yOf = (v) => PAD_TOP + plotH - ((v - yMin) / (yMax - yMin)) * plotH;

      drawTimeGrid(ctx, plotW, plotH, PAD_BOTTOM_INNER, maxX, false);
      const yTicks = computeNiceTicks(yMin, yMax, 4);
      ctx.font = '11px "Cascadia Code", Consolas, monospace';
      ctx.textAlign = "right";
      ctx.textBaseline = "middle";
      for (const tick of yTicks) {
        const y = yOf(tick);
        ctx.strokeStyle = COLORS.grid;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(PAD_LEFT, y);
        ctx.lineTo(PAD_LEFT + plotW, y);
        ctx.stroke();
        ctx.fillStyle = COLORS.axisText;
        ctx.fillText(`${tick.toFixed(1)}°`, PAD_LEFT - 8, y);
      }

      // 40.0 °C threshold line
      if (40.0 >= yMin && 40.0 <= yMax) {
        const y40 = yOf(40.0);
        ctx.save();
        ctx.strokeStyle = COLORS.thresh40;
        ctx.lineWidth = 1.2;
        ctx.setLineDash([6, 4]);
        ctx.beginPath();
        ctx.moveTo(PAD_LEFT, y40);
        ctx.lineTo(PAD_LEFT + plotW, y40);
        ctx.stroke();
        ctx.restore();
        ctx.fillStyle = COLORS.thresh40;
        ctx.font = '600 10.5px "Cascadia Code", Consolas, monospace';
        ctx.textAlign = "left";
        ctx.textBaseline = "bottom";
        ctx.fillText("40.0 °C", PAD_LEFT + 6, y40 - 3);
      }

      // Alignment temperature horizontal reference line when temp-aligned
      if (cmp.alignment?.mode_used === "temp" && cmp.alignment.align_temp_c != null) {
        const aTemp = cmp.alignment.align_temp_c;
        if (aTemp >= yMin && aTemp <= yMax) {
          const yA = yOf(aTemp);
          ctx.save();
          ctx.strokeStyle = COLORS.cmpAlignLine;
          ctx.lineWidth = 1.1;
          ctx.setLineDash([3, 4]);
          ctx.beginPath();
          ctx.moveTo(PAD_LEFT, yA);
          ctx.lineTo(PAD_LEFT + plotW, yA);
          ctx.stroke();
          ctx.restore();
          ctx.fillStyle = COLORS.cmpAlignLine;
          ctx.font = '600 10px "Cascadia Code", Consolas, monospace';
          ctx.textAlign = "left";
          ctx.textBaseline = "bottom";
          ctx.fillText(`ALIGN ${aTemp.toFixed(2)} °C`, PAD_LEFT + 6, yA - 3);
        }
      }

      drawCompareClampMarker(
        ctx,
        plotW,
        plotH,
        maxX,
        clampA,
        clampA != null ? `CLAMP A · ${fmtMMSS(clampA)}` : null,
        "#fb923c",
        0
      );
      drawCompareClampMarker(
        ctx,
        plotW,
        plotH,
        maxX,
        clampB,
        clampB != null ? `CLAMP B · ${fmtMMSS(clampB)}` : null,
        "#ff4d6d",
        clampA != null ? 22 : 0
      );

      drawCompareTrace(ctx, seriesA, xOf, yOf, (p) => p.temp_c, COLORS.cmpBaseline, true);
      drawCompareTrace(ctx, seriesB, xOf, yOf, (p) => p.temp_c, COLORS.cmpCandidate, false);
      drawCompareCrosshair(ctx, plotW, plotH, maxX, seriesA, seriesB, (p) => p.temp_c, yMin, yMax);
    }

    // Panel 2: Net Current Overlay
    {
      const { ctx, width, height } = prepareCanvas(el.canvasCurrent);
      const plotW = width - PAD_LEFT - PAD_RIGHT;
      const plotH = height - PAD_TOP - PAD_BOTTOM_INNER;
      const vals = [...seriesA.map((s) => s.amperage_ma), ...seriesB.map((s) => s.amperage_ma)];
      const rawMin = Math.min(...vals, -20);
      const rawMax = Math.max(...vals, 20);
      const pad = Math.max(15, (rawMax - rawMin) * 0.12);
      const yMin = Math.floor((rawMin - pad) / 10) * 10;
      const yMax = Math.ceil((rawMax + pad) / 10) * 10;
      const xOf = (t) => PAD_LEFT + (t / maxX) * plotW;
      const yOf = (v) => PAD_TOP + plotH - ((v - yMin) / (yMax - yMin)) * plotH;

      drawTimeGrid(ctx, plotW, plotH, PAD_BOTTOM_INNER, maxX, false);
      const yTicks = computeNiceTicks(yMin, yMax, 4);
      ctx.font = '11px "Cascadia Code", Consolas, monospace';
      ctx.textAlign = "right";
      ctx.textBaseline = "middle";
      for (const tick of yTicks) {
        const y = yOf(tick);
        ctx.strokeStyle = COLORS.grid;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(PAD_LEFT, y);
        ctx.lineTo(PAD_LEFT + plotW, y);
        ctx.stroke();
        ctx.fillStyle = COLORS.axisText;
        ctx.fillText(`${Math.round(tick)}`, PAD_LEFT - 8, y);
      }

      const yZero = yOf(0);
      ctx.strokeStyle = COLORS.currentZero;
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      ctx.moveTo(PAD_LEFT, yZero);
      ctx.lineTo(PAD_LEFT + plotW, yZero);
      ctx.stroke();

      drawCompareClampMarker(ctx, plotW, plotH, maxX, clampA, null, "#fb923c", 0);
      drawCompareClampMarker(ctx, plotW, plotH, maxX, clampB, null, "#ff4d6d", 0);
      drawCompareTrace(ctx, seriesA, xOf, yOf, (p) => p.amperage_ma, COLORS.cmpBaseline, true);
      drawCompareTrace(ctx, seriesB, xOf, yOf, (p) => p.amperage_ma, COLORS.cmpCandidate, false);
      drawCompareCrosshair(ctx, plotW, plotH, maxX, seriesA, seriesB, (p) => p.amperage_ma, yMin, yMax);
    }

    // Panel 3: Voltage Overlay
    {
      const { ctx, width, height } = prepareCanvas(el.canvasVoltage);
      const plotW = width - PAD_LEFT - PAD_RIGHT;
      const plotH = height - PAD_TOP - PAD_BOTTOM_AXIS;
      const vals = [...seriesA.map((s) => s.voltage_mv), ...seriesB.map((s) => s.voltage_mv)];
      const rawMin = Math.min(...vals);
      const rawMax = Math.max(...vals);
      const span = Math.max(20, rawMax - rawMin);
      const pad = Math.max(8, span * 0.18);
      let yMin = Math.floor((rawMin - pad) / 5) * 5;
      const yMax = Math.ceil((rawMax + pad) / 5) * 5;
      if (cmp.baseline?.voltage_health !== "OK" || cmp.candidate?.voltage_health !== "OK") {
        yMin = Math.min(yMin, 3550);
      }
      const xOf = (t) => PAD_LEFT + (t / maxX) * plotW;
      const yOf = (v) => PAD_TOP + plotH - ((v - yMin) / (yMax - yMin)) * plotH;

      drawTimeGrid(ctx, plotW, plotH, PAD_BOTTOM_AXIS, maxX, true);
      const yTicks = computeNiceTicks(yMin, yMax, 4);
      ctx.font = '11px "Cascadia Code", Consolas, monospace';
      ctx.textAlign = "right";
      ctx.textBaseline = "middle";
      for (const tick of yTicks) {
        const y = yOf(tick);
        ctx.strokeStyle = COLORS.grid;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(PAD_LEFT, y);
        ctx.lineTo(PAD_LEFT + plotW, y);
        ctx.stroke();
        ctx.fillStyle = COLORS.axisText;
        ctx.fillText(`${Math.round(tick)}`, PAD_LEFT - 8, y);
      }

      if (3600 >= yMin && 3600 <= yMax) {
        const ySag = yOf(3600);
        ctx.save();
        ctx.strokeStyle = COLORS.voltageSagLine;
        ctx.lineWidth = 1.2;
        ctx.setLineDash([5, 4]);
        ctx.beginPath();
        ctx.moveTo(PAD_LEFT, ySag);
        ctx.lineTo(PAD_LEFT + plotW, ySag);
        ctx.stroke();
        ctx.restore();
        ctx.fillStyle = COLORS.voltageSagLine;
        ctx.font = '600 10.5px "Cascadia Code", Consolas, monospace';
        ctx.textAlign = "left";
        ctx.textBaseline = "bottom";
        ctx.fillText("3600 mV SAG FLOOR", PAD_LEFT + 6, ySag - 3);
      }

      drawCompareClampMarker(ctx, plotW, plotH, maxX, clampA, null, "#fb923c", 0);
      drawCompareClampMarker(ctx, plotW, plotH, maxX, clampB, null, "#ff4d6d", 0);
      drawCompareTrace(ctx, seriesA, xOf, yOf, (p) => p.voltage_mv, COLORS.cmpBaseline, true);
      drawCompareTrace(ctx, seriesB, xOf, yOf, (p) => p.voltage_mv, COLORS.cmpCandidate, false);
      drawCompareCrosshair(ctx, plotW, plotH, maxX, seriesA, seriesB, (p) => p.voltage_mv, yMin, yMax);
    }

    // Hover inspector strip
    if (state.compareHoverElapsed != null) {
      const ptA = seriesA[findNearestSampleIndex(seriesA, state.compareHoverElapsed)];
      const ptB = seriesB[findNearestSampleIndex(seriesB, state.compareHoverElapsed)];
      const dtStr = ptA && ptB ? ` · ΔT ${fmtSigned(ptB.temp_c - ptA.temp_c, 2)} °C` : "";
      el.hoverReadout.textContent =
        `t=${fmtMMSS(state.compareHoverElapsed)} · ` +
        `A: ${ptA.temp_c.toFixed(2)} °C / ${ptA.amperage_ma} mA / ${fmtInt(ptA.voltage_mv)} mV  |  ` +
        `B: ${ptB.temp_c.toFixed(2)} °C / ${ptB.amperage_ma} mA / ${fmtInt(ptB.voltage_mv)} mV${dtStr}`;
    } else {
      el.hoverReadout.textContent = "Hover any panel to compare Baseline (A) vs Candidate (B)";
    }
  }

  function renderCharts() {
    if (state.mode === "compare") {
      renderCompareCharts(state.compareData);
      return;
    }

    const { title, report, series } = activePayload();
    el.chartsTitle.textContent = title;

    if (!series || series.length === 0) {
      const emptyMsg =
        state.mode === "live"
          ? "Waiting for live USB telemetry samples…"
          : "No telemetry rows in selected run.";
      drawEmptyPanel(el.canvasTemp, emptyMsg);
      drawEmptyPanel(el.canvasCurrent, emptyMsg);
      drawEmptyPanel(el.canvasVoltage, emptyMsg);
      el.hoverReadout.textContent = "Hover any panel to inspect synchronized sample values";
      return;
    }

    const maxX = Math.max(1, series[series.length - 1].elapsed_s || 1);
    renderTempPanel(series, report, maxX);
    renderCurrentPanel(series, report, maxX);
    renderVoltagePanel(series, report, maxX);

    if (state.hoverIndex != null && series[state.hoverIndex]) {
      const pt = series[state.hoverIndex];
      const sign = pt.amperage_ma > 0 ? "+" : "";
      el.hoverReadout.textContent =
        `t=${fmtMMSS(pt.elapsed_s)} (${pt.timestamp}) · ${pt.temp_c.toFixed(2)} °C · ` +
        `${sign}${pt.amperage_ma} mA (${pt.power_w.toFixed(3)} W) · ${fmtInt(pt.voltage_mv)} mV · ` +
        `SoC ${pt.soc_pct ?? "--"}%`;
    } else {
      el.hoverReadout.textContent = "Hover any panel to inspect synchronized sample values";
    }
  }

  function renderAll() {
    updateLiveControlsUI();
    if (state.mode === "compare") {
      renderCompareSummary(state.compareData);
    } else {
      const { report } = activePayload();
      renderKPIs(report);
    }
    renderCharts();
  }

  // ---- Synchronized Crosshair Interaction ----

  function findNearestSampleIndex(series, targetElapsed) {
    let lo = 0;
    let hi = series.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (series[mid].elapsed_s < targetElapsed) lo = mid + 1;
      else hi = mid;
    }
    if (lo > 0) {
      const prevDiff = Math.abs(series[lo - 1].elapsed_s - targetElapsed);
      const curDiff = Math.abs(series[lo].elapsed_s - targetElapsed);
      if (prevDiff < curDiff) return lo - 1;
    }
    return lo;
  }

  function handlePointerMove(evt) {
    const rect = evt.currentTarget.getBoundingClientRect();
    const plotW = Math.max(1, rect.width - PAD_LEFT - PAD_RIGHT);
    const localX = evt.clientX - rect.left;
    const ratio = Math.max(0, Math.min(1, (localX - PAD_LEFT) / plotW));

    if (state.mode === "compare") {
      const cmp = state.compareData;
      const sA = cmp?.series?.baseline || [];
      const sB = cmp?.series?.candidate || [];
      if (sA.length === 0 || sB.length === 0) return;
      const maxX = Math.max(
        1,
        sA[sA.length - 1].aligned_elapsed_s || 0,
        sB[sB.length - 1].aligned_elapsed_s || 0
      );
      const nextElapsed = Math.round(ratio * maxX);
      if (nextElapsed !== state.compareHoverElapsed) {
        state.compareHoverElapsed = nextElapsed;
        renderCharts();
      }
      return;
    }

    const { series } = activePayload();
    if (!series || series.length === 0) return;

    const maxX = Math.max(1, series[series.length - 1].elapsed_s || 1);
    const targetElapsed = ratio * maxX;

    const idx = findNearestSampleIndex(series, targetElapsed);
    if (idx !== state.hoverIndex) {
      state.hoverIndex = idx;
      renderCharts();
    }
  }

  function handlePointerLeave() {
    if (state.mode === "compare") {
      if (state.compareHoverElapsed !== null) {
        state.compareHoverElapsed = null;
        renderCharts();
      }
      return;
    }
    if (state.hoverIndex !== null) {
      state.hoverIndex = null;
      renderCharts();
    }
  }

  // ---- Backend API & SSE Integration ----

  function populateCompareSelects(defaultFile) {
    const populate = (selectEl) => {
      selectEl.innerHTML = "";
      for (const run of state.runs) {
        const opt = document.createElement("option");
        opt.value = run.file;
        opt.textContent = `${run.file} (${run.row_count} rows)`;
        selectEl.appendChild(opt);
      }
    };

    populate(el.compareBaselineSelect);
    populate(el.compareCandidateSelect);

    if (state.runs.length === 0) return;

    const baseChoice =
      (state.compareBaseline && state.runs.some((r) => r.file === state.compareBaseline) && state.compareBaseline) ||
      defaultFile ||
      state.runs[0].file;

    const otherRun = state.runs.find((r) => r.file !== baseChoice);
    const candChoice =
      (state.compareCandidate && state.runs.some((r) => r.file === state.compareCandidate) && state.compareCandidate) ||
      (otherRun ? otherRun.file : baseChoice);

    state.compareBaseline = baseChoice;
    state.compareCandidate = candChoice;
    el.compareBaselineSelect.value = baseChoice;
    el.compareCandidateSelect.value = candChoice;
  }

  async function runComparison() {
    const baseFile = el.compareBaselineSelect.value || state.compareBaseline;
    const candFile = el.compareCandidateSelect.value || state.compareCandidate;
    const alignMode = el.compareAlignSelect.value || state.compareAlign || "temp";
    if (!baseFile || !candFile) return;

    state.compareBaseline = baseFile;
    state.compareCandidate = candFile;
    state.compareAlign = alignMode;

    try {
      const url =
        `/api/compare?baseline=${encodeURIComponent(baseFile)}` +
        `&candidate=${encodeURIComponent(candFile)}` +
        `&align=${encodeURIComponent(alignMode)}` +
        `&cooldown_target=${encodeURIComponent(state.cooldownTargetC.toFixed(1))}`;
      const res = await fetch(url);
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);

      state.compareData = data;
      state.compareHoverElapsed = null;
      if (state.mode === "compare") {
        renderAll();
      }
    } catch (err) {
      el.compareVerdictHeadline.textContent = "Comparison Error";
      el.compareVerdictSummary.textContent = err.message;
    }
  }

  async function fetchRuns(preferredFile = null) {
    try {
      const res = await fetch("/api/runs");
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      state.runs = data.runs || [];

      el.runSelect.innerHTML = "";
      if (state.runs.length === 0) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = "No telemetry_*.csv files found";
        el.runSelect.appendChild(opt);
        el.inspectMeta.textContent = "No saved CSV files found";
        populateCompareSelects(null);
        return;
      }

      for (const run of state.runs) {
        const opt = document.createElement("option");
        opt.value = run.file;
        opt.textContent = `${run.file} (${run.row_count} rows)`;
        el.runSelect.appendChild(opt);
      }

      const target =
        (preferredFile && state.runs.some((r) => r.file === preferredFile) && preferredFile) ||
        (state.selectedFile && state.runs.some((r) => r.file === state.selectedFile) && state.selectedFile) ||
        data.default_file ||
        state.runs[0].file;

      state.selectedFile = target;
      el.runSelect.value = target;
      populateCompareSelects(data.default_file || target);

      await analyzeSavedRun(target);
      if (state.mode === "compare") {
        await runComparison();
      }
    } catch (err) {
      el.inspectMeta.textContent = `Failed to load runs: ${err.message}`;
    }
  }

  async function analyzeSavedRun(filename) {
    if (!filename) return;
    state.selectedFile = filename;
    el.inspectMeta.textContent = `Analyzing ${filename}…`;

    try {
      const url =
        `/api/analyze?file=${encodeURIComponent(filename)}` +
        `&cooldown_target=${encodeURIComponent(state.cooldownTargetC.toFixed(1))}`;
      const res = await fetch(url);
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);

      state.inspectData = data;
      state.hoverIndex = null;
      const rep = data.report;
      el.inspectMeta.textContent =
        `${rep.sample_count} rows · ${rep.sensor_update_count} sensor updates · ${rep.duration_formatted}`;
      renderAll();
    } catch (err) {
      el.inspectMeta.textContent = `Error: ${err.message}`;
    }
  }

  // ---- Device Metadata Strip & One-Click Shareable Report Exporters ----

  function formatDeviceSummaryLine(dev) {
    if (!dev) return null;
    const parts = [];
    if (dev.model_name) {
      parts.push(dev.ios_version ? `${dev.model_name} (iOS ${dev.ios_version})` : dev.model_name);
    }
    if (dev.battery_health_pct != null) {
      parts.push(`${dev.battery_health_pct.toFixed(1)}% battery health`);
    }
    if (dev.cycle_count != null) {
      parts.push(`${fmtInt(dev.cycle_count)} cycles`);
    }
    return parts.join(" · ") || null;
  }

  function renderDeviceBar(dev, errorMsg = null) {
    if (!dev) {
      el.devModel.textContent = errorMsg ? `iPhone: ${errorMsg}` : "iPhone: Not detected (offline CSV mode ready)";
      el.devModel.classList.remove("connected");
      el.devBattery.textContent = "Battery Health: --";
      el.devBattery.classList.remove("connected");
      el.devPower.textContent = "System Load: --";
      el.devPower.classList.remove("connected");
      return;
    }

    const iosPart = dev.ios_version ? ` · iOS ${dev.ios_version}` : "";
    const linkPart = dev.transport ? ` [${dev.transport.toUpperCase()}]` : "";
    el.devModel.textContent = `${dev.model_name || "iPhone"}${iosPart}${linkPart}`;
    el.devModel.classList.add("connected");

    const healthTxt = dev.battery_health_pct != null ? `${dev.battery_health_pct.toFixed(1)}% health` : "Health --";
    const cycleTxt = dev.cycle_count != null ? `${fmtInt(dev.cycle_count)} cycles` : "cycles --";
    const capTxt =
      dev.nominal_capacity_mah && dev.design_capacity_mah
        ? ` (${fmtInt(dev.nominal_capacity_mah)} / ${fmtInt(dev.design_capacity_mah)} mAh)`
        : "";
    el.devBattery.textContent = `Battery: ${healthTxt} · ${cycleTxt}${capTxt}`;
    el.devBattery.classList.add("connected");

    const loadTxt = dev.system_load_w != null ? `${dev.system_load_w.toFixed(2)} W` : "--";
    const srcTxt = dev.external_connected
      ? `USB${dev.adapter_watts ? ` (${dev.adapter_watts}W)` : ""}`
      : "Unplugged";
    el.devPower.textContent = `System Load: ${loadTxt} · ${srcTxt}`;
    el.devPower.classList.add("connected");
  }

  async function detectDevice(silent = false) {
    const conn = el.liveConnectionSelect?.value || "auto";
    if (!silent) {
      el.btnDetectDevice.disabled = true;
      el.btnDetectDevice.textContent = "Checking…";
    }
    try {
      const res = await fetch(`/api/device?connection=${encodeURIComponent(conn)}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (data.connected && data.device) {
        state.deviceInfo = data.device;
        renderDeviceBar(data.device);
      } else {
        renderDeviceBar(state.deviceInfo, silent ? null : "Not reachable over USB/Wi-Fi");
      }
    } catch (_) {
      renderDeviceBar(state.deviceInfo, silent ? null : "Detection failed");
    } finally {
      if (!silent) {
        el.btnDetectDevice.disabled = false;
        el.btnDetectDevice.textContent = "Detect iPhone";
      }
    }
  }

  function downloadBlob(blob, filename) {
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function stripCsvExt(name) {
    return String(name || "run").replace(/\.csv$/i, "");
  }

  function exportJsonReport() {
    const exportedAt = new Date().toISOString();
    let payload;
    let filename;

    if (state.mode === "compare" && state.compareData) {
      const { series, ...summaryOnly } = state.compareData;
      payload = {
        tool: "Thermal-Clamp Profiler",
        exported_at: exportedAt,
        mode: "compare",
        device: state.deviceInfo,
        series_counts: {
          baseline: series?.baseline?.length || 0,
          candidate: series?.candidate?.length || 0,
        },
        comparison: summaryOnly,
      };
      filename = `compare_${stripCsvExt(state.compareData.baseline_label)}_vs_${stripCsvExt(state.compareData.candidate_label)}.json`;
    } else if (state.inspectData?.report) {
      payload = {
        tool: "Thermal-Clamp Profiler",
        exported_at: exportedAt,
        mode: "inspect",
        file: state.inspectData.file,
        device: state.deviceInfo,
        report: state.inspectData.report,
      };
      filename = `report_${stripCsvExt(state.inspectData.file)}.json`;
    } else {
      return;
    }

    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
    downloadBlob(blob, filename);
  }

  function drawRoundedCard(ctx, x, y, w, h, r, fill, stroke) {
    ctx.fillStyle = fill;
    ctx.strokeStyle = stroke;
    ctx.lineWidth = 1;
    ctx.beginPath();
    if (typeof ctx.roundRect === "function") ctx.roundRect(x, y, w, h, r);
    else ctx.rect(x, y, w, h);
    ctx.fill();
    ctx.stroke();
  }

  function exportPngBenchmarkCard() {
    const isCompare = state.mode === "compare";
    if (isCompare && !state.compareData) return;
    if (!isCompare && !state.inspectData?.report) return;

    // Clear hover crosshair cleanly before snapshotting charts
    const prevHover = state.hoverIndex;
    const prevCmpHover = state.compareHoverElapsed;
    state.hoverIndex = null;
    state.compareHoverElapsed = null;
    renderCharts();

    const W = 1400;
    const PAD = 28;
    const INNER_W = W - PAD * 2;
    const headerH = 74;
    const summaryH = isCompare ? 170 : 104;
    const panelTempH = 225;
    const panelSubH = 185;
    const footerH = 66;
    const H = PAD + headerH + 14 + summaryH + 16 + panelTempH + panelSubH + panelSubH + 16 + footerH + PAD;

    const out = document.createElement("canvas");
    out.width = W;
    out.height = H;
    const ctx = out.getContext("2d");

    // Root background
    ctx.fillStyle = "#090d12";
    ctx.fillRect(0, 0, W, H);

    // Header
    let y = PAD;
    ctx.fillStyle = "#e6edf5";
    ctx.font = '700 24px -apple-system, "Segoe UI", Roboto, sans-serif';
    ctx.textAlign = "left";
    ctx.textBaseline = "top";
    ctx.fillText("Thermal-Clamp Profiler · Benchmark Card", PAD, y);

    const subtitle = isCompare
      ? `A/B Comparison: ${state.compareData.baseline_label}  vs  ${state.compareData.candidate_label}`
      : `Saved Run: ${state.inspectData.file}`;
    ctx.fillStyle = "#92a2b8";
    ctx.font = '500 14px "Cascadia Code", Consolas, monospace';
    ctx.fillText(subtitle, PAD, y + 34);

    const devLine = formatDeviceSummaryLine(state.deviceInfo);
    ctx.textAlign = "right";
    ctx.fillStyle = "#7dd3fc";
    ctx.font = '600 13px "Cascadia Code", Consolas, monospace';
    if (devLine) {
      ctx.fillText(devLine, W - PAD, y + 6);
    }
    ctx.fillStyle = "#64758c";
    ctx.font = '500 12px "Cascadia Code", Consolas, monospace';
    ctx.fillText(`Generated ${new Date().toLocaleString()}`, W - PAD, y + 34);

    // Divider
    ctx.strokeStyle = "#222f42";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(PAD, y + headerH - 6);
    ctx.lineTo(W - PAD, y + headerH - 6);
    ctx.stroke();

    y += headerH + 14;

    if (isCompare) {
      const cmp = state.compareData;
      const isPass = cmp.verdict === "PASS";
      drawRoundedCard(
        ctx,
        PAD,
        y,
        INNER_W,
        70,
        10,
        isPass ? "rgba(34, 197, 94, 0.14)" : "rgba(255, 77, 109, 0.13)",
        isPass ? "rgba(34, 197, 94, 0.65)" : "rgba(255, 77, 109, 0.65)"
      );
      drawRoundedCard(
        ctx,
        PAD + 14,
        y + 15,
        112,
        40,
        8,
        isPass ? "rgba(34, 197, 94, 0.25)" : "rgba(255, 77, 109, 0.25)",
        isPass ? "#4ade80" : "#ff6b85"
      );
      ctx.fillStyle = isPass ? "#4ade80" : "#ff6b85";
      ctx.font = '800 20px "Cascadia Code", Consolas, monospace';
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(cmp.verdict, PAD + 70, y + 36);

      ctx.textAlign = "left";
      ctx.fillStyle = "#e6edf5";
      ctx.font = '700 16px -apple-system, "Segoe UI", sans-serif';
      ctx.fillText(cmp.verdict_headline || "", PAD + 142, y + 24);
      ctx.fillStyle = "#cbd5e1";
      ctx.font = '500 12.5px "Cascadia Code", Consolas, monospace';
      ctx.fillText((cmp.verdict_summary || "").slice(0, 125), PAD + 142, y + 48);

      const d = cmp.deltas || {};
      const cards = [
        {
          label: "HEATING SLOPE Δ",
          val: `${fmtSigned(d.heating_slope_c_per_min, 3)} °C/m`,
          sub: `A ${fmtSigned(d.baseline_heating_slope_c_per_min, 3)} vs B ${fmtSigned(d.candidate_heating_slope_c_per_min, 3)}`,
          color: (d.heating_slope_c_per_min ?? 0) < 0 ? "#4ade80" : "#ff6b85",
        },
        {
          label: "MATCHED PEAK Δ",
          val: `${fmtSigned(d.peak_temp_matched_c, 2)} °C`,
          sub: `A ${d.baseline_matched_peak_c?.toFixed(2) ?? "--"} vs B ${d.candidate_matched_peak_c?.toFixed(2) ?? "--"} °C`,
          color: (d.peak_temp_matched_c ?? 0) < 0 ? "#4ade80" : "#fb923c",
        },
        {
          label: "CLAMP OUTCOME",
          val: el.cmpClampBadge.textContent || "--",
          sub: el.cmpClampSub.textContent || "",
          color: isPass ? "#4ade80" : "#ff6b85",
        },
        {
          label: "MIN VOLTAGE Δ",
          val: `${(d.min_voltage_mv ?? 0) > 0 ? "+" : ""}${fmtInt(d.min_voltage_mv)} mV`,
          sub: `A ${fmtInt(cmp.baseline?.min_voltage_mv)} vs B ${fmtInt(cmp.candidate?.min_voltage_mv)} mV`,
          color: cmp.candidate?.voltage_sag_detected ? "#ff6b85" : "#34d399",
        },
        {
          label: "BOTTLENECK",
          val: `${cmp.root_cause?.candidate?.label || "--"}`,
          sub: `From A: ${cmp.root_cause?.baseline?.label || "--"}`,
          color: "#7dd3fc",
        },
      ];

      const cardGap = 12;
      const cardW = (INNER_W - cardGap * 4) / 5;
      cards.forEach((c, idx) => {
        const cx = PAD + idx * (cardW + cardGap);
        const cy = y + 84;
        drawRoundedCard(ctx, cx, cy, cardW, 84, 8, "#10161f", "#222f42");
        ctx.textAlign = "left";
        ctx.textBaseline = "top";
        ctx.fillStyle = "#92a2b8";
        ctx.font = '700 10.5px -apple-system, "Segoe UI", sans-serif';
        ctx.fillText(c.label, cx + 12, cy + 12);
        ctx.fillStyle = c.color;
        ctx.font = '700 18px "Cascadia Code", Consolas, monospace';
        ctx.fillText(c.val, cx + 12, cy + 32);
        ctx.fillStyle = "#8394ab";
        ctx.font = '500 11px "Cascadia Code", Consolas, monospace';
        ctx.fillText(c.sub.slice(0, 34), cx + 12, cy + 60);
      });
    } else {
      const rep = state.inspectData.report;
      const cards = [
        {
          label: "TEMP (START → PEAK)",
          val: `${rep.temp.start_c.toFixed(2)} → ${rep.temp.peak_c.toFixed(2)} °C`,
          sub: `End ${rep.temp.end_c.toFixed(2)} °C · Min ${rep.temp.min_c.toFixed(2)} °C`,
          color: "#fb923c",
        },
        {
          label: "HEATING SLOPE",
          val: `${fmtSigned(rep.heating_slope.overall_c_per_min, 3)} °C/m`,
          sub: `Peak ${fmtSigned(rep.heating_slope.peak_c_per_min, 3)} · Recent ${fmtSigned(rep.heating_slope.recent_c_per_min, 3)}`,
          color: "#e6edf5",
        },
        {
          label: "CLAMP STATUS",
          val: rep.clamp.status,
          sub: rep.clamp.detected
            ? `${rep.clamp.mode === "battery" ? "Unplugged" : "USB"} @ ${rep.clamp.elapsed_formatted} (${rep.clamp.temp_c.toFixed(2)} °C)`
            : "No sustained clamp detected",
          color: rep.clamp.detected ? "#ff6b85" : "#4ade80",
        },
        {
          label: "VOLTAGE HEALTH",
          val: `${rep.voltage.health} (${fmtInt(rep.voltage.min_mv)} mV)`,
          sub: `Mean ${fmtInt(rep.voltage.mean_mv)} mV · Peak ${rep.power.peak_discharge_w.toFixed(2)} W`,
          color: rep.voltage.sag_detected ? "#ff6b85" : "#34d399",
        },
        {
          label: "DURATION & SOC",
          val: rep.duration_formatted,
          sub: `${rep.sensor_update_count} updates · SoC ${rep.battery.start_soc_pct ?? "--"}% → ${rep.battery.end_soc_pct ?? "--"}%`,
          color: "#7dd3fc",
        },
      ];
      const cardGap = 12;
      const cardW = (INNER_W - cardGap * 4) / 5;
      cards.forEach((c, idx) => {
        const cx = PAD + idx * (cardW + cardGap);
        drawRoundedCard(ctx, cx, y, cardW, 96, 8, "#10161f", "#222f42");
        ctx.textAlign = "left";
        ctx.textBaseline = "top";
        ctx.fillStyle = "#92a2b8";
        ctx.font = '700 10.5px -apple-system, "Segoe UI", sans-serif';
        ctx.fillText(c.label, cx + 12, y + 12);
        ctx.fillStyle = c.color;
        ctx.font = '700 18px "Cascadia Code", Consolas, monospace';
        ctx.fillText(c.val, cx + 12, y + 36);
        ctx.fillStyle = "#8394ab";
        ctx.font = '500 11px "Cascadia Code", Consolas, monospace';
        ctx.fillText(c.sub.slice(0, 34), cx + 12, y + 68);
      });
    }

    y += summaryH + 16;

    // 3-panel chart box
    const chartsTotalH = panelTempH + panelSubH + panelSubH;
    drawRoundedCard(ctx, PAD, y, INNER_W, chartsTotalH, 10, "#10161f", "#222f42");

    const panels = [
      { canvas: el.canvasTemp, h: panelTempH, title: "BATTERY TEMPERATURE (°C)" },
      { canvas: el.canvasCurrent, h: panelSubH, title: "BATTERY NET CURRENT (mA)" },
      { canvas: el.canvasVoltage, h: panelSubH, title: "BATTERY VOLTAGE (mV)" },
    ];
    let py = y;
    panels.forEach((p, idx) => {
      if (idx > 0) {
        ctx.strokeStyle = "#222f42";
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(PAD, py);
        ctx.lineTo(PAD + INNER_W, py);
        ctx.stroke();
      }
      ctx.drawImage(p.canvas, PAD + 4, py + 4, INNER_W - 8, p.h - 8);
      ctx.fillStyle = "#92a2b8";
      ctx.font = '700 11px "Cascadia Code", Consolas, monospace';
      ctx.textAlign = "left";
      ctx.textBaseline = "top";
      ctx.fillText(p.title, PAD + 74, py + 8);
      py += p.h;
    });

    y += chartsTotalH + 16;

    // Footer diagnostic verdict
    drawRoundedCard(ctx, PAD, y, INNER_W, footerH, 10, "#10161f", "#222f42");
    ctx.textAlign = "left";
    ctx.textBaseline = "top";
    ctx.fillStyle = "#38bdf8";
    ctx.font = '700 11px "Cascadia Code", Consolas, monospace';
    ctx.fillText(isCompare ? "ROOT-CAUSE & ALIGNMENT" : "DIAGNOSTIC VERDICT", PAD + 14, y + 12);
    ctx.fillStyle = "#e6edf5";
    ctx.font = '500 12.5px "Cascadia Code", Consolas, monospace';
    const footerLine = isCompare
      ? `${state.compareData.root_cause?.summary || ""}  |  ${state.compareData.alignment?.note || ""}`
      : state.inspectData.report.clamp.reason;
    ctx.fillText(footerLine.slice(0, 165), PAD + 14, y + 34);

    // Restore hover state cleanly
    state.hoverIndex = prevHover;
    state.compareHoverElapsed = prevCmpHover;
    renderCharts();

    const filename = isCompare
      ? `benchmark_${stripCsvExt(state.compareData.baseline_label)}_vs_${stripCsvExt(state.compareData.candidate_label)}.png`
      : `benchmark_${stripCsvExt(state.inspectData.file)}.png`;

    if (typeof out.toBlob === "function") {
      out.toBlob((blob) => {
        if (blob) downloadBlob(blob, filename);
      }, "image/png");
    } else {
      const link = document.createElement("a");
      link.href = out.toDataURL("image/png");
      link.download = filename;
      link.click();
    }
  }

  function applyLiveSnapshot(snap) {
    state.liveData = {
      ...state.liveData,
      ...snap,
      series: Array.isArray(snap.series) ? snap.series : state.liveData.series,
    };
    if (snap.device) {
      state.deviceInfo = snap.device;
      renderDeviceBar(snap.device);
    }
    if (snap.running) {
      if (snap.label) {
        el.liveLabelInput.value = snap.label;
      }
      if (snap.connection) {
        el.liveConnectionSelect.value = snap.connection;
      }
      if (typeof snap.save_csv === "boolean") {
        el.liveSaveCsv.checked = snap.save_csv;
      }
      if (Number.isFinite(Number(snap.cooldown_target_c))) {
        state.cooldownTargetC = Number(snap.cooldown_target_c);
        el.cooldownTargetInput.value = state.cooldownTargetC.toFixed(1);
      }
      if (snap.report) {
        processLiveCooldownAlert(snap.report);
      }
    }
    renderAll();
  }

  function ensureSSEConnected() {
    if (state.eventSource) return;

    const es = new EventSource("/api/live/stream");
    state.eventSource = es;

    es.addEventListener("snapshot", (evt) => {
      try {
        applyLiveSnapshot(JSON.parse(evt.data));
      } catch (_) {
        // Ignore malformed frame
      }
    });

    es.addEventListener("status", (evt) => {
      try {
        const status = JSON.parse(evt.data);
        const wasWritten = state.liveData.file_written;
        state.liveData = {
          ...state.liveData,
          ...status,
        };
        if (status.report) {
          processLiveCooldownAlert(status.report);
        } else if (!status.running) {
          document.title = BASE_TITLE;
        }
        if (!status.running && (status.file_written || wasWritten)) {
          fetchRuns();
        }
        renderAll();
      } catch (_) {
        // Ignore malformed frame
      }
    });

    es.addEventListener("sample", (evt) => {
      try {
        const payload = JSON.parse(evt.data);
        if (payload.sample) {
          state.liveData.series.push(payload.sample);
        }
        if (payload.report) {
          state.liveData.report = payload.report;
        }
        if (payload.status) {
          Object.assign(state.liveData, payload.status);
        }
        if (payload.device) {
          state.deviceInfo = payload.device;
          renderDeviceBar(payload.device);
        }
        if (payload.report) {
          processLiveCooldownAlert(payload.report);
        }
        if (state.mode === "live") {
          renderAll();
        } else {
          updateLiveControlsUI();
        }
      } catch (_) {
        // Ignore malformed frame
      }
    });

    es.onerror = () => {
      // Browser EventSource automatically reconnects cleanly
      updateLiveControlsUI();
    };
  }

  async function setCooldownTarget(nextVal) {
    const num = Number(nextVal);
    if (!Number.isFinite(num)) {
      el.cooldownTargetInput.value = state.cooldownTargetC.toFixed(1);
      return;
    }
    const clamped = Math.round(Math.max(28.0, Math.min(39.5, num)) * 2) / 2;
    state.cooldownTargetC = clamped;
    el.cooldownTargetInput.value = clamped.toFixed(1);
    state.cooldownAlertFired = false;
    state.cooldownBannerDismissed = false;

    try {
      localStorage.setItem(STORAGE_KEYS.cooldownTarget, clamped.toFixed(1));
    } catch (_) {
      // Ignore storage errors
    }

    // Keep live collector synchronized without stopping capture
    try {
      const res = await fetch("/api/live/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cooldown_target_c: clamped }),
      });
      if (res.ok) {
        const status = await res.json();
        state.liveData = { ...state.liveData, ...status };
        if (status.report) {
          processLiveCooldownAlert(status.report);
        }
      }
    } catch (_) {
      // Non-fatal
    }

    if (state.selectedFile) {
      await analyzeSavedRun(state.selectedFile);
    } else {
      renderAll();
    }
  }

  async function toggleDesktopAlert() {
    if (!el.cooldownDesktopToggle.checked) {
      state.desktopEnabled = false;
      el.cooldownAlertNote.textContent = "Alerts fire in Live USB mode when temp cools to target";
      return;
    }
    if (typeof Notification === "undefined") {
      el.cooldownDesktopToggle.checked = false;
      state.desktopEnabled = false;
      el.cooldownAlertNote.textContent = "Desktop notifications are not supported by this browser.";
      return;
    }
    if (Notification.permission === "granted") {
      state.desktopEnabled = true;
      el.cooldownAlertNote.textContent = "Desktop notification armed for Live USB cooldown.";
      return;
    }
    const perm = await Notification.requestPermission();
    if (perm === "granted") {
      state.desktopEnabled = true;
      el.cooldownAlertNote.textContent = "Desktop notification armed for Live USB cooldown.";
    } else {
      el.cooldownDesktopToggle.checked = false;
      state.desktopEnabled = false;
      el.cooldownAlertNote.textContent = "Notification permission denied — sound & banner alerts remain active.";
    }
  }

  async function startLiveRecording() {
    const label = el.liveLabelInput.value.trim() || "live";
    const saveCsv = el.liveSaveCsv.checked;
    const connection = el.liveConnectionSelect.value || "auto";
    ensureSSEConnected();

    // Reset one-shot alert cycle for new session
    state.cooldownWasWarm = false;
    state.cooldownAlertFired = false;
    state.cooldownBannerDismissed = false;

    try {
      const res = await fetch("/api/live/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          label,
          save_csv: saveCsv,
          cooldown_target_c: state.cooldownTargetC,
          connection,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);

      state.liveData = {
        ...state.liveData,
        ...data,
        series: [],
      };
      state.hoverIndex = null;
      renderAll();
    } catch (err) {
      state.liveData.last_error = `Could not start live capture: ${err.message}`;
      renderAll();
    }
  }

  async function stopLiveRecording() {
    try {
      const res = await fetch("/api/live/stop", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);

      state.liveData = {
        ...state.liveData,
        ...data,
      };
      document.title = BASE_TITLE;
      if (data.file_written) {
        await fetchRuns();
      }
      renderAll();
    } catch (err) {
      state.liveData.last_error = `Could not stop live capture: ${err.message}`;
      renderAll();
    }
  }

  async function initLiveStatus() {
    try {
      const res = await fetch("/api/live/status");
      if (!res.ok) return;
      const snap = await res.json();
      applyLiveSnapshot(snap);
      if (snap.running) {
        ensureSSEConnected();
      }
    } catch (_) {
      // Non-fatal
    }
  }

  // ---- Wire Events & Boot ----

  el.btnDetectDevice.addEventListener("click", () => detectDevice(false));
  el.btnInspectPng.addEventListener("click", exportPngBenchmarkCard);
  el.btnInspectJson.addEventListener("click", exportJsonReport);
  el.btnComparePng.addEventListener("click", exportPngBenchmarkCard);
  el.btnCompareJson.addEventListener("click", exportJsonReport);

  el.btnModeInspect.addEventListener("click", () => setMode("inspect"));
  el.btnModeCompare.addEventListener("click", () => setMode("compare"));
  el.btnModeLive.addEventListener("click", () => setMode("live"));

  el.runSelect.addEventListener("change", () => analyzeSavedRun(el.runSelect.value));
  el.btnRefreshRuns.addEventListener("click", () => fetchRuns(state.selectedFile));

  el.compareBaselineSelect.addEventListener("change", () => runComparison());
  el.compareCandidateSelect.addEventListener("change", () => runComparison());
  el.compareAlignSelect.addEventListener("change", () => runComparison());
  el.btnCompareSwap.addEventListener("click", () => {
    const a = el.compareBaselineSelect.value;
    const b = el.compareCandidateSelect.value;
    el.compareBaselineSelect.value = b;
    el.compareCandidateSelect.value = a;
    runComparison();
  });
  el.btnCompareRefresh.addEventListener("click", () => fetchRuns(state.selectedFile));

  el.liveConnectionSelect.value = loadSavedConnection();
  el.liveConnectionSelect.addEventListener("change", () => {
    try {
      localStorage.setItem(STORAGE_KEYS.connectionMode, el.liveConnectionSelect.value);
    } catch (_) {
      // Ignore storage errors
    }
    updateLiveControlsUI();
  });

  el.btnLiveStart.addEventListener("click", startLiveRecording);
  el.btnLiveStop.addEventListener("click", stopLiveRecording);
  el.liveSaveCsv.addEventListener("change", updateLiveControlsUI);

  el.cooldownTargetInput.value = state.cooldownTargetC.toFixed(1);
  el.cooldownSoundToggle.checked = state.soundEnabled;

  el.btnTargetDown.addEventListener("click", () => setCooldownTarget(state.cooldownTargetC - 0.5));
  el.btnTargetUp.addEventListener("click", () => setCooldownTarget(state.cooldownTargetC + 0.5));
  el.cooldownTargetInput.addEventListener("change", () => setCooldownTarget(el.cooldownTargetInput.value));

  el.cooldownSoundToggle.addEventListener("change", () => {
    state.soundEnabled = el.cooldownSoundToggle.checked;
    try {
      localStorage.setItem(STORAGE_KEYS.soundEnabled, String(state.soundEnabled));
    } catch (_) {
      // Ignore storage errors
    }
  });
  el.btnTestChime.addEventListener("click", () => {
    playReadyChime();
    el.cooldownAlertNote.textContent = "Played test chime (Web Audio).";
  });
  el.cooldownDesktopToggle.addEventListener("change", toggleDesktopAlert);
  el.btnDismissReady.addEventListener("click", () => {
    state.cooldownBannerDismissed = true;
    updateLiveControlsUI();
  });

  [el.canvasTemp, el.canvasCurrent, el.canvasVoltage].forEach((canvas) => {
    canvas.addEventListener("mousemove", handlePointerMove);
    canvas.addEventListener("mouseleave", handlePointerLeave);
  });

  let lastObservedWidth = 0;
  let resizeRafId = null;

  function scheduleResizeRender(nextWidth) {
    const rounded = Math.floor(nextWidth || 0);
    if (rounded <= 0 || rounded === lastObservedWidth) return;
    lastObservedWidth = rounded;
    if (resizeRafId !== null) cancelAnimationFrame(resizeRafId);
    resizeRafId = requestAnimationFrame(() => {
      resizeRafId = null;
      renderCharts();
    });
  }

  if (typeof ResizeObserver !== "undefined") {
    const ro = new ResizeObserver((entries) => {
      const entry = entries[0];
      if (entry) scheduleResizeRender(entry.contentRect.width);
    });
    ro.observe(el.canvasStack);
  } else {
    window.addEventListener("resize", () => scheduleResizeRender(el.canvasStack.clientWidth));
  }

  // Initial load: default to Inspect Saved Run (telemetry_baseline.csv)
  fetchRuns("telemetry_baseline.csv");
  initLiveStatus();
  detectDevice(true);
})();

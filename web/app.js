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

  const COLORS = {
    grid: "rgba(148, 163, 184, 0.11)",
    axisText: "#8394ab",
    tempLine: "#fb923c",
    tempFillTop: "rgba(251, 146, 60, 0.22)",
    tempFillBot: "rgba(251, 146, 60, 0.0)",
    thresh40: "#f59e0b",
    clampLine: "#ff4d6d",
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

  const state = {
    mode: "inspect", // "inspect" | "live"
    runs: [],
    selectedFile: null,
    inspectData: null, // { file, report, series }
    liveData: {
      running: false,
      state: "idle",
      label: "live",
      output_file: null,
      file_written: false,
      device_connected: false,
      last_error: null,
      report: null,
      series: [],
    },
    eventSource: null,
    hoverIndex: null,
  };

  // DOM References
  const el = {
    headerPulse: document.getElementById("header-pulse"),
    btnModeInspect: document.getElementById("btn-mode-inspect"),
    btnModeLive: document.getElementById("btn-mode-live"),
    controlsInspect: document.getElementById("controls-inspect"),
    controlsLive: document.getElementById("controls-live"),
    runSelect: document.getElementById("run-select"),
    btnRefreshRuns: document.getElementById("btn-refresh-runs"),
    inspectMeta: document.getElementById("inspect-meta"),
    liveLabelInput: document.getElementById("live-label-input"),
    btnLiveStart: document.getElementById("btn-live-start"),
    btnLiveStop: document.getElementById("btn-live-stop"),
    liveStatusPill: document.getElementById("live-status-pill"),
    liveStatusText: document.getElementById("live-status-text"),
    liveBanner: document.getElementById("live-banner"),
    sessionDurationChip: document.getElementById("session-duration-chip"),
    sessionUpdatesChip: document.getElementById("session-updates-chip"),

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

    chartsTitle: document.getElementById("charts-title"),
    hoverReadout: document.getElementById("hover-readout"),
    canvasStack: document.getElementById("canvas-stack"),
    canvasTemp: document.getElementById("canvas-temp"),
    canvasCurrent: document.getElementById("canvas-current"),
    canvasVoltage: document.getElementById("canvas-voltage"),

    diagReason: document.getElementById("diag-reason"),
    diag40c: document.getElementById("diag-40c"),
    diagPower: document.getElementById("diag-power"),
    diagSoc: document.getElementById("diag-soc"),
    diagWindow: document.getElementById("diag-window"),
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
      return {
        title: state.liveData.output_file
          ? `Live USB Stream · ${state.liveData.output_file}`
          : "Live USB Monitor",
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

  // ---- Mode & Live Status Rendering ----

  function setMode(nextMode) {
    state.mode = nextMode;
    state.hoverIndex = null;

    const isInspect = nextMode === "inspect";
    el.btnModeInspect.classList.toggle("active", isInspect);
    el.btnModeInspect.setAttribute("aria-selected", String(isInspect));
    el.btnModeLive.classList.toggle("active", !isInspect);
    el.btnModeLive.setAttribute("aria-selected", String(!isInspect));

    el.controlsInspect.classList.toggle("hidden", !isInspect);
    el.controlsLive.classList.toggle("hidden", isInspect);

    if (!isInspect) {
      ensureSSEConnected();
    }
    renderAll();
  }

  function updateLiveControlsUI() {
    const live = state.liveData;
    el.btnLiveStart.disabled = live.running;
    el.btnLiveStop.disabled = !live.running;
    el.liveLabelInput.disabled = live.running;
    el.headerPulse.classList.toggle("recording", live.running && live.device_connected);

    el.liveStatusPill.classList.remove("status-idle", "status-recording", "status-waiting");

    if (live.running && live.device_connected) {
      el.liveStatusPill.classList.add("status-recording");
      el.liveStatusText.textContent = `RECORDING · ${live.output_file || "USB"}`;
    } else if (live.running && live.state === "waiting_for_device") {
      el.liveStatusPill.classList.add("status-waiting");
      el.liveStatusText.textContent = "WAITING FOR IPHONE (USB)";
    } else if (live.running) {
      el.liveStatusPill.classList.add("status-waiting");
      el.liveStatusText.textContent = "CONNECTING TO USB…";
    } else if (live.state === "stopped" && live.file_written) {
      el.liveStatusPill.classList.add("status-idle");
      el.liveStatusText.textContent = `SAVED · ${live.output_file}`;
    } else {
      el.liveStatusPill.classList.add("status-idle");
      el.liveStatusText.textContent = "READY · USB IDLE";
    }

    // Banner only shown in Live mode when there is a meaningful message
    if (state.mode === "live" && live.last_error) {
      el.liveBanner.textContent = live.last_error;
      el.liveBanner.className = "notice-banner";
    } else if (state.mode === "live" && !live.running && (!live.series || live.series.length === 0)) {
      el.liveBanner.textContent =
        "Live USB Monitor ready. Connect an unlocked/trusted iPhone over USB, set a run label, and click Start Recording.";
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
      el.kpiClampSub.textContent = `${clamp.elapsed_formatted} (${clamp.timestamp}) @ ${clamp.temp_c.toFixed(2)} °C`;
    } else {
      el.kpiClampSub.textContent =
        clamp.status === "WARNING" ? "Approaching thermal ceiling" : "No clamp detected";
    }

    applyBadge(el.kpiVoltageBadge, voltage.health);
    el.kpiVoltageSub.textContent = `Min ${fmtInt(voltage.min_mv)} mV · Mean ${fmtInt(voltage.mean_mv)} mV`;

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
    const dpr = Math.max(1, window.devicePixelRatio || 1);
    const rect = canvas.getBoundingClientRect();
    const width = Math.max(300, Math.floor(rect.width));
    const height = parseInt(canvas.getAttribute("height") || "180", 10);

    if (canvas.width !== Math.floor(width * dpr) || canvas.height !== Math.floor(height * dpr)) {
      canvas.width = Math.floor(width * dpr);
      canvas.height = Math.floor(height * dpr);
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
      const label = `CLAMP · ${clamp.elapsed_formatted} (${clamp.temp_c.toFixed(2)} °C)`;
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
    const rawMin = Math.min(...vals, 36.5);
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

  function renderCharts() {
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
    const { report } = activePayload();
    renderKPIs(report);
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
    const { series } = activePayload();
    if (!series || series.length === 0) return;

    const rect = evt.currentTarget.getBoundingClientRect();
    const plotW = Math.max(1, rect.width - PAD_LEFT - PAD_RIGHT);
    const localX = evt.clientX - rect.left;
    const ratio = Math.max(0, Math.min(1, (localX - PAD_LEFT) / plotW));
    const maxX = Math.max(1, series[series.length - 1].elapsed_s || 1);
    const targetElapsed = ratio * maxX;

    const idx = findNearestSampleIndex(series, targetElapsed);
    if (idx !== state.hoverIndex) {
      state.hoverIndex = idx;
      renderCharts();
    }
  }

  function handlePointerLeave() {
    if (state.hoverIndex !== null) {
      state.hoverIndex = null;
      renderCharts();
    }
  }

  // ---- Backend API & SSE Integration ----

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
      await analyzeSavedRun(target);
    } catch (err) {
      el.inspectMeta.textContent = `Failed to load runs: ${err.message}`;
    }
  }

  async function analyzeSavedRun(filename) {
    if (!filename) return;
    state.selectedFile = filename;
    el.inspectMeta.textContent = `Analyzing ${filename}…`;

    try {
      const res = await fetch(`/api/analyze?file=${encodeURIComponent(filename)}`);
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

  function applyLiveSnapshot(snap) {
    state.liveData = {
      ...state.liveData,
      ...snap,
      series: Array.isArray(snap.series) ? snap.series : state.liveData.series,
    };
    if (snap.label && snap.running) {
      el.liveLabelInput.value = snap.label;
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

  async function startLiveRecording() {
    const label = el.liveLabelInput.value.trim() || "live";
    ensureSSEConnected();

    try {
      const res = await fetch("/api/live/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ label }),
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

  el.btnModeInspect.addEventListener("click", () => setMode("inspect"));
  el.btnModeLive.addEventListener("click", () => setMode("live"));

  el.runSelect.addEventListener("change", () => analyzeSavedRun(el.runSelect.value));
  el.btnRefreshRuns.addEventListener("click", () => fetchRuns(state.selectedFile));

  el.btnLiveStart.addEventListener("click", startLiveRecording);
  el.btnLiveStop.addEventListener("click", stopLiveRecording);

  [el.canvasTemp, el.canvasCurrent, el.canvasVoltage].forEach((canvas) => {
    canvas.addEventListener("mousemove", handlePointerMove);
    canvas.addEventListener("mouseleave", handlePointerLeave);
  });

  if (typeof ResizeObserver !== "undefined") {
    const ro = new ResizeObserver(() => renderCharts());
    ro.observe(el.canvasStack);
  } else {
    window.addEventListener("resize", renderCharts);
  }

  // Initial load: default to Inspect Saved Run (telemetry_baseline.csv)
  fetchRuns("telemetry_baseline.csv");
  initLiveStatus();
})();

"""Pure, stateless telemetry analysis engine for iOS USB Thermal-Clamp Profiler.

Architectural invariants (see agents.md):
- Zero I/O (no file reads/writes, no network, no subprocesses).
- Zero pymobiledevice3 imports and zero HTTP code.
- Handles canonical CSV schema:
    timestamp,temp_c,voltage_mv,amperage_ma,power_w,soc_pct,charging
- Accounts for iOS ~20s battery sensor refresh cadence via deduplication and
  time-based windows rather than raw row counts.
"""

from __future__ import annotations

import csv
import io
import statistics
from datetime import datetime
from typing import Any, Iterable

CANONICAL_FIELDS = (
    "timestamp",
    "temp_c",
    "voltage_mv",
    "amperage_ma",
    "power_w",
    "soc_pct",
    "charging",
)

# Thresholds calibrated on telemetry_baseline.csv (agents.md Section 4)
DEFAULT_THERMAL_CLIFF_C = 40.5
DEFAULT_SLOPE_WINDOW_S = 180
SENSOR_CADENCE_S = 20

CLAMP_MIN_TEMP_C = 39.8
CLAMP_MIN_PRIOR_HEATING_C = 0.5
CLAMP_PRIOR_LOAD_MA = -20
CLAMP_CURRENT_MIN_MA = -5
CLAMP_CURRENT_MAX_MA = 5
CLAMP_MIN_SUSTAINED_S = 90
CLAMP_MAX_VOLTAGE_DELTA_MV = 10

WARNING_TEMP_C = 39.5
WARNING_TTT_MIN = 5.0

VOLTAGE_SAG_ABS_MV = 3600
VOLTAGE_SAG_DROP_MV = 250
VOLTAGE_WARN_ABS_MV = 3750
VOLTAGE_WARN_DROP_MV = 180
VOLTAGE_REF_WINDOW_S = 300
VOLTAGE_REF_SOC_TOLERANCE = 3

UNSIGNED_64_SIGN_BIT = 2**63
UNSIGNED_64_MODULUS = 2**64


def normalize_temp_c(raw_temp: Any) -> float:
    """Normalize iOS battery temperature to degrees Celsius.

    If raw Temperature > 100, convert centidegrees to °C (divide by 100.0).
    """
    val = float(raw_temp)
    if val > 100.0:
        val = val / 100.0
    return round(val, 2)


def normalize_amperage_ma(raw_ma: Any) -> int:
    """Normalize iOS InstantAmperage with unsigned 64-bit wraparound correction.

    If InstantAmperage > 2**63, subtract 2**64 so discharge currents are negative mA.
    Avoids float conversion for integers so 64-bit precision is preserved.
    """
    if isinstance(raw_ma, bool):
        val = int(raw_ma)
    elif isinstance(raw_ma, int):
        val = raw_ma
    else:
        text = str(raw_ma).strip()
        try:
            val = int(text)
        except ValueError:
            val = int(float(text))

    if val > UNSIGNED_64_SIGN_BIT:
        val -= UNSIGNED_64_MODULUS
    return val


def compute_power_w(voltage_mv: int, amperage_ma: int) -> float:
    """Compute instantaneous battery power magnitude in Watts from mV and mA."""
    return round((int(voltage_mv) * abs(int(amperage_ma))) / 1_000_000.0, 3)


def parse_bool(value: Any) -> bool | None:
    """Parse boolean CSV/JSON values cleanly."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"true", "1", "yes"}:
        return True
    if text in {"false", "0", "no"}:
        return False
    return None


def parse_optional_int(value: Any) -> int | None:
    """Parse an integer that may be missing or blank."""
    if value is None or value == "":
        return None
    return int(float(value))


def normalize_battery_reading(raw: dict[str, Any], timestamp: str) -> dict[str, Any]:
    """Normalize a raw pymobiledevice3 battery dict into canonical schema."""
    temp_c = normalize_temp_c(raw.get("Temperature", 0))
    voltage_mv = int(float(raw.get("Voltage", 0)))
    amperage_ma = normalize_amperage_ma(raw.get("InstantAmperage", 0))
    power_w = compute_power_w(voltage_mv, amperage_ma)
    soc_pct = parse_optional_int(raw.get("CurrentCapacity"))
    charging = parse_bool(raw.get("IsCharging"))

    return {
        "timestamp": str(timestamp).strip(),
        "temp_c": temp_c,
        "voltage_mv": voltage_mv,
        "amperage_ma": amperage_ma,
        "power_w": power_w,
        "soc_pct": soc_pct,
        "charging": charging,
    }


def parse_sample(row: dict[str, Any]) -> dict[str, Any]:
    """Parse and normalize a single canonical CSV/dict telemetry row."""
    temp_c = normalize_temp_c(row["temp_c"])
    voltage_mv = int(float(row["voltage_mv"]))
    amperage_ma = normalize_amperage_ma(row["amperage_ma"])

    raw_power = row.get("power_w")
    if raw_power is None or raw_power == "":
        power_w = compute_power_w(voltage_mv, amperage_ma)
    else:
        power_w = round(float(raw_power), 3)

    soc_pct = parse_optional_int(row.get("soc_pct"))
    charging = parse_bool(row.get("charging"))

    return {
        "timestamp": str(row["timestamp"]).strip(),
        "temp_c": temp_c,
        "voltage_mv": voltage_mv,
        "amperage_ma": amperage_ma,
        "power_w": power_w,
        "soc_pct": soc_pct,
        "charging": charging,
    }


def parse_csv_rows(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Parse an iterable of raw row dicts matching the canonical CSV schema."""
    parsed: list[dict[str, Any]] = []
    for row in rows:
        if not row:
            continue
        ts = row.get("timestamp")
        if ts is None or str(ts).strip() == "":
            continue
        parsed.append(parse_sample(row))
    return parsed


def parse_csv_text(csv_text: str) -> list[dict[str, Any]]:
    """Parse CSV text in memory (zero file I/O) into normalized sample dicts."""
    reader = csv.DictReader(io.StringIO(csv_text))
    return parse_csv_rows(reader)


def _parse_timestamp_seconds(ts: str) -> tuple[float, bool]:
    """Parse timestamp string into seconds.

    Returns (seconds, is_time_of_day_only) so HH:MM:SS series can handle
    midnight rollover cleanly.
    """
    text = ts.strip()
    parts = text.split(":")
    if len(parts) == 3 and "T" not in text and "-" not in text and " " not in text:
        hours = int(parts[0])
        minutes = int(parts[1])
        seconds = float(parts[2])
        return hours * 3600.0 + minutes * 60.0 + seconds, True

    # ISO-8601 fallback (e.g. 2026-12-19T06:54:51)
    dt = datetime.fromisoformat(text)
    return dt.timestamp(), False


def format_duration(seconds: float | int | None) -> str:
    """Format elapsed seconds into concise human-readable duration (e.g. '18m 51s')."""
    if seconds is None:
        return "--"
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {minutes:02d}m {secs:02d}s"
    return f"{minutes}m {secs:02d}s"


def _sensor_signature(sample: dict[str, Any]) -> tuple[Any, ...]:
    return (
        sample["temp_c"],
        sample["voltage_mv"],
        sample["amperage_ma"],
        sample["soc_pct"],
        sample["charging"],
    )


def enrich_series(samples: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize samples and attach monotonic elapsed_s and is_sensor_update flags."""
    parsed = [
        parse_sample(s) if "elapsed_s" not in s or not isinstance(s.get("temp_c"), float) else dict(s)
        for s in samples
    ]
    if not parsed:
        return []

    enriched: list[dict[str, Any]] = []
    first_raw_t, _ = _parse_timestamp_seconds(parsed[0]["timestamp"])
    prev_raw_t = first_raw_t
    rollover_offset = 0.0
    prev_sig: tuple[Any, ...] | None = None

    for idx, sample in enumerate(parsed):
        raw_t, is_tod = _parse_timestamp_seconds(sample["timestamp"])
        if idx > 0 and is_tod and (raw_t + rollover_offset) < prev_raw_t - 43200.0:
            rollover_offset += 86400.0
        adj_t = raw_t + rollover_offset
        if idx > 0 and adj_t < prev_raw_t:
            adj_t = prev_raw_t
        prev_raw_t = adj_t

        elapsed_s = int(round(adj_t - first_raw_t))
        sig = _sensor_signature(sample)
        is_update = (idx == 0) or (sig != prev_sig)
        prev_sig = sig

        item = dict(sample)
        item["elapsed_s"] = elapsed_s
        item["is_sensor_update"] = is_update
        enriched.append(item)

    return enriched


def deduplicate_sensor_updates(
    series: list[dict[str, Any]],
    cadence_checkpoint_s: int | None = None,
) -> list[dict[str, Any]]:
    """Return deduplicated sensor updates from an enriched series.

    If cadence_checkpoint_s is set (e.g. 20s), also retain periodic checkpoints
    during long completely unchanged stretches so sustained flat plateaus are
    still observed at the sensor's real refresh cadence without letting 2–3s
    duplicate polls skew time windows.
    """
    if not series:
        return []

    updates: list[dict[str, Any]] = [series[0]]
    last_kept_t = series[0]["elapsed_s"]

    for sample in series[1:]:
        if sample.get("is_sensor_update", False):
            updates.append(sample)
            last_kept_t = sample["elapsed_s"]
        elif cadence_checkpoint_s is not None:
            if (sample["elapsed_s"] - last_kept_t) >= cadence_checkpoint_s:
                updates.append(sample)
                last_kept_t = sample["elapsed_s"]

    return updates


def _ols_slope_c_per_min(points: list[tuple[float, float]]) -> float:
    """Compute ordinary least-squares slope in °C/min for (elapsed_s, temp_c) pairs."""
    if len(points) < 2:
        return 0.0
    xs = [t / 60.0 for t, _ in points]
    ys = [temp for _, temp in points]
    mean_x = sum(xs) / len(xs)
    mean_y = sum(ys) / len(ys)
    denom = sum((x - mean_x) ** 2 for x in xs)
    if denom <= 0.0:
        return 0.0
    numer = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    return numer / denom


def compute_heating_slopes(
    series: list[dict[str, Any]],
    window_s: int = DEFAULT_SLOPE_WINDOW_S,
    clamp_elapsed_s: int | None = None,
) -> dict[str, Any]:
    """Compute sliding time-window and overall heating slopes (°C/min).

    Operates on deduplicated sensor updates (with 20s cadence checkpoints for
    completely flat stretches) so repeated iOS polls never weight the regression.
    """
    updates = deduplicate_sensor_updates(series, cadence_checkpoint_s=SENSOR_CADENCE_S)
    if len(updates) < 2:
        return {
            "recent_c_per_min": 0.0,
            "overall_c_per_min": 0.0,
            "peak_c_per_min": 0.0,
            "window_s": window_s,
            "sliding": [],
        }

    sliding: list[dict[str, Any]] = []
    min_span_s = min(30, max(10, window_s // 6))

    for i, cur in enumerate(updates):
        t_cur = cur["elapsed_s"]
        win_pts = [
            (u["elapsed_s"], u["temp_c"])
            for u in updates[: i + 1]
            if (t_cur - u["elapsed_s"]) <= window_s
        ]
        if len(win_pts) >= 2 and (win_pts[-1][0] - win_pts[0][0]) >= min_span_s:
            slope = round(_ols_slope_c_per_min(win_pts), 3)
            sliding.append(
                {
                    "timestamp": cur["timestamp"],
                    "elapsed_s": t_cur,
                    "slope_c_per_min": slope,
                }
            )

    if sliding:
        recent_slope = sliding[-1]["slope_c_per_min"]
        peak_slope = max(item["slope_c_per_min"] for item in sliding)
    else:
        all_pts = [(u["elapsed_s"], u["temp_c"]) for u in updates]
        recent_slope = round(_ols_slope_c_per_min(all_pts), 3)
        peak_slope = recent_slope

    # Overall heating phase slope: from run start to clamp event (or peak temp if not clamped)
    if clamp_elapsed_s is not None:
        phase_pts = [(u["elapsed_s"], u["temp_c"]) for u in updates if u["elapsed_s"] <= clamp_elapsed_s]
    else:
        peak_temp = max(u["temp_c"] for u in updates)
        peak_idx = next(i for i, u in enumerate(updates) if u["temp_c"] == peak_temp)
        phase_pts = [(u["elapsed_s"], u["temp_c"]) for u in updates[: peak_idx + 1]]
        if len(phase_pts) < 2:
            phase_pts = [(u["elapsed_s"], u["temp_c"]) for u in updates]

    overall_slope = round(_ols_slope_c_per_min(phase_pts), 3) if len(phase_pts) >= 2 else 0.0

    return {
        "recent_c_per_min": recent_slope,
        "overall_c_per_min": overall_slope,
        "peak_c_per_min": peak_slope,
        "window_s": window_s,
        "sliding": sliding,
    }


def detect_thermal_clamp(series: list[dict[str, Any]]) -> dict[str, Any]:
    """Detect iOS thermal clamping per agents.md Section 4 invariants.

    Thermal-clamp signature:
      1. Battery temperature reaches a high plateau (>= 39.8 °C) after a prior
         heating phase (temp rose >= 0.5 °C from earlier minimum).
      2. Prior to the plateau, battery current showed active load/overflow
         (<= -20 mA spikes while on USB, or sustained discharge).
      3. Once the plateau is reached, net battery current collapses to near-zero
         (-5 mA <= amperage_ma <= +5 mA) for a sustained window (>= 90 seconds)
         while voltage remains flat (delta <= 10 mV).

    Evaluated on deduplicated sensor updates (with 20s cadence checkpoints) so
    stale repeated 2-3s polls cannot cause premature confirmation.
    """
    no_clamp = {
        "detected": False,
        "timestamp": None,
        "elapsed_s": None,
        "elapsed_min": None,
        "elapsed_formatted": None,
        "temp_c": None,
        "window_start_timestamp": None,
        "window_start_s": None,
        "sustained_s": None,
        "reason": "No sustained thermal clamp detected.",
    }

    if len(series) < 2:
        return no_clamp

    updates = deduplicate_sensor_updates(series, cadence_checkpoint_s=SENSOR_CADENCE_S)
    if len(updates) < 2:
        return no_clamp

    # Precompute cumulative min temp and active-load flags before each update index
    min_temp_before: list[float] = []
    has_load_before: list[bool] = []
    running_min_temp = updates[0]["temp_c"]
    seen_active_load = False

    for u in updates:
        min_temp_before.append(running_min_temp)
        has_load_before.append(seen_active_load)
        if u["temp_c"] < running_min_temp:
            running_min_temp = u["temp_c"]
        if u["amperage_ma"] <= CLAMP_PRIOR_LOAD_MA:
            seen_active_load = True

    window_indices: list[int] = []
    detected_idx: int | None = None
    window_start_idx: int | None = None

    for idx, u in enumerate(updates):
        in_temp = u["temp_c"] >= CLAMP_MIN_TEMP_C
        in_current = CLAMP_CURRENT_MIN_MA <= u["amperage_ma"] <= CLAMP_CURRENT_MAX_MA

        if not (in_temp and in_current):
            window_indices.clear()
            continue

        window_indices.append(idx)

        # Maintain voltage flatness <= 10 mV inside the candidate window
        while len(window_indices) > 1:
            volts = [updates[i]["voltage_mv"] for i in window_indices]
            if (max(volts) - min(volts)) <= CLAMP_MAX_VOLTAGE_DELTA_MV:
                break
            window_indices.pop(0)

        start_i = window_indices[0]
        win_start = updates[start_i]
        win_duration_s = u["elapsed_s"] - win_start["elapsed_s"]

        if win_duration_s >= CLAMP_MIN_SUSTAINED_S:
            prior_load_ok = has_load_before[start_i]
            win_peak_temp = max(updates[i]["temp_c"] for i in window_indices)
            prior_heating_ok = (win_peak_temp - min_temp_before[start_i]) >= CLAMP_MIN_PRIOR_HEATING_C

            if prior_load_ok and prior_heating_ok:
                detected_idx = idx
                window_start_idx = start_i
                break

    if detected_idx is None or window_start_idx is None:
        return no_clamp

    clamp_pt = updates[detected_idx]
    win_start_pt = updates[window_start_idx]

    # Measure total sustained plateau duration from window start until break or end of run
    plateau_end_s = clamp_pt["elapsed_s"]
    win_volts = [updates[i]["voltage_mv"] for i in range(window_start_idx, detected_idx + 1)]
    v_min = min(win_volts)
    v_max = max(win_volts)

    for u in updates[detected_idx + 1 :]:
        if (
            u["temp_c"] >= CLAMP_MIN_TEMP_C
            and CLAMP_CURRENT_MIN_MA <= u["amperage_ma"] <= CLAMP_CURRENT_MAX_MA
            and (max(v_max, u["voltage_mv"]) - min(v_min, u["voltage_mv"])) <= CLAMP_MAX_VOLTAGE_DELTA_MV
        ):
            v_min = min(v_min, u["voltage_mv"])
            v_max = max(v_max, u["voltage_mv"])
            plateau_end_s = u["elapsed_s"]
        else:
            break

    # Extend to last raw sample if it remains in the flat plateau
    last_raw = series[-1]
    if (
        last_raw["elapsed_s"] > plateau_end_s
        and last_raw["temp_c"] >= CLAMP_MIN_TEMP_C
        and CLAMP_CURRENT_MIN_MA <= last_raw["amperage_ma"] <= CLAMP_CURRENT_MAX_MA
        and (max(v_max, last_raw["voltage_mv"]) - min(v_min, last_raw["voltage_mv"])) <= CLAMP_MAX_VOLTAGE_DELTA_MV
    ):
        plateau_end_s = last_raw["elapsed_s"]

    sustained_s = plateau_end_s - win_start_pt["elapsed_s"]
    elapsed_s = clamp_pt["elapsed_s"]
    elapsed_min = round(elapsed_s / 60.0, 2)
    elapsed_fmt = format_duration(elapsed_s)

    return {
        "detected": True,
        "timestamp": clamp_pt["timestamp"],
        "elapsed_s": elapsed_s,
        "elapsed_min": elapsed_min,
        "elapsed_formatted": elapsed_fmt,
        "temp_c": clamp_pt["temp_c"],
        "window_start_timestamp": win_start_pt["timestamp"],
        "window_start_s": win_start_pt["elapsed_s"],
        "sustained_s": sustained_s,
        "reason": (
            f"Thermal clamp confirmed at {elapsed_fmt} ({clamp_pt['timestamp']}) "
            f"at {clamp_pt['temp_c']:.2f} °C: battery current collapsed into "
            f"[{CLAMP_CURRENT_MIN_MA}, +{CLAMP_CURRENT_MAX_MA}] mA with flat voltage "
            f"(Δ={v_max - v_min} mV) for {format_duration(sustained_s)} after active load."
        ),
    }


def detect_voltage_sag(series: list[dict[str, Any]]) -> dict[str, Any]:
    """Detect battery voltage sag (< 3600 mV or >= 250 mV drop under load)."""
    if not series:
        return {
            "min_mv": None,
            "mean_mv": None,
            "max_mv": None,
            "current_mv": None,
            "max_load_drop_mv": 0,
            "sag_detected": False,
            "sag_events": [],
            "health": "OK",
        }

    volts = [s["voltage_mv"] for s in series]
    min_mv = min(volts)
    max_mv = max(volts)
    mean_mv = round(statistics.fmean(volts), 1)
    current_mv = series[-1]["voltage_mv"]

    updates = deduplicate_sensor_updates(series)
    sag_events: list[dict[str, Any]] = []
    max_load_drop_mv = 0

    for idx, cur in enumerate(updates):
        v_cur = cur["voltage_mv"]
        t_cur = cur["elapsed_s"]
        soc_cur = cur["soc_pct"]
        under_load = cur["amperage_ma"] <= CLAMP_PRIOR_LOAD_MA

        # Reference voltage: highest prior voltage within recent window OR similar SoC
        ref_volts = [
            prev["voltage_mv"]
            for prev in updates[:idx]
            if (t_cur - prev["elapsed_s"]) <= VOLTAGE_REF_WINDOW_S
            or (
                soc_cur is not None
                and prev["soc_pct"] is not None
                and abs(soc_cur - prev["soc_pct"]) <= VOLTAGE_REF_SOC_TOLERANCE
            )
        ]
        load_drop_mv = (max(ref_volts) - v_cur) if (under_load and ref_volts) else 0
        if load_drop_mv > max_load_drop_mv:
            max_load_drop_mv = load_drop_mv

        reasons: list[str] = []
        if v_cur < VOLTAGE_SAG_ABS_MV:
            reasons.append(f"voltage_below_{VOLTAGE_SAG_ABS_MV}mv")
        if under_load and load_drop_mv >= VOLTAGE_SAG_DROP_MV:
            reasons.append(f"load_drop_ge_{VOLTAGE_SAG_DROP_MV}mv")

        if reasons:
            sag_events.append(
                {
                    "timestamp": cur["timestamp"],
                    "elapsed_s": t_cur,
                    "voltage_mv": v_cur,
                    "amperage_ma": cur["amperage_ma"],
                    "drop_mv": load_drop_mv,
                    "reasons": reasons,
                }
            )

    sag_detected = len(sag_events) > 0
    if sag_detected:
        health = "SAG"
    elif min_mv < VOLTAGE_WARN_ABS_MV or max_load_drop_mv >= VOLTAGE_WARN_DROP_MV:
        health = "WARNING"
    else:
        health = "OK"

    return {
        "min_mv": min_mv,
        "mean_mv": mean_mv,
        "max_mv": max_mv,
        "current_mv": current_mv,
        "max_load_drop_mv": max_load_drop_mv,
        "sag_detected": sag_detected,
        "sag_events": sag_events,
        "health": health,
    }


def predict_time_to_throttle(
    current_temp_c: float | None,
    slope_c_per_min: float,
    clamp_detected: bool = False,
    thermal_cliff_c: float = DEFAULT_THERMAL_CLIFF_C,
) -> dict[str, Any]:
    """Predict minutes remaining until thermal cliff or return 'CLAMPED'."""
    if clamp_detected:
        return {
            "thermal_cliff_c": thermal_cliff_c,
            "time_to_throttle": "CLAMPED",
            "display": "CLAMPED",
        }

    if current_temp_c is None:
        return {
            "thermal_cliff_c": thermal_cliff_c,
            "time_to_throttle": None,
            "display": "WAITING",
        }

    if current_temp_c >= thermal_cliff_c:
        return {
            "thermal_cliff_c": thermal_cliff_c,
            "time_to_throttle": 0.0,
            "display": "IMMINENT",
        }

    if slope_c_per_min <= 0.01:
        return {
            "thermal_cliff_c": thermal_cliff_c,
            "time_to_throttle": None,
            "display": "STABLE",
        }

    minutes_left = round((thermal_cliff_c - current_temp_c) / slope_c_per_min, 2)
    return {
        "thermal_cliff_c": thermal_cliff_c,
        "time_to_throttle": minutes_left,
        "display": f"{minutes_left:.1f} min",
    }


def _compute_clamp_status(
    clamp_detected: bool,
    current_temp_c: float | None,
    time_to_throttle: float | str | None,
) -> str:
    """Compute UI badge state ('OK' | 'WARNING' | 'CLAMPED') strictly in backend."""
    if clamp_detected:
        return "CLAMPED"
    if current_temp_c is not None and current_temp_c >= WARNING_TEMP_C:
        return "WARNING"
    if isinstance(time_to_throttle, (int, float)) and time_to_throttle <= WARNING_TTT_MIN:
        return "WARNING"
    return "OK"


def analyze_samples(
    samples: Iterable[dict[str, Any]],
    thermal_cliff_c: float = DEFAULT_THERMAL_CLIFF_C,
    slope_window_s: int = DEFAULT_SLOPE_WINDOW_S,
) -> dict[str, Any]:
    """Run complete stateless telemetry analysis over canonical sample dicts."""
    series = enrich_series(samples)

    if not series:
        empty_pred = predict_time_to_throttle(
            current_temp_c=None,
            slope_c_per_min=0.0,
            clamp_detected=False,
            thermal_cliff_c=thermal_cliff_c,
        )
        return {
            "sample_count": 0,
            "sensor_update_count": 0,
            "duration_s": 0,
            "duration_formatted": "0m 00s",
            "start_timestamp": None,
            "end_timestamp": None,
            "temp": {
                "start_c": None,
                "min_c": None,
                "peak_c": None,
                "end_c": None,
                "current_c": None,
                "crossed_40c_timestamp": None,
                "crossed_40c_elapsed_s": None,
            },
            "heating_slope": {
                "recent_c_per_min": 0.0,
                "overall_c_per_min": 0.0,
                "peak_c_per_min": 0.0,
                "window_s": slope_window_s,
                "sliding": [],
            },
            "voltage": detect_voltage_sag([]),
            "power": {
                "peak_discharge_ma": 0,
                "peak_discharge_abs_ma": 0,
                "peak_discharge_w": 0.0,
                "avg_power_w": 0.0,
                "current_amperage_ma": 0,
                "current_power_w": 0.0,
            },
            "battery": {
                "start_soc_pct": None,
                "end_soc_pct": None,
                "charging_now": None,
            },
            "clamp": {
                **detect_thermal_clamp([]),
                "status": "OK",
            },
            "throttle_prediction": empty_pred,
            "clamp_detected": False,
            "clamp_timestamp": None,
            "clamp_elapsed_s": None,
            "clamp_elapsed_min": None,
            "clamp_status": "OK",
            "voltage_sag_detected": False,
            "voltage_health": "OK",
            "peak_temp_c": None,
            "min_voltage_mv": None,
            "time_to_throttle": None,
        }

    duration_s = series[-1]["elapsed_s"]
    sensor_update_count = sum(1 for s in series if s["is_sensor_update"])

    temps = [s["temp_c"] for s in series]
    start_temp = temps[0]
    min_temp = min(temps)
    peak_temp = max(temps)
    end_temp = temps[-1]

    crossed_40 = next((s for s in series if s["temp_c"] >= 40.0), None)

    clamp_info = detect_thermal_clamp(series)
    slope_info = compute_heating_slopes(
        series,
        window_s=slope_window_s,
        clamp_elapsed_s=clamp_info["elapsed_s"],
    )
    voltage_info = detect_voltage_sag(series)

    # Peak battery discharge (negative amperage_ma indicates discharge)
    discharge_samples = [s for s in series if s["amperage_ma"] < 0]
    if discharge_samples:
        worst_discharge = min(discharge_samples, key=lambda s: s["amperage_ma"])
        peak_discharge_ma = worst_discharge["amperage_ma"]
        peak_discharge_abs_ma = abs(peak_discharge_ma)
        peak_discharge_w = max(s["power_w"] for s in discharge_samples)
    else:
        peak_discharge_ma = 0
        peak_discharge_abs_ma = 0
        peak_discharge_w = 0.0

    avg_power_w = round(statistics.fmean(s["power_w"] for s in series), 3)

    throttle_pred = predict_time_to_throttle(
        current_temp_c=end_temp,
        slope_c_per_min=slope_info["recent_c_per_min"],
        clamp_detected=clamp_info["detected"],
        thermal_cliff_c=thermal_cliff_c,
    )

    clamp_status = _compute_clamp_status(
        clamp_detected=clamp_info["detected"],
        current_temp_c=end_temp,
        time_to_throttle=throttle_pred["time_to_throttle"],
    )
    clamp_info["status"] = clamp_status

    return {
        "sample_count": len(series),
        "sensor_update_count": sensor_update_count,
        "duration_s": duration_s,
        "duration_formatted": format_duration(duration_s),
        "start_timestamp": series[0]["timestamp"],
        "end_timestamp": series[-1]["timestamp"],
        "temp": {
            "start_c": start_temp,
            "min_c": min_temp,
            "peak_c": peak_temp,
            "end_c": end_temp,
            "current_c": end_temp,
            "crossed_40c_timestamp": crossed_40["timestamp"] if crossed_40 else None,
            "crossed_40c_elapsed_s": crossed_40["elapsed_s"] if crossed_40 else None,
        },
        "heating_slope": slope_info,
        "voltage": voltage_info,
        "power": {
            "peak_discharge_ma": peak_discharge_ma,
            "peak_discharge_abs_ma": peak_discharge_abs_ma,
            "peak_discharge_w": round(peak_discharge_w, 3),
            "avg_power_w": avg_power_w,
            "current_amperage_ma": series[-1]["amperage_ma"],
            "current_power_w": series[-1]["power_w"],
        },
        "battery": {
            "start_soc_pct": series[0]["soc_pct"],
            "end_soc_pct": series[-1]["soc_pct"],
            "charging_now": series[-1]["charging"],
        },
        "clamp": clamp_info,
        "throttle_prediction": throttle_pred,
        # Top-level convenience fields
        "clamp_detected": clamp_info["detected"],
        "clamp_timestamp": clamp_info["timestamp"],
        "clamp_elapsed_s": clamp_info["elapsed_s"],
        "clamp_elapsed_min": clamp_info["elapsed_min"],
        "clamp_status": clamp_status,
        "voltage_sag_detected": voltage_info["sag_detected"],
        "voltage_health": voltage_info["health"],
        "peak_temp_c": peak_temp,
        "min_voltage_mv": voltage_info["min_mv"],
        "time_to_throttle": throttle_pred["time_to_throttle"],
    }

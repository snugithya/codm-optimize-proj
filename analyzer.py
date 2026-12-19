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

DEFAULT_COOLDOWN_TARGET_C = 35.0
COOLDOWN_MIN_TARGET_C = 20.0
COOLDOWN_MAX_TARGET_C = 42.0
COOLDOWN_SLOPE_DEADBAND = 0.02
COOLDOWN_HYSTERESIS_C = 0.3

# Milestone 2 A/B comparator thresholds
COMPARE_MIN_VALID_DURATION_S = 60
COMPARE_CLAMP_ELIMINATION_COVERAGE = 0.8
COMPARE_CLAMP_DELAY_WIN_S = 90
COMPARE_CLAMP_EARLY_FAIL_S = 30
COMPARE_SLOPE_WIN_C_PER_MIN = -0.03
COMPARE_SLOPE_FAIL_C_PER_MIN = 0.03
COMPARE_PEAK_TEMP_WIN_C = -0.5
COMPARE_PEAK_TEMP_FAIL_C = 0.4
COMPARE_PEAK_TOLERANCE_C = 0.2
COMPARE_VOLTAGE_REGRESSION_MV = 100

CLAMP_MIN_TEMP_C = 39.8
CLAMP_MIN_PRIOR_HEATING_C = 0.5
CLAMP_PRIOR_LOAD_MA = -20
CLAMP_CURRENT_MIN_MA = -5
CLAMP_CURRENT_MAX_MA = 5
CLAMP_MIN_SUSTAINED_S = 90
CLAMP_MAX_VOLTAGE_DELTA_MV = 10

# Unplugged battery-only thermal-clamp thresholds (calibrated on verdansk_wifi_1.csv)
BATTERY_CLAMP_MIN_PRIOR_POWER_W = 5.0
BATTERY_CLAMP_ACTIVE_MA = -200
BATTERY_CLAMP_MAX_TEMP_SPAN_C = 0.30
BATTERY_CLAMP_MAX_VOLTAGE_DELTA_MV = 30
BATTERY_CLAMP_PEAK_RATIO_CAP = 0.68
BATTERY_CLAMP_MEAN_RATIO_CAP = 0.60
BATTERY_CLAMP_FLOOR_CAP_W = 4.3

IPHONE_MODEL_MAP = {
    "iPhone12,1": "iPhone 11",
    "iPhone12,3": "iPhone 11 Pro",
    "iPhone12,5": "iPhone 11 Pro Max",
    "iPhone12,8": "iPhone SE (2nd gen)",
    "iPhone13,1": "iPhone 12 mini",
    "iPhone13,2": "iPhone 12",
    "iPhone13,3": "iPhone 12 Pro",
    "iPhone13,4": "iPhone 12 Pro Max",
    "iPhone14,2": "iPhone 13 Pro",
    "iPhone14,3": "iPhone 13 Pro Max",
    "iPhone14,4": "iPhone 13 mini",
    "iPhone14,5": "iPhone 13",
    "iPhone14,6": "iPhone SE (3rd gen)",
    "iPhone14,7": "iPhone 14",
    "iPhone14,8": "iPhone 14 Plus",
    "iPhone15,2": "iPhone 14 Pro",
    "iPhone15,3": "iPhone 14 Pro Max",
    "iPhone15,4": "iPhone 15",
    "iPhone15,5": "iPhone 15 Plus",
    "iPhone16,1": "iPhone 15 Pro",
    "iPhone16,2": "iPhone 15 Pro Max",
    "iPhone17,1": "iPhone 16 Pro",
    "iPhone17,2": "iPhone 16 Pro Max",
    "iPhone17,3": "iPhone 16",
    "iPhone17,4": "iPhone 16 Plus",
    "iPhone17,5": "iPhone 16e",
}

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


def normalize_device_metadata(
    lockdown_info: dict[str, Any] | None,
    battery_raw: dict[str, Any] | None,
    transport: str | None = None,
) -> dict[str, Any]:
    """Extract privacy-safe iPhone hardware, battery-health, and system-power metadata.

    Intentionally excludes DeviceName, Serial, and UniqueDeviceID so exported
    benchmark reports are safe to share publicly.
    """
    ld = lockdown_info or {}
    bat = battery_raw or {}
    bat_data = bat.get("BatteryData") if isinstance(bat.get("BatteryData"), dict) else {}
    ptd = bat.get("PowerTelemetryData") if isinstance(bat.get("PowerTelemetryData"), dict) else {}
    adapter = bat.get("AdapterDetails") if isinstance(bat.get("AdapterDetails"), dict) else {}

    product_type = str(ld.get("ProductType") or "").strip() or None
    model_name = IPHONE_MODEL_MAP.get(product_type, product_type) if product_type else "iPhone"
    ios_version = str(ld.get("ProductVersion") or "").strip() or None
    build_version = str(ld.get("BuildVersion") or "").strip() or None

    cycle_count = parse_optional_int(bat.get("CycleCount"))
    design_mah = parse_optional_int(bat_data.get("DesignCapacity"))
    nominal_mah = parse_optional_int(bat_data.get("NominalChargeCapacity"))
    full_mah = parse_optional_int(bat_data.get("FullChargeCapacity"))

    health_pct: float | None = None
    if design_mah and design_mah > 0:
        effective_cap = nominal_mah if nominal_mah else full_mah
        if effective_cap and effective_cap > 0:
            health_pct = round((effective_cap / design_mah) * 100.0, 1)

    sys_load_mw = parse_optional_int(ptd.get("SystemLoad"))
    sys_power_in_mw = parse_optional_int(ptd.get("SystemPowerIn"))
    sys_load_w = round(sys_load_mw / 1000.0, 3) if sys_load_mw is not None else None
    sys_power_in_w = round(sys_power_in_mw / 1000.0, 3) if sys_power_in_mw is not None else None

    adapter_watts = parse_optional_int(adapter.get("Watts"))
    adapter_desc_raw = adapter.get("Description")
    adapter_desc = str(adapter_desc_raw).strip() if adapter_desc_raw else None
    external_connected = parse_bool(bat.get("ExternalConnected"))

    return {
        "model_id": product_type,
        "model_name": model_name,
        "ios_version": ios_version,
        "build_version": build_version,
        "transport": transport,
        "cycle_count": cycle_count,
        "design_capacity_mah": design_mah,
        "nominal_capacity_mah": nominal_mah,
        "full_charge_capacity_mah": full_mah,
        "battery_health_pct": health_pct,
        "external_connected": external_connected,
        "adapter_watts": adapter_watts,
        "adapter_description": adapter_desc,
        "system_load_w": sys_load_w,
        "system_power_in_w": sys_power_in_w,
        "temp_c": normalize_temp_c(bat["Temperature"]) if "Temperature" in bat else None,
        "soc_pct": parse_optional_int(bat.get("CurrentCapacity")),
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


def _detect_battery_thermal_clamp(
    updates: list[dict[str, Any]],
    series: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Detect unplugged battery-only thermal clamping (power-burst suppression on >=39.8 °C plateau).

    When running unplugged on battery (e.g. wireless Wi-Fi profiling), net current
    cannot collapse to [-5, +5] mA because the screen and throttled SoC remain
    powered solely by the battery. Instead, iOS clamping manifests as:
      1. Prior heating phase (>= 0.5 °C) and prior high unplugged combat bursts
         (>= 5.0 W, amperage <= -200 mA, not charging).
      2. High-temperature plateau (>= 39.8 °C, span <= 0.30 °C) sustained >= 90 s
         while actively discharging (<= -200 mA) with flat regulated voltage
         (delta <= 30 mV).
      3. Sustained suppression of prior combat power bursts (every point capped
         below max(4.3 W, 68% of prior peak) and window mean <= 60% of prior peak).
    """
    min_temp_before: list[float] = []
    peak_power_before: list[float] = []
    running_min_temp = updates[0]["temp_c"]
    running_peak_power = 0.0

    for u in updates:
        min_temp_before.append(running_min_temp)
        peak_power_before.append(running_peak_power)
        if u["temp_c"] < running_min_temp:
            running_min_temp = u["temp_c"]
        if u.get("charging") is not True and u["amperage_ma"] <= BATTERY_CLAMP_ACTIVE_MA:
            if u["power_w"] > running_peak_power:
                running_peak_power = u["power_w"]

    window_indices: list[int] = []
    detected_idx: int | None = None
    window_start_idx: int | None = None
    detected_prior_peak_w = 0.0

    for idx, u in enumerate(updates):
        unplugged_active = u.get("charging") is not True and u["amperage_ma"] <= BATTERY_CLAMP_ACTIVE_MA
        in_temp = u["temp_c"] >= CLAMP_MIN_TEMP_C

        if not (in_temp and unplugged_active):
            window_indices.clear()
            continue

        window_indices.append(idx)

        # Maintain flat temperature plateau (<= 0.30 °C), flat voltage (<= 30 mV), and burst cap
        while len(window_indices) > 1:
            start_i = window_indices[0]
            prior_peak_w = peak_power_before[start_i]
            cap_w = max(BATTERY_CLAMP_FLOOR_CAP_W, prior_peak_w * BATTERY_CLAMP_PEAK_RATIO_CAP)
            win_temps = [updates[i]["temp_c"] for i in window_indices]
            win_volts = [updates[i]["voltage_mv"] for i in window_indices]
            win_powers = [updates[i]["power_w"] for i in window_indices]

            temp_ok = (max(win_temps) - min(win_temps)) <= BATTERY_CLAMP_MAX_TEMP_SPAN_C
            volt_ok = (max(win_volts) - min(win_volts)) <= BATTERY_CLAMP_MAX_VOLTAGE_DELTA_MV
            cap_ok = all(p <= cap_w for p in win_powers)
            if temp_ok and volt_ok and cap_ok:
                break
            window_indices.pop(0)

        start_i = window_indices[0]
        prior_peak_w = peak_power_before[start_i]
        cap_w = max(BATTERY_CLAMP_FLOOR_CAP_W, prior_peak_w * BATTERY_CLAMP_PEAK_RATIO_CAP)
        if u["power_w"] > cap_w:
            window_indices.clear()
            continue

        win_start = updates[start_i]
        win_duration_s = u["elapsed_s"] - win_start["elapsed_s"]

        if win_duration_s >= CLAMP_MIN_SUSTAINED_S and prior_peak_w >= BATTERY_CLAMP_MIN_PRIOR_POWER_W:
            win_temps = [updates[i]["temp_c"] for i in window_indices]
            win_powers = [updates[i]["power_w"] for i in window_indices]
            prior_heating_ok = (max(win_temps) - min_temp_before[start_i]) >= CLAMP_MIN_PRIOR_HEATING_C
            mean_power_w = statistics.fmean(win_powers)
            mean_suppressed = mean_power_w <= (prior_peak_w * BATTERY_CLAMP_MEAN_RATIO_CAP)

            if prior_heating_ok and mean_suppressed:
                detected_idx = idx
                window_start_idx = start_i
                detected_prior_peak_w = prior_peak_w
                break

    if detected_idx is None or window_start_idx is None:
        return None

    clamp_pt = updates[detected_idx]
    win_start_pt = updates[window_start_idx]
    cap_w = max(BATTERY_CLAMP_FLOOR_CAP_W, detected_prior_peak_w * BATTERY_CLAMP_PEAK_RATIO_CAP)

    win_temps = [updates[i]["temp_c"] for i in range(window_start_idx, detected_idx + 1)]
    win_volts = [updates[i]["voltage_mv"] for i in range(window_start_idx, detected_idx + 1)]
    win_powers = [updates[i]["power_w"] for i in range(window_start_idx, detected_idx + 1)]
    t_min, t_max = min(win_temps), max(win_temps)
    v_min, v_max = min(win_volts), max(win_volts)
    plateau_end_s = clamp_pt["elapsed_s"]

    for u in updates[detected_idx + 1 :]:
        if (
            u["temp_c"] >= CLAMP_MIN_TEMP_C
            and u.get("charging") is not True
            and u["amperage_ma"] <= BATTERY_CLAMP_ACTIVE_MA
            and u["power_w"] <= cap_w
            and (max(t_max, u["temp_c"]) - min(t_min, u["temp_c"])) <= BATTERY_CLAMP_MAX_TEMP_SPAN_C
            and (max(v_max, u["voltage_mv"]) - min(v_min, u["voltage_mv"])) <= BATTERY_CLAMP_MAX_VOLTAGE_DELTA_MV
        ):
            t_min, t_max = min(t_min, u["temp_c"]), max(t_max, u["temp_c"])
            v_min, v_max = min(v_min, u["voltage_mv"]), max(v_max, u["voltage_mv"])
            win_powers.append(u["power_w"])
            plateau_end_s = u["elapsed_s"]
        else:
            break

    last_raw = series[-1]
    if (
        last_raw["elapsed_s"] > plateau_end_s
        and last_raw["temp_c"] >= CLAMP_MIN_TEMP_C
        and last_raw.get("charging") is not True
        and last_raw["amperage_ma"] <= BATTERY_CLAMP_ACTIVE_MA
        and last_raw["power_w"] <= cap_w
    ):
        plateau_end_s = last_raw["elapsed_s"]

    sustained_s = plateau_end_s - win_start_pt["elapsed_s"]
    elapsed_s = clamp_pt["elapsed_s"]
    elapsed_min = round(elapsed_s / 60.0, 2)
    elapsed_fmt = format_duration(elapsed_s)
    mean_p = statistics.fmean(win_powers)

    return {
        "detected": True,
        "mode": "battery",
        "timestamp": clamp_pt["timestamp"],
        "elapsed_s": elapsed_s,
        "elapsed_min": elapsed_min,
        "elapsed_formatted": elapsed_fmt,
        "temp_c": clamp_pt["temp_c"],
        "window_start_timestamp": win_start_pt["timestamp"],
        "window_start_s": win_start_pt["elapsed_s"],
        "sustained_s": sustained_s,
        "reason": (
            f"Unplugged thermal clamp confirmed at {elapsed_fmt} ({clamp_pt['timestamp']}) "
            f"at {clamp_pt['temp_c']:.2f} °C: prior {detected_prior_peak_w:.2f} W bursts "
            f"collapsed to a {mean_p:.2f} W ceiling on a flat {t_min:.2f}–{t_max:.2f} °C "
            f"plateau for {format_duration(sustained_s)}."
        ),
    }


def detect_thermal_clamp(series: list[dict[str, Any]]) -> dict[str, Any]:
    """Detect iOS thermal clamping on USB (agents.md Section 4) or unplugged battery.

    USB thermal-clamp signature:
      1. Battery temperature reaches a high plateau (>= 39.8 °C) after a prior
         heating phase (temp rose >= 0.5 °C from earlier minimum).
      2. Prior to the plateau, battery current showed active load/overflow
         (<= -20 mA spikes while on USB, or sustained discharge).
      3. Once the plateau is reached, net battery current collapses to near-zero
         (-5 mA <= amperage_ma <= +5 mA) for a sustained window (>= 90 seconds)
         while voltage remains flat (delta <= 10 mV).

    Unplugged battery-only fallback signature:
      Detects sustained >= 90 s plateau at >= 39.8 °C where prior >= 5.0 W bursts
      collapse to a throttled power ceiling while discharging continuously.

    Evaluated on deduplicated sensor updates (with 20s cadence checkpoints) so
    stale repeated 2-3s polls cannot cause premature confirmation.
    """
    no_clamp = {
        "detected": False,
        "mode": None,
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
        battery_clamp = _detect_battery_thermal_clamp(updates, series)
        return battery_clamp if battery_clamp is not None else no_clamp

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
        "mode": "usb",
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


def evaluate_cooldown(
    current_temp_c: float | None,
    slope_c_per_min: float,
    cooldown_target_c: float = DEFAULT_COOLDOWN_TARGET_C,
    thermal_cliff_c: float = DEFAULT_THERMAL_CLIFF_C,
) -> dict[str, Any]:
    """Evaluate between-match 'Cool Enough to Play' readiness and cooldown ETA."""
    target = round(
        max(COOLDOWN_MIN_TARGET_C, min(COOLDOWN_MAX_TARGET_C, float(cooldown_target_c))),
        1,
    )
    if current_temp_c is None:
        return {
            "target_temp_c": target,
            "ready": False,
            "rearm_needed": False,
            "status": "WAITING",
            "delta_c": None,
            "headroom_c": None,
            "eta_minutes": None,
            "display": "WAITING",
            "message": f"Waiting for telemetry (target <= {target:.1f} °C).",
        }

    delta_c = round(current_temp_c - target, 2)
    headroom_c = round(max(0.0, thermal_cliff_c - current_temp_c), 2)
    rearm_needed = current_temp_c >= round(target + COOLDOWN_HYSTERESIS_C, 2)

    if current_temp_c <= target:
        return {
            "target_temp_c": target,
            "ready": True,
            "rearm_needed": False,
            "status": "READY",
            "delta_c": delta_c,
            "headroom_c": headroom_c,
            "eta_minutes": 0.0,
            "display": "READY TO PLAY",
            "message": (
                f"Cool enough to play! {current_temp_c:.2f} °C is at or below your "
                f"{target:.1f} °C target ({headroom_c:.1f} °C headroom to {thermal_cliff_c:.1f} °C cliff)."
            ),
        }

    if slope_c_per_min < -COOLDOWN_SLOPE_DEADBAND:
        eta_min = round(delta_c / abs(slope_c_per_min), 1)
        return {
            "target_temp_c": target,
            "ready": False,
            "rearm_needed": rearm_needed,
            "status": "COOLING",
            "delta_c": delta_c,
            "headroom_c": headroom_c,
            "eta_minutes": eta_min,
            "display": f"~{eta_min:.1f} min",
            "message": (
                f"Cooling at {slope_c_per_min:.2f} °C/min — {delta_c:.2f} °C above "
                f"{target:.1f} °C target (~{eta_min:.1f} min left)."
            ),
        }

    if slope_c_per_min > COOLDOWN_SLOPE_DEADBAND:
        return {
            "target_temp_c": target,
            "ready": False,
            "rearm_needed": rearm_needed,
            "status": "HEATING",
            "delta_c": delta_c,
            "headroom_c": headroom_c,
            "eta_minutes": None,
            "display": f"+{delta_c:.1f} °C",
            "message": (
                f"Still warming (+{slope_c_per_min:.2f} °C/min) — {delta_c:.2f} °C above "
                f"{target:.1f} °C target."
            ),
        }

    return {
        "target_temp_c": target,
        "ready": False,
        "rearm_needed": rearm_needed,
        "status": "HOLDING",
        "delta_c": delta_c,
        "headroom_c": headroom_c,
        "eta_minutes": None,
        "display": f"+{delta_c:.1f} °C",
        "message": (
            f"Holding steady at {current_temp_c:.2f} °C (+{delta_c:.2f} °C above "
            f"{target:.1f} °C target). Remove case or add airflow to cool faster."
        ),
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
    cooldown_target_c: float = DEFAULT_COOLDOWN_TARGET_C,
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
        empty_cooldown = evaluate_cooldown(
            current_temp_c=None,
            slope_c_per_min=0.0,
            cooldown_target_c=cooldown_target_c,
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
            "cooldown": empty_cooldown,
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
            "cooldown_ready": False,
            "cooldown_status": empty_cooldown["status"],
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

    cooldown_info = evaluate_cooldown(
        current_temp_c=end_temp,
        slope_c_per_min=slope_info["recent_c_per_min"],
        cooldown_target_c=cooldown_target_c,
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
        "cooldown": cooldown_info,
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
        "cooldown_ready": cooldown_info["ready"],
        "cooldown_status": cooldown_info["status"],
    }


def classify_bottleneck(report: dict[str, Any]) -> dict[str, str]:
    """Separate thermal clamping from battery voltage sag for a single run report."""
    clamped = bool(report.get("clamp_detected"))
    sagged = bool(report.get("voltage_sag_detected"))
    if clamped and sagged:
        return {
            "code": "THERMAL_CLAMP_AND_VOLTAGE_SAG",
            "label": "Thermal Clamp + Voltage Sag",
        }
    if clamped:
        return {
            "code": "THERMAL_CLAMP",
            "label": "Thermal Clamp Only",
        }
    if sagged:
        return {
            "code": "VOLTAGE_SAG",
            "label": "Voltage Sag Only",
        }
    return {
        "code": "NONE",
        "label": "None (Clean)",
    }


def _slice_aligned(series: list[dict[str, Any]], start_idx: int) -> list[dict[str, Any]]:
    if not series or start_idx >= len(series):
        return []
    offset_s = series[start_idx]["elapsed_s"]
    sliced: list[dict[str, Any]] = []
    prev_sig: tuple[Any, ...] | None = None
    for idx, item in enumerate(series[start_idx:]):
        copy = dict(item)
        copy["raw_elapsed_s"] = item["elapsed_s"]
        copy["aligned_elapsed_s"] = item["elapsed_s"] - offset_s
        copy["elapsed_s"] = copy["aligned_elapsed_s"]
        sig = _sensor_signature(copy)
        copy["is_sensor_update"] = (idx == 0) or (sig != prev_sig)
        prev_sig = sig
        sliced.append(copy)
    return sliced


def align_series_pair(
    series_a: list[dict[str, Any]],
    series_b: list[dict[str, Any]],
    align_mode: str = "temp",
) -> dict[str, Any]:
    """Align two enriched telemetry series by common starting temperature or time."""
    requested = "time" if str(align_mode).strip().lower() == "time" else "temp"

    if not series_a or not series_b:
        return {
            "requested_mode": requested,
            "mode_used": "time",
            "overlap_found": False,
            "align_temp_c": None,
            "baseline_offset_s": 0,
            "candidate_offset_s": 0,
            "shared_duration_s": 0,
            "note": "One or both runs have no samples.",
            "baseline_series": _slice_aligned(series_a, 0),
            "candidate_series": _slice_aligned(series_b, 0),
        }

    if requested == "time":
        aligned_a = _slice_aligned(series_a, 0)
        aligned_b = _slice_aligned(series_b, 0)
        shared_s = min(aligned_a[-1]["aligned_elapsed_s"], aligned_b[-1]["aligned_elapsed_s"])
        return {
            "requested_mode": "time",
            "mode_used": "time",
            "overlap_found": True,
            "align_temp_c": None,
            "baseline_offset_s": 0,
            "candidate_offset_s": 0,
            "shared_duration_s": shared_s,
            "note": "Aligned by elapsed time (00:00 start).",
            "baseline_series": aligned_a,
            "candidate_series": aligned_b,
        }

    start_a = series_a[0]["temp_c"]
    start_b = series_b[0]["temp_c"]
    target_temp = max(start_a, start_b)

    idx_a = next((i for i, s in enumerate(series_a) if s["temp_c"] >= target_temp), None)
    idx_b = next((i for i, s in enumerate(series_b) if s["temp_c"] >= target_temp), None)

    if idx_a is not None and idx_b is not None:
        cand_a = _slice_aligned(series_a, idx_a)
        cand_b = _slice_aligned(series_b, idx_b)
        span_a = cand_a[-1]["aligned_elapsed_s"] if cand_a else 0
        span_b = cand_b[-1]["aligned_elapsed_s"] if cand_b else 0

        if len(cand_a) >= 2 and len(cand_b) >= 2 and span_a >= 30 and span_b >= 30:
            off_a = series_a[idx_a]["elapsed_s"]
            off_b = series_b[idx_b]["elapsed_s"]
            shared_s = min(span_a, span_b)
            return {
                "requested_mode": "temp",
                "mode_used": "temp",
                "overlap_found": True,
                "align_temp_c": target_temp,
                "baseline_offset_s": off_a,
                "candidate_offset_s": off_b,
                "shared_duration_s": shared_s,
                "note": (
                    f"Aligned at {target_temp:.2f} °C "
                    f"(Baseline offset {format_duration(off_a)} · Candidate offset {format_duration(off_b)})."
                ),
                "baseline_series": cand_a,
                "candidate_series": cand_b,
            }

    # No usable temperature overlap (typically because one run stayed much cooler!)
    aligned_a = _slice_aligned(series_a, 0)
    aligned_b = _slice_aligned(series_b, 0)
    shared_s = min(aligned_a[-1]["aligned_elapsed_s"], aligned_b[-1]["aligned_elapsed_s"])
    peak_a = max(s["temp_c"] for s in series_a)
    peak_b = max(s["temp_c"] for s in series_b)

    if peak_b < start_a:
        note = (
            f"Candidate stayed cooler than Baseline's starting temp "
            f"(peak {peak_b:.2f} °C < {start_a:.2f} °C) — aligned by elapsed time (00:00)."
        )
    elif peak_a < start_b:
        note = (
            f"Baseline stayed cooler than Candidate's starting temp "
            f"(peak {peak_a:.2f} °C < {start_b:.2f} °C) — aligned by elapsed time (00:00)."
        )
    else:
        note = (
            f"Insufficient overlap above {target_temp:.2f} °C (< 30 s) — "
            f"aligned by elapsed time (00:00)."
        )

    return {
        "requested_mode": "temp",
        "mode_used": "time_fallback",
        "overlap_found": False,
        "align_temp_c": target_temp,
        "baseline_offset_s": 0,
        "candidate_offset_s": 0,
        "shared_duration_s": shared_s,
        "note": note,
        "baseline_series": aligned_a,
        "candidate_series": aligned_b,
    }


def _aligned_heating_phase_slope(
    aligned_series: list[dict[str, Any]],
    aligned_clamp_s: int | None,
    window_s: int = DEFAULT_SLOPE_WINDOW_S,
) -> float:
    if len(aligned_series) < 2:
        return 0.0
    slope_info = compute_heating_slopes(
        aligned_series,
        window_s=window_s,
        clamp_elapsed_s=aligned_clamp_s if (aligned_clamp_s is not None and aligned_clamp_s > 0) else None,
    )
    return slope_info["overall_c_per_min"]


def compare_runs(
    baseline_samples: Iterable[dict[str, Any]],
    candidate_samples: Iterable[dict[str, Any]],
    baseline_label: str = "baseline",
    candidate_label: str = "candidate",
    align_mode: str = "temp",
    thermal_cliff_c: float = DEFAULT_THERMAL_CLIFF_C,
    slope_window_s: int = DEFAULT_SLOPE_WINDOW_S,
    cooldown_target_c: float = DEFAULT_COOLDOWN_TARGET_C,
) -> dict[str, Any]:
    """Compare two telemetry runs (Baseline A vs Candidate B) and emit PASS / REJECT."""
    series_a = enrich_series(baseline_samples)
    series_b = enrich_series(candidate_samples)

    report_a = analyze_samples(
        series_a,
        thermal_cliff_c=thermal_cliff_c,
        slope_window_s=slope_window_s,
        cooldown_target_c=cooldown_target_c,
    )
    report_b = analyze_samples(
        series_b,
        thermal_cliff_c=thermal_cliff_c,
        slope_window_s=slope_window_s,
        cooldown_target_c=cooldown_target_c,
    )

    alignment = align_series_pair(series_a, series_b, align_mode=align_mode)
    aligned_a = alignment["baseline_series"]
    aligned_b = alignment["candidate_series"]
    off_a = alignment["baseline_offset_s"]
    off_b = alignment["candidate_offset_s"]
    shared_s = alignment["shared_duration_s"]

    bottleneck_a = classify_bottleneck(report_a)
    bottleneck_b = classify_bottleneck(report_b)

    if not series_a or not series_b:
        return {
            "baseline_label": baseline_label,
            "candidate_label": candidate_label,
            "verdict": "REJECT",
            "verdict_headline": "Insufficient Telemetry",
            "verdict_summary": "Both Baseline and Candidate runs must contain telemetry samples.",
            "criteria": [
                {
                    "id": "valid_data",
                    "label": "Valid Telemetry",
                    "outcome": "fail",
                    "detail": "Missing telemetry rows in one or both selected files.",
                }
            ],
            "alignment": {k: v for k, v in alignment.items() if not k.endswith("_series")},
            "deltas": {},
            "root_cause": {
                "baseline": bottleneck_a,
                "candidate": bottleneck_b,
                "summary": "Cannot diagnose root cause without telemetry in both runs.",
            },
            "baseline": report_a,
            "candidate": report_b,
            "series": {
                "baseline": aligned_a,
                "candidate": aligned_b,
            },
        }

    # Aligned clamp timestamps (seconds after aligned origin)
    clamp_a_raw = report_a["clamp_elapsed_s"]
    clamp_b_raw = report_b["clamp_elapsed_s"]
    clamp_a_aligned = (clamp_a_raw - off_a) if clamp_a_raw is not None else None
    clamp_b_aligned = (clamp_b_raw - off_b) if clamp_b_raw is not None else None
    clamp_delay_s = (
        (clamp_b_aligned - clamp_a_aligned)
        if (clamp_a_aligned is not None and clamp_b_aligned is not None)
        else None
    )

    # Heating-phase slopes on aligned segments
    slope_a = _aligned_heating_phase_slope(aligned_a, clamp_a_aligned, window_s=slope_window_s)
    slope_b = _aligned_heating_phase_slope(aligned_b, clamp_b_aligned, window_s=slope_window_s)
    slope_delta = round(slope_b - slope_a, 3)
    slope_change_pct = round((slope_delta / slope_a) * 100.0, 1) if slope_a > 0.01 else None

    # Peak temperatures (both full-run and matched aligned window)
    peak_a_full = report_a["peak_temp_c"]
    peak_b_full = report_b["peak_temp_c"]
    peak_delta_full = round(peak_b_full - peak_a_full, 2)

    matched_a = [s for s in aligned_a if s["aligned_elapsed_s"] <= shared_s] or aligned_a
    matched_b = [s for s in aligned_b if s["aligned_elapsed_s"] <= shared_s] or aligned_b
    peak_a_matched = max(s["temp_c"] for s in matched_a)
    peak_b_matched = max(s["temp_c"] for s in matched_b)
    peak_delta_matched = round(peak_b_matched - peak_a_matched, 2)

    # Voltage & power deltas
    min_v_a = report_a["min_voltage_mv"]
    min_v_b = report_b["min_voltage_mv"]
    min_v_delta = min_v_b - min_v_a
    avg_w_delta = round(report_b["power"]["avg_power_w"] - report_a["power"]["avg_power_w"], 3)

    # Root-cause separation summary
    if bottleneck_a["code"] == "THERMAL_CLAMP" and bottleneck_b["code"] == "NONE":
        rc_summary = "Baseline hit thermal clamping (voltage healthy); Candidate ran clean with neither clamp nor voltage sag."
    elif not report_a["voltage_sag_detected"] and report_b["voltage_sag_detected"]:
        rc_summary = (
            f"Candidate introduced battery voltage sag (min {min_v_b:,} mV) — "
            "power-delivery bottleneck distinct from thermal throttling."
        )
    elif report_a["voltage_sag_detected"] and not report_b["voltage_sag_detected"]:
        rc_summary = (
            f"Candidate eliminated battery voltage sag (min voltage {min_v_a:,} mV → {min_v_b:,} mV)."
        )
    elif report_a["clamp_detected"] and report_b["clamp_detected"]:
        rc_summary = (
            f"Both runs remained thermally clamped (voltage sag ruled out in both: "
            f"min {min_v_a:,} mV vs {min_v_b:,} mV)."
        )
    elif not report_a["clamp_detected"] and report_b["clamp_detected"]:
        rc_summary = "Candidate introduced thermal clamping that was not present in Baseline."
    else:
        rc_summary = "Neither run hit thermal clamping or battery voltage sag."

    # ---- Objective PASS / REJECT Verdict Evaluation ----
    criteria: list[dict[str, str]] = []
    disqualifiers: list[str] = []
    wins: list[str] = []

    cand_duration_s = report_b["duration_s"]
    if cand_duration_s < COMPARE_MIN_VALID_DURATION_S:
        msg = f"Candidate duration ({format_duration(cand_duration_s)}) is under {COMPARE_MIN_VALID_DURATION_S}s minimum."
        disqualifiers.append(msg)
        criteria.append({"id": "duration", "label": "Run Length", "outcome": "fail", "detail": msg})
    else:
        criteria.append(
            {
                "id": "duration",
                "label": "Run Length",
                "outcome": "neutral",
                "detail": f"A: {report_a['duration_formatted']} · B: {report_b['duration_formatted']}",
            }
        )

    # 1. Voltage sag separation check
    if not report_a["voltage_sag_detected"] and report_b["voltage_sag_detected"]:
        msg = f"New voltage sag regression (min {min_v_b:,} mV)."
        disqualifiers.append(msg)
        criteria.append({"id": "voltage_sag", "label": "Voltage Health", "outcome": "fail", "detail": msg})
    elif (
        report_a["voltage_sag_detected"]
        and report_b["voltage_sag_detected"]
        and min_v_b < VOLTAGE_SAG_ABS_MV
        and min_v_delta <= -COMPARE_VOLTAGE_REGRESSION_MV
    ):
        msg = f"Voltage sag worsened ({min_v_a:,} → {min_v_b:,} mV)."
        disqualifiers.append(msg)
        criteria.append({"id": "voltage_sag", "label": "Voltage Health", "outcome": "fail", "detail": msg})
    elif report_a["voltage_sag_detected"] and not report_b["voltage_sag_detected"]:
        msg = f"Eliminated voltage sag ({min_v_a:,} → {min_v_b:,} mV)."
        wins.append(msg)
        criteria.append({"id": "voltage_sag", "label": "Voltage Health", "outcome": "pass", "detail": msg})
    else:
        criteria.append(
            {
                "id": "voltage_sag",
                "label": "Voltage Health",
                "outcome": "neutral",
                "detail": f"Both clean (min {min_v_a:,} vs {min_v_b:,} mV).",
            }
        )

    # 2. Thermal clamp comparison check
    clamp_eliminated_full = False
    if report_a["clamp_detected"] and not report_b["clamp_detected"]:
        required_s = max(180, int((clamp_a_aligned or clamp_a_raw or 0) * COMPARE_CLAMP_ELIMINATION_COVERAGE))
        cand_aligned_span = aligned_b[-1]["aligned_elapsed_s"] if aligned_b else 0
        if cand_aligned_span >= required_s or cand_duration_s >= required_s:
            clamp_eliminated_full = True
            msg = f"Eliminated thermal clamp (Baseline clamped at {report_a['clamp']['elapsed_formatted']})."
            wins.append(msg)
            criteria.append({"id": "thermal_clamp", "label": "Thermal Clamp", "outcome": "pass", "detail": msg})
        else:
            criteria.append(
                {
                    "id": "thermal_clamp",
                    "label": "Thermal Clamp",
                    "outcome": "neutral",
                    "detail": (
                        f"No clamp in Candidate yet (ran {report_b['duration_formatted']} vs "
                        f"Baseline clamp at {report_a['clamp']['elapsed_formatted']})."
                    ),
                }
            )
    elif not report_a["clamp_detected"] and report_b["clamp_detected"]:
        msg = f"Introduced thermal clamp at {report_b['clamp']['elapsed_formatted']} ({report_b['clamp']['temp_c']:.2f} °C)."
        disqualifiers.append(msg)
        criteria.append({"id": "thermal_clamp", "label": "Thermal Clamp", "outcome": "fail", "detail": msg})
    elif report_a["clamp_detected"] and report_b["clamp_detected"] and clamp_delay_s is not None:
        if clamp_delay_s >= COMPARE_CLAMP_DELAY_WIN_S:
            msg = f"Delayed thermal clamp by +{format_duration(clamp_delay_s)}."
            wins.append(msg)
            criteria.append({"id": "thermal_clamp", "label": "Thermal Clamp", "outcome": "pass", "detail": msg})
        elif clamp_delay_s <= -COMPARE_CLAMP_EARLY_FAIL_S:
            msg = f"Clamped {format_duration(abs(clamp_delay_s))} earlier than Baseline."
            disqualifiers.append(msg)
            criteria.append({"id": "thermal_clamp", "label": "Thermal Clamp", "outcome": "fail", "detail": msg})
        else:
            criteria.append(
                {
                    "id": "thermal_clamp",
                    "label": "Thermal Clamp",
                    "outcome": "neutral",
                    "detail": f"Clamp timing similar (Δ={clamp_delay_s:+d}s).",
                }
            )
    else:
        criteria.append(
            {
                "id": "thermal_clamp",
                "label": "Thermal Clamp",
                "outcome": "neutral",
                "detail": "Neither run hit thermal clamp.",
            }
        )

    # 3. Aligned heating-slope delta check
    if slope_delta <= COMPARE_SLOPE_WIN_C_PER_MIN and peak_delta_matched <= COMPARE_PEAK_TOLERANCE_C:
        pct_str = f" ({slope_change_pct:+.1f}%)" if slope_change_pct is not None else ""
        msg = f"Reduced heating slope by {slope_delta:+.3f} °C/min{pct_str}."
        wins.append(msg)
        criteria.append({"id": "heating_slope", "label": "Heating Slope", "outcome": "pass", "detail": msg})
    elif slope_delta >= COMPARE_SLOPE_FAIL_C_PER_MIN and not clamp_eliminated_full:
        msg = f"Heated faster by {slope_delta:+.3f} °C/min ({slope_a:+.3f} → {slope_b:+.3f})."
        disqualifiers.append(msg)
        criteria.append({"id": "heating_slope", "label": "Heating Slope", "outcome": "fail", "detail": msg})
    else:
        criteria.append(
            {
                "id": "heating_slope",
                "label": "Heating Slope",
                "outcome": "neutral",
                "detail": f"Δ={slope_delta:+.3f} °C/min (A: {slope_a:+.3f} vs B: {slope_b:+.3f}).",
            }
        )

    # 4. Matched peak-temperature delta check
    if peak_delta_matched <= COMPARE_PEAK_TEMP_WIN_C and slope_delta <= COMPARE_SLOPE_FAIL_C_PER_MIN:
        msg = f"Lowered matched peak temp by {peak_delta_matched:+.2f} °C ({peak_a_matched:.2f} → {peak_b_matched:.2f} °C)."
        wins.append(msg)
        criteria.append({"id": "peak_temp", "label": "Peak Temp", "outcome": "pass", "detail": msg})
    elif peak_delta_matched >= COMPARE_PEAK_TEMP_FAIL_C and not clamp_eliminated_full:
        msg = f"Peak temp rose by {peak_delta_matched:+.2f} °C ({peak_a_matched:.2f} → {peak_b_matched:.2f} °C)."
        disqualifiers.append(msg)
        criteria.append({"id": "peak_temp", "label": "Peak Temp", "outcome": "fail", "detail": msg})
    else:
        criteria.append(
            {
                "id": "peak_temp",
                "label": "Peak Temp",
                "outcome": "neutral",
                "detail": f"Matched Δ={peak_delta_matched:+.2f} °C (Full A: {peak_a_full:.2f} vs B: {peak_b_full:.2f} °C).",
            }
        )

    if not disqualifiers and wins:
        verdict = "PASS"
        verdict_headline = "Measurable Improvement Over Baseline"
        verdict_summary = " ".join(wins)
    elif disqualifiers:
        verdict = "REJECT"
        verdict_headline = "Regression Detected"
        verdict_summary = " ".join(disqualifiers)
    else:
        verdict = "REJECT"
        verdict_headline = "No Measurable Improvement"
        verdict_summary = (
            f"Candidate stayed within noise of Baseline "
            f"(slope Δ {slope_delta:+.3f} °C/min, matched peak Δ {peak_delta_matched:+.2f} °C)."
        )

    return {
        "baseline_label": baseline_label,
        "candidate_label": candidate_label,
        "verdict": verdict,
        "verdict_headline": verdict_headline,
        "verdict_summary": verdict_summary,
        "criteria": criteria,
        "alignment": {k: v for k, v in alignment.items() if not k.endswith("_series")},
        "deltas": {
            "baseline_heating_slope_c_per_min": slope_a,
            "candidate_heating_slope_c_per_min": slope_b,
            "heating_slope_c_per_min": slope_delta,
            "heating_slope_change_pct": slope_change_pct,
            "peak_temp_full_c": peak_delta_full,
            "baseline_matched_peak_c": peak_a_matched,
            "candidate_matched_peak_c": peak_b_matched,
            "peak_temp_matched_c": peak_delta_matched,
            "clamp_baseline_aligned_s": clamp_a_aligned,
            "clamp_candidate_aligned_s": clamp_b_aligned,
            "clamp_delay_s": clamp_delay_s,
            "min_voltage_mv": min_v_delta,
            "avg_power_w": avg_w_delta,
        },
        "root_cause": {
            "baseline": bottleneck_a,
            "candidate": bottleneck_b,
            "summary": rc_summary,
        },
        "baseline": report_a,
        "candidate": report_b,
        "series": {
            "baseline": aligned_a,
            "candidate": aligned_b,
        },
    }

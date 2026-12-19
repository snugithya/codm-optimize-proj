import csv
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def read_battery():
    env = {**os.environ, "NO_COLOR": "1"}
    out = subprocess.check_output(
        [sys.executable, "-m", "pymobiledevice3", "diagnostics", "battery", "single"],
        text=True,
        stderr=subprocess.DEVNULL,
        env=env,
    )
    clean = ANSI_RE.sub("", out).strip()
    return json.loads(clean)


def main(run_label="baseline", interval_sec=2):
    filename = f"telemetry_{run_label}.csv"
    fields = ["timestamp", "temp_c", "voltage_mv", "amperage_ma", "power_w", "soc_pct", "charging"]

    with open(filename, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        print(f"Logging to {filename} every {interval_sec}s. Press Ctrl+C to stop.")

        try:
            while True:
                data = read_battery()
                raw_temp = float(data.get("Temperature", 0))
                temp_c = raw_temp / 100.0 if raw_temp > 100 else raw_temp
                mv = int(data.get("Voltage", 0))
                ma = int(data.get("InstantAmperage", 0))
                # Handle unsigned 64-bit wraparound that iOS sometimes reports while discharging
                if ma > 2**63:
                    ma -= 2**64
                power_w = round((mv * abs(ma)) / 1_000_000.0, 3)

                row = {
                    "timestamp": datetime.now().strftime("%H:%M:%S"),
                    "temp_c": round(temp_c, 2),
                    "voltage_mv": mv,
                    "amperage_ma": ma,
                    "power_w": power_w,
                    "soc_pct": data.get("CurrentCapacity"),
                    "charging": data.get("IsCharging"),
                }
                writer.writerow(row)
                f.flush()
                print(row)
                time.sleep(interval_sec)
        except KeyboardInterrupt:
            print(f"\nSaved {filename}")


if __name__ == "__main__":
    label = sys.argv[1] if len(sys.argv) > 1 else "baseline"
    main(run_label=label)